"""Zakładka „⚔️ Arena Testów” — dobór czwórek/par, testy na skórze/blotterach i profesjonalny ranking Plackett-Luce."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QTextEdit,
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
    compute_rankings,
    default_spot_labels,
    suggest_session_plan,
    suggest_test_group,
)
from src.ui.arena_dialogs import _PickPerfumeDialog, _SessionPlanDialog
from src.ui.arena_slot_card import SLOT_CODES as _SLOT_CODES
from src.ui.arena_slot_card import ArenaSlotCard as _ArenaSlotCard
from src.ui.filter_options import SEASON_FILTER_OPTIONS, populate_combo_options, sync_dynamic_combo_items
from src.ui.ranking_arena_views_mixin import RankingArenaViewsMixin
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    PerfumeNotesDialog,
    build_reminder_menu,
    install_no_wheel_without_focus,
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


class RankingArenaTab(RankingArenaViewsMixin, QWidget):
    """Zakładka Areny Testów: dobór czwórek/par, testy w toku, profesjonalny ranking i historia."""

    applyRankingToCollectionRequested = Signal(list)  # list[int] ordered owned perfume IDs
    applySuggestedTiersRequested = Signal(dict)  # dict[int, str] perfume_id -> tier
    jumpToPerfumeRequested = Signal(int)  # perfume_id
    comparePerfumesRequested = Signal(list)  # list[Perfume] (2-4)
    toastRequested = Signal(str)
    toastActionRequested = Signal(str, str, object)  # message, action_label, on_action
    activeSessionsCountChanged = Signal(int)
    reminderRequested = Signal(int, str)  # minutes, message
    notesChanged = Signal()
    rankingsChanged = Signal()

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
        self._toast_action_enabled: bool = False
        self._deleted_history_stack: list[list[RankingSession]] = []
        self._last_deleted_sessions: list[RankingSession] = []

        self._editing_session_id: int | None = None
        self._editing_session_mode: str = ""
        self._editing_session_filter_label: str = ""
        self._editing_session_completed_at: str = ""
        self._pending_round_mode: str = ""
        self._auto_enabled_ties: bool = False
        self._current_items: list[RankingSessionItem] = []
        self._last_suggested_ids: set[int] = set()
        self._last_group_size: int = 4
        self._ranking_cache_key: object | None = None
        self._last_completed_sig: object | None = None
        self._last_emitted_active_count: int = -1

        self._active_timer = QTimer(self)
        self._active_timer.setInterval(60_000)
        self._active_timer.timeout.connect(self._render_active_sessions_banner)

        self._build_ui()
        self._load_arena_prefs()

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
        self._strategy_combo.currentIndexChanged.connect(self._save_arena_prefs)

        self._spot_combo = QComboBox()
        self._spot_combo.addItem("✋ Nadgarstki i łokcie", "skin")
        self._spot_combo.addItem("📄 Blottery #1–#4", "blotter")
        self._spot_combo.currentIndexChanged.connect(self._on_spot_preset_changed)

        self._btn_generate = QPushButton("🎲 Dobierz optymalną czwórkę")
        self._btn_generate.setProperty("variant", "primary")
        self._btn_generate.clicked.connect(self.generate_next_group)

        self._btn_plan = QPushButton("📅 Plan serii rund")
        self._btn_plan.setToolTip("Wygeneruj serię 1–20 kolejnych czwórek/par bez powtarzania par")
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
        btn_tournament = QPushButton("🏆 Turniej")
        btn_tournament.setToolTip("Turniej pucharowy 4/8/16/32 z drabinką eliminacji i kartą mistrza PNG")
        btn_tournament.clicked.connect(self._open_tournament_dialog)
        row1.addWidget(btn_tournament)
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

        self._tag_combo = QComboBox()
        self._tag_combo.addItem("Tag: wszystkie", "")
        self._tag_combo.currentIndexChanged.connect(self._on_pool_filter_changed)

        self._tier_combo = QComboBox()
        self._tier_combo.addItem("Tier: wszystkie", "")
        for t_code in ("S", "A", "B", "C", "D"):
            self._tier_combo.addItem(f"Tier {t_code}", t_code)
        self._tier_combo.addItem("Bez Tieru", "__none__")
        self._tier_combo.currentIndexChanged.connect(self._on_pool_filter_changed)

        self._pool_search_edit = QLineEdit()
        self._pool_search_edit.setClearButtonEnabled(True)
        self._pool_search_edit.setPlaceholderText("🔎 Pula: marka / nuta (-wyklucz)")
        self._pool_search_edit.setMaximumWidth(210)
        self._pool_search_timer = QTimer(self)
        self._pool_search_timer.setSingleShot(True)
        self._pool_search_timer.setInterval(150)
        self._pool_search_timer.timeout.connect(self._on_pool_filter_changed)
        self._pool_search_edit.textChanged.connect(self._pool_search_timer.start)

        self._cooldown_combo = QComboBox()
        self._cooldown_combo.setToolTip(
            "Minimalna liczba innych sesji odpoczynku zanim ten sam zapach wróci do testu (chroni przed powtórkami pod rząd)"
        )
        self._cooldown_combo.addItem("Odpoczynek: Auto", None)
        self._cooldown_combo.addItem("Odpoczynek: 1 sesja", 1)
        self._cooldown_combo.addItem("Odpoczynek: 2 sesje", 2)
        self._cooldown_combo.addItem("Odpoczynek: 3 sesje", 3)
        self._cooldown_combo.addItem("Odpoczynek: Brak", 0)
        self._cooldown_combo.currentIndexChanged.connect(self._save_arena_prefs)

        for combo in (
            self._group_size_combo,
            self._strategy_combo,
            self._spot_combo,
            self._pool_combo,
            self._season_combo,
            self._kind_combo,
            self._tag_combo,
            self._tier_combo,
            self._cooldown_combo,
        ):
            install_no_wheel_without_focus(combo)

        self._chk_skip_empty = QCheckBox("Pomiń puste (0%)")
        self._chk_skip_empty.setChecked(True)
        self._chk_skip_empty.setToolTip("Pomija w puli posiadane flakony i odlewki z poziomem pozostałego płynu 0%")
        self._chk_skip_empty.toggled.connect(self._on_pool_filter_changed)

        self._chk_match_vibe = QCheckBox("Zbliżony klimat (akordy)")
        self._chk_match_vibe.setToolTip("Preferuje dobieranie zapachów o podobnych akordach w ramach jednej czwórki")
        self._chk_match_vibe.toggled.connect(self._save_arena_prefs)

        self._chk_blind = QCheckBox("🙈 Ślepy test")
        self._chk_blind.setToolTip("Ukrywa nazwy i flakony kart na czas oceny, zostawiając kody A–D i strefy aplikacji")
        self._chk_blind.toggled.connect(self._on_blind_toggled)

        row2.addWidget(self._pool_combo)
        row2.addWidget(self._tier_combo)
        row2.addWidget(self._season_combo)
        row2.addWidget(self._kind_combo)
        row2.addWidget(self._tag_combo)
        row2.addWidget(self._pool_search_edit)
        row2.addWidget(self._cooldown_combo)
        row2.addWidget(self._chk_skip_empty)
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
        btn_del_active = QPushButton("🗑 Usuń")
        btn_del_active.setProperty("variant", "danger")
        btn_del_active.setToolTip("Usuwa wybrany test w toku z listy oczekujących")
        btn_del_active.clicked.connect(self._delete_selected_active_session)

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
        abl.addWidget(btn_del_active)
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
            card.removeSlotRequested.connect(self._on_remove_slot)
            card.spotLabelChanged.connect(self._on_card_spot_changed)
            card.excludeRequested.connect(self._on_card_exclude_requested)
            card.jumpRequested.connect(self.jumpToPerfumeRequested.emit)
            card.swapRequested.connect(self._swap_slots)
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

        self._btn_shuffle_slots = QPushButton("🔀 Losuj A–D")
        self._btn_shuffle_slots.setToolTip("Losowo przestawia kolejność stref/slotów A–D (przydatne przed Ślepym Testem)")
        self._btn_shuffle_slots.clicked.connect(self._shuffle_current_slots)

        self._btn_clear_places = QPushButton("Wyczyść miejsca")
        self._btn_clear_places.clicked.connect(self._clear_all_places)

        self._btn_reset_spots = QPushButton("↺ Resetuj strefy")
        self._btn_reset_spots.setToolTip("Przywraca domyślne etykiety stref (Nadgarstki/Łokcie lub Blottery) dla bieżących slotów")
        self._btn_reset_spots.clicked.connect(self._reset_spot_labels_to_preset)

        self._btn_round_undo = QPushButton("↩ Cofnij")
        self._btn_round_undo.setToolTip("Cofa ostatnią zmianę w bieżącej rundzie (zamianę, podmianę, strefy, miejsca) [Ctrl+Z]")
        self._btn_round_undo.clicked.connect(self._undo_last_round_change)
        self._btn_round_undo.setEnabled(False)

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
        opt_row.addWidget(self._btn_shuffle_slots)
        opt_row.addWidget(self._btn_reset_spots)
        opt_row.addWidget(self._btn_clear_places)
        opt_row.addWidget(self._btn_round_undo)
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
        self._btn_submit.setToolTip("Zatwierdza bieżącą rundę i przelicza ranking Bradley-Terry [Ctrl+Enter]")
        self._btn_submit.clicked.connect(self._submit_completed_session)

        self._submit_shortcut = QShortcut(QKeySequence("Ctrl+Return"), page)
        self._submit_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._submit_shortcut.activated.connect(self._submit_completed_session)
        self._submit_shortcut_enter = QShortcut(QKeySequence("Ctrl+Enter"), page)
        self._submit_shortcut_enter.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._submit_shortcut_enter.activated.connect(self._submit_completed_session)
        self._round_undo_shortcut = QShortcut(QKeySequence("Ctrl+Z"), page)
        self._round_undo_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._round_undo_shortcut.activated.connect(self._on_round_undo_shortcut)

        note_row.addWidget(self._session_note_edit, 1)
        note_row.addWidget(self._btn_save_active)
        note_row.addWidget(self._btn_submit)
        acl.addLayout(note_row)

        layout.addWidget(act_card)
        layout.addStretch()

        scroll.setWidget(page)
        return scroll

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
        self._update_places_progress()

    def stop_timers(self) -> None:
        """Zatrzymuje wewnętrzny timer testów w toku (wywoływane przy zamykaniu okna)."""
        if self._active_timer.isActive():
            self._active_timer.stop()

    def _arena_prefs_key(self) -> str:
        pid = self._db.active_profile_id
        return f"arena_gen_prefs_p{int(pid)}" if pid is not None else "arena_gen_prefs"

    def _reset_arena_controls_to_defaults(self) -> None:
        for combo, default_val in (
            (self._group_size_combo, 4),
            (self._strategy_combo, "optimal"),
            (self._spot_combo, "skin"),
            (self._pool_combo, "owned"),
            (self._cooldown_combo, None),
            (self._season_combo, ""),
            (self._kind_combo, ""),
            (self._tier_combo, ""),
            (self._tag_combo, ""),
        ):
            idx = combo.findData(default_val)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
        for chk, default_chk in (
            (self._chk_skip_empty, True),
            (self._chk_match_vibe, True),
            (self._chk_log_start, False),
            (self._chk_sync_card_notes, True),
            (self._chk_allow_ties, False),
        ):
            chk.setChecked(default_chk)
        self._last_group_size = int(self._group_size_combo.currentData() or 4)
        self._last_spot_preset = str(self._spot_combo.currentData() or "skin")
        self._pending_tag_pref = ""

    def _load_arena_prefs(self) -> None:
        import json  # noqa: PLC0415

        self._loading_arena_prefs = True
        try:
            self._reset_arena_controls_to_defaults()
            raw = self._db.get_setting(self._arena_prefs_key(), "")
            if not raw:
                return
            data = json.loads(raw)
            if not isinstance(data, dict):
                return
            for combo, key in (
                (self._group_size_combo, "group_size"),
                (self._strategy_combo, "strategy"),
                (self._spot_combo, "spot"),
                (self._pool_combo, "pool"),
                (self._cooldown_combo, "cooldown"),
                (self._season_combo, "season"),
                (self._kind_combo, "kind"),
                (self._tier_combo, "tier"),
            ):
                if key in data:
                    idx = combo.findData(data[key])
                    if idx >= 0:
                        combo.setCurrentIndex(idx)
            self._last_group_size = int(self._group_size_combo.currentData() or 4)
            self._last_spot_preset = str(self._spot_combo.currentData() or "skin")
            for chk, key in (
                (self._chk_skip_empty, "skip_empty"),
                (self._chk_match_vibe, "match_vibe"),
                (self._chk_log_start, "log_start"),
                (self._chk_sync_card_notes, "sync_card_notes"),
                (self._chk_allow_ties, "allow_ties"),
            ):
                if isinstance(data.get(key), bool):
                    chk.setChecked(data[key])
            self._pending_tag_pref = str(data.get("tag") or "")
            if self._pending_tag_pref:
                idx_t = self._tag_combo.findData(self._pending_tag_pref)
                if idx_t >= 0:
                    self._tag_combo.setCurrentIndex(idx_t)
                    self._pending_tag_pref = ""
        except (ValueError, TypeError):
            pass
        finally:
            self._loading_arena_prefs = False

    def _save_arena_prefs(self) -> None:
        import json  # noqa: PLC0415

        if getattr(self, "_loading_arena_prefs", False):
            return
        payload = {
            "group_size": self._group_size_combo.currentData(),
            "strategy": self._strategy_combo.currentData(),
            "spot": self._spot_combo.currentData(),
            "pool": self._pool_combo.currentData(),
            "cooldown": self._cooldown_combo.currentData(),
            "season": self._season_combo.currentData(),
            "kind": self._kind_combo.currentData(),
            "tier": self._tier_combo.currentData() if hasattr(self, "_tier_combo") else "",
            "tag": self._tag_combo.currentData() if hasattr(self, "_tag_combo") else "",
            "skip_empty": self._chk_skip_empty.isChecked() if hasattr(self, "_chk_skip_empty") else True,
            "match_vibe": self._chk_match_vibe.isChecked(),
            "log_start": self._chk_log_start.isChecked(),
            "sync_card_notes": self._chk_sync_card_notes.isChecked(),
            "allow_ties": self._chk_allow_ties.isChecked(),
        }
        self._db.set_setting(self._arena_prefs_key(), json.dumps(payload, ensure_ascii=False))

    def _on_card_spot_changed(self, slot_index: int, new_label: str) -> None:
        if 0 <= slot_index < len(self._current_items):
            if self._current_items[slot_index].spot_label != new_label:
                self._push_round_undo()
            self._current_items[slot_index].spot_label = new_label

    def _on_card_exclude_requested(self, slot_index: int) -> None:
        if not (0 <= slot_index < len(self._current_items)):
            return
        self._sync_notes_from_cards()
        if not self._confirm_overwrite_slot_work(slot_index):
            return
        pid = int(self._current_items[slot_index].perfume_id)
        prev_excl = set(self._excluded_ids)
        new_excl = prev_excl | {pid}
        self._db.set_ranking_excluded_ids(new_excl)
        self._excluded_ids = new_excl
        old_id = pid
        self._on_card_reroll(slot_index, skip_confirm=True)
        replaced = (
            slot_index < len(self._current_items) and int(self._current_items[slot_index].perfume_id) != old_id
        )
        self._render_ranking_table()

        def _undo_exclude_and_slot(p_excl=prev_excl, did_replace=replaced) -> None:
            self._db.set_ranking_excluded_ids(p_excl)
            self._excluded_ids = set(p_excl)
            if did_replace:
                self._undo_last_round_change()
            self._render_ranking_table()
            self.toastRequested.emit("↩ Cofnięto wykluczenie z Areny")

        msg = (
            "🚫 Wykluczono zapach z losowania i wymieniono slot"
            if replaced
            else "🚫 Wykluczono zapach z losowania (brak wolnego kandydata do podmiany)"
        )
        self._emit_toast_with_undo(msg, _undo_exclude_and_slot)

    def reset_for_profile_switch(self) -> None:
        self.stop_timers()
        self._sessions = []
        self._stats = []
        self._stats_by_id = {}
        self._overview = RankingOverview()
        self._excluded_ids = set()
        self._ranking_cache_key = None
        self._last_completed_sig = None
        self._clear_round_undo_stack()
        self._clear_editing_session_meta()
        self._pending_round_mode = ""
        if self._auto_enabled_ties:
            self._chk_allow_ties.setChecked(False)
            self._auto_enabled_ties = False
        self._current_items = []
        self._last_suggested_ids.clear()
        self._session_note_edit.clear()
        self._chk_blind.setChecked(False)
        if hasattr(self, "_deleted_history_stack"):
            self._deleted_history_stack.clear()
        self._last_deleted_sessions = []
        self._clear_round_undo_stack()
        self._pending_tag_pref = ""
        self._prefs_need_reload = True
        if hasattr(self, "_pool_search_edit"):
            self._pool_search_edit.clear()
        for attr in ("_ranking_search_edit", "_history_search_edit"):
            w = getattr(self, attr, None)
            if w is not None:
                w.clear()
        if hasattr(self, "_update_hist_undo_button"):
            self._update_hist_undo_button()
        for card in self._slot_cards:
            card.set_pinned(False)
        self._active_banner.hide()
        if self._last_emitted_active_count != 0:
            self._last_emitted_active_count = 0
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
        tag_f = str(self._tag_combo.currentData() or "") if hasattr(self, "_tag_combo") else ""
        tier_f = str(self._tier_combo.currentData() or "") if hasattr(self, "_tier_combo") else ""
        query_f = self._pool_search_edit.text().strip() if hasattr(self, "_pool_search_edit") else ""
        if season_f or kind_f or tag_f or tier_f or query_f:
            base = filter_perfumes(
                base,
                query=query_f,
                tier_f=tier_f,
                season_f=season_f,
                kind_f=kind_f,
                tag_f=tag_f,
            )
        if hasattr(self, "_chk_skip_empty") and self._chk_skip_empty.isChecked():
            base = [p for p in base if not (p.list_type == "owned" and p.remaining_pct == 0)]
        return base

    def _all_perfumes_map(self) -> dict[int, Perfume]:
        return {int(p.id): p for p in self._get_perfumes(None) if p.id is not None}

    def _current_filter_label(self) -> str:
        parts = [self._pool_combo.currentText().replace("Pula: ", "")]
        if self._season_combo.currentData():
            parts.append(self._season_combo.currentText())
        if self._kind_combo.currentData():
            parts.append(self._kind_combo.currentText())
        if hasattr(self, "_tag_combo") and self._tag_combo.currentData():
            parts.append(self._tag_combo.currentText())
        if hasattr(self, "_tier_combo") and self._tier_combo.currentData():
            parts.append(self._tier_combo.currentText())
        if hasattr(self, "_pool_search_edit") and self._pool_search_edit.text().strip():
            parts.append(f"„{self._pool_search_edit.text().strip()}”")
        if hasattr(self, "_chk_skip_empty") and self._chk_skip_empty.isChecked():
            parts.append("bez 0%")
        return " · ".join(parts)

    def refresh(self) -> None:
        self._dirty = False
        if getattr(self, "_prefs_need_reload", False):
            self._prefs_need_reload = False
            self._load_arena_prefs()
        if self._current_items:
            self._sync_notes_from_cards()
        self._sessions = self._db.list_ranking_sessions()
        self._excluded_ids = self._db.get_ranking_excluded_ids()

        all_perfumes = self._get_perfumes(None)
        if hasattr(self, "_tag_combo"):
            all_tags = [t for p in all_perfumes for t in (p.user_tags or [])]
            sync_dynamic_combo_items(
            self._tag_combo,
            all_tags,
            all_label="Tag: wszystkie",
            item_prefix="🏷 ",
            sort_values=True,
        )
            pending_tag = getattr(self, "_pending_tag_pref", "")
            if pending_tag:
                idx_pt = self._tag_combo.findData(pending_tag)
                if idx_pt >= 0:
                    self._tag_combo.blockSignals(True)
                    self._tag_combo.setCurrentIndex(idx_pt)
                    self._tag_combo.blockSignals(False)
                self._pending_tag_pref = ""
        by_id = {int(p.id): p for p in all_perfumes if p.id is not None}
        pool = self._pool_perfumes()
        # Spójne uniwersum Rankingu (identyczne jak MainWindow): cała Kolekcja + wszystkie przetestowane spoza Kolekcji
        tested_ids = {int(it.perfume_id) for s in self._sessions if s.status == "completed" for it in s.items}
        ranking_universe = [
            p for p in all_perfumes if p.id is not None and (p.list_type == "owned" or int(p.id) in tested_ids)
        ]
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
        if self._last_completed_sig is not None and completed_sig != self._last_completed_sig:
            self.rankingsChanged.emit()
        self._last_completed_sig = completed_sig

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
        self._save_arena_prefs()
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
        self._save_arena_prefs()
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
        if len(active) != self._last_emitted_active_count:
            self._last_emitted_active_count = len(active)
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
        blind_ids = self._blind_session_ids()
        self._active_sessions_combo.clear()
        for sess in active:
            is_blind = sess.id is not None and int(sess.id) in blind_ids
            if is_blind:
                names = [
                    f"[{_SLOT_CODES[idx] if idx < len(_SLOT_CODES) else idx + 1}]"
                    for idx in range(len(sess.items))
                ]
                body_lbl = "🙈 Ślepy test " + " vs ".join(names[:4])
            else:
                names = [by_id[it.perfume_id].display_title for it in sess.items if it.perfume_id in by_id]
                body_lbl = " vs ".join(names[:4])
            elapsed_txt = self._format_active_elapsed(sess.created_at)
            short_date = (sess.created_at or "")[:16].replace("T", " ")
            prefix = f"[{elapsed_txt} · {short_date}]" if elapsed_txt else f"[{short_date}]"
            label = f"{prefix} {body_lbl}"
            self._active_sessions_combo.addItem(label, sess.id)
        if prev_sid is not None:
            idx = self._active_sessions_combo.findData(prev_sid)
            if idx >= 0:
                self._active_sessions_combo.setCurrentIndex(idx)
        self._active_lbl.setText(f"⏳ Testy w toku ({len(active)}):")

    def _clear_slot_pins(self) -> None:
        for card in self._slot_cards:
            card.set_pinned(False)

    def _confirm_discard_round_work(self) -> bool:
        if not self._has_unsaved_round_work():
            return True
        reply = show_plain_message(
            self,
            "Niezapisane zmiany w rundzie",
            "Bieżąca runda ma przypisane miejsca lub notatki.\nCzy na pewno chcesz ją zastąpić bez zapisywania?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _clear_editing_session_meta(self) -> None:
        self._editing_session_id = None
        self._editing_session_mode = ""
        self._editing_session_filter_label = ""
        self._editing_session_completed_at = ""

    def load_custom_group(self, perfume_ids: Sequence[int], *, blind: bool = False) -> bool:
        """Otwiera zakładkę Nowego testu z podanymi 2–4 zapachami. Zwraca True, jeśli załadowano."""
        self.refresh_if_dirty()
        if not self._confirm_discard_round_work():
            return False
        by_id = self._all_perfumes_map()
        valid_ids = set(by_id) | {int(p.id) for p in self._db.list_perfumes(None) if p.id is not None}
        clean_ids = [pid for pid in dict.fromkeys(int(x) for x in perfume_ids) if pid in valid_ids][:4]
        if len(clean_ids) < 2:
            return False
        spot_preset = str(self._spot_combo.currentData() or "skin")
        spots = default_spot_labels(len(clean_ids), preset=spot_preset)
        self._clear_round_undo_stack()
        self._clear_editing_session_meta()
        self._pending_round_mode = "manual"
        self._auto_enabled_ties = False
        self._session_note_edit.clear()
        self._clear_slot_pins()
        if blind and hasattr(self, "_chk_blind"):
            self._chk_blind.setChecked(True)
        self._current_items = [
            RankingSessionItem(
                perfume_id=pid,
                slot_index=idx,
                spot_label=spots[idx] if idx < len(spots) else f"Slot {idx + 1}",
                selection_reason="📌 Wybrany ręcznie",
            )
            for idx, pid in enumerate(clean_ids)
        ]
        new_gs = len(clean_ids)
        idx_gs = self._group_size_combo.findData(new_gs)
        if idx_gs >= 0:
            self._group_size_combo.blockSignals(True)
            try:
                self._group_size_combo.setCurrentIndex(idx_gs)
            finally:
                self._group_size_combo.blockSignals(False)
        self._last_group_size = new_gs
        self._render_current_cards()
        self._session_status_lbl.setText(
            f"⚔️ Grupa ręczna ({len(clean_ids)} zapachy) — przyznaj miejsca i zatwierdź wynik."
        )
        self._subtabs.setCurrentIndex(0)
        self.toastRequested.emit(f"⚔️ Załadowano {len(clean_ids)} wybranych zapachów na Arenę Testów")
        return True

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
        subtitle = f"Arena Testów Bradley-Terry · {len(ranked_perfumes)} sklasyfikowanych zapachów"
        cfg = ShareCardConfigDialog(
            default_title=default_title,
            default_theme=self._palette.name,
            preview_perfumes=ranked_perfumes,
            subtitle=subtitle,
            default_medals=True,
            parent=self,
        )
        if cfg.exec() != ShareCardConfigDialog.DialogCode.Accepted:
            return
        opts = cfg.render_options() if hasattr(cfg, "render_options") else {}
        img = render_collection_share_card(
            ranked_perfumes,
            title=cfg.selected_title(),
            subtitle=subtitle,
            palette=cfg.selected_palette(),
            max_items=cfg.selected_count(),
            **opts,
        )
        if cfg.action_mode == "copy":
            if cb := QApplication.clipboard():
                cb.setImage(img)
            self.toastRequested.emit("📋 Skopiowano kartę Rankingu Areny do schowka")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Zapisz kartę Rankingu Areny PNG",
            f"arena_top{cfg.selected_count()}.png",
            "Obraz PNG (*.png)",
        )
        if not path:
            return
        if not path.lower().endswith(".png"):
            path = f"{path}.png"
        if img.save(path, "PNG"):
            if cb := QApplication.clipboard():
                cb.setImage(img)
            self.toastRequested.emit(f"🖼️ Zapisano kartę Areny ({Path(path).name}) i skopiowano do schowka")
        else:
            self.toastRequested.emit("⚠ Nie udało się zapisać pliku PNG")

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
        if not self._confirm_discard_round_work():
            return
        if perfume_id in self._excluded_ids:
            self._excluded_ids.discard(perfume_id)
            self._db.set_ranking_excluded_ids(self._excluded_ids)
        gs = int(self._group_size_combo.currentData() or 4)
        strategy = str(self._strategy_combo.currentData() or "optimal")
        spot_preset = str(self._spot_combo.currentData() or "skin")
        cooldown = self._cooldown_combo.currentData()
        pool = self._pool_perfumes()
        widened_filters = False
        if not any(p.id == perfume_id for p in pool):
            widened_filters = True
            for combo, target_val in (
                (self._pool_combo, "all"),
                (self._season_combo, ""),
                (self._kind_combo, ""),
                (self._tag_combo, ""),
                (self._tier_combo, ""),
            ):
                idx = combo.findData(target_val)
                if idx >= 0:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
            if hasattr(self, "_pool_search_edit") and self._pool_search_edit.text().strip():
                self._pool_search_edit.blockSignals(True)
                self._pool_search_edit.clear()
                self._pool_search_edit.blockSignals(False)
            pool = self._pool_perfumes()
            if not any(p.id == perfume_id for p in pool) and hasattr(self, "_chk_skip_empty") and self._chk_skip_empty.isChecked():
                self._chk_skip_empty.blockSignals(True)
                self._chk_skip_empty.setChecked(False)
                self._chk_skip_empty.blockSignals(False)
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
        self._clear_round_undo_stack()
        self._clear_editing_session_meta()
        self._pending_round_mode = ""
        self._auto_enabled_ties = False
        self._session_note_edit.clear()
        self._clear_slot_pins()
        self._current_items = items
        self._last_suggested_ids = {it.perfume_id for it in items}
        self._render_current_cards()
        if items and self._slot_cards:
            self._slot_cards[0].set_pinned(True)
        self._subtabs.setCurrentIndex(0)
        if widened_filters:
            self.toastRequested.emit("ℹ Rozszerzono filtry puli na „Wszystkie listy”, aby dołączyć przypięty zapach.")

    def _has_unsaved_round_work(self) -> bool:
        if self._session_note_edit.toPlainText().strip():
            return True
        for idx, it in enumerate(self._current_items):
            if it.rank_place is not None:
                return True
            if idx < len(self._slot_cards) and self._slot_cards[idx].note_text():
                return True
        return False

    def _blind_setting_key(self) -> str:
        pid = self._db.active_profile_id
        return f"arena_blind_sessions_p{int(pid)}" if pid is not None else "arena_blind_sessions"

    def _blind_session_ids(self) -> set[int]:
        raw = self._db.get_setting(self._blind_setting_key(), "").strip()
        out: set[int] = set()
        for tok in raw.split(","):
            tok = tok.strip()
            if tok.isascii() and tok.isdigit():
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
        self._db.set_setting(self._blind_setting_key(), ",".join(str(x) for x in sorted(ids)))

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
        self._clear_round_undo_stack()
        self._clear_editing_session_meta()
        self._pending_round_mode = ""
        self._auto_enabled_ties = False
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
            since_iso="" if self._editing_session_id is not None else today_prefix,
        )
        peer_labels = [(i, self._current_items[i].spot_label) for i in range(gs)]
        for idx, card in enumerate(self._slot_cards):
            if idx < gs:
                it = self._current_items[idx]
                p = by_id.get(it.perfume_id)
                st = self._stats_by_id.get(it.perfume_id)
                card.setVisible(True)
                card.set_peer_slot_labels(peer_labels)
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
        if hasattr(self, "_btn_shuffle_slots"):
            self._btn_shuffle_slots.setEnabled(has_items)
        self._btn_clear_places.setEnabled(has_items)
        self._update_places_progress()

    def _update_round_undo_button(self) -> None:
        btn = getattr(self, "_btn_round_undo", None)
        if btn is None:
            return
        depth = len(getattr(self, "_round_undo_stack", []))
        btn.setEnabled(depth > 0)
        btn.setText(f"↩ Cofnij ({depth})" if depth > 1 else "↩ Cofnij")

    def _on_round_undo_shortcut(self) -> None:
        from PySide6.QtWidgets import QAbstractSpinBox, QApplication  # noqa: PLC0415

        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox)):
            return
        self._undo_last_round_change()

    def _push_round_undo(self) -> None:
        stack: list[dict[str, object]] = getattr(self, "_round_undo_stack", [])
        snap = self._capture_round_undo()
        stack.append(snap)
        if len(stack) > 20:
            del stack[:-20]
        self._round_undo_stack = stack
        self._last_round_undo = snap
        self._update_round_undo_button()

    def _clear_round_undo_stack(self) -> None:
        self._round_undo_stack = []
        self._last_round_undo = None
        self._update_round_undo_button()

    def _capture_round_undo(self) -> dict[str, object]:
        import copy  # noqa: PLC0415

        return {
            "items": [copy.copy(it) for it in self._current_items],
            "pinned": [card.is_pinned() for card in self._slot_cards],
            "group_size": len(self._current_items),
            "editing_session_id": self._editing_session_id,
            "editing_session_mode": self._editing_session_mode,
            "editing_session_filter_label": self._editing_session_filter_label,
            "editing_session_completed_at": self._editing_session_completed_at,
            "session_note": self._session_note_edit.toPlainText(),
            "allow_ties": self._chk_allow_ties.isChecked(),
            "auto_enabled_ties": self._auto_enabled_ties,
        }

    def _undo_last_round_change(self) -> None:
        stack: list[dict[str, object]] = getattr(self, "_round_undo_stack", [])
        snap: dict[str, object] | None = stack.pop() if stack else None
        if snap is None:
            legacy = getattr(self, "_last_round_undo", None)
            if isinstance(legacy, dict):
                snap = legacy
        self._last_round_undo = stack[-1] if stack else None
        self._update_round_undo_button()
        if not isinstance(snap, dict):
            return
        items = list(snap.get("items") or [])  # type: ignore[arg-type]
        if not items:
            return
        self._current_items = items
        self._editing_session_id = snap.get("editing_session_id")  # type: ignore[assignment]
        self._editing_session_mode = str(snap.get("editing_session_mode") or "")
        self._editing_session_filter_label = str(snap.get("editing_session_filter_label") or "")
        self._editing_session_completed_at = str(snap.get("editing_session_completed_at") or "")
        self._session_note_edit.setPlainText(str(snap.get("session_note") or ""))
        self._session_note_edit.moveCursor(QTextCursor.MoveOperation.End)
        if "allow_ties" in snap:
            self._chk_allow_ties.blockSignals(True)
            try:
                self._chk_allow_ties.setChecked(bool(snap.get("allow_ties")))
            finally:
                self._chk_allow_ties.blockSignals(False)
        if "auto_enabled_ties" in snap:
            self._auto_enabled_ties = bool(snap.get("auto_enabled_ties"))
        new_gs = len(items)
        idx_gs = self._group_size_combo.findData(new_gs)
        if idx_gs >= 0:
            self._group_size_combo.blockSignals(True)
            try:
                self._group_size_combo.setCurrentIndex(idx_gs)
            finally:
                self._group_size_combo.blockSignals(False)
        self._last_group_size = new_gs
        self._render_current_cards()
        pinned = list(snap.get("pinned") or [])  # type: ignore[arg-type]
        for idx, is_pin in enumerate(pinned):
            if idx < len(self._slot_cards):
                self._slot_cards[idx].set_pinned(bool(is_pin))
        self.toastRequested.emit("↩ Przywrócono poprzedni układ rundy")

    def _swap_slots(self, slot_a: int, slot_b: int) -> None:
        if slot_a == slot_b:
            return
        if not (0 <= slot_a < len(self._current_items) and 0 <= slot_b < len(self._current_items)):
            return
        self._sync_notes_from_cards()
        self._push_round_undo()
        it_a = self._current_items[slot_a]
        it_b = self._current_items[slot_b]
        spot_a, spot_b = it_a.spot_label, it_b.spot_label
        self._current_items[slot_a], self._current_items[slot_b] = it_b, it_a
        self._current_items[slot_a].slot_index = slot_a
        self._current_items[slot_a].spot_label = spot_a
        self._current_items[slot_b].slot_index = slot_b
        self._current_items[slot_b].spot_label = spot_b
        pin_a = self._slot_cards[slot_a].is_pinned()
        pin_b = self._slot_cards[slot_b].is_pinned()
        self._render_current_cards()
        self._slot_cards[slot_a].set_pinned(pin_b)
        self._slot_cards[slot_b].set_pinned(pin_a)
        code_a = _SLOT_CODES[slot_a] if slot_a < len(_SLOT_CODES) else str(slot_a + 1)
        code_b = _SLOT_CODES[slot_b] if slot_b < len(_SLOT_CODES) else str(slot_b + 1)
        self._emit_toast_with_undo(f"⇄ Zamieniono [{code_a}] ↔ [{code_b}]", self._undo_last_round_change)

    def _shuffle_current_slots(self) -> None:
        import random  # noqa: PLC0415

        if len(self._current_items) < 2:
            return
        self._sync_notes_from_cards()
        self._push_round_undo()
        pins_before = [card.is_pinned() for card in self._slot_cards[: len(self._current_items)]]
        spots = [it.spot_label for it in self._current_items]
        order = list(range(len(self._current_items)))
        random.shuffle(order)
        if order == list(range(len(self._current_items))):
            order.append(order.pop(0))
        shuffled = [self._current_items[i] for i in order]
        for idx, it in enumerate(shuffled):
            it.slot_index = idx
            it.spot_label = spots[idx]
        self._current_items = shuffled
        self._render_current_cards()
        for idx, orig_idx in enumerate(order):
            if idx < len(self._slot_cards) and orig_idx < len(pins_before):
                self._slot_cards[idx].set_pinned(bool(pins_before[orig_idx]))
        self._emit_toast_with_undo("🔀 Przelosowano kolejność slotów A–D", self._undo_last_round_change)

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
            swapped_one = False
            for idx, it in enumerate(self._current_items):
                if idx != slot_index and it.rank_place == place:
                    replacement = cur_place if not swapped_one else None
                    swapped_one = True
                    it.rank_place = replacement
                    self._slot_cards[idx].set_place(replacement)

        self._current_items[slot_index].rank_place = place
        self._slot_cards[slot_index].set_place(place)
        self._update_places_progress()

    def _apply_winner_only_places(self) -> None:
        winners = [idx for idx, it in enumerate(self._current_items) if it.rank_place == 1]
        if not winners:
            self.toastRequested.emit("Najpierw kliknij 🥇 1. na karcie zwycięzcy")
            return
        non_winners = [idx for idx in range(len(self._current_items)) if idx not in winners]
        if not non_winners:
            return
        self._sync_notes_from_cards()
        self._push_round_undo()
        if len(non_winners) >= 2 and not self._chk_allow_ties.isChecked():
            self._chk_allow_ties.setChecked(True)
            self._auto_enabled_ties = True
        for idx in non_winners:
            self._current_items[idx].rank_place = 2
            self._slot_cards[idx].set_place(2)
        self._update_places_progress()
        self._emit_toast_with_undo("⚡ Ustawiono tylko 1. miejsce (reszta remis 2.)", self._undo_last_round_change)

    def _clear_all_places(self) -> None:
        if not any(it.rank_place is not None for it in self._current_items):
            return
        self._sync_notes_from_cards()
        self._push_round_undo()
        for idx, it in enumerate(self._current_items):
            it.rank_place = None
            self._slot_cards[idx].set_place(None)
        self._update_places_progress()
        self._emit_toast_with_undo("Wyczyszczono miejsca podium", self._undo_last_round_change)

    def _confirm_overwrite_slot_work(self, slot_index: int) -> bool:
        it = self._current_items[slot_index]
        has_note = bool((it.note or "").strip())
        if it.rank_place is None and not has_note:
            return True
        code = _SLOT_CODES[slot_index] if slot_index < len(_SLOT_CODES) else str(slot_index + 1)
        reply = show_plain_message(
            self,
            "Zastąpić kartę w teście?",
            f"Karta [{code}] ma już przyznane miejsce lub wpisane notatki.\n"
            "Zmiana zapachu wyczyści je dla tego slotu. Kontynuować?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _on_card_reroll(self, slot_index: int, *, skip_confirm: bool = False) -> None:
        if not (0 <= slot_index < len(self._current_items)):
            return
        self._sync_notes_from_cards()
        if not skip_confirm and not self._confirm_overwrite_slot_work(slot_index):
            return
        old_id = self._current_items[slot_index].perfume_id
        other_ids = [it.perfume_id for idx, it in enumerate(self._current_items) if idx != slot_index]
        strategy = str(self._strategy_combo.currentData() or "optimal")
        spot_preset = str(self._spot_combo.currentData() or "skin")
        cooldown = self._cooldown_combo.currentData()
        reroll_avoid: dict[int, set[int]] = getattr(self, "_slot_reroll_avoid", {})
        avoid_set = set(reroll_avoid.get(slot_index, set())) | {old_id}
        suggested = suggest_test_group(
            self._pool_perfumes(),
            self._stats_by_id,
            self._sessions,
            group_size=len(self._current_items),
            strategy=strategy,
            pinned_ids=other_ids,
            excluded_ids=self._excluded_ids | {old_id},
            avoid_ids=avoid_set,
            cooldown_sessions=cooldown if isinstance(cooldown, int) else None,
            match_vibe=self._chk_match_vibe.isChecked(),
            spot_preset=spot_preset,
        )
        new_items = [it for it in suggested if it.perfume_id not in other_ids]
        if not new_items:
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
            reroll_avoid.pop(slot_index, None)
            new_items = [it for it in suggested if it.perfume_id not in other_ids]
        if not new_items:
            self.toastRequested.emit("Brak innego wolnego zapachu w tej puli")
            return
        self._push_round_undo()
        avoid_set.add(new_items[0].perfume_id)
        reroll_avoid[slot_index] = avoid_set
        self._slot_reroll_avoid = reroll_avoid
        self._current_items[slot_index].perfume_id = new_items[0].perfume_id
        self._current_items[slot_index].selection_reason = new_items[0].selection_reason
        self._current_items[slot_index].rank_place = None
        self._current_items[slot_index].note = ""
        if slot_index < len(self._slot_cards):
            self._slot_cards[slot_index].set_pinned(False)
        self._render_current_cards()
        code = _SLOT_CODES[slot_index] if slot_index < len(_SLOT_CODES) else str(slot_index + 1)
        self._emit_toast_with_undo(f"🎲 Wymieniono kartę [{code}]", self._undo_last_round_change)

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
            blind_mode=self._chk_blind.isChecked(),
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
            flagged_excluded_ids=self._excluded_ids,
            extra_candidates=list(self._all_perfumes_map().values()),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.selected_perfume_id is None:
            return
        used_spots = {it.spot_label for it in self._current_items if it.spot_label}
        preset_spots = default_spot_labels(4, preset=str(self._spot_combo.currentData() or "skin"))
        spot = next((s for s in preset_spots if s not in used_spots), f"Slot {len(self._current_items) + 1}")
        self._push_round_undo()
        self._current_items.append(
            RankingSessionItem(
                perfume_id=dlg.selected_perfume_id,
                slot_index=len(self._current_items),
                spot_label=spot,
                rank_place=None,
                note="",
            )
        )
        new_gs = len(self._current_items)
        idx_gs = self._group_size_combo.findData(new_gs)
        if idx_gs >= 0:
            self._group_size_combo.blockSignals(True)
            try:
                self._group_size_combo.setCurrentIndex(idx_gs)
            finally:
                self._group_size_combo.blockSignals(False)
        self._last_group_size = new_gs
        self._render_current_cards()
        self._session_status_lbl.setText(
            f"➕ Dodano perfum ({len(self._current_items)}/4). Dotychczasowe miejsca zachowane — przyznaj miejsce nowemu."
        )
        self._emit_toast_with_undo(f"➕ Dodano slot ({len(self._current_items)}/4)", self._undo_last_round_change)

    def _on_card_manual_pick(self, slot_index: int) -> None:
        if not (0 <= slot_index < len(self._current_items)):
            return
        self._sync_notes_from_cards()
        if not self._confirm_overwrite_slot_work(slot_index):
            return
        other_ids = {it.perfume_id for idx, it in enumerate(self._current_items) if idx != slot_index}
        dlg = _PickPerfumeDialog(
            self._pool_perfumes(),
            self._stats_by_id,
            exclude_ids=other_ids,
            flagged_excluded_ids=self._excluded_ids,
            extra_candidates=list(self._all_perfumes_map().values()),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_perfume_id is not None:
            self._push_round_undo()
            self._current_items[slot_index].perfume_id = dlg.selected_perfume_id
            self._current_items[slot_index].selection_reason = "📌 Wybrany ręcznie"
            self._current_items[slot_index].rank_place = None
            self._current_items[slot_index].note = ""
            if slot_index < len(self._slot_cards):
                self._slot_cards[slot_index].set_pinned(False)
            self._render_current_cards()
            code = _SLOT_CODES[slot_index] if slot_index < len(_SLOT_CODES) else str(slot_index + 1)
            self._emit_toast_with_undo(f"🔍 Podmieniono kartę [{code}]", self._undo_last_round_change)

    def _sync_notes_from_cards(self) -> None:
        for idx, it in enumerate(self._current_items):
            if idx < len(self._slot_cards):
                it.note = self._slot_cards[idx].note_text()
                it.slot_index = idx

    def _save_as_active_session(self) -> None:
        if len(self._current_items) < 2:
            return
        prev_sess = next((s for s in self._sessions if s.id == self._editing_session_id), None)
        if prev_sess is not None and prev_sess.status == "completed":
            ans = show_plain_message(
                self,
                "Cofnięcie zakończonej sesji",
                "Ta sesja była już zakończona i wliczona do rankingu.\nCzy na pewno chcesz cofnąć ją do statusu „test w toku”?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._sync_notes_from_cards()
        eff_mode = (
            self._editing_session_mode
            or self._pending_round_mode
            or str(self._strategy_combo.currentData() or "optimal")
        )
        eff_filter = self._editing_session_filter_label or self._current_filter_label()
        sess = RankingSession(
            id=self._editing_session_id,
            status="active",
            group_size=len(self._current_items),
            mode=eff_mode,
            filter_label=eff_filter,
            notes=self._session_note_edit.toPlainText().strip(),
            items=list(self._current_items),
        )
        was_new = self._editing_session_id is None
        try:
            saved = (
                self._db.update_ranking_session(sess)
                if self._editing_session_id is not None
                else self._db.create_ranking_session(sess)
            )
        except ValueError as exc:
            show_plain_message(
                self,
                "Nie można zapisać testu",
                str(exc),
                icon=QMessageBox.Icon.Warning,
            )
            return
        if self._chk_log_start.isChecked() and not self._chk_blind.isChecked() and saved.id is not None:
            now_local = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%dT%H:%M:%S")
            added_any_start = False
            for it in self._current_items:
                has_start_for_pid = (
                    not was_new
                    and any(
                        n.entry_type == "start"
                        for n in self._db.list_perfume_notes(it.perfume_id, session_id=saved.id)
                    )
                )
                if not has_start_for_pid:
                    spot_txt = f" ({it.spot_label})" if it.spot_label else ""
                    self._db.add_perfume_note(
                        it.perfume_id,
                        f"Start testu w Arenie{spot_txt}",
                        entry_type="start",
                        created_at=now_local,
                        session_id=saved.id,
                    )
                    added_any_start = True
            if added_any_start:
                self.notesChanged.emit()
        self._set_session_blind_flag(saved.id, self._chk_blind.isChecked())
        self._editing_session_id = saved.id
        self._editing_session_mode = saved.mode
        self._editing_session_filter_label = saved.filter_label
        self._editing_session_completed_at = saved.completed_at
        self._pending_round_mode = ""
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
        missing = [
            f"[{_SLOT_CODES[idx] if idx < len(_SLOT_CODES) else idx + 1}]"
            for idx, it in enumerate(self._current_items)
            if it.rank_place is None
        ]
        if missing:
            show_plain_message(
                self,
                "Niepełny wynik testu",
                f"Przyznaj miejsce brakującym zapachom ({', '.join(missing)}) "
                "albo użyj przycisku „⚡ Tylko 1. miejsce”.",
                icon=QMessageBox.Icon.Warning,
            )
            return

        was_blind = self._chk_blind.isChecked()
        blind_reveal_items = [
            (idx, it.perfume_id, it.rank_place, it.spot_label) for idx, it in enumerate(self._current_items)
        ]
        before_scores = {it.perfume_id: self._stats_by_id.get(it.perfume_id) for it in self._current_items}
        eff_mode = (
            self._editing_session_mode
            or self._pending_round_mode
            or str(self._strategy_combo.currentData() or "optimal")
        )
        eff_filter = self._editing_session_filter_label or self._current_filter_label()
        sess = RankingSession(
            id=self._editing_session_id,
            status="completed",
            group_size=len(self._current_items),
            mode=eff_mode,
            filter_label=eff_filter,
            notes=self._session_note_edit.toPlainText().strip(),
            completed_at=self._editing_session_completed_at,
            items=list(self._current_items),
        )
        prev_sess = next((s for s in self._sessions if s.id == self._editing_session_id), None)
        was_completed_before = prev_sess is not None and prev_sess.status == "completed"
        try:
            if self._editing_session_id is not None:
                saved_sess = self._db.update_ranking_session(sess)
            else:
                saved_sess = self._db.create_ranking_session(sess)
        except ValueError as exc:
            show_plain_message(
                self,
                "Nie można zapisać sesji",
                str(exc),
                icon=QMessageBox.Icon.Warning,
            )
            return
        # Wyłącz ślepy test dopiero po pomyślnym zapisie do bazy
        if was_blind:
            self._chk_blind.setChecked(False)
        self._set_session_blind_flag(saved_sess.id, False)

        now_local = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%dT%H:%M:%S")
        notes_changed = False
        if self._chk_sync_card_notes.isChecked() and saved_sess.id is not None:
            current_pids = {int(it.perfume_id) for it in self._current_items}
            existing_arena_notes: dict[int, list] = {}
            if was_completed_before and hasattr(self._db, "_conn"):
                prof_id = getattr(self._db, "active_profile_id", None)
                rows = (
                    self._db._conn.execute(
                        "SELECT id, perfume_id, entry_type, content FROM perfume_notes WHERE session_id = ? AND profile_id = ?",
                        (int(saved_sess.id), int(prof_id)),
                    ).fetchall()
                    if prof_id is not None
                    else self._db._conn.execute(
                        "SELECT id, perfume_id, entry_type, content FROM perfume_notes WHERE session_id = ?",
                        (int(saved_sess.id),),
                    ).fetchall()
                )
                for r in rows:
                    if str(r["entry_type"]) == "note" and str(r["content"]).startswith("Arena"):
                        r_pid = int(r["perfume_id"])
                        if r_pid not in current_pids:
                            self._db.delete_perfume_note(int(r["id"]))
                            notes_changed = True
                        else:
                            existing_arena_notes.setdefault(r_pid, []).append(int(r["id"]))
            for it in self._current_items:
                txt = (it.note or "").strip()
                place_txt = f" [#{it.rank_place}]" if it.rank_place is not None else ""
                spot_txt = f" ({it.spot_label})" if it.spot_label else ""
                new_body = f"Arena{place_txt}{spot_txt}: {txt}" if txt else ""
                old_ids = existing_arena_notes.get(int(it.perfume_id), [])
                if old_ids:
                    if new_body:
                        self._db.update_perfume_note(old_ids[0], new_body)
                        notes_changed = True
                    else:
                        self._db.delete_perfume_note(old_ids[0])
                        notes_changed = True
                elif new_body:
                    self._db.add_perfume_note(
                        it.perfume_id,
                        new_body,
                        entry_type="note",
                        created_at=now_local,
                        session_id=saved_sess.id,
                    )
                    notes_changed = True
        if notes_changed:
            self.notesChanged.emit()

        self._clear_round_undo_stack()
        self._clear_editing_session_meta()
        self._pending_round_mode = ""
        if self._auto_enabled_ties:
            self._chk_allow_ties.setChecked(False)
            self._auto_enabled_ties = False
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
        summary_txt = " · ".join(summary_parts)
        saved_sid = int(saved_sess.id) if saved_sess.id is not None else None
        self._clear_round_undo_stack()
        toast_msg = f"✓ Zapisano wynik: {summary_txt}" if summary_txt else "✓ Zapisano wynik"
        if saved_sid is not None and getattr(self, "_toast_action_enabled", False):
            self.toastActionRequested.emit(
                toast_msg,
                "↩ Popraw wynik",
                lambda sid=saved_sid: self._load_session_into_arena(sid, force_skip_confirm=True),
            )
        else:
            self.toastRequested.emit(toast_msg)
        if was_blind and blind_reveal_items:
            reveal_lines: list[str] = []
            for idx, pid, rpl, spot in sorted(
                blind_reveal_items, key=lambda t: (t[2] is None, t[2] or 99, t[0])
            ):
                code = _SLOT_CODES[idx] if idx < len(_SLOT_CODES) else str(idx + 1)
                p = by_id.get(pid)
                old_st = before_scores.get(pid)
                new_st = self._stats_by_id.get(pid)
                title = p.display_title if p else f"#{pid}"
                delta_txt = ""
                if new_st is not None:
                    old_pts = old_st.display_score if (old_st and old_st.sessions_count > 0) else 1500
                    diff = new_st.display_score - old_pts
                    sign = "+" if diff >= 0 else ""
                    delta_txt = f" ({sign}{diff} pkt → #{new_st.rank_index})"
                spot_info = f" · {spot}" if spot else ""
                reveal_lines.append(f"#{rpl}  [{code}]{spot_info}  →  {title}{delta_txt}")
            reveal_text = "\n".join(reveal_lines)
            self._session_status_lbl.setText("🙈 Ujawniono Ślepy Test: " + " · ".join(reveal_lines))
            if self.isVisible():
                show_plain_message(
                    self,
                    "🙈 Wynik Ślepego Testu — ujawnienie",
                    reveal_text,
                    icon=QMessageBox.Icon.Information,
                )

    def _load_selected_active_session(self) -> None:
        sid = self._active_sessions_combo.currentData()
        if not isinstance(sid, int):
            return
        self._load_session_into_arena(sid)

    def _load_session_into_arena(self, session_id: int, *, force_skip_confirm: bool = False) -> None:
        if not force_skip_confirm and not self._confirm_discard_round_work():
            return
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
        self._clear_round_undo_stack()
        self._editing_session_id = target.id
        self._editing_session_mode = target.mode
        self._editing_session_filter_label = target.filter_label
        self._editing_session_completed_at = target.completed_at
        self._pending_round_mode = ""
        self._auto_enabled_ties = False
        self._clear_slot_pins()
        self._current_items = valid_items
        gs_idx = self._group_size_combo.findData(len(valid_items))
        if gs_idx >= 0:
            self._group_size_combo.blockSignals(True)
            self._group_size_combo.setCurrentIndex(gs_idx)
            self._group_size_combo.blockSignals(False)
            self._last_group_size = len(valid_items)
        self._session_note_edit.setPlainText(target.notes)
        self._session_note_edit.moveCursor(QTextCursor.MoveOperation.End)
        places = [it.rank_place for it in valid_items if it.rank_place is not None]
        self._chk_allow_ties.setChecked(len(places) != len(set(places)))
        if target.status == "active" and target.id is not None:
            self._chk_blind.setChecked(int(target.id) in self._blind_session_ids())
        else:
            self._chk_blind.setChecked(False)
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
        self.comparePerfumesRequested.emit(perfumes)

    def _reset_spot_labels_to_preset(self) -> None:
        if not self._current_items:
            return
        preset = str(self._spot_combo.currentData() or "skin")
        spots = default_spot_labels(len(self._current_items), preset=preset)
        if all(
            idx < len(spots) and it.spot_label == spots[idx]
            for idx, it in enumerate(self._current_items)
        ):
            return
        self._push_round_undo()
        for idx, it in enumerate(self._current_items):
            if idx < len(spots):
                it.spot_label = spots[idx]
                if idx < len(self._slot_cards):
                    self._slot_cards[idx].set_spot_label(spots[idx])
        self.toastRequested.emit("↺ Przywrócono domyślne etykiety stref")

    def _on_spot_preset_changed(self) -> None:
        preset = str(self._spot_combo.currentData() or "skin")
        prev_preset = str(getattr(self, "_last_spot_preset", "skin") or "skin")
        if self._current_items:
            all_known = set(default_spot_labels(4, preset="skin")) | set(default_spot_labels(4, preset="blotter"))
            has_custom = any(it.spot_label and it.spot_label not in all_known for it in self._current_items)
            if has_custom:
                reply = show_plain_message(
                    self,
                    "Nadpisać etykiety stref?",
                    "Zmieniono ręcznie etykiety stref na kartach. Zastąpić je nowym presetem?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    prev_idx = self._spot_combo.findData(prev_preset)
                    if prev_idx >= 0:
                        self._spot_combo.blockSignals(True)
                        self._spot_combo.setCurrentIndex(prev_idx)
                        self._spot_combo.blockSignals(False)
                    return
            self._push_round_undo()
            spots = default_spot_labels(len(self._current_items), preset=preset)
            for idx, it in enumerate(self._current_items):
                if idx < len(spots):
                    it.spot_label = spots[idx]
                    if idx < len(self._slot_cards):
                        self._slot_cards[idx].set_spot_label(spots[idx])
        self._last_spot_preset = preset
        self._save_arena_prefs()

    def _on_remove_slot(self, slot_index: int) -> None:
        if len(self._current_items) <= 2 or not (0 <= slot_index < len(self._current_items)):
            return
        if not self._confirm_overwrite_slot_work(slot_index):
            return
        self._sync_notes_from_cards()
        self._push_round_undo()
        self._current_items.pop(slot_index)
        new_gs = len(self._current_items)
        cleared_places = 0
        for idx, it in enumerate(self._current_items):
            it.slot_index = idx
            if it.rank_place is not None and it.rank_place > new_gs:
                it.rank_place = None
                cleared_places += 1
        idx_gs = self._group_size_combo.findData(new_gs)
        if idx_gs >= 0:
            self._group_size_combo.blockSignals(True)
            try:
                self._group_size_combo.setCurrentIndex(idx_gs)
            finally:
                self._group_size_combo.blockSignals(False)
        self._last_group_size = new_gs
        self._render_current_cards()
        extra = f" (wyczyszczono miejsce > {new_gs})" if cleared_places else ""
        self._session_status_lbl.setText(f"Usunięto slot — pozostało {new_gs} zapachy w grupie.{extra}")
        self._emit_toast_with_undo(f"Usunięto slot — pozostało {new_gs}", self._undo_last_round_change)

    def _delete_selected_active_session(self) -> None:
        sid = self._active_sessions_combo.currentData()
        if not isinstance(sid, int):
            return
        reply = show_plain_message(
            self,
            "Usuń test w toku",
            "Czy na pewno usunąć ten oczekujący test w toku?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        prev_sess = next((s for s in self._sessions if s.id == sid), None)
        blind_ids = self._blind_session_ids()
        if prev_sess is not None:
            prev_sess._was_blind_tmp = sid in blind_ids  # type: ignore[attr-defined]
            note_rows = self._db._conn.execute(
                "SELECT id FROM perfume_notes WHERE session_id = ?", (int(sid),)
            ).fetchall()
            prev_sess._linked_note_ids_tmp = [int(r["id"]) for r in note_rows]  # type: ignore[attr-defined]
        if self._editing_session_id == sid:
            self._clear_round_undo_stack()
            self._clear_editing_session_meta()
            self._clear_slot_pins()
            self._current_items = []
            self._session_note_edit.clear()
        self._set_session_blind_flag(sid, False)
        self._db.delete_ranking_session(sid)
        if prev_sess is not None:
            self._deleted_history_stack.append([prev_sess])
            self._last_deleted_sessions = [prev_sess]
            self._update_hist_undo_button()
        self.refresh()
        self._emit_toast_with_undo("🗑 Usunięto test w toku", self._undo_last_history_delete)

    def _open_tournament_dialog(self) -> None:
        from src.ui.tournament_dialog import TournamentDialog  # noqa: PLC0415

        pool = [p for p in self._pool_perfumes() if p.id is not None and int(p.id) not in self._excluded_ids]
        all_perfumes = list(self._all_perfumes_map().values())
        stats_by_id = dict(self._stats_by_id)
        dlg = TournamentDialog(
            self._db,
            pool,
            all_perfumes=all_perfumes,
            arena_stats_by_id=stats_by_id,
            on_compare_pair=lambda p1, p2: self.comparePerfumesRequested.emit([p1, p2]),
            palette=self._palette,
            parent=self,
        )
        dlg.exec()
        if dlg.arena_sessions_created:
            self.refresh()

    def _open_session_plan_dialog(self) -> None:
        gs = int(self._group_size_combo.currentData() or 4)
        strategy = str(self._strategy_combo.currentData() or "optimal")
        spot_preset = str(self._spot_combo.currentData() or "skin")
        cooldown = self._cooldown_combo.currentData()

        def build_plan(count: int) -> list[list[RankingSessionItem]]:
            return suggest_session_plan(
                self._pool_perfumes(),
                self._stats_by_id,
                self._sessions,
                num_sessions=count,
                group_size=gs,
                strategy=strategy,
                excluded_ids=self._excluded_ids,
                cooldown_sessions=cooldown if isinstance(cooldown, int) else None,
                match_vibe=self._chk_match_vibe.isChecked(),
                spot_preset=spot_preset,
            )

        plan = build_plan(5)
        if not plan:
            self.toastRequested.emit("Zbyt mało perfum w puli, aby wygenerować plan")
            return
        dlg = _SessionPlanDialog(plan, self._all_perfumes_map(), generate_cb=build_plan, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if dlg.load_first_round and dlg.selected_rounds:
            first_round = dlg.selected_rounds[0]
            if not self._confirm_discard_round_work():
                return
            self._clear_round_undo_stack()
            self._clear_editing_session_meta()
            self._pending_round_mode = strategy
            self._auto_enabled_ties = False
            self._clear_slot_pins()
            self._current_items = [
                RankingSessionItem(
                    perfume_id=it.perfume_id,
                    slot_index=idx,
                    spot_label=it.spot_label,
                    selection_reason=it.selection_reason,
                )
                for idx, it in enumerate(first_round)
            ]
            self._session_note_edit.clear()
            new_gs = len(first_round)
            idx_gs = self._group_size_combo.findData(new_gs)
            if idx_gs >= 0:
                self._group_size_combo.blockSignals(True)
                try:
                    self._group_size_combo.setCurrentIndex(idx_gs)
                finally:
                    self._group_size_combo.blockSignals(False)
            self._last_group_size = new_gs
            self._render_current_cards()
            self._session_status_lbl.setText(f"📅 Wczytano rundę #1 z planu ({new_gs} zapachy).")
            self._subtabs.setCurrentIndex(0)
            return
        if dlg.save_as_active and dlg.selected_rounds:
            flt_lbl = self._current_filter_label()
            keep_blind = self._chk_blind.isChecked()
            rounds_to_save = list(dlg.selected_rounds)
            if dlg.load_first_round and rounds_to_save:
                first_round = rounds_to_save.pop(0)
                if not self._confirm_discard_round_work():
                    return
                self._clear_round_undo_stack()
                self._clear_editing_session_meta()
                self._pending_round_mode = strategy
                self._auto_enabled_ties = False
                self._clear_slot_pins()
                self._current_items = [
                    RankingSessionItem(
                        perfume_id=it.perfume_id,
                        slot_index=idx,
                        spot_label=it.spot_label,
                        selection_reason=it.selection_reason,
                    )
                    for idx, it in enumerate(first_round)
                ]
                self._session_note_edit.setPlainText(f"[Plan R1/{len(dlg.selected_rounds)}]")
                new_gs = len(first_round)
                idx_gs = self._group_size_combo.findData(new_gs)
                if idx_gs >= 0:
                    self._group_size_combo.blockSignals(True)
                    try:
                        self._group_size_combo.setCurrentIndex(idx_gs)
                    finally:
                        self._group_size_combo.blockSignals(False)
                self._last_group_size = new_gs
                self._render_current_cards()
                start_idx = 2
            else:
                start_idx = 1
            total_plan = len(dlg.selected_rounds)
            # Zapisuj od końca, aby w combo (DESC) runda R1/R2 była na górze przed kolejnymi
            for offset, items in reversed(list(enumerate(rounds_to_save))):
                round_no = start_idx + offset
                created_s = self._db.create_ranking_session(
                    RankingSession(
                        status="active",
                        group_size=len(items),
                        mode=strategy,
                        filter_label=flt_lbl,
                        notes=f"[Plan R{round_no}/{total_plan}]",
                        items=items,
                    )
                )
                if keep_blind:
                    self._set_session_blind_flag(created_s.id, True)
            self.refresh()
            if dlg.load_first_round:
                self._session_status_lbl.setText(f"📅 Wczytano R1/{total_plan} i zapisano {len(rounds_to_save)} pozostałych jako testy w toku.")
                self._subtabs.setCurrentIndex(0)
                self.toastRequested.emit(f"📅 Wczytano R1/{total_plan} · zapisano pozostałe ({len(rounds_to_save)})")
            else:
                self.toastRequested.emit(f"📅 Zapisano {len(rounds_to_save)} rund jako testy w toku")

