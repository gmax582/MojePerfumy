"""Planer zakupów i koszyk budżetowy dla ofert ze Sklepów i Listy Życzeń."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from src.models import Perfume, parse_price_pln, parse_volume_ml
from src.similarity_checker import CollectionSimilarityIndex


@dataclass(frozen=True)
class CartLine:
    """Pojedyncza pozycja w koszyku zakupowym z ostrzeżeniami cenowymi i podobieństwa."""

    perfume: Perfume
    price_pln: float | None
    volume_ml: float | None
    per_100ml: float | None
    cheaper_shop_hint: str = ""
    similar_owned_hint: str = ""


@dataclass(frozen=True)
class CartSummary:
    """Podsumowanie koszyka zakupowego."""

    lines: list[CartLine] = field(default_factory=list)
    total_pln: float = 0.0
    total_ml: float = 0.0
    priced_count: int = 0
    unpriced_count: int = 0
    avg_per_100ml: float | None = None
    budget_pln: float | None = None
    over_budget_pln: float = 0.0


def _resolve_offer_pricing(p: Perfume) -> tuple[float | None, float | None, float | None]:
    """Zwraca spójną trójkę (price_pln, volume_ml, per_100ml) zawsze z tego samego źródła (własna oferta vs PerfumeHub)."""
    own_price = parse_price_pln(p.price)
    own_vol = parse_volume_ml(p.volume)
    if own_price is not None and own_price > 0:
        per100 = round((own_price / own_vol) * 100.0, 2) if (own_vol is not None and own_vol > 0) else None
        return own_price, own_vol, per100

    m = p.metrics
    ph_price = m.perfumehub_price_pln
    if ph_price is not None and ph_price > 0:
        ph_vol = float(m.perfumehub_volume_ml) if (m.perfumehub_volume_ml is not None and m.perfumehub_volume_ml > 0) else None
        if m.perfumehub_price_per_100ml is not None and m.perfumehub_price_per_100ml > 0:
            per100 = round(float(m.perfumehub_price_per_100ml), 2)
        elif ph_vol is not None:
            per100 = round((float(ph_price) / ph_vol) * 100.0, 2)
        else:
            per100 = None
        return float(ph_price), ph_vol, per100

    return None, own_vol, None


def build_cart_summary(
    selected: Sequence[Perfume],
    *,
    owned_perfumes: Sequence[Perfume] = (),
    all_shop_perfumes: Sequence[Perfume] = (),
    budget_pln: float | None = None,
) -> CartSummary:
    """Buduje podsumowanie koszyka wraz z alertami o tańszym sklepie i duplikatach DNA w kolekcji."""
    sim_idx = CollectionSimilarityIndex(owned_perfumes) if owned_perfumes else None

    # Indeks najtańszej oferty per znormalizowana nazwa w innych sklepach
    cheapest_by_name: dict[str, tuple[float, str]] = {}
    for sp in all_shop_perfumes:
        _pr, _vol, per100 = _resolve_offer_pricing(sp)
        if per100 is None or per100 <= 0:
            continue
        key = sp.display_title.strip().casefold()
        if not key:
            continue
        prev = cheapest_by_name.get(key)
        if prev is None or per100 < prev[0]:
            cheapest_by_name[key] = (per100, sp.shop_name or "Inny sklep")

    lines: list[CartLine] = []
    total_pln = 0.0
    total_ml = 0.0
    paired_pln = 0.0
    paired_ml = 0.0
    priced_count = 0
    unpriced_count = 0

    for p in selected:
        pr, vol, per100 = _resolve_offer_pricing(p)
        if pr is not None:
            total_pln += pr
            priced_count += 1
        else:
            unpriced_count += 1
        if vol is not None and vol > 0:
            total_ml += vol
        if pr is not None and vol is not None and vol > 0:
            paired_pln += pr
            paired_ml += vol

        cheaper_hint = ""
        if per100 is not None:
            best = cheapest_by_name.get(p.display_title.strip().casefold())
            if best is not None and best[0] + 1.0 < per100 and best[1] != (p.shop_name or ""):
                cheaper_hint = f"Taniej w „{best[1]}” ({best[0]:.0f} zł/100ml)"

        sim_hint = ""
        if sim_idx is not None:
            hits = sim_idx.find_similar(p, min_score_pct=72, top_k=1)
            if hits:
                h = hits[0]
                sim_hint = f"Podobny do: {h.owned_perfume.display_title} ({h.score_pct}%)"

        lines.append(
            CartLine(
                perfume=p,
                price_pln=round(pr, 2) if pr is not None else None,
                volume_ml=vol,
                per_100ml=per100,
                cheaper_shop_hint=cheaper_hint,
                similar_owned_hint=sim_hint,
            )
        )

    avg_per_100 = round((paired_pln / paired_ml) * 100.0, 2) if (paired_pln > 0 and paired_ml > 0) else None
    over_budget = max(0.0, round(total_pln - budget_pln, 2)) if (budget_pln is not None and budget_pln > 0) else 0.0
    return CartSummary(
        lines=lines,
        total_pln=round(total_pln, 2),
        total_ml=round(total_ml, 1),
        priced_count=priced_count,
        unpriced_count=unpriced_count,
        avg_per_100ml=avg_per_100,
        budget_pln=budget_pln,
        over_budget_pln=over_budget,
    )


def auto_fill_cart_for_budget(
    candidates: Sequence[Perfume],
    budget_pln: float,
    *,
    priority: str = "value",  # "value" | "tier" | "rank"
) -> list[Perfume]:
    """Automatycznie dobiera zestaw perfum mieszczący się w budżecie (PLN) wg wybranego priorytetu."""
    if budget_pln <= 0:
        return []
    tier_rank = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4, "": 5}
    scored: list[tuple[tuple[float, float, int], float, Perfume]] = []
    for idx, p in enumerate(candidates):
        pr, _vol, per100_opt = _resolve_offer_pricing(p)
        if pr is None or pr <= 0 or pr > budget_pln:
            continue
        per100 = per100_opt if (per100_opt is not None and per100_opt > 0) else 1e9
        if priority == "tier":
            key = (float(tier_rank.get(p.tier, 5)), -float(p.user_rating or 0.0), idx)
        elif priority == "rank":
            key = (float(p.rank_position), per100, idx)
        else:  # "value" — najlepsza cena/100ml, potem Tier
            key = (per100, float(tier_rank.get(p.tier, 5)), idx)
        scored.append((key, pr, p))

    scored.sort(key=lambda item: item[0])
    chosen: list[Perfume] = []
    spent = 0.0
    for _key, pr, p in scored:
        if spent + pr <= budget_pln + 1e-6:
            chosen.append(p)
            spent += pr
    return chosen


def format_order_text(summary: CartSummary) -> str:
    """Formatuje czystą listę zamówienia gotową do wklejenia sprzedawcy."""
    if not summary.lines:
        return ""
    out: list[str] = []
    for idx, line in enumerate(summary.lines, start=1):
        p = line.perfume
        vol_part = f" ({p.volume.strip()})" if p.volume.strip() else ""
        pr_part = f" — {line.price_pln:.2f} zł" if line.price_pln is not None else ""
        shop_part = f" [{p.shop_name}]" if p.shop_name else ""
        out.append(f"{idx}. {p.display_title}{vol_part}{pr_part}{shop_part}")
    out.append("")
    ml_txt = f" · łącznie {summary.total_ml:g} ml" if summary.total_ml > 0 else ""
    out.append(f"Razem: {summary.total_pln:.2f} zł ({len(summary.lines)} poz.{ml_txt})")
    return "\n".join(out)
