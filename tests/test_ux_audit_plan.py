"""Testy regresyjne dla całego 16-punktowego planu ulepszeń UX i logiki."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QTableWidget

from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord
from src.db_transactions_mixin import LedgerTransaction
from src.ledger_analytics import apply_spray_deduction, resolve_sprays_per_wear
from src.models import Accord, CleanedPerfumeEntry, PerformanceMetrics, Perfume, PerfumeNotes
from src.ranking_engine import HeadToHeadRecord, RankingSession, RankingSessionItem
from src.shopping_cart import CartLine, CartSummary, format_order_text
from src.sotd_recommender import recommend_sotd
from src.ui.arena_dialogs import HeadToHeadDialog
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.batch_tracker_dialog import _NumericSortItem as BatchNumericSortItem
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.capsule_planner_dialog import CapsulePlannerDialog
from src.ui.compare_perfumes_dialog import ComparePerfumesDialog
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.deals_center_dialog import _NumericSortItem as DealsNumericSortItem
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.discovery_tab import DiscoveryTab, _DiscoveryNameItem
from src.ui.filter_options import sort_perfumes_by_key
from src.ui.ledger_dialog import LedgerDialog
from src.ui.main_window import MainWindow
from src.ui.quick_jump_dialog import QuickJumpDialog
from src.ui.saved_views import format_saved_view_tooltip, read_profile_pref
from src.ui.shopping_cart_dialog import ShoppingCartDialog
from src.ui.sotd_dialog import SotdDialog
from src.ui.stats_tab import StatsTab
from src.ui.theme import DARK_PALETTE
from src.ui.widgets.notes_timeline import EditNoteEntryDialog, PerfumeNotesTimelineWidget
from src.ui.widgets.wear_calendar import WearCalendarHeatmap
from src.ui.wishlist_tab import WishlistAndDedupeTab
from src.weather_service import CurrentWeather


def _ensure_qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_foundation_helpers_and_persistence() -> None:
    db = PerfumeDatabase(":memory:")
    try:
        pid = db.active_profile_id
        assert resolve_sprays_per_wear(db, pid) == 4
        db.set_setting(f"sotd_sprays_p{pid}", "6")
        assert resolve_sprays_per_wear(db, pid) == 6
        db.set_setting(f"ledger_sprays_per_wear_p{pid}", "7.4")
        assert resolve_sprays_per_wear(db, pid) == 7

        # read_profile_pref z sentinelem: jawnie zapisane "" nie spada do globalnego klucza
        db.set_setting("pref_key", "global_val")
        assert read_profile_pref(db.get_setting, "pref_key", pid, default="d") == "global_val"
        db.set_setting(f"pref_key_p{pid}", "")
        assert read_profile_pref(db.get_setting, "pref_key", pid, default="d") == ""

        # Polskie etykiety w tooltipie zapisanego widoku
        tip = format_saved_view_tooltip({"sort_key": "price_100_asc", "season": "winter", "deals_only": "deals_ph"})
        assert "zł/100ml (rosnąco)" in tip
        assert "Zima" in tip

        # update_user_fields zapisuje ręczne akordy i nuty
        p = db.add_perfume(Perfume(name="Niche Manual", brand="House", list_type="owned"))
        assert p.id is not None
        db.update_user_fields(
            int(p.id),
            accords=[Accord(name="oud", percentage=90.0)],
            notes=PerfumeNotes(top=["bergamotka"], middle=["róża"], base=["oud"]),
        )
        fresh = db.get_perfume(int(p.id))
        assert fresh is not None
        assert [a.name for a in fresh.accords] == ["oud"]
        assert fresh.notes.top == ["bergamotka"]
        assert fresh.notes.base == ["oud"]

        # update_perfume_note przenosi wpis na inny perfum z zachowaniem rekordu pogody
        p2 = db.add_perfume(Perfume(name="Target Scent", brand="House", list_type="owned"))
        assert p2.id is not None
        note = db.add_perfume_note(int(p.id), "Test z pogodą", entry_type="start")
        assert note.id is not None
        db.record_wear_weather(int(note.id), 18.5, humidity_pct=55.0, condition="słonecznie", location_name="Kraków")
        moved = db.update_perfume_note(int(note.id), "Przeniesiony", perfume_id=int(p2.id), clear_session_link=True)
        assert moved is True
        notes_p2 = db.list_perfume_notes(int(p2.id))
        assert any(n.id == note.id and n.content == "Przeniesiony" for n in notes_p2)
        wmap = db.get_wear_weather_map()
        assert int(note.id) in wmap and wmap[int(note.id)].location_name == "Kraków"

        # list_transactions filtruje dokładnie po perfume_id
        db.add_transaction(LedgerTransaction(perfume_id=int(p.id), tx_type="buy", amount_pln=150.0))
        db.add_transaction(LedgerTransaction(perfume_id=int(p2.id), tx_type="buy", amount_pln=300.0))
        only_p2 = db.list_transactions(perfume_id=int(p2.id), tx_type="buy")
        assert len(only_p2) == 1 and only_p2[0].amount_pln == 300.0

        # sort_perfumes_by_key wspiera taste_match
        sorted_taste = sort_perfumes_by_key([p, p2], "taste_match", taste_scores_by_id={int(p.id): 10.0, int(p2.id): 90.0})
        assert [x.id for x in sorted_taste] == [p2.id, p.id]
    finally:
        db.close()


def test_pt9_critical_crashes_fixed() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Alpha", list_type="owned", volume="100ml", remaining_pct=100))
        p2 = db.add_perfume(Perfume(name="Beta", list_type="owned", volume="100ml", remaining_pct=100))
        assert p1.id is not None and p2.id is not None

        # HeadToHeadDialog używa rank_place (brak AttributeError)
        sess = db.create_ranking_session(
            RankingSession(
                status="completed",
                group_size=2,
                items=[
                    RankingSessionItem(perfume_id=int(p1.id), slot_index=0, spot_label="Lewy", rank_place=1),
                    RankingSessionItem(perfume_id=int(p2.id), slot_index=1, spot_label="Prawy", rank_place=2),
                ],
            )
        )
        assert sess.id is not None
        h2h = HeadToHeadDialog(
            "Alpha",
            [HeadToHeadRecord(opponent_id=int(p2.id), wins=1, losses=0, ties=0)],
            {int(p1.id): p1, int(p2.id): p2},
            target_id=int(p1.id),
            sessions=[sess],
        )
        try:
            h2h._sync_rematch_btn()
        finally:
            h2h.deleteLater()

        # DecantStudioDialog._on_suggest_ppm wywołuje list_transactions(perfume_id=...) bez TypeError
        db.add_transaction(
            LedgerTransaction(perfume_id=int(p1.id), tx_type="buy", status="completed", amount_pln=400.0, volume_ml=100.0)
        )
        ddlg = DecantStudioDialog(db, [p1])
        try:
            ddlg._perf_combo.setCurrentIndex(ddlg._perf_combo.findData(int(p1.id)))
            ddlg._on_suggest_ppm()
            assert ddlg._ppm_spin.value() > 0
        finally:
            ddlg.deleteLater()

        # apply_spray_deduction działa spójnie z db i zwraca krotkę (bool, str)
        changed, info = apply_spray_deduction(db, int(p1.id), 4)
        assert isinstance(changed, bool) and isinstance(info, str) and "−0.4 ml" in info
    finally:
        db.close()


def test_pt1_pt2_pt3_pt5_pt10_main_window_flows() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Oud Wood", brand="TF", list_type="owned", user_rating=8.0, volume="100ml"))
        p2 = db.add_perfume(Perfume(name="Aventus", brand="Creed", list_type="owned", user_rating=6.0, volume="100ml"))
        p3 = db.add_perfume(Perfume(name="Sauvage", brand="Dior", list_type="owned", user_rating=7.0, volume="100ml"))
        assert p1.id is not None and p2.id is not None and p3.id is not None

        win = MainWindow(db)
        try:
            # Pkt 1–2: Arena slot swap A <-> B z zachowaniem etykiet stref i cofaniem
            arena = win._ranking_tab
            arena.load_custom_group([int(p1.id), int(p2.id)])
            it0_before = arena._current_items[0]
            it1_before = arena._current_items[1]
            lbl0, lbl1 = it0_before.spot_label, it1_before.spot_label
            id0_before, id1_before = it0_before.perfume_id, it1_before.perfume_id
            arena._swap_slots(0, 1)
            assert arena._current_items[0].perfume_id == id1_before
            assert arena._current_items[1].perfume_id == id0_before
            assert arena._current_items[0].spot_label == lbl0
            assert arena._current_items[1].spot_label == lbl1

            # Pkt 3: set_pending_context czyści widok notatek na czas opóźnienia 65 ms
            pnl = win._detail_panel
            pnl.notes_timeline.set_pending_context(int(p2.id), perfume_title="Aventus")
            assert pnl.notes_timeline._perfume_id == int(p2.id)

            # Pkt 5: zbiorcze tagi dają 1 wpis Undo + cofnięcie user_rating przywraca oceny
            win._collection_list.selectAll()
            assert len(win._collection_list.selected_perfumes()) == 3
            before_undo_len = len(win._undo_stack)
            win._on_batch_update("owned", add_tags=["wiosna", "biuro", "swiezy"])
            assert len(win._undo_stack) == before_undo_len + 1
            win._undo_shortcut_triggered()
            fresh_p1 = db.get_perfume(int(p1.id))
            assert fresh_p1 is not None and "wiosna" not in fresh_p1.user_tags

            win._on_batch_update("owned", user_rating=3.0)
            assert db.get_perfume(int(p1.id)).user_rating == 3.0  # type: ignore[union-attr]
            win._undo_shortcut_triggered()
            assert db.get_perfume(int(p1.id)).user_rating == 8.0  # type: ignore[union-attr]

            # Pkt 10: merge_empty w Sklepie uzupełnia puste pola bez duplikatu
            sh = db.get_or_create_shop("Notino")
            assert sh.id is not None
            sp = db.add_perfume(Perfume(name="Bade'e Al Oud", list_type="shop", shop_id=int(sh.id)))
            assert sp.id is not None
            win._reload_list("shop", preferred_shop_id=int(sh.id))
            win._on_shop_paste_offer(
                [CleanedPerfumeEntry(raw_line="Bade'e Al Oud 100ml 120 zł", clean_name="Bade'e Al Oud", search_query="bade'e al oud", extracted_volume="100ml", extracted_price="120 zł")],
                False,
                False,
                int(sh.id),
                "",
                dup_mode="merge_empty",
            )
            shop_rows = db.list_perfumes("shop", shop_id=int(sh.id))
            assert len(shop_rows) == 1
            assert shop_rows[0].volume == "100ml" and shop_rows[0].price == "120 zł"

            # Pkt 14: QuickJump @mam @notino pokazuje posiadane i sklepowe razem
            qj = QuickJumpDialog([p1, p2, p3, *shop_rows])
            try:
                qj.search_edit.setText("@mam @notino")
                found_ids = {
                    int(qj.list_widget.item(i).data(Qt.ItemDataRole.UserRole)[1].id)
                    for i in range(qj.list_widget.count())
                    if isinstance(qj.list_widget.item(i).data(Qt.ItemDataRole.UserRole), tuple)
                    and qj.list_widget.item(i).data(Qt.ItemDataRole.UserRole)[0] == "perfume"
                }
                assert int(p1.id) in found_ids and int(sp.id) in found_ids
            finally:
                qj.deleteLater()
        finally:
            win.close()
            win.deleteLater()
    finally:
        db.close()


def test_pt4_timeline_and_calendar_bounds() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="One", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Two", list_type="owned"))
        assert p1.id is not None and p2.id is not None
        note = db.add_perfume_note(int(p1.id), "Aplikacja", entry_type="start")
        ed = EditNoteEntryDialog(note, perfume_candidates=[(int(p1.id), "One"), (int(p2.id), "Two")])
        try:
            assert ed._perf_combo is not None
            ed._perf_combo.setCurrentIndex(ed._perf_combo.findData(int(p2.id)))
            ed._on_accept()
            assert ed.edited_perfume_id == int(p2.id)
            assert ed.perfume_changed is True
        finally:
            ed.deleteLater()

        tl = PerfumeNotesTimelineWidget(db)
        try:
            tl.set_context(int(p1.id), perfume_title="One")
            assert tl._perfume_id == int(p1.id)
            tl.set_pending_context(int(p2.id), perfume_title="Two")
            assert tl._selected_note_ids == set()
        finally:
            tl.deleteLater()

        cal = WearCalendarHeatmap()
        try:
            cal.set_activity({}, end_date=date(2026, 5, 10))
            end_before = cal._end_date
            cal.shift_weeks(-5000)
            assert cal._end_date >= date(1970, 1, 1)
            cal.shift_weeks(5000)
            assert cal._end_date == datetime.now(tz=UTC).astimezone().date() or cal._end_date >= end_before
        finally:
            cal.deleteLater()
    finally:
        db.close()


def test_pt6_pt16_bulk_import_and_dedupe_hidden_rows_and_cp1250(tmp_path: Path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p_owned = db.add_perfume(Perfume(name="Dior Homme Intense", list_type="owned"))
        assert p_owned.id is not None
        bi = BulkImportTab(get_existing_cb=lambda _lt: [p_owned])
        try:
            bi._input_edit.setPlainText("Dior Homme Intense 100ml 400 zł\nUnique Scent 50ml 250 zł")
            bi.refresh_preview()
            assert bi._table.columnCount() >= 7  # kolumna 6: zł/100ml
            bi._preview_search.setText("Unique")
            bi._set_all_checked(True)
            assert bi._row_override_checked.get(0) is not True
            bi._on_dup_mode_combo_changed()
            assert bi._row_override_checked == {}
        finally:
            bi.deleteLater()

        wl = WishlistAndDedupeTab(
            get_owned_cb=lambda: [p_owned],
            get_wishlist_cb=lambda: [],
        )
        try:
            # Wczytanie cp1250 w Dedupe
            cp_file = tmp_path / "sklep_cp1250.txt"
            cp_file.write_bytes("Róża i Piżmo 100ml 150 zł\nUnique Łódź 50ml 120 zł".encode("cp1250"))
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(cp_file), "")):
                wl._load_store_file()
            assert "Róża i Piżmo" in wl._store_input.toPlainText()
            wl.run_deduplication()
            wl._kept_search.setText("Łódź")
            entries = wl._current_kept_entries()
            assert len(entries) == 1 and "Łódź" in entries[0].clean_name
        finally:
            wl.deleteLater()
    finally:
        db.close()


def test_pt7_shopping_cart_qty_price_override_and_undo() -> None:
    _ensure_qapp()
    sh = Perfume(id=10, name="Shop Scent", list_type="shop", shop_id=1, price="100 zł", volume="50ml")
    own = Perfume(id=1, name="Owned Similar", list_type="owned", price="200 zł", volume="100ml")
    line = CartLine(perfume=sh, price_pln=100.0, volume_ml=50.0, per_100ml=200.0, price_source="own", qty=2)
    txt = format_order_text(CartSummary(lines=[line], total_pln=200.0, total_ml=100.0, priced_count=1, extra_cost_pln=15.0))
    assert "2×" in txt

    dlg = ShoppingCartDialog([sh], shops=[], owned_perfumes=[own], initial_selected_ids={10})
    try:
        # brak TypeError przy _find_similar_owned (top_k=1)
        _ = dlg._find_similar_owned(sh)
        dlg._qty_map[10] = 2
        dlg._price_overrides[10] = 120.0
        assert dlg.current_price_overrides() == {"10": 120.0}
        eff = dlg._effective_line(sh, 10)
        assert eff.price_pln == 120.0 and eff.qty == 2
        dlg._on_clear_selection()
        assert dlg._selected_ids == set()
        dlg._on_undo_selection()
        assert 10 in dlg._selected_ids
    finally:
        dlg.deleteLater()


def test_pt8_sotd_and_capsule_guards() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Rain Fresh", list_type="owned", volume="100ml", remaining_pct=100))
        p2 = db.add_perfume(Perfume(name="Empty Bottle", list_type="owned", volume="100ml", remaining_pct=0))
        assert p1.id is not None and p2.id is not None

        # Spójny próg deszczu 0.2 mm
        w = CurrentWeather(location_name="Test", temp_c=14.0, humidity_pct=78.0, precipitation_mm=0.2, condition="mżawka")
        assert "deszcz" in w.advisory_text().lower() or "wilg" in w.advisory_text().lower()
        recs = recommend_sotd([p1], weather=w, top_k=1)
        assert len(recs) == 1

        sdlg = SotdDialog(db, [p1, p2])
        try:
            sdlg._toggle_pin(int(p1.id))
            assert int(p1.id) in sdlg._pinned_ids
            sdlg._on_reroll_clicked()
            assert len(sdlg._reroll_history) == 1
        finally:
            sdlg.deleteLater()

        cdlg = CapsulePlannerDialog(db, [p1, p2])
        try:
            cdlg._dirty = True
            with patch("src.ui.capsule_planner_dialog.show_plain_message", return_value=QMessageBox.StandardButton.No):
                cdlg._on_close_clicked()
                assert cdlg.result() == 0
        finally:
            cdlg._dirty = False
            cdlg.deleteLater()
    finally:
        db.close()


def test_pt12_discovery_name_sort_and_dedupe_key() -> None:
    _ensure_qapp()
    a = _DiscoveryNameItem("Zebra")
    a.setData(Qt.ItemDataRole.UserRole + 1, "Zebra")
    b = _DiscoveryNameItem("Alpha")
    b.setData(Qt.ItemDataRole.UserRole + 1, "Alpha")
    tbl = QTableWidget(2, 1)
    tbl.setItem(0, 0, a)
    tbl.setItem(1, 0, b)
    tbl.sortItems(0, Qt.SortOrder.AscendingOrder)
    assert tbl.item(0, 0).data(Qt.ItemDataRole.UserRole + 1) == "Alpha"  # type: ignore[union-attr]

    dt = DiscoveryTab(get_setting_cb=lambda _k, d="": d, set_setting_cb=lambda _k, _v: None)
    try:
        assert dt._post_min_dna_spin is not None
        dt._status_label.setText("Done")
        dt.clear_results()
        assert "Gotowy do odkrywania" in dt._status_label.text()
    finally:
        dt.deleteLater()


def test_pt14_stats_and_compare() -> None:
    _ensure_qapp()
    p1 = Perfume(
        id=1,
        name="Own Priced",
        list_type="owned",
        price="300 zł",
        volume="100ml",
        user_rating=9.5,
        metrics=PerformanceMetrics(seasons={"winter": 80, "summer": 55}),
    )
    p2 = Perfume(
        id=2,
        name="No Rating",
        list_type="owned",
        volume="100ml",
        metrics=PerformanceMetrics(fragrantica_rating=4.9, perfumehub_price_pln=250.0, perfumehub_volume_ml=100.0),
    )
    st = StatsTab(get_perfumes_cb=lambda lt: [p1, p2] if lt == "owned" else [])
    try:
        st._chk_exclude_empty.setChecked(True)
        st._chk_bottles_only.setChecked(True)
        assert st.active_collection_filter_flags() == (True, True)
    finally:
        st.deleteLater()

    cmp = ComparePerfumesDialog([p1, p2], palette=DARK_PALETTE)
    try:
        labels = [lbl for lbl, _vals in cmp._rows_for_export]
        assert any("Moja ocena" in lbl for lbl in labels)
        assert any("społeczności" in lbl.lower() for lbl in labels)
    finally:
        cmp.deleteLater()


def test_pt15_pt16_decant_ledger_deals_and_batch_tracker() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Big 500", list_type="owned", volume="500ml", remaining_pct=100))
        assert p.id is not None

        # DecantStudio: odjęcie 2 ml z 500 ml trafia do akumulatora (nie ginie)
        ds = DecantStudioDialog(db, [p])
        try:
            warn = ds._adjust_bottle_ml(int(p.id), -2.0)
            assert warn == ""
            acc_key = f"decant_ml_acc_p{int(db.active_profile_id)}_{int(p.id)}"
            assert abs(float(db.get_setting(acc_key, "0")) - (-2.0)) < 0.01
            fresh_p = db.get_perfume(int(p.id))
            assert fresh_p is not None and fresh_p.remaining_pct == 100
            ds._adjust_bottle_ml(int(p.id), -1.0)
            assert p.remaining_pct == 99
            # Revert shipped wymaga potwierdzenia
            off = db.upsert_decant_offer(int(p.id), price_per_ml=5.0, keep_ml=10.0)
            assert off.id is not None
            res = db.add_decant_reservation(int(off.id), "Jan", 5.0, status="shipped")
            ds._refresh()
            for r in range(ds._res_tbl.rowCount()):
                it = ds._res_tbl.item(r, 0)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == int(res.id):
                    ds._res_tbl.selectRow(r)
                    break
            with patch("src.ui.decant_studio_dialog.show_plain_message", return_value=QMessageBox.StandardButton.No):
                ds._on_revert_shipped()
            assert db.list_decant_reservations()[0].status == "shipped"
        finally:
            ds.deleteLater()

        # LedgerDialog: custom typed name, odrzucenie 0 zł dla zakupu, preserve created_at, Summary MD
        tx = db.add_transaction(
            LedgerTransaction(perfume_id=int(p.id), tx_type="buy", status="completed", amount_pln=300.0, tx_date="2025-05-10")
        )
        orig_created = tx.created_at
        ld = LedgerDialog(db, [p])
        try:
            ld._perf_combo.setEditText("Własna Nazwa Niszowa")
            built = ld._build_tx_from_form()
            assert built.perfume_name_snapshot == "Własna Nazwa Niszowa"
            ld._amt_spin.setValue(0.0)
            with patch("src.ui.ledger_dialog.show_plain_message") as mock_msg:
                ld._on_submit_form()
                assert mock_msg.called
            ld._tabs.setCurrentIndex(2)
            md = ld._build_markdown_report()
            assert "Podsumowanie miesięczne" in md and "Podsumowanie per sklep" in md
            assert "Cost-Per-Wear" not in md
            assert db.delete_transaction(int(tx.id))
            restored = db.add_transaction(tx, preserve_created_at=True)
            assert restored.created_at == orig_created
        finally:
            ld.deleteLater()

        # DealsCenterDialog: None na końcu w obu kierunkach + Undo usunięcia alertu
        db.upsert_price_alert(int(p.id), target_per_100ml=250.0, min_drop_pct=15.0, enabled=True)
        deals = DealsCenterDialog(db, [p])
        try:
            t = QTableWidget(2, 1)
            t.setSortingEnabled(True)
            t.setItem(0, 0, DealsNumericSortItem("—", None))
            t.setItem(1, 0, DealsNumericSortItem("100 zł", 100.0))
            t.sortItems(0, Qt.SortOrder.DescendingOrder)
            assert t.item(0, 0).text() == "100 zł"  # type: ignore[union-attr]
            t.sortItems(0, Qt.SortOrder.AscendingOrder)
            assert t.item(0, 0).text() == "100 zł"  # type: ignore[union-attr]

            deals._alerts_table.selectRow(0)
            deals._on_delete_alert_from_tab(confirm=False)
            assert db.list_price_alerts() == []
            deals._on_undo_delete_alert()
            assert len(db.list_price_alerts()) == 1
        finally:
            deals.deleteLater()

        # BatchTrackerDialog: osierocony batch w [archiwum] + None zawsze na dole + przyszła data
        ghost_id = db.add_perfume(Perfume(name="Ghost", list_type="owned")).id
        assert ghost_id is not None
        db.add_batch_record(BatchRecord(perfume_id=int(ghost_id), batch_code="X123", opened_date="2024-01-01"))
        bt = BatchTrackerDialog(db, [p])
        try:
            bt_tbl = QTableWidget(2, 1)
            bt_tbl.setSortingEnabled(True)
            bt_tbl.setItem(0, 0, BatchNumericSortItem("—", None))
            bt_tbl.setItem(1, 0, BatchNumericSortItem("12 mies.", 12.0))
            bt_tbl.sortItems(0, Qt.SortOrder.DescendingOrder)
            assert bt_tbl.item(0, 0).text() == "12 mies."  # type: ignore[union-attr]
            bt._table.selectRow(0)
            bt._on_edit_selected_batch()
            assert "[archiwum]" in bt._perf_combo.currentText()
            bt._code_edit.setText("TEST")
            bt._chk_open.setChecked(False)
            bt._chk_prod.setChecked(False)
            future_dt = datetime.now(tz=UTC).astimezone().date() + timedelta(days=365)
            with patch("src.ui.batch_tracker_dialog.decode_batch_code_hint") as mock_dec:
                mock_dec.return_value = type(
                    "Dec",
                    (),
                    {"produced_date": future_dt, "manufacturer": "X", "confidence": "high", "pattern_label": "fmt", "note": ""},
                )()
                bt._on_decode_batch_clicked()
                assert "przyszłości" in bt._status_lbl.text()
        finally:
            bt.deleteLater()
    finally:
        db.close()
