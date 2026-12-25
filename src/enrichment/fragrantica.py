"""Wyszukiwarka linków (DDG/Bing) oraz modułowy parser HTML stron Fragrantica.pl i Fragrantica.com."""

from __future__ import annotations

import base64
import html as html_lib
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, TypedDict
from urllib.parse import parse_qs, unquote, urljoin
from weakref import WeakKeyDictionary

from bs4 import BeautifulSoup

from src.enrichment._common import is_soft_blocked, make_soup
from src.enrichment.http_client import DEFAULT_HEADERS, SEARCH_HEADERS, HttpClient, is_safe_http_url
from src.enrichment.scoring import CandidateLink, _score_candidate
from src.models import Accord, PerfumeNotes
from src.text_utils import KNOWN_MULTIWORD_BRANDS, strip_diacritics
from src.url_utils import css_color_to_hex, host_matches_domain, parse_parfumo_path_parts, safe_urlparse

FRAGRANTICA_PERFUME_URL_RE = re.compile(
    r"^https?://(?:www\.)?fragrantica\.(?:pl|com)/(?:perfumy|perfume)/[^/?#]+/[^/?#]+-\d+\.html(?:[?#].*)?$",
    re.IGNORECASE,
)

_FRAGRANTICA_COM_PERFUME_RE = re.compile(
    r"^https?://(?:www\.)?fragrantica\.com/perfume/([^/?#]+/[^/?#]+-\d+\.html)(?:[?#].*)?$",
    re.IGNORECASE,
)


_FRAGRANTICA_PL_PERFUME_RE = re.compile(
    r"^https?://(?:www\.)?fragrantica\.pl/perfumy/([^?#]+)$",
    re.IGNORECASE,
)


def to_fragrantica_pl_url(url: str) -> str:
    """Zamienia adres perfum fragrantica.com/perfume/... na odpowiednik fragrantica.pl/perfumy/..."""
    m = _FRAGRANTICA_COM_PERFUME_RE.match(url.strip())
    if not m:
        return ""
    return f"https://www.fragrantica.pl/perfumy/{m.group(1)}"


def to_fragrantica_com_url(url: str) -> str:
    """Zamienia adres perfum fragrantica.pl/perfumy/... na odpowiednik fragrantica.com/perfume/..."""
    m = _FRAGRANTICA_PL_PERFUME_RE.match(url.strip())
    if not m:
        return ""
    return f"https://www.fragrantica.com/perfume/{m.group(1)}"

GENDER_KEYS = ("male", "male_unisex", "unisex", "female_unisex", "female")
GENDER_LABELS = {
    "male": "Męski",
    "male_unisex": "Unisex w stronę męską",
    "unisex": "Unisex",
    "female_unisex": "Unisex w stronę damską",
    "female": "Damski",
}


class FragranticaData(TypedDict, total=False):
    fragrantica_url: str
    fragrantica_en_url: str
    brand: str
    official_name: str
    release_year: str
    gender: str
    perfumer: str
    description: str
    image_url: str
    fragrantica_rating: float | None
    fragrantica_votes: int
    accords: list[Accord]
    notes: PerfumeNotes
    similar_perfumes: list[str]
    vote_stats: dict[str, Any]


def gender_label_from_votes(votes: dict[str, float]) -> str:
    """Zamienia głosy płci na polską etykietę (najczęściej wybierana kategoria)."""
    if not votes:
        return ""
    best = max(GENDER_KEYS, key=lambda k: votes.get(k, 0))
    return GENDER_LABELS[best] if votes.get(best, 0) > 0 else ""


def _decode_ddg_href(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = safe_urlparse(href)
    if host_matches_domain(parsed.hostname or "", "duckduckgo.com") and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        uddg = qs.get("uddg", [""])[0]
        if uddg:
            return unquote(uddg)
    return href


def _decode_bing_href(href: str) -> str:
    if not href:
        return ""
    parsed = safe_urlparse(href)
    if host_matches_domain(parsed.hostname or "", "bing.com") and parsed.path.startswith("/ck/a"):
        qs = parse_qs(parsed.query)
        u_val = qs.get("u", [""])[0]
        if u_val.startswith("a1"):
            b64 = u_val[2:]
            b64 += "=" * (-len(b64) % 4)
            try:
                return base64.urlsafe_b64decode(b64).decode("utf-8", errors="ignore")
            except (ValueError, UnicodeDecodeError):
                return href
    return href


_FLOAT_RE = re.compile(r"\d+(?:[.,]\d+)?")
_NON_DIGIT_RE = re.compile(r"[^\d]")
_NOTES_SPLIT_RE = re.compile(r",\s*|\s+i\s+|\s+and\s+")
_NOTES_DESC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("top", re.compile(r"(?:Nutami\s+głowy\s+są|Nutą\s+głowy\s+jest|Top\s+notes?\s+(?:are|is))\s+([^;.]+)", re.IGNORECASE)),
    (
        "middle",
        re.compile(
            r"(?:nutami\s+serca\s+są|nutą\s+serca\s+jest|middle\s+notes?\s+(?:are|is)|heart\s+notes?\s+(?:are|is))\s+([^;.]+)",
            re.IGNORECASE,
        ),
    ),
    ("base", re.compile(r"(?:nutami\s+bazy\s+są|nutą\s+bazy\s+jest|base\s+notes?\s+(?:are|is))\s+([^;.]+)", re.IGNORECASE)),
    (
        "general",
        re.compile(
            r"(?:(?:Perfumy|Kompozycja)\s+zawieraj[ąa]\s+taki[e]?\s+składnik[i]?,?\s+jak|"
            r"The\s+fragrance\s+features|Fragrance\s+notes\s+(?:are|include))\s+([^;.]+)",
            re.IGNORECASE,
        ),
    ),
)
_PERFUME_VOTES_RE = re.compile(r"""perfume-votes=(?:"([^"]+)"|'([^']+)')""")
_URL_PARTS_RE = re.compile(r"/(?:perfumy|perfume)/([^/]+)/([^/]+)-(\d+)\.html", re.IGNORECASE)
_FAST_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


