"""Zakładka: Lista Życzeń (Chcę Mieć) oraz Filtr Listy ze Sklepu (Usuwanie Duplikatów z Kolekcją)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import filter_perfumes, normalize_search_text, parse_search_query
from src.deduplicator import DeduplicationReport, PerfumeMatchIndex, deduplicate_store_list
from src.enrichment import open_external_url
from src.exporter import save_export
from src.models import (
    ITEM_KINDS,
    VALID_TIERS,
    CleanedPerfumeEntry,
    Perfume,
    Shop,
    UserProfile,
    effective_offer_price_per_100ml,
    effective_pln_price,
)
from src.name_cleaner import clean_perfume_line
from src.pricing import is_perfumehub_deal
from src.ui.batch_action_bar import BatchActionBar
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.filter_options import (
    GENDER_FILTER_OPTIONS,
    SEASON_FILTER_OPTIONS,
    TIME_OF_DAY_FILTER_OPTIONS,
    format_perfumes_for_clipboard,
    populate_combo_options,
    sort_perfumes_by_key,
    sync_dynamic_combo_items,
)
from src.ui.saved_views import format_saved_view_tooltip, move_saved_view
from src.ui.shop_dialogs import SaveToShopTargetDialog
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    DraggablePerfumeList,
    FlowLayout,
    build_fetch_menu,
    clear_layout_widgets,
    copy_text_with_button_feedback,
    escape_qt_mnemonic,
    plain_tooltip,
    set_plain_text_format,
    show_plain_message,
)

SAMPLE_STORE_LIST = """1. Lattafa Asad (2ml) - 12 zł
2. Lattafa Asad Bourbon (2ml) - 14 zł
3. Dior Sauvage EDP 5ml odlewka - 35 zł
4. Lattafa Khamrah Qahwa (5ml) - 18 zł
5. Parfums de Marly Layton (1ml próbka) - 19 zł
6. Asad Lattafa Perfumes 100ml flakon - 99 zł
7. Armaf Club de Nuit Intense Man (5ml) - 15 zł
8. Maison Francis Kurkdjian Grand Soir (1ml) - 24 zł
"""


class WishlistAndDedupeTab(QWidget):
    """Filtr listy ze sklepu (usuwa duplikaty z posiadaną kolekcją) + zapisana Lista Życzeń."""

    addEntriesToWishlist = Signal(list, bool)  # list[CleanedPerfumeEntry], auto_enrich
    addEntriesToOwned = Signal(list, bool)  # list[CleanedPerfumeEntry], auto_enrich
    saveEntriesToShop = Signal(list, bool, bool, object, str)  # entries, replace, auto_enrich, shop_id, new_shop_name
    wishlistOrderChanged = Signal(list)
    wishlistAutoSortRequested = Signal(str)
    wishlistUndoSortRequested = Signal()
    wishlistUserFieldsChanged = Signal(object)
    wishlistRefreshRequested = Signal(object, str)
    wishlistManageLinksRequested = Signal(object)
    wishlistDeleteRequested = Signal(object)
    wishlistMoveToOwned = Signal(object)
    wishlistCopyToTargetRequested = Signal(object, str, object)  # Perfume, target_list, target_shop_id | None
    wishlistContextMenuRequested = Signal(object, object)
    wishlistSimilarClicked = Signal(str)
    enrichAllWishlistRequested = Signal()
    enrichFragranticaRequested = Signal()
    enrichParfumoRequested = Signal()
    enrichPerfumeHubRequested = Signal()
    syncFragranticaRequested = Signal()
    syncParfumoRequested = Signal()
    extractRawLinksRequested = Signal()
    shoppingCartRequested = Signal()
    smartViewsChanged = Signal(list)  # list[dict[str, str]]
    seasonThresholdChanged = Signal(int)  # 40 | 50 | 60
    exportFilteredRequested = Signal(list, str)  # list[Perfume], label
    shareCardFilteredRequested = Signal(list, str)  # list[Perfume], label
    toastRequested = Signal(str)

    def __init__(
        self,
        get_owned_cb: Callable[[], list[Perfume]],
        get_wishlist_cb: Callable[[], list[Perfume]],
        palette: ThemePalette = DARK_PALETTE,
        *,
        get_match_index_cb: Callable[[str], PerfumeMatchIndex] | None = None,
        get_shops_cb: Callable[[], list[Shop]] | None = None,
        get_active_shop_id_cb: Callable[[], int | None] | None = None,
        get_all_shop_cb: Callable[[], list[Perfume]] | None = None,
        haystack_cache: dict[int, str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_owned = get_owned_cb
        self._get_wishlist = get_wishlist_cb
        self._get_match_index = get_match_index_cb
        self._get_shops = get_shops_cb
        self._get_active_shop_id = get_active_shop_id_cb
        self._get_all_shop = get_all_shop_cb
        self._haystack_cache: dict[int, str] = haystack_cache if haystack_cache is not None else {}
        self._palette = palette
        self._report = DeduplicationReport()
        self._dedupe_undo_stack: list[tuple[str, DeduplicationReport, set[str]]] = []
        self._dedupe_has_manual_edits = False
        self._dedupe_added_keys: set[str] = set()
        self._dedupe_syncing_controls = False
        self._all_wishlist: list[Perfume] = []
        self._wl_saved_views: list[dict[str, str]] = []
        self._wl_chip_entries: list[tuple[QPushButton, dict[str, str]]] = []
        self._updating_kept_table = False
        self._taste_scores_cache_key: tuple[int, ...] | None = None
        self._taste_scores_cache: dict[int, float] = {}

        self._wl_search_timer = QTimer(self)
        self._wl_search_timer.setSingleShot(True)
        self._wl_search_timer.setInterval(120)
        self._wl_search_timer.timeout.connect(self._apply_wishlist_filter)

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        hdr_row = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("Chcę Mieć & Filtr Duplikatów ze Sklepu")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Wklej ofertę sklepu, listę odlewek albo listę chciejstw — program oczyści nazwy i automatycznie "
            "usunie perfumy, które już masz w swojej kolekcji (chroniąc różne flankery, np. Asad vs Asad Bourbon)."
        )
        subtitle.setProperty("muted", True)
        subtitle.setWordWrap(True)
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        hdr_row.addLayout(title_box, 1)
        root.addLayout(hdr_row)

        self._subtabs = QTabWidget()
        self._subtabs.addTab(self._build_dedupe_page(), "🧹 Filtr listy ze sklepu (Usuń co już mam)")
        self._subtabs.addTab(self._build_wishlist_page(), "⭐ Moja Lista Życzeń (0)")
        root.addWidget(self._subtabs, 1)

        self._update_clean_buttons()

    def _build_dedupe_page(self) -> QWidget:
        dedupe_page = QWidget()
        dl = QVBoxLayout(dedupe_page)
        dl.setContentsMargins(12, 12, 12, 12)
        dl.setSpacing(10)

        self.dedupe_splitter = QSplitter(Qt.Orientation.Horizontal)

        left_frame = QFrame()
        left_frame.setProperty("card", "subtle")
        lf = QVBoxLayout(left_frame)
        lf.setContentsMargins(12, 12, 12, 12)
        lf.setSpacing(8)

        lt = QHBoxLayout()
        l_hdr = QLabel("1. Wklej listę ze sklepu / chciejstw")
        l_hdr.setProperty("cardHeader", True)
        btn_paste = QPushButton("📋 Wklej")
        btn_paste.setToolTip("Wkleja listę ze schowka systemowego i od razu uruchamia analizę duplikatów")
        btn_paste.clicked.connect(self._paste_store_input)
        btn_load_file = QPushButton("📂 Plik .txt")
        btn_load_file.setToolTip("Wczytuje listę sklepową z pliku tekstowego (.txt / .csv)")
        btn_load_file.clicked.connect(self._load_store_file)
        btn_sample = QPushButton("Przykład sklepu")
        btn_sample.clicked.connect(self._insert_sample)
        btn_clear = QPushButton("Wyczyść")
        btn_clear.clicked.connect(self._clear_store_input)
        lt.addWidget(l_hdr)
        lt.addStretch()
        lt.addWidget(btn_paste)
        lt.addWidget(btn_load_file)
        lt.addWidget(btn_sample)
        lt.addWidget(btn_clear)
        lf.addLayout(lt)

        self._store_input = QPlainTextEdit()
        self._store_input.setPlaceholderText(
            "Wklej tutaj listę ze sklepu, OLX, grupy odlewkowej lub listę perfum, których nie masz...\n\n"
            "Np.:\n"
            "1. Lattafa Asad (2ml) - 12 zł\n"
            "2. Lattafa Asad Bourbon (2ml) - 14 zł\n"
            "3. Parfums de Marly Layton 1ml"
        )
        lf.addWidget(self._store_input, 1)

        mode_row = QHBoxLayout()
        m_lbl = QLabel("Tryb dopasowania:")
        m_lbl.setProperty("muted", True)
        self._mode_combo = QComboBox()
        self._mode_combo.addItem("Inteligentny — wykrywa literówki, chroni flankery (Zalecany)", "smart")
        self._mode_combo.addItem("Ścisły — tylko dokładne nazwy po oczyszczeniu", "strict")
        self._mode_combo.addItem("Agresywny — usuwa też zbliżone warianty/koncentracje", "aggressive")
        self._mode_combo.currentIndexChanged.connect(self._rerun_dedupe_if_has_input)
        mode_row.addWidget(m_lbl)
        mode_row.addWidget(self._mode_combo, 1)
        lf.addLayout(mode_row)

        self._chk_rm_owned = QCheckBox("Usuwaj duplikaty z mojej Kolekcji")
        self._chk_rm_owned.setChecked(True)
        self._chk_rm_owned.toggled.connect(self._rerun_dedupe_if_has_input)
        self._chk_rm_wishlist = QCheckBox("Usuń też perfumy już zapisane na mojej Liście Życzeń")
        self._chk_rm_wishlist.setChecked(True)
        self._chk_rm_wishlist.toggled.connect(self._rerun_dedupe_if_has_input)
        self._chk_rm_internal = QCheckBox("Usuń powtórzenia wewnątrz samej listy sklepowej (np. 2ml i 100ml)")
        self._chk_rm_internal.setChecked(True)
        self._chk_rm_internal.toggled.connect(self._rerun_dedupe_if_has_input)
        lf.addWidget(self._chk_rm_owned)
        lf.addWidget(self._chk_rm_wishlist)
        lf.addWidget(self._chk_rm_internal)

        btn_run = QPushButton("🧹 Analizuj i usuń duplikaty z tym co mam")
        btn_run.setProperty("variant", "primary")
        btn_run.setMinimumHeight(38)
        btn_run.clicked.connect(self.run_deduplication)
        lf.addWidget(btn_run)

        self.dedupe_splitter.addWidget(left_frame)

        self.right_splitter = QSplitter(Qt.Orientation.Vertical)

        kept_card = QFrame()
        kept_card.setProperty("card", "subtle")
        kl = QVBoxLayout(kept_card)
        kl.setContentsMargins(12, 12, 12, 12)
        kl.setSpacing(8)

        kt = QHBoxLayout()
        self._kept_hdr = set_plain_text_format(QLabel("2. Czysta lista — NIE masz tych perfum (0)"))
        self._kept_hdr.setProperty("tone", "success")
        self._kept_hdr.setStyleSheet("font-size: 12px; font-weight: 700; text-transform: uppercase;")
        self._kept_search = QLineEdit()
        self._kept_search.setClearButtonEnabled(True)
        self._kept_search.setPlaceholderText("🔎 Filtruj czystą listę...")
        self._kept_search.setMaximumWidth(220)
        self._kept_search.textChanged.connect(self._apply_kept_table_filter)
        kt.addWidget(self._kept_hdr)
        kt.addStretch()
        kt.addWidget(self._kept_search)
        kl.addLayout(kt)

        self._kept_table = QTableWidget(0, 7)
        self._kept_table.setHorizontalHeaderLabels(
            ["Czysta nazwa", "Pojemność", "Forma", "Cena", "zł/100ml", "Oryginał ze sklepu", "W sklepach"]
        )
        self._kept_table.setAlternatingRowColors(True)
        self._kept_table.verticalHeader().setVisible(False)
        kh = self._kept_table.horizontalHeader()
        kh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        kh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        kh.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        if self._get_all_shop is None:
            self._kept_table.setColumnHidden(6, True)
        self._kept_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._kept_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._kept_table.setSortingEnabled(False)
        kh.setSortIndicatorShown(True)
        kh.sectionClicked.connect(self._on_kept_header_clicked)
        self._kept_table.itemChanged.connect(self._on_kept_item_changed)
        self._kept_table.itemSelectionChanged.connect(self._update_clean_buttons)
        from src.ui.bulk_import_tab import _ItemKindDelegate  # noqa: PLC0415

        self._kept_table.setItemDelegateForColumn(2, _ItemKindDelegate(self._kept_table))
        QShortcut(
            QKeySequence("Delete"),
            self._kept_table,
            activated=self._remove_selected_kept_rows,
            context=Qt.ShortcutContext.WidgetShortcut,
        )
        kl.addWidget(self._kept_table, 1)

        kept_actions_1 = QHBoxLayout()
        kept_actions_1.setSpacing(8)
        self._btn_copy_clean = QPushButton("📋 Kopiuj czyste nazwy")
        self._btn_copy_clean.clicked.connect(self._copy_kept_names)
        self._btn_export_clean = QPushButton("💾 Eksportuj czystą listę...")
        self._btn_export_clean.clicked.connect(self._export_kept_list)
        self._btn_remove_kept = QPushButton("🗑 Usuń zaznaczone")
        self._btn_remove_kept.setToolTip("Usuwa zaznaczone wiersze z czystej listy roboczej [Delete]")
        self._btn_remove_kept.clicked.connect(self._remove_selected_kept_rows)
        self._btn_dedupe_undo = QPushButton("↩ Cofnij")
        self._btn_dedupe_undo.setToolTip("Przywraca poprzedni stan czystej listy roboczej [Ctrl+Z]")
        self._btn_dedupe_undo.clicked.connect(self._undo_dedupe_change)
        self._btn_dedupe_undo.hide()
        kept_actions_1.addWidget(self._btn_copy_clean)
        kept_actions_1.addWidget(self._btn_export_clean)
        kept_actions_1.addWidget(self._btn_remove_kept)
        kept_actions_1.addWidget(self._btn_dedupe_undo)
        kept_actions_1.addStretch()
        kl.addLayout(kept_actions_1)

        kept_actions_2 = QHBoxLayout()
        kept_actions_2.setSpacing(10)
        self._chk_enrich_wl = QCheckBox("Pobierz dane z sieci (Fragrantica / Parfumo / PerfumeHub)")
        self._chk_enrich_wl.setChecked(True)
        self._btn_save_shop = QPushButton("🛒 Zapisz do sklepu...")
        self._btn_save_shop.setToolTip("Wybierz istniejący sklep lub utwórz nowy (np. dv44) dla tej oczyszczonej listy")
        self._btn_save_shop.clicked.connect(self._save_kept_to_shop)
        self._btn_add_owned = QPushButton("🏆 Dodaj do Kolekcji")
        self._btn_add_owned.setToolTip("Dodaje pozycje z czystej listy bezpośrednio do Mojej Kolekcji")
        self._btn_add_owned.clicked.connect(self._add_kept_to_owned)
        self._btn_add_wl = QPushButton("⭐ Dodaj do Listy Życzeń")
        self._btn_add_wl.setProperty("variant", "primary")
        self._btn_add_wl.clicked.connect(self._add_kept_to_wishlist)
        kept_actions_2.addWidget(self._chk_enrich_wl)
        kept_actions_2.addStretch()
        kept_actions_2.addWidget(self._btn_save_shop)
        kept_actions_2.addWidget(self._btn_add_owned)
        kept_actions_2.addWidget(self._btn_add_wl)
        kl.addLayout(kept_actions_2)

        self.right_splitter.addWidget(kept_card)

        rem_card = QFrame()
        rem_card.setProperty("card", "subtle")
        rml = QVBoxLayout(rem_card)
        rml.setContentsMargins(12, 12, 12, 12)
        rml.setSpacing(8)

        rt = QHBoxLayout()
        self._removed_hdr = set_plain_text_format(QLabel("3. Usunięte duplikaty — już masz lub powtórzone (0)"))
        self._removed_hdr.setProperty("tone", "danger")
        self._removed_hdr.setStyleSheet("font-size: 12px; font-weight: 700; text-transform: uppercase;")
        self._removed_search = QLineEdit()
        self._removed_search.setClearButtonEnabled(True)
        self._removed_search.setMaximumWidth(170)
        self._removed_search.setPlaceholderText("🔎 Filtruj...")
        self._removed_search.textChanged.connect(self._apply_removed_table_filter)
        self._removed_source_combo = QComboBox()
        self._removed_source_combo.addItem("Źródło: wszystkie", "")
        self._removed_source_combo.addItem("Kolekcja", "collection")
        self._removed_source_combo.addItem("Lista Życzeń", "wishlist")
        self._removed_source_combo.addItem("Wewnątrz listy", "internal")
        self._removed_source_combo.currentIndexChanged.connect(self._apply_removed_table_filter)
        self._btn_removed_clear = QPushButton("✕ Wyczyść")
        self._btn_removed_clear.setToolTip("Resetuje wyszukiwarkę i filtr źródła w tabeli usuniętych duplikatów")
        self._btn_removed_clear.clicked.connect(self._clear_removed_filters)
        self._btn_removed_clear.hide()
        self._btn_restore = QPushButton("↩ Przywróć zaznaczone")
        self._btn_restore.setToolTip("Przenosi zaznaczone wiersze (możesz zaznaczyć wiele z Ctrl/Shift) na czystą listę")
        self._btn_restore.clicked.connect(self._restore_selected_removed)
        rt.addWidget(self._removed_hdr)
        rt.addStretch()
        rt.addWidget(self._removed_search)
        rt.addWidget(self._removed_source_combo)
        rt.addWidget(self._btn_removed_clear)
        rt.addWidget(self._btn_restore)
        rml.addLayout(rt)

        self._removed_table = QTableWidget(0, 4)
        self._removed_table.setHorizontalHeaderLabels(["Ze sklepu (oczyszczone)", "Dopasowano do", "Powód usunięcia", "Pewność"])
        self._removed_table.setAlternatingRowColors(True)
        self._removed_table.verticalHeader().setVisible(False)
        self._removed_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._removed_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._removed_table.doubleClicked.connect(lambda _idx: self._restore_selected_removed())
        rh = self._removed_table.horizontalHeader()
        rh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        rh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        rh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        rh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        rh.setSectionsClickable(True)
        rh.sectionClicked.connect(self._on_removed_header_clicked)
        self._removed_sort_asc: dict[int, bool] = {}
        rml.addWidget(self._removed_table, 1)

        self.right_splitter.addWidget(rem_card)
        self.right_splitter.setSizes([340, 210])

        self.dedupe_splitter.addWidget(self.right_splitter)
        self.dedupe_splitter.setSizes([390, 680])
        dl.addWidget(self.dedupe_splitter, 1)
        return dedupe_page

    def _build_wishlist_page(self) -> QWidget:
        wl_page = QWidget()
        wll = QVBoxLayout(wl_page)
        wll.setContentsMargins(12, 12, 12, 12)
        wll.setSpacing(10)

        # Szybkie dodawanie na Listę Życzeń + wyszukiwanie brakujących
        wl_add_row = QHBoxLayout()
        wl_add_row.setSpacing(8)
        self._wl_quick_add = QLineEdit()
        self._wl_quick_add.setPlaceholderText("＋ Szybko dodaj perfum na Listę Życzeń (np. „PDM Layton (2ml)”) i Enter...")
        self._wl_quick_add.returnPressed.connect(self._on_wl_quick_add)
        btn_wl_add = QPushButton("＋ Dodaj do Życzeń")
        btn_wl_add.setProperty("variant", "primary")
        btn_wl_add.clicked.connect(self._on_wl_quick_add)
        self._btn_wl_cart = QPushButton("🛒 Koszyk")
        self._btn_wl_cart.setToolTip("Otwiera budżetowy planer zakupów dla Listy Życzeń i Sklepów")
        self._btn_wl_cart.clicked.connect(self.shoppingCartRequested.emit)
        self._btn_wl_enrich_all = QPushButton("🔍 Pobierz dane")
        self._btn_wl_enrich_all.setToolTip(
            "Automatyczne pobieranie brakujących danych (Fragrantica + Parfumo + PerfumeHub) oraz Auto-sync Parfumo"
        )
        self._btn_wl_enrich_all.setMenu(
            build_fetch_menu(
                self._btn_wl_enrich_all,
                on_missing=self.enrichAllWishlistRequested.emit,
                on_fragrantica=self.enrichFragranticaRequested.emit,
                on_parfumo=self.enrichParfumoRequested.emit,
                on_perfumehub=self.enrichPerfumeHubRequested.emit,
                on_fragrantica_autosync=self.syncFragranticaRequested.emit,
                on_parfumo_autosync=self.syncParfumoRequested.emit,
                on_extract_raw_links=self.extractRawLinksRequested.emit,
            )
        )
        wl_add_row.addWidget(self._wl_quick_add, 1)
        wl_add_row.addWidget(btn_wl_add)
        wl_add_row.addWidget(self._btn_wl_cart)
        wl_add_row.addWidget(self._btn_wl_enrich_all)
        wll.addLayout(wl_add_row)

        # Wyszukiwarka Listy Życzeń + przyciski przesuwania priorytetu
        wl_filter_row = QHBoxLayout()
        wl_filter_row.setSpacing(8)
        self._wl_search_edit = QLineEdit()
        self._wl_search_edit.setPlaceholderText(
            "🔎 Szukaj na Liście Życzeń (możesz wykluczać przez -, np. „wanilia -oud”)..."
        )
        self._wl_search_edit.setClearButtonEnabled(True)
        self._wl_search_edit.textChanged.connect(self._wl_search_timer.start)

        self._btn_wl_up = QPushButton("↑")
        self._btn_wl_up.setProperty("variant", "icon")
        self._btn_wl_up.setToolTip("Przesuń wyżej na Liście Życzeń [Alt+↑]")
        self._btn_wl_up.setFixedWidth(36)
        self._btn_wl_up.clicked.connect(lambda: self.wishlist_list.move_selected(-1))

        self._btn_wl_down = QPushButton("↓")
        self._btn_wl_down.setProperty("variant", "icon")
        self._btn_wl_down.setToolTip("Przesuń niżej na Liście Życzeń [Alt+↓]")
        self._btn_wl_down.setFixedWidth(36)
        self._btn_wl_down.clicked.connect(lambda: self.wishlist_list.move_selected(1))

        self._btn_wl_top = QPushButton("#1")
        self._btn_wl_top.setProperty("variant", "icon")
        self._btn_wl_top.setToolTip("Przenieś na 1. miejsce priorytetu")
        self._btn_wl_top.setFixedWidth(40)
        self._btn_wl_top.clicked.connect(lambda: self.wishlist_list.move_selected_to(0))

        self._wl_sort_combo = QComboBox()
        self._wl_sort_combo.addItem("Sortuj listę...", "")
        self._wl_sort_combo.addItem("Inteligentnie (Fragr. + Parfumo + trwałość)", "smart")
        self._wl_sort_combo.addItem("Wg rankingu Areny Testów", "arena")
        self._wl_sort_combo.addItem("Wg mojej oceny (malejąco)", "user_rating")
        self._wl_sort_combo.addItem("Wg mojej oceny (rosnąco)", "user_rating_asc")
        self._wl_sort_combo.addItem("Wg Tieru (S→D)", "tier")
        self._wl_sort_combo.addItem("Wg oceny Fragrantica", "fragrantica")
        self._wl_sort_combo.addItem("Wg liczby głosów Fragrantica", "fragrantica_votes")
        self._wl_sort_combo.addItem("Wg oceny Parfumo", "parfumo")
        self._wl_sort_combo.addItem("Wg relacji jakość/cena (Parfumo)", "parfumo_value")
        self._wl_sort_combo.addItem("Wg trwałości (Parfumo / Fragr.)", "longevity")
        self._wl_sort_combo.addItem("Wg projekcji (sillage)", "sillage")
        self._wl_sort_combo.addItem("Wg ceny całkowitej (rosnąco)", "price_asc")
        self._wl_sort_combo.addItem("Wg ceny całkowitej (malejąco)", "price_desc")
        self._wl_sort_combo.addItem("Wg ceny za 100 ml (rosnąco)", "price_100_asc")
        self._wl_sort_combo.addItem("Wg ceny za 100 ml (malejąco)", "price_100_desc")
        self._wl_sort_combo.addItem("Wg roku premiery (najnowsze)", "release_year")
        self._wl_sort_combo.addItem("Wg daty dodania (najnowsze)", "created_at")
        self._wl_sort_combo.addItem("Wg dopasowania do gustu (Kolekcja)", "taste_match")
        self._wl_sort_combo.addItem("Alfabetycznie A→Z", "alpha")
        self._wl_sort_combo.currentIndexChanged.connect(self._on_wl_sort_selected)
        self._wl_view_sort_key: str = ""
        self._wl_was_filtered: bool = False

        self.btn_wl_undo_sort = QPushButton("↩ Cofnij sortowanie")
        self.btn_wl_undo_sort.setToolTip(
            "Przywraca kolejność Listy Życzeń sprzed ostatniego auto-sortowania [Ctrl+Z]"
        )
        self.btn_wl_undo_sort.clicked.connect(self.wishlistUndoSortRequested.emit)
        self.btn_wl_undo_sort.hide()

        wl_filter_row.addWidget(self._wl_search_edit, 1)
        wl_filter_row.addWidget(self._btn_wl_up)
        wl_filter_row.addWidget(self._btn_wl_down)
        wl_filter_row.addWidget(self._btn_wl_top)
        wl_filter_row.addWidget(self._wl_sort_combo)
        wl_filter_row.addWidget(self.btn_wl_undo_sort)
        wll.addLayout(wl_filter_row)

        wl_adv_host = QWidget()
        wl_adv_host.setObjectName("WlAdvHost")
        wl_adv_host.setStyleSheet("#WlAdvHost { background: transparent; }")
        wl_adv_row = FlowLayout(wl_adv_host, margin=0, h_spacing=8, v_spacing=6)
        self._wl_tier_filter = QComboBox()
        self._wl_tier_filter.addItem("Tier: wszystkie", "")
        for t in VALID_TIERS:
            if t:
                self._wl_tier_filter.addItem(f"Tier {t}", t)
        self._wl_tier_filter.addItem("Bez Tieru", "__none__")
        self._wl_tier_filter.currentIndexChanged.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))
        self._wl_season_filter = populate_combo_options(
            QComboBox(), SEASON_FILTER_OPTIONS, all_label="Pora roku: wszystkie"
        )
        self._wl_season_filter.currentIndexChanged.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))
        self._wl_time_filter = populate_combo_options(
            QComboBox(), TIME_OF_DAY_FILTER_OPTIONS, all_label="Pora dnia: wszystkie"
        )
        self._wl_time_filter.currentIndexChanged.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))
        self._wl_season_threshold_combo = QComboBox()
        self._wl_season_threshold_combo.addItem("Próg sez.: ≥60%", 60)
        self._wl_season_threshold_combo.addItem("Próg sez.: ≥50%", 50)
        self._wl_season_threshold_combo.addItem("Próg sez.: ≥40%", 40)
        self._wl_season_threshold_combo.setToolTip(
            "Minimalny % głosów dla filtru Pory roku i Pory dnia (niższy próg uwzględnia zapachy uniwersalne)"
        )
        self._wl_season_threshold_combo.currentIndexChanged.connect(self._on_wl_season_threshold_changed)
        self._wl_gender_filter = populate_combo_options(
            QComboBox(), GENDER_FILTER_OPTIONS, all_label="Płeć: wszystkie"
        )
        self._wl_gender_filter.currentIndexChanged.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))
        self._wl_kind_filter = QComboBox()
        self._wl_kind_filter.addItem("Forma: wszystkie", "")
        for k in ITEM_KINDS:
            if k:
                self._wl_kind_filter.addItem(k, k)
        self._wl_kind_filter.currentIndexChanged.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))
        self._wl_status_filter = QComboBox()
        self._wl_status_filter.addItem("Status: wszystkie", "")
        self._wl_status_filter.addItem("🔥 Okazje tańsze niż PerfumeHub", "deals_ph")
        self._wl_status_filter.addItem("Brak linku / niepobrane", "missing")
        self._wl_status_filter.addItem("Brak danych Parfumo", "missing_parfumo")
        self._wl_status_filter.addItem("Brak danych Fragrantica", "missing_fragrantica")
        self._wl_status_filter.addItem("Z moimi notatkami", "with_notes")
        self._wl_status_filter.addItem("⭐ Bez oceny", "unrated")
        self._wl_status_filter.addItem("★ Ocenione", "rated")
        self._wl_status_filter.addItem("🧪 Tylko odlewki i próbki", "samples_decants")
        self._wl_status_filter.addItem("💰 Z ceną za 100 ml", "has_price100")
        self._wl_status_filter.addItem("🏷 Bez ceny", "no_price")
        self._wl_status_filter.addItem("🖼 Brak zdjęcia", "no_image")
        self._wl_status_filter.addItem("⚔ Przetestowane w Arenie", "in_arena")
        self._wl_status_filter.addItem("⚔ Jeszcze nie w Arenie", "not_in_arena")
        self._wl_status_filter.currentIndexChanged.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))
        self._wl_tag_filter = QComboBox()
        self._wl_tag_filter.addItem("Tag: wszystkie", "")
        self._wl_tag_filter.currentIndexChanged.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))
        self._wl_max_p100_spin = QDoubleSpinBox()
        self._wl_max_p100_spin.setRange(0.0, 10_000.0)
        self._wl_max_p100_spin.setSingleStep(50.0)
        self._wl_max_p100_spin.setDecimals(0)
        self._wl_max_p100_spin.setPrefix("≤ ")
        self._wl_max_p100_spin.setSuffix(" zł/100ml")
        self._wl_max_p100_spin.setSpecialValueText("zł/100ml: bez limitu")
        self._wl_max_p100_spin.setToolTip("Pokazuje wyłącznie pozycje z wyliczoną ceną ≤ podanego limitu za 100 ml")
        self._wl_max_p100_spin.valueChanged.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))

        self._wl_max_price_spin = QDoubleSpinBox()
        self._wl_max_price_spin.setRange(0.0, 20_000.0)
        self._wl_max_price_spin.setSingleStep(50.0)
        self._wl_max_price_spin.setDecimals(0)
        self._wl_max_price_spin.setPrefix("≤ ")
        self._wl_max_price_spin.setSuffix(" zł")
        self._wl_max_price_spin.setSpecialValueText("Cena: bez limitu")
        self._wl_max_price_spin.setToolTip("Pokazuje wyłącznie pozycje z ceną całkowitą ≤ podanej kwoty (zł)")
        self._wl_max_price_spin.valueChanged.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))

        self._btn_wl_copy_filtered = QPushButton("📋 Kopiuj widoczne ▾")
        self._btn_wl_copy_filtered.setToolTip("Kopiuje aktualnie widoczne (przefiltrowane) pozycje Listy Życzeń")
        self._btn_wl_copy_filtered.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        wl_copy_menu = QMenu(self._btn_wl_copy_filtered)
        wl_copy_menu.addAction("Czyste nazwy", lambda: self._copy_filtered_wishlist("plain"))
        wl_copy_menu.addAction("Nazwy + poj. + cena", lambda: self._copy_filtered_wishlist("details"))
        wl_copy_menu.addAction("Z linkami Fragrantica", lambda: self._copy_filtered_wishlist("links"))
        wl_copy_menu.addSeparator()
        wl_copy_menu.addAction("📤 Otwórz widoczne w Eksporcie (CSV / XLSX / MD)...", self._emit_wl_export_filtered)
        wl_copy_menu.addAction("🖼️ Generuj Kartę PNG z widocznych...", self._emit_wl_share_card_filtered)
        self._btn_wl_copy_filtered.setMenu(wl_copy_menu)

        self._btn_wl_select_visible = QPushButton("☑ Zaznacz widoczne")
        self._btn_wl_select_visible.setToolTip("Zaznacza wszystkie aktualnie widoczne pozycje")
        self._btn_wl_select_visible.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_wl_select_visible.hide()

        self._btn_wl_refresh_filter = QPushButton("↻ Odśwież filtr")
        self._btn_wl_refresh_filter.setProperty("variant", "chip")
        self._btn_wl_refresh_filter.setToolTip("Przelicza aktywny filtr po ostatniej edycji pozycji")
        self._btn_wl_refresh_filter.clicked.connect(lambda: self._apply_wishlist_filter(emit_if_same_id=False))
        self._btn_wl_refresh_filter.hide()

        self._btn_wl_clear_filters = QPushButton("✕ Wyczyść")
        self._btn_wl_clear_filters.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_wl_clear_filters.clicked.connect(self.clear_wishlist_filters)
        self._btn_wl_clear_filters.hide()
        wl_adv_row.addWidget(self._wl_tier_filter)
        wl_adv_row.addWidget(self._wl_season_filter)
        wl_adv_row.addWidget(self._wl_time_filter)
        wl_adv_row.addWidget(self._wl_season_threshold_combo)
        wl_adv_row.addWidget(self._wl_gender_filter)
        wl_adv_row.addWidget(self._wl_kind_filter)
        wl_adv_row.addWidget(self._wl_status_filter)
        wl_adv_row.addWidget(self._wl_tag_filter)
        wl_adv_row.addWidget(self._wl_max_p100_spin)
        wl_adv_row.addWidget(self._wl_max_price_spin)
        wl_adv_row.addWidget(self._btn_wl_copy_filtered)
        wl_adv_row.addWidget(self._btn_wl_select_visible)
        wl_adv_row.addWidget(self._btn_wl_refresh_filter)
        wl_adv_row.addWidget(self._btn_wl_clear_filters)
        wll.addWidget(wl_adv_host)

        self._wl_smart_row = FlowLayout(h_spacing=6, v_spacing=5)
        wll.addLayout(self._wl_smart_row)
        self._rebuild_wl_smart_chips()

        self._wl_hint = set_plain_text_format(
            QLabel(
                "💡 Przeciągaj perfumy jak klocki, użyj Ctrl/Shift do edycji zbiorczej. Kliknij „Mam! Do Kolekcji”, gdy kupisz zapach."
            )
        )
        self._wl_hint.setProperty("muted", True)
        self._wl_hint.setWordWrap(True)
        self._wl_hint.setStyleSheet("font-size: 11px; background: transparent;")
        wll.addWidget(self._wl_hint)

        self.batch_bar = BatchActionBar(list_type="wishlist", parent=self)
        wll.addWidget(self.batch_bar)

        self.wl_split = QSplitter(Qt.Orientation.Horizontal)
        self.wishlist_list = DraggablePerfumeList(palette=self._palette)
        self.wishlist_list.orderChanged.connect(self.wishlistOrderChanged.emit)
        self.wishlist_list.perfumeSelected.connect(self._on_wl_selected)
        self.wishlist_list.perfumeDoubleClicked.connect(self._on_wl_double_clicked)
        self.wishlist_list.contextMenuRequested.connect(self.wishlistContextMenuRequested.emit)
        self.wishlist_list.selectionCountChanged.connect(self._on_wl_selection_count_changed)
        self._btn_wl_select_visible.clicked.connect(self.wishlist_list.selectAll)
        self.batch_bar.clearSelectionRequested.connect(self.wishlist_list.clear_multi_selection)

        self.wishlist_detail = PerfumeDetailPanel(palette=self._palette)
        self.wishlist_detail.userFieldsChanged.connect(self.wishlistUserFieldsChanged.emit)
        self.wishlist_detail.refreshRequested.connect(self.wishlistRefreshRequested.emit)
        self.wishlist_detail.manageLinksRequested.connect(self.wishlistManageLinksRequested.emit)
        self.wishlist_detail.deleteRequested.connect(self.wishlistDeleteRequested.emit)
        self.wishlist_detail.moveListRequested.connect(self.wishlistMoveToOwned.emit)
        self.wishlist_detail.copyToTargetRequested.connect(self.wishlistCopyToTargetRequested.emit)
        self.wishlist_detail.similarPerfumeClicked.connect(self.wishlistSimilarClicked.emit)

        self.wl_split.addWidget(self.wishlist_list)
        self.wl_split.addWidget(self.wishlist_detail)
        self.wl_split.setSizes([470, 560])
        wll.addWidget(self.wl_split, 1)
        return wl_page

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.wishlist_list.set_palette_theme(palette)
        self.wishlist_detail.set_palette_theme(palette)
        # Przemaluj wyłącznie kolory w tabeli duplikatów bez przebudowywania tabeli i utraty edycji
        for row, match in enumerate(self._report.removed):
            cell = self._removed_table.item(row, 2)
            if cell is not None:
                color = QColor(palette.danger) if match.match_source == "collection" else QColor(palette.warning)
                cell.setForeground(color)

    def set_other_profiles(self, profiles: list[UserProfile]) -> None:
        self.batch_bar.set_other_profiles(profiles)
        self.wishlist_detail.set_other_profiles(profiles)

    def set_available_shops(self, shops: list[Shop]) -> None:
        self.wishlist_detail.set_available_shops(shops)
        self.batch_bar.set_available_shops(shops)

    def reset_for_profile_switch(self) -> None:
        """Czyści filtry, szybkie dodawanie i raport deduplikacji przy zmianie profilu."""
        self._wl_search_timer.stop()
        self._wl_search_edit.blockSignals(True)
        self._wl_search_edit.clear()
        self._wl_search_edit.blockSignals(False)
        self._wl_quick_add.clear()
        if hasattr(self, "_kept_search"):
            self._kept_search.blockSignals(True)
            self._kept_search.clear()
            self._kept_search.blockSignals(False)
        self._store_input.clear()
        if hasattr(self, "_removed_search"):
            self._removed_search.blockSignals(True)
            self._removed_search.clear()
            self._removed_search.blockSignals(False)
        if hasattr(self, "_removed_source_combo"):
            self._removed_source_combo.blockSignals(True)
            self._removed_source_combo.setCurrentIndex(0)
            self._removed_source_combo.blockSignals(False)
        self._dedupe_syncing_controls = True
        try:
            self._mode_combo.setCurrentIndex(0)
            self._chk_rm_owned.setChecked(True)
            self._chk_rm_wishlist.setChecked(True)
            self._chk_rm_internal.setChecked(True)
            self._chk_enrich_wl.setChecked(True)
        finally:
            self._dedupe_syncing_controls = False
        self._kept_sort_p100_asc = True
        self._kept_table.horizontalHeader().setSortIndicator(4, Qt.SortOrder.AscendingOrder)
        self._kept_table.horizontalHeader().setSortIndicatorShown(False)
        self._subtabs.setCurrentIndex(0)
        self._dedupe_undo_stack.clear()
        self._dedupe_has_manual_edits = False
        self._dedupe_added_keys.clear()
        if hasattr(self, "_btn_dedupe_undo"):
            self._btn_dedupe_undo.hide()
        self._taste_scores_cache_key = None
        self._taste_scores_cache = {}
        self._all_wishlist = []
        self._report = DeduplicationReport()
        self.clear_wishlist_filters()
        self._render_report()
        self._subtabs.setTabText(1, "⭐ Moja Lista Życzeń (0)")

    def show_wishlist_subtab(self) -> None:
        self._subtabs.setCurrentIndex(1)

    def is_wishlist_subtab_active(self) -> bool:
        return self._subtabs.currentIndex() == 1

    def focus_wishlist_search(self) -> None:
        self._subtabs.setCurrentIndex(1)
        self._wl_search_edit.setFocus()
        self._wl_search_edit.selectAll()

    def focus_dedupe_search(self) -> None:
        if hasattr(self, "_kept_search"):
            self._kept_search.setFocus()
            self._kept_search.selectAll()

    def focus_quick_add(self) -> None:
        self._subtabs.setCurrentIndex(1)
        self._wl_quick_add.setFocus()
        self._wl_quick_add.selectAll()

    def _on_wl_selection_count_changed(self, count: int) -> None:
        tags = [t for p in self.wishlist_list.selected_perfumes() for t in (p.user_tags or [])]
        self.batch_bar.set_selected_tags(tags)
        self.batch_bar.set_selection_count(count)

    def _copy_filtered_wishlist(self, mode: str) -> None:
        items = list(getattr(self, "_wl_last_shown", self._all_wishlist))
        if not items:
            return
        copy_text_with_button_feedback(
            self._btn_wl_copy_filtered,
            format_perfumes_for_clipboard(items, mode),
            feedback_text="✓ Skopiowano",
            reset_text="📋 Kopiuj widoczne ▾",
        )

    def _wl_has_active_filters(self) -> bool:
        return any(
            (
                self._wl_search_edit.text().strip(),
                str(self._wl_tier_filter.currentData() or ""),
                str(self._wl_season_filter.currentData() or ""),
                str(self._wl_time_filter.currentData() or ""),
                str(self._wl_gender_filter.currentData() or ""),
                str(self._wl_kind_filter.currentData() or ""),
                str(self._wl_status_filter.currentData() or ""),
                str(self._wl_tag_filter.currentData() or ""),
                hasattr(self, "_wl_max_p100_spin") and self._wl_max_p100_spin.value() > 0,
                hasattr(self, "_wl_max_price_spin") and self._wl_max_price_spin.value() > 0,
            )
        )

    def clear_wishlist_filters(self) -> None:
        self._wl_search_timer.stop()
        self._wl_search_edit.blockSignals(True)
        self._wl_search_edit.clear()
        self._wl_search_edit.blockSignals(False)
        for combo in (
            self._wl_tier_filter,
            self._wl_season_filter,
            self._wl_time_filter,
            self._wl_gender_filter,
            self._wl_kind_filter,
            self._wl_status_filter,
            self._wl_tag_filter,
        ):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        if hasattr(self, "_wl_max_p100_spin"):
            self._wl_max_p100_spin.blockSignals(True)
            self._wl_max_p100_spin.setValue(0.0)
            self._wl_max_p100_spin.blockSignals(False)
        if hasattr(self, "_wl_max_price_spin"):
            self._wl_max_price_spin.blockSignals(True)
            self._wl_max_price_spin.setValue(0.0)
            self._wl_max_price_spin.blockSignals(False)
        self._wl_view_sort_key = ""
        self._wl_sort_combo.blockSignals(True)
        self._wl_sort_combo.setCurrentIndex(0)
        self._wl_sort_combo.blockSignals(False)
        self._apply_wishlist_filter(emit_if_same_id=False)

    def _sync_wl_dynamic_filter_options(self) -> bool:
        kinds = [k for k in ITEM_KINDS if k] + [p.item_kind for p in self._all_wishlist if p.item_kind]
        reset_k = sync_dynamic_combo_items(self._wl_kind_filter, kinds, all_label="Forma: wszystkie")
        all_tags = [t for p in self._all_wishlist for t in (p.user_tags or [])]
        reset_t = sync_dynamic_combo_items(
            self._wl_tag_filter,
            all_tags,
            all_label="Tag: wszystkie",
            item_prefix="🏷 ",
            sort_values=True,
        )
        return bool(reset_k or reset_t)

    def select_wishlist_perfume(self, perfume_id: int) -> bool:
        self._subtabs.setCurrentIndex(1)
        self._wl_search_timer.stop()
        if self._wl_has_active_filters():
            self.clear_wishlist_filters()
        return self.wishlist_list.select_by_id(perfume_id)

    def load_wishlist(
        self,
        perfumes: list[Perfume],
        keep_selected_id: int | None = None,
        *,
        keep_selected_ids: set[int] | None = None,
    ) -> None:
        self._all_wishlist = list(perfumes)
        self._sync_wl_dynamic_filter_options()
        self._subtabs.setTabText(1, f"⭐ Moja Lista Życzeń ({len(perfumes)})")
        self._apply_wishlist_filter(
            keep_selected_id=keep_selected_id,
            keep_selected_ids=keep_selected_ids,
            emit_if_same_id=True,
        )

    def set_arena_stats(self, stats_by_id: dict[int, object]) -> None:
        self._arena_stats_by_id: dict[int, object] = dict(stats_by_id or {})
        self.wishlist_list.set_arena_stats(self._arena_stats_by_id)

    def _apply_wishlist_filter(
        self,
        *,
        keep_selected_id: int | None = None,
        keep_selected_ids: set[int] | None = None,
        emit_if_same_id: bool = False,
    ) -> None:
        q = self._wl_search_edit.text().strip()
        tier_f = str(self._wl_tier_filter.currentData() or "")
        season_f = str(self._wl_season_filter.currentData() or "")
        time_f = str(self._wl_time_filter.currentData() or "")
        gender_f = str(self._wl_gender_filter.currentData() or "")
        kind_f = str(self._wl_kind_filter.currentData() or "")
        status_f = str(self._wl_status_filter.currentData() or "")
        tag_f = str(self._wl_tag_filter.currentData() or "")
        max_p100 = float(self._wl_max_p100_spin.value()) if hasattr(self, "_wl_max_p100_spin") else 0.0
        max_price = float(self._wl_max_price_spin.value()) if hasattr(self, "_wl_max_price_spin") else 0.0
        active_count = sum(1 for v in (q, tier_f, season_f, time_f, gender_f, kind_f, status_f, tag_f) if v)
        if max_p100 > 0:
            active_count += 1
        if max_price > 0:
            active_count += 1
        is_filtered = active_count > 0
        self._wl_was_filtered = is_filtered

        if is_filtered:
            self._btn_wl_clear_filters.setText(f"✕ Wyczyść ({active_count})")
        elif self._wl_view_sort_key:
            self._btn_wl_clear_filters.setText("↺ Reset sort.")
        self._btn_wl_clear_filters.setVisible(is_filtered or bool(self._wl_view_sort_key))
        if hasattr(self, "_btn_wl_refresh_filter"):
            self._btn_wl_refresh_filter.hide()

        if keep_selected_id is None:
            cur = self.wishlist_list.current_perfume()
            keep_selected_id = cur.id if cur else None

        arena_map = getattr(self, "_arena_stats_by_id", {})
        base_status = status_f if status_f not in ("in_arena", "not_in_arena", "deals_ph") else ""
        shown = (
            filter_perfumes(
                self._all_wishlist,
                query=q,
                tier_f=tier_f,
                season_f=season_f,
                time_of_day_f=time_f,
                gender_f=gender_f,
                kind_f=kind_f,
                status_f=base_status,
                tag_f=tag_f,
                haystack_cache=self._haystack_cache,
                min_season_pct=float(self.season_threshold_pct()),
                min_time_pct=float(self.season_threshold_pct()),
            )
            if (q or tier_f or season_f or time_f or gender_f or kind_f or base_status or tag_f)
            else list(self._all_wishlist)
        )
        if status_f == "deals_ph":
            shown = [p for p in shown if is_perfumehub_deal(p)]
        elif status_f == "in_arena":
            shown = [
                p for p in shown
                if p.id is not None and (st := arena_map.get(int(p.id))) is not None and getattr(st, "sessions_count", 0) > 0
            ]
        elif status_f == "not_in_arena":
            shown = [
                p for p in shown
                if p.id is None or (st := arena_map.get(int(p.id))) is None or getattr(st, "sessions_count", 0) == 0
            ]
        if max_p100 > 0:
            shown = [
                p
                for p in shown
                if (eff := effective_offer_price_per_100ml(p)) is not None and eff <= max_p100 + 1e-6
            ]
        if max_price > 0:
            shown = [
                p
                for p in shown
                if (pr := effective_pln_price(p)) is not None and pr <= max_price + 1e-6
            ]
        if self._wl_view_sort_key == "taste_match":
            import math  # noqa: PLC0415

            from src.profile_compare import (  # noqa: PLC0415
                build_collection_accord_vector,
                build_collection_note_vector,
                score_candidate_recommendation,
            )

            owned = self._get_owned()
            owned_sig = tuple(
                (p.id or 0, hash(tuple((a.name, a.percentage) for a in p.accords)))
                for p in owned
            )
            shown_sig = tuple((p.id or 0, p.user_rating, p.rank_position) for p in shown)
            cache_key = (hash(owned_sig), hash(shown_sig))
            if self._taste_scores_cache_key != cache_key:
                my_acc, _ = build_collection_accord_vector(owned, weighted_by_preference=True)
                my_notes, _ = build_collection_note_vector(owned, weighted_by_preference=True)
                my_acc_norm = math.sqrt(sum(v * v for v in my_acc.values())) if my_acc else 0.0
                max_acc = max(my_acc.values()) if my_acc else 1.0
                max_note = max(my_notes.values()) if my_notes else 1.0
                scores_map: dict[int, float] = {}
                for p in shown:
                    if p.id is not None:
                        scores_map[int(p.id)] = score_candidate_recommendation(
                            p, my_acc, my_notes, my_acc_norm=my_acc_norm, max_my_acc=max_acc, max_my_note=max_note
                        )[0]
                self._taste_scores_cache = scores_map
                self._taste_scores_cache_key = cache_key
            shown = sort_perfumes_by_key(shown, "taste_match", taste_scores_by_id=self._taste_scores_cache)
        elif self._wl_view_sort_key:
            shown = sort_perfumes_by_key(shown, self._wl_view_sort_key, arena_stats_by_id=arena_map)
        self._wl_last_shown = list(shown)
        if hasattr(self, "_btn_wl_select_visible"):
            self._btn_wl_select_visible.setVisible(is_filtered and len(shown) >= 2)
        if is_filtered:
            self.wishlist_list.set_empty_state(
                "Brak pozycji pasujących do filtrów",
                "Kliknij „✕ Wyczyść” lub zmień kryteria powyżej, aby zobaczyć całą Listę Życzeń.",
            )
        else:
            self.wishlist_list.set_empty_state(
                "Lista Życzeń jest pusta",
                "Dodaj zapach powyżej albo odfiltruj ofertę sklepu w sąsiedniej zakładce.",
            )

        can_reorder = not is_filtered and not bool(self._wl_view_sort_key)
        self.wishlist_list.set_reorder_enabled(can_reorder)
        self._btn_wl_up.setEnabled(can_reorder)
        self._btn_wl_down.setEnabled(can_reorder)
        self._btn_wl_top.setEnabled(can_reorder)
        self._wl_sort_combo.setEnabled(True)
        self._wl_sort_combo.setToolTip(
            "Tymczasowo sortuje przefiltrowany widok bez zmiany zapisanej kolejności"
            if is_filtered
            else "Automatycznie układa kolejność całej Listy Życzeń wg wybranego kryterium"
        )

        if is_filtered:
            sort_note = " · sortowanie widoku" if self._wl_view_sort_key else ""
            self._wl_hint.setText(
                f"🔎 Filtr Listy Życzeń ({len(shown)}/{len(self._all_wishlist)}{sort_note}). Wyczyść filtry, aby zmieniać kolejność."
            )
        elif self._wl_view_sort_key:
            self._wl_hint.setText(
                "↕ Aktywne tymczasowe sortowanie widoku — przeciąganie jest wstrzymane. Kliknij „↺ Reset sort.”, aby przywrócić kolejność."
            )
        else:
            self._wl_hint.setText(
                "💡 Przeciągaj perfumy jak klocki, użyj Ctrl/Shift do edycji zbiorczej. Kliknij „Mam! Do Kolekcji”, gdy kupisz zapach."
            )

        self.wishlist_list.load_perfumes(
            shown,
            keep_selected_id=keep_selected_id,
            keep_selected_ids=keep_selected_ids,
            emit_if_same_id=emit_if_same_id,
        )
        self._refresh_wl_chip_highlights()

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: str) -> None:
        idx = combo.findData(value)
        combo.setCurrentIndex(idx if idx >= 0 else 0)

    def set_saved_views(self, views: list[dict[str, str]]) -> None:
        self._wl_saved_views = [dict(v) for v in views if isinstance(v, dict) and v.get("name")][:16]
        self._rebuild_wl_smart_chips()

    def season_threshold_pct(self) -> int:
        if hasattr(self, "_wl_season_threshold_combo"):
            val = self._wl_season_threshold_combo.currentData()
            if isinstance(val, int) and val in (40, 50, 60):
                return val
        return 60

    def set_season_threshold_pct(self, pct: int, *, emit_signal: bool = False) -> None:
        if not hasattr(self, "_wl_season_threshold_combo"):
            return
        norm = int(pct) if int(pct) in (40, 50, 60) else 60
        idx = self._wl_season_threshold_combo.findData(norm)
        if idx < 0:
            return
        self._wl_season_threshold_combo.blockSignals(not emit_signal)
        self._wl_season_threshold_combo.setCurrentIndex(idx)
        self._wl_season_threshold_combo.blockSignals(False)
        if not emit_signal and (self._wl_season_filter.currentData() or self._wl_time_filter.currentData()):
            self._apply_wishlist_filter(emit_if_same_id=False)

    def _on_wl_season_threshold_changed(self) -> None:
        self.seasonThresholdChanged.emit(self.season_threshold_pct())
        self._apply_wishlist_filter(emit_if_same_id=False)

    def _emit_wl_export_filtered(self) -> None:
        items = list(getattr(self, "_wl_last_shown", self._all_wishlist))
        lbl = f"Lista Życzeń (widok: {len(items)})" if self._wl_has_active_filters() else f"Lista Życzeń ({len(items)})"
        self.exportFilteredRequested.emit(items, lbl)

    def _emit_wl_share_card_filtered(self) -> None:
        items = list(getattr(self, "_wl_last_shown", self._all_wishlist))
        lbl = f"Lista Życzeń ({len(items)})"
        self.shareCardFilteredRequested.emit(items, lbl)

    def _wl_current_filter_config(self) -> dict[str, str]:
        thr = self.season_threshold_pct()
        return {
            "query": self._wl_search_edit.text().strip(),
            "tier": str(self._wl_tier_filter.currentData() or ""),
            "season": str(self._wl_season_filter.currentData() or ""),
            "time_of_day": str(self._wl_time_filter.currentData() or ""),
            "season_thr": str(thr) if thr != 60 else "",
            "gender": str(self._wl_gender_filter.currentData() or ""),
            "kind": str(self._wl_kind_filter.currentData() or ""),
            "status": str(self._wl_status_filter.currentData() or ""),
            "tag": str(self._wl_tag_filter.currentData() or ""),
            "max_p100": f"{self._wl_max_p100_spin.value():.0f}" if (hasattr(self, "_wl_max_p100_spin") and self._wl_max_p100_spin.value() > 0) else "",
            "max_price": f"{self._wl_max_price_spin.value():.0f}" if (hasattr(self, "_wl_max_price_spin") and self._wl_max_price_spin.value() > 0) else "",
            "sort_key": self._wl_view_sort_key,
        }

    def _is_wl_preset_active(self, cfg: dict[str, str]) -> bool:
        cur = self._wl_current_filter_config()
        keys = ("query", "tier", "season", "time_of_day", "gender", "kind", "status", "tag", "max_p100", "max_price")
        if any(str(cur.get(k) or "") != str(cfg.get(k) or "") for k in keys):
            return False
        if not any(cur.get(k) for k in keys):
            return False
        preset_sort = str(cfg.get("sort_key") or "")
        return str(cur.get("sort_key") or "") == preset_sort

    def _refresh_wl_chip_highlights(self) -> None:
        for btn, cfg in self._wl_chip_entries:
            if self._is_wl_preset_active(cfg):
                btn.setStyleSheet(
                    f"padding: 3px 9px; font-size: 11px; font-weight: 700; "
                    f"border: 1px solid {self._palette.accent}; color: {self._palette.accent};"
                )
            else:
                btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")

    def _rebuild_wl_smart_chips(self) -> None:
        clear_layout_widgets(self._wl_smart_row)
        self._wl_chip_entries = []
        builtin: list[tuple[str, dict[str, str]]] = [
            ("🔥 Okazje < PH", {"status": "deals_ph"}),
            ("💰 Z ceną / 100 ml", {"status": "has_price100"}),
            ("🧪 Odlewki/próbki", {"status": "samples_decants"}),
            ("⭐ Bez oceny", {"status": "unrated"}),
            ("🔍 Brak linku", {"status": "missing"}),
        ]
        for label, cfg in builtin:
            btn = QPushButton(label)
            btn.setProperty("variant", "chip")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=cfg: self._apply_wl_preset_dict(c))
            self._wl_smart_row.addWidget(btn)
            self._wl_chip_entries.append((btn, cfg))

        for idx, view in enumerate(self._wl_saved_views):
            name = str(view.get("name") or "").strip()
            if not name:
                continue
            btn = QPushButton(f"🔖 {escape_qt_mnemonic(name)}")
            btn.setProperty("variant", "chip")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(format_saved_view_tooltip(view))
            btn.clicked.connect(lambda _=False, v=view: self._apply_wl_preset_dict(v))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, i=idx, b=btn, v_name=name: self._show_wl_view_menu(b, pos, i, v_name)
            )
            self._wl_smart_row.addWidget(btn)
            self._wl_chip_entries.append((btn, view))

        btn_save = QPushButton("💾 Zapisz widok")
        btn_save.setProperty("variant", "chip")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        btn_save.setToolTip("Zapisuje bieżące filtry Listy Życzeń (i sortowanie widoku) jako szybki chip")
        btn_save.clicked.connect(self._on_save_wl_view)
        self._wl_smart_row.addWidget(btn_save)
        self._refresh_wl_chip_highlights()

    def _apply_wl_preset_dict(self, cfg: dict[str, str]) -> None:
        if self._is_wl_preset_active(cfg):
            self.clear_wishlist_filters()
            return
        self._wl_search_timer.stop()
        self._wl_search_edit.blockSignals(True)
        self._wl_search_edit.setText(str(cfg.get("query") or ""))
        self._wl_search_edit.blockSignals(False)
        for combo, key in (
            (self._wl_tier_filter, "tier"),
            (self._wl_season_filter, "season"),
            (self._wl_time_filter, "time_of_day"),
            (self._wl_gender_filter, "gender"),
            (self._wl_kind_filter, "kind"),
            (self._wl_status_filter, "status"),
            (self._wl_tag_filter, "tag"),
        ):
            combo.blockSignals(True)
            self._set_combo_data(combo, str(cfg.get(key) or ""))
            combo.blockSignals(False)
        raw_p100 = str(cfg.get("max_p100") or "").strip()
        raw_pr = str(cfg.get("max_price") or "").strip()
        if hasattr(self, "_wl_max_p100_spin"):
            self._wl_max_p100_spin.blockSignals(True)
            self._wl_max_p100_spin.setValue(float(raw_p100) if raw_p100.replace(".", "", 1).isdigit() else 0.0)
            self._wl_max_p100_spin.blockSignals(False)
        if hasattr(self, "_wl_max_price_spin"):
            self._wl_max_price_spin.blockSignals(True)
            self._wl_max_price_spin.setValue(float(raw_pr) if raw_pr.replace(".", "", 1).isdigit() else 0.0)
            self._wl_max_price_spin.blockSignals(False)
        raw_thr = str(cfg.get("season_thr") or "").strip()
        if raw_thr.isdigit() and int(raw_thr) in (40, 50, 60):
            self.set_season_threshold_pct(int(raw_thr), emit_signal=False)
        sort_key = str(cfg.get("sort_key") or "")
        self._wl_view_sort_key = sort_key
        self._wl_sort_combo.blockSignals(True)
        self._set_combo_data(self._wl_sort_combo, sort_key)
        self._wl_sort_combo.blockSignals(False)
        self._apply_wishlist_filter(emit_if_same_id=True)

    def _show_wl_view_menu(self, btn: QPushButton, pos, index: int, view_name: str) -> None:
        menu = QMenu(btn)
        act_rename = menu.addAction("✎ Zmień nazwę...")
        act_overwrite = menu.addAction("💾 Nadpisz bieżącymi filtrami")
        act_left = menu.addAction("← Przesuń w lewo")
        act_left.setEnabled(index > 0)
        act_right = menu.addAction("→ Przesuń w prawo")
        act_right.setEnabled(index < len(self._wl_saved_views) - 1)
        menu.addSeparator()
        act_del = menu.addAction(f"🗑 Usuń widok „{escape_qt_mnemonic(view_name)}”")
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen == act_rename:
            self._rename_wl_view(index)
        elif chosen == act_overwrite:
            self._overwrite_wl_view(index)
        elif chosen == act_left:
            self._wl_saved_views = move_saved_view(self._wl_saved_views, index, -1)
            self._rebuild_wl_smart_chips()
            self.smartViewsChanged.emit(list(self._wl_saved_views))
        elif chosen == act_right:
            self._wl_saved_views = move_saved_view(self._wl_saved_views, index, 1)
            self._rebuild_wl_smart_chips()
            self.smartViewsChanged.emit(list(self._wl_saved_views))
        elif chosen == act_del:
            self._remove_wl_view(index)

    def _on_save_wl_view(self) -> None:
        cfg = self._wl_current_filter_config()
        if not any(v for k, v in cfg.items() if k != "sort_key"):
            show_plain_message(
                self,
                "Brak aktywnych filtrów",
                "Ustaw wyszukiwanie lub przynajmniej jeden filtr na Liście Życzeń, aby zapisać widok.",
                icon=QMessageBox.Icon.Information,
            )
            return
        name, ok = QInputDialog.getText(self, "Zapisz widok Listy Życzeń", "Nazwa szybkiego widoku:")
        clean_name = name.strip()[:28]
        if not ok or not clean_name:
            return
        if any(str(v.get("name") or "").casefold() == clean_name.casefold() for v in self._wl_saved_views):
            reply = show_plain_message(
                self,
                "Nadpisać istniejący widok?",
                f"Widok „{clean_name}” już istnieje. Zastąpić go bieżącymi filtrami?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        cfg["name"] = clean_name
        replacing_existing = any(str(v.get("name") or "").casefold() == clean_name.casefold() for v in self._wl_saved_views)
        if not replacing_existing and len(self._wl_saved_views) >= 16:
            oldest_name = str(self._wl_saved_views[0].get("name") or "najstarszy")
            reply = show_plain_message(
                self,
                "Limit 16 zapisanych widoków",
                f"Osiągnięto limit 16 widoków. Zapisanie „{clean_name}” usunie najstarszy widok „{oldest_name}”. Kontynuować?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._wl_saved_views = [v for v in self._wl_saved_views if str(v.get("name") or "").casefold() != clean_name.casefold()]
        self._wl_saved_views.append(cfg)
        self._wl_saved_views = self._wl_saved_views[-16:]
        self._rebuild_wl_smart_chips()
        self.smartViewsChanged.emit(list(self._wl_saved_views))

    def _rename_wl_view(self, index: int) -> None:
        if not (0 <= index < len(self._wl_saved_views)):
            return
        old_name = str(self._wl_saved_views[index].get("name") or "")
        new_name, ok = QInputDialog.getText(self, "Zmień nazwę widoku", "Nowa nazwa widoku:", text=old_name)
        clean_name = new_name.strip()[:28]
        if not ok or not clean_name or clean_name == old_name:
            return
        if any(
            i != index and str(v.get("name") or "").casefold() == clean_name.casefold()
            for i, v in enumerate(self._wl_saved_views)
        ):
            reply = show_plain_message(
                self,
                "Nadpisać istniejący widok?",
                f"Widok „{clean_name}” już istnieje. Zastąpić go?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._wl_saved_views = [
            v for i, v in enumerate(self._wl_saved_views) if i == index or str(v.get("name") or "").casefold() != clean_name.casefold()
        ]
        for v in self._wl_saved_views:
            if v.get("name") == old_name:
                v["name"] = clean_name
                break
        self._rebuild_wl_smart_chips()
        self.smartViewsChanged.emit(list(self._wl_saved_views))

    def _overwrite_wl_view(self, index: int) -> None:
        if not (0 <= index < len(self._wl_saved_views)):
            return
        cfg = self._wl_current_filter_config()
        if not any(v for k, v in cfg.items() if k != "sort_key"):
            show_plain_message(
                self,
                "Brak aktywnych filtrów",
                "Ustaw wyszukiwanie lub przynajmniej jeden filtr przed nadpisaniem widoku.",
                icon=QMessageBox.Icon.Information,
            )
            return
        cfg["name"] = str(self._wl_saved_views[index].get("name") or "")
        self._wl_saved_views[index] = cfg
        self._rebuild_wl_smart_chips()
        self.smartViewsChanged.emit(list(self._wl_saved_views))

    def _remove_wl_view(self, index: int) -> None:
        if 0 <= index < len(self._wl_saved_views):
            self._wl_saved_views.pop(index)
            self._rebuild_wl_smart_chips()
            self.smartViewsChanged.emit(list(self._wl_saved_views))

    def set_undo_sort_visible(self, visible: bool) -> None:
        self.btn_wl_undo_sort.setVisible(visible)

    def _on_wl_sort_selected(self, idx: int) -> None:
        key = str(self._wl_sort_combo.currentData() or "")
        if self._wl_has_active_filters() or self._wl_view_sort_key:
            self._wl_view_sort_key = key
            self._apply_wishlist_filter(emit_if_same_id=False)
            return
        if idx <= 0:
            return
        self._wl_sort_combo.blockSignals(True)
        self._wl_sort_combo.setCurrentIndex(0)
        self._wl_sort_combo.blockSignals(False)
        if key:
            self.wishlistAutoSortRequested.emit(key)

    def _on_wl_quick_add(self) -> None:
        raw = self._wl_quick_add.text().strip()
        if not raw:
            return
        entry = clean_perfume_line(raw)
        if entry is None:
            show_plain_message(
                self,
                "Nieprawidłowa nazwa",
                "Nie udało się odczytać nazwy perfum z wpisanego tekstu.",
                icon=QMessageBox.Icon.Warning,
            )
            return

        owned_idx = (
            self._get_match_index("owned") if self._get_match_index is not None else PerfumeMatchIndex(self._get_owned())
        )
        wl_idx = (
            self._get_match_index("wishlist")
            if self._get_match_index is not None
            else PerfumeMatchIndex(self._get_wishlist())
        )
        hit_owned = owned_idx.find_match(entry.clean_name, mode="smart")
        hit_wl = wl_idx.find_match(entry.clean_name, mode="smart") if hit_owned is None else None
        if hit_owned is not None or hit_wl is not None:
            where = "w Twojej Kolekcji" if hit_owned is not None else "na Twojej Liście Życzeń"
            matched_name = hit_owned[0] if hit_owned is not None else hit_wl[0]  # type: ignore[index]
            reply = show_plain_message(
                self,
                "Możliwy duplikat",
                f"„{entry.clean_name}” wygląda na duplikat pozycji „{matched_name}”, którą masz już {where}.\n\nDodać mimo to?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._wl_quick_add.clear()
        self.addEntriesToWishlist.emit([entry], True)

    def sync_order(self, ordered_ids: list[int]) -> None:
        """Synchronizuje wewnętrzną kolejność `_all_wishlist` po ręcznym przestawieniu Drag & Drop."""
        if not ordered_ids or not self._all_wishlist:
            return
        pos_map = {int(pid): pos for pos, pid in enumerate(ordered_ids)}
        for item in self._all_wishlist:
            if item.id is not None and int(item.id) in pos_map:
                item.rank_position = pos_map[int(item.id)]
        self._all_wishlist.sort(key=lambda x: (x.rank_position, x.id or 0))

    def update_wishlist_item(
        self,
        perfume: Perfume,
        *,
        external_only: bool = False,
        sync_parfumo: bool = False,
        update_detail: bool = True,
    ) -> None:
        for idx, item in enumerate(self._all_wishlist):
            if item.id == perfume.id:
                self._all_wishlist[idx] = perfume
                break
        if perfume.id is not None:
            self._haystack_cache.pop(perfume.id, None)
        combo_reset = self._sync_wl_dynamic_filter_options()
        self.wishlist_list.update_perfume_item(perfume)
        if combo_reset:
            self._apply_wishlist_filter(keep_selected_id=perfume.id, emit_if_same_id=False)
        elif not external_only and self._wl_has_active_filters() and hasattr(self, "_btn_wl_refresh_filter"):
            self._btn_wl_refresh_filter.show()
        if update_detail and self.wishlist_detail.current_perfume_id() == perfume.id:
            if external_only:
                self.wishlist_detail.refresh_external_fields(perfume, sync_parfumo_inputs=sync_parfumo)
            else:
                self.wishlist_detail.set_perfume(perfume)

    def update_wishlist_items(
        self,
        perfumes: list[Perfume],
        *,
        external_only: bool = False,
        sync_parfumo: bool = False,
        update_detail: bool = True,
    ) -> None:
        """Wsadowo aktualizuje wiele pozycji Listy Życzeń w O(N+K)."""
        if not perfumes:
            return
        by_id = {int(p.id): p for p in perfumes if p.id is not None}
        if not by_id:
            return
        for idx, item in enumerate(self._all_wishlist):
            if item.id is not None and int(item.id) in by_id:
                self._all_wishlist[idx] = by_id[int(item.id)]
        for pid in by_id:
            self._haystack_cache.pop(pid, None)
        combo_reset = self._sync_wl_dynamic_filter_options()
        self.wishlist_list.update_perfume_items(by_id.values())
        if combo_reset:
            self._apply_wishlist_filter(emit_if_same_id=False)
        elif not external_only and self._wl_has_active_filters() and hasattr(self, "_btn_wl_refresh_filter"):
            self._btn_wl_refresh_filter.show()
        cur_id = self.wishlist_detail.current_perfume_id()
        if update_detail and cur_id is not None and int(cur_id) in by_id:
            cur_p = by_id[int(cur_id)]
            if external_only:
                self.wishlist_detail.refresh_external_fields(cur_p, sync_parfumo_inputs=sync_parfumo)
            else:
                self.wishlist_detail.set_perfume(cur_p)

    def _on_wl_selected(self, perfume: Perfume | None) -> None:
        self.wishlist_detail.set_perfume(perfume)

    def _on_wl_double_clicked(self, perfume: Perfume) -> None:
        if perfume.primary_link:
            open_external_url(perfume.primary_link)

    def _confirm_discard_dedupe_edits(self, action_label: str) -> bool:
        if not (self._dedupe_has_manual_edits and self._report.kept):
            return True
        reply = show_plain_message(
            self,
            "Nadpisać ręczne poprawki?",
            f"{action_label} uruchomi analizę od nowa i zastąpi ręczne poprawki na czystej liście "
            "(możesz je cofnąć przyciskiem „↩ Cofnij” lub Ctrl+Z).\n\nKontynuować?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False
        self._push_dedupe_undo()
        return True

    def _snapshot_dedupe_controls(self) -> tuple[int, bool, bool, bool]:
        return (
            self._mode_combo.currentIndex(),
            self._chk_rm_owned.isChecked(),
            self._chk_rm_wishlist.isChecked(),
            self._chk_rm_internal.isChecked(),
        )

    def _restore_dedupe_controls(self, snap: tuple[int, bool, bool, bool]) -> None:
        self._dedupe_syncing_controls = True
        try:
            self._mode_combo.setCurrentIndex(snap[0])
            self._chk_rm_owned.setChecked(snap[1])
            self._chk_rm_wishlist.setChecked(snap[2])
            self._chk_rm_internal.setChecked(snap[3])
        finally:
            self._dedupe_syncing_controls = False

    def _insert_sample(self) -> None:
        if not self._confirm_discard_dedupe_edits("Wstawienie przykładu"):
            return
        if self._store_input.toPlainText().strip() or self._report.kept or self._report.removed:
            self._push_dedupe_undo()
        self._store_input.setPlainText(SAMPLE_STORE_LIST)
        self.run_deduplication(_from_guarded_action=True)

    def _push_dedupe_undo(self) -> None:
        import copy  # noqa: PLC0415

        self._dedupe_undo_stack.append(
            (self._store_input.toPlainText(), copy.deepcopy(self._report), set(self._dedupe_added_keys))
        )
        if len(self._dedupe_undo_stack) > 15:
            self._dedupe_undo_stack = self._dedupe_undo_stack[-15:]
        if hasattr(self, "_btn_dedupe_undo"):
            self._btn_dedupe_undo.show()

    def _on_dedupe_undo_shortcut(self) -> None:
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QPlainTextEdit)):
            return
        self._undo_dedupe_change()

    def _undo_dedupe_change(self) -> None:
        if not self._dedupe_undo_stack:
            return
        txt, rep, added = self._dedupe_undo_stack.pop()
        self._store_input.setPlainText(txt)
        self._report = rep
        self._dedupe_added_keys = added
        if hasattr(self, "_btn_dedupe_undo"):
            self._btn_dedupe_undo.setVisible(bool(self._dedupe_undo_stack))
        self._render_report()
        self.toastRequested.emit("↩ Przywrócono poprzedni stan czystej listy")

    def _clear_store_input(self) -> None:
        if self._store_input.toPlainText().strip() or self._report.kept or self._report.removed:
            self._push_dedupe_undo()
        self._store_input.clear()
        self._report = DeduplicationReport()
        self._dedupe_has_manual_edits = False
        self._dedupe_added_keys.clear()
        self._render_report()

    def run_deduplication(self, *, _from_guarded_action: bool = False) -> None:
        raw = self._store_input.toPlainText()
        if (
            not _from_guarded_action
            and self._dedupe_has_manual_edits
            and self._report.kept
            and not self._confirm_discard_dedupe_edits("Ponowna analiza")
        ):
            return
        if not raw.strip():
            self._report = DeduplicationReport()
            self._dedupe_has_manual_edits = False
            self._dedupe_added_keys.clear()
            self._render_report()
            return

        owned = self._get_owned()
        wishlist = self._get_wishlist()
        mode = self._mode_combo.currentData() or "smart"
        has_app = QApplication.instance() is not None
        if has_app:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._report = deduplicate_store_list(
                raw,
                owned if (not hasattr(self, "_chk_rm_owned") or self._chk_rm_owned.isChecked()) else (),
                wishlist_perfumes=wishlist,
                remove_wishlist_duplicates=self._chk_rm_wishlist.isChecked(),
                remove_internal_duplicates=self._chk_rm_internal.isChecked(),
                mode=mode,
            )
            self._dedupe_has_manual_edits = False
            self._dedupe_added_keys.clear()
            self._last_dedupe_controls = self._snapshot_dedupe_controls()
            self._render_report()
        finally:
            if has_app:
                QApplication.restoreOverrideCursor()

    def _rerun_dedupe_if_has_input(self) -> None:
        if getattr(self, "_dedupe_syncing_controls", False):
            return
        if not self._store_input.toPlainText().strip():
            self._last_dedupe_controls = self._snapshot_dedupe_controls()
            return
        if self._dedupe_has_manual_edits and self._report.kept:
            reply = show_plain_message(
                self,
                "Nadpisać ręczne poprawki?",
                "Zmiana opcji filtrowania uruchomi analizę od nowa i zastąpi ręczne poprawki na czystej liście (możesz je cofnąć przyciskiem „↩ Cofnij”).\n\nKontynuować?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                prev_ctl = getattr(self, "_last_dedupe_controls", None)
                if prev_ctl is not None:
                    self._restore_dedupe_controls(prev_ctl)
                return
            self._push_dedupe_undo()
        self.run_deduplication(_from_guarded_action=True)

    def _paste_store_input(self) -> None:
        cb = QApplication.clipboard()
        txt = cb.text() if cb is not None else ""
        if not txt.strip():
            self.toastRequested.emit("Schowek jest pusty")
            return
        if not self._confirm_discard_dedupe_edits("Wklejenie nowej listy"):
            return
        if self._store_input.toPlainText().strip() or self._report.kept or self._report.removed:
            self._push_dedupe_undo()
        self._store_input.setPlainText(txt)
        self.run_deduplication(_from_guarded_action=True)

    def _load_store_file(self) -> None:
        path, _flt = QFileDialog.getOpenFileName(
            self,
            "Wczytaj listę sklepową",
            "",
            "Pliki tekstowe (*.txt *.csv);;Wszystkie pliki (*)",
        )
        if not path:
            return
        try:
            fsize = Path(path).stat().st_size
            if fsize > 2 * 1024 * 1024:
                show_plain_message(
                    self,
                    "Plik jest zbyt duży",
                    f"Wybrany plik ma {fsize // (1024 * 1024)} MB (limit dla importu tekstowego: 2 MB).",
                    icon=QMessageBox.Icon.Warning,
                )
                return
            raw_bytes = Path(path).read_bytes()
            try:
                content = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                try:
                    content = raw_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    content = raw_bytes.decode("cp1250", errors="replace")
        except OSError as exc:
            show_plain_message(self, "Błąd odczytu pliku", str(exc), icon=QMessageBox.Icon.Warning)
            return
        if not self._confirm_discard_dedupe_edits("Wczytanie pliku"):
            return
        if self._store_input.toPlainText().strip() or self._report.kept or self._report.removed:
            self._push_dedupe_undo()
        self._store_input.setPlainText(content)
        self.run_deduplication(_from_guarded_action=True)

    def _on_kept_header_clicked(self, col: int) -> None:
        if not (0 <= col <= 6) or not self._report.kept:
            return
        from src.models import parse_price_pln, parse_volume_ml  # noqa: PLC0415

        sort_map = getattr(self, "_kept_sort_asc", None)
        if not isinstance(sort_map, dict):
            sort_map = {}
            self._kept_sort_asc = sort_map
        asc = getattr(self, "_kept_sort_p100_asc", True) if col == 4 else sort_map.get(col, True)
        if col == 4:
            self._kept_sort_p100_asc = not asc
        sort_map[col] = not asc

        if col == 0:
            self._report.kept.sort(key=lambda e: (e.clean_name or "").strip().casefold(), reverse=not asc)
        elif col == 1:
            self._report.kept.sort(
                key=lambda e: (
                    (ml := parse_volume_ml(e.extracted_volume or "")) is None,
                    ml if (asc and ml is not None) else (-(ml or 0.0) if ml is not None else 0.0),
                )
            )
        elif col == 2:
            self._report.kept.sort(
                key=lambda e: (not (e.extracted_kind or "").strip(), (e.extracted_kind or "").strip().casefold())
                if asc
                else (not (e.extracted_kind or "").strip(),)
            )
            if not asc:
                non_empty = [e for e in self._report.kept if (e.extracted_kind or "").strip()]
                empties = [e for e in self._report.kept if not (e.extracted_kind or "").strip()]
                non_empty.sort(key=lambda e: (e.extracted_kind or "").strip().casefold(), reverse=True)
                self._report.kept = non_empty + empties
        elif col == 3:
            self._report.kept.sort(
                key=lambda e: (
                    (pr := parse_price_pln(e.extracted_price or "")) is None,
                    pr if (asc and pr is not None) else (-(pr or 0.0) if pr is not None else 0.0),
                )
            )
        elif col == 4:
            self._report.kept.sort(
                key=lambda e: (
                    (rate := self._compute_entry_price_per_100ml(e)) is None,
                    rate if (asc and rate is not None) else (-(rate or 0.0) if rate is not None else 0.0),
                )
            )
        elif col == 5:
            self._report.kept.sort(key=lambda e: (e.raw_line or "").strip().casefold(), reverse=not asc)
        else:
            shop_rates: dict[tuple[str, str], tuple[bool, float]] = {}
            for r_idx in range(self._kept_table.rowCount()):
                c0 = self._kept_table.item(r_idx, 0)
                c6 = self._kept_table.item(r_idx, 6)
                ent_r = c0.data(Qt.ItemDataRole.UserRole) if c0 is not None else None
                txt_6 = (c6.text() if c6 is not None else "—").strip()
                if isinstance(ent_r, CleanedPerfumeEntry):
                    has_shop = txt_6 not in ("", "—")
                    rate_val = parse_price_pln(txt_6) if has_shop else None
                    shop_rates[(ent_r.clean_name, ent_r.raw_line)] = (not has_shop, float(rate_val) if rate_val is not None else float("inf"))

            def _shop_sort_key(e: CleanedPerfumeEntry) -> tuple[bool, float, str]:
                no_s, r_val = shop_rates.get((e.clean_name, e.raw_line), (True, float("inf")))
                if no_s:
                    return (True, 0.0, (e.clean_name or "").casefold())
                return (False, r_val if asc else -r_val, (e.clean_name or "").casefold())

            self._report.kept.sort(key=_shop_sort_key)
        self._kept_table.horizontalHeader().setSortIndicator(
            col, Qt.SortOrder.AscendingOrder if asc else Qt.SortOrder.DescendingOrder
        )
        self._render_report()

    def _on_removed_header_clicked(self, col: int) -> None:
        if not (0 <= col <= 3) or not self._report.removed:
            return
        sort_map = getattr(self, "_removed_sort_asc", None)
        if not isinstance(sort_map, dict):
            sort_map = {}
            self._removed_sort_asc = sort_map
        asc = sort_map.get(col, col != 3)
        sort_map[col] = not asc
        if col == 0:
            self._report.removed.sort(key=lambda m: (m.entry.clean_name or "").strip().casefold(), reverse=not asc)
        elif col == 1:
            self._report.removed.sort(key=lambda m: (m.matched_against or "").strip().casefold(), reverse=not asc)
        elif col == 2:
            self._report.removed.sort(key=lambda m: (m.reason or "").strip().casefold(), reverse=not asc)
        else:
            self._report.removed.sort(key=lambda m: float(m.similarity), reverse=not asc)
        self._removed_table.horizontalHeader().setSortIndicator(
            col, Qt.SortOrder.AscendingOrder if asc else Qt.SortOrder.DescendingOrder
        )
        self._render_report()

    def _clear_removed_filters(self) -> None:
        if hasattr(self, "_removed_search"):
            self._removed_search.blockSignals(True)
            self._removed_search.clear()
            self._removed_search.blockSignals(False)
        if hasattr(self, "_removed_source_combo"):
            self._removed_source_combo.blockSignals(True)
            self._removed_source_combo.setCurrentIndex(0)
            self._removed_source_combo.blockSignals(False)
        self._apply_removed_table_filter()

    def _on_kept_item_changed(self, item: QTableWidgetItem) -> None:
        """Na bieżąco zapisuje ręczne poprawki nazw, pojemności, formy i cen z _kept_table do self._report.kept."""
        if self._updating_kept_table:
            return
        row = item.row()
        if not (0 <= row < len(self._report.kept)):
            return
        col = item.column()
        entry = self._report.kept[row]
        if col == 0:
            name = item.text().strip()
            if not name:
                self._updating_kept_table = True
                try:
                    item.setText(entry.clean_name)
                finally:
                    self._updating_kept_table = False
                self.toastRequested.emit("⚠ Nazwa nie może być pusta — przywrócono poprzednią wartość.")
                return
            if name != entry.clean_name:
                self._dedupe_has_manual_edits = True
            entry.clean_name = name
            entry.search_query = name
        elif col == 1:
            vol = item.text().strip()
            entry.extracted_volume = "" if vol == "—" else vol
            self._dedupe_has_manual_edits = True
            self._refresh_kept_row_p100(row)
        elif col == 2:
            kind = item.text().strip()
            entry.extracted_kind = "" if kind == "—" else kind
            self._dedupe_has_manual_edits = True
        elif col == 3:
            pr = item.text().strip()
            entry.extracted_price = "" if pr == "—" else pr
            self._dedupe_has_manual_edits = True
            self._refresh_kept_row_p100(row)

    @staticmethod
    def _compute_entry_price_per_100ml(entry) -> float | None:
        from src.models import parse_price_pln, parse_volume_ml  # noqa: PLC0415

        vol = parse_volume_ml(entry.extracted_volume or "")
        pr = parse_price_pln(entry.extracted_price or "")
        if vol and vol > 0 and pr is not None and pr > 0:
            return (float(pr) / float(vol)) * 100.0
        return None

    def _refresh_kept_row_p100(self, row: int) -> None:
        if not (0 <= row < len(self._report.kept)):
            return
        p100 = self._compute_entry_price_per_100ml(self._report.kept[row])
        txt = f"{p100:.0f} zł" if p100 is not None else "—"
        prev_block = self._updating_kept_table
        self._updating_kept_table = True
        try:
            it = QTableWidgetItem(txt)
            it.setData(Qt.ItemDataRole.UserRole, float(p100) if p100 is not None else float("inf"))
            it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._kept_table.setItem(row, 4, it)
        finally:
            self._updating_kept_table = prev_block

    def _selected_or_all_kept(self) -> list[CleanedPerfumeEntry]:
        sm = self._kept_table.selectionModel()
        selected_rows = sorted({idx.row() for idx in sm.selectedRows()}) if sm is not None else []
        if not selected_rows:
            return self._current_kept_entries()
        out: list[CleanedPerfumeEntry] = []
        for row in selected_rows:
            if not (0 <= row < len(self._report.kept)) or self._kept_table.isRowHidden(row):
                continue
            entry = self._report.kept[row]
            cell = self._kept_table.item(row, 0)
            name = cell.text().strip() if cell else entry.clean_name
            if name:
                entry.clean_name = name
                entry.search_query = name
                out.append(entry)
        return out

    def _dedupe_entry_key(self, entry: CleanedPerfumeEntry) -> str:
        return f"{normalize_search_text(entry.clean_name)}|{entry.source_line_no}"

    def _filter_dedupe_duplicates(self, entries: list[CleanedPerfumeEntry], target_list: str) -> list[CleanedPerfumeEntry]:
        existing = self._get_owned() if target_list == "owned" else self._get_wishlist()
        idx = self._get_match_index(target_list) if self._get_match_index is not None else PerfumeMatchIndex(existing)
        already_sent = [e for e in entries if self._dedupe_entry_key(e) in self._dedupe_added_keys]
        if already_sent:
            reply = show_plain_message(
                self,
                "Część pozycji już wysłano",
                f"{len(already_sent)} z wybranych pozycji zostało już dodane w tej sesji.\nCzy wysłać je ponownie?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                entries = [e for e in entries if self._dedupe_entry_key(e) not in self._dedupe_added_keys]
        if not entries:
            return []
        dups = [e.clean_name for e in entries if idx.find_match(e.clean_name, mode="smart") is not None]
        if dups:
            where = "w Kolekcji" if target_list == "owned" else "na Liście Życzeń"
            reply = show_plain_message(
                self,
                "Wykryto istniejące pozycje",
                f"{len(dups)} pozycji już znajduje się {where} (np. {', '.join(dups[:3])}).\n\n"
                "• Tak — pomiń istniejące i dodaj pozostałe\n"
                "• Nie — dodaj wszystkie mimo to\n"
                "• Anuluj — wróć bez zmian",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                default_button=QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Cancel:
                return []
            if reply == QMessageBox.StandardButton.Yes:
                entries = [e for e in entries if idx.find_match(e.clean_name, mode="smart") is None]
        return entries

    def _add_kept_to_owned(self) -> None:
        raw_entries = self._selected_or_all_kept()
        if not raw_entries:
            return
        entries = self._filter_dedupe_duplicates(raw_entries, "owned")
        if not entries:
            return
        for e in entries:
            self._dedupe_added_keys.add(self._dedupe_entry_key(e))
        self._render_report()
        self.addEntriesToOwned.emit(entries, self._chk_enrich_wl.isChecked())

    def _render_report(self) -> None:
        kept = self._report.kept
        removed = self._report.removed

        shop_items_all = list(self._get_all_shop()) if self._get_all_shop is not None else []
        shop_match_idx = PerfumeMatchIndex(shop_items_all) if shop_items_all else None
        shop_by_best: dict[str, tuple[float, str]] = {}
        for sp in shop_items_all:
            key = normalize_search_text(sp.display_title)
            if not key:
                continue
            eff = effective_offer_price_per_100ml(sp)
            rate = float(eff) if eff is not None else 1e9
            prev = shop_by_best.get(key)
            if prev is None or rate < prev[0]:
                lbl = sp.shop_name or "Sklep"
                if eff is not None:
                    lbl = f"{lbl} ({eff:.0f} zł/100)"
                shop_by_best[key] = (rate, lbl)

        self._updating_kept_table = True
        self._kept_table.setUpdatesEnabled(False)
        try:
            self._kept_table.setRowCount(len(kept))
            for row, entry in enumerate(kept):
                name_it = QTableWidgetItem(entry.clean_name)
                if self._dedupe_entry_key(entry) in self._dedupe_added_keys:
                    name_it.setForeground(QColor(self._palette.success))
                    name_it.setToolTip("✓ Wysłano już w tej sesji")
                self._kept_table.setItem(row, 0, name_it)
                self._kept_table.setItem(row, 1, QTableWidgetItem(entry.extracted_volume))
                self._kept_table.setItem(row, 2, QTableWidgetItem(entry.extracted_kind or ""))
                self._kept_table.setItem(row, 3, QTableWidgetItem(entry.extracted_price))
                p100 = self._compute_entry_price_per_100ml(entry)
                i_p100 = QTableWidgetItem(f"{p100:.0f} zł" if p100 is not None else "—")
                i_p100.setData(Qt.ItemDataRole.UserRole, float(p100) if p100 is not None else float("inf"))
                i_p100.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                i_p100.setFlags(i_p100.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._kept_table.setItem(row, 4, i_p100)
                i_raw = QTableWidgetItem(entry.raw_line)
                i_raw.setFlags(i_raw.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._kept_table.setItem(row, 5, i_raw)
                shop_hit = shop_by_best.get(normalize_search_text(entry.clean_name))
                if shop_hit is None and shop_match_idx is not None:
                    m_hit = shop_match_idx.find_match(entry.clean_name, mode="smart")
                    if m_hit is not None:
                        shop_hit = shop_by_best.get(normalize_search_text(m_hit[0]))
                i_shop = QTableWidgetItem(shop_hit[1] if shop_hit else "—")
                i_shop.setFlags(i_shop.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._kept_table.setItem(row, 6, i_shop)
        finally:
            self._updating_kept_table = False
            self._kept_table.setUpdatesEnabled(True)
        self._apply_kept_table_filter()

        own_cnt = sum(1 for m in removed if m.match_source == "collection")
        wl_cnt = sum(1 for m in removed if m.match_source == "wishlist")
        int_cnt = sum(1 for m in removed if m.match_source == "internal")
        self._removed_hdr.setText(
            f"3. Usunięte duplikaty ({len(removed)}: kolekcja {own_cnt}, życzenia {wl_cnt}, listy {int_cnt})"
        )
        self._removed_table.setUpdatesEnabled(False)
        try:
            self._removed_table.setRowCount(len(removed))
            for row, match in enumerate(removed):
                line_prefix = f"#{match.entry.source_line_no}: " if match.entry.source_line_no > 0 else ""
                c0 = QTableWidgetItem(f"{line_prefix}{match.entry.clean_name}")
                c0.setToolTip(plain_tooltip(match.entry.raw_line))
                if match.match_source == "internal" and match.matched_line_no > 0:
                    matched_disp = f"linia #{match.matched_line_no}: {match.matched_against}"
                else:
                    matched_disp = match.matched_against
                c1 = QTableWidgetItem(matched_disp)
                c2 = QTableWidgetItem(match.reason)
                c3 = QTableWidgetItem(f"{int(match.similarity * 100)}%")
                color = QColor(self._palette.danger) if match.match_source == "collection" else QColor(self._palette.warning)
                c2.setForeground(color)
                for col, it in enumerate((c0, c1, c2, c3)):
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self._removed_table.setItem(row, col, it)
        finally:
            self._removed_table.setUpdatesEnabled(True)

        self._update_clean_buttons()
        self._apply_removed_table_filter()

    def _apply_removed_table_filter(self) -> None:
        if not hasattr(self, "_removed_search") or not hasattr(self, "_removed_source_combo"):
            return
        raw_q = self._removed_search.text().strip()
        inc_t, exc_t = parse_search_query(raw_q)
        src = str(self._removed_source_combo.currentData() or "")
        shown = 0
        total = len(self._report.removed)
        for row, match in enumerate(self._report.removed):
            src_ok = (not src) or (match.match_source == src)
            hay = normalize_search_text(f"{match.entry.clean_name} {match.matched_against} {match.reason}")
            q_ok = (not inc_t and not exc_t) or (all(t in hay for t in inc_t) and not any(t in hay for t in exc_t))
            vis = src_ok and q_ok
            self._removed_table.setRowHidden(row, not vis)
            if vis:
                shown += 1
        has_flt = bool(raw_q or src)
        if hasattr(self, "_btn_removed_clear"):
            self._btn_removed_clear.setVisible(has_flt)
        if hasattr(self, "_removed_hdr"):
            own_cnt = sum(1 for m in self._report.removed if m.match_source == "collection")
            wl_cnt = sum(1 for m in self._report.removed if m.match_source == "wishlist")
            int_cnt = sum(1 for m in self._report.removed if m.match_source == "internal")
            prefix = f"{shown}/{total}" if has_flt else f"{total}"
            self._removed_hdr.setText(
                f"3. Usunięte duplikaty ({prefix}: kolekcja {own_cnt}, życzenia {wl_cnt}, listy {int_cnt})"
            )

    def _remove_selected_kept_rows(self) -> None:
        sm = self._kept_table.selectionModel()
        rows = sorted(
            {idx.row() for idx in sm.selectedRows() if not self._kept_table.isRowHidden(idx.row())},
            reverse=True,
        ) if sm is not None else []
        if not rows:
            cur = self._kept_table.currentRow()
            if cur >= 0 and not self._kept_table.isRowHidden(cur):
                rows = [cur]
        if not rows:
            return
        self._push_dedupe_undo()
        removed = 0
        for row in rows:
            if 0 <= row < len(self._report.kept):
                self._report.kept.pop(row)
                removed += 1
        if removed:
            self._dedupe_has_manual_edits = True
            self._render_report()
            self.toastRequested.emit(f"🗑 Usunięto {removed} pozycji z czystej listy (Ctrl+Z cofa)")

    def _apply_kept_table_filter(self) -> None:
        from src.models import parse_price_pln  # noqa: PLC0415

        raw_q = self._kept_search.text().strip() if hasattr(self, "_kept_search") else ""
        inc_t, exc_t = parse_search_query(raw_q) if raw_q else ([], [])
        visible_cnt = 0
        total_pln = 0.0
        for row, entry in enumerate(self._report.kept):
            hay = normalize_search_text(f"{entry.clean_name} {entry.extracted_volume} {entry.extracted_kind} {entry.extracted_price} {entry.raw_line}")
            hide = bool((inc_t or exc_t) and (any(t not in hay for t in inc_t) or any(t in hay for t in exc_t)))
            self._kept_table.setRowHidden(row, hide)
            if not hide:
                visible_cnt += 1
                pr = parse_price_pln(entry.extracted_price)
                if pr is not None:
                    total_pln += pr
        price_part = f" · ~{total_pln:.0f} zł" if total_pln > 0 else ""
        cnt_part = f"{visible_cnt}/{len(self._report.kept)}" if raw_q else str(len(self._report.kept))
        self._kept_hdr.setText(f"2. Czysta lista — NIE masz tych perfum ({cnt_part}{price_part})")
        self._update_clean_buttons()

    def _update_clean_buttons(self) -> None:
        visible_rows = [r for r in range(len(self._report.kept)) if not self._kept_table.isRowHidden(r)]
        sm = self._kept_table.selectionModel()
        sel_rows = [idx.row() for idx in sm.selectedRows() if not self._kept_table.isRowHidden(idx.row())] if sm else []
        eff_cnt = len(sel_rows) if sel_rows else len(visible_rows)
        has_eff = eff_cnt > 0
        self._btn_copy_clean.setEnabled(has_eff)
        self._btn_export_clean.setEnabled(has_eff)
        if hasattr(self, "_btn_remove_kept"):
            cur_r = self._kept_table.currentRow()
            cur_visible = 0 <= cur_r < len(self._report.kept) and not self._kept_table.isRowHidden(cur_r)
            self._btn_remove_kept.setEnabled(bool(sel_rows) or cur_visible)
        self._btn_save_shop.setEnabled(has_eff)
        if hasattr(self, "_btn_add_owned"):
            lbl_o = f"🏆 Dodaj zazn. ({eff_cnt})" if sel_rows else f"🏆 Dodaj do Kolekcji ({eff_cnt})"
            self._btn_add_owned.setText(lbl_o if has_eff else "🏆 Dodaj do Kolekcji")
            self._btn_add_owned.setEnabled(has_eff)
        lbl_w = f"⭐ Dodaj zazn. ({eff_cnt})" if sel_rows else f"⭐ Dodaj do Życzeń ({eff_cnt})"
        self._btn_add_wl.setText(lbl_w if has_eff else "⭐ Dodaj do Listy Życzeń")
        self._btn_add_wl.setEnabled(has_eff)
        self._btn_restore.setEnabled(len(self._report.removed) > 0)

    def _restore_selected_removed(self) -> None:
        """Przywraca wszystkie zaznaczone, widoczne wiersze (obsługa wielokrotnego zaznaczenia z Ctrl/Shift)."""
        selected_rows = sorted(
            {
                idx.row()
                for idx in self._removed_table.selectionModel().selectedRows()
                if not self._removed_table.isRowHidden(idx.row())
            },
            reverse=True,
        )
        if not selected_rows:
            cur = self._removed_table.currentRow()
            if cur >= 0 and not self._removed_table.isRowHidden(cur):
                selected_rows = [cur]
        valid_rows = [r for r in selected_rows if 0 <= r < len(self._report.removed)]
        if not valid_rows:
            return
        self._push_dedupe_undo()
        restored_entries = [self._report.removed.pop(row).entry for row in valid_rows]
        if not restored_entries:
            return
        self._dedupe_has_manual_edits = True
        self._report.kept.extend(reversed(restored_entries))
        self._report.kept.sort(key=lambda e: (e.source_line_no <= 0, e.source_line_no))
        self._kept_table.horizontalHeader().setSortIndicatorShown(False)
        self._render_report()
        self.toastRequested.emit(f"↩ Przywrócono {len(restored_entries)} pozycji na czystą listę")

    def _current_kept_entries(self) -> list[CleanedPerfumeEntry]:
        out: list[CleanedPerfumeEntry] = []
        for row, entry in enumerate(self._report.kept):
            if self._kept_table.isRowHidden(row):
                continue
            cell = self._kept_table.item(row, 0)
            name = cell.text().strip() if cell else entry.clean_name
            if name:
                entry.clean_name = name
                entry.search_query = name
                out.append(entry)
        return out

    def _copy_kept_names(self) -> None:
        entries = self._selected_or_all_kept()
        if not entries:
            return
        cb = QApplication.clipboard()
        if cb is None:
            self.toastRequested.emit("⚠ Schowek systemowy jest niedostępny")
            return
        cb.setText("\n".join(e.clean_name for e in entries))
        self.toastRequested.emit(f"✓ Skopiowano {len(entries)} oczyszczonych nazw do schowka")

    def _export_kept_list(self) -> None:
        entries = self._selected_or_all_kept()
        if not entries:
            return
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Eksportuj czystą listę (bez duplikatów)",
            "czysta_lista_sklep.txt",
            "Plik tekstowy (*.txt);;Plik JSON (*.json);;Arkusz CSV (*.csv)",
        )
        if not path:
            return
        temp_perfumes = [
            Perfume(
                name=e.clean_name,
                raw_input=e.raw_line,
                volume=e.extracted_volume,
                item_kind=e.extracted_kind,
                price=e.extracted_price,
                concentration=e.extracted_concentration,
                fragrantica_url=e.extracted_fragrantica_url,
                parfumo_url=e.extracted_parfumo_url,
                perfumehub_url=e.extracted_perfumehub_url,
                list_type="wishlist",
            )
            for e in entries
        ]
        ext = Path(path).suffix.lower().lstrip(".")
        if not ext:
            ext = "json" if "json" in selected_filter.lower() else ("csv" if "csv" in selected_filter.lower() else "txt")
            path = f"{path}.{ext}"
            if Path(path).exists():
                reply = show_plain_message(
                    self,
                    "Nadpisać istniejący plik?",
                    f"Plik „{Path(path).name}” już istnieje. Czy chcesz go zastąpić?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
        tmpl = "names" if ext == "txt" else "full"
        try:
            save_export(temp_perfumes, path, ext, template=tmpl)
            self.toastRequested.emit(f"✓ Wyeksportowano {len(entries)} pozycji do {Path(path).name}")
        except (OSError, ValueError) as exc:
            show_plain_message(
                self,
                "Błąd eksportu",
                f"Nie udało się zapisać pliku:\n{exc}",
                icon=QMessageBox.Icon.Critical,
            )

    def _add_kept_to_wishlist(self) -> None:
        raw_entries = self._selected_or_all_kept()
        if not raw_entries:
            return
        entries = self._filter_dedupe_duplicates(raw_entries, "wishlist")
        if not entries:
            return
        for e in entries:
            self._dedupe_added_keys.add(self._dedupe_entry_key(e))
        self._render_report()
        self.addEntriesToWishlist.emit(entries, self._chk_enrich_wl.isChecked())

    def clear_dedupe_after_save(self) -> None:
        """Czyści wejście, raport, flagi ręcznych poprawek i filtry robocze deduplikacji po pełnym zapisie."""
        saved_keys = set(getattr(self, "_last_saved_dedupe_keys", set()) or set())
        is_full = bool(getattr(self, "_last_saved_dedupe_is_full", True))
        self._last_saved_dedupe_keys = set()
        self._last_saved_dedupe_is_full = True
        if not is_full:
            self._dedupe_added_keys.update(saved_keys)
            self._render_report()
            return
        if self._store_input.toPlainText().strip() or self._report.kept or self._report.removed:
            self._push_dedupe_undo()
        self._store_input.clear()
        self._report = DeduplicationReport()
        self._dedupe_has_manual_edits = False
        self._dedupe_added_keys.clear()
        if hasattr(self, "_kept_search"):
            self._kept_search.blockSignals(True)
            self._kept_search.clear()
            self._kept_search.blockSignals(False)
        if hasattr(self, "_removed_search"):
            self._removed_search.blockSignals(True)
            self._removed_search.clear()
            self._removed_search.blockSignals(False)
        if hasattr(self, "_removed_source_combo"):
            self._removed_source_combo.blockSignals(True)
            self._removed_source_combo.setCurrentIndex(0)
            self._removed_source_combo.blockSignals(False)
        self._render_report()

    def _save_kept_to_shop(self) -> None:
        entries = self._selected_or_all_kept()
        if not entries:
            return
        target_shop_id: int | None = None
        new_shop_name = ""
        replace_existing = False
        if self._get_shops is not None:
            dlg = SaveToShopTargetDialog(
                self._get_shops(),
                active_shop_id=self._get_active_shop_id() if self._get_active_shop_id else None,
                item_count=len(entries),
                parent=self,
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            target_shop_id = dlg.selected_shop_id
            new_shop_name = dlg.new_shop_name
            replace_existing = dlg.replace_existing
        self._last_saved_dedupe_is_full = len(entries) >= len(self._report.kept)
        self._last_saved_dedupe_keys = {self._dedupe_entry_key(e) for e in entries}
        self.saveEntriesToShop.emit(
            entries,
            replace_existing,
            self._chk_enrich_wl.isChecked(),
            target_shop_id,
            new_shop_name,
        )
