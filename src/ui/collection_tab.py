"""Zakładka głównej kolekcji i rankingu perfum (wydzielona z MainWindow)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import filter_perfumes
from src.enrichment import open_external_url
from src.models import (
    ITEM_KINDS,
    VALID_TIERS,
    Perfume,
    Shop,
    UserProfile,
    effective_offer_price_per_100ml,
    effective_pln_price,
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
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    DraggablePerfumeList,
    FlowLayout,
    build_fetch_menu,
    clear_layout_widgets,
    copy_text_with_button_feedback,
    escape_qt_mnemonic,
    set_plain_text_format,
)

if TYPE_CHECKING:
    from src.ranking_engine import PerfumeRatingStats


class CollectionTab(QWidget):
    """Widok Kolekcji i Rankingu: szybkie dodawanie, wyszukiwarka, 5 filtrów, lista D&D i inspektor."""

    quickAddRequested = Signal(str)  # raw text
    enrichMissingRequested = Signal()
    enrichFragranticaRequested = Signal()
    enrichParfumoRequested = Signal()
    enrichPerfumeHubRequested = Signal()
    syncFragranticaRequested = Signal()
    syncParfumoRequested = Signal()
    extractRawLinksRequested = Signal()
    sotdRequested = Signal()
    decantStudioRequested = Signal()
    capsulePlannerRequested = Signal()
    shelfGalleryRequested = Signal()
    dupeFinderRequested = Signal()
    noseTrainerRequested = Signal()
    batchTrackerRequested = Signal()
    layeringLabRequested = Signal()
    giftConciergeRequested = Signal()
    healthAuditorRequested = Signal()
    autoSortRequested = Signal(str)  # sort key
    undoSortRequested = Signal()
    orderChanged = Signal(list)  # list[int]
    userFieldsChanged = Signal(object)  # Perfume
    refreshRequested = Signal(object, str)  # Perfume, manual_url
    manageLinksRequested = Signal(object)  # Perfume
    deleteRequested = Signal(object)  # Perfume
    moveListRequested = Signal(object)  # Perfume
    copyToTargetRequested = Signal(object, str, object)  # Perfume, target_list, target_shop_id | None
    contextMenuRequested = Signal(object, object)  # Perfume, QPoint
    similarPerfumeClicked = Signal(str)
    smartViewsChanged = Signal(list)  # list[dict] zapisanych presetów widoków
    seasonThresholdChanged = Signal(int)  # 40 | 50 | 60
    exportFilteredRequested = Signal(list, str)  # list[Perfume], label
    shareCardFilteredRequested = Signal(list, str)  # list[Perfume], label

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._all_owned: list[Perfume] = []
        self._haystack_cache: dict[int, str] = {}
        self._saved_views: list[dict[str, str]] = []
        self._arena_tested_ids_provider = None
        self._recent_worn_ids_provider = None
        self._view_sort_key: str = ""
        self._was_filtered: bool = False
        self._transient_hide_empty: bool = False
        self._transient_full_bottles_only: bool = False

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        self.quick_add_edit = QLineEdit()
        self.quick_add_edit.setPlaceholderText(
            "＋ Szybko dodaj perfum (np. „Lattafa Asad (1ml)” albo „1. Dior Sauvage”) i naciśnij Enter [Ctrl+N]..."
        )
        self.quick_add_edit.returnPressed.connect(self._emit_quick_add)

        btn_quick_add = QPushButton("＋ Dodaj i szukaj")
        btn_quick_add.setProperty("variant", "primary")
        btn_quick_add.clicked.connect(self._emit_quick_add)

        btn_enrich_missing = QPushButton("🔍 Pobierz dane")
        btn_enrich_missing.setToolTip(
            "Automatyczne pobieranie brakujących danych (Fragrantica + Parfumo + PerfumeHub) oraz Auto-sync Parfumo"
        )
        btn_enrich_missing.setMenu(
            build_fetch_menu(
                btn_enrich_missing,
                on_missing=self.enrichMissingRequested.emit,
                on_fragrantica=self.enrichFragranticaRequested.emit,
                on_parfumo=self.enrichParfumoRequested.emit,
                on_perfumehub=self.enrichPerfumeHubRequested.emit,
                on_fragrantica_autosync=self.syncFragranticaRequested.emit,
                on_parfumo_autosync=self.syncParfumoRequested.emit,
                on_extract_raw_links=self.extractRawLinksRequested.emit,
            )
        )

        btn_sotd = QPushButton("✨ Co dziś nałożyć?")
        btn_sotd.setToolTip("Inteligentny doradca dnia (SOTD) na podstawie pory roku, rankingu Areny i Dziennika")
        btn_sotd.clicked.connect(self.sotdRequested.emit)

        btn_capsules = QPushButton("🧳 Kapsuły")
        btn_capsules.setToolTip("Garderoba kapsułowa, Taca Miesiąca i planer bagażu wyjazdowego")
        btn_capsules.clicked.connect(self.capsulePlannerRequested.emit)

        btn_decant = QPushButton("🧪 Stragan")
        btn_decant.setToolTip("Kreator własnych rozlewek, rezerwacji kupujących i ogłoszeń")
        btn_decant.clicked.connect(self.decantStudioRequested.emit)

        btn_tools = QPushButton("🧰 Więcej ▾")
        btn_tools.setToolTip("Wirtualna Półka, Wyszukiwarka zamienników oraz Trener Nosa")
        tools_menu = QMenu(btn_tools)
        tools_menu.addAction("🪞 Wirtualna Półka / Galeria", self.shelfGalleryRequested.emit)
        tools_menu.addAction("🔍 Zamienniki i klony DNA", self.dupeFinderRequested.emit)
        tools_menu.addAction("🎓 Trener Nosa (Quiz)", self.noseTrainerRequested.emit)
        tools_menu.addSeparator()
        tools_menu.addAction("🧴 Maceracja i Batche", self.batchTrackerRequested.emit)
        tools_menu.addAction("🧪 Laboratorium Layeringu", self.layeringLabRequested.emit)
        tools_menu.addAction("🎁 Asystent prezentowy", self.giftConciergeRequested.emit)
        tools_menu.addAction("🏥 Audytor higieny danych", self.healthAuditorRequested.emit)
        btn_tools.setMenu(tools_menu)

        top_row.addWidget(self.quick_add_edit, 1)
        top_row.addWidget(btn_quick_add)
        top_row.addWidget(btn_sotd)
        top_row.addWidget(btn_capsules)
        top_row.addWidget(btn_decant)
        top_row.addWidget(btn_tools)
        top_row.addWidget(btn_enrich_missing)
        layout.addLayout(top_row)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(
            "🔎 Szukaj wielowyrazowo lub wyklucz przez - (np. „wanilia zima -oud”) [Ctrl+F]..."
        )
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._search_timer.start)

        self._btn_up = QPushButton("↑")
        self._btn_up.setProperty("variant", "icon")
        self._btn_up.setToolTip("Przesuń klocek wyżej [Alt+↑]")
        self._btn_up.setFixedWidth(36)
        self._btn_up.clicked.connect(lambda: self.collection_list.move_selected(-1))

        self._btn_down = QPushButton("↓")
        self._btn_down.setProperty("variant", "icon")
        self._btn_down.setToolTip("Przesuń klocek niżej [Alt+↓]")
        self._btn_down.setFixedWidth(36)
        self._btn_down.clicked.connect(lambda: self.collection_list.move_selected(1))

        self._btn_top = QPushButton("#1")
        self._btn_top.setProperty("variant", "icon")
        self._btn_top.setToolTip("Przenieś na 1. miejsce w rankingu")
        self._btn_top.setFixedWidth(40)
        self._btn_top.clicked.connect(lambda: self.collection_list.move_selected_to(0))

        self._sort_combo = QComboBox()
        self._sort_combo.addItem("Sortuj ranking...", "")
        self._sort_combo.addItem("Inteligentnie (Fragr. + Parfumo + trwałość)", "smart")
        self._sort_combo.addItem("Wg mojej oceny (malejąco)", "user_rating")
        self._sort_combo.addItem("Wg mojej oceny (rosnąco)", "user_rating_asc")
        self._sort_combo.addItem("Wg Tieru (S→D)", "tier")
        self._sort_combo.addItem("Wg oceny Fragrantica", "fragrantica")
        self._sort_combo.addItem("Wg liczby głosów Fragrantica", "fragrantica_votes")
        self._sort_combo.addItem("Wg oceny Parfumo", "parfumo")
        self._sort_combo.addItem("Wg relacji jakość/cena (Parfumo)", "parfumo_value")
        self._sort_combo.addItem("Wg trwałości (Parfumo / Fragr.)", "longevity")
        self._sort_combo.addItem("Wg projekcji (sillage)", "sillage")
        self._sort_combo.addItem("Wg ceny całkowitej (rosnąco)", "price_asc")
        self._sort_combo.addItem("Wg ceny całkowitej (malejąco)", "price_desc")
        self._sort_combo.addItem("Wg ceny za 100 ml (rosnąco)", "price_100_asc")
        self._sort_combo.addItem("Wg ceny za 100 ml (malejąco)", "price_100_desc")
        self._sort_combo.addItem("Wg poziomu płynu (najmniej)", "remaining_asc")
        self._sort_combo.addItem("Wg poziomu płynu (najwięcej)", "remaining_desc")
        self._sort_combo.addItem("Wg roku premiery (najnowsze)", "release_year")
        self._sort_combo.addItem("Wg daty dodania (najnowsze)", "created_at")
        self._sort_combo.addItem("Wg rankingu Areny Testów", "arena")
        self._sort_combo.addItem("Alfabetycznie A→Z", "alpha")
        self._sort_combo.currentIndexChanged.connect(self._on_sort_selected)

        self.btn_undo_sort = QPushButton("↩ Cofnij sortowanie")
        self.btn_undo_sort.setToolTip(
            "Przywraca kolejność rankingu sprzed ostatniego auto-sortowania (Ctrl+Z bezpośrednio po sortowaniu)"
        )
        self.btn_undo_sort.clicked.connect(self.undoSortRequested.emit)
        self.btn_undo_sort.hide()

        filter_row.addWidget(self.search_edit, 2)
        filter_row.addWidget(self._btn_up)
        filter_row.addWidget(self._btn_down)
        filter_row.addWidget(self._btn_top)
        filter_row.addWidget(self._sort_combo)
        filter_row.addWidget(self.btn_undo_sort)
        layout.addLayout(filter_row)

        adv_host = QWidget()
        adv_host.setObjectName("CollectionAdvFiltersHost")
        adv_host.setStyleSheet("#CollectionAdvFiltersHost { background: transparent; }")
        adv_row = FlowLayout(adv_host, margin=0, h_spacing=8, v_spacing=6)

        self.tier_filter = QComboBox()
        self.tier_filter.addItem("Tier: wszystkie", "")
        for t in VALID_TIERS:
            self.tier_filter.addItem(f"Tier {t}", t)
        self.tier_filter.addItem("Bez Tieru", "__none__")
        self.tier_filter.setMinimumWidth(120)
        self.tier_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.season_filter = populate_combo_options(
            QComboBox(), SEASON_FILTER_OPTIONS, all_label="Pora roku: wszystkie"
        )
        self.season_filter.setToolTip("Wymaga co najmniej 60% głosów społeczności dla wybranej pory roku")
        self.season_filter.setMinimumWidth(145)
        self.season_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.time_filter = populate_combo_options(
            QComboBox(), TIME_OF_DAY_FILTER_OPTIONS, all_label="Pora dnia: wszystkie"
        )
        self.time_filter.setToolTip("Minimalny % głosów społeczności dla wybranej pory dnia")
        self.time_filter.setMinimumWidth(140)
        self.time_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.season_threshold_combo = QComboBox()
        self.season_threshold_combo.addItem("Próg sez.: ≥60%", 60)
        self.season_threshold_combo.addItem("Próg sez.: ≥50%", 50)
        self.season_threshold_combo.addItem("Próg sez.: ≥40%", 40)
        self.season_threshold_combo.setToolTip(
            "Minimalny % głosów dla filtru Pory roku i Pory dnia (niższy próg uwzględnia zapachy uniwersalne)"
        )
        self.season_threshold_combo.setMinimumWidth(122)
        self.season_threshold_combo.currentIndexChanged.connect(self._on_season_threshold_changed)

        self.gender_filter = populate_combo_options(
            QComboBox(), GENDER_FILTER_OPTIONS, all_label="Płeć: wszystkie"
        )
        self.gender_filter.setMinimumWidth(135)
        self.gender_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.kind_filter = QComboBox()
        self.kind_filter.addItem("Forma: wszystkie", "")
        for k in ITEM_KINDS:
            if k:
                self.kind_filter.addItem(k, k)
        self.kind_filter.setMinimumWidth(130)
        self.kind_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.status_filter = QComboBox()
        self.status_filter.addItem("Status: wszystkie", "")
        self.status_filter.addItem("Brak linku / niepobrane", "missing")
        self.status_filter.addItem("Brak danych Parfumo", "missing_parfumo")
        self.status_filter.addItem("Brak danych Fragrantica", "missing_fragrantica")
        self.status_filter.addItem("Z moimi notatkami", "with_notes")
        self.status_filter.addItem("📉 Kończy się (≤20%)", "low_level")
        self.status_filter.addItem("🫙 Puste flakony (0%)", "empty_bottle")
        self.status_filter.addItem("⭐ Bez oceny", "unrated")
        self.status_filter.addItem("★ Ocenione", "rated")
        self.status_filter.addItem("💰 Z ceną za 100 ml", "has_price100")
        self.status_filter.addItem("🏷 Bez ceny", "no_price")
        self.status_filter.addItem("🖼 Brak zdjęcia", "no_image")
        self.status_filter.addItem("🧪 Tylko odlewki i próbki", "samples_decants")
        self.status_filter.addItem("⚔️ Przetestowane w Arenie", "in_arena")
        self.status_filter.addItem("⚔️ Nieprzetestowane w Arenie", "not_in_arena")
        self.status_filter.addItem("🕰️ Nienoszone > 30 dni", "unworn_30d")
        self.status_filter.setMinimumWidth(170)
        self.status_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.tag_filter = QComboBox()
        self.tag_filter.addItem("Tag: wszystkie", "")
        self.tag_filter.setMinimumWidth(130)
        self.tag_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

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

        self._btn_copy_filtered = QPushButton("📋 Kopiuj widoczne ▾")
        self._btn_copy_filtered.setToolTip("Kopiuje aktualnie widoczne (przefiltrowane) pozycje do schowka")
        self._btn_copy_filtered.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        copy_menu = QMenu(self._btn_copy_filtered)
        copy_menu.addAction("Czyste nazwy", lambda: self._copy_filtered_perfumes("plain"))
        copy_menu.addAction("Nazwy + poj. + cena", lambda: self._copy_filtered_perfumes("details"))
        copy_menu.addAction("Z linkami Fragrantica", lambda: self._copy_filtered_perfumes("links"))
        copy_menu.addSeparator()
        copy_menu.addAction("📤 Otwórz widoczne w Eksporcie (CSV / XLSX / MD)...", self._emit_export_filtered)
        copy_menu.addAction("🖼️ Generuj Kartę PNG z widocznych...", self._emit_share_card_filtered)
        self._btn_copy_filtered.setMenu(copy_menu)

        self._btn_select_visible = QPushButton("☑ Zaznacz widoczne")
        self._btn_select_visible.setToolTip("Zaznacza wszystkie aktualnie widoczne (przefiltrowane) pozycje")
        self._btn_select_visible.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_select_visible.hide()

        self._btn_refresh_filter = QPushButton("↻ Odśwież filtr")
        self._btn_refresh_filter.setProperty("variant", "chip")
        self._btn_refresh_filter.setToolTip("Przelicza aktywny filtr po ostatniej edycji pozycji")
        self._btn_refresh_filter.clicked.connect(lambda: self.apply_filter(emit_if_same_id=False))
        self._btn_refresh_filter.hide()

        self._chip_hide_empty = QPushButton("🫙 Ukryj puste ✕")
        self._chip_hide_empty.setProperty("variant", "chip")
        self._chip_hide_empty.setToolTip("Tymczasowy filtr ze Statystyk — kliknij, aby wyłączyć")
        self._chip_hide_empty.clicked.connect(self._clear_transient_hide_empty)
        self._chip_hide_empty.hide()

        self._chip_full_bottles = QPushButton("🧴 Tylko pełne flakony ✕")
        self._chip_full_bottles.setProperty("variant", "chip")
        self._chip_full_bottles.setToolTip("Tymczasowy filtr ze Statystyk — kliknij, aby wyłączyć")
        self._chip_full_bottles.clicked.connect(self._clear_transient_full_bottles)
        self._chip_full_bottles.hide()

        self._btn_clear_filters = QPushButton("✕ Wyczyść")
        self._btn_clear_filters.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_clear_filters.clicked.connect(lambda: self.clear_all_filters(emit_if_same_id=False))
        self._btn_clear_filters.hide()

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
        adv_row.addWidget(self._chip_hide_empty)
        adv_row.addWidget(self._chip_full_bottles)
        adv_row.addWidget(self._btn_refresh_filter)
        adv_row.addWidget(self._btn_clear_filters)
        layout.addWidget(adv_host)

        # Pasek szybkich widoków (Smart Chips + zapisane presety użytkownika) z zawijaniem na wąskim oknie
        self._smart_row = FlowLayout(h_spacing=6, v_spacing=6)
        layout.addLayout(self._smart_row)
        self._rebuild_smart_chips()

        self._drag_hint = set_plain_text_format(
            QLabel(
                "💡 Przeciągaj karty jak klocki, użyj Ctrl/Shift do edycji zbiorczej, PPM po menu lub 2× aby otworzyć Fragrantica."
            )
        )
        self._drag_hint.setProperty("muted", True)
        self._drag_hint.setWordWrap(True)
        self._drag_hint.setStyleSheet("font-size: 11px; background: transparent;")
        layout.addWidget(self._drag_hint)

        self.batch_bar = BatchActionBar(list_type="owned", parent=self)
        layout.addWidget(self.batch_bar)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        self.collection_list = DraggablePerfumeList(palette=self._palette)
        self.collection_list.orderChanged.connect(self.orderChanged.emit)
        self.collection_list.perfumeSelected.connect(self._on_selected)
        self.collection_list.perfumeDoubleClicked.connect(self._on_double_clicked)
        self.collection_list.contextMenuRequested.connect(self.contextMenuRequested.emit)
        self.collection_list.selectionCountChanged.connect(self._on_selection_count_changed)
        self._btn_select_visible.clicked.connect(self.collection_list.selectAll)
        self.batch_bar.clearSelectionRequested.connect(self.collection_list.clear_multi_selection)

        self.detail_panel = PerfumeDetailPanel(palette=self._palette)
        self.detail_panel.userFieldsChanged.connect(self.userFieldsChanged.emit)
        self.detail_panel.refreshRequested.connect(self.refreshRequested.emit)
        self.detail_panel.manageLinksRequested.connect(self.manageLinksRequested.emit)
        self.detail_panel.deleteRequested.connect(self.deleteRequested.emit)
        self.detail_panel.moveListRequested.connect(self.moveListRequested.emit)
        self.detail_panel.copyToTargetRequested.connect(self.copyToTargetRequested.emit)
        self.detail_panel.similarPerfumeClicked.connect(self.similarPerfumeClicked.emit)

        self.splitter.addWidget(self.collection_list)
        self.splitter.addWidget(self.detail_panel)
        self.splitter.setSizes([520, 600])
        layout.addWidget(self.splitter, 1)

    def _emit_quick_add(self) -> None:
        raw = self.quick_add_edit.text().strip()
        if raw:
            self.quickAddRequested.emit(raw)

    def _on_selection_count_changed(self, count: int) -> None:
        tags = [t for p in self.collection_list.selected_perfumes() for t in (p.user_tags or [])]
        self.batch_bar.set_selected_tags(tags)
        self.batch_bar.set_selection_count(count)

    def _clear_transient_hide_empty(self) -> None:
        self._transient_hide_empty = False
        self.apply_filter(emit_if_same_id=False)

    def _clear_transient_full_bottles(self) -> None:
        self._transient_full_bottles_only = False
        self.apply_filter(emit_if_same_id=False)

    def _copy_filtered_perfumes(self, mode: str) -> None:
        items = list(getattr(self, "_last_filtered", self._all_owned))
        if not items:
            return
        copy_text_with_button_feedback(
            self._btn_copy_filtered,
            format_perfumes_for_clipboard(items, mode),
            feedback_text=f"✓ Skopiowano ({len(items)})",
            reset_text="📋 Kopiuj widoczne ▾",
        )

    def _has_active_filters(self) -> bool:
        return any(
            (
                self.search_edit.text().strip(),
                str(self.tier_filter.currentData() or ""),
                str(self.season_filter.currentData() or ""),
                str(self.time_filter.currentData() or ""),
                str(self.gender_filter.currentData() or ""),
                str(self.kind_filter.currentData() or ""),
                str(self.status_filter.currentData() or ""),
                str(self.tag_filter.currentData() or ""),
                hasattr(self, "_max_p100_spin") and self._max_p100_spin.value() > 0,
                hasattr(self, "_max_price_spin") and self._max_price_spin.value() > 0,
                getattr(self, "_transient_hide_empty", False),
                getattr(self, "_transient_full_bottles_only", False),
            )
        )

    def _on_sort_selected(self, idx: int) -> None:
        key = str(self._sort_combo.currentData() or "")
        if self._has_active_filters() or self._view_sort_key:
            self._view_sort_key = key
            self.apply_filter(emit_if_same_id=False)
            return
        if idx <= 0:
            return
        self._sort_combo.blockSignals(True)
        self._sort_combo.setCurrentIndex(0)
        self._sort_combo.blockSignals(False)
        if key:
            self.autoSortRequested.emit(key)

    def _on_selected(self, perfume: Perfume | None) -> None:
        self.detail_panel.set_perfume(perfume)

    @staticmethod
    def _on_double_clicked(perfume: Perfume) -> None:
        if perfume.primary_link:
            open_external_url(perfume.primary_link)

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.collection_list.set_palette_theme(palette)
        self.detail_panel.set_palette_theme(palette)

    def set_other_profiles(self, profiles: list[UserProfile]) -> None:
        self.batch_bar.set_other_profiles(profiles)
        self.detail_panel.set_other_profiles(profiles)

    def set_available_shops(self, shops: list[Shop]) -> None:
        self.detail_panel.set_available_shops(shops)
        self.batch_bar.set_available_shops(shops)

    def set_arena_stats(self, stats_by_id: dict[int, PerfumeRatingStats] | None) -> None:
        self.collection_list.set_arena_stats(stats_by_id)

    def set_undo_sort_visible(self, visible: bool) -> None:
        self.btn_undo_sort.setVisible(visible)

    def focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def focus_quick_add(self) -> None:
        self.quick_add_edit.setFocus()
        self.quick_add_edit.selectAll()

    def _sync_dynamic_filter_options(self) -> bool:
        kinds = [k for k in ITEM_KINDS if k] + [p.item_kind for p in self._all_owned if p.item_kind]
        reset_kind = sync_dynamic_combo_items(self.kind_filter, kinds, all_label="Forma: wszystkie")
        all_tags = [t for p in self._all_owned for t in (p.user_tags or [])]
        reset_tag = sync_dynamic_combo_items(
            self.tag_filter,
            all_tags,
            all_label="Tag: wszystkie",
            item_prefix="🏷 ",
            sort_values=True,
        )
        return reset_kind or reset_tag

    def load_collection(
        self,
        perfumes: list[Perfume],
        *,
        haystack_cache: dict[int, str],
        keep_selected_id: int | None = None,
        keep_selected_ids: set[int] | None = None,
        emit_if_same_id: bool = True,
    ) -> None:
        self._all_owned = list(perfumes)
        self._haystack_cache = haystack_cache
        self._sync_dynamic_filter_options()
        self.apply_filter(
            keep_selected_id=keep_selected_id,
            keep_selected_ids=keep_selected_ids,
            emit_if_same_id=emit_if_same_id,
        )

    def sync_order(self, ordered_ids: list[int]) -> None:
        """Synchronizuje wewnętrzną kolejność `_all_owned` po ręcznym przestawieniu Drag & Drop."""
        if not ordered_ids or not self._all_owned:
            return
        pos_map = {int(pid): pos for pos, pid in enumerate(ordered_ids)}
        for item in self._all_owned:
            if item.id is not None and int(item.id) in pos_map:
                item.rank_position = pos_map[int(item.id)]
        self._all_owned.sort(key=lambda x: (x.rank_position, x.id or 0))

    def update_perfume_in_view(
        self,
        perfume: Perfume,
        *,
        external_only: bool = False,
        sync_parfumo: bool = False,
        update_detail: bool = True,
    ) -> None:
        for idx, item in enumerate(self._all_owned):
            if item.id == perfume.id:
                self._all_owned[idx] = perfume
                break
        self.collection_list.update_perfume_item(perfume)
        if self._sync_dynamic_filter_options():
            self.apply_filter(keep_selected_id=perfume.id, emit_if_same_id=False)
        elif self._has_active_filters() and not external_only and hasattr(self, "_btn_refresh_filter"):
            self._btn_refresh_filter.show()
        elif not self._is_filter_active_for_hint():
            self._update_unfiltered_drag_hint()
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
        """Wsadowo aktualizuje wiele perfum na liście w O(N+K) z pojedynczym odświeżeniem viewportu."""
        if not perfumes:
            return
        by_id = {int(p.id): p for p in perfumes if p.id is not None}
        if not by_id:
            return
        for idx, item in enumerate(self._all_owned):
            if item.id is not None and int(item.id) in by_id:
                self._all_owned[idx] = by_id[int(item.id)]
        self.collection_list.update_perfume_items(by_id.values())
        if self._sync_dynamic_filter_options():
            self.apply_filter(emit_if_same_id=False)
        elif self._has_active_filters() and not external_only and hasattr(self, "_btn_refresh_filter"):
            self._btn_refresh_filter.show()
        elif not self._is_filter_active_for_hint():
            self._update_unfiltered_drag_hint()
        cur_id = self.detail_panel.current_perfume_id()
        if update_detail and cur_id is not None and int(cur_id) in by_id:
            cur_p = by_id[int(cur_id)]
            if external_only:
                self.detail_panel.refresh_external_fields(cur_p, sync_parfumo_inputs=sync_parfumo)
            else:
                self.detail_panel.set_perfume(cur_p)

    @staticmethod
    def _set_combo_by_data(combo: QComboBox, value: str) -> None:
        idx = combo.findData(value)
        combo.setCurrentIndex(idx if idx >= 0 else 0)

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
        self._view_sort_key = ""
        self._transient_hide_empty = False
        self._transient_full_bottles_only = False
        self._sort_combo.blockSignals(True)
        self._sort_combo.setCurrentIndex(0)
        self._sort_combo.blockSignals(False)
        self.apply_filter(emit_if_same_id=emit_if_same_id)

    def apply_quick_filter(
        self,
        *,
        query: str = "",
        tier: str = "",
        season: str = "",
        time_of_day: str = "",
        gender: str = "",
        kind: str = "",
        status: str = "",
        tag: str = "",
        sort_key: str = "",
        max_p100: float = 0.0,
        max_price: float = 0.0,
        hide_empty: bool = False,
        full_bottles_only: bool = False,
    ) -> None:
        """Ustawia wskazany filtr/wyszukiwanie (np. po kliknięciu wykresu w Statystykach lub presetu)."""
        self._transient_hide_empty = bool(hide_empty)
        self._transient_full_bottles_only = bool(full_bottles_only)
        self._search_timer.stop()
        self.search_edit.blockSignals(True)
        self.search_edit.setText(query)
        self.search_edit.blockSignals(False)

        for combo, val in (
            (self.tier_filter, tier),
            (self.season_filter, season),
            (self.time_filter, time_of_day),
            (self.gender_filter, gender),
            (self.kind_filter, kind),
            (self.status_filter, status),
            (self.tag_filter, tag),
        ):
            combo.blockSignals(True)
            self._set_combo_by_data(combo, val)
            combo.blockSignals(False)

        if hasattr(self, "_max_p100_spin"):
            self._max_p100_spin.blockSignals(True)
            self._max_p100_spin.setValue(max(0.0, float(max_p100 or 0.0)))
            self._max_p100_spin.blockSignals(False)
        if hasattr(self, "_max_price_spin"):
            self._max_price_spin.blockSignals(True)
            self._max_price_spin.setValue(max(0.0, float(max_price or 0.0)))
            self._max_price_spin.blockSignals(False)
        clean_sort = sort_key or ""
        self._view_sort_key = clean_sort
        self._sort_combo.blockSignals(True)
        self._set_combo_by_data(self._sort_combo, clean_sort)
        self._sort_combo.blockSignals(False)

        self.apply_filter(emit_if_same_id=True)

    def _is_filter_active_for_hint(self) -> bool:
        return self._has_active_filters()

    def _update_unfiltered_drag_hint(self) -> None:
        total_cnt = len(self._all_owned)
        low_cnt = sum(1 for p in self._all_owned if p.remaining_pct is not None and 0 < p.remaining_pct <= 20)
        empty_cnt = sum(1 for p in self._all_owned if p.remaining_pct is not None and p.remaining_pct == 0)
        unrated_cnt = sum(1 for p in self._all_owned if (p.user_rating or 0.0) <= 0)
        parts = [f"📦 {total_cnt} poz."]
        if low_cnt:
            parts.append(f"📉 kończy się: {low_cnt}")
        if empty_cnt:
            parts.append(f"🫙 puste: {empty_cnt}")
        if unrated_cnt and total_cnt:
            parts.append(f"⭐ bez oceny: {unrated_cnt}")
        summary_prefix = " · ".join(parts) + "  |  " if total_cnt else ""
        self._drag_hint.setText(
            f"{summary_prefix}💡 Przeciągaj karty jak klocki, Ctrl/Shift = edycja zbiorcza, PPM = menu, 2× = Fragrantica."
        )

    def apply_filter(
        self,
        _text=None,
        keep_selected_id: int | None = None,
        *,
        keep_selected_ids: set[int] | None = None,
        emit_if_same_id: bool = False,
    ) -> None:
        q = self.search_edit.text().strip()
        tier_f = str(self.tier_filter.currentData() or "")
        season_f = str(self.season_filter.currentData() or "")
        time_f = str(self.time_filter.currentData() or "")
        gender_f = str(self.gender_filter.currentData() or "")
        kind_f = str(self.kind_filter.currentData() or "")
        status_f = str(self.status_filter.currentData() or "")
        tag_f = str(self.tag_filter.currentData() or "")
        max_p100 = float(self._max_p100_spin.value()) if hasattr(self, "_max_p100_spin") else 0.0
        max_price = float(self._max_price_spin.value()) if hasattr(self, "_max_price_spin") else 0.0
        hide_empty_t = bool(getattr(self, "_transient_hide_empty", False))
        full_bottles_t = bool(getattr(self, "_transient_full_bottles_only", False))
        if hasattr(self, "_chip_hide_empty"):
            self._chip_hide_empty.setVisible(hide_empty_t)
        if hasattr(self, "_chip_full_bottles"):
            self._chip_full_bottles.setVisible(full_bottles_t)
        active_count = sum(1 for val in (q, tier_f, season_f, time_f, gender_f, kind_f, status_f, tag_f) if val)
        if max_p100 > 0:
            active_count += 1
        if max_price > 0:
            active_count += 1
        if hide_empty_t:
            active_count += 1
        if full_bottles_t:
            active_count += 1
        is_filtered = active_count > 0
        self._was_filtered = is_filtered

        if is_filtered:
            self._btn_clear_filters.setText(f"✕ Wyczyść ({active_count})")
        elif self._view_sort_key:
            self._btn_clear_filters.setText("↺ Reset sort.")
        self._btn_clear_filters.setVisible(is_filtered or bool(self._view_sort_key))
        if hasattr(self, "_btn_refresh_filter"):
            self._btn_refresh_filter.hide()

        if keep_selected_id is None:
            cur = self.collection_list.current_perfume()
            keep_selected_id = cur.id if cur else None

        arena_ids = (
            self._arena_tested_ids_provider()
            if status_f in ("not_in_arena", "in_arena") and callable(self._arena_tested_ids_provider)
            else None
        )
        worn_ids = (
            self._recent_worn_ids_provider()
            if status_f == "unworn_30d" and callable(self._recent_worn_ids_provider)
            else None
        )
        filtered = (
            filter_perfumes(
                self._all_owned,
                query=q,
                tier_f=tier_f,
                season_f=season_f,
                time_of_day_f=time_f,
                gender_f=gender_f,
                kind_f=kind_f,
                status_f=status_f,
                tag_f=tag_f,
                haystack_cache=self._haystack_cache,
                arena_tested_ids=arena_ids,
                recent_worn_ids=worn_ids,
                min_season_pct=float(self.season_threshold_pct()),
                min_time_pct=float(self.season_threshold_pct()),
            )
            if is_filtered
            else list(self._all_owned)
        )
        if max_p100 > 0:
            filtered = [
                p
                for p in filtered
                if (eff := effective_offer_price_per_100ml(p)) is not None and eff <= max_p100 + 1e-6
            ]
        if max_price > 0:
            filtered = [
                p
                for p in filtered
                if (pr := effective_pln_price(p)) is not None and pr <= max_price + 1e-6
            ]
        if hide_empty_t:
            filtered = [p for p in filtered if p.remaining_pct != 0]
        if full_bottles_t:
            from src.ui.layering_dialog import is_full_bottle_candidate  # noqa: PLC0415

            filtered = [p for p in filtered if is_full_bottle_candidate(p)]
        if self._view_sort_key:
            filtered = sort_perfumes_by_key(
                filtered,
                self._view_sort_key,
                arena_stats_by_id=getattr(self.collection_list, "_arena_stats_by_id", None),
            )
        self._last_filtered = list(filtered)
        if hasattr(self, "_btn_select_visible"):
            self._btn_select_visible.setVisible(is_filtered and len(filtered) >= 2)

        if is_filtered:
            self.collection_list.set_empty_state(
                "Brak zapachów pasujących do filtrów",
                "Kliknij „✕ Wyczyść” albo zmień kryteria wyszukiwania powyżej.",
            )
        else:
            self.collection_list.set_empty_state(
                "Twoja kolekcja jest jeszcze pusta",
                "Wpisz pierwszy zapach w polu powyżej [Ctrl+N] albo wklej listę w zakładce „Wklej i Dodaj”.",
            )

        can_reorder = not is_filtered and not bool(self._view_sort_key)
        self.collection_list.set_reorder_enabled(can_reorder)
        self._btn_up.setEnabled(can_reorder)
        self._btn_down.setEnabled(can_reorder)
        self._btn_top.setEnabled(can_reorder)
        self._sort_combo.setEnabled(True)
        arena_idx = self._sort_combo.findData("arena")
        if arena_idx >= 0 and (m := self._sort_combo.model()) is not None and (it := m.item(arena_idx)) is not None:
            it.setEnabled(True)
        self._sort_combo.setToolTip(
            "Tymczasowo sortuje przefiltrowany widok bez zmiany zapisanego rankingu"
            if is_filtered
            else "Automatycznie układa ranking całej kolekcji wg wybranego kryterium"
        )

        if is_filtered:
            sort_note = " · sortowanie widoku" if self._view_sort_key else ""
            self._drag_hint.setText(
                f"🔎 Aktywny filtr ({len(filtered)}/{len(self._all_owned)}{sort_note}). Sortowanie zmienia tylko widok — wyczyść filtry, aby przestawiać ranking."
            )
        elif self._view_sort_key:
            self._drag_hint.setText(
                "↕ Aktywne tymczasowe sortowanie widoku — przeciąganie jest wstrzymane. Kliknij „↺ Reset sort.”, aby przywrócić kolejność."
            )
        else:
            self._update_unfiltered_drag_hint()

        self.collection_list.load_perfumes(
            filtered,
            keep_selected_id=keep_selected_id,
            keep_selected_ids=keep_selected_ids,
            emit_if_same_id=emit_if_same_id,
        )
        self._refresh_smart_chip_highlights()

    def set_smart_providers(self, *, arena_tested_ids_cb=None, recent_worn_ids_cb=None) -> None:
        self._arena_tested_ids_provider = arena_tested_ids_cb
        self._recent_worn_ids_provider = recent_worn_ids_cb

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
        self.season_filter.setToolTip(f"Wymaga co najmniej {norm}% głosów społeczności dla wybranej pory roku")
        self.time_filter.setToolTip(f"Wymaga co najmniej {norm}% głosów społeczności dla wybranej pory dnia")
        if not emit_signal and (self.season_filter.currentData() or self.time_filter.currentData()):
            self.apply_filter(emit_if_same_id=False)

    def _on_season_threshold_changed(self) -> None:
        pct = self.season_threshold_pct()
        self.season_filter.setToolTip(f"Wymaga co najmniej {pct}% głosów społeczności dla wybranej pory roku")
        self.time_filter.setToolTip(f"Wymaga co najmniej {pct}% głosów społeczności dla wybranej pory dnia")
        self.seasonThresholdChanged.emit(pct)
        self.apply_filter(emit_if_same_id=False)

    def _emit_export_filtered(self) -> None:
        items = list(getattr(self, "_last_filtered", self._all_owned))
        lbl = f"Kolekcja (przefiltrowana: {len(items)})" if self._has_active_filters() else f"Kolekcja ({len(items)})"
        self.exportFilteredRequested.emit(items, lbl)

    def _emit_share_card_filtered(self) -> None:
        items = list(getattr(self, "_last_filtered", self._all_owned))
        lbl = f"Kolekcja — widok ({len(items)})" if self._has_active_filters() else "Moja Kolekcja"
        self.shareCardFilteredRequested.emit(items, lbl)

    def _current_filter_config(self) -> dict[str, str]:
        thr = self.season_threshold_pct()
        return {
            "query": self.search_edit.text().strip(),
            "tier": str(self.tier_filter.currentData() or ""),
            "season": str(self.season_filter.currentData() or ""),
            "time_of_day": str(self.time_filter.currentData() or ""),
            "season_thr": str(thr) if thr != 60 else "",
            "gender": str(self.gender_filter.currentData() or ""),
            "kind": str(self.kind_filter.currentData() or ""),
            "status": str(self.status_filter.currentData() or ""),
            "tag": str(self.tag_filter.currentData() or ""),
            "max_p100": f"{self._max_p100_spin.value():.0f}" if (hasattr(self, "_max_p100_spin") and self._max_p100_spin.value() > 0) else "",
            "max_price": f"{self._max_price_spin.value():.0f}" if (hasattr(self, "_max_price_spin") and self._max_price_spin.value() > 0) else "",
            "sort_key": self._view_sort_key,
        }

    def _is_preset_active(self, cfg: dict[str, str]) -> bool:
        cur = self._current_filter_config()
        keys = ("query", "tier", "season", "time_of_day", "gender", "kind", "status", "tag", "max_p100", "max_price")
        if any(str(cur.get(k) or "") != str(cfg.get(k) or "") for k in keys):
            return False
        if not any(cur.get(k) for k in keys):
            return False
        preset_sort = str(cfg.get("sort_key") or "")
        return str(cur.get("sort_key") or "") == preset_sort

    def _refresh_smart_chip_highlights(self) -> None:
        entries = getattr(self, "_smart_chip_entries", [])
        for btn, cfg in entries:
            active = self._is_preset_active(cfg)
            if active:
                btn.setStyleSheet(
                    f"padding: 3px 9px; font-size: 11px; font-weight: 700; "
                    f"border: 1px solid {self._palette.accent}; color: {self._palette.accent};"
                )
            else:
                btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")

    def _rebuild_smart_chips(self) -> None:
        clear_layout_widgets(self._smart_row)
        self._smart_chip_entries: list[tuple[QPushButton, dict[str, str]]] = []

        builtin_presets: list[tuple[str, dict[str, str]]] = [
            ("📉 Kończące się ≤20%", {"status": "low_level"}),
            ("🧪 Odlewki/próbki", {"status": "samples_decants"}),
            ("⭐ Bez oceny", {"status": "unrated"}),
            ("⚔️ Nieprzetestowane", {"status": "not_in_arena"}),
            ("🕰️ Nienoszone >30d", {"status": "unworn_30d"}),
        ]
        for label, cfg in builtin_presets:
            btn = QPushButton(label)
            btn.setProperty("variant", "chip")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=cfg: self._apply_preset_dict(c))
            self._smart_row.addWidget(btn)
            self._smart_chip_entries.append((btn, cfg))

        for idx, view in enumerate(self._saved_views):
            name = str(view.get("name") or "").strip()
            if not name:
                continue
            btn = QPushButton(f"🔖 {escape_qt_mnemonic(name)}")
            btn.setProperty("variant", "chip")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(format_saved_view_tooltip(view))
            btn.clicked.connect(lambda _=False, v=view: self._apply_preset_dict(v))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, i=idx, b=btn, v_name=name: self._show_saved_view_menu(b, pos, i, v_name)
            )
            self._smart_row.addWidget(btn)
            self._smart_chip_entries.append((btn, view))

        btn_save = QPushButton("💾 Zapisz widok")
        btn_save.setProperty("variant", "chip")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        btn_save.setToolTip("Zapisuje bieżący zestaw filtrów (i sortowanie widoku) jako szybki chip w tym profilu")
        btn_save.clicked.connect(self._on_save_current_view)
        self._smart_row.addWidget(btn_save)
        if not isinstance(self._smart_row, FlowLayout):
            self._smart_row.addStretch()
        self._refresh_smart_chip_highlights()

    def _show_saved_view_menu(self, btn: QPushButton, pos, index: int, view_name: str) -> None:
        menu = QMenu(btn)
        act_rename = menu.addAction("✎ Zmień nazwę...")
        act_overwrite = menu.addAction("💾 Nadpisz bieżącymi filtrami")
        act_left = menu.addAction("← Przesuń w lewo")
        act_left.setEnabled(index > 0)
        act_right = menu.addAction("→ Przesuń w prawo")
        act_right.setEnabled(index < len(self._saved_views) - 1)
        menu.addSeparator()
        act_del = menu.addAction(f"🗑 Usuń widok „{escape_qt_mnemonic(view_name)}”")
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen == act_rename:
            self._rename_saved_view(index)
        elif chosen == act_overwrite:
            self._overwrite_saved_view(index)
        elif chosen == act_left:
            self._saved_views = move_saved_view(self._saved_views, index, -1)
            self._rebuild_smart_chips()
            self.smartViewsChanged.emit(list(self._saved_views))
        elif chosen == act_right:
            self._saved_views = move_saved_view(self._saved_views, index, 1)
            self._rebuild_smart_chips()
            self.smartViewsChanged.emit(list(self._saved_views))
        elif chosen == act_del:
            self._remove_saved_view(index)

    def _apply_preset_dict(self, cfg: dict[str, str]) -> None:
        if self._is_preset_active(cfg):
            self.clear_all_filters(emit_if_same_id=False)
            return
        raw_p100 = str(cfg.get("max_p100") or "").strip()
        raw_pr = str(cfg.get("max_price") or "").strip()
        raw_thr = str(cfg.get("season_thr") or "").strip()
        if raw_thr.isdigit() and int(raw_thr) in (40, 50, 60):
            self.set_season_threshold_pct(int(raw_thr), emit_signal=False)
        self.apply_quick_filter(
            query=str(cfg.get("query") or ""),
            tier=str(cfg.get("tier") or ""),
            season=str(cfg.get("season") or ""),
            time_of_day=str(cfg.get("time_of_day") or ""),
            gender=str(cfg.get("gender") or ""),
            kind=str(cfg.get("kind") or ""),
            status=str(cfg.get("status") or ""),
            tag=str(cfg.get("tag") or ""),
            sort_key=str(cfg.get("sort_key") or ""),
            max_p100=float(raw_p100) if raw_p100.replace(".", "", 1).isdigit() else 0.0,
            max_price=float(raw_pr) if raw_pr.replace(".", "", 1).isdigit() else 0.0,
        )

    def _on_save_current_view(self) -> None:
        from PySide6.QtWidgets import QMessageBox  # noqa: PLC0415

        from src.ui.widgets import show_plain_message  # noqa: PLC0415

        cfg = self._current_filter_config()
        if not any(v for k, v in cfg.items() if k != "sort_key"):
            show_plain_message(
                self,
                "Brak aktywnych filtrów",
                "Ustaw wyszukiwanie lub przynajmniej jeden filtr, aby zapisać szybki widok.",
                icon=QMessageBox.Icon.Information,
            )
            return
        name, ok = QInputDialog.getText(
            self,
            "Zapisz widok filtrów",
            "Nazwa szybkiego widoku (maks. 28 zn., np. Biuro wiosna):",
        )
        clean_name = name.strip()[:28]
        if not ok or not clean_name:
            return
        clean_cf = clean_name.casefold()
        existing_dup = next((v for v in self._saved_views if str(v.get("name") or "").casefold() == clean_cf), None)
        if existing_dup is not None:
            reply = show_plain_message(
                self,
                "Nadpisać istniejący widok?",
                f"Widok „{existing_dup.get('name')}” już istnieje. Zastąpić go bieżącymi filtrami?",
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
                f"Osiągnięto limit 16 widoków. Zapisanie „{clean_name}” usunie najstarszy widok „{oldest_name}”.\nKontynuować?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        cfg["name"] = clean_name
        self._saved_views = [v for v in self._saved_views if str(v.get("name") or "").casefold() != clean_cf]
        self._saved_views.append(cfg)
        self._saved_views = self._saved_views[-16:]
        self._rebuild_smart_chips()
        self.smartViewsChanged.emit(list(self._saved_views))

    def _rename_saved_view(self, index: int) -> None:
        from PySide6.QtWidgets import QMessageBox  # noqa: PLC0415

        from src.ui.widgets import show_plain_message  # noqa: PLC0415

        if not (0 <= index < len(self._saved_views)):
            return
        old_name = str(self._saved_views[index].get("name") or "")
        new_name, ok = QInputDialog.getText(
            self,
            "Zmień nazwę widoku",
            "Nowa nazwa widoku (maks. 28 zn.):",
            text=old_name,
        )
        clean_name = new_name.strip()[:28]
        if not ok or not clean_name or clean_name == old_name:
            return
        clean_cf = clean_name.casefold()
        if any(i != index and str(v.get("name") or "").casefold() == clean_cf for i, v in enumerate(self._saved_views)):
            reply = show_plain_message(
                self,
                "Nadpisać istniejący widok?",
                f"Widok „{clean_name}” już istnieje. Zastąpić go zmienionym widokiem?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._saved_views = [
            v for i, v in enumerate(self._saved_views) if i == index or str(v.get("name") or "").casefold() != clean_cf
        ]
        for v in self._saved_views:
            if v.get("name") == old_name:
                v["name"] = clean_name
                break
        self._rebuild_smart_chips()
        self.smartViewsChanged.emit(list(self._saved_views))

    def _overwrite_saved_view(self, index: int) -> None:
        from PySide6.QtWidgets import QMessageBox  # noqa: PLC0415

        from src.ui.widgets import show_plain_message  # noqa: PLC0415

        if not (0 <= index < len(self._saved_views)):
            return
        cfg = self._current_filter_config()
        if not any(v for k, v in cfg.items() if k != "sort_key"):
            show_plain_message(
                self,
                "Brak aktywnych filtrów",
                "Ustaw wyszukiwanie lub przynajmniej jeden filtr przed nadpisaniem widoku.",
                icon=QMessageBox.Icon.Information,
            )
            return
        cfg["name"] = str(self._saved_views[index].get("name") or "")
        self._saved_views[index] = cfg
        self._rebuild_smart_chips()
        self.smartViewsChanged.emit(list(self._saved_views))

    def _remove_saved_view(self, index: int) -> None:
        if 0 <= index < len(self._saved_views):
            self._saved_views.pop(index)
            self._rebuild_smart_chips()
            self.smartViewsChanged.emit(list(self._saved_views))
