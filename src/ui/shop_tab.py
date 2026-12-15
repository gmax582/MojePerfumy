"""Zakładka „Sklepy” — obsługa wielu nazwanych sklepów/sprzedawców (np. dv44) per profil."""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import filter_perfumes, normalize_search_text
from src.deduplicator import PerfumeMatchIndex
from src.enrichment import open_external_url
from src.models import ITEM_KINDS, Perfume, Shop, UserProfile, effective_offer_price_per_100ml, parse_price_pln, parse_volume_ml
from src.profile_compare import (
    build_accord_vector,
    build_note_vector,
    score_candidate_recommendation,
)
from src.ui.batch_action_bar import BatchActionBar
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.filter_options import (
    GENDER_FILTER_OPTIONS,
    SEASON_FILTER_OPTIONS,
    TIME_OF_DAY_FILTER_OPTIONS,
    populate_combo_options,
)
from src.ui.shop_dialogs import (
    ALL_SHOPS_ID,
    NEW_SHOP_SENTINEL,
    PasteShopOfferDialog,
    PasteShopOfferResult,
    SaveToShopTargetDialog,
    ShopEditorDialog,
)
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    DraggablePerfumeList,
    build_fetch_menu,
    set_plain_text_format,
    show_plain_message,
)

__all__ = [
    "ALL_SHOPS_ID",
    "NEW_SHOP_SENTINEL",
    "PasteShopOfferDialog",
    "PasteShopOfferResult",
    "SaveToShopTargetDialog",
    "ShopEditorDialog",
    "ShopTab",
]


def _effective_price_per_100ml(p: Perfume) -> float | None:
    """Zwraca cenę za 100 ml wyliczoną z oferty sklepowej (cena/pojemność) lub z PerfumeHub.pl."""
    return effective_offer_price_per_100ml(p)


