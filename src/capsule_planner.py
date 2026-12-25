"""Planer Garderoby Kapsułowej, Tacy Miesiąca i zestawu wyjazdowego (set-cover różnorodności)."""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass

from src.models import SAMPLE_KIND_KEYS, Perfume, days_since_date, parse_volume_ml
from src.ranking_engine import DEFAULT_BETA, DEFAULT_MU, PerfumeRatingStats
from src.scent_vectors import build_accord_vector, cosine_similarity, vector_norm
from src.text_utils import pl_plural

_ML_PER_DAY_ESTIMATE = 0.5
_TIER_BOOST = {"S": 18.0, "A": 12.0, "B": 6.0, "C": 1.0, "D": -5.0}


@dataclass(frozen=True)
class CapsulePick:
    """Pojedyncza pozycja zaproponowana do kapsuły / tacy."""

    perfume: Perfume
    role_label: str
    volume_ml: float | None


def _available_ml(p: Perfume) -> float | None:
    raw_vol = (p.volume or "").strip()
    vol = parse_volume_ml(raw_vol)
    if vol is None or vol <= 0:
        return None
    if "/" in raw_vol:
        return round(float(vol), 1)
    pct = 100 if p.remaining_pct is None else max(0, min(100, int(p.remaining_pct)))
    return round(vol * (pct / 100.0), 1)


def generate_capsule_plan(
    owned_perfumes: Sequence[Perfume],
    *,
    kind: str = "monthly_tray",  # "monthly_tray" | "travel"
    count: int = 6,
    season: str = "",
    days: int = 30,
    max_total_ml: float | None = None,
    prefer_decants: bool = False,
    exclude_unknown_volume: bool = False,
    last_worn_at: dict[int, str] | None = None,
    arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
    rng: random.Random | None = None,
    avoid_ids: set[int] | None = None,
) -> list[CapsulePick]:
    """Układa zdywersyfikowaną Tacę Miesiąca lub bagaż wyjazdowy z minimalnym dublowaniem akordów."""
    pool = [p for p in owned_perfumes if p.id is not None and p.remaining_pct != 0]
    if not pool:
        return []
    target_n = max(1, min(len(pool), int(count)))
    min_needed_ml = max(0.5, float(days) * _ML_PER_DAY_ESTIMATE) if kind == "travel" else 0.0
    per_pick_min_ml = max(0.5, min_needed_ml / target_n) if kind == "travel" else 0.0
    stats_map = arena_stats_by_id or {}
    worn_map = last_worn_at or {}
    avoid = avoid_ids or set()

    vecs = {int(p.id): build_accord_vector(p, max_accords=6, default_pct=50.0) for p in pool if p.id is not None}
    norms = {pid: vector_norm(v) for pid, v in vecs.items()}

    def _base_score(p: Perfume) -> float:
        pid = int(p.id)  # type: ignore[arg-type]
        sc = 50.0 + _TIER_BOOST.get(p.tier, 0.0)
        st = stats_map.get(pid)
        if st is not None and st.sessions_count > 0:
            sc += ((float(st.mu) - DEFAULT_MU) / DEFAULT_BETA) * 8.0
        if season and p.metrics.seasons:
            sc += (float(p.metrics.seasons.get(season, 0.0) or 0.0) / 100.0) * 28.0
        elif not season and p.metrics.seasons:
            from src.sotd_recommender import detect_current_season  # noqa: PLC0415

            auto_se = detect_current_season()
            sc += (float(p.metrics.seasons.get(auto_se, 0.0) or 0.0) / 100.0) * 20.0
        if prefer_decants or kind == "travel":
            if (p.item_kind or "").strip().casefold() in SAMPLE_KIND_KEYS:
                sc += 16.0
            else:
                av = _available_ml(p)
                if av is not None and av > 50.0:
                    sc -= 8.0
        if kind == "monthly_tray":
            d_since = days_since_date(worn_map.get(pid, "")) if pid in worn_map else None
            if d_since is None:
                sc += 6.0  # delikatna zachęta do ruszenia zapomnianych zapachów
            elif d_since >= 30:
                sc += min(6.0, d_since / 15.0)
        if pid in avoid:
            sc -= 24.0
        if rng is not None:
            sc += rng.uniform(0.0, 9.0)
        return sc

    # Role rotacyjne do pokrycia (np. dzień, wieczór, uniwersalny)
    roles = ["Dzień / Casual", "Biuro / Czysty", "Wieczór / Wyjście", "Specjalna okazja", "Świeży kontrast", "Komfortowy / Baza"]
    chosen: list[CapsulePick] = []
    chosen_ids: set[int] = set()
    used_ml = 0.0

    for idx in range(target_n):
        best_p: Perfume | None = None
        best_val = -1e9
        role = roles[idx % len(roles)]
        for p in pool:
            pid = int(p.id)  # type: ignore[arg-type]
            if pid in chosen_ids:
                continue
            av = _available_ml(p)
            if kind == "travel":
                if exclude_unknown_volume and av is None:
                    continue
                if av is not None and av < per_pick_min_ml:
                    continue
            if max_total_ml is not None and max_total_ml > 0:
                if exclude_unknown_volume and av is None:
                    continue
                if av is not None and (used_ml + av) > max_total_ml:
                    continue
            sc = _base_score(p)
            if role.startswith("Wieczór"):
                sc += float(p.metrics.time_of_day.get("night", 0.0) or 0.0) * 0.16
            elif role.startswith(("Dzień", "Biuro")):
                sc += float(p.metrics.time_of_day.get("day", 0.0) or 0.0) * 0.16
            # Kara za podobieństwo do już dobranych zapachów w kapsule
            if chosen:
                max_sim = max(
                    cosine_similarity(vecs[pid], vecs[int(c.perfume.id)], norm_a=norms[pid], norm_b=norms[int(c.perfume.id)])
                    for c in chosen
                    if c.perfume.id is not None
                )
                sc -= max_sim * 38.0
            if sc > best_val:
                best_val = sc
                best_p = p
        if best_p is None:
            break
        chosen_ids.add(int(best_p.id))  # type: ignore[arg-type]
        av = _available_ml(best_p)
        if av is not None:
            used_ml += av
        chosen.append(CapsulePick(perfume=best_p, role_label=role, volume_ml=av))

    return chosen


def format_capsule_checklist(name: str, picks: Sequence[CapsulePick], *, max_total_ml: float | None = None) -> str:
    word = pl_plural(len(picks), "zapach", "zapachy", "zapachów")
    lines = [f"🧳 {name} ({len(picks)} {word}):"]
    tot_ml = 0.0
    for pk in picks:
        vol_txt = f" · {pk.volume_ml:g} ml" if pk.volume_ml is not None else ""
        if pk.volume_ml is not None:
            tot_ml += pk.volume_ml
        kind_txt = f" [{pk.perfume.item_kind}]" if pk.perfume.item_kind else ""
        lines.append(f"[ ] {pk.perfume.display_title}{kind_txt}{vol_txt} — {pk.role_label}")
    if tot_ml > 0:
        cap = f" / limit {max_total_ml:g} ml" if (max_total_ml is not None and max_total_ml > 0) else ""
        lines.append(f"Łącznie płynu: {tot_ml:g} ml{cap}")
    return "\n".join(lines)
