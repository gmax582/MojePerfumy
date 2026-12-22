"""Testy regresyjne dla pakietu 17 ulepszeń UX/QoL (v19)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QTableWidget

from src.collection_filter import matches_collection_filters
from src.database import PerfumeDatabase
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.ranking_engine import RankingSession, RankingSessionItem
from src.shopping_cart import auto_fill_cart_for_budget
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.ledger_dialog import _NumericSortItem
from src.ui.nose_trainer_dialog import NoseTrainerDialog
from src.ui.quick_jump_dialog import QuickJumpDialog
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.shop_dialogs import PasteShopOfferDialog
from src.ui.tabular_import_dialog import TabularImportDialog
from src.ui.taste_map_dialog import TasteMapDialog
from src.ui.theme import DARK_PALETTE, LIGHT_PALETTE
from src.ui.tournament_dialog import TournamentDialog


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_clear_parfumo_fields_resets_all_real_attributes() -> None:
    p = Perfume(
        name="Test",
        parfumo_url="https://www.parfumo.com/Perfumes/X/Y",
        metrics=PerformanceMetrics(
            parfumo_scent=8.7,
            parfumo_scent_votes=120,
            parfumo_longevity=8.2,
            parfumo_longevity_votes=95,
            parfumo_sillage=7.4,
            parfumo_sillage_votes=80,
            parfumo_bottle=9.0,
            parfumo_value=7.5,
            parfumo_masculine=65.0,
            parfumo_modern=55.0,
        ),
    )
    p.clear_parfumo_fields()
    assert p.parfumo_url == ""
    assert p.metrics.parfumo_scent is None
    assert p.metrics.parfumo_scent_votes == 0
    assert p.metrics.parfumo_longevity is None
    assert p.metrics.parfumo_longevity_votes == 0
    assert p.metrics.parfumo_sillage is None
    assert p.metrics.parfumo_sillage_votes == 0
    assert p.metrics.parfumo_masculine is None
    assert p.metrics.parfumo_modern is None
    assert not hasattr(p.metrics, "parfumo_votes")


def test_collection_filter_tier_none_and_status_helpers() -> None:
    p_no_tier = Perfume(name="Bez Tieru", user_rating=0.0, price="")
    p_with_tier = Perfume(name="Z Tierem", tier="S", user_rating=9.0, volume="100ml", price="400 zł", image_url="https://x/y.jpg")
    assert matches_collection_filters(p_no_tier, tier_f="__none__")
    assert not matches_collection_filters(p_with_tier, tier_f="__none__")
    assert matches_collection_filters(p_with_tier, status_f="rated")
    assert not matches_collection_filters(p_no_tier, status_f="rated")
    assert matches_collection_filters(p_no_tier, status_f="no_price")
    assert matches_collection_filters(p_no_tier, status_f="no_image")
    assert not matches_collection_filters(p_with_tier, status_f="no_image")


def test_quick_jump_exclude_only_and_word_boundary() -> None:
    _ensure_qapp()
    p_oud = Perfume(id=1, name="Oud Wood", list_type="owned")
    p_cloud = Perfume(id=2, name="Cloud Intense", list_type="owned")
    dlg = QuickJumpDialog([p_oud, p_cloud])
    dlg.search_edit.setText("-oud")
    labels = [dlg.list_widget.item(i).text() for i in range(dlg.list_widget.count())]
    assert any("Cloud Intense" in x for x in labels)
    assert not any("Oud Wood" in x for x in labels)


def test_quick_jump_recent_over_eight_does_not_skip() -> None:
    _ensure_qapp()
    items = [Perfume(id=i, name=f"Zapach {i:02d}", list_type="owned") for i in range(1, 13)]
    dlg = QuickJumpDialog(items, recent_perfume_ids=list(range(1, 11)))
    labels = [dlg.list_widget.item(i).text() for i in range(dlg.list_widget.count())]
    # Zapach 09 i 10 są po 8 pierwszych ostatnich, ale nie mogą zniknąć
    assert any("Zapach 09" in x for x in labels)
    assert any("Zapach 10" in x for x in labels)


def test_taste_map_export_png_and_perfumer_search(tmp_path: Path) -> None:
    _ensure_qapp()
    items = [
        Perfume(
            id=i,
            name=f"Perfum {i}",
            brand="BrandX",
            perfumer="Quentin Bisch" if i == 1 else "Alberto Morillas",
            user_rating=8.5 if i % 2 else 6.0,
            accords=[Accord(name="waniliowy" if i % 2 else "drzewny", percentage=90.0)],
            notes=PerfumeNotes(top=["bergamotka"], base=["wanilia"] if i % 2 else ["cedr"]),
        )
        for i in range(1, 6)
    ]
    dlg = TasteMapDialog(items, palette=LIGHT_PALETTE)
    dlg._canvas.set_search_query("quentin")
    matched = [pt.perfume.display_title for pt in dlg._canvas._points if dlg._canvas._matches_query(pt)]
    assert matched == ["Perfum 1"]

    out_png = tmp_path / "map.png"
    with patch("src.ui.taste_map_dialog.QFileDialog.getSaveFileName", return_value=(str(out_png), "PNG (*.png)")):
        dlg._on_export_png()
    assert out_png.exists() and out_png.stat().st_size > 0


def test_auto_fill_cart_deduplicates_same_perfume_across_lists() -> None:
    p_wl = Perfume(id=1, name="Dior Sauvage", list_type="wishlist", item_kind="Flakon", volume="100ml", price="400 zł")
    p_shop_a = Perfume(id=2, name="Dior Sauvage", list_type="shop", item_kind="Flakon", volume="100ml", price="350 zł")
    p_shop_b = Perfume(id=3, name="Dior Sauvage", list_type="shop", item_kind="Flakon", volume="100ml", price="380 zł")
    picked = auto_fill_cart_for_budget([p_wl, p_shop_a, p_shop_b], 1000.0, priority="value")
    assert len(picked) == 1
    assert picked[0].id == 2


def test_deals_center_cart_prefers_cheaper_shop_offer_and_resets_edit_form() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        wl = db.add_perfume(Perfume(name="Aventus", list_type="wishlist", volume="100ml", price="1200 zł"))
        sp = db.add_perfume(Perfume(name="Aventus", list_type="shop", volume="100ml", price="900 zł"))
        db.upsert_price_alert(int(wl.id), target_per_100ml=1000.0, min_drop_pct=5.0)
        sent: list[set[int]] = []
        dlg = DealsCenterDialog(
            db,
            [wl],
            shop_perfumes=[sp],
            on_send_to_cart=lambda ids: sent.append(set(ids)),
        )
        dlg._on_send_to_cart_clicked()
        assert sent == [{int(sp.id)}]

        # Usuń aktualnie edytowany alert -> formularz wychodzi z trybu edycji
        dlg._editing_alert_pid = int(wl.id)
        dlg._perf_combo.setEnabled(False)
        dlg._alerts_table.selectRow(0)
        dlg._on_delete_alert_from_tab(confirm=False)
        assert dlg._editing_alert_pid is None
    finally:
        db.close()


def test_paste_shop_offer_clears_kept_table_on_empty_input() -> None:
    _ensure_qapp()
    dlg = PasteShopOfferDialog([], [])
    dlg._text_edit.setPlainText("Dior Sauvage 10ml 45 zł")
    dlg._recompute_preview()
    assert dlg._kept_table.rowCount() == 1
    dlg._text_edit.setPlainText("")
    dlg._recompute_preview()
    assert dlg._kept_table.rowCount() == 0


def test_bulk_import_remove_unchecked_remaps_cleared_fields() -> None:
    _ensure_qapp()
    tab = BulkImportTab(get_existing_cb=lambda _lt: [])
    tab._input_edit.setPlainText("Perfum A 10ml 50 zł\nPerfum B 50ml 150 zł\nPerfum C 100ml 300 zł")
    tab.refresh_preview()
    tab._table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    tab._cleared_fields.add((2, "price"))
    tab._remove_unchecked_rows()
    assert (1, "price") in tab._cleared_fields
    assert (2, "price") not in tab._cleared_fields


def test_arena_remove_slot_clears_hidden_rank_and_add_syncs_combo() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        ps = [db.add_perfume(Perfume(name=f"Arena {i}", list_type="owned")) for i in range(4)]
        tab = RankingArenaTab(db, lambda _lt: ps)
        tab.load_custom_group([int(p.id) for p in ps if p.id is not None])
        tab._current_items[0].rank_place = 4
        tab._current_items[3].note = ""
        tab._on_remove_slot(3)
        assert len(tab._current_items) == 3
        assert tab._current_items[0].rank_place is None
        assert tab._group_size_combo.currentData() == 3
    finally:
        db.close()


def test_arena_history_undo_preserves_note_session_link() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Scent A", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Scent B", list_type="owned"))
        sess = db.create_ranking_session(
            RankingSession(
                status="completed",
                group_size=2,
                mode="manual",
                items=[
                    RankingSessionItem(perfume_id=int(p1.id), slot_index=0, rank_place=1),
                    RankingSessionItem(perfume_id=int(p2.id), slot_index=1, rank_place=2),
                ],
            )
        )
        note = db.add_perfume_note(int(p1.id), "Testowa notatka", entry_type="note", session_id=sess.id)
        tab = RankingArenaTab(db, lambda _lt: [p1, p2])
        tab.refresh()
        tab.history_table.selectRow(0)
        with patch("src.ui.ranking_arena_views_mixin.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            tab._delete_selected_history_session()
        tab._undo_last_history_delete()
        refreshed = [n for n in db.list_perfume_notes(int(p1.id)) if n.id == note.id]
        assert refreshed and refreshed[0].session_id is not None
    finally:
        db.close()


def test_tournament_saved_bracket_survives_filter_and_marks_dirty_on_reset() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        ps = [db.add_perfume(Perfume(name=f"Tour {i}", list_type="owned", tier="S" if i < 2 else "D")) for i in range(4)]
        dlg_full = TournamentDialog(db, ps, all_perfumes=ps)
        dlg_full._on_create_tournament()
        tid = dlg_full._active.id
        assert tid is not None
        # Otwórz ponownie z odfiltrowaną pulą (tylko Tier S), ale pełnym katalogiem all_perfumes
        dlg_flt = TournamentDialog(db, ps[:2], all_perfumes=ps)
        idx = dlg_flt._saved_combo.findData(tid)
        dlg_flt._saved_combo.setCurrentIndex(idx)
        dlg_flt._on_load_selected()
        assert dlg_flt._by_id[int(ps[3].id)].display_title == "Tour 3"
        dlg_flt._active.feed_arena = True
        with patch("src.ui.tournament_dialog.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            dlg_flt._on_reset_bracket()
        assert dlg_flt.arena_sessions_created is True
    finally:
        db.close()


def test_nose_trainer_enter_reveals_blind_answer_before_advancing() -> None:
    _ensure_qapp()
    ps = [
        Perfume(id=1, name="Alpha", accords=[Accord(name="drzewny", percentage=90.0)]),
        Perfume(id=2, name="Beta", accords=[Accord(name="waniliowy", percentage=90.0)]),
    ]
    dlg = NoseTrainerDialog(ps, palette=DARK_PALETTE)
    dlg._tabs.setCurrentIndex(1)
    assert not dlg._answer_revealed
    dlg._on_enter_shortcut()
    assert dlg._answer_revealed
    assert "Odpowiedź:" in dlg._clues_lbl.text()


def test_decant_studio_excludes_cancelled_from_tab_total() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="DecantBase", list_type="owned", volume="100ml"))
        offer = db.upsert_decant_offer(int(p.id), price_per_ml=10.0, keep_ml=0.0, active=True)
        r_ok = db.add_decant_reservation(int(offer.id), buyer_name="Jan", volume_ml=5.0, glass_cost_pln=5.0)
        r_canc = db.add_decant_reservation(int(offer.id), buyer_name="Anna", volume_ml=10.0, glass_cost_pln=5.0)
        assert r_ok.id is not None and r_canc.id is not None
        db.update_decant_reservation_status(int(r_canc.id), "cancelled")
        dlg = DecantStudioDialog(db, [p])
        tab_txt = dlg._tabs.tabText(1)
        assert "55 zł" in tab_txt
    finally:
        db.close()


def test_ledger_numeric_sort_none_last_both_directions() -> None:
    _ensure_qapp()
    tbl = QTableWidget(3, 1)
    tbl.setItem(0, 0, _NumericSortItem("—", None))
    tbl.setItem(1, 0, _NumericSortItem("10", 10.0))
    tbl.setItem(2, 0, _NumericSortItem("2", 2.0))
    tbl.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
    tbl.sortItems(0, Qt.SortOrder.AscendingOrder)
    assert [tbl.item(r, 0).text() for r in range(3)] == ["2", "10", "—"]
    tbl.horizontalHeader().setSortIndicator(0, Qt.SortOrder.DescendingOrder)
    tbl.sortItems(0, Qt.SortOrder.DescendingOrder)
    assert [tbl.item(r, 0).text() for r in range(3)] == ["10", "2", "—"]


def test_tabular_import_new_shop_field_visible_on_sentinel() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        dlg = TabularImportDialog(db)
        idx_shop = dlg._target_list.findData("shop")
        dlg._target_list.setCurrentIndex(idx_shop)
        idx_new = dlg._shop_combo.findData(-2)
        dlg._shop_combo.setCurrentIndex(idx_new)
        assert not dlg._new_shop_edit.isHidden()
    finally:
        db.close()
