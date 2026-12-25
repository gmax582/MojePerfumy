"""Dialog Analizatora DNA Gustu, interaktywnej Mapy Kolekcji 2D (PCA) oraz Predyktora Listy Życzeń."""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.models import LIST_TYPE_LABELS, Perfume
from src.ranking_engine import PerfumeRatingStats
from src.scent_vectors import build_accord_vector, build_note_set, cosine_similarity, jaccard_similarity
from src.taste_profile import (
    MapPoint2D,
    TastePrediction,
    analyze_taste_profile,
    compute_scent_map_2d,
    predict_taste_score,
)
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import set_plain_text_format


class _NumericSortItem(QTableWidgetItem):
    """Komórka tabeli sortowana liczbowo."""

    def __init__(self, text: str, sort_val: float) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericSortItem):
            return self._sort_val < other._sort_val
        return super().__lt__(other)


class _ScentMapCanvas(QWidget):
    """Lekkie płótno 2D QPainter rysujące punkty PCA kolekcji i nałożonych kandydatów."""

    pointClicked = Signal(object)  # MapPoint2D | None
    pointDoubleClicked = Signal(object)  # MapPoint2D

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._points: list[MapPoint2D] = []
        self._selected_key: tuple[int | None, str] | None = None
        self._search_query: str = ""
        self.setMinimumSize(540, 380)
        self.setMouseTracking(True)

    def set_points(self, pts: Sequence[MapPoint2D]) -> None:
        self._points = list(pts)
        self.update()

    def set_search_query(self, query: str) -> None:
        self._search_query = (query or "").strip().casefold()
        self.update()

    def set_selected_point(self, pt: MapPoint2D | None) -> None:
        self._selected_key = (pt.perfume.id, pt.perfume.display_title) if pt is not None else None
        self.update()

    def _to_screen(self, pt: MapPoint2D) -> QPointF:
        pad = 44.0
        w = max(10.0, self.width() - 2 * pad)
        h = max(10.0, self.height() - 2 * pad)
        return QPointF(pad + (pt.x + 1.0) * 0.5 * w, pad + (1.0 - (pt.y + 1.0) * 0.5) * h)

    def _point_color(self, pt: MapPoint2D) -> QColor:
        if pt.group == "wishlist":
            return QColor(self._palette.warning)
        if pt.group == "shop":
            return QColor(self._palette.blue)
        if pt.score is not None:
            if pt.score >= 7.8:
                return QColor(self._palette.success)
            if pt.score <= 4.5:
                return QColor(self._palette.danger)
        return QColor(self._palette.accent)

    def _matches_query(self, pt: MapPoint2D) -> bool:
        if not self._search_query:
            return True
        hay = " ".join(
            [
                pt.perfume.display_title,
                pt.perfume.brand,
                pt.perfume.perfumer,
                *(a.name for a in pt.perfume.accords[:6]),
                *pt.perfume.notes.all_notes(),
            ]
        ).casefold()
        return self._search_query in hay

    def _hit_test(self, pos: QPointF) -> MapPoint2D | None:
        hits = [
            pt
            for pt in reversed(self._points)
            if (self._to_screen(pt).x() - pos.x()) ** 2 + (self._to_screen(pt).y() - pos.y()) ** 2 <= 144.0
        ]
        if not hits:
            return None
        if self._selected_key is not None:
            for pt in hits:
                if self._selected_key == (pt.perfume.id, pt.perfume.display_title):
                    return pt
        if self._search_query:
            for pt in hits:
                if self._matches_query(pt):
                    return pt
        return hits[0]

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillRect(self.rect(), QColor(self._palette.bg))
            p.setPen(QPen(QColor(self._palette.border), 1))
            p.drawLine(0, self.height() // 2, self.width(), self.height() // 2)
            p.drawLine(self.width() // 2, 0, self.width() // 2, self.height())

            p.setFont(QFont("Segoe UI", 8))
            fm = p.fontMetrics()
            placed_rects: list[QRectF] = []
            ordered_pts = sorted(
                self._points,
                key=lambda pt: (
                    0 if self._selected_key == (pt.perfume.id, pt.perfume.display_title) else (1 if self._matches_query(pt) and self._search_query else 2),
                    0 if pt.group == "owned" else 1,
                ),
            )
            for pt in ordered_pts:
                pos = self._to_screen(pt)
                col = self._point_color(pt)
                matched = self._matches_query(pt)
                if not matched:
                    col.setAlpha(60)
                is_selected = self._selected_key == (pt.perfume.id, pt.perfume.display_title)
                radius = 7.0 if pt.group == "owned" else 8.0
                if is_selected:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(self._palette.text), 2.2))
                    p.drawEllipse(pos, radius + 4.0, radius + 4.0)
                p.setBrush(col if pt.group == "owned" else Qt.BrushStyle.NoBrush)
                p.setPen(QPen(col, 2.0))
                p.drawEllipse(pos, radius, radius)
                txt_col = QColor(self._palette.text)
                if not matched:
                    txt_col.setAlpha(70)
                p.setPen(txt_col)
                lbl = pt.perfume.display_title[:22]
                tw = float(fm.horizontalAdvance(lbl)) + 4.0
                th = float(fm.height())
                candidates = (
                    (pos.x() + 10.0, pos.y() + 4.0),
                    (pos.x() - tw - 8.0, pos.y() + 4.0),
                    (pos.x() + 10.0, pos.y() - 9.0),
                    (pos.x() - tw - 8.0, pos.y() - 9.0),
                    (pos.x() + 10.0, pos.y() + th + 4.0),
                )
                chosen: QRectF | None = None
                for cx, cy in candidates:
                    cx = max(4.0, min(cx, max(4.0, self.width() - tw - 4.0)))
                    cy = max(th + 2.0, min(cy, max(th + 2.0, self.height() - 4.0)))
                    rect = QRectF(cx, cy - th + 2.0, tw, th)
                    if not any(rect.intersects(prev) for prev in placed_rects):
                        chosen = rect
                        break
                if chosen is None and is_selected:
                    cx = max(4.0, min(pos.x() + 10.0, max(4.0, self.width() - tw - 4.0)))
                    cy = max(th + 2.0, min(pos.y() + 4.0, max(th + 2.0, self.height() - 4.0)))
                    chosen = QRectF(cx, cy - th + 2.0, tw, th)
                if chosen is not None:
                    placed_rects.append(chosen)
                    p.drawText(QPointF(chosen.left(), chosen.bottom() - 2.0), lbl)
        finally:
            p.end()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        pt = self._hit_test(event.position())
        if pt is not None:
            sc_txt = f" · ocena: {pt.score:.1f}/10" if pt.score is not None else ""
            grp_lbl = LIST_TYPE_LABELS.get(pt.group, pt.group)
            self.setToolTip(f"{pt.perfume.display_title} ({grp_lbl}){sc_txt}")
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        self.setToolTip("")
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            pt = self._hit_test(event.position())
            self.set_selected_point(pt)
            self.pointClicked.emit(pt)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            pt = self._hit_test(event.position())
            if pt is not None:
                self.set_selected_point(pt)
                self.pointDoubleClicked.emit(pt)
        super().mouseDoubleClickEvent(event)


