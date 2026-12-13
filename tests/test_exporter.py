"""Testy eksportera (.txt, .json, .csv, .md, .xlsx), ochrony Formula Injection i importera JSON."""

import json
import os

from openpyxl import load_workbook

from src.exporter import (
    ALL_JSON_EXPORT_FIELDS,
    COMPACT_JSON_EXPORT_FIELDS,
    DEFAULT_JSON_EXPORT_FIELDS,
    PUBLIC_JSON_EXPORT_FIELDS,
    UI_DEFAULT_JSON_EXPORT_FIELDS,
    export_csv,
    export_json,
    export_markdown,
    export_txt,
    import_from_json,
    save_export,
)
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes


def _sample_perfumes() -> list[Perfume]:
    return [
        Perfume(
            id=1,
            name="Lattafa Asad",
            brand="Lattafa Perfumes",
            rank_position=0,
            tier="S",
            volume="100ml",
            user_rating=9.0,
            user_notes="=SUM(A1:A2) - świetny killer na zimę",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html",
            parfumo_url="https://www.parfumo.com/Perfumes/Lattafa/asad",
            release_year="2021",
            gender="Unisex w stronę męską",
            accords=[Accord("ambrowy", 100.0, "#bc4d10"), Accord("waniliowy", 81.5, "#FFFEC0")],
            notes=PerfumeNotes(top=["Czarny pieprz"], middle=["Kawa"], base=["Wanilia", "Bursztyn"]),
            metrics=PerformanceMetrics(
                fragrantica_rating=4.01,
                fragrantica_votes=15075,
                parfumo_longevity=7.9,
                parfumo_masculine=92.0,
                parfumo_modern=70.0,
            ),
        ),
        Perfume(
            id=2,
            name="Dior [Sauvage] | EDT",
            brand="Dior",
            rank_position=1,
            tier="A",
            user_rating=8.5,
            user_notes="  =CMD|' /C calc'!A0\x00\x0b - świeży klasyk",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-(2015)-31861.html",
            metrics=PerformanceMetrics(longevity_score_5=3.52, sillage_score_5=2.44),
        ),
    ]


def test_export_txt_templates():
    items = _sample_perfumes()
    assert export_txt(items, "names") == "Lattafa Asad\nDior [Sauvage] | EDT"
    ranking = export_txt(items, "ranking")
    assert "1. Lattafa Asad" in ranking and "Tier S" in ranking
    links = export_txt(items, "links")
    assert "fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html" in links
    detailed = export_txt(items, "detailed")
    assert "Nuty bazy: Wanilia, Bursztyn" in detailed
    assert "Masculine/Feminine: 92% / 8%" in detailed
    assert "Modern/Classic: 70% / 30%" in detailed
    assert "3.52/5 (Fragr.)" in detailed


def test_export_and_import_json_roundtrip_and_malformed_types(tmp_path):
    items = _sample_perfumes()

    names_path = save_export(items, tmp_path / "names.json", "json", template="names")
    assert json.loads(names_path.read_text(encoding="utf-8")) == ["Lattafa Asad", "Dior [Sauvage] | EDT"]
    imported_simple = import_from_json(names_path)
    assert len(imported_simple) == 2

    full_path = save_export(items, tmp_path / "backup.json", "json", template="full")
    imported_full = import_from_json(full_path)
    assert len(imported_full) == 2
    assert imported_full[0].name == "Lattafa Asad"
    assert imported_full[0].metrics.parfumo_masculine == 92.0
    assert imported_full[0].metrics.parfumo_modern == 70.0

    # Uszkodzone typy liczbowe, NaN/Inf, bool, status fetching i file:// URL nie psują modelu
    broken = json.dumps(
        [
            {
                "name": "Test Zapach",
                "user_rating": float("nan"),
                "rank": True,
                "tier": "INVALID",
                "list_type": "invalid",
                "enrichment_status": "fetching",
                "fragrantica_url": "file:///C:/Windows/calc.exe",
                "metrics": {"parfumo_masculine": 250, "parfumo_modern": float("inf")},
            }
        ],
        allow_nan=True,
    )
    parsed = import_from_json(broken)
    assert len(parsed) == 1
    assert parsed[0].user_rating == 0.0
    assert parsed[0].list_type == "owned"
    assert parsed[0].tier == ""
    assert parsed[0].enrichment_status == "pending"
    assert parsed[0].fragrantica_url == ""
    assert parsed[0].metrics.parfumo_masculine == 100.0
    assert parsed[0].metrics.parfumo_modern is None


