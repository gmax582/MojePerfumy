"""Orkiestrator wieloźródłowego wzbogacania perfum (Fragrantica + Parfumo + Scento API)."""

from __future__ import annotations

import contextlib
import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from src.backup_merge import is_custom_cover_path
from src.enrichment.fragrantica import (
    FragranticaData,
    gender_label_from_votes,
    is_valid_fragrantica_page,
    parse_fragrantica_html,
    query_from_parfumo_url,
    search_fragrantica_candidates,
    to_fragrantica_pl_url,
)
from src.enrichment.http_client import (
    DEFAULT_HEADERS,
    HostCircuitBreaker,
    HttpClient,
    _HostRateLimiter,
    classify_supported_url,
)
from src.enrichment.parfumo import (
    ParfumoData,
    is_valid_parfumo_page,
    parse_parfumo_html,
    search_parfumo_candidates,
)
from src.enrichment.perfumehub import (
    PerfumeHubData,
    is_valid_perfumehub_page,
    parse_perfumehub_html,
    search_perfumehub_candidates,
)
from src.enrichment.scento import ScentoData, fetch_scento, fetch_scento_by_url_ex, fetch_scento_ex
from src.enrichment.scoring import CandidateLink
from src.logging_config import get_logger
from src.models import PARFUMO_METRIC_ATTRS, Perfume
from src.name_cleaner import extract_supported_urls_from_text
from src.url_utils import host_matches_domain, safe_urlparse

_log = get_logger("enrichment.service")

_FRAG_ID_RE = re.compile(r"-(\d+)\.html(?:[?#].*)?$", re.IGNORECASE)


def _fragrantica_id(url: str) -> str:
    m = _FRAG_ID_RE.search(url.strip())
    return m.group(1) if m else ""


def _is_fragrantica_pl(url: str) -> bool:
    host = safe_urlparse(url).hostname or ""
    return host_matches_domain(host, "fragrantica.pl")


@dataclass
class EnrichmentOutcome:
    perfume: Perfume
    sources_used: list[str] = field(default_factory=list)
    fetched_sources: list[str] = field(default_factory=list)  # źródła faktycznie pobrane w TYM uruchomieniu
    cleared_sources: list[str] = field(default_factory=list)  # źródła celowo wyczyszczone (np. zmiana zapachu)
    warnings: list[str] = field(default_factory=list)
    success: bool = False


@dataclass
class _FragranticaStepResult:
    frag_url: str = ""
    actual_url: str = ""
    data: FragranticaData | None = None
    reason: str = ""
    blocked_reason: str = ""
    network_error: str = ""
    should_clear_after_valid_fetch: bool = False


@dataclass
class _ParfumoStepResult:
    parfumo_url: str = ""
    data: ParfumoData | None = None
    block_msg: str = ""
    blocked_reason: str = ""
    network_error: str = ""
    explicit: bool = False
    skipped_by_breaker: bool = False


@dataclass
class _PerfumeHubStepResult:
    ph_url: str = ""
    data: PerfumeHubData | None = None
    reason: str = ""
    blocked_reason: str = ""
    network_error: str = ""
    explicit: bool = False


