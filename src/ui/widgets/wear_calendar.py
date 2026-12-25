"""Interaktywna heatmapa kalendarzowa aktywności noszenia perfum (ostatnie 12 tygodni / rok)."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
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
        self._weeks: int = self._WEEKS
        self._counts: Counter[str] = Counter()
        self._selected_date: str = ""
        self._focused_date: str = ""
        self._end_date: date = datetime.now(tz=UTC).astimezone().date()
        self._cell_rects: list[tuple[QRect, date, int]] = []
        self._month_labels: list[tuple[int, str]] = []
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(self._TOP_PAD + 7 * (self._CELL + self._GAP) + self._BOTTOM_PAD)

    def weeks(self) -> int:
        return self._weeks

    def set_weeks(self, weeks: int) -> None:
        clamped = 52 if int(weeks) >= 52 else 26
        if clamped == self._weeks:
            return
        self._weeks = clamped
        self._rebuild_rects()
        self.updateGeometry()
        self.resize(self.sizeHint())
        self.update()

    def date_range(self) -> tuple[date, date]:
        days_to_sun = (6 - self._end_date.weekday()) % 7
        grid_end = self._end_date + timedelta(days=days_to_sun)
        grid_start = grid_end - timedelta(days=self._weeks * 7 - 1)
        return grid_start, grid_end

    def sizeHint(self) -> QSize:
        return QSize(
            self._LEFT_PAD + self._weeks * (self._CELL + self._GAP) + 36,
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
        today = datetime.now(tz=UTC).astimezone().date()
        min_end = today - timedelta(days=365 * 5)
        for iso_day, cnt in self._counts.items():
            if cnt > 0:
                try:
                    d = date.fromisoformat(iso_day)
                except ValueError:
                    continue
                if d < min_end:
                    min_end = d
        target = self._end_date + timedelta(weeks=int(delta_weeks))
        self._end_date = max(min_end, min(today, target))
        self._rebuild_rects()
        self.update()

    def reset_to_today(self) -> None:
        self._end_date = datetime.now(tz=UTC).astimezone().date()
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
        grid_start, _grid_end = self.date_range()
        f_lbl = self.font()
        f_lbl.setPointSize(8)
        fm = self.fontMetrics()
        try:
            from PySide6.QtGui import QFontMetrics  # noqa: PLC0415

            fm = QFontMetrics(f_lbl)
        except Exception:  # noqa: BLE001
            pass
        max_x = self._LEFT_PAD + self._weeks * (self._CELL + self._GAP) + 32
        last_month_key: tuple[int, int] | None = None
        last_label_end_x = -999
        for wk in range(self._weeks):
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

            today_iso = datetime.now(tz=UTC).astimezone().date().isoformat()
            accent_pen = QPen(base_accent, 1.5)
            sel_pen = QPen(sel_col, 2.0)
            border_pen = QPen(border_col, 1.0)
            for rect, d, cnt in self._cell_rects:
                if cnt <= 0:
                    fill = empty_col
                else:
                    alpha = 95 if cnt == 1 else (165 if cnt == 2 else 245)
                    fill = QColor(base_accent.red(), base_accent.green(), base_accent.blue(), alpha)
                p.setBrush(fill)
                iso = d.isoformat()
                is_sel = iso == self._selected_date
                is_foc = bool(self._focused_date) and iso == self._focused_date and self.hasFocus()
                is_today = iso == today_iso
                if is_sel or is_foc:
                    p.setPen(sel_pen)
                elif is_today:
                    p.setPen(accent_pen)
                else:
                    p.setPen(border_pen)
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

    def set_day_details(self, day_details: dict[str, list[str]] | None) -> None:
        self._day_details: dict[str, list[str]] = dict(day_details or {})

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        hit = self._hit_test(event.position().toPoint())
        if hit is not None:
            d, cnt = hit
            iso = d.isoformat()
            if getattr(self, "_last_hover_date", "") != iso:
                from src.text_utils import pl_plural  # noqa: PLC0415

                self._last_hover_date = iso
                word = pl_plural(cnt, "wpis", "wpisy", "wpisów")
                tip = f"{d.strftime('%d.%m.%Y')}: {cnt} {word}"
                names = getattr(self, "_day_details", {}).get(iso) or []
                if names:
                    shown = names[:5]
                    tip += "\n• " + "\n• ".join(shown)
                    if len(names) > 5:
                        tip += f"\n(+{len(names) - 5} więcej)"
                QToolTip.showText(event.globalPosition().toPoint(), tip, self)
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
            self.setFocus()
            hit = self._hit_test(event.position().toPoint())
            if hit is not None:
                iso = hit[0].isoformat()
                self._focused_date = iso
                self._selected_date = "" if self._selected_date == iso else iso
                self.update()
                self.dateSelected.emit(self._selected_date)
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        delta_map = {
            Qt.Key.Key_Left: -7,
            Qt.Key.Key_Right: 7,
            Qt.Key.Key_Up: -1,
            Qt.Key.Key_Down: 1,
        }
        if key in delta_map:
            grid_start, _grid_end = self.date_range()
            max_day = self._end_date
            cur_iso = self._focused_date or self._selected_date
            try:
                cur_d = date.fromisoformat(cur_iso) if cur_iso else max_day
            except ValueError:
                cur_d = max_day
            nxt = cur_d + timedelta(days=delta_map[key])
            nxt = max(grid_start, min(max_day, nxt))
            self._focused_date = nxt.isoformat()
            self.update()
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            iso = self._focused_date or self._selected_date or self._end_date.isoformat()
            self._focused_date = iso
            self._selected_date = "" if self._selected_date == iso else iso
            self.update()
            self.dateSelected.emit(self._selected_date)
            event.accept()
            return
        if key == Qt.Key.Key_Escape and (self._selected_date or self._focused_date):
            self._selected_date = ""
            self._focused_date = ""
            self.update()
            self.dateSelected.emit("")
            event.accept()
            return
        super().keyPressEvent(event)
