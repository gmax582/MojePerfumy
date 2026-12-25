"""Zakładka głównej kolekcji i rankingu perfum (wydzielona z MainWindow)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import filter_perfumes
from src.enrichment import open_external_url
from src.models import ITEM_KINDS, VALID_TIERS, Perfume, Shop, UserProfile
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
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    DraggablePerfumeList,
    FlowLayout,
    build_fetch_menu,
    clear_layout_widgets,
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

        from PySide6.QtWidgets import QMenu  # noqa: PLC0415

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
        self._sort_combo.addItem("Wg Tieru (S→D)", "tier")
        self._sort_combo.addItem("Wg oceny Fragrantica", "fragrantica")
        self._sort_combo.addItem("Wg oceny Parfumo", "parfumo")
        self._sort_combo.addItem("Wg trwałości (Parfumo / Fragr.)", "longevity")
        self._sort_combo.addItem("Wg ceny za 100 ml (rosnąco)", "price_100_asc")
        self._sort_combo.addItem("Wg ceny za 100 ml (malejąco)", "price_100_desc")
        self._sort_combo.addItem("Wg poziomu płynu (najmniej)", "remaining_asc")
        self._sort_combo.addItem("Wg poziomu płynu (najwięcej)", "remaining_desc")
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
        self.time_filter.setToolTip("Wymaga co najmniej 60% głosów społeczności dla wybranej pory dnia")
        self.time_filter.setMinimumWidth(140)
        self.time_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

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

        self._btn_clear_filters = QPushButton("✕ Wyczyść")
        self._btn_clear_filters.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_clear_filters.clicked.connect(lambda: self.clear_all_filters(emit_if_same_id=False))
        self._btn_clear_filters.hide()

        adv_row.addWidget(self.tier_filter)
        adv_row.addWidget(self.season_filter)
        adv_row.addWidget(self.time_filter)
        adv_row.addWidget(self.gender_filter)
        adv_row.addWidget(self.kind_filter)
        adv_row.addWidget(self.status_filter)
        adv_row.addWidget(self.tag_filter)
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
        self.collection_list.selectionCountChanged.connect(self.batch_bar.set_selection_count)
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
            )
        )

    def _on_sort_selected(self, idx: int) -> None:
        key = str(self._sort_combo.currentData() or "")
        if self._has_active_filters():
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
        self._view_sort_key = ""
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
    ) -> None:
        """Ustawia wskazany filtr/wyszukiwanie (np. po kliknięciu wykresu w Statystykach lub presetu)."""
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

        clean_sort = sort_key or ""
        self._view_sort_key = clean_sort
        self._sort_combo.blockSignals(True)
        self._set_combo_by_data(self._sort_combo, clean_sort)
        self._sort_combo.blockSignals(False)

        self.apply_filter(emit_if_same_id=True)

    def _is_filter_active_for_hint(self) -> bool:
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
            )
        )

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
        active_count = sum(1 for val in (q, tier_f, season_f, time_f, gender_f, kind_f, status_f, tag_f) if val)
        is_filtered = active_count > 0

        if not is_filtered and (self._was_filtered or self._view_sort_key):
            self._view_sort_key = ""
            self._sort_combo.blockSignals(True)
            self._sort_combo.setCurrentIndex(0)
            self._sort_combo.blockSignals(False)
        self._was_filtered = is_filtered

        if is_filtered:
            self._btn_clear_filters.setText(f"✕ Wyczyść ({active_count})")
        self._btn_clear_filters.setVisible(is_filtered)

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
            )
            if is_filtered
            else list(self._all_owned)
        )
        if is_filtered and self._view_sort_key:
            filtered = sort_perfumes_by_key(
                filtered,
                self._view_sort_key,
                arena_stats_by_id=getattr(self.collection_list, "_arena_stats_by_id", None),
            )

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

        self.collection_list.set_reorder_enabled(not is_filtered)
        self._btn_up.setEnabled(not is_filtered)
        self._btn_down.setEnabled(not is_filtered)
        self._btn_top.setEnabled(not is_filtered)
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

    def _current_filter_config(self) -> dict[str, str]:
        return {
            "query": self.search_edit.text().strip(),
            "tier": str(self.tier_filter.currentData() or ""),
            "season": str(self.season_filter.currentData() or ""),
            "time_of_day": str(self.time_filter.currentData() or ""),
            "gender": str(self.gender_filter.currentData() or ""),
            "kind": str(self.kind_filter.currentData() or ""),
            "status": str(self.status_filter.currentData() or ""),
            "tag": str(self.tag_filter.currentData() or ""),
            "sort_key": self._view_sort_key,
        }

    def _is_preset_active(self, cfg: dict[str, str]) -> bool:
        cur = self._current_filter_config()
        keys = ("query", "tier", "season", "time_of_day", "gender", "kind", "status", "tag")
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
            raw_sk = str(view.get("sort_key") or "")
            sort_label = raw_sk
            if raw_sk:
                s_idx = self._sort_combo.findData(raw_sk)
                if s_idx >= 0:
                    sort_label = self._sort_combo.itemText(s_idx)
            sort_tip = f" · sortowanie: {sort_label}" if raw_sk else ""
            btn.setToolTip(f"Kliknij, aby zastosować zapisany widok{sort_tip} (PPM: edycja / nadpisanie / usunięcie)")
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
        from PySide6.QtWidgets import QMenu  # noqa: PLC0415

        menu = QMenu(btn)
        act_rename = menu.addAction("✎ Zmień nazwę...")
        act_overwrite = menu.addAction("💾 Nadpisz bieżącymi filtrami")
        menu.addSeparator()
        act_del = menu.addAction(f"🗑 Usuń widok „{escape_qt_mnemonic(view_name)}”")
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen == act_rename:
            self._rename_saved_view(index)
        elif chosen == act_overwrite:
            self._overwrite_saved_view(index)
        elif chosen == act_del:
            self._remove_saved_view(index)

    def _apply_preset_dict(self, cfg: dict[str, str]) -> None:
        if self._is_preset_active(cfg):
            self.clear_all_filters(emit_if_same_id=False)
            return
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
