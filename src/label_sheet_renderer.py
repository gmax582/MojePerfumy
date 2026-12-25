"""Renderer arkuszy etykiet A4 na odlewki i próbki (PDF przez QPdfWriter oraz PNG 150 / 300 DPI)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QMarginsF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen

from src.models import Perfume

LABEL_PRESETS_MM: tuple[tuple[str, float, float], ...] = (
    ("38 × 21 mm (małe fiolki / próbki)", 38.0, 21.0),
    ("45 × 25 mm (odlewki 5–10 ml)", 45.0, 25.0),
    ("63 × 38 mm (duże flakony / atomizery)", 63.0, 38.0),
)


@dataclass(frozen=True)
class LabelItem:
    perfume: Perfume
    volume_text: str = ""
    buyer_note: str = ""
    batch_code: str = ""


def _a4_pixel_size(dpi: int) -> tuple[int, int]:
    """Zwraca rozmiar arkusza A4 w pikselach dla zadanego DPI (150 -> 1240×1754, 300 -> 2480×3508)."""
    d = max(72, min(600, int(dpi)))
    if d == 150:
        return 1240, 1754
    if d == 300:
        return 2480, 3508
    return round(210.0 * d / 25.4), round(297.0 * d / 25.4)


def compute_labels_per_page(
    label_w_mm: float = 45.0,
    label_h_mm: float = 25.0,
    *,
    margin_x_mm: float = 8.0,
    margin_y_mm: float = 10.0,
    gap_x_mm: float = 2.5,
    gap_y_mm: float = 2.5,
) -> tuple[int, int, int]:
    """Zwraca `(kolumny, wiersze, etykiet_na_strone)` dla formatu A4 (210 × 297 mm)."""
    mx = max(0.0, float(margin_x_mm))
    my = max(0.0, float(margin_y_mm))
    gx = max(0.0, float(gap_x_mm))
    gy = max(0.0, float(gap_y_mm))
    lw = max(5.0, float(label_w_mm))
    lh = max(5.0, float(label_h_mm))
    cols = max(1, int((210.0 - 2.0 * mx + gx) // (lw + gx)))
    rows = max(1, int((297.0 - 2.0 * my + gy) // (lh + gy)))
    return cols, rows, cols * rows


def paginate_label_items(
    items: Sequence[LabelItem],
    *,
    label_w_mm: float = 45.0,
    label_h_mm: float = 25.0,
    margin_x_mm: float = 8.0,
    margin_y_mm: float = 10.0,
    gap_x_mm: float = 2.5,
    gap_y_mm: float = 2.5,
    start_offset: int = 0,
) -> list[tuple[list[LabelItem], int]]:
    """Dzieli etykiety na strony `(lista_etykiet, offset_poczatkowy)` z uwzględnieniem pustych pól na 1. stronie."""
    if not items:
        return []
    _cols, _rows, per_page = compute_labels_per_page(
        label_w_mm,
        label_h_mm,
        margin_x_mm=margin_x_mm,
        margin_y_mm=margin_y_mm,
        gap_x_mm=gap_x_mm,
        gap_y_mm=gap_y_mm,
    )
    offset = max(0, min(per_page - 1, int(start_offset)))
    pages: list[tuple[list[LabelItem], int]] = []
    first_cap = max(1, per_page - offset)
    remaining = list(items)
    pages.append((remaining[:first_cap], offset))
    remaining = remaining[first_cap:]
    while remaining:
        pages.append((remaining[:per_page], 0))
        remaining = remaining[per_page:]
    return pages


def _draw_labels_page(
    painter: QPainter,
    items: Sequence[LabelItem],
    *,
    page_w_px: float,
    page_h_px: float,
    label_w_mm: float,
    label_h_mm: float,
    margin_x_mm: float = 8.0,
    margin_y_mm: float = 10.0,
    gap_x_mm: float = 2.5,
    gap_y_mm: float = 2.5,
    border_style: str = "solid",
    dark_style: bool = False,
    show_notes: bool = True,
    notes_mode: str = "notes",
    wrap_title: bool = False,
    show_buyer: bool = True,
    start_offset: int = 0,
) -> int:
    px_per_mm_x = page_w_px / 210.0
    px_per_mm_y = page_h_px / 297.0
    lw = label_w_mm * px_per_mm_x
    lh = label_h_mm * px_per_mm_y
    margin_x = max(0.0, float(margin_x_mm)) * px_per_mm_x
    margin_y = max(0.0, float(margin_y_mm)) * px_per_mm_y
    gap_x = max(0.0, float(gap_x_mm)) * px_per_mm_x
    gap_y = max(0.0, float(gap_y_mm)) * px_per_mm_y
    cols, _rows, per_page = compute_labels_per_page(
        label_w_mm,
        label_h_mm,
        margin_x_mm=margin_x_mm,
        margin_y_mm=margin_y_mm,
        gap_x_mm=gap_x_mm,
        gap_y_mm=gap_y_mm,
    )
    offset = max(0, min(per_page - 1, int(start_offset)))

    bg = QColor("#12151E" if dark_style else "#FFFFFF")
    fg = QColor("#F3F4F6" if dark_style else "#111827")
    accent = QColor("#E5B55C" if dark_style else "#374151")
    border = QColor("#E5B55C" if dark_style else "#9CA3AF")
    pen_w = max(1.0, page_w_px / 1240.0)
    b_style = (border_style or "solid").strip().lower()

    drawn = 0
    for idx, it in enumerate(items[: max(0, per_page - offset)]):
        r, c = divmod(idx + offset, cols)
        x = margin_x + c * (lw + gap_x)
        y = margin_y + r * (lh + gap_y)
        rect = QRectF(x, y, lw, lh)
        painter.fillRect(rect, bg)
        if b_style == "dashed":
            painter.setPen(QPen(border, pen_w, Qt.PenStyle.DashLine))
            painter.drawRect(rect)
        elif b_style != "none":
            painter.setPen(QPen(border, pen_w, Qt.PenStyle.SolidLine))
            painter.drawRect(rect)

        pad = lw * 0.06
        title_pt = max(6.0, min(11.0, label_h_mm * 0.25))
        title_font = QFont("Segoe UI")
        title_font.setBold(True)
        title_font.setPixelSize(max(8, round(title_pt * 0.352778 * px_per_mm_y)))
        painter.setFont(title_font)
        painter.setPen(fg)
        if wrap_title:
            painter.drawText(
                QRectF(x + pad, y + pad * 0.7, lw - 2 * pad, lh * 0.38),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                it.perfume.display_title,
            )
        else:
            title_txt = painter.fontMetrics().elidedText(it.perfume.display_title, Qt.TextElideMode.ElideRight, int(lw - 2 * pad))
            painter.drawText(QRectF(x + pad, y + pad, lw - 2 * pad, lh * 0.34), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title_txt)

        buyer_val = it.buyer_note if show_buyer else ""
        meta_bits = [b for b in (it.perfume.concentration, it.volume_text or it.perfume.volume, it.batch_code, buyer_val) if b]
        meta_pt = max(5.0, min(8.5, label_h_mm * 0.17))
        meta_font = QFont("Segoe UI")
        meta_font.setPixelSize(max(7, round(meta_pt * 0.352778 * px_per_mm_y)))
        painter.setFont(meta_font)
        painter.setPen(accent)
        meta_raw = " · ".join(meta_bits)
        meta_txt = painter.fontMetrics().elidedText(meta_raw, Qt.TextElideMode.ElideRight, int(lw - 2 * pad))
        painter.drawText(QRectF(x + pad, y + lh * 0.42, lw - 2 * pad, lh * 0.24), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, meta_txt)

        if show_notes:
            if notes_mode == "accords":
                notes = ", ".join(a.name for a in it.perfume.accords[:4] if a.name)
            else:
                notes = ", ".join(it.perfume.notes.all_notes()[:4])
            if notes:
                painter.setPen(QColor("#D1D5DB" if dark_style else "#4B5563"))
                notes_txt = painter.fontMetrics().elidedText(notes, Qt.TextElideMode.ElideRight, int(lw - 2 * pad))
                painter.drawText(QRectF(x + pad, y + lh * 0.66, lw - 2 * pad, lh * 0.26), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, notes_txt)
        drawn += 1
    return drawn


def render_labels_png(
    items: Sequence[LabelItem],
    *,
    label_w_mm: float = 45.0,
    label_h_mm: float = 25.0,
    margin_x_mm: float = 8.0,
    margin_y_mm: float = 10.0,
    gap_x_mm: float = 2.5,
    gap_y_mm: float = 2.5,
    border_style: str = "solid",
    dpi: int = 150,
    dark_style: bool = False,
    show_notes: bool = True,
    notes_mode: str = "notes",
    wrap_title: bool = False,
    show_buyer: bool = True,
    page_index: int = 0,
    start_offset: int = 0,
) -> QImage:
    """Renderuje wybraną stronę arkusza A4 PNG (domyślnie 150 DPI = 1240×1754 px, lub 300 DPI = 2480×3508 px)."""
    pages = paginate_label_items(
        items,
        label_w_mm=label_w_mm,
        label_h_mm=label_h_mm,
        margin_x_mm=margin_x_mm,
        margin_y_mm=margin_y_mm,
        gap_x_mm=gap_x_mm,
        gap_y_mm=gap_y_mm,
        start_offset=start_offset,
    )
    if pages and 0 <= page_index < len(pages):
        page_items, page_offset = pages[page_index]
    else:
        page_items, page_offset = ([], 0)
    w_px, h_px = _a4_pixel_size(dpi)
    img = QImage(w_px, h_px, QImage.Format.Format_ARGB32)
    img.fill(QColor("#FFFFFF"))
    painter = QPainter(img)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        _draw_labels_page(
            painter,
            page_items,
            page_w_px=float(img.width()),
            page_h_px=float(img.height()),
            label_w_mm=label_w_mm,
            label_h_mm=label_h_mm,
            margin_x_mm=margin_x_mm,
            margin_y_mm=margin_y_mm,
            gap_x_mm=gap_x_mm,
            gap_y_mm=gap_y_mm,
            border_style=border_style,
            dark_style=dark_style,
            show_notes=show_notes,
            notes_mode=notes_mode,
            wrap_title=wrap_title,
            show_buyer=show_buyer,
            start_offset=page_offset,
        )
    finally:
        painter.end()
    return img


def export_labels_pages_png(
    items: Sequence[LabelItem],
    filepath: str | Path,
    *,
    label_w_mm: float = 45.0,
    label_h_mm: float = 25.0,
    margin_x_mm: float = 8.0,
    margin_y_mm: float = 10.0,
    gap_x_mm: float = 2.5,
    gap_y_mm: float = 2.5,
    border_style: str = "solid",
    dpi: int = 150,
    dark_style: bool = False,
    show_notes: bool = True,
    notes_mode: str = "notes",
    wrap_title: bool = False,
    show_buyer: bool = True,
    start_offset: int = 0,
) -> list[Path]:
    """Eksportuje wszystkie strony arkuszy etykiet PNG (dla >1 strony dodaje sufiks `_s1`, `_s2`, ...)."""
    pages = paginate_label_items(
        items,
        label_w_mm=label_w_mm,
        label_h_mm=label_h_mm,
        margin_x_mm=margin_x_mm,
        margin_y_mm=margin_y_mm,
        gap_x_mm=gap_x_mm,
        gap_y_mm=gap_y_mm,
        start_offset=start_offset,
    )
    if not pages:
        return []
    base = Path(filepath)
    if base.suffix.lower() != ".png":
        base = base.with_suffix(".png")
    base.parent.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    multi = len(pages) > 1
    for i in range(len(pages)):
        out = base.with_name(f"{base.stem}_s{i + 1}{base.suffix}") if multi else base
        img = render_labels_png(
            items,
            label_w_mm=label_w_mm,
            label_h_mm=label_h_mm,
            margin_x_mm=margin_x_mm,
            margin_y_mm=margin_y_mm,
            gap_x_mm=gap_x_mm,
            gap_y_mm=gap_y_mm,
            border_style=border_style,
            dpi=dpi,
            dark_style=dark_style,
            show_notes=show_notes,
            notes_mode=notes_mode,
            wrap_title=wrap_title,
            show_buyer=show_buyer,
            page_index=i,
            start_offset=start_offset,
        )
        if not img.save(str(out), "PNG"):
            raise OSError(f"Nie udało się zapisać obrazu PNG: {out}")
        saved.append(out)
    return saved


def export_labels_pdf(
    items: Sequence[LabelItem],
    filepath: str | Path,
    *,
    label_w_mm: float = 45.0,
    label_h_mm: float = 25.0,
    margin_x_mm: float = 8.0,
    margin_y_mm: float = 10.0,
    gap_x_mm: float = 2.5,
    gap_y_mm: float = 2.5,
    border_style: str = "solid",
    dpi: int = 150,
    dark_style: bool = False,
    show_notes: bool = True,
    notes_mode: str = "notes",
    wrap_title: bool = False,
    show_buyer: bool = True,
    start_offset: int = 0,
) -> Path:
    """Eksportuje gotowy do druku wielostronicowy plik PDF A4 (natywny QPdfWriter)."""
    out = Path(filepath)
    if not items:
        raise ValueError("Brak zaznaczonych etykiet do eksportu PDF.")
    out.parent.mkdir(parents=True, exist_ok=True)
    writer = QPdfWriter(str(out))
    writer.setResolution(max(72, min(600, int(dpi))))
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait, QMarginsF(0, 0, 0, 0)))
    painter = QPainter(writer)
    try:
        remaining = list(items)
        first = True
        cur_offset = max(0, int(start_offset))
        while remaining:
            if not first:
                writer.newPage()
            first = False
            drawn = _draw_labels_page(
                painter,
                remaining,
                page_w_px=float(writer.width()),
                page_h_px=float(writer.height()),
                label_w_mm=label_w_mm,
                label_h_mm=label_h_mm,
                margin_x_mm=margin_x_mm,
                margin_y_mm=margin_y_mm,
                gap_x_mm=gap_x_mm,
                gap_y_mm=gap_y_mm,
                border_style=border_style,
                dark_style=dark_style,
                show_notes=show_notes,
                notes_mode=notes_mode,
                wrap_title=wrap_title,
                show_buyer=show_buyer,
                start_offset=cur_offset,
            )
            cur_offset = 0
            if drawn <= 0:
                break
            remaining = remaining[drawn:]
    finally:
        painter.end()
    return out
