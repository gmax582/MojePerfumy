"""Testy regresyjne dla pakietu 17 poprawek i ulepszeń UX/QoL (v24)."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QComboBox, QWidget

from src.backup_merge import merge_worker_result, plan_backup_import, plan_extras_import
from src.collection_filter import matches_collection_filters
from src.database import PerfumeDatabase
from src.db_decant_studio_mixin import DecantOffer
from src.decant_studio import compute_offer_availability, format_stragan_listing, render_decant_pricelist_card
from src.declutter_analyzer import estimate_perfume_value_pln
from src.deduplicator import PerfumeMatchIndex
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNoteEntry, PerfumeNotes, Shop
from src.name_cleaner import clean_perfume_line
from src.parfumo_bridge import ParfumoBridgeServer
from src.price_watchlist import evaluate_watchlist_deals
from src.pricing import PriceHistoryPoint, build_price_summary, compute_price_trend
from src.ranking_engine import PerfumeRatingStats
from src.scent_atlas import ScentAtlasIndex
from src.taste_profile import compute_scent_map_2d
from src.tournament_engine import build_bracket_matches, render_champion_card
from src.ui.arena_slot_card import ArenaSlotCard
from src.ui.filter_options import sync_dynamic_combo_items
from src.ui.link_dialog import ManageLinksDialog
from src.ui.shop_picker_widget import validate_new_shop_name
from src.ui.widgets.toast import ToastNotification
from src.ui.widgets.wear_calendar import WearCalendarHeatmap
from src.weather_service import _describe_wmo_code, fetch_weather_for_city, last_weather_error
from src.year_review import build_year_review


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_v24_1_merge_worker_respects_cleared_sources_and_clears_error() -> None:
    fresh = Perfume(
        id=1,
        name="Alpha",
        list_type="owned",
        parfumo_url="https://www.parfumo.com/old",
        perfumehub_url="https://perfumehub.pl/old",
        enrichment_sources=["Fragrantica.pl", "Parfumo", "PerfumeHub"],
        enrichment_status="error",
        enrichment_error="HTTP 429",
        metrics=PerformanceMetrics(parfumo_scent=8.2, perfumehub_price_pln=300.0, perfumehub_price_per_100ml=300.0),
    )
    worker = Perfume(
        id=1,
        name="Alpha",
        list_type="owned",
        fragrantica_url="https://www.fragrantica.pl/perfumy/new-2.html",
        enrichment_sources=["Fragrantica.pl"],
        enrichment_status="error",
        enrichment_error="HTTP 429",
    )
    merged = merge_worker_result(
        worker,
        fresh,
        fetched_sources={"Fragrantica.pl"},
        cleared_sources={"Parfumo", "PerfumeHub"},
        manual_source="fragrantica",
    )
    assert "Parfumo" not in merged.enrichment_sources
    assert "PerfumeHub" not in merged.enrichment_sources
    assert merged.metrics.parfumo_scent is None
    assert merged.metrics.perfumehub_price_pln is None
    assert merged.enrichment_status == "done"
    assert merged.enrichment_error == ""


def test_v24_3_overwrite_preserves_private_fields_and_dedupes_notes() -> None:
    existing = Perfume(
        id=1,
        name="Dior Sauvage",
        list_type="owned",
        user_notes="Moja notatka",
        user_rating=8.5,
        tier="S",
        user_tags=["biuro"],
        volume="100 ml",
        item_kind="Flakon",
        price="350 zł",
        remaining_pct=75,
        image_local_path="C:/img/sauvage.jpg",
        image_url="https://img/s.jpg",
    )
    incoming_sparse = Perfume(id=None, name="Dior Sauvage", list_type="owned", brand="Dior")
    plan = plan_backup_import([incoming_sparse], [existing], [], strategy="overwrite")
    assert len(plan.to_update) == 1
    upd = plan.to_update[0]
    assert upd.user_notes == "Moja notatka"
    assert upd.user_rating == 8.5
    assert upd.tier == "S"
    assert upd.user_tags == ["biuro"]
    assert upd.volume == "100 ml"
    assert upd.price == "350 zł"
    assert upd.remaining_pct == 75
    assert upd.image_local_path == "C:/img/sauvage.jpg"

    # Różne formaty ISO tej samej notatki nie tworzą duplikatu
    existing_note = PerfumeNoteEntry(
        id=1, perfume_id=1, entry_type="start", content="Test", created_at="2026-01-05 08:30:00"
    )
    extras = plan_extras_import(
        [],
        [{"perfume_name": "Dior Sauvage", "list_type": "owned", "entry_type": "start", "content": "Test", "created_at": "2026-01-05T08:30:00"}],
        [existing],
        [],
        [existing_note],
    )
    assert len(extras.notes_to_add) == 0


def test_v24_4_parfumo_bridge_last_finished_stats_snapshot() -> None:
    bridge = ParfumoBridgeServer()
    bridge._skipped = 3
    bridge._no_metrics = 2
    bridge._active = True
    bridge._saved = 4
    stopped = bridge.stop_queue(emit_finished=False)
    assert stopped is True
    assert bridge.last_finished_stats() == (3, 2)
    assert bridge._skipped == 0 and bridge._no_metrics == 0


def test_v24_5_link_dialog_source_change_detaches_and_breaker_hint() -> None:
    _ensure_qapp()
    p = Perfume(id=1, name="Test", list_type="owned")
    breaker = MagicMock()
    breaker.remaining_seconds.return_value = (45.0, "HTTP 429", 429)
    dlg = ManageLinksDialog(p, breaker=breaker)
    try:
        dlg._active_search_source = "parfumo"
        dlg._on_candidates_ready([])
        assert "parfumo.com" in dlg._search_status.text()
        assert "429" in dlg._search_status.text()
        dlg._btn_search.setEnabled(False)
        dlg._on_search_source_changed()
        assert dlg._btn_search.isEnabled()
    finally:
        dlg.deleteLater()


def test_v24_6_name_cleaner_thousands_fiolka_and_sku_words() -> None:
    e1 = clean_perfume_line("Creed Aventus 100ml 1 250 zł")
    assert e1 is not None and e1.clean_name == "Creed Aventus" and e1.extracted_price == "1 250 zł"

    e2 = clean_perfume_line("Tom Ford Oud Wood 100ml 1\xa0250 zł")
    assert e2 is not None and e2.clean_name == "Tom Ford Oud Wood" and "250" in e2.extracted_price

    e3 = clean_perfume_line("Roja Elysium 100ml €1 200")
    assert e3 is not None and e3.clean_name == "Roja Elysium" and e3.extracted_price == "€1 200"

    e4 = clean_perfume_line("Fiolka 2ml Dior Sauvage")
    assert e4 is not None and "Sauvage" in e4.clean_name

    e5 = clean_perfume_line("Mancera Skunk 100ml")
    assert e5 is not None and e5.clean_name == "Mancera Skunk"

    e6 = clean_perfume_line("Azzaro Kodiak 100ml")
    assert e6 is not None and e6.clean_name == "Azzaro Kodiak"

    assert clean_perfume_line("Fiolki szklane 2 zł") is None


def test_v24_7_deduplicator_short_joined_keys_past_threshold() -> None:
    filler = [Perfume(id=i + 10, name=f"Filler Perfume Alpha{i} Omega{i}", list_type="owned") for i in range(30)]
    target = Perfume(id=1, name="No5", list_type="owned")
    idx = PerfumeMatchIndex([target, *filler])
    hit = idx.find_match_with_id("No 5", mode="smart")
    assert hit is not None and hit[0] == 1


def test_v24_8_no_price_filter_and_sorted_tag_dropdown() -> None:
    _ensure_qapp()
    p_priced_no_vol = Perfume(id=1, name="Priced", list_type="owned", price="250 zł", volume="")
    p_empty = Perfume(id=2, name="Empty", list_type="owned", price="", volume="")
    assert not matches_collection_filters(p_priced_no_vol, status_f="no_price")
    assert matches_collection_filters(p_empty, status_f="no_price")

    cb = QComboBox()
    sync_dynamic_combo_items(cb, ["zima", "biuro", "lato"], all_label="Wszystkie", sort_values=True)
    assert [cb.itemData(i) for i in range(cb.count())] == ["", "biuro", "lato", "zima"]


def test_v24_9_shop_picker_collapses_spaces() -> None:
    clean, err = validate_new_shop_name("Moj   Sklep", [Shop(id=1, name="Moj Sklep")])
    assert clean == "" and "już istnieje" in err


def test_v24_10_tournament_bracket_seeding_separates_top_two() -> None:
    parts = [Perfume(id=i, name=f"P{i}", list_type="owned") for i in range(1, 9)]
    matches = build_bracket_matches(parts)
    r0 = [m for m in matches if m.round_index == 0]
    assert len(r0) == 4
    # Seed #1 (id=1) w górnej połówce (m0/m1), Seed #2 (id=2) w dolnej połówce (m2/m3)
    top_ids = {r0[0].perfume_a_id, r0[0].perfume_b_id, r0[1].perfume_a_id, r0[1].perfume_b_id}
    bot_ids = {r0[2].perfume_a_id, r0[2].perfume_b_id, r0[3].perfume_a_id, r0[3].perfume_b_id}
    assert 1 in top_ids and 2 in bot_ids

    _ensure_qapp()
    img = render_champion_card("Bardzo Długa Nazwa Turnieju " * 4, parts[0])
    assert not img.isNull()


def test_v24_11_decant_studio_fractional_vol_csv_and_png_footer() -> None:
    _ensure_qapp()
    p = Perfume(id=1, name='A; "B"', list_type="owned", volume="50/100 ml", remaining_pct=50)
    offer = DecantOffer(id=1, perfume_id=1, price_per_ml=2.5, keep_ml=0.0, active=True)
    av = compute_offer_availability(offer, p, [])
    assert av.current_ml == 50.0 and av.available_ml == 50.0

    csv_txt = format_stragan_listing([av], fmt="csv", sizes_ml=(5, 60))
    assert '"A; ""B"""' in csv_txt
    assert "—" in csv_txt  # 60 ml > 50 ml dostępnych

    md_txt = format_stragan_listing([av], fmt="markdown", sizes_ml=(5,))
    assert "12.50 zł" in md_txt

    many = [
        compute_offer_availability(
            DecantOffer(id=i, perfume_id=i, price_per_ml=3.0, keep_ml=0.0, active=True),
            Perfume(id=i, name=f"Perf {i}", list_type="owned", volume="100 ml"),
            [],
        )
        for i in range(1, 28)
    ]
    png = render_decant_pricelist_card(many)
    assert not png.isNull()


