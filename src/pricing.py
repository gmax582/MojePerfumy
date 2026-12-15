"""Czysta logika cenowa: formatowanie stawek PerfumeHub, ocena okazji i porównywarka ofert sklepowych."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from src.models import Perfume, effective_perfumehub_price_per_100ml, parse_price_pln, parse_volume_ml


@dataclass(frozen=True)
class PriceSummaryView:
    """Wynik czystej kalkulacji sekcji cenowej do wyświetlenia w panelu detali."""

    main_text: str
    tone: str  # "accent" | "success" | "muted"
    variants_text: str


def build_price_summary(perfume: Perfume) -> PriceSummaryView:
    """Buduje tekst główny sekcji cen (PerfumeHub + własna oferta/okazja) oraz opis wariantów."""
    m = perfume.metrics
    ph_per100 = effective_perfumehub_price_per_100ml(m)
    ph_best = m.perfumehub_best_per_100ml

    if ph_per100 is not None and m.perfumehub_price_pln is not None and m.perfumehub_volume_ml:
        var_lbl = m.perfumehub_variant_label or f"{m.perfumehub_volume_ml:g} ml"
        offers_part = f" · {m.perfumehub_offer_count} sklepów" if m.perfumehub_offer_count > 0 else ""
        lines = [
            f"PerfumeHub ({var_lbl}): od {m.perfumehub_price_pln:.2f} zł → "
            f"{ph_per100:.2f} zł / 100 ml ({ph_per100 / 100:.2f} zł/ml){offers_part}"
        ]
        if ph_best is not None and ph_best + 0.5 < ph_per100:
            lines.append(f"Najbardziej opłacalny flakon na PerfumeHub: {ph_best:.2f} zł / 100 ml")
        main_text = "\n".join(lines)
        tone = "accent"
    elif perfume.perfumehub_url:
        main_text = "Zapisano link PerfumeHub — kliknij „🔄 Pobierz cenę”, aby przeliczyć cenę za 100 ml."
        tone = "muted"
    else:
        main_text = (
            "Wklej link z perfumehub.pl powyżej (albo kliknij „↗ Szukaj PerfumeHub”), aby przeliczyć cenę za 100 ml."
        )
        tone = "muted"

    v_parts: list[str] = []
    for v in (m.perfumehub_variants or [])[:6]:
        if not isinstance(v, dict):
            continue
        try:
            lbl = str(v.get("label") or "").strip()
            price_pln = float(v["price_pln"])
            per_100 = float(v["per_100ml"])
        except (KeyError, TypeError, ValueError):
            continue
        if lbl:
            v_parts.append(f"{lbl}: {price_pln:.2f} zł ({per_100:.0f} zł/100ml)")
    variants_text = ("Warianty PerfumeHub: " + "  ·  ".join(v_parts)) if v_parts else ""

    offer_vol = parse_volume_ml(perfume.volume)
    offer_price = parse_price_pln(perfume.price)
    if offer_vol and offer_price:
        offer_per_ml = offer_price / offer_vol
        offer_per_100 = offer_per_ml * 100.0
        deal_part = ""
        if ph_per100 is not None and ph_per100 > 0:
            diff_pct = round(((offer_per_100 - ph_per100) / ph_per100) * 100.0)
            if diff_pct <= -5:
                deal_part = f"  ·  🏷️ Okazja: {diff_pct}% taniej niż PerfumeHub!"
            elif diff_pct >= 15:
                deal_part = f"  ·  (+{diff_pct}% vs PerfumeHub)"
        offer_line = (
            f"Twoja oferta ({offer_vol:g} ml za {offer_price:.2f} zł): "
            f"{offer_per_ml:.2f} zł/ml ({offer_per_100:.0f} zł / 100 ml){deal_part}"
        )
        if main_text.startswith("PerfumeHub"):
            main_text = offer_line + "\n" + main_text
        else:
            main_text = offer_line
            tone = "success"

    return PriceSummaryView(main_text=main_text, tone=tone, variants_text=variants_text)


def format_cross_shop_offers(perfume: Perfume, matched_shop_perfumes: Sequence[Perfume]) -> str:
    """Formatuje porównywarkę 'Gdzie najtaniej w Twoich sklepach?' (zwraca pusty napis jeśli brak min. ofert)."""
    if not matched_shop_perfumes:
        return ""
    matches: list[tuple[float, str]] = []
    for sp in matched_shop_perfumes:
        shop_lbl = sp.shop_name or "Sklep"
        raw_price = sp.price.strip()
        own_price = parse_price_pln(raw_price)
        own_vol = parse_volume_ml(sp.volume)
        own_per100: float | None = None
        if own_price is not None and own_vol is not None and own_vol > 0:
            own_per100 = round((own_price / own_vol) * 100.0, 2)
        price_txt = raw_price or "brak ceny"
        vol_txt = f" ({sp.volume.strip()})" if sp.volume.strip() else ""
        rate_txt = f" · {own_per100:.0f} zł/100ml" if own_per100 is not None else ""
        matches.append((own_per100 if own_per100 is not None else 1e9, f"{shop_lbl}: {price_txt}{vol_txt}{rate_txt}"))

    min_needed = 2 if perfume.list_type == "shop" else 1
    if len(matches) < min_needed:
        return ""
    matches.sort(key=lambda pair: pair[0])
    formatted = [f"🏆 {txt}" if idx == 0 and score < 1e9 else txt for idx, (score, txt) in enumerate(matches[:5])]
    return "🏪 Gdzie najtaniej w Twoich sklepach:  " + "  |  ".join(formatted)


@dataclass(frozen=True)
class PriceHistoryPoint:
    """Pojedynczy punkt historii cen PerfumeHub."""

    price_pln: float
    volume_ml: float
    per_100ml: float
    recorded_at: str


@dataclass(frozen=True)
class PriceTrend:
    """Podsumowanie trendu cenowego (cena/100ml vs średnia, minimum i maksimum)."""

    current_per_100ml: float
    avg_per_100ml: float
    min_per_100ml: float
    max_per_100ml: float
    diff_vs_avg_pct: float
    diff_vs_prev_pct: float | None
    points_count: int


def compute_price_trend(points: Sequence[PriceHistoryPoint]) -> PriceTrend | None:
    """Wylicza trend cenowy z listy punktów uporządkowanych od najnowszego do najstarszego (DESC)."""
    valid = [pt for pt in points if pt.per_100ml > 0]
    if len(valid) < 2:
        return None
    cur = valid[0].per_100ml
    prev = valid[1].per_100ml
    vals = [pt.per_100ml for pt in valid]
    avg_val = sum(vals) / len(vals)
    min_val = min(vals)
    max_val = max(vals)
    diff_avg = ((cur - avg_val) / avg_val) * 100.0 if avg_val > 0 else 0.0
    diff_prev = ((cur - prev) / prev) * 100.0 if prev > 0 else None
    return PriceTrend(
        current_per_100ml=round(cur, 2),
        avg_per_100ml=round(avg_val, 2),
        min_per_100ml=round(min_val, 2),
        max_per_100ml=round(max_val, 2),
        diff_vs_avg_pct=round(diff_avg, 1),
        diff_vs_prev_pct=round(diff_prev, 1) if diff_prev is not None else None,
        points_count=len(valid),
    )


def format_price_trend_badge(trend: PriceTrend | None) -> str:
    """Formatuje czytelny pasek trendu cenowego dla panelu detali."""
    if trend is None:
        return ""
    if trend.diff_vs_avg_pct <= -4.0:
        arrow = f"📉 {trend.diff_vs_avg_pct:+.0f}% vs śr."
    elif trend.diff_vs_avg_pct >= 4.0:
        arrow = f"📈 {trend.diff_vs_avg_pct:+.0f}% vs śr."
    else:
        arrow = "➖ stabilna cena"
    extra = f" · min: {trend.min_per_100ml:.0f} zł · max: {trend.max_per_100ml:.0f} zł / 100 ml ({trend.points_count} odczytów)"
    if trend.current_per_100ml <= trend.min_per_100ml + 0.5 and trend.diff_vs_avg_pct <= -3.0:
        return f"🔥 Najniższa cena w historii! ({arrow}{extra})"
    return f"Trend PerfumeHub: {arrow}{extra}"