def parse_float(text: str | None) -> float | None:
    if not text:
        return None
    m = _FLOAT_RE.search(text.replace("\xa0", " "))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", "."))
    except ValueError:
        return None


def parse_int(text: str | None) -> int:
    if not text:
        return 0
    digits = _NON_DIGIT_RE.sub("", text)
    return int(digits) if digits else 0


def _parse_notes_from_description(desc: str) -> PerfumeNotes:
    """Wyciąga nuty zapachowe z opisowego zdania Fragrantica (PL i EN)."""
    notes = PerfumeNotes()

    def _split_list(chunk: str) -> list[str]:
        chunk = chunk.strip(" .;")
        parts = _NOTES_SPLIT_RE.split(chunk)
        return [p.strip(" .;") for p in parts if p.strip(" .;")]

    for attr, pat in _NOTES_DESC_PATTERNS:
        if attr == "general" and notes.has_any():
            continue
        m = pat.search(desc)
        if m:
            setattr(notes, attr, _split_list(m.group(1)))
    return notes


def _aggregate_fragrantica_review_votes(html: str) -> dict[str, Any]:
    """Agreguje wbudowane w HTML głosy recenzentów na pory roku, porę dnia, płeć, trwałość i projekcję."""
    raw_votes = [m[0] or m[1] for m in _PERFUME_VOTES_RE.findall(html)]
    if not raw_votes:
        return {}

    season_counts = {"winter": 0, "spring": 0, "summer": 0, "autumn": 0}
    day_night = {"day": 0, "night": 0}
    gender_counts = {k: 0 for k in GENDER_KEYS}
    longevities: list[int] = []
    sillages: list[int] = []

    for raw in raw_votes:
        try:
            obj = json.loads(html_lib.unescape(raw))
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        for k in season_counts:
            if obj.get(k):
                season_counts[k] += 1
        for k in day_night:
            if obj.get(k):
                day_night[k] += 1
        g = obj.get("gender")
        if g in gender_counts:
            gender_counts[g] += 1
        lon = obj.get("longevity")
        if isinstance(lon, (int, float)) and not isinstance(lon, bool) and 1 <= lon <= 5:
            longevities.append(int(lon))
        sil = obj.get("sillage")
        if isinstance(sil, (int, float)) and not isinstance(sil, bool) and 1 <= sil <= 5:
            sillages.append(int(sil))

    result: dict[str, Any] = {}
    if max_season := max(season_counts.values(), default=0):
        result["seasons"] = {k: round((v / max_season) * 100.0, 1) for k, v in season_counts.items()}
    if max_dn := max(day_night.values(), default=0):
        result["time_of_day"] = {k: round((v / max_dn) * 100.0, 1) for k, v in day_night.items()}
    if (g_total := sum(gender_counts.values())) >= 5:
        result["gender_votes"] = {k: round(v * 100.0 / g_total, 1) for k, v in gender_counts.items()}
    if longevities:
        result["longevity_score_5"] = round(sum(longevities) / len(longevities), 2)
    if sillages:
        result["sillage_score_5"] = round(sum(sillages) / len(sillages), 2)
    return result


_HAS_WOMEN_RE = re.compile(r"\bwomen\b|kobiet", re.IGNORECASE)
_HAS_MEN_RE = re.compile(r"\bmen\b|mężczyzn|mezczyzn", re.IGNORECASE)


def _infer_gender_from_text(text: str) -> str:
    has_w = bool(_HAS_WOMEN_RE.search(text))
    has_m = bool(_HAS_MEN_RE.search(text))
    if has_w and has_m:
        return "Unisex"
    if has_m:
        return "Dla mężczyzn"
    if has_w:
        return "Dla kobiet"
    return ""


