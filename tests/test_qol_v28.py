"""Testy regresyjne i funkcjonalne dla v28 (plan_v28.md)."""

from __future__ import annotations

import os
import random
import sqlite3
from datetime import date, time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.batch_tracker import evaluate_batch_health
from src.capsule_planner import generate_capsule_plan
from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord
from src.db_decant_studio_mixin import DecantOffer
from src.db_transactions_mixin import LedgerTransaction
from src.decant_studio import compute_offer_availability, format_stragan_listing, render_decant_pricelist_pages
from src.discovery import DiscoveryCriteria, matches_fragrantica_criteria
from src.ical_exporter import build_rotation_ics, build_wear_history_ics
from src.lan_companion import LanCompanionServer
from src.models import (
    Accord,
    PerformanceMetrics,
    Perfume,
    PerfumeNoteEntry,
    Shop,
    validate_shop_store_url,
)
from src.ui.batch_action_bar import BatchActionBar
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.calendar_export_dialog import CalendarExportDialog
from src.ui.decant_labels_dialog import DecantLabelsDialog
from src.ui.declutter_dialog import DeclutterDialog
from src.ui.filter_options import format_perfumes_for_clipboard
from src.ui.ledger_dialog import LedgerDialog
from src.ui.order_optimizer_dialog import OrderOptimizerDialog
from src.ui.perfumehub_import_dialog import PerfumeHubImportDialog
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.saved_views import (
    format_saved_view_tooltip,
    move_saved_view,
    profile_pref_key,
    read_profile_pref,
)
from src.ui.shop_dialogs import PasteShopOfferDialog
from src.ui.shopping_cart_dialog import ShoppingCartDialog
from src.ui.tabular_import_dialog import TabularImportDialog
from src.ui.tournament_dialog import TournamentDialog
from src.ui.wishlist_tab import WishlistAndDedupeTab
from src.year_review import build_year_review


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_v28_db_migration_store_url_and_validation(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    # Utwórz pełną bazę i cofnij tabelę shops do schematu sprzed v28 (bez kolumny store_url)
    with PerfumeDatabase(db_path) as db_init:
        db_init.create_shop("LegacyShop", notes="ok")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA legacy_alter_table = ON")
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("ALTER TABLE shops RENAME TO shops_new")
    conn.execute(
        """
        CREATE TABLE shops (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            shipping_cost_pln REAL NOT NULL DEFAULT 0.0,
            free_shipping_threshold_pln REAL DEFAULT NULL,
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "INSERT INTO shops (id, profile_id, name, notes, shipping_cost_pln, free_shipping_threshold_pln, created_at, updated_at) "
        "SELECT id, profile_id, name, notes, shipping_cost_pln, free_shipping_threshold_pln, created_at, updated_at FROM shops_new"
    )
    conn.execute("DROP TABLE shops_new")
    conn.commit()
    conn.close()

    with PerfumeDatabase(db_path) as db:
        cols = {row[1] for row in db._conn.execute("PRAGMA table_info(shops)").fetchall()}
        assert "store_url" in cols
        created = db.create_shop("NewShop", notes="test", store_url="https://example.com/shop")
        assert created.store_url == "https://example.com/shop"
        fetched = db.get_shop(int(created.id))
        assert fetched is not None and fetched.store_url == "https://example.com/shop"

    assert validate_shop_store_url("https://example.com/a") == "https://example.com/a"
    assert validate_shop_store_url("") == ""
    with pytest.raises(ValueError):
        validate_shop_store_url("javascript:alert(1)")
    with pytest.raises(ValueError):
        validate_shop_store_url("file:///C:/Windows/System32")


def test_v28_saved_views_helpers() -> None:
    assert profile_pref_key("smart_views", 3) == "smart_views_p3"
    assert profile_pref_key("smart_views", None) == "smart_views"

    store = {"k": "global_val", "k_p2": "prof2_val"}
    getter = lambda key, default="": store.get(key, default)  # noqa: E731
    assert read_profile_pref(getter, "k", 2) == "prof2_val"
    assert read_profile_pref(getter, "k", 5) == "global_val"

    tip1 = format_saved_view_tooltip({"query": "dior", "time_of_day": "night", "tier": "S"})
    tip2 = format_saved_view_tooltip({"q": "ysl", "time": "day"})
    assert "Szukaj: dior" in tip1 and "Pora dnia: Noc / Wieczór" in tip1 and "Tier: S" in tip1
    assert "Szukaj: ysl" in tip2 and "Pora dnia: Dzień" in tip2

    views = [{"name": "A"}, {"name": "B"}, {"name": "C"}]
    assert [v["name"] for v in move_saved_view(views, 1, -1)] == ["B", "A", "C"]
    assert [v["name"] for v in move_saved_view(views, 1, 1)] == ["A", "C", "B"]
    assert [v["name"] for v in move_saved_view(views, 0, -1)] == ["A", "B", "C"]


@pytest.mark.usefixtures("qapp")
def test_v28_batch_bar_and_clipboard_formats() -> None:
    bar = BatchActionBar(list_type="owned")
    emitted: list[object] = []
    bar.setRatingRequested.connect(emitted.append)
    bar.set_selected_tags(["zima", "biuro"])
    assert hasattr(bar, "setRatingRequested")
    bar.setRatingRequested.emit(8.5)
    assert emitted == [8.5]
    bar.close()

    p = Perfume(
        id=1,
        name="Sauvage",
        brand="Dior",
        volume="100 ml",
        price="400 zł",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html",
    )
    assert "Sauvage" in format_perfumes_for_clipboard([p], "plain")
    assert "400 zł" in format_perfumes_for_clipboard([p], "details")
    assert "fragrantica.pl" in format_perfumes_for_clipboard([p], "links")


@pytest.mark.usefixtures("qapp")
def test_v28_paste_shop_and_wishlist_dedupe() -> None:
    owned = [Perfume(id=1, name="Dior Sauvage", list_type="owned")]
    dlg = PasteShopOfferDialog(owned, [])
    try:
        assert dlg._kept_table.columnCount() == 5
        assert dlg._mode_combo.count() == 3
        dlg._text_edit.setPlainText("Dior Sauvage 100ml - 350 zł\nUnique Scent 50ml - 200 zł")
        dlg._recompute_preview()
        dlg._set_all_duplicates_skipped(False)
        assert dlg._kept_table.rowCount() == 2
        assert dlg._kept_table.item(1, 0).text().startswith("↩ ")
        dlg._kept_table.item(1, 0).setText("↩ Dior Sauvage Edited")
        entry = dlg._kept_table.item(1, 0).data(Qt.ItemDataRole.UserRole)
        assert entry.clean_name == "Dior Sauvage Edited"
    finally:
        dlg.close()

    wl = WishlistAndDedupeTab(get_owned_cb=lambda: [], get_wishlist_cb=lambda: [])
    try:
        assert hasattr(wl, "_chk_rm_owned")
        assert wl._kept_table.columnCount() == 7
    finally:
        wl.close()


@pytest.mark.usefixtures("qapp")
def test_v28_tabular_and_bulk_import(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "imp.db") as db:
        db.add_perfume(Perfume(name="Dior Homme", brand="Dior", list_type="owned"))
        csv_path = tmp_path / "sample.csv"
        csv_path.write_text("Nazwa;Rok\nDior Homme;2011\nNowy Zapach;2024\n", encoding="utf-8-sig")
        dlg = TabularImportDialog(db)
        try:
            assert hasattr(dlg, "_enc_combo")
            assert dlg._dup_combo.findData("overwrite") >= 0
            dlg.load_file(str(csv_path))
            assert dlg._preview.rowCount() >= 2
            dlg._update_dry_run_preview()
            assert dlg._preview.item(0, 0) is not None
        finally:
            dlg.close()

    bulk = BulkImportTab(get_existing_cb=lambda: [])
    try:
        assert hasattr(bulk, "_preview_search")
        assert bulk._dup_mode_combo.findData("merge_empty") >= 0
    finally:
        bulk.close()


@pytest.mark.usefixtures("qapp")
def test_v28_ph_import_and_discovery_exclude() -> None:
    store = {"ph_import_prefs": '{"limit": 15}'}
    dlg = PerfumeHubImportDialog(
        [],
        get_setting_cb=lambda k, d="": store.get(k, d),
        set_setting_cb=lambda k, v: store.__setitem__(k, v),
        profile_id=7,
    )
    try:
        assert dlg._table.columnCount() == 9
        assert hasattr(dlg, "_url_combo")
    finally:
        dlg.close()

    cand_bad = {
        "official_name": "Oud Wood",
        "accords": [Accord(name="oud", percentage=100.0)],
        "fragrantica_rating": 4.4,
        "fragrantica_votes": 1200,
        "gender": "Unisex",
    }
    cand_ok = {
        "official_name": "Fresh Vetiver",
        "accords": [Accord(name="citrus", percentage=100.0)],
        "fragrantica_rating": 4.4,
        "fragrantica_votes": 1200,
        "gender": "Unisex",
    }
    crit = DiscoveryCriteria(allowed_genders=set(), min_rating=4.0, min_votes=100, exclude_accords="oud")
    ok_bad, reason_bad = matches_fragrantica_criteria(cand_bad, crit)
    ok_good, _reason_good = matches_fragrantica_criteria(cand_ok, crit)
    assert not ok_bad and reason_bad == "accords"
    assert ok_good


@pytest.mark.usefixtures("qapp")
def test_v28_order_optimizer_and_shopping_cart() -> None:
    shop_a = Shop(id=1, name="Shop A", shipping_cost_pln=15.0)
    shop_b = Shop(id=2, name="Shop B", shipping_cost_pln=20.0)
    t1 = Perfume(id=10, name="Alpha", list_type="wishlist", item_kind="Flakon")
    o_a = Perfume(id=101, name="Alpha", list_type="shop", shop_id=1, shop_name="Shop A", item_kind="Flakon", price="200 zł", volume="100 ml")
    o_b = Perfume(id=102, name="Alpha", list_type="shop", shop_id=2, shop_name="Shop B", item_kind="Flakon", price="210 zł", volume="100 ml")
    opt = OrderOptimizerDialog([t1], [shop_a, shop_b], [o_a, o_b])
    try:
        assert opt._plans and opt._plans[0].groups[0].shop.id == 1
        opt._on_override_shop_changed(10, 2)
        assert opt._last_rendered_plan is not None
        assert opt._last_rendered_plan.groups[0].shop.id == 2
        opt._on_shop_filter_toggled(2, False)
        assert 2 in opt._excluded_shop_ids
    finally:
        opt.close()

    ph_only = Perfume(
        id=201,
        name="PH Item",
        list_type="shop",
        shop_id=1,
        item_kind="Flakon",
        volume="100 ml",
        metrics=PerformanceMetrics(perfumehub_price_pln=300.0, perfumehub_volume_ml=100.0),
    )
    cart = ShoppingCartDialog([ph_only], initial_selected_ids={201}, initial_allow_ph_fallback=False, initial_qty_map={201: 2})
    try:
        assert cart._table.columnCount() == 10
        assert "bez ceny: 1" in cart._summary_lbl.text()
    finally:
        cart.close()


@pytest.mark.usefixtures("qapp")
def test_v28_decant_studio_and_labels(tmp_path: Path) -> None:
    p = Perfume(id=1, name="Aventus", brand="Creed", list_type="owned", volume="100 ml", item_kind="Flakon")
    p_low = Perfume(id=2, name="Aventus Low", brand="Creed", list_type="owned", volume="2/100 ml", item_kind="Flakon")
    offer_ok = DecantOffer(id=1, perfume_id=1, price_per_ml=10.0, active=True)
    offer_low = DecantOffer(id=2, perfume_id=2, price_per_ml=10.0, active=True)
    av_ok = compute_offer_availability(offer_ok, p, [])
    av_low = compute_offer_availability(offer_low, p_low, [])

    txt_glass = format_stragan_listing([av_ok, av_low], include_glass=True, include_low_ml=False, sizes_ml=(5, 10))
    assert "5ml: 53 zł" in txt_glass
    assert "resztka" not in txt_glass

    many = [av_ok] * 26
    pages = render_decant_pricelist_pages(many, sizes_ml=(5, 10), include_glass=True, page_size=24)
    assert len(pages) == 2

    with PerfumeDatabase(tmp_path / "lbl.db") as db:
        pf = db.add_perfume(Perfume(name="Naxos", brand="Xerjoff", list_type="owned", volume="100 ml"))
        off = db.upsert_decant_offer(int(pf.id), price_per_ml=8.0)
        db.add_decant_reservation(int(off.id), "Jan", 5.0)
        dlg = DecantLabelsDialog([pf], db=db, start_from_reservations=True)
        try:
            assert dlg._notes_mode_combo.findData("accords") >= 0
            assert dlg._list.count() == 1
            dlg._chk_show_buyer.setChecked(False)
            dlg._exit_custom_mode()
            assert isinstance(dlg._list.item(0).data(Qt.ItemDataRole.UserRole), Perfume)
        finally:
            dlg.close()


@pytest.mark.usefixtures("qapp")
def test_v28_batch_tracker_declutter_ledger(tmp_path: Path) -> None:
    p = Perfume(id=1, name="Bergamot", list_type="owned", accords=[Accord(name="citrus", percentage=100.0)])
    br = BatchRecord(perfume_id=1, batch_code="B1", opened_date="2025-01-01", status="ready")
    health_default = evaluate_batch_health(br, p, today=date(2026, 6, 1), pao_fresh_months=36, pao_other_months=60, rest_months=2)
    health_strict = evaluate_batch_health(br, p, today=date(2026, 6, 1), pao_fresh_months=12, pao_other_months=60, rest_months=2)
    assert health_default.age_warning == ""
    assert "PAO ~12" in health_strict.age_warning

    with PerfumeDatabase(tmp_path / "tools.db") as db:
        pf = db.add_perfume(Perfume(name="Scent A", list_type="owned"))
        bt = BatchTrackerDialog(db, [pf])
        try:
            assert hasattr(bt, "_pao_panel")
            assert hasattr(bt, "_btn_compare_batches")
        finally:
            bt.close()

        lg = LedgerDialog(db, [pf])
        try:
            assert lg._tabs.count() == 3
        finally:
            lg.close()

    dec = DeclutterDialog([p])
    try:
        assert hasattr(dec, "_kind_filter_combo")
    finally:
        dec.close()


def test_v28_capsule_planner_and_ical() -> None:
    p1 = Perfume(id=1, name="Sample A", list_type="owned", item_kind="Próbka", volume="2 ml", tier="A")
    p2 = Perfume(id=2, name="Bottle B", list_type="owned", item_kind="Flakon", volume="100 ml", tier="A")
    plan = generate_capsule_plan([p1, p2], kind="travel", count=2, days=3, rng=random.Random(42), avoid_ids={2})
    assert plan and plan[0].perfume.id == 1

    rot_ics = build_rotation_ics(
        [p1, p2],
        start_date=date(2026, 12, 1),
        days=2,
        morning_time=time(8, 0),
        role_labels_by_id={1: "Wieczór"},
    )
    assert "Wieczór" in rot_ics

    empty_hist = build_wear_history_ics(
        [PerfumeNoteEntry(id=1, perfume_id=1, entry_type="start", content="test", created_at="2026-12-01T10:00:00")],
        {1: p1},
        entry_types=(),
    )
    assert "BEGIN:VEVENT" not in empty_hist

    hist_ics = build_wear_history_ics(
        [PerfumeNoteEntry(id=2, perfume_id=1, entry_type="opening", content="cytrusy", created_at="2026-12-01T10:00:00")],
        {1: p1},
        entry_types=("opening",),
    )
    assert "[Otwarcie]" in hist_ics


@pytest.mark.usefixtures("qapp")
def test_v28_year_review_lan_calendar_arena_tournament(tmp_path: Path) -> None:
    p = Perfume(
        id=1,
        name="Iris",
        list_type="owned",
        item_kind="Flakon",
        user_notes="x" * 700,
        metrics=PerformanceMetrics(seasons={"winter": 80.0}),
    )
    txs = [
        LedgerTransaction(id=1, perfume_id=1, tx_type="buy", amount_pln=300.0, tx_date="2026-05-01"),
        LedgerTransaction(id=2, perfume_id=None, tx_type="shipping", amount_pln=15.0, tx_date="2026-05-01"),
        LedgerTransaction(id=3, perfume_id=1, tx_type="sell", amount_pln=100.0, tx_date="2026-06-01"),
    ]
    rep = build_year_review([p], [], [], txs, year=2026)
    assert rep.shipping_pln == 15.0
    assert rep.net_pln == 215.0

    srv = LanCompanionServer()
    srv.set_items_snapshot([p])
    snap = srv.snapshot_items()
    assert snap[0]["item_kind"] == "Flakon"
    assert snap[0]["seasons"]["winter"] == 80.0
    assert snap[0]["user_notes"].startswith("x" * 600) and len(snap[0]["user_notes"]) <= 601
    assert srv.request_count == 0
    srv.record_request("GET /api/items")
    assert srv.request_count == 1

    cal = CalendarExportDialog([p])
    try:
        cal._chk_alarms.setChecked(False)
        assert not cal._alarm1_h.isEnabled()
        cal._chk_alarms.setChecked(True)
        assert cal._alarm1_h.isEnabled()
    finally:
        cal.close()

    with PerfumeDatabase(tmp_path / "arena.db") as db:
        pf = db.add_perfume(p)
        arena = RankingArenaTab(db, lambda _lt: [pf])
        try:
            arena.refresh_all() if hasattr(arena, "refresh_all") else None
            if hasattr(arena, "_ranking_season_combo"):
                idx_w = arena._ranking_season_combo.findData("winter")
                if idx_w >= 0:
                    arena._ranking_season_combo.setCurrentIndex(idx_w)
            arena._apply_ranking_filters()
        finally:
            arena.close()

        pf2 = db.add_perfume(Perfume(name="Oud", list_type="owned"))
        trn = TournamentDialog(db, [pf, pf2])
        try:
            trn._chk_feed_arena.setChecked(True)
            trn._on_create_tournament()
            assert "[Arena BT: WŁ.]" in trn._status_lbl.text()
            trn._chk_feed_arena.setChecked(False)
            trn._on_create_tournament()
            assert "[Arena BT: WYŁ.]" in trn._status_lbl.text()
        finally:
            trn.close()
