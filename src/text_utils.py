"""Wspólne, kanoniczne narzędzia normalizacji tekstu, ligatur, stężeń i marek wielowyrazowych."""

from __future__ import annotations

import re
import unicodedata

# Tabela rozkładu znaków, których standardowa normalizacja NFKD nie dekomponuje na ASCII.
_LIGATURE_TABLE = str.maketrans(
    {
        "ł": "l",
        "Ł": "L",
        "œ": "oe",
        "Œ": "OE",
        "æ": "ae",
        "Æ": "AE",
        "ø": "o",
        "Ø": "O",
        "ß": "ss",
        "đ": "d",
        "Đ": "D",
        "ı": "i",
        "ð": "d",
        "Ð": "D",
        "þ": "th",
        "Þ": "TH",
    }
)

# Kanoniczna lista popularnych marek wielowyrazowych (jedno źródło prawdy dla Fragrantica, PerfumeHub i Scento).
KNOWN_MULTIWORD_BRANDS: frozenset[str] = frozenset(
    {
        "yves saint laurent",
        "jean paul gaultier",
        "parfums de marly",
        "maison francis kurkdjian",
        "ard al zaafaran",
        "van cleef arpels",
        "juliette has a gun",
        "acqua di parma",
        "tom ford",
        "calvin klein",
        "dolce gabbana",
        "giorgio armani",
        "emporio armani",
        "paco rabanne",
        "carolina herrera",
        "louis vuitton",
        "atelier cologne",
        "jo malone",
        "hugo boss",
        "ralph lauren",
        "marc jacobs",
        "issey miyake",
        "narciso rodriguez",
        "roberto cavalli",
        "salvatore ferragamo",
        "bottega veneta",
        "viktor rolf",
        "fragrance world",
        "paris corner",
        "maison alhambra",
        "swiss arabian",
        "al haramain",
        "french avenue",
        "maison margiela",
        "clive christian",
        "frederic malle",
        "tiziana terenzi",
        "escentric molecules",
        "essential parfums",
        "memo paris",
        "ex nihilo",
        "le labo",
        "bdk parfums",
        "giardini di toscana",
        "initio parfums",
        "by kilian",
        "kilian paris",
        "nishane istanbul",
        "penhaligons london",
        "roja parfums",
        "stephane humbert lucas",
        "bortnikoff parfums",
        "bond no 9",
        "electimuss london",
        "ormonde jayne",
        "floris london",
        "molinard parfums",
        "santa maria novella",
        "l artisan parfumeur",
        "etat libre d orange",
    }
)

_FILLER_BRAND_TOKENS: frozenset[str] = frozenset({"de", "la", "le", "les", "du", "des", "parfums", "perfumes"})


def _build_multiword_token_prefixes() -> tuple[tuple[str, ...], ...]:
    prefixes: set[tuple[str, ...]] = set()
    for brand in KNOWN_MULTIWORD_BRANDS:
        raw_parts = tuple(brand.split())
        if len(raw_parts) >= 2:
            prefixes.add(raw_parts)
        stripped = tuple(tok for tok in raw_parts if tok not in _FILLER_BRAND_TOKENS)
        if len(stripped) >= 2:
            prefixes.add(stripped)
        # Dodatkowo warianty z usuniętym 'di' (dla zapytań bez włoskiego przyimka)
        no_di = tuple(tok for tok in stripped if tok != "di")
        if len(no_di) >= 2:
            prefixes.add(no_di)
    return tuple(sorted(prefixes, key=lambda t: (-len(t), t)))


MULTIWORD_BRAND_TOKEN_PREFIXES: tuple[tuple[str, ...], ...] = _build_multiword_token_prefixes()

