"""Testy regresyjne dla 7 ulepszeń UX i QoL z implementation_plan.md (qol v7)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import QApplication, QMessageBox

from src.collection_filter import filter_perfumes
from src.database import PerfumeDatabase
from src.exporter import ALL_JSON_EXPORT_FIELDS, XLSX_COLUMNS
from src.models import (
    NOTE_ENTRY_TYPES,
    PerformanceMetrics,
    Perfume,
    PerfumeNoteEntry,
)
from src.name_cleaner import clean_perfume_line
from src.pricing import is_perfumehub_deal
from src.shopping_cart import build_cart_summary, format_order_text
from src.ui.compare_perfumes_dialog import _price_str
from src.ui.diagnostics_dialog import DiagnosticsDialog
from src.ui.main_window import MainWindow
from src.ui.shopping_cart_dialog import ShoppingCartDialog
from src.ui.widgets.notes_timeline import EditNoteEntryDialog, PerfumeNotesDialog, PerfumeNotesTimelineWidget
from src.ui.widgets.perfume_list import PERFUME_DATA_ROLE
from src.ui.widgets.wear_calendar import WearCalendarHeatmap


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_p1_price_flow_and_perfumehub_deals_consistency(tmp_path):
    entry = clean_perfume_line("1. Lattafa Asad (2ml) - 12 zł")
    assert entry is not None and entry.extracted_price
    built = MainWindow._build_perfume_from_cleaned(entry, "shop")
    assert built.price == entry.extracted_price

    # Flakon 100 ml za 250 zł przy PH 1ml=10zł (1000/100ml) i najlepszy flakon=250/100ml nie jest okazją
    overpriced_bottle = Perfume(
        name="Bottle A",
        volume="100ml",
        price="250 zł",
        metrics=PerformanceMetrics(
            perfumehub_price_pln=10.0,
            perfumehub_volume_ml=1.0,
            perfumehub_price_per_100ml=1000.0,
            perfumehub_best_per_100ml=250.0,
        ),
    )
    assert is_perfumehub_deal(overpriced_bottle) is False

    # Fallback z perfumehub_price_pln / perfumehub_volume_ml
    fallback_deal = Perfume(
        name="Bottle B",
        volume="100ml",
        price="180 zł",
        metrics=PerformanceMetrics(perfumehub_price_pln=200.0, perfumehub_volume_ml=100.0),
    )
    assert is_perfumehub_deal(fallback_deal) is True

    # ComparePerfumesDialog wyświetla własną stawkę zł / 100 ml oraz referencję PH
    own_cmp = Perfume(
        name="Cmp A",
        volume="50ml",
        price="200 zł",
        metrics=PerformanceMetrics(perfumehub_price_per_100ml=600.0),
    )
    rendered = _price_str(own_cmp)
    assert "400 zł / 100 ml" in rendered
    assert "PH: 600 zł / 100 ml" in rendered

    # Edycja ceny w PerfumeDetailPanel trafia do bazy
    db = PerfumeDatabase(tmp_path / "p1.db")
    p = db.add_perfume(Perfume(name="Dior Homme", volume="100ml", list_type="owned"))
    win = MainWindow(db=db)
    try:
        win._detail_panel.set_perfume(p)
        win._detail_panel._price_edit.setText("349 zł")
        win._detail_panel.flush_pending_edits()
        qapp_inst = QApplication.instance()
        if qapp_inst:
            qapp_inst.processEvents()
        reloaded = db.get_perfume(p.id)
        assert reloaded is not None and reloaded.price == "349 zł"
    finally:
        win.close()


def test_p2_batch_selection_preserved_undo_and_diagnostics_toggle(tmp_path):
    db = PerfumeDatabase(tmp_path / "p2.db")
    p1 = db.add_perfume(Perfume(name="One", list_type="owned", tier="C"))
    p2 = db.add_perfume(Perfume(name="Two", list_type="owned", tier="C"))
    p3 = db.add_perfume(Perfume(name="Three", list_type="owned", tier="B"))
    shop = db.create_shop("TestShop", notes="wysyłka 15 zł")
    db.add_perfume(Perfume(name="ShopOffer", list_type="shop", shop_id=shop.id), shop_id=shop.id)

    win = MainWindow(db=db)
    try:
        win._reload_all()
        cl = win._collection_tab.collection_list
        cl.select_all_visible() if hasattr(cl, "select_all_visible") else None
        for row in range(2):
            cl.item(row).setSelected(True)
        # Edycja zbiorcza zachowuje zaznaczenie obu pozycji i zapisuje undo
        win._on_batch_update("owned", tier="S")
        selected_after = [p.id for p in cl.selected_perfumes()]
        assert set(selected_after) == {p1.id, p2.id}
        assert db.get_perfume(p1.id).tier == "S"
        assert db.get_perfume(p2.id).tier == "S"
        # Cofnij edycję zbiorczą
        win._undo_last_action()
        assert db.get_perfume(p1.id).tier == "C"
        assert db.get_perfume(p2.id).tier == "C"

        # Stale delete toast przywraca dokładnie usunięty wpis mimo późniejszego przeniesienia innego
        win._undo.pre_sort_wishlist_order = [999]
        win._on_delete_requested(db.get_perfume(p1.id))
        assert win._undo.pre_sort_wishlist_order == [999]  # usuwanie z owned nie czyści undo wishlisty
        delete_entry = win._undo_stack[-1]
        win._on_move_to_target_list(db.get_perfume(p3.id), "wishlist")
        assert db.get_perfume(p3.id).list_type == "wishlist"
        win._undo_specific_entry(delete_entry)
        assert any(p.name == "One" for p in db.list_perfumes("owned"))
        assert db.get_perfume(p3.id).list_type == "wishlist"  # późniejszy move pozostał nienaruszony

        # Cofnij usunięcie sklepu (odtwarza nazwę, notatki i pozycje)
        win._on_delete_shop(shop.id)
        assert db.get_shop_by_name("TestShop") is None
        win._undo_last_action()
        restored_shop = db.get_shop_by_name("TestShop")
        assert restored_shop is not None and restored_shop.notes == "wysyłka 15 zł"
        assert any(p.name == "ShopOffer" for p in db.list_perfumes("shop", shop_id=restored_shop.id))

        # Checkbox confirm_single_delete w DiagnosticsDialog zapisuje ustawienie
        dlg = DiagnosticsDialog(
            db_path=tmp_path / "p2.db",
            active_profile=db.get_active_profile(),
            profiles_count=1,
            owned_count=2,
            wishlist_count=1,
            circuit_blocks={},
            db=db,
            parent=win,
        )
        dlg._chk_confirm_delete.setChecked(True)
        assert db.get_setting("confirm_single_delete", "0") == "1"
        dlg._chk_confirm_delete.setChecked(False)
        assert db.get_setting("confirm_single_delete", "0") == "0"
        dlg.close()
    finally:
        win.close()


def test_p3_tag_filter_dynamic_kind_and_filtered_view_sorting(tmp_path):
    db = PerfumeDatabase(tmp_path / "p3.db")
    db.add_perfume(
        Perfume(
            name="Cheap",
            list_type="owned",
            rank_position=0,
            volume="100ml",
            price="100 zł",
            item_kind="Ekstrakt-Test",
            user_tags=["Biuro"],
        )
    )
    db.add_perfume(
        Perfume(
            name="Pricey",
            list_type="owned",
            rank_position=1,
            volume="100ml",
            price="500 zł",
            item_kind="Ekstrakt-Test",
            user_tags=["Biuro"],
        )
    )
    db.add_perfume(Perfume(name="Other", list_type="owned", rank_position=2, user_tags=["Wieczór"]))
    db.add_perfume(Perfume(name="WL1", list_type="wishlist", user_tags=["Prezent"], volume="50ml", price="250 zł"))
    db.add_perfume(Perfume(name="WL2", list_type="wishlist", user_tags=["Prezent"], volume="100ml", price="200 zł"))

    assert [p.name for p in filter_perfumes(db.list_perfumes("owned"), tag_f="biuro")] == ["Cheap", "Pricey"]

    win = MainWindow(db=db)
    try:
        win._reload_all()
        ct = win._collection_tab
        assert ct.kind_filter.findData("Ekstrakt-Test") >= 0
        assert ct.tag_filter.findData("Biuro") >= 0

        emitted: list[str] = []
        ct.autoSortRequested.connect(emitted.append)
        ct.tag_filter.setCurrentIndex(ct.tag_filter.findData("Biuro"))
        assert ct._sort_combo.isEnabled() is True
        ct._sort_combo.setCurrentIndex(ct._sort_combo.findData("price_100_desc"))
        assert emitted == []  # nie uruchamia trwałego nadpisania rankingu
        shown_names = [
            ct.collection_list.item(i).data(PERFUME_DATA_ROLE).name for i in range(ct.collection_list.count())
        ]
        assert shown_names == ["Pricey", "Cheap"]
        assert [p.name for p in db.list_perfumes("owned")] == ["Cheap", "Pricey", "Other"]

        # Lista Życzeń ma filtry i tymczasowe sortowanie widoku
        wt = win._wishlist_tab
        wt._wl_tag_filter.setCurrentIndex(wt._wl_tag_filter.findData("Prezent"))
        wt._wl_sort_combo.setCurrentIndex(wt._wl_sort_combo.findData("price_100_asc"))
        wl_names = [wt.wishlist_list.item(i).data(PERFUME_DATA_ROLE).name for i in range(wt.wishlist_list.count())]
        assert wl_names == ["WL2", "WL1"]
    finally:
        win.close()


def test_p4_arena_blind_safety_and_edit_metadata_preservation(tmp_path):
    db = PerfumeDatabase(tmp_path / "p4.db")
    p1 = db.add_perfume(Perfume(name="Secret Alpha", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Secret Beta", list_type="owned"))
    p3 = db.add_perfume(Perfume(name="Secret Gamma", list_type="owned"))
    db.add_perfume_note(p1.id, "Dawna notatka zdradzająca Alpha", entry_type="note")

    win = MainWindow(db=db)
    try:
        win._reload_all()
        arena = win._ranking_tab
        arena.refresh()
        arena.load_custom_group([p1.id, p2.id, p3.id])
        arena._chk_blind.setChecked(True)
        arena._save_as_active_session()

        # Baner i Historia nie zdradzają nazw perfum dla ślepego testu
        assert "Secret Alpha" not in arena._active_sessions_combo.itemText(0)
        assert "Ślepy test" in arena._active_sessions_combo.itemText(0)
        comp_txt = arena.history_table.item(0, 3).text()
        assert "Secret Alpha" not in comp_txt and "Zapach [A]" in comp_txt

        # Dialog notatek w trybie ślepym nie pokazuje wcześniejszych notatek spoza sesji
        dlg_notes = PerfumeNotesDialog(
            db, p1.id, "Zapach A (Ślepy test)", session_id=arena._editing_session_id, blind_mode=True
        )
        assert dlg_notes.timeline._entries == []
        dlg_notes.close()

        # Przycisk „Tylko 1. miejsce” ustawia miejsca i po zapisie resetuje automatyczne remisy + zapisuje mode="manual"
        arena._on_card_place_picked(0, 1)
        arena._apply_winner_only_places()
        assert arena._chk_allow_ties.isChecked() is True
        arena._submit_completed_session()
        assert arena._chk_allow_ties.isChecked() is False
        sessions = db.list_ranking_sessions()
        assert sessions[0].mode == "manual"
        orig_completed_at = sessions[0].completed_at

        # Jeśli zapis do DB zwróci błąd, _chk_blind pozostaje zaznaczone
        arena.load_custom_group([p1.id, p2.id])
        arena._chk_blind.setChecked(True)
        arena._on_card_place_picked(0, 1)
        arena._on_card_place_picked(1, 2)
        with (
            patch.object(db, "create_ranking_session", side_effect=ValueError("db fail")),
            patch("src.ui.ranking_arena_tab.show_plain_message"),
        ):
            arena._submit_completed_session()
        assert arena._chk_blind.isChecked() is True

        # Edycja zakończonej sesji zachowuje oryginalne completed_at i mode
        with patch("src.ui.ranking_arena_tab.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            arena._load_session_into_arena(sessions[0].id)
        arena._session_note_edit.setPlainText("Poprawiona notatka")
        arena._submit_completed_session()
        updated = db.list_ranking_sessions()[0]
        assert updated.completed_at == orig_completed_at
        assert updated.mode == "manual"

        # pin_perfume_and_generate czyści starą notatkę sesji
        arena._session_note_edit.setPlainText("Stara notatka rundy")
        with patch("src.ui.ranking_arena_tab.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
            arena.pin_perfume_and_generate(p1.id)
        assert arena._session_note_edit.toPlainText() == ""
    finally:
        win.close()


def test_p5_cart_pricing_and_shop_duplicate_context(tmp_path):
    # Własna oferta vs fallback PH (nie wolno zgłaszać „Taniej w…” na bazie fallbacku PH ani między odlewką i flakonem)
    decant_a = Perfume(id=1, name="X Scent", list_type="shop", shop_name="ShopA", item_kind="Odlewka", volume="5ml", price="25 zł")
    bottle_b = Perfume(id=2, name="X Scent", list_type="shop", shop_name="ShopB", item_kind="Flakon", volume="100ml", price="200 zł")
    ph_only_c = Perfume(
        id=3,
        name="X Scent",
        list_type="shop",
        shop_name="ShopC",
        item_kind="Odlewka",
        volume="5ml",
        metrics=PerformanceMetrics(perfumehub_price_pln=10.0, perfumehub_volume_ml=5.0, perfumehub_price_per_100ml=200.0),
    )
    bottle_scaled = Perfume(
        id=4,
        name="Y Bottle",
        list_type="shop",
        shop_name="ShopA",
        item_kind="Flakon",
        volume="50ml",
        metrics=PerformanceMetrics(perfumehub_price_pln=400.0, perfumehub_volume_ml=100.0, perfumehub_price_per_100ml=400.0),
    )
    unpriced = Perfume(id=5, name="Z Unpriced", list_type="wishlist")

    summary = build_cart_summary(
        [decant_a, bottle_scaled, unpriced],
        all_shop_perfumes=[decant_a, bottle_b, ph_only_c],
        budget_pln=250.0,
        extra_cost_pln=20.0,
    )
    assert summary.lines[0].cheaper_shop_hint == ""
    assert summary.lines[1].price_pln == 200.0  # 400 zł / 100 ml przeskalowane do 50 ml
    assert summary.lines[1].price_source == "perfumehub"
    assert summary.unpriced_count == 1
    assert summary.total_pln == 245.0  # 25 + 200 + 20 wysyłka
    assert "Wysyłka / szkło: 20.00 zł" in format_order_text(summary)

    dlg = ShoppingCartDialog([decant_a, bottle_scaled, unpriced], initial_selected_ids={1, 4, 5}, initial_budget_pln=300.0)
    assert dlg._table.columnCount() == 10
    assert "bez ceny: 1" in dlg._summary_lbl.text()
    dlg._on_header_clicked(6)  # zł/100ml rosnąco — None na końcu
    assert dlg._visible_candidates[-1].name == "Z Unpriced"
    dlg._on_header_clicked(6)  # malejąco — None nadal na końcu
    assert dlg._visible_candidates[-1].name == "Z Unpriced"
    dlg.close()

    # ShopTab przekazuje wszystkie pozycje ze wszystkich sklepów do PasteShopOfferDialog
    db = PerfumeDatabase(tmp_path / "p5.db")
    s1 = db.create_shop("ShopA")
    s2 = db.create_shop("ShopB")
    db.add_perfume(Perfume(name="OnlyInA", list_type="shop", shop_id=s1.id), shop_id=s1.id)
    db.add_perfume(Perfume(name="OnlyInB", list_type="shop", shop_id=s2.id), shop_id=s2.id)
    win = MainWindow(db=db)
    try:
        win._active_shop_id = s1.id
        win._reload_all(preferred_shop_id=s1.id)
        captured: list[list[Perfume]] = []

        class _FakeDlg:
            result_data = None

            def __init__(self, *_args, existing_shop_perfumes=(), **_kwargs):
                captured.append(list(existing_shop_perfumes))

            def exec(self):
                return 0

        with patch("src.ui.shop_tab.PasteShopOfferDialog", _FakeDlg):
            win._shop_tab._open_paste_offer_dialog()
        assert {p.name for p in captured[0]} == {"OnlyInA", "OnlyInB"}
    finally:
        win.close()


def test_p6_wear_log_timeline_and_calendar(tmp_path):
    db = PerfumeDatabase(tmp_path / "p6.db")
    p = db.add_perfume(Perfume(name="Creed Aventus", list_type="owned"))
    tl = PerfumeNotesTimelineWidget()
    tl.set_database(db)
    tl.set_context(p.id, perfume_title=p.display_title)
    tl._chk_custom_time.setChecked(True)
    custom_dt = QDateTime.fromString("2026-10-01T14:30:00", "yyyy-MM-ddTHH:mm:ss")
    tl._dt_edit.setDateTime(custom_dt)
    tl._on_log_start_clicked()
    assert tl._chk_custom_time.isChecked() is False
    logged = db.list_perfume_notes(p.id)
    assert logged and logged[0].created_at == "2026-10-01T14:30:00"
    emitted: list[tuple[int, str]] = []
    tl.reminderRequested.connect(lambda m, msg: emitted.append((m, msg)))
    tl._emit_reminder(60, "Sprawdź projekcję")
    assert emitted == [(60, "[Creed Aventus] Sprawdź projekcję")]

    # EditNoteEntryDialog blokuje pusty tekst dla notatki
    e = PerfumeNoteEntry(id=1, perfume_id=p.id, entry_type="note", content="Oryginał", created_at="2026-10-01T14:30:00")
    ed = EditNoteEntryDialog(e)
    ed._content_edit.setText("   ")
    ed._on_accept()
    assert ed.result() == 0  # nie zamknięto dialogu
    ed.close()

    # WearCalendarHeatmap shift_weeks i clamp do dzisiaj
    cal = WearCalendarHeatmap()
    cal.set_activity({})
    today = datetime.now(tz=UTC).astimezone().date()
    cal.shift_weeks(-26)
    assert cal.end_date() == today - timedelta(weeks=26)
    cal.shift_weeks(100)
    assert cal.end_date() == today

    # WearLogTab ma wszystkie typy NOTE_ENTRY_TYPES + filtr arena
    win = MainWindow(db=db)
    try:
        wt = win._stats_tab.wear_log_tab
        data_keys = {str(wt._type_combo.itemData(i)) for i in range(wt._type_combo.count())}
        for k, _lbl in NOTE_ENTRY_TYPES:
            assert k in data_keys
        assert "arena" in data_keys
    finally:
        win.close()


def test_p7_export_tab_extras_warning_shops_scope_and_xlsx_header(tmp_path):
    db = PerfumeDatabase(tmp_path / "p7.db")
    p = db.add_perfume(Perfume(name="Backup Scent", list_type="owned"))
    s = db.create_shop("MyShop")
    db.add_perfume(Perfume(name="Shop Scent", list_type="shop", shop_id=s.id), shop_id=s.id)
    win = MainWindow(db=db)
    try:
        win._reload_all()
        exp = win._export_tab
        win._switch_page(3)
        # Włączenie metadata_wrapper na domyślnych 8 polach pokazuje ostrzeżenie o brakujących polach
        exp._json_field_checks["metadata_wrapper"].setChecked(True)
        assert exp._json_extras_warn_row.isHidden() is False
        assert "Arena Testów" in exp._json_extras_warn_lbl.text()
        assert "Dziennik notatek" in exp._json_extras_warn_lbl.text()

        # Kliknięcie "Zaznacz wymagane pola" włącza user_rating_tier + user_notes i chowa ostrzeżenie
        exp._btn_enable_extras_deps.click()
        assert exp._json_extras_warn_row.isHidden() is True
        assert "user_rating_tier" in exp.selected_json_fields()
        assert "user_notes" in exp.selected_json_fields()

        # Odznaczenie zakresu Sklepy ukrywa shops w metadanych kopii JSON
        exp._chk_shop.setChecked(False)
        _sess, _notes, shops = exp._extra_backup_data()
        assert shops is None

        # Preset „Bez prywatnych” odznacza Arenę i Dziennik
        exp.set_json_export_options(ALL_JSON_EXPORT_FIELDS, omit_empty=False, include_extras=True)
        exp.set_json_export_options(ALL_JSON_EXPORT_FIELDS - {"user_notes", "user_rating_tier"}, include_extras=False)
        assert exp._chk_json_include_extras.isChecked() is False

        # Podgląd XLSX wypisuje rzeczywiste 35 kolumn
        xlsx_preview = exp._generate_text([p], "xlsx", "full")
        assert f"{len(XLSX_COLUMNS)} kolumn" in xlsx_preview
        assert "Pozostało (%)" in xlsx_preview
    finally:
        win.close()