def _extract_alternate_urls(soup: BeautifulSoup, url: str) -> FragranticaData:
    data: FragranticaData = {}
    hostname = safe_urlparse(url).hostname or ""
    is_pl = host_matches_domain(hostname, "fragrantica.pl")
    if is_pl:
        data["fragrantica_url"] = url
        alt = soup.find("link", rel="alternate", hreflang="en")
        if alt and alt.get("href"):
            abs_alt = urljoin(url, str(alt["href"]))
            alt_host = safe_urlparse(abs_alt).hostname or ""
            if (
                is_safe_http_url(abs_alt)
                and host_matches_domain(alt_host, "fragrantica.com")
                and FRAGRANTICA_PERFUME_URL_RE.search(abs_alt)
            ):
                data["fragrantica_en_url"] = abs_alt
    else:
        data["fragrantica_en_url"] = url
        alt = soup.find("link", rel="alternate", hreflang="pl")
        if alt and alt.get("href"):
            abs_alt = urljoin(url, str(alt["href"]))
            alt_host = safe_urlparse(abs_alt).hostname or ""
            if (
                is_safe_http_url(abs_alt)
                and host_matches_domain(alt_host, "fragrantica.pl")
                and FRAGRANTICA_PERFUME_URL_RE.search(abs_alt)
            ):
                data["fragrantica_url"] = abs_alt
    return data


def _extract_url_parts(url: str) -> tuple[str, str, str]:
    m_url = _URL_PARTS_RE.search(url)
    if not m_url:
        return "", "", ""
    return (
        unquote(m_url.group(1)).replace("-", " "),
        unquote(m_url.group(2)).replace("-", " "),
        m_url.group(3),
    )


def _extract_brand_and_official_name(
    soup: BeautifulSoup, url_brand: str, url_name: str
) -> tuple[str, str, str]:
    h1 = soup.find("h1")
    h1_text = h1.get_text(" ", strip=True) if h1 else ""
    brand_el = (
        soup.select_one('[itemprop="brand"] [itemprop="name"]')
        or soup.select_one('span[itemprop="brand"]')
        or soup.select_one('a[href*="/projektanci/"]')
        or soup.select_one('a[href*="/designers/"]')
    )
    brand_txt = brand_el.get_text(" ", strip=True) if brand_el else url_brand
    if brand_txt and brand_txt.lower() in ("projektanci", "designers", "marki"):
        brand_txt = url_brand
    brand = brand_txt or url_brand

    official = url_name
    if h1_text:
        cleaned_h1 = re.sub(
            r"\s+(?:dla\s+mężczyzn\s+i\s+kobiet|dla\s+kobiet\s+i\s+mężczyzn|dla\s+mężczyzn|dla\s+kobiet|"
            r"for\s+women\s+and\s+men|for\s+men\s+and\s+women|for\s+men|for\s+women).*$",
            "",
            h1_text,
            flags=re.IGNORECASE,
        ).strip()
        if cleaned_h1:
            official = cleaned_h1

    return brand, official, _infer_gender_from_text(h1_text)


def _extract_description_and_year(soup: BeautifulSoup, data: FragranticaData) -> str:
    desc_el = soup.select_one('[itemprop="description"]')
    desc = desc_el.get_text(" ", strip=True) if desc_el else ""
    if desc:
        data["description"] = desc
        m_year = re.search(r"(?:wydan[ye]\s+w|launched\s+in|w\s+roku)\s+((?:18|19|20)\d{2})", desc, re.IGNORECASE)
        if m_year:
            data["release_year"] = m_year.group(1)
        if not data.get("gender") and (g_desc := _infer_gender_from_text(desc)):
            data["gender"] = g_desc

    if not data.get("release_year") and soup.title:
        title_years = re.findall(r"\b((?:19|20)\d{2})\b", soup.title.get_text(" ", strip=True))
        if title_years:
            data["release_year"] = title_years[-1]
    return desc


def _extract_image_ratings_and_perfumers(
    soup: BeautifulSoup, url: str, perfume_id_num: str, data: FragranticaData
) -> None:
    img_el = soup.select_one('img[itemprop="image"]')
    if img_el and img_el.get("src"):
        abs_img = urljoin(url, str(img_el["src"]))
        if is_safe_http_url(abs_img):
            data["image_url"] = abs_img
    elif perfume_id_num:
        data["image_url"] = f"https://fimgs.net/mdimg/perfume-thumbs/375x500.{perfume_id_num}.jpg"

    rv = soup.select_one('[itemprop="ratingValue"]')
    rc = soup.select_one('[itemprop="ratingCount"]')
    if rv:
        data["fragrantica_rating"] = parse_float(rv.get_text(strip=True))
    if rc:
        data["fragrantica_votes"] = parse_int(rc.get_text(strip=True))

    perfumers: list[str] = []
    for a in soup.select('a[href*="/nosy/"], a[href*="/noses/"]'):
        if str(a.get("href", "")).endswith(".html"):
            name = a.get_text(" ", strip=True)
            if name and name not in perfumers:
                perfumers.append(name)
    if perfumers:
        data["perfumer"] = ", ".join(perfumers)


