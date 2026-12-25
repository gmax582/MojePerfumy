"""Dialog „🧪 Konstruktor Layeringu” — dobieranie partnera z kolekcji do łączenia na skórze."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import normalize_search_text, parse_search_query
from src.layering_recommender import recommend_layering_partners
from src.models import Perfume
from src.pricing import parse_volume_ml
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import PixmapCache, clear_layout_widgets, set_plain_text_format

_SAMPLE_KINDS = frozenset({"próbka", "probka", "sample", "fiolka", "odlewka", "dekant", "decant", "miniaturka", "miniatura"})


def is_full_bottle_candidate(perfume: Perfume) -> bool:
    """Sprawdza, czy pozycja jest pełnym flakonem (spójnie dla SOTD i Layeringu)."""
    kind = (perfume.item_kind or "").strip().casefold()
    if any(tok in kind for tok in _SAMPLE_KINDS):
        return False
    if kind in ("flakon", "tester", "pełny flakon"):
        return True
    vol_ml = parse_volume_ml(perfume.volume or "")
    return not (vol_ml is not None and vol_ml <= 10.0)


_is_full_bottle_candidate = is_full_bottle_candidate


class LayeringDialog(QDialog):
    """Dobiera Top 5 partnerów do layeringu w trybie Harmonia / Kontrast / Wzmocnienie trwałości."""

    def __init__(
        self,
        base_perfume: Perfume,
        owned_perfumes: Sequence[Perfume],
        *,
        measured_longevity_hours: dict[int, float] | None = None,
        on_save_to_lab: Callable[[Perfume, Perfume], None] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        existing_lab_pairs: set[frozenset[int]] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        settings_key: str = "layering_dialog_prefs",
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"🧪 Konstruktor Layeringu — {base_perfume.display_title}")
        self.resize(760, 600)
        self._base = base_perfume
        self._owned = list(owned_perfumes)
        self._measured = measured_longevity_hours or {}
        self._on_save_to_lab = on_save_to_lab
        self._on_jump_perfume = on_jump_perfume
        self._existing_lab_pairs: set[frozenset[int]] = set(existing_lab_pairs or ())
        self._get_setting_cb = get_setting_cb
        self._set_setting_cb = set_setting_cb
        self._settings_key = settings_key
        self._loading_prefs = False
        self._palette = palette
        self.logged_pair: tuple[Perfume, Perfume] | None = None
        self.logged_note: str = ""
        self.logged_sprays: int | None = None
        self.save_to_lab_pair: tuple[Perfume, Perfume] | None = None
        self._build_ui()
        self._load_prefs()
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
        self._base_search = QLineEdit()
        self._base_search.setClearButtonEnabled(True)
        self._base_search.setPlaceholderText("Filtruj bazę...")
        self._base_search.setMaximumWidth(170)
        self._base_search.textChanged.connect(self._populate_base_combo)
        self._base_combo = QComboBox()
        self._base_combo.setToolTip("Zmień zapach bazowy bez zamykania Konstruktora Layeringu")
        self._populate_base_combo()
        self._base_combo.currentIndexChanged.connect(self._on_base_changed)
        base_row.addWidget(self._base_search)
        base_row.addWidget(self._base_combo, 1)
        root.addLayout(base_row)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("Tryb łączenia:"))
        self._mode_combo = QComboBox()
        self._mode_combo.addItem("🎵 Harmonia (wspólne nuty bazy i akordy)", "harmony")
        self._mode_combo.addItem("⚡ Kontrast (świeży + ciepły/drzewny)", "contrast")
        self._mode_combo.addItem("⏱️ Wzmocnienie trwałości (trwała baza)", "longevity")
        self._mode_combo.currentIndexChanged.connect(self._on_prefs_changed)
        top.addWidget(self._mode_combo, 1)

        self._chk_full_bottles = QCheckBox("Tylko pełne flakony")
        self._chk_full_bottles.setToolTip("Pomija próbki, fiolki i małe odlewki (≤ 10 ml)")
        self._chk_full_bottles.toggled.connect(self._on_prefs_changed)
        top.addWidget(self._chk_full_bottles)
        self._top_k_combo = QComboBox()
        for k in (5, 10, 15):
            self._top_k_combo.addItem(f"Top {k}", k)
        self._top_k_combo.currentIndexChanged.connect(self._on_prefs_changed)
        top.addWidget(self._top_k_combo)
        root.addLayout(top)

        log_opts = QHBoxLayout()
        log_opts.setSpacing(8)
        self._log_note_edit = QLineEdit()
        self._log_note_edit.setClearButtonEnabled(True)
        self._log_note_edit.setPlaceholderText("Opcjonalna notatka przy logowaniu pary (np. baza na szyję, wierzch na nadgarstki)...")
        self._log_sprays_spin = QSpinBox()
        self._log_sprays_spin.setRange(0, 30)
        self._log_sprays_spin.setSpecialValueText("psiki: —")
        self._log_sprays_spin.setSuffix(" psik.")
        log_opts.addWidget(self._log_note_edit, 1)
        log_opts.addWidget(self._log_sprays_spin)
        root.addLayout(log_opts)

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

    def _populate_base_combo(self) -> None:
        inc, exc = parse_search_query(self._base_search.text()) if hasattr(self, "_base_search") else ([], [])
        self._base_combo.blockSignals(True)
        try:
            self._base_combo.clear()
            selected_idx = -1
            for p in self._owned:
                is_base = (p.id is not None and self._base.id is not None and p.id == self._base.id) or p is self._base
                if p.remaining_pct == 0 and not is_base:
                    continue
                if not is_base and (inc or exc):
                    hay = normalize_search_text(p.display_title)
                    if any(t not in hay for t in inc) or any(t in hay for t in exc):
                        continue
                self._base_combo.addItem(p.display_title, p)
                if is_base:
                    selected_idx = self._base_combo.count() - 1
            if selected_idx < 0:
                list_lbl = {"wishlist": "Lista Życzeń", "shop": "Sklep"}.get(self._base.list_type, self._base.list_type)
                self._base_combo.insertItem(0, f"{self._base.display_title} ({list_lbl})", self._base)
                selected_idx = 0
            if self._base_combo.count() > 0:
                self._base_combo.setCurrentIndex(selected_idx)
        finally:
            self._base_combo.blockSignals(False)

    def _load_prefs(self) -> None:
        if self._get_setting_cb is None:
            return
        raw = (self._get_setting_cb(self._settings_key, "") or "").strip()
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
            if isinstance(data.get("mode"), str):
                idx = self._mode_combo.findData(data["mode"])
                if idx >= 0:
                    self._mode_combo.setCurrentIndex(idx)
            if isinstance(data.get("full_bottles"), bool):
                self._chk_full_bottles.setChecked(data["full_bottles"])
            if isinstance(data.get("top_k"), int):
                idx = self._top_k_combo.findData(data["top_k"])
                if idx >= 0:
                    self._top_k_combo.setCurrentIndex(idx)
        finally:
            self._loading_prefs = False

    def _on_prefs_changed(self) -> None:
        if self._loading_prefs:
            return
        if self._set_setting_cb is not None:
            payload = {
                "mode": str(self._mode_combo.currentData() or "harmony"),
                "full_bottles": bool(self._chk_full_bottles.isChecked()),
                "top_k": int(self._top_k_combo.currentData() or 5),
            }
            self._set_setting_cb(self._settings_key, json.dumps(payload))
        self._refresh()

    def _on_base_changed(self) -> None:
        picked = self._base_combo.currentData()
        if isinstance(picked, Perfume):
            self._base = picked
            self.setWindowTitle(f"🧪 Konstruktor Layeringu — {self._base.display_title}")
            self._refresh()

    def _switch_base_to(self, partner: Perfume) -> None:
        def _find_idx() -> int:
            for idx in range(self._base_combo.count()):
                cand = self._base_combo.itemData(idx)
                if isinstance(cand, Perfume) and (
                    (cand.id is not None and partner.id is not None and cand.id == partner.id) or cand is partner
                ):
                    return idx
            return -1

        idx = _find_idx()
        if idx < 0 and hasattr(self, "_base_search") and self._base_search.text().strip():
            self._base_search.blockSignals(True)
            self._base_search.clear()
            self._base_search.blockSignals(False)
            self._populate_base_combo()
            idx = _find_idx()
        if idx >= 0:
            self._base_combo.setCurrentIndex(idx)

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
            top_k=int(self._top_k_combo.currentData() or 5),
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
            thumb = set_plain_text_format(QLabel())
            thumb.setFixedSize(36, 46)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pix = PixmapCache.get(sug.partner.image_local_path, 32, 42, dpr=self.devicePixelRatioF())
            if pix is not None:
                thumb.setStyleSheet(f"background-color: #FFFFFF; border-radius: 6px; border: 1px solid {self._palette.border_strong};")
                thumb.setPixmap(pix)
            else:
                thumb.setStyleSheet(f"background-color: {self._palette.surface_alt}; border-radius: 6px; font-size: 14px;")
                thumb.setText("🧪")
            head.addWidget(thumb)

            in_lab = (
                self._base.id is not None
                and sug.partner.id is not None
                and frozenset({int(self._base.id), int(sug.partner.id)}) in self._existing_lab_pairs
            )
            lab_badge = "  [✓ Już w Labie]" if in_lab else ""
            t = set_plain_text_format(QLabel(f"{sug.partner.display_title}  —  {sug.score_pct}% dopasowania{lab_badge}"))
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
            if self._on_jump_perfume is not None and sug.partner.id is not None:
                btn_show = QPushButton("👁 Pokaż")
                btn_show.setProperty("variant", "chip")
                btn_show.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_show.clicked.connect(lambda _=False, pid=int(sug.partner.id): self._on_jump(pid))
                head.addWidget(btn_show)
            head.addWidget(btn_swap)
            if self._on_save_to_lab is not None:
                btn_lab = QPushButton("✓ W Labie" if in_lab else "💾 Do Labu")
                btn_lab.setProperty("variant", "chip")
                btn_lab.setEnabled(not in_lab)
                btn_lab.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_lab.clicked.connect(lambda _=False, p=sug.partner, b=btn_lab: self._on_save_pair_to_lab(p, b))
                head.addWidget(btn_lab)
            head.addWidget(btn_log)
            cl.addLayout(head)

            acc_txt = ", ".join(a.name for a in sug.partner.accords[:3])
            if acc_txt:
                acc_lbl = set_plain_text_format(QLabel(f"Akordy: {acc_txt}"))
                acc_lbl.setProperty("muted", True)
                acc_lbl.setStyleSheet("font-size: 11px; background: transparent;")
                cl.addWidget(acc_lbl)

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

    def _on_jump(self, perfume_id: int) -> None:
        if self._on_jump_perfume is not None:
            self._on_jump_perfume(perfume_id)
            self.accept()

    def _on_log_pair(self, partner: Perfume) -> None:
        self.logged_pair = (self._base, partner)
        self.logged_note = self._log_note_edit.text().strip() if hasattr(self, "_log_note_edit") else ""
        spr = int(self._log_sprays_spin.value()) if hasattr(self, "_log_sprays_spin") else 0
        self.logged_sprays = spr if spr > 0 else None
        self.accept()

    def _on_save_pair_to_lab(self, partner: Perfume, button: QPushButton | None = None) -> None:
        self.save_to_lab_pair = (self._base, partner)
        saved_ok = True
        if self._on_save_to_lab is not None:
            res = self._on_save_to_lab(self._base, partner)
            if isinstance(res, bool):
                saved_ok = res
        if not saved_ok:
            return
        if self._base.id is not None and partner.id is not None:
            self._existing_lab_pairs.add(frozenset({int(self._base.id), int(partner.id)}))
        if button is not None:
            button.setText("✓ W Labie")
            button.setEnabled(False)
