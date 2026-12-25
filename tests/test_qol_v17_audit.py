"""Testy regresyjne i weryfikacyjne dla pakietu poprawek QoL i błędów z audytu (Fale 1–4)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QAbstractItemView, QApplication, QMessageBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord
from src.db_capsules_mixin import CapsuleItem, FragranceCapsule
from src.db_layering_mixin import LayeringRecipe, LayeringRecipeItem
from src.db_transactions_mixin import LedgerTransaction
from src.models import PerformanceMetrics, Perfume, Shop
from src.order_optimizer import optimize_split_order
from src.tabular_importer import _normalize_date_iso
from src.tournament_engine import seed_participants
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.calendar_export_dialog import CalendarExportDialog
from src.ui.compare_perfumes_dialog import ComparePerfumesDialog
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.declutter_dialog import DeclutterDialog
from src.ui.discovery_tab import DiscoveryResult, DiscoveryTab
from src.ui.dupe_finder_dialog import DupeFinderDialog
from src.ui.export_tab import ExportTab
from src.ui.gift_concierge_dialog import GiftConciergeDialog
from src.ui.health_auditor_dialog import HealthAuditorDialog
from src.ui.layering_lab_dialog import LayeringLabDialog
from src.ui.ledger_dialog import LedgerDialog
from src.ui.link_dialog import ManageLinksDialog
from src.ui.nose_trainer_dialog import NoseTrainerDialog
from src.ui.price_history_dialog import PriceHistoryDialog
from src.ui.quick_jump_dialog import QuickJumpDialog
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.scent_atlas_dialog import ScentAtlasDialog
from src.ui.shelf_gallery_dialog import _group_perfumes
from src.ui.shopping_cart_dialog import ShoppingCartDialog
from src.ui.sotd_dialog import SotdDialog
from src.ui.tabular_import_dialog import TabularImportDialog
from src.ui.widgets.toast import ToastNotification


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_wave1_tournament_season_filter_uses_metrics_seasons() -> None:
    p_winter = Perfume(id=1, name="Winter Amber", metrics=PerformanceMetrics(seasons={"winter": 85.0}))
    p_winter2 = Perfume(id=2, name="Winter Leather", metrics=PerformanceMetrics(seasons={"winter": 70.0}))
    p_winter3 = Perfume(id=3, name="Winter Vanilla", metrics=PerformanceMetrics(seasons={"winter": 65.0}))
    p_winter4 = Perfume(id=4, name="Winter Oud", metrics=PerformanceMetrics(seasons={"winter": 90.0}))
    p_summer = Perfume(id=5, name="Summer Citrus", metrics=PerformanceMetrics(seasons={"summer": 95.0, "winter": 10.0}))

    seeded = seed_participants([p_winter, p_winter2, p_winter3, p_winter4, p_summer], 4, season_filter="zima")
    assert {p.id for p in seeded} == {1, 2, 3, 4}


def test_wave1_order_optimizer_perfumehub_fallback() -> None:
    target = Perfume(id=10, name="Dior Sauvage", list_type="wishlist", item_kind="Flakon")
    shop = Shop(id=1, name="Perfumehub Test", shipping_cost_pln=15.0)
    offer = Perfume(
        id=20,
        name="Dior Sauvage",
        list_type="shop",
        shop_id=1,
        shop_name="Perfumehub Test",
        item_kind="Flakon",
        metrics=PerformanceMetrics(perfumehub_price_pln=320.0, perfumehub_volume_ml=100.0, perfumehub_price_per_100ml=320.0),
    )

    no_fb = optimize_split_order([target], [shop], [offer], allow_ph_fallback=False)
    with_fb = optimize_split_order([target], [shop], [offer], allow_ph_fallback=True)
    assert not no_fb or no_fb[0].covered_count == 0
    assert with_fb and with_fb[0].covered_count == 1
    assert with_fb[0].groups[0].items[0].price_pln == 320.0


def test_wave1_profile_switch_clears_undo_and_restore_stacks(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "test.db")
    try:
        arena = RankingArenaTab(db, lambda _lt=None: [])
        arena._deleted_history_stack.append([])
        arena.reset_for_profile_switch()
        assert arena._deleted_history_stack == []

        bulk = BulkImportTab(lambda _lt=None: [])
        bulk._last_imported_text = "Tajny Zapach Profilu A"
        bulk._btn_restore_last.show()
        bulk.reset_for_profile_switch()
        assert bulk._last_imported_text == ""
        assert bulk._btn_restore_last.isHidden()
        arena.close()
        bulk.close()
    finally:
        db.close()


def test_wave1_capsule_update_persists_metadata(tmp_path: Path) -> None:
    db = PerfumeDatabase(tmp_path / "cap.db")
    try:
        p1 = db.add_perfume(Perfume(name="Alpha", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Beta", list_type="owned"))
        created = db.create_capsule(
            FragranceCapsule(
                name="Stara nazwa",
                kind="monthly_tray",
                season="winter",
                days=7,
                max_total_ml=0.0,
                items=[CapsuleItem(perfume_id=int(p1.id or 0), role_label="Dzień")],
            )
        )
        updated = FragranceCapsule(
            id=created.id,
            name="Nowa nazwa",
            kind="travel",
            season="summer",
            days=14,
            max_total_ml=30.0,
            items=[CapsuleItem(perfume_id=int(p2.id or 0), role_label="Wieczór")],
        )
        assert db.update_capsule(int(created.id or 0), updated) is not None
        reloaded = next(c for c in db.list_capsules() if c.id == created.id)
        assert reloaded.name == "Nowa nazwa"
        assert reloaded.kind == "travel"
        assert reloaded.season == "summer"
        assert reloaded.days == 14
        assert reloaded.max_total_ml == 30.0
        assert [it.perfume_id for it in reloaded.items] == [p2.id]
    finally:
        db.close()


def test_wave1_layering_lab_preserves_extra_layers_and_zones(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "lab.db")
    try:
        p1 = db.add_perfume(Perfume(name="Base One", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Mid Two", list_type="owned"))
        p3 = db.add_perfume(Perfume(name="Top Three", list_type="owned"))
        rec = db.create_layering_recipe(
            LayeringRecipe(
                name="Trio",
                items=[
                    LayeringRecipeItem(perfume_id=int(p1.id or 0), layer_order=0, sprays=2, zone_label="Szyja"),
                    LayeringRecipeItem(perfume_id=int(p2.id or 0), layer_order=1, sprays=1, zone_label="Klatka"),
                    LayeringRecipeItem(perfume_id=int(p3.id or 0), layer_order=2, sprays=3, zone_label="Nadgarstek"),
                ],
            )
        )
        dlg = LayeringLabDialog(db, [p1, p2, p3])
        try:
            dlg._table.selectRow(0)
            dlg._on_edit_selected()
            dlg._name_edit.setText("Trio Edytowane")
            dlg._btn_save.click()
            saved = db.get_layering_recipe(int(rec.id or 0))
            assert saved is not None
            assert saved.name == "Trio Edytowane"
            assert len(saved.items) == 3
            assert [it.zone_label for it in saved.items] == ["Szyja", "Klatka", "Nadgarstek"]
            assert [it.perfume_id for it in saved.items] == [p1.id, p2.id, p3.id]
        finally:
            dlg.close()
    finally:
        db.close()


def test_wave1_ledger_preserves_orphan_perfume_snapshot(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "led.db")
    try:
        p = db.add_perfume(Perfume(name="Archiwalny Flakon", list_type="owned"))
        tx = db.add_transaction(
            LedgerTransaction(
                tx_type="buy",
                tx_date="2026-01-10",
                perfume_id=p.id,
                perfume_name_snapshot="Archiwalny Flakon",
                amount_pln=250.0,
                volume_ml=100.0,
                tracking_note="pierwszy zakup",
            )
        )
        db.delete_perfume(int(p.id or 0))
        dlg = LedgerDialog(db, owned_perfumes=[], shops=[])
        try:
            dlg._tx_table.selectRow(0)
            dlg._on_edit_selected()
            dlg._note_edit.setText("zaktualizowana notatka")
            dlg._btn_save.click()
            updated = next(t for t in db.list_transactions() if t.id == tx.id)
            assert updated.perfume_name_snapshot == "Archiwalny Flakon"
            assert updated.tracking_note == "zaktualizowana notatka"
        finally:
            dlg.close()
    finally:
        db.close()


def test_wave1_deals_center_disables_selector_while_editing_archived_alert(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "deals.db")
    try:
        p_arch = db.add_perfume(Perfume(name="Stary Zapach", list_type="wishlist"))
        p_live = db.add_perfume(Perfume(name="Aktualny Zapach", list_type="wishlist"))
        alert = db.upsert_price_alert(int(p_arch.id or 0), target_per_100ml=250.0)

        # Symuluj brak p_arch w liście watched przekazywanej do dialogu (np. przeniesiony/spoza filtra)
        dlg = DealsCenterDialog(db, [p_live])
        try:
            dlg._alerts_table.selectRow(0)
            dlg._on_load_alert_into_form()
            assert not dlg._perf_combo.isEnabled()
            assert not dlg._perf_search.isEnabled()
            assert dlg._perf_combo.currentData() == alert.perfume_id
            dlg._reset_alert_form()
            assert dlg._perf_combo.isEnabled()
            assert dlg._perf_search.isEnabled()
        finally:
            dlg.close()
    finally:
        db.close()


def test_wave2_toast_preserves_undo_action_over_plain_info() -> None:
    from PySide6.QtWidgets import QWidget  # noqa: PLC0415

    _app()
    host = QWidget()
    host.show()
    toast = ToastNotification(host)
    try:
        toast.show_message("Usunięto wpis", duration_ms=5000, action_label="Cofnij", on_action=lambda: None)
        assert "Usunięto" in toast._label.text()
        toast.show_message("Zwykłe info", duration_ms=2000)
        assert "Usunięto" in toast._label.text()
        assert len(toast._pending_queue) == 1
    finally:
        toast.close()
        host.close()


def test_wave2_quick_jump_scope_prefix_and_hint_restore() -> None:
    _app()
    p_owned = Perfume(id=1, name="Owned Scent", list_type="owned", perfumer="Francis Kurkdjian", release_year="2020")
    p_wl = Perfume(id=2, name="Wish Scent", list_type="wishlist")
    p_shop = Perfume(id=3, name="Shop Scent", list_type="shop", shop_name="TestShop")

    dlg = QuickJumpDialog(
        [p_owned, p_wl, p_shop],
        recent_perfume_ids=[2],
    )
    try:
        orig_hint = dlg._hint_lbl.text()
        assert "Alt+Enter = ⚔ Arena" in orig_hint
        dlg._hint_lbl.setText("Błąd tymczasowy")
        dlg.search_edit.setText("@mam kurkdjian")
        assert dlg._hint_lbl.text() != "Błąd tymczasowy"
        assert "Shift+Enter = 🧴 Noszenie" in dlg._hint_lbl.text()
        assert dlg.list_widget.count() == 1
        assert "Owned Scent" in dlg.list_widget.item(0).text()

        dlg.search_edit.setText("@sklep")
        assert dlg.list_widget.count() == 1
        assert "Shop Scent" in dlg.list_widget.item(0).text()
    finally:
        dlg.close()


def test_wave2_scent_atlas_jump_accepts_dialog() -> None:
    _app()
    jumped: list[int] = []
    p1 = Perfume(id=42, name="Amber Star", brand="House", accords=[], list_type="owned")
    p1.notes.top = ["Bergamot"]
    dlg = ScentAtlasDialog([p1], on_jump_perfume=jumped.append)
    try:
        dlg._perfumes_list.setCurrentRow(0)
        dlg._on_jump_selected()
        assert jumped == [42]
        assert dlg.result() == 1
    finally:
        dlg.close()


def test_wave3_tabular_date_normalization_and_readonly_preview(tmp_path: Path) -> None:
    _app()
    assert _normalize_date_iso("22.12.2026") == "2026-12-22"
    assert _normalize_date_iso("05-03-2025") == "2025-03-05"
    assert _normalize_date_iso("2026-04-11 14:30:00") == "2026-04-11"

    db = PerfumeDatabase(tmp_path / "tab.db")
    try:
        dlg = TabularImportDialog(db)
        try:
            assert dlg._preview.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
        finally:
            dlg.close()
    finally:
        db.close()


def test_wave3_discovery_selected_results_skips_hidden_rows() -> None:
    _app()
    r1 = DiscoveryResult(brand="BrandA", official_name="Alpha", display_name="Alpha", fragrantica_url="https://fragrantica.pl/1")
    r2 = DiscoveryResult(brand="BrandB", official_name="Beta", display_name="Beta", fragrantica_url="https://fragrantica.pl/2")
    tab = DiscoveryTab()
    try:
        tab.append_result(r1)
        tab.append_result(r2)
        tab._table.selectAll()
        row0_name = tab._table.item(0, 0).text()
        tab._table.setRowHidden(1, True)
        selected = tab._selected_results()
        assert len(selected) == 1
        assert selected[0].display_name in row0_name
    finally:
        tab.close()


def test_wave3_export_tab_finds_text_beyond_preview_truncation() -> None:
    _app()
    tab = ExportTab(lambda _lt: [], lambda: "Test")
    try:
        tab._last_full_text = ("A" * 160_000) + " IGŁA_NA_KOŃCU"
        tab._preview_edit.setPlainText(tab._last_full_text[:150_000])
        tab._preview_search.setText("IGŁA_NA_KOŃCU")
        tab._on_find_in_preview()
        assert "Poza podglądem" in tab._find_status_lbl.text()
    finally:
        tab.close()


def test_wave4_health_auditor_polish_labels_and_undo_resets_fixed_any(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "aud.db")
    try:
        db.add_perfume(Perfume(name="Broken Img", list_type="owned", image_local_path=str(tmp_path / "missing.jpg")))
        dlg = HealthAuditorDialog(db)
        try:
            assert dlg._flt_sev.itemText(1) == "Wysoka"
            assert dlg._flt_cat.itemText(1) == "Duplikat"
            dlg._on_autofix_all()
            assert dlg.fixed_any is True
            dlg._on_undo_last_fix()
            assert dlg.fixed_any is False
        finally:
            dlg.close()
    finally:
        db.close()


def test_wave4_batch_tracker_validates_dates_and_undoes_status(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(tmp_path / "batch.db")
    try:
        p = db.add_perfume(Perfume(name="Batch Test", list_type="owned"))
        b = db.add_batch_record(BatchRecord(perfume_id=int(p.id or 0), batch_code="B1", status="resting"))
        dlg = BatchTrackerDialog(db, [p])
        try:
            dlg._chk_prod.setChecked(True)
            dlg._chk_open.setChecked(True)
            dlg._prod_date.setDate(QDate(2026, 6, 1))
            dlg._open_date.setDate(QDate(2026, 5, 1))
            dlg._on_submit_batch(confirm=False)
            assert "wcześniejsza" in dlg._status_lbl.text()

            dlg._table.selectRow(0)
            dlg._on_quick_status("ready")
            assert db.get_batch_record(int(b.id or 0)).status == "ready"
            dlg._on_undo()
            assert db.get_batch_record(int(b.id or 0)).status == "resting"
        finally:
            dlg.close()
    finally:
        db.close()


def test_wave4_link_dialog_clears_candidates_and_supports_revert() -> None:
    _app()
    p = Perfume(id=1, name="Test Scent", fragrantica_url="https://www.fragrantica.pl/perfumy/Test-1.html")
    dlg = ManageLinksDialog(p)
    try:
        dlg._cand_list.addItem("Stary wynik")
        next_idx = (dlg._search_source_combo.currentIndex() + 1) % dlg._search_source_combo.count()
        dlg._search_source_combo.setCurrentIndex(next_idx)
        assert dlg._cand_list.count() == 0

        dlg._frag_edit.setText("https://www.fragrantica.com/perfume/Test-1.html")
        assert not dlg._btn_save.isEnabled()
        assert "Fragrantica.pl" in dlg._validation_lbl.text()

        dlg._frag_edit.setText("https://www.fragrantica.pl/perfumy/Test-1.html")
        dlg._frag_en_edit.setText("https://www.fragrantica.com/perfume/Test-1.html")
        assert dlg._btn_save.isEnabled()

        dlg._frag_edit.setText("https://invalid.example.org/foo")
        assert not dlg._btn_save.isEnabled()
        assert not dlg._btn_save_only.isEnabled()
    finally:
        dlg.close()


def test_wave4_declutter_confirms_hidden_bulk_and_undoes_single_toggle() -> None:
    _app()
    toggled: list[int] = []
    tagged_state: set[int] = set()

    def _toggle(pid: int) -> bool:
        toggled.append(pid)
        if pid in tagged_state:
            tagged_state.discard(pid)
            return False
        tagged_state.add(pid)
        return True

    items = [Perfume(id=i + 1, name=f"Forgotten {i}", list_type="owned") for i in range(45)]
    dlg = DeclutterDialog(items, on_toggle_sell_tag=_toggle)
    try:
        dlg._tabs.setCurrentIndex(1)
        with patch("src.ui.declutter_dialog.show_plain_message", return_value=QMessageBox.StandardButton.No) as m_box:
            dlg._bulk_set_visible_sell_tag(True, confirm=True)
            assert m_box.called
            assert toggled == []

        dlg._on_tag_sell_clicked(1)
        assert 1 in dlg._sell_tagged_ids
        assert not dlg._btn_bulk_undo.isHidden()
        dlg._undo_bulk_tag()
        assert 1 not in dlg._sell_tagged_ids
    finally:
        dlg.close()


def test_wave4_nose_trainer_clue_disabled_after_reveal() -> None:
    _app()
    p1 = Perfume(id=1, name="Alpha", brand="HouseA", notes=Perfume().notes)
    p2 = Perfume(id=2, name="Beta", brand="HouseB", notes=Perfume().notes)
    dlg = NoseTrainerDialog([p1, p2])
    try:
        dlg._reveal_answer()
        assert dlg._answer_revealed is True
        assert not dlg._btn_clue.isEnabled()
        assert "• " in dlg._clues_lbl.text()
        orig_txt = dlg._clues_lbl.text()
        dlg._reveal_next_clue()
        assert dlg._clues_lbl.text() == orig_txt
    finally:
        dlg.close()


def test_wave4_calendar_export_dynamic_shuffle_seed() -> None:
    _app()
    items = [Perfume(id=i + 1, name=f"Scent {i}", list_type="owned") for i in range(6)]
    dlg = CalendarExportDialog(items)
    try:
        dlg._chk_shuffle.setChecked(True)
        seed1 = dlg._shuffle_seed
        assert isinstance(seed1, int)
        dlg._on_reroll_seed()
        assert isinstance(dlg._shuffle_seed, int)
        assert dlg._btn_reroll.isEnabled()
        assert "Podsumowanie:" in dlg._summary_lbl.text()
    finally:
        dlg.close()


def test_wave4_compare_dialog_sends_owned_subset_to_arena_and_shelf_season_order() -> None:
    _app()
    p1 = Perfume(id=1, name="Owned A", list_type="owned", metrics=PerformanceMetrics(seasons={"spring": 80.0}))
    p2 = Perfume(id=2, name="Owned B", list_type="owned", metrics=PerformanceMetrics(seasons={"winter": 90.0}))
    p3 = Perfume(id=3, name="Shop C", list_type="shop", metrics=PerformanceMetrics(seasons={"autumn": 85.0}))
    p4 = Perfume(id=4, name="Owned D", list_type="owned", metrics=PerformanceMetrics(seasons={"summer": 88.0}))
    p5 = Perfume(id=5, name="Extra E", list_type="owned")

    dlg = ComparePerfumesDialog([p1, p2, p3, p4, p5])
    try:
        assert dlg._truncated_count == 1
        assert len(dlg._perfumes) == 4
    finally:
        dlg.close()

    groups = [lbl for lbl, _ in _group_perfumes([p1, p2, p3, p4], "season")]
    assert groups == ["❄ Zima", "🌸 Wiosna", "☀ Lato", "🍂 Jesień"]


def test_wave4_shopping_cart_price_history_dupe_gift_sotd_quick_checks(tmp_path: Path) -> None:
    _app()
    p1 = Perfume(id=1, name="Cart Item", list_type="shop", shop_id=1, shop_name="S1", item_kind="Odlewka", price="50 zł", volume="10 ml")
    cart = ShoppingCartDialog([p1])
    try:
        assert cart._table.columnCount() == 10
    finally:
        cart.close()

    ph = PriceHistoryDialog("Test", [{"id": 1, "recorded_at": "2026-01-01T10:00:00", "price_pln": 200.0, "volume_ml": 100.0, "per_100ml": 200.0}])
    try:
        assert ph._table.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection
    finally:
        ph.close()

    added: list[int] = []
    dupe = DupeFinderDialog([p1, Perfume(id=2, name="Twin", list_type="owned")], on_add_wishlist=lambda pf: added.append(int(pf.id or 0)))
    try:
        assert hasattr(dupe, "_btn_set_target")
    finally:
        dupe.close()

    db = PerfumeDatabase(tmp_path / "gift.db")
    try:
        gift = GiftConciergeDialog(db, [p1])
        try:
            gift._name_edit.clear()
            gift._on_save_recipient()
            assert "Podaj nazwę" in gift._status_lbl.text()
        finally:
            gift.close()

        sotd = SotdDialog(db, [p1])
        try:
            sotd._chk_full_bottles.setChecked(True)
            assert db.get_setting(sotd._full_bottles_setting_key(), "") == "1"
            assert sotd._weather_city_edit.isClearButtonEnabled()
        finally:
            sotd.close()
    finally:
        db.close()