def _parse_identity(soup: BeautifulSoup, url: str) -> tuple[FragranticaData, str, str]:
    """Wyciąga linki alternate, markę, nazwę oficjalną, płeć, rok wydania, opis, ocenę, perfumiarza i obraz."""
    data = _extract_alternate_urls(soup, url)
    url_brand, url_name, perfume_id_num = _extract_url_parts(url)

    brand, official, gender = _extract_brand_and_official_name(soup, url_brand, url_name)
    data["brand"] = brand
    data["official_name"] = official
    if gender:
        data["gender"] = gender

    desc = _extract_description_and_year(soup, data)
    _extract_image_ratings_and_perfumers(soup, url, perfume_id_num, data)
    return data, desc, perfume_id_num


def _parse_accord_div(div) -> Accord | None:
    name = div.get_text(" ", strip=True)
    style = str(div.get("style", ""))
    if not name:
        return None
    m_w = re.search(r"width\s*:\s*([\d.]+)%", style)
    m_bg = re.search(
        r"background(?:-color)?\s*:\s*(#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)|[a-zA-Z]{3,20})",
        style,
        re.IGNORECASE,
    )
    m_fg = re.search(
        r"(?<![a-z-])color\s*:\s*(#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)|[a-zA-Z]{3,20})",
        style,
        re.IGNORECASE,
    )
    pct = parse_float(m_w.group(1)) if m_w else None
    bg = css_color_to_hex(m_bg.group(1) if m_bg else None, "#c89b3c")
    fg = css_color_to_hex(m_fg.group(1) if m_fg else None, "#ffffff")
    return Accord(name=name, percentage=max(0.0, min(100.0, pct if pct is not None else 50.0)), color=bg, text_color=fg)


def _parse_accords(soup: BeautifulSoup) -> list[Accord]:
    accords: list[Accord] = []
    seen: set[str] = set()

    def _add(div) -> None:
        acc = _parse_accord_div(div)
        if acc and acc.name.lower() not in seen:
            seen.add(acc.name.lower())
            accords.append(acc)

    acc_h = soup.find(["h6", "h5", "h4"], string=re.compile(r"główne\s+akordy|main\s+accords", re.IGNORECASE))
    if acc_h and acc_h.parent:
        bar_divs = acc_h.parent.select(".accord-bar")
        if bar_divs:
            for div in bar_divs:
                _add(div)
        else:
            for div in acc_h.parent.find_all("div", style=True):
                if "width" not in str(div.get("style", "")):
                    continue
                # Pomiń kontenery zbiorcze posiadające zagnieżdżone paski akordów z własnym `width`
                if any("width" in str(child.get("style", "")) for child in div.find_all("div", style=True)):
                    continue
                _add(div)
    if not accords:
        for div in soup.select(".accord-bar"):
            _add(div)
    return accords


def _extract_level_notes(lvl_el) -> list[str]:
    extracted: list[str] = []
    for a in lvl_el.select('a[href*="/nuty/"], a[href*="/notes/"]'):
        parent_text = a.parent.get_text(" ", strip=True) if a.parent else ""
        txt = a.get_text(" ", strip=True) or parent_text
        if txt and txt not in extracted:
            extracted.append(txt)
    if not extracted:
        for item in lvl_el.find_all(["div", "span"]):
            if not item.find(["div", "p", "h4"]):
                t = item.get_text(" ", strip=True)
                if t and 1 < len(t) < 40 and t not in extracted:
                    extracted.append(t)
    return extracted


def _parse_pyramid(soup: BeautifulSoup, desc: str) -> PerfumeNotes:
    notes = PerfumeNotes()
    pyr = soup.select_one("#pyramid")
    if pyr:
        for lvl_key, attr in (("top", "top"), ("middle", "middle"), ("base", "base")):
            lvl_el = pyr.find("pyramid-level-new", attrs={"notes": lvl_key})
            if lvl_el:
                setattr(notes, attr, _extract_level_notes(lvl_el))

        if not notes.has_any():
            flat_el = pyr.find("pyramid-level-new", attrs={"notes": "ingredients"}) or pyr.find("pyramid-level-new")
            if flat_el:
                notes.general = _extract_level_notes(flat_el)

        if not notes.has_any():
            h4s = pyr.find_all("h4")
            for h4 in h4s:
                htxt = h4.get_text(" ", strip=True).lower()
                nxt = h4.find_next_sibling()
                if not nxt:
                    continue
                extracted = [
                    t
                    for child in nxt.find_all("a")
                    if (
                        t := (
                            child.get_text(" ", strip=True)
                            or (child.parent.get_text(" ", strip=True) if child.parent else "")
                        )
                    )
                ]
                extracted = list(dict.fromkeys(extracted))
                if not extracted:
                    raw_items = [x.strip() for x in nxt.get_text("|", strip=True).split("|") if x.strip()]
                    extracted = [x for x in raw_items if 1 < len(x) < 40]
                if "głow" in htxt or "top" in htxt:
                    notes.top = extracted
                elif "serc" in htxt or "middle" in htxt or "heart" in htxt:
                    notes.middle = extracted
                elif "baz" in htxt or "base" in htxt:
                    notes.base = extracted

        if not notes.has_any():
            notes.general = list(
                dict.fromkeys(
                    t
                    for a in pyr.select('a[href*="/nuty/"], a[href*="/notes/"]')
                    if (
                        t := (
                            a.get_text(" ", strip=True)
                            or (a.parent.get_text(" ", strip=True) if a.parent else "")
                        )
                    )
                )
            )

    if not notes.has_any() and desc:
        notes = _parse_notes_from_description(desc)
    return notes


