"""Dialog pełnej chronologicznej historii cen PerfumeHub dla wybranego zapachu."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import set_plain_text_format, show_plain_message


class _SortValueItem(QTableWidgetItem):
    """Komórka tabeli sortowana po wartości liczbowej lub dacie ISO."""

    def __init__(self, text: str, sort_val: float | str | None = None) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _SortValueItem):
            if self._sort_val is None:
                return False
            if other._sort_val is None:
                return True
            if isinstance(self._sort_val, (int, float)) and isinstance(other._sort_val, (int, float)):
                return self._sort_val < other._sort_val
            return str(self._sort_val) < str(other._sort_val)
        return super().__lt__(other)


def _format_recorded_at(iso_str: str) -> str:
    raw = (iso_str or "").strip()
    if len(raw) >= 16 and "T" in raw:
        date_p, time_p = raw[:10], raw[11:16]
        parts = date_p.split("-")
        if len(parts) == 3:
            return f"{parts[2]}.{parts[1]}.{parts[0]} {time_p}"
    return raw or "—"


class PriceHistoryDialog(QDialog):
    """Wyświetla chronologiczną tabelę zapisanych odczytów cen z PerfumeHub.pl (z filtrem pojemności, usuwaniem i CSV)."""

    def __init__(
        self,
        title: str,
        history_rows: Sequence[dict[str, Any]],
        *,
        on_delete_entry: Callable[[int], bool] | None = None,
        on_restore_entry: Callable[[dict[str, Any]], int | None] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._on_delete_entry = on_delete_entry
        self._on_restore_entry = on_restore_entry
        self._undo_deleted: list[list[dict[str, Any]]] = []
        self.deleted_any = False
        # Posortuj od najstarszego do najnowszego do wyliczenia delt, potem pokaż najnowsze na górze
        self._chronological = sorted(
            [dict(r) for r in history_rows],
            key=lambda r: str(r.get("recorded_at") or ""),
        )
        self._visible_rows: list[dict[str, Any]] = list(self._chronological)
        self._palette = palette
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(2000)
        self._copy_reset_timer.timeout.connect(lambda: self._btn_copy.setText("📋 Kopiuj tabelę"))

        self.setWindowTitle(f"📈 Historia cen PerfumeHub — {title}")
        self.resize(700, 460)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = set_plain_text_format(QLabel(f"📈 Historia cen: {self._title}"))
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        flt_row = QHBoxLayout()
        flt_row.setSpacing(8)
        self._vol_filter = QComboBox()
        self._vol_filter.addItem("Pojemność: wszystkie", "all")
        self._vol_filter.addItem("Tylko flakony (≥ 15 ml)", "bottles")
        vols = sorted({round(float(r.get("volume_ml") or 0.0), 1) for r in self._chronological if float(r.get("volume_ml") or 0.0) > 0})
        for v in vols:
            self._vol_filter.addItem(f"Tylko {v:g} ml", f"vol:{v:g}")
        self._vol_filter.currentIndexChanged.connect(self._render_table)
        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setProperty("muted", True)
        self._chk_pl_csv = QCheckBox("Przecinek dziesiętny (Excel PL)")
        self._chk_pl_csv.setToolTip("Eksportuje liczby z przecinkiem dziesiętnym (np. 199,99)")
        flt_row.addWidget(self._vol_filter)
        flt_row.addWidget(self._summary_lbl, 1)
        flt_row.addWidget(self._chk_pl_csv)
        root.addLayout(flt_row)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["Data odczytu", "Najniższa cena", "Pojemność", "Cena / 100 ml", "Zmiana"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.verticalHeader().setVisible(False)
        th = self._table.horizontalHeader()
        th.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4):
            th.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self._table, 1)

        btns = QHBoxLayout()
        self._btn_copy = QPushButton("📋 Kopiuj tabelę")
        self._btn_copy.setAutoDefault(False)
        self._btn_copy.clicked.connect(self._on_copy)
        self._btn_csv = QPushButton("💾 Eksport CSV")
        self._btn_csv.setAutoDefault(False)
        self._btn_csv.clicked.connect(self._on_export_csv)
        btns.addWidget(self._btn_copy)
        btns.addWidget(self._btn_csv)
        if self._on_delete_entry is not None:
            self._btn_del = QPushButton("🗑 Usuń zaznaczone")
            self._btn_del.setProperty("variant", "danger")
            self._btn_del.setAutoDefault(False)
            self._btn_del.clicked.connect(lambda: self._on_delete_selected(confirm=True))
            btns.addWidget(self._btn_del)
            if self._on_restore_entry is not None:
                self._btn_undo_del = QPushButton("↩ Cofnij")
                self._btn_undo_del.setAutoDefault(False)
                self._btn_undo_del.hide()
                self._btn_undo_del.clicked.connect(self._on_undo_deleted)
                btns.addWidget(self._btn_undo_del)
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.setProperty("variant", "primary")
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)
        self._render_table()

    def _filtered_chronological(self) -> list[dict[str, Any]]:
        flt = str(self._vol_filter.currentData() or "all")
        if flt == "bottles":
            return [r for r in self._chronological if float(r.get("volume_ml") or 0.0) >= 15.0]
        if flt.startswith("vol:"):
            target = float(flt[4:])
            return [r for r in self._chronological if abs(float(r.get("volume_ml") or 0.0) - target) <= 0.5]
        return list(self._chronological)

    def _render_table(self) -> None:
        filtered = self._filtered_chronological()
        self._visible_rows = list(reversed(filtered))
        per100_vals = [float(r.get("per_100ml") or 0.0) for r in filtered if float(r.get("per_100ml") or 0.0) > 0]
        summary_parts = [f"Odczyty: {len(filtered)}"]
        if per100_vals:
            summary_parts.append(f"Min: {min(per100_vals):.2f} zł/100 ml")
            summary_parts.append(f"Max: {max(per100_vals):.2f} zł/100 ml")
            if len(per100_vals) >= 2 and per100_vals[0] > 0:
                diff = per100_vals[-1] - per100_vals[0]
                pct = (diff / per100_vals[0]) * 100.0
                sign = "+" if diff > 0 else ""
                summary_parts.append(f"Od początku: {sign}{diff:.2f} zł ({sign}{pct:.1f}%)")
        self._summary_lbl.setText(" · ".join(summary_parts))

        rows_with_delta: list[tuple[dict[str, Any], float | None, float | None, bool]] = []
        prev_per100: float | None = None
        prev_vol: float | None = None
        for r in filtered:
            cur_p100 = float(r.get("per_100ml") or 0.0)
            cur_vol = float(r.get("volume_ml") or 0.0)
            vol_changed = prev_vol is not None and cur_vol > 0 and prev_vol > 0 and abs(cur_vol - prev_vol) > 0.5
            if prev_per100 is not None and prev_per100 > 0 and cur_p100 > 0 and not vol_changed:
                delta_pln = cur_p100 - prev_per100
                delta_pct = (delta_pln / prev_per100) * 100.0
            else:
                delta_pln = None
                delta_pct = None
            rows_with_delta.append((r, delta_pln, delta_pct, vol_changed))
            if cur_p100 > 0:
                prev_per100 = cur_p100
            if cur_vol > 0:
                prev_vol = cur_vol

        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(rows_with_delta))
        for row_idx, (r, d_pln, d_pct, vol_changed) in enumerate(reversed(rows_with_delta)):
            iso_dt = str(r.get("recorded_at") or "")
            date_txt = _format_recorded_at(iso_dt)
            price_pln = float(r.get("price_pln") or 0.0)
            vol_ml = float(r.get("volume_ml") or 0.0)
            per100 = float(r.get("per_100ml") or 0.0)

            it_dt = _SortValueItem(date_txt, iso_dt)
            if r.get("id") is not None:
                it_dt.setData(Qt.ItemDataRole.UserRole, int(r["id"]))
            self._table.setItem(row_idx, 0, it_dt)
            it_price = _SortValueItem(f"{price_pln:.2f} zł" if price_pln > 0 else "—", price_pln if price_pln > 0 else None)
            it_price.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._table.setItem(row_idx, 1, it_price)

            it_vol = _SortValueItem(f"{vol_ml:g} ml" if vol_ml > 0 else "—", vol_ml if vol_ml > 0 else None)
            it_vol.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(row_idx, 2, it_vol)

            it_p100 = _SortValueItem(f"{per100:.2f} zł" if per100 > 0 else "—", per100 if per100 > 0 else None)
            it_p100.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._table.setItem(row_idx, 3, it_p100)

            if vol_changed:
                it_delta = _SortValueItem("inna poj.", None)
                it_delta.setForeground(QColor(self._palette.warning))
                it_delta.setToolTip("Zmieniła się pojemność najtańszego wariantu — pominięto porównanie procentowe")
            elif d_pln is not None and d_pct is not None:
                sign = "+" if d_pln > 0 else ""
                delta_txt = f"{sign}{d_pln:.2f} zł ({sign}{d_pct:.1f}%)" if abs(d_pln) >= 0.01 else "bez zmian"
                it_delta = _SortValueItem(delta_txt, d_pln)
                if d_pln <= -0.01:
                    it_delta.setForeground(QColor(self._palette.success))
                elif d_pln >= 0.01:
                    it_delta.setForeground(QColor(self._palette.danger))
            else:
                it_delta = _SortValueItem("—", None)
            it_delta.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(row_idx, 4, it_delta)
            self._table.setRowHeight(row_idx, 30)
        self._table.setSortingEnabled(True)

        has_any = bool(filtered)
        self._btn_copy.setEnabled(has_any)
        self._btn_csv.setEnabled(has_any)
        if hasattr(self, "_btn_del"):
            self._btn_del.setEnabled(has_any)

    def _on_delete_selected(self, *, confirm: bool = False) -> None:
        if self._on_delete_entry is None:
            return
        sm = self._table.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}) if sm is not None else []
        if not rows and self._table.currentRow() >= 0:
            rows = [self._table.currentRow()]
        ids: list[int] = []
        for row in rows:
            it = self._table.item(row, 0)
            eid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(eid, int):
                ids.append(eid)
        if not ids:
            return
        if confirm:
            undo_note = " (możesz cofnąć)" if self._on_restore_entry is not None else ""
            reply = show_plain_message(
                self,
                "Usuń odczyty cen",
                f"Usunąć {len(ids)} zaznaczonych odczytów z historii cen{undo_note}?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        deleted_rows: list[dict[str, Any]] = []
        id_set = set(ids)
        for r in self._chronological:
            rid = r.get("id")
            if isinstance(rid, int) and rid in id_set and self._on_delete_entry(rid):
                deleted_rows.append(dict(r))
        if deleted_rows:
            self.deleted_any = True
            del_ids = {r.get("id") for r in deleted_rows}
            self._chronological = [r for r in self._chronological if r.get("id") not in del_ids]
            if self._on_restore_entry is not None:
                self._undo_deleted.append(deleted_rows)
                if hasattr(self, "_btn_undo_del"):
                    self._btn_undo_del.show()
            self._status_lbl.setText(f"🗑 Usunięto {len(deleted_rows)} odczytów.")
            self._render_table()

    def _on_undo_deleted(self) -> None:
        if self._on_restore_entry is None or not self._undo_deleted:
            return
        batch = self._undo_deleted.pop()
        restored = 0
        for row_dict in batch:
            new_id = self._on_restore_entry(row_dict)
            if new_id is not None:
                copy_r = dict(row_dict)
                copy_r["id"] = int(new_id)
                self._chronological.append(copy_r)
                restored += 1
        self._chronological.sort(key=lambda r: str(r.get("recorded_at") or ""))
        if hasattr(self, "_btn_undo_del"):
            self._btn_undo_del.setVisible(bool(self._undo_deleted))
        self._status_lbl.setText(f"↩ Przywrócono {restored} odczytów.")
        self._render_table()

    def _on_export_csv(self) -> None:
        from pathlib import Path  # noqa: PLC0415

        path, _flt = QFileDialog.getSaveFileName(self, "Zapisz historię cen CSV", "historia_cen.csv", "CSV (*.csv)")
        if not path:
            return
        out = Path(path)
        if out.suffix.lower() != ".csv":
            out = out.with_suffix(".csv")
        use_comma = hasattr(self, "_chk_pl_csv") and self._chk_pl_csv.isChecked()

        def _fmt_num(val: float, spec: str) -> str:
            txt = format(val, spec)
            return txt.replace(".", ",") if use_comma else txt

        lines = ["Data;Cena (PLN);Pojemnosc (ml);Cena za 100ml (PLN)"]
        lines.extend(
            f"{_format_recorded_at(str(r.get('recorded_at') or ''))};"
            f"{_fmt_num(float(r.get('price_pln') or 0.0), '.2f')};"
            f"{_fmt_num(float(r.get('volume_ml') or 0.0), 'g')};"
            f"{_fmt_num(float(r.get('per_100ml') or 0.0), '.2f')}"
            for r in self._visible_rows
        )
        try:
            out.write_text("\n".join(lines), encoding="utf-8-sig")
        except OSError as exc:
            show_plain_message(self, "Błąd zapisu CSV", f"Nie udało się zapisać pliku:\n{exc}", icon=QMessageBox.Icon.Critical)
            return
        self._status_lbl.setText(f"✓ Zapisano CSV: {out.name}")

    def done(self, result: int) -> None:
        if hasattr(self, "_copy_reset_timer"):
            self._copy_reset_timer.stop()
        super().done(result)

    def format_table_text(self) -> str:
        """Formatuje tabelę historii cen jako tekst Markdown do schowka."""
        if not self._visible_rows:
            return ""

        def _md(txt: str) -> str:
            return txt.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()

        lines = [
            f"Historia cen PerfumeHub — {_md(self._title)}",
            "| Data | Najniższa cena | Pojemność | Cena / 100 ml | Zmiana |",
            "| --- | ---: | :---: | ---: | :---: |",
        ]
        for row_idx in range(self._table.rowCount()):
            cols = [
                _md(self._table.item(row_idx, c).text() if self._table.item(row_idx, c) is not None else "")
                for c in range(5)
            ]
            lines.append("| " + " | ".join(cols) + " |")
        return "\n".join(lines)

    def _on_copy(self) -> None:
        txt = self.format_table_text()
        if not txt:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(txt)
            self._btn_copy.setText("✓ Skopiowano")
            self._copy_reset_timer.start()
