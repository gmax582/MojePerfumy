"""Silnik Centrum Okazji & Strażnika Cen (łączy price_alerts, list_price_drops, ATL oraz oferty sklepów)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from src.db_alerts_mixin import PriceAlertRule
from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume
from src.models import Perfume
from src.shopping_cart import _is_decant_item, _resolve_offer_pricing_with_source


@dataclass(frozen=True)
class DealHit:
    """Wykryta okazja cenowa lub spełniony alert dla konkretnego perfuma."""

    perfume: Perfume
    current_per_100ml: float | None
    target_per_100ml: float | None
    drop_vs_avg_pct: float | None
    is_atl: bool = False
    cheaper_shop_hint: str = ""
    reasons: list[str] = field(default_factory=list)
    cheaper_shop_perfume_id: int | None = None


def evaluate_watchlist_deals(
    perfumes: Sequence[Perfume],
    *,
    alerts: Sequence[PriceAlertRule],
    drops_vs_avg: dict[int, float],
    list_history_cb: Callable[[int], list[dict[str, object]]] | None = None,
    shop_perfumes: Sequence[Perfume] = (),
    muted_pids: set[int] | None = None,
) -> list[DealHit]:
    """Łączy reguły alertów, spadki względem średniej z price_history, ATL i tańsze oferty ze wszystkich sklepów."""
    alert_by_pid = {int(a.perfume_id): a for a in alerts if a.enabled}
    muted_set = {int(pid) for pid in (muted_pids or ())} | {
        int(a.perfume_id) for a in alerts if not a.enabled
    }

    # Indeks per-sklep: dzięki temu tańsza oferta w drugim sklepie z nieco inną nazwą nie jest gubiona.
    shop_indexes: dict[int | str, PerfumeMatchIndex] = {}
    shop_by_id: dict[int, Perfume] = {}
    if shop_perfumes:
        grouped: dict[int | str, list[Perfume]] = defaultdict(list)
        for sp in shop_perfumes:
            if sp.id is not None:
                shop_by_id[int(sp.id)] = sp
                skey: int | str = int(sp.shop_id) if sp.shop_id is not None else (sp.shop_name or "").strip().casefold()
                grouped[skey].append(sp)
        for skey, bucket in grouped.items():
            idx = PerfumeMatchIndex()
            for sp in bucket:
                variants = list(dict.fromkeys([sp.display_title, sp.official_name, *candidate_names_for_perfume(sp)]))
                idx.add(sp.display_title, [v for v in variants if v], perfume_id=int(sp.id))  # type: ignore[arg-type]
            shop_indexes[skey] = idx

    hits: list[DealHit] = []
    for p in perfumes:
        if p.id is None:
            continue
        pid = int(p.id)
        if pid in muted_set:
            continue
        from src.models import effective_perfumehub_price_per_100ml, parse_volume_ml  # noqa: PLC0415

        alert = alert_by_pid.get(pid)
        cur_p100 = effective_perfumehub_price_per_100ml(p.metrics)
        drop_pct = drops_vs_avg.get(pid)
        reasons: list[str] = []
        is_atl = False

        if alert is not None and alert.target_per_100ml is not None and cur_p100 is not None and cur_p100 <= alert.target_per_100ml + 0.01:
            reasons.append(f"Osiągnięto cel ({cur_p100:.0f} ≤ {alert.target_per_100ml:.0f} zł/100ml)")

        min_drop = alert.min_drop_pct if alert is not None else 5.0
        if drop_pct is not None and drop_pct <= -abs(min_drop):
            reasons.append(f"Spadek {drop_pct:.1f}% vs średnia")

        if list_history_cb is not None and cur_p100 is not None and cur_p100 > 0:
            hist = list_history_cb(pid)
            p_vol_ml = float(p.metrics.perfumehub_volume_ml or 0.0) or (parse_volume_ml(p.volume) or 0.0)
            p_is_small = 0.0 < p_vol_ml < 15.0
            same_vol_vals: list[float] = []
            bucket_vals: list[float] = []
            for r in hist:
                r_p100 = float(r.get("per_100ml") or 0.0)
                if r_p100 <= 0:
                    continue
                r_vol = float(r.get("volume_ml") or 0.0)
                if p_vol_ml > 0 and r_vol > 0:
                    if abs(r_vol - p_vol_ml) <= 0.5:
                        same_vol_vals.append(r_p100)
                    if (r_vol < 15.0) != p_is_small:
                        continue
                bucket_vals.append(r_p100)
            vals = same_vol_vals if len(same_vol_vals) >= 2 else bucket_vals
            if len(vals) >= 2:
                hist_avg = sum(vals) / len(vals)
                real_drop_pct = ((cur_p100 - hist_avg) / hist_avg) * 100.0 if hist_avg > 0 else 0.0
                if cur_p100 <= min(vals) + 0.5 and real_drop_pct <= -2.0:
                    is_atl = True
                    reasons.append("Historyczne minimum (ATL)")

        cheaper_hint = ""
        cheaper_shop_pid: int | None = None
        if shop_indexes:
            best_sp: Perfume | None = None
            best_sp_p100: float | None = None
            p_variants = [v for v in dict.fromkeys([*candidate_names_for_perfume(p), p.display_title]) if v]
            for s_idx in shop_indexes.values():
                matched_id: int | None = None
                for v in p_variants:
                    m = s_idx.find_match_with_id(v, mode="smart")
                    if m is not None and m[0] is not None:
                        matched_id = int(m[0])
                        break
                if matched_id is None:
                    continue
                cand = shop_by_id.get(matched_id)
                if cand is None:
                    continue
                p_eff_decant = _is_decant_item(p) or (0.0 < (parse_volume_ml(p.volume) or 0.0) < 15.0)
                cand_eff_decant = _is_decant_item(cand) or (0.0 < (parse_volume_ml(cand.volume) or 0.0) < 15.0)
                if (p.item_kind or p_eff_decant) and (cand.item_kind or cand_eff_decant) and cand_eff_decant != p_eff_decant:
                    continue
                _pr, _vol, sp_p100, src = _resolve_offer_pricing_with_source(cand)
                if src != "own" or sp_p100 is None or sp_p100 <= 0:
                    continue
                if (cur_p100 is None or sp_p100 < cur_p100 * 0.95) and (best_sp_p100 is None or sp_p100 < best_sp_p100):
                    best_sp_p100 = sp_p100
                    best_sp = cand
            if best_sp is not None and best_sp_p100 is not None:
                cheaper_hint = f"{best_sp.shop_name}: {best_sp_p100:.0f} zł/100ml"
                cheaper_shop_pid = int(best_sp.id) if best_sp.id is not None else None
                reasons.append(f"Taniej w sklepie {cheaper_hint}")

        if reasons:
            hits.append(
                DealHit(
                    perfume=p,
                    current_per_100ml=round(float(cur_p100), 2) if cur_p100 is not None else None,
                    target_per_100ml=alert.target_per_100ml if alert is not None else None,
                    drop_vs_avg_pct=round(float(drop_pct), 1) if drop_pct is not None else None,
                    is_atl=is_atl,
                    cheaper_shop_hint=cheaper_hint,
                    reasons=reasons,
                    cheaper_shop_perfume_id=cheaper_shop_pid,
                )
            )

    hits.sort(
        key=lambda h: (
            not any("Osiągnięto cel" in r for r in h.reasons),
            not h.is_atl,
            h.drop_vs_avg_pct if h.drop_vs_avg_pct is not None else 0.0,
        )
    )
    return hits
