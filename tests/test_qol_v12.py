"""Testy weryfikacyjne ulepszeń Quality of Life i poprawek UX — Runda 12 (qol_plan_v12.md)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication

from src.database import PerfumeDatabase
from src.db_alerts_mixin import PriceAlertRule
from src.db_batches_mixin import BatchRecord
from src.db_transactions_mixin import LedgerTransaction
from src.gift_concierge import recommend_gifts
from src.label_sheet_renderer import (
    LabelItem,
    compute_labels_per_page,
    export_labels_pages_png,
    export_labels_pdf,
    paginate_label_items,
)
from src.ledger_analytics import compute_ledger_summary
from src.models import PerformanceMetrics, Perfume, PerfumeNotes
from src.order_optimizer import optimize_split_order
from src.price_watchlist import evaluate_watchlist_deals
from src.tournament_engine import build_bracket_matches, reset_bracket_matches, seed_participants
from src.ui.batch_action_bar import BatchActionBar
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.decant_labels_dialog import DecantLabelsDialog
from src.ui.gift_concierge_dialog import GiftConciergeDialog
from src.ui.ledger_dialog import LedgerDialog
from src.ui.order_optimizer_dialog import OrderOptimizerDialog
from src.ui.sotd_dialog import SotdDialog
from src.ui.tournament_dialog import TournamentDialog
from src.ui.wear_log_tab import WearLogTab
from src.ui.widgets.notes_timeline import PerfumeNotesTimelineWidget
from src.weather_service import CurrentWeather


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_qol12_1_batch_action_bar_parity_and_guards() -> None:
    _app()
    bar_wl = BatchActionBar(list_type="wishlist")
    bar_owned = BatchActionBar(list_type="owned")
    try:
        wl_actions = [a.text() for a in bar_wl._btn_form.menu().actions()]
        owned_actions = [a.text() for a in bar_owned._btn_form.menu().actions()]
        assert all("Poziom flakonu" not in txt for txt in wl_actions)
        assert any("Poziom flakonu" in txt for txt in owned_actions)

        bar_owned.set_selection_count(5)
        assert bar_owned._btn_compare.isVisible() or not bar_owned._btn_compare.isHidden()
        assert not bar_owned._btn_compare.isEnabled()
        assert "2 do 4" in bar_owned._btn_compare.toolTip()
        assert bar_owned._btn_arena is not None and not bar_owned._btn_arena.isEnabled()
    finally:
        bar_wl.close()
        bar_owned.close()


def test_qol12_1_bulk_copy_undo_in_main_window(tmp_path: Path) -> None:
    _app()
    from src.ui.main_window import MainWindow  # noqa: PLC0415

    db = PerfumeDatabase(tmp_path / "batch_undo.db")
    p1 = db.add_perfume(Perfume(name="Batch Copy A", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Batch Copy B", list_type="owned"))
    win = MainWindow(db)
    try:
        win._reload_all()
        assert p1.id is not None and p2.id is not None
        win._collection_list.clearSelection()
        for i in range(win._collection_list.count()):
            win._collection_list.item(i).setSelected(True)
        copied = win._on_batch_copy_to_target("owned", "wishlist", check_duplicates=False)
        assert len(copied) == 2
        assert len(db.list_perfumes("wishlist")) == 2
        assert win._undo_stack and win._undo_stack[-1]["kind"] == "bulk_copy"
        win._undo_last_action()
        assert len(db.list_perfumes("wishlist")) == 0
    finally:
        win.close()
        db.close()


def test_qol12_2_ledger_edit_filters_net_cpw_and_undo_delete() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Net Test", list_type="owned", volume="100 ml"))
    wl = db.add_perfume(Perfume(name="In Transit Scent", list_type="wishlist"))
    assert p.id is not None and wl.id is not None

    tx_buy = db.add_transaction(
        LedgerTransaction(
            perfume_id=p.id,
            perfume_name_snapshot=p.display_title,
            tx_type="buy",
            status="completed",
            amount_pln=500.0,
            volume_ml=100.0,
            tx_date="2026-01-05",
            batch_code="B100",
        )
    )
    db.add_transaction(
        LedgerTransaction(
            perfume_id=p.id,
            perfume_name_snapshot=p.display_title,
            tx_type="sell",
            status="completed",
            amount_pln=200.0,
            volume_ml=40.0,
            tx_date="2026-02-01",
        )
    )
    db.add_transaction(
        LedgerTransaction(
            perfume_id=wl.id,
            perfume_name_snapshot=wl.display_title,
            tx_type="buy",
            status="ordered",
            amount_pln=300.0,
            tx_date="2026-03-01",
        )
    )
    assert tx_buy.id is not None
    updated = db.update_transaction(
        tx_buy.id,
        LedgerTransaction(
            perfume_id=p.id,
            perfume_name_snapshot=p.display_title,
            tx_type="buy",
            status="completed",
            amount_pln=450.0,
            volume_ml=100.0,
            tx_date="2026-01-06",
            batch_code="B101",
            tracking_note="Poprawione",
        ),
    )
    assert updated is not None and updated.amount_pln == pytest.approx(450.0) and updated.batch_code == "B101"

    summary = compute_ledger_summary(db.list_transactions(), [p], {int(p.id): 10}, year=2026)
    assert summary.total_spent_pln == pytest.approx(450.0)
    assert summary.ordered_in_transit_pln == pytest.approx(300.0)
    assert summary.cpw_rows[0].basis_price_pln == pytest.approx(250.0)  # 450 - 200 sprzedaż
    assert summary.cpw_rows[0].cost_per_wear_pln == pytest.approx(25.0)
    assert summary.cpw_rows[0].batch_code == "B101"

    jumped: list[int] = []
    dlg = LedgerDialog(db, [p], wishlist_perfumes=[wl], on_jump_perfume=jumped.append)
    try:
        assert any("[Życzenia]" in dlg._perf_combo.itemText(i) for i in range(dlg._perf_combo.count()))
        dlg._flt_status.setCurrentIndex(dlg._flt_status.findData("ordered"))
        assert dlg._tx_table.rowCount() == 1
        dlg._tx_table.selectRow(0)
        dlg._on_delete_tx(confirm=False)
        assert dlg._tx_table.rowCount() == 0
        assert dlg._btn_undo_del.isEnabled()
        dlg._on_undo_delete()
        assert dlg._tx_table.rowCount() == 1
        dlg._flt_status.setCurrentIndex(0)
        dlg._cpw_table.selectRow(0)
        dlg._on_jump_from_cpw()
        assert jumped == [p.id]
    finally:
        dlg.close()
        db.close()


def test_qol12_3_deals_center_and_multishop_order_optimizer() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(
        Perfume(
            name="Cedrat Boise",
            brand="Mancera",
            list_type="wishlist",
            item_kind="Flakon",
            metrics=PerformanceMetrics(perfumehub_best_per_100ml=400.0),
        )
    )
    s1 = db.create_shop("Drogi Sklep", shipping_cost_pln=20.0)
    s2 = db.create_shop("Tani Sklep", shipping_cost_pln=10.0)
    assert p.id is not None and s1.id is not None and s2.id is not None
    # Sklep 1 ma dokładny tytuł, sklep 2 używa official_name + brand — oba muszą zostać znalezione
    sp1 = db.add_perfume(Perfume(name="Cedrat Boise", brand="Mancera", list_type="shop", shop_id=s1.id, item_kind="Flakon", volume="100 ml", price="450 zł"))
    sp2 = db.add_perfume(Perfume(name="Mancera Cedrat Boise EDP", brand="Mancera", official_name="Cedrat Boise", list_type="shop", shop_id=s2.id, item_kind="Flakon", volume="100 ml", price="300 zł"))
    assert sp1.id is not None and sp2.id is not None

    # Alert 2% (wcześniej gubiony przez sztywne min_drop_pct=5.0) oraz reguła niespełniona widoczna w zakładce 2
    db.upsert_price_alert(p.id, target_per_100ml=200.0, min_drop_pct=2.0, enabled=True)
    hits = evaluate_watchlist_deals(
        [p],
        alerts=[PriceAlertRule(perfume_id=p.id, target_per_100ml=200.0, min_drop_pct=2.0, enabled=True)],
        drops_vs_avg={int(p.id): -3.0},
        shop_perfumes=[sp1, sp2],
    )
    assert len(hits) == 1
    assert "Tani Sklep" in hits[0].cheaper_shop_hint
    assert hits[0].cheaper_shop_perfume_id == sp2.id

    plans = optimize_split_order([p], [s1, s2], [sp1, sp2])
    assert plans
    assert plans[0].groups[0].shop.id == s2.id
    assert plans[0].grand_total_pln == pytest.approx(310.0)

    # Plan "Najmniej paczek" gdy 2 pozycje rozdzielone vs wspólne
    p2 = db.add_perfume(Perfume(name="Aventus", brand="Creed", list_type="wishlist", item_kind="Flakon"))
    sp3 = db.add_perfume(Perfume(name="Aventus", brand="Creed", list_type="shop", shop_id=s1.id, item_kind="Flakon", volume="100 ml", price="900 zł"))
    assert p2.id is not None and sp3.id is not None
    plans_multi = optimize_split_order([p, p2], [s1, s2], [sp1, sp2, sp3])
    assert any("Najmniej paczek" in pl.label or "Jedna paczka" in pl.label for pl in plans_multi)

    dlg = DealsCenterDialog(db, [p], shop_perfumes=[sp1, sp2])
    try:
        assert dlg._alerts_table.rowCount() == 1
        dlg._alerts_table.selectRow(0)
        dlg._on_toggle_alert_enabled()
        assert not db.list_price_alerts(enabled_only=False)[0].enabled
    finally:
        dlg.close()

    odlg = OrderOptimizerDialog([p], [s1, s2], [sp1, sp2])
    try:
        assert "Tani Sklep" in odlg._plan_text.toPlainText()
    finally:
        odlg.close()
        db.close()


def test_qol12_4_sotd_profile_isolation_weather_display_and_dismiss_undo() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="Rain Wood", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Sunny Citrus", list_type="owned"))
    assert p1.id is not None and p2.id is not None
    pid = db.active_profile_id
    w = CurrentWeather(location_name="Warszawa", temp_c=11.0, humidity_pct=82.0, precipitation_mm=2.5, wind_kmh=28.0, condition="deszcz", country_code="PL")
    assert "deszcz" in w.advisory_text()
    assert "silny wiatr" in w.advisory_text()

    dlg = SotdDialog(db, [p1, p2])
    try:
        assert dlg._weather_city_key == f"weather_city_p{pid}"
        dlg._weather_city_edit.setText("Warszawa")
        with patch("src.weather_service.fetch_weather_for_city", return_value=w):
            dlg._on_fetch_weather()
        assert "PL" in dlg._weather_lbl.text()
        assert db.get_setting(f"weather_city_p{pid}") == "Warszawa"
        dlg._wear_note_edit.setText("3 psiknięcia do pracy")
        dlg._on_dismiss(p1.id)
        assert p1.id in dlg._dismissed_ids
        dlg._on_undo_dismiss()
        assert p1.id not in dlg._dismissed_ids
        dlg._on_wear_today(p1.id)
    finally:
        dlg.close()

    notes = db.list_perfume_notes(p1.id)
    assert len(notes) == 1 and notes[0].content == "3 psiknięcia do pracy"
    assert notes[0].id is not None and notes[0].id in db.get_wear_weather_map()

    tl = PerfumeNotesTimelineWidget()
    tl.set_database(db)
    tl.set_context(p1.id)
    labels = [lbl.text() for lbl in tl.findChildren(type(tl._summary_lbl))]
    assert any("11.0°C" in t for t in labels)

    wl_tab = WearLogTab(lambda: [p1, p2], db.list_all_perfume_notes)
    wl_tab.set_database(db)
    wl_tab.refresh()
    wl_tab._type_combo.setCurrentIndex(wl_tab._type_combo.findData("weather"))
    assert wl_tab.table.rowCount() == 1
    assert "11.0°C" in wl_tab.table.item(0, 4).text()
    db.close()


def test_qol12_5_tournament_idempotent_arena_filters_and_reset() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    ps = [
        db.add_perfume(Perfume(name=f"Champ {i}", list_type="owned", tier="S" if i <= 4 else "C", item_kind="Flakon"))
        for i in range(1, 7)
    ]
    filtered = seed_participants(ps, 4, seeding="tier", tier_filter="S")
    assert len(filtered) == 4 and all(p.tier == "S" for p in filtered)

    matches = build_bracket_matches(filtered)
    matches[0].winner_id = matches[0].perfume_a_id
    reset_m = reset_bracket_matches(matches)
    assert all(m.winner_id is None for m in reset_m)

    dlg = TournamentDialog(db, ps)
    try:
        dlg._chk_feed_arena.setChecked(True)
        dlg._size_combo.setCurrentIndex(0)  # 4 zapachy
        dlg._on_create_tournament()
        assert dlg._active is not None and dlg._active.id is not None
        m0 = dlg._active.matches[0]
        assert m0.perfume_a_id is not None and m0.perfume_b_id is not None
        dlg._on_pick_winner(0, 0, m0.perfume_a_id)
        # Ponowne kliknięcie tego samego zwycięzcy nie może duplikować sesji Areny
        dlg._on_pick_winner(0, 0, m0.perfume_a_id)
        assert len(db.list_ranking_sessions()) == 1
        # Zmiana zwycięzcy zastępuje poprzednią sesję zamiast tworzyć duplikat
        dlg._on_pick_winner(0, 0, m0.perfume_b_id)
        assert len(db.list_ranking_sessions()) == 1
        assert db.rename_tournament(int(dlg._active.id), "Nowa nazwa")
        dlg._on_undo_last_match()
        assert len(db.list_ranking_sessions()) == 0
        dlg._on_delete_selected(confirm=False)
        assert len(db.list_tournaments()) == 0
    finally:
        dlg.close()
        db.close()


def test_qol12_6_decant_labels_multipage_offset_and_studio_load(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Label Oud", list_type="owned", volume="100 ml", item_kind="Odlewka", notes=PerfumeNotes(top=["bergamotka"])))
    assert p.id is not None
    db.add_batch_record(BatchRecord(perfume_id=p.id, batch_code="L2026"))
    offer = db.upsert_decant_offer(p.id, price_per_ml=5.0)
    assert offer.id is not None
    db.add_decant_reservation(offer.id, "Kasia", 5.0, glass_cost_pln=3.5, total_pln=28.5)

    _c, _r, per_page = compute_labels_per_page(45.0, 25.0)
    many = [LabelItem(perfume=p, volume_text="5 ml") for _ in range(per_page + 2)]
    pages = paginate_label_items(many, label_w_mm=45.0, label_h_mm=25.0, start_offset=2)
    assert len(pages) == 2 and pages[0][1] == 2 and len(pages[1][0]) == 4
    saved_pngs = export_labels_pages_png(many, tmp_path / "sheet.png", label_w_mm=45.0, label_h_mm=25.0, start_offset=2)
    assert len(saved_pngs) == 2 and all(sp.exists() and sp.stat().st_size > 500 for sp in saved_pngs)
    with pytest.raises(ValueError):
        export_labels_pdf([], tmp_path / "empty.pdf")

    dlg = DecantLabelsDialog([p], db=db)
    try:
        dlg._on_load_decant_reservations()
        items = dlg._selected_items()
        assert len(items) == 1
        assert items[0].volume_text == "5 ml"
        assert items[0].buyer_note == "Kasia"
        assert items[0].batch_code == "L2026"
        dlg._bulk_check(mode="none")
        assert not dlg._btn_pdf.isEnabled()
        assert not dlg._btn_png.isEnabled()
        dlg._bulk_check(mode="decants")
        assert dlg._btn_pdf.isEnabled()
    finally:
        dlg.close()
        db.close()


def test_qol12_7_gift_concierge_gender_budget_word_boundary_and_crud() -> None:
    _app()
    p_cloud = Perfume(id=1, name="Cloud Dream", gender="Dla kobiet", price="220 zł", list_type="shop")
    p_oud = Perfume(id=2, name="Royal Oud", gender="Dla mężczyzn", price="250 zł", list_type="shop", notes=PerfumeNotes(base=["oud"]))
    p_unpriced = Perfume(id=3, name="Mystery Rose", gender="Dla kobiet", list_type="owned", notes=PerfumeNotes(middle=["rose"]))
    p_tuberose = Perfume(id=4, name="Tuberose Milk", gender="Dla kobiet", price="280 zł", list_type="shop", notes=PerfumeNotes(middle=["tuberose"]))

    # "oud" NIE może wykluczyć "Cloud Dream"; "Dla kobiet" daje +15 (nie -20); brak ceny ukryty przy budżecie
    hits = recommend_gifts(
        [p_cloud, p_oud, p_unpriced, p_tuberose],
        avoided_keywords="oud, rose",
        gender_pref="kobiety",
        budget_pln=300.0,
    )
    ids = [h.perfume.id for h in hits]
    assert 1 in ids and 4 in ids
    assert 2 not in ids and 3 not in ids
    cloud_hit = next(h for h in hits if h.perfume.id == 1)
    assert any("Płeć:" in r for r in cloud_hit.reasons)

    # Z include_unpriced=True pozycja bez ceny trafia na koniec listy
    hits_with_unpriced = recommend_gifts(
        [p_cloud, p_unpriced],
        gender_pref="kobiety",
        budget_pln=300.0,
        include_unpriced=True,
    )
    assert hits_with_unpriced[-1].perfume.id == 3

    db = PerfumeDatabase(":memory:")
    dlg = GiftConciergeDialog(db, [p_cloud, p_oud, p_unpriced])
    try:
        dlg._name_edit.setText("Anna")
        dlg._history_edit.setText("Lubi słodkie")
        dlg._on_save_recipient()
        assert len(db.list_gift_recipients()) == 1
        # Ponowny zapis edytowanej osoby NIE tworzy duplikatu
        dlg._history_edit.setText("Lubi też kwiatowe")
        dlg._on_save_recipient()
        recs = db.list_gift_recipients()
        assert len(recs) == 1 and recs[0].history_notes == "Lubi też kwiatowe"
        dlg._on_delete_recipient(confirm=False)
        assert len(db.list_gift_recipients()) == 0
    finally:
        dlg.close()
        db.close()
