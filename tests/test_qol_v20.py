"""Testy regresyjne dla pakietu 16 ulepszeń UX/QoL (v20)."""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog

from src.batch_tracker import decode_batch_code_hint
from src.collection_auditor import run_collection_health_audit
from src.collection_filter import filter_perfumes
from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord
from src.db_transactions_mixin import LedgerTransaction
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.pricing import detect_price_history_outliers
from src.ranking_engine import PerfumeRatingStats
from src.tournament_engine import seed_participants
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.capsule_planner_dialog import CapsulePlannerDialog
from src.ui.collection_tab import CollectionTab
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.filter_options import sort_perfumes_by_key
from src.ui.health_auditor_dialog import HealthAuditorDialog
from src.ui.ledger_dialog import LedgerDialog
from src.ui.perfume_actions import build_perfume_context_menu
from src.ui.price_history_dialog import PriceHistoryDialog
from src.ui.quick_jump_dialog import QuickJumpDialog
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.shelf_gallery_dialog import ShelfGalleryDialog
from src.ui.shop_tab import ShopTab
from src.ui.sotd_dialog import SotdDialog
from src.ui.taste_map_dialog import TasteMapDialog
from src.ui.tournament_dialog import TournamentDialog
from src.ui.wear_log_tab import WearLogTab
from src.ui.widgets import DraggablePerfumeList
from src.ui.widgets.perfume_list import PERFUME_DATA_ROLE
from src.ui.wishlist_tab import WishlistAndDedupeTab


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def _make_stat(pid: int, rank_idx: int, score: int, rating: float, sessions: int = 3) -> PerfumeRatingStats:
    return PerfumeRatingStats(
        perfume_id=pid,
        mu=rating,
        sigma=1.0,
        conservative_rating=rating - 1.0,
        display_score=score,
        confidence_pct=70,
        sessions_count=sessions,
        wins_1st=sessions,
        podiums_top2=sessions,
        winrate_pct=100.0,
        rank_index=rank_idx,
    )


def test_qol1_sort_by_arena_in_filtered_collection_and_views() -> None:
    _ensure_qapp()
    p1 = Perfume(id=1, name="Alpha", list_type="owned", rank_position=0, metrics=PerformanceMetrics(seasons={"winter": 80.0}))
    p2 = Perfume(id=2, name="Beta", list_type="owned", rank_position=1, metrics=PerformanceMetrics(seasons={"winter": 85.0}))
    p3 = Perfume(id=3, name="Gamma", list_type="owned", rank_position=2, metrics=PerformanceMetrics(seasons={"winter": 75.0}))
    stats = {
        2: _make_stat(2, 1, 1850, 8.5),
        1: _make_stat(1, 2, 1600, 6.5),
    }
    ordered = sort_perfumes_by_key([p1, p2, p3], "arena", arena_stats_by_id=stats)
    assert [p.id for p in ordered] == [2, 1, 3]

    tab = CollectionTab()
    tab.set_arena_stats(stats)
    tab.load_collection([p1, p2, p3], haystack_cache={})
    tab.apply_quick_filter(season="winter", sort_key="arena")
    shown = [tab.collection_list.item(i).data(PERFUME_DATA_ROLE).id for i in range(tab.collection_list.count())]
    assert shown == [2, 1, 3]
    arena_idx = tab._sort_combo.findData("arena")
    assert arena_idx >= 0
    assert tab._sort_combo.model().item(arena_idx).isEnabled()
    assert tab._current_filter_config()["sort_key"] == "arena"


