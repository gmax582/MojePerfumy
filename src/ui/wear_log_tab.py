"""Globalny widok „📅 Dziennik noszenia” — chronologiczna historia aplikacji i notatek ze wszystkich perfum."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.models import (
    NOTE_ENTRY_TYPE_LABELS,
    Perfume,
    PerfumeNoteEntry,
    compute_note_timelines,
    parse_note_timestamp,
)
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import EditNoteEntryDialog, WearCalendarHeatmap, plain_tooltip, set_plain_text_format, show_plain_message

if TYPE_CHECKING:
    from src.database import PerfumeDatabase


class WearLogTab(QWidget):
    """Chronologiczna tabela wszystkich wpisów dziennika noszenia i projekcji w aktywnym profilu."""

    jumpToPerfumeRequested = Signal(int)  # perfume_id
    toastRequested = Signal(str)
    notesChanged = Signal()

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
        self._last_rows: list[tuple[PerfumeNoteEntry, str, str]] = []  # (entry, title, elapsed)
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
        self._last_rows = []
        self._search_edit.blockSignals(True)
        self._search_edit.clear()
        self._search_edit.blockSignals(False)
        self._range_combo.blockSignals(True)
        self._range_combo.setCurrentIndex(1)
        self._range_combo.blockSignals(False)
        self._type_combo.blockSignals(True)
        self._type_combo.setCurrentIndex(0)
        self._type_combo.blockSignals(False)
        self._selected_day = ""
        self._day_filter_lbl.hide()
        self._btn_clear_day.hide()
        self._calendar.clear_selected_date()
        self._calendar.set_activity({})
        self._summary_lbl.setText("")
        self.table.setRowCount(0)
        self._update_action_buttons()

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._calendar.set_palette_theme(palette)

    def set_database(self, db: PerfumeDatabase | None) -> None:
        self._db = db
        has_db = db is not None
        self._btn_edit_entry.setVisible(has_db)
        self._btn_del_entry.setVisible(has_db)
        self._btn_add_wear.setVisible(has_db)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 10, 6, 8)
        root.setSpacing(10)

        flt = QHBoxLayout()
        flt.setSpacing(8)

        self._range_combo = QComboBox()
        self._range_combo.addItem("Zakres: Ostatnie 7 dni", 7)
        self._range_combo.addItem("Zakres: Ostatnie 30 dni", 30)
        self._range_combo.addItem("Zakres: Wszystkie", 0)
        self._range_combo.setCurrentIndex(1)
        self._range_combo.currentIndexChanged.connect(self.apply_filters)

        self._type_combo = QComboBox()
        self._type_combo.addItem("Typ: Wszystkie wpisy", "")
        self._type_combo.addItem("🧴 Tylko starty aplikacji", "start")
        self._type_combo.addItem("📡 Projekcja i zanik", "proj_fade")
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
        self._btn_del_entry.setToolTip("Usuń zaznaczony wpis z dziennika [Delete]")
        self._btn_del_entry.setEnabled(False)
        self._btn_del_entry.clicked.connect(self._delete_selected_entry)
        self._btn_del_entry.hide()

        self._btn_copy_md = QPushButton("📋 Kopiuj (Markdown)")
        self._btn_copy_md.setEnabled(False)
        self._btn_copy_md.clicked.connect(self._copy_markdown)

        flt.addWidget(self._range_combo)
        flt.addWidget(self._type_combo)
        flt.addWidget(self._search_edit, 1)
        flt.addWidget(self._btn_add_wear)
        flt.addWidget(self._btn_edit_entry)
        flt.addWidget(self._btn_del_entry)
        flt.addWidget(self._btn_copy_md)
        root.addLayout(flt)

        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setProperty("muted", True)
        self._summary_lbl.setStyleSheet("font-size: 11.5px; background: transparent;")
        root.addWidget(self._summary_lbl)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Data i godzina", "Perfum", "Faza", "Od aplikacji", "Obserwacja / Notatka"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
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
        QShortcut(
            QKeySequence("Delete"),
            self.table,
            activated=self._delete_selected_entry,
            context=Qt.ShortcutContext.WidgetShortcut,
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
        root.addWidget(self._calendar)
        root.addWidget(self.table, 1)

    def _update_action_buttons(self) -> None:
        has_sel = self._selected_entry() is not None
        self._btn_edit_entry.setEnabled(has_sel and self._db is not None)
        self._btn_del_entry.setEnabled(has_sel and self._db is not None)
        self._btn_copy_md.setEnabled(bool(self._last_rows))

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
        day_counts: Counter[str] = Counter()
        for entry in self._cached_notes:
            dt = parse_note_timestamp(entry.created_at)
            if dt is not None:
                day_counts[dt.date().isoformat()] += 1
        self._calendar.set_activity(day_counts)

    def _on_calendar_date_selected(self, iso_date: str) -> None:
        self._selected_day = iso_date
        if iso_date:
            self._day_filter_lbl.setText(f"📅 Aktywny filtr dnia: {iso_date}")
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
        perfumes = [p for p in self._get_all_perfumes() if p.id is not None and p.list_type == "owned"]
        if not perfumes:
            perfumes = [p for p in self._get_all_perfumes() if p.id is not None]
        if not perfumes:
            self.toastRequested.emit("Dodaj najpierw perfum do Kolekcji")
            return
        labels = [f"{p.display_title} (#{p.id})" for p in perfumes]
        choice, ok = QInputDialog.getItem(
            self,
            "Zaloguj aplikację",
            "Wybierz perfum założony dzisiaj:",
            labels,
            0,
            False,
        )
        if not ok or choice not in labels:
            return
        perf = perfumes[labels.index(choice)]
        note_txt, ok_n = QInputDialog.getText(
            self,
            "Notatka (opcjonalna)",
            f"Krótka notatka do aplikacji „{perf.display_title}” (możesz zostawić puste):",
        )
        if not ok_n or perf.id is None:
            return
        self._db.add_perfume_note(int(perf.id), note_txt.strip() or "Aplikacja", entry_type="start")
        self.refresh()
        self.notesChanged.emit()
        self.toastRequested.emit(f"🧴 Zalogowano aplikację: {perf.display_title}")

    def _compute_streak_days(self) -> int:
        active_days: set[str] = set()
        for entry in self._cached_notes:
            dt = parse_note_timestamp(entry.created_at)
            if dt is not None:
                active_days.add(dt.date().isoformat())
        if not active_days:
            return 0
        today = datetime.now(tz=UTC).astimezone().date()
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

        days_limit = int(self._range_combo.currentData() or 0)
        cutoff_dt = (
            datetime.now(tz=UTC).astimezone().replace(tzinfo=None) - timedelta(days=days_limit)
            if days_limit > 0
            else None
        )
        type_flt = str(self._type_combo.currentData() or "")
        query = self._search_edit.text().strip().casefold()

        rows: list[tuple[PerfumeNoteEntry, str, str]] = []
        for entry in self._cached_notes:
            dt = parse_note_timestamp(entry.created_at)
            if self._selected_day:
                if dt is None or dt.date().isoformat() != self._selected_day:
                    continue
            elif cutoff_dt is not None and (dt is None or dt < cutoff_dt):
                continue
            if type_flt == "start" and entry.entry_type != "start":
                continue
            if type_flt == "proj_fade" and entry.entry_type not in ("projection", "fade", "drydown"):
                continue
            title = self._cached_titles.get(entry.perfume_id, f"Perfum #{entry.perfume_id}")
            if query and query not in title.casefold() and query not in (entry.content or "").casefold():
                continue
            el = self._cached_elapsed.get(entry.id or -1, "")
            rows.append((entry, title, el))

        prev_scroll = self.table.verticalScrollBar().value()
        prev_sel = self._selected_entry()
        prev_entry_id = prev_sel[0].id if prev_sel is not None else None
        self._last_rows = rows
        if rows:
            starts_counter = Counter(title for entry, title, _el in rows if entry.entry_type == "start")
            top_part = ""
            if starts_counter:
                top_items = [f"{nm} ({cnt}×)" for nm, cnt in starts_counter.most_common(3)]
                top_part = " · Top: " + ", ".join(top_items)
            streak = self._compute_streak_days()
            streak_part = f" · 🔥 Passa: {streak} dni" if streak >= 2 else ""
            self._summary_lbl.setText(
                f"Wyświetlono {len(rows)} wpisów{top_part}{streak_part} (dwuklik przechodzi do perfuma)."
            )
        else:
            self._summary_lbl.setText(
                "Brak wpisów w wybranym zakresie — użyj „🧴 Start aplikacji” w panelu szczegółów lub Arenie Testów."
            )

        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(rows))
            restored_row = -1
            for r_idx, (entry, title, el) in enumerate(rows):
                if prev_entry_id is not None and entry.id == prev_entry_id:
                    restored_row = r_idx
                dt = parse_note_timestamp(entry.created_at)
                ts_txt = dt.strftime("%d.%m.%Y %H:%M") if dt else (entry.created_at or "")[:16].replace("T", " ")
                ts_it = QTableWidgetItem(ts_txt)
                ts_it.setData(Qt.ItemDataRole.UserRole, entry.perfume_id)

                p_it = QTableWidgetItem(title)
                p_it.setToolTip(plain_tooltip(title))
                phase_txt = NOTE_ENTRY_TYPE_LABELS.get(entry.entry_type, "📝 Notatka")
                if entry.session_id is not None:
                    phase_txt += " (⚔️)"
                ph_it = QTableWidgetItem(phase_txt)
                el_it = QTableWidgetItem(el or "—")
                el_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                txt_it = QTableWidgetItem(entry.content)
                if entry.content:
                    txt_it.setToolTip(plain_tooltip(entry.content))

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
        self._update_action_buttons()

    def _selected_entry(self) -> tuple[PerfumeNoteEntry, str] | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._last_rows):
            entry, title, _el = self._last_rows[row]
            return entry, title
        return None

    def _edit_selected_entry(self) -> None:
        if self._db is None:
            return
        sel = self._selected_entry()
        if sel is None or sel[0].id is None:
            self.toastRequested.emit("Zaznacz wpis w tabeli, aby go edytować")
            return
        entry, _title = sel
        dlg = EditNoteEntryDialog(entry, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._db.update_perfume_note(
                int(entry.id),
                dlg.edited_content,
                entry_type=dlg.edited_type,
                created_at=dlg.edited_created_at,
            )
            self.refresh()
            self.notesChanged.emit()
            self.toastRequested.emit("✓ Zaktualizowano wpis w dzienniku")

    def _delete_selected_entry(self) -> None:
        if self._db is None:
            return
        sel = self._selected_entry()
        if sel is None or sel[0].id is None:
            self.toastRequested.emit("Zaznacz wpis w tabeli, aby go usunąć")
            return
        entry, title = sel
        reply = show_plain_message(
            self,
            "Usuń wpis z dziennika",
            f"Czy na pewno usunąć wpis dla „{title}”?\n\n„{(entry.content or '')[:120]}”",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._db.delete_perfume_note(int(entry.id))
        self.refresh()
        self.notesChanged.emit()
        self.toastRequested.emit("🗑 Usunięto wpis z dziennika")

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        it = self.table.item(row, 0)
        if it is None:
            return
        pid = it.data(Qt.ItemDataRole.UserRole)
        if isinstance(pid, int):
            self.jumpToPerfumeRequested.emit(pid)

    def _copy_markdown(self) -> None:
        if not self._last_rows:
            self.toastRequested.emit("Brak wpisów do skopiowania")
            return
        lines = [
            "# Dziennik Noszenia Perfum",
            "",
            "| Data i godzina | Perfum | Faza | Od aplikacji | Obserwacja |",
            "|---|---|---|---:|---|",
        ]
        for entry, title, el in self._last_rows:
            dt = parse_note_timestamp(entry.created_at)
            ts_txt = dt.strftime("%d.%m.%Y %H:%M") if dt else entry.created_at
            ph = NOTE_ENTRY_TYPE_LABELS.get(entry.entry_type, "Notatka")
            safe_title = title.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
            safe_content = (entry.content or "").replace("\r", " ").replace("\n", " ").replace("|", "\\|")
            lines.append(f"| {ts_txt} | {safe_title} | {ph} | {el or '—'} | {safe_content} |")
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(lines))
            self.toastRequested.emit(f"✓ Skopiowano {len(self._last_rows)} wpisów dziennika (Markdown)")
