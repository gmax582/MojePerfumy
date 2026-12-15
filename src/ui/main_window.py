"""Główne okno aplikacji MojePerfumy (PySide6)."""

from __future__ import annotations

import base64
import contextlib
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

from src.backup_merge import apply_backup_plan, merge_worker_result, plan_backup_import
from src.collection_filter import normalize_search_text
from src.database import DeletedPerfumeSnapshot, PerfumeDatabase
from src.deduplicator import PerfumeMatchIndex
from src.discovery import DiscoveryResult, build_perfume_from_discovery
from src.enrichment import open_external_url
from src.logging_config import get_logger
from src.models import (
    DEFAULT_SHOP_NAME,
    ITEM_KINDS,
    PARFUMO_METRIC_ATTRS,
    CleanedPerfumeEntry,
    Perfume,
    Shop,
    UserProfile,
)
from src.name_cleaner import clean_perfume_line, extract_supported_urls_from_text
from src.parfumo_bridge import (
    DEFAULT_BRIDGE_PORT,
    ParfumoBridgeServer,
    match_perfume_for_bridge,
)
from src.ui.batch_action_bar import BatchActionBar
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.collection_tab import CollectionTab
from src.ui.detail_panel import QUICK_TAGS, PerfumeDetailPanel
from src.ui.diagnostics_dialog import DiagnosticsDialog
from src.ui.discovery_tab import DiscoveryTab
from src.ui.export_tab import ExportTab
from src.ui.link_dialog import ManageLinksDialog, cleanup_detached_search_threads
from src.ui.main_window_features_mixin import MainWindowFeaturesMixin
from src.ui.parfumo_sync_dialog import ParfumoAutoSyncDialog
from src.ui.perfume_actions import confirm_delete_perfume, exec_batch_context_menu, exec_perfume_context_menu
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


