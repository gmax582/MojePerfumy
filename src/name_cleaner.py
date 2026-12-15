"""Inteligentny parser i oczyszczacz nazw perfum z dowolnego formatu tekstu.

Radzi sobie z wklejonymi listami ze sklepów, dekantów, grup FB, arkuszy i notatek:
- "Lattafa Asad (1ml)" -> "Lattafa Asad" (volume="1ml")
- "1. Lattafa Asad" -> "Lattafa Asad"
- "03) Dior Sauvage EDP 100 ml - 389,00 zł [tester]" -> "Dior Sauvage EDP" (volume="100ml", kind="Tester")
- "• Creed Original Vetiver 100ml" -> "Creed Original Vetiver" (zachowuje słowo 'Original' w nazwie!)
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable
from urllib.parse import urlparse

from src.models import CleanedPerfumeEntry
from src.text_utils import CONCENTRATION_LABEL_PATTERNS, strip_diacritics
from src.url_utils import classify_supported_url, host_matches_domain

# Linki Markdown: [Nazwa zapachu](https://...) — z obsługą jednego poziomu nawiasów w URL (np. Sauvage-(2015)-31861.html)
_MD_LINK_RE = re.compile(
    r"\[([^\[\]]+)\]\(((?:https?://|www\.)(?:[^()\s]+|\([^()\s]*\))+)\)",
    re.IGNORECASE,
)
_PORTAL_LINK_LABELS = frozenset(
    {"fragrantica", "fragrantica.pl", "fragrantica.com", "parfumo", "perfumehub", "perfumehub.pl", "scento", "link"}
)
# Znaczniki formatowania Markdown (**pogrubienie**, __podkreślenie__, ~~przekreślenie~~, `kod`)
_MD_FORMAT_RE = re.compile(r"\*\*|__|~~|`")
_MD_ITALIC_RE = re.compile(r"(?<!\w)\*([^*\n]+)\*(?!\w)")

# Ceny za 1 ml ze straganów (np. "1.50/ml", "1,70 zł/ml", "1.50 €/ml", "2.70 PLN / 1ml") — wyłącznie do usunięcia jako szum!
_PRICE_PER_ML_RE = re.compile(
    r"(?:\b(?:cena|price|koszt)\s*[:=]?\s*)?"
    r"\d+(?:[.,]\d{1,2})?\s*(?:(?:zł|zl|pln|eur|usd|gbp)\b|€|\$|£)?\s*/\s*(?:1\s*)?ml\b",
    re.IGNORECASE,
)

# Wzorce cen (np. 15 zł, 15,50 PLN, 1 250 zł, 5 200 zł, $1,250.00, 1.250,00 zł, 120zl, 39€).
# Zakotwiczenie (?<![\d.,]) + brak 2-3 cyfrowych tysięcy po gołej spacji chroni nazwy liczbowe:
# "Baccarat Rouge 540 850 zł", "212 250 zł", "Santal 33 850 zł", "Molecule 02 350 zł", "4711 120 zł", "No.5 500 zł".
_PRICE_AMOUNT = (
    r"(?<![\d.,])(?:"
    r"(?<!\bno\s)(?<!\bno\.\s)(?<!\bno\.)(?<!\bnr\s)(?<!\bnr\.\s)(?<!\bnr\.)"
    r"(?:(?<=^)|(?<=[\-–—:|(\[]\s)|(?<=[\-–—:|(\[])|(?<=\bcena\s)|(?<=\bprice\s)|(?<=\bkoszt\s))"
    r"[1-9]\d{0,2}(?:[\s\u00a0]\d{3})+(?:[.,]\d{1,2})?"
    r"|[1-9]\d{0,2}(?:\u00a0\d{3})+(?:[.,]\d{1,2})?"
    r"|\d{1,3},\d{3}(?:\.\d{1,2})?"
    r"|\d{1,3}\.\d{3}(?:,\d{1,2})?"
    r"|\d+(?:[.,]\d{1,2})?"
    r")"
)
_PRICE_RE = re.compile(
    rf"(?:(?:\b(?:cena|price|koszt)\s*[:=]?\s*)?"
    rf"(?:{_PRICE_AMOUNT}\s*(?:(?:zł|zl|pln|eur|usd|gbp)\b|€|\$|£)|"
    rf"(?:€|\$|£)\s*{_PRICE_AMOUNT}))",
    re.IGNORECASE,
)

# Wzorce URL z obsługą jednego poziomu zrównoważonych nawiasów (np. Sauvage-(2015)-31861.html)
_URL_RE = re.compile(r"(?:https?://|www\.)(?:[^\s()\[\]<>]+|\([^\s()]*\))+", re.IGNORECASE)

# Prefiksy numeracji i punktorów na początku linii:
# "1.", "1)", "01 -", "#12", "[1]", "[x]", "-", "*", "•", "→", "1/20", "Nr 4:"
# Dla "No." wymagamy jawnego separatora listy (np. "No. 5:" / "No. 5)"), aby chronić "No. 5 Chanel", "No. 19 Poudre".
# Celowo ograniczamy wzorzec "N - " do 1-2 cyfr (wykluczając "007 -"), aby chronić nazwy typu
# "007 - James Bond", "212 - Carolina Herrera", "4711 - Echt Kölnisch Wasser", "1996 - Byredo".
_LEADING_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"\[\s*[xX✓✔ ]?\s*\]\s*"
    r"|(?:nr\.?|poz\.?|#)\s*\d+[.):\-\s]*"
    r"|no\.?\s*\d+(?:\s*[.):]\s*|\s+[-–—]\s+)"
    r"|\d{1,4}\s*/\s*\d{1,4}(?!\s*(?:ml\b|mililitr|fl\.?\s*oz|oz\b))\s*[.):\-–—]?\s*"
    r"|\d{1,4}(?:\s*[):]\s*|\.(?!\d)\s*)"
    r"|(?:0[1-9]|[1-9]\d?)\s*[-–—]\s+"
    r"|[•●○▪▫▸▹►▻➤➢➣→⇒✓✔☑☐★☆♦❖\-–—*+]+\s*"
    r")+",
    re.UNICODE | re.IGNORECASE,
)

# Pojemność z opcjonalnymi ubytkami: "(1ml)", "100 ml", "50/100ml", "3.4 fl. oz.", "1,5ml", "~30ml"
# Granica słów przed słownym prefiksem chroni słowa kończące się na 'ok' (np. "Commodity Book 100ml", "Dior New Look 100ml").
_VOLUME_RE = re.compile(
    r"(?:(?:~|≈)|\b(?:ok\.?|około|okolo|circa|pozostało|pozostalo|zostało|zostalo|ubytek|pojemność|pojemnosc)\b\.?)?\s*"
    r"(?<![a-zA-Z0-9])\d+(?:[.,]\d+)?(?:\s*/\s*\d+(?:[.,]\d+)?)?\s*"
    r"(?:ml\b|mililitr(?:ów|ow|y)?\b|(?:fl\.?\s*oz|oz)(?:\.(?!\w)|\b))",
    re.IGNORECASE,
)

# Słowa określające formę produktu (flakon/odlewka/próbka/tester)
_KIND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:odlewk[aię]?|dekant(?:y|u)?|decant(?:s)?)\b", re.IGNORECASE), "Odlewka"),
    (re.compile(r"\b(?:próbk[aię]?|probk[aię]?|sample(?:s)?|vial(?:s)?|fiolk[aię]?)\b", re.IGNORECASE), "Próbka"),
    (re.compile(r"\b(?:tester(?:y|a|em)?)\b", re.IGNORECASE), "Tester"),
    (re.compile(r"\b(?:miniatur(?:k[aię]|a|y|ę)?|travel\s*size|travel\s*spray|atomizer)\b", re.IGNORECASE), "Miniatura"),
    (re.compile(r"\b(?:zestaw|gift\s*set|coffret)\b", re.IGNORECASE), "Zestaw"),
    (re.compile(r"\b(?:flakon(?:ik)?|butelk[aię]?|full\s*bottle|fb)\b", re.IGNORECASE), "Flakon"),
]

# Polskie i sklepowe frazy opisowe, które NIE należą do nazwy perfum.
# Celowo nie usuwamy samotnych angielskich słów jak "original" czy "hit", aby chronić nazwy typu
# "Creed Original Vetiver", "Creed Original Santal", "Rave Now".
_NOISE_PHRASES_RE = re.compile(
    r"\b(?:"
    r"woda\s+perfumowana(?:\s+dla\s+(?:mężczyzn|mezczyzn|kobiet))?"
    r"|woda\s+toaletowa(?:\s+dla\s+(?:mężczyzn|mezczyzn|kobiet))?"
    r"|woda\s+kolońska|woda\s+kolonska"
    r"|ekstrakt\s+perfum(?:\s+dla\s+(?:mężczyzn|mezczyzn|kobiet))?"
    r"|perfumy(?:\s+(?:męskie|meskie|damskie|unisex|arabskie|niszowe))?"
    r"|dla\s+(?:mężczyzn|mezczyzn|kobiet|niej|niego)"
    r"|zapach(?:\s+(?:męski|meski|damski|unisex))?"
    r"|natural\s+spray|spray|vaporisateur|vapo"
    r"|bez\s+korka|z\s+korkiem|bez\s+pudełka|bez\s+pudelka|z\s+pudełkiem|z\s+pudelkiem"
    r"|w\s+folii|zafoliowan[yea]|folia|(?:100%\s+)?oryginał|(?:100%\s+)?oryginal"
    r"|nowy\s+flakon|używan[yea]|uzywan[yea]|ubytek|brak\s+korka|stan\s+idealny"
    r"|dostępny|dostepny|niedostępny|niedostepny|brak\s+w\s+magazynie|wyprzedane|promocja|bestseller"
    r"|refillable|refill|wkład|wklad|wymienny|unisex|męskie|meskie|damskie"
    r"|for\s+men\s+and\s+women|for\s+women\s+and\s+men"
    r"|odlewk[aię]?|dekant(?:y|u)?|decant(?:s)?|próbk[aię]?|probk[aię]?|sample(?:s)?|vial(?:s)?|fiolk[aię]?"
    r"|tester(?:y|a|em)?|flakon(?:ik)?|butelk[aię]?|full\s+bottle|fb|travel\s+size|travel\s+spray"
    r"|atomizer|miniatur(?:k[aię]|a|y|ę)?|zestaw|gift\s*set|coffret|no\s+box|nib|bnib"
    r"|kod\s*[:#]?\s*[a-z0-9\-]+|sku\s*[:#]?\s*[a-z0-9\-]+|batch\s*[:#]?\s*[a-z0-9\-]+"
    r")\b",
    re.IGNORECASE,
)

# Wykrywanie koncentracji (wspólne wzorce z src.text_utils)
_CONC_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = CONCENTRATION_LABEL_PATTERNS

# Nawiasy z treścią pomocniczą
_PAREN_BLOCK_RE = re.compile(r"([(\[{])([^()\[\]{}]*)([)\]}])")

# Emoji i znaki dekoracyjne
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E0-\U0001F1FF"
    "\u200d\ufe0f"
    "]+",
    flags=re.UNICODE,
)

# Nagłówki sekcji, reguły Markdown i linie organizacyjne straganów (kontakt, szkło, wysyłka)
_ADMONITION_START_RE = re.compile(r"^\s*(?:!!!|\?\?\?)\s+\w+", re.IGNORECASE)
_MD_HEADING_OR_HR_RE = re.compile(r"^\s*(?:#{1,6}\s+.*|[-*_]{3,}\s*|\|(?:\s*:?-+:?\s*\|)+\s*)$")
_HEADER_LINE_RE = re.compile(
    r"^\s*(?:moja\s+kolekcja|kolekcja|perfumy|lista\s+perfum|lista\s+życzeń|lista\s+zyczen|wishlist|sklep|"
    r"oferta\s+sklepu|męskie|meskie|damskie|unisex|odlewki|próbki|probki|flakony|ranking|top\s*\d*|"
    r"nisza|designer|arabskie|klony|cennik|stragan)\s*[:\-–—]*\s*$",
    re.IGNORECASE,
)
_INFO_LINE_RE = re.compile(
    r"^\s*(?:[-*•>]\s*)?(?:"
    r"kontakt|wysylk[ai]|szklo|szkla|fiolk[ai]|atomizer(?:y|ki)?|platnosc(?:i)?|blik|"
    r"przelew|inpost|paczkomat(?:y)?|orlen(?:\s+paczka)?|dpd|poczta|kurier|"
    r"minimaln[aeo]|minimum|min\.?\s*zamowieni|zamowieni[ae]|regulamin|zasady|"
    r"uwaga|info|informacj[ae]|legenda|koszt\s+wysylki|odbior\s+osobisty|"
    r"pakowanie|etykieta|aktualizacja|ostatnia\s+aktualizacja|wysylam"
    r")(?:\b|[:\-–—])",
    re.IGNORECASE,
)


_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
_NOISE_PAREN_EXTRA_RE = re.compile(r"\b(?:box|nowy|nowe)\b", re.IGNORECASE)
_QTY_PCT_RE = re.compile(r"\b\d+\s*(?:%|szt\.?|x)\b", re.IGNORECASE)
_PUNCT_ONLY_RE = re.compile(r"[\s,;:/\\|\-–—.+~≈!?#]+")
_WS_RE = re.compile(r"\s+")
_VOL_NUM_RE = re.compile(
    r"(\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?)(ml|mililitr(?:ów|ow|y)?|fl\.?oz\.?|oz\.?)",
    re.IGNORECASE,
)
_QTY_PCS_RE = re.compile(r"\b\d+\s*(?:szt\.?|pcs\.?)\b", re.IGNORECASE)
_EMPTY_BRACKETS_RE = re.compile(r"\(\s*\)|\[\s*\]|\{\s*\}")
_SEP_RE = re.compile(r"\s+[|/:;–—]\s+")
_DASH_SEP_RE = re.compile(r"\s+-\s+")
_COMMA_RE = re.compile(r"\s*,\s*")
_TRAIL_SEP_RE = re.compile(r"\s*[-–—|]\s*$")
_BRACKETS_RE = re.compile(r"[()\[\]{}]")
_HTML_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]{2,8});")


def _is_noise_paren_content(content: str) -> bool:
    """Sprawdza, czy zawartość nawiasu to wyłącznie szum (pojemność, cena, rok, stan, typ)."""
    stripped = content.strip()
    if not stripped:
        return True
    if _YEAR_RE.fullmatch(stripped):
        return True
    rem = _URL_RE.sub(" ", stripped)
    rem = _PRICE_RE.sub(" ", rem)
    rem = _VOLUME_RE.sub(" ", rem)
    rem = _NOISE_PHRASES_RE.sub(" ", rem)
    rem = _NOISE_PAREN_EXTRA_RE.sub(" ", rem)
    rem = _QTY_PCT_RE.sub(" ", rem)
    rem = _PUNCT_ONLY_RE.sub("", rem)
    return len(rem) <= 1


def _strip_empty_or_noise_parens(text: str) -> str:
    """Usuwa nawiasy zawierające szum (np. '(1ml)', '[odlewka 5ml]', '(tester)')."""

    def _replace(match: re.Match[str]) -> str:
        inner = match.group(2)
        if _is_noise_paren_content(inner):
            return " "
        cleaned_inner = _VOLUME_RE.sub(" ", inner)
        cleaned_inner = _PRICE_RE.sub(" ", cleaned_inner)
        cleaned_inner = _NOISE_PHRASES_RE.sub(" ", cleaned_inner)
        cleaned_inner = _WS_RE.sub(" ", cleaned_inner).strip(" ,;-–—/|:")
        if not cleaned_inner:
            return " "
        return f"({cleaned_inner})"

    cur = text
    for _ in range(5):
        nxt = _PAREN_BLOCK_RE.sub(_replace, cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def extract_supported_urls_from_text(text: str) -> dict[str, str]:
    """Wyciąga zweryfikowane linki portali (Fragrantica PL/EN, Parfumo, PerfumeHub, Scento) z surowego wiersza."""
    if not text:
        return {}
    raw_urls = [m.group(2).strip() for m in _MD_LINK_RE.finditer(text)]
    for m in _URL_RE.finditer(text):
        cand = m.group(0).strip().rstrip(".,;:")
        if cand:
            raw_urls.append(cand)

    found: dict[str, str] = {}
    for raw_url in raw_urls:
        src, norm = classify_supported_url(raw_url)
        if not src or not norm:
            continue
        if src == "fragrantica":
            host = urlparse(norm).hostname or ""
            if host_matches_domain(host, "fragrantica.pl"):
                found.setdefault("fragrantica_url", norm)
            else:
                found.setdefault("fragrantica_en_url", norm)
        elif src == "parfumo":
            found.setdefault("parfumo_url", norm)
        elif src == "perfumehub":
            found.setdefault("perfumehub_url", norm)
        elif src == "scento":
            found.setdefault("scento_url", norm)
    return found


def _unwrap_markdown_links(text: str) -> str:
    """Rozwija linki Markdown [Nazwa](URL) -> Nazwa (pomija gołe etykiety portali typu [PerfumeHub](...))."""

    def _unwrap_md(match: re.Match[str]) -> str:
        label = match.group(1).strip()
        if label.lower() in _PORTAL_LINK_LABELS:
            return " "
        return label

    return _MD_LINK_RE.sub(_unwrap_md, text)


def _extract_metadata(raw: str) -> tuple[str, str, str, str]:
    """Wyciąga opcjonalne metadane z surowego wiersza: pojemność, typ, koncentrację, cenę.

    Wzorce stawek straganowych typu '1.50/ml' są całkowicie ignorowane i usuwane jako szum.
    """
    cleaned_raw = _PRICE_PER_ML_RE.sub(" ", raw)

    vol_match = _VOLUME_RE.search(cleaned_raw)
    volume = ""
    if vol_match:
        compact = _WS_RE.sub("", vol_match.group(0)).lower().replace(",", ".")
        m_num = _VOL_NUM_RE.search(compact)
        if m_num:
            unit = m_num.group(2).lower().rstrip(".")
            if unit.startswith("mililitr"):
                unit = "ml"
            volume = f"{m_num.group(1)}{unit}"
        else:
            volume = compact

    kind = ""
    for pat, label in _KIND_PATTERNS:
        if pat.search(cleaned_raw):
            kind = label
            break

    conc = ""
    for pat, label in _CONC_PATTERNS:
        if pat.search(cleaned_raw):
            conc = label
            break

    price_match = _PRICE_RE.search(cleaned_raw)
    price = price_match.group(0).strip() if price_match else ""

    return volume, kind, conc, price


def clean_perfume_line(raw_line: str) -> CleanedPerfumeEntry | None:
    """Czyści pojedynczą linię tekstu i zwraca CleanedPerfumeEntry lub None dla pustej/nagłówkowej/informacyjnej linii."""
    if not raw_line:
        return None

    text = raw_line.replace("\u00a0", " ").replace("\t", " ").strip()
    if not text:
        return None

    if _ADMONITION_START_RE.match(text) or _MD_HEADING_OR_HR_RE.match(text):
        return None

    text_no_emoji = _EMOJI_RE.sub(" ", text).strip()
    if not text_no_emoji or _HEADER_LINE_RE.match(text_no_emoji):
        return None

    # Rozwiń linki Markdown, encje HTML i usuń znaczniki formatowania zanim wyczyścimy nazwę
    unwrapped = _unwrap_markdown_links(text_no_emoji)
    if "&" in unwrapped:
        unwrapped = html.unescape(unwrapped)
    unwrapped = _MD_FORMAT_RE.sub(" ", unwrapped)
    unwrapped = _MD_ITALIC_RE.sub(r"\1", unwrapped)
    unwrapped = _WS_RE.sub(" ", unwrapped).strip()
    if not unwrapped or _HEADER_LINE_RE.match(unwrapped):
        return None

    unwrapped_no_prefix = _LEADING_PREFIX_RE.sub("", unwrapped)
    if _INFO_LINE_RE.match(strip_diacritics(unwrapped)) or (
        unwrapped_no_prefix != unwrapped
        and unwrapped_no_prefix
        and _INFO_LINE_RE.match(strip_diacritics(unwrapped_no_prefix))
    ):
        return None

    # Usuń surowe URL-e przed ekstrakcją metadanych (żeby nie wyciągać 'Parfum'/'100ml' z samego linku)
    s = _URL_RE.sub(" ", unwrapped)
    volume, kind, concentration, price = _extract_metadata(s)

    s = _LEADING_PREFIX_RE.sub("", s)
    s = _PRICE_PER_ML_RE.sub(" ", s)
    s = _strip_empty_or_noise_parens(s)
    s = _PRICE_RE.sub(" ", s)
    s = _VOLUME_RE.sub(" ", s)
    s = _QTY_PCS_RE.sub(" ", s)
    s = _NOISE_PHRASES_RE.sub(" ", s)

    s = _EMPTY_BRACKETS_RE.sub(" ", s)
    s = _SEP_RE.sub(" ", s)
    s = _DASH_SEP_RE.sub(" ", s)
    s = _COMMA_RE.sub(" ", s)

    s = s.replace('"', " ").replace("„", " ").replace("”", " ").replace("«", " ").replace("»", " ")
    s = _WS_RE.sub(" ", s).strip(" -–—.,;:|/\\*_~•")
    s = _TRAIL_SEP_RE.sub("", s).strip()
    s = _WS_RE.sub(" ", s).strip()

    if len(s) < 2:
        return None

    if s.isupper() and len(s) > 4:
        s = _smart_title_case(s)

    search_query = _BRACKETS_RE.sub(" ", s)
    search_query = _WS_RE.sub(" ", search_query).strip()

    urls = extract_supported_urls_from_text(raw_line)
    return CleanedPerfumeEntry(
        raw_line=raw_line.strip(),
        clean_name=s,
        search_query=search_query,
        extracted_volume=volume,
        extracted_kind=kind,
        extracted_concentration=concentration,
        extracted_price=price,
        extracted_fragrantica_url=urls.get("fragrantica_url", ""),
        extracted_fragrantica_en_url=urls.get("fragrantica_en_url", ""),
        extracted_parfumo_url=urls.get("parfumo_url", ""),
        extracted_perfumehub_url=urls.get("perfumehub_url", ""),
        extracted_scento_url=urls.get("scento_url", ""),
    )


_PRESERVE_UPPER = {
    "EDP",
    "EDT",
    "EDC",
    "YSL",
    "JPG",
    "MFK",
    "PDM",
    "TF",
    "CK",
    "DG",
    "D&G",
    "VIP",
    "II",
    "III",
    "IV",
    "V",
    "XL",
}
_LOWER_PARTICLES = {"de", "du", "des", "la", "le", "les", "et", "of", "the", "by", "pour", "for", "and", "di", "da", "in", "a"}


def _smart_title_case(text: str) -> str:
    words = text.split()
    out: list[str] = []
    for i, w in enumerate(words):
        wu = w.upper()
        if wu in _PRESERVE_UPPER:
            out.append(wu)
        elif i > 0 and w.lower() in _LOWER_PARTICLES:
            out.append(w.lower())
        else:
            out.append(w.capitalize())
    return " ".join(out)


def _split_semicolon_entries(line: str) -> list[str]:
    """Dzieli jednoliniową listę po średnikach w O(N + M log M), pomijając encje HTML i linki URL."""
    protected_ranges = sorted(
        (m.start(), m.end())
        for pat in (_HTML_ENTITY_RE, _URL_RE)
        for m in pat.finditer(line)
    )
    parts: list[str] = []
    start = 0
    r_idx = 0
    r_len = len(protected_ranges)
    for idx, ch in enumerate(line):
        if ch != ";":
            continue
        while r_idx < r_len and protected_ranges[r_idx][1] <= idx:
            r_idx += 1
        if r_idx < r_len and protected_ranges[r_idx][0] <= idx < protected_ranges[r_idx][1]:
            continue
        parts.append(line[start:idx])
        start = idx + 1
    parts.append(line[start:])
    return parts


def parse_perfume_list(text: str) -> list[CleanedPerfumeEntry]:
    """Parsuje wieloliniowy tekst wklejony przez użytkownika na listę oczyszczonych wpisów."""
    if not text or not text.strip():
        return []

    raw_lines = text.splitlines()
    non_empty_lines = [ln for ln in raw_lines if ln.strip()]
    if len(non_empty_lines) == 1 and ";" in non_empty_lines[0]:
        split_parts = _split_semicolon_entries(non_empty_lines[0])
        if len(split_parts) > 1:
            raw_lines = split_parts

    results: list[CleanedPerfumeEntry] = []
    in_admonition = False
    for line_no, line in enumerate(raw_lines, start=1):
        if _ADMONITION_START_RE.match(line):
            in_admonition = True
            continue
        if in_admonition:
            if not line.strip() or line.startswith(("  ", "\t")):
                continue
            in_admonition = False

        entry = clean_perfume_line(line)
        if entry is not None:
            entry.source_line_no = line_no
            results.append(entry)
    return results


def clean_many(lines: Iterable[str]) -> list[CleanedPerfumeEntry]:
    """Czyści dowolny iterowalny zbiór linii."""
    out: list[CleanedPerfumeEntry] = []
    for line in lines:
        entry = clean_perfume_line(line)
        if entry is not None:
            out.append(entry)
    return out
