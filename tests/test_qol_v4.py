"""Testy regresyjne i GUI dla 7 usprawnień QoL v4 (Arena, BatchActionBar, Ctrl+K, SOTD, Porównywarka, Koszyk, Dziennik)."""

from __future__ import annotations

import os
import random
from pathlib import Path

from src.database import PerfumeDatabase
from src.models import Accord, PerformanceMetrics, Perfume
from src.ranking_engine import RankingSession, RankingSessionItem, compute_rankings, suggest_test_group
from src.sotd_recommender import recommend_sotd


def test_arena_small_pool_limits_overlap_with_previous_session():
    """#1: W małej puli (8 perfum -> eff_cooldown=0) kolejna czwórka może mieć max 1 zapach z poprzedniej sesji."""
    perfumes = [Perfume(id=i, name=f"Perfum {i}") for i in range(1, 9)]
    # Wszyscy mają już po 1 walce (dwie sesje: 1-4 oraz 5-8)
    s1 = RankingSession(
        id=1,
        status="completed",
        created_at="2026-12-01T10:00:00",
        completed_at="2026-12-01T12:00:00",
        items=[RankingSessionItem(perfume_id=i, slot_index=i - 1, rank_place=i) for i in range(1, 5)],
    )
    s2 = RankingSession(
        id=2,
        status="completed",
        created_at="2026-12-02T10:00:00",
        completed_at="2026-12-02T12:00:00",
        items=[RankingSessionItem(perfume_id=i, slot_index=i - 5, rank_place=i - 4) for i in range(5, 9)],
    )
    stats, _ = compute_rankings(perfumes, [s1, s2], compute_last_delta=False)
    stats_by_id = {st.perfume_id: st for st in stats}

    last_pids = {5, 6, 7, 8}
    for seed in range(10):
        group = suggest_test_group(
            perfumes,
            stats_by_id,
            [s1, s2],
            group_size=4,
            strategy="optimal",
            rng=random.Random(seed),
        )
        chosen_ids = {it.perfume_id for it in group}
        assert len(chosen_ids) == 4
        assert len(chosen_ids & last_pids) <= 1


def test_sotd_excluded_ids_dismiss():
    """#4: Odrzucenie zapachu ('Nie dziś') usuwa go z wyników SOTD i podsuwa kolejny."""
    perfumes = [
        Perfume(id=1, name="Top 1", tier="S", user_rating=10.0),
        Perfume(id=2, name="Top 2", tier="A", user_rating=8.0),
        Perfume(id=3, name="Top 3", tier="B", user_rating=7.0),
    ]
    recs = recommend_sotd(perfumes, top_k=3, excluded_ids={1}, rng=random.Random(1))
    assert [r.perfume.id for r in recs] == [2, 3]


def test_gui_qol_v4_widgets_and_flows(tmp_path: Path):
    """#1-#7: Smoke test GUI dla nowych kontrolek QoL w BatchActionBar, Ctrl+K, SOTD, Compare, Cart i WearLog."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.batch_action_bar import BatchActionBar  # noqa: PLC0415
    from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415
    from src.ui.quick_jump_dialog import QuickJumpDialog  # noqa: PLC0415
    from src.ui.shopping_cart_dialog import ShoppingCartDialog  # noqa: PLC0415
    from src.ui.sotd_dialog import SotdDialog  # noqa: PLC0415
    from src.ui.wear_log_tab import WearLogTab  # noqa: PLC0415

    _app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "qol_v4.db")
    try:
        p1 = db.add_perfume(
            Perfume(
                name="Dior Homme Intense",
                list_type="owned",
                user_tags=["Biuro", "Wieczór"],
                price="400 zł",
                volume="100ml",
                metrics=PerformanceMetrics(parfumo_longevity=8.8),
                accords=[Accord("irysowy", 95.0)],
            )
        )
        p2 = db.add_perfume(
            Perfume(
                name="YSL La Nuit",
                list_type="wishlist",
                price="250 zł",
                volume="100ml",
                metrics=PerformanceMetrics(parfumo_longevity=6.2),
            )
        )
        p3 = db.add_perfume(
            Perfume(name="Lattafa Asad", list_type="shop", shop_name="Sklep X", price="90 zł", volume="100ml")
        )
        assert p1.id is not None and p2.id is not None and p3.id is not None

        # BatchActionBar: Na Arenę i Do Koszyka
        bar_owned = BatchActionBar(list_type="owned")
        bar_owned.set_selection_count(3)
        assert bar_owned._btn_arena is not None and not bar_owned._btn_arena.isHidden()
        bar_shop = BatchActionBar(list_type="shop")
        bar_shop.set_selection_count(2)
        assert bar_shop._btn_cart is not None

        # QuickJump Ctrl+K ma nowe komendy
        qj = QuickJumpDialog([p1, p2, p3])
        cmd_keys = [k for k, _lbl, _hay in qj._cmd_entries]
        assert "cmd:cart" in cmd_keys
        assert "cmd:declutter" in cmd_keys
        assert "cmd:wear_log" in cmd_keys

        # SOTD dismiss
        sotd = SotdDialog(db, [p1, p2])
        sotd._on_dismiss(p1.id)
        assert p1.id in sotd._dismissed_ids

        # ComparePerfumesDialog: Markdown + Arena
        cmp_dlg = ComparePerfumesDialog([p1, p2])
        cmp_dlg._copy_markdown_table()
        assert "Skopiowano" in cmp_dlg._btn_copy_md.text()

        # ShoppingCartDialog: filtr źródła i stan
        cart = ShoppingCartDialog([p2, p3], initial_selected_ids={p3.id}, initial_budget_pln=150.0)
        assert cart.selected_ids() == [p3.id]
        assert cart.current_budget() == 150.0
        idx_shop = cart._source_combo.findData("shop:Sklep X")
        assert idx_shop >= 0
        cart._source_combo.setCurrentIndex(idx_shop)
        assert cart._table.rowCount() == 1

        # WearLogTab: filtr dnia pokazuje chip
        wl = WearLogTab(get_all_perfumes_cb=lambda: [p1], get_all_notes_cb=lambda: [])
        wl.set_database(db)
        wl._on_calendar_date_selected("2026-12-13")
        assert not wl._day_filter_lbl.isHidden()
        wl._clear_day_filter()
        assert wl._day_filter_lbl.isHidden()
    finally:
        db.close()
