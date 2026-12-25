"""Dialog Dziennika Maceracji, Kodów Partii i Reformulacji (Batch & Aging Tracker)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.batch_tracker import decode_batch_code_hint, evaluate_batch_health
from src.collection_filter import normalize_search_text, parse_search_query
from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord, MacerationLog
from src.models import Perfume
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format, show_plain_message

_STATUS_LABELS = {"resting": "⏳ Odpoczywa", "ready": "✓ Gotowy", "aged": "🕰 Dojrzały"}


class _NumericSortItem(QTableWidgetItem):
    """Komórka tabeli sortowana po wartości liczbowej lub dacie."""

    def __init__(self, text: str, sort_val: float | str | None = None) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericSortItem):
            if self._sort_val is None and other._sort_val is None:
                return False
            if self._sort_val is None:
                return False
            if other._sort_val is None:
                return True
            if isinstance(self._sort_val, (int, float)) and isinstance(other._sort_val, (int, float)):
                return self._sort_val < other._sort_val
            return str(self._sort_val) < str(other._sort_val)
        return super().__lt__(other)


class BatchTrackerDialog(QDialog):
    """Zarządzanie kodami partii, datą produkcji/otwarcia, alertami PAO i historią checkpointów maceracji."""

    def __init__(
        self,
        db: PerfumeDatabase,
        owned_perfumes: Sequence[Perfume],
        *,
        on_jump_perfume: Callable[[int], None] | None = None,
        on_open_labels: Callable[[], None] | None = None,
        initial_perfume_id: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🧴 Dziennik Maceracji, Batchy i Reformulacji")
        self.resize(960, 700)
        self._db = db
        self._owned = [p for p in owned_perfumes if p.id is not None]
        self._by_id = {int(p.id): p for p in self._owned if p.id is not None}
        self._on_jump_perfume = on_jump_perfume
        self._on_open_labels = on_open_labels
        self._initial_perfume_id = int(initial_perfume_id) if initial_perfume_id is not None else None
        self._editing_batch_id: int | None = None
        self._editing_log_id: int | None = None
        self._undo_stack: list[tuple[str, object]] = []
        self._batches_by_id: dict[int, BatchRecord] = {}
        self._last_shown: list[tuple[BatchRecord, str, object]] = []
        self._build_ui()
        self._refresh()
        if self._initial_perfume_id is not None:
            idx_p = self._perf_combo.findData(self._initial_perfume_id)
            if idx_p >= 0:
                self._perf_combo.setCurrentIndex(idx_p)
            for row_idx in range(self._table.rowCount()):
                it = self._table.item(row_idx, 0)
                bid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
                b = self._batches_by_id.get(int(bid)) if isinstance(bid, int) else None
                if b is not None and b.perfume_id == self._initial_perfume_id:
                    self._table.selectRow(row_idx)
                    break

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🧴 Kody partii, wiek PAO i oś czasu maceracji")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        add_row = QHBoxLayout()
        self._perf_search = QLineEdit()
        self._perf_search.setPlaceholderText("Filtruj perfum...")
        self._perf_search.setClearButtonEnabled(True)
        self._perf_search.setMaximumWidth(190)
        self._perf_search.textChanged.connect(lambda: self._populate_perf_combo())
        self._perf_combo = QComboBox()
        self._populate_perf_combo()
        self._code_edit = QLineEdit()
        self._code_edit.setPlaceholderText("Batch (np. 3A01)")
        self._btn_decode_batch = QPushButton("🔎 Rozszyfruj datę")
        self._btn_decode_batch.setToolTip(
            "Offline'owy pomocnik dla kodów partii L'Oréal, LVMH, Puig/Coty, Estée Lauder oraz jawnych dat ISO"
        )
        self._btn_decode_batch.clicked.connect(self._on_decode_batch_clicked)
        self._status_combo = QComboBox()
        for k, lbl in _STATUS_LABELS.items():
            self._status_combo.addItem(lbl, k)
        self._btn_save_batch = QPushButton("＋ Dodaj partię")
        self._btn_save_batch.setProperty("variant", "primary")
        self._btn_save_batch.clicked.connect(self._on_submit_batch)
        self._btn_cancel_edit = QPushButton("Anuluj")
        self._btn_cancel_edit.clicked.connect(self._reset_batch_form)
        self._btn_cancel_edit.hide()
        add_row.addWidget(self._perf_search)
        add_row.addWidget(self._perf_combo, 1)
        add_row.addWidget(self._code_edit)
        add_row.addWidget(self._btn_decode_batch)
        add_row.addWidget(self._status_combo)
        add_row.addWidget(self._btn_cancel_edit)
        add_row.addWidget(self._btn_save_batch)
        root.addLayout(add_row)

        add_row2 = QHBoxLayout()
        self._chk_prod = QCheckBox("Prod.:")
        self._prod_date = QDateEdit(QDate.currentDate())
        self._prod_date.setCalendarPopup(True)
        self._prod_date.setDisplayFormat("yyyy-MM-dd")
        self._prod_date.setEnabled(False)
        self._chk_prod.toggled.connect(self._prod_date.setEnabled)

        self._chk_open = QCheckBox("Otwarto:")
        self._open_date = QDateEdit(QDate.currentDate())
        self._open_date.setCalendarPopup(True)
        self._open_date.setDisplayFormat("yyyy-MM-dd")
        self._open_date.setEnabled(False)
        self._chk_open.toggled.connect(self._open_date.setEnabled)

        self._notes_edit = QLineEdit()
        self._notes_edit.setPlaceholderText("Uwagi o partii / reformulacji...")
        add_row2.addWidget(self._chk_prod)
        add_row2.addWidget(self._prod_date)
        add_row2.addWidget(self._chk_open)
        add_row2.addWidget(self._open_date)
        add_row2.addWidget(self._notes_edit, 1)
        root.addLayout(add_row2)

        flt_row = QHBoxLayout()
        self._flt_search = QLineEdit()
        self._flt_search.setClearButtonEnabled(True)
        self._flt_search.setPlaceholderText("🔎 Filtruj po zapachu, batchu lub uwadze...")
        self._flt_search.textChanged.connect(self._refresh)
        self._flt_status = QComboBox()
        self._flt_status.addItem("Status: wszystkie", "")
        for k, lbl in _STATUS_LABELS.items():
            self._flt_status.addItem(lbl, k)
        self._flt_status.addItem("⚠ Tylko z alertem PAO/test", "alert")
        self._flt_status.currentIndexChanged.connect(self._refresh)
        flt_row.addWidget(self._flt_search, 1)
        flt_row.addWidget(self._flt_status)
        root.addLayout(flt_row)

        self._kpi_lbl = set_plain_text_format(QLabel(""))
        self._kpi_lbl.setProperty("muted", True)
        root.addWidget(self._kpi_lbl)

        splitter = QSplitter(Qt.Orientation.Vertical)
        top_pane = QWidget()
        top_lay = QVBoxLayout(top_pane)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(6)

        self._table = QTableWidget(0, 7)
        self._table.setHorizontalHeaderLabels(["Perfum", "Batch", "Prod. / Otwarto", "Status", "Trwałość / Δ", "Alert PAO", "Uwagi / ost. log"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        self._table.itemSelectionChanged.connect(self._refresh_selected_logs)
        self._table.itemDoubleClicked.connect(lambda _it: self._on_edit_selected_batch())
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        top_lay.addWidget(self._table, 1)

        b_acts = QHBoxLayout()
        btn_edit = QPushButton("✏️ Edytuj partię")
        btn_edit.clicked.connect(self._on_edit_selected_batch)
        self._quick_status_combo = QComboBox()
        for k, lbl in _STATUS_LABELS.items():
            self._quick_status_combo.addItem(lbl, k)
        ready_idx = self._quick_status_combo.findData("ready")
        if ready_idx >= 0:
            self._quick_status_combo.setCurrentIndex(ready_idx)
        btn_set_status = QPushButton("Ustaw status")
        btn_set_status.setToolTip("Zmienia status zaznaczonej partii (Odpoczywa / Gotowy / Dojrzały)")
        btn_set_status.clicked.connect(
            lambda: self._on_quick_status(str(self._quick_status_combo.currentData() or "ready"))
        )
        btn_del = QPushButton("🗑 Usuń partię")
        btn_del.setProperty("variant", "danger")
        btn_del.clicked.connect(self._on_delete)
        self._btn_undo = QPushButton("↩ Cofnij")
        self._btn_undo.setEnabled(False)
        self._btn_undo.setToolTip("Cofnij ostatnie usunięcie partii (z checkpointami), checkpointu lub zmianę statusu")
        self._btn_undo.clicked.connect(self._on_undo)
        self._btn_jump = QPushButton("👁 Pokaż")
        self._btn_jump.setEnabled(False)
        self._btn_jump.setVisible(self._on_jump_perfume is not None)
        self._btn_jump.setToolTip("Przejdź do tego zapachu w Kolekcji")
        self._btn_jump.clicked.connect(self._on_jump_selected)
        self._btn_labels = QPushButton("🏷 Etykiety")
        self._btn_labels.setVisible(self._on_open_labels is not None)
        self._btn_labels.setToolTip("Otwórz generator etykiet odlewek PDF")
        self._btn_labels.clicked.connect(self._on_open_labels_clicked)
        self._btn_copy_md = QPushButton("📋 Kopiuj raport (MD)")
        self._btn_copy_md.setToolTip("Kopiuje raport Markdown z widocznych partii i ich checkpointów do schowka")
        self._btn_copy_md.clicked.connect(self._on_copy_markdown)
        self._btn_export_file = QPushButton("💾 Zapisz CSV/MD")
        self._btn_export_file.setToolTip("Zapisuje widoczne partie do pliku CSV lub Markdown")
        self._btn_export_file.clicked.connect(self._on_export_file)
        b_acts.addWidget(btn_edit)
        b_acts.addWidget(self._quick_status_combo)
        b_acts.addWidget(btn_set_status)
        b_acts.addWidget(btn_del)
        b_acts.addWidget(self._btn_undo)
        b_acts.addWidget(self._btn_jump)
        b_acts.addWidget(self._btn_labels)
        b_acts.addStretch()
        b_acts.addWidget(self._btn_export_file)
        b_acts.addWidget(self._btn_copy_md)
        top_lay.addLayout(b_acts)
        splitter.addWidget(top_pane)

        # Historia checkpointów wybranej partii
        bot_pane = QWidget()
        bot_lay = QVBoxLayout(bot_pane)
        bot_lay.setContentsMargins(0, 4, 0, 0)
        bot_lay.setSpacing(6)
        bot_lay.addWidget(QLabel("Historia checkpointów maceracji (dla wybranej partii · dwuklik edytuje):"))
        self._logs_tbl = QTableWidget(0, 3)
        self._logs_tbl.setHorizontalHeaderLabels(["Data", "Trwałość", "Obserwacja"])
        self._logs_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._logs_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._logs_tbl.verticalHeader().setVisible(False)
        self._logs_tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._logs_tbl.itemDoubleClicked.connect(lambda _it: self._on_edit_selected_log())
        self._logs_tbl.setMinimumHeight(90)
        bot_lay.addWidget(self._logs_tbl, 1)

        log_row = QHBoxLayout()
        self._log_date_edit = QDateEdit(QDate.currentDate())
        self._log_date_edit.setCalendarPopup(True)
        self._log_date_edit.setDisplayFormat("yyyy-MM-dd")
        self._log_lon_spin = QDoubleSpinBox()
        self._log_lon_spin.setRange(0.0, 24.0)
        self._log_lon_spin.setSpecialValueText("h")
        self._log_lon_spin.setSuffix(" h")
        self._log_note_edit = QLineEdit()
        self._log_note_edit.setPlaceholderText("Notatka checkpointu (np. po 4 tyg. zniknął ostry alkohol)...")
        self._btn_cancel_log = QPushButton("Anuluj")
        self._btn_cancel_log.clicked.connect(self._reset_log_form)
        self._btn_cancel_log.hide()
        self._btn_save_log = QPushButton("📝 Dodaj checkpoint")
        self._btn_save_log.clicked.connect(self._on_submit_log)
        btn_edit_log = QPushButton("✏️ Edytuj checkpoint")
        btn_edit_log.clicked.connect(self._on_edit_selected_log)
        btn_del_log = QPushButton("🗑 Usuń checkpoint")
        btn_del_log.clicked.connect(self._on_delete_log)
        log_row.addWidget(self._log_date_edit)
        log_row.addWidget(self._log_lon_spin)
        log_row.addWidget(self._log_note_edit, 1)
        log_row.addWidget(self._btn_cancel_log)
        log_row.addWidget(self._btn_save_log)
        log_row.addWidget(btn_edit_log)
        log_row.addWidget(btn_del_log)
        bot_lay.addLayout(log_row)
        splitter.addWidget(bot_pane)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

        btns = QHBoxLayout()
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _populate_perf_combo(self, *, keep_perfume_id: int | None = None) -> None:
        prev = keep_perfume_id if keep_perfume_id is not None else self._perf_combo.currentData()
        inc, exc = parse_search_query(self._perf_search.text()) if hasattr(self, "_perf_search") else ([], [])
        self._perf_combo.blockSignals(True)
        try:
            self._perf_combo.clear()
            for p in self._owned:
                if p.id is None:
                    continue
                hay = normalize_search_text(p.display_title)
                if inc and not all(t in hay for t in inc):
                    continue
                if exc and any(t in hay for t in exc):
                    continue
                self._perf_combo.addItem(p.display_title, int(p.id))
            if isinstance(prev, int):
                idx = self._perf_combo.findData(prev)
                if idx >= 0:
                    self._perf_combo.setCurrentIndex(idx)
        finally:
            self._perf_combo.blockSignals(False)

    def _reset_log_form(self) -> None:
        self._editing_log_id = None
        self._log_date_edit.setDate(QDate.currentDate())
        self._log_lon_spin.setValue(0.0)
        self._log_note_edit.clear()
        self._btn_save_log.setText("📝 Dodaj checkpoint")
        self._btn_cancel_log.hide()

    def _update_undo_button(self) -> None:
        cnt = len(self._undo_stack)
        self._btn_undo.setEnabled(cnt > 0)
        self._btn_undo.setText(f"↩ Cofnij ({cnt})" if cnt else "↩ Cofnij")

    def _reset_batch_form(self) -> None:
        self._editing_batch_id = None
        self._code_edit.clear()
        self._notes_edit.clear()
        self._chk_prod.setChecked(False)
        self._chk_open.setChecked(False)
        self._status_combo.setCurrentIndex(0)
        self._btn_save_batch.setText("＋ Dodaj partię")
        self._btn_cancel_edit.hide()

    def _on_submit_batch(self, *, confirm: bool = True) -> None:
        pid = self._perf_combo.currentData()
        if not isinstance(pid, int):
            return
        prod_str = self._prod_date.date().toString("yyyy-MM-dd") if self._chk_prod.isChecked() else ""
        open_str = self._open_date.date().toString("yyyy-MM-dd") if self._chk_open.isChecked() else ""
        if prod_str and open_str and open_str < prod_str:
            self._status_lbl.setText("⚠ Data otwarcia nie może być wcześniejsza niż data produkcji.")
            if confirm:
                show_plain_message(
                    self,
                    "Niepoprawne daty partii",
                    f"Data otwarcia ({open_str}) jest wcześniejsza niż data produkcji ({prod_str}).",
                    icon=QMessageBox.Icon.Warning,
                )
            return
        batch_code = self._code_edit.text().strip()
        if confirm and batch_code:
            code_cf = batch_code.casefold()
            dup = next(
                (
                    b
                    for b in self._batches_by_id.values()
                    if b.perfume_id == pid
                    and b.batch_code.strip().casefold() == code_cf
                    and b.id != self._editing_batch_id
                ),
                None,
            )
            if dup is not None:
                reply = show_plain_message(
                    self,
                    "Duplikat kodu partii",
                    f"Dla tego zapachu istnieje już partia z kodem „{dup.batch_code}”. Dodać mimo to?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
        rec = BatchRecord(
            perfume_id=pid,
            batch_code=batch_code,
            produced_date=prod_str,
            opened_date=open_str,
            status=str(self._status_combo.currentData() or "resting"),
            notes=self._notes_edit.text().strip(),
        )
        if self._editing_batch_id is not None:
            self._db.update_batch_record(self._editing_batch_id, rec)
            self._status_lbl.setText(f"✓ Zaktualizowano partię #{self._editing_batch_id}")
        else:
            self._db.add_batch_record(rec)
            self._status_lbl.setText("✓ Dodano nową partię")
        self._reset_batch_form()
        self._refresh()

    def _on_add_batch(self) -> None:
        self._editing_batch_id = None
        self._on_submit_batch()

    def _on_decode_batch_clicked(self) -> None:
        code = self._code_edit.text().strip()
        if not code:
            self._status_lbl.setText("Wpisz najpierw kod partii (np. 3A01, 22X301, A43, 2024-05).")
            return
        pid = self._perf_combo.currentData()
        p = self._by_id.get(int(pid)) if isinstance(pid, int) else None
        brand = p.brand if p is not None else ""
        rel_year = p.release_year if p is not None else ""
        hint = decode_batch_code_hint(code, brand, release_year=rel_year)
        if hint is None:
            self._status_lbl.setText(f"Nie rozpoznano formatu kodu „{code}” — ustaw datę produkcji ręcznie.")
            return
        qd = QDate(hint.produced_date.year, hint.produced_date.month, hint.produced_date.day)
        self._chk_prod.setChecked(True)
        self._prod_date.setDate(qd)
        note_sfx = f" · {hint.note}" if hint.note else ""
        open_str = self._open_date.date().toString("yyyy-MM-dd") if self._chk_open.isChecked() else ""
        if open_str and hint.produced_date.isoformat() > open_str:
            self._status_lbl.setText(
                f"⚠ Zdekodowana data produkcji ({hint.produced_date.isoformat()}) jest późniejsza niż otwarcia ({open_str}) "
                f"— sprawdź kod „{code}” ({hint.manufacturer})."
            )
            return
        self._status_lbl.setText(
            f"🔎 {hint.manufacturer} ({hint.confidence}): {hint.produced_date.isoformat()} [{hint.pattern_label}]{note_sfx}"
        )

    def _selected_batch_id(self) -> int | None:
        row = self._table.currentRow()
        if row < 0:
            return None
        it = self._table.item(row, 0)
        val = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        return int(val) if isinstance(val, int) else None

    def _on_edit_selected_batch(self) -> None:
        bid = self._selected_batch_id()
        b = self._batches_by_id.get(bid) if bid is not None else None
        if b is None or b.id is None:
            return
        self._editing_batch_id = int(b.id)
        p_idx = self._perf_combo.findData(int(b.perfume_id))
        if p_idx < 0 and self._perf_search.text().strip():
            self._perf_search.clear()
            p_idx = self._perf_combo.findData(int(b.perfume_id))
        if p_idx >= 0:
            self._perf_combo.setCurrentIndex(p_idx)
        self._code_edit.setText(b.batch_code)
        self._notes_edit.setText(b.notes)
        s_idx = self._status_combo.findData(b.status)
        if s_idx >= 0:
            self._status_combo.setCurrentIndex(s_idx)
        pd = QDate.fromString((b.produced_date or "")[:10], "yyyy-MM-dd")
        self._chk_prod.setChecked(pd.isValid())
        if pd.isValid():
            self._prod_date.setDate(pd)
        od = QDate.fromString((b.opened_date or "")[:10], "yyyy-MM-dd")
        self._chk_open.setChecked(od.isValid())
        if od.isValid():
            self._open_date.setDate(od)
        self._btn_save_batch.setText("💾 Zapisz zmiany")
        self._btn_cancel_edit.show()

    def _on_quick_status(self, status: str) -> None:
        bid = self._selected_batch_id()
        if bid is None:
            self._status_lbl.setText("⚠ Wybierz najpierw partię w tabeli.")
            return
        b = self._batches_by_id.get(bid)
        old_status = b.status if b is not None else ""
        if old_status == status:
            self._status_lbl.setText(f"Partia ma już status: {_STATUS_LABELS.get(status, status)}")
            return
        self._db.update_batch_status(bid, status)
        if old_status:
            self._undo_stack.append(("status", (bid, old_status)))
            self._update_undo_button()
        self._status_lbl.setText(f"✓ Zmieniono status na: {_STATUS_LABELS.get(status, status)} (możesz cofnąć)")
        self._refresh()

    def _on_jump_selected(self) -> None:
        bid = self._selected_batch_id()
        b = self._batches_by_id.get(bid) if bid is not None else None
        if b is not None and self._on_jump_perfume is not None:
            self._on_jump_perfume(int(b.perfume_id))
            self.accept()

    def _on_open_labels_clicked(self) -> None:
        if self._on_open_labels is not None:
            cb = self._on_open_labels
            self.accept()
            cb()

    def _on_submit_log(self) -> None:
        bid = self._selected_batch_id()
        if bid is None:
            self._status_lbl.setText("⚠ Zaznacz najpierw partię w tabeli, aby dodać checkpoint.")
            return
        lon = float(self._log_lon_spin.value())
        note = self._log_note_edit.text().strip() or "Checkpoint"
        date_str = self._log_date_edit.date().toString("yyyy-MM-dd")
        if self._editing_log_id is not None:
            ok = self._db.update_maceration_log(
                self._editing_log_id,
                note,
                longevity_hours=lon if lon > 0 else None,
                logged_at=date_str,
            )
            self._status_lbl.setText("✓ Zaktualizowano checkpoint maceracji" if ok else "⚠ Nie znaleziono checkpointu")
        else:
            self._db.add_maceration_log(
                bid,
                note,
                longevity_hours=lon if lon > 0 else None,
                logged_at=date_str,
            )
            self._status_lbl.setText("✓ Dodano checkpoint maceracji")
        self._reset_log_form()
        self._refresh()

    def _on_add_log(self) -> None:
        self._editing_log_id = None
        self._on_submit_log()

    def _on_edit_selected_log(self) -> None:
        bid = self._selected_batch_id()
        b = self._batches_by_id.get(bid) if bid is not None else None
        row = self._logs_tbl.currentRow()
        if b is None or row < 0:
            return
        it = self._logs_tbl.item(row, 0)
        lid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        lg = next((x for x in b.logs if x.id == lid), None)
        if lg is None or lg.id is None:
            return
        self._editing_log_id = int(lg.id)
        dt = QDate.fromString((lg.logged_at or "")[:10], "yyyy-MM-dd")
        self._log_date_edit.setDate(dt if dt.isValid() else QDate.currentDate())
        self._log_lon_spin.setValue(float(lg.longevity_hours) if lg.longevity_hours is not None else 0.0)
        self._log_note_edit.setText(lg.scent_note or "")
        self._btn_save_log.setText("💾 Zapisz checkpoint")
        self._btn_cancel_log.show()

    def _on_delete_log(self) -> None:
        bid = self._selected_batch_id()
        b = self._batches_by_id.get(bid) if bid is not None else None
        row = self._logs_tbl.currentRow()
        if row < 0:
            return
        it = self._logs_tbl.item(row, 0)
        lid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        lg = next((x for x in b.logs if x.id == lid), None) if (b is not None and isinstance(lid, int)) else None
        if isinstance(lid, int) and self._db.delete_maceration_log(lid):
            if b is not None and b.id is not None and lg is not None:
                self._undo_stack.append(("log", (int(b.id), lg)))
                self._update_undo_button()
            if self._editing_log_id == lid:
                self._reset_log_form()
            self._status_lbl.setText("🗑 Usunięto checkpoint (możesz cofnąć)")
            self._refresh()

    def _on_delete(self, *, confirm: bool = True) -> None:
        bid = self._selected_batch_id()
        if bid is None:
            return
        b = self._batches_by_id.get(bid)
        if confirm:
            label = f"batch {b.batch_code}" if (b and b.batch_code) else f"#{bid}"
            reply = show_plain_message(
                self,
                "Usuń partię",
                f"Usunąć {label} wraz ze wszystkimi jego checkpointami maceracji?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        if b is not None and self._db.delete_batch_record(bid):
            self._undo_stack.append(("batch", b))
            self._update_undo_button()
            self._status_lbl.setText("🗑 Usunięto partię (możesz cofnąć)")
        if self._editing_batch_id == bid:
            self._reset_batch_form()
        self._refresh()

    def _on_undo(self) -> None:
        if not self._undo_stack:
            return
        kind, payload = self._undo_stack.pop()
        if kind == "batch" and isinstance(payload, BatchRecord):
            old_bid = int(payload.id) if payload.id is not None else None
            restored = self._db.add_batch_record(payload)
            if restored.id is not None:
                new_bid = int(restored.id)
                for lg in reversed(payload.logs):
                    self._db.add_maceration_log(
                        new_bid,
                        lg.scent_note or "Checkpoint",
                        longevity_hours=lg.longevity_hours,
                        logged_at=lg.logged_at,
                    )
                if old_bid is not None and old_bid != new_bid:
                    remapped: list[tuple[str, object]] = []
                    for ekind, epayload in self._undo_stack:
                        if ekind in ("log", "status") and isinstance(epayload, tuple) and epayload[0] == old_bid:
                            remapped.append((ekind, (new_bid, epayload[1])))
                        else:
                            remapped.append((ekind, epayload))
                    self._undo_stack = remapped
            self._status_lbl.setText(f"↩ Przywrócono partię {payload.batch_code or ''} ({len(payload.logs)} logów)")
        elif kind == "log" and isinstance(payload, tuple):
            batch_id, lg = payload
            if isinstance(batch_id, int) and isinstance(lg, MacerationLog):
                if self._db.get_batch_record(batch_id) is None:
                    self._status_lbl.setText("⚠ Nie można przywrócić checkpointu — partia już nie istnieje")
                else:
                    self._db.add_maceration_log(
                        batch_id,
                        lg.scent_note or "Checkpoint",
                        longevity_hours=lg.longevity_hours,
                        logged_at=lg.logged_at,
                    )
                    self._status_lbl.setText("↩ Przywrócono checkpoint maceracji")
        elif kind == "status" and isinstance(payload, tuple):
            batch_id, prev_status = payload
            if isinstance(batch_id, int) and isinstance(prev_status, str):
                if self._db.get_batch_record(batch_id) is None:
                    self._status_lbl.setText("⚠ Nie można cofnąć statusu — partia już nie istnieje")
                else:
                    self._db.update_batch_status(batch_id, prev_status)
                    self._status_lbl.setText(f"↩ Przywrócono status: {_STATUS_LABELS.get(prev_status, prev_status)}")
        self._update_undo_button()
        self._refresh()

    def _ordered_last_shown(self) -> list[tuple[BatchRecord, str, object]]:
        by_bid = {int(b.id): (b, p_title, hs) for b, p_title, hs in self._last_shown if b.id is not None}
        ordered_rows: list[tuple[BatchRecord, str, object]] = []
        for r in range(self._table.rowCount()):
            it = self._table.item(r, 0)
            bid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(bid, int) and bid in by_bid:
                ordered_rows.append(by_bid[bid])
        return ordered_rows or list(self._last_shown)

    def _build_markdown_report(self, ordered_rows: list[tuple[BatchRecord, str, object]]) -> str:
        lines = ["# Dziennik Maceracji i Batchy", ""]
        for b, p_title, hs in ordered_rows:
            status_lbl = _STATUS_LABELS.get(b.status, b.status)
            batch_lbl = b.batch_code or "—"
            warn = getattr(hs, "age_warning", "") or "OK"
            lines.append(f"## {p_title} — Batch `{batch_lbl}` ({status_lbl})")
            lines.append(
                f"- **Prod. / Otwarto:** {b.produced_date or '—'} / {b.opened_date or '—'} | **Alert PAO:** {warn}"
            )
            if b.notes:
                lines.append(f"- **Uwagi:** {b.notes}")
            if b.logs:
                lines.append("- **Checkpointy:**")
                for lg in b.logs:
                    lon_s = f" ({lg.longevity_hours:.1f} h)" if lg.longevity_hours is not None else ""
                    lines.append(f"  - `{lg.logged_at}`{lon_s}: {lg.scent_note or '—'}")
            lines.append("")
        return "\n".join(lines).strip()

    def _on_export_file(self) -> None:
        import csv  # noqa: PLC0415
        from pathlib import Path  # noqa: PLC0415

        from PySide6.QtWidgets import QFileDialog  # noqa: PLC0415

        if not self._last_shown:
            self._status_lbl.setText("⚠ Brak widocznych partii do zapisania")
            return
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Zapisz dziennik maceracji",
            "partie_maceracja.csv",
            "CSV (*.csv);;Markdown (*.md)",
        )
        if not path:
            return
        out = Path(path)
        ordered_rows = self._ordered_last_shown()
        try:
            if out.suffix.lower() == ".md" or "Markdown" in selected_filter:
                if out.suffix.lower() != ".md":
                    out = out.with_suffix(".md")
                out.write_text(self._build_markdown_report(ordered_rows), encoding="utf-8")
            else:
                if out.suffix.lower() != ".csv":
                    out = out.with_suffix(".csv")
                with out.open("w", encoding="utf-8-sig", newline="") as fh:
                    writer = csv.writer(fh, delimiter=";")
                    writer.writerow(["Perfum", "Batch", "Produkcja", "Otwarto", "Status", "Delta trwałości (h)", "Alert PAO", "Uwagi", "Checkpointy"])
                    for b, p_title, hs in ordered_rows:
                        delta_h = getattr(hs, "longevity_delta_h", None)
                        logs_s = " | ".join(
                            f"{lg.logged_at}" + (f" ({lg.longevity_hours:.1f}h)" if lg.longevity_hours is not None else "") + f": {lg.scent_note or ''}"
                            for lg in b.logs
                        )
                        writer.writerow([
                            p_title,
                            b.batch_code,
                            b.produced_date,
                            b.opened_date,
                            b.status,
                            f"{delta_h:+.1f}" if delta_h is not None else "",
                            getattr(hs, "age_warning", "") or "OK",
                            b.notes,
                            logs_s,
                        ])
        except OSError as exc:
            show_plain_message(self, "Błąd zapisu", str(exc), icon=QMessageBox.Icon.Critical)
            return
        self._status_lbl.setText(f"✓ Zapisano {len(ordered_rows)} partii do {out.name}")

    def _on_copy_markdown(self) -> None:
        if not self._last_shown:
            self._status_lbl.setText("⚠ Brak widocznych partii do skopiowania")
            return
        copy_text_with_button_feedback(
            self._btn_copy_md,
            self._build_markdown_report(self._ordered_last_shown()),
            feedback_text="✓ Skopiowano MD",
            reset_text="📋 Kopiuj raport (MD)",
        )
        self._status_lbl.setText(f"📋 Skopiowano raport Markdown ({len(self._last_shown)} partii)")

    def _refresh_selected_logs(self) -> None:
        bid = self._selected_batch_id()
        b = self._batches_by_id.get(bid) if bid is not None else None
        if hasattr(self, "_btn_jump"):
            self._btn_jump.setEnabled(self._on_jump_perfume is not None and b is not None)
        logs = b.logs if b is not None else []
        if self._editing_log_id is not None and not any(lg.id == self._editing_log_id for lg in logs):
            self._reset_log_form()
        self._logs_tbl.setRowCount(len(logs))
        for r, lg in enumerate(logs):
            it_d = QTableWidgetItem(lg.logged_at)
            if lg.id is not None:
                it_d.setData(Qt.ItemDataRole.UserRole, int(lg.id))
            self._logs_tbl.setItem(r, 0, it_d)
            self._logs_tbl.setItem(r, 1, QTableWidgetItem(f"{lg.longevity_hours:.1f} h" if lg.longevity_hours is not None else "—"))
            self._logs_tbl.setItem(r, 2, QTableWidgetItem(lg.scent_note or "—"))

    def _refresh(self) -> None:
        prev_bid = self._selected_batch_id()
        batches = self._db.list_batch_records()
        self._batches_by_id = {int(b.id): b for b in batches if b.id is not None}
        inc, exc = parse_search_query(self._flt_search.text())
        f_st = str(self._flt_status.currentData() or "")

        shown: list[tuple[BatchRecord, str, object]] = []
        total_cnt = len(batches)
        rest_cnt = 0
        ready_cnt = 0
        alert_cnt = 0
        for b in batches:
            p = self._by_id.get(b.perfume_id)
            hs = evaluate_batch_health(b, p)
            if b.status == "resting":
                rest_cnt += 1
            elif b.status in ("ready", "aged"):
                ready_cnt += 1
            if hs.age_warning:
                alert_cnt += 1
            if f_st == "alert" and not hs.age_warning:
                continue
            if f_st and f_st != "alert" and b.status != f_st:
                continue
            p_title = p.display_title if p else f"#{b.perfume_id}"
            last_note = b.logs[0].scent_note if b.logs else ""
            if inc or exc:
                hay = normalize_search_text(f"{p_title} {b.batch_code} {b.notes} {last_note}")
                if not all(t in hay for t in inc) or any(t in hay for t in exc):
                    continue
            shown.append((b, p_title, hs))
        self._last_shown = shown
        if hasattr(self, "_kpi_lbl"):
            self._kpi_lbl.setText(
                f"Partie: {total_cnt} (widocznych: {len(shown)}) · Odpoczywa: {rest_cnt} · Gotowe/dojrzałe: {ready_cnt} · Alerty: {alert_cnt}"
            )

        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(shown))
        for r, (b, p_title, hs) in enumerate(shown):
            it_n = QTableWidgetItem(p_title)
            if b.id is not None:
                it_n.setData(Qt.ItemDataRole.UserRole, int(b.id))
            self._table.setItem(r, 0, it_n)
            self._table.setItem(r, 1, QTableWidgetItem(b.batch_code or "—"))
            dates = f"{b.produced_date or '—'} / {b.opened_date or '—'}"
            months = getattr(hs, "months_since_prod", None)
            if months is not None:
                dates += f" ({months} m.)"
            sort_date = b.produced_date or b.opened_date or None
            self._table.setItem(r, 2, _NumericSortItem(dates, sort_date))
            self._table.setItem(r, 3, QTableWidgetItem(_STATUS_LABELS.get(b.status, b.status)))
            delta_h = getattr(hs, "longevity_delta_h", None)
            lon_vals = [float(lg.longevity_hours) for lg in reversed(b.logs) if lg.longevity_hours is not None]
            if delta_h is not None and len(lon_vals) >= 2:
                lon_txt = f"{lon_vals[0]:.1f}→{lon_vals[-1]:.1f} h ({delta_h:+.1f} h)"
                lon_val: float | None = float(delta_h)
            elif delta_h is not None:
                lon_txt = f"{delta_h:+.1f} h"
                lon_val = float(delta_h)
            elif b.logs and b.logs[0].longevity_hours is not None:
                lon_txt = f"{b.logs[0].longevity_hours:.1f} h"
                lon_val = float(b.logs[0].longevity_hours)
            else:
                lon_txt = "—"
                lon_val = None
            self._table.setItem(r, 4, _NumericSortItem(lon_txt, lon_val))
            self._table.setItem(r, 5, QTableWidgetItem(getattr(hs, "age_warning", "") or "OK"))
            note_txt = " · ".join(x for x in (b.logs[0].scent_note if b.logs else "", b.notes) if x) or "—"
            self._table.setItem(r, 6, QTableWidgetItem(note_txt))
        self._table.setSortingEnabled(True)
        if prev_bid is not None:
            for r in range(self._table.rowCount()):
                it = self._table.item(r, 0)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == prev_bid:
                    self._table.selectRow(r)
                    break
        self._refresh_selected_logs()
