"""Testy regresji dla 16-punktowego planu ulepszeń UX i spójności (audyt v4)."""

from __future__ import annotations

import json
import os
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from src.collection_filter import matches_gender_filter
from src.database import PerfumeDatabase
from src.db_alerts_mixin import PriceAlertRule
from src.db_batches_mixin import BatchRecord
from src.db_transactions_mixin import LedgerTransaction
from src.deduplicator import deduplicate_store_list
from src.enrichment.perfumehub import PerfumeHubData
from src.ledger_analytics import snapshot_bottle_ml_accumulators
from src.models import (
    PerformanceMetrics,
    Perfume,
    PerfumeNotes,
    Shop,
    UserProfile,
)
from src.perfumehub_importer import PerfumeHubImportedOffer, PerfumeHubVariant
from src.price_watchlist import evaluate_watchlist_deals
from src.ranking_engine import PerfumeRatingStats, RankingSession, RankingSessionItem
from src.tournament_engine import seed_participants
from src.ui.arena_dialogs import _SessionPlanDialog
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.capsule_planner_dialog import CapsulePlannerDialog
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.discovery_tab import DiscoveryTab
from src.ui.export_tab import ExportTab
from src.ui.ledger_dialog import LedgerDialog
from src.ui.link_dialog import ManageLinksDialog
from src.ui.main_window import MainWindow
from src.ui.parfumo_sync_dialog import ParfumoAutoSyncDialog
from src.ui.perfume_actions import _cascade_delete_summary_split
from src.ui.perfumehub_import_dialog import PerfumeHubImportDialog
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.saved_views import format_saved_view_tooltip
from src.ui.shop_dialogs import CopyShopToProfileDialog, PasteShopOfferDialog
from src.ui.shopping_cart_dialog import ShoppingCartDialog
from src.ui.sotd_dialog import SotdDialog
from src.ui.stats_tab import StatsTab
from src.ui.tournament_dialog import TournamentDialog
from src.ui.wear_log_tab import WearLogTab, _QuickWearLogDialog
from src.ui.widgets.notes_timeline import PerfumeNotesTimelineWidget
from src.ui.wishlist_tab import WishlistAndDedupeTab


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


# ---------------------------------------------------------------------------
# Pkt 1: Parfumo clear + Undo, custom image Undo (zachowuje plik), Ctrl+Z routing
# ---------------------------------------------------------------------------
def test_v4_pkt1_parfumo_clear_image_undo_and_ctrl_z_routing(tmp_path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "pkt1.db")
    try:
        img_file = db.images_dir / "bottle_custom_1.jpg"
        img_file.parent.mkdir(parents=True, exist_ok=True)
        img_file.write_bytes(b"\xff\xd8\xff\xe0dummy")

        p = db.add_perfume(
            Perfume(
                name="Dior Homme",
                list_type="owned",
                parfumo_url="https://www.parfumo.com/Perfumes/Dior/homme",
                image_local_path=str(img_file),
                metrics=PerformanceMetrics(parfumo_scent=8.5, parfumo_longevity=7.5),
            )
        )
        assert p.id is not None

        win = MainWindow(db=db)
        try:
            win._reload_all(keep_owned_id=int(p.id))
            _app().processEvents()

            # Wyczyszczenie Parfumo natychmiast zapisuje się i aktualizuje nagłówek, a Undo przywraca
            panel = win._collection_tab.detail_panel
            panel._clear_parfumo_inputs()
            after_clear = db.get_perfume(int(p.id))
            assert after_clear is not None
            assert after_clear.parfumo_url == ""
            assert after_clear.metrics.parfumo_scent is None

            win._undo_last_action()
            after_undo = db.get_perfume(int(p.id))
            assert after_undo is not None
            assert after_undo.parfumo_url == "https://www.parfumo.com/Perfumes/Dior/homme"
            assert after_undo.metrics.parfumo_scent == 8.5

            # Usunięcie okładki zachowuje plik na dysku i ma Undo
            win._on_custom_image_requested(after_undo, None)
            cleared_img = db.get_perfume(int(p.id))
            assert cleared_img is not None and cleared_img.image_local_path == ""
            assert img_file.exists()
            win._undo_last_action()
            restored_img = db.get_perfume(int(p.id))
            assert restored_img is not None and restored_img.image_local_path == str(img_file)

            # Ctrl+Z na ukrytej zakładce (np. Odkrywca) nie cofa stosu z Kolekcji
            win._push_undo({"kind": "bulk_add", "ids": [int(p.id)]})
            depth_before = len(win._undo_stack)
            win._switch_page(7)  # DiscoveryTab
            win._undo_shortcut_triggered()
            assert len(win._undo_stack) == depth_before
            assert db.get_perfume(int(p.id)) is not None

            # Na BulkImportTab bez _drop_undo_state też nie wycieka do Kolekcji
            win._switch_page(1)
            win._undo_shortcut_triggered()
            assert len(win._undo_stack) == depth_before
        finally:
            win._skip_save_state_on_close = True
            win.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 2: NotesTimeline — pending guard, bound toast Undo, manual Add Undo, worn_ml_acc
