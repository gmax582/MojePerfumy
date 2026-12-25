"""Klient darmowego REST API Scento Perfume (rodzina, charakter, fallback nut i pór roku)."""

from __future__ import annotations

import json
import re
from typing import TypedDict
from urllib.parse import quote

from src.enrichment.http_client import DEFAULT_HEADERS, HttpClient, is_safe_http_url
from src.enrichment.scoring import _score_candidate
from src.models import PerfumeNotes
from src.url_utils import host_matches_domain, safe_urlparse

_VALID_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,160}$")


def _is_scento_url(url: str) -> bool:
    if not is_safe_http_url(url):
        return False
    host = (safe_urlparse(url).hostname or "").lower()
    return host_matches_domain(host, "scento.com")


def _as_str_list(val: object) -> list[str]:
    if not isinstance(val, list):
        return []
    return [str(x).strip() for x in val if x is not None and str(x).strip()]


class ScentoData(TypedDict, total=False):
    scento_url: str
    official_name: str
    brand: str
    release_year: str
    perfumer: str
    concentration: str
    family: str
    subfamily: str
    character: str
    character_words: list[str]
    signature_materials: list[str]
    wears_seasons: list[str]
    wears_hours: list[str]
    notes: PerfumeNotes


def _query_scento_matches_ex(http: HttpClient, query: str) -> tuple[list[dict], str, str]:
    """Zwraca (lista_dopasowań, blocked_reason, network_error)."""
    res = http.get(
        "https://www.scento.com/api/perfume/v1/perfumes",
        params={"q": query},
        headers=DEFAULT_HEADERS,
    )
    if not res.ok:
        err = res.error or (f"HTTP {res.status_code}" if res.status_code >= 500 else "")
        return [], ("" if res.cancelled is True else res.blocked_reason), ("" if res.cancelled is True else err)
    try:
        payload = json.loads(res.text)
    except (json.JSONDecodeError, TypeError):
        return [], "", ""
    if not isinstance(payload, dict):
        return [], "", ""
    detail = payload.get("detail")
    if not isinstance(detail, dict):
        return [], "", ""
    matches = detail.get("matches")
    if not isinstance(matches, list):
        return [], "", ""
    return [m for m in matches if isinstance(m, dict)], "", ""


def _query_scento_matches(http: HttpClient, query: str) -> list[dict]:
    matches, _blocked, _err = _query_scento_matches_ex(http, query)
    return matches


def _extract_safe_slug(page_url: str) -> str:
    path_parts = [part for part in safe_urlparse(page_url).path.split("/") if part]
    if len(path_parts) < 2 or path_parts[-2].lower() not in ("perfume", "perfumes", "parfum", "parfums"):
        return ""
    slug = path_parts[-1].strip()
    if not slug or slug in (".", "..") or not _VALID_SLUG_RE.match(slug):
        return ""
    return slug


def _fetch_scento_detail_by_slug(
    http: HttpClient, slug: str, page_url: str
) -> tuple[ScentoData | None, str, str]:
    safe_slug = quote(slug, safe="")
    det_res = http.get(
        f"https://www.scento.com/api/perfume/v1/perfumes/{safe_slug}",
        headers=DEFAULT_HEADERS,
    )
    if not det_res.ok:
        err = det_res.error or (f"HTTP {det_res.status_code}" if det_res.status_code >= 500 else "")
        return (
            None,
            ("" if det_res.cancelled is True else det_res.blocked_reason),
            ("" if det_res.cancelled is True else err),
        )
    try:
        det = json.loads(det_res.text)
    except (json.JSONDecodeError, TypeError):
        return None, "", ""
    if not isinstance(det, dict):
        return None, "", ""

    detail = det.get("detail")
    if not isinstance(detail, dict) or not detail:
        return None, "", ""
    pyr = detail.get("pyramid") if isinstance(detail.get("pyramid"), dict) else {}
    wears = detail.get("wears") if isinstance(detail.get("wears"), dict) else {}
    safe_page = page_url if _is_scento_url(page_url) else f"https://www.scento.com/perfume/{safe_slug}"
    return (
        {
            "scento_url": safe_page,
            "official_name": str(detail.get("name") or ""),
            "brand": str(detail.get("house") or ""),
            "release_year": str(detail.get("year") or ""),
            "perfumer": str(detail.get("perfumer") or ""),
            "concentration": str(detail.get("concentration") or ""),
            "family": str(detail.get("family") or ""),
            "subfamily": str(detail.get("subfamily") or ""),
            "character": str(detail.get("character") or det.get("lede") or ""),
            "character_words": _as_str_list(detail.get("character_words")),
            "signature_materials": _as_str_list(detail.get("signature_materials")),
            "wears_seasons": _as_str_list(wears.get("seasons")),
            "wears_hours": _as_str_list(wears.get("hours")),
            "notes": PerfumeNotes(
                top=_as_str_list(pyr.get("top")),
                middle=_as_str_list(pyr.get("heart")),
                base=_as_str_list(pyr.get("base")),
                general=_as_str_list(detail.get("notes")),
            ),
        },
        "",
        "",
    )


