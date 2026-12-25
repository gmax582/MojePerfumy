"""Dialog rocznego/kwartalnego/miesięcznego podsumowania „Perfume Wrapped” z eksportem Markdown i karty PNG."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.db_transactions_mixin import LedgerTransaction
from src.models import Perfume, PerfumeNoteEntry
from src.ranking_engine import RankingSession
from src.ui.theme import DARK_PALETTE, LIGHT_PALETTE, ThemePalette
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format
from src.year_review import (
    _MONTH_NAMES_PL,
    YearReviewReport,
    build_year_review,
    format_year_review_markdown,
    render_year_review_card,
)


class YearReviewDialog(QDialog):
    """Generuje retrospektywę kolekcjonera (rok, kwartał, miesiąc lub cały czas) z eksportem Markdown i PNG."""

    def __init__(
        self,
        owned_perfumes: Sequence[Perfume],
        notes: Sequence[PerfumeNoteEntry],
        sessions: Sequence[RankingSession],
        transactions: Sequence[LedgerTransaction] = (),
        *,
        on_jump_perfume: Callable[[int], None] | None = None,
        all_perfumes: Sequence[Perfume] | None = None,
        profile_name: str = "",
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("✨ Rocznik Kolekcjonera — Perfume Wrapped")
        self.resize(740, 560)
        self._profile_name = profile_name
        self._owned = list(owned_perfumes)
        self._all_perfumes = list(all_perfumes) if all_perfumes is not None else None
        self._notes = list(notes)
        self._sessions = list(sessions)
        self._txs = list(transactions)
        self._on_jump = on_jump_perfume
        self._palette = palette
        self._report: YearReviewReport | None = None
        self._build_ui()
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        hdr = QLabel("✨ Perfume Wrapped — Podsumowanie okresu")
        hdr.setProperty("sectionTitle", True)
        cur_y = datetime.now(tz=UTC).astimezone().year
        self._year_spin = QSpinBox()
        self._year_spin.setRange(min(2015, cur_y - 10), max(2035, cur_y + 10))
        self._year_spin.setValue(cur_y)
        self._year_spin.valueChanged.connect(self._refresh)
        self._q_combo = QComboBox()
        self._q_combo.addItem("Cały rok", ("year", None))
        self._q_combo.addItem("Cały czas (wszystkie lata)", ("all", None))
        for q in (1, 2, 3, 4):
            self._q_combo.addItem(f"Q{q}", ("quarter", q))
        for m in range(1, 13):
            self._q_combo.addItem(_MONTH_NAMES_PL[m], ("month", m))
        self._q_combo.currentIndexChanged.connect(self._refresh)
        top.addWidget(hdr, 1)
        top.addWidget(self._year_spin)
        top.addWidget(self._q_combo)
        root.addLayout(top)

        self._tabs = QTabWidget()
        self._preview = QPlainTextEdit()
        self._preview.setReadOnly(True)
        self._tabs.addTab(self._preview, "📝 Markdown")
        self._png_preview_lbl = QLabel()
        self._png_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._tabs.addTab(self._png_preview_lbl, "🖼️ Podgląd karty PNG")
        root.addWidget(self._tabs, 1)

        jump_row = QHBoxLayout()
        self._jump_combo = QComboBox()
        self._btn_jump = QPushButton("👁 Pokaż z Top 5")
        self._btn_jump.setEnabled(False)
        self._btn_jump.clicked.connect(self._on_jump_top)
        jump_row.addWidget(QLabel("Szybki skok:"))
        jump_row.addWidget(self._jump_combo, 1)
        jump_row.addWidget(self._btn_jump)
        root.addLayout(jump_row)

        btns = QHBoxLayout()
        self._card_theme_combo = QComboBox()
        self._card_theme_combo.addItem("PNG: Ciemny", "dark")
        self._card_theme_combo.addItem("PNG: Jasny", "light")
        is_dark = QColor(self._palette.bg).lightness() < 128
        self._card_theme_combo.setCurrentIndex(0 if is_dark else 1)
        self._btn_copy = QPushButton("📋 Kopiuj Markdown")
        self._btn_copy.clicked.connect(self._on_copy)
        btn_save_md = QPushButton("💾 Zapisz .md...")
        btn_save_md.clicked.connect(self._on_save_md)
        btn_copy_png = QPushButton("🖼️ Kopiuj kartę")
        btn_copy_png.clicked.connect(self._on_copy_png)
        btn_png = QPushButton("🖼️ Zapisz kartę PNG...")
        btn_png.setProperty("variant", "primary")
        btn_png.clicked.connect(self._on_save_png)
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btns.addWidget(self._card_theme_combo)
        self._card_theme_combo.currentIndexChanged.connect(self._update_png_preview)
        btns.addWidget(self._btn_copy)
        btns.addWidget(btn_save_md)
        btns.addWidget(btn_copy_png)
        btns.addWidget(btn_png)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _refresh(self) -> None:
        raw_mode = self._q_combo.currentData()
        mode, val = raw_mode if isinstance(raw_mode, tuple) else ("year", None)
        self._year_spin.setEnabled(mode != "all")
        self._report = build_year_review(
            self._owned,
            self._notes,
            self._sessions,
            self._txs,
            year=self._year_spin.value(),
            quarter=int(val) if mode == "quarter" and isinstance(val, int) else None,
            month=int(val) if mode == "month" and isinstance(val, int) else None,
            all_time=(mode == "all"),
            all_perfumes=self._all_perfumes,
        )
        self._preview.setPlainText(format_year_review_markdown(self._report))
        self._update_png_preview()
        self._jump_combo.clear()
        for idx, (name, cnt) in enumerate(self._report.top_worn):
            pid = self._report.top_worn_ids[idx] if idx < len(self._report.top_worn_ids) else None
            self._jump_combo.addItem(f"{idx + 1}. {name} ({cnt}×)", pid)
        if self._report.top_discovery and self._report.top_discovery_id is not None:
            self._jump_combo.addItem(f"★ Odkrycie: {self._report.top_discovery}", int(self._report.top_discovery_id))
        self._btn_jump.setEnabled(self._on_jump is not None and isinstance(self._jump_combo.currentData(), int))

    def _update_png_preview(self) -> None:
        if self._report is None or not hasattr(self, "_png_preview_lbl"):
            return
        img = render_year_review_card(
            self._report,
            profile_name=getattr(self, "_profile_name", ""),
            palette=self._selected_card_palette(),
        )
        pm = QPixmap.fromImage(img).scaled(
            680, 460, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        self._png_preview_lbl.setPixmap(pm)

    def _on_save_md(self) -> None:
        if self._report is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Zapisz raport Markdown",
            f"wrapped_{self._report.period_label.replace(' ', '_')}.md",
            "Markdown (*.md)",
        )
        if not path:
            return
        out = Path(path)
        if out.suffix.lower() != ".md":
            out = out.with_suffix(".md")
        try:
            out.write_text(self._preview.toPlainText(), encoding="utf-8")
            self._status_lbl.setText(f"✓ Zapisano raport Markdown do {out.name}")
        except OSError as exc:
            self._status_lbl.setText(f"⚠ Błąd zapisu .md: {exc}")

    def _on_jump_top(self) -> None:
        pid = self._jump_combo.currentData()
        if isinstance(pid, int) and self._on_jump is not None:
            self._on_jump(pid)
            self.accept()

    def _on_copy(self) -> None:
        copy_text_with_button_feedback(
            self._btn_copy,
            self._preview.toPlainText(),
            feedback_text="✓ Skopiowano!",
            reset_text="📋 Kopiuj Markdown",
        )

    def _selected_card_palette(self) -> ThemePalette:
        if hasattr(self, "_card_theme_combo"):
            return LIGHT_PALETTE if self._card_theme_combo.currentData() == "light" else DARK_PALETTE
        return self._palette

    def _on_copy_png(self) -> None:
        if self._report is None:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setImage(
                render_year_review_card(
                    self._report,
                    profile_name=getattr(self, "_profile_name", ""),
                    palette=self._selected_card_palette(),
                )
            )
            self._status_lbl.setText("✓ Skopiowano kartę Wrapped PNG do schowka")

    def _on_save_png(self) -> None:
        if self._report is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Zapisz kartę Wrapped PNG",
            f"wrapped_{self._report.period_label.replace(' ', '_')}.png",
            "PNG (*.png)",
        )
        if not path:
            return
        out_path = Path(path)
        if out_path.suffix.lower() != ".png":
            out_path = out_path.with_suffix(".png")
        if render_year_review_card(self._report, palette=self._selected_card_palette()).save(str(out_path), "PNG"):
            self._status_lbl.setText(f"✓ Zapisano kartę do {out_path.name}")
        else:
            self._status_lbl.setText(f"⚠ Nie udało się zapisać do {out_path.name}")
