"""Testy zakładki Oferta sklepu, elastycznego eksportu wielu list oraz integracji PerfumeHub (cena za 100 ml)."""

from __future__ import annotations

import json
import sqlite3

import pytest
from openpyxl import load_workbook

from src.backup_merge import merge_worker_result, plan_backup_import
from src.database import PerfumeDatabase
from src.enrichment import (
    HttpResult,
    PerfumeEnricher,
    calc_price_per_100ml,
    classify_supported_url,
    is_valid_perfumehub_page,
    parse_perfumehub_html,
    parse_price_pln,
    parse_volume_ml,
)
from src.exporter import ALL_JSON_EXPORT_FIELDS, export_csv, export_json, export_txt, import_from_json, save_export
from src.models import PerformanceMetrics, Perfume
from src.name_cleaner import parse_perfume_list

SAMPLE_PERFUMEHUB_HTML = """<!doctype html>
<html lang="pl">
<head>
  <title>Dior Sauvage woda perfumowana 200 ml – od 589,99 zł w 23 sklepach | PerfumeHub</title>
  <script type="application/ld+json">
  [
    {
      "@context": "https://schema.org",
      "@type": "Product",
      "name": "Dior Sauvage woda perfumowana dla mężczyzn 200 ml",
      "brand": {"@type": "Brand", "name": "Dior"},
      "url": "https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn",
      "size": "200 ml",
      "offers": {
        "@type": "AggregateOffer",
        "priceCurrency": "PLN",
        "lowPrice": "589.99",
        "highPrice": "1089.00",
        "offerCount": 23
      }
    }
  ]
  </script>
</head>
<body>
  <a class="variant-tile d-block active" href="/dior-sauvage-woda-perfumowana-dla-mezczyzn-200-ml">
    <div class="variant-tile-title">200 ml</div>
    <div>od 589.99 zł</div>
  </a>
  <a class="variant-tile d-block" href="/dior-sauvage-woda-perfumowana-dla-mezczyzn-100-ml">
    <div class="variant-tile-title">100 ml</div>
    <div>od 469.99 zł</div>
  </a>
  <a class="variant-tile d-block" href="/dior-sauvage-woda-perfumowana-dla-mezczyzn-100-ml-tester">
    <div class="variant-tile-title">100 ml tester</div>
    <div>od 420.00 zł</div>
  </a>
  <a class="variant-tile d-block" href="/dior-sauvage-woda-perfumowana-dla-mezczyzn-5-ml-odlewka">
    <div class="variant-tile-title">5 ml odlewka</div>
    <div>od 26.00 zł</div>
  </a>
</body>
</html>
"""


def test_perfumehub_url_price_volume_and_html_parsing():
    src, norm = classify_supported_url("perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn")
    assert src == "perfumehub"
    assert norm == "https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn"

    assert parse_volume_ml("100ml") == 100.0
    assert parse_volume_ml("1,5 ml") == 1.5
    assert parse_volume_ml("50/100ml") == 50.0
    assert parse_volume_ml("3.4 fl. oz.") == pytest.approx(100.55, abs=0.1)
    assert parse_volume_ml("brak") is None

    assert parse_price_pln("589,99 zł") == 589.99
    assert parse_price_pln("1 250 zł") == 1250.0
    assert parse_price_pln("129.50") == 129.5
    assert parse_price_pln("100ml") is None

    assert calc_price_per_100ml(589.99, 200.0) == 295.0
    assert calc_price_per_100ml(12.0, 2.0) == 600.0
    assert calc_price_per_100ml(0.0, 100.0) is None
    assert calc_price_per_100ml(100.0, 0.0) is None

    data = parse_perfumehub_html(
        SAMPLE_PERFUMEHUB_HTML,
        "https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn",
    )
    assert is_valid_perfumehub_page(data) is True
    assert data.brand == "Dior"
    assert data.price_pln == 589.99
    assert data.volume_ml == 200.0
    assert data.price_per_100ml == 295.0
    assert data.best_per_100ml == 295.0
    assert data.offer_count == 23
    assert len(data.variants) == 4
    # Flakony posortowane przed odlewkami i od najniższej ceny za 100 ml
    assert data.variants[0].label == "200 ml"
    assert data.variants[1].label == "100 ml tester"
    assert data.variants[-1].kind == "odlewka"

    # Fallback z <title>, gdy brak JSON-LD i kafelków
    title_only = "<html><head><title>Lattafa Asad 100 ml – od 69,50 zł w 12 sklepach | PerfumeHub</title></head><body></body></html>"
    fb = parse_perfumehub_html(title_only, "https://perfumehub.pl/lattafa-asad")
    assert is_valid_perfumehub_page(fb) is True
    assert fb.volume_ml == 100.0
    assert fb.price_pln == 69.5
    assert fb.price_per_100ml == 69.5


