"""Zakładka: Lista Życzeń (Chcę Mieć) oraz Filtr Listy ze Sklepu (Usuwanie Duplikatów z Kolekcją)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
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
    QLabel,
    QLineEdit,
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
from src.models import CleanedPerfumeEntry, Perfume, Shop, UserProfile
from src.name_cleaner import clean_perfume_line
from src.ui.batch_action_bar import BatchActionBar
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.shop_dialogs import SaveToShopTargetDialog
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    DraggablePerfumeList,
    build_fetch_menu,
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
    saveEntriesToShop = Signal(list, bool, bool, object, str)  # entries, replace, auto_enrich, shop_id, new_shop_name
    wishlistOrderChanged = Signal(list)
    wishlistUserFieldsChanged = Signal(object)
    wishlistRefreshRequested = Signal(object, str)
    wishlistManageLinksRequested = Signal(object)
    wishlistDeleteRequested = Signal(object)
    wishlistMoveToOwned = Signal(object)
    wishlistCopyToTargetRequested = Signal(object, str, object)  # Perfume, target_list, target_shop_id | None
    wishlistContextMenuRequested = Signal(object, object)
    wishlistSimilarClicked = Signal(str)
    enrichAllWishlistRequested = Signal()
    enrichPerfumeHubRequested = Signal()
    syncParfumoRequested = Signal()
    extractRawLinksRequested = Signal()
    shoppingCartRequested = Signal()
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
        btn_sample = QPushButton("Przykład sklepu")
        btn_sample.clicked.connect(self._insert_sample)
        btn_clear = QPushButton("Wyczyść")
        btn_clear.clicked.connect(self._clear_store_input)
        lt.addWidget(l_hdr)
        lt.addStretch()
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
        mode_row.addWidget(m_lbl)
        mode_row.addWidget(self._mode_combo, 1)
        lf.addLayout(mode_row)

        self._chk_rm_wishlist = QCheckBox("Usuń też perfumy już zapisane na mojej Liście Życzeń")
        self._chk_rm_wishlist.setChecked(True)
        self._chk_rm_internal = QCheckBox("Usuń powtórzenia wewnątrz samej listy sklepowej (np. 2ml i 100ml)")
        self._chk_rm_internal.setChecked(True)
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

        self._kept_table = QTableWidget(0, 4)
        self._kept_table.setHorizontalHeaderLabels(["Czysta nazwa", "Pojemność", "Cena", "Oryginał ze sklepu"])
        self._kept_table.setAlternatingRowColors(True)
        self._kept_table.verticalHeader().setVisible(False)
        kh = self._kept_table.horizontalHeader()
        kh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        kh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._kept_table.itemChanged.connect(self._on_kept_item_changed)
        kl.addWidget(self._kept_table, 1)

        kept_actions_1 = QHBoxLayout()
        kept_actions_1.setSpacing(8)
        self._btn_copy_clean = QPushButton("📋 Kopiuj czyste nazwy")
        self._btn_copy_clean.clicked.connect(self._copy_kept_names)
        self._btn_export_clean = QPushButton("💾 Eksportuj czystą listę...")
        self._btn_export_clean.clicked.connect(self._export_kept_list)
        kept_actions_1.addWidget(self._btn_copy_clean)
        kept_actions_1.addWidget(self._btn_export_clean)
        kept_actions_1.addStretch()
        kl.addLayout(kept_actions_1)

        kept_actions_2 = QHBoxLayout()
        kept_actions_2.setSpacing(10)
        self._chk_enrich_wl = QCheckBox("Pobierz dane z sieci (Fragrantica / Parfumo / PerfumeHub)")
        self._chk_enrich_wl.setChecked(True)
        self._btn_save_shop = QPushButton("🛒 Zapisz do sklepu...")
        self._btn_save_shop.setToolTip("Wybierz istniejący sklep lub utwórz nowy (np. dv44) dla tej oczyszczonej listy")
        self._btn_save_shop.clicked.connect(self._save_kept_to_shop)
        self._btn_add_wl = QPushButton("⭐ Dodaj do Listy Życzeń")
        self._btn_add_wl.setProperty("variant", "primary")
        self._btn_add_wl.clicked.connect(self._add_kept_to_wishlist)
        kept_actions_2.addWidget(self._chk_enrich_wl)
        kept_actions_2.addStretch()
        kept_actions_2.addWidget(self._btn_save_shop)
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
        self._btn_restore = QPushButton("↩ Przywróć zaznaczone")
        self._btn_restore.setToolTip("Przenosi zaznaczone wiersze (możesz zaznaczyć wiele z Ctrl/Shift) na czystą listę")
        self._btn_restore.clicked.connect(self._restore_selected_removed)
        rt.addWidget(self._removed_hdr)
        rt.addStretch()
        rt.addWidget(self._btn_restore)
        rml.addLayout(rt)

        self._removed_table = QTableWidget(0, 4)
        self._removed_table.setHorizontalHeaderLabels(["Ze sklepu (oczyszczone)", "Dopasowano do", "Powód usunięcia", "Pewność"])
        self._removed_table.setAlternatingRowColors(True)
        self._removed_table.verticalHeader().setVisible(False)
        self._removed_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._removed_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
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
                on_perfumehub=self.enrichPerfumeHubRequested.emit,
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

        wl_filter_row.addWidget(self._wl_search_edit, 1)
        wl_filter_row.addWidget(self._btn_wl_up)
        wl_filter_row.addWidget(self._btn_wl_down)
        wl_filter_row.addWidget(self._btn_wl_top)
        wll.addLayout(wl_filter_row)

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
        self._store_input.clear()
        self._report = DeduplicationReport()
        self._render_report()

    def show_wishlist_subtab(self) -> None:
        self._subtabs.setCurrentIndex(1)

    def is_wishlist_subtab_active(self) -> bool:
        return self._subtabs.currentIndex() == 1

    def focus_wishlist_search(self) -> None:
        self._subtabs.setCurrentIndex(1)
        self._wl_search_edit.setFocus()
        self._wl_search_edit.selectAll()

    def focus_quick_add(self) -> None:
        self._subtabs.setCurrentIndex(1)
        self._wl_quick_add.setFocus()
        self._wl_quick_add.selectAll()

    def select_wishlist_perfume(self, perfume_id: int) -> bool:
        self._subtabs.setCurrentIndex(1)
        self._wl_search_timer.stop()
        if self._wl_search_edit.text():
            self._wl_search_edit.blockSignals(True)
            self._wl_search_edit.clear()
            self._wl_search_edit.blockSignals(False)
            self._apply_wishlist_filter(keep_selected_id=perfume_id, emit_if_same_id=True)
        return self.wishlist_list.select_by_id(perfume_id)

    def load_wishlist(self, perfumes: list[Perfume], keep_selected_id: int | None = None) -> None:
        self._all_wishlist = list(perfumes)
        self._subtabs.setTabText(1, f"⭐ Moja Lista Życzeń ({len(perfumes)})")
        self._apply_wishlist_filter(keep_selected_id=keep_selected_id, emit_if_same_id=True)

    def _apply_wishlist_filter(self, *, keep_selected_id: int | None = None, emit_if_same_id: bool = False) -> None:
        q = self._wl_search_edit.text().strip()
        is_filtered = bool(q)
        if keep_selected_id is None:
            cur = self.wishlist_list.current_perfume()
            keep_selected_id = cur.id if cur else None

        shown = (
            filter_perfumes(self._all_wishlist, query=q, haystack_cache=self._haystack_cache)
            if is_filtered
            else list(self._all_wishlist)
        )
        if is_filtered:
            self.wishlist_list.set_empty_state(
                "Brak pozycji pasujących do wyszukiwania",
                "Wyczyść pole wyszukiwania powyżej, aby zobaczyć całą Listę Życzeń.",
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

        if is_filtered:
            self._wl_hint.setText(
                f"🔎 Filtr Listy Życzeń ({len(shown)}/{len(self._all_wishlist)}). Wyczyść szukanie, aby zmieniać kolejność."
            )
        else:
            self._wl_hint.setText(
                "💡 Przeciągaj perfumy jak klocki, użyj Ctrl/Shift do edycji zbiorczej. Kliknij „Mam! Do Kolekcji”, gdy kupisz zapach."
            )

        self.wishlist_list.load_perfumes(shown, keep_selected_id=keep_selected_id, emit_if_same_id=emit_if_same_id)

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

    def _on_kept_item_changed(self, item: QTableWidgetItem) -> None:
        """Na bieżąco zapisuje ręczne poprawki nazw z kolumny 0 do self._report.kept (1.6)."""
        if self._updating_kept_table or item.column() != 0:
            return
        row = item.row()
        if 0 <= row < len(self._report.kept):
            name = item.text().strip()
            self._report.kept[row].clean_name = name
            self._report.kept[row].search_query = name

    def _render_report(self) -> None:
        kept = self._report.kept
        removed = self._report.removed

        self._updating_kept_table = True
        self._kept_table.setUpdatesEnabled(False)
        try:
            self._kept_table.setRowCount(len(kept))
            for row, entry in enumerate(kept):
                self._kept_table.setItem(row, 0, QTableWidgetItem(entry.clean_name))
                i_vol = QTableWidgetItem(entry.extracted_volume or "—")
                i_vol.setFlags(i_vol.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._kept_table.setItem(row, 1, i_vol)
                i_pr = QTableWidgetItem(entry.extracted_price or "—")
                i_pr.setFlags(i_pr.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._kept_table.setItem(row, 2, i_pr)
                i_raw = QTableWidgetItem(entry.raw_line)
                i_raw.setFlags(i_raw.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._kept_table.setItem(row, 3, i_raw)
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
        self._btn_save_shop.setEnabled(has_kept)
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
        self._store_input.clear()
        self._report = DeduplicationReport()
        self._render_report()
        self._subtabs.setCurrentIndex(1)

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
        self._store_input.clear()
        self._report = DeduplicationReport()
        self._render_report()
