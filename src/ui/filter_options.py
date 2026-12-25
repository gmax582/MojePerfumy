"""Wspólne definicje opcji filtrów (pora roku, pora dnia, płeć) dla zakładek i dialogów UI."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QComboBox

from src.collection_filter import normalize_search_text
from src.models import VALID_TIERS, Perfume, effective_offer_price_per_100ml

if TYPE_CHECKING:
    from src.ranking_engine import PerfumeRatingStats

_TIER_ORDER: dict[str, int] = {t: idx for idx, t in enumerate(VALID_TIERS)}

SEASON_FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Zima", "winter"),
    ("Wiosna", "spring"),
    ("Lato", "summer"),
    ("Jesień", "autumn"),
)

TIME_OF_DAY_FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("☀ Dzień", "day"),
    ("🌙 Noc / Wieczór", "night"),
)

GENDER_FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Męski", "male"),
    ("Unisex w stronę męską", "male_unisex"),
    ("Unisex", "unisex"),
    ("Unisex w stronę damską", "female_unisex"),
    ("Damski", "female"),
)


def populate_combo_options(
    combo: QComboBox,
    options: Sequence[tuple[str, str]],
    *,
    all_label: str | None = None,
) -> QComboBox:
    """Wypełnia QComboBox parami (etykieta, data) z opcjonalnym pierwszym wierszem „wszystkie”."""
    if all_label is not None:
        combo.addItem(all_label, "")
    for label, key in options:
        combo.addItem(label, key)
    return combo


def sync_dynamic_combo_items(
    combo: QComboBox,
    values: Sequence[str],
    *,
    all_label: str,
    item_prefix: str = "",
    sort_values: bool = False,
) -> bool:
    """Odświeża pozycje QComboBox z dynamicznych wartości, zachowując aktualny wybór.

    Zwraca True, jeśli dotychczas wybrana wartość zniknęła i filtr zresetowano do „wszystkie”.
    """
    cur_data = str(combo.currentData() or "")
    seen: dict[str, str] = {}
    for raw in values:
        clean = (raw or "").strip()
        if not clean:
            continue
        norm = normalize_search_text(clean)
        if norm and norm not in seen:
            seen[norm] = clean
    sorted_vals = (
        sorted(seen.values(), key=normalize_search_text) if sort_values else list(seen.values())
    )
    existing = [str(combo.itemData(i) or "") for i in range(combo.count())]
    target = ["", *sorted_vals]
    if existing == target:
        return False
    was_reset = False
    combo.blockSignals(True)
    try:
        combo.clear()
        combo.addItem(all_label, "")
        for val in sorted_vals:
            combo.addItem(f"{item_prefix}{val}", val)
        idx = combo.findData(cur_data)
        if idx < 0 and cur_data:
            norm_cur = normalize_search_text(cur_data)
            for i in range(1, combo.count()):
                if normalize_search_text(str(combo.itemData(i) or "")) == norm_cur:
                    idx = i
                    break
        if idx < 0 and cur_data:
            was_reset = True
        combo.setCurrentIndex(idx if idx >= 0 else 0)
    finally:
        combo.blockSignals(False)
    return was_reset


def format_perfumes_for_clipboard(items: Sequence[Perfume], mode: str = "details") -> str:
    """Formatuje listę perfum do schowka w trybie 'plain', 'details' lub 'links'."""
    lines: list[str] = []
    for idx, p in enumerate(items, start=1):
        if mode == "plain":
            lines.append(p.display_title)
            continue
        vol = f" ({p.volume.strip()})" if p.volume.strip() else ""
        pr = f" — {p.price.strip()}" if p.price.strip() else ""
        eff = effective_offer_price_per_100ml(p)
        p100 = f" [{eff:.0f} zł/100ml]" if eff is not None else ""
        shop = f" [{p.shop_name}]" if p.shop_name else ""
        if mode == "links":
            link = f" {p.primary_link}" if p.primary_link else ""
            lines.append(f"{idx}. {p.display_title}{vol}{pr}{p100}{shop}{link}")
        else:
            lines.append(f"{idx}. {p.display_title}{vol}{pr}{p100}{shop}")
    return "\n".join(lines)


def sort_perfumes_by_key(
    items: Sequence[Perfume],
    key: str,
    *,
    arena_stats_by_id: Mapping[int, PerfumeRatingStats] | None = None,
    taste_scores_by_id: Mapping[int, float] | None = None,
) -> list[Perfume]:
    """Wspólne sortowanie listy perfum (używane przez auto-sort oraz tymczasowe sortowanie widoku)."""
    if key == "taste_match":
        scores_map = taste_scores_by_id or {}

        def _taste_key(p: Perfume) -> tuple[bool, float, float, int]:
            score = scores_map.get(int(p.id)) if p.id is not None else None
            if score is not None:
                return (False, -float(score), -(p.metrics.smart_community_score() or 0.0), p.rank_position)
            return (True, 0.0, -(p.metrics.smart_community_score() or 0.0), p.rank_position)

        return sorted(items, key=_taste_key)
    if key == "arena":
        stats_map = arena_stats_by_id or {}

        def _arena_key(p: Perfume) -> tuple[bool, int, float, int]:
            st = stats_map.get(int(p.id)) if p.id is not None else None
            if st is not None and st.sessions_count > 0:
                return (
                    False,
                    st.rank_index if st.rank_index > 0 else 10**9,
                    -st.conservative_rating,
                    p.rank_position,
                )
            return (True, 10**9, 0.0, p.rank_position)

        return sorted(items, key=_arena_key)
    if key == "smart":
        return sorted(
            items,
            key=lambda p: (
                (val := p.metrics.smart_community_score()) is not None,
                val if val is not None else 0.0,
                p.metrics.fragrantica_votes + p.metrics.parfumo_scent_votes,
            ),
            reverse=True,
        )
    if key == "user_rating":
        return sorted(
            items,
            key=lambda p: (p.user_rating, p.metrics.fragrantica_rating or 0.0),
            reverse=True,
        )
    if key == "tier":
        return sorted(
            items,
            key=lambda p: (
                _TIER_ORDER.get((p.tier or "").upper(), len(_TIER_ORDER)),
                -float(p.user_rating or 0.0),
                p.rank_position,
            ),
        )
    if key == "fragrantica":
        return sorted(items, key=lambda p: p.metrics.fragrantica_rating or 0.0, reverse=True)
    if key == "parfumo":
        return sorted(
            items,
            key=lambda p: (
                p.metrics.parfumo_scent is not None,
                p.metrics.parfumo_scent or 0.0,
                p.metrics.parfumo_scent_votes,
            ),
            reverse=True,
        )
    if key == "longevity":
        return sorted(items, key=lambda p: p.metrics.effective_longevity_10() or 0.0, reverse=True)
    if key == "longevity_asc":
        return sorted(items, key=lambda p: (p.metrics.effective_longevity_10() is None, p.metrics.effective_longevity_10() or 999.0))
    if key == "sillage":
        return sorted(items, key=lambda p: p.metrics.effective_sillage_10() or 0.0, reverse=True)
    if key == "user_rating_asc":
        return sorted(items, key=lambda p: (p.user_rating <= 0, p.user_rating or 999.0, p.rank_position))
    if key == "parfumo_value":
        return sorted(items, key=lambda p: (p.metrics.parfumo_value is not None, p.metrics.parfumo_value or 0.0), reverse=True)
    if key == "fragrantica_votes":
        return sorted(items, key=lambda p: int(p.metrics.fragrantica_votes or 0), reverse=True)
    if key == "release_year":
        return sorted(
            items,
            key=lambda p: int(p.release_year) if str(p.release_year or "").strip().isdigit() else 0,
            reverse=True,
        )
    if key == "created_at":
        return sorted(items, key=lambda p: str(p.created_at or ""), reverse=True)
    if key == "price_asc":
        from src.models import effective_pln_price  # noqa: PLC0415

        return sorted(
            items,
            key=lambda p: (
                (val := effective_pln_price(p)) is None,
                val if val is not None else float("inf"),
                p.rank_position,
            ),
        )
    if key == "price_desc":
        from src.models import effective_pln_price  # noqa: PLC0415

        return sorted(
            items,
            key=lambda p: (
                (val := effective_pln_price(p)) is None,
                -(val if val is not None else 0.0),
                p.rank_position,
            ),
        )
    if key == "price_100_asc":
        return sorted(
            items,
            key=lambda p: (
                (val := effective_offer_price_per_100ml(p)) is None,
                val if val is not None else float("inf"),
                p.rank_position,
            ),
        )
    if key == "price_100_desc":
        return sorted(
            items,
            key=lambda p: (
                (val := effective_offer_price_per_100ml(p)) is None,
                -(val if val is not None else 0.0),
                p.rank_position,
            ),
        )
    if key == "remaining_asc":
        return sorted(
            items,
            key=lambda p: (p.remaining_pct is None, int(p.remaining_pct) if p.remaining_pct is not None else 999, p.rank_position),
        )
    if key == "remaining_desc":
        return sorted(
            items,
            key=lambda p: (p.remaining_pct is None, -(int(p.remaining_pct) if p.remaining_pct is not None else -1), p.rank_position),
        )
    return sorted(items, key=lambda p: normalize_search_text(p.display_title))