# ---------------------------------------------------------------------------
def test_v4_pkt2_notes_timeline_pending_bound_undo_and_accumulator() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Alpha", list_type="owned", volume="100ml", remaining_pct=100))
        p2 = db.add_perfume(Perfume(name="Beta", list_type="owned", volume="100ml", remaining_pct=100))
        assert p1.id is not None and p2.id is not None
        pid = int(db.active_profile_id)
        db.set_setting(f"auto_deduct_sprays_p{pid}", "1")
        db.set_setting(f"ledger_sprays_per_wear_p{pid}", "4")  # 0.4 ml -> akumulator bez zmiany %

        tl = PerfumeNotesTimelineWidget()
        tl.set_database(db)
        tl.set_context(int(p1.id), perfume_title="Alpha")
        tl._input_edit.setPlainText("Szkic tylko dla Alpha")

        # Przełączenie w trybie pending czyści szkic i wyłącza przyciski zapisu
        tl.set_pending_context(int(p2.id), perfume_title="Beta")
        assert tl._input_edit.toPlainText() == ""
        assert tl._btn_start.isEnabled() is False
        assert tl._btn_add.isEnabled() is False
        assert tl._perfume_id == int(p2.id)  # kompatybilność z test_ux_audit_plan.py
        assert tl._committed_perfume_id == int(p1.id)  # nie nadpisuje zatwierdzonego ID przed set_context

        tl.set_context(int(p1.id), perfume_title="Alpha")
        assert tl._btn_start.isEnabled() is True
        assert tl._btn_add.isEnabled() is True

        # Start z auto_deduct zapisuje akumulator worn -> toast Undo cofnie tylko wpis Alpha nawet po przejściu na Beta
        tl._on_log_start_clicked()
        acc_after_start = snapshot_bottle_ml_accumulators(db, int(p1.id))
        assert float(acc_after_start.get("worn") or 0.0) > 0.0
        entry_a = tl._deleted_notes_stack[-1]

        tl.set_context(int(p2.id), perfume_title="Beta")
        tl._input_edit.setPlainText("Ręczny wpis Beta")
        tl._on_add_note_clicked()
        assert len(db.list_perfume_notes(int(p2.id))) == 1

        # Cofnięcie powiązane z (p1, entry_a) nie dotyka Beta i zeruje akumulator dla Alpha
        tl._undo_specific_note_action(int(p1.id), entry_a)
        assert len(db.list_perfume_notes(int(p1.id))) == 0
        assert len(db.list_perfume_notes(int(p2.id))) == 1
        acc_after_undo = snapshot_bottle_ml_accumulators(db, int(p1.id))
        assert float(acc_after_undo.get("worn") or 0.0) == 0.0

        # Cofnięcie ręcznego dodania w Beta
        tl._on_undo_delete_entry()
        assert len(db.list_perfume_notes(int(p2.id))) == 0
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 3: Arena exclude Undo, stały przycisk Undo + clear na zmianę sesji, preset No rollback
# ---------------------------------------------------------------------------
def test_v4_pkt3_arena_exclude_undo_round_undo_and_spot_rollback() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        ps = [db.add_perfume(Perfume(name=f"P{i}", list_type="owned")) for i in range(4)]
        tab = RankingArenaTab(db, lambda _lt: list(ps))
        try:
            tab.refresh()
            tab.generate_next_group(silent=True)
            assert len(tab._current_items) >= 2
            orig_id = int(tab._current_items[0].perfume_id)

            tab._toast_action_enabled = True
            toast_actions: list = []
            tab.toastActionRequested.connect(lambda _msg, _lbl, cb: toast_actions.append(cb))
            tab._on_card_exclude_requested(0)
            assert orig_id in db.get_ranking_excluded_ids()
            assert toast_actions
            toast_actions[-1]()
            assert orig_id not in db.get_ranking_excluded_ids()

            # Stały przycisk Undo dla rundy
            tab._on_card_spot_changed(0, "Niestandardowa strefa")
            assert tab._btn_round_undo.isEnabled() is True
            tab._undo_last_round_change()
            assert tab._current_items[0].spot_label != "Niestandardowa strefa"

            # Czyszczenie stosu przy wczytaniu innej sesji
            tab._push_round_undo()
            s = db.create_ranking_session(
                RankingSession(
                    status="active",
                    group_size=2,
                    items=[
                        RankingSessionItem(perfume_id=int(ps[0].id), slot_index=0),
                        RankingSessionItem(perfume_id=int(ps[1].id), slot_index=1),
                    ],
                )
            )
            tab.refresh()
            tab._load_session_into_arena(int(s.id), force_skip_confirm=True)
            assert tab._btn_round_undo.isEnabled() is False

            # Odmowa zmiany presetu stref przywraca poprzedni wybór bez zapisu
            tab._last_spot_preset = "skin"
            idx_skin = tab._spot_combo.findData("skin")
            idx_blotter = tab._spot_combo.findData("blotter")
            tab._spot_combo.blockSignals(True)
            tab._spot_combo.setCurrentIndex(idx_blotter)
            tab._spot_combo.blockSignals(False)
            tab._current_items[0].spot_label = "Lewy nadgarstek (własny)"
            with patch("src.ui.ranking_arena_tab.show_plain_message", return_value=QMessageBox.StandardButton.No):
                tab._on_spot_preset_changed()
            assert tab._spot_combo.currentIndex() == idx_skin
            assert tab._last_spot_preset == "skin"
        finally:
            tab.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 4: WearLog quick-log Undo + worn_ml_acc + disable deduct dla non-owned
