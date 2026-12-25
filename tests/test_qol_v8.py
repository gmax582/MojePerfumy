"""Testy regresyjne dla Rundy 2 ulepszeń UX/QoL (qol_plan_v8.md)."""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.database import PerfumeDatabase
from src.discovery import DiscoveryResult
from src.enrichment import CandidateLink
from src.models import PerformanceMetrics, Perfume
from src.pricing import PriceHistoryPoint, compute_price_trend
from src.ranking_engine import RankingSession, RankingSessionItem
from src.ui.arena_dialogs import _SessionPlanDialog
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.declutter_dialog import DeclutterDialog
from src.ui.discovery_tab import DiscoveryTab
from src.ui.link_dialog import ManageLinksDialog
from src.ui.main_window import MainWindow
from src.ui.parfumo_sync_dialog import ParfumoAutoSyncDialog
from src.ui.price_history_dialog import PriceHistoryDialog
from src.ui.sotd_dialog import SotdDialog
from src.ui.stats_tab import StatsTab, _extract_pln_price
from src.ui.wishlist_tab import WishlistAndDedupeTab
from src.ui.workers import CandidateSearchThread


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def _make_win() -> tuple[PerfumeDatabase, MainWindow]:
    db = PerfumeDatabase(":memory:")
    win = MainWindow(db)
    return db, win


def test_p1_manage_links_multisource_skip_fetch_and_smart_paste() -> None:
    app = _app()
    p = Perfume(
        id=1,
        name="Dior Homme Intense",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Dior-Homme-Intense-13016.html",
        fragrantica_en_url="https://www.fragrantica.com/perfume/Dior/Dior-Homme-Intense-13016.html",
    )
    dlg = ManageLinksDialog(p)
    try:
        sources = [dlg._search_source_combo.itemData(i) for i in range(dlg._search_source_combo.count())]
        assert sources == ["fragrantica", "parfumo", "perfumehub"]

        # Smart paste ze snippetu tekstowego kieruje wszystkie 4 linki do właściwych pól
        dlg._frag_edit.clear()
        dlg._frag_en_edit.clear()
        snippet = (
            "Sprawdź: https://www.fragrantica.pl/perfumy/Dior/Dior-Homme-Intense-13016.html "
            "oraz EN https://www.fragrantica.com/perfume/Dior/Dior-Homme-Intense-13016.html "
            "i Parfumo https://www.parfumo.com/Perfumes/Dior/Dior_Homme_Intense "
            "plus https://perfumehub.pl/dior-homme-intense-woda-perfumowana-dla-mezczyzn"
        )
        app.clipboard().setText(snippet)
        dlg._on_smart_paste()
        assert "fragrantica.pl" in dlg._frag_edit.text()
        assert "fragrantica.com" in dlg._frag_en_edit.text()
        assert "parfumo.com" in dlg._parfumo_edit.text()
        assert "perfumehub.pl" in dlg._perfumehub_edit.text()

        # CandidateSearchThread kieruje do właściwej metody wzbogacacza
        class _FakeEnricher:
            def __init__(self, **_kwargs: object) -> None:
                pass

            def close(self) -> None:
                pass

            def search_parfumo_candidates(self, _q: str) -> list[CandidateLink]:
                return [CandidateLink(title="Parfumo Hit", url="https://www.parfumo.com/Perfumes/X/Y", score=1.0)]

            def search_perfumehub_candidates(self, _q: str) -> list[CandidateLink]:
                return [CandidateLink(title="PH Hit", url="https://perfumehub.pl/x-y", score=1.0)]

            def search_fragrantica_candidates(
                self,
                _q: str,
                brand_hint: str = "",  # noqa: ARG002
                parfumo_url: str = "",  # noqa: ARG002
            ) -> list[CandidateLink]:
                return [CandidateLink(title="Frag Hit", url="https://www.fragrantica.pl/perfumy/X/Y-1.html", score=1.0)]

        with patch("src.ui.workers.PerfumeEnricher", _FakeEnricher):
            for src, expected in (
                ("parfumo", "https://www.parfumo.com/Perfumes/X/Y"),
                ("perfumehub", "https://perfumehub.pl/x-y"),
                ("fragrantica", "https://www.fragrantica.pl/perfumy/X/Y-1.html"),
            ):
                th = CandidateSearchThread("test", source=src)
                got: list[list[CandidateLink]] = []
                th.candidatesReady.connect(got.append)
                th.run()
                assert got and got[0][0].url == expected

        # Zapis bez pobierania ustawia skip_fetch=True
        dlg._on_accept(skip_fetch=True)
        assert dlg.result_data is not None
        assert dlg.result_data.skip_fetch is True
    finally:
        dlg.close()