def _parse_similar(soup: BeautifulSoup, perfume_id_num: str) -> list[str]:
    sim_names: list[str] = []
    sim_h = soup.find(["h3", "h4"], string=re.compile(r"lubi\s+także|people\s+who\s+like", re.IGNORECASE))
    if not (sim_h and sim_h.parent):
        return sim_names
    container = sim_h.parent.parent if sim_h.parent.parent else sim_h.parent
    for a in container.select('a[href*="/perfumy/"], a[href*="/perfume/"]'):
        href = str(a.get("href", ""))
        if perfume_id_num and f"-{perfume_id_num}.html" in href:
            continue
        txt = a.get_text(" ", strip=True)
        if not txt:
            img = a.find("img")
            txt = str(img.get("alt") or "").strip() if img else ""
        if txt and len(txt) > 2 and txt not in sim_names:
            sim_names.append(txt)
        if len(sim_names) >= 8:
            break
    return sim_names


def is_valid_fragrantica_page(parsed: FragranticaData, html: str) -> bool:
    """Weryfikuje, czy strona HTTP 200 zawiera realne dane perfuma (a nie soft-block Cloudflare/CAPTCHA)."""
    if is_soft_blocked(html):
        return False
    has_substance = bool(
        parsed.get("description")
        or parsed.get("accords")
        or (parsed.get("notes") and parsed["notes"].has_any())
        or parsed.get("fragrantica_rating") is not None
        or parsed.get("perfumer")
        or parsed.get("vote_stats")
    )
    return has_substance


def parse_fragrantica_html(html: str, url: str) -> FragranticaData:
    """Parsuje stronę perfum z Fragrantica.pl lub Fragrantica.com (czyste HTML SSR)."""
    soup = make_soup(html)
    data, desc, perfume_id_num = _parse_identity(soup, url)

    if accords := _parse_accords(soup):
        data["accords"] = accords
    notes = _parse_pyramid(soup, desc)
    if notes.has_any():
        data["notes"] = notes
    if similar := _parse_similar(soup, perfume_id_num):
        data["similar_perfumes"] = similar
    if vote_stats := _aggregate_fragrantica_review_votes(html):
        data["vote_stats"] = vote_stats
    return data


_BRAND_CATALOG_MAX_BYTES = 16 * 1024 * 1024  # 16 MB — obsługuje także duże katalogi (np. Zara ~9 MB)
_CATALOG_LINK_RE = re.compile(
    r'href="(?:https?://(?:www\.)?fragrantica\.pl)?(/perfumy/([^"/]+)/([^"/]+)-(\d+)\.html)"',
    re.IGNORECASE,
)
_BRAND_ABBREV_SLUGS: dict[str, str] = {
    "ysl": "Yves-Saint-Laurent",
    "jpg": "Jean-Paul-Gaultier",
    "pdm": "Parfums-de-Marly",
    "mfk": "Maison-Francis-Kurkdjian",
    "tf": "Tom-Ford",
    "ck": "Calvin-Klein",
    "d&g": "Dolce-Gabbana",
    "dg": "Dolce-Gabbana",
    "bdk": "BDK-Parfums",
}
_CONC_PREFILTER_EXPAND: dict[str, tuple[str, ...]] = {
    "edp": ("eau", "parfum"),
    "edt": ("eau", "toilette"),
    "edc": ("eau", "cologne"),
    "ext": ("extrait",),
}
_BRAND_CATALOG_MAX_ENTRIES = 250
_BRAND_CATALOG_CACHE: WeakKeyDictionary[HttpClient, OrderedDict[str, list[tuple[str, str]]]] = WeakKeyDictionary()
_CATALOG_HAYSTACK_CACHE: OrderedDict[int, tuple[list[tuple[str, str]], list[str]]] = OrderedDict()
_BRAND_CACHE_LOCK = threading.Lock()


