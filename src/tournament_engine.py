"""Silnik Turnieju Pucharowego (drabinka eliminacji 4/8/16/32, rozstawienie, awans i karta zwycięzcy PNG)."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from src.db_tournaments_mixin import TournamentMatch
from src.models import Perfume
from src.ranking_engine import PerfumeRatingStats
from src.ui.theme import DARK_PALETTE, ThemePalette

_TIER_ORDER = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4, "": 5}


_SEASON_ALIASES: dict[str, str] = {
    "winter": "winter",
    "zima": "winter",
    "spring": "spring",
    "wiosna": "spring",
    "summer": "summer",
    "lato": "summer",
    "autumn": "autumn",
    "fall": "autumn",
    "jesień": "autumn",
    "jesien": "autumn",
}


def seed_participants(
    perfumes: Sequence[Perfume],
    size: int,
    *,
    seeding: str = "bt",  # "bt" | "tier" | "random"
    arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
    rng: random.Random | None = None,
    tier_filter: str = "",
    season_filter: str = "",
    brand_filter: str = "",
    gender_filter: str = "",
    exclude_decants: bool = False,
    skip_empty: bool = False,
) -> list[Perfume]:
    """Wybiera i rozstawia uczestników turnieju (najbliższa potęga dwójki 4/8/16/32) z opcjonalnymi filtrami."""
    pool = [p for p in perfumes if p.id is not None]
    if tier_filter:
        pool = [p for p in pool if (p.tier or "").upper() == tier_filter.upper()]
    if season_filter:
        sf_raw = season_filter.strip().casefold()
        sf = _SEASON_ALIASES.get(sf_raw, sf_raw)
        pool = [p for p in pool if float(p.metrics.seasons.get(sf, 0.0) or 0.0) >= 60.0]
    if brand_filter:
        from src.collection_filter import normalize_search_text  # noqa: PLC0415

        bf = normalize_search_text(brand_filter)
        pool = [
            p
            for p in pool
            if bf in normalize_search_text(p.brand or "") or bf in normalize_search_text(p.display_title)
        ]
    if gender_filter:
        from src.collection_filter import matches_gender_filter  # noqa: PLC0415

        pool = [p for p in pool if matches_gender_filter(p, gender_filter)]
    if exclude_decants:
        from src.collection_filter import normalize_search_text  # noqa: PLC0415
        from src.models import parse_volume_ml  # noqa: PLC0415

        def _is_full(p: Perfume) -> bool:
            kind_n = normalize_search_text(p.item_kind or "")
            if any(bad in kind_n for bad in ("odlewka", "probka", "miniatura", "dekant", "sample", "fiolka")):
                return False
            vol = parse_volume_ml(p.volume)
            return not (vol is not None and vol <= 10.0)

        pool = [p for p in pool if _is_full(p)]
    if skip_empty:
        pool = [p for p in pool if not (p.remaining_pct is not None and p.remaining_pct == 0)]
    target = max(4, min(32, 1 << round(math.log2(max(4, size)))))
    stats_map = arena_stats_by_id or {}

    if seeding == "random":
        shuffled = list(pool)
        (rng or random.Random()).shuffle(shuffled)
        return shuffled[:target]
    if seeding == "tier":
        ordered = sorted(pool, key=lambda p: (_TIER_ORDER.get(p.tier, 5), -p.user_rating, p.rank_position))
        return ordered[:target]
    ordered = sorted(
        pool,
        key=lambda p: (
            -(
                stats_map[int(p.id)].conservative_rating
                if (p.id is not None and int(p.id) in stats_map and stats_map[int(p.id)].sessions_count > 0)
                else -10_000.0
            ),
            -(
                stats_map[int(p.id)].display_score
                if (p.id is not None and int(p.id) in stats_map and stats_map[int(p.id)].sessions_count > 0)
                else -10_000
            ),
            _TIER_ORDER.get(p.tier, 5),
            p.rank_position,
        ),
    )
    return ordered[:target]


def _seed_order(size: int) -> list[int]:
    """Zwraca standardową kolejność rozstawienia dla potęgi dwójki (np. 8 -> [0, 7, 3, 4, 1, 6, 2, 5])."""
    order = [0, 1]
    while len(order) < size:
        nxt_size = len(order) * 2
        nxt: list[int] = []
        for s in order:
            nxt.append(s)
            nxt.append(nxt_size - 1 - s)
        order = nxt
    return order[:size]


def build_bracket_matches(participants: Sequence[Perfume]) -> list[TournamentMatch]:
    """Buduje pełną drabinkę pucharową z automatycznym przejściem (bye) i poprawnym rozstawieniem faworytów."""
    n = len(participants)
    if n < 2:
        return []
    bracket_size = 1 << math.ceil(math.log2(n))
    rounds_count = int(math.log2(bracket_size))

    slots: list[int | None] = [int(p.id) for p in participants if p.id is not None]
    while len(slots) < bracket_size:
        slots.append(None)

    seed_order = _seed_order(bracket_size)
    matches: list[TournamentMatch] = []
    first_count = bracket_size // 2
    for mi in range(first_count):
        a = slots[seed_order[mi * 2]]
        b = slots[seed_order[mi * 2 + 1]]
        winner = a if (a is not None and b is None) else (b if (b is not None and a is None) else None)
        matches.append(TournamentMatch(round_index=0, match_index=mi, perfume_a_id=a, perfume_b_id=b, winner_id=winner))

    for r in range(1, rounds_count):
        cnt = bracket_size // (1 << (r + 1))
        matches.extend(TournamentMatch(round_index=r, match_index=mi) for mi in range(cnt))

    # Propaguj automatyczne zwycięstwa (bye)
    for m in matches:
        if m.round_index == 0 and m.winner_id is not None:
            _propagate_winner(matches, m.round_index, m.match_index, m.winner_id)
    return matches


def _find_match(matches: Sequence[TournamentMatch], r: int, mi: int) -> TournamentMatch | None:
    for m in matches:
        if m.round_index == r and m.match_index == mi:
            return m
    return None


def _propagate_winner(matches: Sequence[TournamentMatch], r: int, mi: int, winner_id: int | None) -> None:
    nxt = _find_match(matches, r + 1, mi // 2)
    if nxt is None:
        return
    old_val = nxt.perfume_a_id if mi % 2 == 0 else nxt.perfume_b_id
    if mi % 2 == 0:
        nxt.perfume_a_id = winner_id
    else:
        nxt.perfume_b_id = winner_id
    if old_val != winner_id and nxt.winner_id is not None:
        nxt.winner_id = None
        _propagate_winner(matches, nxt.round_index, nxt.match_index, None)


def record_match_winner(matches: list[TournamentMatch], round_index: int, match_index: int, winner_id: int) -> int | None:
    """Ustawia zwycięzcę meczu, propaguje go dalej i zwraca ID mistrza (jeśli finał rozstrzygnięty)."""
    m = _find_match(matches, round_index, match_index)
    if m is None or winner_id not in (m.perfume_a_id, m.perfume_b_id):
        return None
    m.winner_id = int(winner_id)
    _propagate_winner(matches, round_index, match_index, int(winner_id))
    max_round = max(x.round_index for x in matches)
    final_m = _find_match(matches, max_round, 0)
    return final_m.winner_id if final_m is not None else None


def clear_match_winner(matches: list[TournamentMatch], round_index: int, match_index: int) -> None:
    """Cofa rozstrzygnięcie meczu i czyści zależne mecze w kolejnych rundach."""
    m = _find_match(matches, round_index, match_index)
    if m is None:
        return
    m.winner_id = None
    _propagate_winner(matches, round_index, match_index, None)


def reset_bracket_matches(matches: Sequence[TournamentMatch]) -> list[TournamentMatch]:
    """Resetuje wszystkie wyniki turnieju, zachowując początkowe pary z rundy 1 (oraz bye)."""
    out = [
        TournamentMatch(
            round_index=m.round_index,
            match_index=m.match_index,
            perfume_a_id=m.perfume_a_id if m.round_index == 0 else None,
            perfume_b_id=m.perfume_b_id if m.round_index == 0 else None,
            winner_id=None,
        )
        for m in matches
    ]
    for m in out:
        if m.round_index == 0:
            if m.perfume_a_id is not None and m.perfume_b_id is None:
                m.winner_id = m.perfume_a_id
                _propagate_winner(out, 0, m.match_index, m.perfume_a_id)
            elif m.perfume_b_id is not None and m.perfume_a_id is None:
                m.winner_id = m.perfume_b_id
                _propagate_winner(out, 0, m.match_index, m.perfume_b_id)
    return out


def render_champion_card(
    tournament_name: str,
    champion: Perfume,
    *,
    palette: ThemePalette = DARK_PALETTE,
) -> QImage:
    """Renderuje kartę zwycięzcy turnieju PNG (QPainter)."""
    w, h = 760, 280
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(palette.bg))
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(palette.accent), 3))
        p.drawRoundedRect(QRect(12, 12, w - 24, h - 24), 16, 16)
        p.setFont(QFont("Segoe UI", 14, QFont.Weight.DemiBold))
        p.setPen(QColor(palette.text_muted))
        hdr_txt = p.fontMetrics().elidedText(f"🏆 Mistrz Turnieju: {tournament_name}", Qt.TextElideMode.ElideRight, w - 64)
        p.drawText(QRect(32, 34, w - 64, 32), Qt.AlignmentFlag.AlignCenter, hdr_txt)
        p.setFont(QFont("Segoe UI", 26, QFont.Weight.Bold))
        p.setPen(QColor(palette.accent))
        name = p.fontMetrics().elidedText(champion.display_title, Qt.TextElideMode.ElideRight, w - 80)
        p.drawText(QRect(32, 92, w - 64, 54), Qt.AlignmentFlag.AlignCenter, name)
        acc_txt = " · ".join(a.name for a in champion.accords[:4])
        p.setFont(QFont("Segoe UI", 12))
        p.setPen(QColor(palette.text))
        sub_txt = p.fontMetrics().elidedText(acc_txt or champion.brand, Qt.TextElideMode.ElideRight, w - 64)
        p.drawText(QRect(32, 164, w - 64, 32), Qt.AlignmentFlag.AlignCenter, sub_txt)
        p.setFont(QFont("Segoe UI", 11))
        p.setPen(QColor(palette.text_muted))
        p.drawText(QRect(32, 214, w - 64, 28), Qt.AlignmentFlag.AlignCenter, "MojePerfumy — Turniej Pucharowy")
    finally:
        p.end()
    return img