def test_v24_12_price_watchlist_no_false_atl_and_pricing_decant_trend() -> None:
    p = Perfume(
        id=1,
        name="Flat Scent",
        list_type="wishlist",
        volume="100 ml",
        metrics=PerformanceMetrics(perfumehub_price_pln=300.0, perfumehub_volume_ml=100.0, perfumehub_price_per_100ml=300.0),
    )
    hits = evaluate_watchlist_deals(
        [p],
        alerts=[],
        drops_vs_avg={},
        list_history_cb=lambda _pid: [
            {"per_100ml": 300.0, "volume_ml": 100.0},
            {"per_100ml": 300.0, "volume_ml": 100.0},
        ],
    )
    assert not any(h.is_atl for h in hits)

    # Pojedyncza próbka 2 ml nie zawyża trendu flakonów
    pts = [
        PriceHistoryPoint(price_pln=24.0, volume_ml=2.0, per_100ml=1200.0, recorded_at="2026-01-03"),
        PriceHistoryPoint(price_pln=300.0, volume_ml=100.0, per_100ml=300.0, recorded_at="2026-01-02"),
        PriceHistoryPoint(price_pln=290.0, volume_ml=100.0, per_100ml=290.0, recorded_at="2026-01-01"),
    ]
    assert compute_price_trend(pts) is None

    # Sam ph_per100 bez price_pln wyświetla referencję w build_price_summary
    p_ref = Perfume(id=2, name="Ref", list_type="wishlist", metrics=PerformanceMetrics(perfumehub_price_per_100ml=250.0))
    summary = build_price_summary(p_ref)
    assert "250.00 zł / 100 ml" in summary.main_text


