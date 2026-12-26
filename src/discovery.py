"""Silnik automatycznego odkrywania perfum (Fragrantica.pl + odlewki na PerfumeHub.pl)."""

from __future__ import annotations

import json
import math
import random
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import unquote, urljoin

from src.discovery_cache import DiscoveryCache
from src.enrichment._common import make_soup
from src.enrichment.fragrantica import (
    FRAGRANTICA_PERFUME_URL_RE,
    GENDER_KEYS,
    GENDER_LABELS,
    FragranticaData,
    _candidate_brand_slugs,
    is_valid_fragrantica_page,
    parse_fragrantica_brand_catalog_html,
    parse_fragrantica_html,
    search_fragrantica_candidates,
    to_fragrantica_pl_url,
)
from src.enrichment.http_client import DEFAULT_HEADERS, HttpClient
from src.enrichment.perfumehub import (
    _DAMAGED_VAR_RE,
    PerfumeHubData,
    PerfumeHubVariant,
    _is_perfumehub_url,
    is_valid_perfumehub_page,
    search_perfumehub_candidates_ex,
)
from src.logging_config import get_logger
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.text_utils import canonicalize_scent_token, strip_diacritics
from src.url_utils import safe_urlparse

_log = get_logger("discovery")

SourceMode = Literal[
    "fragrantica_search",
    "fragrantica_groups",
    "fragrantica_brands",
    "perfumehub_decants",
    "local_cache",
]

# Zróżnicowana pula A–Z popularnych domów niszowych i designerskich (omija limit 250 wyników A–F na PerfumeHub)
POPULAR_DISCOVERY_BRANDS: tuple[str, ...] = (
    "Amouage",
    "BDK",
    "Byredo",
    "Chanel",
    "Creed",
    "Dior",
    "Diptyque",
    "Giardini di Toscana",
    "Givenchy",
    "Guerlain",
    "Initio",
    "Jean Paul Gaultier",
    "Jo Malone",
    "Kayali",
    "Kilian",
    "Lancome",
    "Lattafa",
    "Maison Francis Kurkdjian",
    "Mancera",
    "Memo",
    "Montale",
    "Mugler",
    "Narciso Rodriguez",
    "Nishane",
    "Parfums de Marly",
    "Penhaligon's",
    "Prada",
    "Roja",
    "Serge Lutens",
    "Sospiro",
    "Tiziana Terenzi",
    "Tom Ford",
    "Valentino",
    "Viktor & Rolf",
    "Xerjoff",
    "Yves Saint Laurent",
)

# Popularne grupy zapachowe z https://www.fragrantica.pl/grupy/
FRAGRANTICA_GROUPS: tuple[tuple[str, str], ...] = (
    ("orientalno-waniliowe", "Orientalno-waniliowe"),
    ("orientalno-kwiatowe", "Orientalno-kwiatowe"),
    ("kwiatowo-owocowe", "Kwiatowo-owocowe"),
    ("kwiatowo-owocowo-gourmand", "Kwiatowo-owocowo-gourmand"),
    ("kwiatowo-drzewno-pi%C5%BCmowe", "Kwiatowo-drzewno-piżmowe"),
    ("kwiatowe", "Kwiatowe"),
    ("orientalno-drzewne", "Orientalno-drzewne"),
    ("orientalno-przyprawowe", "Orientalno-przyprawowe"),
    ("bursztynowe", "Bursztynowe"),
    ("drzewno-przyprawowe", "Drzewno-przyprawowe"),
    ("drzewno-aromatyczne", "Drzewno-aromatyczne"),
    ("drzewno-kwiatowo-pi%C5%BCmowe", "Drzewno-kwiatowo-piżmowe"),
    ("drzewne", "Drzewne"),
    ("cytrusowo-aromatyczne", "Cytrusowo-aromatyczne"),
    ("cytrusowo-gourmand", "Cytrusowo-gourmand"),
    ("cytrusowe", "Cytrusowe"),
    ("szyprowo-kwiatowe", "Szyprowo-kwiatowe"),
    ("szyprowo-owocowe", "Szyprowo-owocowe"),
    ("szyprowe", "Szyprowe"),
    ("aromatyczne", "Aromatyczne"),
    ("aromatyczno-owocowe", "Aromatyczno-owocowe"),
    ("aromatyczno-przyprawowe", "Aromatyczno-przyprawowe"),
    ("aromatyczno-wodne", "Aromatyczno-wodne"),
    ("aromatyczno-zielone", "Aromatyczno-zielone"),
    ("aromatyczno-fougere", "Aromatyczno-fougere"),
    ("sk%C3%B3rzane", "Skórzane"),
    ("kwiatowo-wodne", "Kwiatowo-wodne"),
    ("kwiatowo-zielone", "Kwiatowo-zielone"),
    ("kwiatowo-aldehydowe", "Kwiatowo-aldehydowe"),
    ("drzewno-wodne", "Drzewno-wodne"),
    ("drzewno-szyprowe", "Drzewno-szyprowe"),
    ("orientalno-fougere", "Orientalno-fougere"),
)

_DEFAULT_POPULAR_GROUP_SLUGS: tuple[str, ...] = tuple(slug for slug, _label in FRAGRANTICA_GROUPS)

_PH_GENDER_RE_FEMALE_PL = re.compile(r"(?:dla[- ]kobiet|\bdamsk\w*)", re.IGNORECASE)
_PH_GENDER_RE_MALE_PL = re.compile(r"(?:dla[- ]m[eę][zż]czyzn|\bm[eę]sk\w*)", re.IGNORECASE)
_PH_GENDER_RE_FEMALE = re.compile(r"(?:dla[- ]kobiet|\bwoman\b|\bwomen\b|\bfemme\b|\bdamsk\w*)", re.IGNORECASE)
_PH_GENDER_RE_MALE = re.compile(r"(?:dla[- ]m[eę][zż]czyzn|\bman\b|\bmen\b|\bhomme\b|\bm[eę]sk\w*)", re.IGNORECASE)
_PH_POSSESSIVE_RE = re.compile(r"\b(?:man|woman|men|women)['’]s\b", re.IGNORECASE)
_PH_GENDER_RE_UNISEX = re.compile(
    r"(?:\bunisex\b|dla[- ]kobiet[- ]i[- ]m[eę][zż]czyzn|kobiet\s+i\s+m[eę][zż]czyzn|women\s+and\s+men)",
    re.IGNORECASE,
)
_PH_STRIP_PREFIX_RE = re.compile(r"^(?:odlewka|pr[oó]bka|perfumy)\b\s*[-–:,]?\s*", re.IGNORECASE)
_PH_STRIP_SUFFIX_RE = re.compile(
    r"\b(?:woda\s+perfumowana|woda\s+toaletowa|woda\s+kolo[nń]ska|ekstrakt\s+perfum|perfumy|mgie[lł]ka|"
    r"dla\s+kobiet(?:\s+i\s+m[eę][zż]czyzn)?|dla\s+m[eę][zż]czyzn|unisex|tester|zestaw|odlewka|pr[oó]bka)\b.*$",
    re.IGNORECASE,
)


@dataclass
class DiscoveryCriteria:
    """Kryteria automatycznego wyszukiwania perfum na Fragrantica.pl i PerfumeHub.pl."""

    source_mode: SourceMode = "fragrantica_search"
    group_slugs: list[str] = field(default_factory=list)
    brands: list[str] = field(default_factory=list)
    allowed_genders: set[str] = field(default_factory=lambda: {"female", "female_unisex"})
    min_rating: float = 4.25
    min_votes: int = 100
    require_decant: bool = True
    min_decant_ml: float = 2.0
    max_decant_price_pln: float | None = None
    require_bottle: bool = True
    min_bottle_ml: float = 50.0
    min_price_per_100ml_pln: float | None = None
    max_price_per_100ml_pln: float | None = None
    accord_keywords: list[str] = field(default_factory=list)
    exclude_accords: str = ""
    exclude_existing: bool = True
    max_results: int = 1000
    max_checked: int = 10000
    shuffle_candidates: bool = True


@dataclass
class DiscoveryResult:
    """Pojedynczy wynik spełniający wszystkie kryteria Fragrantica + PerfumeHub."""

    brand: str
    official_name: str
    display_name: str
    fragrantica_url: str
    fragrantica_en_url: str = ""
    fragrantica_rating: float | None = None
    fragrantica_votes: int = 0
    gender_key: str = ""
    gender_label: str = ""
    gender_votes: dict[str, float] = field(default_factory=dict)
    release_year: str = ""
    accords: list[str] = field(default_factory=list)
    description: str = ""
    image_url: str = ""
    perfumehub_url: str = ""
    perfumehub_product_name: str = ""
    matching_decants: list[PerfumeHubVariant] = field(default_factory=list)
    best_decant: PerfumeHubVariant | None = None
    matching_bottles: list[PerfumeHubVariant] = field(default_factory=list)
    best_bottle: PerfumeHubVariant | None = None
    best_per_100ml: float | None = None
    raw_fragrantica: FragranticaData = field(default_factory=dict)
    raw_perfumehub: PerfumeHubData | None = None


