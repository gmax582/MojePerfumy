"""Mixin zakładek „Profesjonalny Ranking” i „Historia testów” dla RankingArenaTab."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import normalize_search_text
from src.models import Perfume
from src.ranking_engine import (
    PerfumeRatingStats,
    RankingOverview,
    RankingSession,
    RankingSessionItem,
    compute_head_to_head,
    default_spot_labels,
    format_ranking_report,
)
from src.ui.arena_dialogs import HeadToHeadDialog
from src.ui.arena_slot_card import PLACE_LABELS as _PLACE_LABELS
from src.ui.widgets import install_no_wheel_without_focus, plain_tooltip, show_plain_message

if TYPE_CHECKING:
    from src.database import PerfumeDatabase
    from src.ui.theme import ThemePalette

_MODE_LABELS: dict[str, str] = {
    "optimal": "Optymalny",
    "top_clash": "Walka o TOP",
    "calibrate_new": "Kalibracja nowości",
    "inconsistency": "Dogrywka",
    "manual": "Ręczny",
}


class RankingArenaViewsMixin:
    """Buduje i obsługuje podzakładki Rankingu oraz Historii sesji w Arenie Testów."""

    if TYPE_CHECKING:
        _db: PerfumeDatabase
        _palette: ThemePalette
        _sessions: list[RankingSession]
        _stats: list[PerfumeRatingStats]
        _stats_by_id: dict[int, PerfumeRatingStats]
        _overview: RankingOverview
        _excluded_ids: set[int]
        _editing_session_id: int | None
        _current_items: list[Any]
        _get_perfumes: Callable[[str | None], list[Perfume]]
        _get_profile_name: Callable[[], str]
        _session_note_edit: Any
        _subtabs: Any
        _toast_action_enabled: bool
        _deleted_history_stack: list[list[RankingSession]]
        _last_deleted_sessions: list[RankingSession]
        toastRequested: Any
        toastActionRequested: Any
        jumpToPerfumeRequested: Any
        applyRankingToCollectionRequested: Any
        applySuggestedTiersRequested: Any

        def _add_kpi_card(self, parent_layout: QHBoxLayout, title: str, color: str) -> tuple[QLabel, QLabel]: ...
        def _all_perfumes_map(self) -> dict[int, Perfume]: ...
        def _clear_editing_session_meta(self) -> None: ...
        def _clear_slot_pins(self) -> None: ...
        def _confirm_discard_round_work(self) -> bool: ...
        def _load_session_into_arena(self, session_id: int) -> None: ...
        def _start_round_with_ids(self, ids: list[int], *, status_text: str) -> None: ...
        def refresh(self) -> None: ...

    def _build_ranking_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_tested_val, self._kpi_tested_sub = self._add_kpi_card(kpi_row, "Przetestowane", self._palette.accent)
        self._kpi_sessions_val, self._kpi_sessions_sub = self._add_kpi_card(kpi_row, "Sesje / pojedynki", self._palette.blue)
        self._kpi_conf_val, self._kpi_conf_sub = self._add_kpi_card(kpi_row, "Średnia pewność", self._palette.success)
        self._kpi_rem_val, self._kpi_rem_sub = self._add_kpi_card(kpi_row, "Do pełnej kalibracji", self._palette.purple)
        layout.addLayout(kpi_row)

        bar = QHBoxLayout()
        bar.setSpacing(8)

        self._btn_apply_order = QPushButton("📥 Zastosuj kolejność do Kolekcji")
        self._btn_apply_order.setProperty("variant", "primary")
        self._btn_apply_order.setToolTip(
            "Ustawia wyliczony ranking w zakładce Kolekcja (z możliwością cofnięcia przez „Cofnij sortowanie”)"
        )
        self._btn_apply_order.clicked.connect(self._on_apply_ranking_to_collection)

        self._btn_apply_tiers = QPushButton("🏷 Zastosuj sugerowane Tiery S–D")
        self._btn_apply_tiers.clicked.connect(self._on_apply_suggested_tiers)

        self._btn_rematch = QPushButton("⚔️ Dogrywka z zaznaczonych (2–4)")
        self._btn_rematch.setToolTip("Zaznacz 2–4 wiersze z Ctrl/Shift i uruchom dla nich bezpośredni test")
        self._btn_rematch.clicked.connect(self._start_rematch_from_selection)

        self._btn_toggle_exclude = QPushButton("🚫 Wyklucz / przywróć zaznaczone")
        self._btn_toggle_exclude.setToolTip("Wyklucza zaznaczone perfumy z automatycznego doboru czwórek (lub przywraca)")
        self._btn_toggle_exclude.clicked.connect(self._toggle_exclude_selected)

        self._btn_manage_excluded = QPushButton("🚫 Wykluczone (0)")
        self._btn_manage_excluded.setToolTip("Przeglądaj i przywracaj wszystkie wykluczone zapachy (również spoza bieżącego filtra)")
        self._btn_manage_excluded.clicked.connect(self._open_excluded_manager_dialog)
        self._btn_manage_excluded.hide()

        self._btn_h2h = QPushButton("🔍 Bilans H2H")
        self._btn_h2h.setToolTip("Pokaż bilans bezpośrednich pojedynków (W / P / R) dla zaznaczonego zapachu")
        self._btn_h2h.clicked.connect(self._show_selected_h2h)

        self._btn_compare_rank = QPushButton("⚖️ Porównaj")
        self._btn_compare_rank.setToolTip("Porównaj 2–4 zaznaczone zapachy z tabeli rankingu obok siebie")
        self._btn_compare_rank.clicked.connect(self._compare_selected_ranking)

        self._btn_copy_report = QPushButton("📋 Kopiuj raport")
        self._btn_copy_report.clicked.connect(self._copy_ranking_report)

        self._btn_share_arena_png = QPushButton("🖼️ Karta PNG")
        self._btn_share_arena_png.setToolTip("Generuje grafikę PNG z czołówką Rankingu Areny")
        self._btn_share_arena_png.clicked.connect(self._export_arena_share_png)

        bar.addWidget(self._btn_apply_order)
        bar.addWidget(self._btn_apply_tiers)
        bar.addWidget(self._btn_rematch)
        bar.addWidget(self._btn_h2h)
        bar.addWidget(self._btn_compare_rank)
        bar.addWidget(self._btn_toggle_exclude)
        bar.addWidget(self._btn_manage_excluded)
        bar.addStretch()
        bar.addWidget(self._btn_share_arena_png)
        bar.addWidget(self._btn_copy_report)
        layout.addLayout(bar)

        rank_flt = QHBoxLayout()
        rank_flt.setSpacing(8)
        self._ranking_search_edit = QLineEdit()
        self._ranking_search_edit.setClearButtonEnabled(True)
        self._ranking_search_edit.setPlaceholderText("🔎 Szukaj w tabeli rankingu...")
        self._ranking_search_edit.textChanged.connect(self._apply_ranking_filters)
        self._ranking_filter_combo = QComboBox()
        self._ranking_filter_combo.addItem("Widok: Wszystkie", "")
        self._ranking_filter_combo.addItem("Tylko testowane", "tested")
        self._ranking_filter_combo.addItem("Tylko Kolekcja", "owned")
        self._ranking_filter_combo.addItem("⚠ Tylko niespójne", "inconsistent")
        self._ranking_filter_combo.addItem("🚫 Tylko wykluczone", "excluded")
        self._ranking_filter_combo.currentIndexChanged.connect(self._apply_ranking_filters)
        self._ranking_tier_combo = QComboBox()
        self._ranking_tier_combo.addItem("Sug. Tier: wszystkie", "")
        for t in ("S", "A", "B", "C", "D"):
            self._ranking_tier_combo.addItem(f"Tier {t}", t)
        self._ranking_tier_combo.currentIndexChanged.connect(self._apply_ranking_filters)
        self._ranking_season_combo = QComboBox()
        self._ranking_season_combo.addItem("Sezon: wszystkie", "")
        for lbl, val in (("Zima", "winter"), ("Wiosna", "spring"), ("Lato", "summer"), ("Jesień", "autumn")):
            self._ranking_season_combo.addItem(lbl, val)
        self._ranking_season_combo.currentIndexChanged.connect(self._apply_ranking_filters)
        self._ranking_kind_combo = QComboBox()
        self._ranking_kind_combo.addItem("Forma: wszystkie", "")
        for k_lbl in ("Flakon", "Odlewka", "Próbka", "Miniatura"):
            self._ranking_kind_combo.addItem(k_lbl, k_lbl)
        self._ranking_kind_combo.currentIndexChanged.connect(self._apply_ranking_filters)
        self._ranking_tag_combo = QComboBox()
        self._ranking_tag_combo.addItem("Tag: wszystkie", "")
        self._ranking_tag_combo.setMaximumWidth(160)
        self._ranking_tag_combo.currentIndexChanged.connect(self._apply_ranking_filters)
        self._btn_ranking_clear_filters = QPushButton("✕ Wyczyść")
        self._btn_ranking_clear_filters.setToolTip("Resetuje wyszukiwarkę i wszystkie filtry Rankingu")
        self._btn_ranking_clear_filters.clicked.connect(self._clear_ranking_filters)
        self._btn_ranking_clear_filters.hide()
        install_no_wheel_without_focus(self._ranking_filter_combo)
        install_no_wheel_without_focus(self._ranking_tier_combo)
        install_no_wheel_without_focus(self._ranking_season_combo)
        install_no_wheel_without_focus(self._ranking_kind_combo)
        install_no_wheel_without_focus(self._ranking_tag_combo)
        rank_flt.addWidget(self._ranking_search_edit, 1)
        rank_flt.addWidget(self._ranking_filter_combo)
        rank_flt.addWidget(self._ranking_tier_combo)
        rank_flt.addWidget(self._ranking_season_combo)
        rank_flt.addWidget(self._ranking_kind_combo)
        rank_flt.addWidget(self._ranking_tag_combo)
        rank_flt.addWidget(self._btn_ranking_clear_filters)
        self._ranking_count_lbl = QLabel("")
        self._ranking_count_lbl.setProperty("muted", True)
        rank_flt.addWidget(self._ranking_count_lbl)
        layout.addLayout(rank_flt)

        self.ranking_table = QTableWidget(0, 10)
        self.ranking_table.setHorizontalHeaderLabels(
            [
                "#",
                "Zapach",
                "Rating (pkt)",
                "Pewność",
                "Testy",
                "🥇 / Top 2",
                "Winrate",
                "Zmiana",
                "Sug. Tier",
                "Kolekcja #",
            ]
        )
        self.ranking_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ranking_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ranking_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.ranking_table.verticalHeader().setVisible(False)
        rh = self.ranking_table.horizontalHeader()
        rh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        rh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        rh.setSectionsClickable(True)
        rh.sectionClicked.connect(self._on_ranking_header_clicked)
        self._ranking_sort_col = -1
        self._ranking_sort_desc = False
        self.ranking_table.cellDoubleClicked.connect(self._on_ranking_row_double_clicked)
        self.ranking_table.itemSelectionChanged.connect(self._sync_ranking_selection_buttons)
        self.ranking_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.ranking_table.customContextMenuRequested.connect(self._show_ranking_context_menu)
        layout.addWidget(self.ranking_table, 1)

        self._ranking_empty_lbl = QLabel(
            "Brak jeszcze wyników rankingu.\n"
            "Przejdź do zakładki „⚔️ Nowy test (Czwórka / Para)”, porównaj pierwszą grupę zapachów i zatwierdź wynik."
        )
        self._ranking_empty_lbl.setProperty("muted", True)
        self._ranking_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._ranking_empty_lbl.setStyleSheet("padding: 32px; font-size: 13px;")
        self._ranking_empty_lbl.hide()
        layout.addWidget(self._ranking_empty_lbl, 1)

        return page

    # ------------------------------------------------------------------
    # Podzakładka 3: Historia testów
    # ------------------------------------------------------------------
    def _build_history_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        self._btn_hist_resume = QPushButton("▶ Wznów / Popraw wynik")
        self._btn_hist_resume.clicked.connect(self._edit_selected_history_session)
        self._btn_hist_clone = QPushButton("📋 Klonuj jako nowy test")
        self._btn_hist_clone.setToolTip("Otwiera identyczny skład jako świeżą, nową rundę bez nadpisywania historii")
        self._btn_hist_clone.clicked.connect(self._clone_selected_history_session)
        self._btn_hist_delete = QPushButton("🗑 Usuń zaznaczone")
        self._btn_hist_delete.setProperty("variant", "danger")
        self._btn_hist_delete.clicked.connect(self._delete_selected_history_session)
        self._btn_hist_undo_del = QPushButton("↩ Cofnij usunięcie")
        self._btn_hist_undo_del.setToolTip("Przywraca ostatnio usunięte sesje testowe")
        self._btn_hist_undo_del.clicked.connect(self._undo_last_history_delete)
        self._btn_hist_undo_del.hide()
        if not hasattr(self, "_deleted_history_stack"):
            self._deleted_history_stack = []
        if not hasattr(self, "_last_deleted_sessions"):
            self._last_deleted_sessions = []
        self._btn_hist_clear = QPushButton("🗑 Wyczyść całą historię")
        self._btn_hist_clear.setProperty("variant", "danger")
        self._btn_hist_clear.clicked.connect(self._clear_all_history)

        top.addWidget(self._btn_hist_resume)
        top.addWidget(self._btn_hist_clone)
        top.addWidget(self._btn_hist_delete)
        top.addWidget(self._btn_hist_undo_del)
        self._btn_hist_copy = QPushButton("📋 Kopiuj historię")
        self._btn_hist_copy.setToolTip("Kopiuje widoczne sesje historii jako Markdown")
        self._btn_hist_copy.clicked.connect(self._copy_history_markdown)
        top.addWidget(self._btn_hist_copy)
        top.addStretch()
        top.addWidget(self._btn_hist_clear)
        layout.addLayout(top)

        hist_flt = QHBoxLayout()
        hist_flt.setSpacing(8)
        self._history_search_edit = QLineEdit()
        self._history_search_edit.setClearButtonEnabled(True)
        self._history_search_edit.setPlaceholderText("🔎 Filtruj historię (nazwa zapachu lub notatka)...")
        self._history_search_edit.textChanged.connect(self._apply_history_filters)
        self._history_status_combo = QComboBox()
        self._history_status_combo.addItem("Status: wszystkie", "")
        self._history_status_combo.addItem("✓ Zakończone", "completed")
        self._history_status_combo.addItem("⏳ W toku", "active")
        self._history_status_combo.currentIndexChanged.connect(self._apply_history_filters)
        self._history_mode_combo = QComboBox()
        self._history_mode_combo.addItem("Tryb: wszystkie", "")
        for m_key, m_lbl in _MODE_LABELS.items():
            self._history_mode_combo.addItem(m_lbl, m_key)
        self._history_mode_combo.currentIndexChanged.connect(self._apply_history_filters)
        self._btn_history_clear_filters = QPushButton("✕ Wyczyść")
        self._btn_history_clear_filters.setToolTip("Resetuje wyszukiwarkę i wszystkie filtry Historii")
        self._btn_history_clear_filters.clicked.connect(self._clear_history_filters)
        self._btn_history_clear_filters.hide()
        install_no_wheel_without_focus(self._history_status_combo)
        install_no_wheel_without_focus(self._history_mode_combo)
        hist_flt.addWidget(self._history_search_edit, 1)
        hist_flt.addWidget(self._history_status_combo)
        hist_flt.addWidget(self._history_mode_combo)
        hist_flt.addWidget(self._btn_history_clear_filters)
        self._history_count_lbl = QLabel("")
        self._history_count_lbl.setProperty("muted", True)
        hist_flt.addWidget(self._history_count_lbl)
        layout.addLayout(hist_flt)

        self.history_table = QTableWidget(0, 5)
        self.history_table.setHorizontalHeaderLabels(["Status", "Data", "Tryb", "Skład i wynik", "Notatka"])
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.history_table.setSortingEnabled(True)
        self.history_table.verticalHeader().setVisible(False)
        hh = self.history_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.history_table.cellDoubleClicked.connect(lambda _r, _c: self._edit_selected_history_session())
        self.history_table.itemSelectionChanged.connect(self._sync_history_selection_buttons)
        self.history_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.history_table.customContextMenuRequested.connect(self._show_history_context_menu)
        QShortcut(
            QKeySequence("Delete"),
            self.history_table,
            activated=self._delete_selected_history_session,
            context=Qt.ShortcutContext.WidgetShortcut,
        )
        QShortcut(
            QKeySequence("Ctrl+Z"),
            self.history_table,
            activated=self._undo_last_history_delete,
            context=Qt.ShortcutContext.WidgetShortcut,
        )
        layout.addWidget(self.history_table, 1)

        self._history_empty_lbl = QLabel(
            "Historia testów jest jeszcze pusta.\n"
            "Zapisz test w toku lub zatwierdź wynik w zakładce „⚔️ Nowy test (Czwórka / Para)”, aby pojawił się tutaj."
        )
        self._history_empty_lbl.setProperty("muted", True)
        self._history_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._history_empty_lbl.setStyleSheet("padding: 32px; font-size: 13px;")
        self._history_empty_lbl.hide()
        layout.addWidget(self._history_empty_lbl, 1)

        return page

    def _render_ranking_table(self, *, by_id: dict[int, Perfume] | None = None) -> None:
        ov = self._overview
        self._kpi_tested_val.setText(f"{ov.tested_perfumes} / {ov.total_perfumes}")
        bal_parts = [f"testy/zapach: {ov.min_sessions}–{ov.max_sessions}"]
        if ov.connected_components > 1:
            bal_parts.append(f"⚠ {ov.connected_components} osobne grupy")
        if self._excluded_ids:
            bal_parts.append(f"wykluczonych: {len(self._excluded_ids)}")
        if hasattr(self, "_btn_manage_excluded"):
            self._btn_manage_excluded.setText(f"🚫 Wykluczone ({len(self._excluded_ids)})")
            self._btn_manage_excluded.setVisible(bool(self._excluded_ids))
        self._kpi_tested_sub.setText(" · ".join(bal_parts))
        self._kpi_sessions_val.setText(str(ov.completed_sessions))
        self._kpi_sessions_sub.setText(f"{ov.total_pairwise_comparisons} porównań parami")
        self._kpi_conf_val.setText(f"{ov.avg_confidence_pct}%")
        self._kpi_conf_sub.setText(
            f"⚠ niespójności: {len(ov.inconsistent_ids)}" if ov.inconsistent_ids else "spójny ranking ✓"
        )
        self._kpi_rem_val.setText(f"~{ov.estimated_remaining_quads}" if ov.estimated_remaining_quads > 0 else "Gotowe!")
        self._kpi_rem_sub.setText("czwórek do ~80% pewności" if ov.estimated_remaining_quads > 0 else "wysoka pewność")

        if by_id is None:
            by_id = self._all_perfumes_map()
        if hasattr(self, "_ranking_kind_combo"):
            from src.models import ITEM_KINDS  # noqa: PLC0415
            from src.ui.filter_options import sync_dynamic_combo_items  # noqa: PLC0415

            kinds_pool = [k for k in ITEM_KINDS if k] + [p.item_kind for p in by_id.values() if (p.item_kind or "").strip()]
            sync_dynamic_combo_items(self._ranking_kind_combo, kinds_pool, all_label="Forma: wszystkie")
        if hasattr(self, "_ranking_tag_combo"):
            from src.ui.filter_options import sync_dynamic_combo_items  # noqa: PLC0415

            tags_pool = [t for p in by_id.values() for t in (p.user_tags or ()) if (t or "").strip()]
            sync_dynamic_combo_items(self._ranking_tag_combo, tags_pool, all_label="Tag: wszystkie")
        has_tested = ov.tested_perfumes >= 2
        self._btn_apply_order.setEnabled(has_tested)
        self._btn_apply_tiers.setEnabled(has_tested)
        if hasattr(self, "_btn_share_arena_png"):
            self._btn_share_arena_png.setEnabled(has_tested)
        self._btn_copy_report.setEnabled(bool(self._stats))
        has_rows = bool(self._stats)
        self.ranking_table.setVisible(has_rows)
        self._ranking_empty_lbl.setVisible(not has_rows)

        prev_scroll = self.ranking_table.verticalScrollBar().value()
        prev_selected_ids = set(self._selected_ranking_perfume_ids())
        self.ranking_table.setUpdatesEnabled(False)
        try:
            ordered_stats = self._sorted_ranking_stats(self._stats, by_id)
            visible_rows = [(st, by_id[st.perfume_id]) for st in ordered_stats if st.perfume_id in by_id]
            self.ranking_table.clearContents()
            self.ranking_table.setRowCount(len(visible_rows))
            restored_rows: list[int] = []
            for row, (st, p) in enumerate(visible_rows):
                if st.perfume_id in prev_selected_ids:
                    restored_rows.append(row)
                is_excl = st.perfume_id in self._excluded_ids
                r_it = QTableWidgetItem(f"#{st.rank_index}")
                r_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                r_it.setData(Qt.ItemDataRole.UserRole, st.perfume_id)

                title_txt = p.display_title
                if st.inconsistency_flag:
                    title_txt += "  ⚠"
                if is_excl:
                    title_txt += "  [wykluczony]"
                name_it = QTableWidgetItem(title_txt)

                score_it = QTableWidgetItem(str(st.display_score) if st.sessions_count > 0 else "—")
                score_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if st.sessions_count > 0:
                    sos_txt = f"\nSiła rywali (SoS): {st.sos_score} pkt" if st.sos_score else ""
                    score_it.setToolTip(
                        plain_tooltip(
                            f"Rating: {st.display_score} pkt (μ={st.mu:.2f}, σ={st.sigma:.2f})\n"
                            f"Wynik konserwatywny (μ−2σ): {st.conservative_rating:.2f}{sos_txt}"
                        )
                    )

                conf_it = QTableWidgetItem(f"{st.confidence_pct}%")
                conf_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if st.confidence_pct >= 75:
                    conf_it.setForeground(QColor(self._palette.success))
                elif st.confidence_pct >= 40:
                    conf_it.setForeground(QColor(self._palette.warning))

                tests_it = QTableWidgetItem(str(st.sessions_count))
                tests_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                medals_it = QTableWidgetItem(f"{st.wins_1st} / {st.podiums_top2}" if st.sessions_count > 0 else "—")
                medals_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                wr_it = QTableWidgetItem(f"{st.winrate_pct:.0f}%" if st.pairwise_total > 0 else "—")
                wr_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                if st.sessions_count > 0 and st.last_delta != 0:
                    d_txt = f"+{st.last_delta}" if st.last_delta > 0 else str(st.last_delta)
                    delta_it = QTableWidgetItem(d_txt)
                    delta_it.setForeground(QColor(self._palette.success if st.last_delta > 0 else self._palette.danger))
                else:
                    delta_it = QTableWidgetItem("—")
                delta_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                tier_it = QTableWidgetItem(f"Tier {st.suggested_tier}" if st.suggested_tier else "—")
                tier_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                list_lbl = {"wishlist": "Lista Życzeń", "shop": "Sklep"}.get(p.list_type, p.list_type)
                if p.list_type == "owned":
                    col_num = p.rank_position + 1
                    diff = col_num - st.rank_index
                    if st.sessions_count > 0 and diff > 0:
                        col_pos_it = QTableWidgetItem(f"#{col_num} (▲+{diff})")
                        if not is_excl:
                            col_pos_it.setForeground(QColor(self._palette.success))
                    elif st.sessions_count > 0 and diff < 0:
                        col_pos_it = QTableWidgetItem(f"#{col_num} (▼{diff})")
                        if not is_excl:
                            col_pos_it.setForeground(QColor(self._palette.warning))
                    else:
                        col_pos_it = QTableWidgetItem(f"#{col_num}")
                    col_pos_it.setToolTip(
                        plain_tooltip(
                            f"Kolekcja #{col_num} vs Arena #{st.rank_index}"
                            + (f" (różnica: {diff:+d})" if st.sessions_count > 0 and diff != 0 else "")
                        )
                    )
                else:
                    col_pos_it = QTableWidgetItem(list_lbl)
                col_pos_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                for col, item in enumerate(
                    (r_it, name_it, score_it, conf_it, tests_it, medals_it, wr_it, delta_it, tier_it, col_pos_it)
                ):
                    if is_excl:
                        item.setForeground(QColor(self._palette.text_muted))
                    self.ranking_table.setItem(row, col, item)
                self.ranking_table.setRowHeight(row, 32)
            if restored_rows:
                from PySide6.QtCore import QItemSelectionModel  # noqa: PLC0415

                sel_model = self.ranking_table.selectionModel()
                model = self.ranking_table.model()
                for idx_i, r_idx in enumerate(restored_rows):
                    flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
                    if idx_i == 0:
                        sel_model.setCurrentIndex(
                            model.index(r_idx, 0),
                            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
                        )
                    else:
                        sel_model.select(model.index(r_idx, 0), flags)
            sb = self.ranking_table.verticalScrollBar()
            if prev_scroll > 0 and sb.maximum() > 0:
                sb.setValue(min(prev_scroll, sb.maximum()))
        finally:
            self.ranking_table.setUpdatesEnabled(True)
        self._apply_ranking_filters()

    def _on_ranking_header_clicked(self, col: int) -> None:
        if self._ranking_sort_col == col:
            self._ranking_sort_desc = not self._ranking_sort_desc
        else:
            self._ranking_sort_col = col
            self._ranking_sort_desc = col in (2, 3, 4, 5, 6, 7)
        rh = self.ranking_table.horizontalHeader()
        rh.setSortIndicatorShown(True)
        rh.setSortIndicator(col, Qt.SortOrder.DescendingOrder if self._ranking_sort_desc else Qt.SortOrder.AscendingOrder)
        self._render_ranking_table()

    def _sorted_ranking_stats(self, stats, by_id: dict[int, Perfume]):
        col = getattr(self, "_ranking_sort_col", -1)
        if col < 0:
            return list(stats)
        tier_ord = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4}

        def val_of(st):
            p = by_id.get(st.perfume_id)
            if col == 0:
                return st.rank_index
            if col == 1:
                return p.display_title.casefold() if p else ""
            if col == 2:
                return st.display_score if st.sessions_count > 0 else None
            if col == 3:
                return st.confidence_pct
            if col == 4:
                return st.sessions_count
            if col == 5:
                return (st.wins_1st, st.podiums_top2) if st.sessions_count > 0 else None
            if col == 6:
                return st.winrate_pct if st.pairwise_total > 0 else None
            if col == 7:
                return st.last_delta if st.sessions_count > 0 else None
            if col == 8:
                return tier_ord.get(st.suggested_tier, 99) if st.suggested_tier else None
            return p.rank_position if (p and p.list_type == "owned") else None

        non_none = [st for st in stats if val_of(st) is not None]
        none_rows = [st for st in stats if val_of(st) is None]
        non_none.sort(key=val_of, reverse=self._ranking_sort_desc)
        return non_none + none_rows

    def _sync_ranking_selection_buttons(self) -> None:
        ids = self._selected_ranking_perfume_ids()
        n = len(ids)
        self._btn_rematch.setEnabled(2 <= n <= 4)
        self._btn_compare_rank.setEnabled(2 <= n <= 4)
        self._btn_h2h.setEnabled(n >= 1)
        self._btn_toggle_exclude.setEnabled(n >= 1)
        if n == 0:
            self._btn_toggle_exclude.setText("🚫 Wyklucz / przywróć zaznaczone")
        elif all(pid in self._excluded_ids for pid in ids):
            self._btn_toggle_exclude.setText(f"✓ Przywróć zaznaczone ({n})")
        elif any(pid in self._excluded_ids for pid in ids):
            self._btn_toggle_exclude.setText(f"🚫 Wyklucz pozostałe ({n})")
        else:
            self._btn_toggle_exclude.setText(f"🚫 Wyklucz zaznaczone ({n})")

    def _open_excluded_manager_dialog(self) -> None:
        from PySide6.QtWidgets import QDialogButtonBox, QListWidget, QListWidgetItem  # noqa: PLC0415

        by_id = self._all_perfumes_map()
        valid_excl = sorted([pid for pid in self._excluded_ids if pid in by_id], key=lambda pid: by_id[pid].display_title.casefold())
        stale_ids = self._excluded_ids - set(valid_excl)
        if stale_ids:
            cleaned = self._excluded_ids - stale_ids
            self._db.set_ranking_excluded_ids(cleaned)
            self._excluded_ids = cleaned
        if not valid_excl:
            self.refresh()
            self.toastRequested.emit("Brak wykluczonych zapachów w Arenie")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"🚫 Wykluczone z losowań Areny ({len(valid_excl)})")
        dlg.resize(460, 380)
        vl = QVBoxLayout(dlg)
        lw = QListWidget()
        for pid in valid_excl:
            p = by_id[pid]
            it = QListWidgetItem(f"{p.display_title} ({p.list_type})")
            it.setData(Qt.ItemDataRole.UserRole, int(pid))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            lw.addItem(it)
        vl.addWidget(lw, 1)
        row_b = QHBoxLayout()
        btn_restore_sel = QPushButton("✓ Przywróć zaznaczone")
        btn_restore_all = QPushButton("✓ Przywróć wszystkie")
        row_b.addWidget(btn_restore_sel)
        row_b.addWidget(btn_restore_all)
        row_b.addStretch()
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(dlg.reject)
        row_b.addWidget(btns)
        vl.addLayout(row_b)

        def _restore_ids(restore_set: set[int]) -> None:
            if not restore_set:
                return
            new_excl = self._excluded_ids - restore_set
            self._db.set_ranking_excluded_ids(new_excl)
            self._excluded_ids = new_excl
            self.refresh()
            self.toastRequested.emit(f"✓ Przywrócono {len(restore_set)} pozycji do puli Areny")
            dlg.accept()

        btn_restore_sel.clicked.connect(
            lambda: _restore_ids(
                {
                    int(lw.item(i).data(Qt.ItemDataRole.UserRole))
                    for i in range(lw.count())
                    if lw.item(i) is not None and lw.item(i).checkState() == Qt.CheckState.Checked
                }
            )
        )
        btn_restore_all.clicked.connect(lambda: _restore_ids(set(valid_excl)))
        dlg.exec()

    def _show_ranking_context_menu(self, pos) -> None:
        ids = self._selected_ranking_perfume_ids()
        if not ids:
            return
        menu = QMenu(self)
        act_jump = menu.addAction("👁 Pokaż zapach")
        act_h2h = menu.addAction("🔍 Bilans H2H")
        act_rematch = menu.addAction("⚔️ Dogrywka z zaznaczonych (2–4)")
        act_rematch.setEnabled(2 <= len(ids) <= 4)
        act_cmp = menu.addAction("⚖️ Porównaj zaznaczone (2–4)")
        act_cmp.setEnabled(2 <= len(ids) <= 4)
        act_excl = menu.addAction("🚫 Wyklucz / przywróć")
        chosen = menu.exec(self.ranking_table.viewport().mapToGlobal(pos))
        if chosen == act_jump:
            self.jumpToPerfumeRequested.emit(ids[0])
        elif chosen == act_h2h:
            self._show_selected_h2h()
        elif chosen == act_rematch:
            self._start_rematch_from_selection()
        elif chosen == act_cmp:
            self._compare_selected_ranking()
        elif chosen == act_excl:
            self._toggle_exclude_selected()

    def _clear_ranking_filters(self) -> None:
        if not hasattr(self, "_ranking_search_edit"):
            return
        self._ranking_search_edit.blockSignals(True)
        self._ranking_search_edit.clear()
        self._ranking_search_edit.blockSignals(False)
        for attr in (
            "_ranking_filter_combo",
            "_ranking_tier_combo",
            "_ranking_season_combo",
            "_ranking_kind_combo",
            "_ranking_tag_combo",
        ):
            cb = getattr(self, attr, None)
            if cb is not None:
                cb.blockSignals(True)
                cb.setCurrentIndex(0)
                cb.blockSignals(False)
        self._apply_ranking_filters()

    def _clear_history_filters(self) -> None:
        if not hasattr(self, "_history_search_edit"):
            return
        self._history_search_edit.blockSignals(True)
        self._history_search_edit.clear()
        self._history_search_edit.blockSignals(False)
        for attr in ("_history_status_combo", "_history_mode_combo"):
            cb = getattr(self, attr, None)
            if cb is not None:
                cb.blockSignals(True)
                cb.setCurrentIndex(0)
                cb.blockSignals(False)
        self._apply_history_filters()

    def _apply_ranking_filters(self) -> None:
        if not hasattr(self, "_ranking_search_edit"):
            return
        from src.collection_filter import parse_search_query  # noqa: PLC0415

        inc_t, exc_t = parse_search_query(self._ranking_search_edit.text().strip())
        mode_f = str(self._ranking_filter_combo.currentData() or "")
        tier_f = str(self._ranking_tier_combo.currentData() or "")
        season_f = str(self._ranking_season_combo.currentData() or "") if hasattr(self, "_ranking_season_combo") else ""
        kind_f = str(self._ranking_kind_combo.currentData() or "") if hasattr(self, "_ranking_kind_combo") else ""
        tag_f = str(self._ranking_tag_combo.currentData() or "").strip() if hasattr(self, "_ranking_tag_combo") else ""
        tag_cf = tag_f.casefold()
        by_id = self._all_perfumes_map()
        stats_by_id = {st.perfume_id: st for st in self._stats}
        shown_cnt = 0
        total_cnt = self.ranking_table.rowCount()
        for row in range(total_cnt):
            cell = self.ranking_table.item(row, 0)
            pid = cell.data(Qt.ItemDataRole.UserRole) if cell is not None else None
            st = stats_by_id.get(pid) if isinstance(pid, int) else None
            p = by_id.get(pid) if isinstance(pid, int) else None
            hide = False
            if st is None or p is None:
                hide = bool(inc_t or exc_t or mode_f or tier_f or season_f or kind_f or tag_cf)
            else:
                hay_parts = [
                    p.display_title,
                    p.brand,
                    *(a.name for a in p.accords),
                    *p.notes.all_notes(),
                    *(p.user_tags or ()),
                ]
                hay = normalize_search_text(" ".join(hay_parts))
                q_ok = (not inc_t and not exc_t) or (all(t in hay for t in inc_t) and not any(t in hay for t in exc_t))
                season_ok = (not season_f) or (float(p.metrics.seasons.get(season_f, 0.0) or 0.0) >= 60.0)
                kind_ok = (not kind_f) or ((p.item_kind or "").strip().casefold() == kind_f.casefold())
                tag_ok = (not tag_cf) or any((t or "").strip().casefold() == tag_cf for t in (p.user_tags or []))
                hide = (
                    (not q_ok)
                    or (mode_f == "tested" and st.sessions_count <= 0)
                    or (mode_f == "owned" and p.list_type != "owned")
                    or (mode_f == "inconsistent" and not st.inconsistency_flag)
                    or (mode_f == "excluded" and st.perfume_id not in self._excluded_ids)
                    or (bool(tier_f) and st.suggested_tier != tier_f)
                    or (not season_ok)
                    or (not kind_ok)
                    or (not tag_ok)
                )
            self.ranking_table.setRowHidden(row, hide)
            if not hide:
                shown_cnt += 1
        active_cnt = sum(
            bool(x) for x in (self._ranking_search_edit.text().strip(), mode_f, tier_f, season_f, kind_f, tag_f)
        )
        if hasattr(self, "_btn_ranking_clear_filters"):
            self._btn_ranking_clear_filters.setVisible(active_cnt > 0)
            self._btn_ranking_clear_filters.setText(f"✕ Wyczyść ({active_cnt})" if active_cnt > 1 else "✕ Wyczyść")
        if hasattr(self, "_ranking_count_lbl"):
            self._ranking_count_lbl.setText(f"Widoczne: {shown_cnt} / {total_cnt}")
        if hasattr(self, "_ranking_empty_lbl"):
            from src.ui.widgets import apply_filtered_empty_state  # noqa: PLC0415

            apply_filtered_empty_state(
                self.ranking_table,
                self._ranking_empty_lbl,
                has_total_rows=bool(total_cnt > 0),
                has_visible_rows=bool(shown_cnt > 0),
                empty_text="Rozegraj pierwsze czwórki lub pary w zakładce „⚔️ Testuj”, aby zbudować obiektywny ranking.",
                filtered_text="Brak zapachów pasujących do aktywnych filtrów Rankingu. Kliknij „✕ Wyczyść”, aby zobaczyć pełną tabelę.",
            )
        self._sync_ranking_selection_buttons()

    def _selected_ranking_perfume_ids(self) -> list[int]:
        rows = sorted({idx.row() for idx in self.ranking_table.selectionModel().selectedRows()})
        ids: list[int] = []
        for r in rows:
            if self.ranking_table.isRowHidden(r):
                continue
            cell = self.ranking_table.item(r, 0)
            if cell is not None:
                pid = cell.data(Qt.ItemDataRole.UserRole)
                if isinstance(pid, int):
                    ids.append(pid)
        return ids

    def _on_ranking_row_double_clicked(self, row: int, _col: int) -> None:
        cell = self.ranking_table.item(row, 0)
        if cell is not None and isinstance(cell.data(Qt.ItemDataRole.UserRole), int):
            self.jumpToPerfumeRequested.emit(int(cell.data(Qt.ItemDataRole.UserRole)))

    def _start_rematch_from_selection(self) -> None:
        ids = self._selected_ranking_perfume_ids()
        if not (2 <= len(ids) <= 4):
            show_plain_message(
                self,
                "Wybierz 2 do 4 zapachów",
                "Zaznacz w tabeli rankingu od 2 do 4 zapachów (z Ctrl/Shift), aby uruchomić dla nich dogrywkę.",
                icon=QMessageBox.Icon.Information,
            )
            return
        if not self._confirm_discard_round_work():
            return
        spots = default_spot_labels(len(ids), preset=str(self._spot_combo.currentData() or "skin"))
        self._clear_editing_session_meta()
        self._pending_round_mode = "manual"
        self._auto_enabled_ties = False
        self._clear_slot_pins()
        self._current_items = [
            RankingSessionItem(perfume_id=pid, slot_index=idx, spot_label=spots[idx])
            for idx, pid in enumerate(ids)
        ]
        self._session_note_edit.clear()
        new_gs = len(ids)
        idx_gs = self._group_size_combo.findData(new_gs)
        if idx_gs >= 0:
            self._group_size_combo.blockSignals(True)
            try:
                self._group_size_combo.setCurrentIndex(idx_gs)
            finally:
                self._group_size_combo.blockSignals(False)
        self._last_group_size = new_gs
        self._render_current_cards()
        self._session_status_lbl.setText(f"⚔️ Dogrywka ręczna ({len(ids)} zapachy) — przyznaj miejsca i zatwierdź wynik.")
        self._subtabs.setCurrentIndex(0)

    def _show_selected_h2h(self) -> None:
        ids = self._selected_ranking_perfume_ids()
        if not ids:
            self.toastRequested.emit("Zaznacz zapach w tabeli rankingu, aby zobaczyć jego bilans H2H")
            return
        target_id = ids[0]
        init_opp = ids[1] if len(ids) >= 2 else None
        by_id = self._all_perfumes_map()
        p = by_id.get(target_id)
        title = p.display_title if p else f"Perfum #{target_id}"
        recs = compute_head_to_head(target_id, self._sessions)
        dlg = HeadToHeadDialog(
            title,
            recs,
            by_id,
            target_id=target_id,
            initial_opponent_id=init_opp,
            sessions=self._sessions,
            palette=self._palette,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.rematch_opponent_id is not None:
            self.load_custom_group([target_id, dlg.rematch_opponent_id])

    def _toggle_exclude_selected(self) -> None:
        ids = self._selected_ranking_perfume_ids()
        if not ids:
            return
        new_excl = set(self._excluded_ids)
        all_excluded = all(pid in new_excl for pid in ids)
        if all_excluded:
            new_excl.difference_update(ids)
            msg = f"✓ Przywrócono {len(ids)} pozycji do puli testowej"
        else:
            new_excl.update(ids)
            msg = f"🚫 Wykluczono {len(ids)} pozycji z automatycznego losowania czwórek"
        self._db.set_ranking_excluded_ids(new_excl)
        self.refresh()
        self.toastRequested.emit(msg)

    def _on_apply_ranking_to_collection(self) -> None:
        from PySide6.QtWidgets import QCheckBox, QDialogButtonBox  # noqa: PLC0415

        owned_ids = {int(p.id) for p in self._get_perfumes("owned") if p.id is not None}
        visible_ids = {
            int(self.ranking_table.item(r, 0).data(Qt.ItemDataRole.UserRole))
            for r in range(self.ranking_table.rowCount())
            if not self.ranking_table.isRowHidden(r)
            and self.ranking_table.item(r, 0) is not None
            and isinstance(self.ranking_table.item(r, 0).data(Qt.ItemDataRole.UserRole), int)
        }
        all_owned_stats = [st.perfume_id for st in self._stats if st.perfume_id in owned_ids]
        if not all_owned_stats:
            return
        from PySide6.QtWidgets import QSpinBox  # noqa: PLC0415

        has_active_flt = hasattr(self, "_btn_ranking_clear_filters") and self._btn_ranking_clear_filters.isVisible()
        stats_by_id = {int(st.perfume_id): st for st in self._stats}
        owned_map = {int(p.id): p for p in self._get_perfumes("owned") if p.id is not None}
        dlg = QDialog(self)
        dlg.setWindowTitle("Zastosować profesjonalny ranking do Kolekcji?")
        dlg.setMinimumWidth(480)
        vl = QVBoxLayout(dlg)
        info = QLabel(
            "Kolejność perfum w zakładce „Kolekcja i Ranking” zostanie ustawiona zgodnie z Areną Testów "
            "(poprzednią kolejność cofniesz przez „↩ Cofnij sortowanie”)."
        )
        info.setWordWrap(True)
        vl.addWidget(info)
        min_row = QHBoxLayout()
        min_row.addWidget(QLabel("Tylko przetestowane — min. testów:"))
        min_tests_sp = QSpinBox()
        min_tests_sp.setRange(0, 50)
        min_tests_sp.setValue(1)
        min_tests_sp.setToolTip("Nieprzetestowane pozycje (poniżej progu) zachowają swoją dotychczasową kolejność na końcu")
        min_row.addWidget(min_tests_sp)
        min_row.addStretch()
        vl.addLayout(min_row)
        chk_skip_excl = QCheckBox("Pomiń wykluczone z Areny (zostaw na końcu)")
        chk_skip_excl.setChecked(bool(self._excluded_ids))
        chk_skip_excl.setVisible(bool(self._excluded_ids))
        chk_only_vis = QCheckBox("Tylko widoczne po filtrach Rankingu")
        chk_only_vis.setChecked(False)
        chk_only_vis.setVisible(has_active_flt)
        preview_lbl = QLabel("")
        preview_lbl.setProperty("muted", True)
        preview_lbl.setWordWrap(True)
        vl.addWidget(chk_skip_excl)
        vl.addWidget(chk_only_vis)
        vl.addWidget(preview_lbl)

        def _compute_order() -> list[int]:
            min_t = int(min_tests_sp.value())
            out = [
                pid
                for pid in all_owned_stats
                if (st := stats_by_id.get(pid)) is not None and int(st.sessions_count) >= min_t
            ]
            if chk_only_vis.isChecked():
                out = [pid for pid in out if pid in visible_ids]
            if chk_skip_excl.isChecked():
                out = [pid for pid in out if pid not in self._excluded_ids]
            return out

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        vl.addWidget(btns)

        def _refresh_preview() -> None:
            chosen = _compute_order()
            movers: list[tuple[int, str]] = []
            for new_pos, pid in enumerate(chosen):
                p_obj = owned_map.get(pid)
                if p_obj is not None:
                    delta = int(p_obj.rank_position) - new_pos
                    if delta != 0:
                        sign = f"▲+{delta}" if delta > 0 else f"▼{delta}"
                        movers.append((abs(delta), f"{sign} {p_obj.display_title}"))
            movers.sort(key=lambda t: t[0], reverse=True)
            mv_txt = ("\nNajwiększe zmiany: " + ", ".join(m[1] for m in movers[:3])) if movers else ""
            preview_lbl.setText(f"Zostanie przestawionych pozycji na przód: {len(chosen)}{mv_txt}")
            ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
            if ok_btn is not None:
                ok_btn.setEnabled(len(chosen) > 0)

        min_tests_sp.valueChanged.connect(_refresh_preview)
        chk_skip_excl.toggled.connect(_refresh_preview)
        chk_only_vis.toggled.connect(_refresh_preview)
        _refresh_preview()
        if dlg.exec() == QDialog.DialogCode.Accepted:
            chosen = _compute_order()
            if chosen:
                self.applyRankingToCollectionRequested.emit(chosen)

    def _on_apply_suggested_tiers(self) -> None:
        from PySide6.QtWidgets import QDialogButtonBox, QListWidget, QListWidgetItem, QSpinBox  # noqa: PLC0415

        owned_map = {int(p.id): p for p in self._get_perfumes("owned") if p.id is not None}
        candidates = [
            st
            for st in self._stats
            if st.perfume_id in owned_map
            and st.suggested_tier
            and owned_map[st.perfume_id].tier != st.suggested_tier
        ]
        if not candidates:
            self.toastRequested.emit("Wszystkie Tiery w Kolekcji są już zgodne z sugerowanymi")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Zastosować sugerowane Tiery S–D?")
        dlg.resize(520, 420)
        vl = QVBoxLayout(dlg)
        top_r = QHBoxLayout()
        top_r.addWidget(QLabel("Min. testów:"))
        min_sp = QSpinBox()
        min_sp.setRange(1, 50)
        min_sp.setValue(2)
        top_r.addWidget(min_sp)
        top_r.addWidget(QLabel("Min. pewność:"))
        conf_sp = QSpinBox()
        conf_sp.setRange(0, 100)
        conf_sp.setSuffix("%")
        conf_sp.setValue(0)
        conf_sp.setToolTip("Ukrywa sugestie Tieru o pewności BT poniżej wybranego progu %")
        top_r.addWidget(conf_sp)
        btn_t_all = QPushButton("Wszystkie")
        btn_t_none = QPushButton("Żadne")
        top_r.addWidget(btn_t_all)
        top_r.addWidget(btn_t_none)
        top_r.addStretch()
        vl.addLayout(top_r)
        chk_only_empty_tier = QCheckBox("Tylko pozycje bez Tieru (nie nadpisuj ręcznych)")
        chk_only_empty_tier.setChecked(False)
        vl.addWidget(chk_only_empty_tier)
        lw = QListWidget()
        empty_tier_lbl = QLabel("Brak pozycji z wymaganą liczbą testów — zmniejsz „Min. testów” do 1.")
        empty_tier_lbl.setProperty("muted", True)
        empty_tier_lbl.setWordWrap(True)
        empty_tier_lbl.hide()
        items_meta: list[tuple[QListWidgetItem, object]] = []
        for st in candidates:
            p = owned_map[st.perfume_id]
            is_excl = st.perfume_id in self._excluded_ids
            excl_lbl = " [wykluczony]" if is_excl else ""
            it = QListWidgetItem(
                f"{p.display_title}: {p.tier or '—'} → {st.suggested_tier} ({st.sessions_count} testów){excl_lbl}"
            )
            it.setData(Qt.ItemDataRole.UserRole, (st.perfume_id, st.suggested_tier))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(
                Qt.CheckState.Checked if (not is_excl and st.sessions_count >= 2) else Qt.CheckState.Unchecked
            )
            lw.addItem(it)
            items_meta.append((it, st))

        vl.addWidget(empty_tier_lbl)
        vl.addWidget(lw, 1)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        vl.addWidget(btns)

        def _sync_ok_tiers() -> None:
            checked_cnt = sum(
                1
                for i in range(lw.count())
                if (it_c := lw.item(i)) is not None and not it_c.isHidden() and it_c.checkState() == Qt.CheckState.Checked
            )
            ok_b = btns.button(QDialogButtonBox.StandardButton.Ok)
            if ok_b is not None:
                ok_b.setEnabled(checked_cnt > 0)

        def _set_visible_tiers(chk: bool) -> None:
            st_val = Qt.CheckState.Checked if chk else Qt.CheckState.Unchecked
            lw.blockSignals(True)
            for it_x, _ in items_meta:
                if not it_x.isHidden():
                    it_x.setCheckState(st_val)
            lw.blockSignals(False)
            _sync_ok_tiers()

        def _refilter_min() -> None:
            thr = int(min_sp.value())
            min_conf = int(conf_sp.value())
            only_empty = chk_only_empty_tier.isChecked()
            vis = 0
            for it_x, st_x in items_meta:
                p_cur = owned_map.get(st_x.perfume_id)  # type: ignore[attr-defined]
                conf_pct = int(getattr(st_x, "confidence_pct", 0) or 0)
                ok = (
                    st_x.sessions_count >= thr  # type: ignore[attr-defined]
                    and conf_pct >= min_conf
                    and (not only_empty or not (p_cur is not None and p_cur.tier))
                )
                it_x.setHidden(not ok)
                if ok:
                    vis += 1
                else:
                    it_x.setCheckState(Qt.CheckState.Unchecked)
            empty_tier_lbl.setVisible(vis == 0)
            _sync_ok_tiers()

        btn_t_all.clicked.connect(lambda: _set_visible_tiers(True))
        btn_t_none.clicked.connect(lambda: _set_visible_tiers(False))
        lw.itemChanged.connect(lambda _it: _sync_ok_tiers())
        min_sp.valueChanged.connect(_refilter_min)
        conf_sp.valueChanged.connect(_refilter_min)
        chk_only_empty_tier.toggled.connect(_refilter_min)
        _refilter_min()
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        selected_map: dict[int, str] = {}
        for i in range(lw.count()):
            it_c = lw.item(i)
            if it_c is not None and not it_c.isHidden() and it_c.checkState() == Qt.CheckState.Checked:
                pair = it_c.data(Qt.ItemDataRole.UserRole)
                if isinstance(pair, tuple) and len(pair) == 2:
                    selected_map[int(pair[0])] = str(pair[1])
        if selected_map:
            self.applySuggestedTiersRequested.emit(selected_map)

    def _copy_ranking_report(self) -> None:
        report = format_ranking_report(
            self._all_perfumes_map(),
            self._stats,
            self._overview,
            profile_name=self._get_profile_name(),
        )
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(report)
            self.toastRequested.emit("📋 Skopiowano raport profesjonalnego rankingu do schowka")

    # ------------------------------------------------------------------
    # Podzakładka 3: Historia sesji
    # ------------------------------------------------------------------
    def _render_history_table(self, *, by_id: dict[int, Perfume] | None = None) -> None:
        if by_id is None:
            by_id = self._all_perfumes_map()
        if hasattr(self, "_ranking_kind_combo"):
            from src.models import ITEM_KINDS  # noqa: PLC0415
            from src.ui.filter_options import sync_dynamic_combo_items  # noqa: PLC0415

            kinds_pool = [k for k in ITEM_KINDS if k] + [p.item_kind for p in by_id.values() if (p.item_kind or "").strip()]
            sync_dynamic_combo_items(self._ranking_kind_combo, kinds_pool, all_label="Forma: wszystkie")
        if hasattr(self, "_ranking_tag_combo"):
            from src.ui.filter_options import sync_dynamic_combo_items  # noqa: PLC0415

            tags_pool = [t for p in by_id.values() for t in (p.user_tags or ()) if (t or "").strip()]
            sync_dynamic_combo_items(self._ranking_tag_combo, tags_pool, all_label="Tag: wszystkie")
        has_any = bool(self._sessions)
        self._btn_hist_resume.setEnabled(has_any)
        if hasattr(self, "_btn_hist_clone"):
            self._btn_hist_clone.setEnabled(has_any)
        self._btn_hist_delete.setEnabled(has_any)
        self._btn_hist_clear.setEnabled(has_any)
        self.history_table.setVisible(has_any)
        self._history_empty_lbl.setVisible(not has_any)

        prev_scroll = self.history_table.verticalScrollBar().value()
        prev_sid = self._selected_history_session_id()
        blind_ids = self._blind_session_ids()
        self.history_table.setSortingEnabled(False)
        self.history_table.setUpdatesEnabled(False)
        try:
            self.history_table.clearContents()
            self.history_table.setRowCount(len(self._sessions))
            restored_row = -1
            for row, sess in enumerate(self._sessions):
                if prev_sid is not None and sess.id == prev_sid:
                    restored_row = row
                st_txt = "✓ Zakończony" if sess.status == "completed" else "⏳ W toku"
                st_it = QTableWidgetItem(st_txt)
                st_it.setData(Qt.ItemDataRole.UserRole, sess.id)
                st_it.setForeground(
                    QColor(self._palette.success if sess.status == "completed" else self._palette.warning)
                )

                dt_raw = sess.completed_at or sess.created_at or ""
                dt_it = QTableWidgetItem(dt_raw[:16].replace("T", " "))
                mode_it = QTableWidgetItem(_MODE_LABELS.get(sess.mode, sess.mode))

                ordered_items = sorted(sess.items, key=lambda it: (it.rank_place is None, it.rank_place or 99, it.slot_index))
                is_blind_active = sess.status == "active" and sess.id is not None and int(sess.id) in blind_ids
                parts: list[str] = []
                for idx, it in enumerate(ordered_items):
                    if is_blind_active:
                        slot_code = chr(65 + it.slot_index) if 0 <= it.slot_index < 26 else str(idx + 1)
                        title = f"Zapach [{slot_code}]"
                    else:
                        p = by_id.get(it.perfume_id)
                        title = p.display_title if p else f"[usunięty #{it.perfume_id}]"
                    medal = _PLACE_LABELS.get(it.rank_place, "•") if it.rank_place is not None else "•"
                    spot_suf = f" [{it.spot_label}]" if (it.spot_label and not is_blind_active) else ""
                    parts.append(f"{medal} {title}{spot_suf}")
                comp_prefix = "🙈 " if is_blind_active else ""
                comp_it = QTableWidgetItem(comp_prefix + "  |  ".join(parts))
                card_notes_parts: list[str] = []
                for idx, it in enumerate(ordered_items):
                    if it.note and it.note.strip():
                        if is_blind_active:
                            slot_code = chr(65 + it.slot_index) if 0 <= it.slot_index < 26 else str(idx + 1)
                            short_p = f"[{slot_code}]"
                        else:
                            p = by_id.get(it.perfume_id)
                            short_p = p.display_title if p else f"#{it.perfume_id}"
                        card_notes_parts.append(f"{short_p}: {it.note.strip()}")
                base_note = (sess.notes or "").strip()
                if base_note and card_notes_parts:
                    note_display = f"{base_note}  ·  " + " | ".join(card_notes_parts)
                elif card_notes_parts:
                    note_display = " | ".join(card_notes_parts)
                else:
                    note_display = base_note or sess.filter_label
                note_it = QTableWidgetItem(note_display)
                if base_note or card_notes_parts:
                    tip_lines = ([f"Sesja: {base_note}"] if base_note else []) + card_notes_parts
                    note_it.setToolTip(plain_tooltip("\n".join(tip_lines)))

                for col, item in enumerate((st_it, dt_it, mode_it, comp_it, note_it)):
                    self.history_table.setItem(row, col, item)
                self.history_table.setRowHeight(row, 34)
            if restored_row >= 0:
                self.history_table.selectRow(restored_row)
            sb = self.history_table.verticalScrollBar()
            if prev_scroll > 0 and sb.maximum() > 0:
                sb.setValue(min(prev_scroll, sb.maximum()))
        finally:
            self.history_table.setUpdatesEnabled(True)
            self.history_table.setSortingEnabled(True)
        self._apply_history_filters()

    def _sync_history_selection_buttons(self) -> None:
        n = len(self._selected_history_session_ids())
        self._btn_hist_resume.setEnabled(n == 1)
        if hasattr(self, "_btn_hist_clone"):
            self._btn_hist_clone.setEnabled(n == 1)
        self._btn_hist_delete.setEnabled(n >= 1)

    def _show_history_context_menu(self, pos) -> None:
        sids = self._selected_history_session_ids()
        if not sids:
            return
        menu = QMenu(self)
        act_res = menu.addAction("▶ Wznów / Popraw wynik")
        act_res.setEnabled(len(sids) == 1)
        act_meta = menu.addAction("✎ Edytuj notatkę / datę...")
        act_meta.setEnabled(len(sids) == 1)
        act_clone = menu.addAction("📋 Klonuj jako nowy test")
        act_clone.setEnabled(len(sids) == 1)
        act_del = menu.addAction(f"🗑 Usuń ({len(sids)}) [Delete]")
        chosen = menu.exec(self.history_table.viewport().mapToGlobal(pos))
        if chosen == act_res:
            self._edit_selected_history_session()
        elif chosen == act_meta:
            self._edit_history_session_meta(sids[0])
        elif chosen == act_clone:
            self._clone_selected_history_session()
        elif chosen == act_del:
            self._delete_selected_history_session()

    def _edit_history_session_meta(self, session_id: int) -> None:
        from PySide6.QtWidgets import QDialogButtonBox, QFormLayout, QPlainTextEdit  # noqa: PLC0415

        sess = next((s for s in self._sessions if s.id == session_id), None)
        if sess is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("✎ Edytuj notatkę / datę sesji")
        dlg.setMinimumWidth(460)
        fl = QFormLayout(dlg)
        dt_ed = QLineEdit(str(sess.completed_at or sess.created_at or ""))
        note_ed = QPlainTextEdit(str(sess.notes or ""))
        note_ed.setMinimumHeight(80)
        note_ed.setMaximumHeight(160)
        chk_sync_notes_dt = QCheckBox("Zaktualizuj też datę powiązanych wpisów w Dzienniku")
        chk_sync_notes_dt.setChecked(False)
        err_lbl = QLabel("")
        err_lbl.setProperty("tone", "danger")
        err_lbl.setWordWrap(True)
        err_lbl.hide()
        fl.addRow("Data (ISO):", dt_ed)
        fl.addRow("Notatka:", note_ed)
        fl.addRow("", chk_sync_notes_dt)
        fl.addRow("", err_lbl)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)

        def _validate_and_accept() -> None:
            raw_dt = dt_ed.text().strip()
            if raw_dt:
                from datetime import datetime  # noqa: PLC0415

                try:
                    datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
                except ValueError:
                    err_lbl.setText("⚠ Wpisz poprawną datę w formacie ISO (np. 2026-12-25T14:30:00 lub 2026-12-25).")
                    err_lbl.show()
                    return
            err_lbl.hide()
            dlg.accept()

        btns.accepted.connect(_validate_and_accept)
        btns.rejected.connect(dlg.reject)
        fl.addRow(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_dt = dt_ed.text().strip()
        new_note = note_ed.toPlainText().strip()
        eff_dt = new_dt or (sess.completed_at if sess.status == "completed" else sess.created_at)
        prof_id = getattr(self._db, "active_profile_id", None)
        with self._db._conn:
            if sess.status == "completed":
                if prof_id is not None:
                    self._db._conn.execute(
                        "UPDATE ranking_sessions SET notes = ?, completed_at = ? WHERE id = ? AND profile_id = ?",
                        (new_note, eff_dt, int(session_id), int(prof_id)),
                    )
                else:
                    self._db._conn.execute(
                        "UPDATE ranking_sessions SET notes = ?, completed_at = ? WHERE id = ?",
                        (new_note, eff_dt, int(session_id)),
                    )
            else:
                if prof_id is not None:
                    self._db._conn.execute(
                        "UPDATE ranking_sessions SET notes = ?, created_at = ? WHERE id = ? AND profile_id = ?",
                        (new_note, eff_dt, int(session_id), int(prof_id)),
                    )
                else:
                    self._db._conn.execute(
                        "UPDATE ranking_sessions SET notes = ?, created_at = ? WHERE id = ?",
                        (new_note, eff_dt, int(session_id)),
                    )
            if chk_sync_notes_dt.isChecked() and eff_dt:
                if prof_id is not None:
                    self._db._conn.execute(
                        "UPDATE perfume_notes SET created_at = ? WHERE session_id = ? AND profile_id = ?",
                        (eff_dt, int(session_id), int(prof_id)),
                    )
                else:
                    self._db._conn.execute(
                        "UPDATE perfume_notes SET created_at = ? WHERE session_id = ?",
                        (eff_dt, int(session_id)),
                    )
        if self._editing_session_id == session_id:
            if sess.status == "completed":
                self._editing_session_completed_at = eff_dt
            self._session_note_edit.setPlainText(new_note)
        if chk_sync_notes_dt.isChecked():
            self.notesChanged.emit()
        self.refresh()
        self.toastRequested.emit("✓ Zaktualizowano notatkę i datę sesji")

    def _copy_history_markdown(self) -> None:
        lines = ["# Historia Testów Areny", "", "| Status | Data | Tryb | Skład i wynik | Notatka |", "|---|---|---|---|---|"]
        cnt = 0
        for row in range(self.history_table.rowCount()):
            if self.history_table.isRowHidden(row):
                continue
            vals = [
                (self.history_table.item(row, c).text() if self.history_table.item(row, c) else "").replace("|", "\\|")
                for c in range(5)
            ]
            lines.append("| " + " | ".join(vals) + " |")
            cnt += 1
        if cnt and (cb := QApplication.clipboard()) is not None:
            cb.setText("\n".join(lines))
            self.toastRequested.emit(f"✓ Skopiowano {cnt} sesji historii (Markdown)")

    def _apply_history_filters(self) -> None:
        if not hasattr(self, "_history_search_edit"):
            return
        from src.collection_filter import parse_search_query  # noqa: PLC0415

        inc, exc = parse_search_query(self._history_search_edit.text().strip())
        st_f = str(self._history_status_combo.currentData() or "")
        mode_f = str(self._history_mode_combo.currentData() or "")
        by_sid = {int(s.id): s for s in self._sessions if s.id is not None}
        shown_cnt = 0
        total_cnt = self.history_table.rowCount()
        for row in range(total_cnt):
            cell = self.history_table.item(row, 0)
            sid = cell.data(Qt.ItemDataRole.UserRole) if cell is not None else None
            sess = by_sid.get(int(sid)) if isinstance(sid, int) else None
            hide = False
            if sess is None:
                hide = bool(inc or exc or st_f or mode_f)
            else:
                if (st_f and sess.status != st_f) or (mode_f and sess.mode != mode_f):
                    hide = True
                elif inc or exc:
                    hay = normalize_search_text(
                        f"{self.history_table.item(row, 3).text() if self.history_table.item(row, 3) else ''} "
                        f"{self.history_table.item(row, 4).text() if self.history_table.item(row, 4) else ''}"
                    )
                    if any(t not in hay for t in inc) or any(t in hay for t in exc):
                        hide = True
            self.history_table.setRowHidden(row, hide)
            if not hide:
                shown_cnt += 1
        active_cnt = sum(bool(x) for x in (self._history_search_edit.text().strip(), st_f, mode_f))
        if hasattr(self, "_btn_history_clear_filters"):
            self._btn_history_clear_filters.setVisible(active_cnt > 0)
            self._btn_history_clear_filters.setText(f"✕ Wyczyść ({active_cnt})" if active_cnt > 1 else "✕ Wyczyść")
        if hasattr(self, "_history_count_lbl"):
            self._history_count_lbl.setText(f"Widoczne: {shown_cnt} / {total_cnt}")
        if hasattr(self, "_history_empty_lbl"):
            from src.ui.widgets import apply_filtered_empty_state  # noqa: PLC0415

            apply_filtered_empty_state(
                self.history_table,
                self._history_empty_lbl,
                has_total_rows=bool(total_cnt > 0),
                has_visible_rows=bool(shown_cnt > 0),
                empty_text="Brak zapisanych sesji testowych. Rozegraj pierwszą rundę w zakładce „⚔️ Testuj”.",
                filtered_text="Brak sesji pasujących do aktywnych filtrów Historii. Kliknij „✕ Wyczyść”, aby zobaczyć wszystkie sesje.",
            )
        if hasattr(self, "_btn_hist_copy"):
            self._btn_hist_copy.setEnabled(shown_cnt > 0)
        self._sync_history_selection_buttons()

    def _selected_history_session_ids(self) -> list[int]:
        rows = sorted({idx.row() for idx in self.history_table.selectionModel().selectedRows()})
        ids: list[int] = []
        for r in rows:
            if self.history_table.isRowHidden(r):
                continue
            cell = self.history_table.item(r, 0)
            if cell is not None and isinstance(cell.data(Qt.ItemDataRole.UserRole), int):
                ids.append(int(cell.data(Qt.ItemDataRole.UserRole)))
        if not ids:
            row = self.history_table.currentRow()
            if row >= 0 and not self.history_table.isRowHidden(row):
                sid = self._selected_history_session_id()
                if sid is not None:
                    ids.append(sid)
        return ids

    def _clone_selected_history_session(self) -> None:
        sids = self._selected_history_session_ids()
        if len(sids) != 1:
            return
        sid = sids[0]
        sess = next((s for s in self._sessions if s.id == sid), None)
        if sess is None:
            return
        pids = [it.perfume_id for it in sess.items]
        if len(pids) >= 2:
            was_blind_active = (
                sess.status == "active" and sess.id is not None and int(sess.id) in self._blind_session_ids()
            )
            self.load_custom_group(pids, blind=was_blind_active)

    def _update_hist_undo_button(self) -> None:
        if not hasattr(self, "_btn_hist_undo_del"):
            return
        stack = getattr(self, "_deleted_history_stack", [])
        depth = len(stack) or (1 if getattr(self, "_last_deleted_sessions", []) else 0)
        if depth > 1:
            self._btn_hist_undo_del.setText(f"↩ Cofnij usunięcie ({depth})")
        else:
            self._btn_hist_undo_del.setText("↩ Cofnij usunięcie")
        self._btn_hist_undo_del.setVisible(depth > 0)

    def _emit_toast_with_undo(self, message: str, on_undo: Callable[[], None]) -> None:
        if getattr(self, "_toast_action_enabled", False):
            self.toastActionRequested.emit(message, "↩ Cofnij", on_undo)
        else:
            self.toastRequested.emit(message)

    def _undo_last_history_delete(self) -> None:
        from src.db_schema import iter_chunks  # noqa: PLC0415

        stack = getattr(self, "_deleted_history_stack", [])
        if stack:
            sessions = stack.pop()
            self._last_deleted_sessions = list(stack[-1]) if stack else []
        else:
            sessions = list(getattr(self, "_last_deleted_sessions", []))
            self._last_deleted_sessions = []
        if not sessions:
            self._update_hist_undo_button()
            return
        self._update_hist_undo_button()
        restored = 0
        skipped = 0
        for s in sessions:
            if len(s.items) < 2:
                skipped += 1
                continue
            try:
                saved = self._db.create_ranking_session(
                    RankingSession(
                        status=s.status,
                        group_size=s.group_size,
                        mode=s.mode,
                        filter_label=s.filter_label,
                        notes=s.notes,
                        created_at=s.created_at,
                        completed_at=s.completed_at,
                        items=list(s.items),
                    )
                )
            except ValueError:
                skipped += 1
                continue
            note_ids = getattr(s, "_linked_note_ids_tmp", None)
            if note_ids and saved.id is not None:
                with self._db._conn:
                    for chunk in iter_chunks([int(nid) for nid in note_ids]):
                        placeholders = ",".join("?" for _ in chunk)
                        self._db._conn.execute(
                            f"UPDATE perfume_notes SET session_id = ? WHERE id IN ({placeholders}) AND session_id IS NULL",
                            [int(saved.id), *chunk],
                        )
            restored += 1
            if getattr(s, "_was_blind_tmp", False):
                self._set_session_blind_flag(saved.id, True)
        self.refresh()
        if skipped:
            self.toastRequested.emit(f"↩ Przywrócono sesje: {restored} (pominięto {skipped} — brakujące perfumy)")
        else:
            self.toastRequested.emit(f"↩ Przywrócono usunięte sesje ({restored})")

    def _selected_history_session_id(self) -> int | None:
        row = self.history_table.currentRow()
        if row < 0 or self.history_table.isRowHidden(row):
            return None
        cell = self.history_table.item(row, 0)
        if cell is None:
            return None
        data = cell.data(Qt.ItemDataRole.UserRole)
        return int(data) if isinstance(data, int) else None

    def _edit_selected_history_session(self) -> None:
        sids = self._selected_history_session_ids()
        if len(sids) == 1:
            self._load_session_into_arena(sids[0])

    def _delete_selected_history_session(self) -> None:
        sids = self._selected_history_session_ids()
        if not sids:
            return
        msg = (
            "Usunąć tę sesję z historii? Cały ranking zostanie natychmiast przeliczony bez jej udziału."
            if len(sids) == 1
            else f"Usunąć {len(sids)} zaznaczone sesje z historii? Ranking zostanie przeliczony bez ich udziału."
        )
        reply = show_plain_message(
            self,
            "Usuń sesje testowe",
            msg,
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        blind_ids = self._blind_session_ids()
        to_restore: list[RankingSession] = []
        sid_set = set(sids)
        for s in self._sessions:
            if s.id is not None and int(s.id) in sid_set:
                s._was_blind_tmp = int(s.id) in blind_ids  # type: ignore[attr-defined]
                note_rows = self._db._conn.execute(
                    "SELECT id FROM perfume_notes WHERE session_id = ?", (int(s.id),)
                ).fetchall()
                s._linked_note_ids_tmp = [int(r["id"]) for r in note_rows]  # type: ignore[attr-defined]
                to_restore.append(s)
        for sid in sids:
            if self._editing_session_id == sid:
                self._clear_round_undo_stack()
                self._clear_editing_session_meta()
                self._clear_slot_pins()
                self._current_items = []
                self._session_note_edit.clear()
            self._set_session_blind_flag(sid, False)
            self._db.delete_ranking_session(sid)
        if to_restore:
            if not hasattr(self, "_deleted_history_stack"):
                self._deleted_history_stack = []
            self._deleted_history_stack.append(to_restore)
            self._last_deleted_sessions = list(to_restore)
            self._update_hist_undo_button()
        self.refresh()
        self._emit_toast_with_undo(
            f"🗑 Usunięto sesje ({len(sids)}) i przeliczono ranking",
            self._undo_last_history_delete,
        )

    def _clear_all_history(self) -> None:
        if not self._sessions:
            return
        reply = show_plain_message(
            self,
            "Wyczyść całą historię testów",
            f"Czy na pewno usunąć wszystkie {len(self._sessions)} sesji testowych tego profilu?\n"
            "Ranking Areny zostanie wyzerowany (Twoja Kolekcja pozostanie nietknięta).",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        blind_ids = self._blind_session_ids()
        to_restore: list[RankingSession] = []
        for s in self._sessions:
            s._was_blind_tmp = s.id is not None and int(s.id) in blind_ids  # type: ignore[attr-defined]
            if s.id is not None:
                note_rows = self._db._conn.execute(
                    "SELECT id FROM perfume_notes WHERE session_id = ?", (int(s.id),)
                ).fetchall()
                s._linked_note_ids_tmp = [int(r["id"]) for r in note_rows]  # type: ignore[attr-defined]
            to_restore.append(s)
        deleted_sids = {int(s.id) for s in self._sessions if s.id is not None}
        deleted_count = len(self._sessions)
        self._db.clear_ranking_sessions()
        remaining_blind = sorted(blind_ids - deleted_sids)
        self._db.set_setting(self._blind_setting_key(), ",".join(str(x) for x in remaining_blind))
        self._clear_round_undo_stack()
        self._clear_editing_session_meta()
        self._clear_slot_pins()
        self._current_items = []
        self._session_note_edit.clear()
        if to_restore:
            if not hasattr(self, "_deleted_history_stack"):
                self._deleted_history_stack = []
            self._deleted_history_stack.append(to_restore)
            self._last_deleted_sessions = list(to_restore)
            self._update_hist_undo_button()
        self.refresh()
        self._emit_toast_with_undo(
            f"🗑 Wyczyszczono historię testów Areny ({deleted_count})",
            self._undo_last_history_delete,
        )
