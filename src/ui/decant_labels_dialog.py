"""Dialog Generatora Etykiet na Odlewki i Probówki (wielostronicowe arkusze A4 PDF / PNG)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.label_sheet_renderer import (
    LABEL_PRESETS_MM,
    LabelItem,
    compute_labels_per_page,
    export_labels_pages_png,
    export_labels_pdf,
    paginate_label_items,
    render_labels_png,
)
from src.models import Perfume
from src.ui.saved_views import profile_pref_key, read_profile_pref
from src.ui.widgets import set_plain_text_format, show_plain_message

if TYPE_CHECKING:
    from src.database import PerfumeDatabase


class DecantLabelsDialog(QDialog):
    """Tworzy gotowe do druku wielostronicowe arkusze A4 etykiet (PDF / PNG) z danymi odlewek, partii i podglądem."""

    def __init__(
        self,
        perfumes: Sequence[Perfume],
        *,
        db: PerfumeDatabase | None = None,
        initial_selected_ids: set[int] | None = None,
        start_from_reservations: bool = False,
        initial_reservation_ids: set[int] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🏷 Generator Etykiet na Odlewki (A4 PDF / PNG)")
        self.resize(940, 650)
        self._perfumes = list(perfumes)
        self._by_id = {int(p.id): p for p in self._perfumes if p.id is not None}
        self._db = db
        self._initial_selected_ids = set(initial_selected_ids or ()) or None
        self._initial_reservation_ids = set(int(i) for i in (initial_reservation_ids or ())) or None
        self._custom_items: list[LabelItem] = []
        self._item_vol_overrides: dict[int, str] = {}
        self._item_copies_overrides: dict[int, int] = {}
        self._preview_zoom_100 = False
        self._last_rendered_img = None
        self._current_page = 0
        self._loading_prefs = False
        self._batch_by_pid: dict[int, str] = {}
        self._batch_choices_by_pid: dict[int, list[str]] = {}
        if self._db is not None and hasattr(self._db, "list_batch_records"):
            for br in self._db.list_batch_records():
                if br.batch_code:
                    pid_k = int(br.perfume_id)
                    codes = self._batch_choices_by_pid.setdefault(pid_k, [])
                    if br.batch_code not in codes:
                        codes.append(br.batch_code)
                    if pid_k not in self._batch_by_pid:
                        self._batch_by_pid[pid_k] = br.batch_code

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(90)
        self._preview_timer.timeout.connect(self._update_preview)

        self._build_ui()
        self._load_label_prefs()
        if start_from_reservations:
            self._on_load_decant_reservations()
        self._update_preview()

    def done(self, result: int) -> None:
        self._preview_timer.stop()
        self._save_label_prefs()
        super().done(result)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        self._preset_combo = QComboBox()
        for lbl, w, h in LABEL_PRESETS_MM:
            self._preset_combo.addItem(lbl, (w, h))
        self._preset_combo.setCurrentIndex(1)
        self._preset_combo.currentIndexChanged.connect(self._schedule_preview)
        self._chk_dark = QCheckBox("Styl ciemny (Obsidian Gold)")
        self._chk_dark.setChecked(False)
        self._chk_dark.toggled.connect(self._schedule_preview)
        self._chk_notes = QCheckBox("Pokaż nuty")
        self._chk_notes.setChecked(True)
        self._chk_notes.toggled.connect(self._schedule_preview)
        self._notes_mode_combo = QComboBox()
        self._notes_mode_combo.addItem("Nuty", "notes")
        self._notes_mode_combo.addItem("Akordy", "accords")
        self._notes_mode_combo.currentIndexChanged.connect(self._schedule_preview)
        self._chk_wrap_title = QCheckBox("Zawijaj tytuł (2 linie)")
        self._chk_wrap_title.toggled.connect(self._schedule_preview)
        self._chk_show_buyer = QCheckBox("Nick kupującego")
        self._chk_show_buyer.setChecked(True)
        self._chk_show_buyer.toggled.connect(self._schedule_preview)
        self._chk_batch = QCheckBox("Dołącz batch")
        self._chk_batch.setChecked(bool(self._batch_by_pid))
        self._chk_batch.setEnabled(bool(self._batch_by_pid))
        self._chk_batch.toggled.connect(self._schedule_preview)
        top.addWidget(self._preset_combo, 1)
        top.addWidget(self._chk_dark)
        top.addWidget(self._chk_notes)
        top.addWidget(self._notes_mode_combo)
        top.addWidget(self._chk_wrap_title)
        top.addWidget(self._chk_show_buyer)
        top.addWidget(self._chk_batch)
        root.addLayout(top)

        opts_row = QHBoxLayout()
        self._vol_override_edit = QLineEdit()
        self._vol_override_edit.setPlaceholderText("Pojemność na etykiecie (np. 5 ml — puste = z obiektu)")
        self._vol_override_edit.textChanged.connect(self._schedule_preview)
        self._copies_spin = QSpinBox()
        self._copies_spin.setRange(1, 20)
        self._copies_spin.setValue(1)
        self._copies_spin.setPrefix("Kopii: ")
        self._copies_spin.valueChanged.connect(self._schedule_preview)
        self._offset_spin = QSpinBox()
        self._offset_spin.setRange(0, 39)
        self._offset_spin.setValue(0)
        self._offset_spin.setPrefix("Pomiń pola: ")
        self._offset_spin.setToolTip("Pomija pierwsze K zużytych naklejek na częściowo wykorzystanym arkuszu A4")
        self._offset_spin.valueChanged.connect(self._schedule_preview)
        self._preset_combo.currentIndexChanged.connect(self._sync_offset_limit)
        self._sync_offset_limit()
        opts_row.addWidget(self._vol_override_edit, 1)
        opts_row.addWidget(self._copies_spin)
        opts_row.addWidget(self._offset_spin)
        root.addLayout(opts_row)

        self._btn_toggle_cal = QPushButton("▸ Kalibracja arkusza (mm / marginesy / DPI)")
        self._btn_toggle_cal.setCheckable(True)
        self._btn_toggle_cal.toggled.connect(self._on_toggle_calibration)
        root.addWidget(self._btn_toggle_cal)

        self._cal_panel = QFrame()
        self._cal_panel.setProperty("card", "subtle")
        cal_lay = QHBoxLayout(self._cal_panel)
        cal_lay.setContentsMargins(10, 6, 10, 6)
        cal_lay.setSpacing(6)
        self._chk_custom_size = QCheckBox("Własny:")
        self._chk_custom_size.toggled.connect(self._on_custom_size_toggled)
        self._custom_w_spin = QDoubleSpinBox()
        self._custom_w_spin.setRange(15.0, 190.0)
        self._custom_w_spin.setValue(45.0)
        self._custom_w_spin.setPrefix("S:")
        self._custom_w_spin.setSuffix("mm")
        self._custom_w_spin.setEnabled(False)
        self._custom_w_spin.valueChanged.connect(self._on_layout_param_changed)
        self._custom_h_spin = QDoubleSpinBox()
        self._custom_h_spin.setRange(10.0, 260.0)
        self._custom_h_spin.setValue(25.0)
        self._custom_h_spin.setPrefix("W:")
        self._custom_h_spin.setSuffix("mm")
        self._custom_h_spin.setEnabled(False)
        self._custom_h_spin.valueChanged.connect(self._on_layout_param_changed)
        self._margin_x_spin = QDoubleSpinBox()
        self._margin_x_spin.setRange(0.0, 40.0)
        self._margin_x_spin.setValue(8.0)
        self._margin_x_spin.setPrefix("Mx:")
        self._margin_x_spin.setSuffix("mm")
        self._margin_x_spin.valueChanged.connect(self._on_layout_param_changed)
        self._margin_y_spin = QDoubleSpinBox()
        self._margin_y_spin.setRange(0.0, 40.0)
        self._margin_y_spin.setValue(10.0)
        self._margin_y_spin.setPrefix("My:")
        self._margin_y_spin.setSuffix("mm")
        self._margin_y_spin.valueChanged.connect(self._on_layout_param_changed)
        self._gap_x_spin = QDoubleSpinBox()
        self._gap_x_spin.setRange(0.0, 20.0)
        self._gap_x_spin.setValue(2.5)
        self._gap_x_spin.setPrefix("Ox:")
        self._gap_x_spin.setSuffix("mm")
        self._gap_x_spin.valueChanged.connect(self._on_layout_param_changed)
        self._gap_y_spin = QDoubleSpinBox()
        self._gap_y_spin.setRange(0.0, 20.0)
        self._gap_y_spin.setValue(2.5)
        self._gap_y_spin.setPrefix("Oy:")
        self._gap_y_spin.setSuffix("mm")
        self._gap_y_spin.valueChanged.connect(self._on_layout_param_changed)
        self._border_combo = QComboBox()
        self._border_combo.addItem("Ramka: ciągła", "solid")
        self._border_combo.addItem("Przerywana", "dashed")
        self._border_combo.addItem("Brak ramki", "none")
        self._border_combo.currentIndexChanged.connect(self._schedule_preview)
        self._dpi_combo = QComboBox()
        self._dpi_combo.addItem("150 DPI", 150)
        self._dpi_combo.addItem("300 DPI", 300)
        self._dpi_combo.currentIndexChanged.connect(self._schedule_preview)
        for w in (
            self._chk_custom_size,
            self._custom_w_spin,
            self._custom_h_spin,
            self._margin_x_spin,
            self._margin_y_spin,
            self._gap_x_spin,
            self._gap_y_spin,
            self._border_combo,
            self._dpi_combo,
        ):
            cal_lay.addWidget(w)
        self._cal_panel.hide()
        root.addWidget(self._cal_panel)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self._search_edit = QLineEdit()
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setPlaceholderText("🔎 Szukaj zapachu...")
        self._search_edit.textChanged.connect(self._apply_list_filter)
        ll.addWidget(self._search_edit)

        self._batch_pick_row = QHBoxLayout()
        self._batch_pick_lbl = QLabel("Batch:")
        self._batch_pick_combo = QComboBox()
        self._batch_pick_combo.currentIndexChanged.connect(self._on_batch_choice_changed)
        self._batch_pick_row.addWidget(self._batch_pick_lbl)
        self._batch_pick_row.addWidget(self._batch_pick_combo, 1)
        self._batch_pick_lbl.hide()
        self._batch_pick_combo.hide()
        ll.addLayout(self._batch_pick_row)

        self._item_ovr_row = QHBoxLayout()
        self._item_ovr_lbl = QLabel("Zazn.:")
        self._item_vol_edit = QLineEdit()
        self._item_vol_edit.setPlaceholderText("poj. dla tej pozycji")
        self._item_vol_edit.textEdited.connect(self._on_item_override_changed)
        self._item_copies_spin = QSpinBox()
        self._item_copies_spin.setRange(0, 20)
        self._item_copies_spin.setSpecialValueText("global.")
        self._item_copies_spin.setPrefix("kopii: ")
        self._item_copies_spin.valueChanged.connect(self._on_item_override_changed)
        self._item_ovr_row.addWidget(self._item_ovr_lbl)
        self._item_ovr_row.addWidget(self._item_vol_edit, 1)
        self._item_ovr_row.addWidget(self._item_copies_spin)
        self._item_ovr_lbl.hide()
        self._item_vol_edit.hide()
        self._item_copies_spin.hide()
        ll.addLayout(self._item_ovr_row)

        self._custom_mode_bar = QHBoxLayout()
        self._custom_mode_lbl = set_plain_text_format(QLabel("Tryb: rezerwacje ze Straganu"))
        self._custom_mode_lbl.setProperty("tone", "accent")
        self._btn_exit_custom = QPushButton("↩ Lista kolekcji")
        self._btn_exit_custom.clicked.connect(self._exit_custom_mode)
        self._custom_mode_bar.addWidget(self._custom_mode_lbl, 1)
        self._custom_mode_bar.addWidget(self._btn_exit_custom)
        self._custom_mode_lbl.hide()
        self._btn_exit_custom.hide()
        ll.addLayout(self._custom_mode_bar)

        sel_row = QHBoxLayout()
        btn_all = QPushButton("Wszystkie")
        btn_all.clicked.connect(lambda: self._bulk_check(mode="all", confirm=True))
        btn_none = QPushButton("Żadne")
        btn_none.clicked.connect(lambda: self._bulk_check(mode="none", confirm=True))
        btn_dec = QPushButton("Tylko odlewki")
        btn_dec.clicked.connect(lambda: self._bulk_check(mode="decants", confirm=True))
        sel_row.addWidget(btn_all)
        sel_row.addWidget(btn_none)
        sel_row.addWidget(btn_dec)
        ll.addLayout(sel_row)

        if self._db is not None and hasattr(self._db, "list_decant_offers"):
            res_bar = QHBoxLayout()
            self._res_status_combo = QComboBox()
            self._res_status_combo.addItem("Opłacone + Zarezerwowane", "open")
            self._res_status_combo.addItem("Tylko opłacone", "paid")
            self._res_status_combo.addItem("Wszystkie (z wysłanymi)", "all")
            self._res_status_combo.setToolTip("Filtruje status rezerwacji wczytywanych ze Straganu")
            self._chk_include_shipped = QCheckBox("Też wysłane")
            self._chk_include_shipped.toggled.connect(
                lambda c: self._res_status_combo.setCurrentIndex(2 if c else 0)
            )
            self._chk_include_shipped.hide()
            self._res_scope_combo = QComboBox()
            if self._initial_reservation_ids:
                self._res_scope_combo.addItem(
                    f"Tylko zaznaczone ({len(self._initial_reservation_ids)})", "selected"
                )
            self._res_scope_combo.addItem("Wszystkie rezerwacje", "all")
            self._res_scope_combo.setVisible(bool(self._initial_reservation_ids))
            btn_res = QPushButton("📦 Wczytaj rezerwacje")
            btn_res.clicked.connect(self._on_load_decant_reservations)
            res_bar.addWidget(btn_res)
            res_bar.addWidget(self._res_status_combo, 1)
            res_bar.addWidget(self._res_scope_combo)
            ll.addLayout(res_bar)

        self._list = QListWidget()
        self._populate_perfumes_list()
        self._list.itemChanged.connect(self._on_list_item_changed)
        self._list.currentItemChanged.connect(lambda cur, _prev: self._sync_item_controls(cur))
        ll.addWidget(self._list, 1)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        nav = QHBoxLayout()
        self._btn_prev_pg = QPushButton("◀ Poprzednia")
        self._btn_prev_pg.clicked.connect(lambda: self._change_page(-1))
        self._page_lbl = set_plain_text_format(QLabel("Strona 1 / 1"))
        self._page_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._btn_zoom = QPushButton("🔍 100%")
        self._btn_zoom.setCheckable(True)
        self._btn_zoom.setToolTip("Przełącza dopasowanie strony lub pełny podgląd 1:1")
        self._btn_zoom.toggled.connect(self._on_toggle_zoom)
        self._btn_next_pg = QPushButton("Następna ▶")
        self._btn_next_pg.clicked.connect(lambda: self._change_page(1))
        nav.addWidget(self._btn_prev_pg)
        nav.addWidget(self._page_lbl, 1)
        nav.addWidget(self._btn_zoom)
        nav.addWidget(self._btn_next_pg)
        rl.addLayout(nav)

        self._preview_lbl = QLabel()
        self._preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_scroll = QScrollArea()
        self._preview_scroll.setWidgetResizable(True)
        self._preview_scroll.setWidget(self._preview_lbl)
        rl.addWidget(self._preview_scroll, 1)
        split.addWidget(right)
        split.setSizes([340, 580])
        root.addWidget(split, 1)

        btns = QHBoxLayout()
        self._btn_pdf = QPushButton("📄 Zapisz PDF (A4)...")
        self._btn_pdf.setProperty("variant", "primary")
        self._btn_pdf.clicked.connect(self._on_save_pdf)
        self._btn_png = QPushButton("🖼️ Zapisz PNG (wszystkie strony)...")
        self._btn_png.clicked.connect(self._on_save_png)
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btns.addWidget(self._btn_pdf)
        btns.addWidget(self._btn_png)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _format_list_label(self, p: Perfume) -> str:
        meta_parts: list[str] = []
        if p.item_kind:
            meta_parts.append(p.item_kind)
        if p.id is not None and p.id in self._item_vol_overrides and self._item_vol_overrides[p.id]:
            meta_parts.append(self._item_vol_overrides[p.id])
        elif p.volume:
            meta_parts.append(p.volume)
        if p.id is not None and int(p.id) in self._batch_by_pid:
            meta_parts.append(self._batch_by_pid[int(p.id)])
        if p.id is not None and self._item_copies_overrides.get(int(p.id), 0) > 0:
            meta_parts.append(f"×{self._item_copies_overrides[int(p.id)]}")
        return f"{p.display_title} [{', '.join(meta_parts)}]" if meta_parts else p.display_title

    def _on_toggle_calibration(self, expanded: bool) -> None:
        self._cal_panel.setVisible(expanded)
        self._btn_toggle_cal.setText(
            "▾ Kalibracja arkusza (mm / marginesy / DPI)" if expanded else "▸ Kalibracja arkusza (mm / marginesy / DPI)"
        )

    def _on_custom_size_toggled(self, checked: bool) -> None:
        self._preset_combo.setEnabled(not checked)
        self._custom_w_spin.setEnabled(checked)
        self._custom_h_spin.setEnabled(checked)
        self._on_layout_param_changed()

    def _on_layout_param_changed(self) -> None:
        self._sync_offset_limit()
        self._schedule_preview()

    def _on_toggle_zoom(self, zoomed: bool) -> None:
        self._preview_zoom_100 = zoomed
        self._btn_zoom.setText("🔍 Dopasuj" if zoomed else "🔍 100%")
        self._apply_preview_pixmap()

    def _sync_item_controls(self, item: QListWidgetItem | None) -> None:
        self._sync_batch_picker_for_item(item)
        p = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        show_ovr = isinstance(p, Perfume) and p.id is not None and not self._custom_items
        for w in (self._item_ovr_lbl, self._item_vol_edit, self._item_copies_spin):
            w.setVisible(show_ovr)
        if not show_ovr or not isinstance(p, Perfume) or p.id is None:
            return
        pid = int(p.id)
        self._item_vol_edit.blockSignals(True)
        self._item_copies_spin.blockSignals(True)
        self._item_vol_edit.setText(self._item_vol_overrides.get(pid, ""))
        self._item_copies_spin.setValue(self._item_copies_overrides.get(pid, 0))
        self._item_vol_edit.blockSignals(False)
        self._item_copies_spin.blockSignals(False)

    def _on_item_override_changed(self) -> None:
        cur = self._list.currentItem()
        p = cur.data(Qt.ItemDataRole.UserRole) if cur is not None else None
        if not isinstance(p, Perfume) or p.id is None:
            return
        pid = int(p.id)
        vol = self._item_vol_edit.text().strip()
        if vol:
            self._item_vol_overrides[pid] = vol
        else:
            self._item_vol_overrides.pop(pid, None)
        cp = int(self._item_copies_spin.value())
        if cp > 0:
            self._item_copies_overrides[pid] = cp
        else:
            self._item_copies_overrides.pop(pid, None)
        self._list.blockSignals(True)
        cur.setText(self._format_list_label(p))
        self._list.blockSignals(False)
        self._schedule_preview()

    def _sync_batch_picker_for_item(self, item: QListWidgetItem | None) -> None:
        p = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        codes = self._batch_choices_by_pid.get(int(p.id), []) if (isinstance(p, Perfume) and p.id is not None) else []
        if len(codes) < 2:
            self._batch_pick_lbl.hide()
            self._batch_pick_combo.hide()
            return
        self._batch_pick_combo.blockSignals(True)
        self._batch_pick_combo.clear()
        for code in codes:
            self._batch_pick_combo.addItem(code, int(p.id))  # type: ignore[union-attr]
        cur = self._batch_by_pid.get(int(p.id), codes[0])  # type: ignore[union-attr]
        idx = self._batch_pick_combo.findText(cur)
        self._batch_pick_combo.setCurrentIndex(max(0, idx))
        self._batch_pick_combo.blockSignals(False)
        self._batch_pick_lbl.show()
        self._batch_pick_combo.show()

    def _on_batch_choice_changed(self, idx: int) -> None:
        if idx < 0:
            return
        pid = self._batch_pick_combo.currentData()
        code = self._batch_pick_combo.currentText().strip()
        if isinstance(pid, int) and code:
            self._batch_by_pid[pid] = code
            cur = self._list.currentItem()
            if cur is not None:
                p = cur.data(Qt.ItemDataRole.UserRole)
                if isinstance(p, Perfume) and p.id == pid:
                    self._list.blockSignals(True)
                    cur.setText(self._format_list_label(p))
                    self._list.blockSignals(False)
            self._schedule_preview()

    def _sync_custom_mode_ui(self) -> None:
        in_custom = bool(self._custom_items)
        self._custom_mode_lbl.setVisible(in_custom)
        self._btn_exit_custom.setVisible(in_custom)
        self._vol_override_edit.setEnabled(not in_custom)
        self._copies_spin.setEnabled(not in_custom)
        self._vol_override_edit.setToolTip(
            "Wyłączone w trybie rezerwacji (używana jest dokładna pojemność zamówienia)"
            if in_custom
            else ""
        )
        self._copies_spin.setToolTip(
            "Wyłączone w trybie rezerwacji (1 etykieta per zamówienie)"
            if in_custom
            else ""
        )
        if in_custom:
            for w in (self._item_ovr_lbl, self._item_vol_edit, self._item_copies_spin):
                w.hide()

    def _populate_perfumes_list(self) -> None:
        self._list.blockSignals(True)
        self._list.clear()
        for p in self._perfumes:
            it = QListWidgetItem(self._format_list_label(p))
            it.setData(Qt.ItemDataRole.UserRole, p)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            if self._initial_selected_ids is not None:
                is_chk = p.id is not None and int(p.id) in self._initial_selected_ids
            else:
                is_chk = self._list.count() < 12
            it.setCheckState(Qt.CheckState.Checked if is_chk else Qt.CheckState.Unchecked)
            self._list.addItem(it)
        self._list.blockSignals(False)

    def _exit_custom_mode(self) -> None:
        self._custom_items.clear()
        self._populate_perfumes_list()
        self._sync_custom_mode_ui()
        self._current_page = 0
        self._update_preview()

    def _prefs_key(self) -> str:
        pid = getattr(self._db, "active_profile_id", None) if self._db is not None else None
        return profile_pref_key("labels_prefs", pid)

    def _load_label_prefs(self) -> None:
        import json  # noqa: PLC0415

        if self._db is None or not hasattr(self._db, "get_setting"):
            return
        pid = getattr(self._db, "active_profile_id", None)
        raw = read_profile_pref(self._db.get_setting, "labels_prefs", pid, "")
        if not raw:
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        self._loading_prefs = True
        try:
            if isinstance(data.get("preset_idx"), int) and 0 <= data["preset_idx"] < self._preset_combo.count():
                self._preset_combo.setCurrentIndex(data["preset_idx"])
            for sp, key in (
                (self._custom_w_spin, "custom_w"),
                (self._custom_h_spin, "custom_h"),
                (self._margin_x_spin, "margin_x"),
                (self._margin_y_spin, "margin_y"),
                (self._gap_x_spin, "gap_x"),
                (self._gap_y_spin, "gap_y"),
            ):
                if isinstance(data.get(key), (int, float)):
                    sp.setValue(float(data[key]))
            if isinstance(data.get("custom_size"), bool):
                self._chk_custom_size.setChecked(data["custom_size"])
            if isinstance(data.get("border_style"), str):
                b_i = self._border_combo.findData(data["border_style"])
                if b_i >= 0:
                    self._border_combo.setCurrentIndex(b_i)
            if isinstance(data.get("dpi"), int):
                d_i = self._dpi_combo.findData(data["dpi"])
                if d_i >= 0:
                    self._dpi_combo.setCurrentIndex(d_i)
            if isinstance(data.get("dark_style"), bool):
                self._chk_dark.setChecked(data["dark_style"])
            if isinstance(data.get("show_notes"), bool):
                self._chk_notes.setChecked(data["show_notes"])
            if isinstance(data.get("notes_mode"), str):
                nm_i = self._notes_mode_combo.findData(data["notes_mode"])
                if nm_i >= 0:
                    self._notes_mode_combo.setCurrentIndex(nm_i)
            if isinstance(data.get("wrap_title"), bool):
                self._chk_wrap_title.setChecked(data["wrap_title"])
            if isinstance(data.get("show_buyer"), bool):
                self._chk_show_buyer.setChecked(data["show_buyer"])
            if isinstance(data.get("include_batch"), bool) and self._chk_batch.isEnabled():
                self._chk_batch.setChecked(data["include_batch"])
        finally:
            self._loading_prefs = False

    def _save_label_prefs(self) -> None:
        import json  # noqa: PLC0415

        if self._db is None or not hasattr(self._db, "set_setting"):
            return
        payload = {
            "preset_idx": int(self._preset_combo.currentIndex()),
            "custom_size": self._chk_custom_size.isChecked(),
            "custom_w": float(self._custom_w_spin.value()),
            "custom_h": float(self._custom_h_spin.value()),
            "margin_x": float(self._margin_x_spin.value()),
            "margin_y": float(self._margin_y_spin.value()),
            "gap_x": float(self._gap_x_spin.value()),
            "gap_y": float(self._gap_y_spin.value()),
            "border_style": str(self._border_combo.currentData() or "solid"),
            "dpi": int(self._dpi_combo.currentData() or 150),
            "dark_style": self._chk_dark.isChecked(),
            "show_notes": self._chk_notes.isChecked(),
            "notes_mode": str(self._notes_mode_combo.currentData() or "notes"),
            "wrap_title": self._chk_wrap_title.isChecked(),
            "show_buyer": self._chk_show_buyer.isChecked(),
            "include_batch": self._chk_batch.isChecked(),
        }
        self._db.set_setting(self._prefs_key(), json.dumps(payload, ensure_ascii=False))

    def _on_list_item_changed(self, _it: QListWidgetItem) -> None:
        self._schedule_preview()

    def _schedule_preview(self) -> None:
        self._preview_timer.start()

    def _apply_list_filter(self) -> None:
        q = self._search_edit.text().strip().casefold()
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it is not None:
                it.setHidden(bool(q and q not in it.text().casefold()))

    def _bulk_check(self, *, mode: str, confirm: bool = False) -> None:
        if self._custom_items and confirm:
            reply = show_plain_message(
                self,
                "Wyczyścić tryb rezerwacji?",
                f"Aktywny jest tryb rezerwacji Decant Studio ({len(self._custom_items)} etykiet).\n"
                "Zastąpić go zaznaczeniem z listy kolekcji?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        was_custom = bool(self._custom_items)
        self._custom_items.clear()
        if was_custom:
            self._populate_perfumes_list()
        self._sync_custom_mode_ui()
        self._list.blockSignals(True)
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it is None or it.isHidden():
                continue
            p = it.data(Qt.ItemDataRole.UserRole)
            if mode == "all":
                it.setCheckState(Qt.CheckState.Checked)
            elif mode == "none":
                it.setCheckState(Qt.CheckState.Unchecked)
            elif mode == "decants" and isinstance(p, Perfume):
                it.setCheckState(
                    Qt.CheckState.Checked
                    if p.item_kind in ("Odlewka", "Próbka", "Miniatura")
                    else Qt.CheckState.Unchecked
                )
        self._list.blockSignals(False)
        self._current_page = 0
        self._update_preview()

    def _on_load_decant_reservations(self) -> None:
        if self._db is None:
            return
        offers = {int(o.id): o for o in self._db.list_decant_offers() if o.id is not None}
        loaded: list[LabelItem] = []
        st_mode = str(self._res_status_combo.currentData() or "open") if hasattr(self, "_res_status_combo") else "open"
        if st_mode == "open" and hasattr(self, "_chk_include_shipped") and self._chk_include_shipped.isChecked():
            st_mode = "all"
        only_selected = (
            bool(self._initial_reservation_ids)
            and hasattr(self, "_res_scope_combo")
            and str(self._res_scope_combo.currentData() or "all") == "selected"
        )
        for res in self._db.list_decant_reservations():
            if res.status == "cancelled":
                continue
            if only_selected and (res.id is None or int(res.id) not in (self._initial_reservation_ids or set())):
                continue
            if st_mode == "paid" and res.status != "paid":
                continue
            if st_mode == "open" and res.status == "shipped":
                continue
            offer = offers.get(int(res.offer_id))
            if offer is None:
                continue
            p = self._by_id.get(int(offer.perfume_id))
            if p is None:
                continue
            bc = self._batch_by_pid.get(int(p.id), "") if (self._chk_batch.isChecked() and p.id is not None) else ""
            loaded.append(
                LabelItem(
                    perfume=p,
                    volume_text=f"{res.volume_ml:g} ml" if res.volume_ml > 0 else "",
                    buyer_note=res.buyer_name,
                    batch_code=bc,
                )
            )
        if not loaded:
            self._status_lbl.setText("Brak aktywnych rezerwacji w Decant Studio.")
            return
        self._custom_items = loaded
        self._list.blockSignals(True)
        self._list.clear()
        for li in loaded:
            b_part = f" — {li.buyer_note}" if li.buyer_note else ""
            v_part = f" ({li.volume_text})" if li.volume_text else ""
            it = QListWidgetItem(f"{li.perfume.display_title}{v_part}{b_part}")
            it.setData(Qt.ItemDataRole.UserRole, li)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self._list.addItem(it)
        self._list.blockSignals(False)
        self._sync_custom_mode_ui()
        self._current_page = 0
        self._status_lbl.setText(f"✓ Załadowano {len(loaded)} etykiet z rezerwacji Decant Studio (odznacz lub zmień Kopii)")
        self._update_preview()

    def _current_size_mm(self) -> tuple[float, float]:
        if hasattr(self, "_chk_custom_size") and self._chk_custom_size.isChecked():
            return float(self._custom_w_spin.value()), float(self._custom_h_spin.value())
        raw = self._preset_combo.currentData() or (45.0, 25.0)
        return float(raw[0]), float(raw[1])

    def _current_layout_kwargs(self) -> dict[str, object]:
        w_mm, h_mm = self._current_size_mm()
        return {
            "label_w_mm": w_mm,
            "label_h_mm": h_mm,
            "margin_x_mm": float(self._margin_x_spin.value()) if hasattr(self, "_margin_x_spin") else 8.0,
            "margin_y_mm": float(self._margin_y_spin.value()) if hasattr(self, "_margin_y_spin") else 10.0,
            "gap_x_mm": float(self._gap_x_spin.value()) if hasattr(self, "_gap_x_spin") else 2.5,
            "gap_y_mm": float(self._gap_y_spin.value()) if hasattr(self, "_gap_y_spin") else 2.5,
            "border_style": str(self._border_combo.currentData() or "solid") if hasattr(self, "_border_combo") else "solid",
            "dpi": int(self._dpi_combo.currentData() or 150) if hasattr(self, "_dpi_combo") else 150,
        }

    def _sync_offset_limit(self) -> None:
        w_mm, h_mm = self._current_size_mm()
        _cols, _rows, per_page = compute_labels_per_page(
            w_mm,
            h_mm,
            margin_x_mm=float(self._margin_x_spin.value()) if hasattr(self, "_margin_x_spin") else 8.0,
            margin_y_mm=float(self._margin_y_spin.value()) if hasattr(self, "_margin_y_spin") else 10.0,
            gap_x_mm=float(self._gap_x_spin.value()) if hasattr(self, "_gap_x_spin") else 2.5,
            gap_y_mm=float(self._gap_y_spin.value()) if hasattr(self, "_gap_y_spin") else 2.5,
        )
        self._offset_spin.setMaximum(max(0, per_page - 1))

    def _selected_items(self) -> list[LabelItem]:
        use_batch = self._chk_batch.isChecked()
        copies = int(self._copies_spin.value())
        if self._custom_items:
            list_custom_items: list[LabelItem] = []
            saw_list_label_item = False
            for i in range(self._list.count()):
                it = self._list.item(i)
                if it is None:
                    continue
                li = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(li, LabelItem):
                    saw_list_label_item = True
                    if it.checkState() == Qt.CheckState.Checked:
                        list_custom_items.append(li)
            source_items = list_custom_items if saw_list_label_item else self._custom_items
            out_custom: list[LabelItem] = []
            for li in source_items:
                item_obj = LabelItem(
                    perfume=li.perfume,
                    volume_text=li.volume_text,
                    buyer_note=li.buyer_note,
                    batch_code=(
                        self._batch_by_pid.get(int(li.perfume.id), "")
                        if (use_batch and li.perfume.id is not None)
                        else ""
                    ),
                )
                out_custom.extend([item_obj] * copies)
            return out_custom
        vol_override = self._vol_override_edit.text().strip()
        out: list[LabelItem] = []
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                p = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(p, Perfume):
                    pid = int(p.id) if p.id is not None else -1
                    bc = self._batch_by_pid.get(pid, "") if (use_batch and pid >= 0) else ""
                    item_vol = self._item_vol_overrides.get(pid, "") if pid >= 0 else ""
                    item_cp = self._item_copies_overrides.get(pid, 0) if pid >= 0 else 0
                    li = LabelItem(perfume=p, volume_text=item_vol or vol_override, batch_code=bc)
                    out.extend([li] * (item_cp if item_cp > 0 else copies))
        return out

    def _change_page(self, delta: int) -> None:
        self._current_page += delta
        self._update_preview()

    def _apply_preview_pixmap(self) -> None:
        if self._last_rendered_img is None:
            return
        pm = QPixmap.fromImage(self._last_rendered_img)
        if not self._preview_zoom_100:
            pm = pm.scaled(420, 520, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self._preview_lbl.setMinimumSize(0, 0)
        else:
            pm = pm.scaledToWidth(760, Qt.TransformationMode.SmoothTransformation)
        self._preview_lbl.setPixmap(pm)

    def _update_preview(self) -> None:
        kw = self._current_layout_kwargs()
        offset = int(self._offset_spin.value())
        items = self._selected_items()
        pages = paginate_label_items(
            items,
            label_w_mm=float(kw["label_w_mm"]),  # type: ignore[arg-type]
            label_h_mm=float(kw["label_h_mm"]),  # type: ignore[arg-type]
            margin_x_mm=float(kw["margin_x_mm"]),  # type: ignore[arg-type]
            margin_y_mm=float(kw["margin_y_mm"]),  # type: ignore[arg-type]
            gap_x_mm=float(kw["gap_x_mm"]),  # type: ignore[arg-type]
            gap_y_mm=float(kw["gap_y_mm"]),  # type: ignore[arg-type]
            start_offset=offset,
        )
        total_pages = max(1, len(pages))
        self._current_page = max(0, min(total_pages - 1, self._current_page))
        self._page_lbl.setText(f"Strona {self._current_page + 1} / {total_pages} ({len(items)} etykiet)")
        self._btn_prev_pg.setEnabled(self._current_page > 0)
        self._btn_next_pg.setEnabled(self._current_page + 1 < total_pages)
        self._btn_pdf.setEnabled(bool(items))
        self._btn_png.setEnabled(bool(items))

        self._last_rendered_img = render_labels_png(
            items,
            label_w_mm=float(kw["label_w_mm"]),  # type: ignore[arg-type]
            label_h_mm=float(kw["label_h_mm"]),  # type: ignore[arg-type]
            margin_x_mm=float(kw["margin_x_mm"]),  # type: ignore[arg-type]
            margin_y_mm=float(kw["margin_y_mm"]),  # type: ignore[arg-type]
            gap_x_mm=float(kw["gap_x_mm"]),  # type: ignore[arg-type]
            gap_y_mm=float(kw["gap_y_mm"]),  # type: ignore[arg-type]
            border_style=str(kw["border_style"]),
            dpi=150,
            dark_style=self._chk_dark.isChecked(),
            show_notes=self._chk_notes.isChecked(),
            notes_mode=str(self._notes_mode_combo.currentData() or "notes"),
            wrap_title=self._chk_wrap_title.isChecked(),
            show_buyer=self._chk_show_buyer.isChecked(),
            page_index=self._current_page,
            start_offset=offset,
        )
        self._apply_preview_pixmap()

    def _on_save_pdf(self) -> None:
        items = self._selected_items()
        if not items:
            return
        last_dir = ""
        if self._db is not None and hasattr(self._db, "get_setting"):
            last_dir = str(self._db.get_setting("export_last_dir", "") or "")
        default_pdf = str(Path(last_dir) / "etykiety_odlewki.pdf") if last_dir and Path(last_dir).is_dir() else "etykiety_odlewki.pdf"
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz arkusz etykiet PDF", default_pdf, "PDF (*.pdf)")
        if not path:
            return
        out_path = Path(path)
        if out_path.suffix.lower() != ".pdf":
            out_path = out_path.with_suffix(".pdf")
            if out_path.exists():
                reply_ovr = show_plain_message(
                    self,
                    "Nadpisać plik PDF?",
                    f"Plik „{out_path.name}” już istnieje. Czy go nadpisać?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply_ovr != QMessageBox.StandardButton.Yes:
                    return
        if self._db is not None and hasattr(self._db, "set_setting"):
            self._db.set_setting("export_last_dir", str(out_path.parent))
        kw = self._current_layout_kwargs()
        try:
            saved = export_labels_pdf(
                items,
                out_path,
                label_w_mm=float(kw["label_w_mm"]),  # type: ignore[arg-type]
                label_h_mm=float(kw["label_h_mm"]),  # type: ignore[arg-type]
                margin_x_mm=float(kw["margin_x_mm"]),  # type: ignore[arg-type]
                margin_y_mm=float(kw["margin_y_mm"]),  # type: ignore[arg-type]
                gap_x_mm=float(kw["gap_x_mm"]),  # type: ignore[arg-type]
                gap_y_mm=float(kw["gap_y_mm"]),  # type: ignore[arg-type]
                border_style=str(kw["border_style"]),
                dpi=int(kw["dpi"]),  # type: ignore[arg-type]
                dark_style=self._chk_dark.isChecked(),
                show_notes=self._chk_notes.isChecked(),
                notes_mode=str(self._notes_mode_combo.currentData() or "notes"),
                wrap_title=self._chk_wrap_title.isChecked(),
                show_buyer=self._chk_show_buyer.isChecked(),
                start_offset=int(self._offset_spin.value()),
            )
        except (OSError, ValueError) as exc:
            show_plain_message(self, "Błąd zapisu PDF", str(exc), icon=QMessageBox.Icon.Critical)
            return
        self._status_lbl.setText(f"✓ Zapisano PDF ({len(items)} etykiet): {saved.name}")
        from PySide6.QtCore import QUrl  # noqa: PLC0415
        from PySide6.QtGui import QDesktopServices  # noqa: PLC0415

        reply = show_plain_message(
            self,
            "Zapisano PDF",
            f"Zapisano {len(items)} etykiet do pliku „{saved.name}”.\nCzy otworzyć plik PDF teraz?",
            icon=QMessageBox.Icon.Information,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(saved)))

    def _on_save_png(self) -> None:
        items = self._selected_items()
        if not items:
            return
        last_dir = ""
        if self._db is not None and hasattr(self._db, "get_setting"):
            last_dir = str(self._db.get_setting("export_last_dir", "") or "")
        default_png = str(Path(last_dir) / "etykiety_odlewki.png") if last_dir and Path(last_dir).is_dir() else "etykiety_odlewki.png"
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz arkusze etykiet PNG", default_png, "PNG (*.png)")
        if not path:
            return
        out_base = Path(path)
        if out_base.suffix.lower() != ".png":
            out_base = out_base.with_suffix(".png")
        existing_sn = sorted(out_base.parent.glob(f"{out_base.stem}_s*{out_base.suffix}"))
        existing_target = out_base if out_base.exists() else (existing_sn[0] if existing_sn else None)
        if existing_target is not None and not path.lower().endswith(".png"):
            reply_ovr = show_plain_message(
                self,
                "Nadpisać plik PNG?",
                f"Plik „{existing_target.name}” już istnieje. Czy go nadpisać?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply_ovr != QMessageBox.StandardButton.Yes:
                return
        if self._db is not None and hasattr(self._db, "set_setting"):
            self._db.set_setting("export_last_dir", str(out_base.parent))
        kw = self._current_layout_kwargs()
        try:
            saved = export_labels_pages_png(
                items,
                out_base,
                label_w_mm=float(kw["label_w_mm"]),  # type: ignore[arg-type]
                label_h_mm=float(kw["label_h_mm"]),  # type: ignore[arg-type]
                margin_x_mm=float(kw["margin_x_mm"]),  # type: ignore[arg-type]
                margin_y_mm=float(kw["margin_y_mm"]),  # type: ignore[arg-type]
                gap_x_mm=float(kw["gap_x_mm"]),  # type: ignore[arg-type]
                gap_y_mm=float(kw["gap_y_mm"]),  # type: ignore[arg-type]
                border_style=str(kw["border_style"]),
                dpi=int(kw["dpi"]),  # type: ignore[arg-type]
                dark_style=self._chk_dark.isChecked(),
                show_notes=self._chk_notes.isChecked(),
                notes_mode=str(self._notes_mode_combo.currentData() or "notes"),
                wrap_title=self._chk_wrap_title.isChecked(),
                show_buyer=self._chk_show_buyer.isChecked(),
                start_offset=int(self._offset_spin.value()),
            )
        except OSError as exc:
            show_plain_message(self, "Błąd zapisu PNG", str(exc), icon=QMessageBox.Icon.Critical)
            return
        self._status_lbl.setText(f"✓ Zapisano {len(saved)} str. PNG ({kw['dpi']} DPI · {saved[0].name})")
        from PySide6.QtCore import QUrl  # noqa: PLC0415
        from PySide6.QtGui import QDesktopServices  # noqa: PLC0415

        reply = show_plain_message(
            self,
            "Zapisano PNG",
            f"Zapisano {len(saved)} str. PNG ({kw['dpi']} DPI) w folderze „{saved[0].parent.name}”.\nCzy otworzyć folder docelowy?",
            icon=QMessageBox.Icon.Information,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(saved[0].parent)))
