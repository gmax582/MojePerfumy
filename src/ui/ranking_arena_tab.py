"""Zakładka „⚔️ Arena Testów” — dobór czwórek/par, testy na skórze/blotterach i profesjonalny ranking Plackett-Luce."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import filter_perfumes
from src.database import PerfumeDatabase
from src.models import ITEM_KINDS, Perfume
from src.ranking_engine import (
    PerfumeRatingStats,
    RankingOverview,
    RankingSession,
    RankingSessionItem,
    compute_head_to_head,
    compute_rankings,
    default_spot_labels,
    format_ranking_report,
    suggest_session_plan,
    suggest_test_group,
)
from src.ui.arena_dialogs import HeadToHeadDialog, _PickPerfumeDialog, _SessionPlanDialog
from src.ui.arena_slot_card import PLACE_LABELS as _PLACE_LABELS
from src.ui.arena_slot_card import SLOT_CODES as _SLOT_CODES
from src.ui.arena_slot_card import ArenaSlotCard as _ArenaSlotCard
from src.ui.filter_options import SEASON_FILTER_OPTIONS, populate_combo_options
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    PerfumeNotesDialog,
    build_reminder_menu,
    install_no_wheel_without_focus,
    plain_tooltip,
    set_plain_text_format,
    show_plain_message,
)

_MODE_LABELS: dict[str, str] = {
    "optimal": "Optymalny",
    "top_clash": "Walka o TOP",
    "calibrate_new": "Kalibracja nowości",
    "inconsistency": "Dogrywka",
    "manual": "Ręczny",
}


class RankingArenaTab(QWidget):
    """Zakładka Areny Testów: dobór czwórek/par, testy w toku, profesjonalny ranking i historia."""

    applyRankingToCollectionRequested = Signal(list)  # list[int] ordered owned perfume IDs
    applySuggestedTiersRequested = Signal(dict)  # dict[int, str] perfume_id -> tier
    jumpToPerfumeRequested = Signal(int)  # perfume_id
    comparePerfumesRequested = Signal(list)  # list[Perfume] (2-4)
    toastRequested = Signal(str)
    activeSessionsCountChanged = Signal(int)
    reminderRequested = Signal(int, str)  # minutes, message
    notesChanged = Signal()

    def __init__(
        self,
        db: PerfumeDatabase,
        get_perfumes_cb: Callable[[str | None], list[Perfume]],
        get_profile_name_cb: Callable[[], str] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._get_perfumes = get_perfumes_cb
        self._get_profile_name = get_profile_name_cb or (lambda: "")
        self._palette = palette
        self._dirty = True

        self._sessions: list[RankingSession] = []
        self._stats: list[PerfumeRatingStats] = []
        self._stats_by_id: dict[int, PerfumeRatingStats] = {}
        self._overview = RankingOverview()
        self._excluded_ids: set[int] = set()

        self._editing_session_id: int | None = None
        self._current_items: list[RankingSessionItem] = []
        self._last_suggested_ids: set[int] = set()
        self._last_group_size: int = 4
        self._ranking_cache_key: object | None = None

        self._active_timer = QTimer(self)
        self._active_timer.setInterval(60_000)
        self._active_timer.timeout.connect(self._render_active_sessions_banner)

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        hdr_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("⚔️ Arena Testów i Profesjonalny Ranking (Czwórki / Pary)")
        title.setProperty("sectionTitle", True)
        sub = QLabel(
            "Dobieraj sprawiedliwe czwórki lub pary zapachów (z kontrolą odpoczynku i balansu testów), "
            "zapisuj testy w toku i buduj niezależny od kolejności ranking Bayesowski Bradley-Terry (MAP)."
        )
        sub.setProperty("muted", True)
        sub.setWordWrap(True)
        title_col.addWidget(title)
        title_col.addWidget(sub)
        hdr_row.addLayout(title_col, 1)
        root.addLayout(hdr_row)

        self._subtabs = QTabWidget()
        self._subtabs.addTab(self._build_arena_page(), "⚔️ Nowy test (Czwórka / Para)")
        self._subtabs.addTab(self._build_ranking_page(), "🏆 Profesjonalny Ranking")
        self._subtabs.addTab(self._build_history_page(), "📜 Historia testów (0)")
        root.addWidget(self._subtabs, 1)

    # ------------------------------------------------------------------
    # Podzakładka 1: Aktywny test (czwórka / para)
    # ------------------------------------------------------------------
    def _build_arena_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 12)
        layout.setSpacing(10)

        # Panel konfiguracji generatora i filtrów puli
        cfg_card = QFrame()
        cfg_card.setProperty("card", "subtle")
        cl = QVBoxLayout(cfg_card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)

        self._group_size_combo = QComboBox()
        self._group_size_combo.addItem("4 zapachy (Czwórka)", 4)
        self._group_size_combo.addItem("2 zapachy (Para)", 2)
        self._group_size_combo.addItem("3 zapachy (Trójka)", 3)
        self._group_size_combo.currentIndexChanged.connect(self._on_group_size_changed)

        self._strategy_combo = QComboBox()
        self._strategy_combo.addItem("🎯 Optymalny (Active Learning)", "optimal")
        self._strategy_combo.addItem("🔥 Walka o czołówkę (TOP)", "top_clash")
        self._strategy_combo.addItem("🧪 Kalibracja nowości", "calibrate_new")
        self._strategy_combo.addItem("⚖️ Dogrywka (niespójności)", "inconsistency")

        self._spot_combo = QComboBox()
        self._spot_combo.addItem("✋ Nadgarstki i łokcie", "skin")
        self._spot_combo.addItem("📄 Blottery #1–#4", "blotter")

        self._btn_generate = QPushButton("🎲 Dobierz optymalną czwórkę")
        self._btn_generate.setProperty("variant", "primary")
        self._btn_generate.clicked.connect(self.generate_next_group)

        self._btn_plan = QPushButton("📅 Plan 5 rund")
        self._btn_plan.setToolTip("Wygeneruj serię 5 kolejnych czwórek/par bez powtarzania par")
        self._btn_plan.clicked.connect(self._open_session_plan_dialog)

        self._btn_compare_group = QPushButton("⚖️ Porównaj")
        self._btn_compare_group.setToolTip("Porównaj nuty, akordy, oceny i ceny zapachów z bieżącej grupy obok siebie")
        self._btn_compare_group.clicked.connect(self._on_compare_current_group)

        row1.addWidget(self._group_size_combo)
        row1.addWidget(self._strategy_combo, 1)
        row1.addWidget(self._spot_combo)
        row1.addWidget(self._btn_generate)
        self._btn_add_slot = QPushButton("➕ Dodaj perfum")
        self._btn_add_slot.setToolTip("Dodaj kolejny zapach do bieżącej grupy (max 4)")
        self._btn_add_slot.clicked.connect(self._on_add_slot)
        row1.addWidget(self._btn_add_slot)
        row1.addWidget(self._btn_compare_group)
        row1.addWidget(self._btn_plan)
        cl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)

        self._pool_combo = QComboBox()
        self._pool_combo.addItem("Pula: Moja Kolekcja", "owned")
        self._pool_combo.addItem("Pula: Kolekcja + Życzenia", "owned_wishlist")
        self._pool_combo.addItem("Pula: Wszystkie listy", "all")
        self._pool_combo.currentIndexChanged.connect(self._on_pool_filter_changed)

        self._season_combo = populate_combo_options(
            QComboBox(), SEASON_FILTER_OPTIONS, all_label="Pora roku: wszystkie"
        )
        self._season_combo.currentIndexChanged.connect(self._on_pool_filter_changed)

        self._kind_combo = QComboBox()
        self._kind_combo.addItem("Forma: wszystkie", "")
        for k in ITEM_KINDS:
            if k:
                self._kind_combo.addItem(k, k)
        self._kind_combo.currentIndexChanged.connect(self._on_pool_filter_changed)

        self._cooldown_combo = QComboBox()
        self._cooldown_combo.setToolTip(
            "Minimalna liczba innych sesji odpoczynku zanim ten sam zapach wróci do testu (chroni przed powtórkami pod rząd)"
        )
        self._cooldown_combo.addItem("Odpoczynek: Auto", None)
        self._cooldown_combo.addItem("Odpoczynek: 1 sesja", 1)
        self._cooldown_combo.addItem("Odpoczynek: 2 sesje", 2)
        self._cooldown_combo.addItem("Odpoczynek: 3 sesje", 3)
        self._cooldown_combo.addItem("Odpoczynek: Brak", 0)

        for combo in (
            self._group_size_combo,
            self._strategy_combo,
            self._spot_combo,
            self._pool_combo,
            self._season_combo,
            self._kind_combo,
            self._cooldown_combo,
        ):
            install_no_wheel_without_focus(combo)

        self._chk_match_vibe = QCheckBox("Zbliżony klimat (akordy)")
        self._chk_match_vibe.setToolTip("Preferuje dobieranie zapachów o podobnych akordach w ramach jednej czwórki")

        self._chk_blind = QCheckBox("🙈 Ślepy test")
        self._chk_blind.setToolTip("Ukrywa nazwy i flakony kart na czas oceny, zostawiając kody A–D i strefy aplikacji")
        self._chk_blind.toggled.connect(self._on_blind_toggled)

        row2.addWidget(self._pool_combo)
        row2.addWidget(self._season_combo)
        row2.addWidget(self._kind_combo)
        row2.addWidget(self._cooldown_combo)
        row2.addWidget(self._chk_match_vibe)
        row2.addWidget(self._chk_blind)
        row2.addStretch()
        cl.addLayout(row2)

        layout.addWidget(cfg_card)

        # Pasek oczekujących „Testów w toku”
        self._active_banner = QFrame()
        self._active_banner.setProperty("card", "subtle")
        abl = QHBoxLayout(self._active_banner)
        abl.setContentsMargins(12, 7, 12, 7)
        abl.setSpacing(8)
        self._active_lbl = set_plain_text_format(QLabel("⏳ Testy w toku:"))
        self._active_lbl.setStyleSheet("font-size: 12px; font-weight: 700; background: transparent;")
        self._active_sessions_combo = QComboBox()
        install_no_wheel_without_focus(self._active_sessions_combo)
        btn_load_active = QPushButton("▶ Wczytaj test")
        btn_load_active.clicked.connect(self._load_selected_active_session)

        btn_remind = QPushButton("⏰ Przypomnij ▾")
        btn_remind.setToolTip("Ustaw przypomnienie o sprawdzeniu projekcji lub ocenie drydownu")
        btn_remind.setMenu(
            build_reminder_menu(
                btn_remind,
                self.reminderRequested.emit,
                message_template="⏰ Minęło {duration} — sprawdź test w toku w ⚔️ Arenie Testów!",
            )
        )

        abl.addWidget(self._active_lbl)
        abl.addWidget(self._active_sessions_combo, 1)
        abl.addWidget(btn_remind)
        abl.addWidget(btn_load_active)
        self._active_banner.hide()
        layout.addWidget(self._active_banner)

        # Status bieżącej sesji (np. edycja / test w toku / wynik ostatniego zatwierdzenia)
        self._session_status_lbl = set_plain_text_format(
            QLabel("Kliknij „🎲 Dobierz optymalną czwórkę”, aby rozpocząć test.")
        )
        self._session_status_lbl.setProperty("muted", True)
        self._session_status_lbl.setWordWrap(True)
        layout.addWidget(self._session_status_lbl)

        # Siatka 2x2 kart testowych
        cards_grid = QGridLayout()
        cards_grid.setSpacing(10)
        self._slot_cards: list[_ArenaSlotCard] = []
        for idx in range(4):
            card = _ArenaSlotCard(idx, palette=self._palette)
            card.placePicked.connect(self._on_card_place_picked)
            card.rerollRequested.connect(self._on_card_reroll)
            card.manualPickRequested.connect(self._on_card_manual_pick)
            card.timelineNotesRequested.connect(self._on_card_timeline_notes)
            self._slot_cards.append(card)
            cards_grid.addWidget(card, idx // 2, idx % 2)
        layout.addLayout(cards_grid)

        # Dolny pasek zatwierdzania i notatki sesji
        act_card = QFrame()
        act_card.setProperty("card", "subtle")
        acl = QVBoxLayout(act_card)
        acl.setContentsMargins(12, 10, 12, 10)
        acl.setSpacing(8)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(10)
        self._chk_allow_ties = QCheckBox("Zezwalaj na remisy (np. dwa 2. miejsca)")
        self._chk_allow_ties.setChecked(False)

        self._btn_winner_only = QPushButton("⚡ Tylko 1. miejsce (reszta remis 2.)")
        self._btn_winner_only.setToolTip("Po zaznaczeniu 1. miejsca automatycznie przyznaje pozostałym remis na 2. miejscu")
        self._btn_winner_only.clicked.connect(self._apply_winner_only_places)

        self._btn_clear_places = QPushButton("Wyczyść miejsca")
        self._btn_clear_places.clicked.connect(self._clear_all_places)

        self._chk_log_start = QCheckBox("🧴 Zapisz godzinę aplikacji")
        self._chk_log_start.setChecked(False)
        self._chk_log_start.setToolTip(
            "Opcjonalnie: przy zapisie testu w toku dodaje wpis „Start aplikacji” z aktualną godziną do dziennika każdego zapachu"
        )

        self._chk_sync_card_notes = QCheckBox("📝 Dopisz notatki z kart do Dziennika")
        self._chk_sync_card_notes.setChecked(False)
        self._chk_sync_card_notes.setToolTip(
            "Opcjonalnie: przy zatwierdzaniu rundy kopiuje niepuste notatki z 4 kart również do Dziennika notatek każdego perfuma"
        )

        self._places_progress_lbl = set_plain_text_format(QLabel(""))
        self._places_progress_lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; background: transparent;")

        opt_row.addWidget(self._chk_allow_ties)
        opt_row.addWidget(self._btn_winner_only)
        opt_row.addWidget(self._btn_clear_places)
        opt_row.addWidget(self._chk_log_start)
        opt_row.addWidget(self._chk_sync_card_notes)
        opt_row.addStretch()
        opt_row.addWidget(self._places_progress_lbl)
        acl.addLayout(opt_row)

        note_row = QHBoxLayout()
        note_row.setSpacing(8)
        self._session_note_edit = QPlainTextEdit()
        self._session_note_edit.setPlaceholderText(
            "Notatka z całej sesji (Enter = nowa linia; np. skóra, temp. 20°C, ocena po 4h)..."
        )
        self._session_note_edit.setMinimumHeight(46)
        self._session_note_edit.setMaximumHeight(88)

        self._btn_save_active = QPushButton("⏳ Zapisz test w toku")
        self._btn_save_active.setToolTip("Zapisuje tę czwórkę na później — wrócisz wpisać wynik po drydownie")
        self._btn_save_active.clicked.connect(self._save_as_active_session)

        self._btn_submit = QPushButton("✅ Zatwierdź wynik i przelicz ranking")
        self._btn_submit.setProperty("variant", "primary")
        self._btn_submit.clicked.connect(self._submit_completed_session)

        note_row.addWidget(self._session_note_edit, 1)
        note_row.addWidget(self._btn_save_active)
        note_row.addWidget(self._btn_submit)
        acl.addLayout(note_row)

        layout.addWidget(act_card)
        layout.addStretch()

        scroll.setWidget(page)
        return scroll

    # ------------------------------------------------------------------
    # Podzakładka 2: Profesjonalny Ranking
    # ------------------------------------------------------------------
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
        bar.addStretch()
        bar.addWidget(self._btn_share_arena_png)
        bar.addWidget(self._btn_copy_report)
        layout.addLayout(bar)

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
        self.ranking_table.cellDoubleClicked.connect(self._on_ranking_row_double_clicked)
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
        self._btn_hist_delete = QPushButton("🗑 Usuń sesję")
        self._btn_hist_delete.setProperty("variant", "danger")
        self._btn_hist_delete.clicked.connect(self._delete_selected_history_session)
        self._btn_hist_clear = QPushButton("🗑 Wyczyść całą historię")
        self._btn_hist_clear.setProperty("variant", "danger")
        self._btn_hist_clear.clicked.connect(self._clear_all_history)

        top.addWidget(self._btn_hist_resume)
        top.addWidget(self._btn_hist_delete)
        top.addStretch()
        top.addWidget(self._btn_hist_clear)
        layout.addLayout(top)

        self.history_table = QTableWidget(0, 5)
        self.history_table.setHorizontalHeaderLabels(["Status", "Data", "Tryb", "Skład i wynik", "Notatka"])
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.verticalHeader().setVisible(False)
        hh = self.history_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.history_table.cellDoubleClicked.connect(lambda _r, _c: self._edit_selected_history_session())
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

    def _add_kpi_card(self, parent_layout: QHBoxLayout, title: str, color: str) -> tuple[QLabel, QLabel]:
        card = QFrame()
        card.setProperty("card", "subtle")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(2)
        t_lbl = QLabel(title)
        t_lbl.setProperty("muted", True)
        t_lbl.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")
        v_lbl = set_plain_text_format(QLabel("—"))
        v_lbl.setStyleSheet(f"font-size: 20px; font-weight: 800; color: {color}; background: transparent;")
        s_lbl = set_plain_text_format(QLabel(""))
        s_lbl.setProperty("muted", True)
        s_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        cl.addWidget(t_lbl)
        cl.addWidget(v_lbl)
        cl.addWidget(s_lbl)
        parent_layout.addWidget(card, 1)
        return v_lbl, s_lbl

    # ------------------------------------------------------------------
    # Odświeżanie, motyw, zmiana profilu
    # ------------------------------------------------------------------
    def mark_dirty(self) -> None:
        self._dirty = True

    def refresh_if_dirty(self) -> None:
        if self._dirty:
            self.refresh()

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        for lbl, color in (
            (self._kpi_tested_val, palette.accent),
            (self._kpi_sessions_val, palette.blue),
            (self._kpi_conf_val, palette.success),
            (self._kpi_rem_val, palette.purple),
        ):
            lbl.setStyleSheet(f"color: {color}; font-size: 20px; font-weight: 800; background: transparent;")
        for card in self._slot_cards:
            card.set_palette_theme(palette)
        if self.isVisible():
            self._render_ranking_table()
            self._render_history_table()
        else:
            self.mark_dirty()

    def stop_timers(self) -> None:
        """Zatrzymuje wewnętrzny timer testów w toku (wywoływane przy zamykaniu okna)."""
        if self._active_timer.isActive():
            self._active_timer.stop()

    def reset_for_profile_switch(self) -> None:
        self.stop_timers()
        self._sessions = []
        self._stats = []
        self._stats_by_id = {}
        self._overview = RankingOverview()
        self._excluded_ids = set()
        self._ranking_cache_key = None
        self._editing_session_id = None
        self._current_items = []
        self._last_suggested_ids.clear()
        self._session_note_edit.clear()
        self._chk_blind.setChecked(False)
        for card in self._slot_cards:
            card.set_pinned(False)
        self._active_banner.hide()
        self.activeSessionsCountChanged.emit(0)
        self.mark_dirty()

    def _pool_perfumes(self) -> list[Perfume]:
        pool_mode = str(self._pool_combo.currentData() or "owned")
        if pool_mode == "owned":
            base = list(self._get_perfumes("owned"))
        elif pool_mode == "owned_wishlist":
            base = list(self._get_perfumes("owned")) + list(self._get_perfumes("wishlist"))
        else:
            base = list(self._get_perfumes(None))

        season_f = str(self._season_combo.currentData() or "")
        kind_f = str(self._kind_combo.currentData() or "")
        if season_f or kind_f:
            return filter_perfumes(base, season_f=season_f, kind_f=kind_f)
        return base

    def _all_perfumes_map(self) -> dict[int, Perfume]:
        return {int(p.id): p for p in self._get_perfumes(None) if p.id is not None}

    def _current_filter_label(self) -> str:
        parts = [self._pool_combo.currentText().replace("Pula: ", "")]
        if self._season_combo.currentData():
            parts.append(self._season_combo.currentText())
        if self._kind_combo.currentData():
            parts.append(self._kind_combo.currentText())
        return " · ".join(parts)

    def refresh(self) -> None:
        self._dirty = False
        if self._current_items:
            self._sync_notes_from_cards()
        self._sessions = self._db.list_ranking_sessions()
        self._excluded_ids = self._db.get_ranking_excluded_ids()

        all_perfumes = self._get_perfumes(None)
        by_id = {int(p.id): p for p in all_perfumes if p.id is not None}
        pool = self._pool_perfumes()
        # Ranking liczymy dla całej aktywnej puli (uwzględniając też perfumy z historii, jeśli były testowane)
        pool_ids = {int(p.id) for p in pool if p.id is not None}
        tested_ids = {int(it.perfume_id) for s in self._sessions if s.status == "completed" for it in s.items}
        ranking_universe = [p for p in all_perfumes if p.id is not None and (int(p.id) in pool_ids or int(p.id) in tested_ids)]
        if not ranking_universe:
            ranking_universe = list(self._get_perfumes("owned"))

        completed_sig = tuple(
            (
                s.id,
                s.completed_at,
                tuple((it.perfume_id, it.rank_place) for it in s.items),
            )
            for s in self._sessions
            if s.status == "completed"
        )
        universe_sig = tuple(int(p.id) for p in ranking_universe if p.id is not None)
        cache_key = (completed_sig, universe_sig)
        if cache_key != self._ranking_cache_key:
            self._stats, self._overview = compute_rankings(ranking_universe, self._sessions)
            self._stats_by_id = {st.perfume_id: st for st in self._stats}
            self._ranking_cache_key = cache_key

        self._render_active_sessions_banner(by_id=by_id)
        self._render_ranking_table(by_id=by_id)
        self._render_history_table(by_id=by_id)
        self._subtabs.setTabText(2, f"📜 Historia testów ({len(self._sessions)})")

        # Jeśli brak aktualnej grupy, a pula ma >= 2 zapachy — wygeneruj gotową propozycję (nie kasując niezapisanych notatek)
        valid_ids = set(by_id.keys())
        self._current_items = [it for it in self._current_items if it.perfume_id in valid_ids]
        if len(self._current_items) < 2 and len([p for p in pool if p.id is not None and int(p.id) not in self._excluded_ids]) >= 2:
            self.generate_next_group(silent=True)
        else:
            self._render_current_cards(by_id=by_id)

    def _on_pool_filter_changed(self) -> None:
        self.refresh()

    def _on_group_size_changed(self) -> None:
        gs = int(self._group_size_combo.currentData() or 4)
        if not self._dirty and gs != self._last_group_size and self._has_unsaved_round_work():
            reply = show_plain_message(
                self,
                "Zmienić rozmiar grupy?",
                "Masz wpisane notatki lub przyznane miejsca w bieżącej grupie.\n"
                "Zmiana rozmiaru wylosuje nowy zestaw i odrzuci obecne dane. Kontynuować?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                prev_idx = self._group_size_combo.findData(self._last_group_size)
                if prev_idx >= 0:
                    self._group_size_combo.blockSignals(True)
                    self._group_size_combo.setCurrentIndex(prev_idx)
                    self._group_size_combo.blockSignals(False)
                return
        self._last_group_size = gs
        lbl = "🎲 Dobierz optymalną czwórkę" if gs == 4 else ("🎲 Dobierz optymalną parę" if gs == 2 else "🎲 Dobierz optymalną trójkę")
        self._btn_generate.setText(lbl)
        if not self._dirty:
            self.generate_next_group(silent=True)

    def _on_blind_toggled(self, checked: bool) -> None:
        for card in self._slot_cards:
            card.set_blind_mode(checked)

    # ------------------------------------------------------------------
    # Obsługa aktywnej czwórki / pary
    # ------------------------------------------------------------------
    @staticmethod
    def _format_active_elapsed(created_at: str) -> str:
        raw = (created_at or "").strip()
        if not raw:
            return ""
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            now = datetime.now(tz=UTC) if dt.tzinfo is not None else datetime.now(tz=UTC).astimezone().replace(tzinfo=None)
            diff_sec = int((now - dt).total_seconds())
            if diff_sec < 60:
                return "trwa <1m"
            total_min = diff_sec // 60
            hours, minutes = divmod(total_min, 60)
            if hours >= 48:
                return f"trwa {hours // 24} dni"
            return f"trwa {hours}h {minutes:02d}m" if hours > 0 else f"trwa {minutes}m"
        except ValueError:
            return ""

    def _render_active_sessions_banner(self, *, by_id: dict[int, Perfume] | None = None) -> None:
        active = [s for s in self._sessions if s.status == "active"]
        self.activeSessionsCountChanged.emit(len(active))
        self._active_banner.setVisible(bool(active))
        if not active:
            if self._active_timer.isActive():
                self._active_timer.stop()
            return
        if not self._active_timer.isActive():
            self._active_timer.start()
        # Pomijaj kosztowną przebudowę combo w tickach timera, gdy zakładka Arena jest ukryta
        if by_id is None and not self.isVisible() and self._active_sessions_combo.count() == len(active):
            return
        if by_id is None:
            by_id = self._all_perfumes_map()
        prev_sid = self._active_sessions_combo.currentData()
        self._active_sessions_combo.clear()
        for sess in active:
            names = [by_id[it.perfume_id].display_title for it in sess.items if it.perfume_id in by_id]
            elapsed_txt = self._format_active_elapsed(sess.created_at)
            short_date = (sess.created_at or "")[:16].replace("T", " ")
            prefix = f"[{elapsed_txt} · {short_date}]" if elapsed_txt else f"[{short_date}]"
            label = f"{prefix} " + " vs ".join(names[:4])
            self._active_sessions_combo.addItem(label, sess.id)
        if prev_sid is not None:
            idx = self._active_sessions_combo.findData(prev_sid)
            if idx >= 0:
                self._active_sessions_combo.setCurrentIndex(idx)
        self._active_lbl.setText(f"⏳ Testy w toku ({len(active)}):")

    def load_custom_group(self, perfume_ids: Sequence[int]) -> None:
        """Otwiera zakładkę Nowego testu z podanymi 2–4 zapachami przypiętymi bezpośrednio do slotów."""
        self.refresh_if_dirty()
        clean_ids = list(dict.fromkeys(int(pid) for pid in perfume_ids))[:4]
        if len(clean_ids) < 2:
            return
        spot_preset = str(self._spot_combo.currentData() or "skin")
        spots = default_spot_labels(len(clean_ids), preset=spot_preset)
        self._editing_session_id = None
        self._session_note_edit.clear()
        self._current_items = [
            RankingSessionItem(
                perfume_id=pid,
                slot_index=idx,
                spot_label=spots[idx] if idx < len(spots) else f"Slot {idx + 1}",
                selection_reason="📌 Wybrany ręcznie",
            )
            for idx, pid in enumerate(clean_ids)
        ]
        self._render_current_cards()
        for idx, card in enumerate(self._slot_cards):
            card.set_pinned(idx < len(clean_ids))
        self._session_status_lbl.setText(
            f"⚔️ Grupa ręczna ({len(clean_ids)} zapachy) — przyznaj miejsca i zatwierdź wynik."
        )
        self._subtabs.setCurrentIndex(0)
        self.toastRequested.emit(f"⚔️ Załadowano {len(clean_ids)} wybranych zapachów na Arenę Testów")

    def _export_arena_share_png(self) -> None:
        from pathlib import Path  # noqa: PLC0415

        from PySide6.QtWidgets import QFileDialog  # noqa: PLC0415

        from src.ui.share_card_renderer import ShareCardConfigDialog, render_collection_share_card  # noqa: PLC0415

        by_id = self._all_perfumes_map()
        ranked_perfumes = [by_id[st.perfume_id] for st in self._stats if st.sessions_count > 0 and st.perfume_id in by_id]
        if not ranked_perfumes:
            self.toastRequested.emit("⚠ Rozegraj najpierw pierwszą sesję Areny, aby wygenerować kartę PNG")
            return
        prof = self._get_profile_name()
        default_title = f"Arena TOP — {prof}" if prof else "Ranking Areny Testów"
        cfg = ShareCardConfigDialog(
            default_title=default_title,
            default_theme=self._palette.name,
            parent=self,
        )
        if cfg.exec() != ShareCardConfigDialog.DialogCode.Accepted:
            return
        img = render_collection_share_card(
            ranked_perfumes,
            title=cfg.selected_title(),
            subtitle=f"Arena Testów Bradley-Terry · {len(ranked_perfumes)} sklasyfikowanych zapachów",
            palette=cfg.selected_palette(),
            max_items=cfg.selected_count(),
        )
        if cb := QApplication.clipboard():
            cb.setImage(img)
        if cfg.action_mode == "copy":
            self.toastRequested.emit("📋 Skopiowano kartę Rankingu Areny do schowka")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Zapisz kartę Rankingu Areny PNG",
            f"arena_top{cfg.selected_count()}.png",
            "Obraz PNG (*.png)",
        )
        if not path:
            self.toastRequested.emit("📋 Skopiowano kartę Rankingu Areny do schowka")
            return
        if not path.lower().endswith(".png"):
            path = f"{path}.png"
        if img.save(path, "PNG"):
            self.toastRequested.emit(f"🖼️ Zapisano kartę Areny ({Path(path).name}) i skopiowano do schowka")
        else:
            self.toastRequested.emit("⚠ Nie udało się zapisać pliku PNG (obraz jest w schowku)")

    def _compare_selected_ranking(self) -> None:
        pids = self._selected_ranking_perfume_ids()
        if not (2 <= len(pids) <= 4):
            self.toastRequested.emit("Zaznacz od 2 do 4 zapachów w tabeli rankingu (Ctrl/Shift), aby je porównać")
            return
        by_id = self._all_perfumes_map()
        perfumes = [by_id[pid] for pid in pids if pid in by_id]
        if len(perfumes) >= 2:
            self.comparePerfumesRequested.emit(perfumes)

    def pin_perfume_and_generate(self, perfume_id: int) -> None:
        """Przypina wskazany perfum do Areny i generuje wokół niego nową czwórkę/parę."""
        self.refresh_if_dirty()
        if perfume_id in self._excluded_ids:
            self._excluded_ids.discard(perfume_id)
            self._db.set_ranking_excluded_ids(self._excluded_ids)
        gs = int(self._group_size_combo.currentData() or 4)
        strategy = str(self._strategy_combo.currentData() or "optimal")
        spot_preset = str(self._spot_combo.currentData() or "skin")
        cooldown = self._cooldown_combo.currentData()
        pool = self._pool_perfumes()
        if not any(p.id == perfume_id for p in pool):
            for combo, target_val in (
                (self._pool_combo, "all"),
                (self._season_combo, ""),
                (self._kind_combo, ""),
            ):
                idx = combo.findData(target_val)
                if idx >= 0:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
            pool = self._pool_perfumes()
        items = suggest_test_group(
            pool,
            self._stats_by_id,
            self._sessions,
            group_size=gs,
            strategy=strategy,
            pinned_ids=[perfume_id],
            excluded_ids=self._excluded_ids,
            cooldown_sessions=cooldown if isinstance(cooldown, int) else None,
            match_vibe=self._chk_match_vibe.isChecked(),
            spot_preset=spot_preset,
        )
        self._editing_session_id = None
        self._current_items = items
        self._last_suggested_ids = {it.perfume_id for it in items}
        self._render_current_cards()
        if items and self._slot_cards:
            self._slot_cards[0].set_pinned(True)
        self._subtabs.setCurrentIndex(0)

    def _has_unsaved_round_work(self) -> bool:
        if self._session_note_edit.toPlainText().strip():
            return True
        for idx, it in enumerate(self._current_items):
            if it.rank_place is not None:
                return True
            if idx < len(self._slot_cards) and self._slot_cards[idx].note_text():
                return True
        return False

    def _blind_session_ids(self) -> set[int]:
        raw = self._db.get_setting("arena_blind_sessions", "").strip()
        out: set[int] = set()
        for tok in raw.split(","):
            tok = tok.strip()
            if tok.isdigit():
                out.add(int(tok))
        return out

    def _set_session_blind_flag(self, session_id: int | None, is_blind: bool) -> None:
        if session_id is None:
            return
        ids = self._blind_session_ids()
        if is_blind:
            ids.add(int(session_id))
        else:
            ids.discard(int(session_id))
        self._db.set_setting("arena_blind_sessions", ",".join(str(x) for x in sorted(ids)))

    def _update_places_progress(self) -> None:
        total = len(self._current_items)
        if total < 2:
            self._places_progress_lbl.setText("")
            return
        missing_labels: list[str] = []
        done = 0
        for idx, it in enumerate(self._current_items):
            if it.rank_place is not None:
                done += 1
            else:
                code = _SLOT_CODES[idx] if idx < len(_SLOT_CODES) else str(idx + 1)
                missing_labels.append(f"[{code}]")
        if done == total:
            self._places_progress_lbl.setText(f"✓ Gotowe ({done}/{total})")
            self._places_progress_lbl.setStyleSheet(
                f"font-size: 11.5px; font-weight: 700; color: {self._palette.success}; background: transparent;"
            )
        else:
            miss_txt = ", ".join(missing_labels)
            self._places_progress_lbl.setText(f"Miejsca: {done}/{total} (brakuje: {miss_txt})")
            self._places_progress_lbl.setStyleSheet(
                f"font-size: 11.5px; font-weight: 600; color: {self._palette.text_muted}; background: transparent;"
            )

    def generate_next_group(self, *, silent: bool = False) -> None:
        if not silent and self._has_unsaved_round_work():
            reply = show_plain_message(
                self,
                "Niezapisane zmiany w bieżącej grupie",
                "Masz wpisane notatki lub przyznane miejsca w bieżącej grupie.\n"
                "Czy na pewno wylosować nowy zestaw i odrzucić obecne dane?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._editing_session_id = None
        self._session_note_edit.clear()
        gs = int(self._group_size_combo.currentData() or 4)
        strategy = str(self._strategy_combo.currentData() or "optimal")
        spot_preset = str(self._spot_combo.currentData() or "skin")
        cooldown = self._cooldown_combo.currentData()
        pinned = [
            pid
            for card in self._slot_cards
            if not card.isHidden() and card.is_pinned() and (pid := card.perfume_id()) is not None
        ]
        avoid = set() if silent else (self._last_suggested_ids - set(pinned))
        pool = self._pool_perfumes()
        items = suggest_test_group(
            pool,
            self._stats_by_id,
            self._sessions,
            group_size=gs,
            strategy=strategy,
            pinned_ids=pinned,
            excluded_ids=self._excluded_ids,
            avoid_ids=avoid,
            cooldown_sessions=cooldown if isinstance(cooldown, int) else None,
            match_vibe=self._chk_match_vibe.isChecked(),
            spot_preset=spot_preset,
        )
        self._current_items = items
        self._last_suggested_ids = {it.perfume_id for it in items}
        self._render_current_cards()
        if not items:
            self._session_status_lbl.setText(
                "⚠ Zbyt mało dostępnych perfum w wybranej puli (potrzebujesz co najmniej 2 niewykluczone zapachy)."
            )
            return
        mode_lbl = _MODE_LABELS.get(strategy, strategy)
        self._session_status_lbl.setText(
            f"Gotowa grupa ({len(items)} zapachy · tryb: {mode_lbl}). "
            "Nałóż zapachy wg stref, zapisz jako test w toku lub od razu przyznaj miejsca 1–"
            f"{len(items)}."
        )
        if not silent:
            self.toastRequested.emit(f"🎲 Wylosowano optymalny zestaw ({len(items)} zapachy)")

    def _render_current_cards(self, *, by_id: dict[int, Perfume] | None = None) -> None:
        if by_id is None:
            by_id = self._all_perfumes_map()
        gs = len(self._current_items)
        blind = self._chk_blind.isChecked()
        today_prefix = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d")
        today_counts = self._db.count_perfume_notes_by_ids(
            [it.perfume_id for it in self._current_items],
            since_iso=today_prefix,
        )
        for idx, card in enumerate(self._slot_cards):
            if idx < gs:
                it = self._current_items[idx]
                p = by_id.get(it.perfume_id)
                st = self._stats_by_id.get(it.perfume_id)
                card.setVisible(True)
                card.set_slot_data(
                    p,
                    st,
                    spot_label=it.spot_label,
                    group_size=gs,
                    place=it.rank_place,
                    note=it.note,
                    selection_reason=it.selection_reason,
                    blind_mode=blind,
                )
                card.set_today_notes_count(today_counts.get(it.perfume_id, 0))
            else:
                card.setVisible(False)
                card.set_pinned(False)

        has_items = gs >= 2
        self._btn_save_active.setEnabled(has_items)
        self._btn_submit.setEnabled(has_items)
        self._btn_winner_only.setEnabled(has_items)
        self._btn_clear_places.setEnabled(has_items)
        self._update_places_progress()

    def _on_card_place_picked(self, slot_index: int, place: int) -> None:
        if not (0 <= slot_index < len(self._current_items)):
            return
        cur_place = self._current_items[slot_index].rank_place
        if cur_place == place:
            self._current_items[slot_index].rank_place = None
            self._slot_cards[slot_index].set_place(None)
            self._update_places_progress()
            return

        if not self._chk_allow_ties.isChecked():
            for idx, it in enumerate(self._current_items):
                if idx != slot_index and it.rank_place == place:
                    it.rank_place = cur_place
                    self._slot_cards[idx].set_place(cur_place)

        self._current_items[slot_index].rank_place = place
        self._slot_cards[slot_index].set_place(place)
        self._update_places_progress()

    def _apply_winner_only_places(self) -> None:
        winners = [idx for idx, it in enumerate(self._current_items) if it.rank_place == 1]
        if not winners:
            self.toastRequested.emit("Najpierw kliknij 🥇 1. na karcie zwycięzcy")
            return
        self._chk_allow_ties.setChecked(True)
        for idx, it in enumerate(self._current_items):
            if idx not in winners:
                it.rank_place = 2
                self._slot_cards[idx].set_place(2)
        self._update_places_progress()

    def _clear_all_places(self) -> None:
        for idx, it in enumerate(self._current_items):
            it.rank_place = None
            self._slot_cards[idx].set_place(None)
        self._update_places_progress()

    def _on_card_reroll(self, slot_index: int) -> None:
        if not (0 <= slot_index < len(self._current_items)):
            return
        self._sync_notes_from_cards()
        old_id = self._current_items[slot_index].perfume_id
        other_ids = [it.perfume_id for idx, it in enumerate(self._current_items) if idx != slot_index]
        strategy = str(self._strategy_combo.currentData() or "optimal")
        spot_preset = str(self._spot_combo.currentData() or "skin")
        cooldown = self._cooldown_combo.currentData()
        suggested = suggest_test_group(
            self._pool_perfumes(),
            self._stats_by_id,
            self._sessions,
            group_size=len(self._current_items),
            strategy=strategy,
            pinned_ids=other_ids,
            excluded_ids=self._excluded_ids | {old_id},
            cooldown_sessions=cooldown if isinstance(cooldown, int) else None,
            match_vibe=self._chk_match_vibe.isChecked(),
            spot_preset=spot_preset,
        )
        new_items = [it for it in suggested if it.perfume_id not in other_ids]
        if not new_items:
            self.toastRequested.emit("Brak innego wolnego zapachu w tej puli")
            return
        self._current_items[slot_index].perfume_id = new_items[0].perfume_id
        self._current_items[slot_index].selection_reason = new_items[0].selection_reason
        self._current_items[slot_index].rank_place = None
        self._current_items[slot_index].note = ""
        self._render_current_cards()

    def _on_card_timeline_notes(self, slot_index: int) -> None:
        if not (0 <= slot_index < len(self._current_items)):
            return
        it = self._current_items[slot_index]
        by_id = self._all_perfumes_map()
        p = by_id.get(it.perfume_id)
        code = _SLOT_CODES[slot_index] if slot_index < len(_SLOT_CODES) else str(slot_index + 1)
        title = f"Zapach {code} (Ślepy test)" if self._chk_blind.isChecked() else (p.display_title if p else f"ID {it.perfume_id}")
        dlg = PerfumeNotesDialog(
            self._db,
            it.perfume_id,
            title,
            session_id=self._editing_session_id,
            spot_label=it.spot_label,
            palette=self._palette,
            parent=self,
        )
        dlg.timeline.reminderRequested.connect(self.reminderRequested.emit)
        dlg.exec()
        if dlg.changed:
            self._sync_notes_from_cards()
            self._render_current_cards()
            self.notesChanged.emit()

    def _on_add_slot(self) -> None:
        self._sync_notes_from_cards()
        if len(self._current_items) >= 4:
            self.toastRequested.emit("Maksymalnie 4 zapachy w teście")
            return
        if len(self._current_items) < 2:
            self.toastRequested.emit("Najpierw dobierz grupę")
            return
        dlg = _PickPerfumeDialog(
            self._pool_perfumes(),
            self._stats_by_id,
            exclude_ids={it.perfume_id for it in self._current_items},
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.selected_perfume_id is None:
            return
        used_spots = {it.spot_label for it in self._current_items if it.spot_label}
        preset_spots = default_spot_labels(4, preset=str(self._spot_combo.currentData() or "skin"))
        spot = next((s for s in preset_spots if s not in used_spots), f"Slot {len(self._current_items) + 1}")
        self._current_items.append(
            RankingSessionItem(
                perfume_id=dlg.selected_perfume_id,
                slot_index=len(self._current_items),
                spot_label=spot,
                rank_place=None,
                note="",
            )
        )
        self._render_current_cards()
        self._session_status_lbl.setText(
            f"➕ Dodano perfum ({len(self._current_items)}/4). Dotychczasowe miejsca zachowane — przyznaj miejsce nowemu."
        )

    def _on_card_manual_pick(self, slot_index: int) -> None:
        if not (0 <= slot_index < len(self._current_items)):
            return
        self._sync_notes_from_cards()
        other_ids = {it.perfume_id for idx, it in enumerate(self._current_items) if idx != slot_index}
        dlg = _PickPerfumeDialog(
            self._pool_perfumes(),
            self._stats_by_id,
            exclude_ids=other_ids,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_perfume_id is not None:
            self._current_items[slot_index].perfume_id = dlg.selected_perfume_id
            self._current_items[slot_index].rank_place = None
            self._current_items[slot_index].note = ""
            self._render_current_cards()

    def _sync_notes_from_cards(self) -> None:
        for idx, it in enumerate(self._current_items):
            if idx < len(self._slot_cards):
                it.note = self._slot_cards[idx].note_text()
                it.slot_index = idx

    def _save_as_active_session(self) -> None:
        if len(self._current_items) < 2:
            return
        self._sync_notes_from_cards()
        sess = RankingSession(
            id=self._editing_session_id,
            status="active",
            group_size=len(self._current_items),
            mode=str(self._strategy_combo.currentData() or "optimal"),
            filter_label=self._current_filter_label(),
            notes=self._session_note_edit.toPlainText().strip(),
            items=list(self._current_items),
        )
        was_new = self._editing_session_id is None
        saved = (
            self._db.update_ranking_session(sess)
            if self._editing_session_id is not None
            else self._db.create_ranking_session(sess)
        )
        if was_new and self._chk_log_start.isChecked():
            now_local = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%dT%H:%M:%S")
            for it in self._current_items:
                spot_txt = f" ({it.spot_label})" if it.spot_label else ""
                self._db.add_perfume_note(
                    it.perfume_id,
                    f"Start testu w Arenie{spot_txt}",
                    entry_type="start",
                    created_at=now_local,
                    session_id=saved.id,
                )
            self.notesChanged.emit()
        self._set_session_blind_flag(saved.id, self._chk_blind.isChecked())
        self._editing_session_id = saved.id
        self._last_suggested_ids.clear()
        self.refresh()
        self._session_status_lbl.setText(
            "⏳ Zapisano jako test w toku — możesz wrócić za kilka godzin i zatwierdzić zwycięzców."
        )
        self.toastRequested.emit(f"⏳ Zapisano grupę ({len(self._current_items)} zapachy) jako test w toku")

    def _submit_completed_session(self) -> None:
        if len(self._current_items) < 2:
            return
        self._sync_notes_from_cards()
        missing = [idx + 1 for idx, it in enumerate(self._current_items) if it.rank_place is None]
        if missing:
            show_plain_message(
                self,
                "Niepełny wynik testu",
                "Przyznaj miejsce wszystkim zapachom w grupie (albo użyj przycisku „⚡ Tylko 1. miejsce”).",
                icon=QMessageBox.Icon.Warning,
            )
            return

        # Wyłącz ślepy test przy zatwierdzaniu, aby użytkownik zobaczył prawdziwe nazwy
        if self._chk_blind.isChecked():
            self._chk_blind.setChecked(False)

        before_scores = {it.perfume_id: self._stats_by_id.get(it.perfume_id) for it in self._current_items}
        sess = RankingSession(
            id=self._editing_session_id,
            status="completed",
            group_size=len(self._current_items),
            mode=str(self._strategy_combo.currentData() or "optimal"),
            filter_label=self._current_filter_label(),
            notes=self._session_note_edit.toPlainText().strip(),
            items=list(self._current_items),
        )
        prev_sess = next((s for s in self._sessions if s.id == self._editing_session_id), None)
        was_completed_before = prev_sess is not None and prev_sess.status == "completed"
        if self._editing_session_id is not None:
            saved_sess = self._db.update_ranking_session(sess)
        else:
            saved_sess = self._db.create_ranking_session(sess)
        self._set_session_blind_flag(saved_sess.id, False)

        now_local = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%dT%H:%M:%S")
        notes_added = False
        if not was_completed_before and self._chk_sync_card_notes.isChecked():
            for it in self._current_items:
                txt = (it.note or "").strip()
                if txt:
                    place_txt = f" [#{it.rank_place}]" if it.rank_place is not None else ""
                    spot_txt = f" ({it.spot_label})" if it.spot_label else ""
                    self._db.add_perfume_note(
                        it.perfume_id,
                        f"Arena{place_txt}{spot_txt}: {txt}",
                        entry_type="note",
                        created_at=now_local,
                        session_id=saved_sess.id,
                    )
                    notes_added = True
        if notes_added:
            self.notesChanged.emit()

        self._editing_session_id = None
        self._current_items = []
        self._last_suggested_ids.clear()
        self._session_note_edit.clear()
        for card in self._slot_cards:
            card.set_pinned(False)

        self.refresh()

        by_id = self._all_perfumes_map()
        summary_parts: list[str] = []
        for pid, old_st in before_scores.items():
            new_st = self._stats_by_id.get(pid)
            p = by_id.get(pid)
            if p and new_st:
                old_pts = old_st.display_score if (old_st and old_st.sessions_count > 0) else 1500
                diff = new_st.display_score - old_pts
                sign = "+" if diff >= 0 else ""
                summary_parts.append(f"{p.display_title} ({sign}{diff} pkt → #{new_st.rank_index})")
        self.toastRequested.emit("✓ Zapisano wynik: " + " · ".join(summary_parts[:2]))

    def _load_selected_active_session(self) -> None:
        sid = self._active_sessions_combo.currentData()
        if not isinstance(sid, int):
            return
        self._load_session_into_arena(sid)

    def _load_session_into_arena(self, session_id: int) -> None:
        target = next((s for s in self._sessions if s.id == session_id), None)
        if target is None:
            return
        by_id = self._all_perfumes_map()
        valid_items = [
            RankingSessionItem(
                perfume_id=it.perfume_id,
                slot_index=idx,
                spot_label=it.spot_label,
                rank_place=it.rank_place,
                note=it.note,
            )
            for idx, it in enumerate(target.items)
            if it.perfume_id in by_id
        ]
        if len(valid_items) < 2:
            self.toastRequested.emit("⚠ Część perfum z tej sesji została usunięta z bazy")
            return
        self._editing_session_id = target.id
        self._current_items = valid_items
        self._session_note_edit.setPlainText(target.notes)
        places = [it.rank_place for it in valid_items if it.rank_place is not None]
        self._chk_allow_ties.setChecked(len(places) != len(set(places)))
        if target.status == "active" and target.id is not None:
            self._chk_blind.setChecked(int(target.id) in self._blind_session_ids())
        self._render_current_cards()
        state_txt = "Edycja zapisanej sesji" if target.status == "completed" else "Wznowiono test w toku"
        self._session_status_lbl.setText(f"✎ {state_txt} (#{target.id}) — ustaw miejsca i kliknij Zatwierdź.")
        self._subtabs.setCurrentIndex(0)

    def _on_compare_current_group(self) -> None:
        if self._chk_blind.isChecked():
            self.toastRequested.emit("Wyłącz tryb ślepego testu, aby porównać szczegóły zapachów")
            return
        by_id = self._all_perfumes_map()
        perfumes = [by_id[it.perfume_id] for it in self._current_items if it.perfume_id in by_id]
        if len(perfumes) < 2:
            return
        from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415

        wear = self._db.get_wear_analytics()
        dlg = ComparePerfumesDialog(
            perfumes,
            arena_stats_by_id=self._stats_by_id,
            avg_longevity_hours=wear.avg_longevity_hours,
            palette=self._palette,
            parent=self,
        )
        dlg.exec()

    def _open_session_plan_dialog(self) -> None:
        gs = int(self._group_size_combo.currentData() or 4)
        strategy = str(self._strategy_combo.currentData() or "optimal")
        spot_preset = str(self._spot_combo.currentData() or "skin")
        cooldown = self._cooldown_combo.currentData()
        plan = suggest_session_plan(
            self._pool_perfumes(),
            self._stats_by_id,
            self._sessions,
            num_sessions=5,
            group_size=gs,
            strategy=strategy,
            excluded_ids=self._excluded_ids,
            cooldown_sessions=cooldown if isinstance(cooldown, int) else None,
            match_vibe=self._chk_match_vibe.isChecked(),
            spot_preset=spot_preset,
        )
        if not plan:
            self.toastRequested.emit("Zbyt mało perfum w puli, aby wygenerować plan")
            return
        dlg = _SessionPlanDialog(plan, self._all_perfumes_map(), parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.save_as_active:
            flt_lbl = self._current_filter_label()
            for items in plan:
                self._db.create_ranking_session(
                    RankingSession(
                        status="active",
                        group_size=len(items),
                        mode=strategy,
                        filter_label=flt_lbl,
                        items=items,
                    )
                )
            self.refresh()
            self.toastRequested.emit(f"📅 Zapisano {len(plan)} rund jako testy w toku")

    # ------------------------------------------------------------------
    # Podzakładka 2: Tabela rankingu i akcje
    # ------------------------------------------------------------------
    def _render_ranking_table(self, *, by_id: dict[int, Perfume] | None = None) -> None:
        ov = self._overview
        self._kpi_tested_val.setText(f"{ov.tested_perfumes} / {ov.total_perfumes}")
        bal_parts = [f"testy/zapach: {ov.min_sessions}–{ov.max_sessions}"]
        if ov.connected_components > 1:
            bal_parts.append(f"⚠ {ov.connected_components} osobne grupy")
        elif self._excluded_ids:
            bal_parts.append(f"wykluczonych: {len(self._excluded_ids)}")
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
        has_tested = ov.tested_perfumes >= 2
        self._btn_apply_order.setEnabled(has_tested)
        self._btn_apply_tiers.setEnabled(has_tested)
        self._btn_copy_report.setEnabled(bool(self._stats))
        has_rows = bool(self._stats)
        self.ranking_table.setVisible(has_rows)
        self._ranking_empty_lbl.setVisible(not has_rows)

        prev_scroll = self.ranking_table.verticalScrollBar().value()
        prev_selected_ids = set(self._selected_ranking_perfume_ids())
        self.ranking_table.setUpdatesEnabled(False)
        try:
            self.ranking_table.clearContents()
            self.ranking_table.setRowCount(len(self._stats))
            restored_row = -1
            for row, st in enumerate(self._stats):
                p = by_id.get(st.perfume_id)
                if p is None:
                    continue
                if st.perfume_id in prev_selected_ids and restored_row < 0:
                    restored_row = row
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

                col_pos_it = QTableWidgetItem(f"#{p.rank_position + 1}" if p.list_type == "owned" else p.list_type)
                col_pos_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                for col, item in enumerate(
                    (r_it, name_it, score_it, conf_it, tests_it, medals_it, wr_it, delta_it, tier_it, col_pos_it)
                ):
                    if is_excl:
                        item.setForeground(QColor(self._palette.text_muted))
                    self.ranking_table.setItem(row, col, item)
                self.ranking_table.setRowHeight(row, 32)
            if restored_row >= 0:
                self.ranking_table.selectRow(restored_row)
            sb = self.ranking_table.verticalScrollBar()
            if prev_scroll > 0 and sb.maximum() > 0:
                sb.setValue(min(prev_scroll, sb.maximum()))
        finally:
            self.ranking_table.setUpdatesEnabled(True)

    def _selected_ranking_perfume_ids(self) -> list[int]:
        rows = sorted({idx.row() for idx in self.ranking_table.selectionModel().selectedRows()})
        ids: list[int] = []
        for r in rows:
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
        spots = default_spot_labels(len(ids), preset=str(self._spot_combo.currentData() or "skin"))
        self._editing_session_id = None
        self._current_items = [
            RankingSessionItem(perfume_id=pid, slot_index=idx, spot_label=spots[idx])
            for idx, pid in enumerate(ids)
        ]
        self._session_note_edit.clear()
        self._render_current_cards()
        self._session_status_lbl.setText(f"⚔️ Dogrywka ręczna ({len(ids)} zapachy) — przyznaj miejsca i zatwierdź wynik.")
        self._subtabs.setCurrentIndex(0)

    def _show_selected_h2h(self) -> None:
        ids = self._selected_ranking_perfume_ids()
        if not ids:
            self.toastRequested.emit("Zaznacz zapach w tabeli rankingu, aby zobaczyć jego bilans H2H")
            return
        target_id = ids[0]
        by_id = self._all_perfumes_map()
        p = by_id.get(target_id)
        title = p.display_title if p else f"Perfum #{target_id}"
        recs = compute_head_to_head(target_id, self._sessions)
        dlg = HeadToHeadDialog(title, recs, by_id, palette=self._palette, parent=self)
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
        owned_ids = {int(p.id) for p in self._get_perfumes("owned") if p.id is not None}
        ordered_owned = [st.perfume_id for st in self._stats if st.perfume_id in owned_ids]
        if not ordered_owned:
            return
        reply = show_plain_message(
            self,
            "Zastosować profesjonalny ranking do Kolekcji?",
            f"Kolejność {len(ordered_owned)} perfum w zakładce „Kolekcja i Ranking” zostanie ustawiona "
            "zgodnie z wynikami Areny Testów.\n\n"
            "Poprzednią kolejność będziesz mógł cofnąć przyciskiem „↩ Cofnij sortowanie”. Kontynuować?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.applyRankingToCollectionRequested.emit(ordered_owned)

    def _on_apply_suggested_tiers(self) -> None:
        owned_ids = {int(p.id) for p in self._get_perfumes("owned") if p.id is not None}
        tiers_map = {
            st.perfume_id: st.suggested_tier
            for st in self._stats
            if st.perfume_id in owned_ids and st.suggested_tier
        }
        if not tiers_map:
            return
        reply = show_plain_message(
            self,
            "Zastosować sugerowane Tiery S–D?",
            f"Zaktualizować Tiery (S / A / B / C / D) dla {len(tiers_map)} przetestowanych perfum "
            "w Twojej Kolekcji na podstawie percentyli rankingu?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.applySuggestedTiersRequested.emit(tiers_map)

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
        has_any = bool(self._sessions)
        self._btn_hist_resume.setEnabled(has_any)
        self._btn_hist_delete.setEnabled(has_any)
        self._btn_hist_clear.setEnabled(has_any)
        self.history_table.setVisible(has_any)
        self._history_empty_lbl.setVisible(not has_any)

        prev_scroll = self.history_table.verticalScrollBar().value()
        prev_sid = self._selected_history_session_id()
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
                parts: list[str] = []
                for it in ordered_items:
                    p = by_id.get(it.perfume_id)
                    title = p.display_title if p else f"[usunięty #{it.perfume_id}]"
                    medal = _PLACE_LABELS.get(it.rank_place, "•") if it.rank_place is not None else "•"
                    parts.append(f"{medal} {title}")
                comp_it = QTableWidgetItem("  |  ".join(parts))
                card_notes_parts: list[str] = []
                for it in ordered_items:
                    if it.note and it.note.strip():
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

    def _selected_history_session_id(self) -> int | None:
        row = self.history_table.currentRow()
        if row < 0:
            return None
        cell = self.history_table.item(row, 0)
        if cell is None:
            return None
        data = cell.data(Qt.ItemDataRole.UserRole)
        return int(data) if isinstance(data, int) else None

    def _edit_selected_history_session(self) -> None:
        sid = self._selected_history_session_id()
        if sid is not None:
            self._load_session_into_arena(sid)

    def _delete_selected_history_session(self) -> None:
        sid = self._selected_history_session_id()
        if sid is None:
            return
        reply = show_plain_message(
            self,
            "Usuń sesję testową",
            "Usunąć tę sesję z historii? Cały ranking zostanie natychmiast przeliczony bez jej udziału.",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if self._editing_session_id == sid:
            self._editing_session_id = None
            self._current_items = []
            self._session_note_edit.clear()
        self._set_session_blind_flag(sid, False)
        self._db.delete_ranking_session(sid)
        self.refresh()
        self.toastRequested.emit("🗑 Usunięto sesję i przeliczono ranking")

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
        self._db.clear_ranking_sessions()
        self._db.set_setting("arena_blind_sessions", "")
        self._editing_session_id = None
        self._current_items = []
        self._session_note_edit.clear()
        self.refresh()
        self.toastRequested.emit("🗑 Wyczyszczono historię testów Areny")