def query_from_parfumo_url(parfumo_url: str) -> str:
    """Buduje pomocnicze zapytanie '<Marka> <Nazwa>' z adresu URL Parfumo."""
    brand_raw, name_raw = parse_parfumo_path_parts(parfumo_url)
    if not brand_raw or not name_raw:
        return ""
    brand = brand_raw.replace("_", " ").replace("-", " ").strip()
    name = name_raw.replace("_", " ").replace("-", " ").strip()
    return " ".join(f"{brand} {name}".split())


def _parfumo_brand_raw(parfumo_url: str) -> str:
    brand_raw, _name = parse_parfumo_path_parts(parfumo_url)
    return brand_raw


def _to_brand_slug(raw: str) -> str:
    cleaned = strip_diacritics(raw or "").strip()
    cleaned = cleaned.replace("&", " ").replace("_", "-").replace("'", "-").replace("’", "-")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", cleaned).strip("-")
    return slug


def _candidate_brand_slugs(query: str, *, brand_hint: str = "", parfumo_url: str = "") -> list[str]:
    slugs: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        s = _to_brand_slug(raw)
        if not s or len(s) < 2:
            return
        k = s.lower()
        if k not in seen:
            seen.add(k)
            slugs.append(s)

    if brand_hint:
        _add(brand_hint)

    pf_brand = _parfumo_brand_raw(parfumo_url)
    if pf_brand:
        _add(pf_brand)
        stripped = re.sub(r"[-_\s]+(?:perfumes|parfums|fragrances|pride)$", "", pf_brand, flags=re.IGNORECASE)
        if stripped and stripped != pf_brand:
            _add(stripped)

    words = [w for w in re.split(r"\s+", strip_diacritics(query).strip()) if w]
    if words:
        first_low = words[0].lower().strip(".,;:")
        if first_low in _BRAND_ABBREV_SLUGS:
            _add(_BRAND_ABBREV_SLUGS[first_low])
        max_prefix = min(3, max(1, len(words) - 1))
        # Najpierw sprawdź, czy początek zapytania to znana marka wielowyrazowa (np. Ard Al Zaafaran, Tom Ford)
        for n in range(max_prefix, 1, -1):
            cand = " ".join(words[:n]).lower()
            if cand in KNOWN_MULTIWORD_BRANDS:
                _add(" ".join(words[:n]))
        # Następnie 1-wyrazowy prefiks przed 2- i 3-wyrazowymi (eliminuje 2 zbędne 404 dla marek typu Dior/Lattafa/Armaf)
        for n in range(1, max_prefix + 1):
            _add(" ".join(words[:n]))

    return slugs[:6]


def parse_fragrantica_brand_catalog_html(html: str) -> list[tuple[str, str]]:
    """Szybko wyciąga unikalne pary (pełny_url, czysta_nazwa) ze strony katalogu marki /marki/<Marka>.html."""
    if not html:
        return []
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in _CATALOG_LINK_RE.finditer(html):
        path = m.group(1)
        full_url = f"https://www.fragrantica.pl{path}"
        key = full_url.lower()
        if key in seen:
            continue
        seen.add(key)
        brand_part = unquote(m.group(2)).replace("-", " ").strip()
        name_part = unquote(m.group(3)).replace("-", " ").strip()
        title = f"{brand_part} {name_part}".strip()
        entries.append((full_url, title))
    return entries


def _get_catalog_cache(http: HttpClient) -> OrderedDict[str, list[tuple[str, str]]]:
    shared = getattr(http, "catalog_cache", None)
    if isinstance(shared, OrderedDict):
        return shared
    per_http = _BRAND_CATALOG_CACHE.get(http)
    if per_http is None:
        per_http = OrderedDict()
        _BRAND_CATALOG_CACHE[http] = per_http
    return per_http


def _fetch_brand_catalog_ex(http: HttpClient, slug: str) -> tuple[list[tuple[str, str]], bool, bool]:
    """Zwraca (entries, host_failed, cancelled) dla katalogu marki na Fragrantica.pl."""
    cache_key = slug.lower()
    with _BRAND_CACHE_LOCK:
        per_http = _get_catalog_cache(http)
        if cache_key in per_http:
            per_http.move_to_end(cache_key)
            return per_http[cache_key], False, False

    url = f"https://www.fragrantica.pl/marki/{slug}.html"
    res = http.get(url, headers=DEFAULT_HEADERS, max_bytes=_BRAND_CATALOG_MAX_BYTES)
    if res.cancelled:
        return [], False, True
    entries = parse_fragrantica_brand_catalog_html(res.text) if (res.ok and len(res.text) > 1000) else []

    # Cache'uj wyłącznie pewne wyniki: niepusty katalog lub jednoznaczne HTTP 404 (nigdy przejściowe 403/429/timeout/soft-block)
    soft_blocked = res.ok and is_soft_blocked(res.text)
    should_cache = bool(entries) or (res.status_code == 404) or (res.ok and not soft_blocked and len(res.text) > 1000)
    if should_cache:
        with _BRAND_CACHE_LOCK:
            per_http = _get_catalog_cache(http)
            per_http[cache_key] = entries
            per_http.move_to_end(cache_key)
            while len(per_http) > _BRAND_CATALOG_MAX_ENTRIES:
                per_http.popitem(last=False)
    host_failed = bool(res.blocked_reason or res.error or soft_blocked or (res.status_code >= 500))
    return entries, host_failed, False


