"""Wyszukiwarka oraz modułowy parser HTML stron Parfumo (EN/DE: .com, .net, .de)."""

from __future__ import annotations

import json
import math
import re
from typing import TypedDict
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from src.enrichment._common import is_soft_blocked, make_soup
from src.enrichment.fragrantica import parse_int
from src.enrichment.http_client import DEFAULT_HEADERS, HttpClient, classify_supported_url, is_safe_http_url
from src.enrichment.scoring import CandidateLink, _score_candidate
from src.models import PerfumeNotes
from src.url_utils import parse_parfumo_path_parts, safe_urlparse

_CONC_PAT = re.compile(
    r"\b(Extrait de Parfum|Eau de Parfum Intense|Eau de Parfum|Eau de Toilette|Eau de Cologne|Pure Parfum|Elixir|Parfum)\b",
    re.IGNORECASE,
)

_PARFUMO_TYPE_MAP = {
    "scent": ("parfumo_scent", "parfumo_scent_votes"),
    "durability": ("parfumo_longevity", "parfumo_longevity_votes"),
    "sillage": ("parfumo_sillage", "parfumo_sillage_votes"),
    "bottle": ("parfumo_bottle", None),
    "pricing": ("parfumo_value", None),
}

# Wzorce do parsowania zwykłego tekstu skopiowanego z karty Parfumo (Ctrl+A -> Ctrl+C, EN/DE/PL)
_TEXT_RATING_SPECS: tuple[tuple[str, str | None, str], ...] = (
    ("parfumo_scent", "parfumo_scent_votes", r"(?:Scent|Duft|Zapach)"),
    ("parfumo_longevity", "parfumo_longevity_votes", r"(?:Longevity|Durability|Haltbarkeit|Trwałość)"),
    ("parfumo_sillage", "parfumo_sillage_votes", r"(?:Sillage|Projekcja)"),
    ("parfumo_bottle", None, r"(?:Bottle|Flakon|Butelka)"),
    (
        "parfumo_value",
        None,
        r"(?:Value(?:\s+for\s+money)?|Pricing|Preis[\s/\-]+Leistung|Stosunek\s+jakości\s+do\s+ceny|Cena\s*(?:/|do)\s*Jakość|Cena\s+do\s+jakości)",
    ),
)

_SCORE_NUM_PAT = r"(10(?:[.,]0)?|\d[.,]\d|\d)"
_VOTES_TAIL_PAT = re.compile(
    r"^\s*(?:/\s*10\s*)?[\(\[]?\s*(\d{1,3}(?:[.,\s\u00a0]\d{3})+|\d+)\s+(?:Ratings?|Bewertungen?|Ocen[ay]?|głos(?:y|ów)?)\b",
    re.IGNORECASE,
)
_SCALE_ZERO_TEN_PAT = re.compile(r"^\s+10(?:\s|$)")
_SPLIT_DEC_1_RE = re.compile(r"(\d)\s+([.,])\s*(\d)(?!\d)")
_SPLIT_DEC_2_RE = re.compile(r"(\d)([.,])\s+(\d)(?!\d)")
_HTML_SCALE_RE = re.compile(r"(?<![\d.,])0\s+10(?!\s*(?:Ratings?|Bewertungen?|Ocen[ay]?|głos(?:y|ów)?)\b)\b", re.IGNORECASE)
_HTML_SCORE_AND_VOTES_RE = re.compile(
    r"\b(10(?:[.,]0)?|\d[.,]\d|\d)\s+[\(\[]?\s*(\d{1,3}(?:[.,\s\u00a0]\d{3})+|\d+)\s+"
    r"(?:Ratings?|Bewertungen?|Ocen[ay]?|Głos(?:y|ów)?)\b",
    re.IGNORECASE,
)
_HTML_SCORE_DEC_RE = re.compile(r"\b(10(?:[.,]0)?|\d[.,]\d)\b")
_HTML_SCORE_INT_RE = re.compile(r"\b(10|\d)\b")
_HTML_VOTES_RE = re.compile(
    r"(?:^|[\s(\[])(\d{1,3}(?:[.,\s\u00a0]\d{3})+|\d+)\s+(?:Ratings?|Bewertungen?|Ocen[ay]?|Głos(?:y|ów)?)\b",
    re.IGNORECASE,
)
_HTML_VOTES_SPAN_RE = re.compile(
    r"[\(\[]?\s*(?:\d{1,3}(?:[.,\s\u00a0]\d{3})+|\d+)\s+(?:Ratings?|Bewertungen?|Ocen[ay]?|Głos(?:y|ów)?)\b[\)\]]?",
    re.IGNORECASE,
)
_IGNORED_RATING_ANCESTOR_CLASSES = frozenset({"review", "reviews", "comment", "comments", "statement", "statements", "modal"})
_TEXT_RATING_PATTERNS: tuple[tuple[str, str | None, re.Pattern[str]], ...] = tuple(
    (
        score_key,
        votes_key,
        re.compile(
            rf"(?i)(?:^|[\s|•·,;(\[])(?:{label_rx})(?:[ \t]*:[ \t]*|\s+){_SCORE_NUM_PAT}(?=$|[\s/|•·,;)\]])"
        ),
    )
    for score_key, votes_key, label_rx in _TEXT_RATING_SPECS
)
_WS_RE = re.compile(r"\s+")


