"""Dialog Atlasu Nut, Materiałów i Perfumiarzy (dossier, współwystępowanie i graf gwiazdowy QPainter)."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.models import LIST_TYPE_LABELS, Perfume
from src.ranking_engine import PerfumeRatingStats
from src.scent_atlas import AtlasTermDossier, ScentAtlasIndex
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import set_plain_text_format


class _StarGraphCanvas(QWidget):
    companionClicked = Signal(str, str)

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._dossier: AtlasTermDossier | None = None
        self._node_hits: list[tuple[QPointF, str, str]] = []
        self.setMinimumHeight(210)
        self.setMouseTracking(True)

    def set_dossier(self, dossier: AtlasTermDossier | None) -> None:
        self._dossier = dossier
        self._node_hits = []
        self.update()

    def _hit_test(self, pos: QPointF) -> tuple[str, str] | None:
        for center, lbl, kind in self._node_hits:
            if (center.x() - pos.x()) ** 2 + (center.y() - pos.y()) ** 2 <= 225.0:
                return lbl, kind
        return None

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        hit = self._hit_test(event.position())
        if hit:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(f"Kliknij, aby przejść do „{hit[0]}”")
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.setToolTip("")
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_test(event.position())
            if hit:
                self.companionClicked.emit(hit[0], hit[1])
                return
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillRect(self.rect(), QColor(self._palette.bg))
            self._node_hits = []
            if self._dossier is None:
                return
            cx, cy = self.width() / 2.0, self.height() / 2.0
            rx = max(72.0, min(self.width() * 0.34, self.width() / 2.0 - 95.0))
            ry = max(56.0, min(self.height() * 0.34, self.height() / 2.0 - 26.0))
            refs = self._dossier.companion_refs[:8] if self._dossier.companion_refs else [("", lbl, cnt) for lbl, cnt in self._dossier.companions[:8]]
            small_font = QFont("Segoe UI", 9)
            fm_small = QFontMetrics(small_font)
            for i, (ckind, lbl, cnt) in enumerate(refs):
                ang = (2.0 * math.pi * i) / max(1, len(refs))
                tx, ty = cx + math.cos(ang) * rx, cy + math.sin(ang) * ry
                p.setPen(QPen(QColor(self._palette.border_strong), 1.5))
                p.drawLine(QPointF(cx, cy), QPointF(tx, ty))
                p.setBrush(QColor(self._palette.card_bg))
                p.setPen(QPen(QColor(self._palette.accent), 1.2))
                p.drawEllipse(QPointF(tx, ty), 5.5, 5.5)
                self._node_hits.append((QPointF(tx, ty), lbl, ckind))
                p.setFont(small_font)
                p.setPen(QColor(self._palette.text))
                txt = f"{lbl} ({cnt})"
                tw = fm_small.horizontalAdvance(txt)
                if math.cos(ang) < -0.25:
                    lx = max(6.0, tx - tw - 9.0)
                elif math.cos(ang) > 0.25:
                    lx = min(self.width() - tw - 6.0, tx + 9.0)
                else:
                    lx = max(6.0, min(self.width() - tw - 6.0, tx - tw / 2.0))
                if math.sin(ang) > 0.7:
                    ly = min(self.height() - 6.0, ty + 18.0)
                elif math.sin(ang) < -0.7:
                    ly = max(14.0, ty - 10.0)
                else:
                    ly = max(14.0, min(self.height() - 6.0, ty + 4.0))
                p.drawText(QPointF(lx, ly), txt)
            p.setBrush(QColor(self._palette.accent))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), 10, 10)
            center_font = QFont("Segoe UI", 10, QFont.Weight.Bold)
            fm_center = QFontMetrics(center_font)
            cw = fm_center.horizontalAdvance(self._dossier.label)
            p.setFont(center_font)
            p.setPen(QColor(self._palette.accent))
            clx = max(8.0, min(self.width() - cw - 8.0, cx - cw / 2.0))
            cly = max(16.0, cy - 16.0)
            p.drawText(QPointF(clx, cly), self._dossier.label)
        finally:
            p.end()


class ScentAtlasDialog(QDialog):
    """Przekrojowy słownik i graf współwystępowania nut, materiałów i perfumiarzy."""

    def __init__(
        self,
        perfumes: Sequence[Perfume],
        *,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        on_filter_collection: Callable[[str], None] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🧭 Atlas Nut, Materiałów i Perfumiarzy")
        self.resize(860, 580)
        self._index = ScentAtlasIndex(perfumes, arena_stats_by_id=arena_stats_by_id)
        self._on_jump = on_jump_perfume
        self._on_filter_collection = on_filter_collection
        self._current_dossier: object | None = None
        self._palette = palette
        self._term_limit: int | None = 80
        self._nav_history: list[tuple[str, str, int | None, str, str]] = []
        self._in_history_nav = False
        self._build_ui()
        self._refresh_terms()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        self._btn_back = QPushButton("← Wróć")
        self._btn_back.setEnabled(False)
        self._btn_back.setToolTip("Wróć do poprzedniego pojęcia w Atlasie (Alt+←)")
        self._btn_back.clicked.connect(self._on_back_clicked)
        from PySide6.QtGui import QKeySequence, QShortcut  # noqa: PLC0415

        QShortcut(QKeySequence("Alt+Left"), self, activated=self._on_back_clicked)
        self._kind_combo = QComboBox()
        self._kind_combo.addItem("Wszystkie pojęcia", "")
        self._kind_combo.addItem("Nuty", "note")
        self._kind_combo.addItem("Materiały", "material")
        self._kind_combo.addItem("Słowa charakteru", "character")
        self._kind_combo.addItem("Perfumiarze", "perfumer")
        self._kind_combo.currentIndexChanged.connect(self._on_filter_changed)
        self._search_edit = QLineEdit()
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setPlaceholderText("🔎 Szukaj nuty, materiału lub perfumiarza...")
        self._search_edit.textChanged.connect(self._on_filter_changed)
        top.addWidget(self._btn_back)
        top.addWidget(self._kind_combo)
        top.addWidget(self._search_edit, 1)
        root.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        left_w = QWidget()
        ll = QVBoxLayout(left_w)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(6)
        self._terms_list = QListWidget()
        self._terms_list.currentItemChanged.connect(self._on_term_selected)
        ll.addWidget(self._terms_list, 1)
        self._btn_show_all = QPushButton("Pokaż wszystkie pojęcia")
        self._btn_show_all.clicked.connect(self._on_show_all_terms)
        self._btn_show_all.hide()
        ll.addWidget(self._btn_show_all)
        split.addWidget(left_w)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        self._dossier_lbl = set_plain_text_format(QLabel("Wybierz pojęcie z listy po lewej."))
        self._dossier_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        self._dossier_lbl.setWordWrap(True)
        rl.addWidget(self._dossier_lbl)
        self._graph = _StarGraphCanvas(palette=self._palette)
        self._graph.companionClicked.connect(self._on_companion_clicked)
        rl.addWidget(self._graph)
        self._perfumes_list = QListWidget()
        self._perfumes_list.itemActivated.connect(lambda _it: self._on_jump_selected())
        self._perfumes_list.itemDoubleClicked.connect(lambda _it: self._on_jump_selected())
        self._perfumes_list.itemSelectionChanged.connect(self._sync_jump_btn)
        rl.addWidget(self._perfumes_list, 1)
        split.addWidget(right)
        split.setSizes([280, 560])
        root.addWidget(split, 1)

        btns = QHBoxLayout()
        self._btn_jump = QPushButton("👁 Pokaż zapach")
        self._btn_jump.setEnabled(False)
        self._btn_jump.clicked.connect(self._on_jump_selected)
        self._btn_filter_coll = QPushButton("🔎 Filtruj Kolekcję")
        self._btn_filter_coll.setEnabled(False)
        self._btn_filter_coll.setToolTip("Przechodzi do Mojej Kolekcji i filtruje listę po wybranym pojęciu")
        self._btn_filter_coll.clicked.connect(self._on_filter_collection_clicked)
        self._btn_copy_md = QPushButton("📋 Kopiuj dossier (MD)")
        self._btn_copy_md.setEnabled(False)
        self._btn_copy_md.clicked.connect(self._on_copy_dossier_md)
        btns.addWidget(self._btn_jump)
        btns.addWidget(self._btn_filter_coll)
        btns.addWidget(self._btn_copy_md)
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _on_filter_changed(self) -> None:
        self._term_limit = 80
        self._refresh_terms()

    def _on_show_all_terms(self) -> None:
        self._term_limit = None
        self._refresh_terms()

    def _on_back_clicked(self) -> None:
        if not self._nav_history:
            return
        prev_kind, prev_q, prev_limit, sel_kind, sel_label = self._nav_history.pop()
        self._in_history_nav = True
        try:
            k_idx = self._kind_combo.findData(prev_kind)
            self._kind_combo.blockSignals(True)
            self._kind_combo.setCurrentIndex(k_idx if k_idx >= 0 else 0)
            self._kind_combo.blockSignals(False)
            self._term_limit = prev_limit
            self._search_edit.blockSignals(True)
            self._search_edit.setText(prev_q)
            self._search_edit.blockSignals(False)
            self._refresh_terms()
            if sel_label:
                sel_cf = sel_label.casefold()
                for row in range(self._terms_list.count()):
                    it = self._terms_list.item(row)
                    data = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
                    if isinstance(data, tuple) and str(data[1]).casefold() == sel_cf and (not sel_kind or data[0] == sel_kind):
                        self._terms_list.setCurrentRow(row)
                        break
        finally:
            self._in_history_nav = False
        self._btn_back.setEnabled(bool(self._nav_history))

    def _on_companion_clicked(self, label: str, kind: str = "") -> None:
        if not self._in_history_nav:
            cur_it = self._terms_list.currentItem()
            cur_data = cur_it.data(Qt.ItemDataRole.UserRole) if cur_it is not None else None
            sel_kind = str(cur_data[0]) if isinstance(cur_data, tuple) else ""
            sel_lbl = str(cur_data[1]) if isinstance(cur_data, tuple) else ""
            self._nav_history.append(
                (str(self._kind_combo.currentData() or ""), self._search_edit.text(), self._term_limit, sel_kind, sel_lbl)
            )
            self._nav_history = self._nav_history[-25:]
            self._btn_back.setEnabled(True)
        k_idx = self._kind_combo.findData(kind) if kind else 0
        self._kind_combo.blockSignals(True)
        self._kind_combo.setCurrentIndex(k_idx if k_idx >= 0 else 0)
        self._kind_combo.blockSignals(False)
        self._term_limit = None
        self._search_edit.blockSignals(True)
        self._search_edit.setText(label)
        self._search_edit.blockSignals(False)
        self._refresh_terms()
        target_cf = label.casefold()
        for row in range(self._terms_list.count()):
            it = self._terms_list.item(row)
            data = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(data, tuple) and str(data[1]).casefold() == target_cf and (not kind or data[0] == kind):
                self._terms_list.setCurrentRow(row)
                break

    def _refresh_terms(self) -> None:
        self._terms_list.clear()
        kind_f = str(self._kind_combo.currentData() or "")
        q = self._search_edit.text()
        total = self._index.count_terms(kind=kind_f, query=q)
        rows = self._index.list_terms(kind=kind_f, query=q, limit=self._term_limit)
        for kind, lbl, cnt in rows:
            it = QListWidgetItem(f"{lbl} ({cnt})")
            it.setData(Qt.ItemDataRole.UserRole, (kind, lbl))
            self._terms_list.addItem(it)
        if total > len(rows):
            self._btn_show_all.setText(f"Pokaż wszystkie ({total})")
            self._btn_show_all.show()
        else:
            self._btn_show_all.hide()
        if self._terms_list.count() > 0:
            self._terms_list.setCurrentRow(0)
        else:
            self._dossier_lbl.setText("Brak dopasowań.")
            self._graph.set_dossier(None)
            self._perfumes_list.clear()
            self._sync_jump_btn()

    def _on_term_selected(self, item: QListWidgetItem | None) -> None:
        if item is None:
            self._current_dossier = None
            if hasattr(self, "_btn_filter_coll"):
                self._btn_filter_coll.setEnabled(False)
            if hasattr(self, "_btn_copy_md"):
                self._btn_copy_md.setEnabled(False)
            self._dossier_lbl.setText("Wybierz pojęcie z listy po lewej.")
            self._graph.set_dossier(None)
            self._perfumes_list.clear()
            self._sync_jump_btn()
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple):
            return
        dossier = self._index.get_dossier(data[0], data[1])
        self._current_dossier = dossier
        if dossier is None:
            if hasattr(self, "_btn_filter_coll"):
                self._btn_filter_coll.setEnabled(False)
            if hasattr(self, "_btn_copy_md"):
                self._btn_copy_md.setEnabled(False)
            return
        if hasattr(self, "_btn_filter_coll"):
            self._btn_filter_coll.setEnabled(self._on_filter_collection is not None)
        if hasattr(self, "_btn_copy_md"):
            self._btn_copy_md.setEnabled(True)
        from src.text_utils import pl_plural  # noqa: PLC0415

        sc_txt = f" · śr. ocena: {dossier.avg_score:.2f}/10" if dossier.avg_score is not None else ""
        cnt = len(dossier.perfumes)
        self._dossier_lbl.setText(f"{dossier.label} — {cnt} {pl_plural(cnt, 'zapach', 'zapachy', 'zapachów')}{sc_txt}")
        self._graph.set_dossier(dossier)
        self._perfumes_list.clear()
        for p in dossier.perfumes:
            scope = LIST_TYPE_LABELS.get(p.list_type, p.list_type)
            it = QListWidgetItem(f"{p.display_title} [{scope}]" + (f" · Tier {p.tier}" if p.tier else ""))
            it.setData(Qt.ItemDataRole.UserRole, p.id)
            self._perfumes_list.addItem(it)
        self._sync_jump_btn()

    def _sync_jump_btn(self) -> None:
        it = self._perfumes_list.currentItem()
        pid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        self._btn_jump.setEnabled(self._on_jump is not None and isinstance(pid, int))

    def _on_filter_collection_clicked(self) -> None:
        if self._current_dossier is None or self._on_filter_collection is None:
            return
        lbl = str(getattr(self._current_dossier, "label", "") or "").strip()
        if lbl:
            self._on_filter_collection(lbl)
            self.accept()

    def _on_copy_dossier_md(self) -> None:
        from src.ui.widgets import copy_text_with_button_feedback  # noqa: PLC0415

        d = self._current_dossier
        if d is None:
            return
        lbl = getattr(d, "label", "")
        perfs = getattr(d, "perfumes", [])
        comps = getattr(d, "companions", [])[:8]
        lines = [f"## {lbl} ({len(perfs)} zapachów)"]
        if getattr(d, "avg_score", None) is not None:
            lines.append(f"Średnia ocena: {d.avg_score:.2f}/10")
        if comps:
            lines.append("Najczęściej współwystępuje z: " + ", ".join(f"{c[0]} ({c[1]})" for c in comps))
        lines.append("")
        lines.extend(
            f"- {p.display_title} [{LIST_TYPE_LABELS.get(p.list_type, p.list_type)}]"
            + (f" (Tier {p.tier})" if p.tier else "")
            for p in perfs
        )
        copy_text_with_button_feedback(
            self._btn_copy_md,
            "\n".join(lines),
            feedback_text="✓ Skopiowano!",
            reset_text="📋 Kopiuj dossier (MD)",
        )

    def _on_jump_selected(self) -> None:
        it = self._perfumes_list.currentItem()
        pid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if isinstance(pid, int) and self._on_jump is not None:
            self._on_jump(pid)
            self.accept()