def test_export_csv_formula_protection_markdown_and_xlsx(tmp_path):
    items = _sample_perfumes()

    # CSV: Formula Injection protection dla '=' oraz formuł poprzedzonych spacją
    csv_raw = export_csv(items)
    assert "'=SUM(A1:A2) - świetny killer na zimę" in csv_raw
    assert "'  =CMD|' /C calc'!A0" in csv_raw
    assert "92%" in csv_raw
    assert "3.52/5 (Fragr.)" in csv_raw

    csv_path = save_export(items, tmp_path / "perfumy.csv", "csv")
    assert "Lattafa Asad;Lattafa Perfumes" in csv_path.read_text(encoding="utf-8-sig")

    # Markdown: poprawne escapowanie [ ] | oraz nawiasów ( ) w linkach
    md_text = export_markdown(items)
    assert "[Lattafa Asad](https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html)" in md_text
    assert r"[Dior \[Sauvage\] \| EDT](https://www.fragrantica.pl/perfumy/Dior/Sauvage-%282015%29-31861.html)" in md_text

    # XLSX: bezpieczny typ tekstowy dla formuł, brak błędu przy znakach kontrolnych XML i klikalne linki
    xlsx_path = save_export(items, tmp_path / "perfumy.xlsx", "xlsx")
    wb = load_workbook(str(xlsx_path))
    ws = wb.active
    assert ws["B2"].value == "Lattafa Asad"
    assert ws["M2"].value == 92
    assert ws["N2"].value == 70
    assert ws["U2"].data_type == "s"
    assert ws["U3"].data_type == "s"
    assert "\x00" not in ws["U3"].value
    assert ws["V2"].hyperlink.target == "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html"
    assert ws["W2"].hyperlink.target == "https://www.parfumo.com/Perfumes/Lattafa/asad"


def test_export_json_custom_fields_presets_and_omit_empty(tmp_path):
    items = _sample_perfumes()
    items[0].description = "Ciepły orientalny zapach"
    items[0].similar_perfumes = ["Dior Sauvage Elixir"]
    items[0].metrics.perfumehub_price_pln = 99.0
    items[0].metrics.perfumehub_price_per_100ml = 99.0
    items[1].metrics.parfumo_masculine = 0.0  # jawne 0% musi przetrwać omit_empty=True

    # 1. Domyślny zestaw pól jest 1:1 zgodny z pełnym to_export_dict()
    default_parsed = json.loads(export_json(items, template="full", profile_name="Bartek"))
    explicit_all = json.loads(
        export_json(items, template="full", profile_name="Bartek", fields=DEFAULT_JSON_EXPORT_FIELDS)
    )
    assert default_parsed["perfumes"] == explicit_all["perfumes"]
    assert default_parsed["profile"] == "Bartek"

    # 2. Pusta selekcja pól -> czysta tablica obiektów z samą nazwą
    only_names_obj = json.loads(export_json(items, template="full", fields=()))
    assert only_names_obj == [{"name": "Lattafa Asad"}, {"name": "Dior [Sauvage] | EDT"}]

    # 3. Wybiórcze pola bez wrappera (marka + Parfumo + akordy)
    selective = json.loads(
        export_json(
            items,
            template="full",
            fields={"brand_official", "parfumo_metrics", "accords"},
        )
    )
    assert isinstance(selective, list)
    assert set(selective[0].keys()) == {"name", "official_name", "brand", "accords", "metrics"}
    assert "parfumo_longevity" in selective[0]["metrics"]
    assert "fragrantica_rating" not in selective[0]["metrics"]
    assert "perfumehub_price_per_100ml" not in selective[0]["metrics"]

    # 4. Preset PUBLIC ukrywa prywatne pola użytkownika
    public_data = json.loads(export_json(items, template="full", fields=PUBLIC_JSON_EXPORT_FIELDS))
    first_pub = public_data["perfumes"][0]
    for forbidden in ("user_notes", "user_rating", "tier", "user_tags", "raw_input"):
        assert forbidden not in first_pub
    assert "links" in first_pub and "notes" in first_pub

    # 5. Preset COMPACT + omit_empty usuwa puste pola, ale zachowuje 0.0 (parfumo_masculine=0.0)
    compact_path = save_export(
        items,
        tmp_path / "compact.json",
        "json",
        template="full",
        json_fields=COMPACT_JSON_EXPORT_FIELDS,
        omit_empty=True,
    )
    compact = json.loads(compact_path.read_text(encoding="utf-8"))
    assert isinstance(compact, list)
    assert "description" not in compact[0].get("specs", {})
    assert compact[0]["metrics"]["perfumehub_price_per_100ml"] == 99.0
    assert "parfumo_bottle" not in compact[0]["metrics"]
    assert compact[1]["metrics"]["parfumo_masculine"] == 0.0

    # Częściowy JSON (bez wrappera) dalej bezpiecznie importuje się przez import_from_json
    reimported = import_from_json(compact_path)
    assert len(reimported) == 2
    assert reimported[0].name == "Lattafa Asad"
    assert reimported[1].metrics.parfumo_masculine == 0.0


