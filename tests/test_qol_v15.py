"""Testy weryfikacyjne ulepszeń Quality of Life i poprawek UX — Runda 15 (improvement_proposals_plan.md)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QDate, QItemSelectionModel
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMessageBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.database import PerfumeDatabase
from src.db_transactions_mixin import LedgerTransaction
from src.discovery import DiscoveryResult
from src.enrichment.service import PerfumeEnricher
from src.models import PerformanceMetrics, Perfume
from src.ranking_engine import RankingSession, RankingSessionItem
from src.ui.collection_tab import CollectionTab
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.main_window import MainWindow
from src.ui.main_window_sync_mixin import MainWindowSyncMixin
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.shopping_cart_dialog import ShoppingCartDialog
from src.ui.wear_log_tab import WearLogTab, _QuickWearLogDialog
from src.ui.wishlist_tab import WishlistAndDedupeTab


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_qol15_1_discovery_persistence_shop_dialog_existing_badges_and_covers(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "qol15_disc.db")
    p_a = db.get_active_profile()
    p_b = db.create_profile("Drugi")
    assert p_a.id is not None and p_b.id is not None

    win = MainWindow(db=db)
    try:
        # Persystencja filtrów per profil
        tab = win._discovery_tab
        tab._min_rating_spin.setValue(4.35)
        tab._exclude_existing_cb.setChecked(False)
        tab._brands_edit.setText("Xerjoff")
        tab._auto_download_covers_cb.setChecked(False)
        tab.save_criteria()
        raw_a = db.get_setting(f"discovery_criteria_p{p_a.id}", "")
        assert '"min_rating": 4.35' in raw_a

        # Profil Drugi nie dziedziczy kryteriów profilu A
        win._switch_profile(int(p_b.id), require_pin=False)
        tab._min_rating_spin.setValue(3.80)
        tab.save_criteria()
        assert '"min_rating": 3.8' in db.get_setting(f"discovery_criteria_p{p_b.id}", "")
        win._switch_profile(int(p_a.id), require_pin=False)
        assert tab._min_rating_spin.value() == pytest.approx(4.35)
        assert tab._brands_edit.text() == "Xerjoff"

        # Oznaczanie pozycji już posiadanych i z Listy Życzeń
        db.add_perfume(Perfume(name="Xerjoff Lira", list_type="owned"))
        db.add_perfume(Perfume(name="Nishane Ani", list_type="wishlist"))
        win._reload_all()
        r_own = DiscoveryResult(brand="Xerjoff", official_name="Lira", display_name="Xerjoff Lira", fragrantica_url="")
        r_wl = DiscoveryResult(brand="Nishane", official_name="Ani", display_name="Nishane Ani", fragrantica_url="")
        tab.clear_results()
        tab.append_result(r_own)
        tab.append_result(r_wl)
        texts = {tab._table.item(r, 0).text() for r in range(tab._table.rowCount())}
        assert "[Masz] Xerjoff Lira" in texts
        assert "[Życzenia] Nishane Ani" in texts
        assert r_own.display_name == "Xerjoff Lira"

        # Anulowanie SaveToShopTargetDialog cofa oznaczenie ✓ dodano
        r_new = DiscoveryResult(brand="Dior", official_name="Homme", display_name="Dior Homme", fragrantica_url="")
        tab.clear_results()
        tab.append_result(r_new)
        tab._table.selectRow(0)
        with patch("src.ui.shop_dialogs.SaveToShopTargetDialog.exec", return_value=QDialog.DialogCode.Rejected):
            tab._emit_add_selected("shop")
        assert not tab._table.item(0, 0).text().startswith("✓ ")
        assert db.list_perfumes("shop") == []

        # Akceptacja SaveToShopTargetDialog zapisuje do wybranego nowego sklepu
        shop_target = db.create_shop("PerfumeriaTest")
        win._shops_cache = db.list_shops()

        def _accept_shop_dlg(dlg_self) -> int:
            dlg_self.selected_shop_id = int(shop_target.id)
            dlg_self.new_shop_name = ""
            dlg_self.replace_existing = False
            return QDialog.DialogCode.Accepted

        with patch("src.ui.shop_dialogs.SaveToShopTargetDialog.exec", new=_accept_shop_dlg):
            tab._emit_add_selected("shop")
        shop_items = db.list_perfumes("shop", shop_id=shop_target.id)
        assert len(shop_items) == 1 and shop_items[0].name == "Dior Homme"

        # Brak lokalnej okładki wymusza auto-enrichment, a lowercase "fragrantica" nie powoduje ponownego scrapowania
        p_cover = Perfume(
            name="Cover Test",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Test/Cover-1.html",
            perfumehub_url="https://perfumehub.pl/cover",
            image_url="https://example.com/bottle.jpg",
            image_local_path="",
            enrichment_status="done",
            enrichment_sources=["fragrantica", "perfumehub"],
        )
        assert MainWindowSyncMixin._needs_auto_enrichment(p_cover) is True
        run_frag, _run_parf, _run_sc, _run_ph = PerfumeEnricher._plan_active_sources(
            p_cover,
            list(p_cover.enrichment_sources),
            manual_source=None,
            normalized_parfumo_extra="",
            normalized_perfumehub_extra="",
            force_search=False,
            perfumehub_only=False,
            skip_existing_sources=True,
        )
        assert run_frag is False

        # Usunięcie profilu czyści również nowe klucze ustawień
        db.set_setting(f"smart_views_wl_p{p_b.id}", "[]")
        db.delete_profile(int(p_b.id))
        assert db.get_setting(f"discovery_criteria_p{p_b.id}", "") == ""
        assert db.get_setting(f"smart_views_wl_p{p_b.id}", "") == ""
    finally:
        win.close()
        db.close()


def test_qol15_2_arena_tournament_launch_and_history_undo_stack() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    ps = [db.add_perfume(Perfume(name=f"Arena {i}", list_type="owned", tier="S")) for i in range(1, 5)]
    tab = RankingArenaTab(db, lambda lt: db.list_perfumes(lt or "owned"))
    try:
        tab.refresh()
        tab._excluded_ids = {int(ps[3].id)}
        captured_calls: list[dict[str, object]] = []
        emitted_compare: list[list[Perfume]] = []
        tab.comparePerfumesRequested.connect(emitted_compare.append)

        class _FakeTournamentDlg:
            def __init__(self, _db, pool, *, arena_stats_by_id=None, on_compare_pair=None, **_kwargs) -> None:
                captured_calls.append({"pool_ids": [int(p.id) for p in pool], "stats": arena_stats_by_id})
                if on_compare_pair is not None and len(pool) >= 2:
                    on_compare_pair(pool[0], pool[1])
                self.arena_sessions_created = False

            def exec(self) -> int:
                return QDialog.DialogCode.Accepted

        with patch("src.ui.tournament_dialog.TournamentDialog", _FakeTournamentDlg):
            tab._open_tournament_dialog()

        assert len(captured_calls) == 1
        assert int(ps[3].id) not in captured_calls[0]["pool_ids"]
        assert len(emitted_compare) == 1 and len(emitted_compare[0]) == 2

        # Dwie sesje (jedna ślepa), usuwamy jedną, potem czyścimy całą historię — stos cofa obie z flagami blind!
        s1 = db.create_ranking_session(
            RankingSession(
                status="completed",
                group_size=2,
                items=[
                    RankingSessionItem(perfume_id=int(ps[0].id), slot_index=0, rank_place=1),
                    RankingSessionItem(perfume_id=int(ps[1].id), slot_index=1, rank_place=2),
                ],
            )
        )
        s2 = db.create_ranking_session(
            RankingSession(
                status="completed",
                group_size=2,
                items=[
                    RankingSessionItem(perfume_id=int(ps[1].id), slot_index=0, rank_place=1),
                    RankingSessionItem(perfume_id=int(ps[2].id), slot_index=1, rank_place=2),
                ],
            )
        )
        tab._set_session_blind_flag(int(s2.id), True)
        tab._toast_action_enabled = True
        toasts: list[tuple[str, str]] = []
        tab.toastActionRequested.connect(lambda msg, lbl, _cb: toasts.append((msg, lbl)))
        tab.refresh()

        tab.history_table.selectRow(0)
        with patch("src.ui.ranking_arena_views_mixin.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            tab._delete_selected_history_session()
        assert len(db.list_ranking_sessions()) == 1
        assert len(tab._deleted_history_stack) == 1
        assert toasts[-1][1] == "↩ Cofnij"

        with patch("src.ui.ranking_arena_views_mixin.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            tab._clear_all_history()
        assert len(db.list_ranking_sessions()) == 0
        assert len(tab._deleted_history_stack) == 2
        assert "2" in tab._btn_hist_undo_del.text()

        # Cofnięcie #1 przywraca s1, cofnięcie #2 przywraca s2 (z flagą blind!)
        tab._undo_last_history_delete()
        assert len(db.list_ranking_sessions()) == 1
        tab._undo_last_history_delete()
        restored = db.list_ranking_sessions()
        assert len(restored) == 2
        assert len(tab._blind_session_ids()) == 1
        assert s1.id is not None and s2.id is not None
    finally:
        tab.close()
        db.close()


def test_qol15_3_shopping_cart_extra_cost_ledger_booking_and_undo(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "qol15_cart.db")
    shop = db.create_shop("TestShop")
    wl = db.add_perfume(Perfume(name="Wish Buy", list_type="wishlist", volume="50 ml", price="200 zł"))
    sp = db.add_perfume(Perfume(name="Shop Buy", list_type="shop", shop_id=shop.id, volume="10 ml", price="65 zł"))
    assert wl.id is not None and sp.id is not None

    win = MainWindow(db=db)
    try:
        win._reload_all()

        def _fake_exec(dlg_self: ShoppingCartDialog) -> int:
            dlg_self._extra_cost_spin.setValue(18.50)
            dlg_self._chk_book_ledger.setChecked(True)
            idx_ord = dlg_self._ledger_status_combo.findData("ordered")
            dlg_self._ledger_status_combo.setCurrentIndex(idx_ord)
            # Pkt 15 (audyt v4): domyślnie „W drodze” odkłada przeniesienie do odbioru paczki; ten test weryfikuje tryb natychmiastowy
            dlg_self._chk_defer_owned.setChecked(False)
            dlg_self.purchased_perfumes = [wl, sp]
            return QDialog.DialogCode.Accepted

        with patch.object(ShoppingCartDialog, "exec", new=_fake_exec):
            win._on_open_shopping_cart(initial_selected_ids={int(wl.id), int(sp.id)})

        assert len(db.list_perfumes("owned")) == 2
        assert len(db.list_perfumes("wishlist")) == 0
        txs = db.list_transactions()
        assert len(txs) == 3  # 2x buy + 1x shipping
        assert sum(t.amount_pln for t in txs if t.tx_type == "buy") == pytest.approx(265.0)
        assert any(t.tx_type == "shipping" and t.amount_pln == pytest.approx(18.50) and t.status == "ordered" for t in txs)

        raw_state = db.get_setting(win._cart_state_setting_key(), "")
        st = json.loads(raw_state)
        assert st["book_ledger"] is True
        assert st["ledger_status"] == "ordered"

        # Cofnięcie zakupu przywraca Wish na Listę Życzeń, usuwa kopię ze Sklepu i usuwa wpisy Księgi
        assert win._undo_stack[-1]["kind"] == "cart_purchase"
        win._undo_last_action()
        assert len(db.list_perfumes("owned")) == 0
        assert len(db.list_perfumes("wishlist")) == 1
        assert len(db.list_transactions()) == 0
    finally:
        win.close()
        db.close()


def test_qol15_4_decant_studio_offer_edit_overbook_and_shipped_exit() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="Alpha 100", list_type="owned", volume="100 ml", remaining_pct=100))
    p2 = db.add_perfume(Perfume(name="Beta 50", list_type="owned", volume="50 ml", remaining_pct=100))
    assert p1.id is not None and p2.id is not None
    o1 = db.upsert_decant_offer(int(p1.id), price_per_ml=5.0, keep_ml=70.0)  # 30 ml dost.
    o2 = db.upsert_decant_offer(int(p2.id), price_per_ml=8.0, keep_ml=20.0)  # 30 ml dost.
    assert o1.id is not None and o2.id is not None

    manual_sell = db.add_transaction(
        LedgerTransaction(tx_type="sell", amount_pln=99.0, tracking_note="Ręczna sprzedaż")
    )
    rem_events: list[tuple[int, int]] = []
    dlg = DecantStudioDialog(db, [p1, p2], on_perfume_remaining_changed=lambda pid, pct: rem_events.append((pid, pct)))
    try:
        # Filtr ofert i szybkie wstrzymanie/wznowienie
        dlg._offers_search.setText("Beta")
        assert dlg._offers_tbl.rowCount() == 1
        dlg._offers_tbl.selectRow(0)
        dlg._on_toggle_offer_active()
        assert db.list_decant_offers()[1].active is False
        dlg._offers_tbl.selectRow(0)
        dlg._on_toggle_offer_active()
        assert db.list_decant_offers()[1].active is True
        dlg._offers_search.clear()

        # Dodaj rezerwację 20 ml z Alpha -> zostaje 10 ml dost.
        res = db.add_decant_reservation(int(o1.id), "Kuba", 20.0, glass_cost_pln=3.5)
        assert res.id is not None
        dlg._refresh()

        # Edycja tej samej rezerwacji na 25 ml (mieści się w 30 ml po wyłączeniu samej siebie!) + zmiana oferty na Beta
        dlg._res_tbl.selectRow(0)
        dlg._on_edit_reservation()
        dlg._res_offer_combo.setCurrentIndex(dlg._res_offer_combo.findData(int(o2.id)))
        dlg._res_vol_spin.setValue(25.0)
        dlg._on_save_reservation()
        updated = db.list_decant_reservations()[0]
        assert updated.offer_id == int(o2.id)
        assert updated.total_pln == pytest.approx(25.0 * 8.0 + 3.5)

        # Wysyłka -> odpis ml z Beta i wpis [rez#rid] w Księdze
        dlg._res_tbl.selectRow(0)
        dlg._on_mark_shipped()
        assert p2.remaining_pct == 50
        assert len(db.find_transactions_by_note_token(f"[rez#{res.id}]", tx_type="sell")) == 1

        # Wyjście ze statusu shipped przez _set_res_status("cancelled") przywraca ml i kasuje wyłącznie [rez#rid]!
        dlg._res_tbl.selectRow(0)
        dlg._set_res_status("cancelled", confirm=False)
        assert p2.remaining_pct == 100
        assert db.list_decant_reservations()[0].status == "cancelled"
        assert db.find_transactions_by_note_token(f"[rez#{res.id}]", tx_type="sell") == []
        remaining_txs = db.list_transactions(tx_type="sell")
        assert [t.id for t in remaining_txs] == [manual_sell.id]

        # Ponowna wysyłka + próba overbooku przy edycji
        dlg._res_tbl.selectRow(0)
        dlg._set_res_status("reserved")
        dlg._res_tbl.selectRow(0)
        dlg._on_edit_reservation()
        dlg._res_vol_spin.setValue(45.0)  # > 30 ml dost.
        with patch("src.ui.decant_studio_dialog.show_plain_message", return_value=QMessageBox.StandardButton.No) as warn_mock:
            dlg._on_save_reservation()
            assert warn_mock.called
        assert db.list_decant_reservations()[0].volume_ml == pytest.approx(25.0)
    finally:
        dlg.close()
        db.close()


def test_qol15_5_wear_log_bulk_delete_undo_ranges_and_quick_dialog() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="Żółć Cedrowa", brand="Maison", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Róża Ambrowa", brand="Atelier", list_type="owned"))
    assert p1.id is not None and p2.id is not None
    now = datetime.now(tz=UTC).astimezone().replace(tzinfo=None)
    n1 = db.add_perfume_note(int(p1.id), "Świeży poranek", entry_type="start", created_at=(now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S"))
    n2 = db.add_perfume_note(int(p2.id), "Test wieczorny", entry_type="projection", created_at=(now - timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%S"))
    assert n1.id is not None and n2.id is not None
    db.record_wear_weather(int(n1.id), 14.5, humidity_pct=65.0, condition="chmury", location_name="Kraków")

    tab = WearLogTab(lambda: db.list_perfumes("owned"), db.list_all_perfume_notes)
    tab.set_database(db)
    try:
        tab.refresh()
        # Zakres domyślny 30 dni -> tylko n1
        assert tab.table.rowCount() == 1
        # 90 dni -> oba wpisy
        tab._range_combo.setCurrentIndex(tab._range_combo.findData(90))
        assert tab.table.rowCount() == 2
        # Zakres własny (tylko ostatnie 3 dni) -> tylko n1
        tab._range_combo.setCurrentIndex(tab._range_combo.findData("custom"))
        assert tab._date_from_edit.isHidden() is False
        tab._date_from_edit.setDate(QDate.currentDate().addDays(-3))
        tab._date_to_edit.setDate(QDate.currentDate())
        assert tab.table.rowCount() == 1

        # Wyszukiwanie bez diakrytyków i z wykluczeniem -roza
        tab._range_combo.setCurrentIndex(tab._range_combo.findData(0))
        tab._search_edit.setText("zolc -roza")
        tab.apply_filters()
        assert tab.table.rowCount() == 1
        tab._search_edit.clear()
        tab.apply_filters()
        assert tab.table.rowCount() == 2

        # Zbiorcze usunięcie obu wpisów + cofnięcie z pogodą
        sm = tab.table.selectionModel()
        assert sm is not None
        sm.select(tab.table.model().index(0, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        sm.select(tab.table.model().index(1, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        tab._delete_selected_entry(confirm=False)
        assert len(db.list_all_perfume_notes()) == 0
        assert tab._btn_undo_del.isHidden() is False

        tab._undo_last_delete()
        restored = db.list_all_perfume_notes()
        assert len(restored) == 2
        wmap = db.get_wear_weather_map()
        assert len(wmap) == 1
        assert next(iter(wmap.values())).location_name == "Kraków"

        # _QuickWearLogDialog: faza, wyszukiwanie bez diakrytyków i przycisk ostatnio noszonego
        qdlg = _QuickWearLogDialog([p1, p2], last_worn_perfume_id=int(p1.id))
        try:
            qdlg._search.setText("roza")
            assert qdlg._list.count() == 1
            qdlg._select_last_worn()
            assert qdlg._list.currentItem().data(256).id == int(p1.id)  # Qt.UserRole == 256
            qdlg._type_combo.setCurrentIndex(qdlg._type_combo.findData("projection"))
            qdlg._on_accept()
            assert qdlg.selected_entry_type == "projection"
        finally:
            qdlg.close()
    finally:
        tab.close()
        db.close()


def test_qol15_6_deals_center_search_numeric_sort_bulk_and_last_triggered() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p99 = db.add_perfume(
        Perfume(
            name="Żar Tanio",
            list_type="wishlist",
            metrics=PerformanceMetrics(perfumehub_price_per_100ml=99.0, perfumehub_best_per_100ml=99.0),
        )
    )
    p120 = db.add_perfume(
        Perfume(
            name="Droższy Zapach",
            list_type="wishlist",
            metrics=PerformanceMetrics(perfumehub_price_per_100ml=120.0, perfumehub_best_per_100ml=120.0),
        )
    )
    p_no_alert = db.add_perfume(Perfume(name="Bez Alertu", list_type="wishlist"))
    assert p99.id is not None and p120.id is not None and p_no_alert.id is not None
    db.upsert_price_alert(int(p99.id), target_per_100ml=100.0, min_drop_pct=5.0)
    db.upsert_price_alert(int(p120.id), target_per_100ml=150.0, min_drop_pct=5.0)
    db.mark_price_alert_triggered(int(p99.id), "2026-01-01T10:00:00+00:00")

    sent_ids: list[set[int]] = []
    dlg = DealsCenterDialog(db, [p99, p120, p_no_alert], on_send_to_cart=sent_ids.append)
    try:
        # Etykiety polskie + filtrowanie combo bez diakrytyków
        assert "Lista Życzeń" in dlg._perf_combo.itemText(0)
        dlg._perf_search.setText("zar")
        assert dlg._perf_combo.count() == 1 and dlg._perf_combo.itemData(0) == int(p99.id)
        dlg._perf_search.clear()

        # Sortowanie numeryczne po PH zł/100ml (99 przed 120, a nie alfabetycznie "120" przed "99")
        dlg._table.sortItems(1, dlg._table.horizontalHeader().sortIndicatorOrder().AscendingOrder)
        assert dlg._table.item(0, 1).text() == "99 zł"
        assert dlg._table.item(1, 1).text() == "120 zł"

        # Przekazanie wszystkich widocznych okazji do Koszyka (brak zaznaczenia)
        dlg._table.clearSelection()
        dlg._table.setCurrentCell(-1, -1)
        dlg._on_send_to_cart_clicked()
        assert sent_ids and sent_ids[0] == {int(p99.id), int(p120.id)}

        # Samo otwarcie dialogu nie modyfikuje last_triggered_at (dopiero jawne mark_triggered=True)
        a99 = next(a for a in db.list_price_alerts(enabled_only=False) if a.perfume_id == int(p99.id))
        assert a99.last_triggered_at == "2026-01-01T10:00:00+00:00"
        dlg._refresh(mark_triggered=True)
        a99_trig = next(a for a in db.list_price_alerts(enabled_only=False) if a.perfume_id == int(p99.id))
        assert a99_trig.last_triggered_at != "2026-01-01T10:00:00+00:00"
        prev_hit = a99_trig.last_triggered_at
        dlg._refresh(mark_triggered=False)
        a99_after = next(a for a in db.list_price_alerts(enabled_only=False) if a.perfume_id == int(p99.id))
        assert a99_after.last_triggered_at == prev_hit

        # Masowe dodanie alertu dla reszty Listy Życzeń (tylko p_no_alert)
        dlg._drop_spin.setValue(15.0)
        dlg._on_bulk_add_wishlist_alerts(confirm=False)
        alerts_after = {a.perfume_id: a for a in db.list_price_alerts(enabled_only=False)}
        assert int(p_no_alert.id) in alerts_after
        assert alerts_after[int(p_no_alert.id)].min_drop_pct == pytest.approx(15.0)
        assert alerts_after[int(p99.id)].min_drop_pct == pytest.approx(5.0)

        # Zbiorcze wyłączenie zaznaczonych alertów
        sm = dlg._alerts_table.selectionModel()
        assert sm is not None
        sm.select(dlg._alerts_table.model().index(0, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        sm.select(dlg._alerts_table.model().index(1, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        dlg._on_toggle_alert_enabled()
        disabled_cnt = sum(1 for a in db.list_price_alerts(enabled_only=False) if not a.enabled)
        assert disabled_cnt == 2
    finally:
        dlg.close()
        db.close()


def test_qol15_7_collection_and_wishlist_saved_views_sort_key_and_tier() -> None:
    _app()
    owned = [
        Perfume(id=1, name="Cheap Decant", list_type="owned", item_kind="Odlewka", tier="S", price="50 zł", volume="10 ml"),
        Perfume(id=2, name="Pricey Decant", list_type="owned", item_kind="Odlewka", tier="A", price="150 zł", volume="10 ml"),
    ]
    ctab = CollectionTab()
    try:
        ctab.load_collection(owned, haystack_cache={})
        saved_emits: list[list[dict[str, str]]] = []
        ctab.smartViewsChanged.connect(saved_emits.append)

        # Zapis widoku z sort_key (bezpośrednio i z wsteczną kompatybilnością dla widoku bez sort_key)
        ctab.apply_quick_filter(status="samples_decants", sort_key="price_100_asc")
        with patch.object(QInputDialog, "getText", return_value=("Tanie odlewki", True)):
            ctab._on_save_current_view()
        assert saved_emits and saved_emits[-1][0]["sort_key"] == "price_100_asc"

        # Potwierdzenie nadpisania duplikatu nazwy — gdy użytkownik wybierze No, widok się nie zmienia
        ctab.apply_quick_filter(tier="S")
        with (
            patch.object(QInputDialog, "getText", return_value=("Tanie odlewki", True)),
            patch("src.ui.widgets.show_plain_message", return_value=QMessageBox.StandardButton.No),
        ):
            ctab._on_save_current_view()
        assert ctab._saved_views[0]["status"] == "samples_decants"

        # Zastosowanie zapisanego widoku przywraca sort_key i podświetla chip
        ctab.clear_all_filters()
        ctab._apply_preset_dict(ctab._saved_views[0])
        assert ctab._view_sort_key == "price_100_asc"
        assert ctab._is_preset_active(ctab._saved_views[0]) is True

        # Zmiana nazwy widoku
        with patch.object(QInputDialog, "getText", return_value=("Okazje odlewkowe", True)):
            ctab._rename_saved_view(0)
        assert ctab._saved_views[0]["name"] == "Okazje odlewkowe"
    finally:
        ctab.close()

    # Lista Życzeń: filtr Tier + Smart Chips + zapisywanie presetów
    wl_items = [
        Perfume(id=10, name="Wish S", list_type="wishlist", tier="S", metrics=PerformanceMetrics(perfumehub_price_per_100ml=300.0)),
        Perfume(id=11, name="Wish B", list_type="wishlist", tier="B", item_kind="Odlewka"),
    ]
    wtab = WishlistAndDedupeTab(lambda: owned, lambda: wl_items)
    try:
        wtab.load_wishlist(wl_items)
        wl_emits: list[list[dict[str, str]]] = []
        wtab.smartViewsChanged.connect(wl_emits.append)

        wtab._wl_tier_filter.setCurrentIndex(wtab._wl_tier_filter.findData("S"))
        assert wtab.wishlist_list.count() == 1
        assert wtab.wishlist_list.current_perfume() is not None
        assert wtab.wishlist_list.current_perfume().id == 10

        with patch.object(QInputDialog, "getText", return_value=("Priorytet S", True)):
            wtab._on_save_wl_view()
        assert wl_emits and wl_emits[-1][0]["tier"] == "S"
        wtab.clear_wishlist_filters()
        assert wtab.wishlist_list.count() == 2
        wtab._apply_wl_preset_dict(wtab._wl_saved_views[0])
        assert wtab.wishlist_list.count() == 1
    finally:
        wtab.close()
