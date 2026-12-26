"""Kreator Straganu, Rozlewek i Rezerwacji: dostępność ml, generator ogłoszeń (MD/BBCode/TXT/CSV) i karta PNG."""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from src.db_decant_studio_mixin import DecantOffer, DecantReservation
from src.models import Perfume, parse_bottle_ml_state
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
    ml_state = parse_bottle_ml_state(perfume.volume, perfume.remaining_pct)
    cur_ml = round(ml_state[0], 1) if ml_state is not None else 0.0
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


def _glass_cost_for_size(size_ml: int) -> float:
    if size_ml in DEFAULT_GLASS_COSTS:
        return DEFAULT_GLASS_COSTS[size_ml]
    for k in sorted(DEFAULT_GLASS_COSTS):
        if k >= size_ml:
            return DEFAULT_GLASS_COSTS[k]
    return DEFAULT_GLASS_COSTS[max(DEFAULT_GLASS_COSTS)]


def _format_size_ml(size_ml: int | float) -> str:
    return f"{float(size_ml):g}"


def _clean_sizes(sizes_ml: Sequence[int | float]) -> tuple[float, ...]:
    vals: list[float] = []
    for raw in sizes_ml:
        fv = round(float(raw), 2)
        if fv > 0:
            vals.append(int(fv) if fv.is_integer() else fv)
    return tuple(dict.fromkeys(vals)) or (5, 10)


def format_stragan_listing(
    items: Sequence[OfferAvailability],
    *,
    fmt: str = "markdown",  # "markdown" | "text" | "bbcode" | "csv"
    header: str = "Rozlewka / Stragan — dostępne dekanty",
    shipping_note: str = "Wysyłka: InPost 17 zł | Szkło/atomizer: 3–4 zł",
    sizes_ml: Sequence[int | float] = (5, 10),
    include_glass: bool = False,
    include_low_ml: bool = True,
) -> str:
    """Generuje gotowe ogłoszenie na forum, grupę FB, OLX lub CSV."""
    clean_sizes = _clean_sizes(sizes_ml)
    min_sz = min(clean_sizes)
    active = [
        it
        for it in items
        if it.offer.active and (it.available_ml > 0 if include_low_ml else it.available_ml >= min_sz)
    ]
    if not active:
        return ""

    def _unit_price(price_per_ml: float, size_ml: float) -> float:
        return price_per_ml * size_ml + (_glass_cost_for_size(round(size_ml)) if include_glass else 0.0)

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\n")
        writer.writerow(["Nazwa", "Stawka za ml (PLN)", "Dostepne ml", *(f"{_format_size_ml(s)} ml" for s in clean_sizes)])
        for it in active:
            safe_name = it.perfume.display_title
            if safe_name and safe_name[0] in ("=", "+", "-", "@", "\t", "\r"):
                safe_name = f"'{safe_name}"
            size_vals = [f"{_unit_price(it.offer.price_per_ml, s):.2f}" if it.available_ml >= s else "—" for s in clean_sizes]
            writer.writerow([safe_name, f"{it.offer.price_per_ml:.2f}", f"{it.available_ml:g}", *size_vals])
        return buf.getvalue().rstrip("\n")

    def _fmt_pln_short(amount: float) -> str:
        rounded = round(amount, 2)
        return f"{rounded:.0f}" if abs(rounded - round(rounded)) < 0.005 else f"{rounded:.2f}"

    def _prices_hint(price_per_ml: float, avail_ml: float) -> str:
        parts = [f"{_format_size_ml(s)}ml: {_fmt_pln_short(_unit_price(price_per_ml, s))} zł" for s in clean_sizes if avail_ml >= s]
        if parts:
            return f" [{', '.join(parts)}]"
        return f" [resztka {avail_ml:g} ml]" if avail_ml > 0 else ""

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


