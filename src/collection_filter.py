"""Czysta logika filtrowania i wielowyrazowego wyszukiwania bez polskich znaków z wykluczaniem (-słowo)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

from src.models import Perfume
from src.text_utils import strip_diacritics


def normalize_search_text(text: str) -> str:
    """Normalizuje tekst wyszukiwania: usuwa znaki diakrytyczne i sprowadza do małych liter."""
    return strip_diacritics(text).lower().strip()


_QUOTED_TOKEN_RE = re.compile(r'(-?"[^"]+"|\S+)')


def parse_search_query(query: str) -> tuple[list[str], list[str]]:
    """Rozbija zapytanie na frazy/tokeny wymagane oraz wykluczane ('-słowo', '-"fraza z kilku słów"')."""
    norm = normalize_search_text(query)
    include_tokens: list[str] = []
    exclude_tokens: list[str] = []
    for m in _QUOTED_TOKEN_RE.finditer(norm):
        raw_tok = m.group(1)
        if raw_tok.startswith('-"') and raw_tok.endswith('"'):
            cleaned = raw_tok[2:-1].strip()
            if cleaned:
                exclude_tokens.append(cleaned)
        elif raw_tok.startswith('"') and raw_tok.endswith('"'):
            cleaned = raw_tok[1:-1].strip()
            if cleaned:
                include_tokens.append(cleaned)
        elif raw_tok.startswith("-"):
            cleaned = raw_tok.lstrip("-")
            if cleaned:
                exclude_tokens.append(cleaned)
        elif raw_tok:
            include_tokens.append(raw_tok)
    return include_tokens, exclude_tokens


def format_filter_term(term: str, *, exclude: bool = False, quote_multiword: bool = False) -> str:
    """Formatuje frazę (np. nutę, akord, markę) jako token zapytania z obsługą `-` i cudzysłowów."""
    clean = (term or "").replace('"', " ").strip()
    if not clean:
        return ""
    has_space = any(ch.isspace() for ch in clean)
    if exclude:
        return f'-"{clean}"' if has_space else f"-{clean}"
    if quote_multiword and has_space:
        return f'"{clean}"'
    return clean


def append_filter_term(existing: str, term: str) -> str:
    """Dopisuje token do pola wyszukiwania bez duplikowania już obecnych terminów (case/diacritics-insensitive)."""
    cur = (existing or "").strip()
    clean_tok = (term or "").strip()
    if not clean_tok:
        return cur
    if not cur:
        return clean_tok
    new_inc, new_exc = parse_search_query(clean_tok)
    cur_inc, cur_exc = parse_search_query(cur)
    if new_exc and all(t in cur_exc for t in new_exc):
        return cur
    if new_inc and all(t in cur_inc for t in new_inc):
        return cur
    return f"{cur} {clean_tok}"


def tokenize_search_query(query: str) -> list[str]:
    """Rozbija zapytanie na znormalizowane tokeny wymagane (kompatybilność wsteczna)."""
    include_tokens, _exclude = parse_search_query(query)
    return include_tokens


def build_search_haystack(p: Perfume) -> str:
    """Buduje znormalizowany indeks tekstowy perfuma (nazwa, marka, opis, cena, rok, nuty, akordy, tagi, notatki)."""
    raw = " ".join(
        [
            p.display_title,
            p.brand,
            p.official_name,
            p.raw_input,
            p.user_notes,
            p.perfumer,
            p.family,
            p.subfamily,
            p.gender,
            p.concentration,
            p.release_year,
            p.volume,
            p.item_kind,
            p.price,
            p.shop_name,
            f"tier {p.tier}" if p.tier else "",
            p.metrics.perfumehub_variant_label,
            p.description,
            " ".join(p.user_tags),
            " ".join(a.name for a in p.accords),
            " ".join(p.notes.all_notes()),
            " ".join(p.signature_materials),
            " ".join(p.character_words),
            " ".join(p.similar_perfumes),
        ]
    )
    return normalize_search_text(raw)


def matches_gender_filter(p: Perfume, gender_f: str) -> bool:
    """Sprawdza dopasowanie perfuma do wybranego filtra płci (PL, ASCII i EN)."""
    if not gender_f:
        return True
    g = strip_diacritics(p.gender).lower().strip()
    if gender_f == "male":
        return g in ("meski", "meskie", "dla mezczyzn", "male", "men", "for men", "masculine")
    if gender_f == "male_unisex":
        if "strone meska" in g or "more male" in g or g in ("male_unisex", "masculine unisex", "unisex (masculine)"):
            return True
        if not g or g in ("unisex", "for women and men", "for men and women", "dla kobiet i mezczyzn", "dla mezczyzn i kobiet"):
            gv = p.metrics.gender_votes or {}
            if isinstance(gv, dict) and float(gv.get("male_unisex", gv.get("more_male", 0.0)) or 0.0) >= 40.0:
                return True
        return False
    if gender_f == "unisex":
        return g in (
            "unisex",
            "for women and men",
            "for men and women",
            "dla kobiet i mezczyzn",
            "dla mezczyzn i kobiet",
        )
    if gender_f == "female_unisex":
        if "strone damska" in g or "more female" in g or g in ("female_unisex", "feminine unisex", "unisex (feminine)"):
            return True
        if not g or g in ("unisex", "for women and men", "for men and women", "dla kobiet i mezczyzn", "dla mezczyzn i kobiet"):
            gv = p.metrics.gender_votes or {}
            if isinstance(gv, dict) and float(gv.get("female_unisex", gv.get("more_female", 0.0)) or 0.0) >= 40.0:
                return True
        return False
    if gender_f == "female":
        return g in ("damski", "damskie", "dla kobiet", "female", "women", "for women", "feminine")
    return True


@lru_cache(maxsize=256)
def _compile_exclude_pattern(tok: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z0-9]){re.escape(tok)}")


def _compile_exclude_patterns(exclude_tokens: list[str] | None) -> list[re.Pattern[str]]:
    if not exclude_tokens:
        return []
    return [_compile_exclude_pattern(tok) for tok in exclude_tokens]


def _matches_haystack(
    hay: str,
    include_tokens: list[str] | None,
    exclude_patterns: list[re.Pattern[str]] | None,
) -> bool:
    if include_tokens and not all(tok in hay for tok in include_tokens):
        return False
    return not (exclude_patterns and any(pat.search(hay) is not None for pat in exclude_patterns))


def matches_parsed_query(haystack: str, query: str) -> bool:
    """Sprawdza znormalizowany tekst względem zapytania AND z wykluczaniem `-słowo` na granicy słowa."""
    inc_tokens, exc_tokens = parse_search_query(query)
    if not inc_tokens and not exc_tokens:
        return True
    norm_hay = normalize_search_text(haystack)
    return _matches_haystack(norm_hay, inc_tokens, _compile_exclude_patterns(exc_tokens))


def format_perfume_picker_label(perfume: Perfume) -> str:
    """Buduje jednoznaczną etykietę perfuma do list wyboru (rozróżnia duplikaty list/sklepów/pojemności)."""
    if perfume.list_type == "shop":
        loc = f"Sklep: {perfume.shop_name}" if perfume.shop_name else "Sklep"
    elif perfume.list_type == "wishlist":
        loc = "Życzenia"
    else:
        loc = "Kolekcja"
    extras = [loc]
    if perfume.volume and perfume.volume.strip():
        extras.append(perfume.volume.strip())
    if perfume.item_kind and perfume.item_kind.strip():
        extras.append(perfume.item_kind.strip())
    return f"{perfume.display_title}  ({' · '.join(extras)})"


def matches_collection_filters(
    p: Perfume,
    *,
    query_tokens: list[str] | None = None,
    exclude_tokens: list[str] | None = None,
    exclude_patterns: list[re.Pattern[str]] | None = None,
    tier_f: str = "",
    season_f: str = "",
    time_of_day_f: str = "",
    gender_f: str = "",
    kind_f: str = "",
    status_f: str = "",
    tag_f: str = "",
    min_season_pct: float = 60.0,
    min_time_pct: float = 60.0,
    haystack: str | None = None,
) -> bool:
    """Sprawdza, czy perfum spełnia wszystkie aktywne filtry kolekcji (w tym wykluczenia, tag i porę dnia)."""
    if tier_f == "__none__":
        if p.tier:
            return False
    elif tier_f and p.tier != tier_f:
        return False
    if season_f and float(p.metrics.seasons.get(season_f, 0.0) or 0.0) < float(min_season_pct):
        return False
    if time_of_day_f and float(p.metrics.time_of_day.get(time_of_day_f, 0.0) or 0.0) < float(min_time_pct):
        return False
    if gender_f and not matches_gender_filter(p, gender_f):
        return False
    if kind_f and normalize_search_text(p.item_kind) != normalize_search_text(kind_f):
        return False
    if tag_f:
        target_tag = normalize_search_text(tag_f)
        if not any(normalize_search_text(t) == target_tag for t in (p.user_tags or [])):
            return False
    if status_f == "missing" and p.primary_link and p.enrichment_status == "done":
        return False
    if status_f == "missing_parfumo" and p.metrics.has_parfumo_metrics():
        return False
    if status_f == "missing_fragrantica" and bool(p.fragrantica_url or p.fragrantica_en_url) and any(
        s.casefold().startswith("fragrantica") for s in p.enrichment_sources
    ):
        return False
    if status_f == "with_notes" and not p.user_notes.strip():
        return False
    if status_f == "low_level" and not (p.remaining_pct is not None and 0 < p.remaining_pct <= 20):
        return False
    if status_f == "empty_bottle" and not (p.remaining_pct is not None and p.remaining_pct == 0):
        return False
    if status_f == "unrated" and p.user_rating > 0:
        return False
    if status_f == "rated" and p.user_rating <= 0:
        return False
    if status_f == "samples_decants" and normalize_search_text(p.item_kind) not in ("odlewka", "probka"):
        return False
    if status_f == "has_price100":
        from src.models import effective_offer_price_per_100ml  # noqa: PLC0415

        if effective_offer_price_per_100ml(p) is None:
            return False
    if status_f == "no_price":
        from src.models import effective_offer_price_per_100ml  # noqa: PLC0415

        if (p.price or "").strip() or effective_offer_price_per_100ml(p) is not None:
            return False
    if status_f == "no_image" and bool(p.image_local_path or p.image_url):
        return False
    if query_tokens or exclude_tokens or exclude_patterns:
        hay = haystack if haystack is not None else build_search_haystack(p)
        pats = exclude_patterns if exclude_patterns is not None else _compile_exclude_patterns(exclude_tokens)
        if not _matches_haystack(hay, query_tokens, pats):
            return False
    return True


def filter_perfumes(
    perfumes: Iterable[Perfume],
    *,
    query: str = "",
    tier_f: str = "",
    season_f: str = "",
    time_of_day_f: str = "",
    gender_f: str = "",
    kind_f: str = "",
    status_f: str = "",
    tag_f: str = "",
    haystack_cache: dict[int, str] | None = None,
    arena_tested_ids: set[int] | None = None,
    recent_worn_ids: set[int] | None = None,
    min_season_pct: float = 60.0,
    min_time_pct: float = 60.0,
) -> list[Perfume]:
    """Filtruje kolekcję z opcjonalnym cache'm znormalizowanych tekstów per perfume.id."""
    include_tokens, exclude_tokens = parse_search_query(query)
    exclude_patterns = _compile_exclude_patterns(exclude_tokens)
    needs_hay = bool(include_tokens or exclude_patterns)
    result: list[Perfume] = []
    for p in perfumes:
        if status_f == "not_in_arena" and arena_tested_ids is not None and p.id is not None and int(p.id) in arena_tested_ids:
            continue
        if status_f == "in_arena" and arena_tested_ids is not None and (p.id is None or int(p.id) not in arena_tested_ids):
            continue
        if status_f == "unworn_30d" and recent_worn_ids is not None and p.id is not None and int(p.id) in recent_worn_ids:
            continue
        # Najpierw tanie filtry metadanych, aby nie budować haystacka dla odrzuconych rekordów
        if not matches_collection_filters(
            p,
            tier_f=tier_f,
            season_f=season_f,
            time_of_day_f=time_of_day_f,
            gender_f=gender_f,
            kind_f=kind_f,
            status_f=status_f,
            tag_f=tag_f,
            min_season_pct=min_season_pct,
            min_time_pct=min_time_pct,
        ):
            continue
        if needs_hay:
            if haystack_cache is not None and p.id is not None:
                hay = haystack_cache.get(p.id)
                if hay is None:
                    hay = build_search_haystack(p)
                    haystack_cache[p.id] = hay
            else:
                hay = build_search_haystack(p)
            if not _matches_haystack(hay, include_tokens, exclude_patterns):
                continue
        result.append(p)
    return result
