"""Testy regresyjne nowych funkcji z planu rozwoju (P1–P4): pełny backup, SOTD, porównywarka, statystyki, Ctrl+K."""

from __future__ import annotations

import os
import random
from datetime import datetime
from pathlib import Path

from src.database import PerfumeDatabase
from src.exporter import export_json, import_from_json_full
from src.models import Accord, PerformanceMetrics, Perfume
from src.ranking_engine import PerfumeRatingStats, RankingSession, RankingSessionItem
from src.sotd_recommender import detect_current_season, recommend_sotd


def test_full_backup_json_and_db_roundtrip(tmp_path: Path):
    """Pełny eksport JSON obejmuje sesje Areny i wpisy Dziennika, a backup_database tworzy spójny plik .db."""
    db = PerfumeDatabase(tmp_path / "src.db")
    p1 = db.add_perfume(Perfume(name="PDM Layton", list_type="owned", price="950 zł"))
    p2 = db.add_perfume(Perfume(name="Dior Sauvage", list_type="owned", price="420 zł"))
    assert p1.id is not None and p2.id is not None

    db.create_ranking_session(
        RankingSession(
            status="completed",
            group_size=2,
            items=[
                RankingSessionItem(perfume_id=p1.id, slot_index=0, rank_place=1),
                RankingSessionItem(perfume_id=p2.id, slot_index=1, rank_place=2),
            ],
        )
    )
    db.add_perfume_note(p1.id, "Start aplikacji", entry_type="start", created_at="2026-12-13T10:00:00")
    db.add_perfume_note(p1.id, "Mocna projekcja", entry_type="projection", created_at="2026-12-13T12:30:00")

    json_str = export_json(
        db.list_perfumes(),
        profile_name="Tester",
        ranking_sessions=db.list_ranking_sessions(),
        perfume_notes=db.list_all_perfume_notes(),
    )
    perfumes, prof_name, raw_sessions, raw_notes = import_from_json_full(json_str)
    assert prof_name == "Tester"
    assert len(perfumes) == 2
    assert len(raw_sessions) == 1
    assert len(raw_notes) == 2
    assert raw_notes[0]["perfume_name"] == "PDM Layton"

    # Atomowa kopia pliku .db
    backup_path = db.backup_database(tmp_path / "copied.db")
    assert backup_path.exists()
    db_copy = PerfumeDatabase(backup_path)
    try:
        assert len(db_copy.list_perfumes()) == 2
        assert len(db_copy.list_ranking_sessions()) == 1
        assert len(db_copy.list_all_perfume_notes()) == 2
    finally:
        db_copy.close()
        db.close()


def test_sotd_recommender_season_recency_and_arena():
    """Doradca SOTD uwzględnia porę roku, pomija ostatnio noszone i premiuje liderów Areny."""
    assert detect_current_season(1) == "winter"
    assert detect_current_season(7) == "summer"

    p_winter = Perfume(
        id=1,
        name="Winter King",
        metrics=PerformanceMetrics(seasons={"winter": 92.0}, time_of_day={"night": 85.0}),
        user_tags=["Wieczór"],
    )
    p_recent = Perfume(
        id=2,
        name="Recently Worn",
        metrics=PerformanceMetrics(seasons={"winter": 95.0}, time_of_day={"night": 90.0}),
    )
    p_summer = Perfume(
        id=3,
        name="Summer Citrus",
        metrics=PerformanceMetrics(seasons={"summer": 95.0, "winter": 10.0}, time_of_day={"day": 90.0}),
    )

    recs = recommend_sotd(
        [p_winter, p_recent, p_summer],
        season="winter",
        time_of_day="night",
        skip_recent_days=5,
        last_worn_at={2: "2026-12-12T10:00:00", 1: "2026-11-20T10:00:00"},
        arena_stats_by_id={1: PerfumeRatingStats(perfume_id=1, display_score=1650, sessions_count=5, rank_index=1)},
        top_k=3,
        now_dt=datetime.fromisoformat("2026-12-13T12:00:00"),
        rng=random.Random(1),
    )
    assert recs[0].perfume.id == 1
    assert recs[-1].perfume.id == 2  # noszony wczoraj -> zepchnięty na koniec