class ParfumoData(TypedDict, total=False):
    parfumo_url: str
    parfumo_scent: float
    parfumo_scent_votes: int
    parfumo_longevity: float
    parfumo_longevity_votes: int
    parfumo_sillage: float
    parfumo_sillage_votes: int
    parfumo_bottle: float
    parfumo_value: float
    parfumo_masculine: float
    parfumo_modern: float
    concentration: str
    perfumer: str
    notes: PerfumeNotes
    image_url: str


def _is_inside_ignored_rating_container(el) -> bool:
    for parent in el.parents:
        if getattr(parent, "name", None) in (None, "[document]", "body", "html"):
            break
        classes = {str(c).lower() for c in (parent.get("class") or [])}
        if classes & _IGNORED_RATING_ANCESTOR_CLASSES:
            return True
        if "review" in str(parent.get("id") or "").lower():
            return True
    return False


def _parse_parfumo_ratings(soup: BeautifulSoup, page_text: str) -> ParfumoData:
    data: ParfumoData = {}
    for box in soup.select(".rating-item[data-type]"):
        if _is_inside_ignored_rating_container(box):
            continue
        dtype = str(box.get("data-type") or "").strip().lower()
        if dtype not in _PARFUMO_TYPE_MAP:
            continue
        score_key, votes_key = _PARFUMO_TYPE_MAP[dtype]
        if score_key in data:
            continue
        txt = box.get_text(" ", strip=True)
        txt = _SPLIT_DEC_1_RE.sub(r"\1.\3", txt)
        txt = _SPLIT_DEC_2_RE.sub(r"\1.\3", txt)

        # Usuwa etykietę skali „0 10” w dowolnym miejscu boksu, a następnie parsuje parę „ocena + głosy”
        txt_no_scale = _HTML_SCALE_RE.sub(" ", txt).strip()
        m_pair = _HTML_SCORE_AND_VOTES_RE.search(txt_no_scale)
        if m_pair:
            val = float(m_pair.group(1).replace(",", "."))
            if 0.0 <= val <= 10.0:
                data[score_key] = val  # type: ignore[literal-required]
            if votes_key:
                data[votes_key] = parse_int(_WS_RE.sub("", m_pair.group(2)))  # type: ignore[literal-required]
        else:
            if votes_key:
                m_votes = _HTML_VOTES_RE.search(txt_no_scale)
                if m_votes:
                    data[votes_key] = parse_int(_WS_RE.sub("", m_votes.group(1)))  # type: ignore[literal-required]
            # Usuń fragment „<N> Ratings/Bewertungen/Ocen”, aby liczba głosów bez oceny nie była brana za wynik (np. „5 Ratings” -> 5.0)
            txt_for_score = _HTML_VOTES_SPAN_RE.sub(" ", txt_no_scale).strip()
            m_score = _HTML_SCORE_DEC_RE.search(txt_for_score) or _HTML_SCORE_INT_RE.search(txt_for_score)
            if m_score:
                val = float(m_score.group(1).replace(",", "."))
                if 0.0 <= val <= 10.0:
                    data[score_key] = val  # type: ignore[literal-required]

    masc = _extract_pct_for_labels(page_text, _MASC_LABELS_RX)
    if masc is None:
        fem = _extract_pct_for_labels(page_text, _FEM_LABELS_RX)
        if fem is not None:
            masc = round(100.0 - fem, 1)
    if masc is not None:
        data["parfumo_masculine"] = max(0.0, min(100.0, masc))

    mod = _extract_pct_for_labels(page_text, _MOD_LABELS_RX)
    if mod is None:
        classic = _extract_pct_for_labels(page_text, _CLASSIC_LABELS_RX)
        if classic is not None:
            mod = round(100.0 - classic, 1)
    if mod is not None:
        data["parfumo_modern"] = max(0.0, min(100.0, mod))
    return data


