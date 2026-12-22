"""Testy pigułki punktów Areny BT na kafelkach kolekcji (Opcja A)."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QStyle

from src.database import PerfumeDatabase
from src.models import Perfume
from src.ranking_engine import PerfumeRatingStats, RankingSession, RankingSessionItem
from src.ui.main_window import MainWindow
from src.ui.theme import DARK_PALETTE, LIGHT_PALETTE
from src.ui.widgets.perfume_list import DraggablePerfumeList


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.mark.usefixtures("qapp")
def test_card_badge_and_tooltip_only_for_tested_perfumes() -> None:
    lst = DraggablePerfumeList(palette=DARK_PALETTE)
    lst.resize(520, 320)
    tested = Perfume(id=1, name="Guerlain Tobacco Honey", brand="Guerlain", tier="S", volume="100ml", rank_position=0)
    untested = Perfume(id=2, name="Dior Homme Intense", brand="Dior", tier="A", volume="100ml", rank_position=1)
    zero_tests = Perfume(id=3, name="Xerjoff Naxos", brand="Xerjoff", tier="A", volume="100ml", rank_position=2)
    lst.load_perfumes([tested, untested, zero_tests])

    lst.set_arena_stats(
        {
            1: PerfumeRatingStats(
                perfume_id=1,
                display_score=1869,
                confidence_pct=57,
                sessions_count=4,
                winrate_pct=92.0,
                rank_index=1,
                inconsistency_flag=True,
            ),
            3: PerfumeRatingStats(perfume_id=3, display_score=1500, sessions_count=0, rank_index=2),
        }
    )

    assert 1 in lst._arena_stats_by_id
    assert 2 not in lst._arena_stats_by_id
    assert 3 not in lst._arena_stats_by_id

    tip_tested = lst.item(0).toolTip()
    tip_untested = lst.item(1).toolTip()
    tip_zero = lst.item(2).toolTip()
    assert "Arena BT: #1 · 1869 pkt · pewność 57% · winrate 92% · 4 test. · ⚠ niespójność" in tip_tested
    assert "Arena BT" not in tip_untested
    assert "Arena BT" not in tip_zero

    # Render bez wyjątków w obu motywach (w tym długi tytuł + pigułka)
    for pal in (DARK_PALETTE, LIGHT_PALETTE):
        lst.set_palette_theme(pal)
        img = QImage(560, 120, QImage.Format.Format_ARGB32)
        p = QPainter(img)
        lst._delegate.paint_card(p, img.rect(), tested, 1, QStyle.StateFlag.State_Selected)
        lst._delegate.paint_card(p, img.rect(), untested, 2, QStyle.StateFlag.State_None)
        p.end()

    # update_perfume_item zachowuje tooltip Areny
    updated = Perfume(id=1, name="Guerlain Tobacco Honey", brand="Guerlain", tier="S", volume="50ml", rank_position=0)
    lst.update_perfume_item(updated)
    assert "50ml" in lst.item(0).toolTip()
    assert "1869 pkt" in lst.item(0).toolTip()


@pytest.mark.usefixtures("qapp")
def test_main_window_wires_arena_stats_and_updates_on_rankings_changed(tmp_path) -> None:
    db = PerfumeDatabase(tmp_path / "test.db")
    try:
        p1 = db.add_perfume(Perfume(name="Perfum Alfa", brand="Brand A", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Perfum Beta", brand="Brand B", list_type="owned"))
        p3 = db.add_perfume(Perfume(name="Perfum Gamma", brand="Brand C", list_type="owned"))

        win = MainWindow(db=db)
        try:
            assert win._collection_list._arena_stats_by_id == {}

            db.create_ranking_session(
                RankingSession(
                    status="completed",
                    group_size=2,
                    mode="manual",
                    completed_at="2026-12-22T18:00:00",
                    items=[
                        RankingSessionItem(perfume_id=int(p1.id), slot_index=0, rank_place=1),
                        RankingSessionItem(perfume_id=int(p2.id), slot_index=1, rank_place=2),
                    ],
                )
            )
            win._ranking_tab.rankingsChanged.emit()
            stats = win._collection_list._arena_stats_by_id
            assert int(p1.id) in stats
            assert int(p2.id) in stats
            assert int(p3.id) not in stats
            assert stats[int(p1.id)].display_score > stats[int(p2.id)].display_score

            # Przeładowanie listy po edycji zachowuje statystyki
            win._reload_list("owned")
            assert int(p1.id) in win._collection_list._arena_stats_by_id
            assert int(p3.id) not in win._collection_list._arena_stats_by_id
        finally:
            win._skip_save_state_on_close = True
            win.close()
    finally:
        db.close()