def _get_catalog_haystacks(entries: list[tuple[str, str]]) -> list[str]:
    """Zwraca prekomputowane znormalizowane teksty wyszukiwania dla pozycji katalogu marki."""
    key = id(entries)
    with _BRAND_CACHE_LOCK:
        cached = _CATALOG_HAYSTACK_CACHE.get(key)
        if cached is not None and cached[0] is entries:
            _CATALOG_HAYSTACK_CACHE.move_to_end(key)
            return cached[1]
    haystacks = [strip_diacritics(f"{title} {url.rsplit('/', 1)[-1]}").lower() for url, title in entries]
    with _BRAND_CACHE_LOCK:
        _CATALOG_HAYSTACK_CACHE[key] = (entries, haystacks)
        _CATALOG_HAYSTACK_CACHE.move_to_end(key)
        while len(_CATALOG_HAYSTACK_CACHE) > 16:
            _CATALOG_HAYSTACK_CACHE.popitem(last=False)
    return haystacks


def _build_prefilter_tokens(alt_queries: list[str], slug: str) -> tuple[set[str], set[str]]:
    """Buduje zbiór tokenów (>=2 znaki, z rozwinięciem skrótów) oraz tokenów 1-znakowych (np. YSL Y, D&G K)."""
    slug_brand_tokens = set(_FAST_TOKEN_RE.findall(slug.lower()))
    slug_lower = slug.lower()
    # Dodaj aliasy skrótów marki (np. ysl -> Yves-Saint-Laurent), żeby skrót marki nie był traktowany jako nazwa zapachu
    for abbr, full_slug in _BRAND_ABBREV_SLUGS.items():
        if full_slug.lower() == slug_lower:
            slug_brand_tokens.update(_FAST_TOKEN_RE.findall(abbr))

    long_tokens: set[str] = set()
    single_tokens: set[str] = set()
    for q in alt_queries:
        norm_q = strip_diacritics(q).lower()
        for tok in re.findall(r"[a-z0-9]+", norm_q):
            if tok in slug_brand_tokens:
                continue
            if len(tok) == 1:
                single_tokens.add(tok)
            else:
                long_tokens.add(tok)
                if tok in _CONC_PREFILTER_EXPAND:
                    long_tokens.update(_CONC_PREFILTER_EXPAND[tok])
    return long_tokens, single_tokens


def _search_fragrantica_brand_catalog(
    http: HttpClient,
    query: str,
    *,
    brand_hint: str = "",
    parfumo_url: str = "",
    out: dict[str, CandidateLink],
) -> bool:
    slugs = _candidate_brand_slugs(query, brand_hint=brand_hint, parfumo_url=parfumo_url)
    if not slugs:
        return False

    # Najpierw sprawdź już pobrane (niepuste) katalogi marek z pamięci podręcznej — zero zbędnych zapytań 404
    with _BRAND_CACHE_LOCK:
        per_http = _get_catalog_cache(http)
        cached_hits = [s for s in slugs if per_http.get(s.lower())]
        uncached = [s for s in slugs if not per_http.get(s.lower())]
    ordered_slugs = cached_hits + uncached

    alt_queries = [query]
    pf_q = query_from_parfumo_url(parfumo_url)
    if pf_q and pf_q.casefold() != query.casefold():
        alt_queries.append(pf_q)

    trusted_slugs = set(
        s.lower()
        for s in _candidate_brand_slugs("", brand_hint=brand_hint, parfumo_url=parfumo_url)
    )
    found_trusted_catalog = False
    is_cancelled_fn = getattr(http, "is_cancelled", None)
    for slug in ordered_slugs:
        if (callable(is_cancelled_fn) and is_cancelled_fn()) or (is_cancelled_fn is True):
            return True
        if found_trusted_catalog and slug.lower() not in trusted_slugs:
            break
        entries, host_failed, cancelled = _fetch_brand_catalog_ex(http, slug)
        if cancelled:
            return True
        if not entries:
            if host_failed:
                break
            continue
        if slug.lower() in trusted_slugs:
            found_trusted_catalog = True
        haystacks = _get_catalog_haystacks(entries)
        distinct_fast, single_tokens = _build_prefilter_tokens(alt_queries, slug)
        single_re = (
            re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(t) for t in single_tokens) + r")(?![a-z0-9])")
            if single_tokens
            else None
        )

        matched_any = False
        for (url, title), hay_low in zip(entries, haystacks, strict=False):
            if distinct_fast or single_re is not None:
                hit_long = any(tok in hay_low for tok in distinct_fast)
                hit_single = bool(single_re and single_re.search(hay_low))
                if not hit_long and not hit_single:
                    continue
            best_sc = max(_score_candidate(q, title, url) for q in alt_queries)
            if best_sc <= 0.0:
                continue
            matched_any = True
            if url not in out or best_sc > out[url].score:
                out[url] = CandidateLink(url=url, title=title, score=best_sc)

        # Fallback przy literówce w nazwie (np. „Khamra” vs „Khamrah”): prefiksy wyłącznie z dystynktywnych tokenów (bez "eau"/"par")
        if not matched_any and (distinct_fast or single_re is not None):
            non_conc_tokens = {
                tok
                for tok in distinct_fast
                if tok not in ("eau", "parfum", "toilette", "cologne", "extrait", "perfume", "intense")
            }
            prefixes = {tok[:3] for tok in non_conc_tokens if len(tok) >= 4}
            if prefixes or len(entries) <= 600:
                for (url, title), hay_low in zip(entries, haystacks, strict=False):
                    if prefixes and len(entries) > 600 and not any(pref in hay_low for pref in prefixes):
                        continue
                    best_sc = max(_score_candidate(q, title, url) for q in alt_queries)
                    if best_sc <= 0.0:
                        continue
                    if url not in out or best_sc > out[url].score:
                        out[url] = CandidateLink(url=url, title=title, score=best_sc)

        if out and max(c.score for c in out.values()) >= 0.60:
            break
    return False


