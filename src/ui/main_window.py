"""Główne okno aplikacji MojePerfumy (PySide6)."""

from __future__ import annotations

import base64
import contextlib
import copy
import json
import os
import sqlite3
from collections import OrderedDict
from typing import Any

from PySide6.QtCore import QByteArray, QPoint, Qt, QThreadPool, QTimer
from PySide6.QtGui import QCloseEvent, QKeySequence, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.backup_merge import apply_backup_plan, plan_backup_import
from src.collection_filter import normalize_search_text
from src.database import DeletedPerfumeSnapshot, PerfumeDatabase
from src.db_backup_mixin import create_daily_backup_from_file
from src.deduplicator import PerfumeMatchIndex
from src.discovery import DiscoveryResult, build_perfume_from_discovery
from src.lan_companion import LanCompanionServer
from src.logging_config import get_logger
from src.models import (
    DEFAULT_SHOP_NAME,
    ITEM_KINDS,
    CleanedPerfumeEntry,
    Perfume,
    Shop,
    UserProfile,
)
from src.name_cleaner import clean_perfume_line
from src.parfumo_bridge import (
    DEFAULT_BRIDGE_PORT,
    ParfumoBridgeServer,
)
from src.ui.async_tasks import run_in_thread_pool
from src.ui.batch_action_bar import BatchActionBar
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.collection_tab import CollectionTab
from src.ui.detail_panel import QUICK_TAGS, PerfumeDetailPanel
from src.ui.diagnostics_dialog import DiagnosticsDialog
from src.ui.discovery_tab import DiscoveryTab
from src.ui.export_tab import ExportTab
from src.ui.link_dialog import ManageLinksDialog, cleanup_detached_search_threads
from src.ui.main_window_batch_mixin import MainWindowBatchMixin
from src.ui.main_window_features_mixin import MainWindowFeaturesMixin
from src.ui.main_window_sync_mixin import MainWindowSyncMixin
from src.ui.perfume_actions import (
    confirm_delete_perfume,
    copy_perfume_to_other_profile,
    exec_batch_context_menu,
    exec_perfume_context_menu,
)
from src.ui.profile_compare_dialog import ProfileCompareDialog
from src.ui.profile_dialogs import ProfileEditorDialog, ProfilePickerDialog, prompt_pin_if_needed
from src.ui.profile_widgets import SidebarProfileCard
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.shop_tab import ALL_SHOPS_ID, NEW_SHOP_SENTINEL, ShopTab
from src.ui.stats_tab import StatsTab
from src.ui.theme import build_stylesheet, get_palette
from src.ui.undo_controller import UndoController
from src.ui.widgets import (
    DraggablePerfumeList,
    PixmapCache,
    ToastNotification,
    escape_qt_mnemonic,
    plain_tooltip,
    set_plain_text_format,
    show_plain_message,
)
from src.ui.wishlist_tab import WishlistAndDedupeTab
from src.ui.workers import EnrichmentWorker

_log = get_logger("ui.main_window")
_LIST_GENITIVE_LABELS: dict[str, str] = {
    "owned": "Mojej Kolekcji",
    "wishlist": "Listy Życzeń",
    "shop": "Oferty sklepu",
}

# Trzyma referencje do workerów, które nie zakończyły się przed zamknięciem okna (chroni przed abortem QThread)
_DETACHED_WORKERS: set[EnrichmentWorker] = set()


def _release_detached_worker(worker: EnrichmentWorker) -> None:
    _DETACHED_WORKERS.discard(worker)
    worker.deleteLater()