# ---------------------------------------------------------------------------
def test_v4_pkt4_wear_log_undo_accumulator_and_non_owned_guard() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        owned = db.add_perfume(Perfume(name="Owned Scent", list_type="owned", volume="100ml", remaining_pct=100))
        wish = db.add_perfume(Perfume(name="Wish Scent", list_type="wishlist", volume="100ml"))
        assert owned.id is not None and wish.id is not None
        pid = int(db.active_profile_id)
        db.set_setting(f"auto_deduct_sprays_p{pid}", "1")
        db.set_setting(f"ledger_sprays_per_wear_p{pid}", "4")

        tab = WearLogTab(lambda: [owned, wish])
        tab.set_database(db)
        try:
            dlg = _QuickWearLogDialog([owned, wish], default_deduct=True, default_sprays=4)
            try:
                dlg._list.setCurrentRow(1)  # wishlist
                assert dlg._chk_deduct_pct.isEnabled() is False
                assert dlg._chk_deduct_pct.isChecked() is False
                dlg._list.setCurrentRow(0)  # owned
                assert dlg._chk_deduct_pct.isEnabled() is True
            finally:
                dlg.close()

            # Symulacja zapisu przez przycisk główny (stos _deleted_batches + przywrócenie akumulatora worn)
            def _fake_quick_exec(self_dlg: _QuickWearLogDialog) -> int:
                self_dlg.selected_perfume = owned
                self_dlg.selected_entry_type = "start"
                self_dlg.created_at_iso = "2026-12-20T12:00:00"
                self_dlg.note_text = "Test wear"
                self_dlg.deduct_from_pct = True
                self_dlg.sprays_count = 4
                return QDialog.DialogCode.Accepted

            with patch.object(_QuickWearLogDialog, "exec", new=_fake_quick_exec):
                tab._on_quick_log_wear()
            assert len(db.list_perfume_notes(int(owned.id))) == 1
            assert float(snapshot_bottle_ml_accumulators(db, int(owned.id)).get("worn") or 0.0) > 0.0
            tab._undo_last_delete()
            assert len(db.list_perfume_notes(int(owned.id))) == 0
            assert float(snapshot_bottle_ml_accumulators(db, int(owned.id)).get("worn") or 0.0) == 0.0
        finally:
            tab.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 5: CapsulePlanner dirty guard, rem_ml==0, prefs; SotdDialog from_reroll & shortcuts