def test_enricher_perfumehub_preserves_fragrantica_and_merge_protects_price(tmp_path):
    enricher = PerfumeEnricher(images_dir=tmp_path / "img")
    try:
        p = Perfume(
            id=1,
            name="Dior Sauvage EDP",
            brand="Dior",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-Eau-de-Parfum-48100.html",
            enrichment_sources=["Fragrantica.pl"],
            price="260 zł",
            volume="50ml",
        )
        enricher.http.get = lambda _url, **_kw: HttpResult(  # type: ignore[method-assign]
            ok=True,
            status_code=200,
            text=SAMPLE_PERFUMEHUB_HTML,
        )
        outcome = enricher.enrich_perfume(
            p,
            manual_url="https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn",
        )
        assert outcome.success is True
        assert "PerfumeHub" in outcome.fetched_sources
        assert "Fragrantica.pl" in p.enrichment_sources
        assert "PerfumeHub" in p.enrichment_sources
        assert p.fragrantica_url == "https://www.fragrantica.pl/perfumy/Dior/Sauvage-Eau-de-Parfum-48100.html"
        assert p.metrics.perfumehub_price_per_100ml == 295.0
        assert p.metrics.perfumehub_offer_count == 23

        # merge_worker_result zachowuje ręczną cenę i dane PerfumeHub przy odświeżaniu innego źródła
        worker_copy = Perfume(id=1, name="Dior Sauvage EDP", price="", perfumehub_url="")
        merged = merge_worker_result(
            worker_copy,
            p,
            fetched_sources={"Fragrantica.pl"},
            manual_source="fragrantica",
            initial_urls={"perfumehub_url": ""},
        )
        assert merged.price == "260 zł"
        assert merged.perfumehub_url == p.perfumehub_url
        assert merged.metrics.perfumehub_price_per_100ml == 295.0
    finally:
        enricher.close()


