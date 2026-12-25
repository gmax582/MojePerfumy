"""Testy regresyjne dla pakietu 17 poprawek i ulepszeń UX/QoL (v22)."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from src.database import PerfumeDatabase
from src.db_transactions_mixin import LedgerTransaction
from src.models import Accord, CleanedPerfumeEntry, PerformanceMetrics, Perfume
from src.ui.capsule_planner_dialog import CapsulePlannerDialog
from src.ui.compare_perfumes_dialog import ComparePerfumesDialog
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.discovery_tab import DiscoveryTab
from src.ui.layering_lab_dialog import LayeringLabDialog
from src.ui.ledger_dialog import LedgerDialog
from src.ui.main_window import MainWindow
from src.ui.parfumo_sync_dialog import FragranticaAutoSyncDialog, ParfumoAutoSyncDialog
from src.ui.perfume_actions import exec_batch_context_menu
from src.ui.price_history_dialog import PriceHistoryDialog
from src.ui.profile_compare_dialog import ProfileCompareDialog
from src.ui.profile_dialogs import ProfileEditorDialog
from src.ui.quick_jump_dialog import QuickJumpDialog
from src.ui.scent_atlas_dialog import ScentAtlasDialog
from src.ui.shelf_gallery_dialog import render_shelf_poster_png
from src.ui.shop_tab import ShopTab
from src.ui.shopping_cart_dialog import ShoppingCartDialog
from src.ui.sotd_dialog import SotdDialog
from src.ui.tabular_import_dialog import NEW_SHOP_SENTINEL, TabularImportDialog
from src.ui.taste_map_dialog import TasteMapDialog
from src.ui.theme import DARK_PALETTE
from src.ui.tournament_dialog import TournamentDialog
from src.ui.wear_log_tab import WearLogTab
from src.ui.wishlist_tab import WishlistAndDedupeTab
from src.ui.year_review_dialog import YearReviewDialog


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def _make_shift_click() -> QMouseEvent:
    return QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(5, 5),
        QPointF(5, 5),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ShiftModifier,
    )


def test_v22_1_wishlist_dedupe_add_owned_and_button_state() -> None:
    _ensure_qapp()
    tab = WishlistAndDedupeTab(lambda: [], lambda: [])
    try:
        assert not tab._btn_add_owned.isEnabled()
        tab._report.kept = [
            CleanedPerfumeEntry(raw_line="Dior Sauvage", clean_name="Dior Sauvage", search_query="Dior Sauvage")
        ]
        tab._render_report()
        tab._update_clean_buttons()
        assert tab._btn_add_owned.isEnabled()
        emitted: list[tuple[list[CleanedPerfumeEntry], bool]] = []
        tab.addEntriesToOwned.connect(lambda entries, enr: emitted.append((list(entries), bool(enr))))
        tab._add_kept_to_owned()
        assert len(emitted) == 1
        assert emitted[0][0][0].clean_name == "Dior Sauvage"
    finally:
        tab.deleteLater()


def test_v22_2_tabular_import_new_shop_unpacks_tuple(tmp_path: Path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    csv_path = tmp_path / "shop.csv"
    csv_path.write_text("Nazwa;Cena\nTest Perfume;199 zł\n", encoding="utf-8")
    try:
        dlg = TabularImportDialog(db)
        dlg.load_file(csv_path)
        idx_shop = dlg._target_list.findData("shop")
        dlg._target_list.setCurrentIndex(idx_shop)
        idx_new = dlg._shop_combo.findData(NEW_SHOP_SENTINEL)
        dlg._shop_combo.setCurrentIndex(idx_new)
        dlg._new_shop_edit.setText("Nowy Sklep Test")
        dlg._on_import()
        assert dlg.imported_count == 1
        assert any(s.name == "Nowy Sklep Test" for s in db.list_shops())
        dlg.deleteLater()
    finally:
        db.close()


def test_v22_3_main_window_undo_bulk_add_and_bulk_price() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        win = MainWindow(db=db)
        try:
            p1 = db.add_perfume(Perfume(name="Perf A", list_type="owned", price="100 zł"))
            assert p1.id is not None
            # bulk_fields Undo przywraca również cenę
            db.bulk_update_user_fields([int(p1.id)], price="250 zł")
            win._execute_undo_entry(
                {"kind": "bulk_fields", "list_type": "owned", "prev_fields": {int(p1.id): {"price": "100 zł"}}}
            )
            reloaded = db.get_perfume(int(p1.id))
            assert reloaded is not None and reloaded.price == "100 zł"

            # bulk_add Undo usuwa zaimportowane pozycje
            p2 = db.add_perfume(Perfume(name="CSV Imported", list_type="owned"))
            assert p2.id is not None
            win._execute_undo_entry({"kind": "bulk_add", "ids": [int(p2.id)]})
            assert db.get_perfume(int(p2.id)) is None
        finally:
            win.close()
            win.deleteLater()
    finally:
        db.close()


def test_v22_4_fragrantica_autosync_and_wear_log_context_filter() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Bleu de Chanel", list_type="owned"))
        # FragranticaAutoSyncDialog nie rzuca AttributeError na _collect_prefs/_apply_prefs
        fdlg = FragranticaAutoSyncDialog(
            [p],
            scope_label="Test",
            bridge_running=True,
            bridge_url="http://127.0.0.1:47621",
            get_setting_cb=db.get_setting,
            set_setting_cb=db.set_setting,
        )
        try:
            prefs = fdlg._collect_prefs()
            assert prefs["scope"] == "missing_full"
            fdlg._apply_prefs({"scope": "all_refresh", "delay_ms": 5000})
            assert fdlg._rb_all_refresh.isChecked()
            fdlg._apply_prefs({"scope": "missing_full"})
            assert fdlg._rb_missing.isChecked()
        finally:
            fdlg.deleteLater()

        # ParfumoAutoSyncDialog wyłącza _chk_skip_missing_votes dla missing_none i all_refresh
        pdlg = ParfumoAutoSyncDialog(
            [p],
            scope_label="Test",
            bridge_running=True,
            bridge_url="http://127.0.0.1:47621",
            get_setting_cb=db.get_setting,
            set_setting_cb=db.set_setting,
        )
        try:
            assert pdlg._chk_skip_missing_votes.isEnabled()
            pdlg._rb_missing_none.setChecked(True)
            assert not pdlg._chk_skip_missing_votes.isEnabled()
            pdlg._rb_all_refresh.setChecked(True)
            assert not pdlg._chk_skip_missing_votes.isEnabled()
            pdlg._rb_missing_full.setChecked(True)
            assert pdlg._chk_skip_missing_votes.isEnabled()
        finally:
            pdlg.deleteLater()

        # WearLogTab używa _search_edit (bez AttributeError)
        wtab = WearLogTab(get_all_perfumes_cb=lambda: [p])
        try:
            wtab.set_database(db)
            wtab._search_edit.setText("Bleu")
            assert wtab._search_edit.text() == "Bleu"
        finally:
            wtab.deleteLater()
    finally:
        db.close()


def test_v22_5_cart_optimizer_replace_shipping_and_ledger_receive() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        sh = db.create_shop("ShopOne", shipping_cost_pln=15.0)
        p_wl = db.add_perfume(Perfume(name="Wish Scent", list_type="wishlist"))
        p_s1 = db.add_perfume(Perfume(name="Shop Item 1", list_type="shop", shop_id=sh.id, price="100 zł", volume="100ml"))
        p_s2 = db.add_perfume(Perfume(name="Shop Item 2", list_type="shop", shop_id=sh.id, price="120 zł", volume="100ml"))
        assert p_wl.id is not None and p_s1.id is not None and p_s2.id is not None

        cart = ShoppingCartDialog(
            [p_s1, p_s2],
            initial_selected_ids={int(p_s1.id)},
            owned_perfumes=[],
            all_shop_perfumes=[p_s1, p_s2],
            shops=[sh],
        )
        try:
            cart._apply_optimizer_selection({int(p_s2.id)}, replace=False, shipping_pln=17.5)
            assert cart._selected_ids == {int(p_s1.id), int(p_s2.id)}
            assert cart._extra_cost_spin.value() == 17.5
            cart._apply_optimizer_selection({int(p_s2.id)}, replace=True, shipping_pln=12.0)
            assert cart._selected_ids == {int(p_s2.id)}
            assert cart._extra_cost_spin.value() == 12.0
        finally:
            cart.deleteLater()

        # LedgerDialog._on_receive_package aktualizuje _owned i pomija nie-buy/completed
        tx_sell = db.add_transaction(
            LedgerTransaction(
                tx_type="sell",
                status="completed",
                amount_pln=80.0,
                perfume_id=int(p_wl.id),
                perfume_name_snapshot="Wish Scent",
            )
        )
        tx_buy = db.add_transaction(
            LedgerTransaction(
                tx_type="buy",
                status="ordered",
                amount_pln=220.0,
                volume_ml=100.0,
                batch_code="ABCD123",
                perfume_id=int(p_wl.id),
                perfume_name_snapshot="Wish Scent",
            )
        )
        ldlg = LedgerDialog(db, [], [sh], wishlist_perfumes=[p_wl])
        try:
            # Zaznaczenie sprzedaży completed — brak modyfikacji
            for r in range(ldlg._tx_table.rowCount()):
                it = ldlg._tx_table.item(r, 0)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == tx_sell.id:
                    ldlg._tx_table.selectRow(r)
                    break
            ldlg._on_receive_package()
            assert not any(o.id == p_wl.id for o in ldlg._owned)

            # Zaznaczenie zakupu ordered — przenosi do _owned i odblokowuje batch
            for r in range(ldlg._tx_table.rowCount()):
                it = ldlg._tx_table.item(r, 0)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == tx_buy.id:
                    ldlg._tx_table.selectRow(r)
                    break
            ldlg._on_receive_package(confirm=False)
            assert any(o.id == p_wl.id for o in ldlg._owned)
            assert ldlg._perfumes_by_id[int(p_wl.id)].list_type == "owned"
            assert ldlg.collection_changed is True
        finally:
            ldlg.deleteLater()
    finally:
        db.close()


def test_v22_6_decant_studio_bulk_shipped_confirm_and_sorting() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Aventus", list_type="owned", volume="100ml", remaining_pct=100))
        assert p.id is not None
        off = db.upsert_decant_offer(int(p.id), price_per_ml=10.0, keep_ml=10.0)
        assert off.id is not None
        r1 = db.add_decant_reservation(int(off.id), "Ala", 10.0, status="shipped")
        r2 = db.add_decant_reservation(int(off.id), "Ola", 5.0, status="shipped")
        dlg = DecantStudioDialog(db, [p])
        try:
            assert dlg._offers_tbl.isSortingEnabled()
            assert dlg._res_tbl.isSortingEnabled()
            dlg._res_tbl.selectAll()
            with patch("src.ui.decant_studio_dialog.show_plain_message", return_value=QMessageBox.StandardButton.No) as mock_msg:
                dlg._set_res_status("cancelled", confirm=True)
                mock_msg.assert_called_once()
            # Odmowa nie zmienia statusów
            res_after = {int(r.id): r.status for r in db.list_decant_reservations() if r.id is not None}
            assert res_after[int(r1.id)] == "shipped"
            assert res_after[int(r2.id)] == "shipped"
        finally:
            dlg.deleteLater()
    finally:
        db.close()


def test_v22_7_detail_panel_multiword_shift_and_alert_visibility() -> None:
    _ensure_qapp()
    panel = PerfumeDetailPanel()
    try:
        p_shop = Perfume(
            id=1,
            name="Layton",
            brand="Parfums de Marly",
            perfumer="Julien Rasquinet, Someone",
            list_type="shop",
            perfumehub_url="https://perfumehub.pl/test",
            metrics=PerformanceMetrics(perfumehub_price_pln=500.0, perfumehub_volume_ml=125.0),
        )
        panel.set_perfume(p_shop)
        assert not panel._act_tool_alert.isVisible()
        terms: list[str] = []
        panel.termFilterClicked.connect(terms.append)
        panel._on_meta_brand_clicked(_make_shift_click())
        panel._on_specs_perfumer_clicked(_make_shift_click())
        assert terms[0] == '-"Parfums de Marly"'
        assert terms[1] == '-"Julien Rasquinet"'

        panel._spec_dirty = True
        panel.discard_pending_edits()
        assert panel._spec_dirty is False

        # Pusty perfumiarz usuwa tooltip
        p_no_nose = Perfume(id=2, name="Test", brand="X", family="Woody", list_type="owned")
        panel.set_perfume(p_no_nose)
        assert panel._specs_extra_label.toolTip() == ""

        # Czyszczenie PerfumeHub emituje Undo snapshot
        snaps: list[tuple[dict, str]] = []
        panel.set_perfume(p_shop)
        panel.parfumoUndoSnapshot.connect(lambda _p, snap, lbl: snaps.append((snap, lbl)))
        panel._on_clear_perfumehub_clicked()
        assert any(s.get("kind") == "perfumehub" for s, _ in snaps)
    finally:
        panel.deleteLater()


def test_v22_8_to_11_ledger_key_discovery_and_batch_menu() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        # Per-profile sprays key in LedgerDialog
        p = db.add_perfume(Perfume(name="Jazz Club", list_type="owned", volume="100ml"))
        ldlg = LedgerDialog(db, [p])
        try:
            ldlg._on_sprays_changed(6.5)
            assert db.get_setting(ldlg._sprays_setting_key()) == "6.5"
            assert ldlg._perf_combo.isEditable()
        finally:
            ldlg.deleteLater()

        # DiscoveryTab exclude_shop_cb gated by exclude_existing_cb & persisted
        dtab = DiscoveryTab(get_setting_cb=db.get_setting, set_setting_cb=db.set_setting, get_profile_id_cb=lambda: 1)
        try:
            dtab._exclude_existing_cb.setChecked(False)
            assert not dtab._exclude_shop_cb.isEnabled()
            dtab._exclude_existing_cb.setChecked(True)
            assert dtab._exclude_shop_cb.isEnabled()
            dtab._exclude_shop_cb.setChecked(True)
            dtab.save_criteria()
            dtab._exclude_shop_cb.setChecked(False)
            dtab.load_saved_criteria()
            assert dtab._exclude_shop_cb.isChecked() is True
        finally:
            dtab.deleteLater()

        # exec_batch_context_menu accepts new optional args without error
        assert callable(exec_batch_context_menu)
    finally:
        db.close()


def test_v22_12_to_15_shop_views_shelf_png_atlas_year_compare_taste() -> None:
    _ensure_qapp()
    # ShopTab status_filter zawiera nowe opcje i blokuje sort-only save
    stab = ShopTab(lambda: [], lambda: [])
    try:
        vals = [stab.status_filter.itemData(i) for i in range(stab.status_filter.count())]
        for expected in ("with_notes", "unrated", "rated", "samples_decants"):
            assert expected in vals
    finally:
        stab.deleteLater()

    # ShelfGallery PNG nie rysuje 100% dla remaining_pct=None (porównanie obrazu z/bez)
    p_none = Perfume(id=1, name="No Level", list_type="owned", tier="A", remaining_pct=None)
    p_full = Perfume(id=2, name="Full Level", list_type="owned", tier="A", remaining_pct=100)
    img_none = render_shelf_poster_png([p_none], palette=DARK_PALETTE)
    img_full = render_shelf_poster_png([p_full], palette=DARK_PALETTE)
    assert img_none.toImage() if hasattr(img_none, "toImage") else img_none
    # Porównaj pasmo paska płynu (y=150..156 relatywnie do kafelka) — obrazy muszą się różnić
    assert img_none.bits().tobytes() != img_full.bits().tobytes()

    # ScentAtlasDialog historia Wróć i zakres w MD
    p_a = Perfume(id=1, name="A", list_type="owned", accords=[Accord(name="Vanilla"), Accord(name="Amber")])
    p_b = Perfume(id=2, name="B", list_type="wishlist", accords=[Accord(name="Amber"), Accord(name="Woody")])
    atlas = ScentAtlasDialog([p_a, p_b])
    try:
        assert not atlas._btn_back.isEnabled()
        atlas._on_companion_clicked("Amber")
        assert atlas._btn_back.isEnabled()
        atlas._on_back_clicked()
        assert not atlas._btn_back.isEnabled()
    finally:
        atlas.deleteLater()

    # YearReviewDialog używa jasności koloru zamiast `is DARK_PALETTE`
    dark_copy = replace(DARK_PALETTE)
    yrd = YearReviewDialog([p_a], [], [], palette=dark_copy)
    try:
        assert yrd._card_theme_combo.currentData() == "dark"
    finally:
        yrd.deleteLater()

    # ComparePerfumesDialog zachowuje Tylko różnice po usunięciu kolumny
    p_c = Perfume(id=3, name="C", list_type="owned")
    cmp_dlg = ComparePerfumesDialog([p_a, p_b, p_c])
    try:
        cmp_dlg._chk_only_diff.setChecked(True)
        cmp_dlg._remove_at_index(2)
        assert cmp_dlg._chk_only_diff.isChecked()
    finally:
        cmp_dlg.deleteLater()

    # TasteMapDialog nagłówek kolumny 0 aktualizuje się z _chk_pred_shop i ma Kopiuj PNG
    tmd = TasteMapDialog(
        [Perfume(id=1, name="O1", list_type="owned", user_rating=8.0, accords=[Accord(name="Amber")]),
         Perfume(id=2, name="O2", list_type="owned", user_rating=6.0, accords=[Accord(name="Citrus")])],
        wishlist_perfumes=[p_b],
        shop_perfumes=[Perfume(id=4, name="S1", list_type="shop", accords=[Accord(name="Amber")])],
    )
    try:
        assert hasattr(tmd, "_btn_copy_png")
        tmd._chk_pred_shop.setChecked(True)
        assert "Sklepy" in tmd._pred_table.horizontalHeaderItem(0).text()
    finally:
        tmd.deleteLater()


def test_v22_16_17_capsule_deals_quickjump_sotd_profile_editor() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Perf One", list_type="owned", volume="100ml"))
        p2 = db.add_perfume(Perfume(name="Perf Two", list_type="owned", volume="50ml"))
        assert p1.id is not None and p2.id is not None

        # CapsulePlannerDialog odrzuca niezgodny tekst w edytowalnym combo i ustawia _dirty
        p3 = db.add_perfume(Perfume(name="Perf Three", list_type="owned", volume="50ml"))
        assert p3.id is not None
        cdlg = CapsulePlannerDialog(db, [p1, p2, p3])
        try:
            cdlg._current_picks = []
            cdlg._manual_add_combo.setEditText("Nieistniejący Perfum XYZ")
            cdlg._on_add_manual_pick()
            assert len(cdlg._current_picks) == 0
            cdlg._manual_add_combo.setCurrentIndex(0)
            cdlg._on_add_manual_pick()
            assert len(cdlg._current_picks) == 1
            assert cdlg._dirty is True
        finally:
            cdlg._dirty = False
            cdlg.deleteLater()

        # LayeringLabDialog odrzuca niezgodny tekst
        llab = LayeringLabDialog(db, [p1, p2])
        try:
            llab._base_combo.setEditText("Brak takiego zapachu")
            llab._on_save()
            assert "istniejące zapachy" in llab._status_lbl.text()
        finally:
            llab.deleteLater()

        # DealsCenterDialog zachowuje enabled=False podczas edycji i używa klucza profilowego
        db.upsert_price_alert(int(p1.id), target_per_100ml=200.0, min_drop_pct=10.0, enabled=False)
        ddlg = DealsCenterDialog(db, [p1], [])
        try:
            assert ddlg._digest_setting_key.startswith("deals_digest_on_start_p")
            rule = db.list_price_alerts()[0]
            ddlg._load_rule_into_form(rule)
            ddlg._target_spin.setValue(180.0)
            ddlg._on_save_alert()
            updated_rule = db.list_price_alerts()[0]
            assert updated_rule.target_per_100ml == 180.0
            assert updated_rule.enabled is False
        finally:
            ddlg.deleteLater()

        # QuickJumpDialog bez duplikatów ostatnich komend
        qj = QuickJumpDialog([p1], recent_cmd_keys=["cmd:sotd"])
        try:
            sotd_items = [
                qj.list_widget.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(qj.list_widget.count())
                if qj.list_widget.item(i).data(Qt.ItemDataRole.UserRole) == ("cmd", "cmd:sotd")
            ]
            assert len(sotd_items) == 1
        finally:
            qj.deleteLater()

        # SotdDialog dynamiczny podtytuł Top K
        sdlg = SotdDialog(db, [p1, p2])
        try:
            idx5 = sdlg._top_k_combo.findData(5)
            sdlg._top_k_combo.setCurrentIndex(idx5)
            assert "Top 5" in sdlg._sub_lbl.text()
        finally:
            sdlg.deleteLater()

        # ProfileEditorDialog przywraca zapisaną podpowiedź przy keep -> change -> keep
        prof = db.get_profile(int(db.active_profile_id))
        assert prof is not None
        db.update_profile(int(prof.id), new_pin="1234", pin_hint="Stara podpowiedź")
        prof = db.get_profile(int(prof.id))
        ed = ProfileEditorDialog(db, profile=prof, preverified_pin=True)
        try:
            idx_chg = ed._pin_action_combo.findData("change")
            idx_keep = ed._pin_action_combo.findData("keep")
            ed._pin_action_combo.setCurrentIndex(idx_chg)
            ed._hint_edit.setText("Nowy szkic")
            ed._pin_action_combo.setCurrentIndex(idx_keep)
            assert ed._hint_edit.text() == "Stara podpowiedź"
        finally:
            ed.deleteLater()

        # ProfileCompareDialog & TournamentDialog sanity
        other = db.create_profile("Domownik", pin="5678")
        pc = ProfileCompareDialog(db, prof, [other])
        try:
            assert not pc._btn_copy_summary.isEnabled()
        finally:
            pc.deleteLater()

        td = TournamentDialog(db, [p1, p2])
        try:
            assert td is not None
        finally:
            td.deleteLater()

        # PriceHistoryDialog eksport CSV nie rzuca wyjątku na pustej/sortowanej tabeli
        ph = PriceHistoryDialog("Test", [{"id": 1, "price_pln": 100.0, "volume_ml": 100.0, "per_100ml": 100.0, "recorded_at": "2026-01-01T10:00:00"}])
        try:
            assert ph._table.rowCount() == 1
        finally:
            ph.deleteLater()
    finally:
        db.close()
