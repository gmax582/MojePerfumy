"""Testy GUI i regresyjne dla 7 usprawnień QoL Runda 2 (v5)."""

from __future__ import annotations

import os
from pathlib import Path

from src.database import PerfumeDatabase
from src.models import PerformanceMetrics, Perfume


def test_gui_qol_v5_all_seven_upgrades(tmp_path: Path):
    """Weryfikuje wszystkie 7 usprawnień z qol_plan_v2.md (BulkImport, Diagnostics, ParfumoSync, ShareCard, Dedupe, ProfileCompare, ShopTab)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.bulk_import_tab import BulkImportTab  # noqa: PLC0415
    from src.ui.diagnostics_dialog import DiagnosticsDialog  # noqa: PLC0415
    from src.ui.parfumo_sync_dialog import ParfumoAutoSyncDialog  # noqa: PLC0415
    from src.ui.profile_compare_dialog import ProfileCompareDialog  # noqa: PLC0415
    from src.ui.share_card_renderer import ShareCardConfigDialog  # noqa: PLC0415
    from src.ui.shop_tab import ShopTab  # noqa: PLC0415
    from src.ui.wishlist_tab import WishlistAndDedupeTab  # noqa: PLC0415

    _app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "qol_v5.db")
    try:
        prof1 = db.get_active_profile()
        prof2 = db.create_profile("Domownik")

        # 1. BulkImportTab: domyślna forma i pojemność uzupełnia linie bez nich
        bulk = BulkImportTab(get_existing_cb=lambda _lt: [])
        idx_odl = bulk._default_kind_combo.findData("Odlewka")
        bulk._default_kind_combo.setCurrentIndex(idx_odl)
        bulk._default_vol_edit.setText("2ml")
        bulk._input_edit.setPlainText("Dior Sauvage\nLattafa Asad 100ml flakon")
        bulk.refresh_preview()
        assert len(bulk._parsed_entries) == 2
        assert bulk._parsed_entries[0].extracted_kind == "Odlewka"
        assert bulk._parsed_entries[0].extracted_volume == "2ml"
        assert bulk._parsed_entries[1].extracted_volume == "100ml"

        # 2. DiagnosticsDialog: reset Circuit Breakera, filtr WARNING/ERROR, kopiowanie raportu
        reset_called = []
        diag = DiagnosticsDialog(
            db_path=tmp_path / "qol_v5.db",
            active_profile=prof1,
            profiles_count=2,
            owned_count=1,
            wishlist_count=0,
            circuit_blocks={"fragrantica.com": (120.0, "HTTP 403")},
            db=db,
            reset_circuit_blocks_cb=lambda: (reset_called.append(1) or 1),
        )
        diag._on_reset_circuit_blocks()
        assert len(reset_called) == 1
        assert "zresetowano" in diag._info_lbl.text()
        diag._chk_warn_only.setChecked(True)
        diag._copy_diagnostic_report()
        assert "Skopiowano" in diag._btn_copy_diag.text()

        # 3. ParfumoAutoSyncDialog: tryb pełnego odświeżenia + limit partii
        p_list = [
            Perfume(
                id=i,
                name=f"Perfum {i}",
                metrics=PerformanceMetrics(
                    parfumo_scent=8.0, parfumo_scent_votes=100, parfumo_longevity=8.0, parfumo_masculine=60.0, parfumo_modern=70.0
                ),
            )
            for i in range(1, 25)
        ]
        sync_dlg = ParfumoAutoSyncDialog(p_list, scope_label="Kolekcja", bridge_running=True, bridge_url="http://127.0.0.1:47621")
        assert len(sync_dlg.selected_items) == 0  # wszystkie już mają oceny
        sync_dlg._rb_all_refresh.setChecked(True)
        assert len(sync_dlg.selected_items) == 24
        idx_15 = sync_dlg._limit_combo.findData(15)
        sync_dlg._limit_combo.setCurrentIndex(idx_15)
        assert len(sync_dlg.selected_items) == 15

        # 4. ShareCardConfigDialog + ExportTab._on_export_share_png
        sc_dlg = ShareCardConfigDialog(default_title="Arena TOP", default_theme="light")
        assert sc_dlg.selected_palette().name == "light"
        sc_dlg.count_combo.setCurrentIndex(2)
        assert sc_dlg.selected_count() == 10

        from unittest.mock import patch  # noqa: PLC0415

        from src.ui.export_tab import ExportTab  # noqa: PLC0415

        exp_tab = ExportTab(get_perfumes_cb=lambda lt: [p_list[0]] if lt == "owned" else [])
        with patch("src.ui.share_card_renderer.ShareCardConfigDialog.exec", return_value=ShareCardConfigDialog.DialogCode.Accepted), patch.object(
            ShareCardConfigDialog, "action_mode", "copy", create=True
        ):
            # Weryfikuje że _on_export_share_png wywołuje _current_perfumes() bez AttributeError
            orig_init = ShareCardConfigDialog.__init__

            def _init_copy(self_d, *a, **kw):
                orig_init(self_d, *a, **kw)
                self_d.action_mode = "copy"

            with patch.object(ShareCardConfigDialog, "__init__", _init_copy):
                exp_tab._on_export_share_png()

        # 5. WishlistAndDedupeTab: filtr czystej listy i suma cen w nagłówku
        wl_tab = WishlistAndDedupeTab(get_owned_cb=lambda: [], get_wishlist_cb=lambda: [])
        wl_tab._store_input.setPlainText("Dior Sauvage 100ml - 300 zł\nLattafa Asad 100ml - 100 zł")
        wl_tab.run_deduplication()
        assert "~400 zł" in wl_tab._kept_hdr.text()
        wl_tab._kept_search.setText("Lattafa")
        assert wl_tab._kept_table.isRowHidden(0) is True
        assert wl_tab._kept_table.isRowHidden(1) is False
        assert "~100 zł" in wl_tab._kept_hdr.text()

        # 6. ProfileCompareDialog: filtr wierszy i kopiowanie podsumowania
        db.add_perfume(Perfume(name="Dior Homme", list_type="owned"))
        assert prof2.id is not None
        db.add_perfume(Perfume(name="Dior Homme", list_type="owned"), profile_id=prof2.id)
        db.add_perfume(Perfume(name="Creed Aventus", list_type="owned"), profile_id=prof2.id)
        pc_dlg = ProfileCompareDialog(db, prof1, [prof2])
        pc_dlg._table_filter_edit.setText("Aventus")
        pc_dlg._on_copy_summary()
        assert "Skopiowano" in pc_dlg._btn_copy_summary.text()

        # 7. ShopTab: filtr Okazje vs PerfumeHub i kopiowanie listy
        shop_tab = ShopTab(get_owned_cb=lambda: [], get_wishlist_cb=lambda: [])
        p_deal = Perfume(
            id=1,
            name="Okazja",
            list_type="shop",
            shop_name="S1",
            price="200 zł",
            volume="100ml",
            metrics=PerformanceMetrics(perfumehub_price_per_100ml=300.0),
        )
        p_exp = Perfume(
            id=2,
            name="Drogi",
            list_type="shop",
            shop_name="S1",
            price="350 zł",
            volume="100ml",
            metrics=PerformanceMetrics(perfumehub_price_per_100ml=300.0),
        )
        shop_tab._all_shop = [p_deal, p_exp]
        idx_deals = shop_tab.status_filter.findData("deals_ph")
        shop_tab.status_filter.setCurrentIndex(idx_deals)
        assert [p.id for p in shop_tab._last_shown] == [1]
        shop_tab._copy_shown_offers()
        assert "Skopiowano (1)" in shop_tab._btn_copy_filtered.text()
    finally:
        db.close()