def test_p2_discovery_bottle_toggle_running_lock_filter_and_shop_target() -> None:
    app = _app()
    tab = DiscoveryTab()
    try:
        assert tab._require_bottle_cb.isChecked() is True
        assert tab._min_price_100ml_spin.isEnabled() is True

        tab._require_bottle_cb.setChecked(False)
        assert tab._min_bottle_spin.isEnabled() is False
        assert tab._min_price_100ml_spin.isEnabled() is False
        assert tab._max_price_100ml_spin.isEnabled() is False
        crit = tab.build_criteria()
        assert crit.min_price_per_100ml_pln is None
        assert crit.max_price_per_100ml_pln is None

        tab._set_running_ui(True)
        assert tab._min_bottle_spin.isEnabled() is False
        assert tab._require_bottle_cb.isEnabled() is False
        tab._set_running_ui(False)
        assert tab._require_bottle_cb.isEnabled() is True
        # Odznaczone pole flakonu nadal utrzymuje wyłączone limity po zakończeniu skanu
        assert tab._min_bottle_spin.isEnabled() is False

        r1 = DiscoveryResult(
            brand="Creed",
            official_name="Aventus",
            display_name="Creed Aventus",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Creed/Aventus-9828.html",
            accords=["owocowy", "dymny"],
        )
        r2 = DiscoveryResult(
            brand="Dior",
            official_name="Homme",
            display_name="Dior Homme",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Homme-13015.html",
            accords=["irysowy"],
        )
        tab.append_result(r1)
        tab.append_result(r2)
        tab._results_search_edit.setText("irysowy")
        visible_names = [
            tab._table.item(r, 0).text()
            for r in range(tab._table.rowCount())
            if not tab._table.isRowHidden(r)
        ]
        assert visible_names == ["Dior Homme"]
        tab._results_search_edit.clear()

        # Ochrona przed ponownym dodaniem tego samego wyniku w obrębie listy
        emitted: list[tuple[list[DiscoveryResult], str]] = []
        tab.addResultsRequested.connect(lambda items, target: emitted.append((items, target)))
        row_av = next(r for r in range(tab._table.rowCount()) if "Aventus" in tab._table.item(r, 0).text())
        tab._table.selectRow(row_av)
        tab._emit_add_selected("shop")
        assert len(emitted) == 1
        assert emitted[0][1] == "shop"
        assert tab._table.item(row_av, 0).text().startswith("✓ ")
        tab._emit_add_selected("shop")
        assert len(emitted) == 1
    finally:
        tab.close()

    # MainWindow obsługuje cel "shop" oraz omija duplikat przez PerfumeMatchIndex
    db, win = _make_win()
    try:
        shop = db.create_shop("TestShop")
        win._active_shop_id = shop.id
        existing = Perfume(name="Creed Aventus", brand="Creed", list_type="shop")
        db.add_perfume(existing, shop_id=shop.id)
        win._reload_all()
        dup = DiscoveryResult(
            brand="Creed",
            official_name="Aventus",
            display_name="Creed Aventus",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Creed/Aventus-9828.html",
        )
        fresh = DiscoveryResult(
            brand="Nishane",
            official_name="Hacivat",
            display_name="Nishane Hacivat",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Nishane/Hacivat-44174.html",
        )
        def _accept_shop_dlg(dlg_self) -> int:
            dlg_self.selected_shop_id = int(shop.id)
            dlg_self.new_shop_name = ""
            dlg_self.replace_existing = False
            return QDialog.DialogCode.Accepted

        with patch("src.ui.shop_dialogs.SaveToShopTargetDialog.exec", new=_accept_shop_dlg):
            win._on_add_discovery_results([dup, fresh], "shop")
        app.processEvents()
        shop_items = db.list_perfumes("shop", shop_id=shop.id)
        assert {p.name for p in shop_items} == {"Creed Aventus", "Nishane Hacivat"}
    finally:
        win.close()


