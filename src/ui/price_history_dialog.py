"""Dialog pełnej chronologicznej historii cen PerfumeHub dla wybranego zapachu."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import set_plain_text_format


def _format_recorded_at(iso_str: str) -> str:
    raw = (iso_str or "").strip()
    if len(raw) >= 16 and "T" in raw:
        date_p, time_p = raw[:10], raw[11:16]
        parts = date_p.split("-")
        if len(parts) == 3:
            return f"{parts[2]}.{parts[1]}.{parts[0]} {time_p}"
    return raw or "—"


class PriceHistoryDialog(QDialog):
    """Wyświetla chronologiczną tabelę zapisanych odczytów cen z PerfumeHub.pl."""

    def __init__(
        self,
        title: str,
        history_rows: Sequence[dict[str, Any]],
        *,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        # Posortuj od najstarszego do najnowszego do wyliczenia delt, potem pokaż najnowsze na górze
        self._chronological = sorted(
            [dict(r) for r in history_rows],
            key=lambda r: str(r.get("recorded_at") or ""),
        )
        self._palette = palette
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(2000)
        self._copy_reset_timer.timeout.connect(lambda: self._btn_copy.setText("📋 Kopiuj tabelę"))

        self.setWindowTitle(f"📈 Historia cen PerfumeHub — {title}")
        self.resize(640, 420)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = set_plain_text_format(QLabel(f"📈 Historia cen: {self._title}"))
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        per100_vals = [float(r.get("per_100ml") or 0.0) for r in self._chronological if float(r.get("per_100ml") or 0.0) > 0]
        summary_parts = [f"Odczyty: {len(self._chronological)}"]
        if per100_vals:
            summary_parts.append(f"Min: {min(per100_vals):.2f} zł/100 ml")
            summary_parts.append(f"Max: {max(per100_vals):.2f} zł/100 ml")
            if len(per100_vals) >= 2 and per100_vals[0] > 0:
                diff = per100_vals[-1] - per100_vals[0]
                pct = (diff / per100_vals[0]) * 100.0
                sign = "+" if diff > 0 else ""
                summary_parts.append(f"Od początku: {sign}{diff:.2f} zł ({sign}{pct:.1f}%)")
        self._summary_lbl = set_plain_text_format(QLabel(" · ".join(summary_parts)))
        self._summary_lbl.setProperty("muted", True)
        root.addWidget(self._summary_lbl)

        self._table = QTableWidget(len(self._chronological), 5)
        self._table.setHorizontalHeaderLabels(["Data odczytu", "Najniższa cena", "Pojemność", "Cena / 100 ml", "Zmiana"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        th = self._table.horizontalHeader()
        th.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4):
            th.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)

        # Wylicz delty względem poprzedniego chronologicznie odczytu
        rows_with_delta: list[tuple[dict[str, Any], float | None, float | None]] = []
        prev_per100: float | None = None
        for r in self._chronological:
            cur_p100 = float(r.get("per_100ml") or 0.0)
            if prev_per100 is not None and prev_per100 > 0 and cur_p100 > 0:
                delta_pln = cur_p100 - prev_per100
                delta_pct = (delta_pln / prev_per100) * 100.0
            else:
                delta_pln = None
                delta_pct = None
            rows_with_delta.append((r, delta_pln, delta_pct))
            if cur_p100 > 0:
                prev_per100 = cur_p100

        # Pokaż najnowsze u góry
        for row_idx, (r, d_pln, d_pct) in enumerate(reversed(rows_with_delta)):
            date_txt = _format_recorded_at(str(r.get("recorded_at") or ""))
            price_pln = float(r.get("price_pln") or 0.0)
            vol_ml = float(r.get("volume_ml") or 0.0)
            per100 = float(r.get("per_100ml") or 0.0)

            self._table.setItem(row_idx, 0, QTableWidgetItem(date_txt))
            it_price = QTableWidgetItem(f"{price_pln:.2f} zł" if price_pln > 0 else "—")
            it_price.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._table.setItem(row_idx, 1, it_price)

            it_vol = QTableWidgetItem(f"{vol_ml:g} ml" if vol_ml > 0 else "—")
            it_vol.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(row_idx, 2, it_vol)

            it_p100 = QTableWidgetItem(f"{per100:.2f} zł" if per100 > 0 else "—")
            it_p100.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._table.setItem(row_idx, 3, it_p100)

            if d_pln is not None and d_pct is not None:
                sign = "+" if d_pln > 0 else ""
                delta_txt = f"{sign}{d_pln:.2f} zł ({sign}{d_pct:.1f}%)" if abs(d_pln) >= 0.01 else "bez zmian"
                it_delta = QTableWidgetItem(delta_txt)
                if d_pln < -0.01:
                    it_delta.setForeground(QColor(self._palette.success))
                elif d_pln > 0.01:
                    it_delta.setForeground(QColor(self._palette.danger))
            else:
                it_delta = QTableWidgetItem("—")
            it_delta.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(row_idx, 4, it_delta)
            self._table.setRowHeight(row_idx, 30)

        root.addWidget(self._table, 1)

        btns = QHBoxLayout()
        self._btn_copy = QPushButton("📋 Kopiuj tabelę")
        self._btn_copy.setAutoDefault(False)
        self._btn_copy.setEnabled(bool(self._chronological))
        self._btn_copy.clicked.connect(self._on_copy)
        btns.addWidget(self._btn_copy)
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.setProperty("variant", "primary")
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def format_table_text(self) -> str:
        """Formatuje tabelę historii cen jako tekst Markdown do schowka."""
        if not self._chronological:
            return ""
        lines = [
            f"Historia cen PerfumeHub — {self._title}",
            "| Data | Najniższa cena | Pojemność | Cena / 100 ml | Zmiana |",
            "| --- | ---: | :---: | ---: | :---: |",
        ]
        for row_idx in range(self._table.rowCount()):
            cols = [
                (self._table.item(row_idx, c).text() if self._table.item(row_idx, c) is not None else "")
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
