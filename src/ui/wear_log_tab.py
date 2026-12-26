"""Globalny widok „📅 Dziennik noszenia” — chronologiczna historia aplikacji i notatek ze wszystkich perfum."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from PySide6.QtCore import QDate, QDateTime, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.models import (
    NOTE_ENTRY_TYPE_LABELS,
    NOTE_ENTRY_TYPES,
    Perfume,
    PerfumeNoteEntry,
    compute_note_timelines,
    parse_note_timestamp,
)
from src.text_utils import pl_plural
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    EditNoteEntryDialog,
    WearCalendarHeatmap,
    install_no_wheel_without_focus,
    plain_tooltip,
    set_plain_text_format,
    show_plain_message,
)

if TYPE_CHECKING:
    from src.database import PerfumeDatabase


class _QuickWearLogDialog(QDialog):
    """Przeszukiwalny dialog szybkiego logowania aplikacji z wyborem daty, godziny i notatki."""

    def __init__(
        self,
        perfumes: list[Perfume],
        *,
        all_perfumes: list[Perfume] | None = None,
        default_iso_date: str = "",
        last_worn_perfume_id: int | None = None,
        default_sprays: int = 4,
        default_deduct: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Zaloguj aplikację")
        self.resize(480, 480)
        self._owned_perfumes = list(perfumes)
        self._all_perfumes = list(all_perfumes) if all_perfumes is not None else list(perfumes)
        self._perfumes = list(perfumes)
        self._last_worn_pid = last_worn_perfume_id
        self.selected_perfume: Perfume | None = None
        self.selected_entry_type: str = "start"
        self.note_text: str = ""
        self.created_at_iso: str = ""
        self.sprays_count: int = default_sprays
        self.deduct_from_pct: bool = default_deduct

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        search_row = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setClearButtonEnabled(True)
        self._search.setPlaceholderText("🔎 Szukaj perfuma (bez polskich znaków, -wyklucz)...")
        self._search.textChanged.connect(self._refill)
        search_row.addWidget(self._search, 1)
        self._btn_last_worn = QPushButton("↺ Ostatnio noszony")
        self._btn_last_worn.setToolTip("Szybko wybierz ostatnio noszony zapach")
        has_last = last_worn_perfume_id is not None and any(p.id == last_worn_perfume_id for p in self._perfumes)
        self._btn_last_worn.setEnabled(has_last)
        self._btn_last_worn.clicked.connect(self._select_last_worn)
        search_row.addWidget(self._btn_last_worn)
        root.addLayout(search_row)

        self._chk_include_other = QCheckBox("Uwzględnij też Listę Życzeń i Sklepy")
        self._chk_include_other.setVisible(len(self._all_perfumes) > len(self._owned_perfumes))
        self._chk_include_other.toggled.connect(self._on_scope_toggled)
        root.addWidget(self._chk_include_other)

        self._list = QListWidget()
        self._list.itemDoubleClicked.connect(lambda _it: self._on_accept())
        self._list.currentRowChanged.connect(lambda _r: self._sync_spray_controls())
        root.addWidget(self._list, 1)

        dt_row = QHBoxLayout()
        dt_row.addWidget(QLabel("Faza:"))
        self._type_combo = QComboBox()
        for t_key, t_lbl in NOTE_ENTRY_TYPES:
            self._type_combo.addItem(t_lbl, t_key)
        st_idx = self._type_combo.findData("start")
        if st_idx >= 0:
            self._type_combo.setCurrentIndex(st_idx)
        dt_row.addWidget(self._type_combo)
        dt_row.addWidget(QLabel("Data:"))
        self._dt_edit = QDateTimeEdit()
        self._dt_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self._dt_edit.setCalendarPopup(True)
        install_no_wheel_without_focus(self._dt_edit)
        now_qdt = QDateTime.currentDateTime()
        if default_iso_date:
            parsed_d = QDate.fromString(default_iso_date, "yyyy-MM-dd")
            if parsed_d.isValid():
                now_qdt = QDateTime(parsed_d, QTime.currentTime())
        self._dt_edit.setDateTime(now_qdt)
        dt_row.addWidget(self._dt_edit, 1)
        btn_now = QPushButton("Teraz")
        btn_now.setAutoDefault(False)
        btn_now.setToolTip("Ustaw bieżącą datę i godzinę")
        btn_now.clicked.connect(lambda: self._dt_edit.setDateTime(QDateTime.currentDateTime()))
        dt_row.addWidget(btn_now)
        root.addLayout(dt_row)

        note_row = QHBoxLayout()
        note_row.setSpacing(6)
        self._note_edit = QLineEdit()
        self._note_edit.setPlaceholderText("Opcjonalna notatka (np. 3 psiknięcia do biura)...")
        btn_spots = QPushButton("Miejsce ▾")
        btn_spots.setAutoDefault(False)
        spots_menu = QMenu(btn_spots)

        for spot_lbl in (
            "Nadgarstek — 1 psik.",
            "Nadgarstek — 2 psik.",
            "Szyja — 2 psik.",
            "Szyja + nadgarstki — 4 psik.",
            "Łokieć — 1 psik.",
            "Blotter — 1 psik.",
        ):
            def _append_spot(_checked: bool = False, s: str = spot_lbl) -> None:
                cur = self._note_edit.text().strip()
                self._note_edit.setText(f"{cur} · {s}" if (cur and s not in cur) else (cur or s))

            spots_menu.addAction(spot_lbl, _append_spot)
        btn_spots.setMenu(spots_menu)
        note_row.addWidget(self._note_edit, 1)
        note_row.addWidget(btn_spots)
        root.addLayout(note_row)

        spray_row = QHBoxLayout()
        spray_row.addWidget(QLabel("Psiki:"))
        self._sprays_spin = QSpinBox()
        self._sprays_spin.setRange(1, 30)
        self._sprays_spin.setValue(max(1, min(30, int(default_sprays))))
        self._sprays_spin.setSuffix(" psik.")
        self._chk_deduct_pct = QCheckBox("💧 Odejmuj psiki z poziomu flakonu (%)")
        self._chk_deduct_pct.setChecked(bool(default_deduct))
        self._chk_deduct_pct.setToolTip("Opcjonalnie (domyślnie OFF): przelicza 10 psik. = 1 ml i aktualizuje remaining_pct.")
        self._type_combo.currentIndexChanged.connect(self._sync_spray_controls)
        spray_row.addWidget(self._sprays_spin)
        spray_row.addWidget(self._chk_deduct_pct, 1)
        root.addLayout(spray_row)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.clicked.connect(self.reject)
        self._btn_ok = QPushButton("Zaloguj wpis")
        self._btn_ok.setProperty("variant", "primary")
        self._btn_ok.setDefault(True)
        self._btn_ok.clicked.connect(self._on_accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_ok)
        root.addLayout(btns)
        self._sync_spray_controls()
        self._refill("")

    def _sync_spray_controls(self) -> None:
        is_start = str(self._type_combo.currentData() or "start") == "start"
        cur_it = self._list.currentItem()
        cur_p = cur_it.data(Qt.ItemDataRole.UserRole) if cur_it is not None else None
        is_owned = not isinstance(cur_p, Perfume) or cur_p.list_type == "owned"
        can_deduct = is_start and is_owned
        self._sprays_spin.setEnabled(is_start)
        self._chk_deduct_pct.setEnabled(can_deduct)
        if not is_owned:
            self._chk_deduct_pct.setChecked(False)
            self._chk_deduct_pct.setToolTip("Odliczanie psików działa wyłącznie dla pozycji z Mojej Kolekcji.")
        else:
            self._chk_deduct_pct.setToolTip("Opcjonalnie (domyślnie OFF): przelicza 10 psik. = 1 ml i aktualizuje remaining_pct.")

    def _on_scope_toggled(self, checked: bool) -> None:
        self._perfumes = self._all_perfumes if checked else self._owned_perfumes
        has_last = self._last_worn_pid is not None and any(p.id == self._last_worn_pid for p in self._perfumes)
        self._btn_last_worn.setEnabled(has_last)
        self._refill(self._search.text())

    def _select_last_worn(self) -> None:
        if self._last_worn_pid is None:
            return
        if self._search.text():
            self._search.clear()
        for row in range(self._list.count()):
            it = self._list.item(row)
            p = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(p, Perfume) and p.id == self._last_worn_pid:
                self._list.setCurrentRow(row)
                self._list.scrollToItem(it)
                break

    def _refill(self, query: str) -> None:
        from src.collection_filter import format_perfume_picker_label, matches_parsed_query  # noqa: PLC0415

        self._list.clear()
        for p in self._perfumes:
            hay = f"{p.display_title} {p.brand}"
            if query.strip() and not matches_parsed_query(hay, query):
                continue
            extra_lbl = format_perfume_picker_label(p)
            if p.remaining_pct is not None and p.list_type == "owned":
                extra_lbl = extra_lbl[:-1] + f" · {p.remaining_pct}%)" if extra_lbl.endswith(")") else f"{extra_lbl} ({p.remaining_pct}%)"
            it = QListWidgetItem(extra_lbl)
            it.setData(Qt.ItemDataRole.UserRole, p)
            self._list.addItem(it)
        if self._list.count() > 0:
            self._list.setCurrentRow(0)
        if hasattr(self, "_btn_ok"):
            self._btn_ok.setEnabled(self._list.count() > 0)

    def _on_accept(self) -> None:
        cur = self._list.currentItem()
        if cur is None:
            return
        self.selected_perfume = cur.data(Qt.ItemDataRole.UserRole)
        self.selected_entry_type = str(self._type_combo.currentData() or "start")
        self.note_text = self._note_edit.text().strip()
        self.created_at_iso = self._dt_edit.dateTime().toString("yyyy-MM-ddTHH:mm:ss")
        self.sprays_count = int(self._sprays_spin.value())
        self.deduct_from_pct = bool(self._chk_deduct_pct.isChecked())
        self.accept()


class _WearSortItem(QTableWidgetItem):
    """Komórka tabeli dziennika sortowana chronologicznie lub liczbowo."""

    def __init__(self, text: str, sort_val: float | str) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _WearSortItem):
            if isinstance(self._sort_val, (int, float)) and isinstance(other._sort_val, (int, float)):
                return float(self._sort_val) < float(other._sort_val)
            return str(self._sort_val) < str(other._sort_val)
        return super().__lt__(other)


def _elapsed_to_minutes(el_text: str) -> float:
    raw = (el_text or "").strip().lower()
    if not raw or raw == "—":
        return -1.0
    total = 0.0
    m_d = re.search(r"(\d+)\s*d", raw)
    m_h = re.search(r"(\d+)\s*h", raw)
    m_m = re.search(r"(\d+)\s*m", raw)
    if m_d:
        total += int(m_d.group(1)) * 1440
    if m_h:
        total += int(m_h.group(1)) * 60
    if m_m:
        total += int(m_m.group(1))
    return total if (m_d or m_h or m_m) else -1.0


class WearLogTab(QWidget):
    """Chronologiczna tabela wszystkich wpisów dziennika noszenia i projekcji w aktywnym profilu."""

    jumpToPerfumeRequested = Signal(int)  # perfume_id
    toastRequested = Signal(str)
    notesChanged = Signal()
    perfumeUpdated = Signal(int)  # perfume_id gdy zmieniono np. remaining_pct

    def __init__(
        self,
        get_all_perfumes_cb: Callable[[], list[Perfume]],
        get_all_notes_cb: Callable[[], list[PerfumeNoteEntry]] | None = None,
        *,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_all_perfumes = get_all_perfumes_cb
        self._get_all_notes = get_all_notes_cb
        self._palette = palette
        self._db: PerfumeDatabase | None = None
        self._cached_notes: list[PerfumeNoteEntry] = []
        self._cached_titles: dict[int, str] = {}
        self._cached_elapsed: dict[int, str] = {}
        self._cached_weather: dict[int, object] = {}
        self._last_rows: list[tuple[PerfumeNoteEntry, str, str]] = []  # (entry, title, elapsed)
        self._deleted_batches: list[list[tuple[PerfumeNoteEntry, object | None]]] = []
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self.apply_filters)
        self._selected_day: str = ""
        self._build_ui()

    def reset_for_profile_switch(self) -> None:
        self._search_timer.stop()
        self._cached_notes = []
        self._cached_titles = {}
        self._cached_elapsed = {}
        self._cached_weather = {}
        self._last_rows = []
        self._deleted_batches.clear()
        if hasattr(self, "_btn_undo_del"):
            self._btn_undo_del.hide()
        self._search_edit.blockSignals(True)
        self._search_edit.clear()
        self._search_edit.blockSignals(False)
        self._range_combo.blockSignals(True)
        self._range_combo.setCurrentIndex(1)
        self._range_combo.blockSignals(False)
        self._load_saved_range_pref()
        self._date_from_edit.hide()
        self._date_to_edit.hide()
        self._type_combo.blockSignals(True)
        self._type_combo.setCurrentIndex(0)
        self._type_combo.blockSignals(False)
        self._selected_day = ""
        self._day_filter_lbl.hide()
        self._btn_clear_day.hide()
        self._calendar.clear_selected_date()
        self._calendar.reset_to_today()
        self._calendar.set_activity({})
        if hasattr(self, "_btn_cal_span"):
            self._btn_cal_span.setChecked(False)
            self._btn_cal_span.setText("12 mies.")
            self._calendar.set_weeks(26)
        if hasattr(self, "_btn_cal_prev"):
            self._btn_cal_prev.setText("◀ Starsze (6 mies.)")
        if hasattr(self, "_calendar"):
            if hasattr(self._calendar, "set_day_details"):
                self._calendar.set_day_details({})
            if hasattr(self._calendar, "_focused_date"):
                self._calendar._focused_date = None
        if hasattr(self, "_rows_by_entry_id"):
            self._rows_by_entry_id.clear()
        if hasattr(self, "_btn_show_all_range"):
            self._btn_show_all_range.hide()
        today_qd = QDate.currentDate()
        self._date_from_edit.setDate(today_qd.addDays(-30))
        self._date_to_edit.setDate(today_qd)
        self._sync_calendar_nav_buttons()
        self._summary_lbl.setText("")
        self.table.setRowCount(0)
        self._update_action_buttons()

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._calendar.set_palette_theme(palette)

    def _range_pref_key(self) -> str:
        pid = getattr(self._db, "active_profile_id", None) if self._db is not None else None
        return f"wear_log_range_p{int(pid)}" if pid is not None else "wear_log_range"

    def _load_saved_range_pref(self) -> None:
        if self._db is None or not hasattr(self._db, "get_setting") or not hasattr(self, "_range_combo"):
            return
        raw = str(self._db.get_setting(self._range_pref_key(), "") or "").strip()
        if not raw:
            return
        target_val: object = 0 if raw == "all" else (int(raw) if raw.isdigit() else raw)
        if target_val == "custom":
            target_val = 30
        idx = self._range_combo.findData(target_val)
        if idx >= 0:
            self._range_combo.blockSignals(True)
            self._range_combo.setCurrentIndex(idx)
            self._range_combo.blockSignals(False)
            self._date_from_edit.setVisible(False)
            self._date_to_edit.setVisible(False)

    def _save_range_pref(self) -> None:
        if self._db is None or not hasattr(self._db, "set_setting"):
            return
        val = self._range_combo.currentData()
        if val == "custom":
            return
        tok = "all" if val == 0 else str(val)
        self._db.set_setting(self._range_pref_key(), tok)

    def _clear_filters(self) -> None:
        self._search_timer.stop()
        self._search_edit.blockSignals(True)
        self._search_edit.clear()
        self._search_edit.blockSignals(False)
        self._type_combo.blockSignals(True)
        self._type_combo.setCurrentIndex(0)
        self._type_combo.blockSignals(False)
        self._range_combo.blockSignals(True)
        self._range_combo.setCurrentIndex(1)
        self._range_combo.blockSignals(False)
        self._date_from_edit.hide()
        self._date_to_edit.hide()
        self._selected_day = ""
        self._day_filter_lbl.hide()
        self._btn_clear_day.hide()
        self._calendar.clear_selected_date()
        self._save_range_pref()
        self.apply_filters()

    def set_database(self, db: PerfumeDatabase | None) -> None:
        self._db = db
        has_db = db is not None
        self._btn_edit_entry.setVisible(has_db)
        self._btn_del_entry.setVisible(has_db)
        self._btn_add_wear.setVisible(has_db)
        if has_db:
            self._load_saved_range_pref()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 10, 6, 8)
        root.setSpacing(10)

        flt = QHBoxLayout()
        flt.setSpacing(8)

        self._range_combo = QComboBox()
        self._range_combo.addItem("Zakres: Ostatnie 7 dni", 7)
        self._range_combo.addItem("Zakres: Ostatnie 30 dni", 30)
        self._range_combo.addItem("Zakres: Ten miesiąc", "this_month")
        self._range_combo.addItem("Zakres: Ostatnie 90 dni", 90)
        self._range_combo.addItem("Zakres: Ten rok", "this_year")
        self._range_combo.addItem("Zakres: Zakres własny (od–do)", "custom")
        self._range_combo.addItem("Zakres: Wszystkie", 0)
        self._range_combo.setCurrentIndex(1)
        self._range_combo.currentIndexChanged.connect(self._on_range_changed)

        today_qd = QDate.currentDate()
        self._date_from_edit = QDateEdit(today_qd.addDays(-30))
        self._date_from_edit.setDisplayFormat("yyyy-MM-dd")
        self._date_from_edit.setCalendarPopup(True)
        install_no_wheel_without_focus(self._date_from_edit)
        self._date_from_edit.dateChanged.connect(self.apply_filters)
        self._date_from_edit.hide()

        self._date_to_edit = QDateEdit(today_qd)
        self._date_to_edit.setDisplayFormat("yyyy-MM-dd")
        self._date_to_edit.setCalendarPopup(True)
        install_no_wheel_without_focus(self._date_to_edit)
        self._date_to_edit.dateChanged.connect(self.apply_filters)
        self._date_to_edit.hide()

        self._type_combo = QComboBox()
        self._type_combo.addItem("Typ: Wszystkie wpisy", "")
        self._type_combo.addItem("📡 Projekcja i zanik", "proj_fade")
        self._type_combo.addItem("⚔️ Tylko z Areny Testów", "arena")
        self._type_combo.addItem("🌦 Z zapisaną pogodą", "weather")
        for t_key, t_lbl in NOTE_ENTRY_TYPES:
            self._type_combo.addItem(t_lbl, t_key)
        self._type_combo.currentIndexChanged.connect(self.apply_filters)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("🔎 Szukaj po nazwie perfuma lub treści notatki...")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.textChanged.connect(self._search_timer.start)

        self._btn_add_wear = QPushButton("＋ Zaloguj aplikację")
        self._btn_add_wear.setProperty("variant", "primary")
        self._btn_add_wear.setToolTip("Szybko dodaj dzisiejsze noszenie perfuma bezpośrednio z Dziennika")
        self._btn_add_wear.clicked.connect(self._on_quick_log_wear)

        self._btn_edit_entry = QPushButton("✎ Edytuj")
        self._btn_edit_entry.setToolTip("Edytuj zaznaczony wpis w dzienniku")
        self._btn_edit_entry.setEnabled(False)
        self._btn_edit_entry.clicked.connect(self._edit_selected_entry)
        self._btn_edit_entry.hide()

        self._btn_del_entry = QPushButton("🗑 Usuń")
        self._btn_del_entry.setProperty("variant", "danger")
        self._btn_del_entry.setToolTip("Usuń zaznaczone wpisy z dziennika [Delete]")
        self._btn_del_entry.setEnabled(False)
        self._btn_del_entry.clicked.connect(self._delete_selected_entry)
        self._btn_del_entry.hide()

        self._btn_undo_del = QPushButton("↩ Cofnij")
        self._btn_undo_del.setToolTip("Przywraca ostatnio usunięte wpisy wraz z zapisaną pogodą")
        self._btn_undo_del.clicked.connect(self._undo_last_delete)
        self._btn_undo_del.hide()

        self._btn_copy_md = QPushButton("📋 Kopiuj (Markdown)")
        self._btn_copy_md.setEnabled(False)
        self._btn_copy_md.clicked.connect(self._copy_markdown)

        self._btn_export_file = QPushButton("💾 Eksportuj...")
        self._btn_export_file.setEnabled(False)
        self._btn_export_file.setToolTip("Zapisuje przefiltrowany dziennik do pliku .md, .csv lub .json")
        self._btn_export_file.clicked.connect(self._export_filtered_file)

        self._btn_clear_filters = QPushButton("✕ Wyczyść filtry")
        self._btn_clear_filters.setToolTip("Resetuje wyszukiwarkę, typ wpisu, wybrany dzień i zakres czasu")
        self._btn_clear_filters.clicked.connect(self._clear_filters)
        self._btn_clear_filters.hide()

        flt.addWidget(self._range_combo)
        flt.addWidget(self._date_from_edit)
        flt.addWidget(self._date_to_edit)
        flt.addWidget(self._type_combo)
        flt.addWidget(self._search_edit, 1)
        flt.addWidget(self._btn_clear_filters)
        flt.addWidget(self._btn_add_wear)
        flt.addWidget(self._btn_edit_entry)
        flt.addWidget(self._btn_del_entry)
        flt.addWidget(self._btn_undo_del)
        flt.addWidget(self._btn_copy_md)
        flt.addWidget(self._btn_export_file)
        root.addLayout(flt)

        sum_row = QHBoxLayout()
        sum_row.setContentsMargins(0, 0, 0, 0)
        sum_row.setSpacing(8)
        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setProperty("muted", True)
        self._summary_lbl.setStyleSheet("font-size: 11.5px; background: transparent;")
        self._btn_show_all_range = QPushButton("Pokaż wszystkie")
        self._btn_show_all_range.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._btn_show_all_range.clicked.connect(self._on_show_all_range_clicked)
        self._btn_show_all_range.hide()
        sum_row.addWidget(self._summary_lbl, 1)
        sum_row.addWidget(self._btn_show_all_range)
        root.addLayout(sum_row)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Data i godzina", "Perfum", "Faza", "Od aplikacji", "Obserwacja / Notatka"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, 210)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)
        self.table.itemSelectionChanged.connect(self._update_action_buttons)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        QShortcut(
            QKeySequence("Delete"),
            self,
            activated=self._delete_selected_guarded,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )
        for seq in ("F2", "Ctrl+E"):
            QShortcut(
                QKeySequence(seq),
                self,
                activated=self._edit_selected_entry,
                context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
            )
        self._day_filter_row = QHBoxLayout()
        self._day_filter_lbl = set_plain_text_format(QLabel(""))
        self._day_filter_lbl.setProperty("tone", "accent")
        self._day_filter_lbl.setStyleSheet("font-size: 12px; font-weight: 700; background: transparent;")
        self._btn_clear_day = QPushButton("✕ Wyczyść filtr dnia")
        self._btn_clear_day.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._btn_clear_day.clicked.connect(self._clear_day_filter)
        self._day_filter_row.addWidget(self._day_filter_lbl)
        self._day_filter_row.addWidget(self._btn_clear_day)
        self._day_filter_row.addStretch()
        self._day_filter_lbl.hide()
        self._btn_clear_day.hide()
        root.addLayout(self._day_filter_row)

        self._calendar = WearCalendarHeatmap(palette=self._palette, parent=self)
        self._calendar.dateSelected.connect(self._on_calendar_date_selected)
        cal_nav = QHBoxLayout()
        cal_nav.setSpacing(6)
        self._btn_cal_prev = QPushButton("◀ Starsze (6 mies.)")
        self._btn_cal_prev.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._btn_cal_prev.clicked.connect(lambda: self._shift_calendar(-52 if (hasattr(self, "_btn_cal_span") and self._btn_cal_span.isChecked()) else -26))
        self._btn_cal_today = QPushButton("Dziś")
        self._btn_cal_today.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._btn_cal_today.clicked.connect(self._reset_calendar_today)
        self._btn_cal_next = QPushButton("Nowsze ▶")
        self._btn_cal_next.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._btn_cal_next.clicked.connect(lambda: self._shift_calendar(52 if (hasattr(self, "_btn_cal_span") and self._btn_cal_span.isChecked()) else 26))
        self._btn_cal_span = QPushButton("12 mies.")
        self._btn_cal_span.setCheckable(True)
        self._btn_cal_span.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._btn_cal_span.setToolTip("Przełącza widok heatmapy między 6 a 12 miesiącami")
        self._btn_cal_span.toggled.connect(self._on_calendar_span_toggled)
        self._cal_range_lbl = set_plain_text_format(QLabel(""))
        self._cal_range_lbl.setProperty("muted", True)
        self._cal_range_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._btn_cal_jump_entries = QPushButton("⤵ Skocz do wpisów")
        self._btn_cal_jump_entries.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._btn_cal_jump_entries.clicked.connect(self._on_jump_calendar_to_entries)
        self._btn_cal_jump_entries.hide()
        cal_nav.addWidget(self._btn_cal_prev)
        cal_nav.addWidget(self._btn_cal_today)
        cal_nav.addWidget(self._btn_cal_next)
        cal_nav.addWidget(self._btn_cal_span)
        cal_nav.addWidget(self._cal_range_lbl)
        cal_nav.addWidget(self._btn_cal_jump_entries)
        cal_nav.addStretch()
        root.addLayout(cal_nav)
        self._cal_scroll = QScrollArea()
        self._cal_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._cal_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._cal_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._cal_scroll.setWidgetResizable(False)
        self._cal_scroll.setWidget(self._calendar)
        self._calendar.resize(self._calendar.sizeHint())
        self._cal_scroll.setFixedHeight(self._calendar.sizeHint().height() + 18)
        root.addWidget(self._cal_scroll)
        self._sync_calendar_nav_buttons()
        def _scroll_cal_to_end() -> None:
            cal_scroll = getattr(self, "_cal_scroll", None)
            if cal_scroll is None:
                return
            try:
                sb = cal_scroll.horizontalScrollBar()
                sb.setValue(sb.maximum())
            except RuntimeError:
                pass

        QTimer.singleShot(0, _scroll_cal_to_end)
        root.addWidget(self.table, 1)

    def _sync_calendar_nav_buttons(self) -> None:
        if hasattr(self, "_btn_cal_next"):
            today = datetime.now(tz=UTC).astimezone().date()
            self._btn_cal_next.setEnabled(self._calendar.end_date() < today)
        if hasattr(self, "_cal_range_lbl"):
            gs, ge = self._calendar.date_range()
            gs_s = gs.strftime("%d.%m.%Y")
            ge_s = ge.strftime("%d.%m.%Y")
            in_win = sum(
                cnt
                for iso, cnt in self._calendar._counts.items()
                if gs.isoformat() <= iso <= ge.isoformat()
            )
            self._cal_range_lbl.setText(f"{gs_s} – {ge_s} · {in_win} wpisów w oknie")
            if hasattr(self, "_btn_cal_jump_entries"):
                self._btn_cal_jump_entries.setVisible(in_win == 0 and bool(self._calendar._counts))

    def _on_calendar_span_toggled(self, checked: bool) -> None:
        self._calendar.set_weeks(52 if checked else 26)
        self._btn_cal_span.setText("6 mies." if checked else "12 mies.")
        if hasattr(self, "_btn_cal_prev"):
            self._btn_cal_prev.setText("◀ Starsze (12 mies.)" if checked else "◀ Starsze (6 mies.)")
        self._sync_calendar_nav_buttons()
        if hasattr(self, "_cal_scroll"):
            self._cal_scroll.setFixedHeight(self._calendar.sizeHint().height() + 18)
            sb = self._cal_scroll.horizontalScrollBar()
            sb.setValue(sb.maximum())

    def _on_jump_calendar_to_entries(self) -> None:
        if not self._calendar._counts:
            return
        from datetime import date as _date  # noqa: PLC0415

        days_sorted = sorted(self._calendar._counts.keys())
        _gs, ge = self._calendar.date_range()
        target_iso = days_sorted[-1] if days_sorted[0] < ge.isoformat() else days_sorted[0]
        try:
            target_d = _date.fromisoformat(target_iso)
        except ValueError:
            return
        self._calendar.set_activity(self._calendar._counts, end_date=target_d)
        self._sync_calendar_nav_buttons()

    def _on_show_all_range_clicked(self) -> None:
        if self._selected_day:
            self._selected_day = ""
            self._day_filter_lbl.hide()
            self._btn_clear_day.hide()
            self._calendar.clear_selected_date()
        idx_all = self._range_combo.findData(0)
        if idx_all >= 0 and self._range_combo.currentIndex() != idx_all:
            self._skip_range_pref_save = True
            try:
                self._range_combo.setCurrentIndex(idx_all)
            finally:
                self._skip_range_pref_save = False
        else:
            self.apply_filters()

    def _shift_calendar(self, delta_weeks: int) -> None:
        self._calendar.shift_weeks(delta_weeks)
        self._sync_calendar_nav_buttons()

    def _reset_calendar_today(self) -> None:
        self._calendar.reset_to_today()
        self._sync_calendar_nav_buttons()
        if hasattr(self, "_cal_scroll"):
            sb = self._cal_scroll.horizontalScrollBar()
            sb.setValue(sb.maximum())

    def _on_range_changed(self) -> None:
        if self._selected_day:
            self._selected_day = ""
            self._day_filter_lbl.hide()
            self._btn_clear_day.hide()
            self._calendar.clear_selected_date()
        is_custom = self._range_combo.currentData() == "custom"
        self._date_from_edit.setVisible(is_custom)
        self._date_to_edit.setVisible(is_custom)
        if not getattr(self, "_skip_range_pref_save", False):
            self._save_range_pref()
        self.apply_filters()

    def _update_undo_button(self) -> None:
        if not hasattr(self, "_btn_undo_del"):
            return
        depth = len(self._deleted_batches)
        if depth > 1:
            self._btn_undo_del.setText(f"↩ Cofnij ({depth})")
        else:
            self._btn_undo_del.setText("↩ Cofnij")
        self._btn_undo_del.setVisible(depth > 0 and self._db is not None)

    def _update_action_buttons(self) -> None:
        sel = self._selected_entries()
        self._btn_edit_entry.setEnabled(len(sel) == 1 and self._db is not None)
        self._btn_del_entry.setEnabled(bool(sel) and self._db is not None)
        self._btn_del_entry.setText(f"🗑 Usuń ({len(sel)})" if len(sel) > 1 else "🗑 Usuń")
        self._update_undo_button()
        self._btn_copy_md.setEnabled(bool(self._last_rows))
        if hasattr(self, "_btn_export_file"):
            self._btn_export_file.setEnabled(bool(self._last_rows))

    def reload_data(self) -> None:
        """Ładuje wszystkie wpisy dziennika z bazy i wylicza czasy od aplikacji."""
        if self._get_all_notes is None:
            self._cached_notes = []
            self._cached_titles = {}
            self._cached_elapsed = {}
            return
        all_notes = self._get_all_notes()
        self._cached_titles = {int(p.id): p.display_title for p in self._get_all_perfumes() if p.id is not None}
        grouped: dict[int, list[PerfumeNoteEntry]] = {}
        for n in all_notes:
            grouped.setdefault(n.perfume_id, []).append(n)
        elapsed_by_note_id: dict[int, str] = {}
        for items in grouped.values():
            for entry, el in compute_note_timelines(items):
                if entry.id is not None:
                    elapsed_by_note_id[entry.id] = el
        self._cached_notes = sorted(all_notes, key=lambda e: (e.created_at or "", e.id or 0), reverse=True)
        self._cached_elapsed = elapsed_by_note_id
        self._cached_weather = (
            dict(self._db.get_wear_weather_map())
            if (self._db is not None and hasattr(self._db, "get_wear_weather_map"))
            else {}
        )
        day_counts: Counter[str] = Counter()
        for entry in self._cached_notes:
            dt = parse_note_timestamp(entry.created_at)
            if dt is not None:
                day_counts[dt.date().isoformat()] += 1
        self._calendar.set_activity(day_counts)

    def _on_calendar_date_selected(self, iso_date: str) -> None:
        self._selected_day = iso_date
        if iso_date:
            self._day_filter_lbl.setText(f"📅 Aktywny filtr dnia: {iso_date} (nadpisuje zakres dat powyżej)")
            self._day_filter_lbl.show()
            self._btn_clear_day.show()
        else:
            self._day_filter_lbl.hide()
            self._btn_clear_day.hide()
        self.apply_filters()

    def _clear_day_filter(self) -> None:
        self._calendar.clear_selected_date()
        self._on_calendar_date_selected("")

    def _on_quick_log_wear(self) -> None:
        if self._db is None:
            return
        all_p = [p for p in self._get_all_perfumes() if p.id is not None]
        perfumes = [p for p in all_p if p.list_type == "owned"]
        if not perfumes:
            perfumes = all_p
        if not perfumes:
            self.toastRequested.emit("Dodaj najpierw perfum do Kolekcji")
            return
        last_worn_pid: int | None = None
        for entry in self._cached_notes:
            if entry.entry_type == "start":
                last_worn_pid = int(entry.perfume_id)
                break
        if last_worn_pid is None and self._cached_notes:
            last_worn_pid = int(self._cached_notes[0].perfume_id)
        from src.ledger_analytics import resolve_sprays_per_wear  # noqa: PLC0415

        pid_prof = self._db.active_profile_id
        ded_key = f"auto_deduct_sprays_p{int(pid_prof)}" if pid_prof is not None else "auto_deduct_sprays"
        def_sprays = resolve_sprays_per_wear(self._db, pid_prof)
        def_deduct = self._db.get_setting(ded_key, "0").strip() == "1"
        dlg = _QuickWearLogDialog(
            perfumes,
            all_perfumes=all_p,
            default_iso_date=self._selected_day,
            last_worn_perfume_id=last_worn_pid,
            default_sprays=def_sprays,
            default_deduct=def_deduct,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.selected_perfume is None or dlg.selected_perfume.id is None:
            return
        perf = dlg.selected_perfume
        etype = dlg.selected_entry_type or "start"
        if etype == "start":
            parsed_target = parse_note_timestamp(dlg.created_at_iso)
            target_date = parsed_target.date() if parsed_target is not None else None
            target_day = target_date.isoformat() if target_date is not None else (dlg.created_at_iso or "")[:10]
            already_today = any(
                e.entry_type == "start"
                and int(e.perfume_id) == int(perf.id)
                and (
                    (e_dt := parse_note_timestamp(e.created_at)) is not None
                    and target_date is not None
                    and e_dt.date() == target_date
                )
                for e in self._cached_notes
            )
            if already_today:
                reply = show_plain_message(
                    self,
                    "Już zalogowano tego dnia",
                    f"Zapach „{perf.display_title}” ma już wpis aplikacji z dnia {target_day}. Dodać kolejny wpis?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            from src.ledger_analytics import sync_sprays_per_wear  # noqa: PLC0415

            sync_sprays_per_wear(self._db, int(dlg.sprays_count), pid_prof)
        default_msg = "Aplikacja" if etype == "start" else NOTE_ENTRY_TYPE_LABELS.get(etype, "Notatka")
        try:
            saved_note = self._db.add_perfume_note(
                int(perf.id),
                dlg.note_text or default_msg,
                entry_type=etype,
                created_at=dlg.created_at_iso,
            )
        except (ValueError, Exception) as exc:  # noqa: BLE001 — bezpieczna granica slotu UI
            self.toastRequested.emit(f"⚠ Nie udało się zapisać aplikacji: {exc}")
            return
        ded_part = ""
        undo_meta: tuple[int, int | None, bool, dict[str, object]] | None = None
        if etype == "start" and dlg.deduct_from_pct and perf.list_type == "owned":
            from src.ledger_analytics import (  # noqa: PLC0415
                apply_spray_deduction,
                restore_bottle_ml_accumulators,  # noqa: F401
                snapshot_bottle_ml_accumulators,
            )

            perf_before = self._db.get_perfume(int(perf.id))
            prev_pct = perf_before.remaining_pct if perf_before is not None else None
            prev_acc = snapshot_bottle_ml_accumulators(self._db, int(perf.id))
            pct_changed, info_txt = apply_spray_deduction(self._db, int(perf.id), int(dlg.sprays_count))
            undo_meta = (int(perf.id), prev_pct, bool(pct_changed), prev_acc)
            if info_txt:
                ded_part = f" · {info_txt}"
            if pct_changed:
                self.perfumeUpdated.emit(int(perf.id))
        if saved_note is not None and saved_note.id is not None:
            self._deleted_batches.append(("add", int(saved_note.id), undo_meta))  # type: ignore[arg-type]
            self._update_undo_button()
        self.refresh()
        self.notesChanged.emit()
        phase_lbl = NOTE_ENTRY_TYPE_LABELS.get(etype, etype)
        self.toastRequested.emit(f"🧴 Zalogowano ({phase_lbl}): {perf.display_title}{ded_part} (Ctrl+Z aby cofnąć)")

    def _compute_streak_days(self, notes: list[PerfumeNoteEntry] | None = None) -> int:
        owned_ids = {int(p.id) for p in self._get_all_perfumes() if p.id is not None and p.list_type == "owned"}
        today = datetime.now(tz=UTC).astimezone().date()
        active_days: set[str] = set()
        for entry in (notes if notes is not None else self._cached_notes):
            if entry.entry_type != "start":
                continue
            if owned_ids and int(entry.perfume_id) not in owned_ids:
                continue
            dt = parse_note_timestamp(entry.created_at)
            if dt is not None and dt.date() <= today:
                active_days.add(dt.date().isoformat())
        if not active_days:
            return 0
        cur = today if today.isoformat() in active_days else (today - timedelta(days=1))
        streak = 0
        while cur.isoformat() in active_days:
            streak += 1
            cur -= timedelta(days=1)
        return streak

    def refresh(self) -> None:
        self.reload_data()
        self.apply_filters()

    def apply_filters(self) -> None:
        if self._get_all_notes is None:
            self.table.setRowCount(0)
            self._last_rows = []
            self._summary_lbl.setText("Brak podłączonej bazy dziennika notatek.")
            self._update_action_buttons()
            return

        range_val = self._range_combo.currentData()
        if hasattr(self, "_btn_clear_filters"):
            has_flt = bool(
                self._search_edit.text().strip()
                or self._type_combo.currentData()
                or self._selected_day
                or range_val != 30
            )
            self._btn_clear_filters.setVisible(has_flt)
        now_local = datetime.now(tz=UTC).astimezone().replace(tzinfo=None)
        today_local = now_local.date()
        date_from_py = None
        date_to_py = None
        if isinstance(range_val, int) and range_val > 0:
            date_from_py = today_local - timedelta(days=range_val)
            date_to_py = today_local
        elif range_val == "this_month":
            date_from_py = today_local.replace(day=1)
            date_to_py = today_local
        elif range_val == "this_year":
            date_from_py = today_local.replace(month=1, day=1)
            date_to_py = today_local
        elif range_val == "custom":
            date_from_py = self._date_from_edit.date().toPython()
            date_to_py = self._date_to_edit.date().toPython()
            if date_from_py > date_to_py:
                date_from_py, date_to_py = date_to_py, date_from_py
        type_flt = str(self._type_combo.currentData() or "")
        raw_query_txt = self._search_edit.text().strip()
        from src.collection_filter import matches_parsed_query  # noqa: PLC0415

        rows: list[tuple[PerfumeNoteEntry, str, str]] = []
        matching_no_range: list[PerfumeNoteEntry] = []
        for entry in self._cached_notes:
            if type_flt == "proj_fade":
                if entry.entry_type not in ("projection", "fade", "drydown"):
                    continue
            elif type_flt == "arena":
                if entry.session_id is None:
                    continue
            elif type_flt == "weather":
                if entry.id is None or int(entry.id) not in self._cached_weather:
                    continue
            elif type_flt and entry.entry_type != type_flt:
                continue
            title = self._cached_titles.get(entry.perfume_id, f"Perfum #{entry.perfume_id}")
            w_snap_search = self._cached_weather.get(int(entry.id)) if entry.id is not None else None
            w_text = ""
            if w_snap_search is not None:
                w_text = f" {getattr(w_snap_search, 'condition', '')} {getattr(w_snap_search, 'location_name', '')}"
            if raw_query_txt and not matches_parsed_query(f"{title} {entry.content or ''}{w_text}", raw_query_txt):
                continue
            matching_no_range.append(entry)
            dt = parse_note_timestamp(entry.created_at)
            if self._selected_day:
                if dt is None or dt.date().isoformat() != self._selected_day:
                    continue
            elif date_from_py is not None or date_to_py is not None:
                if dt is None:
                    continue
                if date_from_py is not None and dt.date() < date_from_py:
                    continue
                if date_to_py is not None and dt.date() > date_to_py:
                    continue
            el = self._cached_elapsed.get(entry.id or -1, "")
            rows.append((entry, title, el))

        prev_scroll = self.table.verticalScrollBar().value()
        prev_sel = self._selected_entry()
        prev_entry_id = prev_sel[0].id if prev_sel is not None else None
        self._last_rows = rows
        # Heatmapa i passa korzystają z pełnej historii pasującej do typu/frazy (bez przycinania przez zakres 30 dni!)
        day_counts: Counter[str] = Counter()
        day_names: dict[str, list[str]] = {}
        titles_by_id = dict(self._cached_titles)
        for entry in matching_no_range:
            dt = parse_note_timestamp(entry.created_at)
            if dt is not None:
                iso_d = dt.date().isoformat()
                day_counts[iso_d] += 1
                nm = titles_by_id.get(int(entry.perfume_id), "")
                if nm and nm not in day_names.setdefault(iso_d, []):
                    day_names[iso_d].append(nm)
        self._calendar.set_activity(day_counts)
        if hasattr(self._calendar, "set_day_details"):
            self._calendar.set_day_details(day_names)
        self._sync_calendar_nav_buttons()
        if rows:
            if hasattr(self, "_btn_show_all_range"):
                self._btn_show_all_range.hide()
            starts_counter = Counter(title for entry, title, _el in rows if entry.entry_type == "start")
            top_part = ""
            if starts_counter:
                top_items = [f"{nm} ({cnt}×)" for nm, cnt in starts_counter.most_common(3)]
                top_part = " · Top: " + ", ".join(top_items)
            streak = self._compute_streak_days(self._cached_notes)
            streak_part = f" · 🔥 Passa (cały dziennik): {streak} {pl_plural(streak, 'dzień', 'dni', 'dni')}" if streak >= 2 else ""
            entry_word = pl_plural(len(rows), "wpis", "wpisy", "wpisów")
            self._summary_lbl.setText(
                f"Wyświetlono {len(rows)} {entry_word}{top_part}{streak_part} (dwuklik przechodzi do perfuma)."
            )
        else:
            if matching_no_range:
                self._summary_lbl.setText(
                    f"Brak wpisów w wybranym zakresie (znaleziono {len(matching_no_range)} wpisów poza zakresem — przełącz na „Wszystkie”)."
                )
                if hasattr(self, "_btn_show_all_range"):
                    self._btn_show_all_range.show()
            else:
                self._summary_lbl.setText(
                    "Brak wpisów w wybranym zakresie — użyj „🧴 Start aplikacji” w panelu szczegółów lub Arenie Testów."
                )
                if hasattr(self, "_btn_show_all_range"):
                    self._btn_show_all_range.hide()

        self._rows_by_entry_id: dict[int, tuple[PerfumeNoteEntry, str, str]] = {}
        for rec in rows:
            if rec[0].id is not None:
                self._rows_by_entry_id[int(rec[0].id)] = rec

        self.table.setSortingEnabled(False)
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(rows))
            restored_row = -1
            for r_idx, (entry, title, el) in enumerate(rows):
                if prev_entry_id is not None and entry.id == prev_entry_id:
                    restored_row = r_idx
                dt = parse_note_timestamp(entry.created_at)
                ts_txt = dt.strftime("%d.%m.%Y %H:%M") if dt else (entry.created_at or "")[:16].replace("T", " ")
                ts_sort = dt.isoformat() if dt is not None else (entry.created_at or "")
                ts_it = _WearSortItem(ts_txt, ts_sort)
                ts_it.setData(Qt.ItemDataRole.UserRole, entry.perfume_id)
                ts_it.setData(Qt.ItemDataRole.UserRole + 1, int(entry.id) if entry.id is not None else None)
                ts_it.setData(Qt.ItemDataRole.UserRole + 2, r_idx)

                p_it = QTableWidgetItem(title)
                p_it.setToolTip(plain_tooltip(title))
                phase_txt = NOTE_ENTRY_TYPE_LABELS.get(entry.entry_type, "📝 Notatka")
                if entry.session_id is not None:
                    phase_txt += " (⚔️)"
                ph_it = QTableWidgetItem(phase_txt)
                el_it = _WearSortItem(el or "—", _elapsed_to_minutes(el))
                el_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                body_txt = entry.content or ""
                w_snap = self._cached_weather.get(int(entry.id)) if entry.id is not None else None
                if w_snap is not None:
                    w_icon = "🌧" if "deszcz" in str(getattr(w_snap, "condition", "")).lower() else "🌡"
                    cond_txt = f" {w_snap.condition}" if getattr(w_snap, "condition", "") else ""  # type: ignore[attr-defined]
                    hum_val = getattr(w_snap, "humidity_pct", None)
                    hum_txt = f" {round(float(hum_val))}%" if hum_val is not None else ""
                    loc_txt = f" {w_snap.location_name}" if getattr(w_snap, "location_name", "") else ""  # type: ignore[attr-defined]
                    w_badge = f"[{w_icon} {w_snap.temp_c:.1f}°C{hum_txt}{cond_txt}{loc_txt}]"  # type: ignore[attr-defined]
                    body_txt = f"{w_badge} {body_txt}".strip()
                txt_it = QTableWidgetItem(body_txt)
                if body_txt:
                    txt_it.setToolTip(plain_tooltip(body_txt))

                self.table.setItem(r_idx, 0, ts_it)
                self.table.setItem(r_idx, 1, p_it)
                self.table.setItem(r_idx, 2, ph_it)
                self.table.setItem(r_idx, 3, el_it)
                self.table.setItem(r_idx, 4, txt_it)
            if restored_row >= 0:
                self.table.selectRow(restored_row)
            sb = self.table.verticalScrollBar()
            if prev_scroll > 0 and sb.maximum() > 0:
                sb.setValue(min(prev_scroll, sb.maximum()))
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.setSortingEnabled(True)
        self._update_action_buttons()

    def _row_record(self, visual_row: int) -> tuple[PerfumeNoteEntry, str, str] | None:
        it = self.table.item(visual_row, 0)
        if it is not None:
            eid = it.data(Qt.ItemDataRole.UserRole + 1)
            by_id = getattr(self, "_rows_by_entry_id", {})
            if isinstance(eid, int) and eid in by_id:
                return by_id[eid]
            orig_idx = it.data(Qt.ItemDataRole.UserRole + 2)
            if isinstance(orig_idx, int) and 0 <= orig_idx < len(self._last_rows):
                return self._last_rows[orig_idx]
        if 0 <= visual_row < len(self._last_rows):
            return self._last_rows[visual_row]
        return None

    def _selected_entries(self) -> list[tuple[PerfumeNoteEntry, str]]:
        sm = self.table.selectionModel()
        if sm is None:
            return []
        out: list[tuple[PerfumeNoteEntry, str]] = []
        for row in sorted({idx.row() for idx in sm.selectedRows()}):
            rec = self._row_record(row)
            if rec is not None:
                entry, title, _el = rec
                out.append((entry, title))
        return out

    def _selected_entry(self) -> tuple[PerfumeNoteEntry, str] | None:
        row = self.table.currentRow()
        if row >= 0:
            rec = self._row_record(row)
            if rec is not None:
                entry, title, _el = rec
                return entry, title
        sel = self._selected_entries()
        return sel[0] if sel else None

    def focus_search(self) -> None:
        self._search_edit.setFocus()
        self._search_edit.selectAll()

    def _delete_selected_guarded(self) -> None:
        from PySide6.QtWidgets import QApplication  # noqa: PLC0415

        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit):
            fw.del_()
            return
        self._delete_selected_entry()

    def _undo_last_delete_guarded(self) -> None:
        from PySide6.QtWidgets import QApplication  # noqa: PLC0415

        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit):
            fw.undo()
            return
        self._undo_last_delete()

    def _edit_selected_entry(self) -> None:
        if self._db is None:
            return
        sel_all = self._selected_entries()
        if len(sel_all) > 1:
            self.toastRequested.emit("Zaznacz dokładnie jeden wpis, aby go edytować")
            return
        sel = self._selected_entry()
        if sel is None or sel[0].id is None:
            self.toastRequested.emit("Zaznacz wpis w tabeli, aby go edytować")
            return
        entry, _title = sel
        from dataclasses import replace  # noqa: PLC0415

        from src.collection_filter import format_perfume_picker_label  # noqa: PLC0415

        prev_snapshot = replace(entry)
        candidates = [(int(p.id), format_perfume_picker_label(p)) for p in self._get_all_perfumes() if p.id is not None]
        dlg = EditNoteEntryDialog(entry, perfume_candidates=candidates, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._db.update_perfume_note(
                int(entry.id),
                dlg.edited_content,
                entry_type=dlg.edited_type,
                created_at=dlg.edited_created_at,
                perfume_id=dlg.edited_perfume_id if dlg.perfume_changed else None,
                clear_session_link=dlg.clear_session_link,
            )
            self._deleted_batches.append(("edit", prev_snapshot))  # type: ignore[arg-type]
            self._update_undo_button()
            self.refresh()
            self.notesChanged.emit()
            if dlg.perfume_changed:
                self.toastRequested.emit("✓ Przepięto wpis na inny zapach (pogoda zachowana · Ctrl+Z aby cofnąć)")
            else:
                self.toastRequested.emit("✓ Zaktualizowano wpis w dzienniku (Ctrl+Z aby cofnąć)")

    def _delete_selected_entry(self, *, confirm: bool = True) -> None:
        if self._db is None:
            return
        sel_list = [(e, t) for e, t in self._selected_entries() if e.id is not None]
        if not sel_list:
            self.toastRequested.emit("Zaznacz wpis w tabeli, aby go usunąć")
            return
        if confirm:
            if len(sel_list) == 1:
                entry, title = sel_list[0]
                msg = f"Czy na pewno usunąć wpis dla „{title}”?\n\n„{(entry.content or '')[:120]}”"
            else:
                w_word = pl_plural(len(sel_list), "wpis", "wpisy", "wpisów")
                msg = f"Czy na pewno usunąć {len(sel_list)} zaznaczone {w_word} z dziennika?"
            reply = show_plain_message(
                self,
                "Usuń wpisy z dziennika",
                msg,
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        batch: list[tuple[PerfumeNoteEntry, object | None]] = []
        for entry, _title in sel_list:
            nid = int(entry.id)  # type: ignore[arg-type]
            w_snap = self._cached_weather.get(nid)
            batch.append((entry, w_snap))
            self._db.delete_perfume_note(nid)
        if batch:
            self._deleted_batches.append(batch)
        self.refresh()
        self.notesChanged.emit()
        if len(batch) == 1:
            self.toastRequested.emit("🗑 Usunięto wpis z dziennika (możesz użyć „↩ Cofnij”)")
        else:
            w_word = pl_plural(len(batch), "wpis", "wpisy", "wpisów")
            self.toastRequested.emit(f"🗑 Usunięto {len(batch)} {w_word} z dziennika (możesz użyć „↩ Cofnij”)")

    def _undo_last_delete(self) -> None:
        if self._db is None or not self._deleted_batches:
            return
        raw_batch = self._deleted_batches.pop()
        if isinstance(raw_batch, tuple) and len(raw_batch) >= 2 and raw_batch[0] == "edit":
            prev_ent = raw_batch[1]
            if isinstance(prev_ent, PerfumeNoteEntry) and prev_ent.id is not None:
                self._db.update_perfume_note(
                    int(prev_ent.id),
                    prev_ent.content,
                    entry_type=prev_ent.entry_type,
                    created_at=prev_ent.created_at,
                    perfume_id=int(prev_ent.perfume_id),
                    clear_session_link=False,
                )
                if prev_ent.session_id is not None and hasattr(self._db, "_conn"):
                    try:
                        with self._db._conn:
                            self._db._conn.execute(
                                "UPDATE perfume_notes SET session_id = ? WHERE id = ?",
                                (int(prev_ent.session_id), int(prev_ent.id)),
                            )
                    except Exception:  # noqa: BLE001
                        pass
            self._update_undo_button()
            self.refresh()
            self.notesChanged.emit()
            self.toastRequested.emit("↩ Cofnięto edycję wpisu w dzienniku")
            return
        if isinstance(raw_batch, tuple) and len(raw_batch) == 3 and raw_batch[0] == "add":
            added_id = int(raw_batch[1])
            pid_prev_pct = raw_batch[2]
            self._db.delete_perfume_note(added_id)
            if isinstance(pid_prev_pct, tuple) and len(pid_prev_pct) == 4:
                tgt_pid, old_pct, pct_changed, prev_acc = pid_prev_pct
                if isinstance(tgt_pid, int):
                    if isinstance(prev_acc, dict):
                        from src.ledger_analytics import restore_bottle_ml_accumulators  # noqa: PLC0415

                        restore_bottle_ml_accumulators(self._db, tgt_pid, prev_acc)
                    if pct_changed:
                        self._db.update_user_fields(tgt_pid, remaining_pct=old_pct, update_remaining_pct=True)
                        self.perfumeUpdated.emit(tgt_pid)
            elif isinstance(pid_prev_pct, tuple) and len(pid_prev_pct) == 2:
                tgt_pid, old_pct = pid_prev_pct
                if isinstance(tgt_pid, int):
                    self._db.update_user_fields(tgt_pid, remaining_pct=old_pct, update_remaining_pct=True)
                    self.perfumeUpdated.emit(tgt_pid)
            self._update_undo_button()
            self.refresh()
            self.notesChanged.emit()
            self.toastRequested.emit("↩ Cofnięto dodanie wpisu w dzienniku")
            return
        batch = raw_batch
        restored = 0
        for entry, w_snap in batch:
            try:
                saved = self._db.add_perfume_note(
                    int(entry.perfume_id),
                    entry.content,
                    entry_type=entry.entry_type,
                    created_at=entry.created_at,
                    session_id=entry.session_id,
                )
            except ValueError:
                try:
                    saved = self._db.add_perfume_note(
                        int(entry.perfume_id),
                        entry.content,
                        entry_type=entry.entry_type,
                        created_at=entry.created_at,
                        session_id=None,
                    )
                except ValueError:
                    continue
            restored += 1
            if w_snap is not None and saved.id is not None and hasattr(self._db, "record_wear_weather"):
                self._db.record_wear_weather(
                    int(saved.id),
                    float(getattr(w_snap, "temp_c", 0.0)),
                    humidity_pct=getattr(w_snap, "humidity_pct", None),
                    condition=str(getattr(w_snap, "condition", "") or ""),
                    location_name=str(getattr(w_snap, "location_name", "") or ""),
                )
        self.refresh()
        self.notesChanged.emit()
        w_word = pl_plural(restored, "wpis", "wpisy", "wpisów")
        self.toastRequested.emit(f"↩ Przywrócono {restored} {w_word} dziennika")

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        it = self.table.item(row, 0)
        if it is None:
            return
        pid = it.data(Qt.ItemDataRole.UserRole)
        if isinstance(pid, int):
            self.jumpToPerfumeRequested.emit(pid)

    def _show_table_context_menu(self, pos) -> None:
        sel = self._selected_entries()
        if not sel:
            return
        menu = QMenu(self)
        act_jump = menu.addAction("👁 Pokaż zapach")
        act_flt = menu.addAction("🔎 Filtruj dziennik po tym zapachu")
        act_flt.setEnabled(len(sel) == 1)
        act_wear = menu.addAction("🧴 Zaloguj aplikację dzisiaj")
        act_wear.setEnabled(len(sel) == 1 and self._db is not None)
        menu.addSeparator()
        act_edit = menu.addAction("✎ Edytuj wpis (F2)")
        act_edit.setEnabled(len(sel) == 1 and self._db is not None)
        act_del = menu.addAction(f"🗑 Usuń ({len(sel)}) [Delete]")
        act_del.setEnabled(self._db is not None)
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == act_jump:
            self.jumpToPerfumeRequested.emit(int(sel[0][0].perfume_id))
        elif chosen == act_flt:
            self._search_timer.stop()
            raw_t = sel[0][1].strip()
            safe_q = f'"{raw_t}"' if any(tok.startswith("-") for tok in raw_t.split()) else raw_t
            self._search_edit.setText(safe_q)
            self.apply_filters()
        elif chosen == act_wear and self._db is not None:
            from datetime import UTC, datetime  # noqa: PLC0415

            pid = int(sel[0][0].perfume_id)
            title = sel[0][1]
            today_d = datetime.now(tz=UTC).astimezone().date()
            already_today = any(
                e.entry_type == "start"
                and int(e.perfume_id) == pid
                and (e_dt := parse_note_timestamp(e.created_at)) is not None
                and e_dt.date() == today_d
                for e in self._cached_notes
            )
            if already_today:
                reply = show_plain_message(
                    self,
                    "Już zalogowano tego dnia",
                    f"Zapach „{title}” ma już wpis aplikacji z dnia {today_d.isoformat()}. Dodać kolejny wpis?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            saved_n = self._db.add_perfume_note(pid, "Aplikacja zapachu", entry_type="start")
            ded_msg = ""
            undo_pct_info: tuple[int, int | None, bool, dict[str, object]] | None = None
            pid_prof = self._db.active_profile_id
            ded_key = f"auto_deduct_sprays_p{int(pid_prof)}" if pid_prof is not None else "auto_deduct_sprays"
            if self._db.get_setting(ded_key, self._db.get_setting("auto_deduct_sprays", "0")).strip() == "1":
                from src.ledger_analytics import (  # noqa: PLC0415
                    apply_spray_deduction,
                    resolve_sprays_per_wear,
                    snapshot_bottle_ml_accumulators,
                )

                perf_before = self._db.get_perfume(pid)
                if perf_before is not None and perf_before.list_type == "owned":
                    prev_pct = perf_before.remaining_pct
                    prev_acc = snapshot_bottle_ml_accumulators(self._db, pid)
                    n_sprays = resolve_sprays_per_wear(self._db, pid_prof)
                    pct_changed, info_txt = apply_spray_deduction(self._db, pid, n_sprays)
                    undo_pct_info = (pid, prev_pct, bool(pct_changed), prev_acc)
                    if info_txt:
                        ded_msg = f" · {info_txt}"
                    if pct_changed:
                        self.perfumeUpdated.emit(pid)
            if saved_n.id is not None:
                self._deleted_batches.append(("add", int(saved_n.id), undo_pct_info))  # type: ignore[arg-type]
                self._update_undo_button()
            self.refresh()
            self.notesChanged.emit()
            self.toastRequested.emit(f"🧴 Zalogowano dzisiejszą aplikację: {title}{ded_msg} (Ctrl+Z aby cofnąć)")
        elif chosen == act_edit:
            self._edit_selected_entry()
        elif chosen == act_del:
            self._delete_selected_entry()

    def _ordered_visible_rows(self) -> list[tuple[PerfumeNoteEntry, str, str]]:
        out: list[tuple[PerfumeNoteEntry, str, str]] = []
        for r in range(self.table.rowCount()):
            rec = self._row_record(r)
            if rec is not None:
                out.append(rec)
        return out or list(self._last_rows)

    def _build_markdown_text(self) -> str:
        lines = [
            "# Dziennik Noszenia Perfum",
            "",
            "| Data i godzina | Perfum | Faza | Od aplikacji | Obserwacja |",
            "|---|---|---|---:|---|",
        ]
        for entry, title, el in self._ordered_visible_rows():
            dt = parse_note_timestamp(entry.created_at)
            ts_txt = dt.strftime("%d.%m.%Y %H:%M") if dt else entry.created_at
            ph = NOTE_ENTRY_TYPE_LABELS.get(entry.entry_type, "Notatka")
            if entry.session_id is not None:
                ph += " (⚔️)"
            body = entry.content or ""
            w_snap = self._cached_weather.get(int(entry.id)) if entry.id is not None else None
            if w_snap is not None:
                w_icon = "🌧" if "deszcz" in str(getattr(w_snap, "condition", "")).lower() else "🌡"
                cond_txt = f" {w_snap.condition}" if getattr(w_snap, "condition", "") else ""  # type: ignore[attr-defined]
                hum_val = getattr(w_snap, "humidity_pct", None)
                hum_txt = f" {round(float(hum_val))}%" if hum_val is not None else ""
                loc_txt = f" {w_snap.location_name}" if getattr(w_snap, "location_name", "") else ""  # type: ignore[attr-defined]
                body = f"[{w_icon} {w_snap.temp_c:.1f}°C{hum_txt}{cond_txt}{loc_txt}] {body}".strip()  # type: ignore[attr-defined]
            safe_title = title.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
            safe_content = body.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
            lines.append(f"| {ts_txt} | {safe_title} | {ph} | {el or '—'} | {safe_content} |")
        return "\n".join(lines)

    def _copy_markdown(self) -> None:
        if not self._last_rows:
            self.toastRequested.emit("Brak wpisów do skopiowania")
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._build_markdown_text())
            entry_word = pl_plural(len(self._last_rows), "wpis", "wpisy", "wpisów")
            self.toastRequested.emit(f"✓ Skopiowano {len(self._last_rows)} {entry_word} dziennika (Markdown)")

    def _build_json_payload(self) -> list[dict]:
        rows: list[dict] = []
        for entry, title, el in self._ordered_visible_rows():
            w_snap = self._cached_weather.get(int(entry.id)) if entry.id is not None else None
            weather_obj = (
                {
                    "temp_c": float(w_snap.temp_c),  # type: ignore[attr-defined]
                    "humidity_pct": float(w_snap.humidity_pct) if getattr(w_snap, "humidity_pct", None) is not None else None,  # type: ignore[attr-defined]
                    "condition": str(getattr(w_snap, "condition", "") or ""),
                    "location_name": str(getattr(w_snap, "location_name", "") or ""),
                }
                if w_snap is not None
                else None
            )
            rows.append(
                {
                    "id": entry.id,
                    "perfume_id": int(entry.perfume_id),
                    "perfume_name": title,
                    "entry_type": entry.entry_type,
                    "phase_label": NOTE_ENTRY_TYPE_LABELS.get(entry.entry_type, "Notatka"),
                    "created_at": entry.created_at,
                    "elapsed": el or "",
                    "session_id": entry.session_id,
                    "content": entry.content or "",
                    "weather": weather_obj,
                }
            )
        return rows

    def _export_filtered_file(self) -> None:
        import csv  # noqa: PLC0415
        import json  # noqa: PLC0415
        from pathlib import Path  # noqa: PLC0415

        if not self._last_rows:
            return
        path, sel_flt = QFileDialog.getSaveFileName(
            self,
            "Eksportuj dziennik noszenia",
            "dziennik_noszenia.md",
            "Markdown (*.md);;CSV (*.csv);;JSON (*.json)",
        )
        if not path:
            return
        out = Path(path)
        suf = out.suffix.lower()
        flt_low = sel_flt.lower()
        is_json = suf == ".json" or ("json" in flt_low and suf not in (".md", ".csv"))
        is_csv = (not is_json) and (suf == ".csv" or ("csv" in flt_low and suf != ".md"))
        if is_json and suf != ".json":
            out = out.with_suffix(".json")
        elif is_csv and suf != ".csv":
            out = out.with_suffix(".csv")
        elif not is_json and not is_csv and suf != ".md":
            out = out.with_suffix(".md")
        try:
            if is_json:
                out.write_text(
                    json.dumps(self._build_json_payload(), ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            elif is_csv:
                from src.text_utils import sanitize_csv_cell  # noqa: PLC0415

                with out.open("w", encoding="utf-8-sig", newline="") as fh:
                    w = csv.writer(fh, delimiter=";")
                    w.writerow(["Data_i_godzina", "Perfum", "Faza", "Od_aplikacji", "Arena", "Pogoda", "Obserwacja"])
                    for entry, title, el in self._ordered_visible_rows():
                        dt = parse_note_timestamp(entry.created_at)
                        ts_txt = dt.strftime("%Y-%m-%d %H:%M") if dt else entry.created_at
                        w_snap = self._cached_weather.get(int(entry.id)) if entry.id is not None else None
                        hum_val = getattr(w_snap, "humidity_pct", None) if w_snap is not None else None
                        hum_txt = f"{round(float(hum_val))}%" if hum_val is not None else ""
                        loc_txt = str(getattr(w_snap, "location_name", "") or "") if w_snap is not None else ""
                        w_txt = (
                            " ".join(
                                x
                                for x in (
                                    f"{w_snap.temp_c:.1f}C",  # type: ignore[attr-defined]
                                    hum_txt,
                                    str(getattr(w_snap, "condition", "") or ""),
                                    loc_txt,
                                )
                                if x
                            )
                            if w_snap is not None
                            else ""
                        )
                        w.writerow([
                            sanitize_csv_cell(ts_txt),
                            sanitize_csv_cell(title),
                            sanitize_csv_cell(NOTE_ENTRY_TYPE_LABELS.get(entry.entry_type, "Notatka")),
                            sanitize_csv_cell(el or ""),
                            "tak" if entry.session_id is not None else "nie",
                            sanitize_csv_cell(w_txt),
                            sanitize_csv_cell(entry.content or ""),
                        ])
            else:
                out.write_text(self._build_markdown_text(), encoding="utf-8")
            self.toastRequested.emit(f"✓ Zapisano dziennik do {out.name}")
        except OSError as exc:
            self.toastRequested.emit(f"⚠ Błąd zapisu pliku: {exc}")
