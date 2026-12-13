"""Testy wsparcia dla wielu nazwanych sklepów/sprzedawców (np. dv44): DB, migracja, eksport i GUI."""

from __future__ import annotations

import json
import os
import sqlite3

import pytest
from openpyxl import load_workbook

from src.backup_merge import merge_worker_result, plan_backup_import
from src.collection_filter import filter_perfumes
from src.database import PerfumeDatabase
from src.exporter import ALL_JSON_EXPORT_FIELDS, export_csv, export_json, export_txt, import_from_json, save_export
from src.models import (
    DEFAULT_SHOP_NAME,
    PerformanceMetrics,
    Perfume,
    PerfumeNotes,
    validate_shop_name,
    validate_shop_notes,
)
from src.name_cleaner import parse_perfume_list


def test_shop_name_and_notes_validation():
    assert validate_shop_name("  dv44  ") == "dv44"
    assert validate_shop_name("  Stragan   Wykop  #1 ") == "Stragan Wykop #1"
    with pytest.raises(ValueError):
        validate_shop_name("   ")
    with pytest.raises(ValueError):
        validate_shop_name("A" * 49)
    with pytest.raises(ValueError):
        validate_shop_name("dv44\x00bad")

    assert validate_shop_notes("  Szkło 3zł   InPost 11.5  ") == "Szkło 3zł InPost 11.5"
    assert len(validate_shop_notes("x" * 300)) == 240
    assert validate_shop_notes(None) == ""


def test_legacy_single_shop_database_migrates_safely_with_backup(tmp_path):
    legacy_db = tmp_path / "legacy_single_shop.db"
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
    conn.execute("INSERT INTO profiles (id, name) VALUES (2, 'Mama')")
    conn.execute("INSERT INTO profiles (id, name) VALUES (3, 'Gość')")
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
            price TEXT NOT NULL DEFAULT '',
            user_tags_json TEXT NOT NULL DEFAULT '[]',
            fragrantica_url TEXT NOT NULL DEFAULT '',
            fragrantica_en_url TEXT NOT NULL DEFAULT '',
            parfumo_url TEXT NOT NULL DEFAULT '',
            scento_url TEXT NOT NULL DEFAULT '',
            perfumehub_url TEXT NOT NULL DEFAULT '',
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
    conn.execute("INSERT INTO perfumes (profile_id, name, list_type, rank_position) VALUES (1, 'Mój Flakon', 'owned', 0)")
    conn.execute("INSERT INTO perfumes (profile_id, name, list_type, rank_position) VALUES (1, 'Afnan 9PM', 'shop', 0)")
    conn.execute("INSERT INTO perfumes (profile_id, name, list_type, rank_position) VALUES (1, 'Lattafa Asad', 'shop', 1)")
    conn.execute("INSERT INTO perfumes (profile_id, name, list_type, rank_position) VALUES (2, 'Mama Sklep 1', 'shop', 0)")
    conn.commit()
    conn.close()

    with PerfumeDatabase(legacy_db) as db:
        # Kopia zapasowa przed migracją musi powstać automatycznie
        assert (tmp_path / "legacy_single_shop.db.pre_multishop.bak").exists()

        # Profil 1: 1 domyślny sklep z 2 pozycjami, kolekcja ma shop_id=None
        shops_p1 = db.list_shops(profile_id=1)
        assert len(shops_p1) == 1
        assert shops_p1[0].name == DEFAULT_SHOP_NAME
        assert shops_p1[0].item_count == 2

        owned_p1 = db.list_perfumes("owned", profile_id=1)
        assert len(owned_p1) == 1
        assert owned_p1[0].shop_id is None
        assert owned_p1[0].shop_name == ""

        shop_p1 = db.list_perfumes("shop", profile_id=1)
        assert [p.name for p in shop_p1] == ["Afnan 9PM", "Lattafa Asad"]
        assert [p.rank_position for p in shop_p1] == [0, 1]
        assert all(p.shop_id == shops_p1[0].id and p.shop_name == DEFAULT_SHOP_NAME for p in shop_p1)

        # Profil 2: osobny sklep z 1 pozycją; Profil 3 (pusty): 0 sklepów
        shops_p2 = db.list_shops(profile_id=2)
        assert len(shops_p2) == 1
        assert shops_p2[0].item_count == 1
        assert db.list_shops(profile_id=3) == []

        # Zmiana nazwy domyślnego sklepu na "dv44" natychmiast aktualizuje shop_name w perfumach
        assert shops_p1[0].id is not None
        db.rename_shop(shops_p1[0].id, "dv44", notes="Szkło 3zł, InPost 11.5")
        reloaded = db.list_perfumes("shop", profile_id=1)
        assert all(p.shop_name == "dv44" for p in reloaded)
        assert db.get_shop(shops_p1[0].id, profile_id=1).notes == "Szkło 3zł, InPost 11.5"