class TasteMapDialog(QDialog):
    """Analizator prawdziwego DNA gustu, interaktywna Mapa 2D PCA i Predyktor Listy Życzeń."""

    def __init__(
        self,
        owned_perfumes: Sequence[Perfume],
        *,
        wishlist_perfumes: Sequence[Perfume] = (),
        shop_perfumes: Sequence[Perfume] = (),
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        on_add_wishlist: Callable[[Perfume], None] | None = None,
        on_send_to_cart: Callable[[set[int]], None] | None = None,
        on_compare_pair: Callable[[Perfume, Perfume], None] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        settings_key: str = "taste_map_prefs",
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🧬 DNA Gustu, Mapa Kolekcji 2D i Predyktor Oceny")
        self.resize(940, 670)
        self._owned = list(owned_perfumes)
        self._wishlist = list(wishlist_perfumes)
        self._shop = list(shop_perfumes)
        self._stats = arena_stats_by_id or {}
        self._on_jump = on_jump_perfume
        self._on_add_wishlist = on_add_wishlist
        self._on_send_to_cart = on_send_to_cart
        self._on_compare_pair = on_compare_pair
        self._get_setting_cb = get_setting_cb
        self._set_setting_cb = set_setting_cb
        self._settings_key = settings_key
        self._palette = palette
        self._selected_point: MapPoint2D | None = None
        self._preds_shown: list[TastePrediction] = []
        self._loading_prefs = False
        saved_prefs = self._load_prefs()
        init_min_samples = max(1, min(10, int(saved_prefs.get("min_samples", 2) or 2)))
        self._report = analyze_taste_profile(self._owned, arena_stats_by_id=self._stats, min_samples=init_min_samples)
        self._build_ui(init_min_samples)
        self._apply_prefs(saved_prefs)
        self._populate()

    def _load_prefs(self) -> dict[str, object]:
        if self._get_setting_cb is None:
            return {}
        raw = (self._get_setting_cb(self._settings_key, "") or "").strip()
        if not raw and self._settings_key != "taste_map_prefs":
            raw = (self._get_setting_cb("taste_map_prefs", "") or "").strip()
        try:
            data = json.loads(raw) if raw else {}
            return data if isinstance(data, dict) else {}
        except (ValueError, TypeError, AttributeError):
            return {}

    def _apply_prefs(self, data: dict[str, object]) -> None:
        self._loading_prefs = True
        try:
            if isinstance(data.get("overlay_wl"), bool):
                self._chk_overlay_wl.setChecked(data["overlay_wl"])
            if isinstance(data.get("overlay_shop"), bool):
                self._chk_overlay_shop.setChecked(data["overlay_shop"])
            if isinstance(data.get("pred_shop"), bool) and self._chk_pred_shop.isEnabled():
                self._chk_pred_shop.setChecked(data["pred_shop"])
            if isinstance(data.get("dna_kind"), str):
                idx = self._dna_kind_combo.findData(data["dna_kind"])
                if idx >= 0:
                    self._dna_kind_combo.setCurrentIndex(idx)
            if isinstance(data.get("dna_sort"), str):
                idx = self._dna_sort_combo.findData(data["dna_sort"])
                if idx >= 0:
                    self._dna_sort_combo.setCurrentIndex(idx)
            if isinstance(data.get("pred_sort"), str):
                idx = self._pred_sort_combo.findData(data["pred_sort"])
                if idx >= 0:
                    self._pred_sort_combo.setCurrentIndex(idx)
            if isinstance(data.get("dna_all"), bool) and hasattr(self, "_chk_dna_all"):
                self._chk_dna_all.setChecked(data["dna_all"])
        finally:
            self._loading_prefs = False

    def _save_prefs(self) -> None:
        if self._set_setting_cb is None or self._loading_prefs:
            return
        payload = {
            "min_samples": int(self._min_samples_spin.value()),
            "overlay_wl": self._chk_overlay_wl.isChecked(),
            "overlay_shop": self._chk_overlay_shop.isChecked(),
            "pred_shop": self._chk_pred_shop.isChecked(),
            "dna_kind": str(self._dna_kind_combo.currentData() or "all"),
            "dna_sort": str(self._dna_sort_combo.currentData() or "delta_desc"),
            "pred_sort": str(self._pred_sort_combo.currentData() or "score_desc"),
            "dna_all": self._chk_dna_all.isChecked() if hasattr(self, "_chk_dna_all") else False,
        }
        self._set_setting_cb(self._settings_key, json.dumps(payload))

    def _build_ui(self, init_min_samples: int = 2) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🧬 Twoje Prawdziwe DNA Gustu (wg ocen Areny, ocen własnych i Tierów)")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setProperty("muted", True)
        self._summary_lbl.setWordWrap(True)
        root.addWidget(self._summary_lbl)

        ctrl_row = QHBoxLayout()
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Szukaj cechy, marki, akordu lub kandydata...")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.textChanged.connect(self._on_filter_changed)
        ctrl_row.addWidget(self._search_edit, 1)

        ctrl_row.addWidget(QLabel("Min. próbek:"))
        self._min_samples_spin = QSpinBox()
        self._min_samples_spin.setRange(1, 10)
        self._min_samples_spin.setValue(init_min_samples)
        self._min_samples_spin.valueChanged.connect(self._reanalyze)
        ctrl_row.addWidget(self._min_samples_spin)
        root.addLayout(ctrl_row)

        self._tabs = QTabWidget()

        # Tab 1: DNA Gustu (Lubiane vs Nielubiane)
        t_dna = QWidget()
        dl = QVBoxLayout(t_dna)
        dna_bar = QHBoxLayout()
        dna_bar.addWidget(QLabel("Typ:"))
        self._dna_kind_combo = QComboBox()
        self._dna_kind_combo.addItem("Wszystkie", "all")
        self._dna_kind_combo.addItem("Akordy", "accord")
        self._dna_kind_combo.addItem("Nuty", "note")
        self._dna_kind_combo.addItem("Perfumiarze", "perfumer")
        self._dna_kind_combo.addItem("Marki", "brand")
        self._dna_kind_combo.currentIndexChanged.connect(self._on_dna_pref_changed)
        dna_bar.addWidget(self._dna_kind_combo)
        dna_bar.addWidget(QLabel("Sortuj:"))
        self._dna_sort_combo = QComboBox()
        self._dna_sort_combo.addItem("Wpływ (najwyższy → najniższy)", "delta_desc")
        self._dna_sort_combo.addItem("Wpływ (najniższy → najwyższy)", "delta_asc")
        self._dna_sort_combo.addItem("Średnia ocena", "avg_desc")
        self._dna_sort_combo.addItem("Liczba próbek", "count_desc")
        self._dna_sort_combo.currentIndexChanged.connect(self._on_dna_pref_changed)
        dna_bar.addWidget(self._dna_sort_combo)
        self._chk_dna_all = QCheckBox("Pokaż wszystkie cechy (>10)")
        self._chk_dna_all.toggled.connect(self._on_dna_pref_changed)
        dna_bar.addWidget(self._chk_dna_all)
        dna_bar.addStretch()
        dl.addLayout(dna_bar)

        self._dna_table = QTableWidget(0, 4)
        self._dna_table.setHorizontalHeaderLabels(["Typ", "Cecha (akord / nuta / nos / marka)", "Śr. ocena (próbka)", "Wpływ vs średnia"])
        self._dna_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._dna_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._dna_table.verticalHeader().setVisible(False)
        self._dna_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._dna_table.cellDoubleClicked.connect(self._on_dna_double_clicked)
        dl.addWidget(self._dna_table, 1)
        self._tabs.addTab(t_dna, "🧬 Wagi DNA (Lubisz vs Unikasz)")

        # Tab 2: Mapa 2D
        t_map = QWidget()
        ml = QVBoxLayout(t_map)
        opt_row = QHBoxLayout()
        self._chk_overlay_wl = QCheckBox("Pokaż Listę Życzeń (żółte okręgi)")
        self._chk_overlay_wl.setChecked(True)
        self._chk_overlay_wl.toggled.connect(self._on_map_pref_changed)
        self._chk_overlay_shop = QCheckBox("Pokaż Sklepy (niebieskie okręgi)")
        self._chk_overlay_shop.toggled.connect(self._on_map_pref_changed)
        self._btn_copy_png = QPushButton("📋 Kopiuj PNG")
        self._btn_copy_png.clicked.connect(self._on_copy_png)
        self._btn_export_png = QPushButton("📷 Eksportuj PNG...")
        self._btn_export_png.clicked.connect(self._on_export_png)
        opt_row.addWidget(self._chk_overlay_wl)
        opt_row.addWidget(self._chk_overlay_shop)
        opt_row.addStretch()
        opt_row.addWidget(self._btn_copy_png)
        opt_row.addWidget(self._btn_export_png)
        ml.addLayout(opt_row)

        self._canvas = _ScentMapCanvas(palette=self._palette)
        self._canvas.pointClicked.connect(self._on_map_point_clicked)
        self._canvas.pointDoubleClicked.connect(self._on_map_point_double_clicked)
        ml.addWidget(self._canvas, 1)

        detail_row = QHBoxLayout()
        self._map_detail_lbl = set_plain_text_format(QLabel("Kliknij punkt na mapie, aby zobaczyć szczegóły zapachu."))
        self._map_detail_lbl.setProperty("muted", True)
        self._map_detail_lbl.setWordWrap(True)
        self._btn_map_compare = QPushButton("⚖️ Porównaj z najbliższym")
        self._btn_map_compare.setEnabled(False)
        self._btn_map_compare.clicked.connect(self._on_map_compare_clicked)
        self._btn_map_wishlist = QPushButton("☆ Na Życzenia")
        self._btn_map_wishlist.setEnabled(False)
        self._btn_map_wishlist.clicked.connect(self._on_map_wishlist_clicked)
        self._btn_map_cart = QPushButton("🛒 Do Koszyka")
        self._btn_map_cart.setEnabled(False)
        self._btn_map_cart.clicked.connect(self._on_map_cart_clicked)
        self._btn_map_jump = QPushButton("👁 Pokaż zapach")
        self._btn_map_jump.setEnabled(False)
        self._btn_map_jump.clicked.connect(self._on_map_jump_clicked)
        detail_row.addWidget(self._map_detail_lbl, 1)
        detail_row.addWidget(self._btn_map_compare)
        detail_row.addWidget(self._btn_map_wishlist)
        detail_row.addWidget(self._btn_map_cart)
        detail_row.addWidget(self._btn_map_jump)
        ml.addLayout(detail_row)

        legend = QLabel("● Zielony: wysokie oceny (≥7.8)  ·  ● Czerwony: niskie (≤4.5)  ·  ○ Żółty: Lista Życzeń  ·  ○ Niebieski: Sklepy")
        legend.setProperty("muted", True)
        legend.setStyleSheet("font-size: 11px;")
        ml.addWidget(legend)
        self._tabs.addTab(t_map, "🗺️ Mapa Kolekcji 2D (PCA)")

        # Tab 3: Predyktor
        t_pred = QWidget()
        pl = QVBoxLayout(t_pred)
        pred_bar = QHBoxLayout()
        pred_bar.addWidget(QLabel("Sortuj:"))
        self._pred_sort_combo = QComboBox()
        self._pred_sort_combo.addItem("Prognoza malejąco", "score_desc")
        self._pred_sort_combo.addItem("Pokrycie cech malejąco", "cov_desc")
        self._pred_sort_combo.addItem("Nazwa A–Z", "name_asc")
        self._pred_sort_combo.currentIndexChanged.connect(self._on_pred_pref_changed)
        pred_bar.addWidget(self._pred_sort_combo)
        self._chk_pred_shop = QCheckBox("Uwzględnij też Sklepy")
        self._chk_pred_shop.setEnabled(bool(self._shop))
        self._chk_pred_shop.toggled.connect(self._on_pred_pref_changed)
        pred_bar.addWidget(self._chk_pred_shop)
        pred_bar.addStretch()
        self._btn_pred_compare = QPushButton("⚖️ Porównaj z najbliższym")
        self._btn_pred_compare.setEnabled(False)
        self._btn_pred_compare.clicked.connect(self._on_pred_compare_clicked)
        self._btn_pred_wishlist = QPushButton("☆ Na Życzenia")
        self._btn_pred_wishlist.setEnabled(False)
        self._btn_pred_wishlist.clicked.connect(self._on_pred_wishlist_clicked)
        self._btn_pred_cart = QPushButton("🛒 Do Koszyka")
        self._btn_pred_cart.setEnabled(False)
        self._btn_pred_cart.clicked.connect(self._on_pred_cart_clicked)
        self._btn_pred_jump = QPushButton("👁 Pokaż wybranego")
        self._btn_pred_jump.setEnabled(False)
        self._btn_pred_jump.clicked.connect(self._on_pred_jump_clicked)
        self._btn_export_csv = QPushButton("📄 Eksportuj CSV...")
        self._btn_export_csv.clicked.connect(self._on_export_csv)
        pred_bar.addWidget(self._btn_pred_compare)
        pred_bar.addWidget(self._btn_pred_wishlist)
        pred_bar.addWidget(self._btn_pred_cart)
        pred_bar.addWidget(self._btn_pred_jump)
        pred_bar.addWidget(self._btn_export_csv)
        pl.addLayout(pred_bar)

        self._pred_table = QTableWidget(0, 5)
        self._pred_table.setHorizontalHeaderLabels(["Kandydat (Lista Życzeń)", "Źródło", "Prognoza /10 (pokrycie)", "Z plusów", "Z minusów"])
        self._pred_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._pred_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._pred_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._pred_table.setSortingEnabled(True)
        self._pred_table.verticalHeader().setVisible(False)
        self._pred_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._pred_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._pred_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self._pred_table.cellDoubleClicked.connect(self._on_pred_double_clicked)
        self._pred_table.itemSelectionChanged.connect(self._sync_pred_jump_button)
        pl.addWidget(self._pred_table, 1)
        self._tabs.addTab(t_pred, "🔮 Predyktor „Czy mi się spodoba?”")

        root.addWidget(self._tabs, 1)
        btn_row = QHBoxLayout()
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btn_row.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _on_dna_pref_changed(self) -> None:
        self._save_prefs()
        self._refresh_dna_table()

    def _on_map_pref_changed(self) -> None:
        self._save_prefs()
        self._refresh_map()

    def _on_pred_pref_changed(self) -> None:
        self._save_prefs()
        self._refresh_pred_table()

    def _reanalyze(self) -> None:
        ms = int(self._min_samples_spin.value())
        self._save_prefs()
        self._report = analyze_taste_profile(
            self._owned,
            arena_stats_by_id=self._stats,
            min_samples=ms,
        )
        self._populate()

    def _on_dna_double_clicked(self, row: int, _col: int) -> None:
        it = self._dna_table.item(row, 1)
        if it is None:
            return
        label = it.text().strip()
        if label:
            self._search_edit.setText(label)
            self._tabs.setCurrentIndex(1)

    def _on_filter_changed(self) -> None:
        self._refresh_dna_table()
        self._refresh_pred_table()
        self._canvas.set_search_query(self._search_edit.text())

    def _populate(self) -> None:
        rep = self._report
        if rep.scored_count < 2:
            self._summary_lbl.setText("Oceń lub przypisz Tier / rozegraj rundy Areny dla co najmniej 2 perfum, aby zbudować DNA gustu.")
        else:
            self._summary_lbl.setText(
                f"Przeanalizowano {rep.scored_count} ocenionych pozycji · Średnia bazowa: {rep.baseline_score:.2f}/10 · "
                f"Min. próbek: {self._min_samples_spin.value()}."
            )
        self._refresh_dna_table()
        self._refresh_pred_table()
        self._refresh_map()

    def _refresh_dna_table(self) -> None:
        rep = self._report
        show_all = hasattr(self, "_chk_dna_all") and self._chk_dna_all.isChecked()
        if show_all and rep.all_affinities:
            rows = list(rep.all_affinities)
        else:
            rows = [
                *rep.loved_accords,
                *rep.loved_notes,
                *rep.loved_perfumers,
                *rep.loved_brands,
                *rep.disliked_accords,
                *rep.disliked_notes,
                *rep.disliked_perfumers,
                *rep.disliked_brands,
            ]
        kind_lbl = {"accord": "Akord", "note": "Nuta", "perfumer": "Perfumiarz", "brand": "Marka"}
        kind_filter = str(self._dna_kind_combo.currentData() or "all")
        if kind_filter != "all":
            rows = [aff for aff in rows if aff.kind == kind_filter]
        q = self._search_edit.text().strip().casefold()
        if q:
            rows = [
                aff
                for aff in rows
                if q in aff.label.casefold()
                or q in aff.kind.casefold()
                or q in kind_lbl.get(aff.kind, "").casefold()
            ]

        sort_mode = str(self._dna_sort_combo.currentData() or "delta_desc")
        if sort_mode == "delta_asc":
            rows.sort(key=lambda x: (x.delta_vs_baseline, -x.sample_count))
        elif sort_mode == "avg_desc":
            rows.sort(key=lambda x: (-x.avg_score, -x.sample_count))
        elif sort_mode == "count_desc":
            rows.sort(key=lambda x: (-x.sample_count, -x.delta_vs_baseline))
        else:
            rows.sort(key=lambda x: (-x.delta_vs_baseline, -x.sample_count))

        kind_lbl = {"accord": "Akord", "note": "Nuta", "perfumer": "Perfumiarz", "brand": "Marka"}
        self._dna_table.setSortingEnabled(False)
        self._dna_table.setRowCount(len(rows))
        for r, aff in enumerate(rows):
            self._dna_table.setItem(r, 0, QTableWidgetItem(kind_lbl.get(aff.kind, aff.kind)))
            self._dna_table.setItem(r, 1, QTableWidgetItem(aff.label))
            self._dna_table.setItem(r, 2, _NumericSortItem(f"{aff.avg_score:.2f}/10 (n={aff.sample_count})", float(aff.avg_score)))
            it_d = _NumericSortItem(f"{aff.delta_vs_baseline:+.2f}", float(aff.delta_vs_baseline))
            it_d.setForeground(QColor(self._palette.success if aff.delta_vs_baseline > 0 else self._palette.danger))
            self._dna_table.setItem(r, 3, it_d)
        self._dna_table.setSortingEnabled(True)

    def _refresh_pred_table(self) -> None:
        rep = self._report
        pool = list(self._wishlist)
        include_shop = hasattr(self, "_chk_pred_shop") and self._chk_pred_shop.isChecked()
        if include_shop:
            pool.extend(self._shop)
        if hasattr(self, "_pred_table"):
            self._pred_table.setHorizontalHeaderItem(
                0,
                QTableWidgetItem("Kandydat (Życzenia + Sklepy)" if include_shop else "Kandydat (Lista Życzeń)"),
            )
        preds = [predict_taste_score(p, rep) for p in pool]
        q = self._search_edit.text().strip().casefold()
        if q:
            preds = [
                pr
                for pr in preds
                if q in pr.perfume.display_title.casefold()
                or q in (pr.perfume.brand or "").casefold()
                or any(q in s.casefold() for s in pr.positive_drivers)
                or any(q in s.casefold() for s in pr.negative_drivers)
            ]
        sort_mode = str(self._pred_sort_combo.currentData() or "score_desc")
        if sort_mode == "cov_desc":
            preds.sort(key=lambda pr: (-pr.match_pct, -pr.predicted_score_10))
        elif sort_mode == "name_asc":
            preds.sort(key=lambda pr: pr.perfume.display_title.casefold())
        else:
            preds.sort(key=lambda pr: (-pr.predicted_score_10, -pr.match_pct))

        self._preds_shown = preds
        self._pred_table.setSortingEnabled(False)
        self._pred_table.setRowCount(len(preds))
        for r, pr in enumerate(preds):
            it_n = QTableWidgetItem(pr.perfume.display_title)
            it_n.setData(Qt.ItemDataRole.UserRole, pr.perfume.id)
            it_n.setData(Qt.ItemDataRole.UserRole + 1, r)
            self._pred_table.setItem(r, 0, it_n)
            src_txt = f"Sklep: {pr.perfume.shop_name}" if (pr.perfume.list_type == "shop" and pr.perfume.shop_name) else LIST_TYPE_LABELS.get(pr.perfume.list_type, pr.perfume.list_type)
            self._pred_table.setItem(r, 1, QTableWidgetItem(src_txt))
            self._pred_table.setItem(
                r,
                2,
                _NumericSortItem(f"{pr.predicted_score_10:.1f}/10 (pokr. {pr.match_pct}%)", float(pr.predicted_score_10)),
            )
            self._pred_table.setItem(r, 3, QTableWidgetItem(", ".join(pr.positive_drivers) or "—"))
            self._pred_table.setItem(r, 4, QTableWidgetItem(", ".join(pr.negative_drivers) or "—"))
        self._pred_table.setSortingEnabled(True)
        self._sync_pred_jump_button()

    def _find_nearest_owned(self, candidate: Perfume) -> Perfume | None:
        cand_acc = build_accord_vector(candidate)
        cand_notes = build_note_set(candidate)
        best_p: Perfume | None = None
        best_sim = -1.0
        for op in self._owned:
            if candidate.id is not None and op.id == candidate.id:
                continue
            sim = 0.65 * cosine_similarity(cand_acc, build_accord_vector(op)) + 0.35 * jaccard_similarity(
                cand_notes, build_note_set(op)
            )
            if sim > best_sim:
                best_sim = sim
                best_p = op
        return best_p

    def _pred_for_table_row(self, row: int) -> TastePrediction | None:
        if row < 0 or row >= self._pred_table.rowCount():
            return None
        it0 = self._pred_table.item(row, 0)
        idx = it0.data(Qt.ItemDataRole.UserRole + 1) if it0 is not None else None
        if isinstance(idx, int) and 0 <= idx < len(self._preds_shown):
            return self._preds_shown[idx]
        if 0 <= row < len(self._preds_shown):
            return self._preds_shown[row]
        return None

    def _selected_pred_perfumes(self) -> list[Perfume]:
        sm = self._pred_table.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}) if sm is not None else []
        if not rows:
            cur = self._pred_table.currentRow()
            if cur >= 0:
                rows = [cur]
        out: list[Perfume] = []
        for r in rows:
            pr = self._pred_for_table_row(r)
            if pr is not None:
                out.append(pr.perfume)
        return out

    def _sync_pred_jump_button(self) -> None:
        cur_pr = self._pred_for_table_row(self._pred_table.currentRow())
        selected_ps = self._selected_pred_perfumes()
        cur_p = cur_pr.perfume if cur_pr is not None else (selected_ps[0] if selected_ps else None)
        has_pid = cur_p is not None and cur_p.id is not None
        self._btn_pred_jump.setEnabled(self._on_jump is not None and has_pid)
        if hasattr(self, "_btn_pred_compare"):
            self._btn_pred_compare.setEnabled(
                self._on_compare_pair is not None and cur_p is not None and self._find_nearest_owned(cur_p) is not None
            )
        if hasattr(self, "_btn_pred_wishlist"):
            self._btn_pred_wishlist.setEnabled(
                self._on_add_wishlist is not None and cur_p is not None and cur_p.list_type == "shop"
            )
        if hasattr(self, "_btn_pred_cart"):
            cart_ids = {int(p.id) for p in selected_ps if p.id is not None and p.list_type in ("wishlist", "shop")}
            self._btn_pred_cart.setEnabled(self._on_send_to_cart is not None and bool(cart_ids))

    def _on_pred_compare_clicked(self) -> None:
        selected_ps = self._selected_pred_perfumes()
        if not selected_ps or self._on_compare_pair is None:
            return
        cand = selected_ps[0]
        nearest = self._find_nearest_owned(cand)
        if nearest is not None:
            self._on_compare_pair(cand, nearest)

    def _on_pred_wishlist_clicked(self) -> None:
        selected_ps = self._selected_pred_perfumes()
        if not selected_ps or self._on_add_wishlist is None:
            return
        added_ids: set[int] = getattr(self, "_added_wl_ids", set())
        shop_items = [
            cand for cand in selected_ps if cand.list_type == "shop" and (cand.id is None or int(cand.id) not in added_ids)
        ]
        if not shop_items:
            self._status_lbl.setText("ℹ Zaznaczone pozycje ze Sklepów zostały już dodane na Listę Życzeń.")
            return
        for cand in shop_items:
            self._on_add_wishlist(cand)
            if cand.id is not None:
                added_ids.add(int(cand.id))
        self._added_wl_ids = added_ids
        if len(shop_items) == 1:
            self._status_lbl.setText(f"☆ Dodano „{shop_items[0].display_title}” na Listę Życzeń.")
        else:
            self._status_lbl.setText(f"☆ Dodano {len(shop_items)} pozycji ze Sklepów na Listę Życzeń.")

    def _on_pred_cart_clicked(self) -> None:
        if self._on_send_to_cart is None:
            return
        ids = {
            int(p.id)
            for p in self._selected_pred_perfumes()
            if p.id is not None and p.list_type in ("wishlist", "shop")
        }
        if ids:
            self._on_send_to_cart(ids)
            self._status_lbl.setText(f"🛒 Wysłano {len(ids)} poz. do Koszyka.")

    def _refresh_map(self) -> None:
        overlay: list[Perfume] = []
        if self._chk_overlay_wl.isChecked():
            overlay.extend(self._wishlist)
        if self._chk_overlay_shop.isChecked():
            overlay.extend(self._shop)
        pts = compute_scent_map_2d(self._owned, overlay_perfumes=overlay, arena_stats_by_id=self._stats)
        self._canvas.set_points(pts)
        self._canvas.set_search_query(self._search_edit.text())

    def _on_map_point_clicked(self, pt: object) -> None:
        if not isinstance(pt, MapPoint2D):
            self._selected_point = None
            self._map_detail_lbl.setText("Kliknij punkt na mapie, aby zobaczyć szczegóły zapachu.")
            self._btn_map_jump.setEnabled(False)
            self._btn_map_compare.setEnabled(False)
            self._btn_map_wishlist.setEnabled(False)
            self._btn_map_cart.setEnabled(False)
            return
        self._selected_point = pt
        grp = LIST_TYPE_LABELS.get(pt.group, pt.group)
        sc = f" · ocena: {pt.score:.1f}/10" if pt.score is not None else ""
        accs = ", ".join(a.name for a in pt.perfume.accords[:4]) or "brak akordów"
        self._map_detail_lbl.setText(f"{pt.perfume.display_title} [{grp}]{sc} · Akordy: {accs}")
        self._btn_map_jump.setEnabled(self._on_jump is not None and pt.perfume.id is not None)
        self._btn_map_compare.setEnabled(
            self._on_compare_pair is not None and self._find_nearest_owned(pt.perfume) is not None
        )
        self._btn_map_wishlist.setEnabled(self._on_add_wishlist is not None and pt.perfume.list_type == "shop")
        self._btn_map_cart.setEnabled(
            self._on_send_to_cart is not None
            and pt.perfume.id is not None
            and pt.perfume.list_type in ("wishlist", "shop")
        )

    def _on_map_compare_clicked(self) -> None:
        if self._selected_point is None or self._on_compare_pair is None:
            return
        nearest = self._find_nearest_owned(self._selected_point.perfume)
        if nearest is not None:
            self._on_compare_pair(self._selected_point.perfume, nearest)

    def _on_map_wishlist_clicked(self) -> None:
        if self._selected_point is None or self._on_add_wishlist is None:
            return
        p = self._selected_point.perfume
        if p.list_type == "shop":
            self._on_add_wishlist(p)
            self._status_lbl.setText(f"☆ Dodano „{p.display_title}” na Listę Życzeń.")

    def _on_map_cart_clicked(self) -> None:
        if self._selected_point is None or self._on_send_to_cart is None:
            return
        p = self._selected_point.perfume
        if p.id is not None and p.list_type in ("wishlist", "shop"):
            self._on_send_to_cart({int(p.id)})
            self._status_lbl.setText(f"🛒 Wysłano „{p.display_title}” do Koszyka.")

    def _on_map_point_double_clicked(self, pt: object) -> None:
        if isinstance(pt, MapPoint2D) and self._on_jump is not None and pt.perfume.id is not None:
            self._on_jump(int(pt.perfume.id))
            self.accept()

    def _on_map_jump_clicked(self) -> None:
        if self._selected_point is not None and self._on_jump is not None and self._selected_point.perfume.id is not None:
            self._on_jump(int(self._selected_point.perfume.id))
            self.accept()

    def _on_pred_double_clicked(self, row: int, _col: int) -> None:
        self._jump_pred_row(row)

    def _on_pred_jump_clicked(self) -> None:
        self._jump_pred_row(self._pred_table.currentRow())

    def _jump_pred_row(self, row: int) -> None:
        if self._on_jump is None:
            return
        pr = self._pred_for_table_row(row)
        if pr is None:
            return
        pid = pr.perfume.id
        if pid is not None:
            self._on_jump(int(pid))
            self.accept()

    def _render_map_pixmap(self) -> QPixmap:
        map_pm = self._canvas.grab()
        top_h = 44
        bot_h = 34
        out = QPixmap(map_pm.width(), map_pm.height() + top_h + bot_h)
        out.fill(QColor(self._palette.bg))
        painter = QPainter(out)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QColor(self._palette.text))
            painter.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
            painter.drawText(14, 28, f"Mapa Kolekcji 2D (PCA) — DNA Gustu ({len(self._owned)} w kolekcji)")
            painter.drawPixmap(0, top_h, map_pm)
            painter.setPen(QColor(self._palette.text_muted))
            painter.setFont(QFont("Segoe UI", 9))
            painter.drawText(
                14,
                top_h + map_pm.height() + 22,
                "● Zielony: wysokie (≥7.8)  ·  ● Czerwony: niskie (≤4.5)  ·  ○ Żółty: Lista Życzeń  ·  ○ Niebieski: Sklepy",
            )
        finally:
            painter.end()
        return out

    def _on_copy_png(self) -> None:
        from PySide6.QtWidgets import QApplication  # noqa: PLC0415

        out = self._render_map_pixmap()
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setPixmap(out)
            self._status_lbl.setText("📋 Skopiowano mapę PCA jako obraz PNG do schowka.")

    def _on_export_png(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Eksportuj mapę PCA jako PNG", "mapa_gustu_pca.png", "PNG (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path = f"{path}.png"
        out = self._render_map_pixmap()
        ok = out.save(path, "PNG")
        self._status_lbl.setText(f"✓ Zapisano mapę PNG: {Path(path).name}" if ok else "⚠ Nie udało się zapisać pliku PNG.")

    def _on_export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Eksportuj predykcje jako CSV", "predyktor_gustu.csv", "CSV (*.csv)")
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path = f"{path}.csv"
        try:
            ordered_preds = [
                pr
                for r in range(self._pred_table.rowCount())
                if (pr := self._pred_for_table_row(r)) is not None
            ]
            if not ordered_preds:
                ordered_preds = list(self._preds_shown)
            with Path(path).open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(["Nazwa", "Marka", "Zrodlo", "Prognoza_10", "Pokrycie_pct", "Plusy", "Minusy"])
                for pr in ordered_preds:
                    src_txt = (
                        f"Sklep: {pr.perfume.shop_name}"
                        if (pr.perfume.list_type == "shop" and pr.perfume.shop_name)
                        else LIST_TYPE_LABELS.get(pr.perfume.list_type, pr.perfume.list_type)
                    )
                    w.writerow(
                        [
                            pr.perfume.display_title,
                            pr.perfume.brand,
                            src_txt,
                            f"{pr.predicted_score_10:.2f}",
                            str(pr.match_pct),
                            ", ".join(pr.positive_drivers),
                            ", ".join(pr.negative_drivers),
                        ]
                    )
        except OSError as exc:
            self._status_lbl.setText(f"⚠ Błąd zapisu CSV: {exc}")
            return
        self._status_lbl.setText(f"✓ Zapisano {len(ordered_preds)} wierszy CSV: {Path(path).name}")