def _parse_parfumo_notes(soup: BeautifulSoup) -> PerfumeNotes | None:
    notes_box = soup.select_one(".notes_list")
    if not notes_box:
        return None
    pnotes = PerfumeNotes()
    for blk in notes_box.select(".nb_t, .nb_m, .nb_b"):
        cls = " ".join(blk.get("class") or [])
        raw_els = blk.select(".clickable_note_img, span.nowrap")
        items: list[str] = []
        seen_els: set[int] = set()
        seen_txt: set[str] = set()
        for s in raw_els:
            if any(id(anc) in seen_els for anc in s.parents):
                continue
            txt = s.get_text(" ", strip=True)
            if not txt:
                continue
            cf = txt.casefold()
            if cf not in seen_txt:
                seen_txt.add(cf)
                seen_els.add(id(s))
                items.append(txt)
        if "nb_t" in cls:
            pnotes.top = items
        elif "nb_m" in cls:
            pnotes.middle = items
        elif "nb_b" in cls:
            pnotes.base = items
    return pnotes if pnotes.has_any() else None


def is_valid_parfumo_page(parsed: ParfumoData, html: str) -> bool:
    """Weryfikuje, czy odpowiedź HTTP 200 z Parfumo zawiera realne dane, a nie stronę Cloudflare."""
    if is_soft_blocked(html):
        return False
    return any(
        parsed.get(k) is not None
        for k in (
            "parfumo_scent",
            "parfumo_longevity",
            "parfumo_sillage",
            "parfumo_bottle",
            "parfumo_value",
            "parfumo_masculine",
            "parfumo_modern",
            "concentration",
            "perfumer",
            "notes",
            "image_url",
        )
    )


def _collect_clean_parfumo_text(root) -> str:
    """Zbiera tekst z drzewa DOM Parfumo w jednym przejściu top-down, pomijając recenzje, komentarze i komentarze HTML."""
    from bs4 import Comment, Doctype, NavigableString, ProcessingInstruction, Tag  # noqa: PLC0415

    ignored_tags = frozenset({"script", "style", "noscript", "template"})
    ignored_cls_tokens = frozenset({"review", "reviews", "comment", "comments", "statement", "statements", "modal"})
    parts: list[str] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, (Comment, Doctype, ProcessingInstruction)):
            continue
        if isinstance(node, NavigableString):
            txt = str(node).strip()
            if txt:
                parts.append(txt)
            continue
        if isinstance(node, Tag):
            if (node.name or "").lower() in ignored_tags:
                continue
            cls_list = node.get("class") or ()
            if any(str(c).lower() in ignored_cls_tokens for c in cls_list):
                continue
            node_id = str(node.get("id") or "").lower()
            if node_id and "review" in node_id:
                continue
            children = list(node.children)
            stack.extend(reversed(children))
    return " ".join(parts)


