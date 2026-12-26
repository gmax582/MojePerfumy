"""Zakładka „Sklepy” — obsługa wielu nazwanych sklepów/sprzedawców (np. dv44) per profil."""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import filter_perfumes
from src.deduplicator import PerfumeMatchIndex
from src.enrichment import open_external_url
from src.models import ITEM_KINDS, Perfume, Shop, UserProfile, effective_offer_price_per_100ml
from src.pricing import is_perfumehub_deal
from src.profile_compare import (
    build_collection_accord_vector,
    build_collection_note_vector,
    score_candidate_recommendation,
)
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
    FlowLayout,
    build_fetch_menu,
    clear_layout_widgets,
    escape_qt_mnemonic,
    plain_tooltip,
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
    copyShopToProfileRequested = Signal(int)  # shop_id
    deleteShopRequested = Signal(int)  # shop_id

    quickAddRequested = Signal(str)
    pasteOfferSubmitted = Signal(list, bool, bool, object, str)  # entries, replace, enrich, target_shop_id, new_shop_name
    importPerfumeHubRequested = Signal()
    clearOfferRequested = Signal()
    enrichMissingRequested = Signal()
    enrichFragranticaRequested = Signal()
    enrichParfumoRequested = Signal()
    enrichPerfumeHubRequested = Signal()
    syncFragranticaRequested = Signal()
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
    dealsCenterRequested = Signal()
    orderOptimizerRequested = Signal()
    smartViewsChanged = Signal(list)  # list[dict] zapisanych presetów widoków
    seasonThresholdChanged = Signal(int)  # 40 | 50 | 60
    exportFilteredRequested = Signal(list, str)  # list[Perfume], label
    shareCardFilteredRequested = Signal(list, str)  # list[Perfume], label
    shopAutoSortRequested = Signal(str)  # sort_key (trwałe sortowanie jednego sklepu bez filtrów)
    shopUndoSortRequested = Signal()

    def __init__(
        self,
        get_owned_cb: Callable[[], list[Perfume]],
        get_wishlist_cb: Callable[[], list[Perfume]],
        *,
        get_all_shop_cb: Callable[[], list[Perfume]] | None = None,
        get_match_index_cb: Callable[[str], PerfumeMatchIndex] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_owned = get_owned_cb
        self._get_wishlist = get_wishlist_cb
        self._get_all_shop = get_all_shop_cb
        self._get_match_index = get_match_index_cb
        self._get_setting_cb = get_setting_cb
        self._set_setting_cb = set_setting_cb
        self._palette = palette
        self._all_shop: list[Perfume] = []
        self._last_shown: list[Perfume] = []
        self._shops: list[Shop] = []
        self._saved_views: list[dict[str, str]] = []
        self._saved_view_btns: list[tuple[QPushButton, dict[str, str]]] = []
        self._other_profiles: list[UserProfile] = []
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

        self._btn_edit_shop = QPushButton("✎ Edytuj sklep")
        self._btn_edit_shop.setToolTip("Zmień nazwę, notatkę, koszt wysyłki lub próg darmowej dostawy sklepu")
        self._btn_edit_shop.clicked.connect(self._open_edit_shop_dialog)
        self._btn_edit_shop.setEnabled(False)

        self._btn_copy_shop = QPushButton("📤 Kopiuj do profilu")
        self._btn_copy_shop.setToolTip("Kopiuje wybrany sklep wraz z pozycjami i cenami do innego profilu")
        self._btn_copy_shop.clicked.connect(self._on_copy_shop_clicked)
        self._btn_copy_shop.setEnabled(False)

        self._btn_delete_shop = QPushButton("✕ Usuń sklep")
        self._btn_delete_shop.setProperty("variant", "danger")
        self._btn_delete_shop.setToolTip("Trwale usuwa wybrany sklep wraz ze wszystkimi jego pozycjami")
        self._btn_delete_shop.clicked.connect(self._on_delete_shop_clicked)
        self._btn_delete_shop.setEnabled(False)

        shop_row.addWidget(shop_lbl)
        shop_row.addWidget(self.shop_combo, 1)
        shop_row.addWidget(self._btn_new_shop)
        shop_row.addWidget(self._btn_edit_shop)
        shop_row.addWidget(self._btn_copy_shop)
        shop_row.addWidget(self._btn_delete_shop)
        sbl.addLayout(shop_row)

        self._shop_notes_row = QHBoxLayout()
        self._shop_notes_lbl = set_plain_text_format(QLabel(""))
        self._shop_notes_lbl.setProperty("muted", True)
        self._shop_notes_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._shop_notes_lbl.setWordWrap(True)
        self._shop_notes_lbl.hide()
        self._btn_open_shop_url = QPushButton("↗ Otwórz sklep")
        self._btn_open_shop_url.setProperty("variant", "link")
        self._btn_open_shop_url.setStyleSheet("font-size: 11px; padding: 1px 6px;")
        self._btn_open_shop_url.clicked.connect(
            lambda: (s := self.current_shop()) is not None and s.store_url and open_external_url(s.store_url)
        )
        self._btn_open_shop_url.hide()
        self._shop_notes_row.addWidget(self._shop_notes_lbl, 1)
        self._shop_notes_row.addWidget(self._btn_open_shop_url)
        sbl.addLayout(self._shop_notes_row)

        layout.addWidget(shop_bar_frame)

        top_host = QWidget()
        top_host.setObjectName("ShopTopHost")
        top_host.setStyleSheet("#ShopTopHost { background: transparent; }")
        top_row = FlowLayout(top_host, margin=0, h_spacing=8, v_spacing=6)

        self.quick_add_edit = QLineEdit()
        self.quick_add_edit.setMinimumWidth(260)
        self.quick_add_edit.setPlaceholderText("＋ Dodaj pozycję do wybranego sklepu (np. „Dior Sauvage EDP”)...")
        self.quick_add_edit.returnPressed.connect(self._emit_quick_add)

        self._btn_quick_add = QPushButton("＋ Dodaj")
        self._btn_quick_add.clicked.connect(self._emit_quick_add)

        self._btn_paste_offer = QPushButton("📋 Wklej ofertę")
        self._btn_paste_offer.setProperty("variant", "primary")
        self._btn_paste_offer.setToolTip("Wklej cennik lub stragan do wybranego albo nowego sklepu")
        self._btn_paste_offer.clicked.connect(self._open_paste_offer_dialog)

        self._btn_import_ph = QPushButton("🌐 Z linku PH")
        self._btn_import_ph.setToolTip(
            "Dodaj wszystkie perfumy z linku PerfumeHub.pl (np. /marki/..., tylko dostępne pełne flakony ≥ 50 ml)"
        )
        self._btn_import_ph.clicked.connect(self.importPerfumeHubRequested.emit)

        self._btn_enrich = QPushButton("🔍 Pobierz dane")
        self._btn_enrich.setToolTip(
            "Automatyczne pobieranie danych (Fragrantica + Parfumo + PerfumeHub), cen lub synchronizacja ocen z Parfumo"
        )
        self._btn_enrich.setMenu(
            build_fetch_menu(
                self._btn_enrich,
                on_missing=self.enrichMissingRequested.emit,
                on_fragrantica=self.enrichFragranticaRequested.emit,
                on_parfumo=self.enrichParfumoRequested.emit,
                on_perfumehub=self.enrichPerfumeHubRequested.emit,
                on_fragrantica_autosync=self.syncFragranticaRequested.emit,
                on_parfumo_autosync=self.syncParfumoRequested.emit,
                on_extract_raw_links=self.extractRawLinksRequested.emit,
                extract_label="🔗 Odzyskaj linki z tekstu oferty (offline)",
            )
        )

        self._btn_cart = QPushButton("🛒 Koszyk")
        self._btn_cart.setToolTip("Otwiera budżetowy planer zakupów dla ofert ze sklepów i Listy Życzeń")
        self._btn_cart.clicked.connect(self.shoppingCartRequested.emit)

        self._btn_deals = QPushButton("🔥 Okazje")
        self._btn_deals.setToolTip("Centrum okazji cenowych, historyczne minima (ATL) i alerty cenowe")
        self._btn_deals.clicked.connect(self.dealsCenterRequested.emit)

        self._btn_opt = QPushButton("🧮 Optymalizuj")
        self._btn_opt.setToolTip("Optymalizator podziału zamówienia między sklepy z kosztami wysyłki")
        self._btn_opt.clicked.connect(self.orderOptimizerRequested.emit)
        self.last_shipping_meta: tuple[float, float | None] | None = None

        self._btn_clear_offer = QPushButton("🗑 Wyczyść ofertę")
        self._btn_clear_offer.setProperty("variant", "danger")
        self._btn_clear_offer.setToolTip("Usuwa wszystkie pozycje z aktualnie wybranego sklepu (sam sklep pozostaje)")
        self._btn_clear_offer.clicked.connect(self._on_clear_offer_clicked)
        self._btn_clear_offer.setEnabled(False)

        top_row.addWidget(self.quick_add_edit)
        top_row.addWidget(self._btn_quick_add)
        top_row.addWidget(self._btn_paste_offer)
        top_row.addWidget(self._btn_import_ph)
        top_row.addWidget(self._btn_enrich)
        top_row.addWidget(self._btn_cart)
        top_row.addWidget(self._btn_deals)
        top_row.addWidget(self._btn_opt)
        top_row.addWidget(self._btn_clear_offer)
        layout.addWidget(top_host)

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
        self.sort_combo.addItem("Inteligentnie (Fragr. + Parfumo + trwałość)", "smart")
        self.sort_combo.addItem("Wg rankingu Areny Testów", "arena")
        self.sort_combo.addItem("Wg Tieru (S→D)", "tier")
        self.sort_combo.addItem("Wg mojej oceny (malejąco)", "user_rating")
        self.sort_combo.addItem("Wg mojej oceny (rosnąco)", "user_rating_asc")
        self.sort_combo.addItem("Wg ceny całkowitej (rosnąco)", "price_asc")
        self.sort_combo.addItem("Wg ceny całkowitej (malejąco)", "price_desc")
        self.sort_combo.addItem("Cena za 1 ml / 100 ml (od najtańszych)", "price_100_asc")
        self.sort_combo.addItem("Cena za 1 ml / 100 ml (od najdroższych)", "price_100_desc")
        self.sort_combo.addItem("Dopasowanie do mojej kolekcji", "taste_match")
        self.sort_combo.addItem("Ocena Fragrantica (malejąco)", "fragrantica")
        self.sort_combo.addItem("Liczba głosów Fragrantica", "fragrantica_votes")
        self.sort_combo.addItem("Ocena Parfumo (malejąco)", "parfumo")
        self.sort_combo.addItem("Relacja jakość/cena (Parfumo)", "parfumo_value")
        self.sort_combo.addItem("Trwałość (malejąco)", "longevity")
        self.sort_combo.addItem("Projekcja / sillage (malejąco)", "sillage")
        self.sort_combo.addItem("Rok premiery (najnowsze)", "release_year")
        self.sort_combo.addItem("Data dodania (najnowsze)", "created_at")
        self.sort_combo.addItem("Alfabetycznie A→Z", "alpha")
        self.sort_combo.currentIndexChanged.connect(self._on_shop_sort_selected)

        self.btn_shop_undo_sort = QPushButton("↩ Cofnij sortowanie")
        self.btn_shop_undo_sort.setToolTip("Przywraca kolejność oferty sklepu sprzed ostatniego auto-sortowania [Ctrl+Z]")
        self.btn_shop_undo_sort.clicked.connect(self.shopUndoSortRequested.emit)
        self.btn_shop_undo_sort.hide()

        filter_row.addWidget(self.search_edit, 2)
        filter_row.addWidget(self._btn_up)
        filter_row.addWidget(self._btn_down)
        filter_row.addWidget(self._btn_top)
        filter_row.addWidget(self.sort_combo, 1)
        filter_row.addWidget(self.btn_shop_undo_sort)
        layout.addLayout(filter_row)

        adv_host = QWidget()
        adv_host.setObjectName("ShopAdvHost")
        adv_host.setStyleSheet("#ShopAdvHost { background: transparent; }")
        adv_row = FlowLayout(adv_host, margin=0, h_spacing=8, v_spacing=6)

        self.tier_filter = QComboBox()
        self.tier_filter.addItem("Tier: wszystkie", "")
        for t_code in ("S", "A", "B", "C", "D"):
            self.tier_filter.addItem(f"Tier {t_code}", t_code)
        self.tier_filter.addItem("Bez Tieru", "__none__")
        self.tier_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.season_filter = QComboBox()
        populate_combo_options(self.season_filter, SEASON_FILTER_OPTIONS, all_label="Pora roku: wszystkie")
        self.season_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.time_filter = QComboBox()
        populate_combo_options(self.time_filter, TIME_OF_DAY_FILTER_OPTIONS, all_label="Pora dnia: wszystkie")
        self.time_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.season_threshold_combo = QComboBox()
        self.season_threshold_combo.addItem("Próg sez.: ≥60%", 60)
        self.season_threshold_combo.addItem("Próg sez.: ≥50%", 50)
        self.season_threshold_combo.addItem("Próg sez.: ≥40%", 40)
        self.season_threshold_combo.setToolTip(
            "Minimalny % głosów dla filtru Pory roku i Pory dnia (niższy próg uwzględnia zapachy uniwersalne)"
        )
        self.season_threshold_combo.currentIndexChanged.connect(self._on_season_threshold_changed)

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
        self.status_filter.addItem("Z moimi notatkami", "with_notes")
        self.status_filter.addItem("⭐ Bez oceny", "unrated")
        self.status_filter.addItem("★ Ocenione", "rated")
        self.status_filter.addItem("🧪 Tylko odlewki i próbki", "samples_decants")
        self.status_filter.addItem("Z ceną za 100 ml", "has_price100")
        self.status_filter.addItem("🏷 Bez ceny", "no_price")
        self.status_filter.addItem("🖼 Brak zdjęcia", "no_image")
        self.status_filter.addItem("⚔️ Przetestowane w Arenie", "in_arena")
        self.status_filter.addItem("Nieprzetestowane w Arenie", "not_in_arena")
        self.status_filter.addItem("Brak linku / niepobrane", "missing")
        self.status_filter.addItem("Brak danych Parfumo", "missing_parfumo")
        self.status_filter.addItem("Brak danych Fragrantica", "missing_fragrantica")
        self.status_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.tag_filter = QComboBox()
        self.tag_filter.addItem("Tag: wszystkie", "")
        self.tag_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        for combo in (
            self.sort_combo,
            self.tier_filter,
            self.season_filter,
            self.time_filter,
            self.gender_filter,
            self.kind_filter,
            self.status_filter,
            self.tag_filter,
        ):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(10)

        self._btn_clear_filters = QPushButton("✕ Wyczyść")
        self._btn_clear_filters.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_clear_filters.clicked.connect(lambda: self.clear_all_filters(emit_if_same_id=False))
        self._btn_clear_filters.hide()

        self._btn_copy_filtered = QPushButton("📋 Kopiuj listę ▾")
        self._btn_copy_filtered.setToolTip("Kopiuje aktualnie widoczne (przefiltrowane) pozycje sklepu do schowka")
        self._btn_copy_filtered.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        copy_menu = QMenu(self._btn_copy_filtered)
        copy_menu.addAction("Czyste nazwy", lambda: self._copy_shown_offers("plain"))
        copy_menu.addAction("Nazwy + poj. + cena", lambda: self._copy_shown_offers("details"))
        copy_menu.addAction("Z linkami Fragrantica", lambda: self._copy_shown_offers("links"))
        copy_menu.addSeparator()
        copy_menu.addAction("📤 Otwórz widoczne w Eksporcie (CSV / XLSX / MD)...", self._emit_export_filtered)
        copy_menu.addAction("🖼️ Generuj Kartę PNG z widocznych...", self._emit_share_card_filtered)
        self._btn_copy_filtered.setMenu(copy_menu)

        self._btn_select_visible = QPushButton("☑ Zaznacz widoczne")
        self._btn_select_visible.setToolTip("Zaznacza wszystkie aktualnie widoczne (przefiltrowane) pozycje sklepu")
        self._btn_select_visible.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_select_visible.hide()

        self._btn_refresh_filter = QPushButton("↻ Odśwież filtr")
        self._btn_refresh_filter.setProperty("variant", "chip")
        self._btn_refresh_filter.setToolTip("Przelicza aktywny filtr po ostatniej edycji pozycji")
        self._btn_refresh_filter.clicked.connect(lambda: self.apply_filter(emit_if_same_id=False))
        self._btn_refresh_filter.hide()

        self._max_p100_spin = QDoubleSpinBox()
        self._max_p100_spin.setRange(0.0, 10_000.0)
        self._max_p100_spin.setSingleStep(50.0)
        self._max_p100_spin.setDecimals(0)
        self._max_p100_spin.setPrefix("≤ ")
        self._max_p100_spin.setSuffix(" zł/100ml")
        self._max_p100_spin.setSpecialValueText("zł/100ml: bez limitu")
        self._max_p100_spin.setToolTip("Pokazuje wyłącznie pozycje z wyliczoną ceną ≤ podanego limitu za 100 ml")
        self._max_p100_spin.valueChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self._max_price_spin = QDoubleSpinBox()
        self._max_price_spin.setRange(0.0, 20_000.0)
        self._max_price_spin.setSingleStep(50.0)
        self._max_price_spin.setDecimals(0)
        self._max_price_spin.setPrefix("≤ ")
        self._max_price_spin.setSuffix(" zł")
        self._max_price_spin.setSpecialValueText("Cena: bez limitu")
        self._max_price_spin.setToolTip("Pokazuje wyłącznie pozycje z ceną całkowitą ≤ podanej kwoty (zł)")
        self._max_price_spin.valueChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        adv_row.addWidget(self.tier_filter)
        adv_row.addWidget(self.season_filter)
        adv_row.addWidget(self.time_filter)
        adv_row.addWidget(self.season_threshold_combo)
        adv_row.addWidget(self.gender_filter)
        adv_row.addWidget(self.kind_filter)
        adv_row.addWidget(self.status_filter)
        adv_row.addWidget(self.tag_filter)
        adv_row.addWidget(self._max_p100_spin)
        adv_row.addWidget(self._max_price_spin)
        adv_row.addWidget(self._btn_copy_filtered)
        adv_row.addWidget(self._btn_select_visible)
        adv_row.addWidget(self._btn_refresh_filter)
        adv_row.addWidget(self._btn_clear_filters)
        layout.addWidget(adv_host)

        self._smart_row = FlowLayout(h_spacing=6, v_spacing=5)
        self._smart_chip_btns: list[tuple[QPushButton, str]] = []
        self._rebuild_smart_chips()
        layout.addLayout(self._smart_row)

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
        self.shop_list.selectionCountChanged.connect(self._on_selection_count_changed)
        self._btn_select_visible.clicked.connect(self.shop_list.selectAll)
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
            self.last_shipping_meta = (dlg.saved_shipping_cost_pln, dlg.saved_free_shipping_threshold_pln)
            self.last_store_url = getattr(dlg, "saved_store_url", "")
            self.createShopRequested.emit(dlg.saved_name, dlg.saved_notes)

    def _open_edit_shop_dialog(self) -> None:
        shop = self.current_shop()
        if shop is None or shop.id is None:
            return
        dlg = ShopEditorDialog([s.name for s in self._shops], shop=shop, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_name:
            self.last_shipping_meta = (dlg.saved_shipping_cost_pln, dlg.saved_free_shipping_threshold_pln)
            self.last_store_url = getattr(dlg, "saved_store_url", "")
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

    def _on_copy_shop_clicked(self) -> None:
        shop = self.current_shop()
        if shop is None or shop.id is None:
            return
        self.copyShopToProfileRequested.emit(int(shop.id))

    def _sync_copy_shop_btn(self) -> None:
        cur_shop = self.current_shop()
        can_copy = cur_shop is not None and bool(self._other_profiles)
        self._btn_copy_shop.setEnabled(can_copy)
        if not self._other_profiles:
            self._btn_copy_shop.setToolTip("Utwórz drugi profil domownika, aby skopiować tam wybrany sklep")
        elif cur_shop is None:
            self._btn_copy_shop.setToolTip("Wybierz konkretny sklep (zamiast widoku wszystkich sklepów), aby go skopiować")
        else:
            self._btn_copy_shop.setToolTip(
                f"Kopiuje sklep „{cur_shop.name}” ({cur_shop.item_count} poz.) wraz z cenami i pojemnościami do innego profilu"
            )

    def _emit_quick_add(self) -> None:
        if self._active_shop_id == ALL_SHOPS_ID:
            return
        raw = self.quick_add_edit.text().strip()
        if raw:
            self.quickAddRequested.emit(raw)

    def set_profile_id(self, profile_id: int | None) -> None:
        self._profile_id = int(profile_id) if profile_id is not None else None

    def set_undo_sort_visible(self, visible: bool) -> None:
        if hasattr(self, "btn_shop_undo_sort"):
            self.btn_shop_undo_sort.setVisible(visible)

    def _on_shop_sort_selected(self, idx: int) -> None:
        key = str(self.sort_combo.currentData() or "")
        can_auto = (
            self._active_shop_id is not None
            and self._active_shop_id != ALL_SHOPS_ID
            and self.current_shop() is not None
            and not self._has_active_filters()
            and not getattr(self, "_view_sort_active", False)
        )
        if can_auto and idx > 0 and key:
            self.sort_combo.blockSignals(True)
            self.sort_combo.setCurrentIndex(0)
            self.sort_combo.blockSignals(False)
            self.shopAutoSortRequested.emit(key)
            return
        self._view_sort_active = bool(key)
        self.apply_filter(emit_if_same_id=False)

    def _open_paste_offer_dialog(self) -> None:
        cur = self.current_shop()
        all_shop_items = list(self._get_all_shop()) if self._get_all_shop is not None else list(self._all_shop)
        dlg = PasteShopOfferDialog(
            self._get_owned(),
            self._get_wishlist(),
            existing_shop_count=cur.item_count if cur is not None else len(self._all_shop),
            existing_shop_perfumes=all_shop_items,
            shops=self._shops,
            active_shop_id=self._active_shop_id,
            get_setting_cb=self._get_setting_cb,
            set_setting_cb=self._set_setting_cb,
            profile_id=getattr(self, "_profile_id", None),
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

    def _on_selection_count_changed(self, count: int) -> None:
        tags = [t for p in self.shop_list.selected_perfumes() for t in (p.user_tags or [])]
        self.batch_bar.set_selected_tags(tags)
        self.batch_bar.set_selection_count(count)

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
        self._other_profiles = list(profiles)
        self.batch_bar.set_other_profiles(profiles)
        self.detail_panel.set_other_profiles(profiles)
        self._sync_copy_shop_btn()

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

    def set_saved_views(self, views: list[dict[str, str]]) -> None:
        self._saved_views = [dict(v) for v in views if isinstance(v, dict) and v.get("name")][:16]
        self._rebuild_smart_chips()

    def season_threshold_pct(self) -> int:
        if hasattr(self, "season_threshold_combo"):
            val = self.season_threshold_combo.currentData()
            if isinstance(val, int) and val in (40, 50, 60):
                return val
        return 60

    def set_season_threshold_pct(self, pct: int, *, emit_signal: bool = False) -> None:
        if not hasattr(self, "season_threshold_combo"):
            return
        norm = int(pct) if int(pct) in (40, 50, 60) else 60
        idx = self.season_threshold_combo.findData(norm)
        if idx < 0:
            return
        self.season_threshold_combo.blockSignals(not emit_signal)
        self.season_threshold_combo.setCurrentIndex(idx)
        self.season_threshold_combo.blockSignals(False)
        if not emit_signal and (self.season_filter.currentData() or self.time_filter.currentData()):
            self.apply_filter(emit_if_same_id=False)

    def _on_season_threshold_changed(self) -> None:
        self.seasonThresholdChanged.emit(self.season_threshold_pct())
        self.apply_filter(emit_if_same_id=False)

    def _emit_export_filtered(self) -> None:
        items = list(self._last_shown)
        cur_shop = self.current_shop()
        base = f"Sklep: {cur_shop.name}" if cur_shop is not None else "Sklepy"
        self.exportFilteredRequested.emit(items, f"{base} ({len(items)})")

    def _emit_share_card_filtered(self) -> None:
        items = list(self._last_shown)
        cur_shop = self.current_shop()
        base = f"Oferta — {cur_shop.name}" if cur_shop is not None else "Oferty sklepów"
        self.shareCardFilteredRequested.emit(items, base)

    def _current_filter_config(self) -> dict[str, str]:
        thr = self.season_threshold_pct()
        return {
            "query": self.search_edit.text().strip(),
            "season": str(self.season_filter.currentData() or ""),
            "time_of_day": str(self.time_filter.currentData() or ""),
            "season_thr": str(thr) if thr != 60 else "",
            "gender": str(self.gender_filter.currentData() or ""),
            "kind": str(self.kind_filter.currentData() or ""),
            "status": str(self.status_filter.currentData() or ""),
            "tag": str(self.tag_filter.currentData() or ""),
            "tier": str(self.tier_filter.currentData() or "") if hasattr(self, "tier_filter") else "",
            "sort_key": str(self.sort_combo.currentData() or ""),
            "max_p100": f"{self._max_p100_spin.value():.0f}" if self._max_p100_spin.value() > 0 else "",
            "max_price": (
                f"{self._max_price_spin.value():.0f}"
                if (hasattr(self, "_max_price_spin") and self._max_price_spin.value() > 0)
                else ""
            ),
            "shop_id": (
                str(self._active_shop_id)
                if (self._active_shop_id is not None and self._active_shop_id != ALL_SHOPS_ID)
                else ""
            ),
        }

    def _rebuild_smart_chips(self) -> None:
        clear_layout_widgets(self._smart_row)
        self._smart_chip_btns = []
        for label, status_key in (
            ("🔥 Okazje < PH", "deals_ph"),
            ("🆕 Nie mam w kolekcji", "not_owned"),
            ("💰 Z ceną / 100 ml", "has_price100"),
            ("🔍 Brak linku", "missing"),
        ):
            chip = QPushButton(label)
            chip.setProperty("variant", "chip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _=False, sk=status_key: self._toggle_status_chip(sk))
            self._smart_row.addWidget(chip)
            self._smart_chip_btns.append((chip, status_key))
        self._saved_view_btns = []
        for idx, view in enumerate(self._saved_views):
            name = str(view.get("name") or "").strip()
            if not name:
                continue
            vbtn = QPushButton(f"🔖 {escape_qt_mnemonic(name)}")
            vbtn.setProperty("variant", "chip")
            vbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            shop_names_map = {int(s.id): s.name for s in self._shops if s.id is not None}
            vbtn.setToolTip(format_saved_view_tooltip(view, shop_names_by_id=shop_names_map))
            vbtn.clicked.connect(lambda _=False, v=view: self._apply_saved_view(v))
            vbtn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            vbtn.customContextMenuRequested.connect(
                lambda pos, i=idx, b=vbtn, vn=name: self._show_saved_view_menu(b, pos, i, vn)
            )
            self._smart_row.addWidget(vbtn)
            self._saved_view_btns.append((vbtn, view))
        btn_save = QPushButton("💾 Zapisz widok")
        btn_save.setProperty("variant", "chip")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        btn_save.setToolTip("Zapisuje bieżące filtry sklepu jako szybki przycisk w tym profilu")
        btn_save.clicked.connect(self._on_save_current_view)
        self._smart_row.addWidget(btn_save)
        self._refresh_shop_chip_highlights()

    def _is_saved_view_active(self, view: dict[str, str]) -> bool:
        cur_cfg = self._current_filter_config()
        if not any(v for k, v in cur_cfg.items() if k not in ("sort_key", "shop_id")):
            return False
        for k in cur_cfg:
            if k == "shop_id" and not str(view.get("shop_id") or ""):
                continue
            if str(view.get(k) or "") != str(cur_cfg.get(k) or ""):
                return False
        return True

    def _apply_saved_view(self, cfg: dict[str, str]) -> None:
        if self._is_saved_view_active(cfg):
            self.clear_all_filters(emit_if_same_id=False)
            return
        saved_sid_raw = str(cfg.get("shop_id") or "").strip()
        if saved_sid_raw.isdigit():
            saved_sid = int(saved_sid_raw)
            if saved_sid != self._active_shop_id and any(s.id == saved_sid for s in self._shops):
                self._active_shop_id = saved_sid
                idx_s = self.shop_combo.findData(saved_sid)
                if idx_s >= 0:
                    self.shop_combo.blockSignals(True)
                    self.shop_combo.setCurrentIndex(idx_s)
                    self.shop_combo.blockSignals(False)
                self.shopSelected.emit(saved_sid)
        self._search_timer.stop()
        self.search_edit.blockSignals(True)
        self.search_edit.setText(str(cfg.get("query") or ""))
        self.search_edit.blockSignals(False)
        for combo, key in (
            (self.tier_filter, "tier"),
            (self.season_filter, "season"),
            (self.time_filter, "time_of_day"),
            (self.gender_filter, "gender"),
            (self.kind_filter, "kind"),
            (self.status_filter, "status"),
            (self.tag_filter, "tag"),
            (self.sort_combo, "sort_key"),
        ):
            combo.blockSignals(True)
            idx = combo.findData(str(cfg.get(key) or ""))
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            combo.blockSignals(False)
        self._view_sort_active = bool(str(cfg.get("sort_key") or "").strip())
        raw_max = str(cfg.get("max_p100") or "").strip()
        self._max_p100_spin.blockSignals(True)
        self._max_p100_spin.setValue(float(raw_max) if raw_max.replace(".", "", 1).isdigit() else 0.0)
        self._max_p100_spin.blockSignals(False)
        raw_max_pr = str(cfg.get("max_price") or "").strip()
        if hasattr(self, "_max_price_spin"):
            self._max_price_spin.blockSignals(True)
            self._max_price_spin.setValue(float(raw_max_pr) if raw_max_pr.replace(".", "", 1).isdigit() else 0.0)
            self._max_price_spin.blockSignals(False)
        raw_thr = str(cfg.get("season_thr") or "").strip()
        if raw_thr.isdigit() and int(raw_thr) in (40, 50, 60):
            self.set_season_threshold_pct(int(raw_thr), emit_signal=False)
        self.apply_filter(emit_if_same_id=False)

    def _on_save_current_view(self) -> None:
        cfg = self._current_filter_config()
        if not any(v for k, v in cfg.items() if k not in ("sort_key", "shop_id")):
            show_plain_message(
                self,
                "Brak aktywnych filtrów",
                "Ustaw wyszukiwanie lub przynajmniej jeden filtr, aby zapisać szybki widok sklepów.",
                icon=QMessageBox.Icon.Information,
            )
            return
        name, ok = QInputDialog.getText(self, "Zapisz widok sklepów", "Nazwa szybkiego widoku:")
        clean = name.strip()[:28]
        if not ok or not clean:
            return
        replacing_existing = any(str(v.get("name") or "").casefold() == clean.casefold() for v in self._saved_views)
        if replacing_existing:
            reply = show_plain_message(
                self,
                "Nadpisać istniejący widok?",
                f"Widok „{clean}” już istnieje. Zastąpić go bieżącymi filtrami?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        elif len(self._saved_views) >= 16:
            oldest_name = str(self._saved_views[0].get("name") or "najstarszy")
            reply = show_plain_message(
                self,
                "Limit 16 zapisanych widoków",
                f"Osiągnięto limit 16 widoków. Zapisanie „{clean}” usunie najstarszy widok „{oldest_name}”.\nKontynuować?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        cfg["name"] = clean
        self._saved_views = [v for v in self._saved_views if str(v.get("name") or "").casefold() != clean.casefold()]
        self._saved_views.append(cfg)
        self._saved_views = self._saved_views[-16:]
        self._rebuild_smart_chips()
        self.smartViewsChanged.emit(list(self._saved_views))

    def _show_saved_view_menu(self, btn: QPushButton, pos, index: int, view_name: str) -> None:
        menu = QMenu(btn)
        act_ren = menu.addAction("✏️ Zmień nazwę")
        act_ovr = menu.addAction("🔄 Nadpisz bieżącymi filtrami")
        act_left = menu.addAction("← Przesuń w lewo")
        act_left.setEnabled(index > 0)
        act_right = menu.addAction("→ Przesuń w prawo")
        act_right.setEnabled(index < len(self._saved_views) - 1)
        menu.addSeparator()
        act_del = menu.addAction(f"🗑 Usuń widok „{escape_qt_mnemonic(view_name)}”")
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen is None or not (0 <= index < len(self._saved_views)):
            return
        if chosen == act_left:
            self._saved_views = move_saved_view(self._saved_views, index, -1)
            self._rebuild_smart_chips()
            self.smartViewsChanged.emit(list(self._saved_views))
            return
        if chosen == act_right:
            self._saved_views = move_saved_view(self._saved_views, index, 1)
            self._rebuild_smart_chips()
            self.smartViewsChanged.emit(list(self._saved_views))
            return
        if chosen == act_ren:
            new_name, ok = QInputDialog.getText(self, "Zmień nazwę widoku", "Nowa nazwa:", text=view_name)
            clean = new_name.strip()[:28]
            if ok and clean and clean.casefold() != view_name.casefold():
                if any(
                    i != index and str(v.get("name") or "").casefold() == clean.casefold()
                    for i, v in enumerate(self._saved_views)
                ):
                    reply = show_plain_message(
                        self,
                        "Nadpisać istniejący widok?",
                        f"Widok „{clean}” już istnieje. Zastąpić go?",
                        icon=QMessageBox.Icon.Question,
                        buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        default_button=QMessageBox.StandardButton.No,
                    )
                    if reply != QMessageBox.StandardButton.Yes:
                        return
                self._saved_views = [
                    v
                    for i, v in enumerate(self._saved_views)
                    if i == index or str(v.get("name") or "").casefold() != clean.casefold()
                ]
                for v in self._saved_views:
                    if v.get("name") == view_name:
                        v["name"] = clean
                        break
                self._rebuild_smart_chips()
                self.smartViewsChanged.emit(list(self._saved_views))
        elif chosen == act_ovr:
            cfg = self._current_filter_config()
            if any(v for k, v in cfg.items() if k not in ("sort_key", "shop_id")):
                cfg["name"] = view_name
                self._saved_views[index] = cfg
                self._rebuild_smart_chips()
                self.smartViewsChanged.emit(list(self._saved_views))
            else:
                show_plain_message(
                    self,
                    "Brak aktywnych filtrów",
                    "Ustaw wyszukiwanie lub przynajmniej jeden filtr przed nadpisaniem widoku.",
                    icon=QMessageBox.Icon.Information,
                )
        elif chosen == act_del:
            self._saved_views.pop(index)
            self._rebuild_smart_chips()
            self.smartViewsChanged.emit(list(self._saved_views))

    def _toggle_status_chip(self, status_key: str) -> None:
        cur_val = str(self.status_filter.currentData() or "")
        target_val = "" if cur_val == status_key else status_key
        idx = self.status_filter.findData(target_val)
        self.status_filter.setCurrentIndex(idx if idx >= 0 else 0)

    def _refresh_shop_chip_highlights(self) -> None:
        cur_val = str(self.status_filter.currentData() or "")
        for btn, sk in getattr(self, "_smart_chip_btns", []):
            if cur_val == sk:
                btn.setStyleSheet(
                    f"padding: 3px 9px; font-size: 11px; font-weight: 700; "
                    f"border: 1px solid {self._palette.accent}; color: {self._palette.accent};"
                )
            else:
                btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        cur_cfg = self._current_filter_config()
        has_real_filter = any(v for k, v in cur_cfg.items() if k not in ("sort_key", "shop_id"))
        for btn, view in getattr(self, "_saved_view_btns", []):
            matches = has_real_filter and all(
                (k == "shop_id" and not str(view.get("shop_id") or ""))
                or str(view.get(k) or "") == str(cur_cfg.get(k) or "")
                for k in cur_cfg
            )
            if matches:
                btn.setStyleSheet(
                    f"padding: 3px 9px; font-size: 11px; font-weight: 700; "
                    f"border: 1px solid {self._palette.accent}; color: {self._palette.accent};"
                )
            else:
                btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")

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
        self._sync_copy_shop_btn()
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

        if cur_shop is not None:
            meta_parts: list[str] = []
            if float(cur_shop.shipping_cost_pln or 0.0) > 0:
                ship_s = f"🚚 wysyłka {float(cur_shop.shipping_cost_pln):.2f} zł"
                if cur_shop.free_shipping_threshold_pln and cur_shop.free_shipping_threshold_pln > 0:
                    ship_s += f" (gratis od {float(cur_shop.free_shipping_threshold_pln):.0f} zł)"
                meta_parts.append(ship_s)
            elif cur_shop.free_shipping_threshold_pln and cur_shop.free_shipping_threshold_pln > 0:
                meta_parts.append(f"🚚 gratis od {float(cur_shop.free_shipping_threshold_pln):.0f} zł")
            if cur_shop.notes:
                meta_parts.append(f"📝 {cur_shop.notes}")
            if meta_parts:
                self._shop_notes_lbl.setText("  ·  ".join(meta_parts))
                self._shop_notes_lbl.show()
            else:
                self._shop_notes_lbl.hide()
            if cur_shop.store_url:
                self._btn_open_shop_url.setToolTip(plain_tooltip(cur_shop.store_url))
                self._btn_open_shop_url.show()
            else:
                self._btn_open_shop_url.hide()
        else:
            self._shop_notes_lbl.hide()
            self._btn_open_shop_url.hide()

        self.shop_list.set_show_shop_badges(is_all_view)
        self.shop_list.set_show_rank_badges(not is_all_view)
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
        keep_selected_ids: set[int] | None = None,
        emit_if_same_id: bool = True,
    ) -> None:
        self._all_shop = list(perfumes)
        self._haystack_cache = haystack_cache
        self._sync_dynamic_filters()
        if shops is not None:
            self._shops = list(shops)
            self._active_shop_id = active_shop_id
        self._sync_shop_controls()
        self.apply_filter(
            keep_selected_id=keep_selected_id,
            keep_selected_ids=keep_selected_ids,
            emit_if_same_id=emit_if_same_id,
        )

    def sync_order(self, ordered_ids: list[int]) -> None:
        """Synchronizuje wewnętrzną kolejność `_all_shop` po ręcznym przestawieniu Drag & Drop."""
        if not ordered_ids or not self._all_shop:
            return
        pos_map = {int(pid): pos for pos, pid in enumerate(ordered_ids)}
        for item in self._all_shop:
            if item.id is not None and int(item.id) in pos_map:
                item.rank_position = pos_map[int(item.id)]
        self._all_shop.sort(key=lambda x: (x.shop_id or 0, x.rank_position, x.id or 0))

    def _has_active_filters(self) -> bool:
        return bool(
            self.search_edit.text().strip()
            or str(self.tier_filter.currentData() or "")
            or str(self.season_filter.currentData() or "")
            or str(self.time_filter.currentData() or "")
            or str(self.gender_filter.currentData() or "")
            or str(self.kind_filter.currentData() or "")
            or str(self.status_filter.currentData() or "")
            or str(self.tag_filter.currentData() or "")
            or (hasattr(self, "_max_p100_spin") and self._max_p100_spin.value() > 0)
            or (hasattr(self, "_max_price_spin") and self._max_price_spin.value() > 0)
        )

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
        if perfume.id is not None:
            pid = int(perfume.id)
            self._haystack_cache.pop(pid, None)
            self._taste_score_cache.pop(pid, None)
        self.shop_list.update_perfume_item(perfume)
        combo_reset = self._sync_dynamic_filters()
        if combo_reset:
            self.apply_filter(keep_selected_id=perfume.id, emit_if_same_id=False)
        elif not external_only and hasattr(self, "_btn_refresh_filter") and self._has_active_filters():
            self._btn_refresh_filter.show()
        if update_detail and self.detail_panel.current_perfume_id() == perfume.id:
            if external_only:
                self.detail_panel.refresh_external_fields(perfume, sync_parfumo_inputs=sync_parfumo)
            else:
                self.detail_panel.set_perfume(perfume)

    def _sync_dynamic_filters(self) -> bool:
        all_tags = [t for p in self._all_shop for t in (p.user_tags or [])]
        reset_t = sync_dynamic_combo_items(
            self.tag_filter,
            all_tags,
            all_label="Tag: wszystkie",
            item_prefix="🏷 ",
            sort_values=True,
        )
        all_kinds = [k for k in ITEM_KINDS if k] + [p.item_kind for p in self._all_shop if (p.item_kind or "").strip()]
        reset_k = sync_dynamic_combo_items(self.kind_filter, all_kinds, all_label="Forma: wszystkie")
        return bool(reset_t or reset_k)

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
        for p in matched:
            if p.id is not None:
                pid = int(p.id)
                self._haystack_cache.pop(pid, None)
                self._taste_score_cache.pop(pid, None)
        combo_reset = self._sync_dynamic_filters()
        self.shop_list.update_perfume_items(matched)
        if combo_reset:
            self.apply_filter(emit_if_same_id=False)
        elif not external_only and hasattr(self, "_btn_refresh_filter") and self._has_active_filters():
            self._btn_refresh_filter.show()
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
            self.tier_filter,
            self.season_filter,
            self.time_filter,
            self.gender_filter,
            self.kind_filter,
            self.status_filter,
            self.tag_filter,
            self.sort_combo,
        ):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        if hasattr(self, "_max_p100_spin"):
            self._max_p100_spin.blockSignals(True)
            self._max_p100_spin.setValue(0.0)
            self._max_p100_spin.blockSignals(False)
        if hasattr(self, "_max_price_spin"):
            self._max_price_spin.blockSignals(True)
            self._max_price_spin.setValue(0.0)
            self._max_price_spin.blockSignals(False)
        self._view_sort_active = False
        self.apply_filter(emit_if_same_id=emit_if_same_id)

    def _get_owned_taste_vectors(self) -> tuple[dict[str, float], dict[str, float], float, float, float]:
        owned = self._get_owned()
        sig = tuple(
            (
                p.id,
                p.rank_position,
                float(p.user_rating or 0.0),
                p.tier,
                tuple((a.name, a.percentage) for a in p.accords),
                len(p.notes.all_notes()),
            )
            for p in owned
        )
        if self._taste_cache_val is not None and self._taste_cache_sig == sig:
            return self._taste_cache_val
        self._taste_score_cache.clear()
        my_acc, _ = build_collection_accord_vector(owned, weighted_by_preference=True)
        my_notes, _ = build_collection_note_vector(owned, weighted_by_preference=True)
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

    def set_arena_stats(self, stats_by_id: dict[int, object]) -> None:
        self._arena_stats_by_id: dict[int, object] = dict(stats_by_id or {})
        self.shop_list.set_arena_stats(self._arena_stats_by_id)

    def _sort_items(self, items: list[Perfume], sort_key: str) -> list[Perfume]:
        if not sort_key:
            return items
        if sort_key == "taste_match":
            my_acc, my_notes, my_acc_norm, max_acc, max_note = self._get_owned_taste_vectors()
            scores_by_id = {
                int(p.id): float(self._taste_score_for(p, my_acc, my_notes, my_acc_norm, max_acc, max_note))
                for p in items
                if p.id is not None
            }
            return sort_perfumes_by_key(items, "taste_match", taste_scores_by_id=scores_by_id)
        arena_map = getattr(self, "_arena_stats_by_id", {})
        return sort_perfumes_by_key(items, sort_key, arena_stats_by_id=arena_map)

    def apply_filter(
        self,
        _text=None,
        keep_selected_id: int | None = None,
        *,
        keep_selected_ids: set[int] | None = None,
        emit_if_same_id: bool = False,
    ) -> None:
        q = self.search_edit.text().strip()
        tier_f = str(self.tier_filter.currentData() or "") if hasattr(self, "tier_filter") else ""
        season_f = str(self.season_filter.currentData() or "")
        time_f = str(self.time_filter.currentData() or "")
        gender_f = str(self.gender_filter.currentData() or "")
        kind_f = str(self.kind_filter.currentData() or "")
        status_f = str(self.status_filter.currentData() or "")
        tag_f = str(self.tag_filter.currentData() or "")
        sort_key = str(self.sort_combo.currentData() or "")
        max_p100 = float(self._max_p100_spin.value()) if hasattr(self, "_max_p100_spin") else 0.0
        max_price = float(self._max_price_spin.value()) if hasattr(self, "_max_price_spin") else 0.0

        active_count = sum(1 for x in (q, tier_f, season_f, time_f, gender_f, kind_f, status_f, tag_f) if x)
        if max_p100 > 0:
            active_count += 1
        if max_price > 0:
            active_count += 1
        is_filtered = active_count > 0
        is_sorted = bool(sort_key)
        if active_count > 0:
            self._btn_clear_filters.setText(f"✕ Wyczyść ({active_count})")
        elif is_sorted:
            self._btn_clear_filters.setText("↺ Reset sort.")
        self._btn_clear_filters.setVisible(active_count > 0 or is_sorted)

        if keep_selected_id is None:
            cur = self.shop_list.current_perfume()
            keep_selected_id = cur.id if cur else None

        base_status = (
            status_f
            if status_f in ("missing", "no_price", "no_image", "with_notes", "unrated", "rated", "samples_decants")
            else ""
        )
        filtered = (
            filter_perfumes(
                self._all_shop,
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
            filtered = [p for p in filtered if is_perfumehub_deal(p)]
        elif status_f == "has_price100":
            filtered = [p for p in filtered if _effective_price_per_100ml(p) is not None]
        elif status_f in ("in_arena", "not_in_arena"):
            arena_map = getattr(self, "_arena_stats_by_id", {})
            tested_ids = {
                int(pid)
                for pid, st in arena_map.items()
                if getattr(st, "sessions_count", 0) > 0
            }
            if status_f == "in_arena":
                filtered = [p for p in filtered if p.id is not None and int(p.id) in tested_ids]
            else:
                filtered = [p for p in filtered if p.id is None or int(p.id) not in tested_ids]
        if max_p100 > 0:
            filtered = [
                p
                for p in filtered
                if (eff := _effective_price_per_100ml(p)) is not None and eff <= max_p100 + 1e-6
            ]
        if max_price > 0:
            from src.models import effective_pln_price  # noqa: PLC0415

            filtered = [
                p
                for p in filtered
                if (pr := effective_pln_price(p)) is not None and pr <= max_price + 1e-6
            ]

        shown = self._sort_items(filtered, sort_key)
        self._last_shown = shown
        if hasattr(self, "_btn_refresh_filter"):
            self._btn_refresh_filter.hide()
        if hasattr(self, "_btn_select_visible"):
            self._btn_select_visible.setVisible(is_filtered and len(shown) >= 2)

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

        p100_vals = [v for p in shown if (v := _effective_price_per_100ml(p)) is not None and v > 0]
        deals_cnt = sum(1 for p in shown if is_perfumehub_deal(p))
        stats_bits: list[str] = []
        if deals_cnt:
            stats_bits.append(f"🔥 okazji < PH: {deals_cnt}")
        if p100_vals:
            stats_bits.append(f"śr. {sum(p100_vals) / len(p100_vals):.0f} zł/100ml")
        stats_suffix = f"  ·  {' · '.join(stats_bits)}" if stats_bits else ""

        if is_filtered or is_sorted:
            scope_txt = f"sklepu „{cur_shop.name}”" if cur_shop is not None else "wszystkich sklepów"
            self._hint_lbl.setText(
                f"🔎 Wyświetlono {len(shown)}/{len(self._all_shop)} pozycji z {scope_txt}{stats_suffix}. "
                "Wyczyść filtry/sortowanie, aby ręcznie przestawiać kolejność."
            )
        elif is_all_view:
            self._hint_lbl.setText(
                f"💡 Widok wszystkich sklepów ({len(self._all_shop)} poz. z {len(self._shops)} sklepów){stats_suffix} — "
                "porównuj ceny za 100 ml lub wpisz nazwę sprzedawcy w wyszukiwarce."
            )
        elif cur_shop is not None:
            self._hint_lbl.setText(
                f"💡 Sklep „{cur_shop.name}” ({len(self._all_shop)} poz.){stats_suffix} — dodawaj linki PerfumeHub do przeliczenia za 100 ml, "
                "użyj Ctrl/Shift do akcji zbiorczych."
            )
        else:
            self._hint_lbl.setText(
                "💡 Możesz przechowywać osobne oferty wielu sprzedawców (np. dv44) — kliknij „＋ Nowy sklep” lub „📋 Wklej ofertę”."
            )

        self.shop_list.load_perfumes(
            shown,
            keep_selected_id=keep_selected_id,
            keep_selected_ids=keep_selected_ids,
            emit_if_same_id=emit_if_same_id,
        )
        self._refresh_shop_chip_highlights()

    def _copy_shown_offers(self, mode: str = "links") -> None:
        if not self._last_shown:
            return
        from src.ui.widgets import copy_text_with_button_feedback  # noqa: PLC0415

        copy_text_with_button_feedback(
            self._btn_copy_filtered,
            format_perfumes_for_clipboard(self._last_shown, mode),
            feedback_text=f"✓ Skopiowano ({len(self._last_shown)})",
            reset_text="📋 Kopiuj listę ▾",
        )
