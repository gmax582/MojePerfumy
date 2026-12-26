"""Dialog Wirtualnej Półki / Galerii Flakonów (grupowanie po Tier/Pora roku/Marka + eksport plakatu PNG)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QImageReader, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import normalize_search_text, parse_search_query
from src.models import Perfume
from src.ui.layering_dialog import is_full_bottle_candidate
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import clear_layout_widgets, set_plain_text_format

if TYPE_CHECKING:
    from src.ranking_engine import PerfumeRatingStats

_SEASON_LABELS = {"winter": "❄ Zima", "spring": "🌸 Wiosna", "summer": "☀ Lato", "autumn": "🍂 Jesień"}


def _group_perfumes(perfumes: Sequence[Perfume], mode: str) -> list[tuple[str, list[Perfume]]]:
    buckets: dict[str, list[Perfume]] = defaultdict(list)
    for p in perfumes:
        if mode == "season":
            if p.metrics.seasons:
                top_s = max(p.metrics.seasons.items(), key=lambda kv: float(kv[1] or 0.0))[0]
                key = _SEASON_LABELS.get(top_s, top_s)
            else:
                key = "Brak danych sezonowych"
        elif mode == "brand":
            key = p.brand.strip() or "Inna marka"
        elif mode == "family":
            key = p.family.strip() or "Bez rodziny"
        elif mode == "concentration":
            key = p.concentration.strip() or "Bez koncentracji"
        elif mode == "perfumer":
            key = p.perfumer.strip() or "Nieznany perfumiarz"
        elif mode == "kind":
            key = p.item_kind.strip() or "Nieokreślona forma"
        elif mode == "tags":
            key = p.user_tags[0].strip() if (p.user_tags and p.user_tags[0].strip()) else "Bez tagów"
        elif mode == "remaining":
            if p.remaining_pct is None:
                key = "Nieśledzony poziom"
            elif int(p.remaining_pct) == 0:
                key = "🫙 Puste (0%)"
            elif int(p.remaining_pct) <= 20:
                key = "📉 Końcówki (1–20%)"
            elif int(p.remaining_pct) <= 60:
                key = "💧 W połowie (21–60%)"
            else:
                key = "🧴 Pełne (61–100%)"
        else:
            key = f"Tier {p.tier}" if p.tier else "Bez Tieru"
        buckets[key].append(p)
    order = {
        "Tier S": 0,
        "Tier A": 1,
        "Tier B": 2,
        "Tier C": 3,
        "Tier D": 4,
        "Bez Tieru": 5,
        "❄ Zima": 10,
        "🌸 Wiosna": 11,
        "☀ Lato": 12,
        "🍂 Jesień": 13,
        "Brak danych sezonowych": 14,
        "🧴 Pełne (61–100%)": 20,
        "💧 W połowie (21–60%)": 21,
        "📉 Końcówki (1–20%)": 22,
        "🫙 Puste (0%)": 23,
        "Nieśledzony poziom": 24,
    }
    return sorted(buckets.items(), key=lambda kv: (order.get(kv[0], 99), kv[0].casefold()))


def render_shelf_poster_png(
    perfumes: Sequence[Perfume],
    *,
    group_by: str = "tier",
    title: str = "🪞 Moja Wirtualna Półka — MojePerfumy",
    palette: ThemePalette = DARK_PALETTE,
) -> QImage:
    """Renderuje plakat całej wirtualnej półki w PNG (QPainter)."""
    groups = _group_perfumes(perfumes, group_by)
    cols = 6
    tile_w, tile_h = 150, 175
    pad = 24
    w = pad * 2 + cols * tile_w + (cols - 1) * 14
    total_h = 90
    for _lbl, items in groups:
        rows = max(1, (len(items) + cols - 1) // cols)
        total_h += 42 + rows * (tile_h + 12)
    img = QImage(w, max(240, total_h + 24), QImage.Format.Format_ARGB32)
    img.fill(QColor(palette.bg))
    painter = QPainter(img)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(QFont("Segoe UI", 22, QFont.Weight.Bold))
        painter.setPen(QColor(palette.accent))
        poster_title = (title or "").strip() or "🪞 Moja Wirtualna Półka — MojePerfumy"
        painter.drawText(QRect(pad, 20, w - 2 * pad, 42), Qt.AlignmentFlag.AlignLeft, poster_title)
        y = 82
        for lbl, items in groups:
            painter.setFont(QFont("Segoe UI", 14, QFont.Weight.Bold))
            painter.setPen(QColor(palette.text))
            painter.drawText(QRect(pad, y, w - 2 * pad, 28), Qt.AlignmentFlag.AlignLeft, f"{lbl} ({len(items)})")
            y += 38
            for idx, p in enumerate(items):
                r, c = divmod(idx, cols)
                x = pad + c * (tile_w + 14)
                ty = y + r * (tile_h + 12)
                painter.setBrush(QColor(palette.card_bg))
                painter.setPen(QPen(QColor(palette.border_strong), 1))
                painter.drawRoundedRect(QRect(x, ty, tile_w, tile_h), 10, 10)
                p_path = Path(p.image_local_path) if p.image_local_path else None
                if p_path is not None and p_path.is_file():
                    reader = QImageReader(str(p_path))
                    raw_sz = reader.size()
                    if raw_sz.isValid():
                        target_sz = raw_sz.scaled(QSize(tile_w - 20, 104), Qt.AspectRatioMode.KeepAspectRatio)
                        reader.setScaledSize(target_sz)
                    pm = reader.read()
                    if not pm.isNull():
                        painter.drawImage(x + (tile_w - pm.width()) // 2, ty + 8, pm)
                else:
                    painter.setFont(QFont("Segoe UI", 28))
                    painter.setPen(QColor(palette.text_muted))
                    painter.drawText(QRect(x + 10, ty + 14, tile_w - 20, 88), Qt.AlignmentFlag.AlignCenter, "🧴")
                if p.tier:
                    painter.setBrush(QColor(palette.accent))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawRoundedRect(QRect(x + tile_w - 30, ty + 6, 22, 18), 5, 5)
                    painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
                    painter.setPen(QColor(palette.accent_text))
                    painter.drawText(QRect(x + tile_w - 30, ty + 6, 22, 18), Qt.AlignmentFlag.AlignCenter, p.tier)
                painter.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
                painter.setPen(QColor(palette.text))
                elided = painter.fontMetrics().elidedText(p.display_title, Qt.TextElideMode.ElideRight, tile_w - 14)
                painter.drawText(QRect(x + 7, ty + 116, tile_w - 14, 24), Qt.AlignmentFlag.AlignCenter, elided)
                if p.remaining_pct is not None:
                    pct = max(0, min(100, int(p.remaining_pct)))
                    bar_col = palette.danger if pct == 0 else (palette.warning if pct <= 20 else palette.accent)
                    painter.fillRect(QRect(x + 12, ty + 146, tile_w - 24, 6), QColor(palette.border))
                    painter.fillRect(QRect(x + 12, ty + 146, int((tile_w - 24) * pct / 100.0), 6), QColor(bar_col))
                    painter.setFont(QFont("Segoe UI", 8))
                    painter.setPen(QColor(palette.text_muted))
                    painter.drawText(QRect(x + 12, ty + 153, tile_w - 24, 16), Qt.AlignmentFlag.AlignCenter, f"{pct}%")
            rows = max(1, (len(items) + cols - 1) // cols)
            y += rows * (tile_h + 12) + 8
    finally:
        painter.end()
    return img


class ShelfGalleryDialog(QDialog):
    """Kafelkowa galeria / wirtualna półka flakonów z paskiem cieczy i kolorami akordów."""

    def __init__(
        self,
        owned_perfumes: Sequence[Perfume],
        *,
        arena_stats_by_id: Mapping[int, PerfumeRatingStats] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        on_wear_today: Callable[[Perfume], None] | None = None,
        on_set_remaining_pct: Callable[[Perfume, int | None], None] | None = None,
        on_set_tier: Callable[[Perfume, str], None] | None = None,
        on_send_to_arena: Callable[[Perfume], None] | None = None,
        on_open_decant_studio: Callable[[Perfume], None] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        profile_id: int | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🪞 Wirtualna Półka / Galeria Flakonów")
        self.resize(940, 640)
        self._owned = list(owned_perfumes)
        self._arena_stats = arena_stats_by_id or {}
        self._on_jump = on_jump_perfume
        self._on_wear_today = on_wear_today
        self._on_set_remaining_pct = on_set_remaining_pct
        self._on_set_tier = on_set_tier
        self._on_send_to_arena = on_send_to_arena
        self._on_open_decant_studio = on_open_decant_studio
        self._get_setting_cb = get_setting_cb
        self._set_setting_cb = set_setting_cb
        self._profile_id = profile_id
        self._palette = palette
        self._last_cols = 0
        self._loading_prefs = False
        self._pixmap_cache: dict[tuple[str, int, int], QPixmap] = {}
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._render_shelves)
        self._build_ui()
        self._load_prefs()
        self._render_shelves()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        hdr = QLabel("🪞 Wirtualna Półka / Galeria Flakonów")
        hdr.setProperty("sectionTitle", True)
        self._group_combo = QComboBox()
        self._group_combo.addItem("Grupuj: Tier S–D", "tier")
        self._group_combo.addItem("Grupuj: Pora roku", "season")
        self._group_combo.addItem("Grupuj: Marka", "brand")
        self._group_combo.addItem("Grupuj: Rodzina", "family")
        self._group_combo.addItem("Grupuj: Koncentracja", "concentration")
        self._group_combo.addItem("Grupuj: Perfumiarz", "perfumer")
        self._group_combo.addItem("Grupuj: Forma", "kind")
        self._group_combo.addItem("Grupuj: Własne tagi", "tags")
        self._group_combo.addItem("Grupuj: Stan zużycia", "remaining")
        self._group_combo.currentIndexChanged.connect(self._render_shelves)
        self._zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self._zoom_slider.setRange(110, 190)
        self._zoom_slider.setValue(140)
        self._zoom_slider.setFixedWidth(120)
        self._zoom_slider.valueChanged.connect(self._render_shelves)
        btn_copy_png = QPushButton("📋 Kopiuj plakat PNG")
        btn_copy_png.setToolTip("Kopiuje wyrenderowany plakat widocznej półki bezpośrednio do schowka")
        btn_copy_png.clicked.connect(self._on_copy_poster)
        btn_png = QPushButton("🖼️ Eksportuj plakat PNG...")
        btn_png.setProperty("variant", "primary")
        btn_png.clicked.connect(self._on_export_poster)
        top.addWidget(hdr, 1)
        top.addWidget(self._group_combo)
        top.addWidget(QLabel("Rozmiar:"))
        top.addWidget(self._zoom_slider)
        top.addWidget(btn_copy_png)
        top.addWidget(btn_png)
        root.addLayout(top)

        flt = QHBoxLayout()
        self._search_edit = QLineEdit()
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setPlaceholderText("🔎 Szukaj flakonu po nazwie lub marce...")
        self._search_edit.textChanged.connect(self._search_timer.start)
        self._chk_hide_empty = QCheckBox("Ukryj puste (0%)")
        self._chk_hide_empty.toggled.connect(self._render_shelves)
        self._chk_full_only = QCheckBox("Tylko pełne flakony")
        self._chk_full_only.toggled.connect(self._render_shelves)
        self._sort_combo = QComboBox()
        self._sort_combo.addItem("Sortuj: domyślnie", "")
        self._sort_combo.addItem("Nazwa A→Z", "alpha")
        self._sort_combo.addItem("Ocena malejąco", "rating_desc")
        self._sort_combo.addItem("Punkty Areny BT malejąco", "arena")
        self._sort_combo.addItem("Poziom płynu rosnąco", "rem_asc")
        self._sort_combo.currentIndexChanged.connect(self._render_shelves)
        flt.addWidget(self._search_edit, 1)
        flt.addWidget(self._chk_hide_empty)
        flt.addWidget(self._chk_full_only)
        flt.addWidget(self._sort_combo)
        self._poster_title_edit = QLineEdit()
        self._poster_title_edit.setPlaceholderText("Tytuł plakatu PNG (opcjonalny)...")
        self._poster_title_edit.setMaximumWidth(230)
        self._poster_title_edit.editingFinished.connect(self._save_prefs)
        flt.addWidget(self._poster_title_edit)
        root.addLayout(flt)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        holder = QWidget()
        self._shelves_layout = QVBoxLayout(holder)
        self._shelves_layout.setSpacing(14)
        self._scroll.setWidget(holder)
        root.addWidget(self._scroll, 1)

        btns = QHBoxLayout()
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _compute_cols(self, tile_w: int) -> int:
        avail = self._scroll.viewport().width() if hasattr(self, "_scroll") else self.width() - 56
        return max(2, max(avail - 24, 300) // (tile_w + 14))

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if hasattr(self, "_zoom_slider"):
            cols = self._compute_cols(self._zoom_slider.value())
            if cols != self._last_cols:
                self._render_shelves()

    def _filtered_items(self) -> list[Perfume]:
        inc, exc = parse_search_query(self._search_edit.text()) if hasattr(self, "_search_edit") else ([], [])
        hide_empty = hasattr(self, "_chk_hide_empty") and self._chk_hide_empty.isChecked()
        full_only = hasattr(self, "_chk_full_only") and self._chk_full_only.isChecked()
        out: list[Perfume] = []
        for p in self._owned:
            if hide_empty and p.remaining_pct is not None and p.remaining_pct == 0:
                continue
            if full_only and not is_full_bottle_candidate(p):
                continue
            if inc or exc:
                hay = normalize_search_text(f"{p.display_title} {p.brand}")
                if any(t not in hay for t in inc) or any(t in hay for t in exc):
                    continue
            out.append(p)
        sort_key = str(self._sort_combo.currentData() or "") if hasattr(self, "_sort_combo") else ""
        if sort_key == "alpha":
            out.sort(key=lambda p: normalize_search_text(p.display_title))
        elif sort_key == "rating_desc":
            out.sort(key=lambda p: -(float(p.user_rating or 0.0)))
        elif sort_key == "arena":
            stats_map = self._arena_stats

            def _arena_key(p: Perfume) -> tuple[bool, int, float, int]:
                st = stats_map.get(int(p.id)) if p.id is not None else None
                if st is not None and st.sessions_count > 0:
                    return (False, -int(st.display_score), -float(st.conservative_rating), p.rank_position)
                return (True, 0, 0.0, p.rank_position)

            out.sort(key=_arena_key)
        elif sort_key == "rem_asc":
            out.sort(key=lambda p: (p.remaining_pct is None, int(p.remaining_pct or 100)))
        return out

    def _prefs_key(self) -> str:
        from src.ui.saved_views import profile_pref_key  # noqa: PLC0415

        return profile_pref_key("shelf_gallery_prefs", self._profile_id)

    def _load_prefs(self) -> None:
        import json  # noqa: PLC0415

        from src.ui.saved_views import read_profile_pref  # noqa: PLC0415

        if self._get_setting_cb is None:
            return
        raw = read_profile_pref(self._get_setting_cb, "shelf_gallery_prefs", self._profile_id, "")
        if not raw:
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        self._loading_prefs = True
        try:
            if isinstance(data.get("group"), str) and (gi := self._group_combo.findData(data["group"])) >= 0:
                self._group_combo.setCurrentIndex(gi)
            if isinstance(data.get("zoom"), int):
                self._zoom_slider.setValue(max(110, min(190, data["zoom"])))
            if isinstance(data.get("hide_empty"), bool):
                self._chk_hide_empty.setChecked(data["hide_empty"])
            if isinstance(data.get("full_only"), bool):
                self._chk_full_only.setChecked(data["full_only"])
            if isinstance(data.get("sort"), str) and (si := self._sort_combo.findData(data["sort"])) >= 0:
                self._sort_combo.setCurrentIndex(si)
            if isinstance(data.get("title"), str) and hasattr(self, "_poster_title_edit"):
                self._poster_title_edit.setText(data["title"])
        finally:
            self._loading_prefs = False

    def _save_prefs(self) -> None:
        import json  # noqa: PLC0415

        if self._loading_prefs or self._set_setting_cb is None:
            return
        self._set_setting_cb(
            self._prefs_key(),
            json.dumps(
                {
                    "group": str(self._group_combo.currentData() or "tier"),
                    "zoom": int(self._zoom_slider.value()),
                    "hide_empty": self._chk_hide_empty.isChecked(),
                    "full_only": self._chk_full_only.isChecked(),
                    "sort": str(self._sort_combo.currentData() or ""),
                    "title": self._poster_title_edit.text().strip() if hasattr(self, "_poster_title_edit") else "",
                }
            ),
        )

    def _render_shelves(self) -> None:
        self._save_prefs()
        clear_layout_widgets(self._shelves_layout)
        mode = str(self._group_combo.currentData() or "tier")
        tile_w = self._zoom_slider.value()
        cols = self._compute_cols(tile_w)
        self._last_cols = cols
        filtered = self._filtered_items()
        if not filtered:
            empty = QLabel("Brak flakonów pasujących do filtra.")
            empty.setProperty("muted", True)
            self._shelves_layout.addWidget(empty)
            self._shelves_layout.addStretch()
            return
        for grp_name, items in _group_perfumes(filtered, mode):
            g_hdr = QLabel(f"{grp_name} ({len(items)})")
            g_hdr.setStyleSheet("font-size: 13.5px; font-weight: 700;")
            self._shelves_layout.addWidget(g_hdr)
            grid = QGridLayout()
            grid.setSpacing(10)
            for idx, p in enumerate(items):
                card = QFrame()
                card.setProperty("card", "subtle")
                card.setFixedWidth(tile_w)
                card.setCursor(Qt.CursorShape.PointingHandCursor)
                card.setToolTip(f"{p.display_title}\n2× klik = Pokaż · PPM = szybkie akcje")
                if p.id is not None and self._on_jump is not None:
                    card.mouseDoubleClickEvent = lambda _ev, pid=int(p.id): self._jump(pid)  # type: ignore[method-assign]
                card.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                card.customContextMenuRequested.connect(
                    lambda pos, w=card, perf=p: self._show_tile_menu(w, pos, perf)
                )
                cl = QVBoxLayout(card)
                cl.setContentsMargins(8, 8, 8, 8)
                cl.setSpacing(4)
                img_lbl = QLabel()
                img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                img_lbl.setFixedHeight(92)
                if p.image_local_path and Path(p.image_local_path).exists():
                    c_key = (p.image_local_path, tile_w - 20, 88)
                    scaled_pm = self._pixmap_cache.get(c_key)
                    if scaled_pm is None:
                        pm = QPixmap(p.image_local_path)
                        if not pm.isNull():
                            scaled_pm = pm.scaled(
                                tile_w - 20,
                                88,
                                Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation,
                            )
                            self._pixmap_cache[c_key] = scaled_pm
                    if scaled_pm is not None and not scaled_pm.isNull():
                        img_lbl.setPixmap(scaled_pm)
                else:
                    img_lbl.setText("🧴")
                cl.addWidget(img_lbl)
                name_lbl = set_plain_text_format(QLabel(p.display_title))
                name_lbl.setWordWrap(True)
                name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                name_lbl.setStyleSheet("font-size: 10.5px; font-weight: 600; background: transparent;")
                cl.addWidget(name_lbl)
                if p.remaining_pct is not None:
                    pct = max(0, min(100, int(p.remaining_pct)))
                    bar_bg = QFrame()
                    bar_bg.setFixedHeight(6)
                    bar_bg.setStyleSheet(f"background-color: {self._palette.border}; border-radius: 3px;")
                    bar_row = QHBoxLayout(bar_bg)
                    bar_row.setContentsMargins(0, 0, 0, 0)
                    bar_row.setSpacing(0)
                    fill_col = (
                        self._palette.danger
                        if pct == 0
                        else (self._palette.warning if pct <= 20 else self._palette.accent)
                    )
                    bar_fill = QFrame()
                    bar_fill.setFixedHeight(6)
                    bar_fill.setStyleSheet(f"background-color: {fill_col}; border-radius: 3px;")
                    bar_row.addWidget(bar_fill, pct)
                    if pct < 100:
                        bar_row.addStretch(100 - pct)
                    cl.addWidget(bar_bg)
                    rem_lbl = QLabel(f"{pct}% płynu")
                    rem_lbl.setProperty("muted", True)
                    rem_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    rem_lbl.setStyleSheet("font-size: 9.5px; background: transparent;")
                    cl.addWidget(rem_lbl)
                if p.id is not None and self._on_jump is not None:
                    btn = QPushButton("Pokaż")
                    btn.setStyleSheet("font-size: 10px; padding: 2px 6px;")
                    btn.clicked.connect(lambda _=False, pid=int(p.id): self._jump(pid))
                    cl.addWidget(btn)
                r, c = divmod(idx, cols)
                grid.addWidget(card, r, c)
            wrap = QWidget()
            wrap.setLayout(grid)
            self._shelves_layout.addWidget(wrap)
        self._shelves_layout.addStretch()

    def _current_poster_title(self) -> str:
        raw = self._poster_title_edit.text().strip() if hasattr(self, "_poster_title_edit") else ""
        return raw or "🪞 Moja Wirtualna Półka — MojePerfumy"

    def _show_tile_menu(self, anchor: QWidget, pos, perfume: Perfume) -> None:
        from PySide6.QtWidgets import QInputDialog  # noqa: PLC0415

        from src.models import REMAINING_PCT_PRESETS, VALID_TIERS  # noqa: PLC0415

        menu = QMenu(anchor)
        if perfume.id is not None and self._on_jump is not None:
            menu.addAction("👁 Pokaż w Kolekcji", lambda: self._jump(int(perfume.id)))
        if self._on_wear_today is not None:
            menu.addAction("🧴 Zaloguj noszenie dziś", lambda: self._on_wear_today(perfume))
        if self._on_set_remaining_pct is not None:
            rem_m = menu.addMenu("💧 Ustaw poziom płynu %")
            for pct_val, pct_lbl in REMAINING_PCT_PRESETS:
                rem_m.addAction(
                    f"{'✓ ' if perfume.remaining_pct == pct_val else ''}{pct_lbl}",
                    lambda _=False, v=pct_val: self._on_tile_remaining_changed(perfume, v),
                )

            def _prompt_pct() -> None:
                cur_v = int(perfume.remaining_pct) if perfume.remaining_pct is not None else 50
                val, ok = QInputDialog.getInt(self, "Poziom płynu", "Pozostało (%):", cur_v, 0, 100, 1)
                if ok:
                    self._on_tile_remaining_changed(perfume, val)

            rem_m.addSeparator()
            rem_m.addAction("Własny %...", _prompt_pct)
        if self._on_set_tier is not None:
            tier_m = menu.addMenu("🏅 Ustaw Tier")
            for t_val in VALID_TIERS:
                tier_m.addAction(
                    f"{'✓ ' if perfume.tier == t_val else ''}Tier {t_val}",
                    lambda _=False, t=t_val: self._on_tile_tier_changed(perfume, t),
                )
            tier_m.addSeparator()
            tier_m.addAction("✕ Wyczyść tier", lambda: self._on_tile_tier_changed(perfume, ""))
        if self._on_send_to_arena is not None:
            menu.addAction("⚔️ Wyślij do Areny", lambda: (self._on_send_to_arena(perfume), self.accept()))
        if self._on_open_decant_studio is not None:
            menu.addAction("🧪 Wystaw w Straganie", lambda: (self._on_open_decant_studio(perfume), self.accept()))
        if not menu.isEmpty():
            menu.exec(anchor.mapToGlobal(pos))

    def _on_tile_remaining_changed(self, perfume: Perfume, pct: int | None) -> None:
        if self._on_set_remaining_pct is not None:
            self._on_set_remaining_pct(perfume, pct)
            perfume.remaining_pct = pct
            self._render_shelves()

    def _on_tile_tier_changed(self, perfume: Perfume, tier: str) -> None:
        if self._on_set_tier is not None:
            self._on_set_tier(perfume, tier)
            perfume.tier = tier
            self._render_shelves()

    def _jump(self, pid: int) -> None:
        if self._on_jump is not None:
            self._on_jump(pid)
            self.accept()

    def _on_copy_poster(self) -> None:
        mode = str(self._group_combo.currentData() or "tier")
        items = self._filtered_items()
        if not items:
            if hasattr(self, "_status_lbl"):
                self._status_lbl.setText("⚠ Brak flakonów do skopiowania.")
            return
        img = render_shelf_poster_png(items, group_by=mode, title=self._current_poster_title(), palette=self._palette)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setImage(img)
            if hasattr(self, "_status_lbl"):
                self._status_lbl.setText(f"📋 Skopiowano plakat PNG do schowka ({len(items)} poz.).")

    def _on_export_poster(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz plakat półki PNG", "moja_polka.png", "PNG (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path = f"{path}.png"
        mode = str(self._group_combo.currentData() or "tier")
        items = self._filtered_items()
        img = render_shelf_poster_png(items, group_by=mode, title=self._current_poster_title(), palette=self._palette)
        ok = img.save(path, "PNG")
        if hasattr(self, "_status_lbl"):
            self._status_lbl.setText(
                f"✓ Zapisano plakat PNG: {Path(path).name} ({len(items)} poz.)" if ok else "⚠ Nie udało się zapisać pliku PNG."
            )