def render_decant_pricelist_pages(
    items: Sequence[OfferAvailability],
    *,
    title: str = "Cennik Rozlewek",
    subtitle: str = "Dostępne pojemności: 5 / 10 ml",
    sizes_ml: Sequence[int | float] = (5, 10),
    include_glass: bool = False,
    include_low_ml: bool = True,
    page_size: int = 24,
    palette: ThemePalette = DARK_PALETTE,
) -> list[QImage]:
    """Renderuje jedną lub wiele stron graficznego cennika rozlewek PNG (QPainter)."""
    clean_sizes = _clean_sizes(sizes_ml)[:4]
    min_sz = min(clean_sizes)
    all_rows = [
        it
        for it in items
        if it.offer.active and (it.available_ml > 0 if include_low_ml else it.available_ml >= min_sz)
    ]
    ps = max(1, int(page_size))
    chunks = [all_rows[i : i + ps] for i in range(0, len(all_rows), ps)] or [[]]
    total_pages = len(chunks)
    sz_col_w = 78
    w = max(840, 560 + len(clean_sizes) * sz_col_w + 110)
    hdr_h, col_hdr_h, row_h, ftr_h = 92, 26, 44, 42
    images: list[QImage] = []
    for p_idx, rows in enumerate(chunks, start=1):
        h = hdr_h + col_hdr_h + max(1, len(rows)) * row_h + ftr_h
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        img.fill(QColor(palette.bg))
        p = QPainter(img)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor(palette.border_strong), 2))
            p.drawRoundedRect(QRect(8, 8, w - 16, h - 16), 14, 14)

            p.setFont(QFont("Segoe UI", 20, QFont.Weight.Bold))
            p.setPen(QColor(palette.accent))
            hdr_title = f"{title} ({p_idx}/{total_pages})" if total_pages > 1 else title
            t_txt = p.fontMetrics().elidedText(hdr_title, Qt.TextElideMode.ElideRight, w - 56)
            p.drawText(QRect(28, 18, w - 56, 36), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, t_txt)
            p.setFont(QFont("Segoe UI", 11))
            p.setPen(QColor(palette.text_muted))
            glass_note = " · ze szkłem" if include_glass else ""
            s_txt = p.fontMetrics().elidedText(f"{subtitle}{glass_note}", Qt.TextElideMode.ElideRight, w - 56)
            p.drawText(QRect(28, 54, w - 56, 26), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, s_txt)

            # Nagłówki kolumn
            name_w = w - 64 - 115 - len(clean_sizes) * sz_col_w - 110
            p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            p.setPen(QColor(palette.text_muted))
            x = 32
            p.drawText(QRect(x, hdr_h, name_w, col_hdr_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "Zapach")
            x += name_w
            p.drawText(QRect(x, hdr_h, 115, col_hdr_h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "zł/ml")
            x += 115
            for sz in clean_sizes:
                p.drawText(QRect(x, hdr_h, sz_col_w, col_hdr_h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{_format_size_ml(sz)} ml")
                x += sz_col_w
            p.drawText(QRect(x, hdr_h, 106, col_hdr_h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "Zostało")

            if not rows:
                p.setFont(QFont("Segoe UI", 11))
                p.setPen(QColor(palette.text_muted))
                p.drawText(
                    QRect(28, hdr_h + col_hdr_h, w - 56, row_h),
                    Qt.AlignmentFlag.AlignCenter,
                    "Brak aktywnych ofert z dostępnym płynem.",
                )

            y = hdr_h + col_hdr_h
            for i, it in enumerate(rows):
                if i % 2 == 0:
                    p.fillRect(QRect(20, y, w - 40, row_h - 4), QColor(palette.card_bg))
                x = 32
                p.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
                p.setPen(QColor(palette.text))
                name = p.fontMetrics().elidedText(it.perfume.display_title, Qt.TextElideMode.ElideRight, name_w - 8)
                p.drawText(QRect(x, y, name_w, row_h - 4), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)
                x += name_w
                p.setPen(QColor(palette.accent))
                p.drawText(
                    QRect(x, y, 115, row_h - 4),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    f"{it.offer.price_per_ml:.2f} zł",
                )
                x += 115
                p.setFont(QFont("Segoe UI", 10))
                for sz in clean_sizes:
                    if it.available_ml >= sz:
                        val = it.offer.price_per_ml * sz + (_glass_cost_for_size(round(sz)) if include_glass else 0.0)
                        cell_txt = f"{val:.0f} zł" if abs(val - round(val)) < 0.01 else f"{val:.2f} zł"
                        p.setPen(QColor(palette.text))
                    else:
                        cell_txt = "—"
                        p.setPen(QColor(palette.text_muted))
                    p.drawText(QRect(x, y, sz_col_w, row_h - 4), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, cell_txt)
                    x += sz_col_w
                p.setPen(QColor(palette.text_muted))
                rem_lbl = f"resztka {it.available_ml:g} ml" if it.available_ml < min_sz else f"{it.available_ml:g} ml"
                p.drawText(
                    QRect(x, y, 106, row_h - 4),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    rem_lbl,
                )
                y += row_h
            if total_pages > 1:
                p.setFont(QFont("Segoe UI", 10))
                p.setPen(QColor(palette.text_muted))
                p.drawText(
                    QRect(28, h - ftr_h + 6, w - 56, 26),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    f"Strona {p_idx}/{total_pages} · łącznie {len(all_rows)} ofert",
                )
        finally:
            p.end()
        images.append(img)
    return images


def render_decant_pricelist_card(
    items: Sequence[OfferAvailability],
    *,
    title: str = "Cennik Rozlewek",
    subtitle: str = "Dostępne pojemności: 5 / 10 ml",
    sizes_ml: Sequence[int | float] = (5, 10),
    include_glass: bool = False,
    include_low_ml: bool = True,
    palette: ThemePalette = DARK_PALETTE,
) -> QImage:
    """Renderuje pierwszą stronę graficznego cennika rozlewek PNG (wrapper wstecznie kompatybilny)."""
    return render_decant_pricelist_pages(
        items,
        title=title,
        subtitle=subtitle,
        sizes_ml=sizes_ml,
        include_glass=include_glass,
        include_low_ml=include_low_ml,
        page_size=24,
        palette=palette,
    )[0]