class PerfumeEnricher:
    """Wieloźródłowy klient pobierający linki i pełną specyfikację perfum."""

    def __init__(
        self,
        images_dir: str | Path | None = None,
        timeout: float = 12.0,
        *,
        stop_event: threading.Event | None = None,
        catalog_cache: OrderedDict[str, list[tuple[str, str]]] | None = None,
        breaker: HostCircuitBreaker | None = None,
        limiter: _HostRateLimiter | None = None,
    ) -> None:
        self.http = HttpClient(
            timeout=timeout,
            min_interval_sec=0.8,
            stop_event=stop_event,
            catalog_cache=catalog_cache,
            breaker=breaker,
            limiter=limiter,
        )
        self.images_dir = (
            Path(images_dir)
            if images_dir
            else (Path(__file__).resolve().parent.parent.parent / "data" / "images")
        )
        self._pool_lock = threading.Lock()
        self._pool: ThreadPoolExecutor | None = None
        self._closed = False

    def _get_pool(self) -> ThreadPoolExecutor | None:
        """Zwraca reużywalną pulę 3 wątków (ogranicza liczbę sesji `requests.Session` do <=4 zamiast 400+)."""
        with self._pool_lock:
            if self._closed:
                return None
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="EnrichHost")
            return self._pool

    def close(self) -> None:
        with self._pool_lock:
            self._closed = True
            pool = self._pool
            self._pool = None
        self.http.close()
        if pool is not None:
            with contextlib.suppress(Exception):
                pool.shutdown(wait=False, cancel_futures=True)

    def search_fragrantica_candidates(
        self,
        query: str,
        *,
        brand_hint: str = "",
        parfumo_url: str = "",
        catalog_only: bool = False,
    ) -> list[CandidateLink]:
        return search_fragrantica_candidates(
            self.http,
            query,
            brand_hint=brand_hint,
            parfumo_url=parfumo_url,
            catalog_only=catalog_only,
        )

    def search_perfumehub_candidates(
        self,
        query: str,
        *,
        fallback_queries: tuple[str, ...] = (),
    ) -> list[CandidateLink]:
        return search_perfumehub_candidates(self.http, query, fallback_queries=fallback_queries)

    def search_parfumo_candidates(self, query: str) -> list[CandidateLink]:
        return search_parfumo_candidates(self.http, query)

    def fetch_scento(self, query: str, *, fallback_query: str = "") -> ScentoData | None:
        return fetch_scento(self.http, query, fallback_query=fallback_query)

    def download_bottle_image(self, image_url: str) -> str:
        return self.http.download_bottle_image(image_url, self.images_dir)

    def _validate_manual_urls(
        self,
        manual_url: str | None,
        manual_parfumo_url: str | None,
        manual_perfumehub_url: str | None,
        outcome: EnrichmentOutcome,
    ) -> tuple[bool, str | None, str, str, str]:
        """Waliduje ręczne linki. Zwraca (czy_ok, manual_source, normalized_manual, normalized_parfumo_extra, normalized_perfumehub_extra)."""
        manual_source: str | None = None
        normalized_manual = ""
        if manual_url:
            manual_source, normalized_manual = classify_supported_url(manual_url)
            if manual_source is None:
                msg = (
                    "Nieobsługiwany lub nieprawidłowy adres URL. "
                    "Wklej link z fragrantica.pl, fragrantica.com, parfumo.com, scento.com lub perfumehub.pl."
                )
                outcome.warnings.append(msg)
                outcome.perfume.enrichment_error = msg
                return False, None, "", "", ""

        normalized_parfumo_extra = ""
        if manual_parfumo_url:
            psrc, pnorm = classify_supported_url(manual_parfumo_url)
            if psrc == "parfumo":
                normalized_parfumo_extra = pnorm
            else:
                outcome.warnings.append(
                    "Pominięto nieprawidłowy link Parfumo (wymagana domena parfumo.com, parfumo.net lub parfumo.de)."
                )

        normalized_perfumehub_extra = ""
        if manual_perfumehub_url:
            phsrc, phnorm = classify_supported_url(manual_perfumehub_url)
            if phsrc == "perfumehub":
                normalized_perfumehub_extra = phnorm
            else:
                outcome.warnings.append("Pominięto nieprawidłowy link PerfumeHub (wymagana domena perfumehub.pl).")

        return True, manual_source, normalized_manual, normalized_parfumo_extra, normalized_perfumehub_extra

    @staticmethod
    def _is_same_fragrantica_perfume(perfume: Perfume, new_url: str) -> bool:
        existing_frag = {perfume.fragrantica_url.strip(), perfume.fragrantica_en_url.strip()}
        existing_ids = {_fragrantica_id(u) for u in existing_frag if _fragrantica_id(u)}
        new_id = _fragrantica_id(new_url)
        return (new_url in existing_frag) or (bool(new_id) and new_id in existing_ids)

    def _fetch_fragrantica_step(
        self,
        *,
        query: str,
        brand_hint: str,
        parfumo_url: str,
        existing_frag_url: str,
        existing_frag_en_url: str,
        manual_source: str | None,
        normalized_manual: str,
        force_search: bool,
        catalog_only: bool,
        is_same_fn: Callable[[str], bool],
        notify: Callable[[str], None],
    ) -> _FragranticaStepResult:
        res_step = _FragranticaStepResult()
        if manual_source == "fragrantica":
            res_step.frag_url = normalized_manual
            if not is_same_fn(res_step.frag_url):
                res_step.should_clear_after_valid_fetch = True
        elif not force_search and (existing_frag_url or existing_frag_en_url):
            pl_open = bool(existing_frag_url) and self.http.breaker.is_open("fragrantica.pl")[0]
            res_step.frag_url = (existing_frag_en_url or existing_frag_url) if pl_open else (existing_frag_url or existing_frag_en_url)
        else:
            notify(f"Szukam w Fragrantica: {query}...")
            frag_cands = self.search_fragrantica_candidates(
                query,
                brand_hint=brand_hint,
                parfumo_url=parfumo_url,
                catalog_only=catalog_only,
            )
            if frag_cands and frag_cands[0].score >= 0.42:
                res_step.frag_url = frag_cands[0].url
                if force_search and not is_same_fn(res_step.frag_url):
                    res_step.should_clear_after_valid_fetch = True

        if not res_step.frag_url:
            return res_step

        notify("Pobieram parametry z Fragrantica...")

        def _try_fetch(url: str) -> tuple[FragranticaData | None, str, str, str]:
            res = self.http.get(url, headers=DEFAULT_HEADERS)
            if res.cancelled:
                return None, "", "", ""
            if res.ok and len(res.text) > 1500:
                parsed = parse_fragrantica_html(res.text, url)
                if is_valid_fragrantica_page(parsed, res.text):
                    return parsed, "", "", ""
                self.http.breaker.record_transient_failure(
                    url,
                    "strona blokady / niekompletna odpowiedź",
                    status_code=200,
                )
                return None, "strona blokady / niekompletna odpowiedź", "strona blokady", ""
            msg = res.blocked_reason or (f"HTTP {res.status_code}" if res.status_code else res.error)
            return None, msg, res.blocked_reason, res.error

        actual_url = res_step.frag_url
        fdata: FragranticaData | None = None
        reason = ""
        blocked_reason = ""
        net_err = ""

        if _is_fragrantica_pl(res_step.frag_url):
            fdata, reason, blocked_reason, net_err = _try_fetch(res_step.frag_url)
            if fdata is None and not self.http.is_cancelled:
                from src.enrichment.fragrantica import to_fragrantica_com_url  # noqa: PLC0415

                en_fallback = ("" if res_step.should_clear_after_valid_fetch else existing_frag_en_url) or to_fragrantica_com_url(res_step.frag_url)
                if en_fallback and not self.http.breaker.is_open("fragrantica.com")[0]:
                    en_data, en_reason, en_blocked, en_err = _try_fetch(en_fallback)
                    if en_data is not None:
                        fdata = en_data
                        actual_url = en_fallback
                        reason = ""
                        blocked_reason = ""
                        net_err = ""
                        fdata.setdefault("fragrantica_url", res_step.frag_url)
                    elif not reason:
                        reason, blocked_reason, net_err = en_reason, en_blocked, en_err
        else:
            pl_candidate = to_fragrantica_pl_url(res_step.frag_url)
            pl_breaker_open, _pl_reason = self.http.breaker.is_open("fragrantica.pl")
            if pl_candidate and not pl_breaker_open:
                fdata, _, _, _ = _try_fetch(pl_candidate)
                if fdata is not None:
                    actual_url = pl_candidate
                    fdata.setdefault("fragrantica_en_url", res_step.frag_url)

            if fdata is None:
                fdata, reason, blocked_reason, net_err = _try_fetch(res_step.frag_url)
                if fdata is not None:
                    alt_pl = fdata.get("fragrantica_url", "")
                    if (
                        alt_pl
                        and _is_fragrantica_pl(alt_pl)
                        and alt_pl != pl_candidate
                        and not self.http.breaker.is_open("fragrantica.pl")[0]
                    ):
                        pl_data, _, _, _ = _try_fetch(alt_pl)
                        if pl_data is not None:
                            fdata = pl_data
                            actual_url = alt_pl
                            fdata.setdefault("fragrantica_en_url", res_step.frag_url)

        res_step.actual_url = actual_url
        res_step.data = fdata
        res_step.reason = reason
        res_step.blocked_reason = blocked_reason
        res_step.network_error = net_err
        return res_step

    def _commit_fragrantica_step(
        self,
        perfume: Perfume,
        step: _FragranticaStepResult,
        *,
        sources: list[str],
        fetched_now: list[str],
        outcome: EnrichmentOutcome,
        preserve_parfumo: bool = False,
        preserve_perfumehub: bool = False,
    ) -> None:
        if not step.frag_url:
            return
        if step.data is not None:
            if step.should_clear_after_valid_fetch:
                custom_cover = perfume.image_local_path if is_custom_cover_path(perfume.image_local_path) else ""
                perfume.clear_fragrantica_fields()
                if custom_cover:
                    perfume.image_local_path = custom_cover
                perfume.concentration = ""
                reset_other: list[str] = []
                if not preserve_parfumo and (perfume.parfumo_url or perfume.metrics.has_parfumo_metrics()):
                    perfume.clear_parfumo_fields()
                    sources[:] = [s for s in sources if s != "Parfumo"]
                    reset_other.append("Parfumo")
                    if "Parfumo" not in outcome.cleared_sources:
                        outcome.cleared_sources.append("Parfumo")
                if not preserve_perfumehub and (perfume.perfumehub_url or perfume.metrics.perfumehub_price_pln is not None or perfume.metrics.perfumehub_price_per_100ml is not None):
                    perfume.clear_perfumehub_fields()
                    sources[:] = [s for s in sources if s != "PerfumeHub"]
                    reset_other.append("PerfumeHub")
                    if "PerfumeHub" not in outcome.cleared_sources:
                        outcome.cleared_sources.append("PerfumeHub")
                sources[:] = [s for s in sources if not s.startswith("Fragrantica") and s != "Scento API"]
                if reset_other:
                    outcome.warnings.append(
                        f"Zmieniono zapach Fragrantica — zresetowano powiązane dane: {', '.join(reset_other)} (pobierz je ponownie dla nowego zapachu)."
                    )
            self._apply_fragrantica_data(perfume, step.data)
            is_pl_result = _is_fragrantica_pl(step.actual_url)
            src_lbl = "Fragrantica.pl" if is_pl_result else "Fragrantica.com"
            if is_pl_result:
                sources[:] = [s for s in sources if s != "Fragrantica.com"]
            if src_lbl not in sources:
                sources.append(src_lbl)
            fetched_now.append(src_lbl)
            return

        # Przy force_search na INNY zapach nie nadpisuj linku po błędzie HTTP (unika split-brain ze starymi nutami)
        if step.should_clear_after_valid_fetch:
            outcome.warnings.append(
                f"Nie udało się pobrać nowego wyniku Fragrantica ({step.reason or 'brak odpowiedzi'}); zachowano dotychczasowe dane."
            )
            return

        if _is_fragrantica_pl(step.frag_url):
            perfume.fragrantica_url = step.frag_url
        else:
            perfume.fragrantica_en_url = step.frag_url
        outcome.warnings.append(
            f"Zapisano link Fragrantica, ale strona chwilowo nie zwróciła danych ({step.reason or 'brak odpowiedzi'})."
        )

    def _fetch_parfumo_step(
        self,
        *,
        query: str,
        existing_parfumo_url: str,
        manual_source: str | None,
        normalized_manual: str,
        normalized_parfumo_extra: str,
        notify: Callable[[str], None],
    ) -> _ParfumoStepResult:
        step = _ParfumoStepResult(explicit=(manual_source == "parfumo" or bool(normalized_parfumo_extra)))
        breaker_open, breaker_reason = self.http.breaker.is_open("parfumo.com")

        if normalized_parfumo_extra:
            step.parfumo_url = normalized_parfumo_extra
        elif manual_source == "parfumo":
            step.parfumo_url = normalized_manual
        elif existing_parfumo_url:
            step.parfumo_url = existing_parfumo_url
        elif not breaker_open:
            notify("Sprawdzam Parfumo...")
            p_cands = self.search_parfumo_candidates(query)
            if p_cands and p_cands[0].score >= 0.45:
                step.parfumo_url = p_cands[0].url

        if not step.parfumo_url:
            if breaker_open:
                step.blocked_reason = breaker_reason
            return step

        if breaker_open and not step.explicit:
            _log.info("Pominięto zapytanie Parfumo (CircuitBreaker aktywny: %s)", breaker_reason)
            step.skipped_by_breaker = True
            step.blocked_reason = breaker_reason
            return step

        pres = self.http.get(step.parfumo_url, headers=DEFAULT_HEADERS, respect_breaker=not step.explicit)
        if pres.cancelled:
            return step
        if pres.ok and len(pres.text) > 1500:
            pdata = parse_parfumo_html(pres.text, step.parfumo_url)
            if is_valid_parfumo_page(pdata, pres.text):
                step.data = pdata
                return step
            if not step.explicit:
                self.http.breaker.record_transient_failure(
                    step.parfumo_url,
                    "strona blokady / brak danych oceny",
                    status_code=200,
                )
            step.block_msg = "strona blokady / brak danych oceny"
            step.blocked_reason = step.block_msg
        else:
            step.blocked_reason = pres.blocked_reason
            step.network_error = pres.error
            step.block_msg = (
                pres.blocked_reason or (f"HTTP {pres.status_code}" if pres.status_code else pres.error) or "HTTP 403"
            )
        return step

    def _commit_parfumo_step(
        self,
        perfume: Perfume,
        step: _ParfumoStepResult,
        *,
        sources: list[str],
        fetched_now: list[str],
        outcome: EnrichmentOutcome,
    ) -> None:
        if not step.parfumo_url:
            return
        perfume.parfumo_url = step.parfumo_url
        if step.skipped_by_breaker:
            return
        if step.data is not None:
            self._apply_parfumo_data(perfume, step.data)
            if "Parfumo" not in sources:
                sources.append("Parfumo")
            fetched_now.append("Parfumo")
            return
        if step.explicit:
            outcome.warnings.append(
                f"Parfumo zablokowało automatyczne pobieranie ({step.block_msg}). "
                "Link został zapisany — oceny możesz wpisać ręcznie w sekcji Parfumo."
            )

    def _enrich_scento(
        self,
        perfume: Perfume,
        query: str,
        *,
        manual_source: str | None,
        normalized_manual: str,
        sources: list[str],
        fetched_now: list[str],
        outcome: EnrichmentOutcome,
        notify: Callable[[str], None],
        block_reasons: list[str] | None = None,
        network_errors: list[str] | None = None,
        prefer_verified_only: bool = False,
    ) -> None:
        notify("Uzupełniam rodzinę i charakter z Scento API...")
        sdata: ScentoData | None = None
        if manual_source == "scento" and normalized_manual:
            perfume.scento_url = normalized_manual
            sdata, sc_blocked, sc_err = fetch_scento_by_url_ex(self.http, normalized_manual)
            if sc_blocked and block_reasons is not None:
                block_reasons.append(sc_blocked)
            if sc_err and network_errors is not None:
                network_errors.append(sc_err)
            if sdata is None:
                outcome.warnings.append("Zapisano link Scento, ale API nie zwróciło danych dla podanego adresu.")
                return
        else:
            url_failed = False
            if perfume.scento_url:
                sdata, sc_blocked, sc_err = fetch_scento_by_url_ex(self.http, perfume.scento_url)
                if sc_blocked or sc_err:
                    url_failed = True
                    if sc_blocked and block_reasons is not None:
                        block_reasons.append(sc_blocked)
                    if sc_err and network_errors is not None:
                        network_errors.append(sc_err)
            if sdata is None and not url_failed and query and not self.http.is_cancelled:
                verified_query = ""
                if perfume.brand and perfume.official_name:
                    verified_query = (
                        perfume.official_name
                        if perfume.brand.lower() in perfume.official_name.lower()
                        else f"{perfume.brand} {perfume.official_name}"
                    )
                if verified_query:
                    primary_q = verified_query
                    fb_q = "" if prefer_verified_only else (query if query.casefold() != verified_query.casefold() else "")
                else:
                    primary_q = query
                    fb_q = ""
                sdata, sc_blocked, sc_err = fetch_scento_ex(self.http, primary_q, fallback_query=fb_q)
                if sc_blocked and block_reasons is not None:
                    block_reasons.append(sc_blocked)
                if sc_err and network_errors is not None:
                    network_errors.append(sc_err)
            if not sdata:
                return

        self._apply_scento_data(perfume, sdata)
        if "Scento API" not in sources:
            sources.append("Scento API")
        fetched_now.append("Scento API")

    def _fetch_perfumehub_step(
        self,
        *,
        query: str,
        existing_ph_url: str,
        brand: str,
        official_name: str,
        parfumo_url: str,
        manual_source: str | None,
        normalized_manual: str,
        normalized_perfumehub_extra: str,
        notify: Callable[[str], None],
    ) -> _PerfumeHubStepResult:
        step = _PerfumeHubStepResult(explicit=(manual_source == "perfumehub" or bool(normalized_perfumehub_extra)))
        if normalized_perfumehub_extra:
            step.ph_url = normalized_perfumehub_extra
        elif manual_source == "perfumehub":
            step.ph_url = normalized_manual
        elif existing_ph_url:
            step.ph_url = existing_ph_url
        elif manual_source is None:
            notify(f"Szukam cen w PerfumeHub.pl: {query}...")
            fallbacks: list[str] = []
            if brand and official_name:
                verified = official_name if brand.lower() in official_name.lower() else f"{brand} {official_name}"
                fallbacks.append(verified)
            if pf_q := query_from_parfumo_url(parfumo_url):
                fallbacks.append(pf_q)
            ph_cands = self.search_perfumehub_candidates(query, fallback_queries=tuple(fallbacks))
            if ph_cands and ph_cands[0].score >= 0.50:
                step.ph_url = ph_cands[0].url

        if not step.ph_url:
            return step

        notify("Pobieram ceny z PerfumeHub.pl...")
        res = self.http.get(step.ph_url, headers=DEFAULT_HEADERS, respect_breaker=not step.explicit)
        if res.cancelled:
            return step
        if res.ok and len(res.text) > 500:
            ph_data = parse_perfumehub_html(res.text, step.ph_url)
            if is_valid_perfumehub_page(ph_data):
                step.data = ph_data
                return step
            step.reason = "nie znaleziono cen na stronie"
        else:
            step.blocked_reason = res.blocked_reason
            step.network_error = res.error
            step.reason = (
                res.blocked_reason or (f"HTTP {res.status_code}" if res.status_code else res.error) or "brak odpowiedzi"
            )
        return step

    def _commit_perfumehub_step(
        self,
        perfume: Perfume,
        step: _PerfumeHubStepResult,
        *,
        sources: list[str],
        fetched_now: list[str],
        outcome: EnrichmentOutcome,
    ) -> None:
        if not step.ph_url:
            return
        perfume.perfumehub_url = step.ph_url
        if step.data is not None:
            self._apply_perfumehub_data(perfume, step.data)
            if "PerfumeHub" not in sources:
                sources.append("PerfumeHub")
            fetched_now.append("PerfumeHub")
            return
        if step.explicit:
            outcome.warnings.append(f"Zapisano link PerfumeHub, ale nie udało się pobrać cen ({step.reason}).")

    @staticmethod
    def _recover_embedded_urls(perfume: Perfume, *, manual_source: str | None, force_search: bool) -> None:
        if manual_source is not None or not perfume.raw_input:
            return
        embedded = extract_supported_urls_from_text(perfume.raw_input)
        if embedded.get("parfumo_url") and not perfume.parfumo_url:
            perfume.parfumo_url = embedded["parfumo_url"]
        if embedded.get("fragrantica_url") and not perfume.fragrantica_url and not force_search:
            perfume.fragrantica_url = embedded["fragrantica_url"]
        if embedded.get("fragrantica_en_url") and not perfume.fragrantica_en_url and not force_search:
            perfume.fragrantica_en_url = embedded["fragrantica_en_url"]
        if embedded.get("perfumehub_url") and not perfume.perfumehub_url:
            perfume.perfumehub_url = embedded["perfumehub_url"]
        if embedded.get("scento_url") and not perfume.scento_url:
            perfume.scento_url = embedded["scento_url"]

    @staticmethod
    def _plan_active_sources(
        perfume: Perfume,
        sources: list[str],
        *,
        manual_source: str | None,
        normalized_parfumo_extra: str,
        normalized_perfumehub_extra: str,
        force_search: bool,
        perfumehub_only: bool,
        only_source: str | None = None,
        skip_existing_sources: bool,
    ) -> tuple[bool, bool, bool, bool]:
        effective_only = "perfumehub" if perfumehub_only else (only_source or "").strip().lower()
        if effective_only == "perfumehub":
            return False, False, False, True
        if effective_only == "fragrantica":
            return True, False, False, False
        if effective_only == "parfumo":
            return False, True, False, False

        run_fragrantica = manual_source not in ("parfumo", "scento", "perfumehub")
        run_parfumo = manual_source in (None, "parfumo") or bool(normalized_parfumo_extra)
        run_scento = manual_source not in ("parfumo", "perfumehub")
        run_perfumehub = manual_source in (None, "perfumehub") or bool(normalized_perfumehub_extra)
        if skip_existing_sources and manual_source is None and not force_search:
            if (
                run_fragrantica
                and (perfume.fragrantica_url or perfume.fragrantica_en_url)
                and any(s.casefold().startswith("fragrantica") for s in sources)
            ):
                run_fragrantica = False
            if (
                run_parfumo
                and perfume.parfumo_url
                and (perfume.metrics.parfumo_scent is not None or perfume.metrics.parfumo_longevity is not None)
            ):
                run_parfumo = False
            if run_scento and "Scento API" in sources:
                run_scento = False
            if (
                run_perfumehub
                and perfume.perfumehub_url
                and (
                    perfume.metrics.perfumehub_price_pln is not None
                    or perfume.metrics.perfumehub_price_per_100ml is not None
                )
            ):
                run_perfumehub = False
        return run_fragrantica, run_parfumo, run_scento, run_perfumehub

    @staticmethod
    def _finalize_outcome(
        perfume: Perfume,
        outcome: EnrichmentOutcome,
        *,
        sources: list[str],
        fetched_now: list[str],
        perfumehub_only: bool,
        only_source: str | None = None,
        skip_existing_sources: bool,
        attempted_any: bool,
        block_reasons: list[str],
        network_errors: list[str],
    ) -> EnrichmentOutcome:
        perfume.enrichment_sources = sources
        effective_only = "perfumehub" if perfumehub_only else (only_source or "").strip().lower()
        if effective_only in ("perfumehub", "fragrantica", "parfumo"):
            if effective_only == "perfumehub":
                got_source = "PerfumeHub" in fetched_now
                portal_label = "PerfumeHub.pl"
                not_found_msg = "Nie znaleziono cen na PerfumeHub.pl"
            elif effective_only == "fragrantica":
                got_source = any(s.startswith("Fragrantica") for s in fetched_now)
                portal_label = "Fragrantica"
                not_found_msg = "Nie znaleziono zapachu na Fragrantica"
            else:
                got_source = "Parfumo" in fetched_now
                portal_label = "Parfumo"
                not_found_msg = "Nie znaleziono zapachu na Parfumo"

            if got_source:
                if perfume.enrichment_status in ("", "pending", "fetching", "not_found", "error"):
                    perfume.enrichment_status = "done" if sources else "partial"
                perfume.enrichment_error = "; ".join(outcome.warnings)
                outcome.success = True
            else:
                if perfume.enrichment_status == "fetching":
                    perfume.enrichment_status = (
                        "done" if sources else ("partial" if perfume.primary_link else "pending")
                    )
                if outcome.warnings:
                    perfume.enrichment_error = "; ".join(outcome.warnings)
                elif block_reasons:
                    perfume.enrichment_error = f"{portal_label} zablokował zapytanie: {block_reasons[0]}"
                elif network_errors:
                    perfume.enrichment_error = f"Błąd połączenia z {portal_label}: {network_errors[0]}"
                else:
                    perfume.enrichment_error = not_found_msg
                outcome.success = False
        elif sources:
            perfume.enrichment_status = "done"
            perfume.enrichment_error = "; ".join(outcome.warnings)
            # W trybie skip_existing_sources raportuj success=False, jeśli próbowano pobrać brakujące źródła i 0 się udało
            outcome.success = (not skip_existing_sources) or (not attempted_any) or bool(fetched_now)
        elif perfume.primary_link:
            perfume.enrichment_status = "partial"
            perfume.enrichment_error = "; ".join(outcome.warnings)
            outcome.success = True
        else:
            if network_errors:
                perfume.enrichment_status = "error"
                perfume.enrichment_error = (
                    f"Błąd sieci podczas pobierania danych ({network_errors[0]}). "
                    "Sprawdź połączenie z internetem i spróbuj ponownie."
                )
            elif block_reasons:
                perfume.enrichment_status = "error"
                perfume.enrichment_error = (
                    f"Źródła tymczasowo zablokowały automatyczne zapytania ({block_reasons[0]}). "
                    "Odczekaj chwilę, użyj mostka Parfumo lub dodaj link ręcznie."
                )
            else:
                perfume.enrichment_status = "not_found"
                perfume.enrichment_error = (
                    "Nie znaleziono zapachu w Fragrantica ani Scento. "
                    "Użyj „Linki / Szukaj”, aby wybrać kandydata z listy lub wkleić link ręcznie."
                )
            outcome.success = False

        outcome.sources_used = sources
        outcome.fetched_sources = fetched_now
        return outcome

    def _run_parallel_phase1(
        self,
        tasks: list[tuple[str, Callable[[], object]]],
        network_errors: list[str],
    ) -> dict[str, object]:
        """Uruchamia niezależne zapytania Fazy 1 na reużywalnej puli wątków z izolacją wyjątków per źródło."""
        step_results: dict[str, object] = {}
        if not tasks:
            return step_results
        pool = self._get_pool() if len(tasks) >= 2 else None
        if pool is not None:
            futs = {}
            with self._pool_lock:
                if self._pool is pool:
                    for key, fn in tasks:
                        try:
                            futs[key] = pool.submit(fn)
                        except RuntimeError:
                            break
            for key, fut in futs.items():
                try:
                    step_results[key] = fut.result()
                except CancelledError:
                    continue
                except Exception as exc:  # noqa: BLE001 — izolacja pojedynczego źródła
                    _log.warning("Błąd kroku wzbogacania '%s': %s", key, exc)
                    network_errors.append(str(exc))
        else:
            for key, fn in tasks:
                try:
                    step_results[key] = fn()
                except Exception as exc:  # noqa: BLE001 — izolacja pojedynczego źródła
                    _log.warning("Błąd kroku wzbogacania '%s': %s", key, exc)
                    network_errors.append(str(exc))
        return step_results

    def _maybe_download_image(
        self,
        perfume: Perfume,
        *,
        perfumehub_only: bool,
        skip_existing_sources: bool,
        manual_source: str | None,
        notify: Callable[[str], None],
    ) -> None:
        if not perfume.image_url or perfumehub_only:
            return
        # Nigdy nie nadpisuj ręcznie wklejonej / wybranej okładki użytkownika (`bottle_custom_*`)
        if is_custom_cover_path(perfume.image_local_path) and Path(perfume.image_local_path).exists():
            return
        if (
            skip_existing_sources
            and manual_source is None
            and perfume.image_local_path
            and Path(perfume.image_local_path).exists()
        ):
            return
        notify("Pobieram zdjęcie flakonu...")
        local_img = self.download_bottle_image(perfume.image_url)
        if local_img:
            perfume.image_local_path = local_img

    def enrich_perfume(
        self,
        perfume: Perfume,
        *,
        manual_url: str | None = None,
        manual_parfumo_url: str | None = None,
        manual_perfumehub_url: str | None = None,
        force_search: bool = False,
        perfumehub_only: bool = False,
        only_source: str | None = None,
        skip_existing_sources: bool = False,
        progress_cb: Callable[[str], None] | None = None,
    ) -> EnrichmentOutcome:
        """Wyszukuje linki i równolegle uzupełnia dostępne cechy, nuty, akordy, parametry i ceny PerfumeHub."""
        query = perfume.name.strip() or perfume.official_name.strip() or perfume.raw_input.strip()
        outcome = EnrichmentOutcome(perfume=perfume)
        sources: list[str] = list(perfume.enrichment_sources)
        fetched_now: list[str] = []
        block_reasons: list[str] = []
        network_errors: list[str] = []

        def _notify(msg: str) -> None:
            if progress_cb:
                progress_cb(msg)

        ok, manual_source, normalized_manual, normalized_parfumo_extra, normalized_perfumehub_extra = (
            self._validate_manual_urls(manual_url, manual_parfumo_url, manual_perfumehub_url, outcome)
        )
        if not ok:
            return outcome

        self._recover_embedded_urls(perfume, manual_source=manual_source, force_search=force_search)

        has_any_url = bool(
            manual_source
            or normalized_parfumo_extra
            or normalized_perfumehub_extra
            or perfume.fragrantica_url
            or perfume.fragrantica_en_url
            or perfume.parfumo_url
            or perfume.scento_url
            or perfume.perfumehub_url
        )
        if not query and not has_any_url:
            perfume.enrichment_status = "not_found"
            perfume.enrichment_error = "Brak nazwy zapachu oraz linków do pobrania danych."
            outcome.warnings.append(perfume.enrichment_error)
            outcome.sources_used = sources
            outcome.success = False
            return outcome

        run_fragrantica, run_parfumo, run_scento, run_perfumehub = self._plan_active_sources(
            perfume,
            sources,
            manual_source=manual_source,
            normalized_parfumo_extra=normalized_parfumo_extra,
            normalized_perfumehub_extra=normalized_perfumehub_extra,
            force_search=force_search,
            perfumehub_only=perfumehub_only,
            only_source=only_source,
            skip_existing_sources=skip_existing_sources,
        )

        # Czyszczenie pól dla ręcznej zmiany linku Fragrantica odbywa się dopiero w _commit_fragrantica_step
        # po poprawnym pobraniu nowej strony (zapobiega utracie danych przy błędzie 403/429/timeout/anulowaniu).

        # Faza 1: niezależne domeny (Fragrantica, Parfumo, PerfumeHub) pobierane równolegle bez mutacji `perfume`
        frag_snap = (perfume.brand, perfume.parfumo_url, perfume.fragrantica_url, perfume.fragrantica_en_url)
        ph_snap = (perfume.perfumehub_url, perfume.brand, perfume.official_name, perfume.parfumo_url)
        parf_snap = perfume.parfumo_url

        def _same_frag_fn(u: str) -> bool:
            return self._is_same_fragrantica_perfume(perfume, u)

        tasks: list[tuple[str, Callable[[], object]]] = []
        if run_fragrantica:
            tasks.append(
                (
                    "frag",
                    lambda: self._fetch_fragrantica_step(
                        query=query,
                        brand_hint=frag_snap[0],
                        parfumo_url=frag_snap[1],
                        existing_frag_url=frag_snap[2],
                        existing_frag_en_url=frag_snap[3],
                        manual_source=manual_source,
                        normalized_manual=normalized_manual,
                        force_search=force_search,
                        catalog_only=False,
                        is_same_fn=_same_frag_fn,
                        notify=_notify,
                    ),
                )
            )
        if run_parfumo:
            tasks.append(
                (
                    "parf",
                    lambda: self._fetch_parfumo_step(
                        query=query,
                        existing_parfumo_url=parf_snap,
                        manual_source=manual_source,
                        normalized_manual=normalized_manual,
                        normalized_parfumo_extra=normalized_parfumo_extra,
                        notify=_notify,
                    ),
                )
            )
        if run_perfumehub:
            tasks.append(
                (
                    "ph",
                    lambda: self._fetch_perfumehub_step(
                        query=query,
                        existing_ph_url=ph_snap[0],
                        brand=ph_snap[1],
                        official_name=ph_snap[2],
                        parfumo_url=ph_snap[3],
                        manual_source=manual_source,
                        normalized_manual=normalized_manual,
                        normalized_perfumehub_extra=normalized_perfumehub_extra,
                        notify=_notify,
                    ),
                )
            )

        step_results = self._run_parallel_phase1(tasks, network_errors)

        frag_step: _FragranticaStepResult | None = step_results.get("frag")  # type: ignore[assignment]
        parf_step: _ParfumoStepResult | None = step_results.get("parf")  # type: ignore[assignment]
        ph_step: _PerfumeHubStepResult | None = step_results.get("ph")  # type: ignore[assignment]

        brand_before_ph = perfume.brand
        if frag_step is not None:
            if frag_step.blocked_reason:
                block_reasons.append(frag_step.blocked_reason)
            if frag_step.network_error:
                network_errors.append(frag_step.network_error)
            self._commit_fragrantica_step(
                perfume,
                frag_step,
                sources=sources,
                fetched_now=fetched_now,
                outcome=outcome,
                preserve_parfumo=bool(manual_parfumo_url),
                preserve_perfumehub=bool(manual_perfumehub_url),
            )
            brand_before_ph = perfume.brand

        if parf_step is not None:
            if parf_step.blocked_reason:
                block_reasons.append(parf_step.blocked_reason)
            if parf_step.network_error:
                network_errors.append(parf_step.network_error)
            self._commit_parfumo_step(perfume, parf_step, sources=sources, fetched_now=fetched_now, outcome=outcome)

        if ph_step is not None:
            if ph_step.blocked_reason:
                block_reasons.append(ph_step.blocked_reason)
            if ph_step.network_error:
                network_errors.append(ph_step.network_error)
            self._commit_perfumehub_step(perfume, ph_step, sources=sources, fetched_now=fetched_now, outcome=outcome)

        if self.http.is_cancelled:
            perfume.enrichment_sources = sources
            outcome.sources_used = sources
            outcome.fetched_sources = fetched_now
            return outcome

        # Faza 2: Scento korzysta ze zweryfikowanej marki/nazwy z Fazy 1 (oraz własnego scento_url)
        if run_scento:
            self._enrich_scento(
                perfume,
                query,
                manual_source=manual_source,
                normalized_manual=normalized_manual,
                sources=sources,
                fetched_now=fetched_now,
                outcome=outcome,
                notify=_notify,
                block_reasons=block_reasons,
                network_errors=network_errors,
                prefer_verified_only=bool(frag_step is not None and frag_step.should_clear_after_valid_fetch),
            )

        if self.http.is_cancelled:
            perfume.enrichment_sources = sources
            outcome.sources_used = sources
            outcome.fetched_sources = fetched_now
            return outcome

        # Synergia: gdy Fragrantica wcześniej nie znalazła zapachu (bez błędu sieci/blokady), a PerfumeHub ustalił markę -> szybki katalog marki
        if (
            run_fragrantica
            and manual_source is None
            and not (perfume.fragrantica_url or perfume.fragrantica_en_url)
            and perfume.brand
            and perfume.brand.casefold() != brand_before_ph.casefold()
            and not (frag_step is not None and (frag_step.blocked_reason or frag_step.network_error))
        ):
            retry_step = self._fetch_fragrantica_step(
                query=query,
                brand_hint=perfume.brand,
                parfumo_url=perfume.parfumo_url,
                existing_frag_url="",
                existing_frag_en_url="",
                manual_source=None,
                normalized_manual="",
                force_search=False,
                catalog_only=True,
                is_same_fn=_same_frag_fn,
                notify=_notify,
            )
            if retry_step.blocked_reason:
                block_reasons.append(retry_step.blocked_reason)
            if retry_step.network_error:
                network_errors.append(retry_step.network_error)
            self._commit_fragrantica_step(
                perfume, retry_step, sources=sources, fetched_now=fetched_now, outcome=outcome
            )

        if self.http.is_cancelled:
            perfume.enrichment_sources = sources
            outcome.sources_used = sources
            outcome.fetched_sources = fetched_now
            return outcome

        self._maybe_download_image(
            perfume,
            perfumehub_only=perfumehub_only or only_source == "perfumehub",
            skip_existing_sources=skip_existing_sources,
            manual_source=manual_source,
            notify=_notify,
        )

        attempted_any = run_fragrantica or run_parfumo or run_scento or run_perfumehub
        return self._finalize_outcome(
            perfume,
            outcome,
            sources=sources,
            fetched_now=fetched_now,
            perfumehub_only=perfumehub_only,
            only_source=only_source,
            skip_existing_sources=skip_existing_sources,
            attempted_any=attempted_any,
            block_reasons=block_reasons,
            network_errors=network_errors,
        )

    @staticmethod
    def _apply_fragrantica_data(p: Perfume, d: FragranticaData) -> None:
        if d.get("fragrantica_url"):
            p.fragrantica_url = d["fragrantica_url"]
        if d.get("fragrantica_en_url"):
            p.fragrantica_en_url = d["fragrantica_en_url"]
        if d.get("brand"):
            p.brand = d["brand"]
        if d.get("official_name"):
            p.official_name = d["official_name"]
        if d.get("release_year"):
            p.release_year = d["release_year"]
        if d.get("gender"):
            p.gender = d["gender"]
        if d.get("perfumer"):
            p.perfumer = d["perfumer"]
        if d.get("description"):
            p.description = d["description"]
        if d.get("image_url"):
            p.image_url = d["image_url"]
        if d.get("accords"):
            p.accords = d["accords"]
        if d.get("notes") and d["notes"].has_any():
            p.notes = d["notes"]
        if d.get("similar_perfumes"):
            p.similar_perfumes = d["similar_perfumes"]

        if d.get("fragrantica_rating") is not None:
            p.metrics.fragrantica_rating = d["fragrantica_rating"]
        if d.get("fragrantica_votes"):
            p.metrics.fragrantica_votes = d["fragrantica_votes"]

        vs = d.get("vote_stats") or {}
        if vs.get("gender_votes"):
            p.metrics.gender_votes = vs["gender_votes"]
            label = gender_label_from_votes(vs["gender_votes"])
            if label:
                p.gender = label
        if vs.get("seasons"):
            p.metrics.seasons = vs["seasons"]
        if vs.get("time_of_day"):
            p.metrics.time_of_day = vs["time_of_day"]
        if vs.get("longevity_score_5") is not None:
            p.metrics.longevity_score_5 = vs["longevity_score_5"]
        if vs.get("sillage_score_5") is not None:
            p.metrics.sillage_score_5 = vs["sillage_score_5"]

    @staticmethod
    def _apply_parfumo_data(p: Perfume, d: ParfumoData) -> None:
        if d.get("parfumo_url"):
            p.parfumo_url = d["parfumo_url"]
        if d.get("concentration") and not p.concentration:
            p.concentration = d["concentration"]
        if d.get("perfumer") and not p.perfumer:
            p.perfumer = d["perfumer"]
        if d.get("image_url") and not p.image_url:
            p.image_url = d["image_url"]
        if d.get("notes") and d["notes"].has_any() and not p.notes.has_any():
            p.notes = d["notes"]

        for attr in PARFUMO_METRIC_ATTRS:
            val = d.get(attr)  # type: ignore[literal-required]
            if val is not None:
                setattr(p.metrics, attr, val)

    @staticmethod
    def _apply_scento_data(p: Perfume, d: ScentoData) -> None:
        if d.get("scento_url"):
            p.scento_url = d["scento_url"]
        if d.get("brand") and not p.brand:
            p.brand = d["brand"]
        if d.get("official_name") and not p.official_name:
            p.official_name = d["official_name"]
        if d.get("release_year") and not p.release_year:
            p.release_year = d["release_year"]
        if d.get("perfumer") and not p.perfumer:
            p.perfumer = d["perfumer"]
        if d.get("concentration") and not p.concentration:
            p.concentration = d["concentration"]
        if d.get("family"):
            p.family = d["family"]
        if d.get("subfamily"):
            p.subfamily = d["subfamily"]
        if d.get("character") and not p.description:
            p.description = d["character"]
        if d.get("character_words"):
            p.character_words = d["character_words"]
        if d.get("signature_materials"):
            p.signature_materials = d["signature_materials"]
        if d.get("notes") and d["notes"].has_any() and not p.notes.has_any():
            p.notes = d["notes"]

        if not p.metrics.seasons and d.get("wears_seasons"):
            p.metrics.seasons = {
                s: (85.0 if s in d["wears_seasons"] else 20.0)
                for s in ("winter", "spring", "summer", "autumn")
            }
        if not p.metrics.time_of_day and d.get("wears_hours"):
            hours = d["wears_hours"]
            p.metrics.time_of_day = {
                "day": 85.0 if "day" in hours else 25.0,
                "night": 85.0 if ("evening" in hours or "night" in hours) else 25.0,
            }

    @staticmethod
    def _apply_perfumehub_data(p: Perfume, d: PerfumeHubData) -> None:
        if d.url:
            p.perfumehub_url = d.url
        if d.brand and not p.brand:
            p.brand = d.brand
        p.metrics.perfumehub_price_pln = d.price_pln
        p.metrics.perfumehub_volume_ml = d.volume_ml
        p.metrics.perfumehub_price_per_100ml = d.price_per_100ml
        p.metrics.perfumehub_best_per_100ml = d.best_per_100ml
        p.metrics.perfumehub_offer_count = d.offer_count
        p.metrics.perfumehub_variant_label = d.variant_label
        p.metrics.perfumehub_variants = [v.to_dict() for v in d.variants]
