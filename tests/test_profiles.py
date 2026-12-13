"""Testy systemu profili domowników: PIN PBKDF2, izolacja SQLite, migracja bazy, obrazy i eksport."""

from __future__ import annotations

import json
import sqlite3

import pytest

from src.database import PerfumeDatabase
from src.exporter import export_json, export_markdown
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.profiles import (
    hash_pin,
    sanitize_profile_slug,
    validate_avatar_color,
    validate_profile_name,
    verify_pin,
)


def test_pin_hashing_and_verification():
    assert hash_pin("") == ""
    assert verify_pin("", "") is True
    assert verify_pin("cokolwiek", "") is True

    h1 = hash_pin("1234")
    h2 = hash_pin("1234")
    assert h1.startswith("pbkdf2_sha256$")
    assert h1 != h2  # unikalna losowa sól dla każdego wywołania
    assert verify_pin("1234", h1) is True
    assert verify_pin("1234", h2) is True
    assert verify_pin("0000", h1) is False
    assert verify_pin("", h1) is False
    assert verify_pin("1234", "invalid$hash") is False
    assert verify_pin("1234", "md5$10$aa$bb") is False


def test_profile_validation_and_slug():
    assert validate_profile_name("  Mama   Kasia  ") == "Mama Kasia"
    with pytest.raises(ValueError):
        validate_profile_name("   ")
    with pytest.raises(ValueError):
        validate_profile_name("A" * 33)
    with pytest.raises(ValueError):
        validate_profile_name("Mama\x00Admin")

    assert validate_avatar_color("#f472b6") == "#F472B6"
    assert validate_avatar_color("not-a-color") == "#E5B55C"

    assert sanitize_profile_slug("Żaneta (Mama)") == "zaneta_mama"
    assert sanitize_profile_slug("Łukasz — Profil #1") == "lukasz_profil_1"
    assert sanitize_profile_slug("!!!") == "profil"


def test_profile_crud_polish_uniqueness_and_last_profile_guard(tmp_path):
    with PerfumeDatabase(tmp_path / "profiles.db") as db:
        profiles = db.list_profiles()
        assert len(profiles) == 1
        default_prof = profiles[0]
        assert default_prof.id == 1
        assert default_prof.name == "Mój profil"

        # Nie można usunąć ostatniego profilu
        with pytest.raises(ValueError):
            db.delete_profile(default_prof.id)

        mama = db.create_profile(
            "Mama",
            avatar_icon="🌸",
            avatar_color="#F472B6",
            theme="light",
            pin="2580",
            pin_hint="Urodziny",
        )
        assert mama.id is not None
        assert mama.has_pin is True
        assert mama.pin_hint == "Urodziny"
        assert mama.theme == "light"
        assert db.verify_profile_pin(mama.id, "2580") is True
        assert db.verify_profile_pin(mama.id, "1111") is False

        # Duplikat nazwy bez względu na wielkość liter i polskie znaki
        db.create_profile("Łukasz")
        with pytest.raises(ValueError):
            db.create_profile("łukasz")
        with pytest.raises(ValueError):
            db.create_profile("MAMA")

        # Edycja PIN-u i usunięcie PIN-u
        updated_mama = db.update_profile(mama.id, name="Mama Ania", new_pin="9999", pin_hint="Nowa podpowiedź")
        assert updated_mama.name == "Mama Ania"
        assert updated_mama.has_pin is True
        assert db.verify_profile_pin(mama.id, "2580") is False
        assert db.verify_profile_pin(mama.id, "9999") is True

        unlocked_mama = db.update_profile(mama.id, clear_pin=True)
        assert unlocked_mama.has_pin is False
        assert unlocked_mama.pin_hint == ""
        assert db.verify_profile_pin(mama.id, "") is True


