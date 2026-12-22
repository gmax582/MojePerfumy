"""Testy jednostkowe i integracyjne dla 7 nowych modułów z planu new_features_plan_v10.md."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.database import PerfumeDatabase
from src.db_transactions_mixin import LedgerTransaction
from src.dupe_finder import find_alternatives
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.nose_trainer import build_blind_guess_card, generate_quiz_question
from src.ranking_engine import RankingSession, RankingSessionItem
from src.scent_atlas import ScentAtlasIndex
from src.tournament_engine import build_bracket_matches, record_match_winner, render_champion_card, seed_participants
from src.ui.dupe_finder_dialog import DupeFinderDialog
from src.ui.nose_trainer_dialog import NoseTrainerDialog
from src.ui.scent_atlas_dialog import ScentAtlasDialog
from src.ui.shelf_gallery_dialog import ShelfGalleryDialog, render_shelf_poster_png
from src.ui.sotd_dialog import SotdDialog
from src.ui.tournament_dialog import TournamentDialog
from src.ui.year_review_dialog import YearReviewDialog
from src.weather_service import CurrentWeather, fetch_weather_for_city
from src.year_review import build_year_review, format_year_review_markdown, render_year_review_card


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_v10_1_knockout_tournament_bracket_and_optional_arena_feed() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="S1", tier="S", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="S2", tier="A", list_type="owned"))
    p3 = db.add_perfume(Perfume(name="S3", tier="B", list_type="owned"))
    p4 = db.add_perfume(Perfume(name="S4", tier="C", list_type="owned"))

    parts = seed_participants([p1, p2, p3, p4], 4, seeding="tier")
    matches = build_bracket_matches(parts)
    assert len(matches) == 3  # 2 półfinały + 1 finał

    champ_mid = record_match_winner(matches, 0, 0, int(p1.id))
    assert champ_mid is None
    record_match_winner(matches, 0, 1, int(p2.id))
    champ = record_match_winner(matches, 1, 0, int(p1.id))
    assert champ == int(p1.id)
    assert render_champion_card("Test", p1).width() == 760

    dlg = TournamentDialog(db, [p1, p2, p3, p4])
    try:
        dlg._chk_feed_arena.setChecked(True)
        dlg._size_combo.setCurrentIndex(0)  # 4 zapachy
        dlg._on_create_tournament()
        assert dlg._active is not None
        dlg._on_pick_winner(0, 0, int(dlg._active.matches[0].perfume_a_id))
        assert dlg.arena_sessions_created is True
        assert len(db.list_ranking_sessions(status="completed")) == 1
    finally:
        dlg.close()


def test_v10_2_dupe_finder_explicit_similar_and_savings() -> None:
    _app()
    exp = Perfume(
        id=1,
        name="Creed Aventus",
        official_name="Aventus",
        list_type="owned",
        similar_perfumes=["Club de Nuit Intense Man"],
        accords=[Accord("owocowy", 95), Accord("dymny", 80)],
        notes=PerfumeNotes(top=["ananas", "bergamotka"], base=["brzoza", "piżmo"]),
        metrics=PerformanceMetrics(perfumehub_price_per_100ml=1200.0, perfumehub_best_per_100ml=1200.0),
    )
    dupe = Perfume(
        id=2,
        name="Club de Nuit Intense Man",
        official_name="Club de Nuit Intense Man",
        list_type="shop",
        volume="100 ml",
        price="180 zł",
        accords=[Accord("owocowy", 90), Accord("dymny", 85)],
        notes=PerfumeNotes(top=["cytryna", "ananas"], base=["brzoza", "piżmo"]),
    )
    diff = Perfume(
        id=3,
        name="Sweet Vanilla",
        list_type="shop",
        accords=[Accord("waniliowy", 95)],
        notes=PerfumeNotes(base=["wanilia"]),
    )
    hits = find_alternatives(exp, [exp, dupe, diff], only_cheaper=True)
    assert len(hits) == 1
    assert hits[0].perfume.id == 2
    assert hits[0].explicit_similar_hit is True
    assert hits[0].savings_pct == pytest.approx(85.0)

    dlg = DupeFinderDialog([exp, dupe, diff], initial_target_id=1)
    try:
        assert dlg._table.rowCount() >= 1
    finally:
        dlg.close()


def test_v10_3_shelf_gallery_and_poster_png() -> None:
    _app()
    owned = [
        Perfume(id=1, name="Alpha", tier="S", brand="Dior", remaining_pct=80),
        Perfume(id=2, name="Beta", tier="A", brand="Chanel", remaining_pct=40),
    ]
    img = render_shelf_poster_png(owned, group_by="tier")
    assert img.width() > 600 and img.height() >= 240
    dlg = ShelfGalleryDialog(owned)
    try:
        idx_b = dlg._group_combo.findData("brand")
        dlg._group_combo.setCurrentIndex(idx_b)
        assert dlg._shelves_layout.count() >= 2
    finally:
        dlg.close()


def test_v10_4_year_review_wrapped_streak_and_card() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(
        Perfume(name="Dior Homme", tier="S", list_type="owned", accords=[Accord("irysowy", 95)])
    )
    db.add_perfume_note(int(p.id), "Start 1", entry_type="start", created_at="2026-03-01T09:00:00")
    db.add_perfume_note(int(p.id), "Start 2", entry_type="start", created_at="2026-03-02T09:00:00")
    db.add_perfume_note(int(p.id), "Start 3", entry_type="start", created_at="2026-03-03T09:00:00")
    db.add_transaction(LedgerTransaction(tx_type="buy", amount_pln=350.0, tx_date="2026-03-01"))
    db.add_transaction(LedgerTransaction(tx_type="sell", amount_pln=100.0, tx_date="2026-03-10"))
    sessions = [
        RankingSession(
            id=1,
            status="completed",
            group_size=2,
            completed_at="2026-03-05T12:00:00",
            items=[RankingSessionItem(perfume_id=int(p.id), slot_index=0, rank_place=1)],
        )
    ]
    rep = build_year_review([p], db.list_all_perfume_notes(), sessions, db.list_transactions(), year=2026, quarter=1)
    assert rep.total_wears == 3
    assert rep.longest_streak_days == 3
    assert rep.arena_sessions_count == 1
    assert rep.spent_pln == pytest.approx(350.0)
    assert rep.recovered_pln == pytest.approx(100.0)
    assert "Dior Homme" in format_year_review_markdown(rep)
    assert render_year_review_card(rep).width() == 720

    dlg = YearReviewDialog([p], db.list_all_perfume_notes(), sessions, db.list_transactions())
    try:
        assert "Perfume Wrapped" in dlg._preview.toPlainText()
    finally:
        dlg.close()


def test_v10_5_scent_atlas_dossier_and_companions() -> None:
    _app()
    p1 = Perfume(
        id=1,
        name="Iris Cedar",
        tier="S",
        perfumer="Olivier Polge",
        signature_materials=["Iris Pallida"],
        notes=PerfumeNotes(middle=["irys"], base=["cedr"]),
    )
    p2 = Perfume(
        id=2,
        name="Iris Vetiver",
        tier="A",
        perfumer="Olivier Polge",
        notes=PerfumeNotes(middle=["irys"], base=["wetyweria"]),
    )
    idx = ScentAtlasIndex([p1, p2])
    dossier = idx.get_dossier("note", "irys")
    assert dossier is not None
    assert len(dossier.perfumes) == 2
    assert dossier.avg_score == pytest.approx(8.75)
    assert any(name == "Olivier Polge" for name, _cnt in dossier.companions)

    dlg = ScentAtlasDialog([p1, p2])
    try:
        assert dlg._terms_list.count() >= 3
    finally:
        dlg.close()


def test_v10_6_nose_trainer_quiz_blind_guess_and_persistence() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p1 = Perfume(id=1, name="Alpha", perfumer="Nos A", release_year="2020", accords=[Accord("cytrusowy", 90)], notes=PerfumeNotes(top=["bergamotka"]))
    p2 = Perfume(id=2, name="Beta", perfumer="Nos B", release_year="2015", accords=[Accord("ambrowy", 90)], notes=PerfumeNotes(base=["wanilia"]))

    q = generate_quiz_question([p1, p2])
    assert q is not None
    assert len(q.options) >= 2
    card = build_blind_guess_card([p1, p2])
    assert card is not None and card.clues

    dlg = NoseTrainerDialog([p1, p2], get_setting_cb=db.get_setting, set_setting_cb=db.set_setting, profile_id=1)
    try:
        assert dlg._current_q is not None
        dlg._answer(dlg._current_q.correct_index)
        assert dlg._hits == 1 and dlg._total == 1
        assert '"hits": 1' in db.get_setting("quiz_stats_p1")
    finally:
        dlg.close()


def test_v10_7_open_meteo_weather_and_sotd_wear_weather_snapshot() -> None:
    _app()
    geo_resp = MagicMock()
    geo_resp.raise_for_status = MagicMock()
    geo_resp.json.return_value = {"results": [{"name": "Warszawa", "latitude": 52.23, "longitude": 21.01}]}
    fc_resp = MagicMock()
    fc_resp.raise_for_status = MagicMock()
    fc_resp.json.return_value = {
        "current": {
            "temperature_2m": 3.5,
            "relative_humidity_2m": 78.0,
            "precipitation": 0.4,
            "wind_speed_10m": 14.0,
            "weather_code": 61,
        }
    }
    with patch("src.weather_service.requests.get", side_effect=[geo_resp, fc_resp]):
        w = fetch_weather_for_city("Warszawa", force=True)
    assert isinstance(w, CurrentWeather)
    assert w.suggested_season() == "winter"
    assert w.condition == "deszcz"

    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Winter Oud", list_type="owned", tier="S"))
    dlg = SotdDialog(db, [p])
    try:
        dlg._weather_city_edit.setText("Warszawa")
        with patch("src.weather_service.fetch_weather_for_city", return_value=w):
            dlg._on_fetch_weather()
        assert "3.5°C" in dlg._weather_lbl.text()
        assert dlg._season_combo.currentData() == "winter"
        dlg._on_wear_today(int(p.id))
        wmap = db.get_wear_weather_map()
        assert len(wmap) == 1
        snap = next(iter(wmap.values()))
        assert snap.temp_c == pytest.approx(3.5)
        assert snap.location_name == "Warszawa"
    finally:
        dlg.close()
