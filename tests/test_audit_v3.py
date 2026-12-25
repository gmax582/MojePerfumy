"""Testy regresyjne dla poprawek audytu v3 (błędy krytyczne, integralność, wydajność, UX)."""

from __future__ import annotations

import json
import threading

import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QWidget

from src.backup_merge import plan_backup_import
from src.collection_filter import filter_perfumes
from src.database import PerfumeDatabase
from src.enrichment.http_client import HttpClient
from src.enrichment.parfumo import parse_parfumo_text
from src.enrichment.scoring import _score_candidate
from src.enrichment.service import PerfumeEnricher
from src.exporter import import_from_json_full
from src.models import (
    Perfume,
    format_elapsed_duration,
    parse_note_timestamp,
    parse_price_pln,
)
from src.name_cleaner import clean_perfume_line
from src.ranking_engine import RankingSession, RankingSessionItem, compute_rankings
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.main_window import MainWindow
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.widgets.pixmap_cache import PixmapCache
from src.ui.widgets.toast import ToastNotification


def test_http_client_thread_local_sessions():
    client = HttpClient(min_interval_sec=0.0, verify_dns=False)
    main_sess = client.session
    worker_sessions: list[object] = []

    def _worker() -> None:
        worker_sessions.append(client.session)

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert len(worker_sessions) == 2
    assert worker_sessions[0] is not main_sess
    assert worker_sessions[1] is not main_sess
    assert worker_sessions[0] is not worker_sessions[1]
    client.close()


def test_import_from_json_full_null_extras_no_crash():
    payload = json.dumps(
        {
            "profile": "Test",
            "perfumes": [{"name": "Dior Sauvage"}],
            "ranking_sessions": None,
            "perfume_notes": None,
        }
    )
    perfumes, profile, sessions, notes = import_from_json_full(payload)
    assert len(perfumes) == 1
    assert profile == "Test"
    assert sessions == []
    assert notes == []


def test_wear_analytics_latest_non_start_and_negative_tz():
    dt_neg = parse_note_timestamp("2026-05-01T14:30:00-05:00")
    dt_utc = parse_note_timestamp("2026-05-01T21:30:00Z")
    assert dt_neg is not None and dt_neg.tzinfo is None
    assert dt_utc is not None and dt_utc.tzinfo is None
    assert format_elapsed_duration("2026-05-01T14:30:00-05:00", "2026-05-01T21:30:00Z") == "+2h 00m"

    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Bleu de Chanel"))
        assert p.id is not None
        db.add_perfume_note(p.id, "Starsza uwaga", entry_type="note", created_at="2026-04-01T10:00:00")
        db.add_perfume_note(p.id, "Nowsza uwaga", entry_type="note", created_at="2026-05-10T18:00:00")
        summary = db.get_wear_analytics()
        assert p.id not in summary.last_worn_at
        assert summary.last_note_at[p.id] == "2026-05-10T18:00:00"
    finally:
        db.close()


def test_ranking_podiums_top2_tie_handling():
    perfumes = [Perfume(id=i, name=f"P{i}") for i in range(1, 5)]
    # Remis (1, 1, 3, 3): pozycje 3 nie powinny dostać Top-2!
    sess_a = RankingSession(
        id=1,
        status="completed",
        group_size=4,
        items=[
            RankingSessionItem(perfume_id=1, slot_index=0, rank_place=1),
            RankingSessionItem(perfume_id=2, slot_index=1, rank_place=1),
            RankingSessionItem(perfume_id=3, slot_index=2, rank_place=3),
            RankingSessionItem(perfume_id=4, slot_index=3, rank_place=3),
        ],
    )
    stats, _ = compute_rankings(perfumes, [sess_a])
    by_id = {s.perfume_id: s for s in stats}
    assert by_id[1].podiums_top2 == 1
    assert by_id[2].podiums_top2 == 1
    assert by_id[3].podiums_top2 == 0
    assert by_id[4].podiums_top2 == 0


def test_targeted_orphan_cleanup_preserves_inflight_images(tmp_path):
    with PerfumeDatabase(tmp_path / "inflight.db") as db:
        shop = db.create_shop("Sklep Test")
        assert shop.id is not None
        shop_img = db.images_dir / "bottle_shop_item.jpg"
        inflight_img = db.images_dir / "bottle_inflight_new.jpg"
        shop_img.write_bytes(b"a" * 512)
        inflight_img.write_bytes(b"b" * 512)  # Świeżo pobrany plik w trakcie enrichmentu (jeszcze nie w DB)

        db.add_perfume(Perfume(name="Shop Scent", list_type="shop", image_local_path=str(shop_img)), shop_id=shop.id)
        db.delete_shop(shop.id)

        assert not shop_img.exists()
        assert inflight_img.exists()