def test_complete_data_isolation_between_profiles(tmp_path):
    with PerfumeDatabase(tmp_path / "iso.db") as db:
        p_owner = db.get_active_profile()
        assert p_owner.id is not None
        mama = db.create_profile("Mama", avatar_icon="🌸", theme="light")
        assert mama.id is not None

        # Profil 1 dodaje perfumy
        k1 = db.add_perfume(Perfume(name="Lattafa Asad", user_notes="Mój ulubiony", user_rating=9.0))
        db.add_perfume(Perfume(name="Dior Sauvage"))
        kw = db.add_perfume(Perfume(name="PDM Layton", list_type="wishlist"))

        # Przełączamy na profil Mamy
        db.set_active_profile(mama.id)
        assert db.list_perfumes("owned") == []
        assert db.list_perfumes("wishlist") == []
        assert db.get_perfume(k1.id) is None  # pełna izolacja odczytu

        # Próba modyfikacji lub usunięcia perfuma z profilu 1 będąc na profilu Mamy nic nie psuje
        db.update_user_fields(k1.id, user_notes="HACK")
        db.delete_perfume(k1.id)

        m1 = db.add_perfume(Perfume(name="Chanel Coco Mademoiselle", user_notes="Na wyjścia", user_rating=9.5))
        m2 = db.add_perfume(Perfume(name="YSL Libre"))
        assert [p.rank_position for p in db.list_perfumes("owned")] == [0, 1]

        # Zmiana kolejności u Mamy nie wpływa na ranking profilu 1
        db.reorder_perfumes([m2.id, m1.id], list_type="owned")
        assert [p.name for p in db.list_perfumes("owned")] == ["YSL Libre", "Chanel Coco Mademoiselle"]

        # Wracamy do profilu 1 — dane nietknięte
        db.set_active_profile(p_owner.id)
        owned_1 = db.list_perfumes("owned")
        assert [p.name for p in owned_1] == ["Lattafa Asad", "Dior Sauvage"]
        assert owned_1[0].user_notes == "Mój ulubiony"
        assert [p.name for p in db.list_perfumes("wishlist")] == ["PDM Layton"]
        assert db.get_perfume(kw.id) is not None

        # Liczniki w list_profiles()
        by_name = {pr.name: pr for pr in db.list_profiles()}
        assert by_name["Mój profil"].owned_count == 2
        assert by_name["Mój profil"].wishlist_count == 1
        assert by_name["Mama"].owned_count == 2
        assert by_name["Mama"].wishlist_count == 0


def test_shared_bottle_images_survive_other_profile_deletion(tmp_path):
    with PerfumeDatabase(tmp_path / "images_iso.db") as db:
        shared_img = db.images_dir / "bottle_shared001.jpg"
        mama_only_img = db.images_dir / "bottle_mamaonly002.jpg"
        shared_img.write_bytes(b"a" * 1200)
        mama_only_img.write_bytes(b"b" * 1200)

        db.add_perfume(Perfume(name="Khamrah", image_local_path=str(shared_img)))

        mama = db.create_profile("Mama")
        assert mama.id is not None
        db.set_active_profile(mama.id)
        db.add_perfume(Perfume(name="Khamrah", image_local_path=str(shared_img)))
        db.add_perfume(Perfume(name="La Vie Est Belle", image_local_path=str(mama_only_img)))

        # Usunięcie profilu Mamy usuwa jej prywatne zdjęcie, ale ZACHOWUJE wspólne zdjęcie profilu 1!
        db.delete_profile(mama.id)
        assert shared_img.exists()
        assert not mama_only_img.exists()


def test_copy_perfume_to_other_profile_strips_private_user_data(tmp_path):
    with PerfumeDatabase(tmp_path / "copy.db") as db:
        mama = db.create_profile("Mama")
        assert mama.id is not None

        src = db.add_perfume(
            Perfume(
                name="Lattafa Khamrah",
                brand="Lattafa Perfumes",
                tier="S",
                user_notes="Prywatna notatka",
                user_rating=9.2,
                volume="100ml",
                item_kind="Flakon",
                user_tags=["Zima", "Signature"],
                fragrantica_url="https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Khamrah-75805.html",
                accords=[Accord("słodki", 100.0, "#f59e0b")],
                notes=PerfumeNotes(top=["Cynamon"], middle=["Daktyle"], base=["Wanilia"]),
                metrics=PerformanceMetrics(fragrantica_rating=4.42, parfumo_longevity=8.8),
                enrichment_status="done",
                enrichment_sources=["Fragrantica.pl"],
            )
        )

        copied = db.copy_perfume_to_profile(src.id, mama.id, target_list_type="wishlist")
        assert copied.id != src.id
        assert copied.profile_id == mama.id
        assert copied.list_type == "wishlist"
        # Metadane zachowane
        assert copied.brand == "Lattafa Perfumes"
        assert copied.fragrantica_url == src.fragrantica_url
        assert copied.accords[0].name == "słodki"
        assert copied.notes.base == ["Wanilia"]
        assert copied.metrics.fragrantica_rating == 4.42
        # Prywatne pola użytkownika wyczyszczone
        assert copied.user_notes == ""
        assert copied.user_rating == 0.0
        assert copied.tier == ""
        assert copied.volume == ""
        assert copied.item_kind == ""
        assert copied.user_tags == []

        mama_wl = db.list_perfumes("wishlist", profile_id=mama.id)
        assert len(mama_wl) == 1
        assert mama_wl[0].name == "Lattafa Khamrah"


