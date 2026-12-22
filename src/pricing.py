"""Czysta logika cenowa: formatowanie stawek PerfumeHub, ocena okazji i porównywarka ofert sklepowych."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from src.models import Perfume, effective_perfumehub_price_per_100ml, parse_price_pln, parse_volume_ml
from src.text_utils import pl_plural


@dataclass(frozen=True)
class PriceSummaryView:
    """Wynik czystej kalkulacji sekcji cenowej do wyświetlenia w panelu detali."""

    main_text: str
    tone: str  # "accent" | "success" | "muted"
    variants_text: str
    variants: tuple[dict[str, object], ...] = ()


def perfumehub_deal_diff_pct(perfume: Perfume) -> int | None:
    """Zwraca zaokrągloną różnicę % własnej oferty względem referencji PerfumeHub (ujemna = taniej)."""
    offer_vol = parse_volume_ml(perfume.volume)
    offer_price = parse_price_pln(perfume.price)
    if not offer_vol or not offer_price or offer_vol <= 0 or offer_price <= 0:
        return None
    m = perfume.metrics
    ph_per100 = effective_perfumehub_price_per_100ml(m)
    ph_best = m.perfumehub_best_per_100ml
    ref_per_100 = ph_best if (offer_vol >= 15.0 and ph_best is not None and ph_best > 0) else ph_per100
    if ref_per_100 is None or ref_per_100 <= 0:
        return None
    offer_per_100 = (offer_price / offer_vol) * 100.0
    return round(((offer_per_100 - ref_per_100) / ref_per_100) * 100.0)


def is_perfumehub_deal(perfume: Perfume, *, min_discount_pct: int = 5) -> bool:
    """Sprawdza, czy własna oferta jest co najmniej o min_discount_pct% tańsza od PerfumeHub."""
    diff_pct = perfumehub_deal_diff_pct(perfume)
    return diff_pct is not None and diff_pct <= -abs(int(min_discount_pct))


def build_price_summary(perfume: Perfume) -> PriceSummaryView:
    """Buduje tekst główny sekcji cen (PerfumeHub + własna oferta/okazja) oraz opis wariantów."""
    m = perfume.metrics
    ph_per100 = effective_perfumehub_price_per_100ml(m)
    ph_best = m.perfumehub_best_per_100ml

    if ph_per100 is not None and m.perfumehub_price_pln is not None and m.perfumehub_volume_ml:
        var_lbl = m.perfumehub_variant_label or f"{m.perfumehub_volume_ml:g} ml"
        offers_part = (
            f" · {m.perfumehub_offer_count} {pl_plural(m.perfumehub_offer_count, 'sklep', 'sklepy', 'sklepów')}"
            if m.perfumehub_offer_count > 0
            else ""
        )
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
    v_items: list[dict[str, object]] = []
    for v in (m.perfumehub_variants or [])[:6]:
        if not isinstance(v, dict):
            continue
        try:
            lbl = str(v.get("label") or "").strip()
            price_pln = float(v["price_pln"])
            per_100 = float(v["per_100ml"])
        except (KeyError, TypeError, ValueError):
            continue
        if lbl and math.isfinite(price_pln) and math.isfinite(per_100):
            v_parts.append(f"{lbl}: {price_pln:.2f} zł ({per_100:.0f} zł/100ml)")
            v_items.append(
                {
                    "label": lbl,
                    "price_pln": price_pln,
                    "per_100ml": per_100,
                    "url": str(v.get("url") or "").strip(),
                }
            )
    variants_text = ("Warianty PerfumeHub: " + "  ·  ".join(v_parts)) if v_parts else ""

    offer_vol = parse_volume_ml(perfume.volume)
    offer_price = parse_price_pln(perfume.price)
    if offer_vol and offer_price:
        offer_per_ml = offer_price / offer_vol
        offer_per_100 = offer_per_ml * 100.0
        deal_part = ""
        diff_pct = perfumehub_deal_diff_pct(perfume)
        if diff_pct is not None:
            if diff_pct <= -5:
                deal_part = f"  ·  🏷️ Okazja: {abs(diff_pct)}% taniej niż PerfumeHub!"
            elif diff_pct >= 15:
                deal_part = f"  ·  (+{diff_pct}% vs PerfumeHub)"
        offer_line = (
            f"Twoja oferta ({offer_vol:g} ml za {offer_price:.2f} zł): "
            f"{offer_per_ml:.2f} zł/ml ({offer_per_100:.0f} zł / 100 ml){deal_part}"
        )
        if main_text.startswith("PerfumeHub") or perfume.perfumehub_url:
            main_text = offer_line + "\n" + main_text
            if tone != "accent":
                tone = "success"
        else:
            main_text = offer_line
            tone = "success"

    return PriceSummaryView(main_text=main_text, tone=tone, variants_text=variants_text, variants=tuple(v_items))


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


def compute_price_trend(
    points: Sequence[PriceHistoryPoint],
    *,
    match_latest_volume: bool = True,
) -> PriceTrend | None:
    """Wylicza trend cenowy z listy punktów DESC (domyślnie dla spójnego typu pojemności jak najnowszy odczyt)."""
    valid = [pt for pt in points if math.isfinite(pt.per_100ml) and pt.per_100ml > 0]
    if len(valid) < 2:
        return None
    if match_latest_volume and valid[0].volume_ml > 0:
        cur_vol = valid[0].volume_ml
        same_vol = [pt for pt in valid if pt.volume_ml > 0 and abs(pt.volume_ml - cur_vol) <= 0.5]
        if len(same_vol) >= 2:
            valid = same_vol
        elif cur_vol >= 15.0:
            bottles = [pt for pt in valid if pt.volume_ml >= 15.0]
            if len(bottles) >= 2:
                valid = bottles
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
    if trend.diff_vs_avg_pct <= -3.0:
        arrow = f"📉 {trend.diff_vs_avg_pct:+.0f}% vs śr."
    elif trend.diff_vs_avg_pct >= 3.0:
        arrow = f"📈 {trend.diff_vs_avg_pct:+.0f}% vs śr."
    else:
        arrow = "➖ stabilna cena"
    reads_word = pl_plural(trend.points_count, "odczyt", "odczyty", "odczytów")
    extra = f" · min: {trend.min_per_100ml:.0f} zł · max: {trend.max_per_100ml:.0f} zł / 100 ml ({trend.points_count} {reads_word})"
    if trend.current_per_100ml <= trend.min_per_100ml + 0.5 and trend.diff_vs_avg_pct <= -3.0:
        return f"🔥 Najniższa cena w historii! ({arrow}{extra})"
    return f"Trend PerfumeHub: {arrow}{extra}"
