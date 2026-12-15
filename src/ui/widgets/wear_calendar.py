"""Interaktywna heatmapa kalendarzowa aktywności noszenia perfum (ostatnie 12 tygodni / rok)."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QToolTip, QWidget

from src.ui.theme import DARK_PALETTE, ThemePalette


class WearCalendarHeatmap(QWidget):
    """Kompaktowa siatka kalendarzowa (26 tygodni × 7 dni) z klikalnym wyborem dnia."""

    dateSelected = Signal(str)  # "YYYY-MM-DD" lub "" (wyczyszczenie filtra dnia)

    _WEEKS = 26
    _CELL = 13
    _GAP = 3

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._counts: Counter[str] = Counter()
        self._selected_date: str = ""
        self._end_date: date = date.today()  # noqa: DTZ011
        self._cell_rects: list[tuple[QRect, date, int]] = []
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(7 * (self._CELL + self._GAP) + 18)

    def sizeHint(self) -> QSize:
        return QSize(self._WEEKS * (self._CELL + self._GAP) + 28, 7 * (self._CELL + self._GAP) + 18)

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.update()

    def set_activity(self, counts_by_day: Counter[str] | dict[str, int], *, end_date: date | None = None) -> None:
        self._counts = Counter(counts_by_day)
        self._end_date = end_date or date.today()  # noqa: DTZ011
        self._rebuild_rects()
        self.update()

    def clear_selected_date(self) -> None:
        if self._selected_date:
            self._selected_date = ""
            self.update()

    def selected_date(self) -> str:
        return self._selected_date

    def _rebuild_rects(self) -> None:
        self._cell_rects.clear()
        # Wyrównaj koniec siatki do niedzieli tygodnia zawierającego end_date
        days_to_sun = (6 - self._end_date.weekday()) % 7
        grid_end = self._end_date + timedelta(days=days_to_sun)
        grid_start = grid_end - timedelta(days=self._WEEKS * 7 - 1)
        left_pad = 22
        top_pad = 6
        for wk in range(self._WEEKS):
            for dow in range(7):
                d = grid_start + timedelta(days=wk * 7 + dow)
                if d > self._end_date:
                    continue
                x = left_pad + wk * (self._CELL + self._GAP)
                y = top_pad + dow * (self._CELL + self._GAP)
                cnt = int(self._counts.get(d.isoformat(), 0))
                self._cell_rects.append((QRect(x, y, self._CELL, self._CELL), d, cnt))

    def paintEvent(self, _event: QPaintEvent) -> None:
        if not self._cell_rects:
            self._rebuild_rects()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Etykiety dni (Pn, Śr, Pt)
        p.setPen(QColor(self._palette.text_muted))
        f = p.font()
        f.setPointSize(8)
        p.setFont(f)
        for dow, lbl in ((0, "Pn"), (2, "Śr"), (4, "Pt")):
            y = 6 + dow * (self._CELL + self._GAP) + self._CELL - 2
            p.drawText(2, y, lbl)

        base_accent = QColor(self._palette.accent)
        empty_col = QColor(self._palette.surface_alt)
        border_col = QColor(self._palette.border)
        sel_col = QColor(self._palette.text)

        for rect, d, cnt in self._cell_rects:
            if cnt <= 0:
                fill = empty_col
            else:
                alpha = 95 if cnt == 1 else (165 if cnt == 2 else 245)
                fill = QColor(base_accent.red(), base_accent.green(), base_accent.blue(), alpha)
            p.setBrush(fill)
            is_sel = d.isoformat() == self._selected_date
            p.setPen(sel_col if is_sel else border_col)
            p.drawRoundedRect(rect, 3, 3)

    def _hit_test(self, pos) -> tuple[date, int] | None:
        for rect, d, cnt in self._cell_rects:
            if rect.contains(pos):
                return d, cnt
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        hit = self._hit_test(event.position().toPoint())
        if hit is not None:
            d, cnt = hit
            iso = d.isoformat()
            if getattr(self, "_last_hover_date", "") != iso:
                self._last_hover_date = iso
                QToolTip.showText(event.globalPosition().toPoint(), f"{d.strftime('%d.%m.%Y')}: {cnt} wpisów", self)
        else:
            if getattr(self, "_last_hover_date", ""):
                self._last_hover_date = ""
                QToolTip.hideText()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_test(event.position().toPoint())
            if hit is not None:
                iso = hit[0].isoformat()
                self._selected_date = "" if self._selected_date == iso else iso
                self.update()
                self.dateSelected.emit(self._selected_date)
        super().mousePressEvent(event)
