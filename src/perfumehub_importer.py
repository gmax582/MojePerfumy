"""Masowy importer ofert z listingu PerfumeHub.pl (np. /marki/..., /search?...) z filtrem pełnych flakonów."""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urljoin

from src.discovery import parse_perfumehub_decant_candidates
from src.enrichment._common import make_soup
from src.enrichment.http_client import DEFAULT_HEADERS, HttpClient
from src.enrichment.perfumehub import (
    PerfumeHubData,
    PerfumeHubVariant,
    _is_perfumehub_url,
    parse_perfumehub_html_with_variants,
)
from src.models import PerformanceMetrics, Perfume
from src.text_utils import strip_diacritics
from src.url_utils import safe_urlparse

_DAMAGED_RE = re.compile(r"\b(?:uszk\.?|uszkodz\w*|damaged|bez\s+korka|ubytek)\b", re.IGNORECASE)
_PAGE_PARAM_RE = re.compile(r"[?&]page=(\d+)", re.IGNORECASE)

_CONC_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\belixir\b", re.IGNORECASE), "Elixir"),
    (re.compile(r"\bekstrakt\s+perfum\b|\bextrait\s+de\s+parfum\b|\bextrait\b", re.IGNORECASE), "Extrait"),
    (re.compile(r"\bwoda\s+perfumowana\b|\beau\s+de\s+parfum\b|\bedp\b", re.IGNORECASE), "EDP"),
    (re.compile(r"\bwoda\s+toaletowa\b|\beau\s+de\s+toilette\b|\bedt\b", re.IGNORECASE), "EDT"),
    (re.compile(r"\bwoda\s+kolo[nń]ska\b|\beau\s+de\s+cologne\b|\bedc\b", re.IGNORECASE), "EDC"),
    (re.compile(r"\bolejek\s+perfumowany\b|\bperfume\s+oil\b|\battar\b", re.IGNORECASE), "Olejek"),
    (re.compile(r"\bperfumy\b|\bpure\s+parfum\b|\bparfum\b", re.IGNORECASE), "Parfum"),
)