def test_qol2_filters_in_arena_wishlist_and_shop() -> None:
    _ensure_qapp()
    p_in = Perfume(id=1, name="Tested", list_type="owned")
    p_out = Perfume(id=2, name="Untested", list_type="owned")
    assert [p.id for p in filter_perfumes([p_in, p_out], status_f="in_arena", arena_tested_ids={1})] == [1]
    assert [p.id for p in filter_perfumes([p_in, p_out], status_f="not_in_arena", arena_tested_ids={1})] == [2]

    ct = CollectionTab()
    assert ct.status_filter.findData("in_arena") >= 0

    wt = WishlistAndDedupeTab(get_owned_cb=lambda: [], get_wishlist_cb=lambda: [])
    assert wt._wl_tier_filter.findData("__none__") >= 0
    for code in ("rated", "no_price", "no_image"):
        assert wt._wl_status_filter.findData(code) >= 0

    st = ShopTab(get_owned_cb=lambda: [], get_wishlist_cb=lambda: [])
    assert st.status_filter.findData("no_price") >= 0
    assert st.status_filter.findData("no_image") >= 0
    p_np = Perfume(id=10, name="NoPrice", list_type="shop", price="")
    p_pr = Perfume(id=11, name="HasPrice", list_type="shop", price="250 zł", volume="100ml")
    st._all_shop = [p_np, p_pr]
    st.status_filter.setCurrentIndex(st.status_filter.findData("no_price"))
    st.apply_filter()
    assert [p.id for p in st._last_shown] == [10]


def test_qol3_and_qol4_detail_panel_buttons_and_context_menu(tmp_path: Path) -> None:
    _ensure_qapp()
    panel = PerfumeDetailPanel()
    emitted_cart: list[int] = []
    emitted_alert: list[int] = []
    panel.addToCartRequested.connect(lambda p: emitted_cart.append(int(p.id)))
    panel.priceAlertRequested.connect(lambda p: emitted_alert.append(int(p.id)))

    wl_p = Perfume(id=7, name="Wish One", list_type="wishlist")
    panel.set_perfume(wl_p)
    assert not panel._btn_quick_wear.isHidden()
    assert not panel._btn_send_arena.isHidden()
    assert not panel._btn_add_cart.isHidden()
    assert not panel._btn_price_alert.isHidden()
    panel._btn_add_cart.click()
    panel._btn_price_alert.click()
    assert emitted_cart == [7]
    assert emitted_alert == [7]

    shop_p = Perfume(id=8, name="Shop One", list_type="shop")
    panel.set_perfume(shop_p)
    assert not panel._btn_add_cart.isHidden()
    assert panel._btn_price_alert.isHidden()

    db = PerfumeDatabase(tmp_path / "ctx.db")
    try:
        own_p = db.add_perfume(Perfume(name="Owned One", list_type="owned"))
        lw = DraggablePerfumeList()
        menu = build_perfume_context_menu(
            lw,
            db=db,
            current_profile_id=db.active_profile_id,
            perfume=own_p,
            list_type="owned",
            target_list=lw,
            palette=panel._palette,
            on_manage_links=lambda _p: None,
            on_refresh=lambda _p: None,
            on_move_list=lambda _p: None,
            on_delete=lambda _p: None,
            show_toast=lambda _m: None,
            on_open_price_alert=lambda _p: None,
            on_open_batch_tracker=lambda _p: None,
        )
        labels = [a.text() for a in menu.actions()]
        assert any("alert cenowy" in x.casefold() for x in labels)
        assert any("maceracja" in x.casefold() for x in labels)
    finally:
        db.close()