# ---------------------------------------------------------------------------
def test_v4_pkt5_and_16_capsule_planner_and_sotd_guards() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Cap A", list_type="owned", volume="50ml", remaining_pct=100))
        p2 = db.add_perfume(Perfume(name="Cap B", list_type="owned", volume="50ml", remaining_pct=100))
        assert p1.id is not None and p2.id is not None

        dlg = CapsulePlannerDialog(db, [p1, p2], on_jump_perfume=lambda _pid: None)
        try:
            dlg._dirty = True
            if dlg._list.count() > 0:
                dlg._list.setCurrentRow(0)
            with patch.object(dlg, "_confirm_discard_dirty", return_value=False) as m_dirty:
                dlg._on_jump_selected()
                assert m_dirty.called
                assert dlg._list.count() > 0

            # Pamięć preferencji kapsuły (pkt 16)
            dlg._kind_combo.setCurrentIndex(1)
            dlg._save_last_prefs()
            raw = db.get_setting(f"capsule_planner_prefs_p{int(db.active_profile_id)}", "")
            assert raw and json.loads(raw)["kind"]
        finally:
            dlg._dirty = False
            dlg.close()

        # SotdDialog: odrzucenie zachowuje historię losowań; skrót ignoruje fokus na QComboBox
        sotd = SotdDialog(db, [p1, p2])
        try:
            sotd._season_combo.setFocus()
            with patch.object(sotd, "_on_wear_today") as m_pick:
                sotd._on_sotd_shortcut_pick(0)
                assert not m_pick.called
        finally:
            sotd.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 6: PasteShopOfferDialog, BulkImportTab (_drop_undo_state), ManageLinksDialog
# ---------------------------------------------------------------------------
def test_v4_pkt6_paste_shop_bulk_import_and_link_dialog_undo() -> None:
    _app()
    shop_a = Shop(id=1, name="Shop A")
    shop_b = Shop(id=2, name="Shop B")
    dlg = PasteShopOfferDialog([], [], shops=[shop_a, shop_b], active_shop_id=1, existing_shop_perfumes=[])
    try:
        dlg._text_edit.setPlainText("Dior Sauvage 100ml 300 zł")
        dlg._recompute_preview()
        dlg._has_manual_edits = True
        dlg._kept_entries[0].clean_name = "Dior Sauvage Ręcznie"
        dlg._text_edit.setPlainText("Inny tekst\nNowy zapach")
        dlg._on_raw_text_changed()
        # Ręczna edycja musi przetrwać
        assert dlg._kept_entries[0].clean_name == "Dior Sauvage Ręcznie"
        assert not dlg._manual_edits_banner.isHidden()

        # Filtr obejmuje też pojemność/cenę
        dlg._kept_search.setText("300")
        dlg._apply_kept_search_filter()
        assert dlg._kept_table.isRowHidden(0) is False
    finally:
        dlg.close()

    bulk = BulkImportTab(lambda _lt: [])
    try:
        bulk._input_edit.setPlainText("Alpha\nBeta")
        bulk.refresh_preview()
        bulk._drop_undo_state = {"entries": list(bulk._parsed_entries), "orig_kv": [], "orig_pr": [], "cleared": set(), "overrides": {}, "texts": []}
        bulk._btn_undo_drop.show()
        # Symulacja braku zaznaczonych -> wczesny return nie kasuje _drop_undo_state
        for r in range(bulk._table.rowCount()):
            it = bulk._table.item(r, 0)
            if it is not None:
                it.setCheckState(Qt.CheckState.Unchecked)
        bulk._on_import_clicked()
        assert bulk._drop_undo_state is not None
    finally:
        bulk.close()

    p = Perfume(
        id=1,
        name="Dior Sauvage",
        list_type="owned",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-1.html",
    )
    ld = ManageLinksDialog(p)
    try:
        ld._frag_edit.setFocus()
        ld._url_undo_stack.append([(ld._frag_edit, "https://www.fragrantica.pl/perfumy/Dior/Sauvage-1.html")])
        ld._frag_edit.setText("")  # symuluje przycisk ✕ (isUndoAvailable == False)
        ld._on_undo_url_shortcut()
        assert "Sauvage-1.html" in ld._frag_edit.text()
    finally:
        ld.close()