def parse_parfumo_html(html: str, url: str) -> ParfumoData:
    """Parsuje stronę zapachu z Parfumo (.com / .de / .net): oceny 0-10, Audience & Style, koncentracja, nos."""
    soup = make_soup(html)
    # Do ekstrakcji procentów (Audience & Style) odfiltruj recenzje, komentarze oraz <script>/<style>
    style_root = soup.select_one("main, #main, .p_details_holder") or soup
    page_text = _collect_clean_parfumo_text(style_root)

    data: ParfumoData = {"parfumo_url": url}
    data.update(_parse_parfumo_ratings(soup, page_text))

    conc_el = soup.select_one(".p_con, .label_a, .p_name_h1 span")
    if conc_el and (m_c := _CONC_PAT.search(conc_el.get_text(" ", strip=True))):
        data["concentration"] = m_c.group(1)
    if not data.get("concentration"):
        search_area = page_text[:6000]
        if m_c := _CONC_PAT.search(search_area):
            data["concentration"] = m_c.group(1)

    perfumers: list[str] = []
    for a in soup.select('a[href*="/Perfumers/"], a[href*="/Parfuemeure/"]'):
        name = a.get_text(" ", strip=True)
        if name and name.lower() not in ("perfumers", "parfümeure") and name not in perfumers:
            perfumers.append(name)
    if perfumers:
        data["perfumer"] = ", ".join(perfumers[:4])

    if pnotes := _parse_parfumo_notes(soup):
        data["notes"] = pnotes

    img = soup.select_one('img[itemprop="image"], img.p-main-img')
    if img and img.get("src"):
        abs_img = urljoin(url, str(img["src"]))
        if is_safe_http_url(abs_img):
            data["image_url"] = abs_img

    return data


_MASC_LABELS_RX = r"Masculine|Maskulin|Męskie|Męski|Mężczyźni"
_FEM_LABELS_RX = r"Feminine|Feminin|Damskie|Damski|Kobiety"
_MOD_LABELS_RX = r"Modern|Nowoczesne|Nowoczesny|Współczesne|Współczesny"
_CLASSIC_LABELS_RX = r"Classic|Klassisch|Klasyczne|Klasyczny"
_ALL_STYLE_LABELS = f"(?:{_MASC_LABELS_RX}|{_FEM_LABELS_RX}|{_MOD_LABELS_RX}|{_CLASSIC_LABELS_RX})"
_NEXT_STYLE_LABEL_RE = re.compile(
    rf"(?i)^[\s|•·,;/–—-]+{_ALL_STYLE_LABELS}(?![A-Za-zÀ-ž])(?!\s*:?\s*\d{{1,3}}\s*%)"
)
_PREV_STYLE_LABEL_RE = re.compile(rf"(?i)(?:^|[\s|•·,;(])(?:{_ALL_STYLE_LABELS})(?:[ \t]*:[ \t]*|\s+)$")
# Dowolne słowo tuż przed procentem - nieużywane; zamiast tego sprawdzamy parę "etykieta procent" w tej samej linii tuż za wartością
_AFTER_LABEL_PAIR_RE = re.compile(rf"(?i)^[ \t|]+(?:{_ALL_STYLE_LABELS})[ \t:]+\d{{1,3}}\s*%")
_STYLE_PAT_CACHE: dict[str, tuple[re.Pattern[str], re.Pattern[str]]] = {}
# Procent po innej etykiecie (np. "Fall 38% 38%" - wykres Parfumo dubluje wartosci w SVG) nalezy do tamtej etykiety
_PREV_STYLE_VALUE_RE = re.compile(r"(?i)[^\W\d_]{2,}[ \t:]*\d{1,3}\s*%[\s|]*$")


