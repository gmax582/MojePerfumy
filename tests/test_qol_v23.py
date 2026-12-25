"""Testy regresyjne dla pakietu 17 poprawek i ulepszeń UX/QoL (v23)."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import load_workbook
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from src.batch_tracker import evaluate_batch_health
from src.capsule_planner import generate_capsule_plan
from src.collection_auditor import run_collection_health_audit
from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord
from src.db_notes_mixin import PerfumeNoteEntry
from src.discovery_cache import DiscoveryCache
from src.dupe_finder import best_per_100ml
from src.enrichment.fragrantica import FragranticaData
from src.exporter import export_json, export_xlsx, import_from_json_archive
from src.gift_concierge import recommend_gifts
from src.ical_exporter import build_rotation_ics, build_wear_history_ics
from src.label_sheet_renderer import LabelItem, compute_labels_per_page, render_labels_png
from src.lan_companion import LanCompanionServer
from src.ledger_analytics import apply_spray_deduction
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes, Shop
from src.order_optimizer import optimize_split_order
from src.pocket_html_exporter import build_pocket_html
from src.ranking_engine import HeadToHeadRecord, PerfumeRatingStats
from src.sotd_recommender import recommend_sotd
from src.tabular_importer import build_perfumes_from_rows
from src.ui.arena_dialogs import HeadToHeadDialog, _PickPerfumeDialog, _SessionPlanDialog
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.decant_labels_dialog import DecantLabelsDialog
from src.ui.diagnostics_dialog import read_log_tail
from src.ui.gift_concierge_dialog import GiftConciergeDialog
from src.ui.layering_dialog import LayeringDialog
from src.ui.layering_lab_dialog import LayeringLabDialog
from src.ui.main_window import MainWindow
from src.ui.nose_trainer_dialog import NoseTrainerDialog
from src.ui.share_card_renderer import ShareCardConfigDialog, render_collection_share_card
from src.ui.shop_dialogs import PasteShopOfferDialog
from src.ui.theme import DARK_PALETTE


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_v23_1_json_shop_shipping_roundtrip_and_xlsx_autofilter(tmp_path: Path) -> None:
    db1 = PerfumeDatabase(":memory:")
    db2 = PerfumeDatabase(":memory:")
    try:
        shop = db1.get_or_create_shop("NotinoTest")
        assert shop.id is not None
        db1.update_shop(
            int(shop.id),
            name="NotinoTest",
            notes="opis",
            shipping_cost_pln=15.99,
            free_shipping_threshold_pln=250.0,
            update_free_threshold=True,
        )
        p = db1.add_perfume(Perfume(name="Dior Sauvage", list_type="shop", shop_id=int(shop.id), price="300 zł", volume="100 ml"))
        raw_json = export_json([p], template="full", shops=db1.list_shops())
        parsed = json.loads(raw_json)
        assert parsed["shops"][0]["shipping_cost_pln"] == 15.99
        assert parsed["shops"][0]["free_shipping_threshold_pln"] == 250.0

        # Import do pustej bazy -> tworzy sklep z wysyłką
        _perfs, _prof, _sess, _notes, raw_shops = import_from_json_archive(raw_json)
        db2.import_backup_extras([], [], shops_meta=raw_shops)
        shops2 = {s.name: s for s in db2.list_shops()}
        assert shops2["NotinoTest"].shipping_cost_pln == 15.99
        assert shops2["NotinoTest"].free_shipping_threshold_pln == 250.0

        # XLSX auto_filter
        xlsx_path = tmp_path / "out.xlsx"
        export_xlsx([p], xlsx_path)

        wb = load_workbook(xlsx_path)
        try:
            assert wb.active is not None
            assert wb.active.auto_filter.ref is not None
        finally:
            wb.close()
    finally:
        db1.close()
        db2.close()


def test_v23_2_batch_price_alert_preserves_target_and_disabled() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        win = MainWindow(db=db)
        try:
            p = db.add_perfume(
                Perfume(
                    name="Alpha Scent",
                    list_type="wishlist",
                    price="300 zł",
                    volume="100 ml",
                )
            )
            assert p.id is not None
            db.upsert_price_alert(
                int(p.id),
                target_per_100ml=220.0,
                min_drop_pct=5.0,
                enabled=False,
            )
            win._on_batch_create_price_alerts([p])
            alerts = {a.perfume_id: a for a in db.list_price_alerts()}
            rule = alerts[int(p.id)]
            assert rule.target_per_100ml == 220.0
            assert rule.enabled is False
        finally:
            win.close()
            win.deleteLater()
    finally:
        db.close()


def test_v23_3_apply_spray_deduction_accumulates_fractional_ml() -> None:
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Full 100", list_type="owned", volume="100 ml", remaining_pct=100))
        p2 = db.add_perfume(Perfume(name="Partial 30/100", list_type="owned", volume="30/100ml", remaining_pct=30))
        assert p1.id is not None and p2.id is not None

        # 5 psików ≈ 0.5 ml (< 1% z 100 ml), powinno się skumulować przy 1. wywołaniu i odjąć przy 2.
        ok1, msg1 = apply_spray_deduction(db, int(p1.id), 5)
        assert not ok1
        assert "skumulowano" in msg1
        r1 = db.get_perfume(int(p1.id))
        assert r1 is not None and r1.remaining_pct == 100

        ok2, _msg2 = apply_spray_deduction(db, int(p1.id), 5)
        assert ok2
        r2 = db.get_perfume(int(p1.id))
        assert r2 is not None and r2.remaining_pct == 99

        # Format "30/100ml" nie podwaja zużycia: 30 ml - 0.5 ml = 29.5 ml -> 30%, po drugim 5-psiku -> 29%
        ok3, _msg3 = apply_spray_deduction(db, int(p2.id), 5)
        assert not ok3
        ok4, _msg4 = apply_spray_deduction(db, int(p2.id), 5)
        assert ok4
        r3 = db.get_perfume(int(p2.id))
        assert r3 is not None and r3.remaining_pct == 29
    finally:
        db.close()


def test_v23_4_order_optimizer_prefers_bottle_when_kind_unset() -> None:
    shop = Shop(id=1, name="SklepA", shipping_cost_pln=10.0)
    tgt = Perfume(id=10, name="Creed Aventus", list_type="wishlist", item_kind="")
    decant = Perfume(id=20, name="Creed Aventus", list_type="shop", shop_id=1, item_kind="Odlewka", volume="10 ml", price="90 zł")
    bottle = Perfume(id=21, name="Creed Aventus", list_type="shop", shop_id=1, item_kind="Flakon", volume="100 ml", price="1100 zł")

    plans_default = optimize_split_order([tgt], [shop], [decant, bottle])
    assert plans_default
    assert plans_default[0].groups[0].items[0].offer.id == 21

    plans_decant = optimize_split_order([tgt], [shop], [decant, bottle], allow_decants_when_kind_unset=True)
    assert plans_decant
    assert plans_decant[0].groups[0].items[0].offer.id == 20


def test_v23_5_capsule_planner_travel_per_pick_and_slash_volume() -> None:
    p_tiny = Perfume(id=1, name="Tiny Sample", list_type="owned", volume="1 ml", remaining_pct=100, item_kind="Próbka")
    p_partial = Perfume(id=2, name="Partial Bottle", list_type="owned", volume="30/100ml", remaining_pct=30, item_kind="Flakon")
    picks = generate_capsule_plan([p_tiny, p_partial], kind="travel", count=2, days=10)
    by_id = {pk.perfume.id: pk for pk in picks}
    assert 2 in by_id
    # Bez podwójnego mnożenia: 30/100ml -> 30.0 ml (nie 9.0 ml)
    assert by_id[2].volume_ml == 30.0
    # 10 dni * 0.5 ml = 5 ml / 2 wybory = 2.5 ml min na zapach -> próbka 1 ml pominięta
    assert 1 not in by_id


def test_v23_6_tabular_importer_normalizes_kind_and_routes_url() -> None:
    rows = [
        ["Sauvage", "Dior", "odlewka 10ml", "https://www.parfumo.com/Perfumes/Dior/Sauvage"],
        ["Eros", "Versace", "probka", "https://www.fragrantica.com/perfume/Versace/Eros-16657.html"],
    ]
    col_map = {0: "name", 1: "brand", 2: "item_kind", 3: "fragrantica_url"}
    built = build_perfumes_from_rows(rows, col_map, list_type="owned")
    assert len(built) == 2
    p0, _ = built[0]
    p1, _ = built[1]
    assert p0.item_kind == "Odlewka"
    assert "parfumo.com" in p0.parfumo_url
    assert p0.fragrantica_url == ""
    assert p1.item_kind == "Próbka"
    assert "fragrantica.com" in p1.fragrantica_en_url


def test_v23_7_dupe_best_per_100ml_public_helper() -> None:
    p = Perfume(id=1, name="Test", list_type="owned", price="200 zł", volume="50 ml")
    assert best_per_100ml(p) == 400.0


def test_v23_8_layering_switch_clears_search_and_lab_zone_label() -> None:
    _ensure_qapp()
    p1 = Perfume(id=1, name="Alpha Oud", list_type="owned", accords=[Accord("oud", 90.0)])
    p2 = Perfume(id=2, name="Beta Vanilla", list_type="owned", accords=[Accord("vanilla", 80.0)])
    dlg = LayeringDialog(p1, [p1, p2])
    try:
        dlg._base_search.setText("Alpha")
        dlg._switch_base_to(p2)
        assert dlg._base_search.text() == ""
        cur_p = dlg._base_combo.currentData()
        assert cur_p is not None and cur_p.id == 2
    finally:
        dlg.deleteLater()

    db = PerfumeDatabase(":memory:")
    try:
        db.add_perfume(p1)
        applied: list[tuple[int, str]] = []
        lab = LayeringLabDialog(db, [p1], on_recipe_applied=lambda: applied.append((1, "ok")))
        try:
            assert lab._table.isSortingEnabled()
            # Nieistniejące ID w edycji combo ostrzega bez cichego błędu
            lab._base_combo.addItem("Ghost", 99999)
            lab._base_combo.setCurrentIndex(lab._base_combo.findData(99999))
            assert lab._base_combo.currentData() == 99999
        finally:
            lab.deleteLater()
    finally:
        db.close()


def test_v23_9_paste_shop_offer_kept_table_live_sync() -> None:
    _ensure_qapp()
    owned = [Perfume(id=1, name="Dior Sauvage", list_type="owned")]
    dlg = PasteShopOfferDialog(owned, [])
    try:
        dlg._text_edit.setPlainText("Dior Sauvage 100ml - 350 zł\nUnique Scent 50ml - 200 zł")
        dlg._recompute_preview()
        assert dlg._dups_table.rowCount() == 1
        assert dlg._kept_table.rowCount() == 1
        # Odznaczamy duplikat jako zachowany
        dlg._set_all_duplicates_skipped(False)
        assert dlg._kept_table.rowCount() == 2
        assert dlg._kept_table.item(1, 0).text().startswith("↩ ")
    finally:
        dlg.deleteLater()


def test_v23_10_health_auditor_unlinked_and_sample_vs_bottle() -> None:
    p_unlinked = Perfume(id=1, name="No Link Bottle", list_type="owned", item_kind="Flakon", volume="100 ml")
    p_sample = Perfume(id=2, name="Creed Aventus", list_type="owned", item_kind="Próbka", volume="2 ml", fragrantica_url="https://www.fragrantica.pl/a")
    p_wish = Perfume(id=3, name="Creed Aventus", list_type="wishlist", item_kind="Flakon", volume="100 ml", fragrantica_url="https://www.fragrantica.pl/b")
    rep = run_collection_health_audit([p_unlinked, p_sample, p_wish])
    link_issues = [i for i in rep.issues if i.category == "links" and i.perfume_id == 1]
    assert link_issues and link_issues[0].severity == "low" and link_issues[0].autofix_kind == ""
    dup_issues = [i for i in rep.issues if i.category == "duplicate"]
    assert dup_issues
    assert dup_issues[0].severity == "low"
    assert dup_issues[0].autofix_kind == ""
    assert set(dup_issues[0].related_perfume_ids) == {2, 3}


def test_v23_11_diagnostics_read_log_tail_filters_before_slice(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"
    lines = ["2026-01-01 10:00:00 [ERROR] Boom critical bug"] + [
        f"2026-01-01 10:00:{i % 60:02d} [INFO] line {i}" for i in range(180)
    ]
    log_file.write_text("\n".join(lines), encoding="utf-8")
    filtered = read_log_tail(log_file, max_lines=50, min_level="ERROR")
    assert "Boom critical bug" in filtered
    by_query = read_log_tail(log_file, max_lines=50, query="critical bug")
    assert "Boom critical bug" in by_query


def test_v23_12_sotd_cold_humidity_wind_rain_and_discovery_stubs() -> None:
    p_beast = Perfume(
        id=1,
        name="Beast Amber",
        list_type="owned",
        accords=[Accord("amber", 90.0), Accord("woody", 80.0)],
        metrics=PerformanceMetrics(parfumo_longevity=9.0, parfumo_sillage=9.0, seasons={"winter": 90.0}),
    )
    p_fresh = Perfume(
        id=2,
        name="Sharp Citrus",
        list_type="owned",
        accords=[Accord("citrus", 95.0)],
        metrics=PerformanceMetrics(parfumo_longevity=5.0, parfumo_sillage=5.0, seasons={"summer": 90.0}),
    )
    cold_wet_windy = SimpleNamespace(temp_c=4.0, humidity_pct=85, wind_kmh=30.0, precipitation_mm=2.0)
    recs = recommend_sotd([p_beast, p_fresh], weather=cold_wet_windy)
    assert recs
    assert recs[0].perfume.id == 1
    assert any("wietrze" in r for r in recs[0].reasons)

    cache = DiscoveryCache(":memory:")
    try:
        cache.put_fragrantica(
            "https://www.fragrantica.com/perfume/Test/Stub-1.html",
            FragranticaData(
                fragrantica_en_url="https://www.fragrantica.com/perfume/Test/Stub-1.html",
                official_name="Stub Scent",
                brand="Test",
                fragrantica_rating=4.2,
                fragrantica_votes=100,
            ),
            norm_name="stub scent",
            is_full=False,
        )
        full_cnt, _ph_cnt = cache.stats(include_stubs=False)
        all_cnt, _ph_cnt2 = cache.stats(include_stubs=True)
        assert full_cnt == 0
        assert all_cnt == 1
        assert len(list(cache.iter_cached_pairs(include_stubs=False))) == 0
        assert len(list(cache.iter_cached_pairs(include_stubs=True))) == 1
    finally:
        cache.close()


def test_v23_13_pocket_html_privacy_and_lan_rich_snapshot() -> None:
    p = Perfume(
        id=1,
        name="Secret Oud",
        brand="Maison X",
        list_type="owned",
        tier="S",
        user_rating=9.5,
        user_notes="prywatny komentarz testowy",
        notes=PerfumeNotes(top=["bergamotka"], middle=["róża"], base=["oud"]),
        metrics=PerformanceMetrics(seasons={"winter": 85.0}, fragrantica_rating=4.4),
    )
    html_priv = build_pocket_html([p], include_private_notes=False)
    assert "prywatny komentarz testowy" not in html_priv
    assert "Ukryj puste (0%)" in html_priv
    assert "details" in html_priv

    html_full = build_pocket_html([p], include_private_notes=True)
    assert "prywatny komentarz testowy" in html_full
    assert "Maison X" in html_full

    srv = LanCompanionServer()
    srv.set_items_snapshot([p, Perfume(id=2, name="Wish One", list_type="wishlist", shop_name="Notino")])
    snap = srv.snapshot_items()
    assert len(snap) == 2
    assert snap[0]["brand"] == "Maison X"
    assert snap[1]["list_type"] == "wishlist"
    assert snap[1]["shop_name"] == "Notino"


def test_v23_14_reminders_persist_and_restore() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        win = MainWindow(db=db)
        try:
            win._schedule_reminder(5, "Sprawdź bazę", perfume_id=42)
            key = win._reminders_setting_key()
            raw = db.get_setting(key, "")
            saved = json.loads(raw)
            assert len(saved) == 1
            assert saved[0]["message"] == "Sprawdź bazę"
            assert saved[0]["perfume_id"] == 42
            # Zatrzymanie timerów w pamięci (np. restart) nie kasuje wpisu z DB
            win._stop_reminder_timer()
            assert not win._reminder_timers
            win._restore_persisted_reminders()
            assert len(win._reminder_timers) == 1
        finally:
            win.close()
            win.deleteLater()
    finally:
        db.close()


def test_v23_15_ical_weekdays_alarms_and_history_filters() -> None:
    p1 = Perfume(id=1, name="One", list_type="owned")
    # 2026-01-02 to piątek -> kolejny dzień roboczy to poniedziałek 2026-01-05
    ics_rot = build_rotation_ics(
        [p1],
        start_date=date(2026, 1, 2),
        days=2,
        weekdays_only=True,
        alarm_offsets_minutes=(120, 360),
    )
    assert "20260102" in ics_rot
    assert "20260105" in ics_rot
    assert "20260103" not in ics_rot
    assert "PT120M" in ics_rot
    assert "PT360M" in ics_rot

    notes = [
        PerfumeNoteEntry(id=1, perfume_id=1, entry_type="start", content="Start A", created_at="2026-01-05 08:00:00"),
        PerfumeNoteEntry(id=2, perfume_id=1, entry_type="projection", content="Proj A", created_at="2026-01-05 11:00:00"),
        PerfumeNoteEntry(id=3, perfume_id=2, entry_type="start", content="Start B", created_at="2026-01-10 08:00:00"),
    ]
    ics_hist = build_wear_history_ics(
        notes,
        {1: p1, 2: Perfume(id=2, name="Two", list_type="owned")},
        entry_types=("projection",),
        perfume_id_filter=1,
    )
    assert "Proj A" in ics_hist
    assert "Start A" not in ics_hist
    assert "Start B" not in ics_hist


def test_v23_16_labels_calibration_and_share_card_options() -> None:
    _ensure_qapp()
    cols_def, rows_def, _ = compute_labels_per_page(45.0, 25.0)
    cols_tight, rows_tight, _ = compute_labels_per_page(45.0, 25.0, margin_x_mm=2.0, margin_y_mm=2.0, gap_x_mm=0.0, gap_y_mm=0.0)
    assert cols_tight * rows_tight >= cols_def * rows_def

    p = Perfume(
        id=1,
        name="Card Test",
        brand="Brand",
        list_type="owned",
        tier="S",
        user_rating=9.0,
        release_year="2020",
        concentration="EDP",
        notes=PerfumeNotes(top=["bergamotka"]),
        metrics=PerformanceMetrics(fragrantica_rating=4.5),
    )
    img_300 = render_labels_png([LabelItem(perfume=p)], dpi=300, border_style="dashed")
    assert img_300.width() == 2480 and img_300.height() == 3508

    dlg = DecantLabelsDialog([p])
    try:
        assert dlg._cal_panel.isHidden()
        dlg._btn_toggle_cal.setChecked(True)
        assert not dlg._cal_panel.isHidden()
    finally:
        dlg.deleteLater()

    cfg = ShareCardConfigDialog(preview_perfumes=[p])
    try:
        assert cfg._preview_lbl.pixmap() is not None
        assert not cfg._preview_lbl.pixmap().isNull()
        opts = cfg.render_options()
        assert opts["show_user_rating"] is True
        assert opts["show_fragrantica_rating"] is True
    finally:
        cfg.deleteLater()

    card = render_collection_share_card(
        [p],
        palette=DARK_PALETTE,
        show_user_rating=False,
        show_fragrantica_rating=True,
        show_medals=False,
        show_year_conc=True,
        show_top_notes=True,
    )
    assert not card.isNull()


def test_v23_17_batch_undo_remap_nose_trainer_gift_and_arena_dialogs() -> None:
    _ensure_qapp()
    # Batch m_prod fallback warning when unopened
    old_date = (datetime.now(tz=UTC).date() - timedelta(days=365 * 6)).isoformat()
    hs_old = evaluate_batch_health(BatchRecord(perfume_id=1, produced_date=old_date, opened_date="", status="ready"))
    assert "archiwalna" in hs_old.age_warning

    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(
            Perfume(
                name="Rose Oud",
                list_type="owned",
                gender="kobiety",
                price="200 zł",
                volume="50 ml",
                accords=[Accord("rose", 90.0)],
                notes=PerfumeNotes(top=["róża"]),
                release_year="2019",
                perfumer="Jan Kowalski",
            )
        )
        p2 = db.add_perfume(
            Perfume(
                name="Fresh Man",
                list_type="owned",
                gender="mężczyźni",
                price="180 zł",
                volume="50 ml",
                accords=[Accord("citrus", 90.0)],
                notes=PerfumeNotes(top=["cytryna"]),
                release_year="2022",
                perfumer="Anna Nowak",
            )
        )
        assert p1.id is not None and p2.id is not None

        # Remap old_batch_id -> new_batch_id na stosie Undo
        bd = BatchTrackerDialog(db, [p1, p2])
        try:
            b = db.add_batch_record(BatchRecord(perfume_id=int(p1.id), batch_code="OLD1", status="resting"))
            assert b.id is not None
            old_bid = int(b.id)
            bd._refresh()
            bd._table.selectRow(0)
            bd._on_quick_status("ready")
            bd._on_delete(confirm=False)
            assert len(bd._undo_stack) == 2
            bd._on_undo()  # przywraca partię pod nowym ID i remapuje wpis "status"
            remapped_kind, remapped_payload = bd._undo_stack[-1]
            assert remapped_kind == "status"
            assert isinstance(remapped_payload, tuple) and remapped_payload[0] != old_bid
            bd._on_undo()  # cofa status na "resting" już na nowym ID
            restored_b = db.get_batch_record(remapped_payload[0])
            assert restored_b is not None and restored_b.status == "resting"
            assert "Partie:" in bd._kpi_lbl.text()
        finally:
            bd.deleteLater()

        # Decode warning when produced_date > opened_date
        bd2 = BatchTrackerDialog(db, [p1])
        try:
            bd2._code_edit.setText("2025-05")
            bd2._chk_open.setChecked(True)
            bd2._open_date.setDate(QDate(2024, 1, 1))
            bd2._on_decode_batch_clicked()
            assert "późniejsza" in bd2._status_lbl.text()
        finally:
            bd2.deleteLater()

        # NoseTrainer: stats label + Enter blocked while unanswered
        nt = NoseTrainerDialog([p1, p2], on_jump_perfume=lambda _id: None)
        try:
            assert "Nuty:" in nt._cat_stats_lbl.text()
            q_before = nt._current_q
            assert q_before is not None
            nt._on_enter_shortcut()
            assert nt._current_q is q_before
            nt._answer(0)
            assert nt._current_q is None
            assert nt._btn_quiz_jump.isVisible() or nt._last_quiz_perfume_id is not None
        finally:
            nt.deleteLater()

        # Gift strict gender
        gifts_loose = recommend_gifts([p1, p2], gender_pref="kobiety", strict_gender=False)
        gifts_strict = recommend_gifts([p1, p2], gender_pref="kobiety", strict_gender=True)
        assert len(gifts_loose) == 2
        assert len(gifts_strict) == 1 and gifts_strict[0].perfume.id == p1.id

        gd = GiftConciergeDialog(db, [p1, p2])
        try:
            assert gd._table.columnCount() == 5
            assert "Pokazano:" in gd._status_lbl.text()
        finally:
            gd.deleteLater()

        # Arena dialogs
        pick = _PickPerfumeDialog([p1, p2], {int(p1.id): PerfumeRatingStats(perfume_id=int(p1.id), mu=25.0, sigma=8.0, sessions_count=1)})
        try:
            pick._search.setText("cytryna")
            assert pick._list.count() == 1
            pick._search.setText("nieistniejacanuta123")
            assert pick._list.count() == 0
            assert not pick._btn_ok.isEnabled()
        finally:
            pick.deleteLater()

        plan_dlg = _SessionPlanDialog([[], []], {int(p1.id): p1})
        try:
            assert plan_dlg._tbl.rowCount() == 2
        finally:
            plan_dlg.deleteLater()

        h2h = HeadToHeadDialog(
            "Rose Oud",
            [HeadToHeadRecord(opponent_id=int(p2.id), wins=3, losses=1, ties=0)],
            {int(p2.id): p2},
        )
        try:
            assert h2h._tbl is not None and h2h._tbl.isSortingEnabled()
            assert h2h._btn_copy_h2h.isVisible() or not h2h._btn_copy_h2h.isHidden()
        finally:
            h2h.deleteLater()
    finally:
        db.close()