def fetch_scento_by_url_ex(http: HttpClient, page_url: str) -> tuple[ScentoData | None, str, str]:
    """Pobiera profil zapachu z adresu scento.com i zwraca (dane, blocked_reason, network_error)."""
    if not _is_scento_url(page_url):
        return None, "", ""
    slug = _extract_safe_slug(page_url)
    if not slug:
        return None, "", ""
    return _fetch_scento_detail_by_slug(http, slug, page_url)


def fetch_scento_by_url(http: HttpClient, page_url: str) -> ScentoData | None:
    """Pobiera profil zapachu bezpośrednio z ręcznie wskazanego adresu scento.com."""
    data, _blocked, _err = fetch_scento_by_url_ex(http, page_url)
    return data


def fetch_scento_ex(
    http: HttpClient, query: str, *, fallback_query: str = ""
) -> tuple[ScentoData | None, str, str]:
    """Pobiera profil zapachu z oficjalnego REST API Scento oraz zwraca (dane, blocked_reason, network_error)."""
    # Najpierw pełne zapytania (query, fallback_query), dopiero potem warianty bez pierwszego słowa (deduplikacja case-insensitive)
    full_queries: list[str] = []
    short_queries: list[str] = []
    seen_full: set[str] = set()
    seen_short: set[str] = set()
    for candidate_q in (query.strip(), fallback_query.strip()):
        ck = candidate_q.casefold()
        if candidate_q and ck not in seen_full:
            seen_full.add(ck)
            full_queries.append(candidate_q)
            parts = candidate_q.split()
            if len(parts) >= 2:
                short_q = " ".join(parts[1:])
                sk = short_q.casefold()
                if short_q and sk not in seen_full and sk not in seen_short:
                    seen_short.add(sk)
                    short_queries.append(short_q)
    queries_to_try = full_queries + [q for q in short_queries if q.casefold() not in seen_full]

    best_match = None
    best_score = 0.0
    score_ref = fallback_query.strip() or query.strip()
    last_blocked = ""
    last_error = ""

    for q in queries_to_try:
        if getattr(http, "is_cancelled", False) is True:
            return None, "", ""
        matches, blocked, err = _query_scento_matches_ex(http, q)
        if getattr(http, "is_cancelled", False) is True:
            return None, "", ""
        if blocked or err:
            last_blocked = blocked
            last_error = err
            break
        for m in matches:
            title = f"{m.get('house') or ''} {m.get('name') or ''}".strip()
            page = str(m.get("page") or "")
            if not _extract_safe_slug(page):
                continue
            sc = max(_score_candidate(query, title, page), _score_candidate(score_ref, title, page))
            if sc > best_score:
                best_score = sc
                best_match = m
        if best_score >= 0.72:
            break

    if not best_match or best_score < 0.52:
        return None, last_blocked, last_error

    page_url = str(best_match.get("page") or "")
    slug = _extract_safe_slug(page_url)
    if not slug:
        return None, last_blocked, last_error
    return _fetch_scento_detail_by_slug(http, slug, page_url)


def fetch_scento(http: HttpClient, query: str, *, fallback_query: str = "") -> ScentoData | None:
    """Pobiera profil zapachu z oficjalnego REST API Scento na podstawie nazwy."""
    data, _blocked, _err = fetch_scento_ex(http, query, fallback_query=fallback_query)
    return data