def test_multishop_crud_isolation_moving_copying_and_cleanup(tmp_path):
    with PerfumeDatabase(tmp_path / "multi.db") as db:
        dv44 = db.create_shop("dv44", notes="Wykop stragan")
        lukasz = db.create_shop("Łukasz Stragan")
        assert dv44.id is not None and lukasz.id is not None

        # Unikalność case-insensitive z polskimi znakami w ramach profilu
        with pytest.raises(ValueError):
            db.create_shop("DV44")
        with pytest.raises(ValueError):
            db.create_shop("łukasz stragan")

        # Drugi profil może mieć sklep o tej samej nazwie "dv44" (pełna izolacja)
        mama = db.create_profile("Mama")
        assert mama.id is not None
        mama_dv44 = db.create_shop("dv44", profile_id=mama.id)
        assert mama_dv44.id is not None and mama_dv44.id != dv44.id

        # Niezależne dodawanie i rankingi w każdym sklepie
        img_lukasz = db.images_dir / "bottle_lukasz_only.jpg"
        img_dv44 = db.images_dir / "bottle_dv44_used.jpg"
        img_lukasz.write_bytes(b"a" * 1000)
        img_dv44.write_bytes(b"b" * 1000)

        a1 = db.add_perfume(Perfume(name="Afnan 9PM", list_type="shop", image_local_path=str(img_dv44)), shop_id=dv44.id)
        a2 = db.add_perfume(Perfume(name="Dior Sauvage", list_type="shop"), shop_id=dv44.id)
        db.add_perfume(
            Perfume(name="Afnan 9PM", list_type="shop", image_local_path=str(img_lukasz)),
            shop_id=lukasz.id,
        )
        b2 = db.add_perfume(Perfume(name="PDM Layton", list_type="shop"), shop_id=lukasz.id)

        assert [p.rank_position for p in db.list_perfumes("shop", shop_id=dv44.id)] == [0, 1]
        assert [p.rank_position for p in db.list_perfumes("shop", shop_id=lukasz.id)] == [0, 1]

        # Reorder w dv44 nie zmienia rankingu w Łukasz Stragan
        db.reorder_perfumes([a2.id, a1.id], list_type="shop", shop_id=dv44.id)
        assert [p.name for p in db.list_perfumes("shop", shop_id=dv44.id)] == ["Dior Sauvage", "Afnan 9PM"]
        assert [p.name for p in db.list_perfumes("shop", shop_id=lukasz.id)] == ["Afnan 9PM", "PDM Layton"]

        # Przeniesienie pozycji między sklepami + reindeksowanie starego sklepu
        db.move_to_list(a2.id, "shop", target_shop_id=lukasz.id)
        assert [p.name for p in db.list_perfumes("shop", shop_id=dv44.id)] == ["Afnan 9PM"]
        assert [p.rank_position for p in db.list_perfumes("shop", shop_id=dv44.id)] == [0]
        assert [p.name for p in db.list_perfumes("shop", shop_id=lukasz.id)] == [
            "Afnan 9PM",
            "PDM Layton",
            "Dior Sauvage",
        ]

        # Zbiorcze przeniesienie ze sklepu na Listę Życzeń czyści shop_id i shop_name
        assert db.bulk_move_to_list([b2.id], "wishlist") == 1
        moved_wl = db.get_perfume(b2.id)
        assert moved_wl is not None and moved_wl.list_type == "wishlist"
        assert moved_wl.shop_id is None and moved_wl.shop_name == ""

        # Kopiowanie ze sklepu dv44 do innego profilu trafia do sklepu o tej samej nazwie (dv44)
        copied = db.copy_perfume_to_profile(a1.id, mama.id, target_list_type="shop")
        assert copied.shop_id == mama_dv44.id
        assert copied.shop_name == "dv44"

        # Profil statystyki: shops_count i shop_count
        active_prof = db.get_active_profile()
        assert active_prof.shops_count == 2
        assert active_prof.shop_count == 3

        # Usunięcie sklepu usuwa jego pozycje i osierocone zdjęcia, zostawiając drugi sklep i jego zdjęcia nietknięte
        deleted_cnt = db.delete_shop(lukasz.id)
        assert deleted_cnt == 2
        assert db.get_shop(lukasz.id) is None
        assert not img_lukasz.exists()
        assert img_dv44.exists()
        assert [p.name for p in db.list_perfumes("shop", shop_id=dv44.id)] == ["Afnan 9PM"]

        # Wyczyść ofertę sklepu zostawia sam sklep
        assert db.clear_shop(dv44.id) == 1
        assert db.get_shop(dv44.id) is not None
        assert db.get_shop(dv44.id).item_count == 0