def test_wear_analytics_summary_longevity_and_counts(tmp_path: Path):
    """Analityka Dziennika poprawnie liczy liczbę aplikacji i średnią zmierzoną trwałość w godzinach."""
    db = PerfumeDatabase(tmp_path / "wear.db")
    p1 = db.add_perfume(Perfume(name="Xerjoff Naxos", list_type="owned"))
    assert p1.id is not None

    # Dzień 1: 6.0 h
    db.add_perfume_note(p1.id, "Start 1", entry_type="start", created_at="2026-12-10T08:00:00")
    db.add_perfume_note(p1.id, "Koniec 1", entry_type="fade", created_at="2026-12-10T14:00:00")
    # Dzień 2: 8.0 h
    db.add_perfume_note(p1.id, "Start 2", entry_type="start", created_at="2026-12-12T09:00:00")
    db.add_perfume_note(p1.id, "Koniec 2", entry_type="fade", created_at="2026-12-12T17:00:00")

    summary = db.get_wear_analytics()
    assert summary.wear_counts[p1.id] == 2
    assert summary.avg_longevity_hours[p1.id] == 7.0
    assert summary.total_notes == 4
    db.close()


def test_gui_compare_sotd_stats_quick_jump_and_arena_timer(tmp_path: Path):
    """Test GUI nowych dialogów i integracji: Porównywarka, SOTD, Statystyki, Ctrl+K i timer Areny."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415
    from src.ui.main_window import MainWindow  # noqa: PLC0415
    from src.ui.quick_jump_dialog import QuickJumpDialog  # noqa: PLC0415
    from src.ui.sotd_dialog import SotdDialog  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "roadmap_gui.db")
    p1 = db.add_perfume(
        Perfume(
            name="PDM Layton",
            list_type="owned",
            price="950 zł",
            accords=[Accord(name="waniliowy", percentage=90.0), Accord(name="korzenny", percentage=75.0)],
        )
    )
    p2 = db.add_perfume(
        Perfume(
            name="Xerjoff Naxos",
            list_type="owned",
            price="880 zł",
            accords=[Accord(name="waniliowy", percentage=85.0), Accord(name="miodowy", percentage=80.0)],
        )
    )
    db.add_perfume(Perfume(name="Dior Sauvage", list_type="owned", price="420 zł"))
    db.add_perfume(Perfume(name="YSL Tuxedo", list_type="owned", price="1100 zł"))
    assert p1.id is not None and p2.id is not None

    win = MainWindow(db=db)
    try:
        # 1. Porównywarka 2 zapachów obok siebie
        cmp_dlg = ComparePerfumesDialog([p1, p2], palette=win._palette, parent=win)
        cmp_dlg.close()

        # 2. Doradca SOTD (zapis aplikacji)
        sotd_dlg = SotdDialog(db, [p1, p2], palette=win._palette, parent=win)
        sotd_dlg._on_wear_today(p1.id)
        assert sotd_dlg.selected_worn_id == p1.id
        assert len(db.list_perfume_notes(p1.id)) == 1

        # 3. QuickJumpDialog (Ctrl+K) filtruje komendy i perfumy
        qj = QuickJumpDialog([p1, p2], parent=win)
        qj.search_edit.setText("Naxos")
        app.processEvents()
        assert qj.list_widget.count() == 1
        qj.close()

        # 4. Statystyki z nowymi kartami (noszenie, Arena, budżet)
        win._switch_page(4)
        app.processEvents()
        assert win._stats_tab._wear_box.count() >= 1
        assert win._stats_tab._budget_box.count() >= 1

        # 5. Arena: wysłanie perfuma z menu kontekstowego + zegar aktywnej sesji
        win._on_send_perfume_to_arena(p1)
        app.processEvents()
        assert win._ranking_tab._current_items[0].perfume_id == p1.id
        win._ranking_tab._save_as_active_session()
        app.processEvents()
        assert "trwa " in win._ranking_tab._active_sessions_combo.itemText(0)
    finally:
        win.close()
        app.processEvents()
