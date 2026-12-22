"""Testy regresyjne dla wdrożeń Fazy 2 (P-10, A-01, A-02, A-03, A-05, A-06, U-13)."""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from src.database import PerfumeDatabase
from src.db_backup_mixin import (
    cleanup_orphan_images_from_file,
    create_daily_backup_from_file,
    vacuum_database_file,
)
from src.db_schema import atomic_sqlite_backup
from src.models import REMAINING_PCT_PRESETS, Perfume, Shop, UserProfile, days_since_date
from src.profile_compare import (
    build_accord_vector,
    build_collection_accord_vector,
    build_collection_note_vector,
    build_note_vector,
)
from src.ui.async_tasks import run_in_thread_pool
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.main_window import MainWindow
from src.ui.main_window_batch_mixin import MainWindowBatchMixin
from src.ui.main_window_sync_mixin import MainWindowSyncMixin
from src.ui.parfumo_sync_dialog import (
    FragranticaAutoSyncDialog,
    ParfumoAutoSyncDialog,
    _BaseBrowserAutoSyncDialog,
)
from src.ui.profile_widgets import ProfileTileCard, SidebarProfileCard
from src.ui.shop_dialogs import ALL_SHOPS_ID
from src.ui.shop_tab import ShopTab


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_async_runnable_success_and_error() -> None:
    _app()
    ok_results: list[object] = []
    err_results: list[str] = []

    run_in_thread_pool(lambda: 42, on_success=ok_results.append)
    run_in_thread_pool(lambda: (_ for _ in ()).throw(ValueError("boom")), on_error=err_results.append)
    QThreadPool.globalInstance().waitForDone(5000)
    QApplication.processEvents()

    assert ok_results == [42]
    assert err_results == ["boom"]


def test_file_backup_vacuum_and_orphan_cleanup_helpers(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    db = PerfumeDatabase(db_path)
    try:
        db.add_perfume(Perfume(name="Dior Sauvage", list_type="owned"))
        stale_img = db.images_dir / "bottle_stale.jpg"
        stale_img.write_bytes(b"fake")
        old_ts = stale_img.stat().st_mtime - 3600
        os.utime(stale_img, (old_ts, old_ts))

        atomic_out = tmp_path / "manual_atomic.db"
        conn = sqlite3.connect(str(db_path))
        try:
            atomic_sqlite_backup(conn, atomic_out)
        finally:
            conn.close()
        assert atomic_out.is_file() and atomic_out.stat().st_size > 0
        assert not list(tmp_path.glob("*.tmp"))

        daily = create_daily_backup_from_file(db_path, max_backups=2)
        assert daily is not None and daily.is_file()

        vacuum_database_file(db_path)
        removed = cleanup_orphan_images_from_file(db_path, db.images_dir, min_age_seconds=60.0)
        assert removed == 1
        assert not stale_img.exists()
    finally:
        db.close()


def test_shared_helpers_and_vector_aliases() -> None:
    assert REMAINING_PCT_PRESETS[0][0] == 100
    assert REMAINING_PCT_PRESETS[-1][0] == 0
    assert days_since_date("2026-05-01T12:00:00", datetime(2026, 5, 5, 10, 0, tzinfo=UTC)) == 4
    assert days_since_date("not-a-date", datetime(2026, 5, 5, 10, 0, tzinfo=UTC)) is None
    assert build_accord_vector is build_collection_accord_vector
    assert build_note_vector is build_collection_note_vector


def test_auto_sync_dialogs_share_base_and_wrap_labels() -> None:
    _app()
    assert issubclass(ParfumoAutoSyncDialog, _BaseBrowserAutoSyncDialog)
    assert issubclass(FragranticaAutoSyncDialog, _BaseBrowserAutoSyncDialog)
    p = Perfume(id=1, name="Creed Aventus")
    dlg_p = ParfumoAutoSyncDialog([p], scope_label="Test", bridge_running=True, bridge_url="http://127.0.0.1:47621")
    dlg_f = FragranticaAutoSyncDialog([p], scope_label="Test", bridge_running=True, bridge_url="http://127.0.0.1:47621")
    assert dlg_p._summary_lbl.wordWrap()
    assert dlg_f._summary_lbl.wordWrap()
    assert dlg_f._bridge_status_lbl.wordWrap()
    dlg_p.close()
    dlg_f.close()


def test_detail_panel_price_history_provider_decoupled() -> None:
    _app()
    panel = PerfumeDetailPanel()
    called_with: list[tuple[int, int]] = []

    def _provider(pid: int, limit: int) -> list[dict]:
        called_with.append((pid, limit))
        return [{"price_pln": 200.0, "volume_ml": 100.0, "per_100ml": 200.0, "recorded_at": "2026-05-01T10:00:00"}]

    panel.set_price_history_provider(_provider)
    panel.set_perfume(Perfume(id=7, name="Test"))
    assert called_with == [(7, 50)]
    assert panel._btn_price_history.text() == "📈 Historia (1)"
    panel.close()


def test_profile_widget_tooltip_and_polish_plural() -> None:
    _app()
    long_prof = UserProfile(id=1, name="Bardzo Dluga Nazwa Profilu", owned_count=2, shop_count=3, shops_count=1)
    card = SidebarProfileCard(long_prof)
    assert "Bardzo Dluga Nazwa Profilu" in card.toolTip()
    tile = ProfileTileCard(long_prof, is_current=True, can_delete=False)
    labels_txt = " ".join(lbl.text() for lbl in tile.findChildren(type(card._name_lbl)))
    assert "3 w sklepie" in labels_txt

    multi_shop = UserProfile(id=2, name="Jan", owned_count=1, shop_count=5, shops_count=3)
    tile2 = ProfileTileCard(multi_shop, is_current=False, can_delete=True)
    labels_txt2 = " ".join(lbl.text() for lbl in tile2.findChildren(type(card._name_lbl)))
    assert "3 sklepy (5)" in labels_txt2
    card.close()
    tile.close()
    tile2.close()


def test_main_window_mixins_and_all_shops_hides_rank_badges() -> None:
    _app()
    assert issubclass(MainWindow, MainWindowBatchMixin)
    assert issubclass(MainWindow, MainWindowSyncMixin)
    tab = ShopTab(get_owned_cb=lambda: [], get_wishlist_cb=lambda: [])
    s1 = Shop(id=1, profile_id=1, name="S1")
    s2 = Shop(id=2, profile_id=1, name="S2")
    p1 = Perfume(id=1, name="A", list_type="shop", shop_id=1, shop_name="S1", rank_position=0)
    p2 = Perfume(id=2, name="B", list_type="shop", shop_id=2, shop_name="S2", rank_position=0)
    tab.load_shop([p1, p2], haystack_cache={}, shops=[s1, s2], active_shop_id=ALL_SHOPS_ID)
    assert tab.shop_list._delegate.show_shop_badges is True
    assert tab.shop_list._delegate.show_rank_badges is False
    tab.close()
