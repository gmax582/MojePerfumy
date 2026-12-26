"""Analiza wieku partii, alertów PAO i przyrostu trwałości po maceracji."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from src.db_batches_mixin import BatchRecord
from src.models import Perfume, parse_note_timestamp

_FRESH_ACCORDS = frozenset({"citrus", "cytrusowy", "aquatic", "wodny", "green", "zielony", "ozonic", "ozonowy"})


@dataclass(frozen=True)
class BatchHealthSummary:
    batch: BatchRecord
    months_since_open: int | None
    months_since_prod: int | None
    longevity_delta_h: float | None
    age_warning: str = ""


def _months_between(start_str: str, today: date) -> int | None:
    dt = parse_note_timestamp(start_str)
    if dt is None:
        return None
    d = dt.date()
    if d > today:
        return 0
    diff = (today.year - d.year) * 12 + (today.month - d.month)
    if today.day < d.day:
        diff -= 1
    return max(0, diff)


def evaluate_batch_health(
    batch: BatchRecord,
    perfume: Perfume | None = None,
    *,
    today: date | None = None,
    pao_fresh_months: int = 36,
    pao_other_months: int = 60,
    rest_months: int = 2,
) -> BatchHealthSummary:
    """Oblicza wiek partii, przyrost trwałości z maceracji i ostrzeżenie PAO."""
    ref = today or datetime.now(tz=UTC).astimezone().date()
    m_open = _months_between(batch.opened_date, ref) if batch.opened_date else None
    m_prod = _months_between(batch.produced_date, ref) if batch.produced_date else None

    lon_vals = [float(lg.longevity_hours) for lg in reversed(batch.logs) if lg.longevity_hours is not None]
    delta_h = round(lon_vals[-1] - lon_vals[0], 1) if len(lon_vals) >= 2 else None

    is_fresh = False
    if perfume is not None:
        is_fresh = any(a.name.strip().casefold() in _FRESH_ACCORDS for a in perfume.accords[:3])
    pao_limit = int(pao_fresh_months if is_fresh else pao_other_months)
    rest_lim = int(rest_months)
    warning = ""
    if m_open is not None and m_open >= pao_limit:
        warning = f"Otwarty od {m_open} mies. (sugerowane PAO ~{pao_limit} mies.) — sprawdź nuty otwarcia"
    elif batch.status == "resting" and m_open is not None and m_open >= rest_lim:
        warning = f"Odpoczywa już {m_open} mies. — gotowy do ponownego testu!"
    elif m_open is None and m_prod is not None:
        if batch.status == "resting" and m_prod >= rest_lim:
            warning = f"Nieotwarty · od produkcji {m_prod} mies. — rozważ test partii"
        elif m_prod >= pao_limit:
            warning = f"Partia archiwalna / vintage (od produkcji {m_prod} mies., próg {pao_limit} mies.)"

    return BatchHealthSummary(
        batch=batch,
        months_since_open=m_open,
        months_since_prod=m_prod,
        longevity_delta_h=delta_h,
        age_warning=warning,
    )


@dataclass(frozen=True)
class BatchDecodeHint:
    """Offline'owa podpowiedź daty produkcji odczytana ze wzorca kodu partii (batch code)."""

    produced_date: date
    manufacturer: str
    pattern_label: str
    confidence: str  # "wysoka" | "średnia" | "orientacyjna"
    note: str = ""


_LOREAL_BRANDS = (
    "ysl",
    "yves saint laurent",
    "giorgio armani",
    "armani",
    "prada",
    "valentino",
    "mugler",
    "viktor&rolf",
    "viktor & rolf",
    "lancome",
    "lancôme",
    "maison margiela",
    "margiela",
    "diesel",
    "cacharel",
    "ralph lauren",
    "azzaro",
)
_LVMH_BRANDS = (
    "dior",
    "christian dior",
    "guerlain",
    "givenchy",
    "kenzo",
    "acqua di parma",
    "maison francis kurkdjian",
    "mfk",
    "celine",
    "loewe",
    "fendi",
)
_PUIG_COTY_BRANDS = (
    "jean paul gaultier",
    "jpg",
    "rabanne",
    "paco rabanne",
    "carolina herrera",
    "boss",
    "hugo boss",
    "burberry",
    "gucci",
    "calvin klein",
    "montblanc",
    "davidoff",
    "chloe",
    "chloé",
    "marc jacobs",
    "coach",
    "jimmy choo",
    "rochas",
)
_ELC_BRANDS = (
    "tom ford",
    "jo malone",
    "kilian",
    "by kilian",
    "frederic malle",
    "frédéric malle",
    "le labo",
    "estee lauder",
    "estée lauder",
    "clinique",
    "aramis",
)

