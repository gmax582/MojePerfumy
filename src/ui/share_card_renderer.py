"""Generator estetycznej karty kolekcjonerskiej PNG (Top perfum / Półka zapachowa) przez QPainter."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QComboBox, QDialog, QFormLayout, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout, QWidget

from src.models import Perfume
from src.ui.theme import DARK_PALETTE, LIGHT_PALETTE, ThemePalette


class ShareCardConfigDialog(QDialog):
    """Lekki konfigurator karty graficznej PNG (Top 3/5/10, motyw, własny nagłówek)."""

    def __init__(
        self,
        *,
        default_title: str = "Moje Top Perfumy",
        default_theme: str = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🖼️ Konfiguracja karty graficznej PNG")
        self.resize(420, 200)
        self.action_mode: str = "save"  # "save" | "copy"

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        form = QFormLayout()
        self.title_edit = QLineEdit(default_title)
        self.count_combo = QComboBox()
        self.count_combo.addItem("Top 3", 3)
        self.count_combo.addItem("Top 5", 5)
        self.count_combo.addItem("Top 10", 10)
        self.count_combo.setCurrentIndex(1)

        self.theme_combo = QComboBox()
        self.theme_combo.addItem("🌙 Ciemny motyw", "dark")
        self.theme_combo.addItem("☀️ Jasny motyw", "light")
        self.theme_combo.setCurrentIndex(1 if default_theme == "light" else 0)

        form.addRow("Nagłówek karty:", self.title_edit)
        form.addRow("Liczba pozycji:", self.count_combo)
        form.addRow("Motyw grafiki:", self.theme_combo)
        root.addLayout(form)

        row = QHBoxLayout()
        btn_copy = QPushButton("📋 Tylko kopiuj do schowka")
        btn_copy.clicked.connect(self._on_copy_only)
        btn_save = QPushButton("💾 Zapisz PNG + kopiuj")
        btn_save.setProperty("variant", "primary")
        btn_save.clicked.connect(self._on_save)
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_copy)
        row.addWidget(btn_save)
        row.addWidget(btn_cancel)
        root.addLayout(row)

    def _on_copy_only(self) -> None:
        self.action_mode = "copy"
        self.accept()

    def _on_save(self) -> None:
        self.action_mode = "save"
        self.accept()

    def selected_palette(self) -> ThemePalette:
        return LIGHT_PALETTE if str(self.theme_combo.currentData()) == "light" else DARK_PALETTE

    def selected_count(self) -> int:
        return int(self.count_combo.currentData() or 5)

    def selected_title(self) -> str:
        return self.title_edit.text().strip() or "Moje Top Perfumy"


def render_collection_share_card(
    perfumes: Sequence[Perfume],
    *,
    title: str = "Moje Top Perfumy",
    subtitle: str = "",
    palette: ThemePalette = DARK_PALETTE,
    max_items: int = 5,
) -> QImage:
    """Renderuje gotową do udostępnienia kartę PNG (QImage) z okładkami, ocenami i akordami."""
    items = list(perfumes)[: max(1, min(10, int(max_items)))]
    width = 920
    row_h = 104
    header_h = 108
    footer_h = 44
    height = header_h + max(1, len(items)) * row_h + footer_h

    img = QImage(width, height, QImage.Format.Format_ARGB32)
    img.fill(QColor(palette.bg))

    p = QPainter(img)
    try:
        from PySide6.QtCore import QSize  # noqa: PLC0415
        from PySide6.QtGui import QImageReader  # noqa: PLC0415

        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        # Ramka zewnętrzna
        p.setPen(QPen(QColor(palette.border_strong), 2))
        p.setBrush(QColor(palette.bg))
        p.drawRoundedRect(QRect(8, 8, width - 16, height - 16), 16, 16)

        # Nagłówek (z bezpiecznym skracaniem „…”)
        title_font = QFont("Segoe UI", 22, QFont.Weight.Bold)
        p.setFont(title_font)
        p.setPen(QColor(palette.accent))
        elided_title = p.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, width - 64)
        p.drawText(QRect(32, 24, width - 64, 40), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_title)

        sub_font = QFont("Segoe UI", 11)
        p.setFont(sub_font)
        p.setPen(QColor(palette.text_muted))
        sub_txt = subtitle or f"MojePerfumy · {len(items)} pozycji"
        elided_sub = p.fontMetrics().elidedText(sub_txt, Qt.TextElideMode.ElideRight, width - 64)
        p.drawText(QRect(32, 64, width - 64, 24), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_sub)

        # Wiersze perfum
        rank_font = QFont("Segoe UI", 18, QFont.Weight.Bold)
        name_font = QFont("Segoe UI", 14, QFont.Weight.Bold)
        meta_font = QFont("Segoe UI", 10)
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}

        for idx, perf in enumerate(items, start=1):
            y = header_h + (idx - 1) * row_h
            card_rect = QRect(28, y, width - 56, row_h - 12)
            p.setPen(QPen(QColor(palette.border), 1))
            p.setBrush(QColor(palette.surface))
            p.drawRoundedRect(card_rect, 12, 12)

            # Numer / medal
            p.setFont(rank_font)
            p.setPen(QColor(palette.accent))
            badge_txt = medals.get(idx, f"#{idx}")
            p.drawText(
                QRect(card_rect.left() + 12, card_rect.top(), 46, card_rect.height()),
                Qt.AlignmentFlag.AlignCenter,
                badge_txt,
            )

            # Miniaturka flakonu (bezpieczny odczyt z EXIF auto-transform i ograniczonym rozmiarem w RAM)
            thumb_rect = QRect(card_rect.left() + 64, card_rect.top() + 10, 68, card_rect.height() - 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FFFFFF"))
            p.drawRoundedRect(thumb_rect, 8, 8)
            img_path = perf.image_local_path
            if img_path:
                try:
                    exists = Path(img_path).is_file()
                except OSError:
                    exists = False
                if exists:
                    try:
                        reader = QImageReader(img_path)
                        reader.setAutoTransform(True)
                        reader.setAllocationLimit(64)
                        orig_sz = reader.size()
                        if orig_sz.isValid() and orig_sz.width() > 0 and orig_sz.height() > 0:
                            target_sz = orig_sz.scaled(
                                QSize(thumb_rect.width() * 2, thumb_rect.height() * 2),
                                Qt.AspectRatioMode.KeepAspectRatio,
                            )
                            reader.setScaledSize(target_sz)
                        b_img = reader.read()
                    except OSError:
                        b_img = QImage()
                    if not b_img.isNull():
                        scaled = b_img.scaled(
                            thumb_rect.width(),
                            thumb_rect.height(),
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                        dx = thumb_rect.left() + (thumb_rect.width() - scaled.width()) // 2
                        dy = thumb_rect.top() + (thumb_rect.height() - scaled.height()) // 2
                        p.drawImage(dx, dy, scaled)

            # Nazwa i szczegóły (ze skracaniem „…”)
            text_left = thumb_rect.right() + 16
            text_w = max(40, card_rect.right() - text_left - 16)
            p.setFont(name_font)
            p.setPen(QColor(palette.text))
            elided_name = p.fontMetrics().elidedText(perf.display_title, Qt.TextElideMode.ElideRight, text_w)
            p.drawText(
                QRect(text_left, card_rect.top() + 12, text_w, 28),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided_name,
            )

            p.setFont(meta_font)
            p.setPen(QColor(palette.text_muted))
            parts: list[str] = []
            if perf.tier:
                parts.append(f"Tier {perf.tier}")
            if perf.user_rating > 0:
                parts.append(f"★ {perf.user_rating:.1f}/10")
            elif perf.metrics.fragrantica_rating:
                parts.append(f"Fragrantica {perf.metrics.fragrantica_rating:.2f}/5")
            if perf.accords:
                parts.append(" · ".join(a.name for a in perf.accords[:4]))
            meta_txt = "  |  ".join(parts) if parts else (perf.brand or "Kolekcja")
            elided_meta = p.fontMetrics().elidedText(meta_txt, Qt.TextElideMode.ElideRight, text_w)
            p.drawText(
                QRect(text_left, card_rect.top() + 46, text_w, 24),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided_meta,
            )

        # Stopka
        p.setFont(meta_font)
        p.setPen(QColor(palette.text_muted))
        p.drawText(
            QRect(32, height - footer_h + 6, width - 64, 24),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "Wygenerowano w MojePerfumy",
        )
    finally:
        if p.isActive():
            p.end()
    return img
