"""Dialog Dziennika Maceracji, Kodów Partii i Reformulacji (Batch & Aging Tracker)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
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

    def __init__(self, text: str, sort_val: float | str | tuple[int, float] | None = None) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericSortItem):
            hdr = self.tableWidget().horizontalHeader() if self.tableWidget() is not None else None
            is_desc = hdr is not None and hdr.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
            if self._sort_val is None and other._sort_val is None:
                return False
            if self._sort_val is None:
                return is_desc
            if other._sort_val is None:
                return not is_desc
            if isinstance(self._sort_val, tuple) and isinstance(other._sort_val, tuple):
                return self._sort_val < other._sort_val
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
        self._temp_orphan_perf_idx: int | None = None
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
        raw_flt_st = self._db.get_setting(self._batch_prefs_key(), "")
        if raw_flt_st:
            fs_idx = self._flt_status.findData(raw_flt_st)
            if fs_idx >= 0:
                self._flt_status.setCurrentIndex(fs_idx)
        self._flt_status.currentIndexChanged.connect(
            lambda _i: (
                self._db.set_setting(self._batch_prefs_key(), str(self._flt_status.currentData() or "")),
                self._refresh(),
            )
        )
        btn_clr_flt = QPushButton("✕ Wyczyść")
        btn_clr_flt.setToolTip("Czyści wyszukiwarkę i filtr statusu partii")
        btn_clr_flt.clicked.connect(self._clear_filters)
        self._btn_clear_id_filter = QPushButton("")
        self._btn_clear_id_filter.setProperty("variant", "chip")
        self._btn_clear_id_filter.setToolTip("Kliknij, aby pokazać partie wszystkich zapachów")
        self._btn_clear_id_filter.clicked.connect(self._clear_initial_perfume_filter)
        if self._initial_perfume_id is not None and self._initial_perfume_id in self._by_id:
            self._btn_clear_id_filter.setText(f"Filtr: {self._by_id[self._initial_perfume_id].display_title} ✕")
            self._btn_clear_id_filter.show()
        else:
            self._btn_clear_id_filter.hide()
        flt_row.addWidget(self._flt_search, 1)
        flt_row.addWidget(self._flt_status)
        flt_row.addWidget(self._btn_clear_id_filter)
        flt_row.addWidget(btn_clr_flt)
        self._chk_csv_comma = QCheckBox("CSV PL (,)")
        self._chk_csv_comma.setToolTip("Używaj przecinka dziesiętnego w eksporcie CSV (dla polskiego Excela)")
        self._chk_csv_comma.setChecked(self._db.get_setting(self._csv_comma_setting_key(), "1") == "1")
        self._chk_csv_comma.toggled.connect(
            lambda c: self._db.set_setting(self._csv_comma_setting_key(), "1" if c else "0")
        )
        flt_row.addWidget(self._chk_csv_comma)
        self._btn_pao_cfg = QPushButton("⚙ Progi PAO")
        self._btn_pao_cfg.setCheckable(True)
        self._btn_pao_cfg.toggled.connect(lambda c: self._pao_panel.setVisible(c))
        flt_row.addWidget(self._btn_pao_cfg)
        root.addLayout(flt_row)

        self._pao_panel = QFrame()
        self._pao_panel.setProperty("card", "subtle")
        p_lay = QHBoxLayout(self._pao_panel)
        p_lay.setContentsMargins(10, 6, 10, 6)
        self._pao_fresh_spin = QSpinBox()
        self._pao_fresh_spin.setRange(6, 120)
        self._pao_fresh_spin.setValue(36)
        self._pao_fresh_spin.setPrefix("Świeże PAO: ")
        self._pao_fresh_spin.setSuffix(" m.")
        self._pao_other_spin = QSpinBox()
        self._pao_other_spin.setRange(6, 240)
        self._pao_other_spin.setValue(60)
        self._pao_other_spin.setPrefix("Pozostałe PAO: ")
        self._pao_other_spin.setSuffix(" m.")
        self._pao_rest_spin = QSpinBox()
        self._pao_rest_spin.setRange(1, 24)
        self._pao_rest_spin.setValue(2)
        self._pao_rest_spin.setPrefix("Odpoczynek: ")
        self._pao_rest_spin.setSuffix(" m.")
        self._load_pao_prefs()
        for sp in (self._pao_fresh_spin, self._pao_other_spin, self._pao_rest_spin):
            sp.valueChanged.connect(self._on_pao_prefs_changed)
            p_lay.addWidget(sp)
        p_lay.addStretch()
        self._pao_panel.hide()
        root.addWidget(self._pao_panel)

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
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.verticalHeader().setVisible(False)
        self._table.itemSelectionChanged.connect(self._on_batch_selection_changed)
        self._table.itemDoubleClicked.connect(lambda _it: self._on_edit_selected_batch())
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        top_lay.addWidget(self._table, 1)
        self._batches_empty_lbl = set_plain_text_format(QLabel(""))
        self._batches_empty_lbl.setProperty("muted", True)
        self._batches_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._batches_empty_lbl.hide()
        top_lay.addWidget(self._batches_empty_lbl)

        b_acts = QHBoxLayout()
        self._btn_edit_batch = QPushButton("✏️ Edytuj partię")
        self._btn_edit_batch.clicked.connect(self._on_edit_selected_batch)
        self._quick_status_combo = QComboBox()
        for k, lbl in _STATUS_LABELS.items():
            self._quick_status_combo.addItem(lbl, k)
        ready_idx = self._quick_status_combo.findData("ready")
        if ready_idx >= 0:
            self._quick_status_combo.setCurrentIndex(ready_idx)
        self._btn_set_status = QPushButton("Ustaw status")
        self._btn_set_status.setToolTip("Zmienia status zaznaczonych partii (Odpoczywa / Gotowy / Dojrzały)")
        self._btn_set_status.clicked.connect(
            lambda: self._on_quick_status(str(self._quick_status_combo.currentData() or "ready"))
        )
        self._btn_del_batch = QPushButton("🗑 Usuń partię")
        self._btn_del_batch.setProperty("variant", "danger")
        self._btn_del_batch.clicked.connect(self._on_delete)
        self._btn_undo = QPushButton("↩ Cofnij")
        self._btn_undo.setEnabled(False)
        self._btn_undo.setToolTip("Cofnij ostatnie usunięcie partii (z checkpointami), checkpointu lub zmianę statusu [Ctrl+Z]")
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
        self._btn_compare_batches = QPushButton("⚖️ Porównaj partie (2)")
        self._btn_compare_batches.setEnabled(False)
        self._btn_compare_batches.setToolTip("Zaznacz 2 partie tego samego perfuma (z Ctrl), aby porównać parametry")
        self._btn_compare_batches.clicked.connect(self._on_compare_two_batches)
        self._btn_copy_md = QPushButton("📋 Kopiuj raport (MD)")
        self._btn_copy_md.setToolTip("Kopiuje raport Markdown z widocznych partii i ich checkpointów do schowka")
        self._btn_copy_md.clicked.connect(self._on_copy_markdown)
        self._btn_export_file = QPushButton("💾 Zapisz CSV/MD")
        self._btn_export_file.setToolTip("Zapisuje widoczne partie do pliku CSV lub Markdown")
        self._btn_export_file.clicked.connect(self._on_export_file)
        b_acts.addWidget(self._btn_edit_batch)
        b_acts.addWidget(self._quick_status_combo)
        b_acts.addWidget(self._btn_set_status)
        b_acts.addWidget(self._btn_del_batch)
        b_acts.addWidget(self._btn_undo)
        b_acts.addWidget(self._btn_jump)
        b_acts.addWidget(self._btn_labels)
        b_acts.addWidget(self._btn_compare_batches)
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
        self._logs_tbl.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._logs_tbl.verticalHeader().setVisible(False)
        self._logs_tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._logs_tbl.itemDoubleClicked.connect(lambda _it: self._on_edit_selected_log())
        self._logs_tbl.itemSelectionChanged.connect(self._sync_log_buttons)
        self._logs_tbl.setMinimumHeight(90)
        from src.ui.widgets import bind_table_delete_shortcut  # noqa: PLC0415

        bind_table_delete_shortcut(self._table, self._on_delete)
        bind_table_delete_shortcut(self._logs_tbl, self._on_delete_log)
        bot_lay.addWidget(self._logs_tbl, 1)
        self._logs_empty_lbl = set_plain_text_format(QLabel("Brak checkpointów dla wybranej partii."))
        self._logs_empty_lbl.setProperty("muted", True)
        self._logs_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._logs_empty_lbl.hide()
        bot_lay.addWidget(self._logs_empty_lbl)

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
        self._btn_edit_log = QPushButton("✏️ Edytuj checkpoint")
        self._btn_edit_log.clicked.connect(self._on_edit_selected_log)
        self._btn_del_log = QPushButton("🗑 Usuń checkpoint")
        self._btn_del_log.clicked.connect(self._on_delete_log)
        log_row.addWidget(self._log_date_edit)
        log_row.addWidget(self._log_lon_spin)
        log_row.addWidget(self._log_note_edit, 1)
        log_row.addWidget(self._btn_cancel_log)
        log_row.addWidget(self._btn_save_log)
        log_row.addWidget(self._btn_edit_log)
        log_row.addWidget(self._btn_del_log)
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
        QShortcut(
            QKeySequence("Ctrl+Z"),
            self,
            activated=self._on_undo_shortcut,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )

    def _batch_prefs_key(self) -> str:
        pid = getattr(self._db, "active_profile_id", None)
        return f"batch_tracker_status_p{int(pid)}" if pid is not None else "batch_tracker_status"

    def _clear_filters(self) -> None:
        self._flt_search.blockSignals(True)
        self._flt_search.clear()
        self._flt_search.blockSignals(False)
        self._flt_status.blockSignals(True)
        self._flt_status.setCurrentIndex(0)
        self._flt_status.blockSignals(False)
        self._db.set_setting(self._batch_prefs_key(), "")
        self._refresh()

    def _pao_setting_key(self) -> str:
        pid = getattr(self._db, "active_profile_id", None)
        return f"batch_pao_thresholds_p{int(pid)}" if pid is not None else "batch_pao_thresholds"

    def _csv_comma_setting_key(self) -> str:
        pid = getattr(self._db, "active_profile_id", None)
        return f"export_csv_decimal_comma_p{int(pid)}" if pid is not None else "export_csv_decimal_comma"

    def _on_undo_shortcut(self) -> None:
        if isinstance(self.focusWidget(), (QLineEdit, QDoubleSpinBox, QSpinBox)):
            return
        self._on_undo()

    def _clear_temp_orphan_perf_item(self) -> None:
        if self._temp_orphan_perf_idx is not None and 0 <= self._temp_orphan_perf_idx < self._perf_combo.count():
            self._perf_combo.removeItem(self._temp_orphan_perf_idx)
        self._temp_orphan_perf_idx = None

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
        self._clear_temp_orphan_perf_item()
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
            self._status_lbl.setText("⚠ Wybierz najpierw zapach z listy.")
            return
        today_str = QDate.currentDate().toString("yyyy-MM-dd")
        prod_str = self._prod_date.date().toString("yyyy-MM-dd") if self._chk_prod.isChecked() else ""
        open_str = self._open_date.date().toString("yyyy-MM-dd") if self._chk_open.isChecked() else ""
        if prod_str and prod_str > today_str:
            self._status_lbl.setText("⚠ Data produkcji nie może być w przyszłości.")
            if confirm:
                show_plain_message(
                    self,
                    "Niepoprawna data produkcji",
                    f"Data produkcji ({prod_str}) nie może być późniejsza niż dzisiejsza ({today_str}).",
                    icon=QMessageBox.Icon.Warning,
                )
            return
        if open_str and open_str > today_str:
            self._status_lbl.setText("⚠ Data otwarcia nie może być w przyszłości.")
            if confirm:
                show_plain_message(
                    self,
                    "Niepoprawna data otwarcia",
                    f"Data otwarcia ({open_str}) nie może być późniejsza niż dzisiejsza ({today_str}).",
                    icon=QMessageBox.Icon.Warning,
                )
            return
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
            prev_batch = self._batches_by_id.get(int(self._editing_batch_id))
            self._db.update_batch_record(self._editing_batch_id, rec)
            if prev_batch is not None:
                self._undo_stack.append(("edit_batch", (int(self._editing_batch_id), prev_batch)))
                self._update_undo_button()
            self._status_lbl.setText(f"✓ Zaktualizowano partię #{self._editing_batch_id} (Ctrl+Z cofa)")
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
        if self._chk_prod.isChecked() and self._prod_date.date() != qd:
            reply = show_plain_message(
                self,
                "Nadpisać datę produkcji?",
                f"Kod „{code}” wskazuje datę {qd.toString('yyyy-MM-dd')}, ale masz już wpisaną datę "
                f"{self._prod_date.date().toString('yyyy-MM-dd')}. Nadpisać ją?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        open_str = self._open_date.date().toString("yyyy-MM-dd") if self._chk_open.isChecked() else ""
        if open_str and hint.produced_date.isoformat() > open_str:
            self._status_lbl.setText(
                f"⚠ Zdekodowana data produkcji ({hint.produced_date.isoformat()}) jest późniejsza niż otwarcia ({open_str}) "
                f"— nie nadpisano daty; sprawdź kod „{code}” ({hint.manufacturer})."
            )
            return
        if qd > QDate.currentDate():
            self._status_lbl.setText(
                f"⚠ Zdekodowana data produkcji ({hint.produced_date.isoformat()}) jest w przyszłości — sprawdź kod „{code}”."
            )
            return
        self._chk_prod.setChecked(True)
        self._prod_date.setDate(qd)
        note_sfx = f" · {hint.note}" if hint.note else ""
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
        self._clear_temp_orphan_perf_item()
        self._editing_batch_id = int(b.id)
        p_idx = self._perf_combo.findData(int(b.perfume_id))
        if p_idx < 0 and self._perf_search.text().strip():
            self._perf_search.clear()
            p_idx = self._perf_combo.findData(int(b.perfume_id))
        if p_idx < 0:
            self._temp_orphan_perf_idx = self._perf_combo.count()
            self._perf_combo.addItem(f"[archiwum] ID {b.perfume_id}", int(b.perfume_id))
            p_idx = self._temp_orphan_perf_idx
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
        bids = self._selected_batch_ids()
        if not bids:
            single = self._selected_batch_id()
            bids = [single] if single is not None else []
        if not bids:
            self._status_lbl.setText("⚠ Wybierz najpierw partię w tabeli.")
            return
        changed: list[tuple[int, str]] = []
        for bid in bids:
            b = self._batches_by_id.get(bid)
            old_status = b.status if b is not None else ""
            if old_status == status:
                continue
            self._db.update_batch_status(bid, status)
            if old_status:
                changed.append((bid, old_status))
        if not changed:
            self._status_lbl.setText(f"Zaznaczone partie mają już status: {_STATUS_LABELS.get(status, status)}")
            return
        if len(changed) == 1:
            self._undo_stack.append(("status", changed[0]))
        else:
            self._undo_stack.append(("status_batch", changed))
        self._update_undo_button()
        self._status_lbl.setText(
            f"✓ Zmieniono status ({len(changed)} szt.) na: {_STATUS_LABELS.get(status, status)} (Ctrl+Z cofa)"
        )
        self._refresh()

    def _on_jump_selected(self) -> None:
        bid = self._selected_batch_id()
        b = self._batches_by_id.get(bid) if bid is not None else None
        if b is not None and self._on_jump_perfume is not None:
            self._on_jump_perfume(int(b.perfume_id))
            self.accept()

    def _load_pao_prefs(self) -> None:
        import json  # noqa: PLC0415

        getter = getattr(self._db, "get_setting", None)
        if getter is None:
            return
        raw = getter(self._pao_setting_key(), "") or getter("batch_pao_thresholds", "") or ""
        if not raw:
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return
        if isinstance(data, dict):
            if isinstance(data.get("fresh"), int):
                self._pao_fresh_spin.setValue(max(6, min(120, data["fresh"])))
            if isinstance(data.get("other"), int):
                self._pao_other_spin.setValue(max(6, min(240, data["other"])))
            if isinstance(data.get("rest"), int):
                self._pao_rest_spin.setValue(max(1, min(24, data["rest"])))

    def _on_pao_prefs_changed(self) -> None:
        import json  # noqa: PLC0415

        setter = getattr(self._db, "set_setting", None)
        if setter is not None:
            setter(
                self._pao_setting_key(),
                json.dumps(
                    {
                        "fresh": int(self._pao_fresh_spin.value()),
                        "other": int(self._pao_other_spin.value()),
                        "rest": int(self._pao_rest_spin.value()),
                    }
                ),
            )
        self._refresh()

    def _selected_batch_ids(self) -> list[int]:
        sm = self._table.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}) if sm is not None else []
        out: list[int] = []
        for r in rows:
            it = self._table.item(r, 0)
            bid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(bid, int):
                out.append(bid)
        return out

    def _on_batch_selection_changed(self) -> None:
        self._refresh_selected_logs()
        bids = self._selected_batch_ids()
        has_sel = bool(bids) or self._selected_batch_id() is not None
        for b in (getattr(self, "_btn_edit_batch", None), getattr(self, "_btn_set_status", None), getattr(self, "_btn_del_batch", None)):
            if b is not None:
                b.setEnabled(has_sel)
        can_cmp = False
        if len(bids) == 2:
            b1 = self._batches_by_id.get(bids[0])
            b2 = self._batches_by_id.get(bids[1])
            can_cmp = b1 is not None and b2 is not None and b1.perfume_id == b2.perfume_id
        if hasattr(self, "_btn_compare_batches"):
            self._btn_compare_batches.setEnabled(can_cmp)

    def _sync_log_buttons(self) -> None:
        has_l = self._logs_tbl.currentRow() >= 0 and self._logs_tbl.rowCount() > 0
        if hasattr(self, "_btn_edit_log"):
            self._btn_edit_log.setEnabled(has_l)
        if hasattr(self, "_btn_del_log"):
            self._btn_del_log.setEnabled(has_l)

    def _on_compare_two_batches(self) -> None:
        from PySide6.QtWidgets import QDialog  # noqa: PLC0415

        bids = self._selected_batch_ids()
        if len(bids) != 2:
            return
        b1 = self._batches_by_id.get(bids[0])
        b2 = self._batches_by_id.get(bids[1])
        if b1 is None or b2 is None or b1.perfume_id != b2.perfume_id:
            return
        p = self._by_id.get(b1.perfume_id)
        hs1 = evaluate_batch_health(b1, p, pao_fresh_months=int(self._pao_fresh_spin.value()), pao_other_months=int(self._pao_other_spin.value()), rest_months=int(self._pao_rest_spin.value()))
        hs2 = evaluate_batch_health(b2, p, pao_fresh_months=int(self._pao_fresh_spin.value()), pao_other_months=int(self._pao_other_spin.value()), rest_months=int(self._pao_rest_spin.value()))

        def _avg_lon(b) -> str:
            vals = [float(lg.longevity_hours) for lg in b.logs if lg.longevity_hours is not None]
            return f"{sum(vals) / len(vals):.1f} h" if vals else "—"

        dlg = QDialog(self)
        dlg.setWindowTitle(f"⚖️ Porównanie partii — {p.display_title if p else ''}")
        dlg.resize(580, 320)
        vl = QVBoxLayout(dlg)
        tbl = QTableWidget(8, 3)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setHorizontalHeaderLabels(["Parametr", f"Partia {b1.batch_code or '#1'}", f"Partia {b2.batch_code or '#2'}"])
        tbl.verticalHeader().setVisible(False)
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        m1_open = getattr(hs1, "months_since_open", None)
        m2_open = getattr(hs2, "months_since_open", None)
        rows = [
            ("Kod batch", b1.batch_code or "—", b2.batch_code or "—"),
            ("Produkcja / Otwarto", f"{b1.produced_date or '—'} / {b1.opened_date or '—'}", f"{b2.produced_date or '—'} / {b2.opened_date or '—'}"),
            ("Wiek prod. (mies.)", str(hs1.months_since_prod if hs1.months_since_prod is not None else "—"), str(hs2.months_since_prod if hs2.months_since_prod is not None else "—")),
            ("Od otwarcia (mies.)", str(m1_open if m1_open is not None else "—"), str(m2_open if m2_open is not None else "—")),
            ("Status", _STATUS_LABELS.get(b1.status, b1.status), _STATUS_LABELS.get(b2.status, b2.status)),
            ("Śr. trwałość", _avg_lon(b1), _avg_lon(b2)),
            ("Delta trwałości", f"{hs1.longevity_delta_h:+.1f} h" if hs1.longevity_delta_h is not None else "—", f"{hs2.longevity_delta_h:+.1f} h" if hs2.longevity_delta_h is not None else "—"),
            ("Obserwacje", b1.notes or "—", b2.notes or "—"),
        ]
        for r, (lbl, v1, v2) in enumerate(rows):
            tbl.setItem(r, 0, QTableWidgetItem(lbl))
            tbl.setItem(r, 1, QTableWidgetItem(v1))
            tbl.setItem(r, 2, QTableWidgetItem(v2))
        vl.addWidget(tbl)
        btn_ok = QPushButton("Zamknij")
        btn_ok.clicked.connect(dlg.accept)
        vl.addWidget(btn_ok)
        dlg.exec()

    def _on_open_labels_clicked(self) -> None:
        if self._on_open_labels is not None:
            has_unsaved = bool(self._code_edit.text().strip() or self._notes_edit.text().strip() or self._editing_batch_id is not None)
            if has_unsaved:
                reply = show_plain_message(
                    self,
                    "Niezapisane zmiany w formularzu",
                    "Masz niezapisane dane partii w formularzu.\nZamknąć okno i przejść do generatora etykiet?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            cb = self._on_open_labels
            bid = self._selected_batch_id()
            b = self._batches_by_id.get(bid) if bid is not None else None
            sel_ids = {int(b.perfume_id)} if b is not None else None
            self.accept()
            try:
                cb(initial_selected_ids=sel_ids)  # type: ignore[call-arg]
            except TypeError:
                cb()

    def _on_submit_log(self) -> None:
        bid = self._selected_batch_id()
        if bid is None:
            self._status_lbl.setText("⚠ Zaznacz najpierw partię w tabeli, aby dodać checkpoint.")
            return
        lon = float(self._log_lon_spin.value())
        note = self._log_note_edit.text().strip() or "Checkpoint"
        date_str = self._log_date_edit.date().toString("yyyy-MM-dd")
        today_str = QDate.currentDate().toString("yyyy-MM-dd")
        if date_str > today_str:
            self._status_lbl.setText(
                f"⚠ Data checkpointu ({date_str}) nie może być w przyszłości (maks. {today_str})."
            )
            return
        b = self._batches_by_id.get(bid)
        if b is not None and b.produced_date and date_str < b.produced_date[:10]:
            self._status_lbl.setText(
                f"⚠ Data checkpointu ({date_str}) nie może być wcześniejsza niż data produkcji ({b.produced_date[:10]})."
            )
            return
        if self._editing_log_id is not None:
            prev_lg = next((x for x in (b.logs if b is not None else ()) if x.id == self._editing_log_id), None)
            ok = self._db.update_maceration_log(
                self._editing_log_id,
                note,
                longevity_hours=lon if lon > 0 else None,
                logged_at=date_str,
            )
            if ok and prev_lg is not None:
                self._undo_stack.append(("edit_log", (int(self._editing_log_id), prev_lg)))
                self._update_undo_button()
            self._status_lbl.setText("✓ Zaktualizowano checkpoint maceracji (Ctrl+Z cofa)" if ok else "⚠ Nie znaleziono checkpointu")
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

    def _on_delete_log(self, *, confirm: bool = True) -> None:
        bid = self._selected_batch_id()
        b = self._batches_by_id.get(bid) if bid is not None else None
        sm = self._logs_tbl.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}, reverse=True) if sm is not None else []
        if not rows and self._logs_tbl.currentRow() >= 0:
            rows = [self._logs_tbl.currentRow()]
        if not rows:
            return
        targets: list[tuple[int, MacerationLog | None]] = []
        for r in rows:
            it = self._logs_tbl.item(r, 0)
            lid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(lid, int):
                lg = next((x for x in (b.logs if b is not None else ()) if x.id == lid), None)
                targets.append((lid, lg))
        if not targets:
            return
        if confirm:
            if len(targets) == 1 and targets[0][1] is not None:
                msg = f"Usunąć checkpoint z dnia {targets[0][1].logged_at}?"
            else:
                msg = f"Usunąć {len(targets)} zaznaczone checkpointy maceracji?"
            reply = show_plain_message(
                self,
                "Usuń checkpointy",
                msg,
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        deleted_logs: list[tuple[int, MacerationLog]] = []
        for lid, lg in targets:
            if self._db.delete_maceration_log(lid):
                if b is not None and b.id is not None and lg is not None:
                    deleted_logs.append((int(b.id), lg))
                if self._editing_log_id == lid:
                    self._reset_log_form()
        if deleted_logs:
            if len(deleted_logs) == 1:
                self._undo_stack.append(("log", deleted_logs[0]))
            else:
                self._undo_stack.append(("logs_batch", deleted_logs))
            self._update_undo_button()
            self._status_lbl.setText(f"🗑 Usunięto checkpointy ({len(deleted_logs)}) (Ctrl+Z cofa)")
            self._refresh()

    def _on_delete(self, *, confirm: bool = True) -> None:
        bids = self._selected_batch_ids()
        if not bids:
            single = self._selected_batch_id()
            bids = [single] if single is not None else []
        if not bids:
            return
        targets = [self._batches_by_id[bid] for bid in bids if bid in self._batches_by_id]
        if not targets:
            return
        if confirm:
            if len(targets) == 1:
                b0 = targets[0]
                label = f"batch {b0.batch_code}" if b0.batch_code else f"#{b0.id}"
                msg = f"Usunąć {label} wraz ze wszystkimi jego checkpointami maceracji?"
            else:
                msg = f"Usunąć {len(targets)} zaznaczone partie wraz z ich checkpointami maceracji?"
            reply = show_plain_message(
                self,
                "Usuń partie",
                msg,
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        deleted: list[BatchRecord] = []
        for b in targets:
            if b.id is not None and self._db.delete_batch_record(int(b.id)):
                deleted.append(b)
                if self._editing_batch_id == b.id:
                    self._reset_batch_form()
        if deleted:
            self._undo_stack.append(("batches", deleted))
            self._update_undo_button()
            self._status_lbl.setText(f"🗑 Usunięto {len(deleted)} partii (Ctrl+Z cofa)")
        self._refresh()

    def _on_undo(self) -> None:
        if not self._undo_stack:
            return
        kind, payload = self._undo_stack.pop()
        if kind in ("batch", "batches"):
            items = [payload] if isinstance(payload, BatchRecord) else (list(payload) if isinstance(payload, list) else [])
            total_logs = 0
            for rec in items:
                if not isinstance(rec, BatchRecord):
                    continue
                old_bid = int(rec.id) if rec.id is not None else None
                restored = self._db.add_batch_record(rec)
                if restored.id is not None:
                    new_bid = int(restored.id)
                    for lg in reversed(rec.logs):
                        self._db.add_maceration_log(
                            new_bid,
                            lg.scent_note or "Checkpoint",
                            longevity_hours=lg.longevity_hours,
                            logged_at=lg.logged_at,
                        )
                    total_logs += len(rec.logs)
                    if old_bid is not None and old_bid != new_bid:
                        remapped: list[tuple[str, object]] = []
                        for ekind, epayload in self._undo_stack:
                            if ekind in ("log", "status") and isinstance(epayload, tuple) and epayload[0] == old_bid:
                                remapped.append((ekind, (new_bid, epayload[1])))
                            elif ekind == "status_batch" and isinstance(epayload, list):
                                remapped.append((ekind, [(new_bid if x[0] == old_bid else x[0], x[1]) for x in epayload]))
                            else:
                                remapped.append((ekind, epayload))
                        self._undo_stack = remapped
            self._status_lbl.setText(f"↩ Przywrócono {len(items)} partii ({total_logs} logów)")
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
        elif kind == "edit_batch" and isinstance(payload, tuple):
            batch_id, prev_batch = payload
            if isinstance(batch_id, int) and isinstance(prev_batch, BatchRecord) and self._db.get_batch_record(batch_id) is not None:
                self._db.update_batch_record(batch_id, prev_batch)
                self._status_lbl.setText(f"↩ Cofnięto edycję partii #{batch_id}")
        elif kind == "edit_log" and isinstance(payload, tuple):
            log_id, prev_lg = payload
            if isinstance(log_id, int) and isinstance(prev_lg, MacerationLog):
                self._db.update_maceration_log(
                    log_id,
                    prev_lg.scent_note or "Checkpoint",
                    longevity_hours=prev_lg.longevity_hours,
                    logged_at=prev_lg.logged_at,
                )
                self._status_lbl.setText("↩ Cofnięto edycję checkpointu maceracji")
        elif kind == "logs_batch" and isinstance(payload, list):
            restored_cnt = 0
            for batch_id, lg in reversed(payload):
                if isinstance(batch_id, int) and isinstance(lg, MacerationLog) and self._db.get_batch_record(batch_id) is not None:
                    self._db.add_maceration_log(
                        batch_id,
                        lg.scent_note or "Checkpoint",
                        longevity_hours=lg.longevity_hours,
                        logged_at=lg.logged_at,
                    )
                    restored_cnt += 1
            self._status_lbl.setText(f"↩ Przywrócono {restored_cnt} checkpointów maceracji")
        elif kind == "status_batch" and isinstance(payload, list):
            for batch_id, prev_status in payload:
                if self._db.get_batch_record(int(batch_id)) is not None:
                    self._db.update_batch_status(int(batch_id), str(prev_status))
            self._status_lbl.setText(f"↩ Przywrócono status dla {len(payload)} partii")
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
                    from src.text_utils import sanitize_csv_cell  # noqa: PLC0415

                    writer = csv.writer(fh, delimiter=";")
                    use_comma = hasattr(self, "_chk_csv_comma") and self._chk_csv_comma.isChecked()
                    writer.writerow(["Perfum", "Batch", "Produkcja", "Otwarto", "Status", "Delta trwałości (h)", "Alert PAO", "Uwagi", "Checkpointy"])
                    for b, p_title, hs in ordered_rows:
                        delta_h = getattr(hs, "longevity_delta_h", None)
                        d_str = f"{delta_h:+.1f}" if delta_h is not None else ""
                        if use_comma and d_str:
                            d_str = d_str.replace(".", ",")
                        logs_s = " | ".join(
                            f"{lg.logged_at}"
                            + (
                                f" ({(f'{lg.longevity_hours:.1f}'.replace('.', ',') if use_comma else f'{lg.longevity_hours:.1f}')}h)"
                                if lg.longevity_hours is not None
                                else ""
                            )
                            + f": {lg.scent_note or ''}"
                            for lg in b.logs
                        )
                        status_pl = _STATUS_LABELS.get(b.status, b.status).split(" ", 1)[-1]
                        writer.writerow([
                            sanitize_csv_cell(p_title),
                            sanitize_csv_cell(b.batch_code),
                            sanitize_csv_cell(b.produced_date),
                            sanitize_csv_cell(b.opened_date),
                            sanitize_csv_cell(status_pl),
                            d_str,
                            sanitize_csv_cell(getattr(hs, "age_warning", "") or "OK"),
                            sanitize_csv_cell(b.notes),
                            sanitize_csv_cell(logs_s),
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
        if hasattr(self, "_logs_empty_lbl"):
            self._logs_empty_lbl.setVisible(not logs)
        self._sync_log_buttons()

    def _clear_initial_perfume_filter(self) -> None:
        self._initial_perfume_id = None
        if hasattr(self, "_btn_clear_id_filter"):
            self._btn_clear_id_filter.hide()
        self._refresh()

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
            hs = evaluate_batch_health(
                b,
                p,
                pao_fresh_months=int(self._pao_fresh_spin.value()) if hasattr(self, "_pao_fresh_spin") else 36,
                pao_other_months=int(self._pao_other_spin.value()) if hasattr(self, "_pao_other_spin") else 60,
                rest_months=int(self._pao_rest_spin.value()) if hasattr(self, "_pao_rest_spin") else 2,
            )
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
            if self._initial_perfume_id is not None and int(b.perfume_id) != int(self._initial_perfume_id):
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
                lon_val: tuple[int, float] | None = (1, float(delta_h))
            elif delta_h is not None:
                lon_txt = f"{delta_h:+.1f} h"
                lon_val = (1, float(delta_h))
            elif lon_vals:
                lon_txt = f"{lon_vals[-1]:.1f} h"
                lon_val = (0, float(lon_vals[-1]))
            else:
                lon_txt = "—"
                lon_val = None
            self._table.setItem(r, 4, _NumericSortItem(lon_txt, lon_val))
            self._table.setItem(r, 5, QTableWidgetItem(getattr(hs, "age_warning", "") or "OK"))
            note_txt = " · ".join(x for x in (b.logs[0].scent_note if b.logs else "", b.notes) if x) or "—"
            self._table.setItem(r, 6, QTableWidgetItem(note_txt))
        self._table.setSortingEnabled(True)
        if hasattr(self, "_batches_empty_lbl"):
            if not shown:
                self._batches_empty_lbl.setText(
                    "Brak zapisanych partii — dodaj pierwszą powyżej."
                    if not batches
                    else "Brak partii pasujących do aktywnych filtrów."
                )
                self._batches_empty_lbl.show()
            else:
                self._batches_empty_lbl.hide()
        if prev_bid is not None:
            for r in range(self._table.rowCount()):
                it = self._table.item(r, 0)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == prev_bid:
                    self._table.selectRow(r)
                    break
        self._on_batch_selection_changed()