def test_multishop_merge_filter_exports_and_backup_plan(tmp_path):
    with PerfumeDatabase(tmp_path / "exp.db") as db:
        dv44 = db.create_shop("dv44")
        notino = db.create_shop("Notino")
        assert dv44.id is not None and notino.id is not None

        p1 = db.add_perfume(
            Perfume(
                name="Lattafa Asad",
                list_type="shop",
                notes=PerfumeNotes(base=["Wanilia"]),
            ),
            shop_id=dv44.id,
        )
        p2 = db.add_perfume(
            Perfume(
                name="Lattafa Asad",
                list_type="shop",
                notes=PerfumeNotes(base=["Wanilia"]),
            ),
            shop_id=notino.id,
        )
        p3 = db.add_perfume(
            Perfume(
                name="Dior Sauvage",
                list_type="shop",
                notes=PerfumeNotes(top=["Bergamotka"]),
            ),
            shop_id=notino.id,
        )

        # Wyszukiwanie po nazwie sklepu (oraz wykluczenie -dv44)
        all_shop = db.list_perfumes("shop")
        assert [p.shop_name for p in filter_perfumes(all_shop, query="dv44 wanilia")] == ["dv44"]
        assert [p.shop_name for p in filter_perfumes(all_shop, query="wanilia -dv44")] == ["Notino"]

        # merge_worker_result chroni shop_id i shop_name z bazy przed starą kopią workera
        stale = Perfume(id=p1.id, name="Lattafa Asad", list_type="shop", shop_id=999, shop_name="stary")
        merged = merge_worker_result(stale, p1)
        assert merged.shop_id == dv44.id
        assert merged.shop_name == "dv44"

        # Eksport JSON / TXT / CSV / XLSX zawiera nazwę sklepu (i zachowuje układ kolumn XLSX!)
        raw_json = export_json(all_shop, template="full", profile_name="Mój profil")
        reimported = import_from_json(raw_json)
        assert [(p.name, p.shop_name) for p in reimported] == [
            ("Lattafa Asad", "dv44"),
            ("Lattafa Asad", "Notino"),
            ("Dior Sauvage", "Notino"),
        ]

        txt_rank = export_txt(all_shop, template="ranking")
        assert "Sklep: dv44" in txt_rank and "Sklep: Notino" in txt_rank
        txt_det = export_txt(all_shop, template="detailed")
        assert "Sklep: dv44" in txt_det

        csv_raw = export_csv(all_shop)
        assert ";Sklep" in csv_raw.splitlines()[0]
        assert ";dv44" in csv_raw and ";Notino" in csv_raw

        xlsx_path = save_export(all_shop, tmp_path / "multi_shop.xlsx", "xlsx")
        wb = load_workbook(str(xlsx_path))
        ws = wb.active
        assert ws["AG1"].value == "Sklep"
        assert ws["AG2"].value == "dv44"
        assert ws["AG3"].value == "Notino"
        assert ws["AG4"].value == "Notino"

        # plan_backup_import deduplikuje per sklep (ten sam perfum w innym sklepie NIE jest duplikatem!)
        plan = plan_backup_import(reimported, [], [], existing_shop=[p1], strategy="skip")
        assert plan.skipped == 1
        assert [(p.name, p.shop_name) for p in plan.to_add] == [
            ("Lattafa Asad", "Notino"),
            ("Dior Sauvage", "Notino"),
        ]
        assert p2.id is not None and p3.id is not None