def _get_style_patterns(labels_regex: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
    pair = _STYLE_PAT_CACHE.get(labels_regex)
    if pair is None:
        pair = (
            re.compile(rf"(?i)(?:^|[\s|•·,;(])(?:{labels_regex})(?:[ \t]*:[ \t]*|\s+)(\d{{1,3}})\s*%"),
            re.compile(rf"(?i)(?:^|[\s|•·,;(])(\d{{1,3}})\s*%\s+(?:{labels_regex})(?=$|[\s|•·,;)])"),
        )
        _STYLE_PAT_CACHE[labels_regex] = pair
    return pair


_VOTES_WORD_PREFIX_RE = re.compile(r"^\s*(?:Ratings?|Bewertung(?:en)?|Ocen[ay]?|głos(?:ów|y)?)\b", re.IGNORECASE)


def _extract_pct_for_labels(text: str, labels_regex: str) -> float | None:
    """Wyciąga wartość procentową (0..100) stojącą tuż po lub tuż przed etykietą bez odwracania par DE/PL/EN."""
    re_after, re_before = _get_style_patterns(labels_regex)

    m_after = None
    after_val: float | None = None
    after_has_colon = False
    after_pair = False
    for cand in re_after.finditer(text):
        tail = text[cand.end() : cand.end() + 48]
        if _NEXT_STYLE_LABEL_RE.match(tail):
            continue
        v = float(cand.group(1))
        if 0.0 <= v <= 100.0:
            m_after = cand
            after_val = v
            after_has_colon = ":" in cand.group(0)
            after_pair = bool(_AFTER_LABEL_PAIR_RE.match(tail))
            break

    m_before = None
    before_val: float | None = None
    before_belongs_to_prev = False
    fallback_before: tuple[object, float, bool] | None = None
    for cand in re_before.finditer(text):
        v = float(cand.group(1))
        if 0.0 <= v <= 100.0:
            head_start = max(0, cand.start() - 32)
            head = text[head_start : cand.start() + (1 if cand.group(0)[:1].isspace() else 0)]
            belongs_prev = bool(_PREV_STYLE_LABEL_RE.search(head)) or bool(_PREV_STYLE_VALUE_RE.search(head))
            if belongs_prev:
                if fallback_before is None:
                    fallback_before = (cand, v, True)
                continue
            m_before = cand
            before_val = v
            before_belongs_to_prev = False
            break
    if m_before is None and fallback_before is not None:
        m_before, before_val, before_belongs_to_prev = fallback_before

    if after_val is not None and before_val is not None and m_before is not None and m_after is not None:
        # Gdy obie formy nakładają się na tę samą etykietę (np. „85% Maskulin 15% ...” lub „Classic 20% Modern 80%”),
        # rozstrzygnij wg dwukropka oraz tego, czy procent przed etykietą należał już do poprzedniej etykiety.
        if m_before.end() >= m_after.start():
            if after_has_colon or before_belongs_to_prev or after_pair:
                return after_val
            return before_val
        return before_val if m_before.start() < m_after.start() and not before_belongs_to_prev else after_val
    if after_val is not None:
        return after_val
    if before_val is not None:
        return before_val
    return None


def parse_parfumo_json_dict(obj: object) -> ParfumoData:
    """Waliduje i ekstraktuje oceny Parfumo ze zdekodowanego obiektu JSON (bez ponownego json.loads)."""
    if not isinstance(obj, dict) or not obj.get("moje_perfumy_parfumo"):
        return {}

    data: ParfumoData = {}
    for key in ("parfumo_scent", "parfumo_longevity", "parfumo_sillage", "parfumo_bottle", "parfumo_value"):
        raw_v = obj.get(key)
        if (
            isinstance(raw_v, (int, float))
            and not isinstance(raw_v, bool)
            and math.isfinite(raw_v)
            and 0.0 <= float(raw_v) <= 10.0
        ):
            data[key] = round(float(raw_v), 2)  # type: ignore[literal-required]
    for key in ("parfumo_scent_votes", "parfumo_longevity_votes", "parfumo_sillage_votes"):
        raw_v = obj.get(key)
        if (
            isinstance(raw_v, (int, float))
            and not isinstance(raw_v, bool)
            and math.isfinite(raw_v)
            and 0 <= float(raw_v) <= 10_000_000
        ):
            data[key] = int(raw_v)  # type: ignore[literal-required]
    for key in ("parfumo_masculine", "parfumo_modern"):
        raw_v = obj.get(key)
        if (
            isinstance(raw_v, (int, float))
            and not isinstance(raw_v, bool)
            and math.isfinite(raw_v)
            and 0.0 <= float(raw_v) <= 100.0
        ):
            data[key] = round(float(raw_v), 1)  # type: ignore[literal-required]
    raw_url = obj.get("parfumo_url")
    if isinstance(raw_url, str) and raw_url.strip():
        src, norm = classify_supported_url(raw_url.strip())
        if src == "parfumo" and norm:
            data["parfumo_url"] = norm
    return data


def _parse_parfumo_json_payload(text: str) -> tuple[bool, ParfumoData]:
    """Parsuje ładunek JSON wygenerowany przez skrypt Tampermonkey / bookmarklet MojePerfumy.

    Zwraca (czy_to_payload_moje_perfumy, sparsowane_pola).
    """
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return False, {}
    if not isinstance(obj, dict) or not obj.get("moje_perfumy_parfumo"):
        return False, {}
    return True, parse_parfumo_json_dict(obj)


def parse_parfumo_text(raw_text: str) -> ParfumoData:
    """Parsuje tekst skopiowany ze strony Parfumo (Ctrl+A -> Ctrl+C), JSON z Tampermonkey lub HTML.

    Obsługuje wersję angielską (parfumo.com), niemiecką (parfumo.de) oraz polskie etykiety.
    Zwraca wyłącznie rozpoznane pola (pusty słownik, jeśli schowek nie zawiera danych Parfumo).
    """
    text = (raw_text or "").strip()
    if not text:
        return {}

    # 1. Jeśli to ładunek JSON ze skryptu Tampermonkey / mostka, nie wpadaj w fallback regexów po surowym JSON-ie
    if text.startswith("{") and "moje_perfumy_parfumo" in text:
        is_mp_json, parsed_json = _parse_parfumo_json_payload(text)
        if is_mp_json:
            return parsed_json

    # 2. Jeśli użytkownik wkleił surowy HTML z Parfumo, użyj istniejącego parsera HTML
    if "<" in text and "rating-item" in text.lower():
        parsed_html = parse_parfumo_html(text, "")
        parsed_html.pop("parfumo_url", None)
        if parsed_html:
            return parsed_html

    # Łączy rozdzielone białymi znakami ułamki (np. "7\n.8" -> "7.8") i usuwa etykietę skali "0 10"
    text = _SPLIT_DEC_1_RE.sub(r"\1.\3", text)
    text = _SPLIT_DEC_2_RE.sub(r"\1.\3", text)
    ratings_text = _HTML_SCALE_RE.sub(" ", text)

    data: ParfumoData = {}

    for score_key, votes_key, pat in _TEXT_RATING_PATTERNS:
        best_score: float | None = None
        best_is_decimal = False
        best_votes: int | None = None
        for m in pat.finditer(ratings_text):
            raw_num = m.group(1)
            tail = ratings_text[m.end() : m.end() + 80]
            # Ochrona przed dopasowaniem etykiety skali „0 10” lub liczby głosów „10 Ratings” / „1 Bewertung”
            if raw_num == "0" and _SCALE_ZERO_TEN_PAT.match(tail):
                continue
            if _VOTES_WORD_PREFIX_RE.match(tail):
                continue
            val = float(raw_num.replace(",", "."))
            if not (0.0 <= val <= 10.0):
                continue
            m_votes = _VOTES_TAIL_PAT.match(tail)
            if m_votes:
                best_score = val
                if votes_key:
                    votes_raw = _WS_RE.sub("", m_votes.group(1))
                    best_votes = parse_int(votes_raw)
                break
            is_dec = "." in raw_num or "," in raw_num
            if best_score is None or (is_dec and not best_is_decimal):
                best_score = val
                best_is_decimal = is_dec
        if best_score is not None:
            data[score_key] = best_score  # type: ignore[literal-required]
        if votes_key and best_votes is not None:
            data[votes_key] = best_votes  # type: ignore[literal-required]

    masc = _extract_pct_for_labels(text, _MASC_LABELS_RX)
    if masc is None:
        fem = _extract_pct_for_labels(text, _FEM_LABELS_RX)
        if fem is not None:
            masc = round(100.0 - fem, 1)
    if masc is not None:
        data["parfumo_masculine"] = max(0.0, min(100.0, masc))

    mod = _extract_pct_for_labels(text, _MOD_LABELS_RX)
    if mod is None:
        classic = _extract_pct_for_labels(text, _CLASSIC_LABELS_RX)
        if classic is not None:
            mod = round(100.0 - classic, 1)
    if mod is not None:
        data["parfumo_modern"] = max(0.0, min(100.0, mod))

    return data


_PARFUMO_HOUSE_NOISE_RE = re.compile(r"\b(?:perfumes|fragrances|cosmetics|beauty)\b", re.IGNORECASE)
_PARFUMO_PARFUMS_NOISE_RE = re.compile(r"\bparfums\b", re.IGNORECASE)
_PARFUMO_EXTRACT_RE = re.compile(r"\bextract\b", re.IGNORECASE)
_PARFUMO_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_PARFUMO_SEARCH_CONC_RE = re.compile(
    r"\b(?:extrait\s+de\s+parfum|extract\s+de\s+parfum|eau\s+de\s+parfum|eau\s+de\s+toilette|"
    r"eau\s+de\s+cologne|pure\s+parfum|extrait|extract|parfum|edp|edt|edc)\b",
    re.IGNORECASE,
)


def build_parfumo_search_queries(query: str) -> list[str]:
    """Buduje uporządkowaną listę zapytań do wyszukiwarki Parfumo (od najdokładniejszego do bezpiecznych fallbacków).

    Parfumo wymaga wystąpienia WSZYSTKICH słów z parametru `filter=`, więc dopiski takie jak
    'Perfumes' ('Riiffs Perfumes Noor'), angielskie 'Extract' ('Guerlain Vol de Nuit Extract'),
    rocznik ('2024') czy stężenie ('EDP'/'Extrait') potrafią dać 0 wyników.
    Każdy fallback zachowuje co najmniej 2 słowa i nigdy nie wycina nazw flankerów (Intense, Elixir, Noir itd.).
    """
    base = _WS_RE.sub(" ", (query or "").strip())
    if not base:
        return []

    variants: list[str] = []
    seen: set[str] = set()

    def _add(cand: str) -> None:
        cleaned = _WS_RE.sub(" ", cand).strip(" -–—,:;")
        if not cleaned:
            return
        if variants and len(cleaned.split()) < 2:
            return
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            variants.append(cleaned)

    # 1. Oryginalne zapytanie
    _add(base)

    # 2. Usunięcie angielskich sufiksów marek ('Perfumes', 'Fragrances'), rocznika oraz Extract -> Extrait
    q_clean = _PARFUMO_HOUSE_NOISE_RE.sub(" ", base)
    q_clean = _PARFUMO_EXTRACT_RE.sub("Extrait", q_clean)
    q_clean_no_year = _PARFUMO_YEAR_RE.sub(" ", q_clean)
    if len(q_clean_no_year.split()) >= 2:
        q_clean = q_clean_no_year
    _add(q_clean)

    # 3. Bez stężenia w filtrze wyszukiwania (scoring nadal ocenia przeciwko pełnemu oryginalnemu zapytaniu!)
    q_no_conc = _PARFUMO_SEARCH_CONC_RE.sub(" ", q_clean)
    _add(q_no_conc)

    # 4. Ostateczny fallback: usunięcie słowa 'Parfums' (np. gdy Fragrantica dopisała 'Parfums' do nazwy marki)
    if _PARFUMO_PARFUMS_NOISE_RE.search(q_no_conc):
        _add(_PARFUMO_PARFUMS_NOISE_RE.sub(" ", q_no_conc))

    return variants


def _parse_parfumo_search_cards(html: str, original_query: str) -> list[CandidateLink]:
    soup = make_soup(html)
    candidates: dict[str, CandidateLink] = {}
    skip_segments = ("/tops/", "/trends", "/dupes", "/new", "/all", "/brands/")

    card_els = soup.select(".p-boxes .p-box, #search_results .p-box, .p-box")
    if not card_els:
        card_els = soup.select("main .col, #main .col")
    for card in card_els[:40]:
        perfume_link = None
        brand_name = ""
        perfume_name = ""
        for a in card.select('a[href*="/Perfumes/"], a[href*="/Parfums/"]'):
            raw_href = urljoin("https://www.parfumo.com", str(a.get("href", "")))
            clean_href = raw_href.split("#", 1)[0].split("?", 1)[0]
            src, norm_href = classify_supported_url(clean_href)
            if src != "parfumo" or not norm_href:
                continue
            href_low = norm_href.lower()
            if any(seg in href_low for seg in skip_segments):
                continue
            b_seg, n_seg = parse_parfumo_path_parts(norm_href, exact_depth=True)
            if b_seg and n_seg:
                txt = a.get_text(" ", strip=True)
                perfume_link = perfume_link or norm_href
                if txt and not perfume_name:
                    perfume_name = txt
            else:
                parts = [p for p in safe_urlparse(norm_href).path.split("/") if p]
                for idx, seg in enumerate(parts):
                    if seg.lower() in ("perfumes", "parfums") and len(parts) - idx == 2:
                        txt = a.get_text(" ", strip=True)
                        if txt and not brand_name:
                            brand_name = txt
                        break
        if perfume_link:
            conc_badge = card.select_one(".label_a, .p_con")
            conc_txt = conc_badge.get_text(" ", strip=True) if conc_badge else ""
            full_title = f"{brand_name} {perfume_name}".strip() or perfume_name or perfume_link
            if conc_txt and conc_txt.casefold() not in full_title.casefold():
                full_title = f"{full_title} {conc_txt}".strip()
            sc = _score_candidate(original_query, full_title, perfume_link)
            if sc > 0 and (perfume_link not in candidates or sc > candidates[perfume_link].score):
                candidates[perfume_link] = CandidateLink(url=perfume_link, title=full_title, score=sc)

    return sorted(candidates.values(), key=lambda c: c.score, reverse=True)


def search_parfumo_candidates(http: HttpClient, query: str) -> list[CandidateLink]:
    """Wyszukuje kandydatów w wyszukiwarce Parfumo z bezpiecznymi zapytaniami fallback (z Circuit Breakerem)."""
    queries = build_parfumo_search_queries(query)
    if not queries:
        return []

    merged: dict[str, CandidateLink] = {}
    for search_q in queries:
        res = http.get(
            "https://www.parfumo.com/s_perfumes_x.php",
            params={"in": 1, "filter": search_q},
            headers=DEFAULT_HEADERS,
        )
        if not res.ok:
            if res.cancelled or http.breaker.is_open("parfumo.com")[0]:
                break
            continue
        for cand in _parse_parfumo_search_cards(res.text, query):
            prev = merged.get(cand.url)
            if prev is None or cand.score > prev.score:
                merged[cand.url] = cand
        if merged and max(c.score for c in merged.values()) >= 0.45:
            break

    return sorted(merged.values(), key=lambda c: c.score, reverse=True)
