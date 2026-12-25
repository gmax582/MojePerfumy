"""Widżet dziennika notatek z datą, godziną i osią czasu projekcji dla pojedynczego perfuma."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QDateTime, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.models import (
    NOTE_ENTRY_TYPE_LABELS,
    NOTE_ENTRY_TYPES,
    PerfumeNoteEntry,
    compute_note_timelines,
    parse_note_timestamp,
)
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets.colors import (
    build_reminder_menu,
    clear_layout_widgets,
    install_no_wheel_without_focus,
    set_plain_text_format,
    show_plain_message,
)
from src.ui.widgets.flow_layout import FlowLayout

if TYPE_CHECKING:
    from src.database import PerfumeDatabase


def _format_display_timestamp(iso_str: str) -> str:
    dt = parse_note_timestamp(iso_str)
    if dt is None:
        return (iso_str or "")[:16].replace("T", " ")
    return dt.strftime("%d.%m.%Y %H:%M")


def _build_latest_session_summary(timeline: list[tuple[PerfumeNoteEntry, str]]) -> str:
    """Tworzy krótkie podsumowanie najnowszego dnia testowego (np. 'Ostatni test (13.12): 6h 15m · 4 wpisy')."""
    if not timeline:
        return ""
    latest_dt = parse_note_timestamp(timeline[0][0].created_at)
    if latest_dt is None:
        return f"Łącznie wpisów: {len(timeline)}"
    latest_day = latest_dt.strftime("%Y-%m-%d")
    same_day = [
        (entry, elapsed)
        for entry, elapsed in timeline
        if (dt := parse_note_timestamp(entry.created_at)) is not None and dt.strftime("%Y-%m-%d") == latest_day
    ]
    day_label = latest_dt.strftime("%d.%m")
    # Znajdź największy wyliczony czas od aplikacji w tym dniu
    import re as _re  # noqa: PLC0415

    best_minutes = -1
    max_elapsed = ""
    for _, elapsed in same_day:
        if elapsed and elapsed != "+0h 00m":
            m_dur = _re.search(r"(\d+)\s*h\s*(\d+)\s*m", elapsed)
            mins = (int(m_dur.group(1)) * 60 + int(m_dur.group(2))) if m_dur else 0
            if mins > best_minutes:
                best_minutes = mins
                max_elapsed = elapsed.lstrip("+")
    from src.text_utils import pl_plural  # noqa: PLC0415

    cnt_lbl = f"{len(same_day)} {pl_plural(len(same_day), 'wpis', 'wpisy', 'wpisów')}"
    if max_elapsed:
        return f"Ostatni test ({day_label}): {max_elapsed} od aplikacji · {cnt_lbl} (łącznie {len(timeline)})"
    return f"Ostatni dzień ({day_label}): {cnt_lbl} (łącznie {len(timeline)})"


class _MultiLineNoteEdit(QPlainTextEdit):
    """Wieloliniowe pole notatki: Enter dodaje nową linię, Ctrl+Enter zatwierdza wpis."""

    submitRequested = Signal()

    def setText(self, text: str) -> None:
        self.setPlainText(text)

    def text(self) -> str:
        return self.toPlainText()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self.submitRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class EditNoteEntryDialog(QDialog):
    """Prosty dialog edycji pojedynczego wpisu dziennika (wieloliniowa treść, faza, data i godzina)."""

    def __init__(
        self,
        entry: PerfumeNoteEntry,
        *,
        perfume_candidates: list[tuple[int, str]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edytuj wpis z dziennika")
        self.resize(490, 310)
        self.edited_type = entry.entry_type
        self.edited_content = entry.content
        self.edited_created_at = entry.created_at
        self.edited_perfume_id: int = int(entry.perfume_id)
        self.perfume_changed: bool = False
        self.clear_session_link: bool = False
        self._orig_perfume_id: int = int(entry.perfume_id)
        self._orig_session_id: int | None = entry.session_id

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self._perf_combo: QComboBox | None = None
        if perfume_candidates:
            perf_row = QHBoxLayout()
            perf_row.setSpacing(8)
            p_lbl = QLabel("Zapach:")
            p_lbl.setProperty("muted", True)
            self._perf_combo = QComboBox()
            self._perf_combo.setEditable(True)
            self._perf_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            seen_pids: set[int] = set()
            for pid, ptitle in perfume_candidates:
                if pid not in seen_pids:
                    seen_pids.add(int(pid))
                    self._perf_combo.addItem(ptitle, int(pid))
            if self._orig_perfume_id not in seen_pids:
                self._perf_combo.addItem(f"[#{self._orig_perfume_id}]", self._orig_perfume_id)
            p_idx = self._perf_combo.findData(self._orig_perfume_id)
            if p_idx >= 0:
                self._perf_combo.setCurrentIndex(p_idx)
            install_no_wheel_without_focus(self._perf_combo)
            perf_row.addWidget(p_lbl)
            perf_row.addWidget(self._perf_combo, 1)
            root.addLayout(perf_row)
            if self._orig_session_id is not None:
                self._arena_move_hint = set_plain_text_format(
                    QLabel("ℹ Zmiana zapachu odepnie ten wpis od sesji Areny Testów (pogoda zostanie zachowana).")
                )
                self._arena_move_hint.setProperty("tone", "warning")
                self._arena_move_hint.setStyleSheet("font-size: 11px; background: transparent;")
                self._arena_move_hint.setWordWrap(True)
                self._arena_move_hint.hide()
                self._perf_combo.currentIndexChanged.connect(
                    lambda: self._arena_move_hint.setVisible(self._perf_combo.currentData() != self._orig_perfume_id)
                )
                root.addWidget(self._arena_move_hint)

        row_top = QHBoxLayout()
        row_top.setSpacing(8)
        self._type_combo = QComboBox()
        for key, lbl in NOTE_ENTRY_TYPES:
            self._type_combo.addItem(lbl, key)
        idx = self._type_combo.findData(entry.entry_type)
        if idx >= 0:
            self._type_combo.setCurrentIndex(idx)
        install_no_wheel_without_focus(self._type_combo)

        self._dt_edit = QDateTimeEdit()
        self._dt_edit.setDisplayFormat("dd.MM.yyyy HH:mm")
        self._dt_edit.setCalendarPopup(True)
        install_no_wheel_without_focus(self._dt_edit)
        parsed = parse_note_timestamp(entry.created_at)
        if parsed is not None:
            qdt = QDateTime(parsed.year, parsed.month, parsed.day, parsed.hour, parsed.minute, parsed.second)
            self._dt_edit.setDateTime(qdt)
        else:
            self._dt_edit.setDateTime(QDateTime.currentDateTime())

        btn_now = QPushButton("Teraz")
        btn_now.setAutoDefault(False)
        btn_now.setToolTip("Ustaw bieżącą datę i godzinę")
        btn_now.clicked.connect(lambda: self._dt_edit.setDateTime(QDateTime.currentDateTime()))

        row_top.addWidget(self._type_combo, 1)
        row_top.addWidget(self._dt_edit)
        row_top.addWidget(btn_now)
        root.addLayout(row_top)

        self._content_edit = _MultiLineNoteEdit()
        self._content_edit.setPlainText(entry.content)
        self._content_edit.setPlaceholderText(
            "Treść obserwacji (Enter = nowa linia, Ctrl+Enter = zapisz)..."
        )
        self._content_edit.setMinimumHeight(96)
        self._content_edit.submitRequested.connect(self._on_accept)
        self._content_edit.setFocus()
        root.addWidget(self._content_edit, 1)

        self._validation_lbl = set_plain_text_format(QLabel(""))
        self._validation_lbl.setProperty("tone", "danger")
        self._validation_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._validation_lbl.hide()
        root.addWidget(self._validation_lbl)

        hint_lbl = QLabel("Wskazówka: Enter = nowa linia · Ctrl+Enter = zapisz zmiany")
        hint_lbl.setProperty("muted", True)
        hint_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        root.addWidget(hint_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("Zapisz")
        btn_ok.setProperty("variant", "primary")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._on_accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        root.addLayout(btns)

    def _on_accept(self) -> None:
        entry_type = str(self._type_combo.currentData() or "note")
        content = self._content_edit.text().strip()
        if not content:
            if entry_type == "fade":
                content = "Zapach wygasł / niewyczuwalny"
            else:
                self._validation_lbl.setText("Wpisz treść obserwacji (pole nie może być puste dla tej fazy).")
                self._validation_lbl.show()
                self._content_edit.setFocus()
                return
        self._validation_lbl.hide()
        self.edited_type = entry_type
        self.edited_content = content
        self.edited_created_at = self._dt_edit.dateTime().toString("yyyy-MM-ddTHH:mm:ss")
        if self._perf_combo is not None:
            picked = self._perf_combo.currentData()
            if isinstance(picked, int):
                self.edited_perfume_id = int(picked)
                self.perfume_changed = self.edited_perfume_id != self._orig_perfume_id
                self.clear_session_link = self.perfume_changed and self._orig_session_id is not None
        self.accept()


# Zachowaj dotychczasowy alias prywatny dla wstecznej kompatybilności (np. wear_log_tab / testy)
_EditNoteEntryDialog = EditNoteEntryDialog


class PerfumeNotesTimelineWidget(QWidget):
    """Widżet osi czasu wielokrotnych notatek z datą, godziną i czasem od aplikacji."""

    notesChanged = Signal()
    reminderRequested = Signal(int, str)  # minutes, message

    def __init__(
        self,
        palette: ThemePalette = DARK_PALETTE,
        *,
        compact: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._compact = compact
        self._db: PerfumeDatabase | None = None
        self._perfume_id: int | None = None
        self._session_id: int | None = None
        self._default_spot: str = ""
        self._entries: list[PerfumeNoteEntry] = []
        self._weather_map: dict[int, object] = {}
        self._show_all: bool = False
        self._preset_buttons: list[QPushButton] = []
        self._deleted_notes_stack: list[object] = []
        self._selected_note_ids: set[int] = set()
        self._note_cards_by_id: dict[int, QFrame] = {}
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(2000)
        self._copy_reset_timer.timeout.connect(lambda: self._btn_copy_timeline.setText("📋 Kopiuj dziennik"))

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # Podsumowanie najnowszego testu / liczby wpisów
        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setProperty("muted", True)
        self._summary_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._summary_lbl.hide()
        root.addWidget(self._summary_lbl)

        # Pasek dodawania: Start aplikacji + faza + opcjonalna własna data/godzina
        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        self._btn_start = QPushButton("🧴 Start aplikacji")
        self._btn_start.setToolTip(
            "Zapisuje dokładną godzinę aplikacji (0h 00m) — kolejne notatki automatycznie pokażą czas od psiknięcia"
        )
        self._btn_start.clicked.connect(self._on_log_start_clicked)
        self._btn_start_menu = QPushButton("▾")
        self._btn_start_menu.setFixedWidth(26)
        self._btn_start_menu.setToolTip("Szybki start z wyborem strefy aplikacji i liczby psiknięć")
        start_menu = QMenu(self._btn_start_menu)
        for spot_lbl in ("Nadgarstek (1 psik.)", "Nadgarstek (2 psik.)", "Szyja (2 psik.)", "Szyja + nadgarstki (4 psik.)", "Łokieć (1 psik.)", "Blotter (1 psik.)"):
            start_menu.addAction(spot_lbl, lambda s=spot_lbl: self._on_log_start_custom(s))
        self._btn_start_menu.setMenu(start_menu)

        self._type_combo = QComboBox()
        for key, lbl in NOTE_ENTRY_TYPES:
            if key != "start":
                self._type_combo.addItem(lbl, key)
        # Domyślnie „Projekcja” lub „Notatka” — ustaw Notatka na start
        note_idx = self._type_combo.findData("note")
        if note_idx >= 0:
            self._type_combo.setCurrentIndex(note_idx)
        install_no_wheel_without_focus(self._type_combo)

        self._chk_custom_time = QCheckBox("📅 Własna godzina")
        self._chk_custom_time.toggled.connect(self._on_custom_time_toggled)

        self._dt_edit = QDateTimeEdit()
        self._dt_edit.setDisplayFormat("dd.MM.yyyy HH:mm")
        self._dt_edit.setCalendarPopup(True)
        self._dt_edit.setDateTime(QDateTime.currentDateTime())
        install_no_wheel_without_focus(self._dt_edit)
        self._dt_edit.hide()
        self._btn_dt_now = QPushButton("Teraz")
        self._btn_dt_now.setProperty("variant", "ghost")
        self._btn_dt_now.setStyleSheet("padding: 2px 6px; font-size: 11px;")
        self._btn_dt_now.setToolTip("Ustaw bieżącą datę i godzinę")
        self._btn_dt_now.clicked.connect(lambda: self._dt_edit.setDateTime(QDateTime.currentDateTime()))
        self._btn_dt_now.hide()

        self._btn_remind = QPushButton("⏰ ▾")
        self._btn_remind.setToolTip("Ustaw przypomnienie o sprawdzeniu projekcji / bazy (30m, 1h, 2h, 4h)")
        self._btn_remind.setMenu(
            build_reminder_menu(
                self._btn_remind,
                self._emit_reminder,
                message_template="⏰ Minęło {duration} — sprawdź projekcję i dopisz obserwację w Dzienniku!",
            )
        )

        top_row.addWidget(self._btn_start)
        top_row.addWidget(self._btn_start_menu)
        top_row.addWidget(self._type_combo)
        top_row.addWidget(self._chk_custom_time)
        top_row.addWidget(self._dt_edit)
        top_row.addWidget(self._btn_dt_now)
        top_row.addWidget(self._btn_remind)
        top_row.addStretch()
        root.addLayout(top_row)

        # Wiersz wieloliniowej treści i przycisku Dodaj
        input_row = QHBoxLayout()
        input_row.setSpacing(6)
        self._input_edit = _MultiLineNoteEdit()
        self._input_edit.setPlaceholderText(
            "Dodaj notatkę z godziną (Enter = nowa linia, Ctrl+Enter lub „＋ Dodaj” = zapisz wpis)..."
        )
        self._input_edit.setMinimumHeight(56)
        self._input_edit.setMaximumHeight(96)
        self._input_edit.submitRequested.connect(self._on_add_note_clicked)

        self._btn_add = QPushButton("＋ Dodaj")
        self._btn_add.setProperty("variant", "primary")
        self._btn_add.clicked.connect(self._on_add_note_clicked)

        input_row.addWidget(self._input_edit, 1)
        input_row.addWidget(self._btn_add, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(input_row)

        # Pasek szybkich presetów obserwacji + filtr fazy + kopiowanie osi czasu
        tools_host = QWidget()
        tools_host.setObjectName("NotesToolsHost")
        tools_host.setStyleSheet("#NotesToolsHost { background: transparent; }")
        tools_row = FlowLayout(tools_host, margin=0, h_spacing=6, v_spacing=5)
        self._preset_buttons = []
        for label, entry_type, text_val in (
            ("🌬️ Mocna projekcja", "projection", "Mocna, wyraźna projekcja"),
            ("🫧 Bliskoskórny", "drydown", "Zapach osiadł blisko skóry"),
            ("⏳ Wygasł", "fade", "Zapach wygasł / niewyczuwalny"),
        ):
            btn_p = QPushButton(label)
            btn_p.setProperty("variant", "chip")
            btn_p.setStyleSheet("padding: 2px 8px; font-size: 11px;")
            btn_p.setToolTip(f"Szybki wpis 1-klik: „{text_val}”")
            btn_p.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_p.clicked.connect(
                lambda _=False, et=entry_type, txt=text_val: self._on_quick_preset_clicked(et, txt)
            )
            self._preset_buttons.append(btn_p)
            tools_row.addWidget(btn_p)

        self._filter_combo = QComboBox()
        self._filter_combo.addItem("Wszystkie wpisy", "all")
        for key, lbl in NOTE_ENTRY_TYPES:
            self._filter_combo.addItem(lbl, key)
        self._filter_combo.addItem("⚔️ Tylko z Areny", "arena")
        self._filter_combo.addItem("🌦 Z zapisaną pogodą", "weather")
        self._filter_combo.setToolTip("Filtruj wpisy dziennika według fazy lub źródła")
        install_no_wheel_without_focus(self._filter_combo)
        self._filter_combo.currentIndexChanged.connect(self._render_entries)
        tools_row.addWidget(self._filter_combo)

        self._search_edit = QLineEdit()
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setMaximumWidth(155)
        self._search_edit.setPlaceholderText("🔎 Szukaj w wpisach...")
        self._search_edit.textChanged.connect(self._render_entries)
        tools_row.addWidget(self._search_edit)

        self._btn_undo_del = QPushButton("↩ Cofnij")
        self._btn_undo_del.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        self._btn_undo_del.setToolTip("Przywraca ostatnio usunięty wpis dziennika (Ctrl+Z)")
        self._btn_undo_del.clicked.connect(self._on_undo_delete_entry)
        self._btn_undo_del.hide()
        tools_row.addWidget(self._btn_undo_del)
        from PySide6.QtGui import QKeySequence, QShortcut  # noqa: PLC0415

        QShortcut(
            QKeySequence("Ctrl+Z"),
            self,
            activated=self._on_undo_shortcut,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )
        QShortcut(
            QKeySequence("Delete"),
            self,
            activated=self._on_delete_selected_shortcut,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )
        QShortcut(
            QKeySequence("F2"),
            self,
            activated=self._on_edit_selected_shortcut,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )
        QShortcut(
            QKeySequence("Ctrl+E"),
            self,
            activated=self._on_edit_selected_shortcut,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )

        self._btn_copy_timeline = QPushButton("📋 Kopiuj dziennik")
        self._btn_copy_timeline.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        self._btn_copy_timeline.setToolTip("Kopiuje chronologiczną oś czasu testów (z czasami od aplikacji) do schowka")
        self._btn_copy_timeline.clicked.connect(self._on_copy_timeline)
        tools_row.addWidget(self._btn_copy_timeline)

        root.addWidget(tools_host)

        # Kontener na listę wpisów (oś czasu)
        self._list_holder = QWidget()
        self._list_holder.setObjectName("NotesTimelineHolder")
        self._list_holder.setStyleSheet("#NotesTimelineHolder { background: transparent; }")
        self._list_layout = QVBoxLayout(self._list_holder)
        self._list_layout.setContentsMargins(0, 2, 0, 0)
        self._list_layout.setSpacing(6)
        root.addWidget(self._list_holder)

        self._empty_lbl = set_plain_text_format(
            QLabel("Brak wpisów w dzienniku. Kliknij „🧴 Start aplikacji” lub dopisz pierwszą obserwację z godziną.")
        )
        self._empty_lbl.setProperty("muted", True)
        self._empty_lbl.setWordWrap(True)
        self._empty_lbl.setStyleSheet("font-size: 11.5px; background: transparent;")
        root.addWidget(self._empty_lbl)

    def set_database(self, db: PerfumeDatabase | None) -> None:
        self._db = db
        self.reload()

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._render_entries()

    def set_pending_context(self, perfume_id: int | None, *, perfume_title: str = "") -> None:
        """Natychmiast czyści widok poprzedniego perfuma podczas odroczonego renderowania 65 ms (bez kasowania wpisywanego tekstu)."""
        self._perfume_id = int(perfume_id) if perfume_id is not None else None
        self._perfume_title = perfume_title.strip()
        self._entries = []
        self._weather_map = {}
        self._selected_note_ids.clear()
        self._note_cards_by_id.clear()
        clear_layout_widgets(self._list_layout)
        self._summary_lbl.hide()
        self._btn_copy_timeline.setEnabled(False)
        self._empty_lbl.setText("Ładowanie wpisów...")
        self._empty_lbl.setVisible(True)

    def set_context(
        self,
        perfume_id: int | None,
        *,
        session_id: int | None = None,
        default_spot: str = "",
        perfume_title: str = "",
        blind_mode: bool = False,
    ) -> None:
        prev_pid = self._perfume_id
        self._perfume_id = int(perfume_id) if perfume_id is not None else None
        self._session_id = int(session_id) if session_id is not None else None
        self._default_spot = default_spot.strip()
        self._perfume_title = perfume_title.strip()
        self._blind_mode = bool(blind_mode)
        self._show_all = False
        if (prev_pid is not None and self._perfume_id is not None and prev_pid != self._perfume_id) or self._perfume_id is None:
            self._input_edit.clear()
        self._chk_custom_time.setChecked(False)
        self._dt_edit.setDateTime(QDateTime.currentDateTime())
        self._filter_combo.blockSignals(True)
        self._filter_combo.setCurrentIndex(0)
        self._filter_combo.blockSignals(False)
        if not hasattr(self, "_deleted_notes_by_pid"):
            self._deleted_notes_by_pid: dict[int, list[object]] = {}
        if self._perfume_id is not None and self._perfume_id in self._deleted_notes_by_pid:
            self._deleted_notes_stack = self._deleted_notes_by_pid[self._perfume_id]
        else:
            self._deleted_notes_stack = []
            if self._perfume_id is not None:
                self._deleted_notes_by_pid[self._perfume_id] = self._deleted_notes_stack
        self._update_undo_button()
        if hasattr(self, "_search_edit"):
            self._search_edit.blockSignals(True)
            self._search_edit.clear()
            self._search_edit.blockSignals(False)
        self.reload()

    def reload(self) -> None:
        if self._db is None or self._perfume_id is None:
            self._entries = []
            self._weather_map = {}
            self._render_entries()
            return
        if hasattr(self._db, "get_wear_weather_map"):
            self._weather_map = dict(self._db.get_wear_weather_map())
        else:
            self._weather_map = {}
        if getattr(self, "_blind_mode", False):
            if self._session_id is not None:
                self._entries = [
                    e for e in self._db.list_perfume_notes(self._perfume_id) if e.session_id == self._session_id
                ]
            else:
                self._entries = []
        else:
            self._entries = self._db.list_perfume_notes(self._perfume_id)
        self._render_entries()

    def _emit_reminder(self, minutes: int, message: str) -> None:
        title = getattr(self, "_perfume_title", "").strip()
        if minutes > 0 and title and title not in message:
            message = f"[{title}] {message}"
        self.reminderRequested.emit(minutes, message)

    def _on_custom_time_toggled(self, checked: bool) -> None:
        self._dt_edit.setVisible(checked)
        if hasattr(self, "_btn_dt_now"):
            self._btn_dt_now.setVisible(checked)
        if checked:
            self._dt_edit.setDateTime(QDateTime.currentDateTime())

    def _on_log_start_custom(self, spot_label: str) -> None:
        if self._db is None or self._perfume_id is None:
            return
        self._db.add_perfume_note(
            self._perfume_id,
            f"Aplikacja — {spot_label}",
            entry_type="start",
            created_at=self._selected_timestamp(),
            session_id=self._session_id,
        )
        self._chk_custom_time.setChecked(False)
        self.reload()
        self.notesChanged.emit()

    def _selected_timestamp(self) -> str:
        if self._chk_custom_time.isChecked():
            return self._dt_edit.dateTime().toString("yyyy-MM-ddTHH:mm:ss")
        return ""

    def _on_log_start_clicked(self) -> None:
        if self._db is None or self._perfume_id is None:
            return
        custom_txt = self._input_edit.text().strip()
        content = custom_txt or (f"Aplikacja ({self._default_spot})" if self._default_spot else "Aplikacja zapachu")
        self._db.add_perfume_note(
            self._perfume_id,
            content,
            entry_type="start",
            created_at=self._selected_timestamp(),
            session_id=self._session_id,
        )
        self._input_edit.clear()
        self._chk_custom_time.setChecked(False)
        self.reload()
        self.notesChanged.emit()

    def _on_quick_preset_clicked(self, entry_type: str, content: str) -> None:
        if self._db is None or self._perfume_id is None:
            return
        self._db.add_perfume_note(
            self._perfume_id,
            content,
            entry_type=entry_type,
            created_at=self._selected_timestamp(),
            session_id=self._session_id,
        )
        self._chk_custom_time.setChecked(False)
        self.reload()
        self.notesChanged.emit()

    def _on_undo_shortcut(self) -> None:
        fw = QApplication.focusWidget()
        if fw is self._input_edit or fw is self._search_edit:
            return
        self._on_undo_delete_entry()

    def _on_edit_selected_shortcut(self) -> None:
        fw = QApplication.focusWidget()
        if fw is self._input_edit or fw is self._search_edit:
            return
        if len(self._selected_note_ids) != 1:
            return
        target_id = next(iter(self._selected_note_ids))
        ent = next((e for e in self._entries if e.id is not None and int(e.id) == target_id), None)
        if ent is not None:
            self._on_edit_entry(ent)

    def _on_delete_selected_shortcut(self) -> None:
        fw = QApplication.focusWidget()
        if fw is self._input_edit or fw is self._search_edit or not self._selected_note_ids or self._db is None:
            return
        targets = [e for e in self._entries if e.id is not None and int(e.id) in self._selected_note_ids]
        if not targets:
            return
        if len(targets) == 1 and targets[0].id is not None:
            ent = targets[0]
            prev = f"{_format_display_timestamp(ent.created_at)} — {ent.content}".strip(" —")
            self._on_delete_entry(int(ent.id), prev)
            return
        reply = show_plain_message(
            self,
            "Usuń zaznaczone notatki",
            f"Czy na pewno usunąć {len(targets)} zaznaczone wpisy z dziennika?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        wmap = self._db.get_wear_weather_map() if hasattr(self._db, "get_wear_weather_map") else {}
        batch: list[tuple[PerfumeNoteEntry, object | None]] = []
        for ent in targets:
            if ent.id is None:
                continue
            batch.append((ent, wmap.get(int(ent.id))))
            self._db.delete_perfume_note(int(ent.id))
        if batch:
            self._deleted_notes_stack.append(batch)
            self._selected_note_ids.clear()
            self._update_undo_button()
            self.reload()
            self.notesChanged.emit()

    def _select_note_card(self, note_id: int, event) -> None:
        mods = event.modifiers() if event is not None else Qt.KeyboardModifier.NoModifier
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            if note_id in self._selected_note_ids:
                self._selected_note_ids.discard(note_id)
            else:
                self._selected_note_ids.add(note_id)
        else:
            self._selected_note_ids = set() if self._selected_note_ids == {note_id} else {note_id}
        self._apply_card_selection_styles()

    def _apply_card_selection_styles(self) -> None:
        for nid, card in self._note_cards_by_id.items():
            if nid in self._selected_note_ids:
                card.setStyleSheet(f"QFrame {{ border: 1.5px solid {self._palette.accent}; border-radius: 8px; }}")
            else:
                card.setStyleSheet("")

    def _update_undo_button(self) -> None:
        if not hasattr(self, "_btn_undo_del"):
            return
        depth = len(self._deleted_notes_stack)
        if depth > 1:
            self._btn_undo_del.setText(f"↩ Cofnij ({depth})")
        else:
            self._btn_undo_del.setText("↩ Cofnij")
        self._btn_undo_del.setVisible(depth > 0)

    def _filtered_timeline(self) -> list[tuple[PerfumeNoteEntry, str]]:
        from src.collection_filter import parse_search_query  # noqa: PLC0415

        timeline = compute_note_timelines(self._entries)
        flt = str(self._filter_combo.currentData() or "all")
        if flt == "arena":
            timeline = [(e, el) for e, el in timeline if e.session_id is not None]
        elif flt == "weather":
            timeline = [(e, el) for e, el in timeline if e.id is not None and int(e.id) in self._weather_map]
        elif flt != "all":
            timeline = [(e, el) for e, el in timeline if e.entry_type == flt]
        raw_q = self._search_edit.text().strip() if hasattr(self, "_search_edit") else ""
        if raw_q:
            from src.collection_filter import normalize_search_text  # noqa: PLC0415

            inc_t, exc_t = parse_search_query(raw_q)

            def _hay_for(ent: PerfumeNoteEntry) -> str:
                w_snap = self._weather_map.get(int(ent.id)) if ent.id is not None else None
                w_extra = (
                    f" {getattr(w_snap, 'condition', '')} {getattr(w_snap, 'location_name', '')}"
                    if w_snap is not None
                    else ""
                )
                return normalize_search_text(f"{ent.content or ''}{w_extra}")

            timeline = [
                (e, el)
                for e, el in timeline
                if (hay := _hay_for(e)) is not None
                and all(t in hay for t in inc_t)
                and not any(t in hay for t in exc_t)
            ]
        return timeline

    def format_timeline_text(self) -> str:
        """Formatuje widoczne wpisy osi czasu (z czasami od aplikacji) do skopiowania."""
        rows = self._filtered_timeline()
        if not rows:
            return ""
        lines: list[str] = []
        for entry, elapsed in rows:
            ts = _format_display_timestamp(entry.created_at)
            el_part = f" [{elapsed}]" if elapsed else ""
            type_lbl = NOTE_ENTRY_TYPE_LABELS.get(entry.entry_type, "📝 Notatka")
            arena_part = " (Arena)" if entry.session_id is not None else ""
            w_part = ""
            w_snap = self._weather_map.get(int(entry.id)) if entry.id is not None else None
            if w_snap is not None:
                w_icon = "🌧" if "deszcz" in str(getattr(w_snap, "condition", "")).lower() else "🌡"
                hum_txt = f" {w_snap.humidity_pct:.0f}%" if getattr(w_snap, "humidity_pct", None) is not None else ""  # type: ignore[attr-defined]
                cond_txt = f" {w_snap.condition}" if getattr(w_snap, "condition", "") else ""  # type: ignore[attr-defined]
                loc_txt = f" {w_snap.location_name}" if getattr(w_snap, "location_name", "") else ""  # type: ignore[attr-defined]
                w_part = f" [{w_icon} {w_snap.temp_c:.1f}°C{hum_txt}{cond_txt}{loc_txt}]"  # type: ignore[attr-defined]
            body = (entry.content or "").strip()
            lines.append(f"{ts}{el_part} — {type_lbl}{arena_part}{w_part}: {body}" if body else f"{ts}{el_part} — {type_lbl}{arena_part}{w_part}")
        return "\n".join(lines)

    def _on_copy_timeline(self) -> None:
        txt = self.format_timeline_text()
        if not txt:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(txt)
            self._btn_copy_timeline.setText("✓ Skopiowano")
            self._copy_reset_timer.start()

    def _on_add_note_clicked(self) -> None:
        if self._db is None or self._perfume_id is None:
            return
        content = self._input_edit.text().strip()
        entry_type = str(self._type_combo.currentData() or "note")
        if not content:
            # Pozwól na szybkie kliknięcie np. dla fazy „Zanik / Koniec” bez wpisywania tekstu
            if entry_type == "fade":
                content = "Zapach wygasł / niewyczuwalny"
            else:
                self._input_edit.setPlaceholderText("⚠ Wpisz treść obserwacji (pole nie może być puste)...")
                self._input_edit.setFocus()
                return
        self._input_edit.setPlaceholderText("Dopisz obserwację (np. „Mocna projekcja przez 2h”, „Baza waniliowa”)...")
        self._db.add_perfume_note(
            self._perfume_id,
            content,
            entry_type=entry_type,
            created_at=self._selected_timestamp(),
            session_id=self._session_id,
        )
        self._input_edit.clear()
        self._chk_custom_time.setChecked(False)
        self.reload()
        self.notesChanged.emit()

    def _on_edit_entry(self, entry: PerfumeNoteEntry) -> None:
        if self._db is None or entry.id is None:
            return
        candidates: list[tuple[int, str]] | None = None
        if not getattr(self, "_blind_mode", False) and hasattr(self._db, "list_perfumes"):
            try:
                candidates = [(int(p.id), p.display_title) for p in self._db.list_perfumes(None) if p.id is not None]
            except Exception:  # noqa: BLE001
                candidates = None
        dlg = EditNoteEntryDialog(entry, perfume_candidates=candidates, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._db.update_perfume_note(
                entry.id,
                dlg.edited_content,
                entry_type=dlg.edited_type,
                created_at=dlg.edited_created_at,
                perfume_id=dlg.edited_perfume_id if dlg.perfume_changed else None,
                clear_session_link=dlg.clear_session_link,
            )
            self.reload()
            self.notesChanged.emit()

    def _on_delete_entry(self, note_id: int, preview: str = "") -> None:
        if self._db is None:
            return
        snippet = (preview or "").strip()
        if len(snippet) > 120:
            snippet = snippet[:117] + "..."
        msg = (
            f"Czy na pewno usunąć ten wpis z dziennika notatek?\n\n„{snippet}”"
            if snippet
            else "Czy na pewno usunąć ten wpis z dziennika notatek?"
        )
        reply = show_plain_message(
            self,
            "Usuń notatkę",
            msg,
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        removed = next((e for e in self._entries if e.id == note_id), None)
        if removed is not None:
            w_snap = None
            if hasattr(self._db, "get_wear_weather_map"):
                w_snap = self._db.get_wear_weather_map().get(int(note_id))
            self._deleted_notes_stack.append((removed, w_snap))
        self._db.delete_perfume_note(note_id)
        self._update_undo_button()
        self.reload()
        self.notesChanged.emit()

    def _on_undo_delete_entry(self) -> None:
        if self._db is None or not self._deleted_notes_stack:
            return
        raw_item = self._deleted_notes_stack.pop()
        items: list[tuple[PerfumeNoteEntry, object | None]]
        if isinstance(raw_item, list):
            items = list(raw_item)
        elif isinstance(raw_item, tuple):
            items = [(raw_item[0], raw_item[1])]
        else:
            items = [(raw_item, None)]
        for ent, w_snap in items:
            try:
                restored = self._db.add_perfume_note(
                    int(ent.perfume_id),
                    ent.content,
                    entry_type=ent.entry_type,
                    created_at=ent.created_at,
                    session_id=ent.session_id,
                )
            except ValueError:
                restored = self._db.add_perfume_note(
                    int(ent.perfume_id),
                    ent.content,
                    entry_type=ent.entry_type,
                    created_at=ent.created_at,
                    session_id=None,
                )
            if w_snap is not None and restored is not None and restored.id is not None and hasattr(self._db, "record_wear_weather"):
                self._db.record_wear_weather(
                    int(restored.id),
                    float(w_snap.temp_c),
                    humidity_pct=w_snap.humidity_pct,
                    condition=w_snap.condition,
                    location_name=w_snap.location_name,
                )
        self._update_undo_button()
        self.reload()
        self.notesChanged.emit()

    def _render_entries(self) -> None:
        clear_layout_widgets(self._list_layout)
        self._note_cards_by_id = {}
        valid_ids = {int(e.id) for e in self._entries if e.id is not None}
        self._selected_note_ids.intersection_update(valid_ids)
        has_ctx = self._db is not None and self._perfume_id is not None
        self._btn_start.setEnabled(has_ctx)
        self._btn_add.setEnabled(has_ctx)
        self._input_edit.setEnabled(has_ctx)
        for attr in ("_btn_start_menu", "_type_combo", "_chk_custom_time", "_btn_remind"):
            w = getattr(self, attr, None)
            if w is not None:
                w.setEnabled(has_ctx)
        for btn_p in self._preset_buttons:
            btn_p.setEnabled(has_ctx)

        if not self._entries:
            self._summary_lbl.hide()
            self._btn_copy_timeline.setEnabled(False)
            self._empty_lbl.setText(
                "Brak wpisów w dzienniku. Kliknij „🧴 Start aplikacji” lub dopisz pierwszą obserwację z godziną."
            )
            self._empty_lbl.setVisible(True)
            return

        full_timeline = compute_note_timelines(self._entries)
        summary = _build_latest_session_summary(full_timeline)
        self._summary_lbl.setText(summary)
        self._summary_lbl.setVisible(bool(summary))

        timeline = self._filtered_timeline()
        self._btn_copy_timeline.setEnabled(bool(timeline))
        if not timeline:
            flt_val = str(self._filter_combo.currentData() or "all")
            q_val = self._search_edit.text().strip() if hasattr(self, "_search_edit") else ""
            if q_val and flt_val != "all":
                msg = f"Brak wpisów dla frazy „{q_val}” i wybranego filtra."
            elif q_val:
                msg = f"Brak wpisów pasujących do wyszukiwania „{q_val}”."
            else:
                msg = "Brak wpisów pasujących do wybranego filtra fazy."
            self._empty_lbl.setText(msg)
            self._empty_lbl.setVisible(True)
            return

        self._empty_lbl.hide()

        p = self._palette
        base_limit = 20 if self._compact else 40
        visible_timeline = timeline if self._show_all else timeline[:base_limit]
        for entry, elapsed in visible_timeline:
            row_card = QFrame()
            row_card.setProperty("card", "subtle")
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(10, 6, 8, 6)
            rl.setSpacing(8)

            # Lewa część: data/godzina + odznaka czasu od aplikacji
            ts_col = QVBoxLayout()
            ts_col.setSpacing(1)
            ts_lbl = set_plain_text_format(QLabel(_format_display_timestamp(entry.created_at)))
            ts_lbl.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {p.text_muted}; background: transparent;")
            ts_col.addWidget(ts_lbl)

            if elapsed:
                el_color = p.success if entry.entry_type == "start" else p.accent
                el_lbl = set_plain_text_format(QLabel(elapsed))
                el_lbl.setStyleSheet(f"font-size: 10.5px; font-weight: 700; color: {el_color}; background: transparent;")
                ts_col.addWidget(el_lbl)
            rl.addLayout(ts_col)

            # Środek: faza + treść
            body_col = QVBoxLayout()
            body_col.setSpacing(2)
            type_lbl_txt = NOTE_ENTRY_TYPE_LABELS.get(entry.entry_type, "📝 Notatka")
            if entry.session_id is not None:
                type_lbl_txt += " · ⚔️ Arena"
            w_snap = self._weather_map.get(int(entry.id)) if entry.id is not None else None
            if w_snap is not None:
                w_icon = "🌧" if "deszcz" in str(getattr(w_snap, "condition", "")).lower() else "🌡"
                cond_txt = f" {w_snap.condition}" if getattr(w_snap, "condition", "") else ""  # type: ignore[attr-defined]
                hum_txt = f", {w_snap.humidity_pct:.0f}%" if getattr(w_snap, "humidity_pct", None) is not None else ""  # type: ignore[attr-defined]
                loc_txt = f" · {w_snap.location_name}" if getattr(w_snap, "location_name", "") else ""  # type: ignore[attr-defined]
                type_lbl_txt += f" · {w_icon} {w_snap.temp_c:.1f}°C{hum_txt}{cond_txt}{loc_txt}"  # type: ignore[attr-defined]
            tag_lbl = set_plain_text_format(QLabel(type_lbl_txt))
            tag_lbl.setStyleSheet(f"font-size: 10.5px; font-weight: 700; color: {p.blue}; background: transparent;")
            body_col.addWidget(tag_lbl)

            if entry.content:
                txt_lbl = set_plain_text_format(QLabel(entry.content))
                txt_lbl.setWordWrap(True)
                txt_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                txt_lbl.setStyleSheet("font-size: 12px; background: transparent;")
                body_col.addWidget(txt_lbl)
            rl.addLayout(body_col, 1)

            # Prawa część: Edytuj / Usuń (kompaktowy padding, aby ikony i napisy nie były obcinane przez globalny QSS)
            btn_edit = QPushButton("✎ Edytuj")
            btn_edit.setStyleSheet("padding: 3px 8px; font-size: 11px; min-height: 22px;")
            btn_edit.setToolTip("Edytuj wpis, fazę lub godzinę")
            btn_edit.clicked.connect(lambda _=False, ent=entry: self._on_edit_entry(ent))

            btn_del = QPushButton("🗑 Usuń")
            btn_del.setProperty("variant", "danger")
            btn_del.setStyleSheet("padding: 3px 8px; font-size: 11px; min-height: 22px;")
            btn_del.setToolTip("Usuń ten wpis")
            if entry.id is not None:
                preview_txt = f"{_format_display_timestamp(entry.created_at)} — {entry.content}".strip(" —")
                btn_del.clicked.connect(
                    lambda _=False, nid=int(entry.id), prev=preview_txt: self._on_delete_entry(nid, prev)
                )
            else:
                btn_del.setEnabled(False)

            rl.addWidget(btn_edit)
            rl.addWidget(btn_del)
            if entry.id is not None:
                nid_val = int(entry.id)
                self._note_cards_by_id[nid_val] = row_card
                row_card.mousePressEvent = lambda ev, nid=nid_val: self._select_note_card(nid, ev)  # type: ignore[method-assign]
            self._list_layout.addWidget(row_card)

        self._apply_card_selection_styles()
        if not self._show_all and len(timeline) > base_limit:
            btn_more = QPushButton(f"Pokaż wszystkie wpisy ({len(timeline)})")
            btn_more.setProperty("variant", "ghost")
            btn_more.clicked.connect(self._on_show_all_clicked)
            self._list_layout.addWidget(btn_more)

    def _on_show_all_clicked(self) -> None:
        self._show_all = True
        self._render_entries()


class PerfumeNotesDialog(QDialog):
    """Szybkie okno dziennika notatek z datą i godziną (wywoływane np. z karty w Arenie Testów)."""

    def __init__(
        self,
        db: PerfumeDatabase,
        perfume_id: int,
        title: str,
        *,
        session_id: int | None = None,
        spot_label: str = "",
        blind_mode: bool = False,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"🕒 Dziennik notatek — {title}")
        self.resize(620, 460)
        self.changed = False

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = set_plain_text_format(QLabel(f"🕒 {title}" + (f" · {spot_label}" if spot_label else "")))
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        if blind_mode:
            hint = set_plain_text_format(
                QLabel(
                    "🙈 Tryb ślepego testu: wcześniejsze notatki historyczne są ukryte, aby nie zdradzić tożsamości zapachu."
                )
            )
            hint.setProperty("muted", True)
            hint.setWordWrap(True)
            root.addWidget(hint)

        self.timeline = PerfumeNotesTimelineWidget(palette=palette, compact=True, parent=self)
        self.timeline.set_database(db)
        self.timeline.set_context(
            perfume_id,
            session_id=session_id,
            default_spot=spot_label,
            perfume_title=title,
            blind_mode=blind_mode,
        )
        self.timeline.notesChanged.connect(self._mark_changed)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.timeline)
        root.addWidget(scroll, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.setProperty("variant", "primary")
        btn_close.clicked.connect(self.reject)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _mark_changed(self) -> None:
        self.changed = True
