"""Delegat kart rankingu (pre-alokowane kolory/pióra/fonty) oraz lista Drag & Drop z pustym stanem."""

from __future__ import annotations

import contextlib
from collections.abc import Iterable
from typing import TYPE_CHECKING, ClassVar

from PySide6.QtCore import QItemSelectionModel, QMimeData, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QDrag,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)
from shiboken6 import isValid as _qt_is_valid

from src.models import Perfume, effective_offer_price_per_100ml
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets.colors import ensure_contrast_text_color, make_font, parse_css_color
from src.ui.widgets.pixmap_cache import PixmapCache

if TYPE_CHECKING:
    from src.ranking_engine import PerfumeRatingStats

PERFUME_DATA_ROLE = Qt.ItemDataRole.UserRole + 10
RANK_INDEX_ROLE = Qt.ItemDataRole.UserRole + 11


class PerfumeCardDelegate(QStyledItemDelegate):
    CARD_HEIGHT = 96

    _MEDALS: ClassVar[dict[int, tuple[QColor, QColor]]] = {
        1: (QColor("#E5B55C"), QColor("#11151F")),
        2: (QColor("#CBD5E1"), QColor("#0F172A")),
        3: (QColor("#CD8B5B"), QColor("#11151F")),
    }

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self.show_rank_badges = True
        self.show_shop_badges = False
        self.arena_stats_by_id: dict[int, PerfumeRatingStats] = {}
        self._repaint_pending = False

        self._rank_font = make_font(10.0, QFont.Weight.Bold)
        self._initials_font = make_font(11.0, QFont.Weight.Bold)
        self._title_font = make_font(10.0, QFont.Weight.DemiBold)
        self._badge_font = make_font(8.0, QFont.Weight.Bold)
        self._sub_font = make_font(8.5)
        self._pill_font = make_font(8.0, QFont.Weight.DemiBold)
        self._rating_font = make_font(9.5, QFont.Weight.Bold)
        self._meta_right_font = make_font(8.0)
        self._ind_font = make_font(7.5, QFont.Weight.DemiBold)

        self._fm_rank = QFontMetrics(self._rank_font)
        self._fm_title = QFontMetrics(self._title_font)
        self._fm_badge = QFontMetrics(self._badge_font)
        self._fm_sub = QFontMetrics(self._sub_font)
        self._fm_pill = QFontMetrics(self._pill_font)
        self._fm_ind = QFontMetrics(self._ind_font)

        self._rebuild_palette_cache()

    @property
    def palette(self) -> ThemePalette:
        return self._palette

    @palette.setter
    def palette(self, value: ThemePalette) -> None:
        self._palette = value
        self._rebuild_palette_cache()

    def _rebuild_palette_cache(self) -> None:
        p = self._palette
        self._c_card_bg = QColor(p.card_bg)
        self._c_card_sel = QColor(p.card_selected)
        self._c_card_hov = QColor(p.card_hover)
        self._c_surface_alt = QColor(p.surface_alt)
        self._c_accent = QColor(p.accent)
        self._c_accent_text = QColor(p.accent_text)
        self._c_text = QColor(p.text)
        self._c_text_muted = QColor(p.text_muted)
        self._c_warning = QColor(p.warning)
        self._c_success = QColor(p.success)
        self._c_danger = QColor(p.danger)
        self._c_white = QColor("#FFFFFF")

        self._c_grip_active = QColor(p.accent)
        self._c_grip_active.setAlpha(190)
        self._c_grip_idle = QColor(p.text_muted)
        self._c_grip_idle.setAlpha(100)

        self._pen_border = QPen(QColor(p.border), 1.0)
        self._pen_border_strong = QPen(QColor(p.border_strong), 1.0)
        self._pen_border_hover = QPen(QColor(p.border_strong), 1.1)
        self._pen_border_sel = QPen(QColor(p.accent), 1.6)

        self._ind_colors: dict[str, tuple[QColor, QColor]] = {}
        for col_str in (p.accent, p.success, p.warning, p.danger, p.blue, p.purple):
            c = QColor(col_str)
            self._ind_colors[col_str] = (c, QColor(c.red(), c.green(), c.blue(), 34))

    def sizeHint(self, option: QStyleOptionViewItem, _index) -> QSize:
        return QSize(option.rect.width(), self.CARD_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        perfume: Perfume | None = index.data(PERFUME_DATA_ROLE)
        if perfume is None:
            super().paint(painter, option, index)
            return
        rank_num = int(index.data(RANK_INDEX_ROLE) or (index.row() + 1))
        self.paint_card(painter, option.rect, perfume, rank_num, option.state)

    def _schedule_viewport_repaint(self) -> None:
        if self._repaint_pending or not _qt_is_valid(self):
            return
        parent = self.parent()
        if not isinstance(parent, QListWidget) or not _qt_is_valid(parent):
            return
        self._repaint_pending = True

        def _flush() -> None:
            if not _qt_is_valid(self):
                return
            self._repaint_pending = False
            if not _qt_is_valid(parent):
                return
            with contextlib.suppress(RuntimeError):
                vp = parent.viewport()
                if vp is not None and _qt_is_valid(vp):
                    vp.update()

        QTimer.singleShot(0, _flush)

    def _compute_right_indicators(self, perfume: Perfume) -> tuple[list[tuple[str, str, int]], int]:
        p = self._palette
        raw: list[tuple[str, str]] = []
        if perfume.metrics.parfumo_scent is not None:
            votes_txt = self._votes_suffix(perfume.metrics.parfumo_scent_votes)
            raw.append((f"Parfumo {perfume.metrics.parfumo_scent:.1f}{votes_txt}", p.purple))
        per100 = effective_offer_price_per_100ml(perfume)
        if per100 is not None:
            raw.append((f"{per100:.0f} zł/100ml", p.blue))
        if perfume.list_type == "owned" and perfume.remaining_pct is not None:
            pct = max(0, min(100, int(perfume.remaining_pct)))
            if pct == 0:
                raw.append(("🫙 0%", p.danger))
            elif pct <= 20:
                raw.append((f"💧 {pct}%", p.warning))
            else:
                raw.append((f"💧 {pct}%", p.success))
        if perfume.user_notes.strip():
            raw.append(("Notatka", p.accent))
        if perfume.user_tags and len(raw) < 4:
            tag_lbl = f"#{perfume.user_tags[0][:10]}" if len(perfume.user_tags) == 1 else f"🏷 {len(perfume.user_tags)}"
            raw.append((tag_lbl, p.purple))
        if perfume.primary_link:
            if len(raw) < 4:
                raw.append(("Link ✓", p.success))
        elif perfume.enrichment_status == "error":
            raw.append(("Błąd", p.danger))
        elif perfume.enrichment_status == "not_found":
            raw.append(("Brak linku", p.danger))

        items: list[tuple[str, str, int]] = []
        total_w = 0
        for label, col in raw:
            iw = self._fm_ind.horizontalAdvance(label) + 12
            items.append((label, col, iw))
            total_w += iw + 4
        return items, total_w

    def paint_card(
        self,
        painter: QPainter,
        rect: QRect,
        perfume: Perfume,
        rank_num: int,
        state: QStyle.StateFlag,
        *,
        sync_thumbnail: bool = False,
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        is_selected = bool(state & QStyle.StateFlag.State_Selected)
        is_hovered = bool(state & QStyle.StateFlag.State_MouseOver)
        card_rect = QRectF(rect.adjusted(6, 4, -6, -4))

        self._paint_card_frame(painter, card_rect, is_selected, is_hovered)

        x = int(card_rect.left()) + 12
        cy = int(card_rect.center().y())
        drag_enabled = False
        if hasattr(self, "parent") and callable(self.parent):
            par = self.parent()
            if par is not None and hasattr(par, "dragEnabled"):
                drag_enabled = bool(par.dragEnabled())
        if drag_enabled:
            x = self._paint_grip_dots(painter, x, cy, is_selected, is_hovered)
        else:
            x += 4
        if self.show_rank_badges:
            x = self._paint_rank_badge(painter, x, cy, rank_num)
        x = self._paint_thumbnail(painter, x, cy, perfume, sync_thumbnail=sync_thumbnail)

        right_zone_w = 150
        content_right = int(card_rect.right()) - right_zone_w - 8
        content_w = max(80, content_right - x)
        title_y = int(card_rect.top()) + 10
        sub_y = title_y + 23
        pills_y = sub_y + 23

        indicators, indicators_w = self._compute_right_indicators(perfume)
        # Rezerwuj rzeczywistą szerokość plakietek w prawym dolnym rogu, aby akordy nigdy na nie nie nachodziły
        pills_right = min(content_right, int(card_rect.right()) - 14 - indicators_w)

        self._paint_title_and_subtitle(painter, x, title_y, sub_y, content_w, perfume)
        self._paint_accords(painter, x, pills_y, pills_right, perfume)
        self._paint_right_column(painter, card_rect, right_zone_w, title_y, sub_y, pills_y, perfume, indicators)

        painter.restore()

    def _paint_card_frame(self, painter: QPainter, card_rect: QRectF, is_selected: bool, is_hovered: bool) -> None:
        if is_selected:
            bg_color, pen = self._c_card_sel, self._pen_border_sel
        elif is_hovered:
            bg_color, pen = self._c_card_hov, self._pen_border_hover
        else:
            bg_color, pen = self._c_card_bg, self._pen_border

        path = QPainterPath()
        path.addRoundedRect(card_rect, 12, 12)
        painter.fillPath(path, bg_color)
        painter.setPen(pen)
        painter.drawPath(path)

        if is_selected:
            stripe = QPainterPath()
            stripe.addRoundedRect(QRectF(card_rect.left() + 1, card_rect.top() + 8, 3.5, card_rect.height() - 16), 2, 2)
            painter.fillPath(stripe, self._c_accent)

    def _paint_grip_dots(self, painter: QPainter, x: int, cy: int, is_selected: bool, is_hovered: bool) -> int:
        painter.setBrush(self._c_grip_active if (is_hovered or is_selected) else self._c_grip_idle)
        painter.setPen(Qt.PenStyle.NoPen)
        for row_i in (-1, 0, 1):
            for col_i in (0, 1):
                painter.drawEllipse(QPoint(x + col_i * 5, cy + row_i * 6), 1.5, 1.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        return x + 16

    def _paint_rank_badge(self, painter: QPainter, x: int, cy: int, rank_num: int) -> int:
        rank_txt = f"#{rank_num}"
        badge_w = max(38, self._fm_rank.horizontalAdvance(rank_txt) + 14)
        badge_h = 30
        badge_rect = QRectF(x, cy - badge_h / 2, badge_w, badge_h)
        b_bg, b_fg = self._MEDALS.get(rank_num, (self._c_surface_alt, self._c_text_muted))

        b_path = QPainterPath()
        b_path.addRoundedRect(badge_rect, 8, 8)
        painter.fillPath(b_path, b_bg)
        if rank_num > 3:
            painter.setPen(self._pen_border)
            painter.drawPath(b_path)
        painter.setPen(b_fg)
        painter.setFont(self._rank_font)
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, rank_txt)
        return x + badge_w + 10

    def _paint_thumbnail(
        self, painter: QPainter, x: int, cy: int, perfume: Perfume, *, sync_thumbnail: bool = False
    ) -> int:
        thumb_w, thumb_h = 46, 64
        thumb_rect = QRectF(x, cy - thumb_h / 2, thumb_w, thumb_h)
        t_path = QPainterPath()
        t_path.addRoundedRect(thumb_rect, 8, 8)

        dev = painter.device()
        dpr = float(dev.devicePixelRatioF()) if dev is not None and hasattr(dev, "devicePixelRatioF") else 1.0
        if sync_thumbnail:
            pix = PixmapCache.get(perfume.image_local_path, thumb_w - 6, thumb_h - 6, dpr=dpr)
        else:
            pix = PixmapCache.get_async(
                perfume.image_local_path,
                thumb_w - 6,
                thumb_h - 6,
                dpr=dpr,
                on_ready=self._schedule_viewport_repaint,
            )
        if pix is not None:
            painter.fillPath(t_path, self._c_white)
            painter.save()
            painter.setClipPath(t_path, Qt.ClipOperation.IntersectClip)
            logical_w = pix.width() / max(1.0, pix.devicePixelRatio())
            logical_h = pix.height() / max(1.0, pix.devicePixelRatio())
            px = int(thumb_rect.center().x() - logical_w / 2)
            py = int(thumb_rect.center().y() - logical_h / 2)
            painter.drawPixmap(px, py, pix)
            painter.restore()
            painter.setPen(self._pen_border)
            painter.drawPath(t_path)
        else:
            painter.fillPath(t_path, self._c_surface_alt)
            painter.setPen(self._pen_border)
            painter.drawPath(t_path)
            initials = "".join(w[0].upper() for w in perfume.display_title.split()[:2]) or "P"
            painter.setPen(self._c_accent)
            painter.setFont(self._initials_font)
            painter.drawText(thumb_rect, Qt.AlignmentFlag.AlignCenter, initials)
        return x + thumb_w + 12

    def _paint_title_and_subtitle(
        self, painter: QPainter, x: int, title_y: int, sub_y: int, content_w: int, perfume: Perfume
    ) -> None:
        painter.setFont(self._title_font)

        tier_text = f"Tier {perfume.tier}" if perfume.tier else ""
        vol_text = perfume.volume.strip()
        arena_stat = (
            self.arena_stats_by_id.get(int(perfume.id))
            if perfume.id is not None
            else None
        )
        arena_text = (
            f"⚔ {arena_stat.display_score}"
            if (arena_stat is not None and arena_stat.sessions_count > 0)
            else ""
        )
        arena_badge_w = (self._fm_badge.horizontalAdvance(arena_text) + 14) if arena_text else 0
        shop_text = (
            perfume.shop_name.strip()
            if (self.show_shop_badges and perfume.list_type == "shop" and perfume.shop_name.strip())
            else ""
        )
        shop_badge_w = min(104, self._fm_badge.horizontalAdvance(shop_text) + 16) if shop_text else 0
        extra_badges_w = (
            (54 if tier_text else 0)
            + (min(70, self._fm_badge.horizontalAdvance(vol_text) + 18) if vol_text else 0)
            + (arena_badge_w + 6 if arena_badge_w else 0)
            + (shop_badge_w + 6 if shop_badge_w else 0)
        )

        title_avail_w = max(60, content_w - extra_badges_w)
        elided_title = self._fm_title.elidedText(perfume.display_title, Qt.TextElideMode.ElideRight, title_avail_w)
        painter.setPen(self._c_text)
        painter.drawText(
            QRectF(x, title_y, title_avail_w, 22),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_title,
        )

        max_right = x + content_w
        bx = x + min(title_avail_w, self._fm_title.horizontalAdvance(elided_title) + 8)
        painter.setFont(self._badge_font)
        if tier_text and bx + 46 <= max_right:
            tr = QRectF(bx, title_y + 2, 46, 18)
            tp = QPainterPath()
            tp.addRoundedRect(tr, 5, 5)
            painter.fillPath(tp, self._c_accent)
            painter.setPen(self._c_accent_text)
            painter.drawText(tr, Qt.AlignmentFlag.AlignCenter, tier_text)
            bx += 52
        if vol_text:
            vw = min(66, self._fm_badge.horizontalAdvance(vol_text) + 14)
            if bx + vw <= max_right:
                vr = QRectF(bx, title_y + 2, vw, 18)
                vp = QPainterPath()
                vp.addRoundedRect(vr, 5, 5)
                painter.fillPath(vp, self._c_surface_alt)
                painter.setPen(self._pen_border_strong)
                painter.drawPath(vp)
                painter.setPen(self._c_text_muted)
                elided_vol = self._fm_badge.elidedText(vol_text, Qt.TextElideMode.ElideRight, max(16, vw - 8))
                painter.drawText(vr, Qt.AlignmentFlag.AlignCenter, elided_vol)
                bx += vw + 6
        if arena_text and bx + arena_badge_w <= max_right:
            ar = QRectF(bx, title_y + 2, arena_badge_w, 18)
            ap = QPainterPath()
            ap.addRoundedRect(ar, 5, 5)
            fg_c, bg_c = self._ind_colors.get(self._palette.blue) or (self._c_accent, self._c_surface_alt)
            painter.fillPath(ap, bg_c)
            painter.setPen(QPen(fg_c, 0.8))
            painter.drawPath(ap)
            painter.setPen(fg_c)
            painter.drawText(ar, Qt.AlignmentFlag.AlignCenter, arena_text)
            bx += arena_badge_w + 6
        if shop_text and shop_badge_w and bx + 28 <= max_right:
            actual_sw = min(shop_badge_w, max_right - bx)
            sr = QRectF(bx, title_y + 2, actual_sw, 18)
            sp = QPainterPath()
            sp.addRoundedRect(sr, 5, 5)
            fg_c, bg_c = self._ind_colors.get(self._palette.purple) or (self._c_accent, self._c_surface_alt)
            painter.fillPath(sp, bg_c)
            painter.setPen(QPen(fg_c, 0.8))
            painter.drawPath(sp)
            painter.setPen(fg_c)
            elided_shop = self._fm_badge.elidedText(shop_text, Qt.TextElideMode.ElideRight, actual_sw - 10)
            painter.drawText(sr, Qt.AlignmentFlag.AlignCenter, elided_shop)

        painter.setFont(self._sub_font)
        if perfume.enrichment_status == "fetching":
            sub_text = "⏳ Wyszukiwanie danych online..."
            painter.setPen(self._c_warning)
        else:
            parts = [
                s
                for s in (perfume.brand, perfume.release_year, perfume.gender, perfume.concentration, perfume.item_kind)
                if s
            ]
            sub_text = (
                " · ".join(parts)
                if parts
                else (
                    "Kliknij „Odśwież z sieci”, aby pobrać nuty i link Fragrantica"
                    if perfume.enrichment_status == "pending"
                    else (perfume.enrichment_error or "Brak pobranej specyfikacji")
                )
            )
            painter.setPen(self._c_text_muted)
        elided_sub = self._fm_sub.elidedText(sub_text, Qt.TextElideMode.ElideRight, content_w)
        painter.drawText(
            QRectF(x, sub_y, content_w, 19),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_sub,
        )

    def _paint_accords(
        self, painter: QPainter, x: int, pills_y: int, content_right: int, perfume: Perfume
    ) -> None:
        pill_x = x
        painter.setFont(self._pill_font)
        color_cache = getattr(self, "_accord_color_cache", None)
        if color_cache is None:
            color_cache = {}
            self._accord_color_cache = color_cache
        fallback_accent = self._palette.accent
        accords = perfume.accords[:4]
        extra_cnt = max(0, len(perfume.accords) - 4)
        drawn_cnt = 0
        for accord in accords:
            aw = self._fm_pill.horizontalAdvance(accord.name) + 14
            if pill_x + aw > content_right:
                break
            ar = QRectF(pill_x, pills_y, aw, 19)
            ap = QPainterPath()
            ap.addRoundedRect(ar, 9, 9)
            ckey = (accord.color, accord.text_color, fallback_accent)
            pair = color_cache.get(ckey)
            if pair is None:
                bg = parse_css_color(accord.color, fallback_accent)
                fg = ensure_contrast_text_color(bg, accord.text_color)
                if len(color_cache) >= 512:
                    color_cache.clear()
                color_cache[ckey] = (bg, fg)
            else:
                bg, fg = pair
            painter.fillPath(ap, bg)
            painter.setPen(fg)
            painter.drawText(ar, Qt.AlignmentFlag.AlignCenter, accord.name)
            pill_x += aw + 5
            drawn_cnt += 1
        overflow = (len(perfume.accords) - drawn_cnt) if (extra_cnt > 0 or drawn_cnt < len(perfume.accords)) else 0
        if overflow > 0:
            plus_lbl = f"+{overflow}"
            pw = self._fm_pill.horizontalAdvance(plus_lbl) + 10
            if pill_x + pw <= content_right:
                pr = QRectF(pill_x, pills_y, pw, 19)
                pp = QPainterPath()
                pp.addRoundedRect(pr, 9, 9)
                painter.fillPath(pp, QColor(self._palette.surface_alt))
                painter.setPen(QColor(self._palette.text_muted))
                painter.drawText(pr, Qt.AlignmentFlag.AlignCenter, plus_lbl)

    @staticmethod
    def _votes_suffix(votes: int) -> str:
        """Zwięzły zapis liczby ocen, np. ' (12.3k)'; pusty gdy brak danych."""
        if not votes or votes <= 0:
            return ""
        if votes >= 10000:
            return f" ({votes / 1000:.0f}k)"
        if votes >= 1000:
            return f" ({votes / 1000:.1f}k)"
        return f" ({votes})"

    def _paint_right_column(
        self,
        painter: QPainter,
        card_rect: QRectF,
        right_zone_w: int,
        title_y: int,
        sub_y: int,
        pills_y: int,
        perfume: Perfume,
        indicators: list[tuple[str, str, int]],
    ) -> None:
        rx = int(card_rect.right()) - right_zone_w
        painter.setFont(self._rating_font)
        if perfume.user_rating > 0:
            painter.setPen(self._c_accent)
            painter.drawText(
                QRectF(rx, title_y, right_zone_w - 10, 20),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"♥ {perfume.user_rating:.1f}/10",
            )
        elif perfume.metrics.fragrantica_rating:
            painter.setPen(self._c_text)
            painter.drawText(
                QRectF(rx, title_y, right_zone_w - 10, 20),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"★ {perfume.metrics.fragrantica_rating:.2f}/5{self._votes_suffix(perfume.metrics.fragrantica_votes)}",
            )

        painter.setFont(self._meta_right_font)
        painter.setPen(self._c_text_muted)
        if perfume.user_rating > 0 and perfume.metrics.fragrantica_rating:
            second_right = (
                f"★ {perfume.metrics.fragrantica_rating:.2f} Fragr."
                f"{self._votes_suffix(perfume.metrics.fragrantica_votes)}"
            )
        elif perfume.metrics.parfumo_longevity is not None:
            second_right = f"Trwałość {perfume.metrics.parfumo_longevity:.1f}/10"
        elif perfume.metrics.longevity_score_5 is not None:
            second_right = f"Trwałość {perfume.metrics.longevity_score_5:.1f}/5"
        else:
            second_right = ""
        if second_right:
            painter.drawText(
                QRectF(rx, sub_y, right_zone_w - 10, 18),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                second_right,
            )

        ind_x = int(card_rect.right()) - 10
        min_ind_x = max(int(card_rect.left()) + 96, rx - 48)
        painter.setFont(self._ind_font)
        # Najpierw wybieramy najważniejsze plakietki (Parfumo, zł/100ml, %, Notatka...),
        # a dopiero wybrane rysujemy od prawej, żeby wąski splitter nie ucinał kluczowych danych.
        chosen_inds: list[tuple[str, str, int]] = []
        used_w = 0
        avail_w = max(0, ind_x - min_ind_x)
        for label, col, iw in indicators:
            step_w = iw + (4 if chosen_inds else 0)
            if used_w + step_w > avail_w:
                break
            chosen_inds.append((label, col, iw))
            used_w += step_w
        for label, col, iw in reversed(chosen_inds):
            ir = QRectF(ind_x - iw, pills_y, iw, 18)
            ip = QPainterPath()
            ip.addRoundedRect(ir, 6, 6)
            fg_c, bg_c = self._ind_colors.get(col) or (QColor(col), QColor(col))
            painter.fillPath(ip, bg_c)
            painter.setPen(fg_c)
            painter.drawText(ir, Qt.AlignmentFlag.AlignCenter, label)
            ind_x -= iw + 4


class DraggablePerfumeList(QListWidget):
    """Lista kart perfum obsługująca przeciąganie klocków, menu PPM, pozycję #N i pusty stan."""

    orderChanged = Signal(list)  # list[int] nowych ID w kolejności
    perfumeSelected = Signal(object)  # Perfume | None
    perfumeDoubleClicked = Signal(object)  # Perfume
    contextMenuRequested = Signal(object, object)  # Perfume, QPoint (global)
    selectionCountChanged = Signal(int)  # liczba aktualnie zaznaczonych pozycji

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._empty_title = "Twoja lista jest jeszcze pusta"
        self._empty_subtitle = "Dodaj pierwszy perfum powyżej albo wklej listę w zakładce „Wklej i Dodaj”."
        self._empty_title_font = make_font(12.0, QFont.Weight.Bold)
        self._empty_sub_font = make_font(9.5)
        self._row_by_id: dict[int, int] = {}
        self._arena_stats_by_id: dict[int, PerfumeRatingStats] = {}

        self._delegate = PerfumeCardDelegate(palette=palette, parent=self)
        self.setItemDelegate(self._delegate)
        self.setMouseTracking(True)
        self.setSpacing(2)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

        self.currentItemChanged.connect(self._on_current_changed)
        self.itemSelectionChanged.connect(self._on_selection_changed)
        self.itemDoubleClicked.connect(self._on_double_clicked)

    def set_empty_state(self, title: str, subtitle: str) -> None:
        self._empty_title = title
        self._empty_subtitle = subtitle
        if self.count() == 0:
            self.viewport().update()

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._delegate.palette = palette
        self.viewport().update()

    def set_reorder_enabled(self, enabled: bool) -> None:
        self.setDragEnabled(enabled)
        self.setAcceptDrops(enabled)

    def set_show_rank_badges(self, show: bool) -> None:
        self._delegate.show_rank_badges = show
        self.viewport().update()

    def set_show_shop_badges(self, show: bool) -> None:
        self._delegate.show_shop_badges = show
        self.viewport().update()

    def _build_item_tooltip(self, perfume: Perfume) -> str:
        from src.models import effective_offer_price_per_100ml  # noqa: PLC0415

        tip_parts = [perfume.display_title]
        meta_tip = " · ".join(
            x
            for x in (
                perfume.brand,
                perfume.release_year,
                perfume.concentration,
                perfume.volume,
                perfume.item_kind,
                f"Tier {perfume.tier}" if perfume.tier else "",
            )
            if x
        )
        if meta_tip:
            tip_parts.append(meta_tip)
        comm_bits: list[str] = []
        if perfume.price:
            comm_bits.append(f"Cena: {perfume.price}")
        eff_p100 = effective_offer_price_per_100ml(perfume)
        if eff_p100 is not None:
            comm_bits.append(f"{eff_p100:.0f} zł/100ml")
        if perfume.list_type == "owned" and perfume.remaining_pct is not None:
            comm_bits.append(f"Pozostało: {int(perfume.remaining_pct)}%")
        if comm_bits:
            tip_parts.append(" · ".join(comm_bits))
        if perfume.user_tags:
            tip_parts.append("Tagi: " + ", ".join(perfume.user_tags[:8]))
        st = self._arena_stats_by_id.get(int(perfume.id)) if perfume.id is not None else None
        if st is not None and st.sessions_count > 0:
            arena_bits = [
                f"#{st.rank_index}" if st.rank_index > 0 else "",
                f"{st.display_score} pkt",
                f"pewność {st.confidence_pct}%",
                f"winrate {st.winrate_pct:.0f}%",
                f"{st.sessions_count} test.",
            ]
            arena_line = "⚔ Arena BT: " + " · ".join(b for b in arena_bits if b)
            if st.inconsistency_flag:
                arena_line += " · ⚠ niespójność"
            tip_parts.append(arena_line)
        if perfume.enrichment_error:
            tip_parts.append(f"⚠ {perfume.enrichment_error}")
        return "\n".join(tip_parts)

    def set_arena_stats(self, stats_by_id: dict[int, PerfumeRatingStats] | None) -> None:
        """Ustawia statystyki z Areny BT dla kart kolekcji (wyświetlane tylko dla przetestowanych)."""
        cleaned = {
            int(pid): st
            for pid, st in (stats_by_id or {}).items()
            if st is not None and st.sessions_count > 0
        }
        self._arena_stats_by_id = cleaned
        self._delegate.arena_stats_by_id = cleaned
        for idx in range(self.count()):
            item = self.item(idx)
            if item is None:
                continue
            p: Perfume | None = item.data(PERFUME_DATA_ROLE)
            if p is not None:
                item.setToolTip(self._build_item_tooltip(p))
        self.viewport().update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self.count() > 0 or not self._empty_title:
            return
        painter = QPainter(self.viewport())
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            vp = self.viewport().rect().adjusted(28, 24, -28, -24)
            if vp.width() < 80 or vp.height() < 80:
                return

            cy = vp.center().y()
            title_rect = QRectF(vp.left(), cy - 42, vp.width(), 28)
            sub_h = max(56, int(vp.bottom() - (cy - 10)))
            sub_rect = QRectF(vp.left(), cy - 10, vp.width(), sub_h)

            painter.setFont(self._empty_title_font)
            painter.setPen(QColor(self._palette.text))
            painter.drawText(title_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, self._empty_title)

            painter.setFont(self._empty_sub_font)
            painter.setPen(QColor(self._palette.text_muted))
            painter.drawText(
                sub_rect,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                self._empty_subtitle,
            )
        finally:
            painter.end()

    def load_perfumes(
        self,
        perfumes: list[Perfume],
        keep_selected_id: int | None = None,
        *,
        keep_selected_ids: set[int] | None = None,
        emit_if_same_id: bool = True,
    ) -> None:
        prev_cur = self.current_perfume()
        prev_id = prev_cur.id if prev_cur else None
        prev_row = self.currentRow()
        prev_scroll = self.verticalScrollBar().value()
        want_multi = {int(x) for x in keep_selected_ids} if keep_selected_ids else set()

        self.setUpdatesEnabled(False)
        self.blockSignals(True)
        try:
            self.clear()
            self._row_by_id.clear()
            selected_row = -1
            multi_rows: list[int] = []
            for idx, p in enumerate(perfumes):
                item = QListWidgetItem(p.display_title)
                item.setData(PERFUME_DATA_ROLE, p)
                item.setData(RANK_INDEX_ROLE, p.rank_position + 1 if not self.dragEnabled() else idx + 1)
                item.setToolTip(self._build_item_tooltip(p))
                item.setSizeHint(QSize(0, PerfumeCardDelegate.CARD_HEIGHT))
                self.addItem(item)
                if p.id is not None:
                    pid_int = int(p.id)
                    self._row_by_id[pid_int] = idx
                    if pid_int in want_multi:
                        multi_rows.append(idx)
                if keep_selected_id is not None and p.id == keep_selected_id:
                    selected_row = idx

            if selected_row >= 0:
                target_row = selected_row
            elif multi_rows:
                target_row = multi_rows[0]
            elif self.count() > 0:
                # Zachowaj sąsiedni wiersz po usunięciu (np. #25 -> #25/#24 zamiast skoku na #1)
                target_row = min(prev_row, self.count() - 1) if prev_row >= 0 else 0
            else:
                target_row = -1
            new_perfume = self.item(target_row).data(PERFUME_DATA_ROLE) if target_row >= 0 else None
            new_id = new_perfume.id if new_perfume else None

            if target_row >= 0:
                self.setCurrentRow(target_row)
            if multi_rows:
                for r_idx in multi_rows:
                    if (mi := self.item(r_idx)) is not None:
                        mi.setSelected(True)
            restore_prev_scroll = (keep_selected_id is None and not multi_rows) or new_id == prev_id or bool(multi_rows)
            if restore_prev_scroll:
                sb = self.verticalScrollBar()
                if prev_scroll > 0 and sb.maximum() > 0:
                    sb.setValue(min(prev_scroll, sb.maximum()))
        finally:
            self.blockSignals(False)
            self.setUpdatesEnabled(True)

        if target_row >= 0 and keep_selected_id is not None and new_id != prev_id and (target_item := self.item(target_row)):
            self.scrollToItem(target_item)

        if emit_if_same_id or new_id != prev_id:
            self.perfumeSelected.emit(new_perfume)
        self.selectionCountChanged.emit(len(self.selectedItems()))

    def _find_row_by_id(self, perfume_id: int) -> int:
        row = self._row_by_id.get(int(perfume_id))
        if row is not None and 0 <= row < self.count():
            item = self.item(row)
            p: Perfume | None = item.data(PERFUME_DATA_ROLE) if item is not None else None
            if p is not None and p.id == perfume_id:
                return row
        # Fallback z przebudową indeksu, gdyby lista była modyfikowana z zewnątrz
        self._row_by_id.clear()
        found = -1
        for idx in range(self.count()):
            item = self.item(idx)
            p = item.data(PERFUME_DATA_ROLE) if item is not None else None
            if p is not None and p.id is not None:
                self._row_by_id[int(p.id)] = idx
                if p.id == perfume_id:
                    found = idx
        return found

    def select_by_id(self, perfume_id: int) -> bool:
        row = self._find_row_by_id(perfume_id)
        if row >= 0:
            self.setCurrentRow(row)
            self.scrollToItem(self.item(row))
            return True
        return False

    def update_perfume_item(self, perfume: Perfume) -> None:
        if perfume.id is None:
            return
        row = self._find_row_by_id(int(perfume.id))
        if row < 0:
            return
        item = self.item(row)
        if item is None:
            return
        item.setData(PERFUME_DATA_ROLE, perfume)
        item.setToolTip(self._build_item_tooltip(perfume))
        idx = self.indexFromItem(item)
        if idx.isValid():
            self.update(idx)
        else:
            self.viewport().update()

    def update_perfume_items(self, perfumes: Iterable[Perfume]) -> int:
        """Wsadowo aktualizuje wiele kart w O(K) z pojedynczym odświeżeniem viewportu."""
        updated = 0
        was_blocked = self.blockSignals(True)
        self.setUpdatesEnabled(False)
        try:
            for perfume in perfumes:
                if perfume.id is None:
                    continue
                row = self._find_row_by_id(int(perfume.id))
                if row < 0:
                    continue
                item = self.item(row)
                if item is not None:
                    item.setData(PERFUME_DATA_ROLE, perfume)
                    item.setToolTip(self._build_item_tooltip(perfume))
                    updated += 1
        finally:
            self.setUpdatesEnabled(True)
            self.blockSignals(was_blocked)
        if updated > 0:
            self.viewport().update()
        return updated

    def current_perfume(self) -> Perfume | None:
        item = self.currentItem()
        return item.data(PERFUME_DATA_ROLE) if item else None

    def selected_perfumes(self) -> list[Perfume]:
        """Zwraca listę zaznaczonych perfum w kolejności wierszy na liście."""
        items = sorted(self.selectedItems(), key=self.row)
        out: list[Perfume] = []
        for item in items:
            p: Perfume | None = item.data(PERFUME_DATA_ROLE)
            if p is not None:
                out.append(p)
        return out

    def selected_count(self) -> int:
        return len(self.selectedItems())

    def clear_multi_selection(self) -> None:
        """Zwija zaznaczenie wielokrotne do aktualnie aktywnego wiersza."""
        cur = self.currentItem()
        self.blockSignals(True)
        try:
            self.clearSelection()
            if cur is not None:
                cur.setSelected(True)
        finally:
            self.blockSignals(False)
        self.selectionCountChanged.emit(len(self.selectedItems()))

    def ordered_perfume_ids(self) -> list[int]:
        ids: list[int] = []
        for row in range(self.count()):
            p: Perfume | None = self.item(row).data(PERFUME_DATA_ROLE)
            if p and p.id is not None:
                ids.append(p.id)
        return ids

    def move_selected(self, delta: int) -> bool:
        """Przesuwa aktualny element (lub cały zaznaczony blok) o `delta` pozycji."""
        if not self.dragEnabled() or self.count() <= 1:
            return False
        sm = self.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}) if sm is not None else []
        if len(rows) <= 1:
            row = self.currentRow()
            if row < 0:
                return False
            target = max(0, min(self.count() - 1, row + delta))
            return self.move_selected_to(target)
        if (delta < 0 and rows[0] <= 0) or (delta > 0 and rows[-1] >= self.count() - 1):
            return False
        target_anchor = max(0, min(self.count() - len(rows), rows[0] + delta))
        return self.move_selected_to(target_anchor)

    def move_selected_to(self, target_row: int) -> bool:
        """Przesuwa aktualny klocek (lub cały zaznaczony blok) bezpośrednio na wskazany indeks (0-based)."""
        if not self.dragEnabled() or self.count() <= 1:
            return False
        sm = self.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}) if sm is not None else []
        if len(rows) > 1:
            from PySide6.QtCore import QItemSelectionModel  # noqa: PLC0415

            clamped_target = max(0, min(self.count() - len(rows), int(target_row)))
            if clamped_target == rows[0] and rows == list(range(rows[0], rows[0] + len(rows))):
                return False
            selected_set = set(rows)
            selected_items = [self.item(r) for r in rows]
            all_items = [self.item(r) for r in range(self.count()) if r not in selected_set]
            new_order = all_items[:clamped_target] + selected_items + all_items[clamped_target:]
            self.blockSignals(True)
            try:
                while self.count() > 0:
                    self.takeItem(0)
                for it in new_order:
                    if it is not None:
                        self.addItem(it)
                self.clearSelection()
                if sm is not None:
                    m = self.model()
                    for offset in range(len(selected_items)):
                        r_new = clamped_target + offset
                        flag = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
                        if offset == 0:
                            sm.setCurrentIndex(
                                m.index(r_new, 0),
                                QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
                            )
                        else:
                            sm.select(m.index(r_new, 0), flag)
                if (first_it := self.item(clamped_target)) is not None:
                    self.scrollToItem(first_it)
            finally:
                self.blockSignals(False)
            self.selectionCountChanged.emit(len(selected_items))
            self._refresh_ranks_and_emit()
            return True

        row = self.currentRow()
        if row < 0:
            return False
        target = max(0, min(self.count() - 1, target_row))
        if target == row:
            return False
        self.blockSignals(True)
        self.clearSelection()
        item = self.takeItem(row)
        self.insertItem(target, item)
        self.setCurrentRow(target)
        self.scrollToItem(item)
        self.blockSignals(False)
        self.selectionCountChanged.emit(len(self.selectedItems()))
        self._refresh_ranks_and_emit()
        return True

    def startDrag(self, supportedActions) -> None:
        selected = self.selectedItems()
        if len(selected) != 1:
            if len(selected) > 1:
                win = self.window()
                if hasattr(win, "show_toast"):
                    win.show_toast("ℹ Przeciąganie myszą działa dla 1 karty — zaznaczony blok przesuniesz przez ↑ / ↓ / #1")
            return
        item = selected[0]
        if item is None:
            return
        perfume: Perfume | None = item.data(PERFUME_DATA_ROLE)
        if perfume is None:
            super().startDrag(supportedActions)
            return

        rect = self.visualItemRect(item)
        logical_w = max(240, rect.width())
        logical_h = PerfumeCardDelegate.CARD_HEIGHT
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        pix = QPixmap(round(logical_w * dpr), round(logical_h * dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        try:
            painter.setOpacity(0.90)
            rank_num = int(item.data(RANK_INDEX_ROLE) or (self.row(item) + 1))
            self._delegate.paint_card(
                painter,
                QRect(0, 0, logical_w, logical_h),
                perfume,
                rank_num,
                QStyle.StateFlag.State_Selected,
                sync_thumbnail=True,
            )
        finally:
            painter.end()

        drag = QDrag(self)
        mime = self.model().mimeData(self.selectedIndexes())
        drag.setMimeData(mime if mime else QMimeData())
        drag.setPixmap(pix)
        drag.setHotSpot(QPoint(min(60, logical_w // 4), logical_h // 2))
        drag.exec(Qt.DropAction.MoveAction)

    def dropEvent(self, event) -> None:
        if event.source() is not self or not self.dragEnabled():
            event.ignore()
            return
        before_ids = self.ordered_perfume_ids()
        super().dropEvent(event)
        after_ids = self.ordered_perfume_ids()
        if after_ids != before_ids:
            self._refresh_ranks_and_emit()

    def _refresh_ranks_and_emit(self) -> None:
        ids: list[int] = []
        self._row_by_id.clear()
        for row in range(self.count()):
            item = self.item(row)
            item.setData(RANK_INDEX_ROLE, row + 1)
            p: Perfume | None = item.data(PERFUME_DATA_ROLE)
            if p is not None:
                p.rank_position = row
                if p.id is not None:
                    self._row_by_id[int(p.id)] = row
                    ids.append(p.id)
        self.viewport().update()
        self.orderChanged.emit(ids)

    def _on_context_menu(self, pos: QPoint) -> None:
        item = self.itemAt(pos)
        if item is None:
            return
        if not item.isSelected():
            self.setCurrentItem(item)
        elif self.currentItem() is not item:
            self.setCurrentItem(item, QItemSelectionModel.SelectionFlag.NoUpdate)
        p: Perfume | None = item.data(PERFUME_DATA_ROLE)
        if p is not None:
            self.contextMenuRequested.emit(p, self.viewport().mapToGlobal(pos))

    def _on_current_changed(self, current: QListWidgetItem | None, _previous) -> None:
        p = current.data(PERFUME_DATA_ROLE) if current else None
        self.perfumeSelected.emit(p)

    def _on_selection_changed(self) -> None:
        self.selectionCountChanged.emit(len(self.selectedItems()))

    def _on_double_clicked(self, item: QListWidgetItem) -> None:
        p = item.data(PERFUME_DATA_ROLE)
        if p:
            self.perfumeDoubleClicked.emit(p)