def test_gui_multishop_workflow_dialogs_and_scoped_export():
    PySide6 = pytest.importorskip("PySide6")
    assert PySide6 is not None
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415
    from src.ui.shop_tab import (  # noqa: PLC0415
        ALL_SHOPS_ID,
        NEW_SHOP_SENTINEL,
        PasteShopOfferDialog,
        SaveToShopTargetDialog,
        ShopEditorDialog,
    )

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(":memory:")
    win = MainWindow(db=db)
    try:
        app.processEvents()

        # 1. Start z pustą listą sklepów
        assert win._shops_cache == []
        assert win._active_shop_id is None
        assert win._shop_tab.shop_combo.isEnabled() is False

        # 2. Utworzenie sklepu "dv44" przez ShopEditorDialog + zapis oferty
        ed = ShopEditorDialog([], parent=win)
        ed.name_edit.setText("dv44")
        ed.notes_edit.setText("Wykop, szkło 3 zł")
        ed._on_accept()
        assert ed.saved_name == "dv44"
        assert ed.saved_notes == "Wykop, szkło 3 zł"
        ed.close()

        win._on_create_shop("dv44", "Wykop, szkło 3 zł")
        app.processEvents()
        assert len(win._shops_cache) == 1
        dv44_id = win._shops_cache[0].id
        assert dv44_id is not None
        assert win._active_shop_id == dv44_id
        assert "Wykop, szkło 3 zł" in win._shop_tab._shop_notes_lbl.text()

        entries_dv44 = parse_perfume_list("1. Afnan 9PM\n2. Lattafa Asad")
        win._on_shop_paste_offer(entries_dv44, True, False, dv44_id, "")
        app.processEvents()
        assert win._shop_tab.shop_list.count() == 2

        # 3. PasteShopOfferDialog — utworzenie drugiego sklepu "notino" bez nadpisywania dv44
        paste_dlg = PasteShopOfferDialog(
            [],
            [],
            shops=win._shops_cache,
            active_shop_id=dv44_id,
            parent=win,
        )
        new_idx = paste_dlg._shop_target_combo.findData(NEW_SHOP_SENTINEL)
        paste_dlg._shop_target_combo.setCurrentIndex(new_idx)
        paste_dlg._new_shop_name_edit.setText("notino")
        paste_dlg._text_edit.setPlainText("1. Dior Sauvage\n2. Lattafa Asad\n3. PDM Layton")
        paste_dlg._recompute_preview()
        paste_dlg._on_save()
        assert paste_dlg.result_data is not None
        assert paste_dlg.result_data.target_shop_id == NEW_SHOP_SENTINEL
        assert paste_dlg.result_data.new_shop_name == "notino"
        assert paste_dlg.result_data.replace_existing is False
        res = paste_dlg.result_data
        paste_dlg.close()

        win._on_shop_paste_offer(res.entries, res.replace_existing, False, res.target_shop_id, res.new_shop_name)
        app.processEvents()
        assert len(win._shops_cache) == 2
        notino_shop = db.get_shop_by_name("notino")
        assert notino_shop is not None and notino_shop.id is not None
        assert win._active_shop_id == notino_shop.id
        assert win._shop_tab.shop_list.count() == 3
        assert len(win._shop_cache) == 5  # dv44 (2) + notino (3)
        assert "5" in win._nav_buttons_by_page[5].text()

        # 4. Widok "Wszystkie sklepy razem" (ALL_SHOPS_ID == -1) + filtrowanie po nazwie sklepu "dv44"
        win._on_shop_selected(ALL_SHOPS_ID)
        app.processEvents()
        assert win._active_shop_id == ALL_SHOPS_ID
        assert win._shop_tab.shop_list.count() == 5
        assert win._shop_tab.shop_list._delegate.show_shop_badges is True
        assert win._shop_tab.quick_add_edit.isEnabled() is False

        win._shop_tab.search_edit.setText("dv44")
        win._shop_tab.apply_filter()
        assert win._shop_tab.shop_list.count() == 2
        win._shop_tab.shop_list.setCurrentRow(0)
        app.processEvents()
        assert "dv44" in win._shop_tab.detail_panel._specs_extra_label.text()
        win._shop_tab.clear_all_filters()

        # 5. Zmiana nazwy sklepu "notino" -> "stragan_b" i przeniesienie pozycji między sklepami
        win._on_edit_shop(notino_shop.id, "stragan_b", "Nowa notatka")
        app.processEvents()
        assert db.get_shop(notino_shop.id).name == "stragan_b"

        first_dv44 = db.list_perfumes("shop", shop_id=dv44_id)[0]
        win._on_move_to_shop(first_dv44, notino_shop.id)
        app.processEvents()
        assert len(db.list_perfumes("shop", shop_id=dv44_id)) == 1
        assert len(db.list_perfumes("shop", shop_id=notino_shop.id)) == 4

        # 6. ExportTab: eksport pojedynczego sklepu vs wszystkich sklepów
        win._switch_page(3)
        exp = win._export_tab
        exp.set_json_export_options(ALL_JSON_EXPORT_FIELDS, omit_empty=False)
        exp.set_selected_scopes(["shop"])
        exp.set_selected_shop_filter(dv44_id)
        app.processEvents()
        assert exp._scope_slug() == "sklep_dv44"
        exported_dv44 = json.loads(exp._last_full_text)
        assert exported_dv44["count"] == 1
        assert exported_dv44["perfumes"][0]["shop_name"] == "dv44"

        exp.set_selected_shop_filter(None)
        app.processEvents()
        assert exp._scope_slug() == "sklep"
        assert json.loads(exp._last_full_text)["count"] == 5

        # 7. SaveToShopTargetDialog (wysyłka z Filtra Duplikatów)
        save_dlg = SaveToShopTargetDialog(win._shops_cache, active_shop_id=dv44_id, item_count=2, parent=win)
        assert save_dlg.shop_combo.currentData() == dv44_id
        save_dlg.chk_replace.setChecked(False)
        save_dlg._on_accept()
        assert save_dlg.selected_shop_id == dv44_id
        assert save_dlg.replace_existing is False
        save_dlg.close()

        # 8. BulkImportTab: dodanie pozycji do nowego sklepu "kolega"
        win._switch_page(1)
        bulk = win._bulk_tab
        idx_shop = bulk._target_combo.findData("shop")
        bulk._target_combo.setCurrentIndex(idx_shop)
        bulk._shop_combo.setCurrentIndex(bulk._shop_combo.findData(NEW_SHOP_SENTINEL))
        bulk._new_shop_edit.setText("kolega")
        bulk._input_edit.setPlainText("1. Creed Aventus")
        bulk.refresh_preview()
        bulk._on_import_clicked()
        app.processEvents()
        kolega = db.get_shop_by_name("kolega")
        assert kolega is not None
        assert kolega.item_count == 1
        assert win._pages.currentIndex() == 5
        assert win._active_shop_id == kolega.id

        # 9. Usunięcie sklepu "stragan_b" nie narusza dv44 ani kolega
        win._on_delete_shop(notino_shop.id)
        app.processEvents()
        assert db.get_shop(notino_shop.id) is None
        assert db.get_shop(dv44_id).item_count == 1
        assert db.get_shop(kolega.id).item_count == 1
    finally:
        win.close()
        app.processEvents()


