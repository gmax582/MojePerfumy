"""Testy regresyjne poprawek z audytu v2 (audit_plan_v2.md / runda 2)."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QPushButton

from src.backup_merge import plan_extras_import
from src.database import PerfumeDatabase
from src.declutter_analyzer import _estimate_recovery
from src.layering_recommender import recommend_layering_partners
from src.models import Accord, PerformanceMetrics, Perfume
from src.parfumo_bridge import ParfumoBridgeServer, ParfumoSyncItem, _ParfumoBridgeHandler
from src.ranking_engine import PerfumeRatingStats, RankingSession, RankingSessionItem, suggest_session_plan
from src.shopping_cart import _resolve_offer_pricing
from src.ui.async_tasks import _ACTIVE_RUNNABLES, run_in_thread_pool
from src.ui.theme import DARK_PALETTE, LIGHT_PALETTE, build_stylesheet
from src.ui.widgets.notes_timeline import PerfumeNotesDialog


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_perfume_notes_dialog_close_button_uses_reject(tmp_path: Path) -> None:
    _ensure_app()
    db = PerfumeDatabase(tmp_path / "notes.db")
    try:
        p = db.add_perfume(Perfume(name="Test", brand="Brand"))
        assert p.id is not None
        dlg = PerfumeNotesDialog(db, p.id, p.display_title)
        close_btns = [b for b in dlg.findChildren(QPushButton) if "Zamknij" in b.text()]
        assert len(close_btns) == 1
        close_btns[0].click()
        assert dlg.result() == 0
    finally:
        db.close()


def test_notes_timeline_arena_filter_works(tmp_path: Path) -> None:
    _ensure_app()
    db = PerfumeDatabase(tmp_path / "arena_filter.db")
    try:
        p = db.add_perfume(Perfume(name="Alpha", brand="House"))
        p2 = db.add_perfume(Perfume(name="Beta", brand="House"))
        assert p.id is not None and p2.id is not None
        s = db.create_ranking_session(
            RankingSession(
                status="active",
                group_size=2,
                items=[
                    RankingSessionItem(perfume_id=p.id, slot_index=0, spot_label="Nadgarstek L"),
                    RankingSessionItem(perfume_id=p2.id, slot_index=1, spot_label="Nadgarstek P"),
                ],
            )
        )
        db.add_perfume_note(p.id, "Zwykła notatka", entry_type="note")
        db.add_perfume_note(p.id, "Z Areny", entry_type="note", session_id=s.id)
        dlg = PerfumeNotesDialog(db, p.id, p.display_title)
        idx = dlg.timeline._filter_combo.findData("arena")
        assert idx >= 0
        dlg.timeline._filter_combo.setCurrentIndex(idx)
        filtered = dlg.timeline._filtered_timeline()
        assert len(filtered) == 1
        assert filtered[0][0].content == "Z Areny"
    finally:
        db.close()


def test_async_runnable_releases_on_gui_thread_and_clears_fn() -> None:
    app = _ensure_app()
    results: list[int] = []
    pool = QThreadPool()
    runnable = run_in_thread_pool(lambda: 42, on_success=results.append, pool=pool)
    assert pool.waitForDone(3000)
    app.processEvents()
    assert results == [42]
    assert runnable._fn is None
    assert runnable not in _ACTIVE_RUNNABLES


def test_bridge_mp_token_validation_and_404_skip_stop() -> None:
    tok, err = _ParfumoBridgeHandler._extract_mp_token({"mp_token": 12345})
    assert tok == ""
    assert err is not None

    tok_ok, err_ok = _ParfumoBridgeHandler._extract_mp_token({"mp_token": "zażółć"})
    assert tok_ok == "zażółć"
    assert err_ok is None

    srv = ParfumoBridgeServer()
    srv.start_queue([ParfumoSyncItem(101, 1, "Test Item", url="")])
    valid_tok = srv.sync_token
    status_skip_404, _ = srv._handle_skip(mp_id=999, mp_token=valid_tok)
    assert status_skip_404 == 404
    status_stop_ok, resp_stop = srv._handle_stop(mp_token=valid_tok)
    assert status_stop_ok == 200
    assert resp_stop["sync_active"] is False
    status_stop_403, _ = srv._handle_stop(mp_token="wrong")
    assert status_stop_403 == 403


def test_cleanup_orphan_images_accepts_generator(tmp_path: Path) -> None:
    db = PerfumeDatabase(tmp_path / "gen.db")
    try:
        db.images_dir.mkdir(parents=True, exist_ok=True)
        orphan = db.images_dir / "bottle_orphan_test.jpg"
        orphan.write_bytes(b"img")
        gen = (name for name in ["bottle_orphan_test.jpg"])
        removed = db.cleanup_orphan_images(only_names=gen, min_age_seconds=0.0)
        assert removed == 1
        assert not orphan.exists()
    finally:
        db.close()


def test_suggest_session_plan_preserves_none_rank_place() -> None:
    cands = [Perfume(id=i, name=f"P{i}", brand="B") for i in range(1, 9)]
    stats = {p.id: PerfumeRatingStats(perfume_id=p.id) for p in cands if p.id is not None}
    plan = suggest_session_plan(cands, stats, [], num_sessions=2, group_size=4)
    assert len(plan) == 2
    for group in plan:
        assert all(it.rank_place is None for it in group)


def test_backup_merge_deduplicates_completed_session_without_completed_at() -> None:
    existing_perf = Perfume(id=1, name="Aventus", brand="Creed")
    existing_sess = RankingSession(
        id=10,
        status="completed",
        group_size=2,
        created_at="2026-01-01T10:00:00",
        completed_at="",
        items=[
            RankingSessionItem(perfume_id=1, slot_index=0, rank_place=1, spot_label="L"),
            RankingSessionItem(perfume_id=2, slot_index=1, rank_place=2, spot_label="P"),
        ],
    )
    second_perf = Perfume(id=2, name="Sauvage", brand="Dior")
    raw_sessions = [
        {
            "status": "completed",
            "group_size": 2,
            "created_at": "2026-01-01T10:00:00",
            "completed_at": "",
            "items": [
                {"name": "Aventus", "brand": "Creed", "slot_index": 0, "rank_place": 1, "spot_label": "L"},
                {"name": "Sauvage", "brand": "Dior", "slot_index": 1, "rank_place": 2, "spot_label": "P"},
            ],
        }
    ]
    plan = plan_extras_import(
        raw_sessions,
        [],
        [existing_perf, second_perf],
        [existing_sess],
        [],
    )
    assert len(plan.sessions_to_add) == 0


def test_declutter_and_cart_separate_decants_from_full_bottles() -> None:
    full_bottle = Perfume(
        id=1,
        name="Full Bottle",
        item_kind="Flakon",
        volume="",
        metrics=PerformanceMetrics(perfumehub_price_pln=25.0, perfumehub_volume_ml=5.0),
    )
    assert _resolve_offer_pricing(full_bottle) == (None, None, None)

    fractional = Perfume(
        id=2,
        name="Partial",
        item_kind="Flakon",
        volume="30/100ml",
        price="300 zł",
        remaining_pct=30,
    )
    # Nie stosuje podwójnego rabatu 30% dla formatu "30/100ml"
    assert _estimate_recovery(fractional) == 210.0


def test_layering_recommender_mixed_longevity_units() -> None:
    base = Perfume(
        id=1,
        name="Base",
        accords=[Accord(name="citrus", percentage=100.0)],
        metrics=PerformanceMetrics(parfumo_longevity=8.0),
    )
    cand = Perfume(
        id=2,
        name="Cand",
        accords=[Accord(name="amber", percentage=100.0)],
        metrics=PerformanceMetrics(parfumo_longevity=5.0),
    )
    recs = recommend_layering_partners(base, [base, cand], measured_longevity_hours={2: 6.0})
    assert recs
    assert "godz." not in recs[0].application_order or "krócej" not in recs[0].application_order


def test_count_perfume_notes_by_ids_since_iso_mixed_formats(tmp_path: Path) -> None:
    db = PerfumeDatabase(tmp_path / "notes_cnt.db")
    try:
        p = db.add_perfume(Perfume(name="Chrono", brand="B"))
        assert p.id is not None
        db.add_perfume_note(p.id, "old", created_at="2026-01-01T08:00:00")
        db.add_perfume_note(p.id, "new", created_at="2026-01-02T12:00:00")
        cnt = db.count_perfume_notes_by_ids([p.id], since_iso="2026-01-02T00:00:00")
        assert cnt == {p.id: 1}
        db.add_perfume_note(p.id, "tz", created_at="2026-01-03T12:00:00+00:00")
        cnt2 = db.count_perfume_notes_by_ids([p.id], since_iso="2026-01-02T00:00:00")
        assert cnt2 == {p.id: 2}
    finally:
        db.close()


def test_progress_bar_and_light_palette_contrast() -> None:
    qss_dark = build_stylesheet(DARK_PALETTE)
    qss_light = build_stylesheet(LIGHT_PALETTE)
    assert f"color: {DARK_PALETTE.text};" in qss_dark
    assert f"color: {LIGHT_PALETTE.text};" in qss_light
    assert LIGHT_PALETTE.accent == "#946519"
    assert LIGHT_PALETTE.danger == "#B91C1C"
