"""Planer zakupów i koszyk budżetowy dla ofert ze Sklepów i Listy Życzeń."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from src.models import Perfume, parse_price_pln, parse_volume_ml
from src.similarity_checker import CollectionSimilarityIndex
from src.text_utils import normalize_key, pl_plural


@dataclass(frozen=True)
class CartLine:
    """Pojedyncza pozycja w koszyku zakupowym z ostrzeżeniami cenowymi i podobieństwa."""

    perfume: Perfume
    price_pln: float | None
    volume_ml: float | None
    per_100ml: float | None
    cheaper_shop_hint: str = ""
    similar_owned_hint: str = ""
    price_source: str = ""  # "own" | "perfumehub" | ""
    qty: int = 1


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
    extra_cost_pln: float = 0.0


def _is_decant_item(p: Perfume) -> bool:
    return p.item_kind in ("Odlewka", "Próbka", "Miniatura")


def _resolve_offer_pricing_with_source(
    p: Perfume,
    *,
    allow_ph_fallback: bool = True,
) -> tuple[float | None, float | None, float | None, str]:
    """Zwraca spójną czwórkę (price_pln, volume_ml, per_100ml, source) z jednego źródła."""
    own_price = parse_price_pln(p.price)
    own_vol = parse_volume_ml(p.volume)
    if own_price is not None and own_price > 0:
        per100 = round((own_price / own_vol) * 100.0, 2) if (own_vol is not None and own_vol > 0) else None
        return own_price, own_vol, per100, "own"

    if not allow_ph_fallback:
        return None, own_vol, None, ""

    m = p.metrics
    ph_price = m.perfumehub_price_pln
    is_decant = _is_decant_item(p)
    if ph_price is not None and ph_price > 0:
        ph_vol = float(m.perfumehub_volume_ml) if (m.perfumehub_volume_ml is not None and m.perfumehub_volume_ml > 0) else None
        if own_vol is not None and own_vol > 0 and ph_vol is not None and ph_vol > 0 and is_decant:
            scaled_price = float(ph_price) * (own_vol / ph_vol)
            per100 = round((float(ph_price) / ph_vol) * 100.0, 2)
            return round(scaled_price, 2), own_vol, per100, "perfumehub"
        if is_decant and (own_vol is None or ph_vol is None):
            return None, own_vol, None, ""
        # Dla pełnego flakonu nie zwracaj ceny małej odlewki PH (< 15 ml)
        if not is_decant and ph_vol is not None and ph_vol < 15.0:
            ph_best = m.perfumehub_best_per_100ml or m.perfumehub_price_per_100ml
            if ph_best is not None and ph_best > 0 and own_vol is not None and own_vol >= 15.0:
                return round(float(ph_best) * (own_vol / 100.0), 2), own_vol, round(float(ph_best), 2), "perfumehub"
            return None, own_vol, None, ""
        if m.perfumehub_price_per_100ml is not None and m.perfumehub_price_per_100ml > 0:
            per100 = round(float(m.perfumehub_price_per_100ml), 2)
        elif ph_vol is not None:
            per100 = round((float(ph_price) / ph_vol) * 100.0, 2)
        else:
            per100 = None
        # Przeskaluj cenę PH do podanej pojemności pełnego flakonu (spójne price_pln i per100 z tego samego źródła!)
        if not is_decant and own_vol is not None and own_vol >= 15.0 and ph_vol is not None and abs(own_vol - ph_vol) > 0.5:
            scaled_bottle = round((float(ph_price) / ph_vol) * own_vol, 2)
            scaled_per100 = round((float(ph_price) / ph_vol) * 100.0, 2)
            return scaled_bottle, own_vol, scaled_per100, "perfumehub"
        return float(ph_price), ph_vol, per100, "perfumehub"

    return None, own_vol, None, ""


def _resolve_offer_pricing(p: Perfume, *, allow_ph_fallback: bool = True) -> tuple[float | None, float | None, float | None]:
    """Zwraca spójną trójkę (price_pln, volume_ml, per_100ml) zawsze z tego samego źródła (własna oferta vs PerfumeHub)."""
    pr, vol, per100, _src = _resolve_offer_pricing_with_source(p, allow_ph_fallback=allow_ph_fallback)
    return pr, vol, per100


def build_cart_summary(
    selected: Sequence[Perfume],
    *,
    owned_perfumes: Sequence[Perfume] = (),
    all_shop_perfumes: Sequence[Perfume] = (),
    budget_pln: float | None = None,
    extra_cost_pln: float = 0.0,
    allow_ph_fallback: bool = True,
) -> CartSummary:
    """Buduje podsumowanie koszyka wraz z alertami o tańszym sklepie i duplikatach DNA w kolekcji."""
    sim_idx = CollectionSimilarityIndex(owned_perfumes) if owned_perfumes else None

    # Indeks najtańszej oferty per (znormalizowana nazwa, typ: odlewka vs flakon) w innych sklepach
    # Preferuje realne wpisane ceny ("own") zamiast fallbacku PerfumeHub
    cheapest_by_key: dict[tuple[str, bool], tuple[float, str, int | None, str]] = {}
    for sp in all_shop_perfumes:
        if not (sp.shop_name or "").strip():
            continue
        _pr, _vol, per100, src = _resolve_offer_pricing_with_source(sp)
        if per100 is None or per100 <= 0 or src != "own":
            continue
        key = (normalize_key(sp.display_title), _is_decant_item(sp))
        if not key[0]:
            continue
        prev = cheapest_by_key.get(key)
        if prev is None or per100 < prev[0]:
            cheapest_by_key[key] = (per100, sp.shop_name.strip(), sp.id, src)

    lines: list[CartLine] = []
    total_pln = 0.0
    total_ml = 0.0
    paired_pln = 0.0
    paired_ml = 0.0
    priced_count = 0
    unpriced_count = 0

    for p in selected:
        pr, vol, per100, src = _resolve_offer_pricing_with_source(p, allow_ph_fallback=allow_ph_fallback)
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
            best = cheapest_by_key.get((normalize_key(p.display_title), _is_decant_item(p)))
            if (
                best is not None
                and best[0] + 1.0 < per100
                and normalize_key(best[1]) != normalize_key(p.shop_name or "")
                and not (p.id is not None and best[2] == p.id)
            ):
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
                price_source=src,
            )
        )

    extra = max(0.0, round(float(extra_cost_pln or 0.0), 2))
    grand_total = round(total_pln + extra, 2)
    avg_per_100 = round((paired_pln / paired_ml) * 100.0, 2) if (paired_pln > 0 and paired_ml > 0) else None
    over_budget = max(0.0, round(grand_total - budget_pln, 2)) if (budget_pln is not None and budget_pln > 0) else 0.0
    return CartSummary(
        lines=lines,
        total_pln=grand_total,
        total_ml=round(total_ml, 1),
        priced_count=priced_count,
        unpriced_count=unpriced_count,
        avg_per_100ml=avg_per_100,
        budget_pln=budget_pln,
        over_budget_pln=over_budget,
        extra_cost_pln=extra,
    )


def auto_fill_cart_for_budget(
    candidates: Sequence[Perfume],
    budget_pln: float,
    *,
    priority: str = "value",  # "value" | "tier" | "rank"
    allow_ph_fallback: bool = True,
    exclude_identities: set[tuple[str, bool]] | None = None,
) -> list[Perfume]:
    """Automatycznie dobiera zestaw perfum mieszczący się w budżecie (PLN) wg wybranego priorytetu."""
    if budget_pln <= 0:
        return []
    tier_rank = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4, "": 5}
    scored: list[tuple[tuple[float, float, int], float, Perfume]] = []
    for idx, p in enumerate(candidates):
        pr, _vol, per100_opt = _resolve_offer_pricing(p, allow_ph_fallback=allow_ph_fallback)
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

    from src.collection_filter import normalize_search_text  # noqa: PLC0415

    scored.sort(key=lambda item: item[0])
    chosen: list[Perfume] = []
    seen_identities: set[tuple[str, bool]] = set(exclude_identities or ())
    spent = 0.0
    for _key, pr, p in scored:
        ident = (normalize_search_text(p.display_title), _is_decant_item(p))
        if ident in seen_identities:
            continue
        if spent + pr <= budget_pln + 1e-6:
            seen_identities.add(ident)
            chosen.append(p)
            spent += pr
    return chosen


def format_order_text(summary: CartSummary) -> str:
    """Formatuje czystą listę zamówienia gotową do wklejenia sprzedawcy."""
    if not summary.lines:
        return ""
    out: list[str] = []
    ph_est_cnt = 0
    for idx, line in enumerate(summary.lines, start=1):
        p = line.perfume
        qty = max(1, int(getattr(line, "qty", 1) or 1))
        raw_vol = (p.volume or "").strip()
        if "/" in raw_vol and "ml" in raw_vol.casefold():
            vol_txt = raw_vol
        elif line.volume_ml is not None and line.volume_ml > 0:
            vol_txt = f"{line.volume_ml:g} ml"
        else:
            vol_txt = raw_vol
        vol_part = f" ({vol_txt})" if vol_txt else ""
        is_ph = line.price_source == "perfumehub"
        if is_ph:
            ph_est_cnt += 1
        ph_tag = " (szac. PH)" if is_ph else ""
        qty_prefix = f"{qty}× " if qty > 1 else ""
        if line.price_pln is not None:
            line_tot = line.price_pln * qty
            pr_part = (
                f" — {qty}× {line.price_pln:.2f} = {line_tot:.2f} zł{ph_tag}"
                if qty > 1
                else f" — {line.price_pln:.2f} zł{ph_tag}"
            )
        else:
            pr_part = ""
        shop_part = f" [{p.shop_name}]" if p.shop_name else ""
        out.append(f"{idx}. {qty_prefix}{p.display_title}{vol_part}{pr_part}{shop_part}")
    out.append("")
    ml_txt = f" · łącznie {summary.total_ml:g} ml" if summary.total_ml > 0 else ""
    ph_footer = f" · w tym szac. PH: {ph_est_cnt} poz." if ph_est_cnt > 0 else ""
    unpriced_txt = (
        f" · bez ceny: {summary.unpriced_count} {pl_plural(summary.unpriced_count, 'pozycja', 'pozycje', 'pozycji')}"
        if summary.unpriced_count > 0
        else ""
    )
    if summary.extra_cost_pln > 0:
        out.append(f"+ Wysyłka / szkło: {summary.extra_cost_pln:.2f} zł")
    out.append(f"Razem: {summary.total_pln:.2f} zł ({len(summary.lines)} poz.{ml_txt}{ph_footer}{unpriced_txt})")
    return "\n".join(out)
