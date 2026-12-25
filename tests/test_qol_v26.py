"""Testy regresyjne dla pakietu 17 poprawek Rundy 5 (v26)."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest
from openpyxl import load_workbook

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QPushButton

from src.database import PerfumeDatabase
from src.db_backup_mixin import _validate_and_stage_restore_db
from src.db_capsules_mixin import CapsuleItem, FragranceCapsule
from src.db_gifts_mixin import GiftRecipient
from src.db_tournaments_mixin import TournamentMatch
from src.db_transactions_mixin import LedgerTransaction
from src.deduplicator import extract_signature
from src.discovery import (
    DiscoveryCriteria,
    DiscoveryResult,
    _check_perfumehub_by_name,
    _evaluate_ph_variants,
    build_perfume_from_discovery,
    filter_matching_bottles,
    matches_fragrantica_criteria,
    parse_perfumehub_decant_candidates,
    resolve_gender_key,
    run_discovery,
)
from src.discovery_cache import DiscoveryCache
from src.enrichment._common import is_soft_blocked
from src.enrichment.http_client import HttpResult
from src.enrichment.perfumehub import PerfumeHubVariant
from src.enrichment.scento import _extract_safe_slug, fetch_scento_ex
from src.exporter import export_xlsx
from src.layering_recommender import recommend_layering_partners
from src.models import Accord, Perfume, PerfumeNoteEntry, PerfumeNotes, UserProfile
from src.profile_compare import compare_profiles, format_gift_wishlist_text
from src.profiles import validate_pin_hint, validate_profile_name
from src.ranking_engine import HeadToHeadRecord, RankingSession, RankingSessionItem, _build_pair_history
from src.ui.arena_dialogs import HeadToHeadDialog, _PickPerfumeDialog
from src.ui.batch_action_bar import BatchActionBar
from src.ui.compare_perfumes_dialog import ComparePerfumesDialog
from src.ui.discovery_tab import DiscoveryTab
from src.ui.export_tab import ExportTab
from src.ui.parfumo_sync_dialog import FragranticaAutoSyncDialog, _missing_fragrantica_data
from src.ui.profile_compare_dialog import ProfileCompareDialog
from src.ui.profile_widgets import ProfileTileCard
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.stats_tab import StatsTab
from src.ui.undo_controller import UndoController
from src.ui.wear_log_tab import WearLogTab


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_v26_1_profile_compare_add_to_wishlist_and_gift_already_flag() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p_me = db.get_active_profile()
        p_other = db.create_profile("Kasia")
        assert p_me.id is not None and p_other.id is not None
        my_owned = [db.add_perfume(Perfume(name="Dior Sauvage", accords=[Accord(name="fresh spicy", percentage=90)]), profile_id=int(p_me.id))]
        my_wish = [db.add_perfume(Perfume(name="Xerjoff Naxos", list_type="wishlist"), profile_id=int(p_me.id))]
        other_owned = [db.add_perfume(Perfume(name="Bleu de Chanel", accords=[Accord(name="fresh spicy", percentage=85)]), profile_id=int(p_other.id))]
        other_wish = [
            db.add_perfume(Perfume(name="Xerjoff Naxos", list_type="wishlist", price="950"), profile_id=int(p_other.id)),
            db.add_perfume(Perfume(name="YSL Libre", list_type="wishlist", price="420"), profile_id=int(p_other.id)),
        ]
        report = compare_profiles(p_me, my_owned, my_wish, p_other, other_owned, other_wish)
        assert report.other_wishlist_gifts[0].already_on_my_wishlist is True
        assert report.other_wishlist_gifts[1].already_on_my_wishlist is False
        txt = format_gift_wishlist_text("Kasia", report.other_wishlist_gifts)
        assert "950 zł" in txt and "420 zł" in txt

        dlg = ProfileCompareDialog(
            db,
            p_me,
            [p_other],
            initial_other_id=int(p_other.id),
            on_add_to_wishlist=lambda _perf: True,
        )
        try:
            dlg._kpi_try_val.setText("0")
            btn_rec = QPushButton("⭐ Do Życzeń")
            dlg._on_add_to_wishlist(other_owned[0], btn_rec)
            assert dlg._kpi_try_val.text() == "1"
            assert "Dodano" in dlg._status_lbl.text()

            btn_gift = QPushButton("⭐")
            dlg._on_add_to_wishlist(other_wish[1], btn_gift)
            assert dlg._kpi_try_val.text() == "1"
            assert "Dodano" in dlg._status_lbl.text()
        finally:
            dlg.close()
    finally:
        db.close()


def test_v26_2_3_5_cross_profile_db_guards_and_validation(tmp_path) -> None:
    db = PerfumeDatabase(":memory:")
    try:
        prof_a = db.create_profile("Ala")
        prof_b = db.create_profile("Bartek")
        assert prof_a.id is not None and prof_b.id is not None
        pid_a, pid_b = int(prof_a.id), int(prof_b.id)

        shop_b = db.create_shop("SklepB", profile_id=pid_b)
        p_a = db.add_perfume(Perfume(name="PerfA", list_type="owned"), profile_id=pid_a)
        p_b = db.add_perfume(Perfume(name="PerfB", list_type="owned"), profile_id=pid_b)
        assert p_a.id is not None and p_b.id is not None and shop_b.id is not None

        with pytest.raises(ValueError):
            db.add_transaction(LedgerTransaction(perfume_id=int(p_b.id), amount_pln=50), profile_id=pid_a)
        with pytest.raises(ValueError):
            db.add_transaction(LedgerTransaction(shop_id=int(shop_b.id), amount_pln=50), profile_id=pid_a)
        tx = db.add_transaction(LedgerTransaction(perfume_id=int(p_a.id), amount_pln=100, status="ordered"), profile_id=pid_a)
        assert tx.id is not None
        with pytest.raises(ValueError):
            db.update_transaction_status(int(tx.id), "in_transit", profile_id=pid_a)
        with pytest.raises(ValueError):
            db.add_transaction(LedgerTransaction(amount_pln=10, volume_ml=float("nan")), profile_id=pid_a)
        with pytest.raises(ValueError):
            db.add_transaction(LedgerTransaction(amount_pln=10, tx_date="not-a-date"), profile_id=pid_a)

        with pytest.raises(ValueError):
            db.create_capsule(FragranceCapsule(name="Bad", items=[CapsuleItem(perfume_id=int(p_b.id))]), profile_id=pid_a)
        with pytest.raises(ValueError):
            db.create_capsule(FragranceCapsule(name="Inf", max_total_ml=float("inf")), profile_id=pid_a)

        with pytest.raises(ValueError):
            db.create_tournament(
                "BadT",
                4,
                "bt",
                [TournamentMatch(0, 0, perfume_a_id=int(p_a.id), perfume_b_id=int(p_b.id))],
                profile_id=pid_a,
            )
        with pytest.raises(ValueError):
            db.create_tournament(
                "BadWinner",
                4,
                "bt",
                [TournamentMatch(0, 0, perfume_a_id=int(p_a.id), perfume_b_id=None, winner_id=99999)],
                profile_id=pid_a,
            )
        with pytest.raises(ValueError):
            db.save_tournament_state(999999, [], profile_id=pid_a)

        with pytest.raises(ValueError):
            db.add_gift_recipient(GiftRecipient(name="Inf", budget_pln=float("inf")), profile_id=pid_a)

        # NaN/Inf koszty wysyłki i kolizja session_id w db_import_mixin
        db._import_shops_meta_in_tx(
            [{"name": "NanShop", "shipping_cost_pln": float("nan"), "free_shipping_threshold_pln": float("inf")}],
            pid_a,
        )
        shops_a = [s for s in db.list_shops(profile_id=pid_a) if s.name == "NanShop"]
        assert len(shops_a) == 1
        assert shops_a[0].shipping_cost_pln == 0.0
        assert shops_a[0].free_shipping_threshold_pln is None

        p_a2 = db.add_perfume(Perfume(name="PerfA2", list_type="owned"), profile_id=pid_a)
        assert p_a2.id is not None
        sess_a = db.create_ranking_session(
            RankingSession(
                status="active",
                group_size=2,
                items=[
                    RankingSessionItem(perfume_id=int(p_a.id), slot_index=0),
                    RankingSessionItem(perfume_id=int(p_a2.id), slot_index=1),
                ],
            ),
            profile_id=pid_a,
        )
        db.import_backup_extras(
            [],
            [PerfumeNoteEntry(perfume_id=int(p_a.id), session_id=sess_a.id, entry_type="note", content="Imp", created_at="2026-01-01T10:00:00")],
            note_session_indices={},
            profile_id=pid_a,
        )
        imported_notes = db.list_perfume_notes(int(p_a.id), profile_id=pid_a)
        assert imported_notes[0].session_id is None

        # Cross-check transactions -> shops w _validate_and_stage_restore_db (realny plik SQLite)
        bad_db_path = tmp_path / "bad_tx_shop.db"
        file_db = PerfumeDatabase(str(bad_db_path))
        try:
            fa = file_db.create_profile("FA")
            fb = file_db.create_profile("FB")
            assert fa.id is not None and fb.id is not None
            sb = file_db.create_shop("ForeignShop", profile_id=int(fb.id))
            assert sb.id is not None
            with file_db._conn:
                file_db._conn.execute(
                    "INSERT INTO transactions (profile_id, perfume_id, shop_id, perfume_name_snapshot, tx_type, status, amount_pln, volume_ml, tx_date, batch_code, tracking_note, created_at) "
                    "VALUES (?, NULL, ?, 'Bad', 'buy', 'completed', 50, NULL, '2026-01-01', '', '', '2026-01-01T00:00:00+00:00')",
                    (int(fa.id), int(sb.id)),
                )
        finally:
            file_db.close()
        with pytest.raises(ValueError, match="transactions → shops"):
            _validate_and_stage_restore_db(bad_db_path)
    finally:
        db.close()


def test_v26_4_5_notes_last_worn_profiles_and_cards() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Unworn", list_type="owned"))
        assert p.id is not None
        note = db.add_perfume_note(int(p.id), "Kupiłem backup", entry_type="note", created_at="2026-12-25T09:00:00")
        summary = db.get_wear_analytics()
        assert int(p.id) not in summary.last_worn_at
        assert summary.last_note_at.get(int(p.id)) == "2026-12-25T09:00:00"
        with pytest.raises(ValueError):
            db.update_perfume_note(int(note.id), "x", entry_type="invalid")
        with pytest.raises(ValueError):
            db.update_perfume_note(int(note.id), "x", created_at="   ")

        with pytest.raises(ValueError):
            validate_profile_name("\u200b")
        with pytest.raises(ValueError):
            validate_profile_name("Ala\u202e")
        assert "\u200b" not in validate_pin_hint("moj\u200bhint\u202e")

        prof = UserProfile(id=5, name="Test", owned_count=0, wishlist_count=0, shop_count=0, shops_count=1)
        card = ProfileTileCard(prof)
        try:
            clicks: list[int] = []
            card.selected.connect(clicks.append)
            # Release bez wcześniejszego press nie może wyemitować selected
            rel = QMouseEvent(
                QMouseEvent.Type.MouseButtonRelease,
                QPointF(100, 120),
                QPointF(100, 120),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            card.mouseReleaseEvent(rel)
            assert clicks == []
            assert any("1 pusty sklep" in lbl.text() for lbl in card.findChildren(object) if hasattr(lbl, "text") and callable(lbl.text))
        finally:
            card.close()
    finally:
        db.close()


def test_v26_6_7_8_9_arena_hidden_rows_undo_prefs_and_ranking_validation() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        prof_a = db.create_profile("A")
        prof_b = db.create_profile("B")
        assert prof_a.id is not None and prof_b.id is not None
        db.set_active_profile(int(prof_a.id))
        p1 = db.add_perfume(Perfume(name="Alpha", list_type="owned", tier="A"))
        p2 = db.add_perfume(Perfume(name="Beta", list_type="owned", tier="B"))
        p3 = db.add_perfume(Perfume(name="Gamma", list_type="owned", tier="C"))
        assert p1.id is not None and p2.id is not None and p3.id is not None

        # bulk_set_tiers liczy tylko realnie zmienione rekordy
        changed = db.bulk_set_tiers({int(p1.id): "A", int(p2.id): "S"})
        assert changed == 1

        # walidacja <= 4 i rank_place dla completed
        with pytest.raises(ValueError):
            db.create_ranking_session(
                RankingSession(
                    status="completed",
                    group_size=2,
                    items=[RankingSessionItem(int(p1.id), 0), RankingSessionItem(int(p2.id), 1)],
                )
            )
        assert _build_pair_history(
            [
                RankingSession(
                    status="completed",
                    group_size=2,
                    items=[RankingSessionItem(int(p1.id), 0, rank_place=None), RankingSessionItem(int(p2.id), 1, rank_place=None)],
                )
            ]
        ) == {}

        tab = RankingArenaTab(db, lambda lt: db.list_perfumes(lt) if lt else db.list_perfumes("owned"))
        try:
            idx_g = tab._group_size_combo.findData(2)
            tab._group_size_combo.setCurrentIndex(idx_g)
            tab._save_arena_prefs()
            tab.refresh()
            assert tab.load_custom_group([int(p1.id), int(p2.id), 999999]) is True
            assert tab._group_size_combo.currentData() == 2

            # Przełączenie profilu A -> B resetuje kontrolki i nie nadpisuje prefs profilu B
            tab.reset_for_profile_switch()
            db.set_active_profile(int(prof_b.id))
            tab.refresh()
            assert tab._group_size_combo.currentData() == 4

            # Ukryte wiersze w Historii/Rankingu są pomijane
            s1 = db.create_ranking_session(
                RankingSession(
                    status="completed",
                    group_size=2,
                    items=[
                        RankingSessionItem(int(p1.id), 0, rank_place=1),
                        RankingSessionItem(int(p2.id), 1, rank_place=2),
                    ],
                ),
                profile_id=int(prof_a.id),
            )
            db.set_active_profile(int(prof_a.id))
            tab.refresh()
            tab.history_table.selectAll()
            if tab.history_table.rowCount() >= 1:
                tab.history_table.setRowHidden(0, True)
                assert tab._selected_history_session_ids() == []

            # _undo_last_history_delete nie wywala ValueError gdy jedna z sesji straciła perfum
            ghost = RankingSession(
                status="completed",
                group_size=2,
                items=[RankingSessionItem(999999, 0, rank_place=1), RankingSessionItem(int(p2.id), 1, rank_place=2)],
            )
            tab._deleted_history_stack = [[ghost, s1]]
            tab._undo_last_history_delete()
            assert len(db.list_ranking_sessions(profile_id=int(prof_a.id))) >= 2
        finally:
            tab.close()

        # UndoController synchronizuje last_deleted_snapshot po eksmisji
        ctrl = UndoController()
        ctrl.push({"kind": "delete", "snapshots": ["old"]})
        ctrl.last_deleted_snapshot = ["old"]  # type: ignore[list-item]
        for _ in range(16):
            ctrl.push({"kind": "reorder"})
        assert ctrl.last_deleted_snapshot is None
    finally:
        db.close()


def test_v26_10_11_12_13_discovery_scento_layering_and_flanker() -> None:
    # 10: Błąd 429 w PerfumeHub nie zatruwa DiscoveryCache
    cache = DiscoveryCache(":memory:")
    try:
        mock_http = MagicMock()
        mock_http.is_cancelled = False
        mock_http.get.return_value = HttpResult(ok=False, status_code=429, blocked_reason="HTTP 429")
        crit = DiscoveryCriteria()
        _ph, _d, _b, status, blocked, _canc, _from_c = _check_perfumehub_by_name(mock_http, "Dior Sauvage", crit, cache=cache)
        assert status == "fetch_error"
        assert blocked == "HTTP 429"
        hit, _cph, _cv = cache.get_perfumehub("dior sauvage")
        assert hit is False

        # 11: Kanoniczne enrichment_sources
        res = DiscoveryResult(
            brand="Dior",
            official_name="Sauvage",
            display_name="Dior Sauvage",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html",
        )
        perf = build_perfume_from_discovery(res)
        assert perf.enrichment_sources == ["Fragrantica.pl"]
        assert _missing_fragrantica_data(perf) is False
        perf_legacy = Perfume(name="Old", fragrantica_url="https://www.fragrantica.pl/x-1.html", enrichment_sources=["fragrantica"])
        assert _missing_fragrantica_data(perf_legacy) is False

        # Stop Algolii przy frag_html_paused and need_accords
        mock_http2 = MagicMock()
        mock_http2.is_cancelled = False
        mock_http2.get.return_value = HttpResult(ok=False, status_code=429, blocked_reason="HTTP 429")
        pages_consumed = 0

        def _fake_pages(_http, _criteria, _cancel):
            nonlocal pages_consumed
            hit = {
                "id": "31861",
                "slug": "Dior/Sauvage",
                "naslov": "Sauvage",
                "dizajner": "Dior",
                "rating": 4.5,
                "votes": 500,
                "spol": "unisex",
            }
            for idx in range(3):
                pages_consumed += 1
                yield idx, 3, [hit], ""

        crit_acc = DiscoveryCriteria(
            source_mode="fragrantica_search",
            require_decant=False,
            require_bottle=False,
            accord_keywords=["wanilia"],
            max_checked=20,
        )
        with patch("src.discovery._iter_fragrantica_search_pages", side_effect=_fake_pages):
            summary = run_discovery(mock_http2, crit_acc, cache=cache)
        assert pages_consumed == 1
        assert summary.progress.rejected_fetch >= 1
    finally:
        cache.close()

    # 12: _DAMAGED_VAR_RE, Rose of No Man's Land, prefiksy, dopasowanie akordów i remisy płci
    vars_ph = [
        PerfumeHubVariant(label="100 ml tester uszkodzony", volume_ml=100.0, price_pln=120.0, per_100ml=120.0, kind="tester"),
        PerfumeHubVariant(label="100 ml flakon", volume_ml=100.0, price_pln=900.0, per_100ml=900.0, kind="flakon"),
    ]
    crit_b = DiscoveryCriteria(require_decant=False, require_bottle=True, min_bottle_ml=50.0, max_price_per_100ml_pln=300.0)
    assert [v.label for v in filter_matching_bottles(vars_ph, crit_b)] == []
    assert _evaluate_ph_variants(vars_ph, crit_b)[2] == "price_100ml"

    html_ph = (
        '<div class="list-item">'
        '<a href="/odlewka-byredo-rose-of-no-mans-land-woda-perfumowana">'
        '<img alt="Odlewka Byredo Rose of No Man\'s Land woda perfumowana dla kobiet"/></a></div>'
    )
    parsed = parse_perfumehub_decant_candidates(html_ph)
    assert parsed[0][1] == "Byredo Rose of No Man's Land"
    assert parsed[0][2] == "female"

    assert resolve_gender_key({"vote_stats": {"gender_votes": {"female": 50, "male": 50}}})[0] == "unisex"
    assert matches_fragrantica_criteria(
        {"fragrantica_rating": 4.5, "fragrantica_votes": 200, "accords": [Accord("poudré", 90)]},
        DiscoveryCriteria(allowed_genders=set(), accord_keywords=["oud"]),
    ) == (False, "accords")
    assert matches_fragrantica_criteria(
        {"fragrantica_rating": 4.5, "fragrantica_votes": 200, "accords": [Accord("vanilla", 90)]},
        DiscoveryCriteria(allowed_genders=set(), accord_keywords=["wanilia"]),
    ) == (True, "")

    # 13: Scento HTTP 5xx & slug, is_soft_blocked, layering PL-EN base map, electrique flanker
    assert _extract_safe_slug("https://www.scento.com/brand/dior") == ""
    s_http = MagicMock()
    s_http.is_cancelled = False
    s_http.get.return_value = HttpResult(ok=False, status_code=503, blocked_reason="", error="")
    assert fetch_scento_ex(s_http, "Dior Sauvage")[2] == "HTTP 503"
    assert is_soft_blocked("<html><title>Just a moment…</title></html>") is True
    assert "electrique" in extract_signature("YSL La Nuit de L'Homme Bleu Electrique")[2]

    p_pl = Perfume(id=1, name="PL", notes=PerfumeNotes(base=["wanilia"]))
    p_en = Perfume(id=2, name="EN", notes=PerfumeNotes(base=["vanilla"]))
    sugs = recommend_layering_partners(p_pl, [p_en], mode="harmony")
    assert any("wanilia" in r.casefold() for r in sugs[0].reasons)


def test_v26_14_15_16_17_stats_export_sync_and_compare() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p_own = db.add_perfume(Perfume(name="OwnedEmpty", list_type="owned", price="400 zł", volume="100 ml", remaining_pct=0, gender="dla kobiet i mężczyzn", item_kind="Odlewka"))
        assert p_own.id is not None
        moved = db.copy_perfume_to_list(int(p_own.id), "wishlist")
        assert moved is not None and moved.remaining_pct is None

        # StatsTab: wishlist budget ignores remaining_pct=0; unisex classification; copy empty filtered
        p_wish_stale = Perfume(id=99, name="WishStale", list_type="wishlist", price="400 zł", volume="100 ml", remaining_pct=0)
        stats = StatsTab(
            get_perfumes_cb=lambda lt: [p_own] if lt == "owned" else [p_wish_stale],
            get_wear_analytics_cb=db.get_wear_analytics,
            get_ranking_sessions_cb=db.list_ranking_sessions,
            get_setting_cb=db.get_setting,
            set_setting_cb=db.set_setting,
        )
        try:
            stats._refresh_budget([], [p_wish_stale])
            assert any("400 zł" in w.text() for w in stats.findChildren(object) if hasattr(w, "text") and callable(w.text))

            gender_calls: list[tuple[str, str, str]] = []

            def _capture_bar(_b, lbl, _v, _p, _c, filter_kind="", filter_value=""):
                gender_calls.append((lbl, filter_kind, filter_value))

            with patch.object(stats, "_add_bar", side_effect=_capture_bar):
                stats._refresh_genders([p_own, Perfume(id=2, name="EnUni", gender="for women and men")])
            assert ("dla kobiet i mężczyzn", "gender", "unisex") in gender_calls
            assert ("for women and men", "gender", "unisex") in gender_calls

            stats._chk_bottles_only.setChecked(True)
            stats._last_stats_owned = []
            stats._last_stats_wishlist = []
            with patch.object(QApplication.clipboard(), "setText") as mock_clip:
                stats._copy_stats_summary()
                copied = mock_clip.call_args[0][0]
                assert "Kolekcja: 0 poz." in copied
        finally:
            stats.close()

        # ExportTab: load_saved_prefs reset template + Enter keeps focus on _preview_search
        exp = ExportTab(
            get_perfumes_cb=lambda _lt: [p_own],
            get_shops_cb=list,
            get_perfume_notes_cb=list,
            get_ranking_sessions_cb=list,
            get_setting_cb=db.get_setting,
            set_setting_cb=db.set_setting,
        )
        try:
            exp._preview_edit.setPlainText("alpha beta alpha gamma")
            exp._preview_search.setText("alpha")
            with patch.object(exp._preview_edit, "setFocus") as mock_focus:
                assert exp._on_find_in_preview() is True
                assert exp._on_find_in_preview() is True
                mock_focus.assert_not_called()

            idx_t = exp._tmpl_combo.findData("names")
            assert idx_t >= 0
            exp._tmpl_combo.setCurrentIndex(idx_t)
            assert exp._json_fields_card.isHidden() is True
            # Symulacja przełączenia do świeżego profilu (brak zapisanego klucza export_prefs)
            exp._get_setting = lambda _k, d="": d
            exp.load_saved_prefs()
            assert exp._tmpl_combo.currentData() == "full"
            assert exp._json_fields_card.isHidden() is False
        finally:
            exp.close()

        # DiscoveryTab filter includes gender column & guards None rating
        dtab = DiscoveryTab(get_owned_cb=lambda: [p_own])
        try:
            dtab.append_result(
                DiscoveryResult(
                    brand="Uni",
                    official_name="UniScent",
                    display_name="UniScent",
                    fragrantica_url="https://www.fragrantica.pl/perfumy/Uni/UniScent-1.html",
                    gender_label="Unisex",
                    fragrantica_rating=None,
                    accords=["amber"],
                )
            )
            dtab._results_search_edit.setText("unisex")
            dtab._apply_results_filter()
            assert dtab._table.isRowHidden(0) is False
        finally:
            dtab.close()

        # Auto-Sync queue select/deselect respects hidden rows
        sync_dlg = FragranticaAutoSyncDialog(
            [Perfume(id=1, name="Lattafa Asad"), Perfume(id=2, name="Dior Sauvage")],
            scope_label="Kolekcja",
            bridge_running=False,
            bridge_url="http://127.0.0.1:0",
            get_setting_cb=db.get_setting,
            set_setting_cb=db.set_setting,
        )
        try:
            sync_dlg._queue_search.setText("Lattafa")
            sync_dlg._filter_queue_list()
            sync_dlg._deselect_all_queue_items()
            assert 1 in sync_dlg._excluded_pids
            assert 2 not in sync_dlg._excluded_pids
        finally:
            sync_dlg.close()

        # ComparePerfumesDialog updates window title on remove
        cmp_dlg = ComparePerfumesDialog([Perfume(id=1, name="A"), Perfume(id=2, name="B"), Perfume(id=3, name="C")])
        try:
            assert "(3)" in cmp_dlg.windowTitle()
            cmp_dlg._remove_at_index(0)
            assert "(2)" in cmp_dlg.windowTitle()
        finally:
            cmp_dlg.close()
    finally:
        db.close()


def test_v26_extra_polish_from_all_rounds(tmp_path) -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        # 1. WearLogTab: brak błędu timera po natychmiastowym zamknięciu/usunięciu
        wt = WearLogTab(
            get_all_perfumes_cb=list,
            get_all_notes_cb=list,
        )
        wt.close()
        wt.deleteLater()
        QApplication.processEvents()

        # 2. FragranticaAutoSyncDialog._build_query łączy markę i oficjalną nazwę
        sync = FragranticaAutoSyncDialog(
            [],
            scope_label="Kolekcja",
            bridge_running=False,
            bridge_url="http://127.0.0.1:0",
            get_setting_cb=db.get_setting,
            set_setting_cb=db.set_setting,
        )
        try:
            p_q = Perfume(name="Asad", brand="Lattafa", official_name="Asad")
            assert sync._build_query(p_q) == "Lattafa Asad"
        finally:
            sync.close()

        # 3. DiscoveryTab.clear_results czyści cache DNA
        dtab = DiscoveryTab(get_owned_cb=list)
        try:
            dtab._dna_cache_active = True
            dtab._cached_dna_acc_vec = {"vanilla": 1.0}
            dtab.clear_results()
            assert dtab._dna_cache_active is False
            assert dtab._cached_dna_acc_vec == {}
        finally:
            dtab.close()

        # 4. _PickPerfumeDialog: [wykluczony] i "Inne listy" + HeadToHeadDialog filtr rywali
        p1 = Perfume(id=1, name="One", list_type="owned")
        p2 = Perfume(id=2, name="Two", list_type="wishlist")
        pick = _PickPerfumeDialog([p1], {}, flagged_excluded_ids={1}, extra_candidates=[p2])
        try:
            assert "[wykluczony]" in pick._list.item(0).text()
            assert pick._chk_other_lists is not None
            pick._chk_other_lists.setChecked(True)
            assert pick._list.count() == 2
        finally:
            pick.close()

        h2h = HeadToHeadDialog(
            "One",
            [HeadToHeadRecord(opponent_id=2, wins=2, losses=0, ties=0), HeadToHeadRecord(opponent_id=3, wins=0, losses=1, ties=0)],
            {2: Perfume(id=2, name="Alpha"), 3: Perfume(id=3, name="Beta")},
        )
        try:
            h2h._h2h_search.setText("Beta")
            assert h2h._tbl is not None
            visible_names = [
                h2h._tbl.item(r, 0).text()
                for r in range(h2h._tbl.rowCount())
                if not h2h._tbl.isRowHidden(r)
            ]
            assert visible_names == ["Beta"]
        finally:
            h2h.close()

        # 5. export_xlsx: wrap_text i number_format
        xlsx_path = tmp_path / "polish.xlsx"
        p_exp = Perfume(
            name="TestX",
            user_rating=8.5,
            remaining_pct=75,
            accords=[Accord("amber", 90)],
            notes=PerfumeNotes(top=["bergamotka"], base=["wanilia"]),
        )
        export_xlsx([p_exp], xlsx_path)
        wb = load_workbook(xlsx_path)
        ws = wb.active
        assert ws.cell(row=2, column=8).number_format == "0.0"  # Moja ocena
        assert ws.cell(row=2, column=17).alignment.wrap_text is True  # Główne akordy
        assert ws.cell(row=2, column=35).number_format == '0"%"'  # Pozostało (%)
        wb.close()

        # 6. BatchActionBar.set_dynamic_options
        bar = BatchActionBar("owned")
        try:
            bar.set_dynamic_options(quick_tags=["MójTag", "Wieczór"], item_kinds=["Ekstrakt"])
            add_menu = bar._btn_tags.menu().actions()[0].menu()
            assert any("MójTag" in a.text() for a in add_menu.actions())
            assert any("Ekstrakt" in a.text() for a in bar._btn_form.menu().actions())
        finally:
            bar.close()

        # 7. ProfileTileCard: elide długiej nazwy bez spacji z pełnym tooltipem
        long_name = "A" * 32
        card = ProfileTileCard(UserProfile(id=9, name=long_name))
        try:
            lbls = [w for w in card.findChildren(object) if hasattr(w, "toolTip") and callable(w.toolTip) and w.toolTip() == long_name]
            assert len(lbls) >= 1
        finally:
            card.close()
    finally:
        db.close()