# Wspólne wzorce stężeń (silniejsze flankery jak Extrait / Elixir / Le Parfum mają wyższy priorytet niż ogólne EDP).
CONCENTRATION_RE_EXTRAIT = re.compile(
    r"\b(?:extrait(?:\s+de\s+parfum)?|extract(?:\s+de\s+parfum)?|ekstrakt\s+perfum)\b",
    re.IGNORECASE,
)
CONCENTRATION_RE_ELIXIR = re.compile(r"\b(?:elixir)\b", re.IGNORECASE)
CONCENTRATION_RE_LE_PARFUM = re.compile(r"\b(?:le\s+parfum|pure\s+parfum)\b", re.IGNORECASE)
CONCENTRATION_RE_EDP = re.compile(r"\b(?:eau\s+de\s+parfum|woda\s+perfumowana|edp)\b", re.IGNORECASE)
CONCENTRATION_RE_EDT = re.compile(r"\b(?:eau\s+de\s+toilette|woda\s+toaletowa|edt)\b", re.IGNORECASE)
CONCENTRATION_RE_EDC = re.compile(r"\b(?:eau\s+de\s+cologne|woda\s+kolońska|woda\s+kolonska|edc)\b", re.IGNORECASE)
CONCENTRATION_RE_PARFUM = re.compile(r"\b(?:parfum)\b", re.IGNORECASE)

CONCENTRATION_LABEL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (CONCENTRATION_RE_EXTRAIT, "Extrait de Parfum"),
    (CONCENTRATION_RE_ELIXIR, "Elixir"),
    (CONCENTRATION_RE_LE_PARFUM, "Parfum"),
    (CONCENTRATION_RE_EDP, "EDP"),
    (CONCENTRATION_RE_EDT, "EDT"),
    (CONCENTRATION_RE_EDC, "EDC"),
    (CONCENTRATION_RE_PARFUM, "Parfum"),
)


def pl_plural(count: int, one: str, few: str, many: str) -> str:
    """Polska odmiana rzeczownika (np. 1 sklep, 2 sklepy, 5 sklepów)."""
    n = abs(int(count))
    if n == 1:
        return one
    if 2 <= (n % 10) <= 4 and not (12 <= (n % 100) <= 14):
        return few
    return many


def strip_diacritics(text: str) -> str:
    """Usuwa znaki diakrytyczne oraz rozkłada ligatury (ł, œ, æ, ø, ß, đ) na ASCII."""
    if not text:
        return ""
    translated = text.translate(_LIGATURE_TABLE)
    nfkd = unicodedata.normalize("NFKD", translated)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_key(text: str) -> str:
    """Normalizuje etykietę/klucz domenowy bez diakrytyków i wielkości liter."""
    if not text:
        return ""
    return " ".join(strip_diacritics(text).casefold().split())


