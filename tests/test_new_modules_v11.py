"""Testy jednostkowe i integracyjne dla 7 nowych modułów z planu new_features_plan_v11.md."""

from __future__ import annotations

import os
from datetime import date, time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.batch_tracker import evaluate_batch_health
from src.collection_auditor import run_collection_health_audit
from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord
from src.db_layering_mixin import LayeringRecipe, LayeringRecipeItem
from src.gift_concierge import recommend_gifts
from src.ical_exporter import build_rotation_ics, build_wear_history_ics
from src.label_sheet_renderer import LabelItem, export_labels_pdf, render_labels_png
from src.models import Accord, Perfume, PerfumeNotes
from src.tabular_importer import build_perfumes_from_rows, guess_column_mapping, load_tabular_file
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.calendar_export_dialog import CalendarExportDialog
from src.ui.decant_labels_dialog import DecantLabelsDialog
from src.ui.gift_concierge_dialog import GiftConciergeDialog
from src.ui.health_auditor_dialog import HealthAuditorDialog
from src.ui.layering_lab_dialog import LayeringLabDialog
from src.ui.tabular_import_dialog import TabularImportDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_v11_1_ical_rotation_and_history_export() -> None:
    _app()
    p1 = Perfume(id=1, name="Alpha Scent", volume="100 ml", accords=[Accord("cytrusowy", 90)])
    p2 = Perfume(id=2, name="Beta Scent", volume="50 ml", accords=[Accord("ambrowy", 85)])
    ics = build_rotation_ics([p1, p2], start_date=date(2026, 6, 1), days=3, morning_time=time(8, 0), arena_alarms=True)
    assert "BEGIN:VCALENDAR" in ics
    assert "BEGIN:VALARM" in ics
    assert "TRIGGER:PT180M" in ics
    assert "TRIGGER:PT480M" in ics
    assert "Alpha Scent" in ics and "Beta Scent" in ics

    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Gamma", list_type="owned"))
    db.add_perfume_note(int(p.id), "Poranny psik", entry_type="start", created_at="2026-06-01T08:15:00")
    h_ics = build_wear_history_ics(db.list_all_perfume_notes(), {int(p.id): p})
    assert "Gamma" in h_ics

    dlg = CalendarExportDialog([p1, p2])
    try:
        assert "BEGIN:VCALENDAR" in dlg._preview.toPlainText()
    finally:
        dlg.close()


def test_v11_2_batch_tracker_maceration_delta_and_pao() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Lemon Fresh EDT", list_type="owned", accords=[Accord("cytrusowy", 95)]))
    b = db.add_batch_record(BatchRecord(perfume_id=int(p.id), batch_code="2A99", opened_date="2022-01-01", status="ready"))
    db.add_maceration_log(int(b.id), "Ostry start", longevity_hours=4.0, logged_at="2022-01-10")
    db.add_maceration_log(int(b.id), "Po odpoczynku", longevity_hours=6.5, logged_at="2022-03-10")
    fresh = db.get_batch_record(int(b.id))
    assert fresh is not None
    hs = evaluate_batch_health(fresh, p, today=date(2026, 6, 1))
    assert hs.longevity_delta_h == pytest.approx(2.5)
    assert "PAO" in hs.age_warning

    dlg = BatchTrackerDialog(db, [p])
    try:
        assert dlg._table.rowCount() == 1
        assert "+2.5 h" in dlg._table.item(0, 4).text()
    finally:
        dlg.close()


def test_v11_3_layering_lab_save_apply_logs_all_items() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="Molecule 01", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Bergamote 22", list_type="owned"))
    rec = db.create_layering_recipe(
        LayeringRecipe(
            name="Fresh Booster",
            rating=9.1,
            measured_hours=9.0,
            items=[
                LayeringRecipeItem(perfume_id=int(p1.id), layer_order=0, sprays=2, zone_label="baza"),
                LayeringRecipeItem(perfume_id=int(p2.id), layer_order=1, sprays=3, zone_label="wierzch"),
            ],
        )
    )
    assert rec.id is not None
    applied: list[str] = []
    dlg = LayeringLabDialog(db, [p1, p2], on_recipe_applied=applied.append)
    try:
        assert dlg._table.rowCount() == 1
        dlg._table.selectRow(0)
        dlg._on_apply_today()
        assert applied == ["Fresh Booster"]
        assert len(db.list_all_perfume_notes()) == 2
    finally:
        dlg.close()