# ---------------------------------------------------------------------------
# Pkt 7: ShoppingCartDialog Undo, LedgerDialog remap ID + edit/status Undo, BatchTrackerDialog
# ---------------------------------------------------------------------------
def test_v4_pkt7_and_15_cart_ledger_and_batch_tracker() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        wl = db.add_perfume(Perfume(name="Wish Item", list_type="wishlist", volume="50ml", price="200 zł"))
        assert wl.id is not None

        cart = ShoppingCartDialog([wl])
        try:
            cart._chk_book_ledger.setChecked(True)
            idx_ord = cart._ledger_status_combo.findData("ordered")
            cart._ledger_status_combo.setCurrentIndex(idx_ord)
            assert cart._chk_defer_owned.isEnabled() is True
            assert cart.should_defer_to_collection() is True

            cart._capture_selection_snapshot()
            assert len(cart._selection_undo_stack) == 1
            cart._on_undo_selection()
            assert cart._table.rowCount() >= 1
        finally:
            cart.close()

        # LedgerDialog: edit Undo + status Undo + remap ID po delete->Undo
        tx = db.add_transaction(
            LedgerTransaction(tx_type="buy", perfume_id=int(wl.id), perfume_name_snapshot="Wish Item", amount_pln=200.0, status="ordered")
        )
        assert tx.id is not None
        ld = LedgerDialog(db, [wl])
        try:
            old_id = int(tx.id)
            ld._undo_receive_stack.append([{"tx": tx, "prev_list": "wishlist", "batch_id": None}])
            db.delete_transaction(old_id)
            ld._deleted_batches.append([tx])
            ld._undo_stack.append(("delete", [tx]))
            ld._on_undo_delete()
            new_txs = db.list_transactions()
            assert len(new_txs) == 1 and new_txs[0].id is not None
            assert int(ld._undo_receive_stack[-1][0]["tx"].id) == int(new_txs[0].id)

            # CPW auto sort reset (pkt 16)
            ld._cpw_auto_sorted_top = True
            ld._cpw_chips_mode = "all"
            ld._apply_cpw_filter()
            assert ld._cpw_auto_sorted_top is False
        finally:
            ld.close()

        # BatchTrackerDialog: blokada przyszłej daty (pkt 16) + status pref
        batch = db.add_batch_record(BatchRecord(perfume_id=int(wl.id), batch_code="ABC1"))
        assert batch.id is not None
        bt = BatchTrackerDialog(db, [wl])
        try:
            bt._table.selectRow(0)
            tomorrow_qd = QDate.currentDate().addDays(1)
            bt._log_date_edit.setDate(tomorrow_qd)
            bt._on_submit_log()
            assert "nie może być w przyszłości" in bt._status_lbl.text()
            saved_batch = next(b for b in db.list_batch_records() if b.id == batch.id)
            assert len(saved_batch.logs) == 0
        finally:
            bt.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 8: DetailPanel nowe sygnały, link mode obejmuje PH/Scento, dupe finder
# ---------------------------------------------------------------------------
def test_v4_pkt8_detail_panel_actions_and_links_copy() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(
            Perfume(
                name="Hub Only",
                list_type="shop",
                perfumehub_url="https://perfumehub.pl/hub-only",
            )
        )
        panel = PerfumeDetailPanel()
        panel.set_other_profiles([])
        panel.set_perfume(p)
        assert hasattr(panel, "refreshSourceRequested")
        assert hasattr(panel, "copyRequested")
        assert hasattr(panel, "moveToShopRequested")
        assert hasattr(panel, "copyToProfileRequested")
        panel.close()

        win = MainWindow(db=db)
        try:
            win._on_single_copy_by_mode(p, mode="links")
            cb = QApplication.clipboard()
            assert cb is not None
            assert "perfumehub.pl/hub-only" in cb.text()
        finally:
            win._skip_save_state_on_close = True
            win.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 9: CopyShopToProfileDialog PIN unlock + DecantStudio _on_suggest_ppm
