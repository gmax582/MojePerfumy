"""Testy regresyjne drugiej fali ulepszeń (A1–A6): podobieństwo, zł/ml, Dziennik noszenia, przypomnienia, H2H."""

from __future__ import annotations

import os
from pathlib import Path

from src.database import PerfumeDatabase
from src.models import (
    Accord,
    PerformanceMetrics,
    Perfume,
    PerfumeNotes,
    effective_offer_price_per_100ml,
    effective_offer_price_per_ml,
    parse_price_pln,
    parse_volume_ml,
)
from src.ranking_engine import RankingSession, RankingSessionItem, compute_head_to_head
from src.similarity_checker import find_similar_in_collection


def test_similarity_checker_detects_accords_and_fragrantica_clone():
    """A1: Wykrywa zarówno bezpośredniego klona z similar_perfumes, jak i wysoką zgodność akordów/nut."""
    owned_1 = Perfume(
        id=1,
        name="Dior Sauvage Elixir",
        accords=[Accord("korzenny", 95.0), Accord("drzewny", 80.0), Accord("lawendowy", 70.0)],
        notes=PerfumeNotes(top=["cynamon", "gałka muszkatołowa"], base=["drzewo sandałowe", "paczula"]),
    )
    owned_2 = Perfume(
        id=2,
        name="Acqua di Gio",
        accords=[Accord("cytrusowy", 95.0), Accord("wodny", 90.0)],
        notes=PerfumeNotes(top=["limonka", "bergamotka"]),
    )
    candidate = Perfume(
        id=10,
        name="Lattafa Asad",
        list_type="wishlist",
        accords=[Accord("korzenny", 92.0), Accord("drzewny", 75.0), Accord("waniliowy", 65.0)],
        notes=PerfumeNotes(top=["czarny pieprz"], base=["drzewo sandałowe", "paczula"]),
        similar_perfumes=["Dior Sauvage Elixir"],
    )

    hits = find_similar_in_collection(candidate, [owned_1, owned_2], min_score_pct=58, top_k=3)
    assert len(hits) == 1
    assert hits[0].owned_perfume.id == 1
    assert hits[0].is_fragrantica_similar is True
    assert hits[0].score_pct >= 82


def test_offer_price_per_ml_calculator():
    """A2: Parsuje pojemność i cenę oferty oraz wylicza zł/ml i zł/100ml z fallbackiem do PerfumeHub."""
    assert parse_volume_ml("100ml") == 100.0
    assert parse_volume_ml("2,5 ml") == 2.5
    assert parse_price_pln("95 zł") == 95.0
    assert parse_price_pln("1 250,50 PLN") == 1250.5

    p_offer = Perfume(name="PDM Layton", volume="10ml", price="95 zł", list_type="shop")
    assert effective_offer_price_per_100ml(p_offer) == 950.0
    assert effective_offer_price_per_ml(p_offer) == 9.5

    p_ph = Perfume(name="Sauvage", metrics=PerformanceMetrics(perfumehub_price_per_100ml=480.0))
    assert effective_offer_price_per_100ml(p_ph) == 480.0
    assert effective_offer_price_per_ml(p_ph) == 4.8


def test_compute_head_to_head_records():
    """A5: Poprawnie agreguje wygrane, porażki, remisy i bilans netto ze wszystkich zakończonych sesji."""
    s1 = RankingSession(
        id=1,
        status="completed",
        items=[
            RankingSessionItem(perfume_id=1, rank_place=1),
            RankingSessionItem(perfume_id=2, rank_place=2),
            RankingSessionItem(perfume_id=3, rank_place=3),
        ],
    )
    s2 = RankingSession(
        id=2,
        status="completed",
        items=[
            RankingSessionItem(perfume_id=2, rank_place=1),
            RankingSessionItem(perfume_id=1, rank_place=1),  # remis!
            RankingSessionItem(perfume_id=3, rank_place=3),
        ],
    )
    recs = compute_head_to_head(1, [s1, s2])
    by_opp = {r.opponent_id: r for r in recs}
    assert by_opp[2].wins == 1 and by_opp[2].ties == 1 and by_opp[2].losses == 0 and by_opp[2].net == 1
    assert by_opp[3].wins == 2 and by_opp[3].losses == 0 and by_opp[3].net == 2


def test_gui_v2_overlap_wear_log_reminders_and_h2h(tmp_path: Path):
    """Test GUI dla A1–A6: pasek podobieństwa, Dziennik noszenia w Statystykach, przypomnienia i H2H."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "v2_gui.db")
    p_own = db.add_perfume(
        Perfume(
            name="Dior Sauvage Elixir",
            list_type="owned",
            accords=[Accord("korzenny", 95.0), Accord("drzewny", 85.0)],
        )
    )
    p_wish = db.add_perfume(
        Perfume(
            name="Lattafa Asad",
            list_type="wishlist",
            volume="100ml",
            price="85 zł",
            accords=[Accord("korzenny", 90.0), Accord("drzewny", 80.0)],
            metrics=PerformanceMetrics(perfumehub_price_per_100ml=120.0, perfumehub_price_pln=120.0, perfumehub_volume_ml=100.0),
        )
    )
    assert p_own.id is not None and p_wish.id is not None
    db.add_perfume_note(p_own.id, "Aplikacja testowa", entry_type="start")

    win = MainWindow(db=db)
    try:
        # 1. A1 + A2: Panel Życzeń wykrywa podobieństwo do Kolekcji i okazję cenową vs PerfumeHub
        wl_panel = win._wishlist_tab.wishlist_detail
        wl_panel.set_perfume(p_wish)
        app.processEvents()
        assert not wl_panel._overlap_card.isHidden()
        assert "Okazja:" in wl_panel._price_main_lbl.text()

        # 2. A3: Globalny Dziennik noszenia w Statystykach pokazuje wpis
        win._switch_page(4)
        app.processEvents()
        assert win._stats_tab.wear_log_tab.table.rowCount() == 1

        # 3. A4: Przypomnienie czasowe startuje i daje się anulować
        win._schedule_reminder(30, "Sprawdź test!")
        assert win._reminder_timer is not None and win._reminder_timer.isActive()
        win._schedule_reminder(0, "")
        assert not win._reminder_timer.isActive()
    finally:
        win.close()
        app.processEvents()