def test_qol4_initial_perfume_id_in_deals_batch_and_decant(tmp_path: Path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(tmp_path / "init_pid.db")
    try:
        p1 = db.add_perfume(Perfume(name="First", list_type="owned", volume="100ml"))
        p2 = db.add_perfume(Perfume(name="Second", list_type="owned", volume="100ml"))
        assert p1.id is not None and p2.id is not None
        db.upsert_price_alert(int(p2.id), target_per_100ml=180.0, min_drop_pct=15.0, enabled=True)
        deals = DealsCenterDialog(db, [p1, p2], initial_perfume_id=int(p2.id))
        assert deals._editing_alert_pid == int(p2.id)
        assert deals._target_spin.value() == 180.0

        db.add_batch_record(BatchRecord(perfume_id=int(p2.id), batch_code="3A01", status="resting"))
        bd = BatchTrackerDialog(db, [p1, p2], initial_perfume_id=int(p2.id))
        assert bd._perf_combo.currentData() == int(p2.id)
        assert bd._selected_batch_id() is not None

        db.upsert_decant_offer(int(p2.id), price_per_ml=5.5, keep_ml=15.0, active=True, note="test")
        ds = DecantStudioDialog(db, [p1, p2], initial_perfume_id=int(p2.id))
        assert ds._perf_combo.currentData() == int(p2.id)
        assert ds._ppm_spin.value() == 5.5
    finally:
        db.close()


def test_qol5_arena_skip_empty_tag_filter_and_tournament_skip_empty(tmp_path: Path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(tmp_path / "arena.db")
    try:
        p_full = db.add_perfume(Perfume(name="Full", list_type="owned", remaining_pct=80, user_tags=["Biuro"]))
        p_empty = db.add_perfume(Perfume(name="Empty", list_type="owned", remaining_pct=0, user_tags=["Biuro"]))
        p_other = db.add_perfume(Perfume(name="Evening", list_type="owned", remaining_pct=50, user_tags=["Randka"]))

        # Tournament engine + dialog default
        assert [p.id for p in seed_participants([p_full, p_empty], 4, skip_empty=True)] == [p_full.id]
        td = TournamentDialog(db, [p_full, p_empty, p_other])
        assert td._chk_skip_empty.isChecked() is True
        assert "Pasuje: 2" in td._filter_count_lbl.text()

        # Arena filters
        arena = RankingArenaTab(db, lambda lt: db.list_perfumes(lt) if lt else db.list_perfumes("owned"))
        assert arena._chk_skip_empty.isChecked() is True
        arena.refresh()
        pool_ids = {p.id for p in arena._pool_perfumes()}
        assert pool_ids == {p_full.id, p_other.id}
        idx_biuro = arena._tag_combo.findData("Biuro")
        assert idx_biuro >= 0
        arena._tag_combo.setCurrentIndex(idx_biuro)
        assert {p.id for p in arena._pool_perfumes()} == {p_full.id}
        arena._chk_skip_empty.setChecked(False)
        assert {p.id for p in arena._pool_perfumes()} == {p_full.id, p_empty.id}
        assert hasattr(arena, "_submit_shortcut")
    finally:
        db.close()


def test_qol6_quick_jump_badges_and_alt_enter() -> None:
    _ensure_qapp()
    p_own = Perfume(id=1, name="Dior Homme", list_type="owned", remaining_pct=0, user_rating=9.0)
    p_shop = Perfume(id=2, name="Creed Aventus", list_type="shop", volume="100ml")
    stats = {1: _make_stat(1, 1, 1910, 9.1)}
    dlg = QuickJumpDialog([p_own, p_shop], arena_stats_by_id=stats)
    labels = [dlg.list_widget.item(i).text() for i in range(dlg.list_widget.count())]
    dior_lbl = next(x for x in labels if "Dior Homme" in x)
    assert "⚔1910" in dior_lbl
    assert "🫙0%" in dior_lbl

    dlg.search_edit.setText("Dior Homme")
    ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier)
    assert dlg.eventFilter(dlg.search_edit, ev) is True
    assert dlg.selected_action == ("send_arena", p_own)

    dlg2 = QuickJumpDialog([p_own, p_shop], arena_stats_by_id=stats)
    dlg2.search_edit.setText("Creed Aventus")
    ev2 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier)
    assert dlg2.eventFilter(dlg2.search_edit, ev2) is True
    assert dlg2.selected_action == ("add_cart", p_shop)