def test_v24_13_taste_pca_keeps_late_alpha_notes_atlas_year_review_declutter() -> None:
    notes_many = [f"aa_note_{i}" for i in range(12)] + ["wanilia"]
    p1 = Perfume(
        id=1,
        name="Vanilla One",
        list_type="owned",
        user_rating=9.0,
        accords=[Accord("Woody", 80.0)],
        notes=PerfumeNotes(base=notes_many),
    )
    p2 = Perfume(
        id=2,
        name="Vanilla Two",
        list_type="owned",
        user_rating=8.0,
        accords=[Accord("woody", 70.0)],
        notes=PerfumeNotes(top=["bergamotka"], base=["wanilia"]),
    )
    p1_b = Perfume(
        id=1,
        name="Vanilla One",
        list_type="owned",
        user_rating=9.0,
        accords=[Accord("Woody", 80.0)],
        notes=PerfumeNotes(top=["Bergamotka"], base=notes_many),
    )
    pts = compute_scent_map_2d([p1_b, p2])
    assert len(pts) == 2

    atlas = ScentAtlasIndex([p1_b, p2], arena_stats_by_id={1: PerfumeRatingStats(perfume_id=1, mu=30.0, sigma=5.0, sessions_count=3)})
    dos = atlas.get_dossier("note", "wanilia")
    assert dos is not None
    # Znormalizowane companions nie rozbijają "Bergamotka" i "bergamotka"
    berg_comps = [cnt for lbl, cnt in dos.companions if lbl.casefold() == "bergamotka"]
    assert berg_comps == [2]
    assert dos.avg_score is not None

    yr = build_year_review(
        [p1, p2],
        [
            PerfumeNoteEntry(id=1, perfume_id=1, entry_type="start", created_at="2026-01-01T10:00:00"),
            PerfumeNoteEntry(id=2, perfume_id=2, entry_type="start", created_at="2026-01-02T10:00:00"),
        ],
        [],
        [],
        year=2026,
    )
    assert yr.top_accords[0][1] == 2

    # Declutter rozpoznaje 'Dekant' / 'Fiolka'
    p_dek = Perfume(
        id=3,
        name="Sample",
        list_type="owned",
        item_kind="Dekant",
        volume="5 ml",
        metrics=PerformanceMetrics(perfumehub_price_pln=400.0, perfumehub_volume_ml=100.0),
    )
    assert estimate_perfume_value_pln(p_dek) == 20.0