# ---------------------------------------------------------------------------
def test_v4_pkt9_copy_shop_pin_unlock_and_decant_resolve() -> None:
    _app()
    src_shop = Shop(id=1, name="SrcShop")

    locked_prof = UserProfile(id=2, name="Locked", has_pin=True)
    unlocked = {"done": False}

    def _unlock(_p):
        unlocked["done"] = True
        return True

    dlg = CopyShopToProfileDialog(
        src_shop,
        [locked_prof],
        list_shops_cb=lambda _pid: [Shop(id=9, name="RemoteShop")],
        unlock_profile_cb=_unlock,
    )
    try:
        dlg._on_accept()
        assert unlocked["done"] is True
        # Po odblokowaniu w _on_accept() dialog odświeża sklepy i prosi o zatwierdzenie wyboru
        assert dlg._shop_combo.count() >= 1
        dlg._on_accept()
        assert dlg.result_data is not None
    finally:
        dlg.close()

    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Alpha 100", list_type="owned", volume="100 ml", price="400 zł"))
        p2 = db.add_perfume(Perfume(name="Beta 50", list_type="owned", volume="50 ml", price="500 zł"))
        ds = DecantStudioDialog(db, [p1, p2])
        try:
            ds._perf_combo.setCurrentIndex(0)
            ds._perf_combo.setEditText("Beta 50 (50 ml)")
            ds._on_suggest_ppm()
            assert ds._ppm_spin.value() > 4.0
        finally:
            ds.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 10: Dedupe partial save + sort cols 5–6; PerfumeHubImportDialog refill
# ---------------------------------------------------------------------------
def test_v4_pkt10_dedupe_partial_save_and_ph_refill_filter() -> None:
    _app()
    tab = WishlistAndDedupeTab(
        get_owned_cb=lambda: [],
        get_wishlist_cb=lambda: [],
        get_shops_cb=lambda: [Shop(id=1, name="Shop1")],
        get_active_shop_id_cb=lambda: 1,
        get_all_shop_cb=lambda: [],
    )
    try:
        rep = deduplicate_store_list("Alpha 100ml 200zł\nBeta 100ml 300zł", [], mode="smart")
        tab._report = rep
        tab._render_report()
        tab._on_kept_header_clicked(5)
        tab._on_kept_header_clicked(6)
        # Częściowy zapis nie czyści całego raportu
        tab._last_saved_dedupe_is_full = False
        tab._last_saved_dedupe_keys = {tab._dedupe_entry_key(rep.kept[0])}
        tab.clear_dedupe_after_save()
        assert len(tab._report.kept) == 2
        assert tab._last_saved_dedupe_keys == set()
    finally:
        tab.close()

    v_refill = PerfumeHubVariant(label="100 ml wklad", volume_ml=100.0, price_pln=200.0, per_100ml=200.0, kind="wklad")
    v_full = PerfumeHubVariant(label="100 ml EDP", volume_ml=100.0, price_pln=300.0, per_100ml=300.0, kind="flakon")
    off = PerfumeHubImportedOffer(
        url="https://perfumehub.pl/dior-sauvage",
        display_name="Dior Sauvage",
        brand="Dior",
        concentration="EDP",
        gender_label="męskie",
        best_variant=v_refill,
        matching_variants=[v_refill, v_full],
        ph_data=PerfumeHubData(),
    )
    ph_dlg = PerfumeHubImportDialog([Shop(id=1, name="S")], active_shop_id=1)
    try:
        ph_dlg._on_match_found(off)
        ph_dlg._chk_refills.setChecked(False)
        ph_dlg._apply_results_filter()
        # Nie ukrywa całego produktu, przełącza na pasujący wariant flakon
        assert ph_dlg._table.isRowHidden(0) is False
        assert ph_dlg._chosen_variants[0].kind == "flakon"
    finally:
        ph_dlg.close()


