"""Zakładka głównej kolekcji i rankingu perfum (wydzielona z MainWindow)."""

from __future__ import annotations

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
)
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import DraggablePerfumeList, build_fetch_menu, set_plain_text_format


class CollectionTab(QWidget):
    """Widok Kolekcji i Rankingu: szybkie dodawanie, wyszukiwarka, 5 filtrów, lista D&D i inspektor."""

    quickAddRequested = Signal(str)  # raw text
    enrichMissingRequested = Signal()
    enrichPerfumeHubRequested = Signal()
    syncParfumoRequested = Signal()
    extractRawLinksRequested = Signal()
    sotdRequested = Signal()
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
                on_perfumehub=self.enrichPerfumeHubRequested.emit,
                on_parfumo_autosync=self.syncParfumoRequested.emit,
                on_extract_raw_links=self.extractRawLinksRequested.emit,
            )
        )

        btn_sotd = QPushButton("✨ Co dziś nałożyć?")
        btn_sotd.setToolTip("Inteligentny doradca dnia (SOTD) na podstawie pory roku, rankingu Areny i Dziennika")
        btn_sotd.clicked.connect(self.sotdRequested.emit)

        top_row.addWidget(self.quick_add_edit, 1)
        top_row.addWidget(btn_quick_add)
        top_row.addWidget(btn_sotd)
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
        self._sort_combo.addItem("Wg mojej oceny (malejąco)", "user_rating")
        self._sort_combo.addItem("Wg oceny Fragrantica", "fragrantica")
        self._sort_combo.addItem("Wg trwałości (Parfumo / Fragr.)", "longevity")
        self._sort_combo.addItem("Wg rankingu Areny Testów", "arena")
        self._sort_combo.addItem("Alfabetycznie A→Z", "alpha")
        self._sort_combo.currentIndexChanged.connect(self._on_sort_selected)

        self.btn_undo_sort = QPushButton("↩ Cofnij sortowanie")
        self.btn_undo_sort.setToolTip("Przywraca kolejność rankingu sprzed ostatniego auto-sortowania [Ctrl+Z]")
        self.btn_undo_sort.clicked.connect(self.undoSortRequested.emit)
        self.btn_undo_sort.hide()

        filter_row.addWidget(self.search_edit, 2)
        filter_row.addWidget(self._btn_up)
        filter_row.addWidget(self._btn_down)
        filter_row.addWidget(self._btn_top)
        filter_row.addWidget(self._sort_combo)
        filter_row.addWidget(self.btn_undo_sort)
        layout.addLayout(filter_row)

        adv_row = QHBoxLayout()
        adv_row.setSpacing(8)

        self.tier_filter = QComboBox()
        self.tier_filter.addItem("Tier: wszystkie", "")
        for t in VALID_TIERS:
            self.tier_filter.addItem(f"Tier {t}", t)
        self.tier_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.season_filter = populate_combo_options(
            QComboBox(), SEASON_FILTER_OPTIONS, all_label="Pora roku: wszystkie"
        )
        self.season_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.time_filter = populate_combo_options(
            QComboBox(), TIME_OF_DAY_FILTER_OPTIONS, all_label="Pora dnia: wszystkie"
        )
        self.time_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.gender_filter = populate_combo_options(
            QComboBox(), GENDER_FILTER_OPTIONS, all_label="Płeć: wszystkie"
        )
        self.gender_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.kind_filter = QComboBox()
        self.kind_filter.addItem("Forma: wszystkie", "")
        for k in ITEM_KINDS:
            if k:
                self.kind_filter.addItem(k, k)
        self.kind_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self.status_filter = QComboBox()
        self.status_filter.addItem("Status: wszystkie", "")
        self.status_filter.addItem("Brak linku / niepobrane", "missing")
        self.status_filter.addItem("Z moimi notatkami", "with_notes")
        self.status_filter.addItem("📉 Kończy się (≤20%)", "low_level")
        self.status_filter.addItem("🫙 Puste flakony (0%)", "empty_bottle")
        self.status_filter.addItem("⭐ Bez oceny", "unrated")
        self.status_filter.addItem("🧪 Tylko odlewki i próbki", "samples_decants")
        self.status_filter.addItem("⚔️ Nieprzetestowane w Arenie", "not_in_arena")
        self.status_filter.addItem("🕰️ Nienoszone > 30 dni", "unworn_30d")
        self.status_filter.currentIndexChanged.connect(lambda: self.apply_filter(emit_if_same_id=False))

        self._btn_clear_filters = QPushButton("✕ Wyczyść")
        self._btn_clear_filters.setStyleSheet("padding: 5px 10px; font-size: 12px;")
        self._btn_clear_filters.clicked.connect(lambda: self.clear_all_filters(emit_if_same_id=False))
        self._btn_clear_filters.hide()

        adv_row.addWidget(self.tier_filter, 1)
        adv_row.addWidget(self.season_filter, 1)
        adv_row.addWidget(self.time_filter, 1)
        adv_row.addWidget(self.gender_filter, 1)
        adv_row.addWidget(self.kind_filter, 1)
        adv_row.addWidget(self.status_filter, 1)
        adv_row.addWidget(self._btn_clear_filters)
        layout.addLayout(adv_row)

        # Pasek szybkich widoków (Smart Chips + zapisane presety użytkownika)
        self._smart_row = QHBoxLayout()
        self._smart_row.setSpacing(6)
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

    def _on_sort_selected(self, idx: int) -> None:
        if idx <= 0:
            return
        key = str(self._sort_combo.currentData() or "")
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

    def set_undo_sort_visible(self, visible: bool) -> None:
        self.btn_undo_sort.setVisible(visible)

    def focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def focus_quick_add(self) -> None:
        self.quick_add_edit.setFocus()
        self.quick_add_edit.selectAll()

    def load_collection(
        self,
        perfumes: list[Perfume],
        *,
        haystack_cache: dict[int, str],
        keep_selected_id: int | None = None,
        emit_if_same_id: bool = True,
    ) -> None:
        self._all_owned = list(perfumes)
        self._haystack_cache = haystack_cache
        self.apply_filter(keep_selected_id=keep_selected_id, emit_if_same_id=emit_if_same_id)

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
        ):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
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
    ) -> None:
        """Ustawia wskazany filtr/wyszukiwanie (np. po kliknięciu wykresu w Statystykach)."""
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
        ):
            combo.blockSignals(True)
            self._set_combo_by_data(combo, val)
            combo.blockSignals(False)

        self.apply_filter(emit_if_same_id=True)

    def apply_filter(
        self,
        _text=None,
        keep_selected_id: int | None = None,
        *,
        emit_if_same_id: bool = False,
    ) -> None:
        q = self.search_edit.text().strip()
        tier_f = str(self.tier_filter.currentData() or "")
        season_f = str(self.season_filter.currentData() or "")
        time_f = str(self.time_filter.currentData() or "")
        gender_f = str(self.gender_filter.currentData() or "")
        kind_f = str(self.kind_filter.currentData() or "")
        status_f = str(self.status_filter.currentData() or "")
        active_count = sum(1 for val in (q, tier_f, season_f, time_f, gender_f, kind_f, status_f) if val)
        is_filtered = active_count > 0

        if is_filtered:
            self._btn_clear_filters.setText(f"✕ Wyczyść ({active_count})")
        self._btn_clear_filters.setVisible(is_filtered)

        if keep_selected_id is None:
            cur = self.collection_list.current_perfume()
            keep_selected_id = cur.id if cur else None

        arena_ids = (
            self._arena_tested_ids_provider()
            if status_f == "not_in_arena" and callable(self._arena_tested_ids_provider)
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
                haystack_cache=self._haystack_cache,
                arena_tested_ids=arena_ids,
                recent_worn_ids=worn_ids,
            )
            if is_filtered
            else list(self._all_owned)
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
        self._sort_combo.setEnabled(not is_filtered)
        self._sort_combo.setToolTip(
            "Wyczyść aktywne filtry, aby automatycznie posortować cały ranking"
            if is_filtered
            else "Automatycznie układa ranking całej kolekcji wg wybranego kryterium"
        )

        if is_filtered:
            self._drag_hint.setText(
                f"🔎 Aktywny filtr ({len(filtered)}/{len(self._all_owned)}). Wyczyść filtry, aby zmieniać kolejność rankingu."
            )
        else:
            self._drag_hint.setText(
                "💡 Przeciągaj karty jak klocki, użyj Ctrl/Shift do edycji zbiorczej, PPM po menu lub 2× aby otworzyć Fragrantica."
            )

        self.collection_list.load_perfumes(
            filtered,
            keep_selected_id=keep_selected_id,
            emit_if_same_id=emit_if_same_id,
        )

    def set_smart_providers(self, *, arena_tested_ids_cb=None, recent_worn_ids_cb=None) -> None:
        self._arena_tested_ids_provider = arena_tested_ids_cb
        self._recent_worn_ids_provider = recent_worn_ids_cb

    def set_saved_views(self, views: list[dict[str, str]]) -> None:
        self._saved_views = [dict(v) for v in views if isinstance(v, dict) and v.get("name")][:8]
        self._rebuild_smart_chips()

    def _rebuild_smart_chips(self) -> None:
        while self._smart_row.count():
            item = self._smart_row.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()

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
            btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
            btn.clicked.connect(lambda _=False, c=cfg: self._apply_preset_dict(c))
            self._smart_row.addWidget(btn)

        for idx, view in enumerate(self._saved_views):
            name = str(view.get("name") or "").strip()
            if not name:
                continue
            btn = QPushButton(f"🔖 {name}")
            btn.setProperty("variant", "chip")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
            btn.setToolTip("Kliknij, aby zastosować zapisany widok (PPM usuwa widok)")
            btn.clicked.connect(lambda _=False, v=view: self._apply_preset_dict(v))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda _pos, i=idx: self._remove_saved_view(i))
            self._smart_row.addWidget(btn)

        btn_save = QPushButton("💾 Zapisz widok")
        btn_save.setProperty("variant", "chip")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        btn_save.setToolTip("Zapisuje bieżący zestaw filtrów jako szybki chip w tym profilu")
        btn_save.clicked.connect(self._on_save_current_view)
        self._smart_row.addWidget(btn_save)
        self._smart_row.addStretch()

    def _apply_preset_dict(self, cfg: dict[str, str]) -> None:
        self.apply_preset_filter(
            query=str(cfg.get("query") or ""),
            tier=str(cfg.get("tier") or ""),
            season=str(cfg.get("season") or ""),
            time_of_day=str(cfg.get("time_of_day") or ""),
            gender=str(cfg.get("gender") or ""),
            kind=str(cfg.get("kind") or ""),
            status=str(cfg.get("status") or ""),
        )

    def _on_save_current_view(self) -> None:
        cfg = {
            "query": self.search_edit.text().strip(),
            "tier": str(self.tier_filter.currentData() or ""),
            "season": str(self.season_filter.currentData() or ""),
            "time_of_day": str(self.time_filter.currentData() or ""),
            "gender": str(self.gender_filter.currentData() or ""),
            "kind": str(self.kind_filter.currentData() or ""),
            "status": str(self.status_filter.currentData() or ""),
        }
        if not any(cfg.values()):
            return
        name, ok = QInputDialog.getText(self, "Zapisz widok filtrów", "Nazwa szybkiego widoku (np. Biuro wiosna):")
        clean_name = name.strip()[:28]
        if not ok or not clean_name:
            return
        cfg["name"] = clean_name
        self._saved_views = [v for v in self._saved_views if v.get("name") != clean_name]
        self._saved_views.append(cfg)
        self._saved_views = self._saved_views[-8:]
        self._rebuild_smart_chips()
        self.smartViewsChanged.emit(list(self._saved_views))

    def _remove_saved_view(self, index: int) -> None:
        if 0 <= index < len(self._saved_views):
            self._saved_views.pop(index)
            self._rebuild_smart_chips()
            self.smartViewsChanged.emit(list(self._saved_views))