def test_v24_14_weather_null_temp_and_freezing_wmo_codes() -> None:
    assert _describe_wmo_code(56) == "deszcz"
    assert _describe_wmo_code(66) == "deszcz"

    fake_geo = MagicMock()
    fake_geo.json.return_value = {"results": [{"name": "Warszawa", "latitude": 52.2, "longitude": 21.0, "country_code": "PL"}]}
    fake_fc = MagicMock()
    fake_fc.json.return_value = {"current": {"temperature_2m": None}}
    with patch("src.weather_service.requests.get", side_effect=[fake_geo, fake_fc]):
        w = fetch_weather_for_city("TestNullCity_v24", force=True)
    assert w is None
    assert "temperatury" in last_weather_error("TestNullCity_v24")


def test_v24_15_16_toast_clears_queue_calendar_hover_and_arena_left_button() -> None:
    _ensure_qapp()
    host = QWidget()
    host.show()
    toast = ToastNotification(host)
    try:
        called = []
        toast.show_message("Undo", action_label="Cofnij", on_action=lambda: called.append(1))
        toast.show_message("Queued")
        assert len(toast._pending_queue) == 1
        toast._on_action_clicked()
        assert called == [1]
        assert len(toast._pending_queue) == 0
        assert toast._action_btn.isHidden()
    finally:
        toast.deleteLater()
        host.close()
        host.deleteLater()

    cal = WearCalendarHeatmap()
    try:
        cal._last_hover_date = "2026-01-01"
        cal._rebuild_rects()
        assert cal._last_hover_date == ""
        assert cal.sizeHint().width() >= 470
    finally:
        cal.deleteLater()

    card = ArenaSlotCard(0)
    try:
        r_ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(2, 2),
            QPointF(2, 2),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
        with patch("src.ui.arena_slot_card.QInputDialog.getText") as mock_in:
            card._on_spot_label_clicked(r_ev)
            mock_in.assert_not_called()
    finally:
        card.deleteLater()


def test_v24_17_db_schema_new_indexes_exist() -> None:
    db = PerfumeDatabase(":memory:")
    try:
        idx_names = {
            row[0]
            for row in db._conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_decant_res_profile" in idx_names
        assert "idx_capsule_items_perfume" in idx_names
        assert "idx_layering_items_recipe" in idx_names
        assert "idx_layering_items_perfume" in idx_names
    finally:
        db.close()
