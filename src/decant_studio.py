"""Kreator Straganu, Rozlewek i Rezerwacji: dostępność ml, generator ogłoszeń (MD/BBCode/TXT/CSV) i karta PNG."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from src.db_decant_studio_mixin import DecantOffer, DecantReservation
from src.models import Perfume, parse_volume_ml
from src.ui.theme import DARK_PALETTE, ThemePalette

DEFAULT_GLASS_COSTS: dict[int, float] = {2: 2.0, 3: 2.5, 5: 3.0, 10: 3.5, 15: 4.5, 20: 5.5}


@dataclass(frozen=True)
class OfferAvailability:
    """Wyliczona dostępność płynu do rozlania."""

    offer: DecantOffer
    perfume: Perfume
    current_ml: float
    keep_ml: float
    reserved_ml: float
    available_ml: float


def compute_offer_availability(
    offer: DecantOffer,
    perfume: Perfume,
    reservations: Sequence[DecantReservation],
) -> OfferAvailability:
    vol = parse_volume_ml(perfume.volume) or 0.0
    pct = 100 if perfume.remaining_pct is None else max(0, min(100, int(perfume.remaining_pct)))
    cur_ml = round(vol * (pct / 100.0), 1)
    reserved = round(
        sum(float(r.volume_ml) for r in reservations if r.offer_id == offer.id and r.status in ("reserved", "paid")),
        1,
    )
    avail = round(max(0.0, cur_ml - float(offer.keep_ml or 0.0) - reserved), 1)
    return OfferAvailability(
        offer=offer,
        perfume=perfume,
        current_ml=cur_ml,
        keep_ml=float(offer.keep_ml or 0.0),
        reserved_ml=reserved,
        available_ml=avail,
    )


def format_stragan_listing(
    items: Sequence[OfferAvailability],
    *,
    fmt: str = "markdown",  # "markdown" | "text" | "bbcode" | "csv"
    header: str = "Rozlewka / Stragan — dostępne dekanty",
    shipping_note: str = "Wysyłka: InPost 17 zł | Szkło/atomizer: 3–4 zł",
    sizes_ml: Sequence[int] = (5, 10),
) -> str:
    """Generuje gotowe ogłoszenie na forum, grupę FB, OLX lub CSV."""
    clean_sizes = tuple(dict.fromkeys(int(s) for s in sizes_ml if int(s) > 0)) or (5, 10)
    active = [it for it in items if it.offer.active and it.available_ml >= min(clean_sizes)]
    if not active:
        return ""
    if fmt == "csv":
        size_hdr = ";".join(f"{s} ml" for s in clean_sizes)
        lines = [f"Nazwa;Stawka za ml (PLN);Dostepne ml;{size_hdr}"]
        for it in active:
            size_vals = ";".join(f"{it.offer.price_per_ml * s:.2f}" for s in clean_sizes)
            lines.append(f"{it.perfume.display_title};{it.offer.price_per_ml:.2f};{it.available_ml:g};{size_vals}")
        return "\n".join(lines)

    def _prices_hint(price_per_ml: float, avail_ml: float) -> str:
        parts = [f"{s}ml: {price_per_ml * s:.0f} zł" for s in clean_sizes if avail_ml >= s]
        return f" [{', '.join(parts)}]" if parts else ""

    if fmt == "bbcode":
        lines = [f"[b]{header}[/b]", f"[i]{shipping_note}[/i]", "[list]"]
        lines.extend(
            f"[*][b]{it.perfume.display_title}[/b] — {it.offer.price_per_ml:.2f} zł/ml"
            f"{_prices_hint(it.offer.price_per_ml, it.available_ml)} (dostępne {it.available_ml:g} ml)"
            for it in active
        )
        lines.append("[/list]")
        return "\n".join(lines)
    if fmt == "text":
        lines = [header, shipping_note, ""]
        lines.extend(
            f"• {it.perfume.display_title} — {it.offer.price_per_ml:.2f} zł/ml"
            f"{_prices_hint(it.offer.price_per_ml, it.available_ml)} (zostało {it.available_ml:g} ml)"
            for it in active
        )
        return "\n".join(lines)
    lines = [f"### {header}", f"*{shipping_note}*", ""]
    lines.extend(
        f"- **{it.perfume.display_title}** — **{it.offer.price_per_ml:.2f} zł/ml**"
        f"{_prices_hint(it.offer.price_per_ml, it.available_ml)} (dostępne: {it.available_ml:g} ml)"
        for it in active
    )
    return "\n".join(lines)


def render_decant_pricelist_card(
    items: Sequence[OfferAvailability],
    *,
    title: str = "Cennik Rozlewek",
    subtitle: str = "Dostępne pojemności: 5 / 10 ml",
    palette: ThemePalette = DARK_PALETTE,
) -> QImage:
    """Renderuje graficzny cennik rozlewek PNG (QPainter)."""
    rows = [it for it in items if it.offer.active and it.available_ml > 0][:24]
    w, hdr_h, row_h, ftr_h = 840, 100, 44, 42
    h = hdr_h + max(1, len(rows)) * row_h + ftr_h
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(palette.bg))
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(palette.border_strong), 2))
        p.drawRoundedRect(QRect(8, 8, w - 16, h - 16), 14, 14)

        p.setFont(QFont("Segoe UI", 20, QFont.Weight.Bold))
        p.setPen(QColor(palette.accent))
        p.drawText(QRect(28, 22, w - 56, 36), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        p.setFont(QFont("Segoe UI", 11))
        p.setPen(QColor(palette.text_muted))
        p.drawText(QRect(28, 58, w - 56, 26), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, subtitle)

        y = hdr_h
        for i, it in enumerate(rows):
            if i % 2 == 0:
                p.fillRect(QRect(20, y, w - 40, row_h - 4), QColor(palette.card_bg))
            p.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
            p.setPen(QColor(palette.text))
            name = p.fontMetrics().elidedText(it.perfume.display_title, Qt.TextElideMode.ElideRight, 460)
            p.drawText(QRect(32, y, 470, row_h - 4), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)
            p.setPen(QColor(palette.accent))
            p.drawText(
                QRect(510, y, 160, row_h - 4),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"{it.offer.price_per_ml:.2f} zł/ml",
            )
            p.setPen(QColor(palette.text_muted))
            p.drawText(
                QRect(680, y, 130, row_h - 4),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"zost.: {it.available_ml:g} ml",
            )
            y += row_h
    finally:
        p.end()
    return img