def test_copy_between_shops_wishlist_and_collection_db_and_gui() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(":memory:")
    shop_a = db.create_shop("dv44")
    shop_b = db.create_shop("stragan_x")
    assert shop_a.id is not None and shop_b.id is not None

    # 1. Warstwa bazy: copy_perfume_to_list i bulk_copy_to_list zachowują oryginały i metadane
    p_shop = db.add_perfume(
        Perfume(
            name="Nishane Hacivat",
            brand="Nishane",
            list_type="shop",
            user_notes="Świeży ananas i mech",
            user_rating=8.5,
            fragrantica_url="https://www.fragrantica.pl/perfumy/Nishane/Hacivat-44174.html",
            metrics=PerformanceMetrics(fragrantica_rating=4.35, parfumo_longevity=8.8),
        ),
        shop_id=shop_a.id,
    )
    p_owned = db.add_perfume(Perfume(name="Dior Homme Intense", list_type="owned", user_rating=9.2))
    p_wish = db.add_perfume(Perfume(name="Xerjoff Naxos", list_type="wishlist", user_notes="Do testów"))

    # Kopiowanie ze sklepu A -> Lista Życzeń, Kolekcja oraz Sklep B (oryginał w Sklepie A zostaje!)
    c_wl = db.copy_perfume_to_list(int(p_shop.id), "wishlist")
    c_own = db.copy_perfume_to_list(int(p_shop.id), "owned")
    c_sb = db.copy_perfume_to_list(int(p_shop.id), "shop", target_shop_id=shop_b.id)
    assert c_wl is not None and c_wl.id != p_shop.id and c_wl.list_type == "wishlist"
    assert c_own is not None and c_own.id != p_shop.id and c_own.list_type == "owned"
    assert c_sb is not None and c_sb.id != p_shop.id and c_sb.shop_id == shop_b.id and c_sb.shop_name == "stragan_x"
    assert c_wl.user_notes == "Świeży ananas i mech"
    assert c_own.metrics.parfumo_longevity == pytest.approx(8.8)
    assert len(db.list_perfumes("shop", shop_id=shop_a.id)) == 1  # oryginał nietknięty!

    # Kopiowanie do tego samego koszyka jest no-op
    assert db.copy_perfume_to_list(int(p_shop.id), "shop", target_shop_id=shop_a.id) is None
    assert db.copy_perfume_to_list(int(p_owned.id), "owned") is None

    # Masowe kopiowanie z Kolekcji i Listy Życzeń do Sklepu B
    bulk_copied = db.bulk_copy_to_list([int(p_owned.id), int(p_wish.id)], "shop", target_shop_id=shop_b.id)
    assert len(bulk_copied) == 2
    assert len(db.list_perfumes("shop", shop_id=shop_b.id)) == 3
    assert len(db.list_perfumes("owned")) == 2
    assert len(db.list_perfumes("wishlist")) == 2

    # 2. Warstwa GUI MainWindow: ze sklepu TYLKO kopiuje + łatwe kopiowanie pomiędzy wszystkimi miejscami
    db_gui = PerfumeDatabase(":memory:")
    sa = db_gui.create_shop("dv44")
    sb = db_gui.create_shop("notino_promo")
    assert sa.id is not None and sb.id is not None

    s1 = db_gui.add_perfume(Perfume(name="Amouage Reflection Man", list_type="shop"), shop_id=sa.id)
    s2 = db_gui.add_perfume(Perfume(name="Creed Green Irish Tweed", list_type="shop"), shop_id=sa.id)
    o1 = db_gui.add_perfume(Perfume(name="Tom Ford Oud Wood", list_type="owned"))
    w1 = db_gui.add_perfume(Perfume(name="Parfums de Marly Herod", list_type="wishlist"))

    win = MainWindow(db=db_gui)
    try:
        app.processEvents()

        # Kliknięcie przycisków w DetailPanel sklepu KOPIUJE (nie przenosi!) na Życzenia i do Kolekcji
        win._switch_page(5)
        win._on_shop_selected(sa.id)
        win._shop_tab.shop_list.select_by_id(s1.id)
        app.processEvents()
        assert "Kopiuj" in win._shop_tab.detail_panel._btn_move_list.text()

        win._shop_tab.detail_panel._btn_move_list.click()  # Kopiuj na Życzenia
        win._shop_tab.detail_panel._btn_move_to_owned.click()  # Kopiuj do Kolekcji
        app.processEvents()
        assert len(db_gui.list_perfumes("shop", shop_id=sa.id)) == 2  # oba zostały w sklepie!
        assert len(win._wishlist_cache) == 2
        assert len(win._owned_cache) == 2

        # Kopiowanie ze Sklepu A -> Sklep B (pojedynczo)
        copied_sb = win._on_copy_to_target(s2, "shop", sb.id)
        assert copied_sb is not None and copied_sb.shop_id == sb.id
        assert len(db_gui.list_perfumes("shop", shop_id=sa.id)) == 2
        assert len(db_gui.list_perfumes("shop", shop_id=sb.id)) == 1

        # Kopiowanie z Kolekcji -> Sklep B i Lista Życzeń (Kolekcja pozostaje nietknięta!)
        win._on_copy_to_target(o1, "shop", sb.id)
        win._on_copy_to_target(o1, "wishlist", None)
        assert len(win._owned_cache) == 2
        assert len(db_gui.list_perfumes("shop", shop_id=sb.id)) == 2
        assert len(win._wishlist_cache) == 3

        # Kopiowanie z Listy Życzeń -> Sklep A i Kolekcja (Lista Życzeń pozostaje nietknięta!)
        win._on_copy_to_target(w1, "shop", sa.id)
        win._on_copy_to_target(w1, "owned", None)
        assert len(win._wishlist_cache) == 3
        assert len(db_gui.list_perfumes("shop", shop_id=sa.id)) == 3
        assert len(win._owned_cache) == 3

        # Masowe wysłanie ze sklepu do Kolekcji przez _on_batch_move również KOPIUJE (nie usuwa ze sklepu!)
        # i proponuje pominięcie duplikatów (s1 i w1 już są w Kolekcji -> kopiuje wyłącznie brakujące s2)
        from PySide6.QtWidgets import QMessageBox  # noqa: PLC0415

        orig_question = QMessageBox.question
        QMessageBox.question = staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Yes)  # type: ignore[method-assign]
        try:
            win._on_shop_selected(sa.id)
            win._shop_tab.shop_list.selectAll()
            app.processEvents()
            win._on_batch_move("shop", target_override="owned")
            app.processEvents()
        finally:
            QMessageBox.question = orig_question  # type: ignore[method-assign]
        # Sklep A dalej ma wszystkie 3 pozycje, a Kolekcja zyskała brakujące s2 (3 -> 4)!
        assert len(db_gui.list_perfumes("shop", shop_id=sa.id)) == 3
        assert len(win._owned_cache) == 4

        # Menu „📋 Kopiuj do... ▾” w DetailPanel i BatchActionBar wszystkich 3 zakładek zawiera oba sklepy
        win._switch_page(0)
        win._collection_list.select_by_id(o1.id)
        app.processEvents()
        owned_copy_labels = [a.text() for a in win._detail_panel._copy_to_menu.actions() if not a.isSeparator()]
        assert any("Życzeń" in lbl for lbl in owned_copy_labels)
        assert any("dv44" in lbl for lbl in owned_copy_labels)
        assert any("notino_promo" in lbl for lbl in owned_copy_labels)

        batch_owned_labels = [
            a.text() for a in win._collection_tab.batch_bar._copy_to_menu.actions() if not a.isSeparator()
        ]
        assert any("dv44" in lbl for lbl in batch_owned_labels)
        assert any("notino_promo" in lbl for lbl in batch_owned_labels)
    finally:
        win.close()
        app.processEvents()