_LOREAL_YEAR_MAP: dict[str, tuple[int, ...]] = {
    "U": (2000,),
    "V": (2001,),
    "W": (2002, 2022),
    "X": (2003, 2023),
    "Y": (2004, 2024),
    "Z": (2025,),
    "A": (2005, 2026),
    "B": (2006, 2027),
    "C": (2007, 2028),
    "D": (2008, 2029),
    "E": (2009,),
    "F": (2010,),
    "G": (2011,),
    "H": (2012,),
    "J": (2013,),
    "K": (2014,),
    "L": (2015,),
    "M": (2016,),
    "N": (2017,),
    "P": (2018,),
    "R": (2019,),
    "S": (2020,),
    "T": (2021,),
}
_LOREAL_MONTH_MAP: dict[str, int] = {
    "1": 1,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
    "6": 6,
    "7": 7,
    "8": 8,
    "9": 9,
    "O": 10,
    "N": 11,
    "D": 12,
}
_LVMH_MONTH_MAP: dict[str, int] = {
    "A": 1,
    "B": 2,
    "C": 3,
    "D": 4,
    "E": 5,
    "F": 6,
    "G": 7,
    "H": 8,
    "J": 9,
    "K": 10,
    "L": 11,
    "M": 12,
    "N": 1,
    "P": 2,
    "Q": 3,
    "R": 4,
    "S": 5,
    "T": 6,
    "U": 7,
    "V": 8,
    "W": 9,
    "X": 10,
    "Y": 11,
    "Z": 12,
}
_ELC_MONTH_MAP: dict[str, int] = {
    "1": 1,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
    "6": 6,
    "7": 7,
    "8": 8,
    "9": 9,
    "A": 10,
    "B": 11,
    "C": 12,
}


def _parse_release_year(release_year: str) -> int | None:
    m = re.search(r"(19\d{2}|20\d{2})", (release_year or "").strip())
    return int(m.group(1)) if m else None


