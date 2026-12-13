"""Dialog „🧪 Konstruktor Layeringu” — dobieranie partnera z kolekcji do łączenia na skórze."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.layering_recommender import recommend_layering_partners
from src.models import Perfume
from src.pricing import parse_volume_ml
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import clear_layout_widgets, set_plain_text_format

_SAMPLE_KINDS = frozenset({"próbka", "probka", "sample", "fiolka", "odlewka", "dekant", "decant", "miniaturka"})


def _is_full_bottle_candidate(perfume: Perfume) -> bool:
    kind = (perfume.item_kind or "").strip().casefold()
    if any(tok in kind for tok in _SAMPLE_KINDS):
        return False
    if kind in ("flakon", "tester", "pełny flakon"):
        return True
    vol_ml = parse_volume_ml(perfume.volume or "")
    return not (vol_ml is not None and vol_ml <= 10.0)


class LayeringDialog(QDialog):
    """Dobiera Top 5 partnerów do layeringu w trybie Harmonia / Kontrast / Wzmocnienie trwałości."""

    def __init__(
        self,
        base_perfume: Perfume,
        owned_perfumes: Sequence[Perfume],
        *,
        measured_longevity_hours: dict[int, float] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"🧪 Konstruktor Layeringu — {base_perfume.display_title}")
        self.resize(680, 520)
        self._base = base_perfume
        self._owned = list(owned_perfumes)
        self._measured = measured_longevity_hours or {}
        self._palette = palette
        self.logged_pair: tuple[Perfume, Perfume] | None = None
        self._build_ui()
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        base_row = QHBoxLayout()
        base_row.setSpacing(8)
        hdr = QLabel("🧪 Zapach bazowy:")
        hdr.setProperty("sectionTitle", True)
        base_row.addWidget(hdr)
        self._base_combo = QComboBox()
        self._base_combo.setToolTip("Zmień zapach bazowy bez zamykania Konstruktora Layeringu")
        selected_idx = 0
        for idx, p in enumerate(self._owned):
            self._base_combo.addItem(p.display_title, p)
            if (p.id is not None and self._base.id is not None and p.id == self._base.id) or p is self._base:
                selected_idx = idx
        if self._base_combo.count() > 0:
            self._base_combo.setCurrentIndex(selected_idx)
        self._base_combo.currentIndexChanged.connect(self._on_base_changed)
        base_row.addWidget(self._base_combo, 1)
        root.addLayout(base_row)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("Tryb łączenia:"))
        self._mode_combo = QComboBox()
        self._mode_combo.addItem("🎵 Harmonia (wspólne nuty bazy i akordy)", "harmony")
        self._mode_combo.addItem("⚡ Kontrast (świeży + ciepły/drzewny)", "contrast")
        self._mode_combo.addItem("⏱️ Wzmocnienie trwałości (trwała baza)", "longevity")
        self._mode_combo.currentIndexChanged.connect(self._refresh)
        top.addWidget(self._mode_combo, 1)

        self._chk_full_bottles = QCheckBox("Tylko pełne flakony")
        self._chk_full_bottles.setToolTip("Pomija próbki, fiolki i małe odlewki (≤ 10 ml)")
        self._chk_full_bottles.toggled.connect(self._refresh)
        top.addWidget(self._chk_full_bottles)
        root.addLayout(top)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        self._cards_box = QVBoxLayout(body)
        self._cards_box.setContentsMargins(0, 0, 4, 0)
        self._cards_box.setSpacing(8)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.reject)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _on_base_changed(self) -> None:
        picked = self._base_combo.currentData()
        if isinstance(picked, Perfume):
            self._base = picked
            self.setWindowTitle(f"🧪 Konstruktor Layeringu — {self._base.display_title}")
            self._refresh()

    def _switch_base_to(self, partner: Perfume) -> None:
        for idx in range(self._base_combo.count()):
            cand = self._base_combo.itemData(idx)
            if isinstance(cand, Perfume) and (
                (cand.id is not None and partner.id is not None and cand.id == partner.id) or cand is partner
            ):
                self._base_combo.setCurrentIndex(idx)
                return

    def _refresh(self) -> None:
        clear_layout_widgets(self._cards_box)
        mode = str(self._mode_combo.currentData() or "harmony")
        pool = (
            [p for p in self._owned if _is_full_bottle_candidate(p)]
            if self._chk_full_bottles.isChecked()
            else self._owned
        )
        suggestions = recommend_layering_partners(
            self._base,
            pool,
            mode=mode,
            measured_longevity_hours=self._measured,
            top_k=5,
        )
        if not suggestions:
            msg = (
                "Brak pełnych flakonów w kolekcji do sparowania — odznacz filtr „Tylko pełne flakony”."
                if self._chk_full_bottles.isChecked()
                else "Brak innych zapachów w kolekcji do sparowania."
            )
            empty = QLabel(msg)
            empty.setProperty("muted", True)
            self._cards_box.addWidget(empty)
            self._cards_box.addStretch()
            return

        for sug in suggestions:
            card = QFrame()
            card.setProperty("card", "true")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(4)

            head = QHBoxLayout()
            t = set_plain_text_format(QLabel(f"{sug.partner.display_title}  —  {sug.score_pct}% dopasowania"))
            t.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {self._palette.accent}; background: transparent;")
            btn_swap = QPushButton("🔄 Ustaw jako bazę")
            btn_swap.setProperty("variant", "chip")
            btn_swap.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_swap.setToolTip("Przełącza ten zapach na bazę, aby zobaczyć jego propozycje layeringu")
            btn_swap.clicked.connect(lambda _=False, p=sug.partner: self._switch_base_to(p))
            btn_log = QPushButton("🧴 Zaloguj parę w Dzienniku")
            btn_log.setProperty("variant", "chip")
            btn_log.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_log.clicked.connect(lambda _=False, p=sug.partner: self._on_log_pair(p))
            head.addWidget(t, 1)
            head.addWidget(btn_swap)
            head.addWidget(btn_log)
            cl.addLayout(head)

            ord_lbl = set_plain_text_format(QLabel(sug.application_order))
            ord_lbl.setWordWrap(True)
            ord_lbl.setStyleSheet("font-size: 12px; font-weight: 600; background: transparent;")
            cl.addWidget(ord_lbl)

            if sug.reasons:
                r_lbl = set_plain_text_format(QLabel(" · ".join(sug.reasons)))
                r_lbl.setProperty("muted", True)
                r_lbl.setWordWrap(True)
                cl.addWidget(r_lbl)
            self._cards_box.addWidget(card)
        self._cards_box.addStretch()

    def _on_log_pair(self, partner: Perfume) -> None:
        self.logged_pair = (self._base, partner)
        self.accept()
