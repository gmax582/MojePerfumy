"""Testy regresyjne dla pakietu ulepszeń i poprawek UX/QoL (v27 — fale 1–3)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from src.collection_auditor import run_collection_health_audit
from src.collection_filter import filter_perfumes, matches_gender_filter, parse_search_query
from src.database import PerfumeDatabase
from src.db_decant_studio_mixin import DecantOffer
from src.db_transactions_mixin import LedgerTransaction
from src.decant_studio import compute_offer_availability
from src.dupe_finder import best_per_100ml
from src.ledger_analytics import apply_spray_deduction, compute_ledger_summary
from src.models import (
    Accord,
    CleanedPerfumeEntry,
    DuplicateMatch,
    PerformanceMetrics,
    Perfume,
    Shop,
    effective_perfumehub_price_per_100ml,
    parse_bottle_ml_state,
)
from src.order_optimizer import optimize_split_order
from src.pocket_html_exporter import build_pocket_html
from src.sotd_recommender import recommend_sotd
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.diagnostics_dialog import DiagnosticsDialog
from src.ui.filter_options import sort_perfumes_by_key
from src.ui.layering_lab_dialog import LayeringLabDialog
from src.ui.parfumo_sync_dialog import _missing_any_parfumo_all7, _missing_fragrantica_details
from src.ui.shop_dialogs import PasteShopOfferDialog
from src.ui.shop_tab import ShopTab
from src.ui.wear_log_tab import WearLogTab
from src.year_review import build_year_review, render_year_review_card


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_v27_1_shop_tab_status_filters_and_ph_price_cap() -> None:
    _ensure_qapp()
    p_notes = Perfume(id=1, name="Alpha", list_type="shop", shop_id=1, user_notes="piękny", item_kind="Odlewka", price="20 zł")
    p_plain = Perfume(
        id=2,
        name="Beta",
        list_type="shop",
        shop_id=1,
        user_rating=8.0,
        item_kind="Flakon",
        metrics=PerformanceMetrics(perfumehub_price_pln=180.0, perfumehub_volume_ml=100.0, perfumehub_price_per_100ml=180.0),
    )
    tab = ShopTab(get_owned_cb=lambda: [], get_wishlist_cb=lambda: [])
    tab.load_shop([p_notes, p_plain], haystack_cache={}, shops=[Shop(id=1, name="TestShop")], active_shop_id=1)

    for status_val, expected_names in (
        ("with_notes", ["Alpha"]),
        ("unrated", ["Alpha"]),
        ("rated", ["Beta"]),
        ("samples_decants", ["Alpha"]),
    ):
        idx = tab.status_filter.findData(status_val)
        assert idx >= 0
        tab.status_filter.setCurrentIndex(idx)
        tab.apply_filter(emit_if_same_id=False)
        assert [p.name for p in tab._last_shown] == expected_names

    tab.status_filter.setCurrentIndex(0)
    tab._max_price_spin.setValue(200.0)
    tab.apply_filter(emit_if_same_id=False)
    assert {p.name for p in tab._last_shown} == {"Alpha", "Beta"}


def test_v27_1_quoted_search_gender_votes_and_new_sorts() -> None:
    inc, exc = parse_search_query('"drzewo sandalowe" -"parfums de marly" -oud')
    assert inc == ["drzewo sandalowe"]
    assert exc == ["parfums de marly", "oud"]

    p1 = Perfume(
        id=1,
        name="Eau de Rose",
        brand="Other",
        gender="Unisex",
        release_year="2020",
        metrics=PerformanceMetrics(
            gender_votes={"male_unisex": 55.0},
            parfumo_sillage=6.0,
            parfumo_value=8.0,
            fragrantica_votes=500,
        ),
    )
    p2 = Perfume(
        id=2,
        name="Layton",
        brand="Parfums de Marly",
        gender="Unisex",
        release_year="2024",
        metrics=PerformanceMetrics(parfumo_sillage=9.0, perfumehub_price_pln=900.0),
    )
    assert matches_gender_filter(p1, "male_unisex") is True
    assert matches_gender_filter(p2, "male_unisex") is False

    res = filter_perfumes([p1, p2], query='-"parfums de marly"')
    assert [p.name for p in res] == ["Eau de Rose"]

    assert [p.name for p in sort_perfumes_by_key([p1, p2], "sillage")] == ["Layton", "Eau de Rose"]
    assert [p.name for p in sort_perfumes_by_key([p1, p2], "release_year")] == ["Layton", "Eau de Rose"]
    assert [p.name for p in sort_perfumes_by_key([p1, p2], "parfumo_value")] == ["Eau de Rose", "Layton"]


def test_v27_6_wear_log_tab_sorting_selection_and_weather_search() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Dior Sauvage", list_type="owned"))
        assert p.id is not None
        n1 = db.add_perfume_note(int(p.id), "pierwszy", entry_type="start", created_at="2026-01-02T09:00:00")
        n2 = db.add_perfume_note(int(p.id), "drugi", entry_type="note", created_at="2025-12-05T10:00:00")
        assert n1.id is not None and n2.id is not None
        db.record_wear_weather(int(n2.id), 12.0, humidity_pct=80.0, condition="deszcz", location_name="Kraków")

        tab = WearLogTab(
            get_all_perfumes_cb=lambda: db.list_perfumes("owned"),
            get_all_notes_cb=lambda: db.list_all_perfume_notes(),
        )
        tab.set_database(db)
        idx_all = tab._range_combo.findData(0)
        if idx_all >= 0:
            tab._range_combo.setCurrentIndex(idx_all)
        tab.refresh()
        # Sortuj po dacie rosnąco — starszy wpis ("drugi", 2025-12-05) musi być w wierszu 0
        tab.table.sortItems(0, Qt.SortOrder.AscendingOrder)
        tab.table.selectRow(0)
        tab.table.setCurrentCell(0, 0)
        sel = tab._selected_entry()
        assert sel is not None
        assert sel[0].content == "drugi"

        tab._search_edit.setText("krakow")
        tab.apply_filters()
        assert tab.table.rowCount() == 1
        assert "drugi" in tab.table.item(0, 4).text()
    finally:
        db.close()


def test_v27_11_partial_bottle_ml_state_decant_and_ledger() -> None:
    assert parse_bottle_ml_state("30/100ml", 100) == (30.0, 100.0)
    assert parse_bottle_ml_state("30/100ml", 30) == (30.0, 100.0)
    assert parse_bottle_ml_state("30/100ml", 29) == (29.0, 100.0)
    assert parse_bottle_ml_state("30/100ml", 20) == (20.0, 100.0)
    assert parse_bottle_ml_state("30/100ml", 0) == (0.0, 100.0)

    p = Perfume(id=10, name="Partial", list_type="owned", volume="30/100ml", remaining_pct=20)
    off = DecantOffer(id=1, perfume_id=10, price_per_ml=5.0, keep_ml=0.0, active=True)
    avail = compute_offer_availability(off, p, [])
    assert avail.current_ml == 20.0
    assert avail.available_ml == 20.0

    # gift_in ma basis = 0.0 zamiast fantomowego CPW
    p_gift = Perfume(id=11, name="Gift", list_type="owned", volume="100ml", price="400 zł", remaining_pct=100)
    tx_gift = LedgerTransaction(id=1, perfume_id=11, tx_type="gift_in", status="completed", amount_pln=0.0, tx_date="2026-01-01")
    summary = compute_ledger_summary([tx_gift], [p, p_gift], wear_counts={10: 1, 11: 4})
    by_pid = {r.perfume.id: r for r in summary.cpw_rows}
    assert by_pid[10].remaining_ml == 20.0
    assert by_pid[11].basis_price_pln == 0.0

    db = PerfumeDatabase(":memory:")
    try:
        sp = db.add_perfume(Perfume(name="SprayPartial", list_type="owned", volume="30/100ml", remaining_pct=29))
        assert sp.id is not None
        ok1, _ = apply_spray_deduction(db, int(sp.id), 5)
        ok2, _ = apply_spray_deduction(db, int(sp.id), 5)
        assert not ok1 and ok2
        fresh = db.get_perfume(int(sp.id))
        assert fresh is not None and fresh.remaining_pct == 28
    finally:
        db.close()


def test_v27_13_deals_center_current_row_fallback_and_price_history() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(
            Perfume(
                name="DealTest",
                list_type="wishlist",
                metrics=PerformanceMetrics(perfumehub_price_pln=150.0, perfumehub_volume_ml=100.0, perfumehub_price_per_100ml=150.0),
            )
        )
        assert p.id is not None
        db.upsert_price_alert(int(p.id), target_per_100ml=200.0, min_drop_pct=5.0, enabled=True)
        dlg = DealsCenterDialog(db, [p])
        if dlg._table.rowCount() > 0:
            dlg._table.setCurrentCell(0, 0)
            dlg._table.clearSelection()
            rows_data = dlg._selected_deal_rows_data()
            assert rows_data and rows_data[0][0] == int(p.id)
    finally:
        db.close()


def test_v27_15_pocket_html_privacy_strips_price_and_remaining() -> None:
    p = Perfume(
        id=1,
        name="Secret",
        list_type="owned",
        tier="S",
        user_rating=9.5,
        user_notes="prywatne",
        price="799 zł",
        remaining_pct=42,
    )
    html_no_priv = build_pocket_html([p], include_private_notes=False)
    m = re.search(r"const DATA=(\[.*?\]);", html_no_priv, re.DOTALL)
    assert m is not None
    records = json.loads(m.group(1))
    assert records[0]["pr"] == ""
    assert records[0]["r"] is None
    assert records[0]["t"] == ""
    assert records[0]["un"] == ""


def test_v27_15_parfumo_sync_checks() -> None:
    p_missing_sillage = Perfume(
        id=1,
        name="NoSillage",
        parfumo_url="https://www.parfumo.com/Perfumes/X/Y",
        metrics=PerformanceMetrics(
            parfumo_scent=8.0,
            parfumo_scent_votes=50,
            parfumo_longevity=8.0,
            parfumo_masculine=60.0,
            parfumo_modern=70.0,
            parfumo_bottle=7.0,
            parfumo_value=7.5,
        ),
    )
    assert _missing_any_parfumo_all7(p_missing_sillage) is True

    p_stub = Perfume(
        id=2,
        name="Stub",
        fragrantica_url="https://www.fragrantica.pl/perfumy/X/Y-1.html",
        enrichment_sources=["Fragrantica.pl"],
    )
    assert _missing_fragrantica_details(p_stub) is True


def test_v27_16_auditor_layering_and_diagnostics(tmp_path: Path) -> None:
    _ensure_qapp()
    p_bottle = Perfume(id=1, name="Aventus", list_type="owned", item_kind="Flakon", volume="100ml")
    p_decant = Perfume(id=2, name="Aventus", list_type="owned", item_kind="Dekant", volume="10ml")
    rep = run_collection_health_audit([p_bottle, p_decant])
    dups = [i for i in rep.issues if i.category == "duplicate"]
    assert dups and dups[0].severity == "low"

    db_path = tmp_path / "mp.db"
    db = PerfumeDatabase(db_path)
    try:
        prof2 = db.create_profile("Drugi")
        assert prof2.id is not None
        img_file = db.images_dir / "bottle_other.png"
        db.images_dir.mkdir(parents=True, exist_ok=True)
        img_file.write_bytes(b"png")
        db.add_perfume(Perfume(name="Other", list_type="owned", image_local_path=str(img_file)), profile_id=int(prof2.id))
        dlg = DiagnosticsDialog(
            db_path=db_path,
            active_profile=db.get_active_profile(),
            profiles_count=2,
            owned_count=0,
            wishlist_count=0,
            circuit_blocks={},
            db=db,
        )
        assert dlg._chk_warn_only.isChecked() is False
        dlg._level_combo.setCurrentIndex(1)
        assert dlg._chk_warn_only.isChecked() is True
        dlg._chk_warn_only.setChecked(False)
        assert dlg._level_combo.currentIndex() == 0

        lab = LayeringLabDialog(db, [p_bottle, p_decant])
        lab._refresh()
        assert lab._table.isSortingEnabled() is True
    finally:
        db.close()


def test_v27_10_17_optimizer_per_100ml_sotd_and_year_review() -> None:
    shop_a = Shop(id=1, name="ShopA", shipping_cost_pln=15.0, free_shipping_threshold_pln=300.0)
    shop_b = Shop(id=2, name="ShopB", shipping_cost_pln=15.0, free_shipping_threshold_pln=300.0)
    tgt = Perfume(id=1, name="TestSc", list_type="wishlist", item_kind="Flakon")
    small = Perfume(id=2, name="TestSc", list_type="shop", shop_id=1, item_kind="Flakon", volume="30 ml", price="180 zł")
    large = Perfume(id=3, name="TestSc", list_type="shop", shop_id=2, item_kind="Flakon", volume="100 ml", price="240 zł")

    plans_total = optimize_split_order([tgt], [shop_a, shop_b], [small, large], optimize_by="total")
    assert plans_total[0].groups[0].items[0].offer.id == 2
    plans_p100 = optimize_split_order([tgt], [shop_a, shop_b], [small, large], optimize_by="per_100ml")
    assert plans_p100[0].groups[0].items[0].offer.id == 3
    msg = plans_total[0].format_seller_message(plans_total[0].groups[0])
    assert "do darmowej wysyłki" in msg

    p_sotd_ok = Perfume(id=10, name="CitrusFresh", accords=[Accord(name="citrus", percentage=80.0)], user_tags=["Biuro"])
    p_sotd_oud = Perfume(id=11, name="CitrusOud", accords=[Accord(name="citrus", percentage=80.0), Accord(name="oud", percentage=90.0)], user_tags=["Biuro"])
    recs = recommend_sotd([p_sotd_ok, p_sotd_oud], tag="Biuro -oud", top_k=5)
    assert [r.perfume.name for r in recs] == ["CitrusFresh"]

    pm = PerformanceMetrics(perfumehub_best_per_100ml=250.0, perfumehub_price_per_100ml=300.0)
    assert effective_perfumehub_price_per_100ml(pm) == 250.0
    assert best_per_100ml(Perfume(id=5, name="X", metrics=PerformanceMetrics(perfumehub_price_pln=150.0, perfumehub_volume_ml=50.0))) == 300.0

    rep = build_year_review([], [], [], [], year=2026)
    img = render_year_review_card(rep)
    assert not img.isNull()


def test_v27_5_paste_shop_override_key_stable() -> None:
    _ensure_qapp()
    m1 = DuplicateMatch(
        entry=CleanedPerfumeEntry(raw_line="Dior Sauvage 10ml", clean_name="Dior Sauvage", search_query="Dior Sauvage", source_line_no=1),
        matched_against="Dior Sauvage",
        match_source="collection",
        similarity=1.0,
        reason="exact",
    )
    m2 = DuplicateMatch(
        entry=CleanedPerfumeEntry(raw_line="Dior Sauvage 10ml", clean_name="Dior Sauvage", search_query="Dior Sauvage", source_line_no=5),
        matched_against="Dior Sauvage",
        match_source="collection",
        similarity=1.0,
        reason="exact",
    )
    assert PasteShopOfferDialog._match_key(m1) == PasteShopOfferDialog._match_key(m2)