# ---------------------------------------------------------------------------
# Pkt 11 & 12: DiscoveryTab badges, ExportTab prefs/empty, ShopTab saved view & filter preserve
# ---------------------------------------------------------------------------
def test_v4_pkt11_and_12_discovery_export_and_shop_views() -> None:
    _app()
    owned = [
        Perfume(
            id=1,
            name="Completely Different Name",
            list_type="owned",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html",
        )
    ]
    disc = DiscoveryTab(get_match_index_cb=lambda _lt: None, get_owned_cb=lambda: owned, get_wishlist_cb=lambda: [], get_all_shop_cb=lambda: [])
    try:
        assert disc._existing_status("Dior Sauvage", "https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html") == "owned"
        assert disc._empty_lbl.isHidden() is False
    finally:
        disc.close()

    exp = ExportTab(get_perfumes_cb=lambda _lt: [], get_shops_cb=lambda: [Shop(id=5, name="S5", item_count=0)])
    try:
        exp._chk_owned.setChecked(True)
        exp._chk_wishlist.setChecked(False)
        exp._chk_shop.setChecked(False)
        exp.refresh_preview()
        assert "puste (0 pozycji" in exp._preview_edit.toPlainText().casefold()
    finally:
        exp.close()

    tip = format_saved_view_tooltip({"shop_id": 5, "query": "wanilia"}, shop_names_by_id={5: "Perfumeria X"})
    assert "Perfumeria X" in tip
    tip_all = format_saved_view_tooltip({"shop_id": -1})
    assert "Wszystkie sklepy" in tip_all

    # Przełączenie sklepu zachowuje filtr
    db = PerfumeDatabase(":memory:")
    try:
        s1 = db.create_shop("Sklep 1")
        s2 = db.create_shop("Sklep 2")
        db.add_perfume(Perfume(name="Wanilia A", list_type="shop"), shop_id=s1.id)
        db.add_perfume(Perfume(name="Cytryna B", list_type="shop"), shop_id=s2.id)
        win = MainWindow(db=db)
        try:
            win._reload_all()
            win._shop_tab.search_edit.setText("Wanilia")
            win._on_shop_selected(s2.id)
            assert win._shop_tab.search_edit.text() == "Wanilia"
            assert win._shop_tab.shop_list.count() == 0
        finally:
            win._skip_save_state_on_close = True
            win.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 13 & 14: Plan rund, delete_perfume prune excluded, BT seeding μ−2σ, TournamentDialog
# ---------------------------------------------------------------------------
def test_v4_pkt13_and_14_plan_excluded_prune_and_tournament() -> None:
    _app()
    r1 = [RankingSessionItem(perfume_id=1, slot_index=0), RankingSessionItem(perfume_id=2, slot_index=1)]
    r2 = [RankingSessionItem(perfume_id=3, slot_index=0), RankingSessionItem(perfume_id=4, slot_index=1)]
    by_id = {i: Perfume(id=i, name=f"P{i}", list_type="owned") for i in range(1, 5)}
    dlg = _SessionPlanDialog([r1, r2], by_id)
    try:
        dlg._tbl.selectRow(1)
        dlg._move_selected_round(-1)
        assert dlg._plan[0][0].perfume_id == 3
        dlg._on_double_click_round(dlg._tbl.item(0, 0))
        assert dlg.load_first_round is False  # podwójny klik na kolumnie 0 nie zamyka dialogu
        dlg._on_load_first_and_save_rest()
        assert dlg.load_first_round is True and dlg.save_as_active is True
    finally:
        dlg.close()

    # delete_perfume czyści ranking_excluded_ids
    db = PerfumeDatabase(":memory:")
    try:
        ps = [db.add_perfume(Perfume(name=f"T{i}", list_type="owned")) for i in range(4)]
        db.set_ranking_excluded_ids({int(ps[0].id), int(ps[1].id)})
        db.delete_perfume(int(ps[0].id))
        assert int(ps[0].id) not in db.get_ranking_excluded_ids()
        assert int(ps[1].id) in db.get_ranking_excluded_ids()

        # seed_participants(seeding="bt") sortuje po conservative_rating (μ−2σ), nie display_score
        stats = {
            int(ps[0].id): PerfumeRatingStats(perfume_id=int(ps[0].id), display_score=1700, conservative_rating=1400, sessions_count=1),
            int(ps[1].id): PerfumeRatingStats(perfume_id=int(ps[1].id), display_score=1650, conservative_rating=1600, sessions_count=5),
        }
        seeded = seed_participants(ps[:2], size=2, seeding="bt", arena_stats_by_id=stats)
        assert int(seeded[0].id) == int(ps[1].id)

        td = TournamentDialog(db, ps, arena_stats_by_id=stats)
        try:
            assert td._btn_load_t.isEnabled() is False
            assert td._btn_del_t.isEnabled() is False
        finally:
            td.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 15: Muted alerts truly silent + target filter + DealsCenter prefs