def test_qol7_sotd_auto_weather_off_and_reminder_selection(tmp_path: Path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(tmp_path / "sotd.db")
    try:
        p = db.add_perfume(Perfume(name="Sotd One", list_type="owned", user_rating=8.0))
        assert p.id is not None
        with patch.object(SotdDialog, "_on_fetch_weather_async") as mock_fetch:
            dlg = SotdDialog(db, [p])
            assert dlg._chk_auto_weather.isChecked() is False
            mock_fetch.assert_not_called()
            idx_2h = dlg._remind_combo.findData(120)
            assert idx_2h >= 0
            dlg._remind_combo.setCurrentIndex(idx_2h)
            dlg._on_wear_today(int(p.id))
            assert dlg.selected_reminder_minutes == 120
    finally:
        db.close()


def test_qol8_capsule_wear_roll_and_edit_role(tmp_path: Path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(tmp_path / "cap.db")
    try:
        p1 = db.add_perfume(Perfume(name="Cap A", list_type="owned", volume="50ml"))
        p2 = db.add_perfume(Perfume(name="Cap B", list_type="owned", volume="30ml"))
        dlg = CapsulePlannerDialog(db, [p1, p2])
        assert dlg._list.count() == 2
        dlg._list.setCurrentRow(0)
        dlg._on_wear_selected_pick()
        assert dlg.notes_changed is True
        assert "1/2" in dlg._progress_lbl.text()

        dlg._on_roll_pending_pick()
        assert dlg._list.currentRow() == 1

        with patch.object(QInputDialog, "getText", return_value=("Ślub", True)):
            dlg._on_edit_selected_role()
        assert dlg._current_picks[1].role_label == "Ślub"
    finally:
        db.close()


def test_qol9_wear_log_json_export_with_weather(tmp_path: Path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(tmp_path / "wear.db")
    try:
        p = db.add_perfume(Perfume(name="Wear One", list_type="owned"))
        assert p.id is not None
        note = db.add_perfume_note(int(p.id), "Test JSON", entry_type="start")
        assert note.id is not None
        db.record_wear_weather(int(note.id), 18.5, humidity_pct=55.0, condition="Pogodnie", location_name="Warszawa")

        wt = WearLogTab(lambda: [p], db.list_all_perfume_notes)
        wt.set_database(db)
        wt.refresh()
        out_json = tmp_path / "log.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(out_json), "JSON (*.json)")):
            wt._export_filtered_file()
        data = json.loads(out_json.read_text(encoding="utf-8"))
        assert len(data) == 1
        assert data[0]["perfume_name"] == "Wear One"
        assert data[0]["weather"]["temp_c"] == 18.5
        assert data[0]["weather"]["location_name"] == "Warszawa"
    finally:
        db.close()


def test_qol10_price_history_outlier_detection_and_selection() -> None:
    _ensure_qapp()
    rows = [
        {"id": 1, "recorded_at": "2025-01-01T10:00:00", "price_pln": 200.0, "volume_ml": 100.0, "per_100ml": 200.0},
        {"id": 2, "recorded_at": "2025-01-02T10:00:00", "price_pln": 205.0, "volume_ml": 100.0, "per_100ml": 205.0},
        {"id": 3, "recorded_at": "2025-01-03T10:00:00", "price_pln": 195.0, "volume_ml": 100.0, "per_100ml": 195.0},
        {"id": 4, "recorded_at": "2025-01-04T10:00:00", "price_pln": 170.0, "volume_ml": 100.0, "per_100ml": 170.0},  # -15% promo -> OK
        {"id": 5, "recorded_at": "2025-01-05T10:00:00", "price_pln": 40.0, "volume_ml": 100.0, "per_100ml": 40.0},  # outlier!
    ]
    outs = detect_price_history_outliers(rows)
    assert 5 in outs
    assert 4 not in outs

    # MAD / zero-IQR fallback
    const_rows = [
        {"id": i, "recorded_at": f"2025-01-0{i}T10:00:00", "price_pln": 200.0, "volume_ml": 100.0, "per_100ml": 200.0}
        for i in range(1, 5)
    ] + [{"id": 5, "recorded_at": "2025-01-05T10:00:00", "price_pln": 60.0, "volume_ml": 100.0, "per_100ml": 60.0}]
    assert 5 in detect_price_history_outliers(const_rows)

    dlg = PriceHistoryDialog("Test Scent", rows)
    assert not dlg._btn_select_outliers.isHidden()
    assert "(1)" in dlg._btn_select_outliers.text()
    dlg._on_select_outliers()
    sel_rows = dlg._table.selectionModel().selectedRows()
    assert len(sel_rows) == 1
    assert dlg._table.item(sel_rows[0].row(), 0).data(Qt.ItemDataRole.UserRole) == 5


def test_qol11_batch_code_decoder_and_dialog(tmp_path: Path) -> None:
    _ensure_qapp()
    ref = date(2026, 6, 1)
    h_loreal = decode_batch_code_hint("22X301", "YSL", release_year="2020", today=ref)
    assert h_loreal is not None and h_loreal.produced_date == date(2023, 3, 1)

    h_lvmh = decode_batch_code_hint("3A01", "Dior", release_year="2015", today=ref)
    assert h_lvmh is not None and h_lvmh.produced_date == date(2023, 1, 1)

    h_elc = decode_batch_code_hint("A43", "Tom Ford", release_year="2010", today=ref)
    assert h_elc is not None and h_elc.produced_date == date(2023, 4, 1)

    h_iso = decode_batch_code_hint("PD 2024/05", "", today=ref)
    assert h_iso is not None and h_iso.produced_date == date(2024, 5, 1)

    db = PerfumeDatabase(tmp_path / "batch_dec.db")
    try:
        p = db.add_perfume(Perfume(name="Dior Sauvage", brand="Dior", release_year="2015", list_type="owned"))
        bd = BatchTrackerDialog(db, [p])
        bd._code_edit.setText("3A01")
        bd._on_decode_batch_clicked()
        assert bd._chk_prod.isChecked() is True
        assert bd._prod_date.date().year() == 2023
        assert bd._prod_date.date().month() == 1
    finally:
        db.close()


def test_qol12_fragrantica_userscript_alt_m_shortcut() -> None:
    js_path = Path(__file__).resolve().parent.parent / "scripts" / "moje_perfumy_fragrantica.user.js"
    src = js_path.read_text(encoding="utf-8")
    assert "triggerManualSend" in src
    assert "Alt+M" in src
    assert 'ev.altKey' in src
    assert "isContentEditable" in src


def test_qol13_taste_map_actions_and_nearest_owned() -> None:
    _ensure_qapp()
    own_a = Perfume(
        id=1,
        name="Vanilla King",
        list_type="owned",
        user_rating=9.0,
        accords=[Accord("sweet", 100), Accord("vanilla", 90)],
        notes=PerfumeNotes(base=["vanilla", "amber"]),
    )
    own_b = Perfume(
        id=2,
        name="Fresh Citrus",
        list_type="owned",
        user_rating=5.0,
        accords=[Accord("citrus", 100)],
        notes=PerfumeNotes(top=["lemon"]),
    )
    shop_c = Perfume(
        id=3,
        name="Sweet Amber Shop",
        list_type="shop",
        accords=[Accord("sweet", 95), Accord("vanilla", 80)],
        notes=PerfumeNotes(base=["vanilla"]),
    )
    compared: list[tuple[int, int]] = []
    added_wl: list[int] = []
    carted: list[set[int]] = []
    dlg = TasteMapDialog(
        [own_a, own_b],
        shop_perfumes=[shop_c],
        on_compare_pair=lambda c, o: compared.append((int(c.id), int(o.id))),
        on_add_wishlist=lambda p: added_wl.append(int(p.id)),
        on_send_to_cart=lambda ids: carted.append(set(ids)),
    )
    dlg._chk_pred_shop.setChecked(True)
    dlg._pred_table.selectRow(0)
    dlg._sync_pred_jump_button()
    dlg._on_pred_compare_clicked()
    dlg._on_pred_wishlist_clicked()
    dlg._on_pred_cart_clicked()
    assert compared == [(3, 1)]
    assert added_wl == [3]
    assert carted == [{3}]


def test_qol14_ledger_batch_bridge_and_markdown_report(tmp_path: Path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(tmp_path / "ledger_qol.db")
    try:
        p = db.add_perfume(Perfume(name="Batch Buy", list_type="owned", volume="100ml"))
        assert p.id is not None
        db.add_transaction(
            LedgerTransaction(
                perfume_id=int(p.id),
                perfume_name_snapshot="Batch Buy",
                tx_type="buy",
                status="completed",
                amount_pln=320.0,
                volume_ml=100.0,
                tx_date="2025-02-10",
                batch_code="4B02",
                tracking_note="zakup demo",
            )
        )
        dlg = LedgerDialog(db, [p])
        dlg._tx_table.selectRow(0)
        dlg._update_tx_batch_button()
        assert dlg._btn_add_batch_from_tx.isEnabled() is True
        dlg._on_add_batch_from_tx()
        dlg._on_add_batch_from_tx()  # duplicate guarded
        recs = db.list_batch_records(perfume_id=int(p.id))
        assert len(recs) == 1
        assert recs[0].batch_code == "4B02"
        md = dlg._build_markdown_report()
        assert "Księga Transakcji" in md
        assert "Batch Buy" in md
    finally:
        db.close()


def test_qol15_shelf_gallery_filters_grouping_arena_sort_and_copy() -> None:
    _ensure_qapp()
    p_empty = Perfume(id=1, name="Empty Bottle", list_type="owned", volume="100ml", item_kind="Flakon", remaining_pct=0)
    p_dec = Perfume(id=2, name="Small Decant", list_type="owned", volume="5ml", item_kind="Odlewka", remaining_pct=90)
    p_full_low = Perfume(id=3, name="Full Low BT", list_type="owned", volume="100ml", item_kind="Flakon", remaining_pct=60)
    p_full_hi = Perfume(id=4, name="Full High BT", list_type="owned", volume="100ml", item_kind="Flakon", remaining_pct=80)
    stats = {
        3: _make_stat(3, 2, 1500, 6.0),
        4: _make_stat(4, 1, 1900, 9.0),
    }
    dlg = ShelfGalleryDialog([p_empty, p_dec, p_full_low, p_full_hi], arena_stats_by_id=stats)
    dlg._chk_hide_empty.setChecked(True)
    dlg._chk_full_only.setChecked(True)
    dlg._sort_combo.setCurrentIndex(dlg._sort_combo.findData("arena"))
    assert [p.id for p in dlg._filtered_items()] == [4, 3]
    assert dlg._group_combo.findData("kind") >= 0
    dlg._on_copy_poster()
    cb = QApplication.clipboard()
    assert cb is not None and not cb.image().isNull()


def test_qol16_health_auditor_reversible_wishlist_dup_and_enrich(tmp_path: Path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(tmp_path / "audit_qol.db")
    try:
        own = db.add_perfume(
            Perfume(name="Dup Scent", list_type="owned", volume="100ml", item_kind="Flakon", tier="A")
        )
        wl = db.add_perfume(Perfume(name="Dup Scent", list_type="wishlist"))
        assert own.id is not None and wl.id is not None

        rep = run_collection_health_audit([own, wl])
        dup_iss = next(i for i in rep.issues if i.autofix_kind == "remove_wishlist_owned_dup")
        assert dup_iss.perfume_id == wl.id

        enriched: list[int] = []
        dlg = HealthAuditorDialog(db, on_enrich_perfumes=lambda items: enriched.extend(int(x.id) for x in items if x.id))
        # Must default to unchecked AND be excluded from autofix_all
        for r in range(dlg._table.rowCount()):
            it = dlg._table.item(r, 0)
            iss = it.data(Qt.ItemDataRole.UserRole + 1)
            if iss.autofix_kind == "remove_wishlist_owned_dup":
                assert it.checkState() == Qt.CheckState.Unchecked
        dlg._on_autofix_all()
        assert db.get_perfume(int(wl.id)) is not None

        # Explicitly check & apply -> deleted, then undo restores it
        for r in range(dlg._table.rowCount()):
            it = dlg._table.item(r, 0)
            iss = it.data(Qt.ItemDataRole.UserRole + 1)
            if iss.autofix_kind == "remove_wishlist_owned_dup":
                it.setCheckState(Qt.CheckState.Checked)
        dlg._on_autofix_checked()
        assert db.get_perfume(int(wl.id)) is None
        dlg._on_undo_last_fix()
        restored_wl = db.list_perfumes("wishlist")
        assert len(restored_wl) == 1
        assert restored_wl[0].display_title == "Dup Scent"

        # Enrich button picks up owned perfume missing seasons
        dlg._on_enrich_missing_clicked()
        assert int(own.id) in enriched
    finally:
        db.close()