def test_p3_bulk_import_and_dedupe_editability_and_non_destructive_send() -> None:
    app = _app()
    tab = BulkImportTab(get_existing_cb=lambda _lt: [])
    try:
        tab._input_edit.setPlainText("Dior Homme Intense 50 ml odlewka\nChanel Bleu de Chanel")
        tab.refresh_preview()
        assert tab._orig_kind_vol[0][0] == "Odlewka"
        assert tab._orig_kind_vol[0][1] == "50ml"
        # Zmiana wartości domyślnych nie nadpisuje jawnie wykrytej odlewki/pojemności
        idx_fl = tab._default_kind_combo.findData("Flakon")
        tab._default_kind_combo.setCurrentIndex(idx_fl)
        tab._default_vol_edit.setText("100 ml")
        tab.refresh_preview()
        assert tab._table.item(0, 1).text() == "50ml"
        assert tab._table.item(0, 2).text() == "Odlewka"
        assert tab._table.item(1, 1).text() == "100 ml"
        assert tab._table.item(1, 2).text() == "Flakon"

        # Edycja pojemności, formy oraz ceny (kolumna 5) aktualizuje wpis
        tab._table.item(1, 1).setText("75 ml")
        tab._table.item(1, 2).setText("tester")
        tab._table.item(1, 5).setText("399 zł")
        assert tab._parsed_entries[1].extracted_volume == "75 ml"
        assert tab._parsed_entries[1].extracted_kind == "tester"
        assert tab._parsed_entries[1].extracted_price == "399 zł"

        # Ręczne odhaczenie wiersza jest zapamiętywane przez _row_override_checked
        tab._table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        assert tab._row_override_checked[0] is False
    finally:
        tab.close()

    wl = WishlistAndDedupeTab(
        get_owned_cb=lambda: [Perfume(id=1, name="Dior Sauvage", list_type="owned")],
        get_wishlist_cb=lambda: [],
    )
    try:
        wl._store_input.setPlainText("Dior Sauvage 100 ml - 400 zł\nNishane Ani 10 ml - 90 zł")
        wl.run_deduplication()
        assert wl._kept_table.rowCount() == 1
        assert wl._kept_table.item(0, 1).flags() & Qt.ItemFlag.ItemIsEditable
        assert wl._kept_table.item(0, 2).flags() & Qt.ItemFlag.ItemIsEditable

        wl._kept_table.item(0, 1).setText("15 ml")
        wl._kept_table.item(0, 2).setText("120 zł")
        with patch("src.ui.wishlist_tab.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            wl._chk_rm_wishlist.setChecked(not wl._chk_rm_wishlist.isChecked())
        app.processEvents()
        # Po zmianie opcji filtru deduplikacja uruchamia się ponownie automatycznie
        assert wl._kept_table.rowCount() == 1

        emitted: list[tuple[list, bool]] = []
        wl.addEntriesToWishlist.connect(lambda entries, enrich: emitted.append((entries, enrich)))
        wl._add_kept_to_wishlist()
        assert len(emitted) == 1
        # Lista robocza i raport pozostają zachowane (nieczyszczone po cichu)
        assert "Nishane Ani" in wl._store_input.toPlainText()
        assert len(wl._report.kept) == 1
    finally:
        wl.close()


def test_p4_arena_filters_sort_plan_blotter_remove_slot_and_history_undo() -> None:
    app = _app()
    db, win = _make_win()
    try:
        p1 = db.add_perfume(Perfume(name="Alpha Scent", brand="BrandA", tier="C", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Beta Scent", brand="BrandB", tier="B", list_type="owned"))
        p3 = db.add_perfume(Perfume(name="Gamma Scent", brand="BrandC", tier="A", list_type="owned"))
        p4 = db.add_perfume(Perfume(name="Delta Scent", brand="BrandD", tier="S", list_type="owned"))
        win._reload_all()
        arena = win._ranking_tab

        # Utwórz zakończoną sesję oraz aktywną sesję
        s_done = db.create_ranking_session(
            RankingSession(
                status="completed",
                group_size=2,
                mode="optimal",
                notes="wieczorny test blotter",
                items=[
                    RankingSessionItem(perfume_id=int(p1.id), slot_index=0, spot_label="L nadgarstek", rank_place=1),
                    RankingSessionItem(perfume_id=int(p2.id), slot_index=1, spot_label="P nadgarstek", rank_place=2),
                ],
                created_at="2026-06-01T10:00:00",
                completed_at="2026-06-01T12:00:00",
            )
        )
        s_act = db.create_ranking_session(
            RankingSession(
                status="active",
                group_size=2,
                mode="manual",
                notes="oczekująca runda",
                items=[
                    RankingSessionItem(perfume_id=int(p3.id), slot_index=0, spot_label="L nadgarstek"),
                    RankingSessionItem(perfume_id=int(p4.id), slot_index=1, spot_label="P nadgarstek"),
                ],
            )
        )
        arena.refresh()

        # Filtr tabeli rankingu
        arena._ranking_search_edit.setText("alpha")
        hidden_states = [arena.ranking_table.isRowHidden(r) for r in range(arena.ranking_table.rowCount())]
        assert hidden_states.count(False) == 1
        arena._ranking_search_edit.clear()

        # Sortowanie po kolumnie nazwy (bezpieczne przełączanie kierunku)
        arena._on_ranking_header_clicked(1)
        assert arena.ranking_table.rowCount() >= 4

        # Przełącznik blotter na żywo i ikona karty
        arena.load_custom_group([int(p1.id), int(p2.id), int(p3.id), int(p4.id)])
        idx_bl = arena._spot_combo.findData("blotter")
        arena._spot_combo.setCurrentIndex(idx_bl)
        assert "blotter" in arena._slot_cards[0]._spot_label.casefold()
        assert "📄" in arena._slot_cards[0]._spot_lbl.text()

        # Usuwanie slotu 4 -> 3 -> 2
        arena._on_remove_slot(3)
        assert len(arena._current_items) == 3
        arena._on_remove_slot(2)
        assert len(arena._current_items) == 2

        # Podgląd zmian w zastosowaniu sugerowanych tierów (checkable QDialog od v28)
        with patch("src.ui.ranking_arena_views_mixin.QDialog.exec", return_value=QDialog.DialogCode.Rejected):
            arena._on_apply_suggested_tiers()

        # Filtr historii i klonowanie
        arena._history_search_edit.setText("wieczorny")
        vis_hist = [r for r in range(arena.history_table.rowCount()) if not arena.history_table.isRowHidden(r)]
        assert len(vis_hist) == 1
        arena._history_search_edit.clear()

        # Usuwanie aktywnej sesji przez baner
        idx_act = arena._active_sessions_combo.findData(int(s_act.id))
        arena._active_sessions_combo.setCurrentIndex(idx_act)
        with patch("src.ui.ranking_arena_tab.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            arena._delete_selected_active_session()
        assert all(s.id != s_act.id for s in db.list_ranking_sessions())

        # Multi-usuwanie historii + Cofnij usunięcie zachowuje created_at/completed_at
        row_done = next(
            r for r in range(arena.history_table.rowCount())
            if arena.history_table.item(r, 0).data(Qt.ItemDataRole.UserRole) == int(s_done.id)
        )
        arena.history_table.selectRow(row_done)
        with patch("src.ui.ranking_arena_views_mixin.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            arena._delete_selected_history_session()
        assert all(s.id != s_done.id for s in db.list_ranking_sessions())
        assert arena._btn_hist_undo_del.isHidden() is False
        arena._undo_last_history_delete()
        restored = [s for s in db.list_ranking_sessions() if s.notes == "wieczorny test blotter"]
        assert len(restored) == 1
        assert restored[0].created_at == "2026-06-01T10:00:00"
        assert restored[0].completed_at == "2026-06-01T12:00:00"

        # _SessionPlanDialog: regeneracja liczby rund + wybór podzbioru + Wczytaj Rundę #1
        sample_plan = [
            [
                RankingSessionItem(perfume_id=int(p1.id), slot_index=0, spot_label="L nadgarstek"),
                RankingSessionItem(perfume_id=int(p2.id), slot_index=1, spot_label="P nadgarstek"),
            ]
            for _ in range(3)
        ]
        by_id = {int(p.id): p for p in (p1, p2, p3, p4)}
        pdlg = _SessionPlanDialog(sample_plan, by_id, generate_cb=lambda n: sample_plan[:1] * n)
        try:
            pdlg._count_spin.setValue(4)
            pdlg._regenerate_plan()
            assert pdlg._tbl.rowCount() == 4
            pdlg._tbl.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
            assert len(pdlg._selected_plan_rounds()) == 3
            pdlg._on_load_first()
            assert pdlg.load_first_round is True
            assert len(pdlg.selected_rounds) == 1
        finally:
            pdlg.close()
        app.processEvents()
    finally:
        win.close()


def test_p5_price_trend_history_dialog_stats_and_declutter_valuation() -> None:
    app = _app()
    # Trend porównuje zgodną pojemność (nie miesza 10 ml z 100 ml) — kolejność DESC
    same_vol = [
        PriceHistoryPoint(price_pln=400.0, volume_ml=100.0, per_100ml=400.0, recorded_at="2026-05-10T10:00:00"),
        PriceHistoryPoint(price_pln=80.0, volume_ml=10.0, per_100ml=800.0, recorded_at="2026-05-05T10:00:00"),
        PriceHistoryPoint(price_pln=500.0, volume_ml=100.0, per_100ml=500.0, recorded_at="2026-05-01T10:00:00"),
    ]
    trend_b = compute_price_trend(same_vol, match_latest_volume=True)
    assert trend_b is not None
    assert trend_b.points_count == 2
    assert trend_b.diff_vs_prev_pct == pytest.approx(-20.0)

    # PriceHistoryDialog: filtr pojemności, ostrzeżenie "inna poj." i usuwanie outliera (kolejność DESC)
    deleted_ids: list[int] = []
    rows = [
        {"id": 11, "price_pln": 80.0, "volume_ml": 10.0, "per_100ml": 800.0, "recorded_at": "2026-05-02T10:00:00"},
        {"id": 10, "price_pln": 400.0, "volume_ml": 100.0, "per_100ml": 400.0, "recorded_at": "2026-05-01T10:00:00"},
    ]
    hdlg = PriceHistoryDialog(
        "Test Scent",
        rows,
        on_delete_entry=lambda eid: deleted_ids.append(eid) or True,
    )
    try:
        assert "inna poj." in hdlg._table.item(0, 4).text()
        idx_bottles = hdlg._vol_filter.findData("bottles")
        hdlg._vol_filter.setCurrentIndex(idx_bottles)
        assert hdlg._table.rowCount() == 1
        hdlg._table.selectRow(0)
        hdlg._on_delete_selected()
        assert deleted_ids == [10]
        assert hdlg.deleted_any is True
    finally:
        hdlg.close()

    # StatsTab: wycena uwzględnia remaining_pct i filtry puste/flakony + kopiowanie podsumowania
    p_full = Perfume(
        id=1,
        name="Full Bottle",
        item_kind="Flakon",
        volume="100 ml",
        remaining_pct=50,
        price="400 zł",
        list_type="owned",
    )
    p_empty = Perfume(
        id=2,
        name="Empty Bottle",
        item_kind="Flakon",
        volume="100 ml",
        remaining_pct=0,
        price="300 zł",
        list_type="owned",
    )
    p_decant = Perfume(
        id=3,
        name="Small Decant",
        item_kind="Odlewka",
        volume="10 ml",
        remaining_pct=100,
        price="60 zł",
        list_type="owned",
    )
    assert _extract_pln_price(p_full) == pytest.approx(200.0)
    assert _extract_pln_price(p_empty) is None

    stats = StatsTab(lambda lt: [p_full, p_empty, p_decant] if lt == "owned" else [])
    try:
        stats._chk_exclude_empty.setChecked(True)
        stats._chk_bottles_only.setChecked(True)
        stats._refresh_analytics_only()
        assert [p.id for p in stats._last_stats_owned] == [1]
        stats._copy_stats_summary()
        clip_txt = app.clipboard().text()
        assert "Statystyki kolekcji" in clip_txt
        assert "200 zł" in clip_txt
    finally:
        stats.close()


def test_p6_declutter_expansion_and_jump_and_sotd_rotation_profile_setting() -> None:
    app = _app()
    owned = [
        Perfume(id=i, name=f"Perfum {i}", item_kind="Flakon", volume="100 ml", remaining_pct=80, price="200 zł", tier="C")
        for i in range(1, 46)
    ]
    owned[0].user_tags = ["Do sprzedaży"]
    dlg = DeclutterDialog(owned)
    try:
        assert "Perfum 1" in dlg.format_sell_list_text()
        assert "Flakon" in dlg.format_sell_list_text()
        # Ograniczenie do 40 i przycisk rozwinięcia do wszystkich 45
        dlg._expand_section("forgotten")
        assert "forgotten" in dlg._expanded_sections
        dlg._chk_hide_tagged.setChecked(True)
        dlg._search_edit.setText("Perfum 2")
        app.processEvents()
        # Wywołanie jump dla MainWindow
        dlg._pick("jump", 2)
        assert dlg.action_result == ("jump", 2)
    finally:
        dlg.close()

    # SotdDialog: rotacja przy Losuj, zawsze widoczny reset pominiętych, tylko pełne flakony, per-profile skip_days
    db, win = _make_win()
    try:
        for i in range(1, 6):
            db.add_perfume(
                Perfume(
                    name=f"Sotd {i}",
                    item_kind="Odlewka" if i == 1 else "Flakon",
                    volume="10 ml" if i == 1 else "100 ml",
                    remaining_pct=100,
                    tier="S",
                    list_type="owned",
                )
            )
        win._reload_all()
        sotd = SotdDialog(db, win._owned_cache, parent=win)
        try:
            first_ids = list(sotd._last_shown_ids)
            assert len(first_ids) == 3
            sotd._on_reroll_clicked()
            second_ids = list(sotd._last_shown_ids)
            # Przy 5 kandydatach drugie losowanie unika wcześniej pokazanych 3
            assert not (set(first_ids) & set(second_ids))

            sotd._on_dismiss(first_ids[0])
            assert sotd._btn_reset_dismissed.isHidden() is False
            assert "(1)" in sotd._btn_reset_dismissed.text()

            sotd._chk_full_bottles.setChecked(True)
            assert all(pid != win._owned_cache[0].id for pid in sotd._last_shown_ids)

            # Zapis per-profile skip_days
            sotd._skip_spin.setValue(7)
            assert db.get_setting(f"sotd_skip_days_p{win._current_profile.id}") == "7"
        finally:
            sotd.close()
    finally:
        win.close()


def test_p7_separate_progress_cards_bridge_url_match_and_sync_dialog_prefs() -> None:
    app = _app()
    db, win = _make_win()
    try:
        p1 = db.add_perfume(
            Perfume(
                name="First Owned",
                list_type="owned",
                fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html",
            )
        )
        p2 = db.add_perfume(
            Perfume(
                name="Second Owned",
                list_type="owned",
                fragrantica_url="https://www.fragrantica.pl/perfumy/Chanel/Bleu-9099.html",
            )
        )
        win._reload_all()

        # Worker i Auto-Sync używają osobnych kart postępu i osobnych przycisków stop
        win.parfumo_bridge._active = True
        win.parfumo_bridge._sync_mode = "parfumo"
        win._on_worker_started(int(p1.id), "First Owned", 0, 2)
        win._on_parfumo_sync_progress(1, 3, "Second Owned")
        assert win._progress_card.isHidden() is False
        assert win._sync_progress_card.isHidden() is False

        with patch.object(win.worker, "cancel_pending"), patch.object(win.parfumo_bridge, "stop_queue") as stop_b:
            win._on_cancel_worker_clicked()
            assert win._progress_card.isHidden() is True
            assert win._sync_progress_card.isHidden() is False
            stop_b.assert_not_called()

        with patch.object(win.parfumo_bridge, "stop_queue", return_value=True) as stop_b:
            win._on_cancel_auto_sync_clicked()
            stop_b.assert_called_once_with(emit_finished=True)
            assert win._sync_progress_card.isHidden() is True
        win.parfumo_bridge._active = False

        # Ręczny push Fragrantica (perfume_id == 0) dopasowuje po URL we wszystkich listach
        win._collection_tab.collection_list.select_by_id(int(p1.id))
        win._on_bridge_fragrantica_data(
            0,
            int(win._current_profile.id or 1),
            {
                "fragrantica_url": "https://www.fragrantica.pl/perfumy/Chanel/Bleu-9099.html",
                "official_name": "Bleu de Chanel",
                "fragrantica_rating": 4.2,
            },
        )
        p2_after = db.get_perfume(int(p2.id))
        p1_after = db.get_perfume(int(p1.id))
        assert p2_after is not None and p2_after.metrics.fragrantica_rating == pytest.approx(4.2)
        assert p1_after is not None and p1_after.metrics.fragrantica_rating is None

        # ParfumoAutoSyncDialog: niche skip, odhaczenie w podglądzie, stop aktywnej kolejki, zapis prefs per-profil
        niche = Perfume(
            id=99,
            name="Niche Zero Votes",
            parfumo_url="https://www.parfumo.com/Perfumes/Niche/Zero",
            metrics=PerformanceMetrics(parfumo_scent=8.1, parfumo_scent_votes=0, parfumo_longevity=7.5),
        )
        other = Perfume(id=100, name="Other Missing", parfumo_url="https://www.parfumo.com/Perfumes/X/Other")
        stopped: list[bool] = []
        dlg = ParfumoAutoSyncDialog(
            [niche, other],
            scope_label="Kolekcja",
            bridge_running=True,
            bridge_url="http://127.0.0.1:47621",
            active_queue_count=2,
            stop_queue_cb=lambda: stopped.append(True) or True,
            get_setting_cb=db.get_setting,
            set_setting_cb=db.set_setting,
            profile_id=win._current_profile.id,
        )
        try:
            assert len(dlg.selected_items) == 2
            dlg._chk_skip_missing_votes.setChecked(True)
            assert [it.perfume_id for it in dlg.selected_items] == [100]
            dlg._queue_list.item(0).setCheckState(Qt.CheckState.Unchecked)
            assert dlg.selected_items == []
            dlg._queue_list.item(0).setCheckState(Qt.CheckState.Checked)
            assert len(dlg.selected_items) == 1

            dlg._btn_stop_active_queue.click()
            assert stopped == [True]
            assert dlg._active_queue_count == 0

            idx_35 = dlg._delay_combo.findData(3500)
            dlg._delay_combo.setCurrentIndex(idx_35)
            dlg._on_start()
        finally:
            dlg.close()

        dlg2 = ParfumoAutoSyncDialog(
            [niche, other],
            scope_label="Kolekcja",
            bridge_running=True,
            bridge_url="http://127.0.0.1:47621",
            get_setting_cb=db.get_setting,
            set_setting_cb=db.set_setting,
            profile_id=win._current_profile.id,
        )
        try:
            assert dlg2._delay_combo.currentData() == 3500
            assert dlg2._chk_skip_missing_votes.isChecked() is True
        finally:
            dlg2.close()
        app.processEvents()
    finally:
        win.close()
