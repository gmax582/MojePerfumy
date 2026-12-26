"""Testy regresji dla 16-punktowego planu ulepszeń UX i niezawodności (v2)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from src.backup_merge import plan_backup_import
from src.batch_tracker import evaluate_batch_health
from src.capsule_planner import _available_ml
from src.collection_filter import matches_parsed_query
from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord
from src.decant_studio import OfferAvailability, format_stragan_listing
from src.deduplicator import PerfumeMatchIndex, deduplicate_store_list
from src.discovery import DiscoveryResult
from src.exporter import ALL_JSON_EXPORT_FIELDS, export_json, import_from_json_archive
from src.ledger_analytics import (
    clear_bottle_ml_accumulators,
    restore_bottle_ml_accumulators,
    sync_sprays_per_wear,
)
from src.models import Accord, Perfume, PerfumeNoteEntry, parse_bottle_ml_state
from src.name_cleaner import clean_perfume_line
from src.perfumehub_importer import PerfumeHubVariant, _item_kind_for_variant
from src.ranking_engine import RankingSession, RankingSessionItem
from src.text_utils import sanitize_csv_cell
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.capsule_planner_dialog import CapsulePlannerDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.discovery_tab import DiscoveryTab
from src.ui.health_auditor_dialog import HealthAuditorDialog, _SeveritySortItem
from src.ui.main_window import MainWindow
from src.ui.tournament_dialog import TournamentDialog
from src.ui.undo_controller import UndoController
from src.ui.widgets.notes_timeline import EditNoteEntryDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_v2_word_boundary_exclude_and_sanitize_csv_cell() -> None:
    assert matches_parsed_query("cloud powder vanilla", "-oud") is True
    assert matches_parsed_query("dark oud smoke", "-oud") is False
    for dangerous in ("=SUM(A1)", "+1+1", "-2+3", "@cmd"):
        san = sanitize_csv_cell(dangerous)
        assert san.startswith("'"), f"Expected leading apostrophe for {dangerous!r}, got {san!r}"
    assert sanitize_csv_cell("Creed Aventus") == "Creed Aventus"


def test_v2_undo_move_preserves_remaining_pct() -> None:
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Half Bottle", list_type="owned", volume="100ml", remaining_pct=35))
        assert p.id is not None
        db.move_to_list(int(p.id), "wishlist")
        assert db.get_perfume(int(p.id)).remaining_pct is None
        uc = UndoController()
        restored = uc.undo_move(
            db,
            [(int(p.id), "owned", None, 0, 35)],
            "wishlist",
            lambda _lt: None,
        )
        assert restored == 1
        after = db.get_perfume(int(p.id))
        assert after.list_type == "owned"
        assert after.remaining_pct == 35
    finally:
        db.close()


def test_v2_ctrl_z_routing_dedupe_wear_log_and_notes_timeline() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    win = MainWindow(db=db)
    try:
        # 1. Dedupe subtab
        win._switch_page(2)
        win._wishlist_tab._subtabs.setCurrentIndex(0)
        called: list[str] = []
        win._wishlist_tab._dedupe_undo_stack.append(("dummy", win._wishlist_tab._report, set()))  # type: ignore[arg-type]
        with patch.object(win._wishlist_tab, "_on_dedupe_undo_shortcut", side_effect=lambda: called.append("dedupe")):
            win._undo_shortcut_triggered()
        assert called == ["dedupe"]
        win._wishlist_tab._dedupe_undo_stack.clear()

        # 2. WearLog subtab
        win._switch_page(4)
        win._stats_tab.show_wear_log_subtab()
        win._stats_tab.wear_log_tab._deleted_batches.append([])
        with patch.object(win._stats_tab.wear_log_tab, "_undo_last_delete_guarded", side_effect=lambda: called.append("wear")):
            win._undo_shortcut_triggered()
        assert called == ["dedupe", "wear"]
        win._stats_tab.wear_log_tab._deleted_batches.clear()

        # 3. Active notes timeline focus
        win._switch_page(0)
        p = db.add_perfume(Perfume(name="Focus Test", list_type="owned"))
        win._reload_all()
        tl = win._collection_tab.detail_panel.notes_timeline
        tl.set_pending_context(int(p.id))
        tl._deleted_notes_stack.append(("dummy", None))
        with (
            patch("src.ui.main_window.QApplication.focusWidget", return_value=tl),
            patch.object(tl, "_on_undo_shortcut", side_effect=lambda: called.append("timeline")),
        ):
            win._undo_shortcut_triggered()
        assert called == ["dedupe", "wear", "timeline"]
    finally:
        win.close()


def test_v2_wishlist_taste_match_and_replace_shop_offer_undo() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    win = MainWindow(db=db)
    try:
        db.add_perfume(
            Perfume(
                name="Owned Oud",
                list_type="owned",
                accords=[Accord(name="oud", percentage=90.0), Accord(name="woody", percentage=60.0)],
            )
        )
        db.add_perfume(
            Perfume(
                name="Wish Alpha",
                list_type="wishlist",
                accords=[Accord(name="oud", percentage=80.0)],
            )
        )
        db.add_perfume(
            Perfume(
                name="Wish Beta",
                list_type="wishlist",
                accords=[Accord(name="citrus", percentage=80.0)],
            )
        )
        shop = db.create_shop("ShopA")
        db.add_perfume(Perfume(name="Old One", list_type="shop", shop_id=shop.id), shop_id=shop.id)
        db.add_perfume(Perfume(name="Old Two", list_type="shop", shop_id=shop.id), shop_id=shop.id)
        win._reload_all()

        # taste_match on filtered wishlist (no AttributeError on Accord.weight)
        wl = win._wishlist_tab
        wl._wl_search_edit.setText("Wish")
        wl._wl_view_sort_key = "taste_match"
        wl._apply_wishlist_filter()
        assert len(wl._wl_last_shown) == 2
        assert wl._wl_last_shown[0].name == "Wish Alpha"

        # Atomic replace_shop_offer undo
        entries = [clean_perfume_line(x) for x in ("New 1", "New 2", "New 3")]
        clean_entries = [e for e in entries if e is not None]
        assert win._on_shop_paste_offer(clean_entries, True, False, shop.id) is True
        assert {p.name for p in db.list_perfumes("shop", shop_id=shop.id)} == {"New 1", "New 2", "New 3"}
        top_undo = win._undo.stack[-1]
        assert top_undo["kind"] == "replace_shop_offer"
        win._undo_specific_entry(top_undo)
        assert {p.name for p in db.list_perfumes("shop", shop_id=shop.id)} == {"Old One", "Old Two"}
    finally:
        win.close()


def test_v2_merge_empty_in_batch_dedup_and_snapshot_preservation() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    win = MainWindow(db=db)
    try:
        ex = db.add_perfume(Perfume(name="Dior Sauvage", list_type="owned"))
        win._reload_all()
        with patch.object(win._bulk_tab, "duplicate_mode", return_value="merge_empty"):
            entries = [
                clean_perfume_line("Dior Sauvage 100ml"),
                clean_perfume_line("Dior Sauvage 350 zł"),
                clean_perfume_line("Brand New Scent 50ml"),
                clean_perfume_line("Brand New Scent 200 zł"),
            ]
            win._on_bulk_import([e for e in entries if e is not None], "owned", False)
        owned_now = db.list_perfumes("owned")
        assert len(owned_now) == 2
        ex_after = db.get_perfume(int(ex.id))
        assert ex_after.volume == "100ml"
        assert ex_after.price == "350 zł"
        new_item = next(p for p in owned_now if p.id != ex.id)
        assert new_item.volume == "50ml"
        assert new_item.price == "200 zł"

        # Cofnięcie usuwa nową pozycję i przywraca oba puste pola w istniejącej
        win._undo_specific_entry(win._undo.stack[-1])
        ex_reverted = db.get_perfume(int(ex.id))
        assert len(db.list_perfumes("owned")) == 1
        assert ex_reverted.volume == ""
        assert ex_reverted.price == ""
    finally:
        win.close()


def test_v2_perfumehub_refill_kind_and_dedupe_shop_match_source() -> None:
    v_ref = PerfumeHubVariant(label="wkład 100 ml", volume_ml=100.0, price_pln=300.0, per_100ml=300.0, kind="wkład", url="/r")
    assert _item_kind_for_variant(v_ref) == "Wkład"
    v_en = PerfumeHubVariant(label="refill 100 ml", volume_ml=100.0, price_pln=300.0, per_100ml=300.0, kind="refill", url="/r2")
    assert _item_kind_for_variant(v_en) == "Wkład"

    rep = deduplicate_store_list(
        "Creed Aventus 100ml - 900 zł",
        owned_perfumes=[],
        wishlist_perfumes=[],
        target_shop_perfumes=[Perfume(id=1, name="Creed Aventus", list_type="shop", shop_id=1)],
    )
    assert rep.removed
    assert rep.removed[0].match_source == "shop"


def test_v2_discovery_multi_shop_and_exclude_accords_logic() -> None:
    _app()
    empty_idx = PerfumeMatchIndex([])
    tab = DiscoveryTab(get_match_index_cb=lambda _lt: empty_idx)
    try:
        tab._allow_multi_shop_readd = True
        r = DiscoveryResult(
            brand="Creed",
            official_name="Aventus",
            display_name="Creed Aventus",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Creed/Aventus-9828.html",
        )
        tab.append_result(r)
        tab._table.selectRow(0)
        emitted: list[str] = []
        tab.addResultsRequested.connect(lambda _items, lt: emitted.append(lt))
        tab._emit_add_selected("shop")
        tab._emit_add_selected("shop")
        assert emitted == ["shop", "shop"]
        assert tab._table.item(0, 0).text().startswith("✓ ")
    finally:
        tab.close()


def test_v2_tournament_non_power_of_two_participants() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        perfs = [db.add_perfume(Perfume(name=f"P{i}", list_type="owned")) for i in range(12)]
        for count in (6, 7, 12):
            dlg = TournamentDialog(db, perfs[:count])
            try:
                idx16 = dlg._size_combo.findData(16)
                dlg._size_combo.setCurrentIndex(idx16)
                dlg._on_create_tournament()
                assert dlg._active is not None
                expected_bracket = 1 << (count - 1).bit_length()
                assert dlg._active.size == expected_bracket
            finally:
                dlg.close()
    finally:
        db.close()


def test_v2_capsule_available_ml_dirty_and_duplicate_update() -> None:
    _app()
    p_part = Perfume(name="Partial", list_type="owned", volume="30/100ml", remaining_pct=10)
    expected = parse_bottle_ml_state(p_part.volume, p_part.remaining_pct)[0]
    assert _available_ml(p_part) == expected

    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Alpha", list_type="owned", volume="50ml"))
        p2 = db.add_perfume(Perfume(name="Beta", list_type="owned", volume="50ml"))
        dlg = CapsulePlannerDialog(db, [p1, p2])
        try:
            dlg._name_edit.setText("Cap One")
            dlg._save_capsule()
            dlg._name_edit.setText("Cap Two")
            dlg._save_capsule()
            # Usunięcie i cofnięcie czyści _dirty
            dlg._dirty = False
            dlg._dirty_from_non_undo = False
            dlg._list.selectAll()
            dlg._on_remove_selected_pick()
            assert dlg._dirty is True
            dlg._on_undo_remove_pick()
            assert dlg._dirty is False
            # Aktualizacja z duplikatem nazwy jest blokowana
            dlg._name_edit.setText("Cap One")
            with patch("src.ui.capsule_planner_dialog.show_plain_message") as mock_msg:
                dlg._update_loaded_capsule()
                mock_msg.assert_called_once()
        finally:
            dlg.close()
    finally:
        db.close()


def test_v2_bottle_ml_accumulators_and_sprays_sync() -> None:
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Acc Bottle", list_type="owned", volume="100ml", remaining_pct=80))
        pid = int(p.id)
        db.set_setting(f"worn_ml_acc_p{db.active_profile_id}", f'{{"{pid}": 0.45}}')
        db.set_setting(f"decant_ml_acc_p{db.active_profile_id}_{pid}", "0.30")
        snap = clear_bottle_ml_accumulators(db, pid)
        assert db.get_setting(f"decant_ml_acc_p{db.active_profile_id}_{pid}", "") == ""
        restore_bottle_ml_accumulators(db, pid, snap)
        assert db.get_setting(f"decant_ml_acc_p{db.active_profile_id}_{pid}", "") == "0.30"
        sync_sprays_per_wear(db, 6.5, db.active_profile_id)
        assert db.get_setting(f"ledger_sprays_per_wear_p{db.active_profile_id}") == "6.5"
        assert db.get_setting(f"sotd_sprays_p{db.active_profile_id}") == "6"
    finally:
        db.close()


def test_v2_wear_weather_json_roundtrip(tmp_path) -> None:
    db1 = PerfumeDatabase(":memory:")
    db2 = PerfumeDatabase(":memory:")
    try:
        p = db1.add_perfume(Perfume(name="Weather Scent", list_type="owned"))
        note = db1.add_perfume_note(int(p.id), "Test start", entry_type="start")
        db1.record_wear_weather(int(note.id), 21.5, humidity_pct=55.0, condition="Słonecznie", location_name="Kraków")
        payload = export_json(
            [p],
            fields=ALL_JSON_EXPORT_FIELDS,
            perfume_notes=[note],
            wear_weather_by_note_id=db1.get_wear_weather_map(),
        )
        out = tmp_path / "full_weather.json"
        out.write_text(payload, encoding="utf-8")
        perfs, _prof, raw_sess, raw_notes, raw_shops = import_from_json_archive(out)
        plan = plan_backup_import(perfs, [], [])
        db2.apply_full_backup_import(plan, raw_sessions=raw_sess, raw_notes=raw_notes, shops_meta=raw_shops)
        wmap = db2.get_wear_weather_map()
        assert len(wmap) == 1
        snap = next(iter(wmap.values()))
        assert snap.temp_c == 21.5
        assert snap.humidity_pct == 55.0
        assert snap.location_name == "Kraków"
    finally:
        db1.close()
        db2.close()


def test_v2_stats_tab_unified_arena_universe() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    win = MainWindow(db=db)
    try:
        o = db.add_perfume(Perfume(name="Owned One", list_type="owned"))
        w = db.add_perfume(Perfume(name="Wish Champ", list_type="wishlist"))
        db.create_ranking_session(
            RankingSession(
                status="completed",
                group_size=2,
                items=[
                    RankingSessionItem(perfume_id=int(w.id), slot_index=0, rank_place=1),
                    RankingSessionItem(perfume_id=int(o.id), slot_index=1, rank_place=2),
                ],
            )
        )
        win._reload_all()
        unified = win._compute_unified_arena_stats_map()
        win._stats_tab._refresh_arena_summary(win._owned_cache, owned_raw=win._owned_cache)
        top_line = win._stats_tab._last_arena_top_lines[0]
        assert "Wish Champ" in top_line
        assert str(unified[int(w.id)].display_score) in top_line
    finally:
        win.close()


def test_v2_decant_studio_fractional_size_and_open_filter() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Decant Frac", list_type="owned", volume="100ml", remaining_pct=100))
        off = db.upsert_decant_offer(int(p.id), price_per_ml=5.0, keep_ml=0.0, active=True)
        txt = format_stragan_listing([OfferAvailability(offer=off, perfume=p, current_ml=100.0, keep_ml=0.0, reserved_ml=0.0, available_ml=100.0)], sizes_ml=(2.5, 5))
        assert "2.5ml" in txt
        db.add_decant_reservation(int(off.id), "Alice", 5.0, status="reserved")
        db.add_decant_reservation(int(off.id), "Bob", 5.0, status="shipped")
        dlg = DecantStudioDialog(db, [p])
        try:
            idx_open = dlg._res_status_flt.findData("open")
            dlg._res_status_flt.setCurrentIndex(idx_open)
            buyers = [dlg._res_tbl.item(r, 0).text() for r in range(dlg._res_tbl.rowCount())]
            assert buyers == ["Alice"]
        finally:
            dlg.close()
    finally:
        db.close()


def test_v2_edit_note_entry_dialog_validation() -> None:
    _app()
    p1 = Perfume(id=1, name="Dior Sauvage", list_type="owned")
    p2 = Perfume(id=2, name="Creed Aventus", list_type="owned")
    ent = PerfumeNoteEntry(id=10, perfume_id=1, entry_type="note", content="Test note", created_at="2026-01-01T10:00:00")
    dlg = EditNoteEntryDialog(ent, perfume_candidates=[(1, p1.display_title), (2, p2.display_title)])
    try:
        dlg._perf_combo.setEditText("Nieistniejący Zapach")
        dlg._on_accept()
        assert dlg.result() != 1
        assert dlg._validation_lbl.isHidden() is False
        dlg._perf_combo.setEditText(dlg._perf_combo.itemText(1))
        dlg._on_accept()
        assert dlg.edited_perfume_id == 2
    finally:
        dlg.close()


def test_v2_batch_tracker_future_date_and_auditor_severity_sort() -> None:
    _app()
    fresh_p = Perfume(id=1, name="Citrus Fresh", list_type="owned", accords=[Accord(name="citrus", percentage=90.0)])
    old_prod = (datetime.now(tz=UTC).date() - timedelta(days=40 * 31)).isoformat()
    b_unopened = BatchRecord(id=1, perfume_id=1, batch_code="X1", produced_date=old_prod, opened_date="", status="ready")
    hs = evaluate_batch_health(b_unopened, fresh_p, pao_fresh_months=36, pao_other_months=60)
    assert "36 mies." in hs.age_warning

    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Batch Bottle", list_type="owned"))
        bt = BatchTrackerDialog(db, [p])
        try:
            bt._chk_prod.setChecked(True)
            bt._prod_date.setDate(QDate.currentDate().addDays(5))
            bt._on_submit_batch(confirm=False)
            assert "przyszłości" in bt._status_lbl.text().lower()
            assert db.list_batch_records() == []
        finally:
            bt.close()

        items = [
            _SeveritySortItem("Niska", 2),
            _SeveritySortItem("Wysoka", 0),
            _SeveritySortItem("Średnia", 1),
        ]
        assert [it.text() for it in sorted(items)] == ["Wysoka", "Średnia", "Niska"]
        assert HealthAuditorDialog is not None
    finally:
        db.close()
