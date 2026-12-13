"""Testy funkcjonalne i GUI dla 7 nowych funkcji v3 (Koszyk, Layering, Historia cen, Declutter, Kalendarz, Smart Chips, Karta PNG)."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from src.collection_filter import filter_perfumes
from src.database import PerfumeDatabase
from src.declutter_analyzer import analyze_collection_declutter
from src.layering_recommender import recommend_layering_partners
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.pricing import PriceHistoryPoint, compute_price_trend, format_price_trend_badge
from src.ranking_engine import PerfumeRatingStats
from src.shopping_cart import auto_fill_cart_for_budget, build_cart_summary, format_order_text


def test_price_history_db_and_trend(tmp_path: Path):
    """#3: Zapis historii cen PerfumeHub, deduplikacja w 24h, trend i wykrywanie spadków."""
    db = PerfumeDatabase(tmp_path / "ph_hist.db")
    try:
        p = db.add_perfume(Perfume(name="Dior Sauvage", list_type="wishlist"))
        assert p.id is not None
        assert db.record_price_snapshot(p.id, 400.0, 100.0, 400.0, recorded_at="2026-11-01T10:00:00+00:00") is True
        # Ta sama cena w ciągu <24h -> pominięta
        assert db.record_price_snapshot(p.id, 400.0, 100.0, 400.0, recorded_at="2026-11-01T18:00:00+00:00") is False
        # Spadek ceny
        assert db.record_price_snapshot(p.id, 320.0, 100.0, 320.0, recorded_at="2026-11-10T10:00:00+00:00") is True

        hist = db.list_price_history(p.id)
        assert len(hist) == 2
        pts = [
            PriceHistoryPoint(
                price_pln=float(h["price_pln"]),
                volume_ml=float(h["volume_ml"]),
                per_100ml=float(h["per_100ml"]),
                recorded_at=str(h["recorded_at"]),
            )
            for h in hist
        ]
        trend = compute_price_trend(pts)
        assert trend is not None
        assert trend.diff_vs_avg_pct < -10.0
        assert "Najniższa cena" in format_price_trend_badge(trend)

        drops = db.list_price_drops(min_drop_pct=5.0)
        assert p.id in drops
    finally:
        db.close()


def test_smart_collection_filters():
    """#6: Nowe filtry unrated, samples_decants, not_in_arena, unworn_30d."""
    p1 = Perfume(id=1, name="Flakon S", item_kind="Flakon", user_rating=9.0, remaining_pct=80)
    p2 = Perfume(id=2, name="Odlewka A", item_kind="Odlewka", user_rating=0.0, remaining_pct=15)
    p3 = Perfume(id=3, name="Próbka B", item_kind="Próbka", user_rating=7.0, remaining_pct=100)

    assert [p.id for p in filter_perfumes([p1, p2, p3], status_f="unrated")] == [2]
    assert [p.id for p in filter_perfumes([p1, p2, p3], status_f="samples_decants")] == [2, 3]
    assert [p.id for p in filter_perfumes([p1, p2, p3], status_f="not_in_arena", arena_tested_ids={1, 3})] == [2]
    assert [p.id for p in filter_perfumes([p1, p2, p3], status_f="unworn_30d", recent_worn_ids={1})] == [2, 3]


def test_shopping_cart_summary_autofill_and_order_text():
    """#1: Koszyk budżetowy, alerty tańszego sklepu i podobieństwa oraz auto-dobór."""
    owned = [
        Perfume(id=1, name="Dior Sauvage Elixir", accords=[Accord("korzenny", 95.0), Accord("drzewny", 85.0)]),
    ]
    shop_a = Perfume(
        id=10,
        name="Lattafa Asad",
        list_type="shop",
        shop_name="Sklep A",
        price="100 zł",
        volume="100ml",
        tier="A",
        accords=[Accord("korzenny", 92.0), Accord("drzewny", 80.0)],
        similar_perfumes=["Dior Sauvage Elixir"],
    )
    shop_b_cheaper = Perfume(
        id=11,
        name="Lattafa Asad",
        list_type="shop",
        shop_name="Sklep B",
        price="80 zł",
        volume="100ml",
    )
    shop_c = Perfume(id=12, name="PDM Layton", list_type="shop", shop_name="Sklep A", price="180 zł", volume="10ml", tier="S")

    summary = build_cart_summary(
        [shop_a, shop_c],
        owned_perfumes=owned,
        all_shop_perfumes=[shop_a, shop_b_cheaper, shop_c],
        budget_pln=250.0,
    )
    assert summary.total_pln == 280.0
    assert summary.over_budget_pln == 30.0
    assert "Sklep B" in summary.lines[0].cheaper_shop_hint
    assert "Dior Sauvage Elixir" in summary.lines[0].similar_owned_hint
    assert "Razem: 280.00 zł" in format_order_text(summary)

    chosen = auto_fill_cart_for_budget([shop_a, shop_c], budget_pln=150.0, priority="value")
    assert [p.id for p in chosen] == [10]