def test_scento_brand_only_rejected_and_name_cleaner_preserves_parenthesized_edp():
    sc = _score_candidate(
        "Yves Saint Laurent Nonexistent",
        "Yves Saint Laurent Libre",
        "https://scento.com/perfume/yves-saint-laurent-libre",
    )
    assert sc == 0.0

    edp = clean_perfume_line("Dior Sauvage (EDP)")
    edt = clean_perfume_line("Dior Sauvage (EDT)")
    assert edp is not None and edt is not None
    assert "edp" in edp.clean_name.lower()
    assert "edt" in edt.clean_name.lower()
    assert edp.clean_name.lower() != edt.clean_name.lower()


def test_db_integrity_chunking_cross_profile_price_and_backup_immutability():
    assert parse_price_pln("1.200 zł") == 1200.0
    assert parse_price_pln("1.250,50 PLN") == 1250.5
    assert parse_price_pln("100 ml - 250 zł") == 250.0
    assert parse_price_pln("89,90 zł") == 89.9

    # Parfumo JSON votes upper bound
    pf = parse_parfumo_text(
        json.dumps({"moje_perfumy_parfumo": True, "parfumo_scent": 8.5, "parfumo_scent_votes": 1e30})
    )
    assert pf.get("parfumo_scent") == 8.5
    assert "parfumo_scent_votes" not in pf

    # plan_backup_import nie mutuje wejściowych obiektów
    incoming = [Perfume(name="Aventus", list_type="owned", rank_position=0)]
    existing = [Perfume(id=42, profile_id=1, name="Aventus", list_type="owned", rank_position=5)]
    plan = plan_backup_import(incoming, existing, [], strategy="overwrite")
    assert incoming[0].id is None
    assert incoming[0].rank_position == 0
    assert plan.to_update[0].id == 42

    db = PerfumeDatabase(":memory:")
    try:
        # Chunking count_perfume_notes_by_ids dla > 1000 ID
        many_ids = list(range(1, 1205))
        assert db.count_perfume_notes_by_ids(many_ids) == {}

        # Compact JSON import z duplikatem rank_position = 0 nadaje unikalne rangi
        added = db.add_perfumes_bulk(
            [Perfume(name="A", rank_position=0), Perfume(name="B", rank_position=0), Perfume(name="C", rank_position=0)],
            preserve_rank=True,
        )
        assert [x.rank_position for x in added] == [0, 1, 2]

        # Izolacja cross-profile przy add_perfume_note
        p1 = db.add_perfume(Perfume(name="Profile1 Scent"))
        prof2 = db.create_profile("Drugi")
        assert p1.id is not None and prof2.id is not None
        with pytest.raises(ValueError):
            db.add_perfume_note(p1.id, "Cross-profile", profile_id=prof2.id)
    finally:
        db.close()


def test_plan_active_sources_does_not_fetch_perfumehub_on_manual_fragrantica():
    p = Perfume(name="Dior Sauvage", perfumehub_url="https://perfumehub.pl/dior-sauvage")
    run_f, _run_p, _run_s, run_ph = PerfumeEnricher._plan_active_sources(
        p,
        [],
        manual_source="fragrantica",
        normalized_parfumo_extra="",
        normalized_perfumehub_extra="",
        force_search=False,
        perfumehub_only=False,
        skip_existing_sources=False,
    )
    assert run_f is True
    assert run_ph is False


def test_pixmap_cache_ignores_stale_generation():
    _app = QApplication.instance() or QApplication([])
    PixmapCache.clear()
    path = "C:/fake/bottle_test.jpg"
    key = PixmapCache._make_key(path, 50, 66, 1.0)
    gen_before = PixmapCache._current_generation_for_path(path)
    PixmapCache.invalidate(path)

    img = QImage(10, 10, QImage.Format.Format_ARGB32)
    img.fill(0xFF336699)
    # Przestarzały wynik z poprzedniej generacji musi zostać zignorowany
    PixmapCache._on_image_decoded(key, img, 1.0, gen_before)
    assert key not in PixmapCache._cache
    PixmapCache.clear()


def test_arena_h2h_button_does_not_crash_on_empty_selection():
    _app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Aventus"))
        p2 = db.add_perfume(Perfume(name="Sauvage"))
        tab = RankingArenaTab(db, lambda _lt=None: [p1, p2])
        toasts: list[str] = []
        tab.toastRequested.connect(toasts.append)
        # Wywołanie bez zaznaczenia (wcześniej rzucało AttributeError: _selected_ranking_ids)
        tab._show_selected_h2h()
        assert any("H2H" in t for t in toasts)
        tab.deleteLater()
    finally:
        db.close()


