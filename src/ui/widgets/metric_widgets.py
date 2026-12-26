"""Widgety wizualizacji akordów, piramidy nut i parametrów zapachu."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeyEvent, QMouseEvent, QPainter, QPainterPath, QPaintEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from src.models import Accord, PerformanceMetrics, PerfumeNotes
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets.colors import (
    clear_layout_widgets,
    ensure_contrast_text_color,
    make_font,
    parse_css_color,
    plain_label,
    plain_tooltip,
    readable_label_color,
    yiq_luminance,
)
from src.ui.widgets.flow_layout import FlowLayout


class LabeledProgressBar(QWidget):
    """Kontrastowy pasek metryk z etykietą; w trybie clickable reaguje na kliknięcie (np. filtry ze Statystyk)."""

    clicked = Signal()

    def __init__(
        self,
        label: str,
        value_text: str,
        pct: int,
        color: str,
        *,
        palette: ThemePalette = DARK_PALETTE,
        bar_height: int = 8,
        min_bar_pct: int = 0,
        clickable: bool = False,
        tooltip: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._clickable = clickable
        self.setObjectName("LabeledBarRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        if clickable:
            self.setProperty("clickableBar", True)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setStyleSheet(
                "#LabeledBarRow { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 2px 4px; }"
                f"#LabeledBarRow:hover {{ background-color: {palette.surface_hover}; }}"
                f"#LabeledBarRow:focus {{ background-color: {palette.surface_hover}; border-color: {palette.accent}; }}"
            )
            if tooltip:
                self.setToolTip(plain_tooltip(tooltip))
        else:
            self.setStyleSheet("#LabeledBarRow { background: transparent; }")

        vl = QVBoxLayout(self)
        vl.setContentsMargins(4 if clickable else 0, 2 if clickable else 0, 4 if clickable else 0, 2 if clickable else 0)
        vl.setSpacing(3)

        bar_qcolor = parse_css_color(color, palette.accent)
        bar_hex = bar_qcolor.name()
        lbl_hex = readable_label_color(bar_qcolor, palette)
        if palette.name == "light" and yiq_luminance(bar_qcolor) > 205.0:
            bar_hex = bar_qcolor.darker(135).name()

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        l_lbl = plain_label(label)
        l_lbl.setStyleSheet("font-size: 12px; font-weight: 600; background: transparent;")
        v_lbl = plain_label(value_text)
        v_lbl.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {lbl_hex}; background: transparent;")
        top.addWidget(l_lbl)
        top.addStretch()
        top.addWidget(v_lbl)
        vl.addLayout(top)

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(max(min_bar_pct, min(100, pct)))
        bar.setTextVisible(False)
        bar.setFixedHeight(bar_height)
        bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, clickable)
        radius = max(3, bar_height // 2)
        bar.setStyleSheet(
            f"QProgressBar {{ background: {palette.progress_track}; border: none; border-radius: {radius}px; }}"
            f"QProgressBar::chunk {{ background: {bar_hex}; border-radius: {radius}px; }}"
        )
        vl.addWidget(bar)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._clickable and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._clickable and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _AccordBarCanvas(QWidget):
    """Rysuje pasek akordu w dokładnej proporcji procentowej (bez zniekształcania szerokości przez długość nazwy)."""

    def __init__(
        self,
        name: str,
        pct: float,
        bg_color: QColor,
        fg_color: QColor,
        track_color: str,
        text_color: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._name = name
        self._pct = max(0.0, min(100.0, pct))
        self._bg_color = bg_color
        self._fg_color = fg_color
        self._track_color = parse_css_color(track_color, "#263044")
        self._text_color = QColor(text_color)
        self._font = make_font(9.0, QFont.Weight.Bold)
        self.setFixedHeight(24)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        if w <= 2 or h <= 2:
            painter.end()
            return

        track_path = QPainterPath()
        track_path.addRoundedRect(QRectF(0, 0, w, h), 6, 6)
        painter.fillPath(track_path, self._track_color)

        fill_w = max(4.0, w * (self._pct / 100.0)) if self._pct > 0 else 0.0
        if fill_w > 0:
            painter.save()
            painter.setClipPath(track_path)
            fill_path = QPainterPath()
            fill_path.addRoundedRect(QRectF(0, 0, fill_w, h), 6, 6)
            painter.fillPath(fill_path, self._bg_color)
            painter.restore()

        painter.setFont(self._font)
        fm = getattr(self, "_fm", None)
        if fm is None:
            fm = QFontMetrics(self._font)
            self._fm = fm
        text_rect = QRectF(8, 0, max(10.0, w - 16), h)
        elided = fm.elidedText(self._name, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        # Rysuj napis dwukrotnie z clipem: kolor motywu na pustym torze i kontrastowy kolor wewnątrz paska
        painter.setPen(self._text_color)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        if fill_w > 0:
            painter.save()
            painter.setClipPath(track_path)
            clip_fill = QPainterPath()
            clip_fill.addRoundedRect(QRectF(0, 0, fill_w, h), 6, 6)
            painter.setClipPath(clip_fill, Qt.ClipOperation.IntersectClip)
            painter.setPen(self._fg_color)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
            painter.restore()
        painter.end()


class AccordBarsWidget(QWidget):
    termClicked = Signal(str)
    termActionClicked = Signal(str, bool)  # (formatted_term, append)

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._accords: list[Accord] = []
        self._expanded = False
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(5)

    def _emit_term_click(self, name: str, ev) -> None:
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        from src.collection_filter import format_filter_term  # noqa: PLC0415

        mods = ev.modifiers()
        exclude = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        append = bool(mods & Qt.KeyboardModifier.ControlModifier)
        tok = format_filter_term(name, exclude=exclude, quote_multiword=append)
        if not tok:
            return
        self.termActionClicked.emit(tok, append)
        self.termClicked.emit(tok)

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.set_accords(self._accords, expanded=self._expanded)

    def set_accords(self, accords: list[Accord], *, expanded: bool = False) -> None:
        self._accords = list(accords)
        self._expanded = expanded
        clear_layout_widgets(self._layout)

        if not accords:
            empty = QLabel("Brak pobranych akordów — kliknij „Odśwież z sieci”.")
            empty.setProperty("muted", True)
            self._layout.addWidget(empty)
            return

        shown = accords if expanded else accords[:10]
        for accord in shown:
            row = QWidget()
            row.setObjectName("AccordRow")
            row.setStyleSheet("#AccordRow { background: transparent; }")
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            row.setToolTip(
                f"Akord „{accord.name}”\n"
                "Klik = filtruj · Ctrl+klik = dopisz do filtra · Shift+klik = wyklucz"
            )
            row.mousePressEvent = lambda ev, nm=accord.name: self._emit_term_click(nm, ev)  # type: ignore[method-assign]

            def _make_key_handler(nm: str, _orig=row.keyPressEvent):
                def _on_key(ev) -> None:
                    if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                        from src.collection_filter import format_filter_term  # noqa: PLC0415

                        mods = ev.modifiers()
                        exclude = bool(mods & Qt.KeyboardModifier.ShiftModifier)
                        append = bool(mods & Qt.KeyboardModifier.ControlModifier)
                        tok = format_filter_term(nm, exclude=exclude, quote_multiword=append)
                        if tok:
                            self.termActionClicked.emit(tok, append)
                            self.termClicked.emit(tok)
                        ev.accept()
                        return
                    _orig(ev)

                return _on_key

            row.keyPressEvent = _make_key_handler(accord.name)  # type: ignore[method-assign]
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(8)

            pct = max(0.0, min(100.0, accord.percentage if accord.percentage is not None else 50.0))
            bg_c = parse_css_color(accord.color, self._palette.accent)
            fg_c = ensure_contrast_text_color(bg_c, accord.text_color)
            bar_canvas = _AccordBarCanvas(
                accord.name,
                pct,
                bg_c,
                fg_c,
                self._palette.progress_track,
                self._palette.text,
            )
            bar_canvas.setCursor(Qt.CursorShape.PointingHandCursor)
            bar_canvas.mousePressEvent = lambda ev, nm=accord.name: self._emit_term_click(nm, ev)  # type: ignore[method-assign]

            pct_lbl = plain_label(f"{pct:.0f}%")
            pct_lbl.setFixedWidth(36)
            pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            pct_lbl.setProperty("muted", True)
            pct_lbl.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")

            rl.addWidget(bar_canvas, 1)
            rl.addWidget(pct_lbl)
            self._layout.addWidget(row)

        if not expanded and len(accords) > 10:
            from PySide6.QtWidgets import QPushButton  # noqa: PLC0415

            more_btn = QPushButton(f"＋ Pokaż więcej akordów (+{len(accords) - 10})")
            more_btn.setProperty("variant", "ghost")
            more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            more_btn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
            more_btn.clicked.connect(lambda: self.set_accords(self._accords, expanded=True))
            self._layout.addWidget(more_btn)


class NotePyramidWidget(QWidget):
    termClicked = Signal(str)
    termActionClicked = Signal(str, bool)  # (formatted_term, append)

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._notes = PerfumeNotes()
        self._char_words: list[str] = []
        self._sig_mats: list[str] = []
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(10)

    def _emit_term_click(self, text: str, ev) -> None:
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        from src.collection_filter import format_filter_term  # noqa: PLC0415

        mods = ev.modifiers()
        exclude = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        append = bool(mods & Qt.KeyboardModifier.ControlModifier)
        tok = format_filter_term(text, exclude=exclude, quote_multiword=append)
        if not tok:
            return
        self.termActionClicked.emit(tok, append)
        self.termClicked.emit(tok)

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.set_notes(self._notes, character_words=self._char_words, signature_materials=self._sig_mats)

    def set_notes(
        self,
        notes: PerfumeNotes,
        *,
        character_words: list[str] | None = None,
        signature_materials: list[str] | None = None,
    ) -> None:
        self._notes = notes
        self._char_words = list(character_words or [])
        self._sig_mats = list(signature_materials or [])

        clear_layout_widgets(self._layout)

        if not notes.has_any() and not self._char_words and not self._sig_mats:
            empty = QLabel("Brak pobranej piramidy nut.")
            empty.setProperty("muted", True)
            self._layout.addWidget(empty)
            return

        p = self._palette
        sections = [
            ("Nuty głowy (otwarcie)", notes.top, p.blue),
            ("Nuty serca (rozwinięcie)", notes.middle, p.pink),
            ("Nuty bazy (wykończenie)", notes.base, p.accent),
            ("Nuty zapachowe", notes.general, p.purple),
        ]
        for title, items, accent in sections:
            if items:
                self._add_chip_section(title, items, accent)

        if self._sig_mats:
            self._add_chip_section("Kluczowe składniki", self._sig_mats, p.success)
        if self._char_words:
            self._add_chip_section("Charakter zapachu", self._char_words, p.warning)

    def _add_chip_section(self, title: str, items: list[str], accent: str) -> None:
        box = QWidget()
        box.setObjectName("NoteSection")
        box.setStyleSheet("#NoteSection { background: transparent; }")
        vl = QVBoxLayout(box)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(5)

        lbl = QLabel(title)
        lbl.setStyleSheet(f"color: {accent}; font-size: 11px; font-weight: 700; background: transparent;")
        vl.addWidget(lbl)

        c = QColor(accent)
        alpha_bg = 28 if self._palette.name == "dark" else 22
        chips_holder = QWidget()
        chips_holder.setObjectName("NoteChipsHolder")
        # Jeden styl na kontenerze zamiast parsowania QSS osobno dla każdego chipu
        chips_holder.setStyleSheet(
            "#NoteChipsHolder { background: transparent; }"
            "#NoteChipsHolder QLabel {"
            f" background-color: rgba({c.red()}, {c.green()}, {c.blue()}, {alpha_bg});"
            f" border: 1px solid rgba({c.red()}, {c.green()}, {c.blue()}, 110);"
            " border-radius: 11px; padding: 3px 10px; font-size: 12px; font-weight: 600;"
            "}"
        )
        flow = FlowLayout(chips_holder, margin=0, h_spacing=6, v_spacing=6)
        for text in items:
            chip = plain_label(text)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(
                f"„{text}”\nKlik = filtruj · Ctrl+klik = dopisz do filtra · Shift+klik = wyklucz"
            )
            chip.mousePressEvent = lambda ev, t=text: self._emit_term_click(t, ev)  # type: ignore[method-assign]
            flow.addWidget(chip)
        vl.addWidget(chips_holder)
        self._layout.addWidget(box)


class MetricBarsWidget(QWidget):
    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._metrics = PerformanceMetrics()
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.set_metrics(self._metrics)

    def set_metrics(self, m: PerformanceMetrics) -> None:
        self._metrics = m
        clear_layout_widgets(self._layout)

        has_any = False
        has_any |= self._add_score_bars(m)
        has_any |= self._add_parfumo_style_bars(m)
        has_any |= self._add_gender_vote_bars(m)
        has_any |= self._add_season_and_time_bars(m)

        if not has_any:
            empty = QLabel("Brak pobranych parametrów — kliknij „Odśwież z sieci”.")
            empty.setProperty("muted", True)
            self._layout.addWidget(empty)

    def _add_score_bars(self, m: PerformanceMetrics) -> bool:
        p = self._palette
        score_rows: list[tuple[str, float, float, str, str]] = []
        if m.fragrantica_rating:
            votes_s = f" ({m.fragrantica_votes:,} głosów)".replace(",", " ") if m.fragrantica_votes else ""
            score_rows.append(("Fragrantica", m.fragrantica_rating, 5.0, f"{m.fragrantica_rating:.2f} / 5{votes_s}", p.accent))
        if m.parfumo_scent is not None:
            pv = f" ({m.parfumo_scent_votes:,} głosów)".replace(",", " ") if m.parfumo_scent_votes else ""
            score_rows.append(("Zapach (Parfumo)", m.parfumo_scent, 10.0, f"{m.parfumo_scent:.1f} / 10{pv}", p.blue))
        if m.parfumo_longevity is not None:
            pv = f" ({m.parfumo_longevity_votes:,} głosów)".replace(",", " ") if m.parfumo_longevity_votes else ""
            score_rows.append(("Trwałość (Parfumo)", m.parfumo_longevity, 10.0, f"{m.parfumo_longevity:.1f} / 10{pv}", p.success))
        elif m.longevity_score_5 is not None:
            score_rows.append(("Trwałość (Fragr.)", m.longevity_score_5, 5.0, f"{m.longevity_score_5:.2f} / 5", p.success))
        if m.parfumo_sillage is not None:
            pv = f" ({m.parfumo_sillage_votes:,} głosów)".replace(",", " ") if m.parfumo_sillage_votes else ""
            score_rows.append(("Projekcja (Parfumo)", m.parfumo_sillage, 10.0, f"{m.parfumo_sillage:.1f} / 10{pv}", p.purple))
        elif m.sillage_score_5 is not None:
            score_rows.append(("Projekcja (Fragr.)", m.sillage_score_5, 5.0, f"{m.sillage_score_5:.2f} / 5", p.purple))
        if m.parfumo_bottle is not None:
            score_rows.append(("Flakon", m.parfumo_bottle, 10.0, f"{m.parfumo_bottle:.1f} / 10", p.pink))
        if m.parfumo_value is not None:
            score_rows.append(("Cena / Jakość", m.parfumo_value, 10.0, f"{m.parfumo_value:.1f} / 10", p.warning))

        for label, val, max_val, val_text, color in score_rows:
            self._layout.addWidget(LabeledProgressBar(label, val_text, int((val / max_val) * 100), color, palette=p))
        return bool(score_rows)

    def _add_parfumo_style_bars(self, m: PerformanceMetrics) -> bool:
        p = self._palette
        added = False
        for val, left, right, col in (
            (m.parfumo_masculine, "Masculine", "Feminine", p.blue),
            (m.parfumo_modern, "Modern", "Classic", p.success),
        ):
            if val is not None:
                added = True
                iv = max(0, min(100, round(val)))
                self._layout.addWidget(
                    LabeledProgressBar(f"{left} / {right} (Parfumo)", f"{left} {iv}% · {right} {100 - iv}%", iv, col, palette=p)
                )
        return added

    def _add_gender_vote_bars(self, m: PerformanceMetrics) -> bool:
        if not m.gender_votes:
            return False
        p = self._palette
        g_hdr = QLabel("Dla kogo (głosy użytkowników)")
        g_hdr.setProperty("muted", True)
        g_hdr.setStyleSheet("font-size: 11px; font-weight: 700; margin-top: 6px; background: transparent;")
        self._layout.addWidget(g_hdr)
        for key, label, col in (
            ("male", "Męski", p.blue),
            ("male_unisex", "Unisex w stronę męską", p.indigo),
            ("unisex", "Unisex", p.purple),
            ("female_unisex", "Unisex w stronę damską", p.pink),
            ("female", "Damski", p.danger),
        ):
            pct = round(m.gender_votes.get(key, 0))
            self._layout.addWidget(LabeledProgressBar(label, f"{pct}%", pct, col, palette=p))
        return True

    def _add_season_and_time_bars(self, m: PerformanceMetrics) -> bool:
        p = self._palette
        added = False
        if m.seasons:
            added = True
            s_hdr = QLabel("Pory roku")
            s_hdr.setProperty("muted", True)
            s_hdr.setStyleSheet("font-size: 11px; font-weight: 700; margin-top: 6px; background: transparent;")
            self._layout.addWidget(s_hdr)
            grid_row = QWidget()
            grid_row.setObjectName("SeasonRow")
            grid_row.setStyleSheet("#SeasonRow { background: transparent; }")
            hl = QHBoxLayout(grid_row)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(8)
            for key, label, col in (
                ("winter", "Zima", p.blue),
                ("spring", "Wiosna", p.success),
                ("summer", "Lato", p.warning),
                ("autumn", "Jesień", p.orange),
            ):
                pct = round(m.seasons.get(key, 0))
                hl.addWidget(LabeledProgressBar(label, f"{pct}%", pct, col, palette=p, bar_height=7), 1)
            self._layout.addWidget(grid_row)

        if m.time_of_day:
            added = True
            dn_row = QWidget()
            dn_row.setObjectName("DayNightRow")
            dn_row.setStyleSheet("#DayNightRow { background: transparent; }")
            hl = QHBoxLayout(dn_row)
            hl.setContentsMargins(0, 4, 0, 0)
            hl.setSpacing(12)
            for key, label, col in (("day", "Dzień", p.warning), ("night", "Noc / Wieczór", p.indigo)):
                pct = round(m.time_of_day.get(key, 0))
                hl.addWidget(LabeledProgressBar(label, f"{pct}%", pct, col, palette=p, bar_height=7), 1)
            self._layout.addWidget(dn_row)
        return added