def test_v11_4_gift_concierge_exclusions_budget_and_saved_recipients() -> None:
    _app()
    p_ok = Perfume(
        id=1,
        name="Rose Vanilla",
        gender="dla kobiet",
        price="220 zł",
        list_type="shop",
        accords=[Accord("różany", 90), Accord("waniliowy", 80)],
        notes=PerfumeNotes(middle=["róża"], base=["wanilia"]),
    )
    p_avoid = Perfume(
        id=2,
        name="Oud Rose",
        gender="unisex",
        price="200 zł",
        list_type="shop",
        accords=[Accord("oud", 90)],
        notes=PerfumeNotes(base=["oud", "róża"]),
    )
    p_expensive = Perfume(
        id=3,
        name="Pricey Rose",
        gender="dla kobiet",
        price="900 zł",
        list_type="shop",
        accords=[Accord("różany", 90)],
    )
    hits = recommend_gifts(
        [p_ok, p_avoid, p_expensive],
        liked_keywords="róża, wanilia",
        avoided_keywords="oud",
        gender_pref="kobiety",
        budget_pln=350.0,
    )
    assert [h.perfume.id for h in hits] == [1]

    db = PerfumeDatabase(":memory:")
    dlg = GiftConciergeDialog(db, [p_ok, p_avoid, p_expensive])
    try:
        dlg._name_edit.setText("Mama")
        dlg._liked_edit.setText("róża")
        dlg._avoid_edit.setText("oud")
        dlg._on_save_recipient()
        assert len(db.list_gift_recipients()) == 1
    finally:
        dlg.close()


def test_v11_5_tabular_csv_importer_guess_dedupe_and_transactions(tmp_path: Path) -> None:
    _app()
    csv_file = tmp_path / "import.csv"
    csv_file.write_text(
        "Marka;Nazwa;Pojemnosc;Cena;Ocena;Data zakupu\nDior;Homme Intense;100 ml;420 zł;9,5;2026-02-14\nChanel;Bleu;50 ml;350 zł;8.5;2026-03-01\n",
        encoding="utf-8-sig",
    )
    sheet = load_tabular_file(csv_file)
    assert len(sheet.rows) == 2
    mapping = guess_column_mapping(sheet.headers)
    assert mapping[0] == "brand" and mapping[1] == "name" and mapping[3] == "price"
    parsed = build_perfumes_from_rows(sheet.rows, mapping)
    assert parsed[0][0].user_rating == pytest.approx(9.5)
    assert parsed[0][1] is not None and parsed[0][1].amount_pln == pytest.approx(420.0)

    db = PerfumeDatabase(":memory:")
    dlg = TabularImportDialog(db)
    try:
        dlg.load_file(str(csv_file))
        dlg._on_import()
        assert dlg.imported_count == 2
        assert len(db.list_perfumes("owned")) == 2
        assert len(db.list_transactions()) == 2
    finally:
        dlg.close()


def test_v11_6_health_auditor_score_and_autofixes() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p_bad = db.add_perfume(
        Perfume(
            name="Broken Item",
            list_type="owned",
            remaining_pct=0,
            image_local_path="C:/nonexistent/path/missing.jpg",
            raw_input="Check https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html",
        )
    )
    db.upsert_decant_offer(int(p_bad.id), price_per_ml=5.0, active=True)
    rep = run_collection_health_audit(db.list_perfumes("owned"), decant_offers=db.list_decant_offers(active_only=True))
    assert rep.score_pct < 100
    kinds = {i.autofix_kind for i in rep.issues if i.autofix_kind}
    assert {"clear_broken_image", "extract_raw_links", "deactivate_empty_offer"} <= kinds

    dlg = HealthAuditorDialog(db)
    try:
        dlg._on_autofix_all()
        assert dlg.fixed_any is True
        p_after = db.get_perfume(int(p_bad.id))
        assert p_after is not None
        assert p_after.image_local_path == ""
        assert "fragrantica.pl" in p_after.fragrantica_url
        assert db.list_decant_offers(active_only=True) == []
    finally:
        dlg.close()


def test_v11_7_decant_labels_png_and_pdf(tmp_path: Path) -> None:
    _app()
    p1 = Perfume(id=1, name="Dior Sauvage", concentration="EDP", volume="10 ml", notes=PerfumeNotes(top=["bergamotka"], base=["ambroksan"]))
    img = render_labels_png([LabelItem(perfume=p1, batch_code="3A01")], dark_style=False)
    assert img.width() == 1240 and img.height() == 1754
    pdf_path = tmp_path / "labels.pdf"
    export_labels_pdf([LabelItem(perfume=p1)], pdf_path, dark_style=False)
    assert pdf_path.exists() and pdf_path.stat().st_size > 500

    dlg = DecantLabelsDialog([p1])
    try:
        assert dlg._chk_dark.isChecked() is False
        assert dlg._preview_lbl.pixmap() is not None
    finally:
        dlg.close()