class MainWindow(MainWindowFeaturesMixin, QMainWindow):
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
        self.parfumo_bridge.syncProgressChanged.connect(self._on_parfumo_sync_progress)
        self.parfumo_bridge.syncFinished.connect(self._on_parfumo_sync_finished)
        if str(self.db.db_path) != ":memory:" and not os.environ.get("PYTEST_CURRENT_TEST"):
            self.parfumo_bridge.start(DEFAULT_BRIDGE_PORT)

        self._owned_cache: list[Perfume] = []
        self._wishlist_cache: list[Perfume] = []
        self._shop_cache: list[Perfume] = []
        self._shops_cache: list[Shop] = []
        self._active_shop_id: int | None = None
        self._haystack_cache: dict[int, str] = {}
        self._owned_index_cache: PerfumeMatchIndex | None = None
        self._wishlist_index_cache: PerfumeMatchIndex | None = None
        self._shop_index_cache: PerfumeMatchIndex | None = None
        self._shop_offers_index: tuple[dict[str, list[Perfume]], dict[str, list[Perfume]]] | None = None
        self._undo = UndoController()
        self._undo_stack = self._undo.stack
        self._skip_save_state_on_close = False
        self._logged_out = False
        self._closed = False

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
        if str(self.db.db_path) != ":memory:" and not os.environ.get("PYTEST_CURRENT_TEST"):
            QTimer.singleShot(0, self._run_daily_backup_safe)

    def _run_deferred_orphan_cleanup(self) -> None:
        if self._closed:
            return
        with contextlib.suppress(sqlite3.Error, OSError, RuntimeError):
            self.db.cleanup_orphan_images(min_age_seconds=3600)

    def _run_daily_backup_safe(self) -> None:
        """Wykonuje codzienną kopię zapasową po uruchomieniu okna i raportuje ewentualny błąd."""
        if self._closed:
            return
        try:
            self.db.ensure_daily_backup()
        except (OSError, sqlite3.Error) as exc:
            _log.warning("Nie udało się wykonać automatycznej kopii dziennej bazy: %s", exc)
            self.show_toast(
                "⚠ Nie udało się wykonać automatycznej kopii dziennej bazy — sprawdź wolne miejsce na dysku",
                duration_ms=5500,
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
        self._collection_tab.enrichPerfumeHubRequested.connect(lambda: self._enrich_missing_perfumehub("owned"))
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
            haystack_cache=self._haystack_cache,
        )
        self._wishlist_tab.addEntriesToWishlist.connect(self._on_add_entries_to_wishlist)
        self._wishlist_tab.saveEntriesToShop.connect(self._on_shop_paste_offer)
        self._wishlist_tab.wishlistOrderChanged.connect(lambda ids: self._on_order_changed(ids, "wishlist"))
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
        self._wishlist_tab.enrichPerfumeHubRequested.connect(lambda: self._enrich_missing_perfumehub("wishlist"))
        self._wishlist_tab.syncParfumoRequested.connect(lambda: self._start_parfumo_auto_sync("wishlist"))
        self._wishlist_tab.extractRawLinksRequested.connect(lambda: self._extract_raw_links_for("wishlist"))
        self._wishlist_tab.toastRequested.connect(self.show_toast)
        self._connect_batch_bar(self._wishlist_tab.batch_bar, "wishlist")
        self._pages.addWidget(self._wishlist_tab)

        self._export_tab = ExportTab(
            get_perfumes_cb=self._get_cached_list,
            get_profile_name_cb=lambda: self._current_profile.name,
            get_shops_cb=lambda: self._shops_cache,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            get_ranking_sessions_cb=self.db.list_ranking_sessions,
            get_perfume_notes_cb=self.db.list_all_perfume_notes,
        )
        self._export_tab.importBackupArchiveRequested.connect(self._on_import_backup)
        self._export_tab.backupDatabaseRequested.connect(self._on_backup_database)
        self._export_tab.restoreDatabaseRequested.connect(self._on_restore_database)
        self._export_tab.toastRequested.connect(self.show_toast)
        self._pages.addWidget(self._export_tab)

        self._stats_tab = StatsTab(
            get_perfumes_cb=self._get_cached_list,
            palette=self._palette,
            get_profile_name_cb=lambda: self._current_profile.name,
            get_wear_analytics_cb=self.db.get_wear_analytics,
            get_ranking_sessions_cb=self.db.list_ranking_sessions,
            get_all_notes_cb=self.db.list_all_perfume_notes,
        )
        self._stats_tab.filterRequested.connect(self._on_stats_filter_requested)
        self._stats_tab.jumpToPerfumeRequested.connect(self._jump_to_perfume_by_id)
        self._stats_tab.toastRequested.connect(self.show_toast)
        self._pages.addWidget(self._stats_tab)

        # Indeks 5 w QStackedWidget (zachowuje kompatybilność indeksów 0..4), w menu bocznym zaraz pod „Chcę mieć”
        self._shop_tab = ShopTab(
            get_owned_cb=lambda: self._owned_cache,
            get_wishlist_cb=lambda: self._wishlist_cache,
            get_match_index_cb=self._get_match_index,
            palette=self._palette,
        )
        self._shop_tab.shopSelected.connect(self._on_shop_selected)
        self._shop_tab.createShopRequested.connect(self._on_create_shop)
        self._shop_tab.editShopRequested.connect(self._on_edit_shop)
        self._shop_tab.deleteShopRequested.connect(self._on_delete_shop)
        self._shop_tab.quickAddRequested.connect(self._on_shop_quick_add)
        self._shop_tab.pasteOfferSubmitted.connect(self._on_shop_paste_offer)
        self._shop_tab.clearOfferRequested.connect(self._on_shop_clear_offer)
        self._shop_tab.enrichMissingRequested.connect(lambda: self._enrich_missing("shop"))
        self._shop_tab.enrichPerfumeHubRequested.connect(lambda: self._enrich_missing_perfumehub("shop"))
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
        self._stats_tab.wear_log_tab.set_database(self.db)
        self._stats_tab.wear_log_tab.notesChanged.connect(self._on_arena_notes_changed)
        self._ranking_tab.activeSessionsCountChanged.connect(self._update_arena_nav_badge)
        self._ranking_tab.reminderRequested.connect(self._schedule_reminder)
        self._ranking_tab.notesChanged.connect(self._on_arena_notes_changed)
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
            palette=self._palette,
        )
        self._discovery_tab.addResultsRequested.connect(self._on_add_discovery_results)
        self._discovery_tab.toastRequested.connect(self.show_toast)
        self._pages.addWidget(self._discovery_tab)

        for panel in self._all_detail_panels():
            panel.set_notes_db(self.db)
            panel.set_owned_perfumes_provider(lambda: self._owned_cache)
            panel.set_shop_perfumes_provider(lambda: self._shop_cache)
            panel.set_shop_offers_lookup(self._lookup_shop_offers_for)
            panel.comparePairRequested.connect(self._on_compare_pair_requested)
            panel.layeringRequested.connect(self._on_open_layering)
            panel.customImageRequested.connect(self._on_custom_image_requested)
            panel.notes_timeline.reminderRequested.connect(self._schedule_reminder)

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
        if self._pages.currentIndex() == 2 and self._wishlist_tab.is_wishlist_subtab_active():
            self._wishlist_tab.focus_wishlist_search()
            return
        if self._pages.currentIndex() == 5:
            self._shop_tab.focus_search()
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
        if isinstance(fw, (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox)):
            if hasattr(fw, "undo"):
                fw.undo()  # type: ignore[union-attr]
            return
        self._undo_last_action()

    def _confirm_and_delete(self, perfume: Perfume) -> None:
        should_confirm = self.db.get_setting("confirm_single_delete", "0") == "1"
        if not should_confirm or confirm_delete_perfume(self, perfume):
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
        updated = self.db.bulk_set_tiers(tiers_by_id)
        self._reload_list("owned")
        self.show_toast(f"🏷 Zaktualizowano Tiery S–D dla {updated} perfum na podstawie rankingu Areny")

    def _on_jump_to_perfume_from_arena(self, perfume_id: int) -> None:
        self._jump_to_perfume_by_id(perfume_id)

    def _on_stats_filter_requested(self, filter_kind: str, filter_value: str) -> None:
        """Przechodzi ze Statystyk do Kolekcji z ustawionym wybranym filtrem."""
        self._switch_page(0)
        if filter_kind == "season_time" and ":" in filter_value:
            season, tod = filter_value.split(":", 1)
            self._collection_tab.apply_quick_filter(season=season, time_of_day=tod)
            return
        allowed = ("query", "tier", "season", "time_of_day", "gender", "kind", "status")
        kwargs = {filter_kind: filter_value} if filter_kind in allowed else {}
        self._collection_tab.apply_quick_filter(**kwargs)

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

        act_mgr = menu.addAction("👥 Zarządzaj profilami...")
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
            palette=self._palette,
            parent=self,
        )
        dlg.addToMyWishlistRequested.connect(self._on_compare_add_to_wishlist)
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

    def _clear_undo_sort_state(self) -> None:
        self._undo.clear_sort_state()
        self._collection_tab.set_undo_sort_visible(False)

    def _push_undo(self, entry: dict[str, Any]) -> None:
        self._undo.push(entry)

    def _stop_reminder_timer(self) -> None:
        timer = getattr(self, "_reminder_timer", None)
        if timer is not None:
            with contextlib.suppress(RuntimeError):
                timer.stop()

    def _prepare_for_profile_change(self) -> None:
        """Bezpiecznie zapisuje notatki, zatrzymuje kolejkę workera/mostka i czyści stan UI przed zmianą profilu."""
        self._flush_all_detail_panels()
        self._stop_reminder_timer()
        self.parfumo_bridge.stop_queue(emit_finished=False)
        cancelled_ids = self.worker.cancel_pending(emit_signals=False)
        self._worker_busy = False
        self._batch_ok = 0
        self._batch_fail = 0
        self._progress_card.hide()
        if cancelled_ids and self._current_profile.id is not None:
            self.db.reset_stuck_fetching(cancelled_ids, profile_id=self._current_profile.id)

        for panel in self._all_detail_panels():
            panel.set_perfume(None)
        self._clear_undo_sort_state()
        self._undo_stack.clear()
        self._last_deleted_snapshot = None
        self._clear_all_filters()
        self._collection_tab.set_saved_views([])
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
        self._active_shop_id = None
        self._theme_mode = self._current_profile.theme
        self._palette = get_palette(self._theme_mode)
        self._apply_theme()
        self._update_window_title()
        self._load_saved_smart_views()
        self._switch_page(0)
        self._reload_all()

    def _switch_profile(self, profile_id: int, *, require_pin: bool = True) -> bool:
        target = self.db.get_profile(profile_id)
        if target is None or target.id is None:
            return False
        if target.id == self._current_profile.id:
            return True

        if require_pin and not prompt_pin_if_needed(self.db, target, palette=self._palette, parent=self):
            return False

        self._prepare_for_profile_change()
        self._activate_loaded_profile(int(target.id))
        self.show_toast(f"✓ Zalogowano jako {self._current_profile.name}")
        return True

    def _logout_to_profile_picker(self) -> None:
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
        raw_export_opts = self.db.get_setting("export_json_options", "")
        if raw_export_opts:
            try:
                opts = json.loads(raw_export_opts)
                if isinstance(opts, dict) and isinstance(opts.get("fields"), list):
                    self._export_tab.set_json_export_options(
                        [str(x) for x in opts["fields"]],
                        omit_empty=bool(opts.get("omit_empty", False)),
                    )
            except (json.JSONDecodeError, ValueError, TypeError):
                pass

    def _save_window_state(self) -> None:
        geom_b64 = base64.b64encode(bytes(self.saveGeometry())).decode("ascii")
        self.db.set_setting("window_geometry", geom_b64)
        for key, splitter in self._managed_splitters().items():
            sizes = splitter.sizes()
            if len(sizes) == 2 and all(s >= 140 for s in sizes):
                self.db.set_setting(key, json.dumps(sizes))
        self.db.set_setting(
            "export_json_options",
            json.dumps(
                {
                    "fields": sorted(self._export_tab.selected_json_fields()),
                    "omit_empty": self._export_tab.json_omit_empty(),
                }
            ),
        )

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

    def _on_arena_notes_changed(self) -> None:
        self._stats_tab.mark_dirty()
        for panel in self._all_detail_panels():
            if panel.current_perfume_id() is not None:
                panel.notes_timeline.reload()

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
        preferred_shop_id: int | None = None,
    ) -> None:
        """Selektywnie przeładowuje wyłącznie zmienioną listę (bez czyszczenia pozostałych list i ich cache)."""
        self._invalidate_caches(list_type=list_type)
        if list_type == "owned":
            self._shop_tab.invalidate_taste_cache()
        if list_type == "owned":
            self._owned_cache = self.db.list_perfumes("owned")
            sel_owned = keep_selected_id if keep_selected_id is not None else self._detail_panel.current_perfume_id()
            self._collection_tab.load_collection(
                self._owned_cache,
                haystack_cache=self._haystack_cache,
                keep_selected_id=sel_owned,
                emit_if_same_id=True,
            )
        elif list_type == "wishlist":
            self._wishlist_cache = self.db.list_perfumes("wishlist")
            sel_wl = (
                keep_selected_id
                if keep_selected_id is not None
                else self._wishlist_tab.wishlist_detail.current_perfume_id()
            )
            self._wishlist_tab.load_wishlist(self._wishlist_cache, keep_selected_id=sel_wl)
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
                emit_if_same_id=True,
            )
            self._sync_available_shops_in_tabs()

        self._update_nav_badges()
        self._refresh_active_secondary_tab()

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
        self._refresh_active_secondary_tab()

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
        bar.setKindRequested.connect(lambda kind: self._on_batch_update(list_type, item_kind=kind))
        bar.setVolumeRequested.connect(lambda vol: self._on_batch_update(list_type, volume=vol))
        bar.setRemainingPctRequested.connect(lambda pct: self._on_batch_set_remaining_pct(list_type, pct))
        bar.addTagRequested.connect(lambda tag: self._on_batch_update(list_type, add_tag=tag))
        bar.removeTagRequested.connect(lambda tag: self._on_batch_update(list_type, remove_tag=tag))
        bar.refreshRequested.connect(lambda: self._on_batch_refresh(list_type))
        bar.compareRequested.connect(lambda: self._on_batch_compare(list_type))
        bar.sendToArenaRequested.connect(lambda: self._on_batch_send_to_arena(list_type))
        bar.sendToCartRequested.connect(lambda: self._on_batch_send_to_cart(list_type))
        bar.moveListRequested.connect(lambda: self._on_batch_move(list_type))
        bar.copyToTargetRequested.connect(
            lambda tgt, sid: self._on_batch_copy_to_target(list_type, tgt, sid)
        )
        bar.copyToProfileRequested.connect(lambda pid, tlist: self._on_batch_copy_to_profile(list_type, pid, tlist))
        bar.deleteRequested.connect(lambda: self._on_batch_delete(list_type))

    def _selected_perfumes_for(self, list_type: str) -> list[Perfume]:
        return self._list_widget_for(list_type).selected_perfumes()

    def _flush_detail_for(self, list_type: str) -> None:
        self._detail_panel_for(list_type).flush_pending_edits()

    def _on_batch_update(
        self,
        list_type: str,
        *,
        tier: str | None = None,
        item_kind: str | None = None,
        volume: str | None = None,
        add_tag: str | None = None,
        remove_tag: str | None = None,
    ) -> None:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        updated = self.db.bulk_update_user_fields(
            ids,
            tier=tier,
            item_kind=item_kind,
            volume=volume,
            add_tag=add_tag,
            remove_tag=remove_tag,
        )
        self._reload_list(list_type)
        self.show_toast(f"✓ Zaktualizowano {updated} zaznaczonych pozycji")

    def _on_batch_set_remaining_pct(self, list_type: str, pct: int | None) -> None:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        self.db.bulk_update_user_fields(ids, remaining_pct=pct, update_remaining_pct=True)
        self._reload_list(list_type)
        lbl = f"{pct}%" if pct is not None else "wyczyszczony"
        self.show_toast(f"💧 Ustawiono poziom flakonu ({lbl}) dla {len(ids)} pozycji")

    def _on_batch_send_to_arena(self, list_type: str) -> None:
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None][:4]
        if len(ids) < 2:
            self.show_toast("Zaznacz od 2 do 4 zapachów, aby wrzucić je na Arenę")
            return
        self._switch_page(6)
        self._ranking_tab.load_custom_group(ids)

    def _on_batch_send_to_cart(self, list_type: str) -> None:
        selected = self._selected_perfumes_for(list_type)
        ids = {int(p.id) for p in selected if p.id is not None}
        self._on_open_shopping_cart(initial_selected_ids=ids)

    def _on_batch_refresh(self, list_type: str) -> None:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        if not selected:
            return
        self._start_enrich(selected)

    def _on_batch_move(self, list_type: str, *, target_override: str | None = None) -> None:
        target = target_override or ("owned" if list_type == "wishlist" else "wishlist")
        # Ze sklepu do Kolekcji lub na Listę Życzeń ZAWSZE kopiujemy (oryginały pozostają w ofercie sklepu)
        if list_type == "shop" and target in ("owned", "wishlist"):
            self._on_batch_copy_to_target("shop", target, None)
            return
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        self._clear_undo_sort_state()
        prev_positions = [
            (int(p.id), p.list_type, p.shop_id, int(p.rank_position))
            for p in selected
            if p.id is not None
        ]
        moved = self.db.bulk_move_to_list(ids, target)
        if moved > 0 and prev_positions:
            self._push_undo({"kind": "move", "prev_positions": prev_positions, "target_list": target})
        self._reload_list(list_type)
        if target != list_type:
            self._reload_list(target)
        dest_label = _LIST_GENITIVE_LABELS.get(target, "Oferty sklepu")
        self.show_toast(
            f"✓ Przeniesiono {moved} pozycji do {dest_label}",
            duration_ms=4500,
            action_label="↩ Cofnij" if moved > 0 else "",
            on_action=self._undo_last_action if moved > 0 else None,
        )

    def _resolve_copy_target_meta(
        self,
        target_list: str,
        target_shop_id: int | None,
    ) -> tuple[int | None, str, list[Perfume]]:
        if target_list == "owned":
            return None, "Mojej Kolekcji", self._owned_cache
        if target_list == "wishlist":
            return None, "Listy Życzeń", self._wishlist_cache
        shop_obj = (
            self.db.get_shop(target_shop_id)
            if target_shop_id is not None
            else self.db.ensure_default_shop()
        )
        if shop_obj is None or shop_obj.id is None:
            return None, "Sklepu", []
        sid = int(shop_obj.id)
        existing = [p for p in self._shop_cache if p.shop_id == sid]
        return sid, f"sklepu „{shop_obj.name}”", existing

    def _on_batch_copy_to_target(
        self,
        list_type: str,
        target_list: str,
        target_shop_id: int | None = None,
        *,
        check_duplicates: bool = True,
    ) -> list[Perfume]:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        if not selected:
            return []
        resolved_sid, dest_label, existing_bucket = self._resolve_copy_target_meta(target_list, target_shop_id)
        if target_list == "shop" and resolved_sid is None:
            return []

        eligible = [
            p
            for p in selected
            if p.id is not None
            and not (p.list_type == target_list and (target_list != "shop" or p.shop_id == resolved_sid))
        ]
        if not eligible:
            return []

        copy_ids = [int(p.id) for p in eligible if p.id is not None]
        if check_duplicates and existing_bucket:
            idx = PerfumeMatchIndex(existing_bucket)
            non_dup_ids = [
                int(p.id)
                for p in eligible
                if p.id is not None and idx.find_match(p.display_title, mode="smart") is None
            ]
            dup_count = len(copy_ids) - len(non_dup_ids)
            if dup_count > 0:
                reply = show_plain_message(
                    self,
                    "Możliwe duplikaty w miejscu docelowym",
                    f"W {dest_label} znajduje się już {dup_count} z {len(copy_ids)} zaznaczonych zapachów.\n\n"
                    f"Pominąć duplikaty i skopiować tylko {len(non_dup_ids)} nowych?",
                    icon=QMessageBox.Icon.Question,
                    buttons=(
                        QMessageBox.StandardButton.Yes
                        | QMessageBox.StandardButton.No
                        | QMessageBox.StandardButton.Cancel
                    ),
                )
                if reply == QMessageBox.StandardButton.Cancel:
                    return []
                if reply == QMessageBox.StandardButton.Yes:
                    copy_ids = non_dup_ids

        if not copy_ids:
            self.show_toast(f"Pominięto — wszystkie zaznaczone zapachy już znajdują się w {dest_label}")
            return []

        if target_list == "owned":
            self._clear_undo_sort_state()
        copied = self.db.bulk_copy_to_list(
            copy_ids,
            target_list,
            target_shop_id=resolved_sid if target_list == "shop" else None,
        )
        if target_list == "shop":
            self._reload_list("shop", preferred_shop_id=self._active_shop_id)
        else:
            self._reload_list(target_list)
            if target_list == "owned" and self._pages.currentIndex() == 5:
                self._shop_tab.apply_filter(emit_if_same_id=False)
        self.show_toast(f"📋 Skopiowano {len(copied)} pozycji do {dest_label}")
        return copied

    def _on_batch_move_to_shop(self, target_shop_id: int) -> None:
        self._flush_detail_for("shop")
        selected = self._selected_perfumes_for("shop")
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        target_shop = self.db.get_shop(target_shop_id)
        if target_shop is None:
            return
        moved = self.db.bulk_move_to_list(ids, "shop", target_shop_id=target_shop_id)
        self._reload_list("shop")
        self.show_toast(f"🏪 Przeniesiono {moved} pozycji do sklepu „{target_shop.name}”")

    def _on_batch_copy_to_profile(self, list_type: str, target_profile_id: int, target_list: str) -> None:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        if not selected:
            return
        target_prof = self.db.get_profile(target_profile_id)
        if target_prof is None or target_prof.id is None:
            return
        if not prompt_pin_if_needed(
            self.db,
            target_prof,
            title="Weryfikacja profilu docelowego",
            heading=f"Wpisz PIN profilu „{target_prof.name}”, aby skopiować tam {len(selected)} zapachów",
            action_label="Kopiuj",
            palette=self._palette,
            parent=self,
        ):
            return

        target_existing = self.db.list_perfumes(target_list, profile_id=target_prof.id)
        non_dup_ids: list[int] = []
        all_ids: list[int] = []
        if target_list == "shop":
            by_shop: dict[str, list[Perfume]] = {}
            for tp in target_existing:
                by_shop.setdefault(tp.shop_name.strip().casefold(), []).append(tp)
            shop_idx_map = {k: PerfumeMatchIndex(v) for k, v in by_shop.items()}
            fallback_idx = PerfumeMatchIndex(target_existing)
            for p in selected:
                if p.id is None:
                    continue
                all_ids.append(int(p.id))
                skey = p.shop_name.strip().casefold() if p.list_type == "shop" else ""
                matcher = shop_idx_map.get(skey, PerfumeMatchIndex()) if skey else fallback_idx
                if matcher.find_match(p.display_title, mode="smart") is None:
                    non_dup_ids.append(int(p.id))
        else:
            existing_idx = PerfumeMatchIndex(target_existing)
            for p in selected:
                if p.id is None:
                    continue
                all_ids.append(int(p.id))
                if existing_idx.find_match(p.display_title, mode="smart") is None:
                    non_dup_ids.append(int(p.id))

        dup_count = len(all_ids) - len(non_dup_ids)
        copy_ids = all_ids
        if dup_count > 0:
            reply = show_plain_message(
                self,
                "Możliwe duplikaty w docelowym profilu",
                f"Profil „{target_prof.name}” ma już {dup_count} z {len(all_ids)} zaznaczonych zapachów.\n\n"
                f"Pominąć duplikaty i skopiować tylko {len(non_dup_ids)} nowych?",
                icon=QMessageBox.Icon.Question,
                buttons=(
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No
                    | QMessageBox.StandardButton.Cancel
                ),
            )
            if reply == QMessageBox.StandardButton.Cancel:
                return
            if reply == QMessageBox.StandardButton.Yes:
                copy_ids = non_dup_ids

        if not copy_ids:
            self.show_toast(f"Pominięto — wszystkie zaznaczone zapachy już istnieją w profilu {target_prof.name}")
            return

        copied = self.db.bulk_copy_perfumes_to_profile(
            copy_ids,
            int(target_prof.id),
            target_list_type=target_list,
            source_profile_id=self._current_profile.id,
        )
        dest_lbl = (
            "Kolekcji"
            if target_list == "owned"
            else ("Listy Życzeń" if target_list == "wishlist" else "Sklepu")
        )
        self.show_toast(f"📤 Skopiowano {len(copied)} pozycji do {dest_lbl} profilu {target_prof.name}")

    def _on_batch_delete(self, list_type: str, *, confirm: bool = True) -> None:
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        if confirm:
            reply = show_plain_message(
                self,
                "Usuń zaznaczone perfumy",
                f"Czy na pewno trwale usunąć {len(ids)} zaznaczonych pozycji?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._discard_pending_edits_for_ids(set(ids))

        if list_type == "owned":
            self._clear_undo_sort_state()
        snapshots = self.db.snapshot_perfumes_for_undo(ids)
        deleted = self.db.bulk_delete_perfumes(ids)
        if snapshots and deleted > 0:
            self._last_deleted_snapshot = snapshots
            self._push_undo({"kind": "delete", "snapshots": snapshots, "list_type": list_type})
        self._reload_list(list_type)
        self.show_toast(
            f"🗑 Usunięto {deleted} zaznaczonych pozycji",
            duration_ms=7000,
            action_label="↩ Cofnij" if snapshots and deleted > 0 else "",
            on_action=self._undo_last_action if snapshots and deleted > 0 else None,
        )

    def _show_perfume_context_menu(self, perfume: Perfume, global_pos: QPoint, *, list_type: str) -> None:
        self._flush_detail_for(list_type)
        target_list = self._list_widget_for(list_type)
        selected_cnt = target_list.selected_count()
        if selected_cnt >= 2:
            exec_batch_context_menu(
                self,
                db=self.db,
                current_profile_id=self._current_profile.id,
                count=selected_cnt,
                global_pos=global_pos,
                list_type=list_type,
                on_set_tier=lambda t: self._on_batch_update(list_type, tier=t),
                on_set_kind=lambda k: self._on_batch_update(list_type, item_kind=k),
                on_add_tag=lambda tg: self._on_batch_update(list_type, add_tag=tg),
                on_refresh=lambda: self._on_batch_refresh(list_type),
                on_move_list=lambda: self._on_batch_move(list_type),
                on_move_to_target=lambda tgt: self._on_batch_move(list_type, target_override=tgt),
                on_copy_to_target=lambda tgt, sid: self._on_batch_copy_to_target(list_type, tgt, sid),
                on_copy_to_profile=lambda pid, tl: self._on_batch_copy_to_profile(list_type, pid, tl),
                on_delete=lambda: self._on_batch_delete(list_type),
                quick_tags=QUICK_TAGS,
                item_kinds=ITEM_KINDS,
                available_shops=self._shops_cache,
                current_shop_id=(
                    self._active_shop_id
                    if (list_type == "shop" and self._active_shop_id and self._active_shop_id > 0)
                    else None
                ),
                on_move_to_shop=self._on_batch_move_to_shop if list_type == "shop" else None,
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
            on_move_list=self._on_move_list_requested,
            on_move_to_target=self._on_move_to_target_list,
            on_copy_to_target=self._on_copy_to_target,
            on_delete=self._confirm_and_delete,
            show_toast=self.show_toast,
            available_shops=self._shops_cache,
            on_move_to_shop=self._on_move_to_shop if list_type == "shop" else None,
            on_log_application=self._on_quick_log_application,
            on_open_notes_timeline=self._on_open_perfume_notes_dialog,
            on_send_to_arena=self._on_send_perfume_to_arena,
            on_open_layering=self._on_open_layering if list_type == "owned" else None,
            on_add_to_cart=(
                (lambda p: self._on_open_shopping_cart(initial_selected_ids={int(p.id)}) if p.id is not None else None)
                if list_type in ("wishlist", "shop")
                else None
            ),
            on_set_remaining_pct=self._on_set_single_remaining_pct if list_type == "owned" else None,
        )

    def _on_set_single_remaining_pct(self, perfume: Perfume, pct: int | None) -> None:
        if perfume.id is None:
            return
        self.db.update_user_fields(int(perfume.id), remaining_pct=pct, update_remaining_pct=True)
        self._reload_list("owned")
        lbl = f"{pct}%" if pct is not None else "nieśledzony"
        self.show_toast(f"💧 Ustawiono poziom flakonu „{perfume.display_title}”: {lbl}")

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
        self._quick_add_edit.clear()
        self._reload_list("owned", keep_selected_id=created.id)
        self._start_enrich([created])

    def _on_bulk_import(self, entries: list[CleanedPerfumeEntry], target_list: str, auto_enrich: bool) -> None:
        if target_list == "shop":
            self._on_shop_paste_offer(entries, False, auto_enrich)
            return
        models = [self._build_perfume_from_cleaned(entry, target_list) for entry in entries]
        created = self.db.add_perfumes_bulk(models)
        if target_list == "owned":
            self._clear_undo_sort_state()
            self._reload_list("owned", keep_selected_id=created[0].id if created else None)
            self._switch_page(0)
        else:
            self._reload_list("wishlist", keep_selected_id=created[0].id if created else None)
            self._switch_page(2)
            self._wishlist_tab.show_wishlist_subtab()

        self.show_toast(f"✓ Dodano {len(created)} perfum")
        if auto_enrich and created:
            self._start_enrich(created)

    def _on_bulk_import_to_shop(
        self,
        entries: list[CleanedPerfumeEntry],
        auto_enrich: bool,
        target_shop_id: int | None = None,
        new_shop_name: str = "",
    ) -> None:
        self._on_shop_paste_offer(entries, False, auto_enrich, target_shop_id, new_shop_name)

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
        self._active_shop_id = self._resolve_active_shop_id(shop_id)
        self.db.set_last_shop_id(self._active_shop_id)
        self._shop_tab.load_shop(
            self._active_shop_perfumes(),
            haystack_cache=self._haystack_cache,
            shops=self._shops_cache,
            active_shop_id=self._active_shop_id,
            emit_if_same_id=True,
        )

    def _on_create_shop(self, name: str, notes: str = "") -> None:
        try:
            created = self.db.create_shop(name, notes=notes)
        except ValueError as exc:
            show_plain_message(self, "Nie można utworzyć sklepu", str(exc), icon=QMessageBox.Icon.Warning)
            return
        self.db.set_last_shop_id(created.id)
        self._reload_list("shop", preferred_shop_id=created.id)
        self.show_toast(f"🏪 Utworzono sklep „{created.name}”")

    def _on_edit_shop(self, shop_id: int, name: str, notes: str = "") -> None:
        try:
            updated = self.db.update_shop(shop_id, name=name, notes=notes)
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
        self._shop_tab.detail_panel.discard_pending_edits()
        deleted_cnt = self.db.delete_shop(shop_id)
        if self._active_shop_id == shop_id:
            self._active_shop_id = None
        self._reload_list("shop")
        self.db.set_last_shop_id(self._active_shop_id)
        self.show_toast(f"🗑 Usunięto sklep „{shop_name}” ({deleted_cnt} pozycji)")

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
        created = self.db.add_perfume(self._build_perfume_from_cleaned(entry, "shop"), shop_id=target_shop.id)
        self.db.set_last_shop_id(target_shop.id)
        self._shop_tab.quick_add_edit.clear()
        self._reload_list("shop", keep_selected_id=created.id, preferred_shop_id=target_shop.id)
        self._start_enrich([created])

    def _on_shop_paste_offer(
        self,
        entries: list[CleanedPerfumeEntry],
        replace_existing: bool,
        auto_enrich: bool,
        target_shop_id: int | None = None,
        new_shop_name: str = "",
    ) -> None:
        if not entries:
            return
        try:
            target_shop = self._resolve_or_create_target_shop(
                target_shop_id=target_shop_id,
                new_shop_name=new_shop_name,
            )
        except ValueError as exc:
            show_plain_message(self, "Nieprawidłowa nazwa sklepu", str(exc), icon=QMessageBox.Icon.Warning)
            return
        if replace_existing and target_shop.id is not None:
            self._shop_tab.detail_panel.discard_pending_edits()
            self.db.clear_list("shop", shop_id=target_shop.id)
        models = [self._build_perfume_from_cleaned(entry, "shop") for entry in entries]
        created = self.db.add_perfumes_bulk(models, shop_id=target_shop.id)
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
        self.show_toast(f"🛒 {action_lbl}: {len(created)} pozycji")
        if auto_enrich and created:
            self._start_enrich(created)

    def _on_shop_clear_offer(self) -> None:
        cur_shop = self._active_shop_obj()
        if cur_shop is None or cur_shop.id is None:
            return
        self._shop_tab.detail_panel.discard_pending_edits()
        removed = self.db.clear_list("shop", shop_id=cur_shop.id)
        self._reload_list("shop", preferred_shop_id=cur_shop.id)
        self.show_toast(f"🗑 Wyczyszczono sklep „{cur_shop.name}” ({removed} pozycji)")

    def _on_add_entries_to_wishlist(self, entries: list[CleanedPerfumeEntry], auto_enrich: bool) -> None:
        models = [self._build_perfume_from_cleaned(entry, "wishlist") for entry in entries]
        created = self.db.add_perfumes_bulk(models)
        self._reload_list("wishlist", keep_selected_id=created[0].id if created else None)
        self.show_toast(f"✓ Dodano {len(created)} pozycji do Listy Życzeń")
        if auto_enrich and created:
            self._start_enrich(created)

    def _on_add_discovery_results(self, results: list[DiscoveryResult], list_type: str) -> None:
        if not results:
            return
        target = "owned" if list_type == "owned" else "wishlist"
        models = [build_perfume_from_discovery(res, list_type=target) for res in results]
        created = self.db.add_perfumes_bulk(models)
        self._reload_list(target, keep_selected_id=created[0].id if created else None)
        label = _LIST_GENITIVE_LABELS.get(target, target)
        self.show_toast(f"✓ Dodano {len(created)} pozycji z Odkrywcy do {label}")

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
            if would_strip_rich > 0:
                confirm = show_plain_message(
                    self,
                    "Uwaga — niepełny plik kopii JSON",
                    f"Wybrany plik JSON jest kompaktowy lub zawiera same nazwy.\n"
                    f"Nadpisanie usunie pobrane akordy, nuty, oceny lub notatki dla {would_strip_rich} "
                    f"istniejących pozycji.\n\nCzy na pewno chcesz nadpisać istniejące dane?",
                    icon=QMessageBox.Icon.Warning,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if confirm != QMessageBox.StandardButton.Yes:
                    return

        self._clear_undo_sort_state()
        has_extras = bool(raw_sessions or raw_notes or raw_shops)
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
        src_suffix = f" (z profilu {source_profile})" if other_profile_note else ""
        extras_suffix = (
            f"; Arena: +{imported_sessions}, Dziennik: +{imported_notes}"
            if (imported_sessions or imported_notes)
            else ""
        )
        self.show_toast(
            f"✓ Import JSON{src_suffix}: dodano {len(plan.to_add)}, nadpisano {len(plan.to_update)}, pominięto {plan.skipped}{extras_suffix}",
            duration_ms=4800,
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
                self._reload_list("wishlist", keep_selected_id=created.id)
                self._start_enrich([created])
                self.show_toast(f"⭐ Dodano „{created.display_title}” na Listę Życzeń")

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
            self._push_undo(
                {
                    "kind": "reorder",
                    "list_type": list_type,
                    "shop_id": self._active_shop_id if list_type == "shop" else None,
                    "prev_order": prev_order,
                    "is_auto_sort": False,
                }
            )
        pos_map = {pid: pos for pos, pid in enumerate(ordered_ids)}
        if list_type == "owned":
            self._clear_undo_sort_state()
            target_cache = self._owned_cache
        elif list_type == "wishlist":
            target_cache = self._wishlist_cache
        else:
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

    def _on_auto_sort_key(self, key: str) -> None:
        if not self._owned_cache:
            return
        if key == "arena":
            from src.ranking_engine import compute_rankings  # noqa: PLC0415

            stats, _ov = compute_rankings(
                list(self._owned_cache),
                self.db.list_ranking_sessions(),
                compute_last_delta=False,
            )
            owned_ids = {int(p.id) for p in self._owned_cache if p.id is not None}
            ordered = [st.perfume_id for st in stats if st.perfume_id in owned_ids]
            if not ordered:
                self.show_toast("Brak wyników Areny do posortowania")
                return
            self._on_apply_arena_ranking(ordered)
            return
        reply = show_plain_message(
            self,
            "Posortować ranking?",
            "Ta akcja zmieni aktualną kolejność klocków w Twoim rankingu "
            "(będziesz mógł ją cofnąć przyciskiem „Cofnij sortowanie”). Kontynuować?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._pre_sort_owned_order = [int(p.id) for p in self._owned_cache if p.id is not None]

        if key == "user_rating":
            sorted_list = sorted(
                self._owned_cache,
                key=lambda p: (p.user_rating, p.metrics.fragrantica_rating or 0.0),
                reverse=True,
            )
        elif key == "fragrantica":
            sorted_list = sorted(self._owned_cache, key=lambda p: p.metrics.fragrantica_rating or 0.0, reverse=True)
        elif key == "longevity":
            sorted_list = sorted(self._owned_cache, key=lambda p: p.metrics.effective_longevity_10() or 0.0, reverse=True)
        else:
            sorted_list = sorted(self._owned_cache, key=lambda p: normalize_search_text(p.display_title))

        self.db.reorder_perfumes([int(p.id) for p in sorted_list if p.id is not None], list_type="owned")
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
        self.show_toast("✓ Zaktualizowano kolejność rankingu (kliknij „↩ Cofnij sortowanie”, aby wrócić)")

    def _undo_auto_sort(self) -> None:
        if not self._pre_sort_owned_order:
            return
        prev_order = self._pre_sort_owned_order
        self._clear_undo_sort_state()
        self._undo.pop_matching_auto_sort()

        safe_order = self._undo.build_safe_order(prev_order, self._owned_cache)
        self.db.reorder_perfumes(safe_order, list_type="owned")
        self._reload_list("owned")
        self.show_toast("↩ Przywrócono poprzednią kolejność rankingu")

    def _on_user_fields_changed(self, perfume: Perfume) -> None:
        if perfume.id is None:
            return
        panel = self._detail_panel_for(perfume.list_type)
        same_panel = panel.current_perfume_id() == perfume.id
        include_metrics = panel.last_save_included_metrics if same_panel else True
        name_or_url_changed = panel.last_save_name_or_url_changed if same_panel else True
        taste_changed = panel.last_save_taste_changed if same_panel else True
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

    def _on_custom_image_requested(self, perfume: Perfume, payload: object) -> None:
        """Zapisuje własne zdjęcie flakonu (ze schowka QImage lub ścieżki pliku) albo usuwa obecne."""
        if perfume.id is None:
            return
        import time as _time  # noqa: PLC0415
        from pathlib import Path  # noqa: PLC0415

        from PySide6.QtGui import QImage  # noqa: PLC0415

        old_path = perfume.image_local_path
        new_path = ""
        if payload is not None:
            img = payload if isinstance(payload, QImage) else QImage(str(payload))
            if img.isNull():
                self.show_toast("⚠ Nie udało się wczytać obrazu (nieobsługiwany format lub pusty schowek)")
                return
            if img.width() > 600 or img.height() > 600:
                img = img.scaled(
                    600,
                    600,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            self.db.images_dir.mkdir(parents=True, exist_ok=True)
            out_file = self.db.images_dir / f"bottle_custom_{perfume.id}_{int(_time.time() * 1000)}.jpg"
            if not img.save(str(out_file), "JPG", 90):
                self.show_toast("⚠ Nie udało się zapisać pliku okładki")
                return
            new_path = str(out_file)

        fresh = self.db.get_perfume(int(perfume.id))
        if fresh is None:
            return
        fresh.image_local_path = new_path
        if payload is None:
            # Usuwając okładkę wyczyść też `image_url`, żeby lokalny cache nie przywracał usuniętego obrazu
            fresh.image_url = ""
        self.db.update_perfume(fresh, resolve_cached_image=False)
        if old_path:
            PixmapCache.invalidate(old_path)
            if Path(old_path).name.startswith("bottle_custom_"):
                self.db.cleanup_orphan_images(only_names=[old_path])
        if new_path:
            PixmapCache.invalidate(new_path)
        self._replace_in_cache(fresh, invalidate_match_index=False)
        if fresh.list_type == "owned":
            self._collection_tab.update_perfume_in_view(fresh, update_detail=True)
        elif fresh.list_type == "wishlist":
            self._wishlist_tab.update_wishlist_item(fresh, update_detail=True)
        else:
            self._shop_tab.update_perfume_in_view(fresh, update_detail=True)
        self.show_toast("✓ Zaktualizowano okładkę flakonu" if new_path else "🗑 Usunięto okładkę flakonu")

    def _on_delete_requested(self, perfume: Perfume) -> None:
        if perfume.id is None:
            return
        self._discard_pending_edits_for_ids({int(perfume.id)})

        title = perfume.display_title
        list_type = perfume.list_type
        if list_type == "owned":
            self._clear_undo_sort_state()
        snapshots = self.db.snapshot_perfumes_for_undo([int(perfume.id)])
        self._last_deleted_snapshot = snapshots if snapshots else None
        if snapshots:
            self._push_undo({"kind": "delete", "snapshots": snapshots, "list_type": list_type})
        self.db.delete_perfume(perfume.id)
        self._reload_list(list_type)
        self.show_toast(
            f"🗑 Usunięto „{title}”",
            duration_ms=7000,
            action_label="↩ Cofnij" if snapshots else "",
            on_action=self._undo_last_action if snapshots else None,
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

    def _undo_last_action(self) -> None:
        """Cofa ostatnią operację ze stosu cofania (usunięcie, przeniesienie, zmianę kolejności/sortowanie)."""
        if not self._undo_stack:
            if self._pre_sort_owned_order:
                self._undo_auto_sort()
            return
        entry = self._undo_stack.pop()
        kind = entry.get("kind")
        if kind == "delete":
            self._last_deleted_snapshot = None
            self._restore_delete_snapshots(entry["snapshots"])
            return
        if kind == "reorder":
            lt = str(entry.get("list_type") or "owned")
            shop_id = entry.get("shop_id")
            prev_order: list[int] = list(entry.get("prev_order") or [])
            if entry.get("is_auto_sort"):
                self._clear_undo_sort_state()
            current_list = (
                self._owned_cache
                if lt == "owned"
                else (self._wishlist_cache if lt == "wishlist" else [p for p in self._shop_cache if p.shop_id == shop_id])
            )
            safe_order = self._undo.build_safe_order(prev_order, current_list)
            if safe_order:
                if lt == "shop" and shop_id is not None:
                    self.db.reorder_perfumes(safe_order, list_type="shop", shop_id=int(shop_id))
                elif lt != "shop":
                    self.db.reorder_perfumes(safe_order, list_type=lt)
                self._reload_list(lt)
                self.show_toast("↩ Przywrócono poprzednią kolejność")
            return
        if kind == "move":
            prev_positions: list[tuple[int, str, int | None, int]] = list(entry.get("prev_positions") or [])
            target_list = str(entry.get("target_list") or "")
            restored_count = self._undo.undo_move(self.db, prev_positions, target_list, self._reload_list)
            if restored_count > 0:
                self.show_toast(f"↩ Cofnięto przeniesienie ({restored_count} pozycji)")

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
        prev_pos = (int(perfume.id), source_list, perfume.shop_id, int(perfume.rank_position))
        self._clear_undo_sort_state()
        self.db.move_to_list(perfume.id, target)
        self._push_undo({"kind": "move", "prev_positions": [prev_pos], "target_list": target})
        self._reload_list(source_list)
        self._reload_list(target, keep_selected_id=perfume.id)
        dest_label = _LIST_GENITIVE_LABELS.get(target, "Sklepu")
        self.show_toast(
            f"✓ Przeniesiono „{perfume.display_title}” do {dest_label}",
            duration_ms=4500,
            action_label="↩ Cofnij",
            on_action=self._undo_last_action,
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
            self._clear_undo_sort_state()
        copied = self.db.copy_perfume_to_list(
            perfume.id,
            target_list,
            target_shop_id=resolved_sid if target_list == "shop" else None,
        )
        if copied is None:
            return None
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
        self.show_toast(f"📋 Skopiowano „{perfume.display_title}” do {dest_label}")
        return copied

    def _on_move_to_shop(self, perfume: Perfume, target_shop_id: int) -> None:
        if perfume.id is None or (perfume.list_type == "shop" and perfume.shop_id == target_shop_id):
            return
        self._flush_detail_for_id(perfume.id)
        target_shop = self.db.get_shop(target_shop_id)
        if target_shop is None:
            return
        self.db.move_to_list(perfume.id, "shop", target_shop_id=target_shop_id)
        self._reload_list("shop")
        self.show_toast(f"🏪 Przeniesiono „{perfume.display_title}” do sklepu „{target_shop.name}”")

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

        if res.fragrantica_cleared:
            perfume.clear_fragrantica_fields()
            perfume.enrichment_sources = [
                s for s in perfume.enrichment_sources if not s.startswith("Fragrantica") and s != "Scento API"
            ]
        if res.parfumo_cleared:
            perfume.parfumo_url = ""
            perfume.enrichment_sources = [s for s in perfume.enrichment_sources if s != "Parfumo"]
        if res.perfumehub_cleared:
            perfume.clear_perfumehub_fields()
            perfume.enrichment_sources = [s for s in perfume.enrichment_sources if s != "PerfumeHub"]

        if res.fragrantica_cleared or res.parfumo_cleared or res.perfumehub_cleared:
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
        elif res.parfumo_changed and res.parfumo_url:
            self._on_refresh_requested(
                perfume,
                res.parfumo_url,
                manual_perfumehub_url=extra_ph,
            )
        elif res.perfumehub_changed and res.perfumehub_url:
            self._on_refresh_requested(perfume, res.perfumehub_url)
        elif res.force_refresh:
            primary_manual = res.fragrantica_url or res.parfumo_url or res.perfumehub_url
            self._on_refresh_requested(
                perfume,
                primary_manual,
                manual_parfumo_url=(res.parfumo_url if res.fragrantica_url and res.parfumo_url else None),
                manual_perfumehub_url=(
                    res.perfumehub_url if primary_manual != res.perfumehub_url and res.perfumehub_url else None
                ),
            )
        elif res.fragrantica_cleared or res.parfumo_cleared or res.perfumehub_cleared:
            self.show_toast("✓ Zaktualizowano linki")

    def _on_refresh_requested(
        self,
        perfume: Perfume,
        manual_url: str,
        *,
        manual_parfumo_url: str | None = None,
        manual_perfumehub_url: str | None = None,
    ) -> None:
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

    def _extract_raw_links_for(self, list_type: str, *, silent_if_none: bool = False) -> int:
        """Odzyskuje wbudowane linki (Parfumo, Fragrantica, PerfumeHub, Scento) z raw_input w jednej paczce O(N)."""
        items = list(self._items_for_list(list_type))
        to_update: list[Perfume] = []
        for p in items:
            if p.id is None or not p.raw_input:
                continue
            embedded = extract_supported_urls_from_text(p.raw_input)
            if not embedded:
                continue
            has_new = any(
                embedded.get(field_name, "") and not getattr(p, field_name)
                for field_name in ("fragrantica_url", "fragrantica_en_url", "parfumo_url", "perfumehub_url", "scento_url")
            )
            if not has_new:
                continue
            self._flush_detail_for_id(p.id)
            fresh = self.db.get_perfume(p.id, profile_id=self._current_profile.id)
            if fresh is None:
                continue
            changed = False
            for field_name in ("fragrantica_url", "fragrantica_en_url", "parfumo_url", "perfumehub_url", "scento_url"):
                val = embedded.get(field_name, "")
                if val and not getattr(fresh, field_name):
                    setattr(fresh, field_name, val)
                    changed = True
            if changed:
                to_update.append(fresh)
        if to_update:
            self.db.update_perfumes_bulk(to_update, profile_id=self._current_profile.id)
            for fresh in to_update:
                self._replace_in_cache(fresh, invalidate_match_index=False)
            self._invalidate_caches(list_type=list_type)
            self._sync_many_perfumes_in_ui(to_update, external_only=True)
            self._mark_secondary_tabs_dirty()
        updated_count = len(to_update)
        if updated_count > 0 and not silent_if_none:
            self.show_toast(f"🔗 Odzyskano wbudowane linki dla {updated_count} perfum")
        elif updated_count == 0 and not silent_if_none:
            self.show_toast("✓ Wszystkie wbudowane linki z tekstu są już zapisane")
        return updated_count

    @staticmethod
    def _needs_auto_enrichment(perfume: Perfume) -> bool:
        if perfume.enrichment_status != "done" or not perfume.primary_link:
            return True
        if not (perfume.fragrantica_url or perfume.fragrantica_en_url):
            return True
        if not perfume.perfumehub_url:
            return True
        return bool(
            perfume.parfumo_url
            and perfume.metrics.parfumo_scent is None
            and perfume.metrics.parfumo_longevity is None
        )

    def _enrich_missing(self, list_type: str) -> None:
        recovered = self._extract_raw_links_for(list_type, silent_if_none=True)
        items = self._items_for_list(list_type)
        pending = [p for p in items if self._needs_auto_enrichment(p)]
        if not pending:
            msg = (
                f"🔗 Odzyskano linki ({recovered}) — wszystkie pozycje mają już pobrane dane"
                if recovered
                else "✓ Wszystkie perfumy na tej liście mają już pobrane dane i linki"
            )
            self.show_toast(msg)
            return
        self._start_enrich(pending, skip_existing_sources=True)

    def _enrich_missing_perfumehub(self, list_type: str) -> None:
        self._extract_raw_links_for(list_type, silent_if_none=True)
        items = self._items_for_list(list_type)
        pending = [p for p in items if p.metrics.perfumehub_price_per_100ml is None]
        if not pending:
            self.show_toast("✓ Wszystkie perfumy na tej liście mają już pobrane ceny PerfumeHub")
            return
        self._start_enrich(pending, perfumehub_only=True)

    def _start_enrich(
        self,
        perfumes: list[Perfume],
        *,
        perfumehub_only: bool = False,
        skip_existing_sources: bool = False,
    ) -> None:
        added_ids = set(
            self.worker.enqueue_many(
                perfumes,
                perfumehub_only=perfumehub_only,
                skip_existing_sources=skip_existing_sources,
            )
        )
        if not added_ids:
            self.show_toast("⏳ Wybrane perfumy są już w kolejce pobierania")
            return
        self._worker_busy = True
        self.db.set_enrichment_status_bulk(added_ids, "fetching")
        touched: list[Perfume] = []
        for p in perfumes:
            if p.id in added_ids:
                p.enrichment_status = "fetching"
                self._replace_in_cache(p, invalidate_match_index=False)
                touched.append(p)
        if touched:
            self._sync_many_perfumes_in_ui(touched, external_only=True)
        self._progress_card.show()

    def _start_parfumo_auto_sync(self, list_type: str) -> None:
        self._extract_raw_links_for(list_type, silent_if_none=True)
        items = self._items_for_list(list_type)
        if list_type == "owned":
            scope_label = "Moja Kolekcja"
        elif list_type == "wishlist":
            scope_label = "Lista Życzeń"
        else:
            cur_shop = self._active_shop_obj()
            scope_label = cur_shop.name if cur_shop is not None else "Wszystkie sklepy"

        if (
            not self.parfumo_bridge.is_running
            and str(self.db.db_path) != ":memory:"
            and not os.environ.get("PYTEST_CURRENT_TEST")
        ):
            self.parfumo_bridge.start(DEFAULT_BRIDGE_PORT)

        def _retry_bridge() -> tuple[bool, str]:
            if not self.parfumo_bridge.is_running:
                self.parfumo_bridge.start(DEFAULT_BRIDGE_PORT)
            return self.parfumo_bridge.is_running, self.parfumo_bridge.base_url

        dlg = ParfumoAutoSyncDialog(
            items,
            scope_label=scope_label,
            bridge_running=self.parfumo_bridge.is_running,
            bridge_url=self.parfumo_bridge.base_url,
            active_queue_count=getattr(self.parfumo_bridge, "pending_count", 0),
            retry_bridge_cb=_retry_bridge,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_items:
            return
        first_url = self.parfumo_bridge.start_queue(dlg.selected_items, delay_ms=dlg.selected_delay_ms)
        if first_url:
            open_external_url(first_url)
            self.show_toast(
                f"⚡ Uruchomiono Auto-Sync Parfumo ({len(dlg.selected_items)} pozycji) w przeglądarce",
                duration_ms=4200,
            )

    def _active_selected_perfume(self) -> Perfume | None:
        lt = self._active_visible_list_type()
        return self._list_widget_for(lt).current_perfume() if lt is not None else None

    def _find_perfume_for_bridge(
        self,
        perfume_id: int,
        profile_id: int,
        parsed: dict,
    ) -> tuple[Perfume | None, int]:
        if perfume_id > 0:
            target_profile = profile_id or self._current_profile.id
            if target_profile is None:
                return None, 0
            return self.db.get_perfume(perfume_id, profile_id=target_profile), int(target_profile)

        active_profile = self._current_profile.id
        if active_profile is None:
            return None, 0
        idx = self._pages.currentIndex()
        if idx == 5:
            search_order: tuple[list[Perfume], ...] = (
                self._active_shop_perfumes(),
                self._shop_cache,
                self._owned_cache,
                self._wishlist_cache,
            )
        elif idx == 2:
            search_order = (self._wishlist_cache, self._owned_cache, self._shop_cache)
        else:
            search_order = (self._owned_cache, self._shop_cache, self._wishlist_cache)

        matched_id = match_perfume_for_bridge(
            str(parsed.get("parfumo_url") or ""),
            selected=self._active_selected_perfume(),
            search_buckets=search_order,
            extract_urls_cb=extract_supported_urls_from_text,
        )
        if matched_id is not None:
            return self.db.get_perfume(matched_id, profile_id=active_profile), int(active_profile)
        return None, int(active_profile)

    def _on_bridge_parfumo_data(self, perfume_id: int, profile_id: int, parsed: dict) -> None:
        if self._logged_out and perfume_id <= 0:
            return
        if profile_id > 0 and not self.db.profile_exists(profile_id):
            return
        fresh, target_profile = self._find_perfume_for_bridge(perfume_id, profile_id, parsed)
        if fresh is None or fresh.id is None:
            if perfume_id == 0:
                self.show_toast(
                    "ℹ Odebrano dane Parfumo, ale nie dopasowano pozycji — zaznacz perfum i użyj Ctrl+Shift+V",
                    duration_ms=4200,
                )
            return

        is_active_profile = target_profile == self._current_profile.id
        if is_active_profile:
            self._flush_detail_for_id(fresh.id)
            reloaded = self.db.get_perfume(fresh.id, profile_id=target_profile)
            if reloaded is None:
                return
            fresh = reloaded

        saved_metrics = 0
        for attr in PARFUMO_METRIC_ATTRS:
            val = parsed.get(attr)
            if val is not None:
                setattr(fresh.metrics, attr, val)
                saved_metrics += 1
        new_url = str(parsed.get("parfumo_url") or "").strip()
        if new_url:
            fresh.parfumo_url = new_url
        if (saved_metrics > 0 or new_url) and "Parfumo" not in fresh.enrichment_sources:
            fresh.enrichment_sources.append("Parfumo")
        if saved_metrics > 0 and fresh.enrichment_status in ("", "pending", "not_found"):
            fresh.enrichment_status = "done"

        self.db.update_perfume(fresh, profile_id=target_profile)
        if is_active_profile:
            self._replace_in_cache(fresh)
            self._sync_single_perfume_in_ui(fresh, external_only=True, sync_parfumo=True)
            self._mark_secondary_tabs_dirty()
            if perfume_id == 0:
                self.show_toast(f"✓ Zapisano oceny Parfumo: {fresh.display_title}")

    def _on_parfumo_sync_progress(self, done: int, total: int, label: str) -> None:
        if self._logged_out or not self.parfumo_bridge.is_sync_active:
            return
        self._progress_card.show()
        self._progress_title.setText(f"⚡ Parfumo ({done}/{total}) {label}")
        self._progress_bar.setMaximum(max(1, total))
        self._progress_bar.setValue(min(done, max(1, total)))

    def _on_parfumo_sync_finished(self, saved: int, total: int, was_stopped: bool) -> None:
        if self.parfumo_bridge.is_sync_active:
            return
        if not self._worker_busy:
            self._progress_card.hide()
        if total <= 0:
            return
        if was_stopped:
            self.show_toast(f"⏹ Zatrzymano Auto-Sync Parfumo (zapisano {saved}/{total})", duration_ms=3800)
        else:
            self.show_toast(f"✓ Zakończono Auto-Sync Parfumo: zapisano {saved}/{total}", duration_ms=4200)

    def _on_cancel_worker_clicked(self) -> None:
        self._batch_ok = 0
        self._batch_fail = 0
        self._worker_busy = False
        self.worker.cancel_pending()
        stopped_parfumo = self.parfumo_bridge.stop_queue(emit_finished=False)
        self._progress_card.hide()
        if stopped_parfumo:
            self.show_toast("Zatrzymano wyszukiwanie i Auto-Sync Parfumo")
        else:
            self.show_toast("Zatrzymano oczekujące wyszukiwanie")

    def _on_worker_cancelled(self, cancelled_ids: list[int]) -> None:
        if not cancelled_ids:
            return
        self.db.reset_stuck_fetching(cancelled_ids, profile_id=self._current_profile.id)
        refreshed: list[Perfume] = []
        for pid in cancelled_ids:
            fresh = self.db.get_perfume(pid, profile_id=self._current_profile.id)
            if fresh is not None:
                self._replace_in_cache(fresh, invalidate_match_index=False)
                refreshed.append(fresh)
        if refreshed:
            self._sync_many_perfumes_in_ui(refreshed, external_only=True)

    def _sync_many_perfumes_in_ui(
        self,
        perfumes: list[Perfume],
        *,
        external_only: bool = False,
        sync_parfumo: bool = False,
    ) -> None:
        """Wsadowo odświeża wiele kart w odpowiednich zakładkach w O(N+K)."""
        by_list: dict[str, list[Perfume]] = {}
        for p in perfumes:
            by_list.setdefault(p.list_type, []).append(p)
        if owned := by_list.get("owned"):
            self._collection_tab.update_perfumes_in_view(
                owned,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )
        if wishlist := by_list.get("wishlist"):
            self._wishlist_tab.update_wishlist_items(
                wishlist,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )
        if shop := by_list.get("shop"):
            self._shop_tab.update_perfumes_in_view(
                shop,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )

    def _sync_single_perfume_in_ui(
        self,
        perfume: Perfume,
        *,
        external_only: bool = False,
        sync_parfumo: bool = False,
    ) -> None:
        if perfume.list_type == "owned":
            self._collection_tab.update_perfume_in_view(
                perfume,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )
        elif perfume.list_type == "wishlist":
            self._wishlist_tab.update_wishlist_item(
                perfume,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )
        else:
            self._shop_tab.update_perfume_in_view(
                perfume,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )

    def _on_worker_started(
        self, _pid: int, name: str, done: int, total: int, generation: int | None = None
    ) -> None:
        if self._logged_out:
            return
        if generation is not None and generation != self.worker.generation:
            return
        self._worker_busy = True
        self._progress_card.show()
        self._current_job_header = f"({done + 1}/{total}) {name}" if total > 1 else name
        self._progress_title.setText(self._current_job_header)
        if total <= 1:
            self._progress_bar.setRange(0, 0)
        else:
            self._progress_bar.setRange(0, total)
            self._progress_bar.setValue(done)

    def _on_worker_progress(self, _pid: int, msg: str, generation: int | None = None) -> None:
        if self._logged_out:
            return
        if generation is not None and generation != self.worker.generation:
            return
        if self._current_job_header:
            self._progress_title.setText(f"{self._current_job_header}\n{msg}")
        else:
            self._progress_title.setText(msg)

    def _on_worker_finished(
        self,
        perfume: Perfume,
        success: bool,
        _summary: str,
        meta: dict | None = None,
    ) -> None:
        if perfume.id is None:
            return
        meta_dict = meta or {}
        job_gen = meta_dict.get("generation")
        if job_gen is not None and int(job_gen) != self.worker.generation:
            return

        job_profile_id = int(meta_dict.get("profile_id") or perfume.profile_id)
        if not self.db.profile_exists(job_profile_id):
            return

        is_active_profile = (not self._logged_out) and (job_profile_id == self._current_profile.id)
        if is_active_profile:
            if success:
                self._batch_ok += 1
            else:
                self._batch_fail += 1
            self._flush_detail_for_id(perfume.id)

        fresh = self.db.get_perfume(perfume.id, profile_id=job_profile_id)
        if fresh is None:
            return

        fetched_sources: set[str] = set(meta_dict.get("fetched_sources") or ())
        manual_source: str | None = meta_dict.get("manual_source")
        initial_urls: dict[str, str] | None = meta_dict.get("initial_urls")
        merged = merge_worker_result(
            perfume,
            fresh,
            fetched_sources=fetched_sources,
            manual_source=manual_source,
            initial_urls=initial_urls,
        )

        if merged.image_local_path:
            PixmapCache.invalidate(merged.image_local_path)

        self.db.update_perfume(merged, profile_id=job_profile_id)
        if (
            "PerfumeHub" in fetched_sources
            and merged.id is not None
            and merged.metrics.perfumehub_price_pln is not None
            and merged.metrics.perfumehub_price_per_100ml is not None
        ):
            self.db.record_price_snapshot(
                merged.id,
                merged.metrics.perfumehub_price_pln,
                merged.metrics.perfumehub_volume_ml or 0.0,
                merged.metrics.perfumehub_price_per_100ml,
                profile_id=job_profile_id,
            )
        if is_active_profile:
            self._replace_in_cache(merged)
            if merged.list_type == "owned":
                self._shop_tab.invalidate_taste_cache()
            self._sync_single_perfume_in_ui(
                merged,
                external_only=True,
                sync_parfumo=("Parfumo" in fetched_sources),
            )
            self._mark_secondary_tabs_dirty()

    def _on_worker_idle(self) -> None:
        if self.worker.is_busy():
            return
        self._worker_busy = False
        self._current_job_header = ""
        if self._secondary_dirty_timer.isActive():
            self._secondary_dirty_timer.stop()
            self._flush_active_secondary_tab()
        if not self.parfumo_bridge.is_sync_active:
            self._progress_card.hide()
        total = self._batch_ok + self._batch_fail
        ok_cnt = self._batch_ok
        fail_cnt = self._batch_fail
        self._batch_ok = 0
        self._batch_fail = 0
        if total > 0:
            if fail_cnt == 0:
                self.show_toast(f"✓ Pobrano dane dla {ok_cnt}/{total} perfum")
            elif ok_cnt == 0:
                self.show_toast(
                    f"⚠ Nie udało się pobrać danych ({fail_cnt}/{total}) — użyj „Linki / Szukaj”",
                    duration_ms=4200,
                )
            else:
                self.show_toast(
                    f"✓ Zakończono pobieranie: pobrano {ok_cnt}/{total}, nie znaleziono {fail_cnt}",
                    duration_ms=4200,
                )

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._closed:
            super().closeEvent(event)
            return
        self._closed = True
        self._secondary_dirty_timer.stop()
        self._flush_all_detail_panels()
        for panel in self._all_detail_panels():
            panel.stop_timers()
        self._ranking_tab.stop_timers()
        self._discovery_tab.stop_worker(wait_ms=1500)
        self._discovery_tab.close_cache()
        self._stop_reminder_timer()
        if not self._skip_save_state_on_close:
            self._save_window_state()
        for sig, slot in (
            (self.parfumo_bridge.parfumoDataReceived, self._on_bridge_parfumo_data),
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
        QThreadPool.globalInstance().waitForDone(1500)
        self.db.reset_stuck_fetching(all_profiles=True)
        self.db.close()
        super().closeEvent(event)
