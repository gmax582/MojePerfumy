"""Optymalizator zamówień Multi-Shop (Split-Order Solver z kosztem wysyłki i progiem darmowej dostawy)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume
from src.models import Perfume, Shop
from src.shopping_cart import _is_decant_item, _resolve_offer_pricing_with_source


@dataclass(frozen=True)
class MatchedOffer:
    """Dopasowana oferta sprzedawcy dla docelowej pozycji."""

    target: Perfume
    offer: Perfume
    shop: Shop
    price_pln: float
    per_100ml: float | None


@dataclass(frozen=True)
class SellerOrderGroup:
    """Paczka do zamówienia u jednego sprzedawcy."""

    shop: Shop
    items: list[MatchedOffer]
    subtotal_pln: float
    shipping_pln: float
    total_pln: float


@dataclass(frozen=True)
class OrderPlan:
    """Kompletny plan podziału zamówienia między sklepy."""

    label: str
    groups: list[SellerOrderGroup]
    missing_targets: list[Perfume] = field(default_factory=list)
    items_total_pln: float = 0.0
    shipping_total_pln: float = 0.0
    grand_total_pln: float = 0.0
    covered_count: int = 0

    def format_seller_message(self, group: SellerOrderGroup) -> str:
        lines = [f"Cześć! Chciałbym zamówić u Ciebie ({group.shop.name}):"]
        for m in group.items:
            vol = f" ({m.offer.volume})" if m.offer.volume else ""
            lines.append(f"• {m.offer.display_title}{vol} — {m.price_pln:.2f} zł")
        ship_txt = "gratis" if group.shipping_pln <= 0 else f"{group.shipping_pln:.2f} zł"
        thr = group.shop.free_shipping_threshold_pln
        gap_txt = ""
        if group.shipping_pln > 0 and thr is not None and thr > 0 and group.subtotal_pln < thr:
            gap_txt = f" (brakuje {thr - group.subtotal_pln:.2f} zł do darmowej wysyłki)"
        lines.append(f"Suma pozycji: {group.subtotal_pln:.2f} zł | Wysyłka: {ship_txt}{gap_txt} | Razem: {group.total_pln:.2f} zł")
        return "\n".join(lines)


def _shipping_for(shop: Shop, subtotal: float) -> float:
    if subtotal <= 0:
        return 0.0
    thr = shop.free_shipping_threshold_pln
    if thr is not None and thr > 0 and subtotal >= thr:
        return 0.0
    return max(0.0, float(shop.shipping_cost_pln or 0.0))


def _evaluate_assignment(
    label: str,
    chosen: Sequence[MatchedOffer],
    missing: Sequence[Perfume],
) -> OrderPlan:
    by_sid: dict[int, list[MatchedOffer]] = defaultdict(list)
    for m in chosen:
        if m.shop.id is not None:
            by_sid[int(m.shop.id)].append(m)
    groups: list[SellerOrderGroup] = []
    items_tot = 0.0
    ship_tot = 0.0
    for items in by_sid.values():
        shop = items[0].shop
        sub = round(sum(x.price_pln for x in items), 2)
        ship = round(_shipping_for(shop, sub), 2)
        items_tot += sub
        ship_tot += ship
        groups.append(SellerOrderGroup(shop=shop, items=items, subtotal_pln=sub, shipping_pln=ship, total_pln=round(sub + ship, 2)))
    groups.sort(key=lambda g: -g.subtotal_pln)
    return OrderPlan(
        label=label,
        groups=groups,
        missing_targets=list(missing),
        items_total_pln=round(items_tot, 2),
        shipping_total_pln=round(ship_tot, 2),
        grand_total_pln=round(items_tot + ship_tot, 2),
        covered_count=len(chosen),
    )


def optimize_split_order(
    targets: Sequence[Perfume],
    shops: Sequence[Shop],
    shop_perfumes: Sequence[Perfume],
    *,
    prefer_same_kind: bool = True,
    allow_ph_fallback: bool = False,
    allow_decants_when_kind_unset: bool = False,
    excluded_shop_ids: set[int] | None = None,
    optimize_by: str = "total",
) -> list[OrderPlan]:
    """Zwraca do 3 planów zakupu: najtańszy podział (lub najlepszy zł/100ml), najmniej paczek oraz 1 sprzedawca."""
    if not targets or not shops or not shop_perfumes:
        return []
    shop_by_id = {
        int(s.id): s
        for s in shops
        if s.id is not None and not (excluded_shop_ids and int(s.id) in excluded_shop_ids)
    }

    # Indeks dopasowań budowany osobno per sklep, aby zachować oferty alternatywnych sprzedawców.
    offers_by_shop: dict[int, list[Perfume]] = defaultdict(list)
    offer_by_id: dict[int, Perfume] = {}
    for sp in shop_perfumes:
        if sp.id is not None and sp.shop_id in shop_by_id:
            sid = int(sp.shop_id)  # type: ignore[arg-type]
            offers_by_shop[sid].append(sp)
            offer_by_id[int(sp.id)] = sp

    idx_by_shop: dict[int, PerfumeMatchIndex] = {}
    for sid, items in offers_by_shop.items():
        s_idx = PerfumeMatchIndex()
        for sp in items:
            variants = list(dict.fromkeys([sp.display_title, sp.official_name, *candidate_names_for_perfume(sp)]))
            s_idx.add(sp.display_title, [v for v in variants if v], perfume_id=int(sp.id))  # type: ignore[arg-type]
        idx_by_shop[sid] = s_idx

    allowed_sources = ("own", "perfumehub") if allow_ph_fallback else ("own",)
    candidates_per_target: list[tuple[Perfume, list[MatchedOffer]]] = []
    missing: list[Perfume] = []
    for tgt in targets:
        want_decant = _is_decant_item(tgt)
        tgt_variants = [v for v in dict.fromkeys([*candidate_names_for_perfume(tgt), tgt.display_title, tgt.official_name]) if v]
        tgt_title_cf = tgt.display_title.strip().casefold()
        tgt_off_cf = (tgt.official_name or "").strip().casefold()
        best_by_shop: dict[int, MatchedOffer] = {}
        for sid, s_items in offers_by_shop.items():
            s_idx = idx_by_shop[sid]
            matched_ids: set[int] = set()
            for v in tgt_variants:
                if hasattr(s_idx, "find_all_matching_ids"):
                    for mid in s_idx.find_all_matching_ids(v, mode="smart"):
                        matched_ids.add(int(mid))
                else:
                    m = s_idx.find_match_with_id(v, mode="smart")
                    if m is not None and m[0] is not None:
                        matched_ids.add(int(m[0]))
            bottle_cands: dict[int, MatchedOffer] = {}
            decant_cands: dict[int, MatchedOffer] = {}
            for sp in s_items:
                if sp.id is None:
                    continue
                if prefer_same_kind and tgt.item_kind and sp.item_kind and _is_decant_item(sp) != want_decant:
                    continue
                same_name = tgt_title_cf == sp.display_title.strip().casefold()
                same_off = bool(tgt_off_cf and sp.official_name and tgt_off_cf == sp.official_name.strip().casefold())
                if not (same_name or same_off or int(sp.id) in matched_ids):
                    continue
                pr, _vol, per100, src = _resolve_offer_pricing_with_source(sp)
                if src not in allowed_sources or pr is None or pr <= 0:
                    continue
                cand = MatchedOffer(target=tgt, offer=sp, shop=shop_by_id[sid], price_pln=float(pr), per_100ml=per100)
                def _rank_key(o: MatchedOffer) -> tuple[bool, float, float]:
                    if optimize_by == "per_100ml":
                        return (o.per_100ml is None, o.per_100ml if o.per_100ml is not None else float("inf"), o.price_pln)
                    return (False, o.price_pln, o.per_100ml if o.per_100ml is not None else float("inf"))

                if not tgt.item_kind and not allow_decants_when_kind_unset:
                    bucket = decant_cands if _is_decant_item(sp) else bottle_cands
                    prev_b = bucket.get(sid)
                    if prev_b is None or _rank_key(cand) < _rank_key(prev_b):
                        bucket[sid] = cand
                else:
                    prev = best_by_shop.get(sid)
                    if prev is None or _rank_key(cand) < _rank_key(prev):
                        best_by_shop[sid] = cand
            if not tgt.item_kind and not allow_decants_when_kind_unset:
                chosen_bucket = bottle_cands if bottle_cands else decant_cands
                best_by_shop.update(chosen_bucket)
        if best_by_shop:
            opts = sorted(
                best_by_shop.values(),
                key=(
                    (lambda o: (o.per_100ml is None, o.per_100ml if o.per_100ml is not None else float("inf"), o.price_pln))
                    if optimize_by == "per_100ml"
                    else (lambda o: (o.price_pln,))
                ),
            )
            candidates_per_target.append((tgt, opts))
        else:
            missing.append(tgt)

    if not candidates_per_target:
        return []

    # Plan 1: Najtańszy podział (exact branch-and-bound dla <= 12 pozycji, greedy uwzględniający wysyłkę dla > 12)
    best_cost = float("inf")
    best_choice: list[MatchedOffer] = []
    if optimize_by == "per_100ml":
        best_choice = [opts[0] for _tgt, opts in candidates_per_target]
    elif len(candidates_per_target) <= 12:
        n = len(candidates_per_target)
        min_rem = [0.0] * (n + 1)
        for i in range(n - 1, -1, -1):
            min_rem[i] = min_rem[i + 1] + candidates_per_target[i][1][0].price_pln

        cur_sub: dict[int, float] = defaultdict(float)
        cur_pick: list[MatchedOffer] = []

        def _bt(i: int, items_sum: float) -> None:
            nonlocal best_cost, best_choice
            if items_sum + min_rem[i] >= best_cost:
                return
            if i == n:
                ship = sum(_shipping_for(shop_by_id[sid], sub) for sid, sub in cur_sub.items() if sub > 0)
                total = items_sum + ship
                if total < best_cost:
                    best_cost = total
                    best_choice = list(cur_pick)
                return
            for opt in candidates_per_target[i][1]:
                sid = int(opt.shop.id)  # type: ignore[arg-type]
                cur_sub[sid] += opt.price_pln
                cur_pick.append(opt)
                _bt(i + 1, items_sum + opt.price_pln)
                cur_pick.pop()
                cur_sub[sid] -= opt.price_pln
                if cur_sub[sid] <= 1e-6:
                    del cur_sub[sid]

        _bt(0, 0.0)
    else:
        cur_sub_g: dict[int, float] = defaultdict(float)
        ordered = sorted(candidates_per_target, key=lambda pair: (len(pair[1]), pair[1][0].price_pln))
        for _tgt, opts in ordered:
            best_opt = opts[0]
            best_delta = float("inf")
            for opt in opts:
                sid = int(opt.shop.id)  # type: ignore[arg-type]
                prev_sub = cur_sub_g.get(sid, 0.0)
                prev_ship = _shipping_for(opt.shop, prev_sub)
                new_ship = _shipping_for(opt.shop, prev_sub + opt.price_pln)
                delta = opt.price_pln + (new_ship - prev_ship)
                if delta < best_delta:
                    best_delta = delta
                    best_opt = opt
            cur_sub_g[int(best_opt.shop.id)] += best_opt.price_pln  # type: ignore[arg-type]
            best_choice.append(best_opt)

    plans: list[OrderPlan] = [_evaluate_assignment("💸 Najtańszy plan (z wysyłką)", best_choice, missing)]

    def _plan_sig(pl: OrderPlan) -> tuple[int, ...]:
        return tuple(sorted(int(m.offer.id) for g in pl.groups for m in g.items if m.offer.id is not None))

    seen_sigs: set[tuple[int, ...]] = {_plan_sig(plans[0])}

    # Plan 2: Najmniej paczek (pokrywa wszystkie dostępne pozycje metodą greedy set-cover)
    remaining_targets = list(candidates_per_target)
    fewest_picks: list[MatchedOffer] = []
    while remaining_targets:
        best_sid: int | None = None
        best_key: tuple[int, float] = (-1, float("-inf"))
        best_subset: list[MatchedOffer] = []
        for s in shops:
            if s.id is None:
                continue
            sid = int(s.id)
            hits = [next((o for o in opts if o.shop.id == sid), None) for _t, opts in remaining_targets]
            valid_hits = [h for h in hits if h is not None]
            if not valid_hits:
                continue
            sub = sum(h.price_pln for h in valid_hits)
            key = (len(valid_hits), -(sub + _shipping_for(s, sub)))
            if key > best_key:
                best_key = key
                best_sid = sid
                best_subset = valid_hits
        if best_sid is None or not best_subset:
            break
        fewest_picks.extend(best_subset)
        covered_ids = {id(m.target) for m in best_subset}
        remaining_targets = [(t, opts) for t, opts in remaining_targets if id(t) not in covered_ids]
    if fewest_picks:
        plan_few = _evaluate_assignment("📬 Najmniej paczek", fewest_picks, missing)
        sig_few = _plan_sig(plan_few)
        if sig_few not in seen_sigs:
            plans.append(plan_few)
            seen_sigs.add(sig_few)

    # Plan 3: Najlepszy pojedynczy sklep (najwyższe pokrycie, potem najniższy koszt)
    best_single: OrderPlan | None = None
    for s in shops:
        if s.id is None:
            continue
        sid = int(s.id)
        picks: list[MatchedOffer] = []
        miss_s = list(missing)
        for tgt, opts in candidates_per_target:
            hit = next((o for o in opts if o.shop.id == sid), None)
            if hit is not None:
                picks.append(hit)
            else:
                miss_s.append(tgt)
        if not picks:
            continue
        cand_plan = _evaluate_assignment(f"📦 Jedna paczka: {s.name}", picks, miss_s)
        if best_single is None or (cand_plan.covered_count, -cand_plan.grand_total_pln) > (best_single.covered_count, -best_single.grand_total_pln):
            best_single = cand_plan
    if best_single is not None and _plan_sig(best_single) not in seen_sigs:
        plans.append(best_single)

    return plans
