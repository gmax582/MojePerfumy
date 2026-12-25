"""Testy weryfikacyjne ulepszeń Quality of Life i poprawek UX — Runda 16 (improvement_proposals_plan_v16.md)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QFileDialog

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord
from src.db_transactions_mixin import LedgerTransaction
from src.enrichment.perfumehub import PerfumeHubData, PerfumeHubVariant
from src.models import PerformanceMetrics, Perfume, Shop
from src.perfumehub_importer import (
    PerfumeHubImportedOffer,
    PerfumeHubListingFilter,
    filter_full_bottle_variants,
)
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.declutter_dialog import DeclutterDialog
from src.ui.ledger_dialog import LedgerDialog
from src.ui.main_window import MainWindow
from src.ui.perfumehub_import_dialog import PerfumeHubImportDialog
from src.ui.shop_tab import ShopTab


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_qol16_1_perfumehub_import_variant_picker_filters_and_status() -> None:
    _app()
    v50 = PerfumeHubVariant(label="50 ml", volume_ml=50.0, price_pln=250.0, per_100ml=500.0)
    v100 = PerfumeHubVariant(label="100 ml", volume_ml=100.0, price_pln=320.0, per_100ml=320.0)
    v200 = PerfumeHubVariant(label="200 ml", volume_ml=200.0, price_pln=300.0, per_100ml=150.0)

    # Filtr widełek min/max zł/100ml w PerfumeHubListingFilter
    flt = PerfumeHubListingFilter(min_bottle_ml=50.0, min_price_per_100ml=200.0, max_price_per_100ml=400.0)
    kept = filter_full_bottle_variants([v50, v100, v200], flt)
    assert kept == [v100]

    shop = Shop(id=1, name="PerfumeHub")
    dup = Perfume(id=10, name="Alpha Żar", list_type="shop", shop_id=1)
    off_dup = PerfumeHubImportedOffer(
        url="https://perfumehub.pl/alpha-zar",
        display_name="Alpha Żar",
        brand="Alpha",
        concentration="EDP",
        gender_label="Unisex",
        best_variant=v100,
        matching_variants=[v100],
        ph_data=PerfumeHubData(price_pln=320.0, volume_ml=100.0, price_per_100ml=320.0),
    )
    off_new = PerfumeHubImportedOffer(
        url="https://perfumehub.pl/beta-dusk",
        display_name="Beta Dusk",
        brand="Beta",
        concentration="EDP",
        gender_label="Unisex",
        best_variant=v50,
        matching_variants=[v50, v100],
        ph_data=PerfumeHubData(price_pln=250.0, volume_ml=50.0, price_per_100ml=500.0),
    )

    with patch.object(QApplication, "clipboard", return_value=None):
        dlg = PerfumeHubImportDialog([shop], active_shop_id=1, all_shop_perfumes=[dup])
    try:
        dlg._on_match_found(off_dup)
        dlg._on_match_found(off_new)
        # Widoczna kolumna statusu (kol. 4)
        assert "✓ Nowy" in dlg._table.item(1, 4).text()
        assert "⚠" in dlg._table.item(0, 4).text()

        # Wybór wariantu 100 ml zamiast domyślnego 50 ml w QComboBox wiersza Beta Dusk
        combo = dlg._table.cellWidget(1, 5)
        assert isinstance(combo, QComboBox)
        combo.setCurrentIndex(1)
        assert dlg._chosen_variants[1] == v100
        assert "320" in dlg._table.item(1, 6).text()

        # Wyszukiwanie bez diakrytyków z -wyklucz
        dlg._search_edit.setText("zar -beta")
        assert dlg._table.isRowHidden(0) is False
        assert dlg._table.isRowHidden(1) is True
        dlg._search_edit.clear()
        assert dlg._table.isRowHidden(1) is False

        # Zaznaczony tylko nowy (Beta Dusk) -> zapisany zostaje wybrany wariant 100 ml
        dlg._on_accept()
        assert dlg.result_data is not None
        assert len(dlg.result_data.offers) == 1
        assert dlg.result_data.offers[0].best_variant == v100
    finally:
        dlg.close()


def test_qol16_2_bulk_import_defaults_cleanup_cross_dupe_and_restore(tmp_path: Path) -> None:
    _app()
    owned = [Perfume(id=1, name="Dior Sauvage", list_type="owned")]
    tab = BulkImportTab(get_existing_cb=lambda lt: owned if lt == "owned" else [])
    try:
        wl_idx = tab._target_combo.findData("wishlist")
        tab._target_combo.setCurrentIndex(wl_idx)
        tab._input_edit.setPlainText("Dior Sauvage\nNishane Ani\nXerjoff Naxos")
        tab.refresh_preview()

        # Ostrzeżenie krzyżowe: Dior Sauvage jest nowy na Liście Życzeń, ale już w Kolekcji
        assert "już w Kolekcji" in tab._table.item(0, 3).text()

        # Domyślna cena + nadpisanie zaznaczonych pozycji
        tab._default_price_edit.setText("45 zł")
        tab._apply_defaults_overwrite_checked()
        assert "45" in tab._table.item(1, 5).text()

        # Odznaczenie Dior Sauvage + usunięcie odznaczonych
        tab._table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        tab._remove_unchecked_rows()
        assert tab._table.rowCount() == 2

        # Kopia zapasowa tekstu po wysłaniu sygnału + przywrócenie
        emitted: list[object] = []
        tab.importRequested.connect(lambda entries, lt, enrich: emitted.append((entries, lt, enrich)))
        tab._on_import_clicked()
        assert len(emitted) == 1
        assert tab._input_edit.toPlainText() == ""
        assert tab._btn_restore_last.isHidden() is False
        tab.restore_last_imported_text()
        assert "Nishane Ani" in tab._input_edit.toPlainText()
    finally:
        tab.close()

    # MainWindow: nieudany zapis sklepu (ValueError) nie traci wklejonego tekstu
    db = PerfumeDatabase(tmp_path / "qol16_bulk.db")
    win = MainWindow(db=db)
    try:
        win._bulk_tab._last_imported_text = "Lattafa Khamrah\nAfnan 9PM"
        win._bulk_tab._input_edit.clear()
        with patch.object(win, "_on_shop_paste_offer", return_value=False):
            win._on_bulk_import_to_shop(entries=[], target_shop_id=None, new_shop_name="", auto_enrich=False)
        assert "Lattafa Khamrah" in win._bulk_tab._input_edit.toPlainText()
    finally:
        win.close()
        db.close()


def test_qol16_3_ledger_bulk_actions_filters_csv_pl_and_prefill(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "qol16_ledger.db")
    shop_a = db.create_shop("Perfumoteka")
    shop_b = db.create_shop("OdlewkiPL")
    assert shop_a.id is not None and shop_b.id is not None
    p1 = db.add_perfume(
        Perfume(name="Żółć Ambrowa", list_type="owned", price="249,50 zł", volume="50 ml", shop_id=int(shop_a.id))
    )
    assert p1.id is not None
    db.add_transaction(
        LedgerTransaction(
            perfume_id=int(p1.id),
            perfume_name_snapshot="Żółć Ambrowa",
            tx_type="buy",
            status="ordered",
            amount_pln=249.5,
            volume_ml=50.0,
            shop_id=int(shop_a.id),
            shop_name="Perfumoteka",
            tx_date="2025-03-10",
            tracking_note="Zimowy zakup",
        )
    )
    db.add_transaction(
        LedgerTransaction(
            tx_type="sell",
            status="ordered",
            amount_pln=120.0,
            volume_ml=20.0,
            shop_id=int(shop_b.id),
            shop_name="OdlewkiPL",
            tx_date="2026-04-01",
            tracking_note="Różana odlewka",
        )
    )

    dlg = LedgerDialog(db, [p1], shops=[shop_a, shop_b])
    try:
        # Prefill kwoty i pojemności z wybranego perfuma
        dlg._perf_combo.setCurrentIndex(dlg._perf_combo.findData(int(p1.id)))
        dlg._on_prefill_from_perfume()
        assert dlg._amt_spin.value() == pytest.approx(249.5)
        assert dlg._vol_spin.value() == pytest.approx(50.0)

        # Filtry roku, sklepu i wyszukiwanie bez diakrytyków z wykluczeniem
        dlg._flt_year.setCurrentIndex(dlg._flt_year.findData("2025"))
        assert dlg._tx_table.rowCount() == 1
        dlg._flt_year.setCurrentIndex(0)
        dlg._flt_shop.setCurrentIndex(dlg._flt_shop.findData(int(shop_b.id)))
        assert dlg._tx_table.rowCount() == 1
        dlg._flt_shop.setCurrentIndex(0)
        dlg._flt_search.setText("zolc -rozana")
        assert dlg._tx_table.rowCount() == 1
        dlg._flt_search.clear()
        assert dlg._tx_table.rowCount() == 2

        # Masowe oznaczenie jako Zakończone oraz zbiorcze usunięcie + cofnięcie paczki
        sm = dlg._tx_table.selectionModel()
        assert sm is not None
        sm.select(dlg._tx_table.model().index(0, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        sm.select(dlg._tx_table.model().index(1, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        dlg._on_mark_completed()
        assert all(t.status == "completed" for t in db.list_transactions())

        sm.select(dlg._tx_table.model().index(0, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        sm.select(dlg._tx_table.model().index(1, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        dlg._on_delete_tx(confirm=False)
        assert len(db.list_transactions()) == 0
        assert len(dlg._deleted_batches) == 1
        dlg._on_undo_delete()
        assert len(db.list_transactions()) == 2

        # Eksport CSV respektuje ustawienie przecinka dziesiętnego PL
        assert dlg._chk_csv_comma.isChecked() is True
        csv_pl = tmp_path / "ledger_pl.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(csv_pl), "CSV")):
            dlg._on_export_csv()
        assert "249,50" in csv_pl.read_text(encoding="utf-8-sig")

        dlg._chk_csv_comma.setChecked(False)
        assert db.get_setting(f"export_csv_decimal_comma_p{db.active_profile_id}") == "0"
        csv_en = tmp_path / "ledger_en.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(csv_en), "CSV")):
            dlg._on_export_csv()
        assert "249.50" in csv_en.read_text(encoding="utf-8-sig")

        dlg._chk_csv_comma.setChecked(True)
        assert db.get_setting(f"export_csv_decimal_comma_p{db.active_profile_id}") == "1"
    finally:
        dlg.close()
        db.close()


def test_qol16_4_shop_tab_edit_label_shipping_chips_and_max_p100() -> None:
    _app()
    shop = Shop(id=1, name="SklepTest", shipping_cost_pln=11.5, free_shipping_threshold_pln=250.0, notes="Szybka wysyłka")
    cheap_deal = Perfume(
        id=1,
        name="Deal Perfume",
        list_type="shop",
        shop_id=1,
        volume="100 ml",
        price="200 zł",
        metrics=PerformanceMetrics(perfumehub_price_per_100ml=300.0),
    )
    pricey = Perfume(
        id=2,
        name="Pricey Perfume",
        list_type="shop",
        shop_id=1,
        volume="100 ml",
        price="600 zł",
        metrics=PerformanceMetrics(perfumehub_price_per_100ml=500.0),
    )

    tab = ShopTab(
        get_owned_cb=lambda: [],
        get_wishlist_cb=lambda: [],
        get_all_shop_cb=lambda: [cheap_deal, pricey],
    )
    try:
        tab.load_shop([cheap_deal, pricey], haystack_cache={}, shops=[shop], active_shop_id=1)

        assert tab._btn_edit_shop.text() == "✎ Edytuj sklep"
        notes_txt = tab._shop_notes_lbl.text()
        assert "11.50" in notes_txt or "11,50" in notes_txt
        assert "250" in notes_txt

        # Statystyki w _hint_lbl (średnia zł/100ml i okazje < PH)
        hint_txt = tab._hint_lbl.text()
        assert "400" in hint_txt
        assert "1" in hint_txt

        # Filtr maks. zł/100ml oraz czyszczenie
        tab._max_p100_spin.setValue(300.0)
        assert tab.shop_list.count() == 1
        assert tab.shop_list.item(0).text().startswith("Deal Perfume") or "Deal Perfume" in tab.shop_list.current_perfume().name
        tab.clear_all_filters()
        assert tab._max_p100_spin.value() == 0.0
        assert tab.shop_list.count() == 2

        # Smart chip przełączający filtr okazji < PH
        deal_btn = next(btn for btn, key in tab._smart_chip_btns if key == "deals_ph")
        deal_btn.click()
        assert tab.shop_list.count() == 1
        deal_btn.click()
        assert tab.shop_list.count() == 2
    finally:
        tab.close()


def test_qol16_5_declutter_search_sort_resale_pct_bulk_and_hide_tagged() -> None:
    _app()
    p_low = Perfume(id=1, name="Żółty Tanio", list_type="owned", price="100 zł", volume="100 ml", remaining_pct=100)
    p_high = Perfume(id=2, name="Ambrowy Drogi", list_type="owned", price="400 zł", volume="100 ml", remaining_pct=100)
    tagged: set[int] = set()

    def _toggle(pid: int) -> bool:
        if pid in tagged:
            tagged.remove(pid)
            return False
        tagged.add(pid)
        return True

    dlg = DeclutterDialog([p_low, p_high], last_worn_at={}, on_toggle_sell_tag=_toggle)
    try:
        # Zakładka „Zapomniane” (tab index 1) — oba zapachy bez logów noszenia
        dlg._tabs.setCurrentIndex(1)
        assert "2" in dlg._summary_lbl.text()

        # Wyszukiwanie bez diakrytyków z wykluczeniem aktualizuje liczniki (debounce -> natychmiastowe odświeżenie)
        dlg._search_edit.setText("zolty -ambrowy")
        dlg._refresh()
        assert "1/2" in dlg._tabs.tabText(1)
        dlg._search_edit.clear()
        dlg._refresh()

        # Sortowanie wg najwyższego / najniższego odzysku zł oraz A→Z
        dlg._sort_combo.setCurrentIndex(dlg._sort_combo.findData("value_desc"))
        assert dlg._visible_by_key["forgotten"][0].perfume.id == 2
        dlg._sort_combo.setCurrentIndex(dlg._sort_combo.findData("value_asc"))
        assert dlg._visible_by_key["forgotten"][0].perfume.id == 1
        dlg._sort_combo.setCurrentIndex(dlg._sort_combo.findData("alpha"))
        assert dlg._visible_by_key["forgotten"][0].perfume.id == 2

        # Masowe oznaczenie widocznych + wycena % + cofnięcie
        dlg._bulk_set_visible_sell_tag(True)
        assert tagged == {1, 2}
        assert dlg._btn_bulk_undo.isHidden() is False

        dlg._resale_pct_spin.setValue(50)
        txt_50 = dlg.format_sell_list_text()
        assert "~250 zł" in txt_50  # 50% z (100 + 400)
        dlg._resale_pct_spin.setValue(100)
        txt_100 = dlg.format_sell_list_text()
        assert "~500 zł" in txt_100

        dlg._undo_bulk_tag()
        assert tagged == set()

        # Natychmiastowe ukrycie karty po oznaczeniu przy aktywnym _chk_hide_tagged
        dlg._chk_hide_tagged.setChecked(True)
        dlg._on_tag_sell_clicked(1)
        assert [c.perfume.id for c in dlg._visible_by_key["forgotten"]] == [2]
    finally:
        dlg.close()


def test_qol16_6_export_tab_prefs_persistence_preview_search_and_toast(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "qol16_export.db")
    p_a = db.get_active_profile()
    p_b = db.create_profile("ProfilB")
    assert p_a.id is not None and p_b.id is not None
    db.add_perfume(Perfume(name="Dior Homme Intense", list_type="owned"))
    db.add_perfume(Perfume(name="Prada L'Homme", list_type="wishlist"))

    win = MainWindow(db=db)
    try:
        exp = win._export_tab
        # Zapis preferencji eksportu per profil (bez nadpisywania export_csv_decimal_comma)
        exp.set_selected_scopes(["owned", "wishlist"])
        exp._fmt_combo.setCurrentIndex(exp._fmt_combo.findData("json"))
        exp.set_json_export_options(["brand_official", "user_notes"], omit_empty=True, include_extras=False)
        raw = db.get_setting(f"export_prefs_p{p_a.id}", "")
        data = json.loads(raw)
        assert data["scopes"] == ["owned", "wishlist"]
        assert data["omit_empty"] is True
        assert data["include_extras"] is False
        assert data["json_fields"] == ["brand_official", "user_notes"]
        assert db.get_setting("export_csv_decimal_comma", "1") == "1"

        # Przełączenie profilu wczytuje osobne ustawienia
        win._switch_profile(int(p_b.id), require_pin=False)
        exp._fmt_combo.setCurrentIndex(exp._fmt_combo.findData("md"))
        win._switch_profile(int(p_a.id), require_pin=False)
        assert exp._fmt_combo.currentData() == "json"
        assert exp.json_omit_empty() is True

        # Wyszukiwarka w podglądzie z zawijaniem do góry
        exp.refresh_preview()
        exp._preview_search.setText("Prada")
        assert exp._on_find_in_preview() is True
        assert exp._on_find_in_preview() is True  # zawinięcie od góry
        exp._preview_search.setText("NieIstniejeXYZ")
        assert exp._on_find_in_preview() is False
        assert "Brak" in exp._find_status_lbl.text()

        # Toast „📂 Otwórz folder” po zapisie eksportu
        actions: list[tuple[str, str]] = []
        exp.toastActionRequested.connect(lambda msg, lbl, _cb: actions.append((msg, lbl)))
        out_json = tmp_path / "dump.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(out_json), "JSON")):
            exp._on_save()
        assert out_json.exists()
        assert actions and actions[-1][1] == "📂 Otwórz folder"

        # Domyślna nazwa karty PNG zawiera profil i zakres + toast z otwarciem folderu
        captured_default_names: list[str] = []

        def _fake_save_png(_parent, _title, default_name, _flt):
            captured_default_names.append(default_name)
            return str(tmp_path / "card.png"), "PNG"

        class _FakeCfgDlg:
            class DialogCode:
                Accepted = QDialog.DialogCode.Accepted

            action_mode = "save"

            def __init__(self, **_kw) -> None:
                pass

            def exec(self) -> int:
                return QDialog.DialogCode.Accepted

            def selected_title(self) -> str:
                return "Top"

            def selected_palette(self) -> str:
                return "dark"

            def selected_count(self) -> int:
                return 5

        dummy_img = QImage(32, 32, QImage.Format.Format_ARGB32)
        dummy_img.fill(Qt.GlobalColor.black)
        with (
            patch("src.ui.share_card_renderer.ShareCardConfigDialog", _FakeCfgDlg),
            patch("src.ui.share_card_renderer.render_collection_share_card", return_value=dummy_img),
            patch.object(QFileDialog, "getSaveFileName", side_effect=_fake_save_png),
        ):
            exp._on_export_share_png()
        assert captured_default_names and "kolekcja_zyczenia_top5.png" in captured_default_names[0]
        assert (tmp_path / "card.png").exists()
        assert len(actions) == 2

        # Usunięcie profilu czyści export_prefs_p{pid}
        db.delete_profile(int(p_b.id))
        assert db.get_setting(f"export_prefs_p{p_b.id}", "") == ""
    finally:
        win.close()
        db.close()


def test_qol16_7_batch_tracker_edit_log_search_sort_undo_and_md() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="Żółć Kadzidło", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Cedr Świeży", list_type="owned"))
    assert p1.id is not None and p2.id is not None

    b1 = db.add_batch_record(BatchRecord(perfume_id=int(p1.id), batch_code="3A01", produced_date="2024-01-10", status="resting"))
    assert b1.id is not None
    lg1 = db.add_maceration_log(int(b1.id), "Ostry start", longevity_hours=4.0, logged_at="2024-02-01")
    assert lg1.id is not None

    # Test metody DB update_maceration_log
    assert db.update_maceration_log(int(lg1.id), "Gładkie otwarcie", longevity_hours=7.5, logged_at="2024-02-15") is True
    refreshed_b = db.get_batch_record(int(b1.id))
    assert refreshed_b is not None and refreshed_b.logs[0].scent_note == "Gładkie otwarcie"
    assert refreshed_b.logs[0].longevity_hours == pytest.approx(7.5)
    assert refreshed_b.logs[0].logged_at == "2024-02-15"

    dlg = BatchTrackerDialog(db, [p1, p2])
    try:
        # Sortowanie włączone
        assert dlg._table.isSortingEnabled() is True

        # Przeszukiwalny wybór perfuma + czyszczenie filtra przy edycji ukrytego perfuma
        dlg._perf_search.setText("cedr")
        assert dlg._perf_combo.count() == 1 and dlg._perf_combo.itemData(0) == int(p2.id)
        dlg._table.selectRow(0)
        dlg._on_edit_selected_batch()
        assert dlg._perf_search.text() == ""
        assert dlg._perf_combo.currentData() == int(p1.id)
        dlg._reset_batch_form()

        # Wyszukiwanie bez diakrytyków z wykluczeniem
        dlg._flt_search.setText("zolc -cedr")
        assert dlg._table.rowCount() == 1
        dlg._flt_search.setText("cedr")
        assert dlg._table.rowCount() == 0
        dlg._flt_search.clear()
        assert dlg._table.rowCount() == 1

        # Szybka zmiana statusu na "aged"
        dlg._table.selectRow(0)
        dlg._on_quick_status("aged")
        assert db.list_batch_records()[0].status == "aged"

        # Edycja checkpointu z UI
        dlg._table.selectRow(0)
        dlg._logs_tbl.selectRow(0)
        dlg._on_edit_selected_log()
        dlg._log_note_edit.setText("Po maceracji super")
        dlg._log_lon_spin.setValue(9.0)
        dlg._on_submit_log()
        assert db.list_batch_records()[0].logs[0].scent_note == "Po maceracji super"
        assert db.list_batch_records()[0].logs[0].longevity_hours == pytest.approx(9.0)

        # Kopiowanie raportu Markdown
        dlg._on_copy_markdown()
        cb = QApplication.clipboard()
        if cb is not None:
            assert "3A01" in cb.text()
            assert "Po maceracji super" in cb.text()

        # Usunięcie checkpointu + cofnięcie
        dlg._table.selectRow(0)
        dlg._logs_tbl.selectRow(0)
        dlg._on_delete_log(confirm=False)
        assert db.list_batch_records()[0].logs == []
        dlg._on_undo()
        assert len(db.list_batch_records()[0].logs) == 1

        # Usunięcie całej partii z checkpointem + cofnięcie obu
        dlg._table.selectRow(0)
        dlg._on_delete(confirm=False)
        assert db.list_batch_records() == []
        dlg._on_undo()
        restored = db.list_batch_records()
        assert len(restored) == 1
        assert len(restored[0].logs) == 1
        assert restored[0].logs[0].scent_note == "Po maceracji super"
    finally:
        dlg.close()
        db.close()
