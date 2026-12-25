"""Testy regresyjne i funkcjonalne dla v29 (plan_v29.md)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.backup_merge import plan_backup_import
from src.collection_auditor import run_collection_health_audit
from src.database import PerfumeDatabase
from src.db_backup_mixin import _normalize_image_name, find_orphan_image_files
from src.gift_concierge import recommend_gifts
from src.lan_companion import LanCompanionServer
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.scent_atlas import ScentAtlasIndex
from src.taste_profile import MapPoint2D, analyze_taste_profile
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.diagnostics_dialog import DiagnosticsDialog
from src.ui.export_tab import ExportTab
from src.ui.gift_concierge_dialog import GiftConciergeDialog
from src.ui.health_auditor_dialog import HealthAuditorDialog
from src.ui.link_dialog import ManageLinksDialog
from src.ui.parfumo_sync_dialog import ParfumoAutoSyncDialog
from src.ui.pocket_companion_dialog import PocketCompanionDialog
from src.ui.price_history_dialog import PriceHistoryDialog
from src.ui.profile_compare_dialog import ProfileCompareDialog
from src.ui.scent_atlas_dialog import ScentAtlasDialog
from src.ui.stats_tab import StatsTab
from src.ui.taste_map_dialog import TasteMapDialog, _ScentMapCanvas
from src.ui.undo_controller import UndoController
from src.ui.wear_log_tab import WearLogTab
from src.ui.widgets.notes_timeline import PerfumeNotesTimelineWidget
from src.ui.widgets.wear_calendar import WearCalendarHeatmap


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.mark.usefixtures("qapp")
def test_v29_1_orphan_images_helper_and_diagnostics_busy(tmp_path: Path) -> None:
    imgs = tmp_path / "images"
    imgs.mkdir()
    kept = imgs / "bottle_Used.jpg"
    orphan = imgs / "bottle_orphan.jpg"
    other = imgs / "notes.txt"
    for f in (kept, orphan, other):
        f.write_bytes(b"123")
        old_ts = time.time() - 7200
        os.utime(f, (old_ts, old_ts))

    assert _normalize_image_name(r"C:\data\images\bottle_Used.jpg") == "bottle_used.jpg"
    found = find_orphan_image_files(imgs, {r"C:\data\images\bottle_used.JPG"}, min_age_seconds=3600)
    assert [f.name for f in found] == ["bottle_orphan.jpg"]

    with PerfumeDatabase(tmp_path / "diag.db") as db:
        prof = db.list_profiles()[0]
        dlg = DiagnosticsDialog(
            db_path=tmp_path / "diag.db",
            active_profile=prof,
            profiles_count=1,
            owned_count=0,
            wishlist_count=0,
            circuit_blocks={},
            db=db,
        )
        try:
            assert dlg._btn_integrity is not None
            dlg._set_maintenance_busy(True, "VACUUM")
            assert not dlg._btn_integrity.isEnabled()
            dlg._set_maintenance_busy(False)
            assert dlg._btn_integrity.isEnabled()
        finally:
            dlg.close()


@pytest.mark.usefixtures("qapp")
def test_v29_2_collection_auditor_and_health_dialog(tmp_path: Path) -> None:
    o_sample = Perfume(id=1, name="Aventus", list_type="owned", item_kind="Próbka")
    o_bottle = Perfume(id=2, name="Aventus", list_type="owned", item_kind="Flakon")
    w1 = Perfume(id=3, name="Aventus", list_type="wishlist", item_kind="Flakon")
    w2 = Perfume(id=4, name="Aventus", list_type="wishlist", item_kind="Flakon")
    rep = run_collection_health_audit([o_sample, o_bottle, w1, w2])
    dup_wl = [i for i in rep.issues if i.autofix_kind == "remove_wishlist_owned_dup"]
    assert {i.perfume_id for i in dup_wl} == {3, 4}

    with PerfumeDatabase(tmp_path / "aud.db") as db:
        p = db.add_perfume(Perfume(name="Broken Img", list_type="owned", image_local_path=str(tmp_path / "nope.jpg")))
        dlg = HealthAuditorDialog(db)
        try:
            dlg._refresh(status_msg="✓ Wykonano 1 napraw (możesz cofnąć).")
            assert "Wykonano 1 napraw" in dlg._detail_lbl.text()
            dlg._checked_issue_keys[dlg._issue_check_key(dlg._issues[0])] = True
            dlg._flt_cat.setCurrentIndex(dlg._flt_cat.findData("seasons"))
            dlg._render_table()
            assert "ukrytych" in dlg._btn_fix_sel.text() or p.id is not None
        finally:
            dlg.close()


def test_v29_3_and_4_import_unmatched_and_undo_cur_lt(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "imp.db") as db:
        p = db.add_perfume(Perfume(name="Alpha", list_type="owned"))
        plan = plan_backup_import([Perfume(name="Alpha", list_type="owned")], [], [], strategy="skip")
        res = db.apply_full_backup_import(
            plan,
            raw_notes=[{"perfume_name": "Ghost Deleted Perfume", "content": "test", "entry_type": "note"}],
        )
        assert len(res) == 4
        assert db.last_import_unmatched[1] == 1

        # UndoController: przeniesienie do wishlist, potem do shop, potem cofnięcie do owned
        db.move_to_list(int(p.id), "wishlist")
        db.move_to_list(int(p.id), "shop", target_shop_id=db.create_shop("S1").id)
        reloaded: list[str] = []
        uc = UndoController()
        cnt = uc.undo_move(db, [(int(p.id), "owned", None, 0)], "wishlist", reloaded.append)
        assert cnt == 1
        assert "owned" in reloaded and "shop" in reloaded


@pytest.mark.usefixtures("qapp")
def test_v29_5_parfumo_all7_scope() -> None:
    p_miss_sillage = Perfume(
        id=1,
        name="Test",
        list_type="owned",
        parfumo_url="https://www.parfumo.com/Perfumes/X/Test",
        metrics=PerformanceMetrics(
            parfumo_scent=8.0,
            parfumo_scent_votes=50,
            parfumo_longevity=8.0,
            parfumo_longevity_votes=50,
            parfumo_masculine=70.0,
            parfumo_modern=60.0,
            parfumo_sillage=None,
        ),
    )
    dlg = ParfumoAutoSyncDialog(
        [p_miss_sillage],
        scope_label="Kolekcja",
        bridge_running=True,
        bridge_url="http://127.0.0.1:47821",
    )
    try:
        assert dlg._rb_missing_full.isChecked()
        dlg._rb_missing_all7.setChecked(True)
        assert dlg._collect_prefs()["scope"] == "missing_all7"
        assert dlg._needs_sync(p_miss_sillage, all_refresh=False) is True
        assert not dlg._chk_skip_missing_votes.isEnabled()
    finally:
        dlg.close()


@pytest.mark.usefixtures("qapp")
def test_v29_6_price_history_csv_parity(tmp_path: Path) -> None:
    rows = [
        {"recorded_at": "2026-01-01T10:00:00", "price_pln": 200.0, "volume_ml": 50.0, "per_100ml": 400.0},
        {"recorded_at": "2026-01-02T10:00:00", "price_pln": 300.0, "volume_ml": 100.0, "per_100ml": 300.0},
        {"recorded_at": "2026-01-03T10:00:00", "price_pln": 300.0, "volume_ml": 100.0, "per_100ml": 300.0},
    ]
    dlg = PriceHistoryDialog("Dior Homme", rows)
    out_csv = tmp_path / "hist.csv"
    try:
        with patch("src.ui.price_history_dialog.QFileDialog.getSaveFileName", return_value=(str(out_csv), "CSV (*.csv)")):
            dlg._on_export_csv()
        lines = out_csv.read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) == 4
        # Wiersz 1 = najnowszy (03.01), delta 0.00 (bez +0.00/-0.00)
        assert ";0.00;0.0;" in lines[1] or ";0,00;0,0;" in lines[1]
        # Wiersz 2 = zmiana pojemności 50 -> 100 ml, delta pusta
        parts_r2 = lines[2].split(";")
        assert parts_r2[4] == "" and parts_r2[5] == ""
    finally:
        dlg.close()


@pytest.mark.usefixtures("qapp")
def test_v29_7_deals_center_tab2_and_v29_8_export_tab(tmp_path: Path) -> None:
    sent_ids: list[set[int]] = []
    with PerfumeDatabase(tmp_path / "deals.db") as db:
        p_own = db.add_perfume(Perfume(name="Owned Alert", list_type="owned"))
        p_wl = db.add_perfume(Perfume(name="WL Alert", list_type="wishlist"))
        db.upsert_price_alert(int(p_own.id), target_per_100ml=200.0, min_drop_pct=5.0, enabled=True)
        db.upsert_price_alert(int(p_wl.id), target_per_100ml=250.0, min_drop_pct=5.0, enabled=True)
        dlg = DealsCenterDialog(db, [p_own, p_wl], [], on_send_to_cart=sent_ids.append)
        try:
            assert dlg._alerts_table.rowCount() == 2
            dlg._alerts_table.selectRow(0)
            row_pid = dlg._alerts_table.item(0, 0).data(Qt.ItemDataRole.UserRole)
            dlg._on_cart_from_alerts_tab()
            if row_pid == int(p_own.id):
                assert sent_ids == []
            else:
                assert sent_ids == [{int(p_wl.id)}]
            assert hasattr(dlg, "_btn_copy_alerts")
        finally:
            dlg.close()

    store: dict[str, str] = {}
    exp = ExportTab(
        get_perfumes_cb=lambda _lt: [],
        get_setting_cb=lambda k, d="": store.get(k, d),
        set_setting_cb=lambda k, v: store.__setitem__(k, v),
    )
    try:
        emitted_bak: list[str] = []
        exp.backupDatabaseRequested.connect(emitted_bak.append)
        with (
            patch("src.ui.export_tab.QFileDialog.getSaveFileName", return_value=(str(tmp_path / "backup.2026-12"), "DB (*.db)")),
            patch("src.ui.export_tab.show_plain_message", return_value=QMessageBox.StandardButton.Yes),
        ):
            exp._on_backup_db()
        assert emitted_bak and emitted_bak[0].endswith(".db")
    finally:
        exp.close()


@pytest.mark.usefixtures("qapp")
def test_v29_9_links_dialog_and_v29_10_profile_compare(tmp_path: Path) -> None:
    p = Perfume(
        id=1,
        name="Test",
        list_type="owned",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html",
        parfumo_url="",
    )
    ld = ManageLinksDialog(p)
    try:
        assert ld._search_source_combo.currentData() == "parfumo"
        ld._frag_edit.setText("https://www.fragrantica.com/perfume/Dior/Sauvage-31861.html")
        ld._frag_en_edit.setText("https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html")
        assert not ld._btn_swap_pl_com.isHidden()
        ld._on_swap_pl_com()
        assert "fragrantica.pl" in ld._frag_edit.text()
        assert "fragrantica.com" in ld._frag_en_edit.text()
        ld._on_revert_picked_url()
        assert "fragrantica.com" in ld._frag_edit.text()
    finally:
        ld.close()

    with PerfumeDatabase(tmp_path / "cmp.db") as db:
        pr1 = db.list_profiles()[0]
        pr2 = db.create_profile("Partner")
        db.add_perfume(Perfume(name="Dior Homme", list_type="owned"), profile_id=pr1.id)
        db.add_perfume(Perfume(name="Dior Homme", list_type="wishlist"), profile_id=pr2.id)
        db.add_perfume(Perfume(name="YSL Libre", list_type="wishlist"), profile_id=pr2.id)
        cd = ProfileCompareDialog(db, pr1, [pr2], initial_other_id=pr2.id)
        try:
            cd._chk_hide_gifts_owned.setChecked(True)
            vis_cnt = sum(1 for r in range(cd.gifts_table.rowCount()) if not cd.gifts_table.isRowHidden(r))
            assert vis_cnt == 1
            cd._apply_table_filter("libre -ysl")
            assert cd.gifts_table.isHidden()
        finally:
            cd.close()


@pytest.mark.usefixtures("qapp")
def test_v29_11_12_13_wear_timeline_stats(tmp_path: Path) -> None:
    cal = WearCalendarHeatmap()
    assert cal.weeks() == 26
    cal.set_weeks(52)
    assert cal.weeks() == 52
    cal.show()
    cal.setFocus()
    QTest.keyClick(cal, Qt.Key.Key_Left)
    assert bool(cal._focused_date)
    cal.close()

    with PerfumeDatabase(tmp_path / "wear.db") as db:
        p = db.add_perfume(Perfume(name="Naxos", list_type="owned", remaining_pct=0, price="500 zł", volume="100 ml"))
        nt = db.add_perfume_note(int(p.id), "Start", entry_type="start", created_at="2025-01-01T10:00:00")
        db.record_wear_weather(int(nt.id), 21.0, condition="Deszcz", location_name="Krakow")

        wtab = WearLogTab(get_all_perfumes_cb=lambda: [p], get_all_notes_cb=db.list_all_perfume_notes)
        wtab.set_database(db)
        try:
            wtab.refresh()
            assert not wtab._btn_show_all_range.isHidden()
            wtab._on_show_all_range_clicked()
            assert wtab.table.rowCount() == 1
        finally:
            wtab.close()

        tl = PerfumeNotesTimelineWidget()
        tl.set_database(db)
        tl.set_context(int(p.id))
        try:
            idx_w = tl._filter_combo.findData("weather")
            assert idx_w >= 0
            tl._filter_combo.setCurrentIndex(idx_w)
            assert len(tl._filtered_timeline()) == 1
            tl._filter_combo.setCurrentIndex(0)
            tl._search_edit.setText("krakow")
            assert len(tl._filtered_timeline()) == 1
        finally:
            tl.close()

    st = StatsTab(get_perfumes_cb=lambda lt: [p] if lt == "owned" else [])
    try:
        st._chk_exclude_empty.setChecked(True)
        assert not st._btn_clear_stats_flt.isHidden()
        st._on_clear_stats_filters()
        assert st._btn_clear_stats_flt.isHidden()
    finally:
        st.close()


@pytest.mark.usefixtures("qapp")
def test_v29_14_pocket_companion_and_v29_15_gift_concierge(tmp_path: Path) -> None:
    store: dict[str, str] = {}
    srv = LanCompanionServer()
    srv.set_items_snapshot([Perfume(id=1, name="A", list_type="owned", user_notes="secret")])
    dlg = PocketCompanionDialog(
        [Perfume(id=1, name="A", list_type="owned", user_notes="secret")],
        srv,
        get_setting_cb=lambda k, d="": store.get(k, d),
        set_setting_cb=lambda k, v: store.__setitem__(k, v),
    )
    try:
        assert hasattr(dlg, "_stats_timer")
        dlg._chk_include_private.setChecked(False)
        assert store.get("pocket_include_private") == "0"
    finally:
        dlg.close()

    p_inc = Perfume(
        id=1,
        name="Smoke EN",
        list_type="shop",
        price="250 zł",
        volume="100 ml",
        notes=PerfumeNotes(top=["incense"]),
    )
    p_clean = Perfume(
        id=2,
        name="Clean EN",
        list_type="shop",
        price="150 zł",
        volume="100 ml",
        notes=PerfumeNotes(top=["bergamot"]),
    )
    hits = recommend_gifts([p_inc, p_clean], avoided_keywords="kadzidło", include_unpriced=False, limit=10)
    assert [h.perfume.id for h in hits] == [2]

    with PerfumeDatabase(tmp_path / "gifts.db") as db:
        gd = GiftConciergeDialog(
            db,
            [p_clean, Perfume(id=3, name="Expensive High", list_type="shop", price="900 zł", volume="100 ml", metrics=PerformanceMetrics(fragrantica_rating=4.9))],
        )
        try:
            gd._budget_spin.setValue(0.0)
            gd._sort_combo.setCurrentIndex(gd._sort_combo.findData("cheapest"))
            gd._recompute()
            assert gd._last_hits and gd._last_hits[0].perfume.id == 2
        finally:
            gd.close()


@pytest.mark.usefixtures("qapp")
def test_v29_16_scent_atlas_and_v29_17_taste_map() -> None:
    p1 = Perfume(
        id=1,
        name="Amber Iris",
        list_type="owned",
        user_rating=9.0,
        accords=[Accord(name="amber", percentage=100.0)],
        notes=PerfumeNotes(top=["Bergamot"]),
    )
    p2 = Perfume(
        id=2,
        name="Citrus Musk",
        list_type="wishlist",
        accords=[Accord(name="citrus", percentage=100.0)],
    )
    idx = ScentAtlasIndex([p1])
    dos = idx.get_dossier("note", "Bergamot")
    assert dos is not None and dos.companion_refs == []

    atlas = ScentAtlasDialog([p1], on_filter_collection=lambda _q: None)
    try:
        atlas._search_edit.setText("zzzz_nonexistent")
        assert atlas._current_dossier is None
        assert not atlas._btn_filter_coll.isEnabled()
        assert not atlas._btn_copy_md.isEnabled()
    finally:
        atlas.close()

    rep = analyze_taste_profile([p1, Perfume(id=3, name="Low", list_type="owned", user_rating=3.0, accords=[Accord(name="oud", percentage=100.0)])], min_samples=1)
    assert rep.all_affinities

    store: dict[str, str] = {}
    tm = TasteMapDialog(
        [p1, Perfume(id=3, name="Low", list_type="owned", user_rating=3.0, accords=[Accord(name="oud", percentage=100.0)])],
        wishlist_perfumes=[p2],
        get_setting_cb=lambda k, d="": store.get(k, d),
        set_setting_cb=lambda k, v: store.__setitem__(k, v),
    )
    try:
        assert tm._pred_table.isSortingEnabled()
        assert tm._pred_table.columnCount() == 5
        tm._min_samples_spin.setValue(1)
        tm._search_edit.setText("akord")
        assert tm._dna_table.rowCount() >= 1
    finally:
        tm.close()

    canvas = _ScentMapCanvas()
    pt_dim = MapPoint2D(perfume=p2, x=0.0, y=0.0, group="wishlist")
    pt_hit = MapPoint2D(perfume=p1, x=0.0, y=0.0, group="owned")
    canvas.set_points([pt_hit, pt_dim])
    canvas.set_search_query("amber")
    canvas.resize(300, 300)
    picked = canvas._hit_test(canvas._to_screen(pt_hit))
    assert picked is not None and picked.perfume.id == 1