class MainWindow(MainWindowFeaturesMixin, MainWindowBatchMixin, MainWindowSyncMixin, QMainWindow):
    """Główne okno aplikacji: nawigacja, koordynacja zakładek, profili i kolejki wzbogacania."""

    def __init__(self, db: PerfumeDatabase | None = None) -> None:
        super().__init__()
        self.db = db or PerfumeDatabase()
        self.db.reset_stuck_fetching(all_profiles=True)
        QTimer.singleShot(250, self, self._run_deferred_orphan_cleanup)

        self._current_profile: UserProfile = self.db.get_active_profile()
        self._theme_mode = self._current_profile.theme
        self._palette = get_palette(self._theme_mode)
        self._brand_catalog_cache: OrderedDict[str, list[tuple[str, str]]] = OrderedDict()
        self._reminder_timer = None
        self._reminder_message: str = ""
        self._reminder_timers: dict[int, tuple[QTimer, str]] = {}
        self._next_reminder_id: int = 1
        self._recent_perfume_ids: list[int] = []

        self._update_window_title()
        self.resize(1380, 860)
        self.setMinimumSize(1060, 680)

        self.worker = EnrichmentWorker(
            images_dir=str(self.db.images_dir),
            catalog_cache=self._brand_catalog_cache,
            parent=self,
        )
        self.worker.job_started.connect(self._on_worker_started)
        self.worker.job_progress.connect(self._on_worker_progress)
        self.worker.job_finished.connect(self._on_worker_finished)
        self.worker.batch_cancelled.connect(self._on_worker_cancelled)
        self.worker.queue_idle.connect(self._on_worker_idle)
        self.worker.start()

        self.parfumo_bridge = ParfumoBridgeServer(parent=self)
        self.parfumo_bridge.parfumoDataReceived.connect(self._on_bridge_parfumo_data)
        self.parfumo_bridge.fragranticaDataReceived.connect(self._on_bridge_fragrantica_data)
        self.parfumo_bridge.syncProgressChanged.connect(self._on_parfumo_sync_progress)
        self.parfumo_bridge.syncFinished.connect(self._on_parfumo_sync_finished)
        if str(self.db.db_path) != ":memory:" and not os.environ.get("PYTEST_CURRENT_TEST"):
            self.parfumo_bridge.start(DEFAULT_BRIDGE_PORT)

        self.lan_companion = LanCompanionServer(parent=self)
        self.lan_companion.wearLogged.connect(self._on_lan_wear_logged)
        self.lan_companion.wishlistAddRequested.connect(self._on_lan_wishlist_add)

        self._owned_cache: list[Perfume] = []
        self._wishlist_cache: list[Perfume] = []
        self._shop_cache: list[Perfume] = []
        self._shops_cache: list[Shop] = []
        self._other_profiles_cache: list[UserProfile] = []
        self._active_shop_id: int | None = None
        self._haystack_cache: dict[int, str] = {}
        self._owned_index_cache: PerfumeMatchIndex | None = None
        self._wishlist_index_cache: PerfumeMatchIndex | None = None
        self._shop_index_cache: PerfumeMatchIndex | None = None
        self._shop_offers_index: tuple[dict[str, list[Perfume]], dict[str, list[Perfume]]] | None = None
        self._arena_stats_cache_key: object | None = None
        self._undo = UndoController()
        self._undo_stack = self._undo.stack
        self._skip_save_state_on_close = False
        self._logged_out = False
        self._closed = False
        self._custom_image_seq: dict[int, int] = {}

        # Statystyki bieżącej partii wzbogacania (podsumowanie w toaście po queue_idle)
        self._batch_ok = 0
        self._batch_fail = 0
        self._worker_busy = False
        self._current_job_header = ""

        # Koalescencja odświeżania zakładek pobocznych (Eksport/Statystyki/Arena) podczas masowego pobierania
        self._secondary_dirty_timer = QTimer(self)
        self._secondary_dirty_timer.setSingleShot(True)
        self._secondary_dirty_timer.setInterval(450)
        self._secondary_dirty_timer.timeout.connect(self._flush_active_secondary_tab)

        self._build_ui()
        self._toast = ToastNotification(self)
        self._setup_shortcuts()
        self._apply_theme()
        self._restore_window_state()
        self._reload_all()
        self._restore_persisted_reminders()
        self._maybe_show_deals_digest()
        if str(self.db.db_path) != ":memory:" and not os.environ.get("PYTEST_CURRENT_TEST"):
            QTimer.singleShot(0, self, self._run_daily_backup_safe)

    def _run_deferred_orphan_cleanup(self) -> None:
        if self._closed:
            return
        with contextlib.suppress(sqlite3.Error, OSError, RuntimeError):
            self.db.cleanup_orphan_images(min_age_seconds=3600)

    def _run_daily_backup_safe(self) -> None:
        """Wykonuje codzienną kopię zapasową w QThreadPool i raportuje ewentualny błąd na wątku UI."""
        if self._closed:
            return
        db_path = self.db.db_path
        if str(db_path) == ":memory:":
            return

        def _on_err(msg: str) -> None:
            _log.warning("Nie udało się wykonać automatycznej kopii dziennej bazy: %s", msg)
            if not self._closed:
                self.show_toast(
                    "⚠ Nie udało się wykonać automatycznej kopii dziennej bazy — sprawdź wolne miejsce na dysku",
                    duration_ms=5500,
                )

        run_in_thread_pool(
            lambda: create_daily_backup_from_file(db_path),
            on_error=_on_err,
            parent=self,
        )

    # ------------------------------------------------------------------
    # Budowa interfejsu i skróty klawiszowe
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        main_layout.addWidget(self._build_sidebar())

        self._pages = QStackedWidget()

        self._collection_tab = CollectionTab(palette=self._palette)
        self._collection_tab.quickAddRequested.connect(self._on_quick_add_text)
        self._collection_tab.enrichMissingRequested.connect(lambda: self._enrich_missing("owned"))
        self._collection_tab.enrichFragranticaRequested.connect(lambda: self._enrich_missing_fragrantica("owned"))
        self._collection_tab.enrichParfumoRequested.connect(lambda: self._enrich_missing_parfumo("owned"))
        self._collection_tab.enrichPerfumeHubRequested.connect(lambda: self._enrich_missing_perfumehub("owned"))
        self._collection_tab.syncFragranticaRequested.connect(lambda: self._start_fragrantica_auto_sync("owned"))
        self._collection_tab.syncParfumoRequested.connect(lambda: self._start_parfumo_auto_sync("owned"))
        self._collection_tab.extractRawLinksRequested.connect(lambda: self._extract_raw_links_for("owned"))
        self._collection_tab.autoSortRequested.connect(self._on_auto_sort_key)
        self._collection_tab.undoSortRequested.connect(self._undo_auto_sort)
        self._collection_tab.orderChanged.connect(lambda ids: self._on_order_changed(ids, "owned"))
        self._collection_tab.userFieldsChanged.connect(self._on_user_fields_changed)
        self._collection_tab.refreshRequested.connect(self._on_refresh_requested)
        self._collection_tab.manageLinksRequested.connect(self._on_manage_links_requested)
        self._collection_tab.deleteRequested.connect(self._confirm_and_delete)
        self._collection_tab.moveListRequested.connect(self._on_move_list_requested)
        self._collection_tab.copyToTargetRequested.connect(self._on_copy_to_target)
        self._collection_tab.contextMenuRequested.connect(
            lambda p, pos: self._show_perfume_context_menu(p, pos, list_type="owned")
        )
        self._collection_tab.similarPerfumeClicked.connect(self._on_similar_perfume_clicked)
        self._collection_tab.sotdRequested.connect(self._open_sotd_dialog)
        self._collection_tab.capsulePlannerRequested.connect(self._on_open_capsule_planner)
        self._collection_tab.decantStudioRequested.connect(self._on_open_decant_studio)
        self._collection_tab.shelfGalleryRequested.connect(self._on_open_shelf_gallery)
        self._collection_tab.dupeFinderRequested.connect(self._on_open_dupe_finder)
        self._collection_tab.noseTrainerRequested.connect(self._on_open_nose_trainer)
        self._collection_tab.batchTrackerRequested.connect(self._on_open_batch_tracker)
        self._collection_tab.layeringLabRequested.connect(self._on_open_layering_lab)
        self._collection_tab.giftConciergeRequested.connect(self._on_open_gift_concierge)
        self._collection_tab.healthAuditorRequested.connect(self._on_open_health_auditor)
        self._collection_tab.seasonThresholdChanged.connect(self._on_season_threshold_changed)
        self._collection_tab.exportFilteredRequested.connect(self._on_export_filtered_items)
        self._collection_tab.shareCardFilteredRequested.connect(self._on_share_card_filtered_items)
        self._connect_batch_bar(self._collection_tab.batch_bar, "owned")
        self._pages.addWidget(self._collection_tab)

        # Czytelne aliasy na główne kontrolki zakładki kolekcji (wygoda i pełna kompatybilność wsteczna)
        self._collection_list = self._collection_tab.collection_list
        self._detail_panel = self._collection_tab.detail_panel
        self._search_edit = self._collection_tab.search_edit
        self._season_filter = self._collection_tab.season_filter
        self._time_filter = self._collection_tab.time_filter
        self._quick_add_edit = self._collection_tab.quick_add_edit
        self._btn_undo_sort = self._collection_tab.btn_undo_sort

        self._bulk_tab = BulkImportTab(
            get_existing_cb=self._get_cached_list,
            palette=self._palette,
            get_match_index_cb=self._get_match_index,
            get_shops_cb=lambda: self._shops_cache,
            get_active_shop_id_cb=lambda: self._active_shop_id,
        )
        self._bulk_tab.importRequested.connect(self._on_bulk_import)
        self._bulk_tab.importToShopRequested.connect(self._on_bulk_import_to_shop)
        self._pages.addWidget(self._bulk_tab)

        self._wishlist_tab = WishlistAndDedupeTab(
            get_owned_cb=lambda: self._owned_cache,
            get_wishlist_cb=lambda: self._wishlist_cache,
            palette=self._palette,
            get_match_index_cb=self._get_match_index,
            get_shops_cb=lambda: self._shops_cache,
            get_active_shop_id_cb=lambda: self._active_shop_id,
            get_all_shop_cb=lambda: self._shop_cache,
            haystack_cache=self._haystack_cache,
        )
        self._wishlist_tab.addEntriesToWishlist.connect(self._on_add_entries_to_wishlist)
        self._wishlist_tab.addEntriesToOwned.connect(self._on_add_entries_to_owned)
        self._wishlist_tab.saveEntriesToShop.connect(
            lambda entries, replace, enrich, sid, name: self._on_shop_paste_offer(
                entries, replace, enrich, sid, name, clear_dedupe_on_success=True
            )
        )
        self._wishlist_tab.wishlistOrderChanged.connect(lambda ids: self._on_order_changed(ids, "wishlist"))
        self._wishlist_tab.wishlistAutoSortRequested.connect(self._on_wishlist_auto_sort_key)
        self._wishlist_tab.wishlistUndoSortRequested.connect(self._undo_wishlist_auto_sort)
        self._wishlist_tab.wishlistUserFieldsChanged.connect(self._on_user_fields_changed)
        self._wishlist_tab.wishlistRefreshRequested.connect(self._on_refresh_requested)
        self._wishlist_tab.wishlistManageLinksRequested.connect(self._on_manage_links_requested)
        self._wishlist_tab.wishlistDeleteRequested.connect(self._confirm_and_delete)
        self._wishlist_tab.wishlistMoveToOwned.connect(self._on_move_list_requested)
        self._wishlist_tab.wishlistCopyToTargetRequested.connect(self._on_copy_to_target)
        self._wishlist_tab.wishlistContextMenuRequested.connect(
            lambda p, pos: self._show_perfume_context_menu(p, pos, list_type="wishlist")
        )
        self._wishlist_tab.wishlistSimilarClicked.connect(self._on_similar_perfume_clicked)
        self._wishlist_tab.enrichAllWishlistRequested.connect(lambda: self._enrich_missing("wishlist"))
        self._wishlist_tab.enrichFragranticaRequested.connect(lambda: self._enrich_missing_fragrantica("wishlist"))
        self._wishlist_tab.enrichParfumoRequested.connect(lambda: self._enrich_missing_parfumo("wishlist"))
        self._wishlist_tab.enrichPerfumeHubRequested.connect(lambda: self._enrich_missing_perfumehub("wishlist"))
        self._wishlist_tab.syncFragranticaRequested.connect(lambda: self._start_fragrantica_auto_sync("wishlist"))
        self._wishlist_tab.syncParfumoRequested.connect(lambda: self._start_parfumo_auto_sync("wishlist"))
        self._wishlist_tab.extractRawLinksRequested.connect(lambda: self._extract_raw_links_for("wishlist"))
        self._wishlist_tab.smartViewsChanged.connect(self._on_wishlist_smart_views_changed)
        self._wishlist_tab.seasonThresholdChanged.connect(self._on_season_threshold_changed)
        self._wishlist_tab.exportFilteredRequested.connect(self._on_export_filtered_items)
        self._wishlist_tab.shareCardFilteredRequested.connect(self._on_share_card_filtered_items)
        self._wishlist_tab.toastRequested.connect(self.show_toast)
        self._connect_batch_bar(self._wishlist_tab.batch_bar, "wishlist")
        self._pages.addWidget(self._wishlist_tab)

        self._export_tab = ExportTab(
            get_perfumes_cb=self._get_cached_list,
            get_profile_name_cb=lambda: self._current_profile.name,
            get_profile_id_cb=lambda: self._current_profile.id,
            get_shops_cb=lambda: self._shops_cache,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            get_ranking_sessions_cb=self.db.list_ranking_sessions,
            get_perfume_notes_cb=self.db.list_all_perfume_notes,
            get_wear_weather_map_cb=self.db.get_wear_weather_map,
        )
        self._export_tab.importBackupArchiveRequested.connect(self._on_import_backup)
        self._export_tab.backupDatabaseRequested.connect(self._on_backup_database)
        self._export_tab.restoreDatabaseRequested.connect(self._on_restore_database)
        self._export_tab.pocketCompanionRequested.connect(self._on_open_pocket_companion)
        self._export_tab.calendarExportRequested.connect(self._on_open_calendar_export)
        self._export_tab.tabularImportRequested.connect(self._on_open_tabular_import)
        self._export_tab.decantLabelsRequested.connect(self._on_open_decant_labels)
        self._export_tab.toastRequested.connect(self.show_toast)
        self._export_tab._toast_action_enabled = True
        self._export_tab.toastActionRequested.connect(
            lambda msg, lbl, cb: self.show_toast(msg, 6500, action_label=lbl, on_action=cb)
        )
        self._pages.addWidget(self._export_tab)

        self._stats_tab = StatsTab(
            get_perfumes_cb=self._get_cached_list,
            palette=self._palette,
            get_profile_name_cb=lambda: self._current_profile.name,
            get_wear_analytics_cb=self.db.get_wear_analytics,
            get_ranking_sessions_cb=self.db.list_ranking_sessions,
            get_all_notes_cb=self.db.list_all_perfume_notes,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            get_profile_id_cb=lambda: self._current_profile.id,
        )
        self._stats_tab.filterRequested.connect(self._on_stats_filter_requested)
        self._stats_tab.seasonThresholdChanged.connect(self._on_season_threshold_changed)
        self._stats_tab.jumpToPerfumeRequested.connect(self._jump_to_perfume_by_id)
        self._stats_tab.toastRequested.connect(self.show_toast)
        self._pages.addWidget(self._stats_tab)

        # Indeks 5 w QStackedWidget (zachowuje kompatybilność indeksów 0..4), w menu bocznym zaraz pod „Chcę mieć”
        self._shop_tab = ShopTab(
            get_owned_cb=lambda: self._owned_cache,
            get_wishlist_cb=lambda: self._wishlist_cache,
            get_all_shop_cb=lambda: self._shop_cache,
            get_match_index_cb=self._get_match_index,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            palette=self._palette,
        )
        self._shop_tab.shopSelected.connect(self._on_shop_selected)
        self._shop_tab.createShopRequested.connect(self._on_create_shop)
        self._shop_tab.editShopRequested.connect(self._on_edit_shop)
        self._shop_tab.copyShopToProfileRequested.connect(self._on_copy_shop_to_profile)
        self._shop_tab.deleteShopRequested.connect(self._on_delete_shop)
        self._shop_tab.smartViewsChanged.connect(self._on_shop_smart_views_changed)
        self._shop_tab.seasonThresholdChanged.connect(self._on_season_threshold_changed)
        self._shop_tab.exportFilteredRequested.connect(self._on_export_filtered_items)
        self._shop_tab.shareCardFilteredRequested.connect(self._on_share_card_filtered_items)
        self._shop_tab.shopAutoSortRequested.connect(self._on_shop_auto_sort_key)
        self._shop_tab.shopUndoSortRequested.connect(self._undo_shop_auto_sort)
        self._shop_tab.set_profile_id(self._current_profile.id)
        self._shop_tab.quickAddRequested.connect(self._on_shop_quick_add)
        self._shop_tab.pasteOfferSubmitted.connect(self._on_shop_paste_offer)
        self._shop_tab.importPerfumeHubRequested.connect(self._on_open_perfumehub_import)
        self._shop_tab.clearOfferRequested.connect(self._on_shop_clear_offer)
        self._shop_tab.enrichMissingRequested.connect(lambda: self._enrich_missing("shop"))
        self._shop_tab.enrichFragranticaRequested.connect(lambda: self._enrich_missing_fragrantica("shop"))
        self._shop_tab.enrichParfumoRequested.connect(lambda: self._enrich_missing_parfumo("shop"))
        self._shop_tab.enrichPerfumeHubRequested.connect(lambda: self._enrich_missing_perfumehub("shop"))
        self._shop_tab.syncFragranticaRequested.connect(lambda: self._start_fragrantica_auto_sync("shop"))
        self._shop_tab.syncParfumoRequested.connect(lambda: self._start_parfumo_auto_sync("shop"))
        self._shop_tab.extractRawLinksRequested.connect(lambda: self._extract_raw_links_for("shop"))
        self._shop_tab.orderChanged.connect(lambda ids: self._on_order_changed(ids, "shop"))
        self._shop_tab.userFieldsChanged.connect(self._on_user_fields_changed)
        self._shop_tab.refreshRequested.connect(self._on_refresh_requested)
        self._shop_tab.manageLinksRequested.connect(self._on_manage_links_requested)
        self._shop_tab.deleteRequested.connect(self._confirm_and_delete)
        self._shop_tab.moveToTargetListRequested.connect(self._on_move_to_target_list)
        self._shop_tab.copyToTargetRequested.connect(self._on_copy_to_target)
        self._shop_tab.contextMenuRequested.connect(
            lambda p, pos: self._show_perfume_context_menu(p, pos, list_type="shop")
        )
        self._shop_tab.similarPerfumeClicked.connect(self._on_similar_perfume_clicked)
        self._shop_tab.shoppingCartRequested.connect(self._on_open_shopping_cart)
        self._wishlist_tab.shoppingCartRequested.connect(self._on_open_shopping_cart)
        self._stats_tab.declutterRequested.connect(self._on_open_declutter)
        self._stats_tab.ledgerRequested.connect(self._on_open_ledger)
        self._stats_tab.tasteMapRequested.connect(self._on_open_taste_map)
        self._stats_tab.yearReviewRequested.connect(self._on_open_year_review)
        self._stats_tab.scentAtlasRequested.connect(self._on_open_scent_atlas)
        self._shop_tab.dealsCenterRequested.connect(self._on_open_deals_center)
        self._shop_tab.orderOptimizerRequested.connect(self._on_open_order_optimizer)
        self._collection_tab.smartViewsChanged.connect(self._on_smart_views_changed)
        self._collection_tab.set_smart_providers(
            arena_tested_ids_cb=self._get_arena_tested_ids,
            recent_worn_ids_cb=self._get_recent_worn_ids,
        )
        self._load_saved_smart_views()
        self._connect_batch_bar(self._shop_tab.batch_bar, "shop")
        self._shop_tab.batch_bar.moveToShopRequested.connect(self._on_batch_move_to_shop)
        self._pages.addWidget(self._shop_tab)

        # Indeks 6 w QStackedWidget: Arena Testów (czwórki / pary) i Profesjonalny Ranking
        self._ranking_tab = RankingArenaTab(
            db=self.db,
            get_perfumes_cb=self._get_cached_list,
            get_profile_name_cb=lambda: self._current_profile.name,
            palette=self._palette,
        )
        self._ranking_tab.applyRankingToCollectionRequested.connect(self._on_apply_arena_ranking)
        self._ranking_tab.applySuggestedTiersRequested.connect(self._on_apply_arena_tiers)
        self._ranking_tab.jumpToPerfumeRequested.connect(self._on_jump_to_perfume_from_arena)
        self._ranking_tab.comparePerfumesRequested.connect(self._open_compare_dialog)
        self._ranking_tab.toastRequested.connect(self.show_toast)
        self._ranking_tab._toast_action_enabled = True
        self._ranking_tab.toastActionRequested.connect(
            lambda msg, lbl, cb: self.show_toast(msg, 5500, action_label=lbl, on_action=cb)
        )
        self._stats_tab.wear_log_tab.set_database(self.db)
        self._stats_tab.wear_log_tab.notesChanged.connect(self._on_arena_notes_changed)
        self._stats_tab.perfumeUpdated.connect(self._on_external_perfume_updated)
        self._ranking_tab.activeSessionsCountChanged.connect(self._update_arena_nav_badge)
        self._ranking_tab.reminderRequested.connect(self._schedule_reminder)
        self._ranking_tab.notesChanged.connect(self._on_arena_notes_changed)
        self._ranking_tab.rankingsChanged.connect(self._on_arena_rankings_changed)
        self._pages.addWidget(self._ranking_tab)

        # Indeks 7 w QStackedWidget: Odkrywca Perfum (Fragrantica + odlewki PerfumeHub)
        discovery_cache_path = (
            self.db.db_path.parent / "discovery_cache.db"
            if str(self.db.db_path) != ":memory:"
            else ":memory:"
        )
        self._discovery_tab = DiscoveryTab(
            get_match_index_cb=self._get_match_index,
            get_shared_http_controls_cb=self.worker.shared_http_controls,
            catalog_cache=self._brand_catalog_cache,
            cache_path=discovery_cache_path,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            get_profile_id_cb=lambda: self._current_profile.id,
            get_owned_cb=lambda: self._owned_cache,
            get_wishlist_cb=lambda: self._wishlist_cache,
            get_all_shop_cb=lambda: self._shop_cache,
            palette=self._palette,
        )
        self._discovery_tab._allow_multi_shop_readd = True
        self._discovery_tab.addResultsRequested.connect(self._on_add_discovery_results)
        self._discovery_tab.compareItemsRequested.connect(self._on_compare_items_requested)
        self._discovery_tab.toastRequested.connect(self.show_toast)
        self._pages.addWidget(self._discovery_tab)

        for panel in self._all_detail_panels():
            panel.set_notes_db(self.db)
            panel.set_owned_perfumes_provider(lambda: self._owned_cache)
            panel.set_wishlist_perfumes_provider(lambda: self._wishlist_cache)
            panel.set_shop_perfumes_provider(lambda: self._shop_cache)
            panel.set_shop_offers_lookup(self._lookup_shop_offers_for)
            panel.set_price_history_provider(lambda pid, lim: self.db.list_price_history(pid, limit=lim))
            panel.comparePairRequested.connect(self._on_compare_pair_requested)
            panel.layeringRequested.connect(self._on_open_layering)
            panel.shopOfferClicked.connect(self._jump_to_perfume_by_id)
            panel.quickWearRequested.connect(self._on_quick_log_application)
            panel.sendToArenaRequested.connect(self._on_send_perfume_to_arena)
            panel.addToCartRequested.connect(
                lambda p: self._on_open_shopping_cart(initial_selected_ids={int(p.id)}) if p.id is not None else None
            )
            panel.priceAlertRequested.connect(
                lambda p: self._on_open_deals_center(initial_perfume_id=int(p.id)) if p.id is not None else None
            )
            panel.dupeFinderRequested.connect(
                lambda p: self._on_open_dupe_finder(initial_target_id=int(p.id)) if p.id is not None else None
            )
            panel.decantStudioRequested.connect(
                lambda p: self._on_open_decant_studio(initial_perfume_id=int(p.id)) if p.id is not None else None
            )
            panel.addToCapsuleRequested.connect(self._on_single_add_to_capsule)
            panel.batchTrackerRequested.connect(
                lambda p: self._on_open_batch_tracker(initial_perfume_id=int(p.id)) if p.id is not None else None
            )
            panel.ledgerHistoryRequested.connect(
                lambda p: self._on_open_ledger(initial_perfume_id=int(p.id)) if p.id is not None else None
            )
            panel.customImageRequested.connect(self._on_custom_image_requested)
            panel.refreshSourceRequested.connect(
                lambda p, src: self._on_refresh_requested(p, "", only_source=src)
            )
            panel.copyRequested.connect(self._on_single_copy_by_mode)
            panel.moveToShopRequested.connect(self._on_move_to_shop)
            panel.copyToProfileRequested.connect(self._on_single_copy_to_profile)
            panel.parfumoUndoSnapshot.connect(self._on_parfumo_undo_snapshot)
            if hasattr(panel, "userFieldUndoSnapshot"):
                panel.userFieldUndoSnapshot.connect(self._on_user_field_undo_snapshot)
            if hasattr(panel, "termFilterWithMode"):
                panel.termFilterWithMode.connect(
                    lambda tok, app: self._on_detail_term_filter_clicked(tok, append=app)
                )
            else:
                panel.termFilterClicked.connect(self._on_detail_term_filter_clicked)
            if hasattr(panel, "upgradeToBottleRequested"):
                panel.upgradeToBottleRequested.connect(self._on_upgrade_sample_to_bottle)
            panel.openNotesDialogRequested.connect(self._on_open_perfume_notes_dialog)
            panel.rankBadgeClicked.connect(self._on_rank_badge_clicked)
            panel.notes_timeline.reminderRequested.connect(self._schedule_reminder)
            panel.notes_timeline.notesChanged.connect(self._on_arena_notes_changed)
            panel.notes_timeline.perfumeUpdated.connect(self._on_external_perfume_updated)

        main_layout.addWidget(self._pages, 1)
        self._switch_page(0)

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(232)
        sb = QVBoxLayout(sidebar)
        sb.setContentsMargins(14, 18, 14, 16)
        sb.setSpacing(6)

        brand_title = QLabel("✦ MojePerfumy")
        brand_title.setObjectName("BrandTitle")
        brand_sub = QLabel("Kolekcja · Ranking · Fragrantica")
        brand_sub.setObjectName("BrandSubtitle")
        sb.addWidget(brand_title)
        sb.addWidget(brand_sub)
        sb.addSpacing(10)

        self._profile_card = SidebarProfileCard(self._current_profile, palette=self._palette)
        self._profile_card.clicked.connect(self._show_profile_menu)
        sb.addWidget(self._profile_card)
        sb.addSpacing(10)

        self._nav_buttons: list[QPushButton] = []
        self._nav_buttons_by_page: dict[int, QPushButton] = {}
        nav_specs = [
            ("🏆  Kolekcja i Ranking", 0, "Twoja posiadana kolekcja, układanie rankingu, oceny i notatki"),
            ("⚔️  Arena Testów", 6, "Porównania 2–4 zapachów (nadgarstki/łokcie) i matematyczny ranking Bradley-Terry"),
            ("📋  Wklej i Dodaj", 1, "Masowe dodawanie wklejonych list nazw do Kolekcji lub Listy Życzeń"),
            ("✨  Chcę mieć & Filtr", 2, "Lista Życzeń oraz filtr ofert sklepów usuwający duplikaty z Twoją kolekcją"),
            ("🛒  Sklepy (0)", 5, "Zapisane oferty sprzedawców/odlewek, porównywarka cen i radar gustu"),
            ("🧭  Odkrywca", 7, "Automatyczne wyszukiwanie perfum na Fragrantica.pl z odlewkami na PerfumeHub.pl"),
            ("📤  Eksport / Backup", 3, "Eksport JSON/CSV/XLSX/MD, import JSON oraz kopia i przywracanie bazy (.db)"),
            ("📊  Statystyki", 4, "Analiza kolekcji, akordy, budżet oraz globalny Dziennik noszenia"),
        ]
        for label, idx, tip in nav_specs:
            btn = QPushButton(label)
            btn.setProperty("nav", True)
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=idx: self._switch_page(i))
            self._nav_buttons.append(btn)
            self._nav_buttons_by_page[idx] = btn
            sb.addWidget(btn)

        sb.addStretch()

        self._progress_card = QFrame()
        self._progress_card.setProperty("card", "subtle")
        pc = QVBoxLayout(self._progress_card)
        pc.setContentsMargins(10, 10, 10, 10)
        pc.setSpacing(6)
        self._progress_title = set_plain_text_format(QLabel("Wyszukiwanie w sieci..."))
        self._progress_title.setStyleSheet("font-size: 11px; font-weight: 700; background: transparent;")
        self._progress_title.setWordWrap(True)
        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._btn_cancel_worker = QPushButton("Zatrzymaj")
        self._btn_cancel_worker.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        self._btn_cancel_worker.clicked.connect(self._on_cancel_worker_clicked)
        pc.addWidget(self._progress_title)
        pc.addWidget(self._progress_bar)
        pc.addWidget(self._btn_cancel_worker)
        self._progress_card.hide()
        sb.addWidget(self._progress_card)

        self._sync_progress_card = QFrame()
        self._sync_progress_card.setProperty("card", "subtle")
        spc = QVBoxLayout(self._sync_progress_card)
        spc.setContentsMargins(10, 10, 10, 10)
        spc.setSpacing(6)
        self._sync_progress_title = set_plain_text_format(QLabel("Auto-Sync w przeglądarce..."))
        self._sync_progress_title.setStyleSheet("font-size: 11px; font-weight: 700; background: transparent;")
        self._sync_progress_title.setWordWrap(True)
        self._sync_progress_bar = QProgressBar()
        self._sync_progress_bar.setRange(0, 100)
        self._sync_progress_bar.setValue(0)
        self._btn_cancel_sync = QPushButton("Zatrzymaj Auto-Sync")
        self._btn_cancel_sync.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        self._btn_cancel_sync.clicked.connect(self._on_cancel_auto_sync_clicked)
        spc.addWidget(self._sync_progress_title)
        spc.addWidget(self._sync_progress_bar)
        spc.addWidget(self._btn_cancel_sync)
        self._sync_progress_card.hide()
        sb.addWidget(self._sync_progress_card)

        self._btn_reminders = QPushButton("⏰ Przypomnienia (0)")
        self._btn_reminders.setProperty("variant", "ghost")
        self._btn_reminders.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reminders.setToolTip("Aktywne przypomnienia projekcji — kliknij, aby wyświetlić lub anulować")
        self._btn_reminders.clicked.connect(self._show_active_reminders_menu)
        self._btn_reminders.hide()
        sb.addWidget(self._btn_reminders)

        btn_quick_jump = QPushButton("🔍 Szybki skok (Ctrl+K)")
        btn_quick_jump.setProperty("variant", "ghost")
        btn_quick_jump.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_quick_jump.setToolTip("Natychmiastowe wyszukiwanie perfum i akcji (skrót: Ctrl+K)")
        btn_quick_jump.clicked.connect(self._open_quick_jump)
        sb.addWidget(btn_quick_jump)

        btn_logs = QPushButton("📄 Logi i diagnostyka")
        btn_logs.setProperty("variant", "ghost")
        btn_logs.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_logs.clicked.connect(self._show_diagnostics_dialog)
        sb.addWidget(btn_logs)

        self._btn_theme = QPushButton("☀ Motyw jasny")
        self._btn_theme.clicked.connect(self._toggle_theme)
        sb.addWidget(self._btn_theme)
        return sidebar

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self._focus_quick_add)
        QShortcut(QKeySequence("Alt+Up"), self, activated=lambda: self._move_current_shortcut(-1))
        QShortcut(QKeySequence("Alt+Down"), self, activated=lambda: self._move_current_shortcut(1))
        QShortcut(QKeySequence("F5"), self, activated=self._refresh_current_shortcut)
        # WidgetShortcut na listach perfum — Delete nie przechwytuje klawisza w innych tabelach ani polach edycji
        for lst in (self._collection_list, self._wishlist_tab.wishlist_list, self._shop_tab.shop_list):
            QShortcut(
                QKeySequence("Delete"),
                lst,
                activated=self._delete_current_shortcut,
                context=Qt.ShortcutContext.WidgetShortcut,
            )
        # Globalny Ctrl+Z — cofa akcję w oknie, ale oddaje obsługę polom edycji tekstu / spinboxom
        QShortcut(
            QKeySequence("Ctrl+Z"),
            self,
            activated=self._undo_shortcut_triggered,
            context=Qt.ShortcutContext.WindowShortcut,
        )
        QShortcut(QKeySequence("Ctrl+Shift+P"), self, activated=self._open_profile_manager)
        QShortcut(QKeySequence("Ctrl+Shift+V"), self, activated=self._paste_parfumo_shortcut)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self._open_quick_jump)

    def _list_widget_for(self, list_type: str) -> DraggablePerfumeList:
        if list_type == "owned":
            return self._collection_list
        if list_type == "wishlist":
            return self._wishlist_tab.wishlist_list
        return self._shop_tab.shop_list

    def _detail_panel_for(self, list_type: str) -> PerfumeDetailPanel:
        if list_type == "owned":
            return self._detail_panel
        if list_type == "wishlist":
            return self._wishlist_tab.wishlist_detail
        return self._shop_tab.detail_panel

    def _all_detail_panels(self) -> tuple[PerfumeDetailPanel, ...]:
        return (self._detail_panel, self._wishlist_tab.wishlist_detail, self._shop_tab.detail_panel)

    def _flush_all_detail_panels(self) -> None:
        for panel in self._all_detail_panels():
            panel.flush_pending_edits()

    def _discard_pending_edits_for_ids(self, id_set: set[int]) -> None:
        for panel in self._all_detail_panels():
            if panel.current_perfume_id() in id_set:
                panel.discard_pending_edits()

    def _active_visible_list_type(self) -> str | None:
        idx = self._pages.currentIndex()
        if idx == 0:
            return "owned"
        if idx == 2 and self._wishlist_tab.is_wishlist_subtab_active():
            return "wishlist"
        if idx == 5:
            return "shop"
        return None

    def _focus_search(self) -> None:
        idx = self._pages.currentIndex()
        if idx == 2:
            if self._wishlist_tab.is_wishlist_subtab_active():
                self._wishlist_tab.focus_wishlist_search()
            else:
                self._wishlist_tab.focus_dedupe_search()
            return
        if idx == 3 and hasattr(self._export_tab, "_preview_search"):
            self._export_tab._preview_search.setFocus()
            self._export_tab._preview_search.selectAll()
            return
        if idx == 4:
            sub_idx = self._stats_tab._subtabs.currentIndex() if hasattr(self._stats_tab, "_subtabs") else 0
            if sub_idx == 1 and hasattr(self._stats_tab, "wear_log_tab"):
                if hasattr(self._stats_tab.wear_log_tab, "focus_search"):
                    self._stats_tab.wear_log_tab.focus_search()
                elif hasattr(self._stats_tab.wear_log_tab, "_search_edit"):
                    se = self._stats_tab.wear_log_tab._search_edit
                    se.setFocus()
                    se.selectAll()
            return
        if idx == 5:
            self._shop_tab.focus_search()
            return
        if idx == 6:
            sub_idx = self._ranking_tab._subtabs.currentIndex() if hasattr(self._ranking_tab, "_subtabs") else 0
            target_edit = (
                getattr(self._ranking_tab, "_ranking_search_edit", None)
                if sub_idx == 1
                else (
                    getattr(self._ranking_tab, "_history_search_edit", None)
                    if sub_idx == 2
                    else getattr(self._ranking_tab, "_pool_search_edit", None)
                )
            )
            if target_edit is not None:
                target_edit.setFocus()
                target_edit.selectAll()
            return
        if idx == 7 and hasattr(self._discovery_tab, "_results_search_edit"):
            self._discovery_tab._results_search_edit.setFocus()
            self._discovery_tab._results_search_edit.selectAll()
            return
        self._switch_page(0)
        self._collection_tab.focus_search()

    def _focus_quick_add(self) -> None:
        idx = self._pages.currentIndex()
        if idx == 2:
            self._wishlist_tab.focus_quick_add()
            return
        if idx == 5:
            self._shop_tab.focus_quick_add()
            return
        self._switch_page(0)
        self._collection_tab.focus_quick_add()

    def _move_current_shortcut(self, delta: int) -> None:
        lt = self._active_visible_list_type()
        if lt is not None:
            self._list_widget_for(lt).move_selected(delta)

    def _refresh_current_shortcut(self) -> None:
        lt = self._active_visible_list_type()
        if lt is None:
            return
        list_widget = self._list_widget_for(lt)
        if list_widget.selected_count() >= 2:
            self._on_batch_refresh(lt)
            return
        p = list_widget.current_perfume()
        if p is not None:
            self._detail_panel_for(lt).flush_pending_edits()
            self._on_refresh_requested(p, "")

    def _paste_parfumo_shortcut(self) -> None:
        lt = self._active_visible_list_type()
        if lt is None:
            return
        _ok, msg = self._detail_panel_for(lt).paste_parfumo_from_clipboard()
        self.show_toast(msg)

    def _delete_current_shortcut(self) -> None:
        for lt in ("owned", "wishlist", "shop"):
            list_widget = self._list_widget_for(lt)
            if list_widget.hasFocus():
                if list_widget.selected_count() >= 2:
                    self._on_batch_delete(lt)
                    return
                p = list_widget.current_perfume()
                if p is not None:
                    self._confirm_and_delete(p)
                return

    def _undo_shortcut_triggered(self) -> None:
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QPlainTextEdit, QTextEdit)) and not fw.isReadOnly():
            fw.undo()
            return
        if isinstance(fw, QAbstractSpinBox):
            le = fw.findChild(QLineEdit)
            if le is not None and not le.isReadOnly():
                le.undo()
                return
        page_idx = self._pages.currentIndex()
        if page_idx == 1:
            if getattr(self._bulk_tab, "_drop_undo_state", None):
                self._bulk_tab._undo_remove_unchecked_rows()
            return
        if (
            page_idx == 2
            and hasattr(self._wishlist_tab, "is_wishlist_subtab_active")
            and not self._wishlist_tab.is_wishlist_subtab_active()
            and getattr(self._wishlist_tab, "_dedupe_undo_stack", None)
        ):
            self._wishlist_tab._on_dedupe_undo_shortcut()
            return
        if (
            page_idx == 4
            and hasattr(self._stats_tab, "_subtabs")
            and self._stats_tab._subtabs.currentIndex() == 1
            and hasattr(self._stats_tab, "wear_log_tab")
            and getattr(self._stats_tab.wear_log_tab, "_deleted_batches", None)
        ):
            self._stats_tab.wear_log_tab._undo_last_delete_guarded()
            return
        lt = self._active_visible_list_type()
        if lt is not None:
            tl = self._detail_panel_for(lt).notes_timeline
            if (fw is None or fw is tl or tl.isAncestorOf(fw)) and getattr(tl, "_deleted_notes_stack", None):
                tl._on_undo_shortcut()
                return
            self._undo_last_action()

    def _confirm_and_delete(self, perfume: Perfume) -> None:
        should_confirm = self.db.get_setting("confirm_single_delete", "0") == "1"
        if not should_confirm or confirm_delete_perfume(self, perfume, db=self.db):
            self._on_delete_requested(perfume)

    # ------------------------------------------------------------------
    # Toast, Nawigacja, Motyw, Diagnostyka i Geometria okna/splitterów
    # ------------------------------------------------------------------
    def show_toast(
        self,
        message: str,
        duration_ms: int = 3000,
        *,
        action_label: str = "",
        on_action: object | None = None,
    ) -> None:
        self._toast.show_message(
            message,
            duration_ms=duration_ms,
            action_label=action_label,
            on_action=on_action if callable(on_action) else None,
        )

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_toast") and self._toast.isVisible():
            self._toast.reposition()

    def _switch_page(self, index: int) -> None:
        self._flush_all_detail_panels()
        self._pages.setCurrentIndex(index)
        for page_idx, btn in self._nav_buttons_by_page.items():
            btn.setProperty("active", page_idx == index)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        if index == 1:
            self._bulk_tab.refresh_existing_state()
        elif index == 3:
            self._export_tab.refresh_if_dirty()
        elif index == 4:
            self._stats_tab.refresh_if_dirty()
        elif index == 6:
            self._ranking_tab.refresh_if_dirty()

    def _update_arena_nav_badge(self, active_count: int) -> None:
        btn = self._nav_buttons_by_page.get(6)
        if btn is not None:
            btn.setText(f"⚔️  Arena Testów ({active_count})" if active_count > 0 else "⚔️  Arena Testów")

    def _on_apply_arena_ranking(self, ordered_owned_ids: list[int]) -> None:
        if not ordered_owned_ids or not self._owned_cache:
            return
        self._pre_sort_owned_order = [int(p.id) for p in self._owned_cache if p.id is not None]
        seen = set(ordered_owned_ids)
        full_order = list(ordered_owned_ids) + [pid for pid in self._pre_sort_owned_order if pid not in seen]
        self.db.reorder_perfumes(full_order, list_type="owned")
        self._push_undo(
            {
                "kind": "reorder",
                "list_type": "owned",
                "shop_id": None,
                "prev_order": list(self._pre_sort_owned_order),
                "is_auto_sort": True,
            }
        )
        self._reload_list("owned")
        self._collection_tab.set_undo_sort_visible(True)
        self._switch_page(0)
        self.show_toast("🏆 Zastosowano profesjonalny ranking Areny w Kolekcji (możesz cofnąć przez ↩ Cofnij sortowanie)")

    def _on_apply_arena_tiers(self, tiers_by_id: dict[int, str]) -> None:
        if not tiers_by_id:
            return
        prev_tiers = {
            int(p.id): p.tier
            for p in self._owned_cache
            if p.id is not None and int(p.id) in tiers_by_id
        }
        updated = self.db.bulk_set_tiers(tiers_by_id)
        undo_entry: dict[str, object] | None = None
        if updated > 0 and prev_tiers:
            undo_entry = {"kind": "bulk_tiers", "prev_tiers": prev_tiers}
            self._push_undo(undo_entry)
        self._reload_list("owned")
        self.show_toast(
            f"🏷 Zaktualizowano Tiery S–D dla {updated} perfum na podstawie rankingu Areny",
            duration_ms=5000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )

    def _on_jump_to_perfume_from_arena(self, perfume_id: int) -> None:
        self._jump_to_perfume_by_id(perfume_id)

    def _on_stats_filter_requested(self, filter_kind: str, filter_value: str) -> None:
        """Przechodzi ze Statystyk do Kolekcji (lub Życzeń) z ustawionym wybranym filtrem i flagami."""
        if filter_kind == "switch_wishlist":
            self._switch_page(2)
            self._wishlist_tab.show_wishlist_subtab()
            return
        self._switch_page(0)
        hide_empty, full_bottles_only = (
            self._stats_tab.active_collection_filter_flags()
            if hasattr(self._stats_tab, "active_collection_filter_flags")
            else (False, False)
        )
        if filter_kind == "clear":
            self._collection_tab.apply_quick_filter(hide_empty=hide_empty, full_bottles_only=full_bottles_only)
            return
        if filter_kind == "season_time" and ":" in filter_value:
            season, tod = filter_value.split(":", 1)
            self._collection_tab.apply_quick_filter(
                season=season,
                time_of_day=tod,
                hide_empty=hide_empty,
                full_bottles_only=full_bottles_only,
            )
            return
        allowed = ("query", "tier", "season", "time_of_day", "gender", "kind", "status", "sort_key")
        kwargs: dict[str, object] = {filter_kind: filter_value} if filter_kind in allowed else {}
        kwargs["hide_empty"] = hide_empty
        kwargs["full_bottles_only"] = full_bottles_only
        self._collection_tab.apply_quick_filter(**kwargs)  # type: ignore[arg-type]

    def _toggle_theme(self) -> None:
        self._theme_mode = "light" if self._theme_mode == "dark" else "dark"
        if self._current_profile.id is not None:
            self._current_profile = self.db.update_profile(self._current_profile.id, theme=self._theme_mode)
        self.db.set_setting("theme", self._theme_mode)
        self._palette = get_palette(self._theme_mode)
        self._apply_theme()

    def _apply_theme(self) -> None:
        app = QApplication.instance()
        if app is not None:
            css = build_stylesheet(self._palette)
            if app.styleSheet() != css:
                app.setStyleSheet(css)
        self._profile_card.set_palette_theme(self._palette)
        self._profile_card.set_profile(self._current_profile)
        self._collection_tab.set_palette_theme(self._palette)
        self._bulk_tab.set_palette_theme(self._palette)
        self._wishlist_tab.set_palette_theme(self._palette)
        self._shop_tab.set_palette_theme(self._palette)
        self._stats_tab.set_palette_theme(self._palette)
        self._ranking_tab.set_palette_theme(self._palette)
        self._discovery_tab.set_palette_theme(self._palette)
        self._export_tab.set_palette_theme(self._palette)
        self._btn_theme.setText("🌙 Motyw ciemny" if self._theme_mode == "light" else "☀ Motyw jasny")

    # ------------------------------------------------------------------
    # Zarządzanie profilami, przełączanie na żywo i wylogowanie
    # ------------------------------------------------------------------
    def _update_window_title(self) -> None:
        self.setWindowTitle(
            f"MojePerfumy — {self._current_profile.name} — Kolekcja, Ranking i Wyszukiwarka Fragrantica"
        )

    def _sync_batch_bar_profiles(self) -> None:
        others = [pr for pr in self.db.list_profiles() if pr.id != self._current_profile.id]
        self._other_profiles_cache = others
        self._collection_tab.set_other_profiles(others)
        self._wishlist_tab.set_other_profiles(others)
        self._shop_tab.set_other_profiles(others)

    def _sync_current_profile_ui(self) -> None:
        fresh = self.db.get_active_profile()
        theme_changed = fresh.theme != self._theme_mode
        self._current_profile = fresh
        self._profile_card.set_profile(fresh)
        self._update_window_title()
        self._sync_batch_bar_profiles()
        if theme_changed:
            self._theme_mode = fresh.theme
            self._palette = get_palette(self._theme_mode)
            self._apply_theme()
        self._mark_secondary_tabs_dirty()

    def _show_profile_menu(self) -> None:
        menu = QMenu(self)
        profiles = self.db.list_profiles()
        others = [pr for pr in profiles if pr.id != self._current_profile.id]

        for prof in others:
            icon = prof.avatar_icon or "👤"
            lock = " 🔒" if prof.has_pin else ""
            safe_name = escape_qt_mnemonic(prof.name)
            act = menu.addAction(f"{icon}  {safe_name}{lock}  ({prof.owned_count})")
            act.triggered.connect(lambda _=False, pid=int(prof.id or 0): self._switch_profile(pid))

        if others:
            menu.addSeparator()
            act_compare = menu.addAction("🤝 Porównaj z innym profilem...")
            act_compare.triggered.connect(lambda: self._open_profile_compare())
            menu.addSeparator()

        safe_cur = escape_qt_mnemonic(self._current_profile.name)
        act_edit = menu.addAction(f"✎ Edytuj profil „{safe_cur}”...")
        act_edit.triggered.connect(self._edit_current_profile)

        act_add = menu.addAction("＋ Dodaj nowy profil...")
        act_add.triggered.connect(self._add_new_profile)

        act_mgr = menu.addAction("👥 Zarządzaj profilami...  [Ctrl+Shift+P]")
        act_mgr.triggered.connect(self._open_profile_manager)

        menu.addSeparator()
        act_logout = menu.addAction("🚪 Wyloguj (ekran wyboru profilu)")
        act_logout.triggered.connect(self._logout_to_profile_picker)

        menu.exec(self._profile_card.mapToGlobal(self._profile_card.rect().bottomLeft()))

    def _open_profile_compare(self, initial_other_id: int | None = None) -> None:
        others = [pr for pr in self.db.list_profiles() if pr.id != self._current_profile.id]
        if not others:
            self.show_toast("Dodaj co najmniej drugi profil domownika, aby porównać kolekcje")
            return

        unlocked_ids: set[int] = set()
        if len(others) == 1 and others[0].has_pin and others[0].id is not None:
            if not prompt_pin_if_needed(
                self.db,
                others[0],
                title="Porównanie profili — wymagany PIN",
                heading=f"Wpisz PIN profilu „{others[0].name}”, aby porównać kolekcje",
                action_label="Odblokuj",
                palette=self._palette,
                parent=self,
            ):
                return
            unlocked_ids.add(int(others[0].id))

        dlg = ProfileCompareDialog(
            self.db,
            self._current_profile,
            others,
            initial_other_id=initial_other_id,
            unlocked_profile_ids=unlocked_ids,
            on_add_to_wishlist=self._on_compare_add_to_wishlist,
            palette=self._palette,
            parent=self,
        )
        dlg.exec()

    def _on_compare_add_to_wishlist(self, source_perfume: Perfume) -> bool:
        if source_perfume.id is None or self._current_profile.id is None:
            return False
        if self._get_wishlist_match_index().find_match(source_perfume.display_title, mode="smart") is not None:
            self.show_toast(f"ℹ „{source_perfume.display_title}” znajduje się już na Twojej Liście Życzeń")
            return False
        created = self.db.copy_perfume_to_profile(
            source_perfume.id,
            int(self._current_profile.id),
            target_list_type="wishlist",
            source_profile_id=source_perfume.profile_id,
        )
        self._reload_list("wishlist", keep_selected_id=created.id)
        self.show_toast(f"⭐ Dodano „{created.display_title}” na Twoją Listę Życzeń")
        return True

    def _edit_current_profile(self) -> None:
        dlg = ProfileEditorDialog(self.db, profile=self._current_profile, palette=self._palette, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_profile is not None:
            self._sync_current_profile_ui()
            self.show_toast(f"✓ Zaktualizowano profil „{self._current_profile.name}”")

    def _add_new_profile(self) -> None:
        dlg = ProfileEditorDialog(self.db, profile=None, palette=self._palette, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.saved_profile is None:
            return
        created = dlg.saved_profile
        reply = show_plain_message(
            self,
            "Profil utworzony",
            f"Utworzono profil „{created.name}”.\nCzy chcesz przełączyć się na niego teraz?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes and created.id is not None:
            self._switch_profile(int(created.id), require_pin=False)
        else:
            self._sync_batch_bar_profiles()
            self.show_toast(f"✓ Utworzono profil „{created.name}”")

    def _open_profile_manager(self) -> None:
        dlg = ProfilePickerDialog(
            self.db,
            mode="switch",
            current_profile_id=self._current_profile.id,
            palette=self._palette,
            parent=self,
        )
        res = dlg.exec()
        if res == QDialog.DialogCode.Accepted and dlg.selected_profile is not None and dlg.selected_profile.id is not None:
            if dlg.selected_profile.id != self._current_profile.id:
                self._switch_profile(int(dlg.selected_profile.id), require_pin=False)
            else:
                self._sync_current_profile_ui()
            return
        if dlg.active_profile_deleted:
            self._logout_to_profile_picker()
            return
        self._sync_current_profile_ui()

    @property
    def _pre_sort_owned_order(self) -> list[int] | None:
        return self._undo.pre_sort_owned_order

    @_pre_sort_owned_order.setter
    def _pre_sort_owned_order(self, value: list[int] | None) -> None:
        self._undo.pre_sort_owned_order = value

    @property
    def _last_deleted_snapshot(self) -> list[DeletedPerfumeSnapshot] | None:
        return self._undo.last_deleted_snapshot

    @_last_deleted_snapshot.setter
    def _last_deleted_snapshot(self, value: list[DeletedPerfumeSnapshot] | None) -> None:
        self._undo.last_deleted_snapshot = value

    def _clear_undo_sort_state(self, list_type: str | None = None) -> None:
        self._undo.clear_sort_state(list_type)
        if list_type in (None, "owned"):
            self._collection_tab.set_undo_sort_visible(False)
        if list_type in (None, "wishlist"):
            self._wishlist_tab.set_undo_sort_visible(False)
        if list_type in (None, "shop"):
            self._shop_tab.set_undo_sort_visible(False)

    def _push_undo(self, entry: dict[str, Any]) -> None:
        self._undo.push(entry)

    def _stop_reminder_timer(self) -> None:
        timer = getattr(self, "_reminder_timer", None)
        if timer is not None:
            with contextlib.suppress(RuntimeError):
                timer.stop()
        for t, _msg in list(getattr(self, "_reminder_timers", {}).values()):
            with contextlib.suppress(RuntimeError):
                t.stop()
                t.deleteLater()
        if hasattr(self, "_reminder_timers"):
            self._reminder_timers.clear()
        if hasattr(self, "_reminder_meta"):
            self._reminder_meta.clear()
        self._update_reminders_indicator()

    def _prepare_for_profile_change(self) -> None:
        """Bezpiecznie zapisuje notatki, zatrzymuje kolejkę workera/mostka i czyści stan UI przed zmianą profilu."""
        self._flush_all_detail_panels()
        self._stop_reminder_timer()
        sec_timer = getattr(self, "_secondary_dirty_timer", None)
        if sec_timer is not None:
            with contextlib.suppress(RuntimeError):
                sec_timer.stop()
        self._current_job_header = ""
        self._reminder_message = ""
        self.parfumo_bridge.stop_queue(emit_finished=False)
        self.lan_companion.stop()
        cancelled_ids = self.worker.cancel_pending(emit_signals=False)
        self._worker_busy = False
        self._batch_ok = 0
        self._batch_fail = 0
        self._progress_card.hide()
        self._sync_progress_card.hide()
        if cancelled_ids and self._current_profile.id is not None:
            self.db.reset_stuck_fetching(cancelled_ids, profile_id=self._current_profile.id)

        for panel in self._all_detail_panels():
            panel.set_perfume(None)
        self._clear_undo_sort_state()
        self._undo_stack.clear()
        self._last_deleted_snapshot = None
        self._other_profiles_cache = []
        self._clear_all_filters()
        self._collection_tab.set_saved_views([])
        self._wishlist_tab.set_saved_views([])
        self._shop_tab.set_saved_views([])
        self._recent_perfume_ids.clear()
        self._quick_add_edit.clear()
        self._bulk_tab.reset_for_profile_switch()
        self._wishlist_tab.reset_for_profile_switch()
        self._shop_tab.reset_for_profile_switch()
        self._export_tab.reset_for_profile_switch()
        self._stats_tab.reset_for_profile_switch()
        self._ranking_tab.reset_for_profile_switch()
        self._discovery_tab.reset_for_profile_switch()

    def _activate_loaded_profile(self, profile_id: int) -> None:
        self._logged_out = False
        self._current_profile = self.db.set_active_profile(profile_id)
        self._shop_tab.set_profile_id(self._current_profile.id)
        self._sync_season_threshold_from_prefs()
        self._active_shop_id = None
        self._theme_mode = self._current_profile.theme
        self._palette = get_palette(self._theme_mode)
        self._apply_theme()
        self._update_window_title()
        self._load_saved_smart_views()
        self._discovery_tab.load_saved_criteria()
        self._switch_page(0)
        self._reload_all()
        self._export_tab.load_saved_prefs()
        self._restore_persisted_reminders()

    def _active_work_warnings(self) -> list[str]:
        warnings: list[str] = []
        if getattr(self, "_worker_busy", False):
            warnings.append("trwa pobieranie danych w tle")
        if hasattr(self, "parfumo_bridge") and self.parfumo_bridge.is_sync_active:
            warnings.append("działa kolejka Auto-Sync w przeglądarce")
        if hasattr(self, "lan_companion") and self.lan_companion.is_running:
            warnings.append("działa serwer telefonu LAN")
        if getattr(self, "_reminder_timers", None):
            warnings.append(f"aktywne przypomnienia ({len(self._reminder_timers)})")
        if hasattr(self, "_bulk_tab") and getattr(self._bulk_tab, "_has_manual_edits", False):
            warnings.append("niezapisane ręczne edycje we „Wklej i Dodaj”")
        if hasattr(self, "_wishlist_tab") and getattr(self._wishlist_tab, "_dedupe_has_manual_edits", False):
            warnings.append("niezapisane ręczne poprawki w „Filtrze duplikatów”")
        return warnings

    def _confirm_discard_active_work(self, action_label: str) -> bool:
        warnings = self._active_work_warnings()
        if not warnings:
            return True
        reply = show_plain_message(
            self,
            "Aktywne zadania w tle",
            f"Przed wykonaniem „{action_label}” zauważono:\n• "
            + "\n• ".join(warnings)
            + "\n\nCzy na pewno kontynuować i je zatrzymać?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _switch_profile(self, profile_id: int, *, require_pin: bool = True) -> bool:
        target = self.db.get_profile(profile_id)
        if target is None or target.id is None:
            return False
        if target.id == self._current_profile.id:
            return True

        if not self._confirm_discard_active_work("zmiana profilu"):
            return False
        if require_pin and not prompt_pin_if_needed(self.db, target, palette=self._palette, parent=self):
            return False

        self._prepare_for_profile_change()
        self._activate_loaded_profile(int(target.id))
        self.show_toast(f"✓ Zalogowano jako {self._current_profile.name}")
        return True

    def _logout_to_profile_picker(self) -> None:
        if not self._confirm_discard_active_work("wylogowanie"):
            return
        self._prepare_for_profile_change()
        self._logged_out = True
        # Zapisz geometrię okna ZANIM zostanie ukryte — unikamy nadpisania jej stanem hidden przy wyjściu
        self._save_window_state()
        app = QApplication.instance()
        prev_quit = app.quitOnLastWindowClosed() if app is not None else True
        if app is not None:
            app.setQuitOnLastWindowClosed(False)
        try:
            self.hide()
            dlg = ProfilePickerDialog(self.db, mode="logout", palette=self._palette)
            res = dlg.exec()
            selected = dlg.selected_profile
        finally:
            if app is not None:
                app.setQuitOnLastWindowClosed(prev_quit)

        if res == QDialog.DialogCode.Accepted and selected is not None and selected.id is not None:
            self._activate_loaded_profile(int(selected.id))
            self.show()
            self.raise_()
            self.activateWindow()
            self.show_toast(f"✓ Zalogowano jako {self._current_profile.name}")
        else:
            self._skip_save_state_on_close = True
            self.close()
            if app is not None:
                app.quit()

    def _managed_splitters(self) -> dict[str, QSplitter]:
        return {
            "collection_splitter_sizes": self._collection_tab.splitter,
            "bulk_splitter_sizes": self._bulk_tab.splitter,
            "dedupe_splitter_sizes": self._wishlist_tab.dedupe_splitter,
            "dedupe_right_splitter_sizes": self._wishlist_tab.right_splitter,
            "wishlist_splitter_sizes": self._wishlist_tab.wl_split,
            "shop_splitter_sizes": self._shop_tab.splitter,
        }

    def _restore_window_state(self) -> None:
        geom_b64 = self.db.get_setting("window_geometry", "")
        if geom_b64:
            try:
                raw = base64.b64decode(geom_b64.encode("ascii"))
                self.restoreGeometry(QByteArray(raw))
            except (ValueError, TypeError):
                pass
        for key, splitter in self._managed_splitters().items():
            raw_json = self.db.get_setting(key, "")
            if not raw_json:
                continue
            try:
                sizes = [int(x) for x in json.loads(raw_json)]
                if len(sizes) == 2 and all(s >= 140 for s in sizes):
                    splitter.setSizes(sizes)
            except (json.JSONDecodeError, ValueError, TypeError):
                pass
        # Jednorazowy fallback ze starego globalnego export_json_options (tylko gdy profil nie ma własnych prefs)
        # bez nadpisywania ustawień innych profili przez save_prefs()
        if not self.db.get_setting(self._export_tab._prefs_key(), ""):
            raw_export_opts = self.db.get_setting("export_json_options", "")
            if raw_export_opts:
                try:
                    opts = json.loads(raw_export_opts)
                    if isinstance(opts, dict) and isinstance(opts.get("fields"), list):
                        self._export_tab._loading_prefs = True
                        try:
                            self._export_tab.set_json_export_options(
                                [str(x) for x in opts["fields"]],
                                omit_empty=bool(opts.get("omit_empty", False)),
                            )
                        finally:
                            self._export_tab._loading_prefs = False
                except (json.JSONDecodeError, ValueError, TypeError):
                    pass
        prof_id = self._current_profile.id if self._current_profile is not None else None
        if prof_id is not None:
            raw_page = self.db.get_setting(f"last_page_idx_p{int(prof_id)}", "")
            if raw_page.isdigit():
                p_idx = int(raw_page)
                if 0 <= p_idx < self._pages.count():
                    self._switch_page(p_idx)
            raw_wl_sub = self.db.get_setting(f"last_wl_subtab_p{int(prof_id)}", "")
            if raw_wl_sub.isdigit() and hasattr(self._wishlist_tab, "_subtabs"):
                sub_i = int(raw_wl_sub)
                if 0 <= sub_i < self._wishlist_tab._subtabs.count():
                    self._wishlist_tab._subtabs.setCurrentIndex(sub_i)

    def _save_window_state(self) -> None:
        geom_b64 = base64.b64encode(bytes(self.saveGeometry())).decode("ascii")
        self.db.set_setting("window_geometry", geom_b64)
        for key, splitter in self._managed_splitters().items():
            sizes = splitter.sizes()
            if len(sizes) == 2 and all(s >= 140 for s in sizes):
                self.db.set_setting(key, json.dumps(sizes))
        prof_id = self._current_profile.id if self._current_profile is not None else None
        if prof_id is not None:
            self.db.set_setting(f"last_page_idx_p{int(prof_id)}", str(self._pages.currentIndex()))
            if hasattr(self._wishlist_tab, "_subtabs"):
                self.db.set_setting(f"last_wl_subtab_p{int(prof_id)}", str(self._wishlist_tab._subtabs.currentIndex()))

    def _protected_undo_image_names(self) -> set[str]:
        names: set[str] = set()
        snaps_groups: list[list[object]] = [
            list(entry.get("snapshots") or [])
            for entry in self._undo.stack
            if entry.get("kind") in ("delete", "delete_shop")
        ]
        if self._undo.last_deleted_snapshot:
            snaps_groups.append(list(self._undo.last_deleted_snapshot))
        for group in snaps_groups:
            for snap in group:
                p = getattr(snap, "perfume", None)
                img = str(getattr(p, "image_local_path", "") or "")
                if img:
                    names.add(img)
        return names

    def _show_diagnostics_dialog(self) -> None:
        dlg = DiagnosticsDialog(
            db_path=self.db.db_path,
            active_profile=self._current_profile,
            profiles_count=len(self.db.list_profiles()),
            owned_count=len(self._owned_cache),
            wishlist_count=len(self._wishlist_cache),
            shop_count=len(self._shop_cache),
            shops_count=len(self._shops_cache),
            circuit_blocks=self.worker.active_circuit_blocks(),
            db=self.db,
            reset_circuit_blocks_cb=self.worker.clear_circuit_blocks,
            get_circuit_blocks_cb=self.worker.active_circuit_blocks,
            protected_images_cb=self._protected_undo_image_names,
            parent=self,
        )
        dlg.exec()

    # ------------------------------------------------------------------
    # Ładowanie danych, selektywne odświeżanie i cache indeksów
    # ------------------------------------------------------------------
    def _get_cached_list(self, list_type: str | None) -> list[Perfume]:
        if list_type is None:
            return list(self._owned_cache) + list(self._wishlist_cache) + list(self._shop_cache)
        if list_type == "wishlist":
            return list(self._wishlist_cache)
        if list_type == "shop":
            return list(self._shop_cache)
        return list(self._owned_cache)

    def _invalidate_caches(self, perfume_id: int | None = None, *, list_type: str | None = None) -> None:
        if list_type is None or list_type == "owned":
            self._owned_index_cache = None
        if list_type is None or list_type == "wishlist":
            self._wishlist_index_cache = None
        if list_type is None or list_type == "shop":
            self._shop_index_cache = None
            self._shop_offers_index = None
        if perfume_id is None:
            if list_type is None:
                self._haystack_cache.clear()
            else:
                target = (
                    self._owned_cache
                    if list_type == "owned"
                    else (self._wishlist_cache if list_type == "wishlist" else self._shop_cache)
                )
                for item in target:
                    if item.id is not None:
                        self._haystack_cache.pop(item.id, None)
        else:
            self._haystack_cache.pop(perfume_id, None)

    def _get_shop_offers_index(self) -> tuple[dict[str, list[Perfume]], dict[str, list[Perfume]]]:
        if self._shop_offers_index is None:
            by_frag: dict[str, list[Perfume]] = {}
            by_name: dict[str, list[Perfume]] = {}
            for sp in self._shop_cache:
                sp_frag = (sp.fragrantica_url or sp.fragrantica_en_url or "").strip().casefold()
                if sp_frag:
                    by_frag.setdefault(sp_frag, []).append(sp)
                for raw in (sp.name, sp.official_name, sp.display_title):
                    norm = " ".join((raw or "").strip().casefold().split())
                    if len(norm) >= 3:
                        by_name.setdefault(norm, []).append(sp)
            self._shop_offers_index = (by_frag, by_name)
        return self._shop_offers_index

    def _lookup_shop_offers_for(self, perfume: Perfume) -> list[Perfume]:
        """Wyszukuje pasujące oferty ze wszystkich sklepów w O(1) dla porównywarki 'Gdzie najtaniej?'."""
        if not self._shop_cache:
            return []
        by_frag, by_name = self._get_shop_offers_index()
        seen_ids: set[int] = set()
        out: list[Perfume] = []
        target_frag = (perfume.fragrantica_url or perfume.fragrantica_en_url or "").strip().casefold()
        if target_frag and target_frag in by_frag:
            for sp in by_frag[target_frag]:
                key = int(sp.id) if sp.id is not None else id(sp)
                if key not in seen_ids:
                    seen_ids.add(key)
                    out.append(sp)
        for raw in (perfume.name, perfume.official_name, perfume.display_title):
            norm = " ".join((raw or "").strip().casefold().split())
            if len(norm) >= 3 and norm in by_name:
                for sp in by_name[norm]:
                    key = int(sp.id) if sp.id is not None else id(sp)
                    if key not in seen_ids:
                        seen_ids.add(key)
                        out.append(sp)
        return out

    def _get_owned_match_index(self) -> PerfumeMatchIndex:
        if self._owned_index_cache is None:
            self._owned_index_cache = PerfumeMatchIndex(self._owned_cache)
        return self._owned_index_cache

    def _get_wishlist_match_index(self) -> PerfumeMatchIndex:
        if self._wishlist_index_cache is None:
            self._wishlist_index_cache = PerfumeMatchIndex(self._wishlist_cache)
        return self._wishlist_index_cache

    def _get_shop_match_index(self) -> PerfumeMatchIndex:
        if self._shop_index_cache is None:
            self._shop_index_cache = PerfumeMatchIndex(self._shop_cache)
        return self._shop_index_cache

    def _get_match_index(self, list_type: str) -> PerfumeMatchIndex:
        if list_type == "wishlist":
            return self._get_wishlist_match_index()
        if list_type == "shop":
            return self._get_shop_match_index()
        return self._get_owned_match_index()

    def _on_external_perfume_updated(self, perfume_id: int) -> None:
        rec = self.db.get_perfume(int(perfume_id))
        if rec is None:
            return
        self._reload_list(
            rec.list_type,
            keep_selected_id=int(perfume_id),
            preferred_shop_id=rec.shop_id if rec.list_type == "shop" else None,
        )

    def _on_arena_notes_changed(self) -> None:
        self._stats_tab.mark_dirty()
        self._export_tab.mark_dirty()
        for panel in self._all_detail_panels():
            if panel.current_perfume_id() is not None:
                panel.notes_timeline.reload()

    def _on_arena_rankings_changed(self) -> None:
        self._arena_stats_cache_key = None
        self._stats_tab.mark_dirty()
        self._export_tab.mark_dirty()
        self._refresh_collection_arena_stats()

    def _compute_unified_arena_stats_map(self, *, sessions: list | None = None) -> dict[int, object]:
        """Wspólny przelicznik punktów Areny BT dla całej domyślnej puli (owned + przetestowane spoza Kolekcji)."""
        from src.ranking_engine import compute_rankings  # noqa: PLC0415

        sess = sessions if sessions is not None else self.db.list_ranking_sessions(status="completed")
        if not sess:
            return {}
        tested_ids = {int(it.perfume_id) for s in sess for it in s.items}
        all_cached = (*self._owned_cache, *self._wishlist_cache, *self._shop_cache)
        universe = [
            p for p in all_cached if p.id is not None and (p.list_type == "owned" or int(p.id) in tested_ids)
        ]
        if not universe:
            universe = list(self._owned_cache)
        stats, _ = compute_rankings(universe, sess, compute_last_delta=False)
        return {st.perfume_id: st for st in stats if st.sessions_count > 0}

    def _refresh_collection_arena_stats(self) -> None:
        """Przelicza punkty BT z Areny dla pełnej domyślnej puli i aktualizuje pigułki na kartach Kolekcji."""
        sessions = self.db.list_ranking_sessions(status="completed")
        if not sessions:
            if self._arena_stats_cache_key != ():
                self._arena_stats_cache_key = ()
                self._collection_tab.set_arena_stats({})
                self._wishlist_tab.set_arena_stats({})
                self._shop_tab.set_arena_stats({})
            return
        completed_sig = tuple(
            (s.id, s.completed_at, tuple((it.perfume_id, it.rank_place) for it in s.items))
            for s in sessions
        )
        tested_ids = {int(it.perfume_id) for s in sessions for it in s.items}
        all_cached = (*self._owned_cache, *self._wishlist_cache, *self._shop_cache)
        universe_sig = tuple(
            int(p.id) for p in all_cached if p.id is not None and (p.list_type == "owned" or int(p.id) in tested_ids)
        )
        cache_key = (completed_sig, universe_sig)
        if cache_key == self._arena_stats_cache_key:
            return
        stats_map = self._compute_unified_arena_stats_map(sessions=sessions)
        self._arena_stats_cache_key = cache_key
        self._collection_tab.set_arena_stats(stats_map)
        self._wishlist_tab.set_arena_stats(stats_map)
        self._shop_tab.set_arena_stats(stats_map)

    def _replace_in_cache(self, perfume: Perfume, *, invalidate_match_index: bool = True) -> None:
        target = (
            self._owned_cache
            if perfume.list_type == "owned"
            else (self._wishlist_cache if perfume.list_type == "wishlist" else self._shop_cache)
        )
        for idx, item in enumerate(target):
            if item.id == perfume.id:
                target[idx] = perfume
                if invalidate_match_index:
                    self._invalidate_caches(perfume.id, list_type=perfume.list_type)
                elif perfume.id is not None:
                    self._haystack_cache.pop(perfume.id, None)
                return

    def _resolve_active_shop_id(self, preferred_id: int | None = None) -> int | None:
        if not self._shops_cache:
            return None
        valid_ids = {int(s.id) for s in self._shops_cache if s.id is not None}
        for cand in (preferred_id, self._active_shop_id, self.db.get_last_shop_id()):
            if cand == ALL_SHOPS_ID and len(self._shops_cache) >= 2:
                return ALL_SHOPS_ID
            if cand is not None and cand in valid_ids:
                return int(cand)
        first_id = self._shops_cache[0].id
        return int(first_id) if first_id is not None else None

    def _active_shop_obj(self) -> Shop | None:
        if self._active_shop_id is None or self._active_shop_id == ALL_SHOPS_ID:
            return None
        for s in self._shops_cache:
            if s.id == self._active_shop_id:
                return s
        return None

    def _active_shop_perfumes(self) -> list[Perfume]:
        if self._active_shop_id == ALL_SHOPS_ID:
            return list(self._shop_cache)
        if self._active_shop_id is not None:
            return [p for p in self._shop_cache if p.shop_id == self._active_shop_id]
        return []

    def _update_nav_badges(self) -> None:
        self._nav_buttons_by_page[0].setText(f"🏆  Kolekcja ({len(self._owned_cache)})")
        self._nav_buttons_by_page[2].setText(f"✨  Chcę mieć ({len(self._wishlist_cache)})")
        shop_btn = self._nav_buttons_by_page[5]
        shop_btn.setText(f"🛒  Sklepy ({len(self._shop_cache)})")
        if self._shops_cache:
            summary = ", ".join(f"{s.name}: {s.item_count}" for s in self._shops_cache[:6])
            if len(self._shops_cache) > 6:
                summary += f" (+{len(self._shops_cache) - 6})"
            shop_btn.setToolTip(plain_tooltip(f"Sklepy ({len(self._shops_cache)}): {summary}"))
        else:
            shop_btn.setToolTip("Brak zapisanych sklepów — kliknij, aby dodać pierwszy sklep")

    def _flush_active_secondary_tab(self) -> None:
        if self._closed:
            return
        idx = self._pages.currentIndex()
        if idx == 3:
            self._export_tab.refresh_if_dirty()
        elif idx == 4:
            self._stats_tab.refresh_if_dirty()
        elif idx == 6:
            self._ranking_tab.refresh_if_dirty()

    def _mark_secondary_tabs_dirty(self, *, immediate: bool = False) -> None:
        """Oznacza Eksport, Statystyki i Arenę jako nieaktualne z koalescencją przy pracy workera."""
        self._export_tab.mark_dirty()
        self._stats_tab.mark_dirty()
        self._ranking_tab.mark_dirty()
        idx = self._pages.currentIndex()
        if idx not in (3, 4, 6):
            return
        if immediate or not self._worker_busy:
            self._secondary_dirty_timer.stop()
            self._flush_active_secondary_tab()
        else:
            self._secondary_dirty_timer.start()

    def _refresh_active_secondary_tab(self) -> None:
        self._mark_secondary_tabs_dirty(immediate=True)

    def _reload_list(
        self,
        list_type: str,
        *,
        keep_selected_id: int | None = None,
        keep_selected_ids: set[int] | None = None,
        preferred_shop_id: int | None = None,
    ) -> None:
        """Selektywnie przeładowuje wyłącznie zmienioną listę (bez czyszczenia pozostałych list i ich cache)."""
        self._invalidate_caches(list_type=list_type)
        if list_type == "owned":
            self._shop_tab.invalidate_taste_cache()
        if list_type == "owned":
            self._owned_cache = self.db.list_perfumes("owned")
            self._refresh_collection_arena_stats()
            sel_owned = keep_selected_id if keep_selected_id is not None else self._detail_panel.current_perfume_id()
            self._collection_tab.load_collection(
                self._owned_cache,
                haystack_cache=self._haystack_cache,
                keep_selected_id=sel_owned,
                keep_selected_ids=keep_selected_ids,
                emit_if_same_id=True,
            )
        elif list_type == "wishlist":
            self._wishlist_cache = self.db.list_perfumes("wishlist")
            sel_wl = (
                keep_selected_id
                if keep_selected_id is not None
                else self._wishlist_tab.wishlist_detail.current_perfume_id()
            )
            self._wishlist_tab.load_wishlist(
                self._wishlist_cache,
                keep_selected_id=sel_wl,
                keep_selected_ids=keep_selected_ids,
            )
        else:
            self._shops_cache = self.db.list_shops()
            self._shop_cache = self.db.list_perfumes("shop")
            self._active_shop_id = self._resolve_active_shop_id(preferred_shop_id)
            sel_shop = (
                keep_selected_id
                if keep_selected_id is not None
                else self._shop_tab.detail_panel.current_perfume_id()
            )
            self._shop_tab.load_shop(
                self._active_shop_perfumes(),
                haystack_cache=self._haystack_cache,
                shops=self._shops_cache,
                active_shop_id=self._active_shop_id,
                keep_selected_id=sel_shop,
                keep_selected_ids=keep_selected_ids,
                emit_if_same_id=True,
            )
            self._sync_available_shops_in_tabs()

        self._update_nav_badges()
        self._refresh_active_secondary_tab()
        self._refresh_lan_snapshot()

    def _refresh_lan_snapshot(self) -> None:
        if self.lan_companion.is_running:
            self.lan_companion.set_items_snapshot([*self._owned_cache, *self._wishlist_cache, *self._shop_cache])

    def _reload_all(
        self,
        keep_owned_id: int | None = None,
        keep_wishlist_id: int | None = None,
        keep_shop_id: int | None = None,
        preferred_shop_id: int | None = None,
    ) -> None:
        self._owned_cache = self.db.list_perfumes("owned")
        self._wishlist_cache = self.db.list_perfumes("wishlist")
        self._shops_cache = self.db.list_shops()
        self._shop_cache = self.db.list_perfumes("shop")
        self._active_shop_id = self._resolve_active_shop_id(preferred_shop_id)
        self._invalidate_caches()
        self._update_nav_badges()

        sel_owned = keep_owned_id if keep_owned_id is not None else self._detail_panel.current_perfume_id()
        sel_wl = keep_wishlist_id if keep_wishlist_id is not None else self._wishlist_tab.wishlist_detail.current_perfume_id()
        sel_shop = keep_shop_id if keep_shop_id is not None else self._shop_tab.detail_panel.current_perfume_id()

        self._collection_tab.load_collection(
            self._owned_cache,
            haystack_cache=self._haystack_cache,
            keep_selected_id=sel_owned,
            emit_if_same_id=True,
        )
        self._refresh_collection_arena_stats()
        self._wishlist_tab.load_wishlist(self._wishlist_cache, keep_selected_id=sel_wl)
        self._shop_tab.load_shop(
            self._active_shop_perfumes(),
            haystack_cache=self._haystack_cache,
            shops=self._shops_cache,
            active_shop_id=self._active_shop_id,
            keep_selected_id=sel_shop,
            emit_if_same_id=True,
        )
        self._sync_available_shops_in_tabs()
        self._sync_batch_bar_profiles()
        self._sync_batch_bar_dynamic_options()
        self._refresh_active_secondary_tab()
        if hasattr(self, "lan_companion") and self.lan_companion.is_running:
            self.lan_companion.set_items_snapshot([*self._owned_cache, *self._wishlist_cache, *self._shop_cache])
        self._refresh_lan_snapshot()

    def _collect_dynamic_batch_options(self) -> tuple[list[str], list[str]]:
        quick_tags = list(
            dict.fromkeys(
                [
                    *QUICK_TAGS,
                    *(
                        t.strip()
                        for p in (*self._owned_cache, *self._wishlist_cache, *self._shop_cache)
                        for t in (p.user_tags or ())
                        if t.strip()
                    ),
                ]
            )
        )
        item_kinds = list(
            dict.fromkeys(
                [
                    *ITEM_KINDS,
                    *(
                        p.item_kind.strip()
                        for p in (*self._owned_cache, *self._wishlist_cache, *self._shop_cache)
                        if p.item_kind and p.item_kind.strip()
                    ),
                ]
            )
        )
        return quick_tags, item_kinds

    def _sync_batch_bar_dynamic_options(self) -> None:
        quick_tags, item_kinds = self._collect_dynamic_batch_options()
        for tab_bar in (
            self._collection_tab.batch_bar,
            self._wishlist_tab.batch_bar,
            self._shop_tab.batch_bar,
        ):
            tab_bar.set_dynamic_options(quick_tags=quick_tags, item_kinds=item_kinds)

    def _sync_available_shops_in_tabs(self) -> None:
        self._collection_tab.set_available_shops(self._shops_cache)
        self._wishlist_tab.set_available_shops(self._shops_cache)

    def _clear_all_filters(self) -> None:
        self._collection_tab.clear_all_filters(emit_if_same_id=False)

    def _apply_collection_filter(
        self,
        _text=None,
        keep_selected_id: int | None = None,
        *,
        emit_if_same_id: bool = False,
    ) -> None:
        self._collection_tab.apply_filter(keep_selected_id=keep_selected_id, emit_if_same_id=emit_if_same_id)

    # ------------------------------------------------------------------
    # Menu kontekstowe PPM, ustawianie pozycji #N i akcje zbiorcze (F4)
    # ------------------------------------------------------------------
    def _connect_batch_bar(self, bar: BatchActionBar, list_type: str) -> None:
        bar.setTierRequested.connect(lambda tier: self._on_batch_update(list_type, tier=tier))
        bar.setRatingRequested.connect(lambda rating: self._on_batch_update(list_type, user_rating=rating))
        bar.setKindRequested.connect(lambda kind: self._on_batch_update(list_type, item_kind=kind))
        bar.setVolumeRequested.connect(lambda vol: self._on_batch_update(list_type, volume=vol))
        bar.setPriceRequested.connect(lambda price: self._on_batch_update(list_type, price=price))
        bar.setRemainingPctRequested.connect(lambda pct: self._on_batch_set_remaining_pct(list_type, pct))
        bar.addTagRequested.connect(lambda tag: self._on_batch_update(list_type, add_tag=tag))
        bar.removeTagRequested.connect(lambda tag: self._on_batch_update(list_type, remove_tag=tag))
        if hasattr(bar, "addTagsRequested"):
            bar.addTagsRequested.connect(lambda tags: self._on_batch_update(list_type, add_tags=tags))
        if hasattr(bar, "removeTagsRequested"):
            bar.removeTagsRequested.connect(lambda tags: self._on_batch_update(list_type, remove_tags=tags))
        bar.copyNamesRequested.connect(lambda mode: self._on_batch_copy_names(list_type, mode=mode))
        bar.exportSelectedRequested.connect(
            lambda lt=list_type: self._on_export_filtered_items(
                self._selected_perfumes_for(lt),
                f"Zaznaczone ({len(self._selected_perfumes_for(lt))})",
            )
        )
        bar.shareCardSelectedRequested.connect(
            lambda lt=list_type: self._on_share_card_filtered_items(
                self._selected_perfumes_for(lt),
                f"Wybrane zapachy ({len(self._selected_perfumes_for(lt))})",
            )
        )
        bar.addToCapsuleRequested.connect(lambda: self._on_batch_add_to_capsule(list_type))
        bar.createPriceAlertsRequested.connect(lambda: self._on_batch_create_price_alerts(list_type))
        bar.refreshRequested.connect(lambda: self._on_batch_refresh(list_type))
        if hasattr(bar, "refreshSourceRequested"):
            bar.refreshSourceRequested.connect(lambda src: self._on_batch_refresh(list_type, only_source=src))
        bar.compareRequested.connect(lambda: self._on_batch_compare(list_type))
        bar.sendToArenaRequested.connect(lambda: self._on_batch_send_to_arena(list_type))
        bar.sendToCartRequested.connect(lambda: self._on_batch_send_to_cart(list_type))
        bar.moveListRequested.connect(lambda: self._on_batch_move(list_type))
        bar.copyToTargetRequested.connect(
            lambda tgt, sid: self._on_batch_copy_to_target(list_type, tgt, sid)
        )
        bar.copyToProfileRequested.connect(lambda pid, tlist: self._on_batch_copy_to_profile(list_type, pid, tlist))
        bar.deleteRequested.connect(lambda: self._on_batch_delete(list_type))
        del_sc = QShortcut(QKeySequence("Delete"), bar)
        del_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        del_sc.activated.connect(lambda lt=list_type, b=bar: self._on_batch_delete(lt) if b.isVisible() else None)

    def _selected_perfumes_for(self, list_type: str) -> list[Perfume]:
        return self._list_widget_for(list_type).selected_perfumes()

    def _flush_detail_for(self, list_type: str) -> None:
        self._detail_panel_for(list_type).flush_pending_edits()

    def _show_perfume_context_menu(self, perfume: Perfume, global_pos: QPoint, *, list_type: str) -> None:
        self._flush_detail_for(list_type)
        target_list = self._list_widget_for(list_type)
        selected_cnt = target_list.selected_count()
        if selected_cnt >= 2:
            selected_tags = sorted(
                {t.strip() for p in self._selected_perfumes_for(list_type) for t in (p.user_tags or ()) if t.strip()},
                key=str.casefold,
            )
            exec_batch_context_menu(
                self,
                db=self.db,
                current_profile_id=self._current_profile.id,
                count=selected_cnt,
                global_pos=global_pos,
                list_type=list_type,
                on_set_tier=lambda t: self._on_batch_update(list_type, tier=t),
                on_set_rating=lambda rv: self._on_batch_update(list_type, user_rating=rv),
                on_set_kind=lambda k: self._on_batch_update(list_type, item_kind=k),
                on_set_volume=lambda v: self._on_batch_update(list_type, volume=v),
                on_set_price=lambda pr: self._on_batch_update(list_type, price=pr),
                on_set_remaining_pct=(
                    (lambda pct: self._on_batch_set_remaining_pct(list_type, pct))
                    if list_type == "owned"
                    else None
                ),
                on_add_tag=lambda tg: self._on_batch_update(list_type, add_tag=tg),
                on_remove_tag=lambda tg: self._on_batch_update(list_type, remove_tag=tg),
                on_add_tags=lambda tgs: self._on_batch_update(list_type, add_tags=tgs),
                on_remove_tags=lambda tgs: self._on_batch_update(list_type, remove_tags=tgs),
                selected_tags=selected_tags,
                on_refresh=lambda: self._on_batch_refresh(list_type),
                on_refresh_source=lambda src: self._on_batch_refresh(list_type, only_source=src),
                on_compare=lambda: self._on_batch_compare(list_type),
                on_send_to_arena=(
                    (lambda: self._on_batch_send_to_arena(list_type))
                    if list_type in ("owned", "wishlist")
                    else None
                ),
                on_send_to_cart=(
                    (lambda: self._on_batch_send_to_cart(list_type))
                    if list_type in ("shop", "wishlist")
                    else None
                ),
                on_add_to_capsule=(
                    (lambda: self._on_batch_add_to_capsule(list_type))
                    if list_type == "owned"
                    else None
                ),
                on_create_price_alerts=(
                    (lambda: self._on_batch_create_price_alerts(list_type))
                    if list_type in ("owned", "wishlist")
                    else None
                ),
                on_move_list=lambda: self._on_batch_move(list_type),
                on_copy_to_target=lambda tgt, sid: self._on_batch_copy_to_target(list_type, tgt, sid),
                on_copy_to_profile=lambda pid, tl: self._on_batch_copy_to_profile(list_type, pid, tl),
                on_delete=lambda: self._on_batch_delete(list_type),
                quick_tags=self._collect_dynamic_batch_options()[0],
                item_kinds=self._collect_dynamic_batch_options()[1],
                on_copy_names=lambda: self._on_batch_copy_names(list_type),
                on_copy_by_mode=lambda mode: self._on_batch_copy_names(list_type, mode=mode),
                available_shops=self._shops_cache,
                current_shop_id=(
                    self._active_shop_id
                    if (list_type == "shop" and self._active_shop_id and self._active_shop_id > 0)
                    else None
                ),
                on_move_to_shop=self._on_batch_move_to_shop if list_type == "shop" else None,
                other_profiles=self._other_profiles_cache,
            )
            return

        exec_perfume_context_menu(
            self,
            db=self.db,
            current_profile_id=self._current_profile.id,
            perfume=perfume,
            global_pos=global_pos,
            list_type=list_type,
            target_list=target_list,
            palette=self._palette,
            on_manage_links=self._on_manage_links_requested,
            on_refresh=lambda p: self._on_refresh_requested(p, ""),
            on_refresh_source=lambda p, src: self._on_refresh_requested(p, "", only_source=src),
            on_move_list=self._on_move_list_requested,
            on_copy_to_target=self._on_copy_to_target,
            on_delete=self._confirm_and_delete,
            show_toast=self.show_toast,
            available_shops=self._shops_cache,
            on_move_to_shop=self._on_move_to_shop if list_type == "shop" else None,
            on_log_application=self._on_quick_log_application if list_type in ("owned", "wishlist") else None,
            on_open_notes_timeline=self._on_open_perfume_notes_dialog,
            on_send_to_arena=self._on_send_perfume_to_arena if list_type in ("owned", "wishlist") else None,
            on_open_layering=self._on_open_layering if list_type == "owned" else None,
            on_open_price_alert=(
                (lambda p: self._on_open_deals_center(initial_perfume_id=int(p.id)) if p.id is not None else None)
                if list_type in ("owned", "wishlist")
                else None
            ),
            on_open_batch_tracker=(
                (lambda p: self._on_open_batch_tracker(initial_perfume_id=int(p.id)) if p.id is not None else None)
                if list_type == "owned"
                else None
            ),
            on_add_to_cart=(
                (lambda p: self._on_open_shopping_cart(initial_selected_ids={int(p.id)}) if p.id is not None else None)
                if list_type in ("wishlist", "shop")
                else None
            ),
            on_add_to_capsule=(
                (lambda p: self._on_single_add_to_capsule(p)) if list_type == "owned" else None
            ),
            on_set_remaining_pct=self._on_set_single_remaining_pct if list_type == "owned" else None,
            on_set_tier=lambda p, t: self._on_single_field_update(p, tier=t),
            on_set_rating=lambda p, rv: self._on_single_field_update(p, user_rating=rv),
            on_set_kind=lambda p, k: self._on_single_field_update(p, item_kind=k),
            on_set_volume=lambda p, v: self._on_single_field_update(p, volume=v),
            on_set_price=lambda p, pr: self._on_single_field_update(p, price=pr),
            on_add_tag=lambda p, tg: self._on_single_field_update(p, add_tag=tg),
            on_remove_tag=lambda p, tg: self._on_single_field_update(p, remove_tag=tg),
            on_copy_by_mode=lambda p, mode: self._on_single_copy_by_mode(p, mode),
            quick_tags=self._collect_dynamic_batch_options()[0],
            item_kinds=self._collect_dynamic_batch_options()[1],
            on_filter_brand=lambda b: self._on_detail_term_filter_clicked(b),
            on_open_dupe_finder=lambda p: self._on_open_dupe_finder(initial_target_id=int(p.id)) if p.id is not None else None,
            on_open_decant_studio=(
                (lambda p: self._on_open_decant_studio(initial_perfume_id=int(p.id)) if p.id is not None else None)
                if list_type == "owned"
                else None
            ),
            on_open_ledger_history=lambda p: self._on_open_ledger(initial_perfume_id=int(p.id)) if p.id is not None else None,
            on_upgrade_to_bottle=self._on_upgrade_sample_to_bottle if list_type == "owned" else None,
            on_dispose_bottle=self._on_dispose_bottle if list_type == "owned" else None,
            other_profiles=self._other_profiles_cache,
        )

    def _on_batch_copy_names(self, list_type: str, *, mode: str = "plain") -> None:
        selected = self._selected_perfumes_for(list_type)
        if not selected:
            return
        lines: list[str] = []
        for p in selected:
            if mode == "details":
                extras = " · ".join(x for x in (p.item_kind, p.volume, p.price) if x)
                lines.append(f"{p.display_title} ({extras})" if extras else p.display_title)
            elif mode == "links":
                url = (
                    p.fragrantica_url
                    or p.fragrantica_en_url
                    or p.parfumo_url
                    or p.perfumehub_url
                    or p.scento_url
                    or ""
                )
                lines.append(f"{p.display_title} — {url}" if url else p.display_title)
            else:
                lines.append(p.display_title)
        txt = "\n".join(lines)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(txt)
        lbl = {"details": "nazw z poj./ceną", "links": "pozycji z linkami"}.get(mode, "nazw")
        self.show_toast(f"📋 Skopiowano {len(selected)} {lbl} do schowka")

    def _on_single_copy_by_mode(self, perfume: Perfume, mode: str = "plain") -> None:
        if mode == "details":
            extras = " · ".join(x for x in (perfume.item_kind, perfume.volume, perfume.price) if x)
            txt = f"{perfume.display_title} ({extras})" if extras else perfume.display_title
            lbl = "nazwę z poj./ceną"
        elif mode == "links":
            url = (
                perfume.fragrantica_url
                or perfume.fragrantica_en_url
                or perfume.parfumo_url
                or perfume.perfumehub_url
                or perfume.scento_url
                or ""
            )
            txt = f"{perfume.display_title} — {url}" if url else perfume.display_title
            lbl = "pozycję z linkiem"
        else:
            txt = perfume.display_title
            lbl = "nazwę zapachu"
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(txt)
        self.show_toast(f"📋 Skopiowano {lbl} do schowka")

    def _on_single_add_to_capsule(self, perfume: Perfume) -> None:
        from PySide6.QtWidgets import QInputDialog  # noqa: PLC0415

        from src.db_capsules_mixin import CapsuleItem  # noqa: PLC0415

        if perfume.id is None:
            return
        caps = self.db.list_capsules()
        if not caps:
            self.show_toast("Utwórz najpierw kapsułę w „🧳 Garderoba Kapsułowa”")
            return
        labels = [f"{c.name} ({len(c.items)} poz.)" for c in caps]
        picked, ok = QInputDialog.getItem(
            self,
            "Dodaj do Kapsuły",
            f"Wybierz kapsułę dla „{perfume.display_title}”:",
            labels,
            0,
            False,
        )
        if not ok or picked not in labels:
            return
        cap = caps[labels.index(picked)]
        if cap.id is None:
            return
        if any(int(it.perfume_id) == int(perfume.id) for it in cap.items):
            self.show_toast(f"„{perfume.display_title}” już jest w kapsule „{cap.name}”")
            return
        new_items = [*cap.items, CapsuleItem(perfume_id=int(perfume.id), role_label="Ręczny wybór")]
        self.db.replace_capsule_items(int(cap.id), new_items)
        self.show_toast(f"🧳 Dodano „{perfume.display_title}” do kapsuły „{cap.name}”")

    def _on_user_field_undo_snapshot(self, perfume: Perfume, prev_fields: dict[str, object], label: str) -> None:
        if perfume is None or perfume.id is None or not prev_fields:
            return
        pid = int(perfume.id)
        undo_entry: dict[str, object] = {
            "kind": "bulk_fields",
            "list_type": perfume.list_type,
            "prev_fields": {pid: dict(prev_fields)},
        }
        if "remaining_pct" in prev_fields and perfume.list_type == "owned":
            cleared_map = getattr(self, "_last_cleared_accs", {})
            if pid in cleared_map:
                undo_entry["prev_accs"] = {pid: cleared_map.pop(pid)}
            else:
                from src.ledger_analytics import clear_bottle_ml_accumulators  # noqa: PLC0415

                undo_entry["prev_accs"] = {pid: clear_bottle_ml_accumulators(self.db, pid)}
        self._push_undo(undo_entry)
        self.show_toast(
            f"✓ {label}",
            duration_ms=4500,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    def _on_parfumo_undo_snapshot(self, perfume: Perfume, prev_state: dict[str, object], label: str) -> None:
        if perfume is None or perfume.id is None:
            return
        undo_entry: dict[str, object] = {
            "kind": "parfumo_snapshot",
            "perfume_id": int(perfume.id),
            "list_type": perfume.list_type,
            "prev_state": prev_state,
        }
        self._push_undo(undo_entry)
        self.show_toast(
            f"✓ {label}",
            duration_ms=5000,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    def _on_season_threshold_changed(self, pct: int) -> None:
        from src.ui.saved_views import profile_pref_key  # noqa: PLC0415

        norm = int(pct) if int(pct) in (40, 50, 60) else 60
        self.db.set_setting(profile_pref_key("season_threshold_pct", self._current_profile.id), str(norm))
        self._collection_tab.set_season_threshold_pct(norm, emit_signal=False)
        self._wishlist_tab.set_season_threshold_pct(norm, emit_signal=False)
        self._shop_tab.set_season_threshold_pct(norm, emit_signal=False)
        if hasattr(self, "_stats_tab") and hasattr(self._stats_tab, "set_season_threshold_pct"):
            self._stats_tab.set_season_threshold_pct(norm, emit_signal=False)

    def _sync_season_threshold_from_prefs(self) -> None:
        from src.ui.saved_views import read_profile_pref  # noqa: PLC0415

        raw = read_profile_pref(self.db.get_setting, "season_threshold_pct", self._current_profile.id, "60").strip()
        norm = int(raw) if raw.isdigit() and int(raw) in (40, 50, 60) else 60
        self._collection_tab.set_season_threshold_pct(norm, emit_signal=False)
        self._wishlist_tab.set_season_threshold_pct(norm, emit_signal=False)
        self._shop_tab.set_season_threshold_pct(norm, emit_signal=False)
        if hasattr(self, "_stats_tab") and hasattr(self._stats_tab, "set_season_threshold_pct"):
            self._stats_tab.set_season_threshold_pct(norm, emit_signal=False)

    def _on_export_filtered_items(self, items: list[Perfume], label: str = "Widok") -> None:
        if not items:
            self.show_toast("⚠ Brak widocznych pozycji do eksportu")
            return
        self._export_tab.set_custom_scope(list(items), label)
        self._switch_page(3)
        self.show_toast(f"📤 Przekazano {len(items)} pozycji do Eksportu ({label})")

    def _on_share_card_filtered_items(self, items: list[Perfume], label: str = "Kolekcja") -> None:
        if not items:
            self.show_toast("⚠ Brak pozycji do wygenerowania Karty PNG")
            return
        self._export_tab.open_share_card_for_items(list(items), label)

    def _on_detail_term_filter_clicked(self, term: str, *, append: bool = False) -> None:
        from src.collection_filter import append_filter_term  # noqa: PLC0415

        clean = (term or "").strip()
        if not clean:
            return
        lt = self._active_visible_list_type() or "owned"
        if lt == "wishlist":
            self._wishlist_tab.focus_wishlist_search()
            edit = self._wishlist_tab._wl_search_edit
        elif lt == "shop":
            edit = self._shop_tab.search_edit
        else:
            self._switch_page(0)
            edit = self._collection_tab.search_edit
        new_q = append_filter_term(edit.text(), clean) if append else clean
        edit.setText(new_q)
        mode_lbl = "Dopisano do filtra" if append else "Filtrowanie po"
        self.show_toast(f"🔎 {mode_lbl}: {clean}")

    def _on_rank_badge_clicked(self, perfume: Perfume) -> None:
        if perfume is None or perfume.id is None:
            return
        lt = perfume.list_type
        target_list = self._list_widget_for(lt)
        if target_list.dragEnabled() and target_list.count() > 1:
            from src.ui.perfume_actions import prompt_set_rank_position  # noqa: PLC0415

            prompt_set_rank_position(self, target_list, perfume, show_toast=self.show_toast)
            return
        if lt == "shop":
            if perfume.shop_id is None or self._active_shop_id == ALL_SHOPS_ID:
                self.show_toast("ℹ Wybierz konkretny sklep, aby zmienić globalną pozycję #N")
                return
            full_list = [p for p in self._shop_cache if p.shop_id == perfume.shop_id]
            shop_id: int | None = int(perfume.shop_id)
        elif lt == "wishlist":
            full_list = list(self._wishlist_cache)
            shop_id = None
        else:
            full_list = list(self._owned_cache)
            shop_id = None
        total = len(full_list)
        if total <= 1:
            return
        from PySide6.QtWidgets import QInputDialog  # noqa: PLC0415

        dlg = QInputDialog(self)
        dlg.setWindowTitle("Ustaw globalną pozycję w rankingu")
        dlg.setInputMode(QInputDialog.InputMode.IntInput)
        dlg.setLabelText(f"Nowe miejsce globalne dla „{perfume.display_title}” (1 – {total}):")
        dlg.setIntRange(1, total)
        dlg.setIntValue(max(1, min(total, int(perfume.rank_position) + 1)))
        for lbl in dlg.findChildren(QLabel):
            lbl.setTextFormat(Qt.TextFormat.PlainText)
        if dlg.exec() != QInputDialog.DialogCode.Accepted:
            return
        new_idx = max(0, min(total - 1, dlg.intValue() - 1))
        prev_order = [int(p.id) for p in full_list if p.id is not None]
        if int(perfume.id) not in prev_order:
            return
        new_order = [pid for pid in prev_order if pid != int(perfume.id)]
        new_order.insert(new_idx, int(perfume.id))
        if new_order == prev_order:
            return
        if lt == "shop" and shop_id is not None:
            self.db.reorder_perfumes(new_order, list_type="shop", shop_id=shop_id)
        else:
            self.db.reorder_perfumes(new_order, list_type=lt)
        undo_entry: dict[str, object] = {
            "kind": "reorder",
            "list_type": lt,
            "shop_id": shop_id,
            "prev_order": prev_order,
            "is_auto_sort": False,
        }
        self._push_undo(undo_entry)
        self._reload_list(lt, keep_selected_id=int(perfume.id), preferred_shop_id=shop_id)
        self.show_toast(
            f"✓ Przeniesiono „{perfume.display_title}” na #{new_idx + 1}",
            duration_ms=4500,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    def _on_single_field_update(
        self,
        perfume: Perfume,
        *,
        tier: str | None = None,
        user_rating: float | None = None,
        item_kind: str | None = None,
        volume: str | None = None,
        price: str | None = None,
        add_tag: str | None = None,
        remove_tag: str | None = None,
    ) -> None:
        if perfume.id is None:
            return
        self._flush_detail_for_id(perfume.id)
        fresh = self.db.get_perfume(int(perfume.id))
        if fresh is None:
            return
        snap: dict[str, object] = {}
        new_tags: list[str] | None = None
        if tier is not None:
            snap["tier"] = fresh.tier
        if user_rating is not None:
            snap["user_rating"] = fresh.user_rating
        if item_kind is not None:
            snap["item_kind"] = fresh.item_kind
        if volume is not None:
            snap["volume"] = fresh.volume
        if price is not None:
            snap["price"] = fresh.price
        if add_tag is not None or remove_tag is not None:
            snap["user_tags"] = list(fresh.user_tags)
            tags = list(fresh.user_tags)
            if remove_tag is not None:
                rem_cf = remove_tag.strip().casefold()
                tags = [t for t in tags if t.strip().casefold() != rem_cf]
            if add_tag is not None and add_tag.strip():
                add_c = add_tag.strip()
                if not any(t.strip().casefold() == add_c.casefold() for t in tags):
                    tags.append(add_c)
            new_tags = tags
        if not snap:
            return
        undo_entry: dict[str, object] = {
            "kind": "bulk_fields",
            "list_type": fresh.list_type,
            "prev_fields": {int(fresh.id): snap},
        }
        self._push_undo(undo_entry)
        self.db.update_user_fields(
            int(fresh.id),
            tier=tier,
            user_rating=user_rating,
            item_kind=item_kind,
            volume=volume,
            price=price,
            user_tags=new_tags,
        )
        self._reload_list(
            fresh.list_type,
            keep_selected_id=int(fresh.id),
            preferred_shop_id=fresh.shop_id if fresh.list_type == "shop" else None,
        )
        self.show_toast(
            f"✓ Zaktualizowano „{fresh.display_title}”",
            duration_ms=4500,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    def _on_set_single_remaining_pct(self, perfume: Perfume, pct: int | None) -> None:
        from src.ledger_analytics import clear_bottle_ml_accumulators  # noqa: PLC0415

        if perfume.id is None:
            return
        pid = int(perfume.id)
        self._flush_detail_for_id(pid)
        prev_accs = {pid: clear_bottle_ml_accumulators(self.db, pid)}
        undo_entry: dict[str, object] = {
            "kind": "bulk_fields",
            "list_type": "owned",
            "prev_fields": {pid: {"remaining_pct": perfume.remaining_pct}},
            "prev_accs": prev_accs,
        }
        self._push_undo(undo_entry)
        self.db.update_user_fields(pid, remaining_pct=pct, update_remaining_pct=True)
        self._reload_list("owned")
        lbl = f"{pct}%" if pct is not None else "nieśledzony"
        self.show_toast(
            f"💧 Ustawiono poziom flakonu „{perfume.display_title}”: {lbl}",
            duration_ms=5000,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    # ------------------------------------------------------------------
    # Dodawanie, Import Backupu, Edycja, Ranking i Podobne zapachy
    # ------------------------------------------------------------------
    @staticmethod
    def _build_perfume_from_cleaned(entry: CleanedPerfumeEntry, list_type: str) -> Perfume:
        return Perfume(
            name=entry.clean_name,
            raw_input=entry.raw_line,
            list_type=list_type,
            volume=entry.extracted_volume,
            item_kind=entry.extracted_kind,
            price=entry.extracted_price,
            concentration=entry.extracted_concentration,
            fragrantica_url=entry.extracted_fragrantica_url,
            fragrantica_en_url=entry.extracted_fragrantica_en_url,
            parfumo_url=entry.extracted_parfumo_url,
            perfumehub_url=entry.extracted_perfumehub_url,
            scento_url=entry.extracted_scento_url,
            enrichment_status="pending",
        )

    def _on_quick_add_text(self, raw: str) -> None:
        entry = clean_perfume_line(raw)
        if entry is None:
            show_plain_message(
                self,
                "Nieprawidłowa nazwa",
                "Nie udało się odczytać nazwy perfum z wpisanego tekstu.",
                icon=QMessageBox.Icon.Warning,
            )
            return

        hit = self._get_owned_match_index().find_match(entry.clean_name, mode="smart")
        if hit is not None:
            reply = show_plain_message(
                self,
                "Możliwy duplikat",
                f"„{entry.clean_name}” wygląda na duplikat pozycji „{hit[0]}”, którą już masz w kolekcji.\n\nDodać mimo to?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._clear_undo_sort_state()
        created = self.db.add_perfume(self._build_perfume_from_cleaned(entry, "owned"))
        undo_entry: dict[str, object] | None = None
        if created.id is not None:
            undo_entry = {"kind": "bulk_add", "ids": [int(created.id)]}
            self._push_undo(undo_entry)
        self._quick_add_edit.clear()
        self._reload_list("owned", keep_selected_id=created.id)
        self.show_toast(
            f"✓ Dodano „{created.display_title}” do Kolekcji",
            duration_ms=5000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )
        self._start_enrich([created])

    def _on_bulk_import(self, entries: list[CleanedPerfumeEntry], target_list: str, auto_enrich: bool) -> None:
        batch_tags = self._bulk_tab.default_batch_tags() if hasattr(self._bulk_tab, "default_batch_tags") else []
        batch_tier = self._bulk_tab.default_batch_tier() if hasattr(self._bulk_tab, "default_batch_tier") else ""
        dup_mode = self._bulk_tab.duplicate_mode() if hasattr(self._bulk_tab, "duplicate_mode") else "skip"
        if target_list == "shop":
            self._on_shop_paste_offer(
                entries,
                False,
                auto_enrich,
                batch_tags=batch_tags,
                batch_tier=batch_tier,
                dup_mode=dup_mode,
            )
            return
        models = [self._build_perfume_from_cleaned(entry, target_list) for entry in entries]
        if batch_tags or batch_tier:
            for m in models:
                if batch_tags:
                    existing_cf = {t.casefold() for t in m.user_tags}
                    for bt in batch_tags:
                        if bt.casefold() not in existing_cf:
                            m.user_tags.append(bt)
                            existing_cf.add(bt.casefold())
                if batch_tier and not m.tier:
                    m.tier = batch_tier
        updated_cnt = 0
        merged_prev_fields: dict[int, dict[str, object]] = {}
        to_create: list[Perfume] = []
        if dup_mode == "merge_empty":
            existing_items = self._owned_cache if target_list == "owned" else self._wishlist_cache
            by_id = {int(p.id): p for p in existing_items if p.id is not None}
            m_idx = self._get_match_index(target_list)
            dirty_existing: dict[int, Perfume] = {}
            for m in models:
                lookup_name = (
                    f"{m.display_title} {m.concentration}".strip()
                    if (m.concentration and m.concentration.casefold() not in m.display_title.casefold())
                    else m.display_title
                )
                hit = m_idx.find_match_with_id(lookup_name, mode="smart")
                if hit is not None and hit[0] is not None and int(hit[0]) in by_id:
                    ex_p = by_id[int(hit[0])]
                    ex_id = int(ex_p.id) if ex_p.id is not None else 0
                    snap = merged_prev_fields.setdefault(ex_id, {}) if ex_id else {}
                    changed = False
                    for attr in (
                        "volume",
                        "item_kind",
                        "price",
                        "fragrantica_url",
                        "parfumo_url",
                        "perfumehub_url",
                        "scento_url",
                        "tier",
                    ):
                        if not getattr(ex_p, attr) and getattr(m, attr):
                            snap.setdefault(attr, getattr(ex_p, attr))
                            setattr(ex_p, attr, getattr(m, attr))
                            changed = True
                    if not ex_p.user_tags and m.user_tags:
                        snap.setdefault("user_tags", list(ex_p.user_tags))
                        ex_p.user_tags = list(m.user_tags)
                        changed = True
                    if changed and ex_id:
                        dirty_existing[ex_id] = ex_p
                    elif not snap and ex_id in merged_prev_fields:
                        merged_prev_fields.pop(ex_id, None)
                    continue
                if to_create:
                    batch_idx = PerfumeMatchIndex(to_create)
                    b_hit = batch_idx.find_match(lookup_name, mode="smart")
                    if b_hit is not None:
                        b_norm = normalize_search_text(b_hit[0])
                        target_new = next((nc for nc in to_create if normalize_search_text(nc.display_title) == b_norm), to_create[0])
                        for attr in (
                            "volume",
                            "item_kind",
                            "price",
                            "fragrantica_url",
                            "parfumo_url",
                            "perfumehub_url",
                            "scento_url",
                            "tier",
                        ):
                            if not getattr(target_new, attr) and getattr(m, attr):
                                setattr(target_new, attr, getattr(m, attr))
                        if not target_new.user_tags and m.user_tags:
                            target_new.user_tags = list(m.user_tags)
                        continue
                to_create.append(m)
            for ex_p in dirty_existing.values():
                self.db.update_perfume(ex_p)
                updated_cnt += 1
        else:
            to_create = models
        created = self.db.add_perfumes_bulk(to_create) if to_create else []
        undo_entry: dict[str, object] | None = None
        if created or merged_prev_fields:
            undo_entry = {
                "kind": "bulk_import_mixed",
                "list_type": target_list,
                "ids": [int(p.id) for p in created if p.id is not None],
                "prev_fields": merged_prev_fields,
            }
            self._push_undo(undo_entry)
        if target_list == "owned":
            self._clear_undo_sort_state("owned")
            self._reload_list("owned", keep_selected_id=created[0].id if created else None)
            self._switch_page(0)
        else:
            self._reload_list("wishlist", keep_selected_id=created[0].id if created else None)
            self._switch_page(2)
            self._wishlist_tab.show_wishlist_subtab()

        upd_part = f" · uzupełniono: {updated_cnt}" if updated_cnt else ""
        self.show_toast(
            f"✓ Dodano {len(created)} perfum{upd_part}",
            duration_ms=5500 if undo_entry is not None else 3200,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )
        if auto_enrich and created:
            self._start_enrich(created)

    def _on_bulk_import_to_shop(
        self,
        entries: list[CleanedPerfumeEntry],
        auto_enrich: bool,
        target_shop_id: int | None = None,
        new_shop_name: str = "",
    ) -> None:
        batch_tags = self._bulk_tab.default_batch_tags() if hasattr(self._bulk_tab, "default_batch_tags") else []
        batch_tier = self._bulk_tab.default_batch_tier() if hasattr(self._bulk_tab, "default_batch_tier") else ""
        dup_mode = self._bulk_tab.duplicate_mode() if hasattr(self._bulk_tab, "duplicate_mode") else "skip"
        if not self._on_shop_paste_offer(
            entries,
            False,
            auto_enrich,
            target_shop_id,
            new_shop_name,
            batch_tags=batch_tags,
            batch_tier=batch_tier,
            dup_mode=dup_mode,
        ):
            self._bulk_tab.restore_last_imported_text()

    def _resolve_or_create_target_shop(
        self,
        target_shop_id: int | None = None,
        new_shop_name: str = "",
    ) -> Shop:
        clean_new = (new_shop_name or "").strip()
        if target_shop_id == NEW_SHOP_SENTINEL:
            name_to_use = clean_new or self.db.next_default_shop_name()
            return self.db.get_or_create_shop(name_to_use)
        if clean_new:
            return self.db.get_or_create_shop(clean_new)
        if target_shop_id is not None and target_shop_id > 0:
            found = self.db.get_shop(target_shop_id)
            if found is not None:
                return found
        if self._active_shop_id is not None and self._active_shop_id > 0:
            found = self.db.get_shop(self._active_shop_id)
            if found is not None:
                return found
        return self.db.ensure_default_shop()

    def _on_shop_selected(self, shop_id: int | None) -> None:
        self._shop_tab.detail_panel.flush_pending_edits()
        prev_sid = self._active_shop_id
        self._active_shop_id = self._resolve_active_shop_id(shop_id)
        self.db.set_last_shop_id(self._active_shop_id)
        shop_items = self._active_shop_perfumes()
        self._shop_tab.load_shop(
            shop_items,
            haystack_cache=self._haystack_cache,
            shops=self._shops_cache,
            active_shop_id=self._active_shop_id,
            emit_if_same_id=True,
        )
        if (
            prev_sid is not None
            and self._active_shop_id is not None
            and prev_sid != self._active_shop_id
            and self._shop_tab._has_active_filters()
            and shop_items
            and self._shop_tab.shop_list.count() == 0
        ):
            shop_label = (
                "Wszystkie sklepy"
                if self._active_shop_id == ALL_SHOPS_ID
                else next((s.name for s in self._shops_cache if s.id == self._active_shop_id), "wybranym sklepie")
            )
            self.show_toast(
                f"ℹ Brak trafień dla aktywnych filtrów w „{shop_label}”",
                duration_ms=5500,
                action_label="✕ Wyczyść filtry",
                on_action=lambda: self._shop_tab.clear_all_filters(emit_if_same_id=True),
            )

    def _on_create_shop(self, name: str, notes: str = "") -> None:
        ship_meta = getattr(self._shop_tab, "last_shipping_meta", None)
        store_url = str(getattr(self._shop_tab, "last_store_url", "") or "")
        self._shop_tab.last_shipping_meta = None
        self._shop_tab.last_store_url = ""
        ship_cost, free_thr = ship_meta if ship_meta is not None else (0.0, None)
        try:
            created = self.db.create_shop(
                name,
                notes=notes,
                shipping_cost_pln=ship_cost,
                free_shipping_threshold_pln=free_thr,
                store_url=store_url,
            )
        except ValueError as exc:
            show_plain_message(self, "Nie można utworzyć sklepu", str(exc), icon=QMessageBox.Icon.Warning)
            return
        self.db.set_last_shop_id(created.id)
        self._reload_list("shop", preferred_shop_id=created.id)
        self.show_toast(f"🏪 Utworzono sklep „{created.name}”")

    def _on_edit_shop(self, shop_id: int, name: str, notes: str = "") -> None:
        ship_meta = getattr(self._shop_tab, "last_shipping_meta", None)
        store_url = getattr(self._shop_tab, "last_store_url", None)
        self._shop_tab.last_shipping_meta = None
        self._shop_tab.last_store_url = None
        ship_cost, free_thr = ship_meta if ship_meta is not None else (None, None)
        try:
            updated = self.db.update_shop(
                shop_id,
                name=name,
                notes=notes,
                shipping_cost_pln=ship_cost,
                free_shipping_threshold_pln=free_thr,
                update_free_threshold=(ship_meta is not None),
                store_url=str(store_url) if store_url is not None else None,
            )
        except ValueError as exc:
            show_plain_message(self, "Nie można zapisać zmian", str(exc), icon=QMessageBox.Icon.Warning)
            return
        self._reload_list("shop", preferred_shop_id=updated.id)
        self.show_toast(f"✓ Zaktualizowano sklep „{updated.name}”")

    def _on_delete_shop(self, shop_id: int) -> None:
        shop = self.db.get_shop(shop_id)
        if shop is None:
            return
        shop_name = shop.name
        shop_notes = shop.notes
        self._shop_tab.detail_panel.discard_pending_edits()
        shop_item_ids = [int(p.id) for p in self._shop_cache if p.shop_id == shop_id and p.id is not None]
        snapshots = self.db.snapshot_perfumes_for_undo(shop_item_ids) if shop_item_ids else []
        undo_entry: dict[str, object] = {
            "kind": "delete_shop",
            "shop_name": shop_name,
            "shop_notes": shop_notes,
            "store_url": shop.store_url or "",
            "shipping_cost_pln": float(shop.shipping_cost_pln or 0.0),
            "free_shipping_threshold_pln": shop.free_shipping_threshold_pln,
            "snapshots": snapshots,
        }
        self._push_undo(undo_entry)
        deleted_cnt = self.db.delete_shop(shop_id, protected_names=self._protected_undo_image_names())
        if self._active_shop_id == shop_id:
            self._active_shop_id = None
        self._reload_list("shop")
        self.db.set_last_shop_id(self._active_shop_id)
        self.show_toast(
            f"🗑 Usunięto sklep „{shop_name}” ({deleted_cnt} pozycji)",
            duration_ms=7000,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    def _on_copy_shop_to_profile(self, shop_id: int) -> None:
        from src.text_utils import pl_plural  # noqa: PLC0415
        from src.ui.shop_dialogs import CopyShopToProfileDialog  # noqa: PLC0415

        src_shop = self.db.get_shop(int(shop_id), profile_id=self._current_profile.id)
        if src_shop is None or src_shop.id is None:
            return
        others = [p for p in self.db.list_profiles() if p.id is not None and p.id != self._current_profile.id]
        if not others:
            self.show_toast("Utwórz najpierw drugi profil, aby skopiować tam sklep")
            return

        def _unlock(prof: UserProfile) -> bool:
            return prompt_pin_if_needed(
                self.db,
                prof,
                title="Weryfikacja profilu docelowego",
                heading=f"Wpisz PIN profilu „{prof.name}”, aby skopiować tam sklep „{src_shop.name}”",
                action_label="Odblokuj",
                palette=self._palette,
                parent=self,
            )

        dlg = CopyShopToProfileDialog(
            src_shop,
            others,
            list_shops_cb=lambda pid: self.db.list_shops(profile_id=pid),
            unlock_profile_cb=_unlock,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.result_data is None:
            return
        res = dlg.result_data
        target_prof = self.db.get_profile(res.target_profile_id)
        if target_prof is None or target_prof.id is None:
            return
        try:
            tgt_shop, copied, skipped = self.db.copy_shop_to_profile(
                int(src_shop.id),
                int(target_prof.id),
                source_profile_id=self._current_profile.id,
                target_shop_id=res.target_shop_id,
                new_shop_name=res.new_shop_name or None,
                mode=res.mode,
                preserve_offer_fields=res.preserve_offer_fields,
                preserve_shop_meta=res.preserve_shop_meta,
            )
        except ValueError as exc:
            show_plain_message(self, "Nie udało się skopiować sklepu", str(exc), icon=QMessageBox.Icon.Warning)
            return
        skip_txt = f" (pominięto {skipped} duplikatów)" if skipped else ""
        self.show_toast(
            f"📤 Skopiowano sklep „{src_shop.name}” → „{tgt_shop.name}” w profilu {target_prof.name}: "
            f"{len(copied)} {pl_plural(len(copied), 'pozycja', 'pozycje', 'pozycji')}{skip_txt}"
        )

    def _on_shop_quick_add(self, raw: str) -> None:
        entry = clean_perfume_line(raw)
        if entry is None:
            show_plain_message(
                self,
                "Nieprawidłowa nazwa",
                "Nie udało się odczytać nazwy perfum z wpisanego tekstu.",
                icon=QMessageBox.Icon.Warning,
            )
            return
        target_shop = self._resolve_or_create_target_shop()
        shop_items = [p for p in self._shop_cache if p.shop_id == target_shop.id]
        if shop_items:
            hit = PerfumeMatchIndex(shop_items).find_match(entry.clean_name, mode="smart")
            if hit is not None:
                reply = show_plain_message(
                    self,
                    "Możliwy duplikat w sklepie",
                    f"„{entry.clean_name}” wygląda na duplikat pozycji „{hit[0]}”, którą już masz w sklepie „{target_shop.name}”.\n\nDodać mimo to?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
        created = self.db.add_perfume(self._build_perfume_from_cleaned(entry, "shop"), shop_id=target_shop.id)
        undo_entry: dict[str, object] | None = None
        if created.id is not None:
            undo_entry = {"kind": "bulk_add", "ids": [int(created.id)]}
            self._push_undo(undo_entry)
        self.db.set_last_shop_id(target_shop.id)
        self._shop_tab.quick_add_edit.clear()
        self._reload_list("shop", keep_selected_id=created.id, preferred_shop_id=target_shop.id)
        self.show_toast(
            f"✓ Dodano „{created.display_title}” do sklepu „{target_shop.name}”",
            duration_ms=5000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )
        self._start_enrich([created])

    def _on_shop_paste_offer(
        self,
        entries: list[CleanedPerfumeEntry],
        replace_existing: bool,
        auto_enrich: bool,
        target_shop_id: int | None = None,
        new_shop_name: str = "",
        *,
        clear_dedupe_on_success: bool = False,
        batch_tags: list[str] | None = None,
        batch_tier: str = "",
        dup_mode: str = "duplicate",
    ) -> bool:
        if not entries:
            return False
        try:
            target_shop = self._resolve_or_create_target_shop(
                target_shop_id=target_shop_id,
                new_shop_name=new_shop_name,
            )
        except ValueError as exc:
            show_plain_message(self, "Nieprawidłowa nazwa sklepu", str(exc), icon=QMessageBox.Icon.Warning)
            return False
        replaced_snaps: list[DeletedPerfumeSnapshot] = []
        if replace_existing and target_shop.id is not None:
            self._shop_tab.detail_panel.discard_pending_edits()
            prev_ids = [int(p.id) for p in self._shop_cache if p.shop_id == target_shop.id and p.id is not None]
            if prev_ids:
                replaced_snaps = self.db.snapshot_perfumes_for_undo(prev_ids)
                if replaced_snaps:
                    self._last_deleted_snapshot = replaced_snaps
            self.db.clear_list("shop", shop_id=target_shop.id)
        models = [self._build_perfume_from_cleaned(entry, "shop") for entry in entries]
        if batch_tags or batch_tier:
            for m in models:
                if batch_tags:
                    existing_cf = {t.casefold() for t in m.user_tags}
                    for bt in batch_tags:
                        if bt.casefold() not in existing_cf:
                            m.user_tags.append(bt)
                            existing_cf.add(bt.casefold())
                if batch_tier and not m.tier:
                    m.tier = batch_tier
        updated_cnt = 0
        merged_prev_fields: dict[int, dict[str, object]] = {}
        to_create: list[Perfume] = []
        if not replace_existing and dup_mode == "merge_empty" and target_shop.id is not None:
            existing_shop = [p for p in self._shop_cache if p.shop_id == target_shop.id]
            by_id = {int(p.id): p for p in existing_shop if p.id is not None}
            m_idx = PerfumeMatchIndex(existing_shop)
            dirty_existing: dict[int, Perfume] = {}
            for m in models:
                lookup_name = (
                    f"{m.display_title} {m.concentration}".strip()
                    if (m.concentration and m.concentration.casefold() not in m.display_title.casefold())
                    else m.display_title
                )
                hit = m_idx.find_match_with_id(lookup_name, mode="smart")
                if hit is not None and hit[0] is not None and int(hit[0]) in by_id:
                    ex_p = by_id[int(hit[0])]
                    ex_id = int(ex_p.id) if ex_p.id is not None else 0
                    snap = merged_prev_fields.setdefault(ex_id, {}) if ex_id else {}
                    changed = False
                    for attr in (
                        "volume",
                        "item_kind",
                        "price",
                        "fragrantica_url",
                        "parfumo_url",
                        "perfumehub_url",
                        "scento_url",
                        "tier",
                    ):
                        if not getattr(ex_p, attr) and getattr(m, attr):
                            snap.setdefault(attr, getattr(ex_p, attr))
                            setattr(ex_p, attr, getattr(m, attr))
                            changed = True
                    if not ex_p.user_tags and m.user_tags:
                        snap.setdefault("user_tags", list(ex_p.user_tags))
                        ex_p.user_tags = list(m.user_tags)
                        changed = True
                    if changed and ex_id:
                        dirty_existing[ex_id] = ex_p
                    elif not snap and ex_id in merged_prev_fields:
                        merged_prev_fields.pop(ex_id, None)
                    continue
                if to_create:
                    batch_idx = PerfumeMatchIndex(to_create)
                    b_hit = batch_idx.find_match(lookup_name, mode="smart")
                    if b_hit is not None:
                        b_norm = normalize_search_text(b_hit[0])
                        target_new = next((nc for nc in to_create if normalize_search_text(nc.display_title) == b_norm), to_create[0])
                        for attr in (
                            "volume",
                            "item_kind",
                            "price",
                            "fragrantica_url",
                            "parfumo_url",
                            "perfumehub_url",
                            "scento_url",
                            "tier",
                        ):
                            if not getattr(target_new, attr) and getattr(m, attr):
                                setattr(target_new, attr, getattr(m, attr))
                        if not target_new.user_tags and m.user_tags:
                            target_new.user_tags = list(m.user_tags)
                        continue
                to_create.append(m)
            for ex_p in dirty_existing.values():
                self.db.update_perfume(ex_p)
                updated_cnt += 1
        else:
            to_create = models
        created = self.db.add_perfumes_bulk(to_create, shop_id=target_shop.id) if to_create else []
        replaced_entry: dict[str, object] | None = None
        if replace_existing and (replaced_snaps or created):
            replaced_entry = {
                "kind": "replace_shop_offer",
                "shop_id": target_shop.id,
                "snapshots": replaced_snaps,
                "created_ids": [int(p.id) for p in created if p.id is not None],
            }
            self._push_undo(replaced_entry)
        undo_entry: dict[str, object] | None = replaced_entry
        if replaced_entry is None and (created or merged_prev_fields):
            undo_entry = {
                "kind": "bulk_import_mixed",
                "list_type": "shop",
                "shop_id": target_shop.id,
                "ids": [int(p.id) for p in created if p.id is not None],
                "prev_fields": merged_prev_fields,
            }
            self._push_undo(undo_entry)
        if clear_dedupe_on_success:
            self._wishlist_tab.clear_dedupe_after_save()
        self.db.set_last_shop_id(target_shop.id)
        self._reload_list(
            "shop",
            keep_selected_id=created[0].id if created else None,
            preferred_shop_id=target_shop.id,
        )
        self._switch_page(5)
        action_lbl = (
            f"Zapisano ofertę sklepu „{target_shop.name}”"
            if replace_existing
            else f"Dodano do sklepu „{target_shop.name}”"
        )
        upd_part = f" · uzupełniono: {updated_cnt}" if updated_cnt else ""
        if replaced_entry is not None:
            self.show_toast(
                f"🛒 {action_lbl}: {len(created)} pozycji",
                duration_ms=7000,
                action_label="↩ Przywróć poprzednie",
                on_action=lambda e=replaced_entry: self._undo_specific_entry(e),
            )
        else:
            self.show_toast(
                f"🛒 {action_lbl}: {len(created)} pozycji{upd_part}",
                duration_ms=5500 if undo_entry is not None else 3200,
                action_label="↩ Cofnij" if undo_entry is not None else "",
                on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
            )
        if auto_enrich and created:
            self._start_enrich(created)
        return True

    def _on_open_perfumehub_import(self) -> None:
        from src.perfumehub_importer import build_perfume_from_ph_offer  # noqa: PLC0415
        from src.ui.perfumehub_import_dialog import PerfumeHubImportDialog  # noqa: PLC0415

        breaker, limiter = self.worker.shared_http_controls()
        dlg = PerfumeHubImportDialog(
            self._shops_cache,
            active_shop_id=self._active_shop_id,
            owned_perfumes=self._owned_cache,
            all_shop_perfumes=self._shop_cache,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            profile_id=self._current_profile.id,
            breaker=breaker,
            limiter=limiter,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.result_data is None:
            return
        res = dlg.result_data
        if not res.offers:
            return
        try:
            target_shop = self._resolve_or_create_target_shop(
                target_shop_id=res.target_shop_id,
                new_shop_name=res.new_shop_name,
            )
        except ValueError as exc:
            show_plain_message(self, "Nieprawidłowa nazwa sklepu", str(exc), icon=QMessageBox.Icon.Warning)
            return
        models = [build_perfume_from_ph_offer(offer, list_type="shop") for offer in res.offers]
        existing_bucket = [p for p in self._shop_cache if p.shop_id == target_shop.id] if target_shop.id is not None else []
        if existing_bucket:
            idx_ex = PerfumeMatchIndex(existing_bucket)
            dup_models = [m for m in models if idx_ex.find_match(m.display_title, mode="smart") is not None]
            if dup_models:
                dup_names = ", ".join(m.display_title for m in dup_models[:6])
                if len(dup_models) > 6:
                    dup_names += f" (+{len(dup_models) - 6})"
                reply = show_plain_message(
                    self,
                    "Wykryto duplikaty w sklepie docelowym",
                    f"Następujące pozycje wyglądają na już obecne w sklepie „{target_shop.name}”:\n{dup_names}\n\n"
                    "• Tak — pomiń duplikaty i dodaj pozostałe\n"
                    "• Nie — dodaj wszystkie mimo to\n"
                    "• Anuluj — przerwij import",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                    default_button=QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Cancel:
                    return
                if reply == QMessageBox.StandardButton.Yes:
                    dup_set = {id(m) for m in dup_models}
                    models = [m for m in models if id(m) not in dup_set]
                    if not models:
                        self.show_toast("Pominięto — wszystkie wybrane oferty już są w tym sklepie")
                        return
        created = self.db.add_perfumes_bulk(models, shop_id=target_shop.id)
        undo_entry: dict[str, object] | None = None
        if created:
            undo_entry = {"kind": "bulk_add", "ids": [int(p.id) for p in created if p.id is not None]}
            self._push_undo(undo_entry)
        self.db.set_last_shop_id(target_shop.id)
        self._reload_list(
            "shop",
            keep_selected_id=created[0].id if created else None,
            preferred_shop_id=target_shop.id,
        )
        self._switch_page(5)
        self.show_toast(
            f"🌐 Dodano {len(created)} flakonów z PerfumeHub do sklepu „{target_shop.name}”",
            duration_ms=6000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )
        if res.auto_enrich_rest and created:
            self._start_enrich(created)

    def _on_shop_clear_offer(self) -> None:
        cur_shop = self._active_shop_obj()
        if cur_shop is None or cur_shop.id is None:
            return
        self._shop_tab.detail_panel.discard_pending_edits()
        prev_ids = [int(p.id) for p in self._shop_cache if p.shop_id == cur_shop.id and p.id is not None]
        snapshots = self.db.snapshot_perfumes_for_undo(prev_ids) if prev_ids else []
        undo_entry: dict[str, object] | None = None
        if snapshots:
            self._last_deleted_snapshot = snapshots
            undo_entry = {"kind": "delete", "snapshots": snapshots, "list_type": "shop"}
            self._push_undo(undo_entry)
        removed = self.db.clear_list("shop", shop_id=cur_shop.id)
        self._reload_list("shop", preferred_shop_id=cur_shop.id)
        self.show_toast(
            f"🗑 Wyczyszczono sklep „{cur_shop.name}” ({removed} pozycji)",
            duration_ms=7000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )

    def _on_add_entries_to_wishlist(self, entries: list[CleanedPerfumeEntry], auto_enrich: bool) -> None:
        models = [self._build_perfume_from_cleaned(entry, "wishlist") for entry in entries]
        created = self.db.add_perfumes_bulk(models)
        undo_entry: dict[str, object] | None = None
        if created:
            undo_entry = {"kind": "bulk_add", "ids": [int(p.id) for p in created if p.id is not None]}
            self._push_undo(undo_entry)
        self._reload_list("wishlist", keep_selected_id=created[0].id if created else None)
        self.show_toast(
            f"✓ Dodano {len(created)} pozycji do Listy Życzeń",
            duration_ms=5500 if undo_entry is not None else 3200,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )
        if auto_enrich and created:
            self._start_enrich(created)

    def _on_add_entries_to_owned(self, entries: list[CleanedPerfumeEntry], auto_enrich: bool) -> None:
        models = [self._build_perfume_from_cleaned(entry, "owned") for entry in entries]
        created = self.db.add_perfumes_bulk(models)
        undo_entry: dict[str, object] | None = None
        if created:
            undo_entry = {"kind": "bulk_add", "ids": [int(p.id) for p in created if p.id is not None]}
            self._push_undo(undo_entry)
        self._reload_list("owned", keep_selected_id=created[0].id if created else None)
        self.show_toast(
            f"✓ Dodano {len(created)} pozycji do Mojej Kolekcji",
            duration_ms=5500 if undo_entry is not None else 3200,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )
        if auto_enrich and created:
            self._start_enrich(created)

    def _on_add_discovery_results(self, results: list[DiscoveryResult], list_type: str) -> None:
        if not results:
            return
        target = list_type if list_type in ("owned", "wishlist", "shop") else "wishlist"
        target_shop_id: int | None = None
        target_shop_name = ""
        replace_existing = False
        if target == "shop":
            from src.ui.shop_dialogs import SaveToShopTargetDialog  # noqa: PLC0415

            dlg = SaveToShopTargetDialog(
                self._shops_cache,
                active_shop_id=self._active_shop_id,
                item_count=len(results),
                parent=self,
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                self._discovery_tab.unmark_added(results)
                return
            try:
                target_shop = self._resolve_or_create_target_shop(
                    target_shop_id=dlg.selected_shop_id,
                    new_shop_name=dlg.new_shop_name,
                )
            except ValueError as exc:
                self._discovery_tab.unmark_added(results)
                show_plain_message(self, "Nieprawidłowa nazwa sklepu", str(exc), icon=QMessageBox.Icon.Warning)
                return
            target_shop_id = target_shop.id
            target_shop_name = target_shop.name
            replace_existing = bool(dlg.replace_existing)
            replaced_snaps: list[DeletedPerfumeSnapshot] = []
            if replace_existing and target_shop_id is not None:
                prev_ids = [int(p.id) for p in self._shop_cache if p.shop_id == target_shop_id and p.id is not None]
                if prev_ids:
                    replaced_snaps = self.db.snapshot_perfumes_for_undo(prev_ids)
                    if replaced_snaps:
                        self._last_deleted_snapshot = replaced_snaps
                self.db.clear_list("shop", shop_id=target_shop_id)
                existing_bucket: list[Perfume] = []
            else:
                existing_bucket = [p for p in self._shop_cache if p.shop_id == target_shop_id]
        else:
            replaced_snaps = []
            existing_bucket = self._owned_cache if target == "owned" else self._wishlist_cache
        match_idx = PerfumeMatchIndex(existing_bucket) if existing_bucket else None
        fresh_results: list[DiscoveryResult] = []
        skipped_results: list[DiscoveryResult] = []
        for res in results:
            if match_idx is not None and match_idx.find_match(res.display_name, mode="smart") is not None:
                skipped_results.append(res)
                continue
            fresh_results.append(res)
        skipped_dups = len(skipped_results)
        if skipped_results and target != "shop":
            self._discovery_tab.unmark_added(skipped_results, list_type=target)
        if not fresh_results:
            if replace_existing and target_shop_id is not None:
                if replaced_snaps:
                    self._push_undo(
                        {
                            "kind": "replace_shop_offer",
                            "shop_id": target_shop_id,
                            "snapshots": replaced_snaps,
                            "created_ids": [],
                        }
                    )
                self._reload_list("shop", preferred_shop_id=target_shop_id)
            self.show_toast(f"Pominięto — wszystkie zaznaczone pozycje już istnieją ({skipped_dups} duplikatów)")
            return
        models = [build_perfume_from_discovery(res, list_type=target) for res in fresh_results]
        created = self.db.add_perfumes_bulk(models, shop_id=target_shop_id)
        undo_entry: dict[str, object] | None = None
        if replace_existing and (replaced_snaps or created):
            undo_entry = {
                "kind": "replace_shop_offer",
                "shop_id": target_shop_id,
                "snapshots": replaced_snaps,
                "created_ids": [int(p.id) for p in created if p.id is not None],
            }
            self._push_undo(undo_entry)
        elif created:
            undo_entry = {"kind": "bulk_add", "ids": [int(p.id) for p in created if p.id is not None]}
            self._push_undo(undo_entry)
        if target == "shop" and target_shop_id is not None:
            self.db.set_last_shop_id(target_shop_id)
        self._reload_list(
            target,
            keep_selected_id=created[0].id if created else None,
            preferred_shop_id=target_shop_id,
        )
        self._discovery_tab.refresh_existing_badges()
        label = f"sklepu „{target_shop_name}”" if target == "shop" and target_shop_name else _LIST_GENITIVE_LABELS.get(target, "Sklepu")
        dup_part = f" (pominięto {skipped_dups} duplikatów)" if skipped_dups else ""
        needs_cover = [p for p in created if p.image_url and not p.image_local_path]
        target_page = 0 if target == "owned" else (2 if target == "wishlist" else 5)
        if self._discovery_tab.should_auto_download_covers() and created:
            self.show_toast(
                f"✓ Dodano {len(created)} pozycji z Odkrywcy do {label}{dup_part} — pobieram okładki",
                duration_ms=6500,
                action_label="↩ Cofnij" if undo_entry is not None else "",
                on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
            )
            self._start_enrich(created, skip_existing_sources=True)
        else:
            def _jump_added(tp: int = target_page, t: str = target) -> None:
                self._switch_page(tp)
                if t == "wishlist":
                    self._wishlist_tab.show_wishlist_subtab()

            cover_hint = " · okładki: użyj „Odśwież”" if needs_cover else ""
            self.show_toast(
                f"✓ Dodano {len(created)} pozycji z Odkrywcy do {label}{dup_part}{cover_hint}",
                duration_ms=6500,
                action_label="↩ Cofnij" if undo_entry is not None else "→ Przejdź",
                on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else _jump_added,
            )

    @staticmethod
    def _has_rich_perfume_data(p: Perfume) -> bool:
        return bool(
            p.accords
            or p.notes.all_notes()
            or p.user_notes.strip()
            or p.user_rating > 0
            or p.metrics.fragrantica_rating is not None
            or p.metrics.has_parfumo_metrics()
        )

    def _on_import_backup(
        self,
        perfumes: list[Perfume],
        source_profile: str = "",
        raw_sessions: list[dict] | None = None,
        raw_notes: list[dict] | None = None,
        raw_shops: list[dict] | None = None,
    ) -> None:
        self._flush_all_detail_panels()
        other_profile_note = ""
        if source_profile and source_profile.casefold() != self._current_profile.name.casefold():
            other_profile_note = (
                f"Plik został wyeksportowany z profilu „{source_profile}” "
                f"(import trafi do aktywnego profilu „{self._current_profile.name}”).\n\n"
            )

        active_shop = self._active_shop_obj()
        default_shop_name = active_shop.name if active_shop is not None else DEFAULT_SHOP_NAME

        skip_preview = plan_backup_import(
            perfumes,
            self._owned_cache,
            self._wishlist_cache,
            existing_shop=self._shop_cache,
            default_shop_name=default_shop_name,
            strategy="skip",
        )
        dup_count = skip_preview.skipped

        strategy = "skip"
        if dup_count > 0:
            box = QMessageBox(self)
            box.setWindowTitle("Import z JSON — wykryto duplikaty")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(
                f"{other_profile_note}"
                f"Plik zawiera {len(perfumes)} perfum, z czego {dup_count} pokrywa się z już istniejącymi.\n"
                "Jak obsłużyć istniejące pozycje?"
            )
            btn_skip = box.addButton("Pomiń duplikaty (zalecane)", QMessageBox.ButtonRole.AcceptRole)
            btn_overwrite = box.addButton("Nadpisz istniejące", QMessageBox.ButtonRole.ActionRole)
            btn_copy = box.addButton("Dodaj jako nowe kopie", QMessageBox.ButtonRole.ActionRole)
            btn_cancel = box.addButton("Anuluj", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_skip)
            box.exec()
            clicked = box.clickedButton()
            if clicked == btn_cancel or clicked is None:
                return
            if clicked == btn_overwrite:
                strategy = "overwrite"
            elif clicked == btn_copy:
                strategy = "copy"

        plan = (
            skip_preview
            if strategy == "skip"
            else plan_backup_import(
                perfumes,
                self._owned_cache,
                self._wishlist_cache,
                existing_shop=self._shop_cache,
                default_shop_name=default_shop_name,
                strategy=strategy,
            )
        )

        if strategy == "overwrite" and plan.to_update:
            existing_by_id = {
                int(p.id): p
                for p in (*self._owned_cache, *self._wishlist_cache, *self._shop_cache)
                if p.id is not None
            }
            would_strip_rich = sum(
                1
                for incoming in plan.to_update
                if incoming.id is not None
                and incoming.id in existing_by_id
                and self._has_rich_perfume_data(existing_by_id[incoming.id])
                and not self._has_rich_perfume_data(incoming)
            )
            would_overwrite_user = sum(
                1
                for incoming in plan.to_update
                if incoming.id is not None
                and incoming.id in existing_by_id
                and (
                    (existing_by_id[incoming.id].user_notes.strip() and incoming.user_notes.strip() != existing_by_id[incoming.id].user_notes.strip())
                    or (existing_by_id[incoming.id].user_rating > 0 and incoming.user_rating != existing_by_id[incoming.id].user_rating)
                    or (existing_by_id[incoming.id].tier and incoming.tier != existing_by_id[incoming.id].tier)
                )
            )
            if would_strip_rich > 0 or would_overwrite_user > 0:
                warn_lines = []
                if would_strip_rich > 0:
                    warn_lines.append(
                        f"Nadpisanie usunie pobrane akordy, nuty, oceny lub notatki dla {would_strip_rich} istniejących pozycji."
                    )
                if would_overwrite_user > 0:
                    warn_lines.append(
                        f"Nadpisanie zmieni prywatne notatki, oceny lub Tier dla {would_overwrite_user} istniejących pozycji "
                        "(puste pola w JSON zachowają dotychczasowe wartości z bazy)."
                    )
                confirm = show_plain_message(
                    self,
                    "Uwaga — potwierdź nadpisanie danych",
                    "\n".join(warn_lines) + "\n\nCzy na pewno chcesz nadpisać istniejące dane?",
                    icon=QMessageBox.Icon.Warning,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if confirm != QMessageBox.StandardButton.Yes:
                    return

        self._clear_undo_sort_state()
        has_extras = bool(raw_sessions or raw_notes or raw_shops)
        safety_bak_name = ""
        if (
            (strategy in ("overwrite", "copy") or bool(other_profile_note))
            and str(self.db.db_path) != ":memory:"
            and self.db.db_path.exists()
        ):
            from datetime import UTC, datetime  # noqa: PLC0415

            stamp = datetime.now(tz=UTC).astimezone().strftime("%Y%m%d_%H%M%S_%f")
            bak_path = self.db.db_path.with_name(f"{self.db.db_path.name}.pre_json_import_{stamp}.bak")
            try:
                saved_bak = self.db.backup_database(bak_path)
                safety_bak_name = saved_bak.name
            except (OSError, sqlite3.Error) as exc:
                _log.warning("Nie udało się zapisać kopii bezpieczeństwa przed importem JSON: %s", exc)
                show_plain_message(
                    self,
                    "Błąd kopii bezpieczeństwa",
                    f"Nie udało się utworzyć kopii bezpieczeństwa przed importem JSON:\n{exc}",
                    icon=QMessageBox.Icon.Warning,
                )
                return
        prev_ids = {
            int(p.id)
            for p in (*self._owned_cache, *self._wishlist_cache, *self._shop_cache)
            if p.id is not None
        }
        imported_sessions = 0
        imported_notes = 0
        if has_extras:
            _added, _updated, imported_sessions, imported_notes = self.db.apply_full_backup_import(
                plan,
                raw_sessions=raw_sessions or [],
                raw_notes=raw_notes or [],
                shops_meta=raw_shops or [],
            )
        else:
            apply_backup_plan(self.db, plan)

        self._reload_all()
        if imported_sessions or imported_notes:
            for panel in self._all_detail_panels():
                if panel.current_perfume_id() is not None:
                    panel.notes_timeline.reload()
        undo_entry: dict[str, object] | None = None
        if strategy in ("skip", "copy") and not plan.to_update and not has_extras:
            after_ids = {
                int(p.id)
                for p in (*self._owned_cache, *self._wishlist_cache, *self._shop_cache)
                if p.id is not None
            }
            new_ids = sorted(after_ids - prev_ids)
            if new_ids:
                undo_entry = {"kind": "bulk_add", "ids": new_ids}
                self._push_undo(undo_entry)
        src_suffix = f" (z profilu {source_profile})" if other_profile_note else ""
        extras_suffix = (
            f"; Arena: +{imported_sessions}, Dziennik: +{imported_notes}"
            if (imported_sessions or imported_notes)
            else ""
        )
        un_s, un_n = getattr(self.db, "last_import_unmatched", (0, 0)) if has_extras else (0, 0)
        unmatched_parts: list[str] = []
        if un_s > 0:
            unmatched_parts.append(f"{un_s} sesji Areny")
        if un_n > 0:
            unmatched_parts.append(f"{un_n} wpisów Dziennika")
        unmatched_suffix = f"; pominięto niedopasowanych: {', '.join(unmatched_parts)}" if unmatched_parts else ""
        bak_suffix = f"; kopia: {safety_bak_name}" if safety_bak_name else ""
        self.show_toast(
            f"✓ Import JSON{src_suffix}: dodano {len(plan.to_add)}, nadpisano {len(plan.to_update)}, pominięto {plan.skipped}{extras_suffix}{unmatched_suffix}{bak_suffix}",
            duration_ms=6500 if undo_entry is not None else 4800,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )

    def _on_similar_perfume_clicked(self, name: str) -> None:
        """Po kliknięciu podobnego zapachu: skocz do niego w kolekcji lub dodaj na Listę Życzeń."""
        hit_owned = self._get_owned_match_index().find_match_with_id(name, mode="smart")
        if hit_owned is not None and hit_owned[0] is not None:
            match_id = hit_owned[0]
            match_obj = next((p for p in self._owned_cache if p.id == match_id), None)
            if match_obj is not None:
                self._clear_all_filters()
                self._switch_page(0)
                self._collection_list.select_by_id(match_id)
                self.show_toast(f"✓ Masz już „{match_obj.display_title}” w swojej kolekcji (#{match_obj.rank_position + 1})")
                return

        hit_wl = self._get_wishlist_match_index().find_match_with_id(name, mode="smart")
        if hit_wl is not None and hit_wl[0] is not None:
            match_id = hit_wl[0]
            match_wl = next((p for p in self._wishlist_cache if p.id == match_id), None)
            if match_wl is not None:
                self._switch_page(2)
                self._wishlist_tab.select_wishlist_perfume(match_id)
                self.show_toast(f"⭐ „{match_wl.display_title}” jest już na Twojej Liście Życzeń")
                return

        # Sprawdź oferty zapisanych Sklepów zanim zaproponujesz dodanie na Życzenia
        shop_matches = [
            p
            for p in self._shop_cache
            if p.id is not None
        ]
        if shop_matches:
            from src.deduplicator import PerfumeMatchIndex  # noqa: PLC0415
            from src.models import effective_pln_price  # noqa: PLC0415

            shop_idx = PerfumeMatchIndex(shop_matches)
            s_hit = shop_idx.find_match_with_id(name, mode="smart")
            if s_hit is not None and s_hit[0] is not None:
                matching_offers = [
                    sp for sp in shop_matches if sp.id == s_hit[0]
                ]
                if not matching_offers:
                    matching_offers = []
                # Wybierz najtańszą ofertę sklepową dla zapachu
                cand_obj = matching_offers[0] if matching_offers else None
                if cand_obj is not None:
                    cand_idx = PerfumeMatchIndex([cand_obj])
                    best_offer = min(
                        (
                            sp
                            for sp in shop_matches
                            if cand_idx.find_match(sp.display_title, mode="smart") is not None
                        ),
                        key=lambda sp: effective_pln_price(sp) if effective_pln_price(sp) is not None else 1e12,
                        default=cand_obj,
                    )
                    pr_v = effective_pln_price(best_offer)
                    pr_s = f" ({pr_v:.0f} zł)" if pr_v is not None else ""
                    box = QMessageBox(self)
                    box.setWindowTitle("Znaleziono w Sklepach")
                    box.setIcon(QMessageBox.Icon.Question)
                    box.setTextFormat(Qt.TextFormat.PlainText)
                    box.setText(
                        f"Nie masz jeszcze „{name}” w Kolekcji ani na Liście Życzeń, "
                        f"ale jest dostępny w sklepie „{best_offer.shop_name or 'Sklep'}”{pr_s}."
                    )
                    btn_shop = box.addButton("🏪 Pokaż najtańszą ofertę w Sklepie", QMessageBox.ButtonRole.AcceptRole)
                    btn_wl = box.addButton("☆ Dodaj na Listę Życzeń", QMessageBox.ButtonRole.ActionRole)
                    box.addButton("Anuluj", QMessageBox.ButtonRole.RejectRole)
                    box.exec()
                    clicked = box.clickedButton()
                    if clicked == btn_shop and best_offer.id is not None:
                        self._jump_to_perfume_by_id(int(best_offer.id))
                        self.show_toast(f"🏪 Otwarto ofertę: {best_offer.display_title}")
                        return
                    if clicked == btn_wl:
                        cleaned = clean_perfume_line(name)
                        if cleaned:
                            created = self.db.add_perfume(self._build_perfume_from_cleaned(cleaned, "wishlist"))
                            undo_entry: dict[str, object] = {"kind": "bulk_add", "ids": [int(created.id)]} if created.id is not None else {}
                            if undo_entry:
                                self._push_undo(undo_entry)
                            self._reload_list("wishlist", keep_selected_id=created.id)
                            self._start_enrich([created])
                            self.show_toast(
                                f"⭐ Dodano „{created.display_title}” na Listę Życzeń",
                                duration_ms=5000,
                                action_label="↩ Cofnij" if undo_entry else "",
                                on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry else None,
                            )
                    return

        reply = show_plain_message(
            self,
            "Dodać do Listy Życzeń?",
            f"Nie masz jeszcze „{name}”.\nDodać ten zapach do swojej Listy Życzeń i wyszukać jego parametry?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            cleaned = clean_perfume_line(name)
            if cleaned:
                created = self.db.add_perfume(self._build_perfume_from_cleaned(cleaned, "wishlist"))
                undo_entry = {"kind": "bulk_add", "ids": [int(created.id)]} if created.id is not None else {}
                if undo_entry:
                    self._push_undo(undo_entry)
                self._reload_list("wishlist", keep_selected_id=created.id)
                self._start_enrich([created])
                self.show_toast(
                    f"⭐ Dodano „{created.display_title}” na Listę Życzeń",
                    duration_ms=5000,
                    action_label="↩ Cofnij" if undo_entry else "",
                    on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry else None,
                )

    def _on_order_changed(self, ordered_ids: list[int], list_type: str) -> None:
        if not ordered_ids:
            return
        if list_type == "shop":
            if self._active_shop_id is None or self._active_shop_id == ALL_SHOPS_ID:
                return
            prev_order = [int(p.id) for p in self._active_shop_perfumes() if p.id is not None]
            self.db.reorder_perfumes(ordered_ids, list_type="shop", shop_id=self._active_shop_id)
        else:
            prev_list = self._owned_cache if list_type == "owned" else self._wishlist_cache
            prev_order = [int(p.id) for p in prev_list if p.id is not None]
            self.db.reorder_perfumes(ordered_ids, list_type=list_type)
        if prev_order and prev_order != list(ordered_ids):
            undo_entry: dict[str, object] = {
                "kind": "reorder",
                "list_type": list_type,
                "shop_id": self._active_shop_id if list_type == "shop" else None,
                "prev_order": prev_order,
                "is_auto_sort": False,
            }
            self._push_undo(undo_entry)
            self.show_toast(
                "↕ Zmieniono kolejność",
                duration_ms=4500,
                action_label="↩ Cofnij",
                on_action=lambda e=undo_entry: self._undo_specific_entry(e),
            )
        pos_map = {pid: pos for pos, pid in enumerate(ordered_ids)}
        if list_type == "owned":
            self._clear_undo_sort_state("owned")
            target_cache = self._owned_cache
        elif list_type == "wishlist":
            self._clear_undo_sort_state("wishlist")
            target_cache = self._wishlist_cache
        else:
            self._clear_undo_sort_state("shop")
            target_cache = self._shop_cache

        for p in target_cache:
            if p.id in pos_map:
                p.rank_position = pos_map[p.id]
        if list_type == "shop":
            target_cache.sort(key=lambda x: (x.shop_id or 0, x.rank_position, x.id or 0))
            self._shop_tab.sync_order(ordered_ids)
        elif list_type == "owned":
            target_cache.sort(key=lambda x: x.rank_position)
            self._collection_tab.sync_order(ordered_ids)
        else:
            target_cache.sort(key=lambda x: x.rank_position)
            self._wishlist_tab.sync_order(ordered_ids)

        cur = self._list_widget_for(list_type).current_perfume()
        detail = self._detail_panel_for(list_type)
        if cur and cur.id == detail.current_perfume_id():
            detail.update_rank_badge(cur.rank_position)
        self._mark_secondary_tabs_dirty()

    @staticmethod
    def _sort_perfumes_by_key(
        items: list[Perfume],
        key: str,
        *,
        arena_stats_by_id: dict[int, object] | None = None,
    ) -> list[Perfume]:
        from src.ui.filter_options import sort_perfumes_by_key  # noqa: PLC0415

        return sort_perfumes_by_key(items, key, arena_stats_by_id=arena_stats_by_id)  # type: ignore[arg-type]

    def _on_user_fields_changed(self, perfume: Perfume) -> None:
        if perfume.id is None:
            return
        panel = self._detail_panel_for(perfume.list_type)
        same_panel = panel.current_perfume_id() == perfume.id
        include_metrics = panel.last_save_included_metrics if same_panel else True
        include_specs = getattr(panel, "last_save_included_specs", False) if same_panel else False
        name_or_url_changed = panel.last_save_name_or_url_changed if same_panel else True
        taste_changed = panel.last_save_taste_changed if same_panel else True
        if perfume.list_type == "owned":
            prev_db_row = self.db.get_perfume(int(perfume.id))
            if prev_db_row is not None and prev_db_row.remaining_pct != perfume.remaining_pct:
                from src.ledger_analytics import clear_bottle_ml_accumulators  # noqa: PLC0415

                cleared_accs = clear_bottle_ml_accumulators(self.db, int(perfume.id))
                if not hasattr(self, "_last_cleared_accs"):
                    self._last_cleared_accs: dict[int, dict[str, object]] = {}
                self._last_cleared_accs[int(perfume.id)] = cleared_accs
        self.db.update_user_fields(
            perfume.id,
            name=perfume.name,
            user_notes=perfume.user_notes,
            user_rating=perfume.user_rating,
            volume=perfume.volume,
            item_kind=perfume.item_kind,
            price=perfume.price,
            remaining_pct=perfume.remaining_pct,
            update_remaining_pct=True,
            tier=perfume.tier,
            user_tags=perfume.user_tags,
            metrics=perfume.metrics if include_metrics else None,
            parfumo_url=perfume.parfumo_url,
            perfumehub_url=perfume.perfumehub_url if include_metrics else None,
            enrichment_sources=list(perfume.enrichment_sources) if include_metrics else None,
            enrichment_status=perfume.enrichment_status if include_metrics else None,
            enrichment_error=perfume.enrichment_error if include_metrics else None,
            brand=perfume.brand if include_specs else None,
            release_year=perfume.release_year if include_specs else None,
            gender=perfume.gender if include_specs else None,
            concentration=perfume.concentration if include_specs else None,
            perfumer=perfume.perfumer if include_specs else None,
            family=perfume.family if include_specs else None,
            subfamily=perfume.subfamily if include_specs else None,
            description=perfume.description if include_specs else None,
            accords=perfume.accords if include_specs else None,
            notes=perfume.notes if include_specs else None,
        )
        self._replace_in_cache(perfume, invalidate_match_index=name_or_url_changed)
        if perfume.list_type == "owned":
            if taste_changed:
                self._shop_tab.invalidate_taste_cache()
            self._collection_tab.update_perfume_in_view(perfume, update_detail=False)
        elif perfume.list_type == "wishlist":
            # Aktualizuj WYŁĄCZNIE kartę na liście — bez przebudowy panelu detali co 350 ms!
            self._wishlist_tab.update_wishlist_item(perfume, update_detail=False)
        else:
            self._shop_tab.update_perfume_in_view(perfume, update_detail=False)
        self._mark_secondary_tabs_dirty()

    @staticmethod
    def _save_custom_image_payload(payload: object, images_dir: object, perfume_id: int) -> str:
        """Skaluje i zapisuje obraz JPEG (bezpieczne do uruchomienia poza wątkiem GUI — używa QImage)."""
        import time as _time  # noqa: PLC0415
        from pathlib import Path  # noqa: PLC0415

        from PySide6.QtGui import QImage  # noqa: PLC0415

        img = payload if isinstance(payload, QImage) else QImage(str(payload))
        if img.isNull():
            raise ValueError("Nie udało się wczytać obrazu (nieobsługiwany format lub pusty schowek)")
        if img.width() > 600 or img.height() > 600:
            img = img.scaled(
                600,
                600,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        target_dir = Path(images_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        out_file = target_dir / f"bottle_custom_{perfume_id}_{int(_time.time() * 1000)}.jpg"
        if not img.save(str(out_file), "JPG", 90):
            raise OSError("Nie udało się zapisać pliku okładki")
        return str(out_file)

    def _commit_custom_image(
        self,
        perfume_id: int,
        new_path: str,
        *,
        profile_id: int | None,
        req_seq: int,
        clear_url: bool,
    ) -> None:
        from pathlib import Path  # noqa: PLC0415

        def _cleanup_new() -> None:
            if new_path:
                with contextlib.suppress(OSError):
                    Path(new_path).unlink(missing_ok=True)

        if self._closed or self._logged_out:
            _cleanup_new()
            return
        if self._custom_image_seq.get(perfume_id, 0) != req_seq:
            _cleanup_new()
            return
        if profile_id is not None and self._current_profile.id != profile_id:
            _cleanup_new()
            return
        fresh = self.db.get_perfume(perfume_id, profile_id=profile_id)
        if fresh is None:
            _cleanup_new()
            return
        pre_snapshot = copy.deepcopy(fresh)
        prev_path = fresh.image_local_path
        fresh.image_local_path = new_path
        if clear_url:
            # Usuwając okładkę wyczyść też `image_url`, żeby lokalny cache nie przywracał usuniętego obrazu
            fresh.image_url = ""
        self.db.update_perfume(fresh, profile_id=profile_id, resolve_cached_image=False)
        if prev_path and prev_path != new_path:
            PixmapCache.invalidate(prev_path)
        if new_path:
            PixmapCache.invalidate(new_path)
        undo_entry: dict[str, object] = {
            "kind": "full_perfume_snapshot",
            "snapshot": pre_snapshot,
            "list_type": fresh.list_type,
        }
        self._push_undo(undo_entry)
        self._replace_in_cache(fresh, invalidate_match_index=False)
        if fresh.list_type == "owned":
            self._collection_tab.update_perfume_in_view(fresh, update_detail=True)
        elif fresh.list_type == "wishlist":
            self._wishlist_tab.update_wishlist_item(fresh, update_detail=True)
        else:
            self._shop_tab.update_perfume_in_view(fresh, update_detail=True)
        self.show_toast(
            "✓ Zaktualizowano okładkę flakonu" if new_path else "🗑 Usunięto okładkę flakonu",
            duration_ms=6000,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    def _on_custom_image_requested(self, perfume: Perfume, payload: object) -> None:
        """Zapisuje własne zdjęcie flakonu (w QThreadPool dla obrazu) albo synchronicznie usuwa obecne."""
        if perfume.id is None:
            return
        perfume_id = int(perfume.id)
        profile_id = self._current_profile.id
        req_seq = self._custom_image_seq.get(perfume_id, 0) + 1
        self._custom_image_seq[perfume_id] = req_seq
        if payload is None:
            self._commit_custom_image(perfume_id, "", profile_id=profile_id, req_seq=req_seq, clear_url=True)
            return

        images_dir = self.db.images_dir
        if os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                new_path = self._save_custom_image_payload(payload, images_dir, perfume_id)
            except (ValueError, OSError) as exc:
                self.show_toast(f"⚠ {exc}")
                return
            self._commit_custom_image(perfume_id, new_path, profile_id=profile_id, req_seq=req_seq, clear_url=False)
            return

        run_in_thread_pool(
            lambda: self._save_custom_image_payload(payload, images_dir, perfume_id),
            on_success=lambda new_path: self._commit_custom_image(
                perfume_id, str(new_path), profile_id=profile_id, req_seq=req_seq, clear_url=False
            ),
            on_error=lambda msg: (not self._closed) and self.show_toast(f"⚠ {msg}"),
            parent=self,
        )

    def _on_delete_requested(self, perfume: Perfume) -> None:
        if perfume.id is None:
            return
        self._discard_pending_edits_for_ids({int(perfume.id)})

        title = perfume.display_title
        list_type = perfume.list_type
        if list_type in ("owned", "wishlist"):
            self._clear_undo_sort_state(list_type)
        snapshots = self.db.snapshot_perfumes_for_undo([int(perfume.id)])
        self._last_deleted_snapshot = snapshots if snapshots else None
        undo_entry: dict[str, object] | None = None
        if snapshots:
            undo_entry = {"kind": "delete", "snapshots": snapshots, "list_type": list_type}
            self._push_undo(undo_entry)
        self.db.delete_perfume(perfume.id)
        self._reload_list(list_type)
        self.show_toast(
            f"🗑 Usunięto „{title}”",
            duration_ms=7000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )

    def _restore_delete_snapshots(self, snapshots: list[DeletedPerfumeSnapshot]) -> None:
        if not snapshots:
            return
        restored = self.db.restore_deleted_snapshots(snapshots)
        if not restored:
            return
        affected_lists = {p.list_type for p in restored}
        for lt in affected_lists:
            keep_id = next((p.id for p in restored if p.list_type == lt and p.id is not None), None)
            self._reload_list(lt, keep_selected_id=keep_id)
        self._ranking_tab.mark_dirty()
        self._stats_tab.mark_dirty()
        if len(restored) == 1:
            self.show_toast(f"↩ Przywrócono „{restored[0].display_title}”", duration_ms=3500)
        else:
            self.show_toast(f"↩ Przywrócono {len(restored)} usuniętych pozycji", duration_ms=3500)

    def _undo_last_delete(self) -> None:
        snaps = self._undo.pop_last_delete_snapshots()
        if snaps:
            self._restore_delete_snapshots(snaps)

    def _undo_specific_entry(self, entry: dict[str, object]) -> None:
        """Cofa dokładnie wskazany wpis (np. kliknięcie Cofnij na starszym toascie po usunięciu)."""
        if self._undo.pop_exact_entry(entry):
            self._execute_undo_entry(entry)

    def _undo_last_action(self) -> None:
        """Cofa ostatnią operację ze stosu cofania (usunięcie, przeniesienie, zmianę kolejności/sortowanie/edycję)."""
        if not self._undo_stack:
            if self._pre_sort_owned_order:
                self._undo_auto_sort()
            elif self._undo.pre_sort_wishlist_order:
                self._undo_wishlist_auto_sort()
            return
        entry = self._undo_stack.pop()
        self._execute_undo_entry(entry)

    def _execute_undo_entry(self, entry: dict[str, object]) -> None:
        kind = entry.get("kind")
        if kind == "delete":
            self._last_deleted_snapshot = None
            self._restore_delete_snapshots(list(entry.get("snapshots") or []))  # type: ignore[arg-type]
            return
        if kind == "delete_shop":
            shop_name = str(entry.get("shop_name") or "").strip()
            shop_notes = str(entry.get("shop_notes") or "")
            store_url = str(entry.get("store_url") or "")
            shipping_cost = float(entry.get("shipping_cost_pln") or 0.0)
            free_thr = entry.get("free_shipping_threshold_pln")
            snapshots: list[DeletedPerfumeSnapshot] = list(entry.get("snapshots") or [])  # type: ignore[arg-type]
            restored_shop = self.db.get_shop_by_name(shop_name) if shop_name else None
            if shop_name and restored_shop is None:
                restored_shop = self.db.create_shop(
                    shop_name,
                    notes=shop_notes,
                    shipping_cost_pln=shipping_cost,
                    free_shipping_threshold_pln=float(free_thr) if isinstance(free_thr, (int, float)) else None,
                    store_url=store_url,
                )
            if restored_shop is not None and snapshots:
                for snap in snapshots:
                    snap.perfume.shop_id = restored_shop.id
                    snap.perfume.shop_name = restored_shop.name
                self.db.restore_deleted_snapshots(snapshots)
            self._reload_list("shop", preferred_shop_id=restored_shop.id if restored_shop else None)
            self._ranking_tab.mark_dirty()
            self._stats_tab.mark_dirty()
            self.show_toast(
                f"↩ Przywrócono sklep „{shop_name}” ({len(snapshots)} pozycji)",
                duration_ms=4000,
            )
            return
        if kind == "reorder":
            lt = str(entry.get("list_type") or "owned")
            shop_id = entry.get("shop_id")
            prev_order: list[int] = list(entry.get("prev_order") or [])  # type: ignore[arg-type]
            if entry.get("is_auto_sort"):
                self._clear_undo_sort_state(lt)
            current_list = (
                self._owned_cache
                if lt == "owned"
                else (self._wishlist_cache if lt == "wishlist" else [p for p in self._shop_cache if p.shop_id == shop_id])
            )
            safe_order = self._undo.build_safe_order(prev_order, current_list)
            if safe_order:
                did_reorder = False
                if lt == "shop" and shop_id is not None:
                    self.db.reorder_perfumes(safe_order, list_type="shop", shop_id=int(shop_id))
                    did_reorder = True
                elif lt != "shop":
                    self.db.reorder_perfumes(safe_order, list_type=lt)
                    did_reorder = True
                if did_reorder:
                    self._reload_list(lt, preferred_shop_id=int(shop_id) if (lt == "shop" and shop_id is not None) else None)
                    self.show_toast("↩ Przywrócono poprzednią kolejność")
            return
        if kind == "bulk_tiers":
            prev_tiers: dict[int, str] = dict(entry.get("prev_tiers") or {})  # type: ignore[arg-type]
            if prev_tiers:
                self._discard_pending_edits_for_ids({int(pid) for pid in prev_tiers})
                restored = self.db.bulk_set_tiers(prev_tiers)
                self._reload_list("owned", keep_selected_ids=set(prev_tiers.keys()))
                self.show_toast(f"↩ Przywrócono poprzednie Tiery ({restored} pozycji)")
            return
        if kind == "parfumo_snapshot":
            pid = int(entry.get("perfume_id") or 0)
            lt = str(entry.get("list_type") or "owned")
            prev_state = dict(entry.get("prev_state") or {})  # type: ignore[arg-type]
            if pid:
                self._discard_pending_edits_for_ids({pid})
            rec = self.db.get_perfume(pid)
            if rec is not None:
                prev_metrics = dict(prev_state.get("metrics") or {})  # type: ignore[arg-type]
                for attr, val in prev_metrics.items():
                    setattr(rec.metrics, attr, val)
                if "enrichment_sources" in prev_state:
                    rec.enrichment_sources = list(prev_state["enrichment_sources"])  # type: ignore[arg-type]
                if "enrichment_status" in prev_state:
                    rec.enrichment_status = str(prev_state["enrichment_status"] or "")
                if "enrichment_error" in prev_state:
                    rec.enrichment_error = str(prev_state["enrichment_error"] or "")
                if prev_state.get("kind") == "perfumehub":
                    rec.perfumehub_url = str(prev_state.get("perfumehub_url") or "")
                    self.db.update_perfume(rec)
                    self._reload_list(lt, keep_selected_id=pid, preferred_shop_id=rec.shop_id if lt == "shop" else None)
                    self.show_toast("↩ Przywrócono poprzednie dane PerfumeHub")
                else:
                    self.db.update_user_fields(
                        pid,
                        parfumo_url=str(prev_state.get("parfumo_url") or ""),
                        metrics=rec.metrics,
                        enrichment_sources=list(rec.enrichment_sources) if "enrichment_sources" in prev_state else None,
                        enrichment_status=rec.enrichment_status if "enrichment_status" in prev_state else None,
                        enrichment_error=rec.enrichment_error if "enrichment_error" in prev_state else None,
                    )
                    self._reload_list(lt, keep_selected_id=pid, preferred_shop_id=rec.shop_id if lt == "shop" else None)
                    self.show_toast("↩ Przywrócono poprzednie dane Parfumo")
            return
        if kind == "replace_shop_offer":
            shop_id = entry.get("shop_id")
            created_ids = [int(pid) for pid in (entry.get("created_ids") or []) if isinstance(pid, int)]  # type: ignore[arg-type]
            snapshots: list[DeletedPerfumeSnapshot] = list(entry.get("snapshots") or [])  # type: ignore[arg-type]
            existing_new = [pid for pid in created_ids if self.db.get_perfume(pid) is not None]
            if existing_new:
                self._discard_pending_edits_for_ids(set(existing_new))
                self.db.bulk_delete_perfumes(existing_new)
            self._last_deleted_snapshot = None
            if snapshots:
                self.db.restore_deleted_snapshots(snapshots)
            self._reload_list(
                "shop",
                preferred_shop_id=int(shop_id) if isinstance(shop_id, int) else None,
            )
            self._ranking_tab.mark_dirty()
            self._stats_tab.mark_dirty()
            self.show_toast(
                f"↩ Przywrócono poprzednią ofertę sklepu ({len(snapshots)} pozycji)",
                duration_ms=4500,
            )
            return
        if kind == "upgrade_bottle":
            snap_p = entry.get("snapshot")
            prev_acc = entry.get("prev_acc")
            created_tx_id = entry.get("created_tx_id")
            created_note_id = entry.get("created_note_id")
            created_batch_id = entry.get("created_batch_id")
            wl_snaps: list[DeletedPerfumeSnapshot] = list(entry.get("deleted_wishlist_snapshots") or [])  # type: ignore[arg-type]
            if isinstance(snap_p, Perfume) and snap_p.id is not None:
                self._discard_pending_edits_for_ids({int(snap_p.id)})
                self.db.update_perfume(copy.deepcopy(snap_p))
                if isinstance(prev_acc, dict):
                    from src.ledger_analytics import restore_bottle_ml_accumulators  # noqa: PLC0415

                    restore_bottle_ml_accumulators(self.db, int(snap_p.id), prev_acc)
            if isinstance(created_tx_id, int):
                self.db.delete_transaction(created_tx_id)
            if isinstance(created_batch_id, int) and hasattr(self.db, "delete_batch_record"):
                self.db.delete_batch_record(created_batch_id)
            if isinstance(created_note_id, int):
                with contextlib.suppress(Exception):
                    self.db.delete_perfume_note(created_note_id)
            if wl_snaps:
                self.db.restore_deleted_snapshots(wl_snaps)
            self._reload_all()
            self.show_toast("↩ Cofnięto awans na pełny flakon")
            return
        if kind == "dispose_bottle":
            created_tx_id = entry.get("created_tx_id")
            if isinstance(created_tx_id, int):
                self.db.delete_transaction(created_tx_id)
            mode = str(entry.get("mode") or "delete")
            if mode == "delete":
                snaps_d: list[DeletedPerfumeSnapshot] = list(entry.get("snapshots") or [])  # type: ignore[arg-type]
                if snaps_d:
                    self._last_deleted_snapshot = None
                    self._restore_delete_snapshots(snaps_d)
            else:
                snap_p = entry.get("snapshot")
                prev_acc = entry.get("prev_acc")
                if isinstance(snap_p, Perfume) and snap_p.id is not None:
                    self._discard_pending_edits_for_ids({int(snap_p.id)})
                    self.db.update_perfume(copy.deepcopy(snap_p))
                    if isinstance(prev_acc, dict):
                        from src.ledger_analytics import restore_bottle_ml_accumulators  # noqa: PLC0415

                        restore_bottle_ml_accumulators(self.db, int(snap_p.id), prev_acc)
                    self._reload_list("owned", keep_selected_id=int(snap_p.id))
            self.show_toast("↩ Cofnięto rozliczenie sprzedaży / oddania")
            return
        if kind == "full_perfume_snapshot":
            snap_p = entry.get("snapshot")
            lt = str(entry.get("list_type") or "owned")
            if isinstance(snap_p, Perfume) and snap_p.id is not None:
                self._discard_pending_edits_for_ids({int(snap_p.id)})
                self.db.update_perfume(copy.deepcopy(snap_p))
                self._reload_list(
                    lt,
                    keep_selected_id=int(snap_p.id),
                    preferred_shop_id=snap_p.shop_id if lt == "shop" else None,
                )
                self.show_toast(f"↩ Przywrócono poprzedni stan „{snap_p.display_title}”")
            return
        if kind == "bulk_fields":
            lt = str(entry.get("list_type") or "owned")
            prev_fields: dict[int, dict[str, object]] = dict(entry.get("prev_fields") or {})  # type: ignore[arg-type]
            prev_accs: dict[int, dict[str, object]] = dict(entry.get("prev_accs") or {})  # type: ignore[arg-type]
            if prev_fields:
                self._discard_pending_edits_for_ids({int(pid) for pid in prev_fields})
            restored = 0
            for pid, snap in prev_fields.items():
                if self.db.get_perfume(int(pid)) is None:
                    continue
                self.db.update_user_fields(
                    int(pid),
                    tier=str(snap["tier"]) if "tier" in snap else None,
                    user_rating=float(snap["user_rating"]) if "user_rating" in snap else None,  # type: ignore[arg-type]
                    item_kind=str(snap["item_kind"]) if "item_kind" in snap else None,
                    volume=str(snap["volume"]) if "volume" in snap else None,
                    price=str(snap["price"]) if "price" in snap else None,
                    remaining_pct=snap.get("remaining_pct"),  # type: ignore[arg-type]
                    update_remaining_pct="remaining_pct" in snap,
                    user_tags=list(snap["user_tags"]) if "user_tags" in snap else None,  # type: ignore[arg-type]
                )
                if int(pid) in prev_accs:
                    from src.ledger_analytics import restore_bottle_ml_accumulators  # noqa: PLC0415

                    restore_bottle_ml_accumulators(self.db, int(pid), prev_accs[int(pid)])
                restored += 1
            if restored > 0:
                self._reload_list(
                    lt,
                    keep_selected_ids={int(pid) for pid in prev_fields},
                    preferred_shop_id=self._active_shop_id if lt == "shop" else None,
                )
                self.show_toast(f"↩ Cofnięto edycję zbiorczą ({restored} pozycji)")
            return
        if kind == "bulk_import_mixed":
            lt = str(entry.get("list_type") or "owned")
            shop_id = entry.get("shop_id")
            raw_ids = [int(pid) for pid in (entry.get("ids") or [])]  # type: ignore[arg-type]
            prev_fields_m: dict[int, dict[str, object]] = dict(entry.get("prev_fields") or {})  # type: ignore[arg-type]
            deleted = 0
            existing_ids = [pid for pid in raw_ids if self.db.get_perfume(pid) is not None]
            if existing_ids:
                self._discard_pending_edits_for_ids(set(existing_ids))
                deleted = self.db.bulk_delete_perfumes(existing_ids)
            restored = 0
            for pid, snap in prev_fields_m.items():
                fresh = self.db.get_perfume(int(pid))
                if fresh is None:
                    continue
                for attr, val in snap.items():
                    setattr(fresh, attr, list(val) if isinstance(val, list) else val)
                self.db.update_perfume(fresh)
                restored += 1
            if lt in ("owned", "wishlist"):
                self._clear_undo_sort_state(lt)
            self._reload_list(
                lt,
                preferred_shop_id=int(shop_id) if (lt == "shop" and shop_id is not None) else None,
            )
            parts_u: list[str] = []
            if deleted:
                parts_u.append(f"usunięto: {deleted}")
            if restored:
                parts_u.append(f"przywrócono pola: {restored}")
            self.show_toast("↩ Cofnięto import" + (f" ({', '.join(parts_u)})" if parts_u else ""))
            return
        if kind == "move":
            prev_positions: list[tuple[int, str, int | None, int]] = list(entry.get("prev_positions") or [])  # type: ignore[arg-type]
            target_list = str(entry.get("target_list") or "")
            if prev_positions:
                self._discard_pending_edits_for_ids({int(pos[0]) for pos in prev_positions})
            restored_count = self._undo.undo_move(self.db, prev_positions, target_list, self._reload_list)
            if restored_count > 0:
                self.show_toast(f"↩ Cofnięto przeniesienie ({restored_count} pozycji)")
            else:
                self.show_toast("Nie udało się cofnąć przeniesienia — sklep źródłowy lub pozycje zostały już usunięte")
            return
        if kind == "bulk_add":
            raw_ids = list(entry.get("ids") or [])  # type: ignore[arg-type]
            existing_items = [p for pid in raw_ids if (p := self.db.get_perfume(int(pid))) is not None]
            if existing_items:
                existing_ids = [int(p.id) for p in existing_items if p.id is not None]
                affected_lists = {p.list_type for p in existing_items}
                self._discard_pending_edits_for_ids(set(existing_ids))
                for lt in ("owned", "wishlist"):
                    if lt in affected_lists:
                        self._clear_undo_sort_state(lt)
                deleted = self.db.bulk_delete_perfumes(existing_ids)
                self._reload_all()
                if deleted > 0:
                    self.show_toast(f"↩ Cofnięto import ({deleted} pozycji)")
            return
        if kind == "bulk_copy":
            lt = str(entry.get("target_list") or "owned")
            shop_id = entry.get("shop_id")
            raw_ids = list(entry.get("created_ids") or [])  # type: ignore[arg-type]
            existing_ids = [int(pid) for pid in raw_ids if self.db.get_perfume(int(pid)) is not None]
            if existing_ids:
                self._discard_pending_edits_for_ids(set(existing_ids))
                if lt in ("owned", "wishlist"):
                    self._clear_undo_sort_state(lt)
                deleted = self.db.bulk_delete_perfumes(existing_ids)
                self._reload_list(
                    lt,
                    preferred_shop_id=int(shop_id) if (lt == "shop" and shop_id is not None) else None,
                )
                if deleted > 0:
                    self.show_toast(f"↩ Cofnięto kopiowanie ({deleted} pozycji)")
            return
        if kind == "cart_purchase":
            prev_positions = list(entry.get("prev_positions") or [])  # type: ignore[arg-type]
            copied_ids = [int(pid) for pid in (entry.get("copied_ids") or []) if isinstance(pid, int)]
            created_tx_ids = [int(tid) for tid in (entry.get("created_tx_ids") or []) if isinstance(tid, int)]
            restored_moves = 0
            if prev_positions:
                restored_moves = self._undo.undo_move(self.db, prev_positions, "owned", lambda _lt: None)
            existing_copied = [pid for pid in copied_ids if self.db.get_perfume(pid) is not None]
            deleted_copies = 0
            if existing_copied:
                self._discard_pending_edits_for_ids(set(existing_copied))
                deleted_copies = self.db.bulk_delete_perfumes(existing_copied)
            deleted_txs = 0
            for tid in created_tx_ids:
                if self.db.delete_transaction(tid):
                    deleted_txs += 1
            self._clear_undo_sort_state("owned")
            if prev_positions:
                self._clear_undo_sort_state("wishlist")
            self._reload_all()
            parts: list[str] = []
            if restored_moves:
                parts.append(f"przywrócono na Życzenia: {restored_moves}")
            if deleted_copies:
                parts.append(f"usunięto kopie: {deleted_copies}")
            if deleted_txs:
                parts.append(f"cofnięto wpisy w Księdze: {deleted_txs}")
            detail = f" ({', '.join(parts)})" if parts else ""
            self.show_toast(f"↩ Cofnięto zakup z Koszyka{detail}")

    def _on_move_list_requested(self, perfume: Perfume) -> None:
        target = "owned" if perfume.list_type == "wishlist" else "wishlist"
        self._on_move_to_target_list(perfume, target)

    def _on_move_to_target_list(self, perfume: Perfume, target: str) -> None:
        if perfume.id is None or perfume.list_type == target:
            return
        self._flush_detail_for_id(perfume.id)
        # Ze sklepu do Kolekcji lub na Listę Życzeń ZAWSZE kopiujemy (oryginał pozostaje w ofercie sklepu)
        if perfume.list_type == "shop" and target in ("owned", "wishlist"):
            self._on_copy_to_target(perfume, target, None)
            return
        source_list = perfume.list_type
        prev_pos = (int(perfume.id), source_list, perfume.shop_id, int(perfume.rank_position), perfume.remaining_pct)
        self._clear_undo_sort_state(source_list)
        self._clear_undo_sort_state(target)
        self.db.move_to_list(perfume.id, target)
        undo_entry: dict[str, object] = {"kind": "move", "prev_positions": [prev_pos], "target_list": target}
        self._push_undo(undo_entry)
        self._reload_list(source_list)
        self._reload_list(target, keep_selected_id=perfume.id)
        dest_label = _LIST_GENITIVE_LABELS.get(target, "Sklepu")
        self.show_toast(
            f"✓ Przeniesiono „{perfume.display_title}” do {dest_label}",
            duration_ms=4500,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    def _on_copy_to_target(
        self,
        perfume: Perfume,
        target_list: str,
        target_shop_id: int | None = None,
        *,
        check_duplicates: bool = True,
    ) -> Perfume | None:
        if perfume.id is None:
            return None
        self._flush_detail_for_id(perfume.id)
        resolved_sid, dest_label, existing_bucket = self._resolve_copy_target_meta(target_list, target_shop_id)
        if target_list == "shop" and resolved_sid is None:
            return None
        if perfume.list_type == target_list and (target_list != "shop" or perfume.shop_id == resolved_sid):
            return None

        if check_duplicates and existing_bucket:
            hit = PerfumeMatchIndex(existing_bucket).find_match(perfume.display_title, mode="smart")
            if hit is not None:
                reply = show_plain_message(
                    self,
                    "Możliwy duplikat w miejscu docelowym",
                    f"„{perfume.display_title}” wygląda na duplikat pozycji „{hit[0]}”, "
                    f"która już znajduje się w {dest_label}.\n\nSkopiować mimo to?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return None

        if target_list == "owned":
            self._clear_undo_sort_state("owned")
        copied = self.db.copy_perfume_to_list(
            perfume.id,
            target_list,
            target_shop_id=resolved_sid if target_list == "shop" else None,
        )
        if copied is None:
            return None
        undo_entry: dict[str, object] | None = None
        if copied.id is not None:
            undo_entry = {
                "kind": "bulk_copy",
                "created_ids": [int(copied.id)],
                "target_list": target_list,
                "shop_id": resolved_sid if target_list == "shop" else None,
            }
            self._push_undo(undo_entry)
        if target_list == "shop":
            self._reload_list(
                "shop",
                keep_selected_id=perfume.id if perfume.list_type == "shop" else None,
                preferred_shop_id=self._active_shop_id,
            )
        else:
            self._reload_list(target_list)
            if target_list == "owned" and self._pages.currentIndex() == 5:
                self._shop_tab.apply_filter(emit_if_same_id=False)
        self.show_toast(
            f"📋 Skopiowano „{perfume.display_title}” do {dest_label}",
            duration_ms=5000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )
        return copied

    def _on_single_copy_to_profile(self, perfume: Perfume, target_profile_id: int, target_list: str) -> None:
        target_prof = self.db.get_profile(target_profile_id)
        if target_prof is None:
            self.show_toast("Wybrany profil docelowy już nie istnieje.")
            return
        copy_perfume_to_other_profile(
            self,
            self.db,
            current_profile_id=self._current_profile.id,
            perfume=perfume,
            target_profile=target_prof,
            target_list=target_list,
            palette=self._palette,
            show_toast=self.show_toast,
        )

    def _on_move_to_shop(self, perfume: Perfume, target_shop_id: int) -> None:
        if perfume.id is None or (perfume.list_type == "shop" and perfume.shop_id == target_shop_id):
            return
        self._flush_detail_for_id(perfume.id)
        target_shop = self.db.get_shop(target_shop_id)
        if target_shop is None:
            return
        prev_pos = (int(perfume.id), perfume.list_type, perfume.shop_id, int(perfume.rank_position))
        undo_entry: dict[str, object] = {"kind": "move", "prev_positions": [prev_pos], "target_list": "shop"}
        self._push_undo(undo_entry)
        self.db.move_to_list(perfume.id, "shop", target_shop_id=target_shop_id)
        self._reload_list("shop")
        self.show_toast(
            f"🏪 Przeniesiono „{perfume.display_title}” do sklepu „{target_shop.name}”",
            duration_ms=5000,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    # ------------------------------------------------------------------
    # Dialog zarządzania linkami i wzbogacanie w tle (race-free)
    # ------------------------------------------------------------------
    def _on_manage_links_requested(self, perfume: Perfume) -> None:
        self._flush_detail_for_id(perfume.id)
        breaker, limiter = self.worker.shared_http_controls()
        dlg = ManageLinksDialog(
            perfume,
            parent=self,
            catalog_cache=self._brand_catalog_cache,
            breaker=breaker,
            limiter=limiter,
        )
        if dlg.exec() != ManageLinksDialog.DialogCode.Accepted or dlg.result_data is None:
            return
        res = dlg.result_data

        # Pobierz świeży rekord z bazy po zamknięciu dialogu, aby nie nadpisać danych z tła / mostka
        if perfume.id is not None:
            reloaded = self.db.get_perfume(perfume.id, profile_id=self._current_profile.id)
            if reloaded is None:
                return
            perfume = reloaded
        pre_snapshot = copy.deepcopy(perfume)

        if res.fragrantica_cleared:
            perfume.fragrantica_url = ""
        if res.fragrantica_en_cleared:
            perfume.fragrantica_en_url = ""
        if (res.fragrantica_cleared or res.fragrantica_en_cleared) and not res.fragrantica_url and not res.fragrantica_en_url:
            perfume.clear_fragrantica_fields()
            perfume.enrichment_sources = [
                s for s in perfume.enrichment_sources
                if not s.casefold().startswith("fragrantica") and s.casefold() != "scento api"
            ]
        if res.parfumo_cleared:
            perfume.clear_parfumo_fields()
            perfume.enrichment_sources = [s for s in perfume.enrichment_sources if s.casefold() != "parfumo"]
        if res.perfumehub_cleared:
            perfume.clear_perfumehub_fields()
            perfume.enrichment_sources = [s for s in perfume.enrichment_sources if s.casefold() != "perfumehub"]
        if getattr(res, "scento_cleared", False):
            perfume.scento_url = ""
            perfume.enrichment_sources = [s for s in perfume.enrichment_sources if s.casefold() != "scento api"]

        any_changed = (
            res.fragrantica_changed
            or res.fragrantica_en_changed
            or res.parfumo_changed
            or res.perfumehub_changed
            or getattr(res, "scento_changed", False)
        )
        any_cleared = (
            res.fragrantica_cleared
            or res.fragrantica_en_cleared
            or res.parfumo_cleared
            or res.perfumehub_cleared
            or getattr(res, "scento_cleared", False)
        )
        if res.skip_fetch:
            if res.fragrantica_changed:
                perfume.fragrantica_url = res.fragrantica_url
            if res.fragrantica_en_changed:
                perfume.fragrantica_en_url = res.fragrantica_en_url
            if res.parfumo_changed:
                perfume.parfumo_url = res.parfumo_url
            if res.perfumehub_changed:
                perfume.perfumehub_url = res.perfumehub_url
            if getattr(res, "scento_changed", False):
                perfume.scento_url = getattr(res, "scento_url", "")
            if any_changed or any_cleared:
                link_undo: dict[str, object] = {
                    "kind": "full_perfume_snapshot",
                    "perfume_id": int(perfume.id) if perfume.id is not None else 0,
                    "list_type": perfume.list_type,
                    "snapshot": pre_snapshot,
                }
                self._push_undo(link_undo)
                perfume.enrichment_error = ""
                perfume.enrichment_status = (
                    "done" if perfume.enrichment_sources else ("partial" if perfume.primary_link else "pending")
                )
                self.db.update_perfume(perfume)
                self._replace_in_cache(perfume)
                self._sync_single_perfume_in_ui(perfume, external_only=True)
                self.show_toast(
                    "✓ Zapisano linki bez pobierania z sieci",
                    duration_ms=5000,
                    action_label="↩ Cofnij",
                    on_action=lambda e=link_undo: self._undo_specific_entry(e),
                )
            return

        scento_changed = bool(getattr(res, "scento_changed", False))
        scento_url_new = str(getattr(res, "scento_url", "") or "")
        link_undo_entry: dict[str, object] | None = None
        if any_changed or any_cleared:
            link_undo_entry = {
                "kind": "full_perfume_snapshot",
                "perfume_id": int(perfume.id) if perfume.id is not None else 0,
                "list_type": perfume.list_type,
                "snapshot": pre_snapshot,
            }
            self._push_undo(link_undo_entry)

        if any_cleared or res.fragrantica_en_changed or scento_changed:
            if res.fragrantica_en_changed:
                perfume.fragrantica_en_url = res.fragrantica_en_url
            if scento_changed:
                perfume.scento_url = scento_url_new
            perfume.enrichment_error = ""
            perfume.enrichment_status = (
                "done" if perfume.enrichment_sources else ("partial" if perfume.primary_link else "pending")
            )
            self.db.update_perfume(perfume)
            self._replace_in_cache(perfume)
            self._sync_single_perfume_in_ui(perfume, external_only=True)

        extra_parfumo = res.parfumo_url if (res.parfumo_changed and res.parfumo_url) else None
        extra_ph = res.perfumehub_url if (res.perfumehub_changed and res.perfumehub_url) else None

        if res.fragrantica_changed and res.fragrantica_url:
            self._on_refresh_requested(
                perfume,
                res.fragrantica_url,
                manual_parfumo_url=extra_parfumo,
                manual_perfumehub_url=extra_ph,
            )
        elif res.fragrantica_en_changed and res.fragrantica_en_url:
            self._on_refresh_requested(
                perfume,
                res.fragrantica_en_url,
                manual_parfumo_url=extra_parfumo,
                manual_perfumehub_url=extra_ph,
            )
        elif res.parfumo_changed and res.parfumo_url:
            self._on_refresh_requested(
                perfume,
                res.parfumo_url,
                manual_perfumehub_url=extra_ph,
            )
        elif res.perfumehub_changed and res.perfumehub_url:
            self._on_refresh_requested(perfume, res.perfumehub_url)
        elif res.force_refresh:
            primary_manual = (
                res.fragrantica_url
                or res.fragrantica_en_url
                or res.parfumo_url
                or res.perfumehub_url
                or scento_url_new
            )
            self._on_refresh_requested(
                perfume,
                primary_manual,
                manual_parfumo_url=(
                    res.parfumo_url if (res.fragrantica_url or res.fragrantica_en_url) and res.parfumo_url else None
                ),
                manual_perfumehub_url=(
                    res.perfumehub_url if primary_manual != res.perfumehub_url and res.perfumehub_url else None
                ),
            )
        elif any_cleared or res.fragrantica_en_changed or scento_changed:
            self.show_toast(
                "✓ Zaktualizowano linki",
                duration_ms=5000,
                action_label="↩ Cofnij" if link_undo_entry is not None else "",
                on_action=(lambda e=link_undo_entry: self._undo_specific_entry(e)) if link_undo_entry is not None else None,
            )

    def _on_refresh_requested(
        self,
        perfume: Perfume,
        manual_url: str,
        *,
        manual_parfumo_url: str | None = None,
        manual_perfumehub_url: str | None = None,
        only_source: str | None = None,
    ) -> None:
        if only_source and not manual_url and not manual_parfumo_url and not manual_perfumehub_url:
            self._start_enrich([perfume], only_source=only_source)
            return
        enqueued = self.worker.enqueue(
            perfume,
            manual_url=manual_url or None,
            manual_parfumo_url=manual_parfumo_url,
            manual_perfumehub_url=manual_perfumehub_url,
        )
        if not enqueued:
            self.show_toast(f"⏳ „{perfume.display_title}” już jest w kolejce pobierania")
            return
        self._worker_busy = True
        perfume.enrichment_status = "fetching"
        if perfume.id is not None:
            self.db.set_enrichment_status_bulk([perfume.id], "fetching")
        self._replace_in_cache(perfume)
        self._sync_single_perfume_in_ui(perfume, external_only=True)
        self._progress_card.show()

    def _items_for_list(self, list_type: str) -> list[Perfume]:
        if list_type == "owned":
            return self._owned_cache
        if list_type == "wishlist":
            return self._wishlist_cache
        return self._active_shop_perfumes()

    def _flush_detail_for_id(self, perfume_id: int | None) -> None:
        if perfume_id is None:
            return
        for panel in self._all_detail_panels():
            if panel.current_perfume_id() == perfume_id:
                panel.flush_pending_edits()
                return

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._closed:
            super().closeEvent(event)
            return
        if event.spontaneous() and not self._skip_save_state_on_close and not self._confirm_discard_active_work("zamknięcie aplikacji"):
            event.ignore()
            return
        self._closed = True
        self._secondary_dirty_timer.stop()
        self._flush_all_detail_panels()
        for panel in self._all_detail_panels():
            panel.stop_timers()
        self._ranking_tab.stop_timers()
        if hasattr(self._discovery_tab, "_save_criteria_timer") and self._discovery_tab._save_criteria_timer.isActive():
            self._discovery_tab._save_criteria_timer.stop()
            self._discovery_tab.save_criteria()
        self._discovery_tab.stop_worker(wait_ms=1500)
        self._discovery_tab.close_cache()
        self.lan_companion.stop()
        self._stop_reminder_timer()
        if not self._skip_save_state_on_close:
            self._save_window_state()
        for sig, slot in (
            (self.parfumo_bridge.parfumoDataReceived, self._on_bridge_parfumo_data),
            (self.parfumo_bridge.fragranticaDataReceived, self._on_bridge_fragrantica_data),
            (self.parfumo_bridge.syncProgressChanged, self._on_parfumo_sync_progress),
            (self.parfumo_bridge.syncFinished, self._on_parfumo_sync_finished),
        ):
            with contextlib.suppress(RuntimeError, TypeError):
                sig.disconnect(slot)
        self.parfumo_bridge.stop()
        for sig, slot in (
            (self.worker.job_started, self._on_worker_started),
            (self.worker.job_progress, self._on_worker_progress),
            (self.worker.job_finished, self._on_worker_finished),
            (self.worker.batch_cancelled, self._on_worker_cancelled),
            (self.worker.queue_idle, self._on_worker_idle),
        ):
            with contextlib.suppress(RuntimeError, TypeError):
                sig.disconnect(slot)
        self.worker.stop()
        self.worker.wait(2500)
        if self.worker.isRunning():
            # Najpierw podłącz `finished` i dodaj do `_DETACHED_WORKERS`, potem ponownie sprawdź `isRunning()` (brak TOCTOU)
            self.worker.setParent(None)
            _DETACHED_WORKERS.add(self.worker)
            self.worker.finished.connect(lambda w=self.worker: _release_detached_worker(w))
            if not self.worker.isRunning():
                _release_detached_worker(self.worker)
        cleanup_detached_search_threads(1500)
        QThreadPool.globalInstance().waitForDone(3500)
        with contextlib.suppress(sqlite3.OperationalError):
            self.db.reset_stuck_fetching(all_profiles=True)
        self.db.close()
        super().closeEvent(event)