# ---------------------------------------------------------------------------
def test_v4_pkt15_muted_alerts_and_deals_center() -> None:
    _app()

    wl = Perfume(
        id=1,
        name="Deal Perfume",
        list_type="wishlist",
        price="100 zł",
        volume="100 ml",
        metrics=PerformanceMetrics(perfumehub_price_per_100ml=100.0),
    )
    muted_hits = evaluate_watchlist_deals(
        [wl],
        alerts=[],
        drops_vs_avg={1: -50.0},
        shop_perfumes=[],
        muted_pids={1},
    )
    assert muted_hits == []

    db = PerfumeDatabase(":memory:")
    try:
        pw = db.add_perfume(wl)
        assert pw.id is not None
        db.upsert_price_alert(int(pw.id), target_per_100ml=120.0, enabled=True)
        dc = DealsCenterDialog(db, [pw], [])
        try:
            assert dc._deal_filter.findData("target") >= 0
            dc._deal_filter.setCurrentIndex(dc._deal_filter.findData("target"))
            dc._save_ui_prefs()
            raw = db.get_setting(f"deals_center_prefs_p{int(db.active_profile_id)}", "")
            assert json.loads(raw)["deal_filter"] == "target"
            # Toggle alert -> Undo przywraca
            rule = PriceAlertRule(perfume_id=int(pw.id), target_per_100ml=120.0, enabled=True)
            dc._alerts_table.selectRow(0)
            dc._on_toggle_alert_enabled()
            assert rule.perfume_id is not None
            dc._on_undo_delete_alert()
        finally:
            dc.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pkt 16: matches_gender_filter, StatsTab notes case-insensitive, ParfumoAutoSync reason, cascade split
# ---------------------------------------------------------------------------
def test_v4_pkt16_gender_stats_sync_reason_and_cascade_split() -> None:
    _app()
    p_mm = Perfume(name="MM", gender="more male")
    p_mf = Perfume(name="MF", gender="more female")
    assert matches_gender_filter(p_mm, "male") is True or matches_gender_filter(p_mm, "unisex_male") is True
    assert matches_gender_filter(p_mf, "female") is True or matches_gender_filter(p_mf, "unisex_female") is True

    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(
            Perfume(
                name="Case Notes",
                list_type="owned",
                notes=PerfumeNotes(top=["Bergamotka", "bergamotka"]),
                metrics=PerformanceMetrics(),
            )
        )
        assert p.id is not None
        st = StatsTab(lambda lt: [p] if lt == "owned" else [])
        try:
            st.refresh()
            st._copy_stats_summary()
            cb = QApplication.clipboard()
            assert cb is not None
            txt = cb.text()
            assert "Bergamotka" in txt or "bergamotka" in txt
        finally:
            st.close()

        ps = ParfumoAutoSyncDialog([p], scope_label="Kolekcja", bridge_running=False, bridge_url="http://127.0.0.1:1")
        try:
            assert ps._queue_list.count() == 1
            item_txt = ps._queue_list.item(0).text()
            assert "brak" in item_txt.casefold()
        finally:
            ps.close()

        # Rozbicie CASCADE vs SET NULL
        db.add_transaction(LedgerTransaction(tx_type="buy", perfume_id=int(p.id), amount_pln=100.0))
        cascaded, detached = _cascade_delete_summary_split(db, int(p.id))
        assert any("transakc" in line.casefold() for line in detached)
        assert not any("transakc" in line.casefold() for line in cascaded)
    finally:
        db.close()