def _collect_search_candidates(
    http: HttpClient,
    *,
    endpoint: str,
    search_expr: str,
    headers: dict[str, str],
    link_selector: str,
    href_decoder: Callable[[str], str],
    orig_query: str,
    out: dict[str, CandidateLink],
) -> tuple[bool, bool]:
    """Zwraca (czy_błąd_lub_blokada_hosta, czy_anulowano)."""
    res = http.get(endpoint, params={"q": search_expr}, headers=headers)
    if not res.ok:
        cancelled = bool(res.cancelled or "anulowano" in (res.error or "").lower())
        host_failed = bool(res.error or res.blocked_reason)
        return host_failed, cancelled
    soup = make_soup(res.text)
    for a in soup.select(link_selector)[:12]:
        href = href_decoder(str(a.get("href", "")))
        if not FRAGRANTICA_PERFUME_URL_RE.match(href):
            continue
        clean_href = href.split("#", 1)[0].split("?", 1)[0]
        title = a.get_text(" ", strip=True)
        sc = _score_candidate(orig_query, title, clean_href)
        if sc <= 0:
            continue
        if clean_href not in out or sc > out[clean_href].score:
            out[clean_href] = CandidateLink(url=clean_href, title=title, score=sc)
    return False, False


def search_fragrantica_candidates(
    http: HttpClient,
    query: str,
    *,
    brand_hint: str = "",
    parfumo_url: str = "",
    catalog_only: bool = False,
) -> list[CandidateLink]:
    """Wyszukuje kandydatów Fragrantica: najpierw bezpośredni katalog marki /marki/<Marka>.html, potem DDG/Bing fallback."""
    candidates: dict[str, CandidateLink] = {}

    was_cancelled = _search_fragrantica_brand_catalog(
        http,
        query,
        brand_hint=brand_hint,
        parfumo_url=parfumo_url,
        out=candidates,
    )
    if was_cancelled or catalog_only or max((c.score for c in candidates.values()), default=0.0) >= 0.50:
        return sorted(candidates.values(), key=lambda c: c.score, reverse=True)

    steps = (
        ("https://html.duckduckgo.com/html/", f"site:fragrantica.pl {query}", SEARCH_HEADERS, "a.result__a", _decode_ddg_href, 0.0),
        ("https://www.bing.com/search", f"site:fragrantica.pl {query}", SEARCH_HEADERS, "li.b_algo h2 a", _decode_bing_href, 0.72),
        ("https://html.duckduckgo.com/html/", f"site:fragrantica.com {query}", SEARCH_HEADERS, "a.result__a", _decode_ddg_href, 0.72),
        ("https://www.bing.com/search", f"site:fragrantica.com {query}", SEARCH_HEADERS, "li.b_algo h2 a", _decode_bing_href, 0.65),
    )
    failed_hosts: set[str] = set()
    for endpoint, expr, headers, selector, decoder, threshold in steps:
        if threshold > 0 and max((c.score for c in candidates.values()), default=0.0) >= threshold:
            continue
        ep_host = (safe_urlparse(endpoint).hostname or "").lower()
        if ep_host in failed_hosts:
            continue
        host_failed, cancelled = _collect_search_candidates(
            http,
            endpoint=endpoint,
            search_expr=expr,
            headers=headers,
            link_selector=selector,
            href_decoder=decoder,
            orig_query=query,
            out=candidates,
        )
        if cancelled:
            break
        if host_failed and ep_host:
            failed_hosts.add(ep_host)

    return sorted(candidates.values(), key=lambda c: c.score, reverse=True)