def test_layering_recommender_modes():
    """#2: Konstruktor Layeringu zwraca partnerów w trybach harmony, contrast i longevity."""
    base = Perfume(
        id=1,
        name="Bergamot Fresh",
        accords=[Accord("cytrusowy", 95.0), Accord("świeży", 85.0)],
        notes=PerfumeNotes(top=["bergamotka"], base=["cedr"]),
        metrics=PerformanceMetrics(parfumo_longevity=4.5),
    )
    warm_long = Perfume(
        id=2,
        name="Amber Vanilla Beast",
        accords=[Accord("ambrowy", 95.0), Accord("waniliowy", 90.0)],
        notes=PerfumeNotes(base=["cedr", "wanilia"]),
        metrics=PerformanceMetrics(parfumo_longevity=9.2),
    )
    fresh_twin = Perfume(
        id=3,
        name="Citrus Mist",
        accords=[Accord("cytrusowy", 85.0), Accord("drzewny", 70.0)],
        notes=PerfumeNotes(base=["cedr", "piżmo"]),
        metrics=PerformanceMetrics(parfumo_longevity=5.5),
    )

    lon_recs = recommend_layering_partners(base, [base, warm_long, fresh_twin], mode="longevity")
    assert lon_recs[0].partner.id == 2
    assert "Baza: Amber Vanilla Beast" in lon_recs[0].application_order

    con_recs = recommend_layering_partners(base, [base, warm_long, fresh_twin], mode="contrast")
    assert con_recs[0].partner.id == 2

    harm_recs = recommend_layering_partners(base, [base, warm_long, fresh_twin], mode="harmony")
    assert harm_recs[0].partner.id == 3


def test_declutter_analyzer_categories():
    """#4: Asystent Declutter wyłapuje zdublowane DNA, zapomniane flakony i niskie wyniki Areny."""
    p_best = Perfume(
        id=1,
        name="Sauvage Elixir",
        tier="S",
        user_rating=9.5,
        accords=[Accord("korzenny", 95.0), Accord("drzewny", 85.0)],
    )
    p_clone = Perfume(
        id=2,
        name="Lattafa Asad",
        tier="C",
        user_rating=6.0,
        price="100 zł",
        remaining_pct=50,
        accords=[Accord("korzenny", 95.0), Accord("drzewny", 85.0)],
        similar_perfumes=["Sauvage Elixir"],
    )
    p_weak = Perfume(id=3, name="Weak Scent", tier="D", user_rating=4.0, price="200 zł")

    arena = {
        1: PerfumeRatingStats(perfume_id=1, display_score=1700, sessions_count=4),
        3: PerfumeRatingStats(perfume_id=3, display_score=1320, sessions_count=3, winrate_pct=15.0),
    }
    report = analyze_collection_declutter(
        [p_best, p_clone, p_weak],
        last_worn_at={1: "2026-12-10T10:00:00", 2: "2026-01-01T10:00:00"},
        arena_stats_by_id=arena,
        forgotten_days=60,
        now_dt=datetime(2026, 12, 13, 12, 0),  # noqa: DTZ001
    )
    assert any(c.perfume.id == 2 for c in report.redundant)
    assert any(c.perfume.id == 2 for c in report.forgotten)
    assert any(c.perfume.id == 3 for c in report.low_arena)
    assert report.total_estimated_recovery_pln > 0


def test_gui_v3_share_card_calendar_and_dialogs(tmp_path: Path):
    """#5 & #7 + smoke test GUI dla karty PNG, heatmapy kalendarza i dialogów v3."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.declutter_dialog import DeclutterDialog  # noqa: PLC0415
    from src.ui.layering_dialog import LayeringDialog  # noqa: PLC0415
    from src.ui.share_card_renderer import render_collection_share_card  # noqa: PLC0415
    from src.ui.shopping_cart_dialog import ShoppingCartDialog  # noqa: PLC0415
    from src.ui.widgets import WearCalendarHeatmap  # noqa: PLC0415

    _app = QApplication.instance() or QApplication([])
    p1 = Perfume(id=1, name="Dior Homme Intense", tier="S", user_rating=9.5, accords=[Accord("irysowy", 95.0)])
    p2 = Perfume(id=2, name="YSL La Nuit", tier="A", user_rating=8.5, price="300 zł", volume="100ml")

    # PNG Share Card
    img = render_collection_share_card([p1, p2], title="Moje Top 2", max_items=5)
    assert not img.isNull()
    assert img.width() == 920
    out_png = tmp_path / "card.png"
    assert img.save(str(out_png), "PNG") is True
    assert out_png.stat().st_size > 1000

    # WearCalendarHeatmap
    cal = WearCalendarHeatmap()
    cal.set_activity({"2026-12-13": 2, "2026-12-12": 1})
    assert cal.sizeHint().width() > 200

    # Smoke tests of dialogs
    cart_dlg = ShoppingCartDialog([p2], owned_perfumes=[p1])
    assert cart_dlg._table.rowCount() == 1
    layer_dlg = LayeringDialog(p1, [p1, p2])
    assert layer_dlg is not None
    dec_dlg = DeclutterDialog([p1, p2])
    assert dec_dlg is not None