def _pick_cycle_year(digit: int, month: int, day: int, ref: date, min_year: int | None) -> int | None:
    """Wybiera najnowszy rok z cyklu 10-letniego kończący się cyfrą ``digit`` tak, aby data <= ref i >= min_year."""
    cands: list[int] = []
    decade_start = (ref.year // 10) * 10
    for base in (decade_start, decade_start - 10, decade_start - 20, decade_start - 30):
        y = base + digit
        if y > ref.year or y < 1980:
            continue
        if min_year is not None and y < min_year:
            continue
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if d <= ref:
            cands.append(y)
    return max(cands) if cands else None


def _safe_brand_match(brand_norm: str, keywords: tuple[str, ...]) -> bool:
    return bool(brand_norm) and any(k in brand_norm for k in keywords)


def decode_batch_code_hint(
    batch_code: str,
    brand: str = "",
    *,
    release_year: str = "",
    today: date | None = None,
) -> BatchDecodeHint | None:
    """Offline'owo rozpoznaje prawdopodobną datę produkcji dla typowych formatów kodów partii."""
    raw = (batch_code or "").strip().upper()
    if not raw:
        return None
    ref = today or datetime.now(tz=UTC).astimezone().date()
    min_year = _parse_release_year(release_year)
    brand_n = (brand or "").strip().casefold()

    # 1. Jawne daty ISO / rok-miesiąc (np. "PD 2024/05", "2025-03", "2024.05.12")
    m_iso = re.search(r"(?<!\d)(19\d{2}|20\d{2})[/\-\. ](0?[1-9]|1[0-2])(?:[/\-\. ](0?[1-9]|[12]\d|3[01]))?(?!\d)", raw)
    if m_iso:
        y, mo = int(m_iso.group(1)), int(m_iso.group(2))
        da = int(m_iso.group(3)) if m_iso.group(3) else 1
        try:
            dt = date(y, mo, da)
        except ValueError:
            dt = None
        if dt is not None and dt <= ref and (min_year is None or y >= min_year):
            return BatchDecodeHint(
                produced_date=dt,
                manufacturer="Jawna data (ISO/ROK)",
                pattern_label="RRRR-MM(-DD)",
                confidence="wysoka",
                note="Odczytano bezpośrednio z jawnego zapisu daty w kodzie partii.",
            )

    code = re.sub(r"[\s\-_/]", "", raw)

    def _try_loreal() -> BatchDecodeHint | None:
        if not re.fullmatch(r"\d{2}[A-Z][1-9OND][0-9A-Z]{2,}", code):
            return None
        y_opts = _LOREAL_YEAR_MAP.get(code[2])
        mo = _LOREAL_MONTH_MAP.get(code[3])
        if not y_opts or not mo:
            return None
        valid_years = [
            y
            for y in y_opts
            if date(y, mo, 1) <= ref and (min_year is None or y >= min_year)
        ]
        if not valid_years:
            return None
        y = max(valid_years)
        is_known = _safe_brand_match(brand_n, _LOREAL_BRANDS)
        return BatchDecodeHint(
            produced_date=date(y, mo, 1),
            manufacturer="L'Oréal Luxury",
            pattern_label="22X301 (3. znak = rok, 4. = miesiąc)",
            confidence="wysoka" if is_known else "orientacyjna",
            note="Dzień ustawiony na 1. dzień miesiąca — kod L'Oréal podaje miesiąc i rok.",
        )

    def _try_lvmh() -> BatchDecodeHint | None:
        if not re.fullmatch(r"\d[A-Z]\d{2,}", code):
            return None
        mo = _LVMH_MONTH_MAP.get(code[1])
        if not mo:
            return None
        y = _pick_cycle_year(int(code[0]), mo, 1, ref, min_year)
        if y is None:
            return None
        is_known = _safe_brand_match(brand_n, _LVMH_BRANDS)
        return BatchDecodeHint(
            produced_date=date(y, mo, 1),
            manufacturer="LVMH (Dior / Guerlain / Givenchy)",
            pattern_label="3A01 (1. cyfra = rok, 2. litera = miesiąc)",
            confidence="średnia" if is_known else "orientacyjna",
            note="Cykl 10-letni — zweryfikuj dekadę przy starszych wydaniach vintage.",
        )

    def _try_elc() -> BatchDecodeHint | None:
        if not re.fullmatch(r"[A-Z][1-9A-C]\d", code):
            return None
        mo = _ELC_MONTH_MAP.get(code[1])
        if not mo:
            return None
        y = _pick_cycle_year(int(code[2]), mo, 1, ref, min_year)
        if y is None:
            return None
        is_known = _safe_brand_match(brand_n, _ELC_BRANDS)
        return BatchDecodeHint(
            produced_date=date(y, mo, 1),
            manufacturer="Estée Lauder Companies (Tom Ford / Kilian)",
            pattern_label="A43 (2. znak = miesiąc, 3. cyfra = rok)",
            confidence="średnia" if is_known else "orientacyjna",
            note="Cykl 10-letni (1–9, A=10, B=11, C=12).",
        )

    def _try_puig_coty() -> BatchDecodeHint | None:
        if not re.fullmatch(r"\d{4,6}", code):
            return None
        if len(code) == 5:
            yy = int(code[:2])
            ddd = int(code[2:])
            y_full = (2000 + yy) if yy <= (ref.year % 100) else (1900 + yy)
            if 1 <= ddd <= 366 and (min_year is None or y_full >= min_year):
                dt = date(y_full, 1, 1) + timedelta(days=ddd - 1)
                if dt.year == y_full and dt <= ref:
                    is_known = _safe_brand_match(brand_n, _PUIG_COTY_BRANDS)
                    return BatchDecodeHint(
                        produced_date=dt,
                        manufacturer="Puig / Coty / Interparfums",
                        pattern_label="RRDDD (rok + dzień roku)",
                        confidence="średnia" if is_known else "orientacyjna",
                        note="Interpretacja 5-cyfrowa: RR = rok, DDD = dzień roku.",
                    )
        # 4 lub 6 cyfr (YDDD / YDDDxx)
        y_digit = int(code[0])
        ddd = int(code[1:4])
        if 1 <= ddd <= 366:
            decade_start = (ref.year // 10) * 10
            for base in (decade_start, decade_start - 10, decade_start - 20):
                y = base + y_digit
                if y > ref.year or y < 1980 or (min_year is not None and y < min_year):
                    continue
                dt = date(y, 1, 1) + timedelta(days=ddd - 1)
                if dt.year == y and dt <= ref:
                    is_known = _safe_brand_match(brand_n, _PUIG_COTY_BRANDS)
                    return BatchDecodeHint(
                        produced_date=dt,
                        manufacturer="Puig / Coty / Interparfums",
                        pattern_label="RDDD (rok w cyklu 10-letnim + dzień roku)",
                        confidence="średnia" if is_known else "orientacyjna",
                        note="Cykl 10-letni — zweryfikuj dekadę przy starszych flakonach.",
                    )
        return None

    def _try_compact_yymm() -> BatchDecodeHint | None:
        m = re.fullmatch(r"[A-Z]{1,2}(\d{2})(0[1-9]|1[0-2])", code)
        if not m:
            return None
        yy = int(m.group(1))
        mo = int(m.group(2))
        y_full = (2000 + yy) if yy <= (ref.year % 100) else (1900 + yy)
        dt = date(y_full, mo, 1)
        if dt > ref or (min_year is not None and y_full < min_year):
            return None
        return BatchDecodeHint(
            produced_date=dt,
            manufacturer="Zapis skrócony (litery + RRMM)",
            pattern_label="L2409 (RRMM)",
            confidence="orientacyjna",
            note="Interpretacja orientacyjna RRMM — potwierdź dla konkretnego producenta.",
        )

    ordered_decoders = []
    if _safe_brand_match(brand_n, _LOREAL_BRANDS):
        ordered_decoders.append(_try_loreal)
    if _safe_brand_match(brand_n, _LVMH_BRANDS):
        ordered_decoders.append(_try_lvmh)
    if _safe_brand_match(brand_n, _ELC_BRANDS):
        ordered_decoders.append(_try_elc)
    if _safe_brand_match(brand_n, _PUIG_COTY_BRANDS):
        ordered_decoders.append(_try_puig_coty)

    for fn in (*ordered_decoders, _try_loreal, _try_lvmh, _try_elc, _try_puig_coty, _try_compact_yymm):
        if (hint := fn()) is not None:
            return hint
    return None