# Kanoniczny słownik PL→EN dla głównych akordów i popularnych nut (współdzielony przez wektory i podobieństwo).
_SCENT_TOKEN_PL_TO_EN: dict[str, str] = {
    # Akordy
    "cytrusowy": "citrus",
    "drzewny": "woody",
    "ambrowy": "amber",
    "waniliowy": "vanilla",
    "slodki": "sweet",
    "pizmowy": "musky",
    "pudrowy": "powdery",
    "kwiatowy": "floral",
    "biale kwiaty": "white floral",
    "bialokwiatowy": "white floral",
    "zolte kwiaty": "yellow floral",
    "rozany": "rose",
    "irysowy": "iris",
    "owocowy": "fruity",
    "tropikalny": "tropical",
    "wodny": "aquatic",
    "morski": "marine",
    "ozonowy": "ozonic",
    "zielony": "green",
    "aromatyczny": "aromatic",
    "swiezy": "fresh",
    "swiezy korzenny": "fresh spicy",
    "cieply korzenny": "warm spicy",
    "korzenny": "spicy",
    "ziemisty": "earthy",
    "skorzany": "leather",
    "dymny": "smoky",
    "tytoniowy": "tobacco",
    "balsamiczny": "balsamic",
    "zywiczny": "resinous",
    "oudowy": "oud",
    "agarowy": "oud",
    "paczulowy": "patchouli",
    "gourmand": "sweet",
    "karmelowy": "caramel",
    "miodowy": "honey",
    "kawowy": "coffee",
    "kakaowy": "cacao",
    "czekoladowy": "chocolate",
    "migdalowy": "almond",
    "orzechowy": "nutty",
    "laktonowy": "lactonic",
    "zwierzecy": "animalic",
    "metaliczny": "metallic",
    "mineralny": "mineral",
    "alkoholowy": "boozy",
    "ziolowy": "herbal",
    "mszany": "mossy",
    "lawendowy": "lavender",
    "fiolkowy": "violet",
    "aldehydowy": "aldehydic",
    "kamforowy": "camphor",
    # Popularne nuty
    "bergamotka": "bergamot",
    "cytryna": "lemon",
    "pomarancza": "orange",
    "mandarynka": "mandarin",
    "grejpfrut": "grapefruit",
    "limonka": "lime",
    "neroli": "neroli",
    "lawenda": "lavender",
    "roza": "rose",
    "jasmin": "jasmine",
    "irys": "iris",
    "fiolek": "violet",
    "tuberoza": "tuberose",
    "kwiat pomaranczy": "orange blossom",
    "ylang-ylang": "ylang-ylang",
    "piwonia": "peony",
    "geranium": "geranium",
    "wanilia": "vanilla",
    "fasolka tonka": "tonka bean",
    "tonka": "tonka bean",
    "bursztyn": "amber",
    "ambra": "amber",
    "ambroksan": "ambroxan",
    "pizmo": "musk",
    "paczula": "patchouli",
    "wetiwer": "vetiver",
    "wetiweria": "vetiver",
    "cedr": "cedar",
    "drzewo cedrowe": "cedar",
    "sandalowiec": "sandalwood",
    "drzewo sandalowe": "sandalwood",
    "drzewo agarowe": "oud",
    "kadzidlo": "incense",
    "olibanum": "olibanum",
    "mirra": "myrrh",
    "benzoes": "benzoin",
    "labdanum": "labdanum",
    "mech debowy": "oakmoss",
    "skora": "leather",
    "zamsz": "suede",
    "tyton": "tobacco",
    "cynamon": "cinnamon",
    "kardamon": "cardamom",
    "pieprz": "pepper",
    "czarny pieprz": "black pepper",
    "rozowy pieprz": "pink pepper",
    "imbir": "ginger",
    "szafran": "saffron",
    "galka muszkatolowa": "nutmeg",
    "gozdziki": "cloves",
    "kawa": "coffee",
    "kakao": "cacao",
    "karmel": "caramel",
    "miod": "honey",
    "pralina": "praline",
    "migdal": "almond",
    "kokos": "coconut",
    "figa": "fig",
    "jablko": "apple",
    "gruszka": "pear",
    "brzoskwinia": "peach",
    "wisnia": "cherry",
    "czarna porzeczka": "black currant",
    "malina": "raspberry",
    "sliwka": "plum",
    "ananas": "pineapple",
    "mieta": "mint",
    "szalwia": "sage",
    "rozmaryn": "rosemary",
    "iso e super": "iso e super",
    "cashmeran": "cashmeran",
    "drewno kaszmirowe": "cashmere wood",
    "drzewo gwajakowe": "guaiac wood",
}


def canonicalize_scent_token(text: str) -> str:
    """Normalizuje akord lub nutę i mapuje popularne polskie nazwy na kanoniczny klucz angielski."""
    norm = normalize_key(text)
    if not norm:
        return ""
    return _SCENT_TOKEN_PL_TO_EN.get(norm, norm)


def extract_concentration_label(text: str) -> str:
    """Wykrywa kanoniczną etykietę stężenia (Extrait / Elixir / Parfum / EDP / EDT / EDC)."""
    if not text:
        return ""
    for pat, label in CONCENTRATION_LABEL_PATTERNS:
        if pat.search(text):
            return label
    return ""


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_FORMULA_LEADING_SIGNS = ("=", "+", "-", "@")


def is_formula_injection_risk(value: str) -> bool:
    """Wykrywa próby Formula Injection również poprzedzone dowolną sekwencją białych/niewidocznych znaków Unicode."""
    if not value:
        return False
    if value[0] in _FORMULA_PREFIXES:
        return True
    for ch in value:
        if ch.isspace() or unicodedata.category(ch) in ("Cf", "Cc"):
            continue
        return ch in _FORMULA_LEADING_SIGNS
    return False


def sanitize_csv_cell(value: object) -> object:
    """Chroni arkusze Excel/LibreOffice przed Formula Injection (także z niewidocznymi prefiksami Unicode)."""
    if not isinstance(value, str) or not value:
        return value
    if is_formula_injection_risk(value):
        return "'" + value
    return value
