"""Asystent przeglądu kolekcji (Declutter & Rotation): wskazuje zbędne, zapomniane i zdublowane zapachy."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from src.models import Perfume, days_since_date, effective_pln_price, parse_price_pln, parse_volume_ml
from src.ranking_engine import PerfumeRatingStats
from src.similarity_checker import CollectionSimilarityIndex


@dataclass(frozen=True)
class DeclutterCandidate:
    """Pojedynczy kandydat do rotacji, oddania lub sprzedaży."""

    perfume: Perfume
    category: str  # "redundant" | "forgotten" | "low_arena"
    reason: str
    estimated_recovery_pln: float | None = None
    severity: float = 0.0


@dataclass(frozen=True)
class DeclutterReport:
    """Podzielony raport przeglądu kolekcji."""

    redundant: list[DeclutterCandidate] = field(default_factory=list)
    forgotten: list[DeclutterCandidate] = field(default_factory=list)
    low_arena: list[DeclutterCandidate] = field(default_factory=list)
    total_estimated_recovery_pln: float = 0.0


def estimate_perfume_value_pln(p: Perfume, *, include_remaining_pct: bool = True) -> float | None:
    """Szacuje wartość flakonu/odlewki z bezpiecznym skalowaniem ceny PerfumeHub i uwzględnieniem zużycia."""
    own_price = parse_price_pln(p.price)
    own_vol = parse_volume_ml(p.volume)
    is_decant = (p.item_kind or "").strip().casefold() in (
        "odlewka",
        "próbka",
        "probka",
        "miniatura",
        "dekant",
        "decant",
        "fiolka",
        "sample",
    )
    if own_price is not None and own_price > 0:
        base_pln: float | None = own_price
    else:
        m = p.metrics
        ph_price = m.perfumehub_price_pln
        ph_vol = float(m.perfumehub_volume_ml) if (m.perfumehub_volume_ml is not None and m.perfumehub_volume_ml > 0) else None
        ph_best = m.perfumehub_best_per_100ml or m.perfumehub_price_per_100ml
        if is_decant:
            if ph_price is not None and ph_price > 0 and own_vol is not None and own_vol > 0 and ph_vol is not None and ph_vol > 0:
                base_pln = float(ph_price) * (own_vol / ph_vol)
            else:
                base_pln = None
        elif ph_vol is not None and ph_vol >= 15.0 and ph_price is not None and ph_price > 0:
            base_pln = float(ph_price) * (own_vol / ph_vol) if (own_vol is not None and own_vol > 0) else float(ph_price)
        elif ph_best is not None and ph_best > 0 and own_vol is not None and own_vol >= 15.0:
            base_pln = float(ph_best) * (own_vol / 100.0)
        else:
            base_pln = effective_pln_price(p)
    if base_pln is None or base_pln <= 0:
        return None
    if not include_remaining_pct:
        return round(base_pln, 2)
    has_fractional_vol = "/" in (p.volume or "")
    pct = 100 if (p.remaining_pct is None or has_fractional_vol) else max(0, min(100, int(p.remaining_pct)))
    if pct == 0:
        return 0.0
    return round(base_pln * (pct / 100.0), 2)


def _estimate_recovery(p: Perfume) -> float | None:
    val = estimate_perfume_value_pln(p, include_remaining_pct=True)
    if val is None:
        return None
    if val <= 0:
        return 0.0
    # Realistyczna wycena odsprzedaży (ok. 70% wartości rynkowej proporcjonalnie do pozostałego płynu)
    return round(val * 0.70, 0)


def analyze_collection_declutter(
    owned_perfumes: Sequence[Perfume],
    *,
    last_worn_at: dict[int, str] | None = None,
    arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
    forgotten_days: int = 60,
    now_dt: datetime | None = None,
) -> DeclutterReport:
    """Analizuje kolekcję pod kątem zdublowanego DNA, zapomnianych flakonów i niskich wyników w Arenie."""
    if not owned_perfumes:
        return DeclutterReport()

    worn_map = last_worn_at or {}
    arena_map = arena_stats_by_id or {}
    if now_dt is not None:
        now_ref = now_dt.astimezone().replace(tzinfo=None) if now_dt.tzinfo is not None else now_dt
    else:
        now_ref = datetime.now(tz=UTC).astimezone().replace(tzinfo=None)
    active_owned = [p for p in owned_perfumes if p.remaining_pct != 0]
    sim_idx = CollectionSimilarityIndex(active_owned)

    redundant: list[DeclutterCandidate] = []
    forgotten: list[DeclutterCandidate] = []
    low_arena: list[DeclutterCandidate] = []
    unique_recovery: dict[int, float] = {}

    def _quality_key(p: Perfume) -> float:
        pid = int(p.id) if p.id is not None else -1
        st = arena_map.get(pid)
        if st is not None and st.sessions_count > 0:
            return float(st.display_score)
        if p.user_rating > 0:
            return 1150.0 + p.user_rating * 55.0
        tier_val = {"S": 1680.0, "A": 1580.0, "B": 1480.0, "C": 1380.0, "D": 1260.0}.get(p.tier, 1450.0)
        return tier_val - p.rank_position * 0.5

    for p in active_owned:
        if p.id is None:
            continue
        pid = int(p.id)
        rec_pln = _estimate_recovery(p)

        # 1. Zdublowane DNA (wysokie podobieństwo >= 78% do wyżej ocenianego perfuma z kolekcji)
        hits = sim_idx.find_similar(p, min_score_pct=78, top_k=5)
        my_q = _quality_key(p)
        better_hits = [h for h in hits if _quality_key(h.owned_perfume) > my_q + 20.0]
        if better_hits:
            best_hit = max(better_hits, key=lambda h: (h.score_pct, _quality_key(h.owned_perfume)))
            redundant.append(
                DeclutterCandidate(
                    perfume=p,
                    category="redundant",
                    reason=f"Zdublowane DNA ({best_hit.score_pct}%) wobec wyżej cenionego: {best_hit.owned_perfume.display_title}",
                    estimated_recovery_pln=rec_pln,
                    severity=float(best_hit.score_pct),
                )
            )
            if rec_pln is not None:
                unique_recovery[pid] = rec_pln

        # 2. Zapomniane (nienoszone >= forgotten_days lub nigdy nielogowane mimo posiadania >= forgotten_days)
        ts = worn_map.get(pid)
        days = days_since_date(ts, now_ref) if ts else None
        if days is None:
            added_days = days_since_date(p.created_at, now_ref) if p.created_at else None
            if added_days is None or added_days >= forgotten_days:
                forgotten.append(
                    DeclutterCandidate(
                        perfume=p,
                        category="forgotten",
                        reason="Nigdy nieodnotowany w Dzienniku noszenia",
                        estimated_recovery_pln=rec_pln,
                        severity=float(forgotten_days + 10),
                    )
                )
                if rec_pln is not None:
                    unique_recovery[pid] = rec_pln
        elif days >= forgotten_days:
            forgotten.append(
                DeclutterCandidate(
                    perfume=p,
                    category="forgotten",
                    reason=f"Nienoszony od {days} dni",
                    estimated_recovery_pln=rec_pln,
                    severity=float(days),
                )
            )
            if rec_pln is not None:
                unique_recovery[pid] = rec_pln

        # 3. Nisko w Arenie (przetestowany >= 2 sesje, rating < 1420 lub Tier D / ocena <= 4.5)
        st = arena_map.get(pid)
        if st is not None and st.sessions_count >= 2 and st.display_score < 1420:
            low_arena.append(
                DeclutterCandidate(
                    perfume=p,
                    category="low_arena",
                    reason=f"Niski wynik w Arenie: {st.display_score} pkt po {st.sessions_count} testach (winrate {st.winrate_pct:.0f}%)",
                    estimated_recovery_pln=rec_pln,
                    severity=float(1500 - st.display_score),
                )
            )
            if rec_pln is not None:
                unique_recovery[pid] = rec_pln
        elif (p.tier == "D" or (0.0 < p.user_rating <= 4.5)) and not (
            st is not None and st.sessions_count >= 2 and st.display_score >= 1500
        ):
            if p.tier == "D" and p.user_rating > 0:
                reason_txt = f"Tier D · ocena {p.user_rating:.1f}/10"
            elif p.tier == "D":
                reason_txt = "Oznaczony jako Tier D"
            else:
                reason_txt = f"Niska własna ocena: {p.user_rating:.1f}/10"
            low_arena.append(
                DeclutterCandidate(
                    perfume=p,
                    category="low_arena",
                    reason=reason_txt,
                    estimated_recovery_pln=rec_pln,
                    severity=100.0,
                )
            )
            if rec_pln is not None:
                unique_recovery[pid] = rec_pln

    redundant.sort(key=lambda c: (-c.severity, c.perfume.rank_position))
    forgotten.sort(key=lambda c: (-c.severity, c.perfume.rank_position))
    low_arena.sort(key=lambda c: (-c.severity, c.perfume.rank_position))

    return DeclutterReport(
        redundant=redundant,
        forgotten=forgotten,
        low_arena=low_arena,
        total_estimated_recovery_pln=round(sum(unique_recovery.values()), 0),
    )