_PH_TITLE_CUT_RE = re.compile(
    r"\b(?:woda\s+perfumowana|woda\s+toaletowa|woda\s+kolo[nń]ska|woda\s+po\s+goleniu|"
    r"ekstrakt\s+perfum|extrait\s+de\s+parfum|eau\s+de\s+parfum|eau\s+de\s+toilette|eau\s+de\s+cologne|"
    r"olejek\s+perfumowany|perfume\s+oil|mgie[lł]ka(?:\s+do\s+cia[lł]a)?|perfumy|"
    r"dla\s+kobiet(?:\s+i\s+m[eę][zż]czyzn)?|dla\s+m[eę][zż]czyzn|unisex|"
    r"tester|zestaw|odlewka|pr[oó]bka|wk[lł]ad|refill|uszkodz\w*|uszk\.?)\b.*$",
    re.IGNORECASE,
)
_TRAILING_VOL_RE = re.compile(r"\s+\d+(?:[.,]\d+)?\s*(?:ml|fl\.?\s*oz\.?|oz)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class PerfumeHubListingFilter:
    """Kryteria filtrowania pełnych flakonów podczas importu z linku PerfumeHub.pl."""

    min_bottle_ml: float = 50.0
    min_price_per_100ml: float | None = None
    max_price_per_100ml: float | None = None
    include_testers: bool = False
    include_refills: bool = False
    include_sets: bool = False
    include_damaged: bool = False
    max_pages: int = 10
    max_items: int = 0  # 0 = bez limitu (wszystkie z linku)


@dataclass(frozen=True)
class PerfumeHubImportedOffer:
    """Pojedynczy produkt ze strony PerfumeHub.pl spełniający kryteria pełnego flakonu."""

    url: str
    display_name: str
    brand: str
    concentration: str
    gender_label: str
    best_variant: PerfumeHubVariant
    matching_variants: list[PerfumeHubVariant]
    ph_data: PerfumeHubData


@dataclass
class PerfumeHubScanSummary:
    """Zbiorczy wynik skanowania listingu PerfumeHub.pl."""

    listing_url: str
    listing_count: int = 0
    scanned_total: int = 0
    matched: list[PerfumeHubImportedOffer] = field(default_factory=list)
    skipped_size_or_kind: int = 0
    skipped_no_offers: int = 0
    failed: int = 0
    warning: str = ""
    cancelled: bool = False


def is_valid_perfumehub_listing_url(url: str) -> bool:
    """Sprawdza, czy adres jest bezpiecznym linkiem HTTP(S) do strony listingu PerfumeHub.pl."""
    clean = (url or "").strip()
    if not clean or not _is_perfumehub_url(clean):
        return False
    path = safe_urlparse(clean).path.lower()
    return bool(path and path != "/")


def extract_next_page_url(html: str, current_url: str) -> str | None:
    """Wykrywa kolejny adres paginacji (`rel=next` lub `.pagination`) na PerfumeHub.pl."""
    if not html or not html.strip():
        return None
    soup = make_soup(html)
    rel_next = soup.select_one('a[rel="next"][href], link[rel="next"][href]')
    if rel_next and rel_next.get("href"):
        nxt = urljoin(current_url, str(rel_next.get("href") or "").strip()).split("#")[0]
        if _is_perfumehub_url(nxt) and nxt != current_url:
            return nxt

    cur_parsed = safe_urlparse(current_url)
    cur_page_raw = (parse_qs(cur_parsed.query).get("page") or ["1"])[0]
    try:
        cur_page = max(1, int(cur_page_raw))
    except ValueError:
        cur_page = 1

    target_page = cur_page + 1
    for a in soup.select(".pagination a[href]"):
        raw_href = str(a.get("href") or "").strip()
        if not raw_href or raw_href.startswith("#"):
            continue
        full = urljoin(current_url, raw_href).split("#")[0]
        if not _is_perfumehub_url(full) or full == current_url:
            continue
        m = _PAGE_PARAM_RE.search(full)
        if m:
            try:
                if int(m.group(1)) == target_page:
                    return full
            except ValueError:
                continue
        txt = a.get_text(" ", strip=True).casefold()
        if txt in ("następna", "dalej", "next", "›", "»"):
            return full
    return None


def _detect_gender_label(raw_title: str, url: str = "", hint: str = "") -> str:
    hay = strip_diacritics(f"{raw_title} {url}").lower()
    if "unisex" in hay or ("kobiet" in hay and "mezczyzn" in hay) or hint == "unisex":
        return "Unisex"
    if "dla kobiet" in hay or "damsk" in hay or hint == "female":
        return "Dla kobiet"
    if "dla mezczyzn" in hay or "mesk" in hay or hint == "male":
        return "Dla mężczyzn"
    return ""


def _detect_concentration(raw_title: str) -> str:
    for pat, label in _CONC_PATTERNS:
        if pat.search(raw_title):
            return label
    return ""


def _dedupe_leading_brand(title: str, brand: str) -> str:
    t = " ".join((title or "").split()).strip(" -–|,")
    b = " ".join((brand or "").split()).strip()
    if not t or not b:
        return t
    # Np. "Al Haramain Al Haramain Amber" -> "Al Haramain Amber"
    double_prefix_re = re.compile(rf"^{re.escape(b)}\s+{re.escape(b)}\b", re.IGNORECASE)
    if double_prefix_re.match(t):
        t = re.sub(rf"^{re.escape(b)}\s+", "", t, count=1, flags=re.IGNORECASE).strip()
    return t


def clean_perfumehub_product_title(
    raw_title: str,
    *,
    brand: str = "",
    fallback_title: str = "",
    url: str = "",
    gender_hint: str = "",
) -> tuple[str, str, str]:
    """Czyści nazwę produktu z PerfumeHub.pl i zwraca `(display_name, concentration, gender_label)`."""
    src = (raw_title or "").strip() or (fallback_title or "").strip()
    conc = _detect_concentration(f"{src} {url}")
    gender_lbl = _detect_gender_label(src, url=url, hint=gender_hint)

    cleaned = _PH_TITLE_CUT_RE.sub("", src).strip(" -–|,")
    cleaned = _TRAILING_VOL_RE.sub("", cleaned).strip(" -–|,")
    if not cleaned:
        cleaned = (fallback_title or src).strip(" -–|,")
    cleaned = _dedupe_leading_brand(cleaned, brand)
    if brand and cleaned:
        b_raw = brand.strip()
        b_core = re.sub(r"\s+(?:perfumes|parfums|fragrances|cosmetics)$", "", b_raw, flags=re.IGNORECASE).strip()
        b_norm = strip_diacritics(b_raw).casefold()
        b_core_norm = strip_diacritics(b_core).casefold()
        c_norm = strip_diacritics(cleaned).casefold()
        if not c_norm.startswith(b_norm) and not (b_core_norm and c_norm.startswith(b_core_norm + " ")):
            cleaned = f"{b_raw} {cleaned}"
    elif not cleaned and brand:
        cleaned = brand.strip()
    return cleaned, conc, gender_lbl


def is_damaged_variant(variant: PerfumeHubVariant, *, product_name: str = "") -> bool:
    """Sprawdza, czy wariant oznacza produkt uszkodzony / niepełny (np. '60 ml uszk.')."""
    if _DAMAGED_RE.search(variant.label or ""):
        return True
    if _DAMAGED_RE.search(variant.url or ""):
        return True
    return bool(product_name and _DAMAGED_RE.search(product_name))


def filter_full_bottle_variants(
    variants: Sequence[PerfumeHubVariant],
    flt: PerfumeHubListingFilter,
    *,
    product_name: str = "",
) -> list[PerfumeHubVariant]:
    """Zwraca dostępne pełne flakony spełniające minimalną pojemność i dozwolone formy."""
    allowed_kinds: set[str] = {"flakon"}
    if flt.include_testers:
        allowed_kinds.add("tester")
    if flt.include_refills:
        allowed_kinds.add("wkład")
    if flt.include_sets:
        allowed_kinds.add("zestaw")

    min_ml = max(0.0, float(flt.min_bottle_ml))
    matched: list[PerfumeHubVariant] = []
    for v in variants:
        if v.kind not in allowed_kinds:
            continue
        if not (math.isfinite(v.volume_ml) and math.isfinite(v.price_pln) and math.isfinite(v.per_100ml)):
            continue
        if v.price_pln <= 0.0 or v.volume_ml + 1e-6 < min_ml:
            continue
        if flt.min_price_per_100ml is not None and flt.min_price_per_100ml > 0 and v.per_100ml + 1e-6 < flt.min_price_per_100ml:
            continue
        if flt.max_price_per_100ml is not None and flt.max_price_per_100ml > 0 and v.per_100ml - 1e-6 > flt.max_price_per_100ml:
            continue
        if not flt.include_damaged and is_damaged_variant(v, product_name=product_name if len(variants) == 1 else ""):
            continue
        matched.append(v)
    matched.sort(key=lambda v: (v.per_100ml, v.price_pln, -v.volume_ml))
    return matched


def _item_kind_for_variant(v: PerfumeHubVariant) -> str:
    k = (v.kind or "").strip().casefold()
    if k == "tester":
        return "Tester"
    if k == "zestaw":
        return "Zestaw"
    if k in ("wkład", "wklad", "refill"):
        return "Wkład"
    return "Flakon"


def build_perfume_from_ph_offer(offer: PerfumeHubImportedOffer, *, list_type: str = "shop") -> Perfume:
    """Buduje obiekt `Perfume` z zaimportowanej oferty PerfumeHub.pl (gotowy do zapisu w sklepie)."""
    v = offer.best_variant
    ph = offer.ph_data
    vol_txt = f"{v.volume_ml:g} ml"
    price_txt = f"{v.price_pln:.2f} zł".replace(".", ",")
    metrics = PerformanceMetrics(
        perfumehub_price_pln=v.price_pln,
        perfumehub_volume_ml=v.volume_ml,
        perfumehub_price_per_100ml=v.per_100ml,
        perfumehub_best_per_100ml=ph.best_per_100ml or v.per_100ml,
        perfumehub_offer_count=ph.offer_count,
        perfumehub_variant_label=v.label or vol_txt,
        perfumehub_variants=[var.to_dict() for var in ph.variants],
    )
    return Perfume(
        name=offer.display_name,
        raw_input=f"{offer.display_name} {offer.url}",
        brand=offer.brand,
        official_name=offer.display_name,
        list_type=list_type,
        concentration=offer.concentration,
        gender=offer.gender_label,
        item_kind=_item_kind_for_variant(v),
        volume=vol_txt,
        price=price_txt,
        perfumehub_url=v.url or offer.url,
        metrics=metrics,
        enrichment_status="pending",
        enrichment_sources=["PerfumeHub"],
    )


def collect_listing_candidates(
    listing_url: str,
    http: HttpClient,
    *,
    max_pages: int = 10,
    cancel_event: threading.Event | None = None,
) -> tuple[list[tuple[str, str, str]], str, bool]:
    """Pobiera wszystkie strony listingu PerfumeHub.pl i zwraca `(kandydaci, warning, cancelled)`."""
    seen_pages: set[str] = set()
    seen_items: set[str] = set()
    candidates: list[tuple[str, str, str]] = []
    cur_url: str | None = listing_url.strip()
    pages_fetched = 0

    while cur_url and pages_fetched < max(1, int(max_pages)):
        if cancel_event is not None and cancel_event.is_set():
            return candidates, "", True
        page_key = cur_url.casefold()
        if page_key in seen_pages:
            break
        seen_pages.add(page_key)
        res = http.get(cur_url, headers=DEFAULT_HEADERS)
        pages_fetched += 1
        if res.cancelled or (cancel_event is not None and cancel_event.is_set()):
            return candidates, "", True
        if not res.ok:
            if res.blocked_reason:
                return candidates, f"PerfumeHub ograniczył dostęp: {res.blocked_reason}", False
            if pages_fetched == 1:
                return candidates, f"Nie udało się pobrać strony listingu (HTTP {res.status_code or 'błąd'}).", False
            break
        page_items = parse_perfumehub_decant_candidates(res.text)
        added_this_page = 0
        for purl, clean_name, g_hint in page_items:
            key = purl.casefold()
            if key in seen_items:
                continue
            seen_items.add(key)
            candidates.append((purl, clean_name, g_hint))
            added_this_page += 1
        if added_this_page == 0:
            break
        cur_url = extract_next_page_url(res.text, cur_url)
    return candidates, "", False


def scan_perfumehub_listing(
    listing_url: str,
    flt: PerfumeHubListingFilter | None = None,
    *,
    http: HttpClient | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    on_match: Callable[[PerfumeHubImportedOffer], None] | None = None,
) -> PerfumeHubScanSummary:
    """Skanuje link PerfumeHub.pl, sprawdza strony produktów i zwraca wyłącznie oferty z pełnymi flakonami."""
    cfg = flt or PerfumeHubListingFilter()
    summary = PerfumeHubScanSummary(listing_url=(listing_url or "").strip())
    if not is_valid_perfumehub_listing_url(summary.listing_url):
        summary.warning = "Podaj poprawny adres listingu z domeny https://perfumehub.pl/..."
        return summary

    own_http = http is None
    client = http if http is not None else HttpClient(stop_event=cancel_event)
    try:
        candidates, warning, cancelled = collect_listing_candidates(
            summary.listing_url,
            client,
            max_pages=cfg.max_pages,
            cancel_event=cancel_event,
        )
        summary.listing_count = len(candidates)
        if warning:
            summary.warning = warning
        if cancelled:
            summary.cancelled = True
            return summary
        if not candidates:
            if not summary.warning:
                summary.warning = "Nie znaleziono żadnych produktów pod podanym linkiem PerfumeHub.pl."
            return summary

        pool = candidates[: cfg.max_items] if cfg.max_items > 0 else candidates
        total = len(pool)
        for idx, (purl, fallback_name, g_hint) in enumerate(pool, start=1):
            if cancel_event is not None and cancel_event.is_set():
                summary.cancelled = True
                break
            if on_progress is not None:
                on_progress(idx, total, fallback_name)
            res = client.get(purl, headers=DEFAULT_HEADERS)
            summary.scanned_total = idx
            if res.cancelled or (cancel_event is not None and cancel_event.is_set()):
                summary.cancelled = True
                break
            if not res.ok:
                if res.blocked_reason:
                    summary.warning = f"Przerwano skanowanie — PerfumeHub ograniczył dostęp: {res.blocked_reason}"
                    break
                summary.failed += 1
                continue

            ph_data, all_variants = parse_perfumehub_html_with_variants(res.text, purl)
            if not all_variants:
                summary.skipped_no_offers += 1
                continue

            matching = filter_full_bottle_variants(all_variants, cfg, product_name=ph_data.product_name)
            if not matching:
                summary.skipped_size_or_kind += 1
                continue

            best = matching[0]
            disp_name, conc, gender_lbl = clean_perfumehub_product_title(
                ph_data.product_name,
                brand=ph_data.brand,
                fallback_title=fallback_name,
                url=purl,
                gender_hint=g_hint,
            )
            offer = PerfumeHubImportedOffer(
                url=purl,
                display_name=disp_name,
                brand=ph_data.brand,
                concentration=conc,
                gender_label=gender_lbl,
                best_variant=best,
                matching_variants=matching,
                ph_data=ph_data,
            )
            summary.matched.append(offer)
            if on_match is not None:
                on_match(offer)
    finally:
        if own_http:
            client.close()
    return summary