class ShopTab(QWidget):
    """Zakładka Sklepy: wiele nazwanych sklepów/sprzedawców per profil, widok wspólny, ceny/100ml i filtry."""

    shopSelected = Signal(object)  # int (shop_id > 0 lub ALL_SHOPS_ID == -1) lub None
    createShopRequested = Signal(str, str)  # name, notes
    editShopRequested = Signal(int, str, str)  # shop_id, name, notes
    deleteShopRequested = Signal(int)  # shop_id

    quickAddRequested = Signal(str)
    pasteOfferSubmitted = Signal(list, bool, bool, object, str)  # entries, replace, enrich, target_shop_id, new_shop_name
    clearOfferRequested = Signal()
    enrichMissingRequested = Signal()
    enrichPerfumeHubRequested = Signal()
    syncParfumoRequested = Signal()
    extractRawLinksRequested = Signal()
    orderChanged = Signal(list)
    userFieldsChanged = Signal(object)
    refreshRequested = Signal(object, str)
    manageLinksRequested = Signal(object)
    deleteRequested = Signal(object)
    moveToTargetListRequested = Signal(object, str)  # Perfume, 'owned' | 'wishlist'
    copyToTargetRequested = Signal(object, str, object)  # Perfume, target_list, target_shop_id | None
    contextMenuRequested = Signal(object, object)
    similarPerfumeClicked = Signal(str)
    shoppingCartRequested = Signal()

    def __init__(
        self,
        get_owned_cb: Callable[[], list[Perfume]],
        get_wishlist_cb: Callable[[], list[Perfume]],
        *,
        get_match_index_cb: Callable[[str], PerfumeMatchIndex] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_owned = get_owned_cb
        self._get_wishlist = get_wishlist_cb
        self._get_match_index = get_match_index_cb
        self._palette = palette
        self._all_shop: list[Perfume] = []
        self._last_shown: list[Perfume] = []
        self._shops: list[Shop] = []
        self._active_shop_id: int | None = None
        self._haystack_cache: dict[int, str] = {}
        self._taste_cache_sig: tuple[tuple[int | None, int, float, str, int, int], ...] | None = None
        self._taste_cache_val: tuple[dict[str, float], dict[str, float], float, float, float] | None = None
        self._taste_score_cache: dict[int, int] = {}

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 14, 20, 16)
        layout.setSpacing(10)

        # Pasek wyboru i zarządzania wieloma sklepami / sprzedawcami
        shop_bar_frame = QFrame()
        shop_bar_frame.setProperty("card", "subtle")
        sbl = QVBoxLayout(shop_bar_frame)
        sbl.setContentsMargins(12, 8, 12, 8)
        sbl.setSpacing(4)

        shop_row = QHBoxLayout()
        shop_row.setSpacing(8)

        shop_lbl = QLabel("🏪 Sklep:")
        shop_lbl.setStyleSheet("font-weight: 700; background: transparent;")

        self.shop_combo = QComboBox()
        self.shop_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.shop_combo.setMinimumContentsLength(18)
        self.shop_combo.currentIndexChanged.connect(self._on_shop_combo_changed)

        self._btn_new_shop = QPushButton("＋ Nowy sklep")
        self._btn_new_shop.setToolTip("Dodaj nowy sklep lub sprzedawcę (np. dv44)")
        self._btn_new_shop.clicked.connect(self._open_create_shop_dialog)

        self._btn_edit_shop = QPushButton("✎ Zmień nazwę")
        self._btn_edit_shop.setToolTip("Zmień nazwę lub notatkę wybranego sklepu")
        self._btn_edit_shop.clicked.connect(self._open_edit_shop_dialog)
        self._btn_edit_shop.setEnabled(False)

        self._btn_delete_shop = QPushButton("✕ Usuń sklep")
        self._btn_delete_shop.setProperty("variant", "danger")
        self._btn_delete_shop.setToolTip("Trwale usuwa wybrany sklep wraz ze wszystkimi jego pozycjami")
        self._btn_delete_shop.clicked.connect(self._on_delete_shop_clicked)
        self._btn_delete_shop.setEnabled(False)

        shop_row.addWidget(shop_lbl)
        shop_row.addWidget(self.shop_combo, 1)
        shop_row.addWidget(self._btn_new_shop)
        shop_row.addWidget(self._btn_edit_shop)
        shop_row.addWidget(self._btn_delete_shop)
        sbl.addLayout(shop_row)

        self._shop_notes_lbl = set_plain_text_format(QLabel(""))
        self._shop_notes_lbl.setProperty("muted", True)
        self._shop_notes_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._shop_notes_lbl.setWordWrap(True)
        self._shop_notes_lbl.hide()
        sbl.addWidget(self._shop_notes_lbl)

        layout.addWidget(shop_bar_frame)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        self.quick_add_edit = QLineEdit()
        self.quick_add_edit.setPlaceholderText("＋ Dodaj pozycję do wybranego sklepu (np. „Dior Sauvage EDP”)...")
        self.quick_add_edit.returnPressed.connect(self._emit_quick_add)

        self._btn_quick_add = QPushButton("＋ Dodaj")
        self._btn_quick_add.clicked.connect(self._emit_quick_add)

        self._btn_paste_offer = QPushButton("📋 Wklej ofertę")
        self._btn_paste_offer.setProperty("variant", "primary")
        self._btn_paste_offer.setToolTip("Wklej cennik lub stragan do wybranego albo nowego sklepu")
        self._btn_paste_offer.clicked.connect(self._open_paste_offer_dialog)

        self._btn_enrich = QPushButton("🔍 Pobierz dane")
        self._btn_enrich.setToolTip(
            "Automatyczne pobieranie danych (Fragrantica + Parfumo + PerfumeHub), cen lub synchronizacja ocen z Parfumo"
        )
        self._btn_enrich.setMenu(
            build_fetch_menu(
                self._btn_enrich,
                on_missing=self.enrichMissingRequested.emit,
                on_perfumehub=self.enrichPerfumeHubRequested.emit,
                on_parfumo_autosync=self.syncParfumoRequested.emit,
                on_extract_raw_links=self.extractRawLinksRequested.emit,
                extract_label="🔗 Odzyskaj linki z tekstu oferty (offline)",
            )
        )

        self._btn_cart = QPushButton("🛒 Koszyk")
        self._btn_cart.setToolTip("Otwiera budżetowy planer zakupów dla ofert ze sklepów i Listy Życzeń")
        self._btn_cart.clicked.connect(self.shoppingCartRequested.emit)

        self._btn_clear_offer = QPushButton("🗑 Wyczyść ofertę")
        self._btn_clear_offer.setProperty("variant", "danger")
        self._btn_clear_offer.setToolTip("Usuwa wszystkie pozycje z aktualnie wybranego sklepu (sam sklep pozostaje)")
        self._btn_clear_offer.clicked.connect(self._on_clear_offer_clicked)
        self._btn_clear_offer.setEnabled(False)

        top_row.addWidget(self.quick_add_edit, 1)
        top_row.addWidget(self._btn_quick_add)
        top_row.addWidget(self._btn_paste_offer)
        top_row.addWidget(self._btn_enrich)
        top_row.addWidget(self._btn_cart)
        top_row.addWidget(self._btn_clear_offer)
        layout.addLayout(top_row)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(
            "🔎 Szukaj w ofercie sklepu (wiele słów, wyklucz przez -, np. „wanilia zima -oud”)..."
        )
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._search_timer.start)

        self._btn_up = QPushButton("↑")
        self._btn_up.setProperty("variant", "icon")
        self._btn_up.setToolTip("Przesuń wyżej [Alt+↑]")
        self._btn_up.setFixedWidth(36)
        self._btn_up.clicked.connect(lambda: self.shop_list.move_selected(-1))

        self._btn_down = QPushButton("↓")
        self._btn_down.setProperty("variant", "icon")
        self._btn_down.setToolTip("Przesuń niżej [Alt+↓]")
        self._btn_down.setFixedWidth(36)
        self._btn_down.clicked.connect(lambda: self.shop_list.move_selected(1))

        self._btn_top = QPushButton("#1")
        self._btn_top.setProperty("variant", "icon")
        self._btn_top.setToolTip("Przenieś na 1. miejsce")
        self._btn_top.setFixedWidth(40)
        self._btn_top.clicked.connect(lambda: self.shop_list.move_selected_to(0))

        self.sort_combo = QComboBox()
        self.sort_combo.addItem("Sortowanie: kolejność oferty", "")
        self.sort_combo.addItem("Cena za 1 ml / 100 ml (od najtańszych)", "price_100_asc")
        self.sort_combo.addItem("Cena za 1 ml / 100 ml (od najdroższych)", "price_100_desc")
        self.sort_combo.addItem("Dopasowanie do mojej kolekcji", "taste_match")
        self.sort_combo.addItem("Ocena Fragrantica (malejąco)", "fragrantica")
        self.sort_combo.addItem("Trwałość (malejąco)", "longevity")
        self.sort_combo.addItem("Alfabetycznie A→Z", "alpha")
        self.sort_combo.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        filter_row.addWidget(self.search_edit, 2)
        filter_row.addWidget(self._btn_up)
        filter_row.addWidget(self._btn_down)
        filter_row.addWidget(self._btn_top)
        filter_row.addWidget(self.sort_combo, 1)
        layout.addLayout(filter_row)

        adv_row = QHBoxLayout()
        adv_row.setSpacing(8)

        self.season_filter = QComboBox()
        populate_combo_options(self.season_filter, SEASON_FILTER_OPTIONS, all_label="Pora roku: wszystkie")
        self.season_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.time_filter = QComboBox()
        populate_combo_options(self.time_filter, TIME_OF_DAY_FILTER_OPTIONS, all_label="Pora dnia: wszystkie")
        self.time_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.gender_filter = QComboBox()
        populate_combo_options(self.gender_filter, GENDER_FILTER_OPTIONS, all_label="Płeć: wszystkie")
        self.gender_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.kind_filter = QComboBox()
        self.kind_filter.addItem("Forma: wszystkie", "")
        for k in ITEM_KINDS:
            if k:
                self.kind_filter.addItem(k, k)
        self.kind_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.status_filter = QComboBox()
        self.status_filter.addItem("Status: wszystkie", "")
        self.status_filter.addItem("Nie mam w kolekcji", "not_owned")
        self.status_filter.addItem("🔥 Okazje tańsze niż PerfumeHub", "deals_ph")
        self.status_filter.addItem("Z ceną za 100 ml", "has_price100")
        self.status_filter.addItem("Brak linku / niepobrane", "missing")
        self.status_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        for combo in (
            self.sort_combo,
            self.season_filter,
            self.time_filter,
            self.gender_filter,
            self.kind_filter,
            self.status_filter,
        ):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(10)

        self._btn_clear_filters = QPushButton("✕ Wyczyść")
        self._btn_clear_filters.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_clear_filters.clicked.connect(lambda: self.clear_all_filters(emit_if_same_id=False))
        self._btn_clear_filters.hide()

        self._btn_copy_filtered = QPushButton("📋 Kopiuj listę")
        self._btn_copy_filtered.setToolTip("Kopiuje aktualnie widoczne (przefiltrowane) pozycje sklepu do schowka")
        self._btn_copy_filtered.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_copy_filtered.clicked.connect(self._copy_shown_offers)

        adv_row.addWidget(self.season_filter, 1)
        adv_row.addWidget(self.time_filter, 1)
        adv_row.addWidget(self.gender_filter, 1)
        adv_row.addWidget(self.kind_filter, 1)
        adv_row.addWidget(self.status_filter, 1)
        adv_row.addWidget(self._btn_copy_filtered)
        adv_row.addWidget(self._btn_clear_filters)
        layout.addLayout(adv_row)

        self._hint_lbl = set_plain_text_format(
            QLabel(
                "💡 Dodaj sklepy lub sprzedawców (np. dv44), przeglądaj nuty, dodawaj linki PerfumeHub do przeliczenia "
                "za 100 ml i kopiuj wybrane pozycje na Listę Życzeń, do Kolekcji lub innych sklepów."
            )
        )
        self._hint_lbl.setProperty("muted", True)
        self._hint_lbl.setWordWrap(True)
        self._hint_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        layout.addWidget(self._hint_lbl)

        self.batch_bar = BatchActionBar(list_type="shop", parent=self)
        layout.addWidget(self.batch_bar)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        self.shop_list = DraggablePerfumeList(palette=self._palette)
        self.shop_list.orderChanged.connect(self.orderChanged.emit)
        self.shop_list.perfumeSelected.connect(self._on_selected)
        self.shop_list.perfumeDoubleClicked.connect(self._on_double_clicked)
        self.shop_list.contextMenuRequested.connect(self.contextMenuRequested.emit)
        self.shop_list.selectionCountChanged.connect(self.batch_bar.set_selection_count)
        self.batch_bar.clearSelectionRequested.connect(self.shop_list.clear_multi_selection)

        self.detail_panel = PerfumeDetailPanel(palette=self._palette)
        self.detail_panel.userFieldsChanged.connect(self.userFieldsChanged.emit)
        self.detail_panel.refreshRequested.connect(self.refreshRequested.emit)
        self.detail_panel.manageLinksRequested.connect(self.manageLinksRequested.emit)
        self.detail_panel.deleteRequested.connect(self.deleteRequested.emit)
        self.detail_panel.moveToTargetListRequested.connect(self.moveToTargetListRequested.emit)
        self.detail_panel.copyToTargetRequested.connect(self.copyToTargetRequested.emit)
        self.detail_panel.similarPerfumeClicked.connect(self.similarPerfumeClicked.emit)

        self.splitter.addWidget(self.shop_list)
        self.splitter.addWidget(self.detail_panel)
        self.splitter.setSizes([520, 600])
        layout.addWidget(self.splitter, 1)

    def current_shop(self) -> Shop | None:
        if self._active_shop_id is None or self._active_shop_id == ALL_SHOPS_ID:
            return None
        for shop in self._shops:
            if shop.id == self._active_shop_id:
                return shop
        return None

    def active_shop_id(self) -> int | None:
        return self._active_shop_id

    def _on_shop_combo_changed(self, _index: int) -> None:
        data = self.shop_combo.currentData()
        target_id = int(data) if isinstance(data, int) else None
        if target_id != self._active_shop_id:
            self._active_shop_id = target_id
            self.shopSelected.emit(target_id)

    def _open_create_shop_dialog(self) -> None:
        dlg = ShopEditorDialog([s.name for s in self._shops], parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_name:
            self.createShopRequested.emit(dlg.saved_name, dlg.saved_notes)

    def _open_edit_shop_dialog(self) -> None:
        shop = self.current_shop()
        if shop is None or shop.id is None:
            return
        dlg = ShopEditorDialog([s.name for s in self._shops], shop=shop, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_name:
            self.editShopRequested.emit(int(shop.id), dlg.saved_name, dlg.saved_notes)

    def _on_delete_shop_clicked(self) -> None:
        shop = self.current_shop()
        if shop is None or shop.id is None:
            return
        items_note = f" oraz wszystkie jego pozycje ({shop.item_count})" if shop.item_count > 0 else ""
        reply = show_plain_message(
            self,
            "Usuń sklep",
            f"Czy na pewno trwale usunąć sklep „{shop.name}”{items_note}?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.deleteShopRequested.emit(int(shop.id))

    def _emit_quick_add(self) -> None:
        if self._active_shop_id == ALL_SHOPS_ID:
            return
        raw = self.quick_add_edit.text().strip()
        if raw:
            self.quickAddRequested.emit(raw)

    def _open_paste_offer_dialog(self) -> None:
        cur = self.current_shop()
        dlg = PasteShopOfferDialog(
            self._get_owned(),
            self._get_wishlist(),
            existing_shop_count=cur.item_count if cur is not None else len(self._all_shop),
            existing_shop_perfumes=list(self._all_shop),
            shops=self._shops,
            active_shop_id=self._active_shop_id,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_data is not None:
            res = dlg.result_data
            self.pasteOfferSubmitted.emit(
                res.entries,
                res.replace_existing,
                res.auto_enrich,
                res.target_shop_id,
                res.new_shop_name,
            )

    def _on_clear_offer_clicked(self) -> None:
        shop = self.current_shop()
        if shop is None or not self._all_shop:
            return
        reply = show_plain_message(
            self,
            "Wyczyść ofertę sklepu",
            f"Czy na pewno usunąć wszystkie {len(self._all_shop)} pozycji ze sklepu „{shop.name}”?\n"
            "Sam sklep pozostanie pusty na liście.",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.clearOfferRequested.emit()

    def _on_selected(self, perfume: Perfume | None) -> None:
        self.detail_panel.set_perfume(perfume)

    @staticmethod
    def _on_double_clicked(perfume: Perfume) -> None:
        if perfume.primary_link:
            open_external_url(perfume.primary_link)

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.shop_list.set_palette_theme(palette)
        self.detail_panel.set_palette_theme(palette)

    def set_other_profiles(self, profiles: list[UserProfile]) -> None:
        self.batch_bar.set_other_profiles(profiles)

    def focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def focus_quick_add(self) -> None:
        if self.quick_add_edit.isEnabled():
            self.quick_add_edit.setFocus()
            self.quick_add_edit.selectAll()
        else:
            self.search_edit.setFocus()
            self.search_edit.selectAll()

    def invalidate_taste_cache(self) -> None:
        self._taste_cache_sig = None
        self._taste_cache_val = None
        self._taste_score_cache.clear()

    def reset_for_profile_switch(self) -> None:
        self._all_shop = []
        self._shops = []
        self._active_shop_id = None
        self.invalidate_taste_cache()
        self.quick_add_edit.clear()
        self.clear_all_filters(emit_if_same_id=False)

    def _sync_shop_controls(self) -> None:
        self.shop_combo.blockSignals(True)
        try:
            self.shop_combo.clear()
            if not self._shops:
                self.shop_combo.addItem("(Brak sklepów — dodaj pierwszy)", None)
                self.shop_combo.setEnabled(False)
                self._active_shop_id = None
            else:
                self.shop_combo.setEnabled(True)
                total_items = sum(s.item_count for s in self._shops)
                for s in self._shops:
                    self.shop_combo.addItem(f"{s.name} ({s.item_count})", int(s.id) if s.id is not None else None)
                if len(self._shops) >= 2:
                    self.shop_combo.insertSeparator(self.shop_combo.count())
                    self.shop_combo.addItem(f"Wszystkie sklepy razem ({total_items})", ALL_SHOPS_ID)

                target_idx = self.shop_combo.findData(self._active_shop_id)
                if target_idx < 0:
                    target_idx = 0
                    fallback_data = self.shop_combo.itemData(target_idx)
                    self._active_shop_id = int(fallback_data) if isinstance(fallback_data, int) else None
                self.shop_combo.setCurrentIndex(target_idx)
        finally:
            self.shop_combo.blockSignals(False)

        cur_shop = self.current_shop()
        is_all_view = self._active_shop_id == ALL_SHOPS_ID

        self._btn_edit_shop.setEnabled(cur_shop is not None)
        self._btn_delete_shop.setEnabled(cur_shop is not None)
        self._btn_clear_offer.setEnabled(cur_shop is not None and bool(self._all_shop))
        self._btn_enrich.setEnabled(bool(self._all_shop))

        self.quick_add_edit.setEnabled(not is_all_view)
        self._btn_quick_add.setEnabled(not is_all_view)
        if is_all_view:
            self.quick_add_edit.setPlaceholderText("Wybierz konkretny sklep powyżej, aby dodać pojedynczą pozycję...")
        elif cur_shop is not None:
            self.quick_add_edit.setPlaceholderText(
                f"＋ Dodaj pozycję do sklepu „{cur_shop.name}” (np. „Dior Sauvage EDP”)..."
            )
        else:
            self.quick_add_edit.setPlaceholderText("＋ Dodaj pozycję (utworzy domyślny sklep) lub kliknij „＋ Nowy sklep”...")

        if cur_shop is not None and cur_shop.notes:
            self._shop_notes_lbl.setText(f"📝 {cur_shop.notes}")
            self._shop_notes_lbl.show()
        else:
            self._shop_notes_lbl.hide()

        self.shop_list.set_show_shop_badges(is_all_view)
        self.detail_panel.set_available_shops(self._shops)
        self.batch_bar.set_available_shops(self._shops, current_shop_id=cur_shop.id if cur_shop else None)

    def load_shop(
        self,
        perfumes: list[Perfume],
        *,
        haystack_cache: dict[int, str],
        shops: list[Shop] | None = None,
        active_shop_id: int | None = None,
        keep_selected_id: int | None = None,
        emit_if_same_id: bool = True,
    ) -> None:
        self._all_shop = list(perfumes)
        self._haystack_cache = haystack_cache
        if shops is not None:
            self._shops = list(shops)
            self._active_shop_id = active_shop_id
        self._sync_shop_controls()
        self.apply_filter(keep_selected_id=keep_selected_id, emit_if_same_id=emit_if_same_id)

    def sync_order(self, ordered_ids: list[int]) -> None:
        """Synchronizuje wewnętrzną kolejność `_all_shop` po ręcznym przestawieniu Drag & Drop."""
        if not ordered_ids or not self._all_shop:
            return
        pos_map = {int(pid): pos for pos, pid in enumerate(ordered_ids)}
        for item in self._all_shop:
            if item.id is not None and int(item.id) in pos_map:
                item.rank_position = pos_map[int(item.id)]
        self._all_shop.sort(key=lambda x: (x.shop_id or 0, x.rank_position, x.id or 0))

    def update_perfume_in_view(
        self,
        perfume: Perfume,
        *,
        external_only: bool = False,
        sync_parfumo: bool = False,
        update_detail: bool = True,
    ) -> None:
        found = False
        for idx, item in enumerate(self._all_shop):
            if item.id == perfume.id:
                self._all_shop[idx] = perfume
                found = True
                break
        if not found:
            return
        self.shop_list.update_perfume_item(perfume)
        if update_detail and self.detail_panel.current_perfume_id() == perfume.id:
            if external_only:
                self.detail_panel.refresh_external_fields(perfume, sync_parfumo_inputs=sync_parfumo)
            else:
                self.detail_panel.set_perfume(perfume)

    def update_perfumes_in_view(
        self,
        perfumes: list[Perfume],
        *,
        external_only: bool = False,
        sync_parfumo: bool = False,
        update_detail: bool = True,
    ) -> None:
        """Wsadowo aktualizuje wiele pozycji sklepowych w O(N+K)."""
        if not perfumes:
            return
        by_id = {int(p.id): p for p in perfumes if p.id is not None}
        if not by_id:
            return
        matched: list[Perfume] = []
        for idx, item in enumerate(self._all_shop):
            if item.id is not None and int(item.id) in by_id:
                updated = by_id[int(item.id)]
                self._all_shop[idx] = updated
                matched.append(updated)
        if not matched:
            return
        self.shop_list.update_perfume_items(matched)
        cur_id = self.detail_panel.current_perfume_id()
        if update_detail and cur_id is not None and int(cur_id) in by_id:
            cur_p = by_id[int(cur_id)]
            if external_only:
                self.detail_panel.refresh_external_fields(cur_p, sync_parfumo_inputs=sync_parfumo)
            else:
                self.detail_panel.set_perfume(cur_p)

    def clear_all_filters(self, *, emit_if_same_id: bool = False) -> None:
        self._search_timer.stop()
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        for combo in (
            self.season_filter,
            self.time_filter,
            self.gender_filter,
            self.kind_filter,
            self.status_filter,
            self.sort_combo,
        ):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self.apply_filter(emit_if_same_id=emit_if_same_id)

    def _get_owned_taste_vectors(self) -> tuple[dict[str, float], dict[str, float], float, float, float]:
        owned = self._get_owned()
        sig = tuple(
            (p.id, p.rank_position, float(p.user_rating or 0.0), p.tier, len(p.accords), len(p.notes.all_notes()))
            for p in owned
        )
        if self._taste_cache_val is not None and self._taste_cache_sig == sig:
            return self._taste_cache_val
        self._taste_score_cache.clear()
        my_acc, _ = build_accord_vector(owned, weighted_by_preference=True)
        my_notes, _ = build_note_vector(owned, weighted_by_preference=True)
        my_acc_norm = math.sqrt(sum(v * v for v in my_acc.values())) if my_acc else 0.0
        max_acc = max(my_acc.values()) if my_acc else 1.0
        max_note = max(my_notes.values()) if my_notes else 1.0
        val = (my_acc, my_notes, my_acc_norm, max_acc, max_note)
        self._taste_cache_sig = sig
        self._taste_cache_val = val
        return val

    def _taste_score_for(
        self,
        p: Perfume,
        my_acc: dict[str, float],
        my_notes: dict[str, float],
        my_acc_norm: float,
        max_acc: float,
        max_note: float,
    ) -> int:
        if p.id is not None and int(p.id) in self._taste_score_cache:
            return self._taste_score_cache[int(p.id)]
        score = score_candidate_recommendation(
            p,
            my_acc,
            my_notes,
            my_acc_norm=my_acc_norm,
            max_my_acc=max_acc,
            max_my_note=max_note,
        )[0]
        if p.id is not None:
            self._taste_score_cache[int(p.id)] = score
        return score

    def _sort_items(self, items: list[Perfume], sort_key: str) -> list[Perfume]:
        if not sort_key:
            return items
        if sort_key == "price_100_asc":
            return sorted(
                items,
                key=lambda p: (
                    (val := _effective_price_per_100ml(p)) is None,
                    val if val is not None else float("inf"),
                    p.rank_position,
                ),
            )
        if sort_key == "price_100_desc":
            return sorted(
                items,
                key=lambda p: (
                    (val := _effective_price_per_100ml(p)) is None,
                    -(val if val is not None else 0.0),
                    p.rank_position,
                ),
            )
        if sort_key == "fragrantica":
            return sorted(items, key=lambda p: p.metrics.fragrantica_rating or 0.0, reverse=True)
        if sort_key == "longevity":
            return sorted(items, key=lambda p: p.metrics.effective_longevity_10() or 0.0, reverse=True)
        if sort_key == "taste_match":
            my_acc, my_notes, my_acc_norm, max_acc, max_note = self._get_owned_taste_vectors()
            return sorted(
                items,
                key=lambda p: (
                    -self._taste_score_for(p, my_acc, my_notes, my_acc_norm, max_acc, max_note),
                    -(p.metrics.fragrantica_rating or 0.0),
                    p.rank_position,
                ),
            )
        return sorted(items, key=lambda p: normalize_search_text(p.display_title))

    def apply_filter(
        self,
        _text=None,
        keep_selected_id: int | None = None,
        *,
        emit_if_same_id: bool = False,
    ) -> None:
        q = self.search_edit.text().strip()
        season_f = str(self.season_filter.currentData() or "")
        time_f = str(self.time_filter.currentData() or "")
        gender_f = str(self.gender_filter.currentData() or "")
        kind_f = str(self.kind_filter.currentData() or "")
        status_f = str(self.status_filter.currentData() or "")
        sort_key = str(self.sort_combo.currentData() or "")

        active_count = sum(1 for x in (q, season_f, time_f, gender_f, kind_f, status_f, sort_key) if x)
        is_filtered = bool(q or season_f or time_f or gender_f or kind_f or status_f)
        is_sorted = bool(sort_key)
        if active_count > 0:
            self._btn_clear_filters.setText(f"✕ Wyczyść ({active_count})")
        self._btn_clear_filters.setVisible(active_count > 0)

        if keep_selected_id is None:
            cur = self.shop_list.current_perfume()
            keep_selected_id = cur.id if cur else None

        base_status = status_f if status_f == "missing" else ""
        filtered = (
            filter_perfumes(
                self._all_shop,
                query=q,
                season_f=season_f,
                time_of_day_f=time_f,
                gender_f=gender_f,
                kind_f=kind_f,
                status_f=base_status,
                haystack_cache=self._haystack_cache,
            )
            if (q or season_f or time_f or gender_f or kind_f or base_status)
            else list(self._all_shop)
        )

        if status_f == "not_owned":
            owned_idx = (
                self._get_match_index("owned")
                if self._get_match_index is not None
                else PerfumeMatchIndex(self._get_owned())
            )
            filtered = [p for p in filtered if owned_idx.find_match(p.display_title, mode="smart") is None]
        elif status_f == "deals_ph":
            deals: list[Perfume] = []
            for p in filtered:
                ph100 = p.metrics.perfumehub_price_per_100ml
                own_pr = parse_price_pln(p.price)
                own_vol = parse_volume_ml(p.volume)
                if ph100 and ph100 > 0 and own_pr and own_vol and own_vol > 0:
                    own100 = (own_pr / own_vol) * 100.0
                    if own100 <= ph100 * 0.95:
                        deals.append(p)
            filtered = deals
        elif status_f == "has_price100":
            filtered = [p for p in filtered if _effective_price_per_100ml(p) is not None]

        shown = self._sort_items(filtered, sort_key)
        self._last_shown = shown

        cur_shop = self.current_shop()
        is_all_view = self._active_shop_id == ALL_SHOPS_ID

        if is_filtered:
            self.shop_list.set_empty_state(
                "Brak pozycji pasujących do filtrów",
                "Kliknij „✕ Wyczyść” albo zmień kryteria wyszukiwania powyżej.",
            )
        elif not self._shops:
            self.shop_list.set_empty_state(
                "Nie masz jeszcze żadnego sklepu",
                "Kliknij „＋ Nowy sklep” (np. dv44) lub „📋 Wklej ofertę”, aby dodać pierwszego sprzedawcę.",
            )
        elif cur_shop is not None:
            self.shop_list.set_empty_state(
                f"Sklep „{cur_shop.name}” jest pusty",
                "Kliknij „📋 Wklej ofertę” powyżej, dodaj pozycję ręcznie albo wyślij oczyszczoną listę z „Chcę mieć & Filtr”.",
            )
        else:
            self.shop_list.set_empty_state(
                "Brak pozycji w sklepach",
                "Wybierz sklep powyżej i kliknij „📋 Wklej ofertę”, aby dodać listę perfum.",
            )

        can_reorder = not is_filtered and not is_sorted and not is_all_view and cur_shop is not None
        self.shop_list.set_reorder_enabled(can_reorder)
        self._btn_up.setEnabled(can_reorder)
        self._btn_down.setEnabled(can_reorder)
        self._btn_top.setEnabled(can_reorder)

        if is_filtered or is_sorted:
            scope_txt = f"sklepu „{cur_shop.name}”" if cur_shop is not None else "wszystkich sklepów"
            self._hint_lbl.setText(
                f"🔎 Wyświetlono {len(shown)}/{len(self._all_shop)} pozycji z {scope_txt}. "
                "Wyczyść filtry/sortowanie, aby ręcznie przestawiać kolejność."
            )
        elif is_all_view:
            self._hint_lbl.setText(
                f"💡 Widok wszystkich sklepów ({len(self._all_shop)} poz. z {len(self._shops)} sklepów) — "
                "porównuj ceny za 100 ml lub wpisz nazwę sprzedawcy w wyszukiwarce. Wybierz konkretny sklep, aby zmieniać kolejność."
            )
        elif cur_shop is not None:
            self._hint_lbl.setText(
                f"💡 Sklep „{cur_shop.name}” — dodawaj linki PerfumeHub do przeliczenia za 100 ml, "
                "użyj Ctrl/Shift do akcji zbiorczych i przenoś wybrane na Listę Życzeń, do Kolekcji lub innego sklepu."
            )
        else:
            self._hint_lbl.setText(
                "💡 Możesz przechowywać osobne oferty wielu sprzedawców (np. dv44) — kliknij „＋ Nowy sklep” lub „📋 Wklej ofertę”."
            )

        self.shop_list.load_perfumes(
            shown,
            keep_selected_id=keep_selected_id,
            emit_if_same_id=emit_if_same_id,
        )

    def _copy_shown_offers(self) -> None:
        if not self._last_shown:
            return
        lines: list[str] = []
        for idx, p in enumerate(self._last_shown, start=1):
            vol = f" ({p.volume.strip()})" if p.volume.strip() else ""
            pr = f" — {p.price.strip()}" if p.price.strip() else ""
            shop = f" [{p.shop_name}]" if p.shop_name else ""
            lines.append(f"{idx}. {p.display_title}{vol}{pr}{shop}")
        from src.ui.widgets import copy_text_with_button_feedback  # noqa: PLC0415

        copy_text_with_button_feedback(
            self._btn_copy_filtered,
            "\n".join(lines),
            feedback_text=f"✓ Skopiowano ({len(lines)})",
            reset_text="📋 Kopiuj listę",
        )