def test_database_restore_from_db_backup_and_validation(tmp_path):
    backup_file = tmp_path / "backup_source.db"
    with PerfumeDatabase(tmp_path / "source_origin.db") as src_db:
        src_db.add_perfume(Perfume(name="Backup Aventus"))
        src_db.add_perfume(Perfume(name="Backup Sauvage"))
        src_db.backup_database(backup_file)

    live_path = tmp_path / "live.db"
    with PerfumeDatabase(live_path) as live_db:
        live_db.add_perfume(Perfume(name="Old Scent"))

        # Odrzucenie uszkodzonego pliku (nie-SQLite)
        bad_file = tmp_path / "not_a_db.db"
        bad_file.write_text("to nie jest baza sqlite", encoding="utf-8")
        with pytest.raises(ValueError):
            live_db.restore_database(bad_file)

        # Poprawne przywrócenie z automatyczną kopią bezpieczeństwa (.bak)
        safety_bak = live_db.restore_database(backup_file)
        assert safety_bak is not None and safety_bak.exists()
        names = [p.name for p in live_db.list_perfumes("owned")]
        assert names == ["Backup Aventus", "Backup Sauvage"]


def test_daily_backup_rotation_vacuum_and_storage_stats(tmp_path):
    db_path = tmp_path / "daily.db"
    with PerfumeDatabase(db_path) as db:
        db.add_perfume(Perfume(name="Daily Scent"))
        bdir = tmp_path / "backups"
        bdir.mkdir(exist_ok=True)
        # Utwórz 3 starsze kopie i sprawdź rotację do max_backups=2
        for old_day in ("2020-01-01", "2020-01-02", "2020-01-03"):
            (bdir / f"moje_perfumy_{old_day}.db").write_bytes(b"old")

        saved = db.ensure_daily_backup(max_backups=2)
        assert saved is not None and saved.exists()
        remaining = sorted(p.name for p in bdir.glob("moje_perfumy_*.db"))
        assert len(remaining) == 2
        assert saved.name in remaining

        db.vacuum_database()
        db_b, img_cnt, img_b = db.storage_stats()
        assert db_b > 0
        assert img_cnt == 0 and img_b == 0


def test_remaining_pct_persistence_and_collection_filters():
    with PerfumeDatabase(":memory:") as db:
        p_full = db.add_perfume(Perfume(name="Full Bottle", remaining_pct=85))
        p_low = db.add_perfume(Perfume(name="Low Decant", remaining_pct=15))
        p_empty = db.add_perfume(Perfume(name="Empty Sample", remaining_pct=0))
        p_none = db.add_perfume(Perfume(name="Untracked"))

        assert p_full.id and p_low.id and p_empty.id and p_none.id
        db.update_user_fields(p_none.id, remaining_pct=10, update_remaining_pct=True)
        loaded = db.list_perfumes("owned")

        low_names = {p.name for p in filter_perfumes(loaded, status_f="low_level")}
        empty_names = {p.name for p in filter_perfumes(loaded, status_f="empty_bottle")}
        assert low_names == {"Low Decant", "Untracked"}
        assert empty_names == {"Empty Sample"}

        # Roundtrip eksport/import
        d = p_low.to_export_dict()
        assert d["remaining_pct"] == 15
        restored = Perfume.from_export_dict(d)
        assert restored.remaining_pct == 15


def test_toast_action_callback_and_cross_shop_offers():
    _app = QApplication.instance() or QApplication([])
    host = QWidget()
    toast = ToastNotification(host)
    clicked: list[bool] = []
    toast.show_message("Usunięto", action_label="↩ Cofnij", on_action=lambda: clicked.append(True))
    toast._action_btn.click()
    assert clicked == [True]

    panel = PerfumeDetailPanel()
    shop_items = [
        Perfume(id=1, name="Dior Sauvage", list_type="shop", shop_name="Sklep A", volume="100 ml", price="420 zł"),
        Perfume(id=2, name="Dior Sauvage", list_type="shop", shop_name="Sklep B", volume="100 ml", price="360 zł"),
    ]
    panel.set_shop_perfumes_provider(lambda: shop_items)
    panel.set_perfume(Perfume(id=10, name="Dior Sauvage", list_type="wishlist"))
    assert "Sklep B" in panel._shop_offers_lbl.text()
    assert panel._shop_offers_lbl.text().index("Sklep B") < panel._shop_offers_lbl.text().index("Sklep A")
    panel.deleteLater()
    host.deleteLater()


def test_main_window_move_between_lists_and_undo_delete(tmp_path):
    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "move_undo.db")
    p = db.add_perfume(Perfume(name="Moveable Scent", list_type="owned"))
    win = MainWindow(db=db)
    try:
        win._on_move_to_target_list(p, "wishlist")
        app.processEvents()
        moved = db.get_perfume(p.id)
        assert moved is not None and moved.list_type == "wishlist"

        win._on_delete_requested(moved)
        app.processEvents()
        assert db.list_perfumes("wishlist") == []

        win._undo_last_delete()
        app.processEvents()
        restored = db.list_perfumes("wishlist")
        assert len(restored) == 1 and restored[0].name == "Moveable Scent"
    finally:
        win.close()
        app.processEvents()



