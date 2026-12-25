"""Interaktywna heatmapa kalendarzowa aktywności noszenia perfum (ostatnie 12 tygodni / rok)."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QToolTip, QWidget

from src.ui.theme import DARK_PALETTE, ThemePalette

_MONTH_SHORT_PL: tuple[str, ...] = (
    "Sty", "Lut", "Mar", "Kwi", "Maj", "Cze", "Lip", "Sie", "Wrz", "Paź", "Lis", "Gru"
)


class WearCalendarHeatmap(QWidget):
    """Kompaktowa siatka kalendarzowa (26 tygodni × 7 dni) z etykietami miesięcy, legendą i nawigacją."""

    dateSelected = Signal(str)  # "YYYY-MM-DD" lub "" (wyczyszczenie filtra dnia)

    _WEEKS = 26
    _CELL = 13
    _GAP = 3
    _LEFT_PAD = 24
    _TOP_PAD = 20
    _BOTTOM_PAD = 22

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._counts: Counter[str] = Counter()
        self._selected_date: str = ""
        self._end_date: date = date.today()  # noqa: DTZ011
        self._cell_rects: list[tuple[QRect, date, int]] = []
        self._month_labels: list[tuple[int, str]] = []
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(self._TOP_PAD + 7 * (self._CELL + self._GAP) + self._BOTTOM_PAD)

    def sizeHint(self) -> QSize:
        return QSize(
            self._LEFT_PAD + self._WEEKS * (self._CELL + self._GAP) + 36,
            self._TOP_PAD + 7 * (self._CELL + self._GAP) + self._BOTTOM_PAD,
        )

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.update()

    def end_date(self) -> date:
        return self._end_date

    def set_activity(self, counts_by_day: Counter[str] | dict[str, int], *, end_date: date | None = None) -> None:
        self._counts = Counter(counts_by_day)
        if end_date is not None:
            self._end_date = end_date
        self._rebuild_rects()
        self.update()

    def shift_weeks(self, delta_weeks: int) -> None:
        today = date.today()  # noqa: DTZ011
        target = self._end_date + timedelta(weeks=int(delta_weeks))
        self._end_date = min(today, target)
        self._rebuild_rects()
        self.update()

    def reset_to_today(self) -> None:
        self._end_date = date.today()  # noqa: DTZ011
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
        self._month_labels.clear()
        self._last_hover_date = ""
        # Wyrównaj koniec siatki do niedzieli tygodnia zawierającego end_date
        days_to_sun = (6 - self._end_date.weekday()) % 7
        grid_end = self._end_date + timedelta(days=days_to_sun)
        grid_start = grid_end - timedelta(days=self._WEEKS * 7 - 1)
        f_lbl = self.font()
        f_lbl.setPointSize(8)
        fm = self.fontMetrics()
        try:
            from PySide6.QtGui import QFontMetrics  # noqa: PLC0415

            fm = QFontMetrics(f_lbl)
        except Exception:  # noqa: BLE001
            pass
        max_x = self._LEFT_PAD + self._WEEKS * (self._CELL + self._GAP) + 32
        last_month_key: tuple[int, int] | None = None
        last_label_end_x = -999
        for wk in range(self._WEEKS):
            wk_first = grid_start + timedelta(days=wk * 7)
            x = self._LEFT_PAD + wk * (self._CELL + self._GAP)
            m_key = (wk_first.year, wk_first.month)
            if wk_first <= self._end_date and m_key != last_month_key:
                lbl = _MONTH_SHORT_PL[wk_first.month - 1]
                if wk == 0 or wk_first.month == 1:
                    lbl = f"{lbl} '{str(wk_first.year)[-2:]}"
                lbl_w = max(28, fm.horizontalAdvance(lbl) + 6)
                if x >= last_label_end_x and x + lbl_w <= max_x:
                    self._month_labels.append((x, lbl))
                    last_month_key = m_key
                    last_label_end_x = x + lbl_w
            for dow in range(7):
                d = grid_start + timedelta(days=wk * 7 + dow)
                if d > self._end_date:
                    continue
                y = self._TOP_PAD + dow * (self._CELL + self._GAP)
                cnt = int(self._counts.get(d.isoformat(), 0))
                self._cell_rects.append((QRect(x, y, self._CELL, self._CELL), d, cnt))

    def paintEvent(self, _event: QPaintEvent) -> None:
        if not self._cell_rects:
            self._rebuild_rects()
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)

            p.setPen(QColor(self._palette.text_muted))
            f = p.font()
            f.setPointSize(8)
            p.setFont(f)
            # Etykiety miesięcy nad siatką
            for mx, m_lbl in self._month_labels:
                p.drawText(mx, self._TOP_PAD - 6, m_lbl)

            # Etykiety dni (Pn, Śr, Pt)
            for dow, lbl in ((0, "Pn"), (2, "Śr"), (4, "Pt")):
                y = self._TOP_PAD + dow * (self._CELL + self._GAP) + self._CELL - 2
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

            # Legenda intensywności pod siatką (0, 1, 2, 3+ wpisów)
            leg_y = self._TOP_PAD + 7 * (self._CELL + self._GAP) + 5
            lx = self._LEFT_PAD
            p.setPen(QColor(self._palette.text_muted))
            p.drawText(lx, leg_y + 10, "Mniej")
            lx += 34
            for alpha in (0, 95, 165, 245):
                fill = empty_col if alpha == 0 else QColor(base_accent.red(), base_accent.green(), base_accent.blue(), alpha)
                p.setBrush(fill)
                p.setPen(border_col)
                p.drawRoundedRect(QRect(lx, leg_y, 11, 11), 2, 2)
                lx += 15
            p.setPen(QColor(self._palette.text_muted))
            p.drawText(lx + 3, leg_y + 10, "Więcej (1 / 2 / 3+ wpisów)")
        finally:
            p.end()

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
                from src.text_utils import pl_plural  # noqa: PLC0415

                self._last_hover_date = iso
                word = pl_plural(cnt, "wpis", "wpisy", "wpisów")
                QToolTip.showText(event.globalPosition().toPoint(), f"{d.strftime('%d.%m.%Y')}: {cnt} {word}", self)
        else:
            if getattr(self, "_last_hover_date", ""):
                self._last_hover_date = ""
                QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._last_hover_date = ""
        QToolTip.hideText()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_test(event.position().toPoint())
            if hit is not None:
                iso = hit[0].isoformat()
                self._selected_date = "" if self._selected_date == iso else iso
                self.update()
                self.dateSelected.emit(self._selected_date)
        super().mousePressEvent(event)