@dataclass
class DiscoveryProgress:
    """Bieżący stan postępu odkrywania do wyświetlania w UI."""

    checked: int = 0
    total_candidates: int = 0
    matched: int = 0
    skipped_existing: int = 0
    rejected_not_on_ph: int = 0
    rejected_rating: int = 0
    rejected_votes: int = 0
    rejected_gender: int = 0
    rejected_accords: int = 0
    rejected_decant: int = 0
    rejected_bottle: int = 0
    rejected_price_100ml: int = 0
    rejected_fetch: int = 0
    cache_hits: int = 0
    current_item: str = ""
    status_text: str = ""


@dataclass
class DiscoverySummary:
    """Podsumowanie zakończonego procesu odkrywania."""

    results: list[DiscoveryResult] = field(default_factory=list)
    progress: DiscoveryProgress = field(default_factory=DiscoveryProgress)
    cancelled: bool = False
    warning: str = ""


# ------------------------------------------------------------------
# Parsery HTML i pomocniki
# ------------------------------------------------------------------
def parse_fragrantica_groups_index(html: str) -> list[tuple[str, str, str]]:
    """Parsuje stronę https://www.fragrantica.pl/grupy/ i zwraca listę (slug, etykieta, pełny_url)."""
    if not html or not html.strip():
        return []
    soup = make_soup(html)
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for a in soup.select('a[href*="/grupy/"]'):
        href = str(a.get("href") or "").strip()
        if not href or href == "/grupy/" or not href.endswith(".html"):
            continue
        full_url = urljoin("https://www.fragrantica.pl", href).split("#")[0].split("?")[0]
        slug = full_url.rsplit("/", 1)[-1][:-5]
        if not slug or slug.lower() in seen:
            continue
        seen.add(slug.lower())
        raw_txt = " ".join(a.get_text(" ", strip=True).split())
        label = re.sub(r"\s*\(\s*\d+\s*\).*$", "", raw_txt).strip()
        if not label:
            label = unquote(slug).replace("-", " ")
        label = label[0].upper() + label[1:] if label else slug
        out.append((slug, label, full_url))
    return out


def _clean_name_from_fragrantica_url(url: str) -> str:
    """Wyciąga czystą nazwę '<Marka> <Nazwa>' prosto ze slugu URL Fragrantica (bez roku i liczby głosów)."""
    parts = safe_urlparse(url).path.strip("/").split("/")
    if len(parts) >= 3:
        brand_p = unquote(parts[1]).replace("-", " ").strip()
        name_p = re.sub(r"-\d+\.html$", "", unquote(parts[2]), flags=re.IGNORECASE).replace("-", " ").strip()
        return f"{brand_p} {name_p}".strip()
    return ""


def parse_fragrantica_group_perfumes(html: str) -> list[tuple[str, str]]:
    """Wyciąga unikalne pary (pełny_url, czysta_nazwa) perfum ze strony grupy /grupy/<slug>.html."""
    if not html or not html.strip():
        return []
    soup = make_soup(html)
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for a in soup.select('a[href*="/perfumy/"]'):
        href = str(a.get("href") or "").strip()
        if not href:
            continue
        full_url = urljoin("https://www.fragrantica.pl", href).split("#")[0].split("?")[0]
        if not FRAGRANTICA_PERFUME_URL_RE.match(full_url):
            continue
        key = full_url.lower()
        if key in seen:
            continue
        seen.add(key)
        # Preferuj czystą nazwę ze slugu URL — tekst kafelka na /grupy/ zawiera często rok i liczbę głosów
        title = _clean_name_from_fragrantica_url(full_url) or " ".join(a.get_text(" ", strip=True).split())
        entries.append((full_url, title))
    return entries


def parse_perfumehub_decant_candidates(html: str) -> list[tuple[str, str, str]]:
    """Wyciąga listę (url, czysta_nazwa, gender_hint) z wyników /search lub /marki na PerfumeHub.pl."""
    if not html or not html.strip():
        return []
    soup = make_soup(html)
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for item in soup.select(".list-item"):
        href = ""
        for a in item.select("a[href]"):
            raw_href = str(a.get("href") or "").strip()
            if not raw_href or raw_href.startswith("#"):
                continue
            full_url = urljoin("https://perfumehub.pl", raw_href).split("#")[0].split("?")[0]
            if not _is_perfumehub_url(full_url):
                continue
            path = safe_urlparse(full_url).path.lower()
            if len(path) < 6 or path.startswith(("/search", "/marki", "/account", "/opinie-")):
                continue
            href = full_url
            break
        if not href or href.lower() in seen:
            continue
        seen.add(href.lower())

        img = item.select_one("img[alt]")
        alt_txt = " ".join(str(img.get("alt") or "").split()) if img and img.get("alt") else ""
        h5 = item.select_one("h5.title, .title")
        h5_txt = " ".join(h5.get_text(" ", strip=True).split()) if h5 else ""
        raw_title = alt_txt or h5_txt or unquote(safe_urlparse(href).path.strip("/")).replace("-", " ")

        hint_src = strip_diacritics(f"{unquote(href)} {raw_title}")
        hint_clean = _PH_POSSESSIVE_RE.sub(" ", hint_src)
        has_f_pl = bool(_PH_GENDER_RE_FEMALE_PL.search(hint_clean))
        has_m_pl = bool(_PH_GENDER_RE_MALE_PL.search(hint_clean))
        has_f = bool(_PH_GENDER_RE_FEMALE.search(hint_clean))
        has_m = bool(_PH_GENDER_RE_MALE.search(hint_clean))
        if _PH_GENDER_RE_UNISEX.search(hint_clean) or (has_f_pl and has_m_pl):
            g_hint = "unisex"
        elif has_f_pl:
            g_hint = "female"
        elif has_m_pl:
            g_hint = "male"
        elif has_f and has_m:
            g_hint = "unisex"
        elif has_f:
            g_hint = "female"
        elif has_m:
            g_hint = "male"
        else:
            g_hint = ""

        clean_name = raw_title.strip()
        while True:
            stripped_pref = _PH_STRIP_PREFIX_RE.sub("", clean_name).strip(" -–|,")
            if stripped_pref == clean_name or not stripped_pref:
                break
            clean_name = stripped_pref
        clean_name = _PH_STRIP_SUFFIX_RE.sub("", clean_name).strip(" -–|,")
        if not clean_name:
            clean_name = raw_title.strip()
        out.append((href, clean_name, g_hint))
    return out


def extract_perfumehub_all_variants(html: str, url: str = "") -> tuple[PerfumeHubData, list[PerfumeHubVariant]]:
    """Parsuje stronę PerfumeHub.pl w jednym przejściu BeautifulSoup i zwraca (dane, pełna_lista_wariantów)."""
    from src.enrichment.perfumehub import parse_perfumehub_html_with_variants  # noqa: PLC0415

    return parse_perfumehub_html_with_variants(html, url)


