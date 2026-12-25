"""Scoring i dobór najlepiej pasującego linku perfuma spośród wyników wyszukiwania."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from urllib.parse import unquote

from src.deduplicator import extract_signature
from src.text_utils import MULTIWORD_BRAND_TOKEN_PREFIXES
from src.url_utils import host_matches_domain, safe_urlparse


@dataclass
class CandidateLink:
    url: str
    title: str
    score: float


def _tokens_close(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) < 4 or len(b) < 4:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.85


_PL_CONC_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bekstrakt\s+perfum\b", re.IGNORECASE), "extrait de parfum"),
    (re.compile(r"\bwoda\s+perfumowana\b", re.IGNORECASE), "eau de parfum"),
    (re.compile(r"\bwoda\s+toaletowa\b", re.IGNORECASE), "eau de toilette"),
    (re.compile(r"\bwoda\s+kolo[nń]ska\b", re.IGNORECASE), "eau de cologne"),
    # Słowo „perfumy” w polskich tytułach ofert jest kategorią produktu tylko przy frazie płci/kategorii
    (re.compile(r"\bperfumy\s+(?:dla\s+m[eę][zż]czyzn|dla\s+kobiet|m[eę]skie|damskie|unisex)\b", re.IGNORECASE), " "),
    (
        re.compile(
            r"\b(?:dla\s+m[eę][zż]czyzn\s+i\s+kobiet|dla\s+kobiet\s+i\s+m[eę][zż]czyzn|"
            r"dla\s+m[eę][zż]czyzn|dla\s+kobiet|unisex)\b",
            re.IGNORECASE,
        ),
        " ",
    ),
    # Tokeny pojemności w tytułach/slugach PerfumeHub (np. "100 ml", "50ml", "3.4 fl. oz.")
    (re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:ml|fl\.?\s*oz)\b", re.IGNORECASE), " "),
)

_SLUG_SECTION_RE = re.compile(r"/(?:[a-z]{2}/)?(?:perfumy|perfume|perfumes|parfums)/", re.IGNORECASE)


_SLUG_HTML_SUFFIX_RE = re.compile(r"-\d+\.html$")
_SLUG_ID_SUFFIX_RE = re.compile(r"-\d+(?:\.html)?$")
# Celowo NIE dzielimy na gołym "cologne"/"perfume" w środku marki (np. "Atelier Cologne Orange Sanguine"),
# a wyłącznie na sufiksach Fragrantica ("... cologne - a fragrance ...", "... perfume | ...").
_TITLE_SPLIT_RE = re.compile(
    r"\s+(?:zapach|for\s+(?:men|women)|dla\s+(?:mężczyzn|kobiet)|a\s+(?:new\s+)?fragrance)\b"
    r"|\s+(?:cologne|perfume)\s*[-–—|»]"
    r"|\s+(?:cologne|perfume)\s*$"
    r"|»|\|",
    re.IGNORECASE,
)

def _leading_brand_prefix_len(tokens: list[str]) -> int:
    for prefix in MULTIWORD_BRAND_TOKEN_PREFIXES:
        n = len(prefix)
        if len(tokens) > n and tuple(tokens[:n]) == prefix:
            return n
    return 1


def _normalize_polish_product_text(text: str, *, keep_perfumy_as_parfum: bool = False) -> str:
    s = text
    if keep_perfumy_as_parfum:
        s = re.sub(r"\bperfumy\b", "parfum", s, flags=re.IGNORECASE)
    for pat, repl in _PL_CONC_REPLACEMENTS:
        s = pat.sub(repl, s)
    return s


def _score_candidate(query: str, title: str, url: str) -> float:
    """Ocenia jak dobrze znaleziony wynik odpowiada oczyszczonej nazwie perfuma.

    Kluczowe zabezpieczenia:
    - Dla "Lattafa Asad" faworyzuje "Asad Lattafa Perfumes" zamiast flankerów "Asad Bourbon"/"Asad Zanzibar".
    - Dla "Lattafa Nebras" lub "Yves Saint Laurent Nieistniejacy" odrzuca trafienia samej marki.
    """
    q_tokens, q_conc, q_flankers = extract_signature(query)
    if not q_tokens:
        return 0.0

    parsed_url = safe_urlparse(url)
    host = parsed_url.hostname or ""
    is_frag = host_matches_domain(host, "fragrantica.pl") or host_matches_domain(host, "fragrantica.com")
    is_parf = (
        host_matches_domain(host, "parfumo.com")
        or host_matches_domain(host, "parfumo.net")
        or host_matches_domain(host, "parfumo.de")
    )
    is_ph = host_matches_domain(host, "perfumehub.pl")

    slug_part = unquote(parsed_url.path)
    slug_part = _SLUG_HTML_SUFFIX_RE.sub("", slug_part)
    slug_part = _SLUG_SECTION_RE.sub(" ", slug_part)
    slug_part = slug_part.replace("/", " ").replace("-", " ")

    clean_title = _TITLE_SPLIT_RE.split(title, maxsplit=1)[0]
    if is_ph:
        keep_parfum = q_conc == "parfum"
        clean_title = _normalize_polish_product_text(clean_title, keep_perfumy_as_parfum=keep_parfum)
        slug_part = _normalize_polish_product_text(slug_part, keep_perfumy_as_parfum=keep_parfum)
    combined = f"{clean_title} {slug_part}"
    c_tokens, c_conc, c_flankers = extract_signature(combined)
    if not c_tokens:
        return 0.0

    q_set = set(q_tokens)
    c_set = set(c_tokens)
    exact_overlap = q_set & c_set
    matched_weight = float(len(exact_overlap))
    rem_q = [t for t in q_set if t not in exact_overlap]
    rem_c = [t for t in c_set if t not in exact_overlap]
    used_c: set[str] = set()
    for qt in rem_q:
        best_ct = ""
        for ct in rem_c:
            if ct not in used_c and _tokens_close(qt, ct):
                best_ct = ct
                break
        if best_ct:
            used_c.add(best_ct)
            matched_weight += 0.9
    if matched_weight <= 0.0:
        return 0.0

    # Nazwa zapachu (ostatni segment URL) MUSI pasować do słów zapytania innych niż marka.
    if is_frag or is_parf:
        segs = [x for x in parsed_url.path.split("/") if x]
        if len(segs) >= 3:
            brand_tokens = set(extract_signature(unquote(segs[-2]).replace("_", " "))[0])
            raw_last_seg = unquote(segs[-1])
            clean_last_seg = _SLUG_ID_SUFFIX_RE.sub("", raw_last_seg) if is_frag else raw_last_seg
            name_tokens = set(extract_signature(clean_last_seg.replace("_", " "))[0])
            distinct = [t for t in q_set if t not in brand_tokens]
            if distinct and not any(any(_tokens_close(t, n) for n in name_tokens) for t in distinct):
                return 0.0
    elif len(q_tokens) >= 2:
        # Ochrona przed trafieniem samej marki w PerfumeHub / Scento / innych źródłach (w tym marek 2–3 wyrazowych)
        prefix_len = _leading_brand_prefix_len(q_tokens)
        brand_prefix = set(q_tokens[:prefix_len])
        distinct_other = [t for t in q_tokens[prefix_len:] if t not in brand_prefix]
        if distinct_other and not any(any(_tokens_close(t, c) for c in c_set) for t in distinct_other):
            return 0.0

    recall = min(1.0, matched_weight / len(q_set))
    precision = min(1.0, matched_weight / len(c_set))
    score = (recall * 0.65) + (precision * 0.35)

    if q_conc and c_conc == q_conc:
        score += 0.15
    elif q_conc and c_conc and q_conc != c_conc:
        score -= 0.20

    extra_flankers = c_flankers - q_flankers
    missing_flankers = q_flankers - c_flankers
    if extra_flankers:
        score -= 0.25 * len(extra_flankers)
    if missing_flankers:
        score -= 0.30 * len(missing_flankers)

    if q_set == c_set:
        score += 0.25

    if host_matches_domain(host, "fragrantica.pl"):
        score += 0.03

    if missing_flankers:
        score = min(score, 0.39)

    return round(score, 4)