def test_legacy_database_migration_creates_backup_and_preserves_data(tmp_path):
    legacy_db_path = tmp_path / "legacy_moje_perfumy.db"
    # Tworzymy starą bazę (bez tabeli profiles i bez kolumny profile_id)
    con = sqlite3.connect(str(legacy_db_path))
    with con:
        con.execute(
            """
            CREATE TABLE perfumes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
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
        con.execute("CREATE INDEX idx_perfumes_list_rank ON perfumes(list_type, rank_position)")
        con.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT INTO app_settings (key, value) VALUES ('theme', 'light')")
        con.execute(
            "INSERT INTO perfumes (name, list_type, rank_position, user_notes) VALUES ('Legacy One', 'owned', 0, 'Zachowane!')"
        )
        con.execute(
            "INSERT INTO perfumes (name, list_type, rank_position) VALUES ('Legacy Wish', 'wishlist', 0)"
        )
    con.close()

    with PerfumeDatabase(legacy_db_path) as db:
        backup_file = tmp_path / "legacy_moje_perfumy.db.pre_profiles.bak"
        assert backup_file.exists()

        prof = db.get_active_profile()
        assert prof.id == 1
        assert prof.theme == "light"  # odziedziczony motyw ze starej bazy!
        assert prof.owned_count == 1
        assert prof.wishlist_count == 1

        owned = db.list_perfumes("owned")
        assert len(owned) == 1
        assert owned[0].name == "Legacy One"
        assert owned[0].user_notes == "Zachowane!"
        assert owned[0].profile_id == 1


def test_export_includes_profile_metadata_when_provided():
    items = [Perfume(name="Chanel No 5", brand="Chanel")]
    js = json.loads(export_json(items, template="full", profile_name="Mama"))
    assert js["profile"] == "Mama"
    assert js["count"] == 1

    md = export_markdown(items, profile_name="Mama")
    assert md.startswith("# Moje Perfumy — Ranking i Kolekcja (Mama)")


def test_gui_profile_switching_theme_flush_and_dialogs():
    import os  # noqa: PLC0415

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QDialog  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415
    from src.ui.profile_dialogs import PinPromptDialog, ProfileEditorDialog, ProfilePickerDialog  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="Lattafa Asad", user_notes="Notatka Kuby"))
    mama = db.create_profile("Mama", avatar_icon="🌸", avatar_color="#F472B6", theme="light", pin="4321", pin_hint="Kod")
    assert mama.id is not None
    db.add_perfume(Perfume(name="Chanel No 5"), profile_id=mama.id)

    win = MainWindow(db=db)
    try:
        assert win._current_profile.id == 1
        assert win._theme_mode == "dark"
        assert win._collection_list.count() == 1

        # Niezapisana edycja notatki musi zostać automatycznie zapisana (flush) przed zmianą profilu
        win._collection_list.select_by_id(p1.id)
        app.processEvents()
        win._detail_panel._notes_edit.setPlainText("Zapisane przy przełączeniu!")

        assert win._switch_profile(mama.id, require_pin=False) is True
        app.processEvents()

        # Sprawdzamy, że notatka profilu 1 przetrwała
        reloaded_p1 = db.get_perfume(p1.id, profile_id=1)
        assert reloaded_p1 is not None
        assert reloaded_p1.user_notes == "Zapisane przy przełączeniu!"

        # Sprawdzamy stan UI dla profilu Mamy
        assert win._current_profile.id == mama.id
        assert win._theme_mode == "light"
        assert "Mama" in win.windowTitle()
        assert win._collection_list.count() == 1
        assert win._collection_list.current_perfume().name == "Chanel No 5"

        # Zakładki Statystyki i Eksport wyświetlają aktywny profil
        win._switch_page(3)
        assert "Mama" in win._export_tab._profile_banner.text()
        win._switch_page(4)
        assert "Mama" in win._stats_tab._title_lbl.text()

        # Wynik workera ze starego profilu NIE zanieczyszcza UI Mamy
        stale_worker_copy = Perfume(
            id=p1.id,
            profile_id=1,
            name="Lattafa Asad",
            brand="Lattafa Perfumes",
            enrichment_status="done",
            enrichment_sources=["Fragrantica.pl"],
        )
        win._on_worker_finished(
            stale_worker_copy,
            True,
            "OK",
            {"profile_id": 1, "fetched_sources": {"Fragrantica.pl"}},
        )
        assert win._collection_list.count() == 1
        assert win._owned_cache[0].name == "Chanel No 5"
        assert db.get_perfume(p1.id, profile_id=1).brand == "Lattafa Perfumes"

        # Test okien dialogowych PIN, Editor i Picker
        pin_dlg = PinPromptDialog(mama, lambda cand: db.verify_profile_pin(mama.id, cand), parent=win)
        pin_dlg._pin_edit.setText("0000")
        pin_dlg._on_submit()
        assert pin_dlg.result() != QDialog.DialogCode.Accepted
        assert not pin_dlg._err_lbl.isHidden()

        pin_dlg._pin_edit.setText("4321")
        pin_dlg._on_submit()
        assert pin_dlg.result() == QDialog.DialogCode.Accepted

        ed_dlg = ProfileEditorDialog(db, profile=None, parent=win)
        ed_dlg._name_edit.setText("Tata")
        ed_dlg._on_save()
        assert ed_dlg.result() == QDialog.DialogCode.Accepted
        assert ed_dlg.saved_profile is not None
        assert ed_dlg.saved_profile.name == "Tata"

        picker = ProfilePickerDialog(db, mode="switch", current_profile_id=mama.id, parent=win)
        picker.reject()
        assert picker.selected_profile is None
    finally:
        win.close()
        app.processEvents()