def test_gui_export_tab_json_checkboxes_and_persistence(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.database import PerfumeDatabase  # noqa: PLC0415
    from src.ui.main_window import MainWindow  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "export_opts.db"
    db = PerfumeDatabase(db_path)
    for item in _sample_perfumes():
        db.add_perfume(item)

    win = MainWindow(db=db)
    try:
        exp = win._export_tab
        win._switch_page(3)
        app.processEvents()

        assert exp.selected_json_fields() == set(UI_DEFAULT_JSON_EXPORT_FIELDS)
        assert len(exp.selected_json_fields()) == 8
        assert exp.json_omit_empty() is False
        assert exp._json_fields_card.isHidden() is False

        # Domyślny podgląd zwraca czystą tablicę z dokładnie wybranymi 8 sekcjami (bez notatek, linków i wrappera)
        default_preview = json.loads(exp._last_full_text)
        assert isinstance(default_preview, list)
        assert "user_notes" not in default_preview[0]
        assert "links" not in default_preview[0]
        assert "accords" in default_preview[0]
        assert "notes" in default_preview[0]
        assert "specs" in default_preview[0]

        # Zmiana na wszystkie pola, potem przywrócenie domyślnych przyciskiem „↺ Domyślne”
        exp.set_json_export_options(ALL_JSON_EXPORT_FIELDS, omit_empty=True)
        assert exp.selected_json_fields() == set(ALL_JSON_EXPORT_FIELDS)
        assert exp.json_omit_empty() is True
        exp._btn_jf_default.click()
        app.processEvents()
        assert exp.selected_json_fields() == set(UI_DEFAULT_JSON_EXPORT_FIELDS)
        assert exp.json_omit_empty() is False

        # Własna modyfikacja (włączenie linków + pomijanie pustych pól) od razu aktualizuje podgląd
        exp._json_field_checks["links"].setChecked(True)
        exp._json_field_checks["accords"].setChecked(False)
        exp._chk_json_omit_empty.setChecked(True)
        app.processEvents()

        parsed = json.loads(exp._last_full_text)
        assert isinstance(parsed, list)
        assert "links" in parsed[0]
        assert "accords" not in parsed[0]
        assert "name" in parsed[0]

        # Zmiana szablonu na prostą listę nazw lub formatu na CSV ukrywa panel checkboxów JSON
        names_idx = exp._tmpl_combo.findData("names")
        exp._tmpl_combo.setCurrentIndex(names_idx)
        assert exp._json_fields_card.isHidden() is True

        full_idx = exp._tmpl_combo.findData("full")
        exp._tmpl_combo.setCurrentIndex(full_idx)
        assert exp._json_fields_card.isHidden() is False

        csv_idx = exp._fmt_combo.findData("csv")
        exp._fmt_combo.setCurrentIndex(csv_idx)
        assert exp._json_fields_card.isHidden() is True

        json_idx = exp._fmt_combo.findData("json")
        exp._fmt_combo.setCurrentIndex(json_idx)
        assert exp._json_fields_card.isHidden() is False
    finally:
        win.close()
        app.processEvents()

    # Ponowne otwarcie aplikacji przywraca zapisane checkboxy JSON z ustawień SQLite
    db2 = PerfumeDatabase(db_path)
    win2 = MainWindow(db=db2)
    try:
        exp2 = win2._export_tab
        assert "links" in exp2.selected_json_fields()
        assert "accords" not in exp2.selected_json_fields()
        assert "notes" in exp2.selected_json_fields()
        assert exp2.json_omit_empty() is True
    finally:
        win2.close()
        app.processEvents()
