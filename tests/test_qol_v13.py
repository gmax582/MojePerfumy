"""Testy weryfikacyjne ulepszeń Quality of Life i poprawek UX — Runda 13 (qol_plan_v13.md)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook
from PySide6.QtWidgets import QApplication

from src.batch_tracker import _months_between
from src.capsule_planner import format_capsule_checklist, generate_capsule_plan
from src.database import PerfumeDatabase
from src.db_layering_mixin import LayeringRecipe, LayeringRecipeItem
from src.db_transactions_mixin import LedgerTransaction
from src.decant_studio import compute_offer_availability, render_decant_pricelist_card
from src.layering_recommender import recommend_layering_partners
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNoteEntry, PerfumeNotes
from src.profile_compare import compare_profiles, format_gift_wishlist_text
from src.tabular_importer import build_perfumes_from_rows, guess_column_mapping, load_tabular_file
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.capsule_planner_dialog import CapsulePlannerDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.layering_lab_dialog import LayeringLabDialog
from src.ui.profile_compare_dialog import ProfileCompareDialog
from src.ui.tabular_import_dialog import TabularImportDialog
from src.ui.year_review_dialog import YearReviewDialog
from src.year_review import build_year_review, render_year_review_card


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_qol13_1_profile_compare_status_filter_shared_notes_and_gifts() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p_me = db.get_active_profile()
    p_other = db.create_profile("Ola")
    assert p_me.id is not None and p_other.id is not None

    my_p = db.add_perfume(
        Perfume(name="My Iris", brand="Prada", list_type="owned", notes=PerfumeNotes(middle=["iris", "cedar"])),
        profile_id=p_me.id,
    )
    other_own = db.add_perfume(
        Perfume(name="Her Iris", brand="Dior", list_type="owned", notes=PerfumeNotes(middle=["iris", "vanilla"])),
        profile_id=p_other.id,
    )
    db.add_perfume(
        Perfume(name="Wish Scent", list_type="wishlist", price="399 zł", user_rating=9.0),
        profile_id=p_other.id,
    )

    rep = compare_profiles(
        p_me,
        [my_p],
        [],
        p_other,
        [other_own],
        db.list_perfumes("wishlist", profile_id=p_other.id),
    )
    assert rep.taste_overlap_basis == "notes"
    assert rep.shared_notes
    gift_txt = format_gift_wishlist_text("Ola", rep.other_wishlist_gifts)
    assert "399 zł" in gift_txt and "9.0/10" in gift_txt

    dlg = ProfileCompareDialog(
        db,
        p_me,
        [p_other],
        on_add_to_wishlist=lambda _p: False,
    )
    try:
        # Filtr po ukrytej nucie 'vanilla' w recommendations_table
        dlg._apply_table_filter("vanilla")
        assert not dlg.recommendations_table.isRowHidden(0)
        dlg._apply_table_filter("nieistniejace_xyz")
        assert not dlg._recs_empty_lbl.isHidden()
        dlg._apply_table_filter("")

        # Gdy callback zwróci False (duplikat), NIE wolno pokazać „✓ Dodano”
        holder = dlg.recommendations_table.cellWidget(0, 4)
        btn = holder.layout().itemAt(0).widget()
        dlg._on_add_to_wishlist(other_own, btn)
        assert "Dodano" not in dlg._status_lbl.text()
        assert "już na Twojej Liście Życzeń" in dlg._status_lbl.text()
    finally:
        dlg.close()
        db.close()


def test_qol13_2_tabular_importer_sheets_pipe_dedupe_and_shop(tmp_path: Path) -> None:
    _app()
    # Header 'Metadata' NIE może mapować się jako purchase_date
    guessed = guess_column_mapping(["Nazwa", "Metadata", "Pozostało %"])
    assert 1 not in guessed
    assert guessed[0] == "name" and guessed[2] == "remaining_pct"

    csv_path = tmp_path / "pipe.csv"
    csv_path.write_text("Nazwa|Marka|Pozostało %\nAlpha|House|85.5%\nAlpha|House|90%\n", encoding="utf-8")
    data = load_tabular_file(csv_path)
    assert len(data.rows) == 2
    parsed = build_perfumes_from_rows(data.rows, guessed | {1: "brand"}, list_type="owned")
    assert parsed[0][0].remaining_pct == 86

    # Wielozakładkowy plik .xlsx
    xlsx_path = tmp_path / "multi.xlsx"
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "Glowna"
    ws1.append(["Nazwa", "Cena"])
    ws1.append(["One", "100 zł"])
    ws2 = wb.create_sheet("Druga")
    ws2.append(["Nazwa", "Cena"])
    ws2.append(["Two", "200 zł"])
    wb.save(xlsx_path)
    s2 = load_tabular_file(xlsx_path, sheet_name="Druga")
    assert s2.sheet_names == ["Glowna", "Druga"]
    assert s2.rows == [["Two", "200 zł"]]

    db = PerfumeDatabase(":memory:")
    dlg = TabularImportDialog(db)
    try:
        dlg.load_file(str(csv_path))
        # Duplikaty wewnątrz pliku z trybem 'skip' muszą dodać tylko 1 rekord
        dlg._on_import()
        assert len(db.list_perfumes("owned")) == 1
        assert dlg.imported_count == 1
    finally:
        dlg.close()

    # Niezmapowana 'name' nie zamyka okna i daje komunikat
    dlg2 = TabularImportDialog(db)
    try:
        dlg2.load_file(str(csv_path))
        dlg2._combos[0].setCurrentIndex(0)  # pomiń Nazwę
        dlg2._on_import()
        assert dlg2.imported_count == 0
        assert "wymagane" in dlg2._status_lbl.text()
    finally:
        dlg2.close()
        db.close()


def test_qol13_3_year_review_status_filter_all_time_and_card() -> None:
    _app()
    p = Perfume(id=1, name="Very Long Designer Perfume Name For Clipping Check EDP", created_at="2025-05-01", accords=[Accord("drzewny", 90)])
    notes = [
        PerfumeNoteEntry(id=1, perfume_id=1, entry_type="start", content="a", created_at="2025-05-02T09:00:00"),
        PerfumeNoteEntry(id=2, perfume_id=1, entry_type="start", content="b", created_at="2026-01-10T09:00:00"),
    ]
    txs = [
        LedgerTransaction(tx_type="buy", status="completed", amount_pln=300.0, tx_date="2026-01-05"),
        LedgerTransaction(tx_type="buy", status="ordered", amount_pln=900.0, tx_date="2026-01-06"),
        LedgerTransaction(tx_type="sell", status="completed", amount_pln=100.0, tx_date="2026-02-01"),
    ]
    rep_2026 = build_year_review([p], notes, [], txs, year=2026)
    assert rep_2026.spent_pln == pytest.approx(300.0)
    assert rep_2026.recovered_pln == pytest.approx(100.0)

    rep_all = build_year_review([p], notes, [], txs, year=2026, all_time=True)
    assert rep_all.total_wears == 2
    assert rep_all.period_label == "Cały czas"

    img = render_year_review_card(rep_all)
    assert img.width() == 720 and img.height() == 520

    jumped: list[int] = []
    dlg = YearReviewDialog([p], notes, [], txs, on_jump_perfume=jumped.append)
    try:
        dlg._q_combo.setCurrentIndex(1)  # Cały czas
        assert not dlg._year_spin.isEnabled()
        dlg._on_jump_top()
        assert jumped == [1]
    finally:
        dlg.close()


def test_qol13_4_decant_studio_edit_active_ledger_and_pricelist() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Decant Flakon", list_type="owned", volume="100 ml", remaining_pct=100))
    assert p.id is not None

    dlg = DecantStudioDialog(db, [p])
    try:
        dlg._ppm_spin.setValue(5.0)
        dlg._keep_spin.setValue(0.0)
        dlg._chk_active.setChecked(True)
        dlg._offer_note_edit.setText("z pudełkiem")
        dlg._on_upsert_offer()
        off = db.list_decant_offers()[0]
        assert off.id is not None and off.note == "z pudełkiem"

        # Wyrenderowany cennik nie może zawierać oferty z 0 ml dostępnego
        av_empty = compute_offer_availability(off, Perfume(id=p.id, name="Empty", volume="10 ml", remaining_pct=0), [])
        card = render_decant_pricelist_card([av_empty])
        assert card.width() == 840

        dlg._buyer_edit.setText("Marek")
        dlg._res_vol_spin.setValue(10.0)
        dlg._on_save_reservation()
        res = db.list_decant_reservations()[0]
        assert res.id is not None

        # Edycja rezerwacji bez tworzenia duplikatu
        dlg._res_tbl.selectRow(0)
        dlg._on_edit_reservation()
        dlg._res_note_edit.setText("paczkomat WAW01")
        dlg._on_save_reservation()
        all_res = db.list_decant_reservations()
        assert len(all_res) == 1 and all_res[0].note == "paczkomat WAW01"

        # Wysyłka księguje 'sell' w Księdze Transakcji i cofa odpis po kliknięciu 'Cofnij wysyłkę'
        dlg._res_tbl.selectRow(0)
        dlg._on_mark_shipped()
        assert p.remaining_pct == 90
        txs = db.list_transactions(tx_type="sell")
        assert len(txs) == 1 and txs[0].amount_pln == pytest.approx(res.total_pln)
        dlg._res_tbl.selectRow(0)
        dlg._on_revert_shipped(confirm=False)
        assert p.remaining_pct == 100
        assert db.list_decant_reservations()[0].status == "paid"
    finally:
        dlg.close()
        db.close()


def test_qol13_5_capsule_planner_travel_threshold_and_update() -> None:
    _app()
    small = Perfume(id=1, name="Tiny Sample", volume="1.5 ml", item_kind="Próbka", remaining_pct=100)
    big = Perfume(id=2, name="Trip Decant", volume="20 ml", item_kind="Odlewka", remaining_pct=100)
    picks = generate_capsule_plan([small, big], kind="travel", count=2, days=30, max_total_ml=50.0)
    assert [pk.perfume.id for pk in picks] == [2]  # 1.5 ml < 15 ml wymagane na 30 dni
    assert "(1 zapach):" in format_capsule_checklist("Wyjazd", picks)

    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="Tray A", list_type="owned", volume="50 ml"))
    p2 = db.add_perfume(Perfume(name="Tray B", list_type="owned", volume="50 ml"))
    assert p1.id is not None and p2.id is not None
    dlg = CapsulePlannerDialog(db, [p1, p2])
    try:
        dlg._kind_combo.setCurrentIndex(1)  # travel
        dlg._days_spin.setValue(7)
        dlg._name_edit.setText("Urlop")
        dlg._save_capsule()
        assert len(db.list_capsules()) == 1
        # Aktualizacja wczytanej kapsuły nie tworzy duplikatu
        dlg._list.setCurrentRow(0)
        dlg._on_remove_selected_pick()
        dlg._update_loaded_capsule()
        caps = db.list_capsules()
        assert len(caps) == 1 and len(caps[0].items) == 1
    finally:
        dlg.close()
        db.close()


def test_qol13_6_batch_tracker_edit_dates_and_log_history() -> None:
    _app()
    # 2026-01-31 -> 2026-02-01 to 0 pełnych miesięcy, nie 1
    assert _months_between("2026-01-31", date(2026, 2, 1)) == 0
    assert _months_between("2026-01-15", date(2026, 2, 15)) == 1

    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Macerated Oud", list_type="owned"))
    assert p.id is not None
    dlg = BatchTrackerDialog(db, [p])
    try:
        dlg._code_edit.setText("3A01")
        dlg._notes_edit.setText("Pierwszy batch")
        dlg._on_submit_batch()
        b = db.list_batch_records()[0]
        assert b.id is not None

        dlg._table.selectRow(0)
        dlg._on_edit_selected_batch()
        dlg._code_edit.setText("3A02")
        dlg._on_submit_batch()
        assert len(db.list_batch_records()) == 1
        assert db.list_batch_records()[0].batch_code == "3A02"

        dlg._table.selectRow(0)
        dlg._log_lon_spin.setValue(8.5)
        dlg._log_note_edit.setText("Mocniejsza baza")
        dlg._on_add_log()
        assert dlg._logs_tbl.rowCount() == 1
        assert dlg._log_lon_spin.value() == 0.0
        dlg._logs_tbl.selectRow(0)
        dlg._on_delete_log(confirm=False)
        assert dlg._logs_tbl.rowCount() == 0
        dlg._on_delete(confirm=False)
        assert len(db.list_batch_records()) == 0
    finally:
        dlg.close()
        db.close()


def test_qol13_7_layering_units_tier_penalty_and_lab_update() -> None:
    _app()
    base = Perfume(
        id=1,
        name="Fresh Citrus",
        accords=[Accord("citrus", 90)],
        metrics=PerformanceMetrics(),  # brak danych trwałości
    )
    unknown = Perfume(
        id=2,
        name="Unknown Lon",
        accords=[Accord("citrus", 80), Accord("woody", 40)],
        metrics=PerformanceMetrics(),
    )
    bad_tier = Perfume(
        id=3,
        name="Disliked Scent",
        tier="D",
        accords=[Accord("citrus", 85), Accord("woody", 30)],
        metrics=PerformanceMetrics(parfumo_longevity=9.0),
    )
    sugs = recommend_layering_partners(base, [unknown, bad_tier], mode="longevity")
    u_sug = next(s for s in sugs if s.partner.id == 2)
    b_sug = next(s for s in sugs if s.partner.id == 3)
    assert not any("wzmocnienia bazy" in r for r in u_sug.reasons)
    assert any("Tier D" in r for r in b_sug.reasons)

    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="Base A", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Top B", list_type="owned"))
    assert p1.id is not None and p2.id is not None
    rec = db.create_layering_recipe(
        LayeringRecipe(
            name="Test Combo",
            items=[LayeringRecipeItem(p1.id, 0, 2, "baza"), LayeringRecipeItem(p2.id, 1, 3, "wierzch")],
        )
    )
    assert rec.id is not None
    dlg = LayeringLabDialog(db, [p1, p2])
    try:
        dlg._table.selectRow(0)
        dlg._on_edit_selected()
        dlg._occasion_edit.setText("Biuro")
        dlg._notes_edit.setText("Lekko na szyję")
        dlg._on_save()
        recs = db.list_layering_recipes()
        assert len(recs) == 1 and recs[0].occasion_tag == "Biuro" and recs[0].notes == "Lekko na szyję"
        dlg._table.selectRow(0)
        dlg._on_delete(confirm=False)
        assert len(db.list_layering_recipes()) == 0
    finally:
        dlg.close()
        db.close()