def test_database_migration_shop_list_isolation_and_exports(tmp_path):
    # 1. Migracja starszej bazy bez kolumn price i perfumehub_url
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.execute(
        """
        CREATE TABLE profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            avatar_icon TEXT NOT NULL DEFAULT '',
            avatar_color TEXT NOT NULL DEFAULT '#E5B55C',
            theme TEXT NOT NULL DEFAULT 'dark',
            pin_hash TEXT NOT NULL DEFAULT '',
            pin_hint TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            last_used_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute("INSERT INTO profiles (id, name) VALUES (1, 'Mój profil')")
    conn.execute(
        """
        CREATE TABLE perfumes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER NOT NULL DEFAULT 1,
            name TEXT NOT NULL,
            raw_input TEXT NOT NULL DEFAULT '',
            brand TEXT NOT NULL DEFAULT '',
            official_name TEXT NOT NULL DEFAULT '',
            list_type TEXT NOT NULL DEFAULT 'owned',
            rank_position INTEGER NOT NULL DEFAULT 0,
            tier TEXT NOT NULL DEFAULT '',
            user_notes TEXT NOT NULL DEFAULT '',
            user_rating REAL NOT NULL DEFAULT 0.0,
            volume TEXT NOT NULL DEFAULT '',
            item_kind TEXT NOT NULL DEFAULT '',
            user_tags_json TEXT NOT NULL DEFAULT '[]',
            fragrantica_url TEXT NOT NULL DEFAULT '',
            fragrantica_en_url TEXT NOT NULL DEFAULT '',
            parfumo_url TEXT NOT NULL DEFAULT '',
            scento_url TEXT NOT NULL DEFAULT '',
            image_url TEXT NOT NULL DEFAULT '',
            image_local_path TEXT NOT NULL DEFAULT '',
            release_year TEXT NOT NULL DEFAULT '',
            gender TEXT NOT NULL DEFAULT '',
            concentration TEXT NOT NULL DEFAULT '',
            perfumer TEXT NOT NULL DEFAULT '',
            family TEXT NOT NULL DEFAULT '',
            subfamily TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            character_words_json TEXT NOT NULL DEFAULT '[]',
            signature_materials_json TEXT NOT NULL DEFAULT '[]',
            similar_perfumes_json TEXT NOT NULL DEFAULT '[]',
            accords_json TEXT NOT NULL DEFAULT '[]',
            notes_json TEXT NOT NULL DEFAULT '{}',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            enrichment_status TEXT NOT NULL DEFAULT 'pending',
            enrichment_sources_json TEXT NOT NULL DEFAULT '[]',
            enrichment_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute("INSERT INTO perfumes (profile_id, name, list_type) VALUES (1, 'Stary Zapach', 'owned')")
    conn.commit()
    conn.close()

    with PerfumeDatabase(legacy_db) as db:
        owned = db.list_perfumes("owned")
        assert [p.name for p in owned] == ["Stary Zapach"]

        # 2. Dodawanie pozycji do Oferty sklepu + izolacja między profilami
        s1 = db.add_perfume(
            Perfume(
                name="Dior Sauvage EDP",
                list_type="shop",
                volume="50ml",
                price="260 zł",
                perfumehub_url="https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn",
                metrics=PerformanceMetrics(
                    perfumehub_price_pln=589.99,
                    perfumehub_volume_ml=200.0,
                    perfumehub_price_per_100ml=295.0,
                    perfumehub_best_per_100ml=295.0,
                ),
            )
        )
        s2 = db.add_perfume(Perfume(name="Lattafa Asad", list_type="shop", volume="100ml", price="79 zł"))
        assert s1.id is not None and s2.id is not None

        kasia = db.create_profile("Kasia")
        assert kasia.id is not None
        db.add_perfume(Perfume(name="Kasia Sklep", list_type="shop"), profile_id=kasia.id)

        assert db.get_active_profile().shop_count == 2
        assert db.get_profile(kasia.id).shop_count == 1

        # Eksport JSON / CSV / XLSX / TXT zachowuje list_type='shop', ceny, /100ml i PerfumeHub URL
        all_items = db.list_perfumes(None)
        assert [p.list_type for p in all_items] == ["owned", "shop", "shop"]

        json_raw = export_json(all_items, template="full", profile_name="Mój profil")
        reimported = import_from_json(json_raw)
        assert [p.list_type for p in reimported] == ["owned", "shop", "shop"]
        assert reimported[1].price == "260 zł"
        assert reimported[1].perfumehub_url == "https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn"
        assert reimported[1].metrics.perfumehub_price_per_100ml == 295.0

        csv_raw = export_csv(all_items)
        assert "Oferta sklepu" in csv_raw
        assert "589.99" in csv_raw
        assert "295.00" in csv_raw
        assert "79.00" not in csv_raw  # ceny wyłącznie z PerfumeHub, nie z pola price!
        assert "perfumehub.pl" in csv_raw

        txt_det = export_txt(all_items, template="detailed")
        assert "PerfumeHub: https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn" in txt_det
        assert "295.00 zł / 100 ml" in txt_det

        xlsx_path = save_export(all_items, tmp_path / "shop_export.xlsx", "xlsx")
        wb = load_workbook(str(xlsx_path))
        ws = wb.active
        assert ws["D3"].value == "Oferta sklepu"
        assert ws["AD3"].value == 589.99
        assert ws["AE3"].value == 295.0
        assert ws["AF3"].hyperlink.target == "https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn"
        assert ws["AD4"].value is None
        assert ws["AE4"].value is None

        # plan_backup_import wspiera 3 listy niezależnie
        plan = plan_backup_import(reimported, owned, [], existing_shop=[s1], strategy="skip")
        assert [p.name for p in plan.to_add] == ["Lattafa Asad"]
        assert plan.skipped == 2

        # Przeniesienie z Oferty sklepu na Listę Życzeń i czyszczenie oferty (izolowane od Kasi)
        assert db.bulk_move_to_list([s1.id], "wishlist") == 1
        assert len(db.list_perfumes("wishlist")) == 1
        assert len(db.list_perfumes("shop")) == 1
        assert db.clear_list("shop") == 1
        assert len(db.list_perfumes("shop")) == 0
        assert len(db.list_perfumes("shop", profile_id=kasia.id)) == 1


def test_gui_shop_tab_flexible_export_and_perfumehub_ui():
    PySide6 = pytest.importorskip("PySide6")
    assert PySide6 is not None
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.link_dialog import ManageLinksDialog  # noqa: PLC0415
    from src.ui.main_window import MainWindow  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(":memory:")
    db.add_perfume(Perfume(name="Owned Classic", list_type="owned", volume="100ml"))
    db.add_perfume(Perfume(name="Wishlist Dream", list_type="wishlist", volume="50ml"))

    win = MainWindow(db=db)
    try:
        app.processEvents()

        # 1. Wklejenie pierwszej oferty sklepu (ceny ze straganu są ignorowane — ceny wyłącznie z PerfumeHub)
        entries_v1 = parse_perfume_list("1. Expensive Bottle\n2. Cheap Bottle")
        win._on_shop_paste_offer(entries_v1, True, False)
        app.processEvents()
        assert win._pages.currentIndex() == 5
        assert win._shop_tab.shop_list.count() == 2
        assert "2" in win._nav_buttons_by_page[5].text()

        # Nadajemy ceny z PerfumeHub obu pozycjom i sprawdzamy sortowanie od najtańszych za 100 ml
        win._shop_cache[0].perfumehub_url = "https://perfumehub.pl/expensive"
        win._shop_cache[0].metrics.perfumehub_price_pln = 600.0
        win._shop_cache[0].metrics.perfumehub_volume_ml = 100.0
        win._shop_cache[0].metrics.perfumehub_price_per_100ml = 600.0
        db.update_perfume(win._shop_cache[0])

        win._shop_cache[1].perfumehub_url = "https://perfumehub.pl/cheap"
        win._shop_cache[1].metrics.perfumehub_price_pln = 75.0
        win._shop_cache[1].metrics.perfumehub_volume_ml = 100.0
        win._shop_cache[1].metrics.perfumehub_price_per_100ml = 75.0
        db.update_perfume(win._shop_cache[1])
        win._reload_list("shop")
        app.processEvents()

        from unittest.mock import patch  # noqa: PLC0415

        from PySide6.QtWidgets import QMessageBox  # noqa: PLC0415

        idx_asc = win._shop_tab.sort_combo.findData("price_100_asc")
        with patch("src.ui.main_window_batch_mixin.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            win._shop_tab.sort_combo.setCurrentIndex(idx_asc)
        app.processEvents()
        assert win._shop_tab.shop_list.item(0).data(256 + 10).name == "Cheap Bottle"

        # Sprawdź przelicznik z PerfumeHub w PerfumeDetailPanel (75.00 zł / 100 ml)
        win._shop_tab.shop_list.setCurrentRow(0)
        app.processEvents()
        assert "75.00 zł / 100 ml" in win._shop_tab.detail_panel._price_main_lbl.text()
        assert win._shop_tab.detail_panel._ph_url_edit.text() == "https://perfumehub.pl/cheap"

        # 2. Podmiana na drugą ofertę (jedna oferta naraz!)
        entries_v2 = parse_perfume_list(
            "1. Dior Sauvage EDP 50ml - 250 zł\n2. Lattafa Asad 100ml - 80 zł\n3. Oud Special 50ml - 300 zł"
        )
        win._on_shop_paste_offer(entries_v2, True, False)
        app.processEvents()
        assert win._shop_tab.shop_list.count() == 3

        # Filtr z wykluczeniem -oud w Ofercie sklepu
        win._shop_tab.search_edit.setText("-oud")
        win._shop_tab.apply_filter()
        assert win._shop_tab.shop_list.count() == 2
        win._shop_tab.clear_all_filters()
        assert win._shop_tab.shop_list.count() == 3

        # 3. ManageLinksDialog: walidacja i zapis linku PerfumeHub
        first_shop = win._shop_cache[0]
        dlg = ManageLinksDialog(first_shop, parent=win)
        dlg._perfumehub_edit.setText("https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn")
        dlg._on_accept()
        assert dlg.result_data is not None
        assert dlg.result_data.perfumehub_changed is True
        assert dlg.result_data.perfumehub_url == "https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn"
        dlg.close()

        # 4. Elastyczny Eksport — każda kombinacja checkboxów!
        win._switch_page(3)
        exp = win._export_tab
        exp.set_json_export_options(ALL_JSON_EXPORT_FIELDS, omit_empty=False)

        exp.set_selected_scopes(["shop"])
        assert exp._scope_slug() == "sklep"
        data_shop = json.loads(exp._last_full_text)
        assert data_shop["count"] == 3
        assert all(p["list_type"] == "shop" for p in data_shop["perfumes"])

        exp.set_selected_scopes(["owned", "wishlist"])
        assert exp._scope_slug() == "kolekcja_zyczenia"
        assert json.loads(exp._last_full_text)["count"] == 2

        exp.set_selected_scopes(["owned", "shop"])
        assert exp._scope_slug() == "kolekcja_sklep"
        assert json.loads(exp._last_full_text)["count"] == 4

        exp.set_selected_scopes(["owned", "wishlist", "shop"])
        assert exp._scope_slug() == "wszystkie"
        assert json.loads(exp._last_full_text)["count"] == 5

        exp.set_selected_scopes([])
        assert exp._btn_save.isEnabled() is False
        assert exp._btn_copy.isEnabled() is False

        # 5. Kopiowanie (NIE przenoszenie!) ze Sklepu na Listę Życzeń i do Kolekcji + wyczyszczenie oferty
        win._on_move_to_target_list(win._shop_cache[0], "wishlist")
        assert len(win._wishlist_cache) == 2
        assert len(win._shop_cache) == 3

        win._on_move_to_target_list(win._shop_cache[1], "owned")
        assert len(win._owned_cache) == 2
        assert len(win._shop_cache) == 3

        win._on_shop_clear_offer()
        assert len(win._shop_cache) == 0
        assert len(win._owned_cache) == 2
        assert len(win._wishlist_cache) == 2
    finally:
        win.close()
        app.processEvents()


def test_markdown_stragan_extracts_only_clean_names_and_ignores_per_ml_prices():
    raw_stragan = """!!! note
     Kontakt [fb](https://m.me/adas.koska); [wykop](https://wykop.pl/wiadomosci/adamkoska)
     Szkło 3PLN – 5ml, 10ml, 20ml, 30ml, 50ml
     Wysyłka InPost 16.5, InPost 11.5, Orlen Paczka 13, DPD 9 lub Twoja etykieta/kod 0.

1. [Afnan Perfumes 9PM](https://www.parfumo.net/Perfumes/Afnan_Perfumes/9pm) **1.50/ml**
2. [Afnan Perfumes 9PM Elixir](https://www.parfumo.com/Perfumes/Afnan_Perfumes/9pm-elixir) **1.70/ml**
3. [Afnan Perfumes 9PM Rebel](https://www.parfumo.net/Perfumes/Afnan_Perfumes/9pm-rebel) **1.80/ml**
4. [Afnan Perfumes Modest Une](https://www.parfumo.net/Perfumes/Afnan_Perfumes/modest-une) **1.60/ml**
5. [Dior Sauvage](https://www.fragrantica.pl/perfumy/Dior/Sauvage-(2015)-31861.html) ([PerfumeHub](https://perfumehub.pl/dior-sauvage-woda-toaletowa-dla-mezczyzn)) **3,50 zł/ml**
"""
    entries = parse_perfume_list(raw_stragan)
    assert [e.clean_name for e in entries] == [
        "Afnan Perfumes 9PM",
        "Afnan Perfumes 9PM Elixir",
        "Afnan Perfumes 9PM Rebel",
        "Afnan Perfumes Modest Une",
        "Dior Sauvage",
    ]
    # Ze straganu nie wolno wyciągać cen ani formy z '**1.50/ml**' — wyłącznie czysta nazwa!
    for entry in entries:
        assert entry.extracted_price == ""
        assert entry.extracted_volume == ""
        assert entry.extracted_kind == ""

    # Nawet bez nagłówka '!!! note' pojedyncze linie organizacyjne (Kontakt / Szkło / Wysyłka) są pomijane
    without_admonition = parse_perfume_list(
        "Kontakt [fb](https://m.me/adas.koska)\n"
        "Szkło 3PLN – 5ml, 10ml\n"
        "Wysyłka InPost 16.5\n"
        "1. [Afnan Perfumes 9PM](https://www.parfumo.net/Perfumes/Afnan_Perfumes/9pm) **1.50/ml**\n"
    )
    assert [e.clean_name for e in without_admonition] == ["Afnan Perfumes 9PM"]


def test_paste_shop_dialog_shows_exact_duplicate_lines_and_checkboxes():
    PySide6 = pytest.importorskip("PySide6")
    assert PySide6 is not None
    from PySide6.QtCore import Qt  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.deduplicator import compare_perfume_names, deduplicate_store_list  # noqa: PLC0415
    from src.ui.shop_tab import PasteShopOfferDialog  # noqa: PLC0415

    # Ochrona flankerów z dodatkowym słowem (np. Halloween Man vs Halloween Man X, Hacivat vs Hacivat X)
    assert compare_perfume_names("Halloween Man", "Halloween Man X", mode="smart")[0] is False
    assert compare_perfume_names("Nishane Hacivat", "Nishane Hacivat X", mode="smart")[0] is False

    raw = (
        "!!! note\n"
        "     Szkło 3PLN\n"
        "\n"
        "1. [Afnan Perfumes 9PM](https://www.parfumo.net/Perfumes/Afnan_Perfumes/9pm) **1.50/ml**\n"
        "2. [Dior Sauvage](https://www.parfumo.net/Perfumes/Dior/Sauvage) **3.50/ml**\n"
        "3. [Afnan Perfumes 9PM](https://www.parfumo.net/Perfumes/Afnan_Perfumes/9pm) **1.60/ml**\n"
    )
    report = deduplicate_store_list(raw, owned_perfumes=(), remove_internal_duplicates=True)
    assert len(report.kept) == 2
    assert len(report.removed) == 1
    dup = report.removed[0]
    assert dup.entry.source_line_no == 6
    assert dup.matched_line_no == 4
    assert dup.matched_against == "Afnan Perfumes 9PM"

    app = QApplication.instance() or QApplication([])
    dlg = PasteShopOfferDialog([], [])
    try:
        dlg._text_edit.setPlainText(raw)
        dlg._recompute_preview()
        app.processEvents()

        assert dlg._dups_box.isHidden() is False
        assert dlg._dups_table.rowCount() == 1
        assert dlg._dups_table.item(0, 0).checkState() == Qt.CheckState.Checked
        assert dlg._dups_table.item(0, 1).text() == "#6"
        assert "linia #4: Afnan Perfumes 9PM" in dlg._dups_table.item(0, 3).text()
        assert "Do zapisania: 2" in dlg._summary_lbl.text()

        # Odznaczenie pojedynczego checkboxa w tabeli natychmiast uwzględnia wiersz do zapisania
        dlg._dups_table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        app.processEvents()
        assert dlg._dups_table.item(0, 0).text() == "Zapisz"
        assert "Do zapisania: 3" in dlg._summary_lbl.text()
        assert "(3)" in dlg._btn_save.text()

        dlg._on_save()
        assert dlg.result_data is not None
        assert len(dlg.result_data.entries) == 3
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