def resolve_gender_key(data: FragranticaData) -> tuple[str, str]:
    """Wyznacza klucz płci z `GENDER_KEYS` oraz polską etykietę (priorytet: głosy recenzentów, fallback: nagłówek)."""
    vote_stats = data.get("vote_stats") or {}
    gender_votes = vote_stats.get("gender_votes") if isinstance(vote_stats, dict) else None
    if isinstance(gender_votes, dict) and gender_votes:
        valid_votes: dict[str, float] = {}
        for k in GENDER_KEYS:
            try:
                v = float(gender_votes.get(k, 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if math.isfinite(v) and v > 0.0:
                valid_votes[k] = v
        if valid_votes:
            max_v = max(valid_votes.values())
            tied = [k for k in GENDER_KEYS if k in valid_votes and abs(valid_votes[k] - max_v) <= 1e-9]
            if len(tied) == 1:
                best_key = tied[0]
            elif ("female" in tied and "male" in tied) or ("female_unisex" in tied and "male_unisex" in tied) or "unisex" in tied:
                best_key = "unisex"
            else:
                best_key = tied[0]
            return best_key, GENDER_LABELS[best_key]

    header_gender = strip_diacritics(str(data.get("gender") or "")).lower()
    has_unisex_word = "unisex" in header_gender or (
        ("kobiet" in header_gender and "mezczyzn" in header_gender)
        or ("women" in header_gender and "men" in header_gender)
    )
    if has_unisex_word:
        if "strone damska" in header_gender or "more female" in header_gender:
            return "female_unisex", GENDER_LABELS["female_unisex"]
        if "strone meska" in header_gender or "more male" in header_gender:
            return "male_unisex", GENDER_LABELS["male_unisex"]
        return "unisex", GENDER_LABELS["unisex"]
    if "kobiet" in header_gender or "women" in header_gender or "damsk" in header_gender:
        return "female", GENDER_LABELS["female"]
    if "mezczyzn" in header_gender or re.search(r"\bmen\b", header_gender) or "mesk" in header_gender:
        return "male", GENDER_LABELS["male"]
    return "", ""


def matches_fragrantica_criteria(data: FragranticaData, criteria: DiscoveryCriteria) -> tuple[bool, str]:
    """Sprawdza, czy sparsowana strona Fragrantica spełnia kryteria oceny, głosów, płci i akordów.

    Zwraca `(True, "")` lub `(False, kod_powodu)` gdzie kod_powodu to jeden z:
    `'rating'`, `'votes'`, `'gender'`, `'accords'`.
    """
    rating = data.get("fragrantica_rating")
    try:
        rating_f = float(rating) if rating is not None else math.nan
    except (TypeError, ValueError):
        rating_f = math.nan
    if not math.isfinite(rating_f) or rating_f < criteria.min_rating:
        return False, "rating"

    votes = int(data.get("fragrantica_votes") or 0)
    if votes < criteria.min_votes:
        return False, "votes"

    if criteria.allowed_genders:
        g_key, _g_label = resolve_gender_key(data)
        if not g_key or g_key not in criteria.allowed_genders:
            return False, "gender"

    raw_exc = (getattr(criteria, "exclude_accords", "") or "").strip()
    if criteria.accord_keywords or raw_exc:
        accords_raw = data.get("accords") or []
        accord_names_raw = [a.name if isinstance(a, Accord) else str(a) for a in accords_raw]
        notes_obj = data.get("notes")
        notes_raw = list(notes_obj.all_notes()) if isinstance(notes_obj, PerfumeNotes) else []
        all_items = accord_names_raw + notes_raw
        canon_items = {canonicalize_scent_token(x) for x in all_items if x and str(x).strip()}
        hay = strip_diacritics(" ".join(all_items)).lower()
        keywords = [k.strip() for k in criteria.accord_keywords if k.strip()]

        def _kw_matches(raw_kw: str) -> bool:
            canon_kw = canonicalize_scent_token(raw_kw)
            if canon_kw and canon_kw in canon_items:
                return True
            norm_kw = strip_diacritics(raw_kw).lower()
            if not norm_kw:
                return False
            pat = (
                rf"\b{re.escape(norm_kw)}\w{{0,3}}\b"
                if (len(norm_kw) >= 5 and " " not in norm_kw)
                else rf"\b{re.escape(norm_kw)}\b"
            )
            return bool(re.search(pat, hay))

        if keywords and not any(_kw_matches(kw) for kw in keywords):
            return False, "accords"
        if raw_exc:
            exc_tokens = [k.strip() for k in raw_exc.split(",") if k.strip()]
            if any(_kw_matches(kw) for kw in exc_tokens):
                return False, "accords"

    return True, ""


def filter_matching_decants(
    variants: list[PerfumeHubVariant],
    criteria: DiscoveryCriteria,
) -> list[PerfumeHubVariant]:
    """Filtruje warianty PerfumeHub do odlewek spełniających min_decant_ml i opcjonalną maks. cenę."""
    matched: list[PerfumeHubVariant] = []
    for var in variants:
        if var.kind != "odlewka":
            continue
        if not math.isfinite(var.volume_ml) or not math.isfinite(var.price_pln) or var.volume_ml <= 0 or var.price_pln <= 0:
            continue
        if var.volume_ml + 1e-6 < criteria.min_decant_ml:
            continue
        if (
            criteria.max_decant_price_pln is not None
            and criteria.max_decant_price_pln > 0
            and var.price_pln > criteria.max_decant_price_pln + 1e-6
        ):
            continue
        matched.append(var)
    matched.sort(key=lambda v: (v.volume_ml, v.price_pln))
    return matched


def filter_matching_bottles(
    variants: list[PerfumeHubVariant],
    criteria: DiscoveryCriteria,
) -> list[PerfumeHubVariant]:
    """Filtruje warianty PerfumeHub do pełnych flakonów (flakon/tester/wkład) >= min_bottle_ml i w zakresie zł/100ml."""
    matched: list[PerfumeHubVariant] = []
    min_p100 = criteria.min_price_per_100ml_pln
    max_p100 = criteria.max_price_per_100ml_pln
    for var in variants:
        if var.kind not in ("flakon", "tester", "wkład"):
            continue
        if _DAMAGED_VAR_RE.search(var.label or ""):
            continue
        if (
            not math.isfinite(var.volume_ml)
            or not math.isfinite(var.price_pln)
            or not math.isfinite(var.per_100ml)
            or var.volume_ml <= 0
            or var.price_pln <= 0
        ):
            continue
        if var.volume_ml + 1e-6 < criteria.min_bottle_ml:
            continue
        if min_p100 is not None and min_p100 > 0 and var.per_100ml + 1e-6 < min_p100:
            continue
        if max_p100 is not None and max_p100 > 0 and var.per_100ml > max_p100 + 1e-6:
            continue
        matched.append(var)
    matched.sort(key=lambda v: (v.per_100ml, v.price_pln, -v.volume_ml))
    return matched


def _gender_hint_compatible(g_hint: str, allowed_genders: set[str]) -> bool:
    """Wstępny filtr płci z URL-a PerfumeHub (oszczędza zapytania na Fragranticę dla oczywistych niezgodności)."""
    if not g_hint or not allowed_genders:
        return True
    if g_hint == "female":
        return bool(allowed_genders & {"female", "female_unisex", "unisex"})
    if g_hint == "male":
        return bool(allowed_genders & {"male", "male_unisex", "unisex"})
    if g_hint == "unisex":
        return bool(allowed_genders & {"female_unisex", "unisex", "male_unisex"})
    return True


def _format_display_name(brand: str, official_name: str) -> str:
    b = (brand or "").strip()
    n = (official_name or "").strip()
    if not b:
        return n
    if not n:
        return b
    b_norm = strip_diacritics(b).lower()
    n_norm = strip_diacritics(n).lower()
    if n_norm.startswith(b_norm) and (len(n_norm) == len(b_norm) or not n_norm[len(b_norm)].isalnum()):
        return n
    if (
        n_norm.endswith(b_norm)
        and len(n) == len(n_norm)
        and len(b) == len(b_norm)
        and len(n) > len(b)
        and not n_norm[len(n_norm) - len(b_norm) - 1].isalnum()
    ):
        trimmed = n[: len(n) - len(b)].strip(" -–|,")
        if trimmed:
            return f"{b} {trimmed}"
    b_re = re.compile(rf"(?<![a-z0-9]){re.escape(b_norm)}(?![a-z0-9])")
    if b_re.search(n_norm):
        return n
    return f"{b} {n}"


def _build_discovery_result(
    frag_data: FragranticaData,
    ph_data: PerfumeHubData | None,
    matching_decants: list[PerfumeHubVariant],
    matching_bottles: list[PerfumeHubVariant] | None = None,
) -> DiscoveryResult:
    brand = str(frag_data.get("brand") or "").strip()
    official_name = str(frag_data.get("official_name") or "").strip()
    g_key, g_label = resolve_gender_key(frag_data)
    vote_stats = frag_data.get("vote_stats") or {}
    g_votes = dict(vote_stats.get("gender_votes") or {}) if isinstance(vote_stats, dict) else {}
    accords_list = [
        a.name if isinstance(a, Accord) else str(a)
        for a in (frag_data.get("accords") or [])
    ]
    bottles = list(matching_bottles or [])
    best_decant = matching_decants[0] if matching_decants else None
    best_bottle = bottles[0] if bottles else None
    return DiscoveryResult(
        brand=brand,
        official_name=official_name,
        display_name=_format_display_name(brand, official_name),
        fragrantica_url=str(frag_data.get("fragrantica_url") or ""),
        fragrantica_en_url=str(frag_data.get("fragrantica_en_url") or ""),
        fragrantica_rating=frag_data.get("fragrantica_rating"),
        fragrantica_votes=int(frag_data.get("fragrantica_votes") or 0),
        gender_key=g_key,
        gender_label=g_label or str(frag_data.get("gender") or ""),
        gender_votes=g_votes,
        release_year=str(frag_data.get("release_year") or ""),
        accords=accords_list,
        description=str(frag_data.get("description") or ""),
        image_url=str(frag_data.get("image_url") or ""),
        perfumehub_url=(best_decant.url if best_decant and best_decant.url else (ph_data.url if ph_data else "")),
        perfumehub_product_name=ph_data.product_name if ph_data else "",
        matching_decants=matching_decants,
        best_decant=best_decant,
        matching_bottles=bottles,
        best_bottle=best_bottle,
        best_per_100ml=ph_data.best_per_100ml if ph_data else None,
        raw_fragrantica=frag_data,
        raw_perfumehub=ph_data,
    )


def build_perfume_from_discovery(result: DiscoveryResult, list_type: str = "wishlist") -> Perfume:
    """Tworzy gotowy obiekt `Perfume` z wyniku Odkrywcy (z danymi Fragrantica i PerfumeHub)."""
    frag = result.raw_fragrantica or {}
    ph = result.raw_perfumehub
    notes_obj = frag.get("notes")
    accords_raw = frag.get("accords") or []
    accords = [a for a in accords_raw if isinstance(a, Accord)]
    vote_stats = frag.get("vote_stats") or {}

    metrics = PerformanceMetrics(
        fragrantica_rating=result.fragrantica_rating,
        fragrantica_votes=result.fragrantica_votes,
        seasons=dict(vote_stats.get("seasons") or {}) if isinstance(vote_stats, dict) else {},
        time_of_day=dict(vote_stats.get("time_of_day") or {}) if isinstance(vote_stats, dict) else {},
        gender_votes=dict(result.gender_votes or (vote_stats.get("gender_votes") or {})),
        longevity_score_5=vote_stats.get("longevity_score_5") if isinstance(vote_stats, dict) else None,
        sillage_score_5=vote_stats.get("sillage_score_5") if isinstance(vote_stats, dict) else None,
    )
    sources: list[str] = []
    if result.fragrantica_url:
        host_f = (safe_urlparse(result.fragrantica_url).hostname or "").lower()
        sources.append("Fragrantica.com" if host_f.endswith(".com") else "Fragrantica.pl")

    p = Perfume(
        name=result.display_name,
        raw_input=result.display_name,
        list_type=list_type,
        brand=result.brand,
        official_name=result.official_name or result.display_name,
        release_year=result.release_year,
        gender=result.gender_label or str(frag.get("gender") or ""),
        perfumer=str(frag.get("perfumer") or ""),
        description=result.description,
        image_url=result.image_url,
        fragrantica_url=result.fragrantica_url,
        fragrantica_en_url=result.fragrantica_en_url,
        accords=accords,
        notes=notes_obj if isinstance(notes_obj, PerfumeNotes) else PerfumeNotes(),
        similar_perfumes=list(frag.get("similar_perfumes") or []),
        metrics=metrics,
        enrichment_status="done" if result.fragrantica_url else "pending",
        enrichment_sources=sources,
    )
    if ph is not None:
        p.perfumehub_url = ph.url or result.perfumehub_url
        p.metrics.perfumehub_price_pln = ph.price_pln
        p.metrics.perfumehub_volume_ml = ph.volume_ml
        p.metrics.perfumehub_price_per_100ml = ph.price_per_100ml
        p.metrics.perfumehub_best_per_100ml = ph.best_per_100ml
        p.metrics.perfumehub_offer_count = ph.offer_count
        p.metrics.perfumehub_variant_label = ph.variant_label
        p.metrics.perfumehub_variants = [v.to_dict() for v in ph.variants]
        if "perfumehub" not in {s.casefold() for s in p.enrichment_sources}:
            p.enrichment_sources.append("PerfumeHub")
    elif result.perfumehub_url:
        p.perfumehub_url = result.perfumehub_url
    return p


# ------------------------------------------------------------------
# Główna pętla odkrywania
# ------------------------------------------------------------------
def _is_cancelled(cancel_event: threading.Event | None) -> bool:
    return cancel_event is not None and cancel_event.is_set()


def _iter_fragrantica_pages(
    http: HttpClient,
    criteria: DiscoveryCriteria,
    cancel_event: threading.Event | None,
):
    """Leniwie pobiera po 1 stronie listy perfum z Fragrantica.pl (grupa lub marka = ~50–65 pozycji naraz)."""
    seen_urls: set[str] = set()
    if criteria.source_mode == "fragrantica_brands":
        brands = [b.strip() for b in criteria.brands if b.strip()]
        for brand in brands:
            if _is_cancelled(cancel_event):
                return
            slugs = _candidate_brand_slugs(brand, brand_hint=brand)
            for slug in slugs[:2]:
                if _is_cancelled(cancel_event):
                    return
                url = f"https://www.fragrantica.pl/marki/{slug}.html"
                res = http.get(url, headers=DEFAULT_HEADERS)
                if res.cancelled:
                    return
                if not res.ok:
                    if res.blocked_reason:
                        yield brand, [], f"Fragrantica chwilowo ograniczyła dostęp: {res.blocked_reason}"
                        return
                    continue
                found = parse_fragrantica_brand_catalog_html(res.text)
                if found:
                    batch: list[tuple[str, str]] = []
                    for purl, title in found:
                        k = purl.lower()
                        if k not in seen_urls:
                            seen_urls.add(k)
                            batch.append((purl, title))
                    yield brand, batch, ""
                    break
        return

    slugs = [s.strip() for s in criteria.group_slugs if s.strip()] or list(_DEFAULT_POPULAR_GROUP_SLUGS)
    group_labels = dict(FRAGRANTICA_GROUPS)
    for slug in slugs:
        if _is_cancelled(cancel_event):
            return
        url = f"https://www.fragrantica.pl/grupy/{slug}.html"
        res = http.get(url, headers=DEFAULT_HEADERS)
        if res.cancelled:
            return
        if not res.ok:
            if res.blocked_reason:
                yield slug, [], f"Fragrantica chwilowo ograniczyła dostęp: {res.blocked_reason}"
                return
            continue
        batch = []
        for purl, title in parse_fragrantica_group_perfumes(res.text):
            k = purl.lower()
            if k not in seen_urls:
                seen_urls.add(k)
                batch.append((purl, title))
        yield group_labels.get(slug, slug), batch, ""


def _iter_perfumehub_pages(
    http: HttpClient,
    criteria: DiscoveryCriteria,
    cancel_event: threading.Event | None,
):
    """Leniwie pobiera po 1 stronie odlewek z PerfumeHub.pl dla marek z całego alfabetu A–Z."""
    brands = [b.strip() for b in criteria.brands if b.strip()]
    if brands:
        pool = brands
    else:
        pool = list(POPULAR_DISCOVERY_BRANDS)
        if criteria.shuffle_candidates and len(pool) > 1:
            random.shuffle(pool)

    seen_urls: set[str] = set()
    for brand in pool:
        if _is_cancelled(cancel_event):
            return
        q = f"odlewka {brand}"
        res = http.get("https://perfumehub.pl/search", params={"q": q}, headers=DEFAULT_HEADERS)
        if res.cancelled:
            return
        if not res.ok:
            if res.blocked_reason:
                yield brand, [], f"PerfumeHub chwilowo ograniczył dostęp: {res.blocked_reason}"
                return
            continue
        batch: list[tuple[str, str, str]] = []
        for purl, clean_name, g_hint in parse_perfumehub_decant_candidates(res.text):
            k = purl.lower()
            if k in seen_urls:
                continue
            if not _gender_hint_compatible(g_hint, criteria.allowed_genders):
                continue
            seen_urls.add(k)
            batch.append((purl, clean_name, g_hint))
        if batch:
            yield brand, batch, ""


def _fetch_fragrantica_page(
    http: HttpClient,
    url: str,
    *,
    cache: DiscoveryCache | None = None,
    norm_name_hint: str = "",
    require_full: bool = True,
) -> tuple[FragranticaData | None, str, bool, bool]:
    """Pobiera i parsuje stronę Fragrantica (z obsługą cache). Zwraca (data, blocked_reason, cancelled, from_cache)."""
    target_url = to_fragrantica_pl_url(url) or url
    if cache is not None:
        cached = cache.get_fragrantica(target_url, require_full=require_full)
        if cached is not None:
            return cached, "", False, True
    res = http.get(target_url, headers=DEFAULT_HEADERS)
    if res.cancelled:
        return None, "", True, False
    if not res.ok:
        return None, res.blocked_reason or "", False, False
    data = parse_fragrantica_html(res.text, target_url)
    if not is_valid_fragrantica_page(data, res.text):
        return None, "", False, False
    if cache is not None:
        disp = norm_name_hint or _format_display_name(
            str(data.get("brand") or ""),
            str(data.get("official_name") or ""),
        )
        cache.put_fragrantica(target_url, data, norm_name=strip_diacritics(disp).lower(), is_full=True)
    return data, "", False, False


def _has_price_100ml_filter(criteria: DiscoveryCriteria) -> bool:
    return bool(
        (criteria.min_price_per_100ml_pln is not None and criteria.min_price_per_100ml_pln > 0)
        or (criteria.max_price_per_100ml_pln is not None and criteria.max_price_per_100ml_pln > 0)
    )


def _evaluate_ph_variants(
    all_variants: list[PerfumeHubVariant],
    criteria: DiscoveryCriteria,
) -> tuple[list[PerfumeHubVariant], list[PerfumeHubVariant], str]:
    decants = filter_matching_decants(all_variants, criteria)
    bottles = filter_matching_bottles(all_variants, criteria)
    if criteria.require_decant and not decants:
        return decants, bottles, "no_decant"
    need_bottle = criteria.require_bottle or _has_price_100ml_filter(criteria)
    if need_bottle and not bottles:
        # Sprawdź, czy istniał flakon >= min_bottle_ml, ale odpadł przez cenę za 100 ml
        if _has_price_100ml_filter(criteria):
            any_size_ok = any(
                v.kind in ("flakon", "tester", "wkład")
                and not _DAMAGED_VAR_RE.search(v.label or "")
                and v.volume_ml > 0
                and v.price_pln > 0
                and v.volume_ml + 1e-6 >= criteria.min_bottle_ml
                for v in all_variants
            )
            if any_size_ok:
                return decants, bottles, "price_100ml"
        return decants, bottles, "no_bottle"
    return decants, bottles, "ok"


def _check_perfumehub_by_name(
    http: HttpClient,
    query: str,
    criteria: DiscoveryCriteria,
    *,
    fallback_queries: tuple[str, ...] = (),
    cancel_event: threading.Event | None = None,
    cache: DiscoveryCache | None = None,
) -> tuple[PerfumeHubData | None, list[PerfumeHubVariant], list[PerfumeHubVariant], str, str, bool, bool]:
    """Weryfikuje perfumy na PerfumeHub.pl PRZED wejściem w stronę Fragrantica.

    Zwraca `(ph_data, decants, bottles, status, blocked_reason, cancelled, from_cache)`.
    """
    cleaned_q = " ".join((query or "").strip().split())
    if not cleaned_q:
        return None, [], [], "not_found", "", False, False

    cache_key = strip_diacritics(cleaned_q).lower()
    if cache is not None:
        hit, cached_ph, cached_vars = cache.get_perfumehub(cache_key)
        if hit:
            if cached_ph is None:
                return None, [], [], "not_found", "", False, True
            decants, bottles, status = _evaluate_ph_variants(cached_vars, criteria)
            return cached_ph, decants, bottles, status, "", False, True

    if _is_cancelled(cancel_event):
        return None, [], [], "not_found", "", True, False

    cands, search_blocked, search_err, search_cancelled = search_perfumehub_candidates_ex(
        http, cleaned_q, fallback_queries=fallback_queries
    )
    if search_cancelled or _is_cancelled(cancel_event):
        return None, [], [], "not_found", "", True, False
    if search_blocked or search_err:
        return None, [], [], "fetch_error", search_blocked, False, False
    if not cands or cands[0].score < 0.35:
        if cache is not None:
            cache.put_perfumehub(cache_key, None, [])
        return None, [], [], "not_found", "", False, False

    saw_decant = False
    saw_bottle = False
    saw_price_100ml = False
    saw_http_error = False
    last_status = "not_found"
    best_ph: PerfumeHubData | None = None
    best_vars: list[PerfumeHubVariant] = []

    # Jeśli pierwszy kandydat ma bardzo wysokie dopasowanie (>= 0.70), nie marnuj drugiego zapytania HTTP
    max_to_check = 1 if cands[0].score >= 0.70 else 2
    for cand in cands[:max_to_check]:
        if cand.score < 0.35:
            break
        if _is_cancelled(cancel_event):
            return None, [], [], "not_found", "", True, False
        res = http.get(cand.url, headers=DEFAULT_HEADERS)
        if res.cancelled:
            return None, [], [], "not_found", "", True, False
        if not res.ok:
            if res.blocked_reason:
                return None, [], [], "not_found", res.blocked_reason, False, False
            saw_http_error = True
            continue
        ph_data, all_variants = extract_perfumehub_all_variants(res.text, cand.url)
        if not is_valid_perfumehub_page(ph_data) and not all_variants:
            saw_http_error = True
            continue
        if best_ph is None or len(all_variants) > len(best_vars):
            best_ph = ph_data
            best_vars = all_variants
        decants, bottles, status = _evaluate_ph_variants(all_variants, criteria)
        last_status = status
        if status == "price_100ml":
            saw_price_100ml = True
        if decants:
            saw_decant = True
        if bottles:
            saw_bottle = True
        if status == "ok":
            if cache is not None:
                cache.put_perfumehub(cache_key, ph_data, all_variants)
            return ph_data, decants, bottles, "ok", "", False, False

    if cache is not None and not saw_http_error:
        cache.put_perfumehub(cache_key, best_ph, best_vars)
    if best_ph is None and saw_http_error:
        return None, [], [], "fetch_error", "", False, False
    if criteria.require_decant and not saw_decant:
        return None, [], [], "no_decant", "", False, False
    if saw_price_100ml or last_status == "price_100ml":
        return None, [], [], "price_100ml", "", False, False
    if (criteria.require_bottle or _has_price_100ml_filter(criteria)) and not saw_bottle:
        return None, [], [], "no_bottle", "", False, False
    return None, [], [], "not_found", "", False, False


_ALGOLIA_APP_ID_RE = re.compile(r'"algoliaAppId"\s*:\s*"([A-Za-z0-9-]+)"')
_ALGOLIA_KEY_RE = re.compile(r"toAbby\s*=\s*['\"]([^'\"]+)['\"]")


def extract_fragrantica_algolia_creds(html: str) -> tuple[str, str]:
    """Wyciąga publiczne dane wyszukiwarki Fragrantica (/szukaj/) — (app_id, search_key)."""
    if not html:
        return "", ""
    m_id = _ALGOLIA_APP_ID_RE.search(html)
    m_key = _ALGOLIA_KEY_RE.search(html)
    if not m_id or not m_key:
        return "", ""
    return m_id.group(1).strip(), m_key.group(1).strip()


def _build_algolia_filters(criteria: DiscoveryCriteria) -> tuple[list[Any], list[str]]:
    facet_filters: list[Any] = []
    allowed = criteria.allowed_genders
    if allowed:
        spol_or: list[str] = []
        if "female" in allowed:
            spol_or.append("spol:female")
        if allowed & {"female_unisex", "unisex", "male_unisex"}:
            spol_or.append("spol:unisex")
        if "male" in allowed:
            spol_or.append("spol:male")
        if spol_or and len(spol_or) < 3:
            facet_filters.append(spol_or)

    brands = [b.strip() for b in criteria.brands if b.strip()]
    if brands:
        facet_filters.append([f"dizajner:{b}" for b in brands])

    numeric_filters: list[str] = []
    if criteria.min_rating > 0:
        numeric_filters.append(f"rating>={criteria.min_rating:.2f}")
    if criteria.min_votes > 0:
        numeric_filters.append(f"votes>={criteria.min_votes}")
    return facet_filters, numeric_filters


def _algolia_hit_to_fragrantica_data(hit: dict[str, Any]) -> tuple[FragranticaData, str, str]:
    """Konwertuje rekord z wyszukiwarki Fragrantica (/szukaj/) na FragranticaData + (clean_name, spol)."""
    brand = str(hit.get("dizajner") or "").strip()
    name = str(hit.get("naslov") or "").strip()
    slug = str(hit.get("slug") or "").strip().strip("/")
    pid = hit.get("id") or hit.get("objectID") or ""
    frag_url = f"https://www.fragrantica.pl/perfumy/{slug}-{pid}.html" if slug and pid else ""
    spol = str(hit.get("spol") or "").strip().lower()
    gender_hdr = (
        "Dla kobiet"
        if spol == "female"
        else ("Dla mężczyzn" if spol == "male" else ("Unisex" if spol == "unisex" else ""))
    )
    rating_raw = hit.get("rating")
    try:
        parsed_rating = round(float(rating_raw), 2) if rating_raw is not None else None
        rating_val: float | None = parsed_rating if (parsed_rating is not None and math.isfinite(parsed_rating)) else None
    except (TypeError, ValueError):
        rating_val = None
    try:
        votes_val = int(hit.get("votes") or 0)
    except (TypeError, ValueError):
        votes_val = 0
    year_val = str(hit.get("godina") or "").strip()
    if year_val == "0":
        year_val = ""
    thumb = str(hit.get("thumbnail") or "").strip()
    img_url = f"https://fimgs.net/mdimg/perfume/375x500.{pid}.jpg" if pid else thumb

    data: FragranticaData = {
        "fragrantica_url": frag_url,
        "brand": brand,
        "official_name": name,
        "release_year": year_val,
        "gender": gender_hdr,
        "image_url": img_url,
        "fragrantica_rating": rating_val,
        "fragrantica_votes": votes_val,
    }
    return data, _format_display_name(brand, name), spol


def _algolia_vote_buckets(min_votes: int) -> list[tuple[int, int | None]]:
    """Dzieli zakres głosów na rozłączne przedziały (<1000 trafień każdy), aby pobrać WSZYSTKIE tysiące wyników z Algolii."""
    edges = [10000, 3000, 1500, 800, 450, 250, 150, 80, 40, 20, 10, 0]
    lo_floor = max(0, int(min_votes))
    buckets: list[tuple[int, int | None]] = []
    upper: int | None = None
    for edge in edges:
        if edge <= lo_floor:
            buckets.append((lo_floor, upper))
            break
        buckets.append((edge, upper))
        upper = edge
    else:
        buckets.append((lo_floor, upper))
    return buckets


def _iter_fragrantica_search_pages(
    http: HttpClient,
    criteria: DiscoveryCriteria,
    cancel_event: threading.Event | None,
):
    """Pobiera kolejne strony (po 60 pozycji) z wyszukiwarki Fragrantica /szukaj/.

    Gdy liczba wyników przekracza okno 1000 trafień Algolii, automatycznie przechodzi po rozłącznych
    przedziałach liczby głosów, dzięki czemu skanuje WSZYSTKIE pasujące perfumy (tysiące pozycji).
    """
    res_init = http.get("https://www.fragrantica.pl/szukaj/", headers=DEFAULT_HEADERS)
    if res_init.cancelled:
        return
    if not res_init.ok:
        yield 0, 0, [], f"Nie udało się otworzyć fragrantica.pl/szukaj/ ({res_init.blocked_reason or res_init.error or res_init.status_code})"
        return
    app_id, api_key = extract_fragrantica_algolia_creds(res_init.text)
    if not app_id or not api_key:
        yield 0, 0, [], "Nie udało się odczytać konfiguracji wyszukiwarki Fragrantica (/szukaj/)."
        return

    facet_filters, base_numeric_filters = _build_algolia_filters(criteria)
    if not re.fullmatch(r"[A-Za-z0-9-]+", app_id):
        yield 0, 0, [], "Nieprawidłowy identyfikator algoliaAppId."
        return
    algolia_url = f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/fragrantica_perfumes/query"
    if not (safe_urlparse(algolia_url).hostname or "").endswith(".algolia.net"):
        yield 0, 0, [], "Nieprawidłowy host wyszukiwarki Fragrantica."
        return
    algolia_headers = {
        "X-Algolia-Application-Id": app_id,
        "X-Algolia-API-Key": api_key,
        "Referer": "https://www.fragrantica.pl/",
        "Origin": "https://www.fragrantica.pl",
        "Content-Type": "application/json",
    }

    max_pages = 1000
    seen_ids: set[str] = set()
    global_page = 0

    def _query_page(num_filters: list[str], page_num: int) -> tuple[dict[str, Any] | None, str]:
        payload: dict[str, Any] = {
            "query": "",
            "hitsPerPage": 60,
            "page": page_num,
            "facetFilters": facet_filters,
            "numericFilters": num_filters,
        }
        res_q = http.post_json(algolia_url, payload, headers=algolia_headers)
        if res_q.cancelled:
            return None, ""
        if not res_q.ok:
            return None, f"Błąd wyszukiwarki Fragrantica: {res_q.blocked_reason or res_q.error or res_q.status_code}"
        try:
            body = json.loads(res_q.text)
        except json.JSONDecodeError:
            return None, "Nieprawidłowa odpowiedź JSON z wyszukiwarki Fragrantica."
        return (body if isinstance(body, dict) else None), ""

    def _dedup_hits(raw_hits: list[Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for h in raw_hits:
            if not isinstance(h, dict):
                continue
            key = str(h.get("id") or h.get("objectID") or h.get("slug") or "")
            if key and key in seen_ids:
                continue
            if key:
                seen_ids.add(key)
            out.append(h)
        return out

    # Pierwsze zapytanie sprawdza łączną liczbę trafień (nbHits)
    first_body, err = _query_page(base_numeric_filters, 0)
    if err:
        yield 0, 0, [], err
        return
    if not first_body:
        return
    total_hits = int(first_body.get("nbHits") or 0)
    first_nb_pages = int(first_body.get("nbPages") or 1)
    first_hits = _dedup_hits(first_body.get("hits") or [])
    if not first_hits:
        return

    # Jeśli wszystko mieści się w oknie Algolii (<= 1000 trafień), paginujemy prosto
    if total_hits <= 1000:
        yield global_page, total_hits, first_hits, ""
        global_page += 1
        page = 1
        while page < first_nb_pages and global_page < max_pages:
            if _is_cancelled(cancel_event):
                return
            body, err = _query_page(base_numeric_filters, page)
            if err:
                yield global_page, total_hits, [], err
                return
            if not body:
                return
            hits = _dedup_hits(body.get("hits") or [])
            if not hits:
                return
            yield global_page, total_hits, hits, ""
            global_page += 1
            page += 1
        return

    # Powyżej 1000 trafień: najpierw oddajemy stronę 0, potem przechodzimy przez rozłączne przedziały głosów
    yield global_page, total_hits, first_hits, ""
    global_page += 1

    rating_filters = [f for f in base_numeric_filters if not f.startswith("votes")]
    bucket_stack: list[tuple[int, int | None]] = list(reversed(_algolia_vote_buckets(criteria.min_votes)))
    while bucket_stack and global_page < max_pages:
        if _is_cancelled(cancel_event):
            return
        lo_v, hi_v = bucket_stack.pop()
        bucket_filters = list(rating_filters)
        if lo_v > 0:
            bucket_filters.append(f"votes>={lo_v}")
        if hi_v is not None:
            bucket_filters.append(f"votes<{hi_v}")

        b_page = 0
        split_needed = False
        while global_page < max_pages:
            if _is_cancelled(cancel_event):
                return
            body, err = _query_page(bucket_filters, b_page)
            if err:
                yield global_page, total_hits, [], err
                return
            if not body:
                break
            if b_page == 0:
                b_nb_hits = int(body.get("nbHits") or 0)
                if b_nb_hits > 1000 and hi_v is not None and (hi_v - lo_v) > 1:
                    mid = (lo_v + hi_v) // 2
                    bucket_stack.append((lo_v, mid))
                    bucket_stack.append((mid, hi_v))
                    split_needed = True
                    break
            b_nb_pages = int(body.get("nbPages") or 1)
            raw_b_hits = body.get("hits") or []
            if not raw_b_hits:
                break
            hits = _dedup_hits(raw_b_hits)
            if hits:
                yield global_page, total_hits, hits, ""
                global_page += 1
            b_page += 1
            if b_page >= b_nb_pages:
                break
        if split_needed:
            continue


@dataclass
class _DiscoveryCtx:
    """Wspólny stan przebiegu wyszukiwania przekazywany do poszczególnych trybów Odkrywcy."""

    http: HttpClient
    criteria: DiscoveryCriteria
    progress: DiscoveryProgress
    results: list[DiscoveryResult]
    existing_checker: Callable[[str, str], bool] | None
    on_progress: Callable[[DiscoveryProgress], None] | None
    on_match: Callable[[DiscoveryResult], None] | None
    cancel_event: threading.Event | None
    cache: DiscoveryCache | None
    warning: str = ""

    def emit_progress(self) -> None:
        if self.on_progress is None:
            return
        p = self.progress
        self.on_progress(
            DiscoveryProgress(
                checked=p.checked,
                total_candidates=p.total_candidates,
                matched=p.matched,
                skipped_existing=p.skipped_existing,
                rejected_not_on_ph=p.rejected_not_on_ph,
                rejected_rating=p.rejected_rating,
                rejected_votes=p.rejected_votes,
                rejected_gender=p.rejected_gender,
                rejected_accords=p.rejected_accords,
                rejected_decant=p.rejected_decant,
                rejected_bottle=p.rejected_bottle,
                rejected_price_100ml=p.rejected_price_100ml,
                rejected_fetch=p.rejected_fetch,
                cache_hits=p.cache_hits,
                current_item=p.current_item,
                status_text=p.status_text,
            )
        )

    def cancelled(self) -> bool:
        return _is_cancelled(self.cancel_event)

    def record_match(
        self,
        frag_data: dict,
        ph_data: PerfumeHubData | None,
        decants: list[PerfumeHubVariant],
        bottles: list[PerfumeHubVariant],
    ) -> None:
        match_item = _build_discovery_result(frag_data, ph_data, decants, bottles)
        self.results.append(match_item)
        self.progress.matched = len(self.results)
        if self.on_match is not None:
            self.on_match(match_item)

    def bump_ph_rejection(self, status: str) -> None:
        if status == "not_found":
            self.progress.rejected_not_on_ph += 1
        elif status == "no_decant":
            self.progress.rejected_decant += 1
        elif status == "price_100ml":
            self.progress.rejected_price_100ml += 1
        elif status == "no_bottle":
            self.progress.rejected_bottle += 1
        elif status == "fetch_error":
            self.progress.rejected_fetch += 1


def _run_local_cache_mode(ctx: _DiscoveryCtx) -> DiscoverySummary:
    if ctx.cache is None:
        return DiscoverySummary(
            results=[],
            progress=DiscoveryProgress(status_text="Lokalny cache nie jest dostępny."),
            warning="Lokalny cache nie jest dostępny.",
        )
    criteria = ctx.criteria
    progress = ctx.progress
    pairs = ctx.cache.iter_cached_pairs(include_stubs=not bool(criteria.accord_keywords or (criteria.exclude_accords or "").strip()))
    progress.total_candidates = len(pairs)
    progress.status_text = f"Filtruję {len(pairs)} perfum z lokalnego cache (0 zapytań do sieci)..."
    ctx.emit_progress()

    brand_pats = [b.strip().casefold() for b in criteria.brands if b.strip()]
    need_ph_check = criteria.require_decant or criteria.require_bottle or _has_price_100ml_filter(criteria)
    for frag_data, ph_data, all_variants in pairs:
        if ctx.cancelled() or len(ctx.results) >= criteria.max_results:
            break
        brand_val = str(frag_data.get("brand") or "")
        if brand_pats and not any(bp in brand_val.casefold() for bp in brand_pats):
            continue
        disp = _format_display_name(
            str(frag_data.get("brand") or ""),
            str(frag_data.get("official_name") or ""),
        )
        progress.current_item = disp
        progress.cache_hits += 1

        if (
            criteria.exclude_existing
            and ctx.existing_checker is not None
            and ctx.existing_checker(disp, str(frag_data.get("fragrantica_url") or ""))
        ):
            progress.checked += 1
            progress.skipped_existing += 1
            continue

        ok_frag, reason = matches_fragrantica_criteria(frag_data, criteria)
        if not ok_frag:
            progress.checked += 1
            _bump_rejection(progress, reason)
            continue

        decants: list[PerfumeHubVariant] = []
        bottles: list[PerfumeHubVariant] = []
        if need_ph_check:
            if ph_data is None:
                progress.checked += 1
                progress.rejected_not_on_ph += 1
                continue
            decants, bottles, status = _evaluate_ph_variants(all_variants, criteria)
            if status != "ok":
                progress.checked += 1
                ctx.bump_ph_rejection(status)
                continue
        elif ph_data is not None:
            decants = filter_matching_decants(all_variants, criteria)
            bottles = filter_matching_bottles(all_variants, criteria)

        progress.checked += 1
        ctx.record_match(frag_data, ph_data, decants, bottles)

    if not pairs:
        ctx.warning = "Lokalny cache jest jeszcze pusty — uruchom najpierw odkrywanie z Fragrantica lub PerfumeHub."
    progress.status_text = (
        f"Zakończono (cache) — znaleziono {len(ctx.results)} pasujących perfum (sprawdzono {progress.checked})."
    )
    ctx.emit_progress()
    return DiscoverySummary(results=ctx.results, progress=progress, cancelled=ctx.cancelled(), warning=ctx.warning)


def _run_fragrantica_search_mode(ctx: _DiscoveryCtx) -> None:
    criteria = ctx.criteria
    progress = ctx.progress
    need_ph_check = criteria.require_decant or criteria.require_bottle or _has_price_100ml_filter(criteria)
    budget = max(1, criteria.max_checked)
    got_any_hit = False
    frag_html_paused = False
    need_accords = bool([k for k in criteria.accord_keywords if k.strip()]) or bool(
        [k for k in criteria.exclude_accords if k.strip()]
    )
    unisex_all_selected = {"female_unisex", "unisex", "male_unisex"}.issubset(criteria.allowed_genders)

    for page_idx, nb_hits, hits, page_warn in _iter_fragrantica_search_pages(ctx.http, criteria, ctx.cancel_event):
        if page_warn:
            ctx.warning = page_warn
            break
        if not hits:
            break
        got_any_hit = True
        progress.total_candidates = min(budget, nb_hits) if nb_hits > 0 else budget
        progress.status_text = (
            f"Fragrantica /szukaj/ strona {page_idx + 1} (w bazie {nb_hits} perfum ≥ {criteria.min_rating:.2f}, "
            f"≥ {criteria.min_votes} gł.) — sprawdzam PerfumeHub..."
        )
        ctx.emit_progress()

        for hit in hits:
            if ctx.cancelled() or len(ctx.results) >= criteria.max_results or progress.checked >= budget:
                break
            if not isinstance(hit, dict):
                continue
            frag_stub, clean_name, spol = _algolia_hit_to_fragrantica_data(hit)
            frag_url = str(frag_stub.get("fragrantica_url") or "")
            if not clean_name:
                continue
            progress.current_item = clean_name

            if criteria.exclude_existing and ctx.existing_checker is not None and ctx.existing_checker(clean_name, frag_url):
                progress.checked += 1
                progress.skipped_existing += 1
                ctx.emit_progress()
                continue

            need_full_frag = need_accords or (spol == "unisex" and not unisex_all_selected and bool(criteria.allowed_genders))
            cached_full_prefetched: FragranticaData | None = None
            if need_full_frag and frag_url and frag_html_paused:
                cached_full_prefetched = ctx.cache.get_fragrantica(frag_url, require_full=True) if ctx.cache is not None else None
                if cached_full_prefetched is None:
                    progress.checked += 1
                    progress.rejected_fetch += 1
                    ctx.emit_progress()
                    continue

            if ctx.cache is not None and frag_url:
                ctx.cache.put_fragrantica(
                    frag_url,
                    frag_stub,
                    norm_name=strip_diacritics(clean_name).lower(),
                    is_full=False,
                )

            ph_data = None
            decants: list[PerfumeHubVariant] = []
            bottles: list[PerfumeHubVariant] = []
            if need_ph_check:
                progress.status_text = f"Sprawdzam PerfumeHub: {clean_name}"
                ctx.emit_progress()
                ph_data, decants, bottles, ph_status, ph_blocked, cancelled_ph, from_ph_cache = (
                    _check_perfumehub_by_name(
                        ctx.http,
                        clean_name,
                        criteria,
                        cancel_event=ctx.cancel_event,
                        cache=ctx.cache,
                    )
                )
                if from_ph_cache:
                    progress.cache_hits += 1
                if cancelled_ph:
                    break
                if ph_blocked:
                    ctx.warning = f"PerfumeHub ograniczył dostęp: {ph_blocked}"
                    break
                if ph_status != "ok":
                    progress.checked += 1
                    ctx.bump_ph_rejection(ph_status)
                    ctx.emit_progress()
                    continue

            frag_final = frag_stub
            if need_full_frag and frag_url:
                if frag_html_paused:
                    if cached_full_prefetched is not None:
                        frag_final = cached_full_prefetched
                        progress.cache_hits += 1
                    else:
                        progress.checked += 1
                        progress.rejected_fetch += 1
                        ctx.emit_progress()
                        continue
                else:
                    progress.status_text = f"Weryfikuję płeć/akordy na Fragrantica: {clean_name}"
                    ctx.emit_progress()
                    fetched_frag, frag_blocked, cancelled_f, from_frag_cache = _fetch_fragrantica_page(
                        ctx.http, frag_url, cache=ctx.cache, norm_name_hint=clean_name, require_full=True
                    )
                    if from_frag_cache:
                        progress.cache_hits += 1
                    if cancelled_f:
                        break
                    if frag_blocked:
                        frag_html_paused = True
                        ctx.warning = (
                            f"Fragrantica chwilowo ograniczyła dostęp ({frag_blocked}) — "
                            "kontynuuję sprawdzanie pozycji niewymagających pełnej strony oraz wpisów z cache."
                        )
                        progress.checked += 1
                        progress.rejected_fetch += 1
                        ctx.emit_progress()
                        continue
                    if fetched_frag is None:
                        progress.checked += 1
                        progress.rejected_fetch += 1
                        ctx.emit_progress()
                        continue
                    frag_final = fetched_frag
            elif ctx.cache is not None and frag_url:
                cached_full = ctx.cache.get_fragrantica(frag_url, require_full=True)
                if cached_full is not None:
                    frag_final = cached_full
                    progress.cache_hits += 1

            ok_frag, reason = matches_fragrantica_criteria(frag_final, criteria)
            progress.checked += 1
            if not ok_frag:
                _bump_rejection(progress, reason)
                ctx.emit_progress()
                continue

            ctx.record_match(frag_final, ph_data, decants, bottles)
            ctx.emit_progress()

        if (
            (ctx.warning and not frag_html_paused)
            or (frag_html_paused and need_accords)
            or ctx.cancelled()
            or len(ctx.results) >= criteria.max_results
            or progress.checked >= budget
        ):
            break

    if not got_any_hit and not ctx.warning:
        ctx.warning = "Wyszukiwarka Fragrantica (/szukaj/) nie zwróciła perfum dla wybranych filtrów."


def _run_perfumehub_decants_mode(ctx: _DiscoveryCtx) -> None:
    criteria = ctx.criteria
    progress = ctx.progress
    budget = max(1, criteria.max_checked)
    progress.total_candidates = budget
    got_any = False

    for brand_label, page_batch, page_warning in _iter_perfumehub_pages(ctx.http, criteria, ctx.cancel_event):
        if page_warning:
            ctx.warning = page_warning
            break
        if not page_batch:
            continue
        got_any = True
        if criteria.shuffle_candidates and len(page_batch) > 1:
            random.shuffle(page_batch)
        remaining = budget - progress.checked
        if remaining <= 0:
            break
        page_slice = page_batch[:remaining]
        progress.status_text = f"PerfumeHub marka „{brand_label}” ({len(page_slice)} odlewek)..."
        ctx.emit_progress()

        for ph_url, clean_name, _g_hint in page_slice:
            if ctx.cancelled() or len(ctx.results) >= criteria.max_results or progress.checked >= budget:
                break
            progress.current_item = clean_name
            progress.status_text = f"Sprawdzam PerfumeHub: {clean_name}"
            ctx.emit_progress()

            if criteria.exclude_existing and ctx.existing_checker is not None and ctx.existing_checker(clean_name, ""):
                progress.checked += 1
                progress.skipped_existing += 1
                ctx.emit_progress()
                continue

            cache_key = strip_diacritics(clean_name).lower()
            ph_data: PerfumeHubData | None = None
            all_variants: list[PerfumeHubVariant] = []
            from_ph_cache = False
            if ctx.cache is not None:
                hit, c_ph, c_vars = ctx.cache.get_perfumehub(cache_key)
                if hit:
                    from_ph_cache = True
                    progress.cache_hits += 1
                    ph_data, all_variants = c_ph, c_vars

            if not from_ph_cache:
                if ctx.cancelled():
                    break
                res_ph = ctx.http.get(ph_url, headers=DEFAULT_HEADERS)
                if res_ph.cancelled:
                    break
                if not res_ph.ok:
                    progress.checked += 1
                    progress.rejected_fetch += 1
                    if res_ph.blocked_reason:
                        ctx.warning = f"PerfumeHub ograniczył dostęp: {res_ph.blocked_reason}"
                        break
                    ctx.emit_progress()
                    continue
                ph_data, all_variants = extract_perfumehub_all_variants(res_ph.text, ph_url)
                if not is_valid_perfumehub_page(ph_data) and not all_variants:
                    ph_data = None
                elif ctx.cache is not None:
                    ctx.cache.put_perfumehub(cache_key, ph_data, all_variants)

            if ph_data is None:
                progress.checked += 1
                progress.rejected_not_on_ph += 1
                ctx.emit_progress()
                continue

            decants, bottles, ph_status = _evaluate_ph_variants(all_variants, criteria)
            if ph_status != "ok":
                progress.checked += 1
                ctx.bump_ph_rejection(ph_status)
                ctx.emit_progress()
                continue

            progress.status_text = f"Sprawdzam Fragrantica: {clean_name}"
            ctx.emit_progress()
            search_q = _format_display_name(ph_data.brand, clean_name) if ph_data.brand else clean_name
            frag_cands = search_fragrantica_candidates(ctx.http, search_q, brand_hint=ph_data.brand)
            if ctx.cancelled():
                break
            if not frag_cands or frag_cands[0].score < 0.40:
                progress.checked += 1
                progress.rejected_fetch += 1
                ctx.emit_progress()
                continue

            frag_data, frag_blocked, cancelled, from_frag_cache = _fetch_fragrantica_page(
                ctx.http, frag_cands[0].url, cache=ctx.cache, norm_name_hint=clean_name
            )
            if from_frag_cache:
                progress.cache_hits += 1
            elif ctx.cancelled():
                break
            if cancelled:
                break
            if frag_blocked:
                ctx.warning = f"Fragrantica ograniczyła dostęp: {frag_blocked}"
                break
            if frag_data is None:
                progress.checked += 1
                progress.rejected_fetch += 1
                ctx.emit_progress()
                continue

            if criteria.exclude_existing and ctx.existing_checker is not None:
                disp = _format_display_name(str(frag_data.get("brand") or ""), str(frag_data.get("official_name") or ""))
                if ctx.existing_checker(disp, str(frag_data.get("fragrantica_url") or "")):
                    progress.checked += 1
                    progress.skipped_existing += 1
                    ctx.emit_progress()
                    continue

            ok_frag, reason = matches_fragrantica_criteria(frag_data, criteria)
            progress.checked += 1
            if not ok_frag:
                _bump_rejection(progress, reason)
                ctx.emit_progress()
                continue

            ctx.record_match(frag_data, ph_data, decants, bottles)
            ctx.emit_progress()

        if (
            ctx.warning
            or ctx.cancelled()
            or len(ctx.results) >= criteria.max_results
            or progress.checked >= budget
        ):
            break

    if not got_any and not ctx.warning:
        ctx.warning = "Nie znaleziono kandydatów na PerfumeHub.pl dla wybranych filtrów."


def _run_groups_brands_mode(ctx: _DiscoveryCtx) -> None:
    criteria = ctx.criteria
    progress = ctx.progress
    need_ph_check = criteria.require_decant or criteria.require_bottle or _has_price_100ml_filter(criteria)
    budget = max(1, criteria.max_checked)
    progress.total_candidates = budget
    got_any_candidate = False

    for page_label, page_entries, page_warning in _iter_fragrantica_pages(ctx.http, criteria, ctx.cancel_event):
        if page_warning:
            ctx.warning = page_warning
            break
        if not page_entries:
            continue
        got_any_candidate = True
        if criteria.shuffle_candidates and len(page_entries) > 1:
            random.shuffle(page_entries)

        remaining = budget - progress.checked
        if remaining <= 0:
            break
        page_slice = page_entries[:remaining]
        progress.status_text = f"Pobrano stronę „{page_label}” ({len(page_slice)} perfum) — sprawdzam PerfumeHub..."
        ctx.emit_progress()

        for frag_url, title in page_slice:
            if ctx.cancelled() or len(ctx.results) >= criteria.max_results or progress.checked >= budget:
                break
            progress.current_item = title or frag_url

            if criteria.exclude_existing and ctx.existing_checker is not None and ctx.existing_checker(title, frag_url):
                progress.checked += 1
                progress.skipped_existing += 1
                ctx.emit_progress()
                continue

            ph_data = None
            decants: list[PerfumeHubVariant] = []
            bottles: list[PerfumeHubVariant] = []
            if need_ph_check:
                progress.status_text = f"Sprawdzam PerfumeHub: {progress.current_item}"
                ctx.emit_progress()
                ph_data, decants, bottles, ph_status, ph_blocked, cancelled_ph, from_ph_cache = (
                    _check_perfumehub_by_name(
                        ctx.http,
                        title,
                        criteria,
                        cancel_event=ctx.cancel_event,
                        cache=ctx.cache,
                    )
                )
                if from_ph_cache:
                    progress.cache_hits += 1
                if cancelled_ph:
                    break
                if ph_blocked:
                    ctx.warning = f"PerfumeHub ograniczył dostęp: {ph_blocked}"
                    break
                if ph_status != "ok":
                    progress.checked += 1
                    ctx.bump_ph_rejection(ph_status)
                    ctx.emit_progress()
                    continue

            progress.status_text = f"Sprawdzam ocenę Fragrantica: {progress.current_item}"
            ctx.emit_progress()
            frag_data, frag_blocked, cancelled, from_frag_cache = _fetch_fragrantica_page(
                ctx.http, frag_url, cache=ctx.cache, norm_name_hint=title
            )
            if from_frag_cache:
                progress.cache_hits += 1
            elif ctx.cancelled():
                break
            if cancelled:
                break
            if frag_blocked:
                ctx.warning = f"Fragrantica ograniczyła dostęp: {frag_blocked}"
                break
            if frag_data is None:
                progress.checked += 1
                progress.rejected_fetch += 1
                ctx.emit_progress()
                continue

            ok_frag, reason = matches_fragrantica_criteria(frag_data, criteria)
            progress.checked += 1
            if not ok_frag:
                _bump_rejection(progress, reason)
                ctx.emit_progress()
                continue

            ctx.record_match(frag_data, ph_data, decants, bottles)
            ctx.emit_progress()

        if (
            ctx.warning
            or ctx.cancelled()
            or len(ctx.results) >= criteria.max_results
            or progress.checked >= budget
        ):
            break

    if not got_any_candidate and not ctx.warning:
        ctx.warning = "Nie znaleziono kandydatów na Fragrantica.pl dla wybranych filtrów."


def run_discovery(
    http: HttpClient,
    criteria: DiscoveryCriteria,
    *,
    existing_checker: Callable[[str, str], bool] | None = None,
    on_progress: Callable[[DiscoveryProgress], None] | None = None,
    on_match: Callable[[DiscoveryResult], None] | None = None,
    cancel_event: threading.Event | None = None,
    cache: DiscoveryCache | None = None,
) -> DiscoverySummary:
    """Uruchamia proces automatycznego odkrywania perfum wg zadanych kryteriów."""
    ctx = _DiscoveryCtx(
        http=http,
        criteria=criteria,
        progress=DiscoveryProgress(status_text="Pobieram pierwszą stronę kandydatów..."),
        results=[],
        existing_checker=existing_checker,
        on_progress=on_progress,
        on_match=on_match,
        cancel_event=cancel_event,
        cache=cache,
    )
    ctx.emit_progress()

    if criteria.source_mode == "local_cache":
        return _run_local_cache_mode(ctx)
    if criteria.source_mode == "fragrantica_search":
        _run_fragrantica_search_mode(ctx)
    elif criteria.source_mode == "perfumehub_decants":
        _run_perfumehub_decants_mode(ctx)
    else:
        _run_groups_brands_mode(ctx)

    cancelled_final = ctx.cancelled()
    ctx.progress.status_text = (
        f"Zatrzymano — znaleziono {len(ctx.results)} pasujących perfum."
        if cancelled_final
        else f"Zakończono — znaleziono {len(ctx.results)} pasujących perfum (sprawdzono {ctx.progress.checked})."
    )
    ctx.emit_progress()
    return DiscoverySummary(
        results=ctx.results,
        progress=ctx.progress,
        cancelled=cancelled_final,
        warning=ctx.warning,
    )


def _bump_rejection(progress: DiscoveryProgress, reason: str) -> None:
    if reason == "rating":
        progress.rejected_rating += 1
    elif reason == "votes":
        progress.rejected_votes += 1
    elif reason == "gender":
        progress.rejected_gender += 1
    elif reason == "accords":
        progress.rejected_accords += 1
    else:
        progress.rejected_fetch += 1
