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

from src.collection_filter import filter_perfumes
from src.deduplicator import DeduplicationReport, PerfumeMatchIndex, deduplicate_store_list
from src.enrichment import open_external_url
from src.exporter import save_export
from src.models import ITEM_KINDS, VALID_TIERS, CleanedPerfumeEntry, Perfume, Shop, UserProfile
from src.name_cleaner import clean_perfume_line
from src.ui.batch_action_bar import BatchActionBar
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.filter_options import (
    GENDER_FILTER_OPTIONS,
    SEASON_FILTER_OPTIONS,
    TIME_OF_DAY_FILTER_OPTIONS,
    populate_combo_options,
    sort_perfumes_by_key,
    sync_dynamic_combo_items,
)
from src.ui.shop_dialogs import SaveToShopTargetDialog
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    DraggablePerfumeList,
    FlowLayout,
    build_fetch_menu,
    clear_layout_widgets,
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
        haystack_cache: dict[int, str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_owned = get_owned_cb
        self._get_wishlist = get_wishlist_cb
        self._get_match_index = get_match_index_cb
        self._get_shops = get_shops_cb
        self._get_active_shop_id = get_active_shop_id_cb
        self._haystack_cache: dict[int, str] = haystack_cache if haystack_cache is not None else {}
        self._palette = palette
        self._report = DeduplicationReport()
        self._all_wishlist: list[Perfume] = []
        self._wl_saved_views: list[dict[str, str]] = []
        self._wl_chip_entries: list[tuple[QPushButton, dict[str, str]]] = []
        self._updating_kept_table = False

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

        self._chk_rm_wishlist = QCheckBox("Usuń też perfumy już zapisane na mojej Liście Życzeń")
        self._chk_rm_wishlist.setChecked(True)
        self._chk_rm_wishlist.toggled.connect(self._rerun_dedupe_if_has_input)
        self._chk_rm_internal = QCheckBox("Usuń powtórzenia wewnątrz samej listy sklepowej (np. 2ml i 100ml)")
        self._chk_rm_internal.setChecked(True)
        self._chk_rm_internal.toggled.connect(self._rerun_dedupe_if_has_input)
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

        self._kept_table = QTableWidget(0, 5)
        self._kept_table.setHorizontalHeaderLabels(["Czysta nazwa", "Pojemność", "Cena", "zł/100ml", "Oryginał ze sklepu"])
        self._kept_table.setAlternatingRowColors(True)
        self._kept_table.verticalHeader().setVisible(False)
        kh = self._kept_table.horizontalHeader()
        kh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        kh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self._kept_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._kept_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._kept_table.itemChanged.connect(self._on_kept_item_changed)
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
        kept_actions_1.addWidget(self._btn_copy_clean)
        kept_actions_1.addWidget(self._btn_export_clean)
        kept_actions_1.addWidget(self._btn_remove_kept)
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
        self._btn_restore = QPushButton("↩ Przywróć zaznaczone")
        self._btn_restore.setToolTip("Przenosi zaznaczone wiersze (możesz zaznaczyć wiele z Ctrl/Shift) na czystą listę")
        self._btn_restore.clicked.connect(self._restore_selected_removed)
        rt.addWidget(self._removed_hdr)
        rt.addStretch()
        rt.addWidget(self._removed_search)
        rt.addWidget(self._removed_source_combo)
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
        self._wl_sort_combo.addItem("Wg Tieru (S→D)", "tier")
        self._wl_sort_combo.addItem("Wg oceny Fragrantica", "fragrantica")
        self._wl_sort_combo.addItem("Wg oceny Parfumo", "parfumo")
        self._wl_sort_combo.addItem("Wg trwałości (Parfumo / Fragr.)", "longevity")
        self._wl_sort_combo.addItem("Wg ceny za 100 ml (rosnąco)", "price_100_asc")
        self._wl_sort_combo.addItem("Wg ceny za 100 ml (malejąco)", "price_100_desc")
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
        self._wl_status_filter.addItem("Brak linku / niepobrane", "missing")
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
        self._btn_wl_clear_filters = QPushButton("✕ Wyczyść")
        self._btn_wl_clear_filters.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_wl_clear_filters.clicked.connect(self.clear_wishlist_filters)
        self._btn_wl_clear_filters.hide()
        wl_adv_row.addWidget(self._wl_tier_filter)
        wl_adv_row.addWidget(self._wl_season_filter)
        wl_adv_row.addWidget(self._wl_time_filter)
        wl_adv_row.addWidget(self._wl_gender_filter)
        wl_adv_row.addWidget(self._wl_kind_filter)
        wl_adv_row.addWidget(self._wl_status_filter)
        wl_adv_row.addWidget(self._wl_tag_filter)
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
        self.wishlist_list.selectionCountChanged.connect(self.batch_bar.set_selection_count)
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
        self._wl_view_sort_key = ""
        self._wl_sort_combo.blockSignals(True)
        self._wl_sort_combo.setCurrentIndex(0)
        self._wl_sort_combo.blockSignals(False)
        self._apply_wishlist_filter(emit_if_same_id=False)

    def _sync_wl_dynamic_filter_options(self) -> None:
        kinds = [k for k in ITEM_KINDS if k] + [p.item_kind for p in self._all_wishlist if p.item_kind]
        sync_dynamic_combo_items(self._wl_kind_filter, kinds, all_label="Forma: wszystkie")
        all_tags = [t for p in self._all_wishlist for t in (p.user_tags or [])]
        sync_dynamic_combo_items(
            self._wl_tag_filter,
            all_tags,
            all_label="Tag: wszystkie",
            item_prefix="🏷 ",
            sort_values=True,
        )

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
        active_count = sum(1 for v in (q, tier_f, season_f, time_f, gender_f, kind_f, status_f, tag_f) if v)
        is_filtered = active_count > 0

        if not is_filtered and (self._wl_was_filtered or self._wl_view_sort_key):
            self._wl_view_sort_key = ""
            self._wl_sort_combo.blockSignals(True)
            self._wl_sort_combo.setCurrentIndex(0)
            self._wl_sort_combo.blockSignals(False)
        self._wl_was_filtered = is_filtered

        if is_filtered:
            self._btn_wl_clear_filters.setText(f"✕ Wyczyść ({active_count})")
        self._btn_wl_clear_filters.setVisible(is_filtered)

        if keep_selected_id is None:
            cur = self.wishlist_list.current_perfume()
            keep_selected_id = cur.id if cur else None

        arena_map = getattr(self, "_arena_stats_by_id", {})
        base_status = status_f if status_f not in ("in_arena", "not_in_arena") else ""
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
            )
            if (q or tier_f or season_f or time_f or gender_f or kind_f or base_status or tag_f)
            else list(self._all_wishlist)
        )
        if status_f == "in_arena":
            shown = [
                p for p in shown
                if p.id is not None and (st := arena_map.get(int(p.id))) is not None and getattr(st, "sessions_count", 0) > 0
            ]
        elif status_f == "not_in_arena":
            shown = [
                p for p in shown
                if p.id is None or (st := arena_map.get(int(p.id))) is None or getattr(st, "sessions_count", 0) == 0
            ]
        if is_filtered and self._wl_view_sort_key:
            if self._wl_view_sort_key == "arena":
                shown = sorted(
                    shown,
                    key=lambda p: (
                        (st := arena_map.get(int(p.id)) if p.id is not None else None) is None
                        or getattr(st, "sessions_count", 0) <= 0,
                        -(float(getattr(st, "display_score", 0.0)) if st is not None else 0.0),
                        p.rank_position,
                    ),
                )
            else:
                shown = sort_perfumes_by_key(shown, self._wl_view_sort_key)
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

        self.wishlist_list.set_reorder_enabled(not is_filtered)
        self._btn_wl_up.setEnabled(not is_filtered)
        self._btn_wl_down.setEnabled(not is_filtered)
        self._btn_wl_top.setEnabled(not is_filtered)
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

    def _wl_current_filter_config(self) -> dict[str, str]:
        return {
            "query": self._wl_search_edit.text().strip(),
            "tier": str(self._wl_tier_filter.currentData() or ""),
            "season": str(self._wl_season_filter.currentData() or ""),
            "time_of_day": str(self._wl_time_filter.currentData() or ""),
            "gender": str(self._wl_gender_filter.currentData() or ""),
            "kind": str(self._wl_kind_filter.currentData() or ""),
            "status": str(self._wl_status_filter.currentData() or ""),
            "tag": str(self._wl_tag_filter.currentData() or ""),
            "sort_key": self._wl_view_sort_key,
        }

    def _is_wl_preset_active(self, cfg: dict[str, str]) -> bool:
        cur = self._wl_current_filter_config()
        keys = ("query", "tier", "season", "time_of_day", "gender", "kind", "status", "tag")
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
            btn.setToolTip("Kliknij, aby zastosować zapisany widok Listy Życzeń (PPM: edycja / nadpisanie / usunięcie)")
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
        menu.addSeparator()
        act_del = menu.addAction(f"🗑 Usuń widok „{escape_qt_mnemonic(view_name)}”")
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen == act_rename:
            self._rename_wl_view(index)
        elif chosen == act_overwrite:
            self._overwrite_wl_view(index)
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
        if any(v.get("name") == clean_name for v in self._wl_saved_views):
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
        self._wl_saved_views = [v for v in self._wl_saved_views if v.get("name") != clean_name]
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
        if any(i != index and v.get("name") == clean_name for i, v in enumerate(self._wl_saved_views)):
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
        self._wl_saved_views = [v for i, v in enumerate(self._wl_saved_views) if i == index or v.get("name") != clean_name]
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
        if self._wl_has_active_filters():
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
        self._sync_wl_dynamic_filter_options()
        self.wishlist_list.update_perfume_item(perfume)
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
        self._sync_wl_dynamic_filter_options()
        self.wishlist_list.update_perfume_items(by_id.values())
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

    def _insert_sample(self) -> None:
        self._store_input.setPlainText(SAMPLE_STORE_LIST)
        self.run_deduplication()

    def _clear_store_input(self) -> None:
        self._store_input.clear()
        self._report = DeduplicationReport()
        self._render_report()

    def run_deduplication(self) -> None:
        raw = self._store_input.toPlainText()
        if not raw.strip():
            self._report = DeduplicationReport()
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
                owned,
                wishlist_perfumes=wishlist,
                remove_wishlist_duplicates=self._chk_rm_wishlist.isChecked(),
                remove_internal_duplicates=self._chk_rm_internal.isChecked(),
                mode=mode,
            )
            self._render_report()
        finally:
            if has_app:
                QApplication.restoreOverrideCursor()

    def _rerun_dedupe_if_has_input(self) -> None:
        if self._store_input.toPlainText().strip():
            self.run_deduplication()

    def _paste_store_input(self) -> None:
        cb = QApplication.clipboard()
        txt = cb.text() if cb is not None else ""
        if not txt.strip():
            self.toastRequested.emit("Schowek jest pusty")
            return
        self._store_input.setPlainText(txt)
        self.run_deduplication()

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
            content = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            show_plain_message(self, "Błąd odczytu pliku", str(exc), icon=QMessageBox.Icon.Warning)
            return
        self._store_input.setPlainText(content)
        self.run_deduplication()

    def _on_kept_item_changed(self, item: QTableWidgetItem) -> None:
        """Na bieżąco zapisuje ręczne poprawki nazw, pojemności i cen z _kept_table do self._report.kept."""
        if self._updating_kept_table:
            return
        row = item.row()
        if not (0 <= row < len(self._report.kept)):
            return
        col = item.column()
        entry = self._report.kept[row]
        if col == 0:
            name = item.text().strip()
            entry.clean_name = name
            entry.search_query = name
        elif col == 1:
            vol = item.text().strip()
            entry.extracted_volume = "" if vol == "—" else vol
            self._refresh_kept_row_p100(row)
        elif col == 2:
            pr = item.text().strip()
            entry.extracted_price = "" if pr == "—" else pr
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
            it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._kept_table.setItem(row, 3, it)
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

    def _add_kept_to_owned(self) -> None:
        entries = self._selected_or_all_kept()
        if not entries:
            return
        self.addEntriesToOwned.emit(entries, self._chk_enrich_wl.isChecked())
        win = self.window()
        if hasattr(win, "show_toast"):
            win.show_toast(
                f"✓ Wysłano {len(entries)} pozycji do Mojej Kolekcji.",
                duration_ms=7000,
                action_label="🧹 Wyczyść listę roboczą",
                on_action=self.clear_dedupe_after_save,
            )
        else:
            self.toastRequested.emit(
                f"✓ Wysłano {len(entries)} pozycji do Mojej Kolekcji (lista robocza zachowana — możesz użyć „Wyczyść”)."
            )

    def _render_report(self) -> None:
        kept = self._report.kept
        removed = self._report.removed

        self._updating_kept_table = True
        self._kept_table.setUpdatesEnabled(False)
        try:
            self._kept_table.setRowCount(len(kept))
            for row, entry in enumerate(kept):
                self._kept_table.setItem(row, 0, QTableWidgetItem(entry.clean_name))
                self._kept_table.setItem(row, 1, QTableWidgetItem(entry.extracted_volume))
                self._kept_table.setItem(row, 2, QTableWidgetItem(entry.extracted_price))
                p100 = self._compute_entry_price_per_100ml(entry)
                i_p100 = QTableWidgetItem(f"{p100:.0f} zł" if p100 is not None else "—")
                i_p100.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                i_p100.setFlags(i_p100.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._kept_table.setItem(row, 3, i_p100)
                i_raw = QTableWidgetItem(entry.raw_line)
                i_raw.setFlags(i_raw.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._kept_table.setItem(row, 4, i_raw)
        finally:
            self._updating_kept_table = False
            self._kept_table.setUpdatesEnabled(True)
        self._apply_kept_table_filter()

        self._removed_hdr.setText(
            f"3. Usunięte duplikaty ({len(removed)}: kolekcja {self._report.removed_owned_count}, "
            f"życzenia {self._report.removed_wishlist_count}, listy {self._report.removed_internal_count})"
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
        q = self._removed_search.text().strip().casefold()
        src = str(self._removed_source_combo.currentData() or "")
        for row, match in enumerate(self._report.removed):
            src_ok = (not src) or (match.match_source == src)
            hay = f"{match.entry.clean_name} {match.matched_against} {match.reason}".casefold()
            q_ok = (not q) or (q in hay)
            self._removed_table.setRowHidden(row, not (src_ok and q_ok))

    def _remove_selected_kept_rows(self) -> None:
        sm = self._kept_table.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}, reverse=True) if sm is not None else []
        if not rows:
            cur = self._kept_table.currentRow()
            if cur >= 0:
                rows = [cur]
        removed = 0
        for row in rows:
            if 0 <= row < len(self._report.kept):
                self._report.kept.pop(row)
                removed += 1
        if removed:
            self._render_report()
            self.toastRequested.emit(f"🗑 Usunięto {removed} pozycji z czystej listy")

    def _apply_kept_table_filter(self) -> None:
        from src.models import parse_price_pln  # noqa: PLC0415

        q = self._kept_search.text().strip().casefold() if hasattr(self, "_kept_search") else ""
        visible_cnt = 0
        total_pln = 0.0
        for row, entry in enumerate(self._report.kept):
            hay = f"{entry.clean_name} {entry.extracted_volume} {entry.extracted_price} {entry.raw_line}".casefold()
            hide = bool(q and q not in hay)
            self._kept_table.setRowHidden(row, hide)
            if not hide:
                visible_cnt += 1
                pr = parse_price_pln(entry.extracted_price)
                if pr is not None:
                    total_pln += pr
        price_part = f" · ~{total_pln:.0f} zł" if total_pln > 0 else ""
        cnt_part = f"{visible_cnt}/{len(self._report.kept)}" if q else str(len(self._report.kept))
        self._kept_hdr.setText(f"2. Czysta lista — NIE masz tych perfum ({cnt_part}{price_part})")

    def _update_clean_buttons(self) -> None:
        has_kept = len(self._report.kept) > 0
        self._btn_copy_clean.setEnabled(has_kept)
        self._btn_export_clean.setEnabled(has_kept)
        if hasattr(self, "_btn_remove_kept"):
            self._btn_remove_kept.setEnabled(has_kept)
        self._btn_save_shop.setEnabled(has_kept)
        if hasattr(self, "_btn_add_owned"):
            self._btn_add_owned.setEnabled(has_kept)
        self._btn_add_wl.setEnabled(has_kept)
        self._btn_restore.setEnabled(len(self._report.removed) > 0)

    def _restore_selected_removed(self) -> None:
        """Przywraca wszystkie zaznaczone wiersze (obsługa wielokrotnego zaznaczenia z Ctrl/Shift)."""
        selected_rows = sorted({idx.row() for idx in self._removed_table.selectionModel().selectedRows()}, reverse=True)
        if not selected_rows:
            cur = self._removed_table.currentRow()
            if cur >= 0:
                selected_rows = [cur]
        restored_entries = [
            self._report.removed.pop(row).entry
            for row in selected_rows
            if 0 <= row < len(self._report.removed)
        ]
        if not restored_entries:
            return
        self._report.kept.extend(reversed(restored_entries))
        self._report.kept.sort(key=lambda e: (e.source_line_no <= 0, e.source_line_no))
        self._render_report()
        self.toastRequested.emit(f"↩ Przywrócono {len(restored_entries)} pozycji na czystą listę")

    def _current_kept_entries(self) -> list[CleanedPerfumeEntry]:
        out: list[CleanedPerfumeEntry] = []
        for row, entry in enumerate(self._report.kept):
            cell = self._kept_table.item(row, 0)
            name = cell.text().strip() if cell else entry.clean_name
            if name:
                entry.clean_name = name
                entry.search_query = name
                out.append(entry)
        return out

    def _copy_kept_names(self) -> None:
        entries = self._current_kept_entries()
        if not entries:
            return
        cb = QApplication.clipboard()
        if cb is None:
            self.toastRequested.emit("⚠ Schowek systemowy jest niedostępny")
            return
        cb.setText("\n".join(e.clean_name for e in entries))
        self.toastRequested.emit(f"✓ Skopiowano {len(entries)} oczyszczonych nazw do schowka")

    def _export_kept_list(self) -> None:
        entries = self._current_kept_entries()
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
        tmpl = "names" if ext in ("txt", "json") else "full"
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
        entries = self._current_kept_entries()
        if not entries:
            return
        self.addEntriesToWishlist.emit(entries, self._chk_enrich_wl.isChecked())
        win = self.window()
        if hasattr(win, "show_toast"):
            win.show_toast(
                f"✓ Wysłano {len(entries)} pozycji na Listę Życzeń.",
                duration_ms=7000,
                action_label="🧹 Wyczyść listę roboczą",
                on_action=self.clear_dedupe_after_save,
            )
        else:
            self.toastRequested.emit(
                f"✓ Wysłano {len(entries)} pozycji na Listę Życzeń (lista robocza zachowana — możesz użyć „Wyczyść”)."
            )
        self._subtabs.setCurrentIndex(1)

    def clear_dedupe_after_save(self) -> None:
        """Czyści wejście i raport deduplikacji po pomyślnym zapisie oferty do sklepu."""
        self._store_input.clear()
        self._report = DeduplicationReport()
        self._render_report()

    def _save_kept_to_shop(self) -> None:
        entries = self._current_kept_entries()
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
        self.saveEntriesToShop.emit(
            entries,
            replace_existing,
            self._chk_enrich_wl.isChecked(),
            target_shop_id,
            new_shop_name,
        )
