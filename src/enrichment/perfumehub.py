"""Parser cen i przelicznik ceny za 100 ml dla portalu PerfumeHub.pl."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from src.enrichment._common import make_soup
from src.enrichment.http_client import DEFAULT_HEADERS, HttpClient
from src.enrichment.scoring import CandidateLink, _score_candidate
from src.text_utils import strip_diacritics
from src.url_utils import host_matches_domain, is_safe_http_url, safe_urlparse

_FL_OZ_TO_ML = 29.5735

_VOL_FRACTION_ML_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)\s*ml\b", re.IGNORECASE)
_VOL_ML_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:ml|mililitr(?:y|ów)?)\b", re.IGNORECASE)
_VOL_FLOZ_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:fl\.?\s*oz\.?|oz\b)", re.IGNORECASE)
_PRICE_PLN_RE = re.compile(
    r"(?<!-)(?:([1-9]\d{0,2}(?:\.\d{3})+)(?:,(\d{1,2}))?|(\d{1,3}(?:[\s\u00a0]\d{3})+|\d+)(?:[.,](\d{1,2}))?)\s*(?:zł|zl|pln)?",
    re.IGNORECASE,
)
_PRICE_WITH_CUR_RE = re.compile(
    r"(?<![\d.,-])(?<!\bno\s)(?<!\bno\.\s)(?<!\bnr\s)(?<!\bnr\.\s)"
    r"(?:([1-9]\d{0,2}(?:\.\d{3})+)(?:,(\d{1,2}))?|([1-9]\d{0,2}(?:[\s\u00a0]\d{3})+|\d+)(?:[.,](\d{1,2}))?)"
    r"\s*(?:zł|zl|pln)\b"
    r"(?!\s*/\s*(?:\d+\s*)?ml\b)",
    re.IGNORECASE,
)
_PRICE_AFTER_OD_RE = re.compile(
    r"\bod\s+"
    r"(?:([1-9]\d{0,2}(?:\.\d{3})+)(?:,(\d{1,2}))?|([1-9]\d{0,2}(?:[\s\u00a0]\d{3})+|\d+)(?:[.,](\d{1,2}))?)"
    r"\s*(?:zł|zl|pln)\b"
    r"(?!\s*/\s*(?:\d+\s*)?ml\b)",
    re.IGNORECASE,
)
_TITLE_FALLBACK_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*ml[^0-9]*od\s*(\d{1,3}(?:[\s\u00a0.]\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(?:zł|zl)",
    re.IGNORECASE,
)
_VARIANT_SET_RE = re.compile(r"\b(?:zestaw|gift\s*set|set|coffret)\b", re.IGNORECASE)
_OD_SPLIT_RE = re.compile(r"\bod\s+\d", re.IGNORECASE)


def _is_perfumehub_url(url: str) -> bool:
    if not is_safe_http_url(url):
        return False
    host = (safe_urlparse(url).hostname or "").lower()
    return host_matches_domain(host, "perfumehub.pl")


def _to_float(raw: str) -> float | None:
    cleaned = raw.replace("\u00a0", "").replace(" ", "").strip()
    if "," in cleaned and "." in cleaned:
        cleaned = (
            cleaned.replace(".", "").replace(",", ".")
            if cleaned.rfind(",") > cleaned.rfind(".")
            else cleaned.replace(",", "")
        )
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if math.isfinite(val) and val > 0.0 else None


def parse_volume_ml(text: str | None) -> float | None:
    """Wydobywa pojemność w ml z tekstu typu '100ml', '1,5 ml', '50/100ml', '3.4 fl. oz.'."""
    if not text or not isinstance(text, str):
        return None
    s = text.strip()
    if not s:
        return None
    if m_frac := _VOL_FRACTION_ML_RE.search(s):
        return _to_float(m_frac.group(1))
    if m_ml := _VOL_ML_RE.search(s):
        return _to_float(m_ml.group(1))
    if m_oz := _VOL_FLOZ_RE.search(s):
        oz = _to_float(m_oz.group(1))
        return round(oz * _FL_OZ_TO_ML, 2) if oz else None
    return None


def _match_to_price(m: re.Match[str]) -> float | None:
    if m.group(1) is not None:
        whole = m.group(1).replace(".", "")
        frac = m.group(2)
    else:
        whole = m.group(3)
        frac = m.group(4)
    if not whole:
        return None
    combined = f"{whole}.{frac}" if frac is not None else whole
    val = _to_float(combined)
    return round(val, 2) if val is not None else None


def parse_price_pln(text: str | None) -> float | None:
    """Wydobywa kwotę w PLN z tekstu typu '589,99 zł', '1 250 zł', '1.250,00 zł', '129.00', '12 zl'."""
    if not text or not isinstance(text, str):
        return None
    s = text.strip()
    if not s:
        return None
    # Preferuj cenę po „od ... zł” (kafelki PerfumeHub), a następnie dowolną liczbę z jawną walutą
    m = _PRICE_AFTER_OD_RE.search(s) or _PRICE_WITH_CUR_RE.search(s)
    if m is None:
        # Jeśli nie ma waluty, parsuj wyłącznie gdy cały tekst wygląda jak czysta cena (bez 'ml')
        if "ml" in s.lower() or "oz" in s.lower():
            return None
        m = _PRICE_PLN_RE.fullmatch(s)
    if m is None:
        return None
    return _match_to_price(m)


def calc_price_per_100ml(price_pln: float | None, volume_ml: float | None) -> float | None:
    """Przelicza cenę za podaną pojemność na ekwiwalent za 100 ml."""
    if price_pln is None or volume_ml is None:
        return None
    if not (math.isfinite(price_pln) and math.isfinite(volume_ml)):
        return None
    if price_pln <= 0.0 or volume_ml <= 0.0:
        return None
    return round((price_pln / volume_ml) * 100.0, 2)


_DAMAGED_VAR_RE = re.compile(r"\b(?:uszk\.?|uszkodz\w*|damaged|bez\s+korka|ubytek)\b", re.IGNORECASE)


def _classify_variant_kind(label_lower: str) -> str:
    if any(k in label_lower for k in ("odlewk", "próbk", "probk", "fiolk", "dekant", "decant", "sample")):
        return "odlewka"
    if _VARIANT_SET_RE.search(label_lower):
        return "zestaw"
    if "tester" in label_lower:
        return "tester"
    if "wkład" in label_lower or "wklad" in label_lower or "refill" in label_lower:
        return "wkład"
    return "flakon"


@dataclass
class PerfumeHubVariant:
    """Pojedynczy wariant pojemnościowy odczytany ze strony PerfumeHub.pl."""

    label: str
    volume_ml: float
    price_pln: float
    per_100ml: float
    kind: str = "flakon"
    url: str = ""
    is_active: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "volume_ml": round(self.volume_ml, 2),
            "price_pln": round(self.price_pln, 2),
            "per_100ml": round(self.per_100ml, 2),
            "kind": self.kind,
            "url": self.url,
        }


@dataclass
class PerfumeHubData:
    """Sparsowane dane cenowe i przelicznik za 100 ml z PerfumeHub.pl."""

    url: str = ""
    product_name: str = ""
    brand: str = ""
    variant_label: str = ""
    price_pln: float | None = None
    volume_ml: float | None = None
    price_per_100ml: float | None = None
    best_per_100ml: float | None = None
    offer_count: int = 0
    variants: list[PerfumeHubVariant] = field(default_factory=list)


def _extract_product_jsonld(soup: BeautifulSoup) -> dict[str, Any]:
    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        nodes = parsed if isinstance(parsed, list) else [parsed]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get("@type") == "Product":
                return node
            if isinstance(node.get("@graph"), list):
                for sub in node["@graph"]:
                    if isinstance(sub, dict) and sub.get("@type") == "Product":
                        return sub
    return {}


def _apply_product_jsonld(data: PerfumeHubData, prod: dict[str, Any]) -> None:
    """Uzupełnia dane bazowe z obiektu Schema.org Product (obsługuje AggregateOffer oraz listę Offer)."""
    data.product_name = str(prod.get("name") or "").strip()
    brand_obj = prod.get("brand")
    if isinstance(brand_obj, dict):
        data.brand = str(brand_obj.get("name") or "").strip()
    elif isinstance(brand_obj, str):
        data.brand = brand_obj.strip()
    if (prod_url := str(prod.get("url") or "").strip()) and _is_perfumehub_url(prod_url):
        data.url = prod_url

    offers = prod.get("offers")
    if isinstance(offers, dict):
        currency = str(offers.get("priceCurrency") or "PLN").strip().upper()
        low = _to_float(str(offers.get("lowPrice") or offers.get("price") or "")) if currency == "PLN" else None
        if low is not None:
            data.price_pln = round(low, 2)
        try:
            cnt = int(offers.get("offerCount") or 0)
            if cnt > 0:
                data.offer_count = cnt
        except (TypeError, ValueError):
            pass
    elif isinstance(offers, list):
        prices: list[float] = []
        valid_offers = 0
        for item in offers:
            if not isinstance(item, dict):
                continue
            currency = str(item.get("priceCurrency") or "PLN").strip().upper()
            if currency != "PLN":
                continue
            p_val = _to_float(str(item.get("lowPrice") or item.get("price") or ""))
            if p_val is not None:
                prices.append(round(p_val, 2))
                valid_offers += 1
        if prices:
            data.price_pln = min(prices)
            data.offer_count = valid_offers

    size_raw = str(prod.get("size") or data.product_name or "").strip()
    if vol := parse_volume_ml(size_raw):
        data.volume_ml = vol
        data.variant_label = str(prod.get("size") or "").strip() or f"{vol:g} ml"


def _parse_variant_tiles(soup: BeautifulSoup) -> tuple[list[PerfumeHubVariant], PerfumeHubVariant | None]:
    """Parsuje kafelki wariantów `.variant-tile` i wyznacza aktywny wariant."""
    variants: list[PerfumeHubVariant] = []
    seen_keys: set[tuple[str, float]] = set()
    active_variant: PerfumeHubVariant | None = None

    for tile in soup.select(".variant-tile"):
        raw_text = " ".join(tile.get_text(" ", strip=True).split())
        if not raw_text:
            continue
        title_el = tile.select_one(".variant-tile-title")
        label = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
        if not label:
            label = _OD_SPLIT_RE.split(raw_text, maxsplit=1)[0].strip()

        vol_ml = parse_volume_ml(label) or parse_volume_ml(raw_text)
        price = parse_price_pln(raw_text)
        per_100 = calc_price_per_100ml(price, vol_ml)
        if vol_ml is None or price is None or per_100 is None:
            continue

        href = str(tile.get("href") or "").strip()
        full_url = urljoin("https://perfumehub.pl", href) if href else ""
        if full_url and not _is_perfumehub_url(full_url):
            full_url = ""

        classes = tile.get("class") or []
        is_active = any(str(c).lower() == "active" for c in classes)
        kind = _classify_variant_kind(f"{label} {raw_text}".lower())
        clean_label = label or f"{vol_ml:g} ml"

        key = (clean_label.lower(), price)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        var = PerfumeHubVariant(
            label=clean_label,
            volume_ml=vol_ml,
            price_pln=price,
            per_100ml=per_100,
            kind=kind,
            url=full_url,
            is_active=is_active,
        )
        variants.append(var)
        if is_active and active_variant is None:
            active_variant = var

    return variants, active_variant


def parse_perfumehub_html_with_variants(html: str, url: str = "") -> tuple[PerfumeHubData, list[PerfumeHubVariant]]:
    """Parsuje stronę produktu PerfumeHub.pl w jednym przebiegu BeautifulSoup i zwraca (dane, pełna_lista_wariantów)."""
    data = PerfumeHubData(url=url)
    if not html or not html.strip():
        return data, []

    soup = make_soup(html)
    if prod := _extract_product_jsonld(soup):
        _apply_product_jsonld(data, prod)

    variants, active_variant = _parse_variant_tiles(soup)

    # Jeśli aktywny kafelek jest obecny — traktuj jego cenę/pojemność jako źródło prawdy dla wybranego URL-a
    if active_variant is not None:
        data.price_pln = active_variant.price_pln
        data.volume_ml = active_variant.volume_ml
        data.price_per_100ml = active_variant.per_100ml
        data.variant_label = active_variant.label
    elif variants:
        chosen = next(
            (
                v
                for v in variants
                if v.kind == "flakon"
                and not _DAMAGED_VAR_RE.search(v.label or "")
                and (data.volume_ml is None or abs(v.volume_ml - data.volume_ml) <= 1.0)
            ),
            None,
        ) or next(
            (v for v in variants if v.kind == "flakon" and not _DAMAGED_VAR_RE.search(v.label or "")),
            variants[0],
        )
        data.price_pln = chosen.price_pln
        data.volume_ml = chosen.volume_ml
        data.price_per_100ml = chosen.per_100ml
        data.variant_label = chosen.label
    elif data.price_pln is not None and data.volume_ml is not None:
        data.price_per_100ml = calc_price_per_100ml(data.price_pln, data.volume_ml)
    else:
        # Ostateczny fallback z <title> ("... 100 ml – od 469,99 zł ...")
        title_tag = soup.find("title")
        title_txt = title_tag.get_text(" ", strip=True) if title_tag else ""
        if m_title := _TITLE_FALLBACK_RE.search(title_txt):
            vol = _to_float(m_title.group(1))
            whole_clean = m_title.group(2).replace(".", "").replace(" ", "").replace("\xa0", "")
            pr_raw = f"{whole_clean}.{m_title.group(3)}" if m_title.group(3) else whole_clean
            pr = _to_float(pr_raw)
            if vol and pr:
                data.volume_ml = vol
                data.price_pln = round(pr, 2)
                data.price_per_100ml = calc_price_per_100ml(data.price_pln, data.volume_ml)
                data.variant_label = f"{vol:g} ml"

    # Sortuj warianty po cenie za 100 ml (najbardziej opłacalne na górze)
    variants.sort(key=lambda v: (v.kind == "odlewka", v.per_100ml, -v.volume_ml))
    data.variants = variants[:12]

    # Wyznacz najkorzystniejszą cenę za 100 ml dla nieuszkodzonych pełnych flakonów / testerów / wkładów
    bottle_vars = [
        v
        for v in variants
        if v.kind in ("flakon", "tester", "wkład")
        and v.volume_ml >= 15.0
        and not _DAMAGED_VAR_RE.search(v.label or "")
    ]
    pool = bottle_vars or variants
    if pool:
        data.best_per_100ml = min(v.per_100ml for v in pool)
    elif data.price_per_100ml is not None:
        data.best_per_100ml = data.price_per_100ml

    return data, variants


def parse_perfumehub_html(html: str, url: str = "") -> PerfumeHubData:
    """Parsuje stronę produktu PerfumeHub.pl (JSON-LD + kafelki wariantów) i wylicza ceny za 100 ml."""
    data, _variants = parse_perfumehub_html_with_variants(html, url)
    return data


def is_valid_perfumehub_page(data: PerfumeHubData) -> bool:
    """Zwraca True, jeśli udało się odczytać realną cenę z PerfumeHub.pl."""
    return data.price_pln is not None or bool(data.variants)


_PH_NON_PRODUCT_PREFIXES = (
    "/search",
    "/account",
    "/user-panel",
    "/opinie-",
    "/marki",
    "/sklepy",
    "/kategorie",
    "/kontakt",
    "/polityka",
    "/regulamin",
    "/blog",
    "/ranking",
    "/promocje",
    "/o-nas",
)


def parse_perfumehub_search_html(html: str, query: str) -> list[CandidateLink]:
    """Parsuje stronę wyników wyszukiwania PerfumeHub.pl (/search?q=...) i zwraca posortowanych kandydatów."""
    if not html or not html.strip():
        return []
    soup = make_soup(html)
    candidates: dict[str, CandidateLink] = {}

    items = soup.select(".list-item")
    for item in items[:30]:
        href = ""
        title_parts: list[str] = []
        img = item.select_one("img[alt]")
        if img and img.get("alt"):
            alt_txt = " ".join(str(img.get("alt") or "").split())
            if alt_txt:
                title_parts.append(alt_txt)
        h5 = item.select_one("h5.title, .title")
        if h5:
            h5_txt = " ".join(h5.get_text(" ", strip=True).split())
            if h5_txt:
                title_parts.append(h5_txt)

        for a in item.select("a[href]"):
            raw_href = str(a.get("href") or "").strip()
            if not raw_href or raw_href.startswith("#"):
                continue
            full_url = urljoin("https://perfumehub.pl", raw_href).split("#")[0].split("?")[0]
            if not _is_perfumehub_url(full_url):
                continue
            path = safe_urlparse(full_url).path.lower()
            if len(path) < 6 or any(path.startswith(pref) for pref in _PH_NON_PRODUCT_PREFIXES):
                continue
            href = full_url
            break

        if not href:
            continue

        display_title = title_parts[-1] if title_parts else safe_urlparse(href).path.strip("/").replace("-", " ")
        score_title = " ".join(title_parts) if title_parts else display_title
        sc = _score_candidate(query, score_title, href)
        if sc <= 0.0:
            continue
        if href not in candidates or sc > candidates[href].score:
            candidates[href] = CandidateLink(url=href, title=display_title, score=sc)

    return sorted(candidates.values(), key=lambda c: c.score, reverse=True)


def search_perfumehub_candidates_ex(
    http: HttpClient,
    query: str,
    *,
    fallback_queries: Iterable[str] = (),
) -> tuple[list[CandidateLink], str, str, bool]:
    """Wyszukuje oferty na perfumehub.pl i zwraca (kandydaci, blocked_reason, error, cancelled)."""
    raw_queries: list[str] = []
    seen_q: set[str] = set()

    def _add_q(q: str) -> None:
        cleaned = " ".join((q or "").strip().split())
        if not cleaned:
            return
        key = cleaned.casefold()
        if key not in seen_q:
            seen_q.add(key)
            raw_queries.append(cleaned)

    _add_q(query)
    ascii_q = strip_diacritics(query)
    if ascii_q.casefold() != query.casefold():
        _add_q(ascii_q)
    for fq in fallback_queries:
        _add_q(fq)
        fq_ascii = strip_diacritics(fq)
        if fq_ascii.casefold() != fq.casefold():
            _add_q(fq_ascii)

    best_by_url: dict[str, CandidateLink] = {}
    last_blocked = ""
    last_error = ""
    cancelled = False
    for q_try in raw_queries[:4]:
        res = http.get(
            "https://perfumehub.pl/search",
            params={"q": q_try},
            headers=DEFAULT_HEADERS,
        )
        if res.cancelled is True or getattr(http, "is_cancelled", False) is True:
            cancelled = True
            break
        if not res.ok or not res.text:
            if res.blocked_reason or res.error or res.status_code >= 500:
                last_blocked = res.blocked_reason or ""
                last_error = res.error or (f"HTTP {res.status_code}" if res.status_code >= 500 else "")
                break
            continue
        # Zawsze oceniaj kandydatów względem oryginalnego `query` (zachowuje kary za złą koncentrację/flankera i `img[alt]`)
        found = parse_perfumehub_search_html(res.text, query)
        for cand in found:
            if cand.url not in best_by_url or cand.score > best_by_url[cand.url].score:
                best_by_url[cand.url] = cand
        if best_by_url and max(c.score for c in best_by_url.values()) >= 0.78:
            break

    return sorted(best_by_url.values(), key=lambda c: c.score, reverse=True), last_blocked, last_error, cancelled


def search_perfumehub_candidates(
    http: HttpClient,
    query: str,
    *,
    fallback_queries: Iterable[str] = (),
) -> list[CandidateLink]:
    """Wyszukuje oferty na perfumehub.pl (wrapper zwracający samą listę kandydatów)."""
    cands, _blocked, _err, _cancelled = search_perfumehub_candidates_ex(
        http, query, fallback_queries=fallback_queries
    )
    return cands
