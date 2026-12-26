"""Testy regresji dla 16-punktowego planu ulepszeń UX i spójności (audyt v3)."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMenu, QMessageBox

from src.database import PerfumeDatabase
from src.deduplicator import deduplicate_store_list
from src.discovery import DiscoveryResult
from src.models import PerformanceMetrics, Perfume, Shop
from src.ranking_engine import RankingSessionItem
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.discovery_tab import DiscoveryTab
from src.ui.main_window import MainWindow
from src.ui.perfume_actions import build_perfume_context_menu, exec_batch_context_menu
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.shopping_cart_dialog import ShoppingCartDialog
from src.ui.sotd_dialog import SotdDialog
from src.ui.wear_log_tab import WearLogTab
from src.ui.widgets.notes_timeline import PerfumeNotesTimelineWidget
from src.ui.wishlist_tab import WishlistAndDedupeTab


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_v3_notes_timeline_add_undo_auto_deduct_and_duplicate_guard() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Dior Homme", list_type="owned", volume="100ml", remaining_pct=100))
        assert p.id is not None
        pid = db.active_profile_id
        db.set_setting(f"auto_deduct_sprays_p{int(pid)}", "1")
        db.set_setting(f"ledger_sprays_per_wear_p{int(pid)}", "10")

        tl = PerfumeNotesTimelineWidget()
        tl.set_database(db)
        tl.set_context(p.id, perfume_title=p.display_title)
        updated_ids: list[int] = []
        tl.perfumeUpdated.connect(updated_ids.append)

        tl._on_log_start_clicked()
        assert len(db.list_perfume_notes(p.id)) == 1
        assert updated_ids == [p.id]
        after_start = db.get_perfume(p.id)
        assert after_start is not None and after_start.remaining_pct == 99

        # Drugi start tego samego dnia musi poprosić o potwierdzenie — odmowa blokuje duplikat
        with patch("src.ui.widgets.notes_timeline.show_plain_message", return_value=QMessageBox.StandardButton.No) as m_dup:
            tl._on_log_start_clicked()
            assert m_dup.called
        assert len(db.list_perfume_notes(p.id)) == 1

        # Cofnięcie 1-kliknięciowego dodania usuwa wpis i przywraca poprzedni procent flakonu
        tl._on_undo_delete_entry()
        assert len(db.list_perfume_notes(p.id)) == 0
        reverted = db.get_perfume(p.id)
        assert reverted is not None and reverted.remaining_pct == 100
    finally:
        db.close()


def test_v3_detail_panel_urlless_ph_chips_similar_smart_match_and_vol_undo() -> None:
    _app()
    panel = PerfumeDetailPanel()
    owned = [Perfume(id=1, name="Dior Sauvage EDP", official_name="Sauvage Eau de Parfum", list_type="owned")]
    wl = [Perfume(id=2, name="Creed Aventus", list_type="wishlist")]
    panel.set_owned_perfumes_provider(lambda: owned)
    panel.set_wishlist_perfumes_provider(lambda: wl)

    p = Perfume(
        id=10,
        name="Test Bottle",
        list_type="owned",
        volume="50ml",
        price="200 zł",
        similar_perfumes=["Dior Sauvage Eau de Parfum", "Creed Aventus", "Unknown Fragrance"],
        metrics=PerformanceMetrics(
            perfumehub_price_pln=300.0,
            perfumehub_volume_ml=100.0,
            perfumehub_price_per_100ml=300.0,
            perfumehub_variants=[{"label": "100 ml", "volume_ml": 100.0, "price_pln": 300.0, "per_100ml": 300.0, "url": ""}],
        ),
    )
    snapshots: list[tuple[dict[str, object], str]] = []
    panel.userFieldUndoSnapshot.connect(lambda _p, prev, lbl: snapshots.append((dict(prev), lbl)))
    panel.set_perfume(p)
    _app().processEvents()

    # Warianty bez URL renderują się jako klikalne chipy (nie martwy tekst)
    assert panel._price_variants_flow.count() == 1
    assert panel._price_variants_holder.isHidden() is False

    # Podobne wykorzystują PerfumeMatchIndex (smart match)
    chip_texts = [panel._similar_flow.itemAt(i).widget().text() for i in range(panel._similar_flow.count())]
    assert any(t.startswith("✓ ") for t in chip_texts)
    assert any(t.startswith("☆ ") for t in chip_texts)

    # Preset pojemności emituje userFieldUndoSnapshot
    panel._apply_volume_preset("100ml")
    assert snapshots and snapshots[-1][0] == {"volume": "50ml"}

    # Akcje Kapsuły i Partii w Narzędziach są widoczne dla owned
    assert panel._act_tool_capsule.isVisible() is True
    assert panel._act_tool_batch.isVisible() is True
    panel.close()


def test_v3_ppm_parity_atomic_tags_and_clipboard_dedupe() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="YSL Tuxedo", list_type="owned"))
        assert p.id is not None
        called_src: list[str] = []
        target_mock = MagicMock()
        target_mock.dragEnabled.return_value = True
        target_mock.count.return_value = 2
        menu = build_perfume_context_menu(
            QMenu(),
            db=db,
            current_profile_id=db.active_profile_id,
            perfume=p,
            list_type="owned",
            target_list=target_mock,
            palette=MagicMock(),
            on_manage_links=lambda _p: None,
            on_refresh=lambda _p: None,
            on_refresh_source=lambda _p, src: called_src.append(src),
            on_move_list=lambda _p: None,
            on_delete=lambda _p: None,
            show_toast=lambda _m: None,
            on_copy_by_mode=lambda _p, _m: None,
        )
        # Brak duplikatu "Nazwę zapachu" obok "Czysta nazwa"
        copy_menu = next(a.menu() for a in menu.actions() if a.menu() is not None and "Kopiuj" in a.text())
        labels = [a.text() for a in copy_menu.actions() if a.text()]
        assert "Nazwę zapachu" not in labels
        assert "Czysta nazwa" in labels
        # Podmenu odświeżania per źródło obecne w PPM pojedynczym
        ref_menu = next(a.menu() for a in menu.actions() if a.menu() is not None and "Odśwież" in a.text())
        assert any("Fragrantica" in a.text() for a in ref_menu.actions())

        # Atomowy kontrakt tagów w exec_batch_context_menu
        added_batches: list[list[str]] = []
        single_calls: list[str] = []

        def _fake_exec(self_menu: QMenu, *_args, **_kwargs):
            for act in self_menu.actions():
                sub = act.menu()
                if sub is not None and "Tagi" in act.text():
                    for a2 in sub.actions():
                        sub2 = a2.menu()
                        if sub2 is not None and "Dodaj tag" in a2.text():
                            for a3 in sub2.actions():
                                if "Własny tag" in a3.text():
                                    a3.trigger()
                elif sub is not None and "Odśwież" in act.text():
                    for a2 in sub.actions():
                        if "Parfumo" in a2.text():
                            a2.trigger()
            return None

        with (
            patch("src.ui.perfume_actions._prompt_tags_input", return_value=["Biuro", "Lato", "Słodki"]),
            patch("src.ui.perfume_actions.QMenu") as m_qmenu,
        ):
            real_menu = QMenu()
            real_menu.exec = lambda *a, **k: _fake_exec(real_menu, *a, **k)  # type: ignore[method-assign]
            m_qmenu.return_value = real_menu
            exec_batch_context_menu(
                QMenu(),
                db=db,
                current_profile_id=db.active_profile_id,
                count=2,
                global_pos=real_menu.pos(),
                list_type="owned",
                on_set_tier=lambda _t: None,
                on_set_kind=lambda _k: None,
                on_add_tag=lambda tg: single_calls.append(tg),
                on_add_tags=lambda tgs: added_batches.append(list(tgs)),
                on_refresh=lambda: None,
                on_refresh_source=lambda src: called_src.append(src),
                on_move_list=lambda: None,
                on_copy_to_profile=lambda _pid, _lt: None,
                on_delete=lambda: None,
                quick_tags=["Biuro"],
                item_kinds=["Flakon"],
            )
        assert added_batches == [["Biuro", "Lato", "Słodki"]]
        assert single_calls == []
        assert "parfumo" in called_src
    finally:
        db.close()


def test_v3_ranking_arena_undo_stack_pins_exclude_and_filters() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        items = [
            db.add_perfume(Perfume(name=f"Arena Perfume {i}", list_type="owned", user_tags=["Biuro" if i == 1 else "Wieczór"]))
            for i in range(1, 6)
        ]
        tab = RankingArenaTab(db, lambda _lt: items)
        tab._current_items = [
            RankingSessionItem(perfume_id=int(items[0].id), slot_index=0, spot_label="A", rank_place=1, note="Test note"),
            RankingSessionItem(perfume_id=int(items[1].id), slot_index=1, spot_label="B", rank_place=None, note=""),
            RankingSessionItem(perfume_id=int(items[2].id), slot_index=2, spot_label="C", rank_place=None, note=""),
        ]
        tab._render_current_cards()

        # Wykluczenie slotu z notatką pyta dokładnie raz; odmowa nie modyfikuje excluded_ids
        with patch("src.ui.ranking_arena_tab.show_plain_message", return_value=QMessageBox.StandardButton.No) as m_conf:
            tab._on_card_exclude_requested(0)
            assert m_conf.call_count == 1
        assert int(items[0].id) not in tab._excluded_ids

        # Tasowanie przenosi pinezki razem z perfumami
        pinned_pid = int(items[0].id)
        tab._slot_cards[0].set_pinned(True)
        tab._slot_cards[1].set_pinned(False)
        tab._slot_cards[2].set_pinned(False)
        tab._shuffle_current_slots()
        pinned_after = [it.perfume_id for idx, it in enumerate(tab._current_items) if tab._slot_cards[idx].is_pinned()]
        assert pinned_after == [pinned_pid]

        # _apply_winner_only_places zapisuje Undo wraz ze stanem allow_ties
        tab._chk_allow_ties.setChecked(False)
        tab._current_items[0].rank_place = 1
        tab._current_items[1].rank_place = None
        tab._current_items[2].rank_place = None
        tab._apply_winner_only_places()
        assert tab._chk_allow_ties.isChecked() is True
        tab._undo_last_round_change()
        assert tab._chk_allow_ties.isChecked() is False
        # Kolejne cofnięcie zdejmuje wcześniejsze tasowanie (wielokrokowy stos)
        tab._undo_last_round_change()
        assert tab._current_items[0].perfume_id == pinned_pid

        # Dynamiczny QComboBox tagów i pusty stan po filtrowaniu w Rankingu i Historii
        tab.mark_dirty()
        tab.refresh_if_dirty()
        assert hasattr(tab, "_ranking_tag_combo")
        tab._ranking_search_edit.setText("ZZZ_NONEXISTENT_QUERY")
        tab._apply_ranking_filters()
        assert tab._ranking_empty_lbl.isHidden() is False
        assert tab._btn_ranking_clear_filters.isHidden() is False
        tab._clear_ranking_filters()
        assert tab._ranking_empty_lbl.isHidden() is True
    finally:
        db.close()


def test_v3_shopping_cart_select_visible_undo_and_stale_hint() -> None:
    _app()
    shop = Shop(id=1, name="Notino", shipping_cost_pln=15.0)
    p1 = Perfume(id=1, name="Offer A", list_type="shop", shop_id=1, shop_name="Notino", volume="100ml", price="200 zł")
    p2 = Perfume(id=2, name="Offer B", list_type="shop", shop_id=1, shop_name="Notino", volume="100ml", price="250 zł")
    p3 = Perfume(id=3, name="Wishlist C", list_type="wishlist", volume="100ml", price="300 zł")
    dlg = ShoppingCartDialog([p1, p2, p3], shops=[shop], all_shop_perfumes=[p1, p2])
    try:
        dlg._extra_cost_spin.setValue(10.0)
        dlg._search_edit.setText("Offer")
        dlg._populate_table()
        dlg._on_select_visible()
        assert dlg.selected_ids() == [1, 2]
        assert "🚚 Wylicz wysyłkę" in dlg._ship_breakdown_lbl.text()

        # Cofnięcie po optimizerze przywraca poprzednie zaznaczenie i koszt wysyłki
        dlg._apply_optimizer_selection({3}, replace=True, shipping_pln=42.0)
        assert dlg.selected_ids() == [3]
        assert dlg.current_extra_cost() == 42.0
        dlg._on_undo_selection()
        assert dlg.selected_ids() == [1, 2]
        assert dlg.current_extra_cost() == 10.0
    finally:
        dlg.close()


def test_v3_sotd_shortcuts_10_and_lifo_undo() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        items = [db.add_perfume(Perfume(name=f"SOTD {i}", list_type="owned")) for i in range(1, 12)]
        dlg = SotdDialog(db, items)
        try:
            idx_10 = dlg._top_k_combo.findData(10)
            if idx_10 >= 0:
                dlg._top_k_combo.setCurrentIndex(idx_10)
                _app().processEvents()
            first_shown = list(dlg._last_shown_ids)
            assert len(first_shown) >= 2
            dismiss_id = first_shown[0]
            dlg._on_dismiss(dismiss_id)
            dlg._on_reroll_clicked()
            assert dlg._undo_actions_stack[-1] == "reroll"
            # Ctrl+Z powinien cofnąć OSTATNIĄ akcję (reroll), a nie starsze odrzucenie
            dlg._on_sotd_shortcut_undo()
            assert dismiss_id in dlg._dismissed_ids
            # Kolejne Ctrl+Z cofa odrzucenie
            dlg._on_sotd_shortcut_undo()
            assert dismiss_id not in dlg._dismissed_ids
        finally:
            dlg.close()
    finally:
        db.close()


def test_v3_bulk_import_and_dedupe_sorting_and_removed_counts() -> None:
    _app()
    tab = BulkImportTab(lambda _lt: [])
    tab._input_edit.setPlainText("Zebra 100ml 200 zł\nAlpha 50ml 150 zł\nMiddle 100ml")
    tab.refresh_preview()
    tab._on_preview_header_clicked(0)
    assert tab._table.item(0, 0).text().startswith("Alpha")
    tab._on_preview_header_clicked(5)
    assert tab._table.item(2, 5).text() in ("", "—")  # None zawsze na dole

    owned = [Perfume(id=1, name="Dior Sauvage", list_type="owned")]
    wl_tab = WishlistAndDedupeTab(lambda: owned, lambda: [])
    raw = "Dior Sauvage 100ml\nZebra 100ml 300 zł\nAlpha 50ml 100 zł"
    wl_tab._report = deduplicate_store_list(raw, owned_perfumes=owned, wishlist_perfumes=[])
    wl_tab._render_report()
    wl_tab._on_kept_header_clicked(0)
    assert wl_tab._report.kept[0].clean_name == "Alpha"
    wl_tab._removed_search.setText("ZZZ_NO_MATCH")
    wl_tab._apply_removed_table_filter()
    assert "(0/1:" in wl_tab._removed_hdr.text()
    assert wl_tab._btn_removed_clear.isHidden() is False
    wl_tab._clear_removed_filters()
    assert wl_tab._btn_removed_clear.isHidden() is True


def test_v3_deals_copy_8_cols_decant_overwrite_and_guarded_wishlist() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(
            Perfume(
                name="Xerjoff Naxos",
                list_type="wishlist",
                volume="100ml",
                metrics=PerformanceMetrics(perfumehub_price_per_100ml=750.0),
            )
        )
        assert p.id is not None
        db.upsert_price_alert(p.id, target_per_100ml=650.0, min_drop_pct=10.0, enabled=True)
        deals = DealsCenterDialog(db, [p])
        try:
            deals._on_copy_alerts_tab()
            clip_txt = QApplication.clipboard().text()
            lines = clip_txt.splitlines()
            assert len(lines) == 2
            hdr_cols = [c.strip() for c in lines[0].split("|")]
            val_cols = [c.strip() for c in lines[1].split("|")]
            assert len(hdr_cols) == 8 and len(val_cols) == 8
            assert "Cel zł/100ml" in hdr_cols
            assert "650" in val_cols[hdr_cols.index("Cel zł/100ml")]
        finally:
            deals.close()

        # DecantStudio: nadpisanie istniejącej oferty bez trybu edycji pyta i ma Undo
        own = db.add_perfume(Perfume(name="PDM Layton", list_type="owned", volume="125ml", remaining_pct=100))
        assert own.id is not None
        ds = DecantStudioDialog(db, [own])
        try:
            ds._ppm_spin.setValue(4.0)
            ds._keep_spin.setValue(20.0)
            ds._on_upsert_offer()
            ds._ppm_spin.setValue(9.0)
            with patch("src.ui.decant_studio_dialog.show_plain_message", return_value=QMessageBox.StandardButton.No):
                ds._on_upsert_offer()
            assert db.list_decant_offers()[0].price_per_ml == 4.0
            with patch("src.ui.decant_studio_dialog.show_plain_message", return_value=QMessageBox.StandardButton.Yes):
                ds._on_upsert_offer()
            assert db.list_decant_offers()[0].price_per_ml == 9.0
            ds._on_undo()
            assert db.list_decant_offers()[0].price_per_ml == 4.0
        finally:
            ds.close()

        # _copy_to_wishlist_guarded nie duplikuje istniejącej pozycji na Liście Życzeń
        win = MainWindow(db=db)
        try:
            shop_dup = db.add_perfume(Perfume(name="Xerjoff Naxos", list_type="shop"))
            win._reload_all()
            before_wl = len(win._wishlist_cache)
            win._copy_to_wishlist_guarded(shop_dup)
            assert len(win._wishlist_cache) == before_wl
            # Skopiowanie nowej pozycji tworzy Undo
            fresh_shop = db.add_perfume(Perfume(name="Amouage Reflection", list_type="shop"))
            win._reload_all()
            win._copy_to_wishlist_guarded(fresh_shop)
            assert len(win._wishlist_cache) == before_wl + 1
            win._undo_last_action()
            assert len(win._wishlist_cache) == before_wl
        finally:
            win.close()
    finally:
        db.close()


def test_v3_wear_log_undo_range_pref_and_discovery_badge_refresh() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="Bleu de Chanel", list_type="owned", volume="100ml", remaining_pct=100))
        assert p.id is not None
        wl = WearLogTab(lambda: db.list_perfumes(None), db.list_all_perfume_notes)
        wl.set_database(db)
        idx_90 = wl._range_combo.findData(90)
        wl._range_combo.setCurrentIndex(idx_90)
        assert db.get_setting(wl._range_pref_key(), "") == "90"

        wl2 = WearLogTab(lambda: db.list_perfumes(None), db.list_all_perfume_notes)
        wl2.set_database(db)
        assert wl2._range_combo.currentData() == 90

        # Cofnięcie edycji wpisu w WearLogTab
        note = db.add_perfume_note(p.id, "Pierwotna notatka", entry_type="note")
        assert note.id is not None
        wl.refresh()
        db.update_perfume_note(note.id, "Zmieniona notatka", entry_type="note")
        wl._deleted_batches.append(("edit", note))  # type: ignore[arg-type]
        wl._undo_last_delete()
        assert db.list_perfume_notes(p.id)[0].content == "Pierwotna notatka"

        # DiscoveryTab: refresh_existing_badges odświeża [Masz]/[Życzenia] i odblokowuje ponowne dodanie
        from src.deduplicator import PerfumeMatchIndex  # noqa: PLC0415

        state_wl: list[Perfume] = [Perfume(id=50, name="Unique Discovery Gem", list_type="wishlist")]
        dtab = DiscoveryTab(
            get_owned_cb=lambda: [],
            get_wishlist_cb=lambda: state_wl,
            get_all_shop_cb=lambda: [],
            get_match_index_cb=lambda lt: PerfumeMatchIndex(state_wl if lt == "wishlist" else []),
        )
        res = DiscoveryResult(
            display_name="Unique Discovery Gem",
            official_name="Unique Discovery Gem",
            brand="House",
            fragrantica_url="https://example.com/g",
        )
        dtab.append_result(res)
        dtab._added_keys_by_list.setdefault("wishlist", set()).add(dtab._result_dedupe_key(res))
        assert "[Życzenia]" in dtab._table.item(0, 0).text()

        # Po usunięciu z Listy Życzeń badge znika i klucz zostaje odblokowany
        state_wl.clear()
        dtab.refresh_existing_badges()
        assert "[Życzenia]" not in dtab._table.item(0, 0).text()
        assert dtab._result_dedupe_key(res) not in dtab._added_keys_by_list.get("wishlist", set())
        dtab.close()
    finally:
        db.close()
