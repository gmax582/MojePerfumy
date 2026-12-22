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
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.label_sheet_renderer import (
    LABEL_PRESETS_MM,
    LabelItem,
    export_labels_pages_png,
    export_labels_pdf,
    paginate_label_items,
    render_labels_png,
)
from src.models import Perfume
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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🏷 Generator Etykiet na Odlewki (A4 PDF / PNG)")
        self.resize(940, 650)
        self._perfumes = list(perfumes)
        self._by_id = {int(p.id): p for p in self._perfumes if p.id is not None}
        self._db = db
        self._custom_items: list[LabelItem] = []
        self._current_page = 0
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
        self._update_preview()

    def done(self, result: int) -> None:
        self._preview_timer.stop()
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
        self._chk_batch = QCheckBox("Dołącz batch")
        self._chk_batch.setChecked(bool(self._batch_by_pid))
        self._chk_batch.setEnabled(bool(self._batch_by_pid))
        self._chk_batch.toggled.connect(self._schedule_preview)
        top.addWidget(self._preset_combo, 1)
        top.addWidget(self._chk_dark)
        top.addWidget(self._chk_notes)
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
        btn_all.clicked.connect(lambda: self._bulk_check(mode="all"))
        btn_none = QPushButton("Żadne")
        btn_none.clicked.connect(lambda: self._bulk_check(mode="none"))
        btn_dec = QPushButton("Tylko odlewki")
        btn_dec.clicked.connect(lambda: self._bulk_check(mode="decants"))
        sel_row.addWidget(btn_all)
        sel_row.addWidget(btn_none)
        sel_row.addWidget(btn_dec)
        ll.addLayout(sel_row)

        if self._db is not None and hasattr(self._db, "list_decant_offers"):
            res_bar = QHBoxLayout()
            self._chk_include_shipped = QCheckBox("Też wysłane")
            btn_res = QPushButton("📦 Wczytaj rezerwacje Decant Studio")
            btn_res.clicked.connect(self._on_load_decant_reservations)
            res_bar.addWidget(btn_res, 1)
            res_bar.addWidget(self._chk_include_shipped)
            ll.addLayout(res_bar)

        self._list = QListWidget()
        for p in self._perfumes:
            it = QListWidgetItem(p.display_title)
            it.setData(Qt.ItemDataRole.UserRole, p)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if self._list.count() < 12 else Qt.CheckState.Unchecked)
            self._list.addItem(it)
        self._list.itemChanged.connect(self._on_list_item_changed)
        self._list.currentItemChanged.connect(lambda cur, _prev: self._sync_batch_picker_for_item(cur))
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
        self._btn_next_pg = QPushButton("Następna ▶")
        self._btn_next_pg.clicked.connect(lambda: self._change_page(1))
        nav.addWidget(self._btn_prev_pg)
        nav.addWidget(self._page_lbl, 1)
        nav.addWidget(self._btn_next_pg)
        rl.addLayout(nav)

        self._preview_lbl = QLabel()
        self._preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rl.addWidget(self._preview_lbl, 1)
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

    def _exit_custom_mode(self) -> None:
        self._custom_items.clear()
        self._sync_custom_mode_ui()
        self._current_page = 0
        self._update_preview()

    def _on_list_item_changed(self, _it: QListWidgetItem) -> None:
        if self._custom_items:
            self._status_lbl.setText("Tryb rezerwacji jest aktywny — kliknij „↩ Lista kolekcji”, aby użyć zaznaczeń.")
            return
        self._schedule_preview()

    def _schedule_preview(self) -> None:
        self._preview_timer.start()

    def _apply_list_filter(self) -> None:
        q = self._search_edit.text().strip().casefold()
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it is not None:
                it.setHidden(bool(q and q not in it.text().casefold()))

    def _bulk_check(self, *, mode: str) -> None:
        self._custom_items.clear()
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
        include_shipped = hasattr(self, "_chk_include_shipped") and self._chk_include_shipped.isChecked()
        for res in self._db.list_decant_reservations():
            if res.status == "cancelled":
                continue
            if res.status == "shipped" and not include_shipped:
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
        self._sync_custom_mode_ui()
        self._current_page = 0
        self._status_lbl.setText(f"✓ Załadowano {len(loaded)} etykiet z rezerwacji Decant Studio")
        self._update_preview()

    def _current_size_mm(self) -> tuple[float, float]:
        raw = self._preset_combo.currentData() or (45.0, 25.0)
        return float(raw[0]), float(raw[1])

    def _sync_offset_limit(self) -> None:
        w_mm, h_mm = self._current_size_mm()
        from src.label_sheet_renderer import compute_labels_per_page  # noqa: PLC0415

        _cols, _rows, per_page = compute_labels_per_page(w_mm, h_mm)
        self._offset_spin.setMaximum(max(0, per_page - 1))

    def _selected_items(self) -> list[LabelItem]:
        use_batch = self._chk_batch.isChecked()
        if self._custom_items:
            return [
                LabelItem(
                    perfume=li.perfume,
                    volume_text=li.volume_text,
                    buyer_note=li.buyer_note,
                    batch_code=(
                        self._batch_by_pid.get(int(li.perfume.id), "")
                        if (use_batch and li.perfume.id is not None)
                        else ""
                    ),
                )
                for li in self._custom_items
            ]
        vol_override = self._vol_override_edit.text().strip()
        copies = int(self._copies_spin.value())
        out: list[LabelItem] = []
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                p = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(p, Perfume):
                    bc = self._batch_by_pid.get(int(p.id), "") if (use_batch and p.id is not None) else ""
                    li = LabelItem(perfume=p, volume_text=vol_override, batch_code=bc)
                    out.extend([li] * copies)
        return out

    def _change_page(self, delta: int) -> None:
        self._current_page += delta
        self._update_preview()

    def _update_preview(self) -> None:
        w_mm, h_mm = self._current_size_mm()
        offset = int(self._offset_spin.value())
        items = self._selected_items()
        pages = paginate_label_items(items, label_w_mm=float(w_mm), label_h_mm=float(h_mm), start_offset=offset)
        total_pages = max(1, len(pages))
        self._current_page = max(0, min(total_pages - 1, self._current_page))
        self._page_lbl.setText(f"Strona {self._current_page + 1} / {total_pages} ({len(items)} etykiet)")
        self._btn_prev_pg.setEnabled(self._current_page > 0)
        self._btn_next_pg.setEnabled(self._current_page + 1 < total_pages)
        self._btn_pdf.setEnabled(bool(items))
        self._btn_png.setEnabled(bool(items))

        img = render_labels_png(
            items,
            label_w_mm=float(w_mm),
            label_h_mm=float(h_mm),
            dark_style=self._chk_dark.isChecked(),
            show_notes=self._chk_notes.isChecked(),
            page_index=self._current_page,
            start_offset=offset,
        )
        pm = QPixmap.fromImage(img).scaled(400, 500, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self._preview_lbl.setPixmap(pm)

    def _on_save_pdf(self) -> None:
        items = self._selected_items()
        if not items:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz arkusz etykiet PDF", "etykiety_odlewki.pdf", "PDF (*.pdf)")
        if not path:
            return
        out_path = Path(path)
        if out_path.suffix.lower() != ".pdf":
            out_path = out_path.with_suffix(".pdf")
        w_mm, h_mm = self._preset_combo.currentData() or (45.0, 25.0)
        try:
            saved = export_labels_pdf(
                items,
                out_path,
                label_w_mm=float(w_mm),
                label_h_mm=float(h_mm),
                dark_style=self._chk_dark.isChecked(),
                show_notes=self._chk_notes.isChecked(),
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
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz arkusze etykiet PNG", "etykiety_odlewki.png", "PNG (*.png)")
        if not path:
            return
        w_mm, h_mm = self._preset_combo.currentData() or (45.0, 25.0)
        try:
            saved = export_labels_pages_png(
                items,
                path,
                label_w_mm=float(w_mm),
                label_h_mm=float(h_mm),
                dark_style=self._chk_dark.isChecked(),
                show_notes=self._chk_notes.isChecked(),
                start_offset=int(self._offset_spin.value()),
            )
        except OSError as exc:
            show_plain_message(self, "Błąd zapisu PNG", str(exc), icon=QMessageBox.Icon.Critical)
            return
        self._status_lbl.setText(f"✓ Zapisano {len(saved)} str. PNG ({saved[0].name}...)")
