"""Mixin sekcji ręcznego wprowadzania i wklejania danych z Parfumo w PerfumeDetailPanel."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.enrichment import open_external_url, parse_parfumo_text
from src.ui.widgets import FlowLayout, install_no_wheel_without_focus, set_plain_text_format

if TYPE_CHECKING:
    from src.models import Perfume

# Wartości minimalne oznaczające "brak danych" (dzięki czemu 0% dla Masculine/Modern jest w pełni obsługiwane!)
_NONE_RATING = -0.1
_NONE_PCT = -1.0


class DetailPanelParfumoMixin:
    """Buduje i obsługuje rozwijaną kartę ręcznych ocen Parfumo (wraz ze schowkiem)."""

    if TYPE_CHECKING:
        _perfume: Perfume | None
        _loading: bool
        _content_layout: QVBoxLayout
        _pf_expanded: bool
        _pf_body: QWidget
        _btn_pf_toggle: QPushButton
        _pf_spins: dict[str, tuple[QDoubleSpinBox, float]]
        _pf_paste_status: QLabel
        _metric_bars: Any

        def _schedule_metrics_save(self) -> None: ...
        def _flush_user_edits(self) -> None: ...
        def _update_parfumo_toggle_label(self) -> None: ...

    def _build_parfumo_card(self) -> None:
        pf_card = QFrame()
        pf_card.setProperty("card", "true")
        pfl = QVBoxLayout(pf_card)
        pfl.setContentsMargins(16, 11, 16, 11)
        pfl.setSpacing(8)

        pf_hdr_row = QHBoxLayout()
        pf_hdr_row.setSpacing(6)

        self._btn_pf_toggle = QPushButton("▸ DANE Z PARFUMO (WPISZ RĘCZNIE)")
        self._btn_pf_toggle.setProperty("variant", "collapse")
        self._btn_pf_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pf_toggle.clicked.connect(self._toggle_parfumo_card)
        pf_hdr_row.addWidget(self._btn_pf_toggle, 1)

        self._btn_pf_open = QPushButton("↗ Parfumo")
        self._btn_pf_open.setToolTip(
            "Otwiera zapisany link Parfumo lub wyszukiwarkę Parfumo w Twojej przeglądarce"
        )
        self._btn_pf_open.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        self._btn_pf_open.clicked.connect(self._open_parfumo_in_browser)
        pf_hdr_row.addWidget(self._btn_pf_open)

        self._btn_pf_paste = QPushButton("📋 Wklej z Parfumo")
        self._btn_pf_paste.setToolTip(
            "Odczytuje oceny i parametry ze schowka (Ctrl+A → Ctrl+C na stronie Parfumo). Skrót: Ctrl+Shift+V"
        )
        self._btn_pf_paste.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        self._btn_pf_paste.clicked.connect(self._on_paste_parfumo_clicked)
        pf_hdr_row.addWidget(self._btn_pf_paste)

        pfl.addLayout(pf_hdr_row)

        self._pf_paste_status = set_plain_text_format(QLabel(""))
        self._pf_paste_status.setWordWrap(True)
        self._pf_paste_status.setStyleSheet("font-size: 11px; background: transparent;")
        self._pf_paste_status.hide()
        pfl.addWidget(self._pf_paste_status)

        self._pf_body = QWidget()
        self._pf_body.setObjectName("PfBody")
        self._pf_body.setStyleSheet("#PfBody { background: transparent; }")
        pf_body_layout = QVBoxLayout(self._pf_body)
        pf_body_layout.setContentsMargins(0, 4, 0, 2)
        pf_body_layout.setSpacing(8)

        pf_flow_holder = QWidget()
        pf_flow_holder.setObjectName("PfHolder")
        pf_flow_holder.setStyleSheet("#PfHolder { background: transparent; }")
        pf_flow = FlowLayout(pf_flow_holder, margin=0, h_spacing=14, v_spacing=8)
        self._pf_spins: dict[str, tuple[QDoubleSpinBox, float]] = {}
        for attr, label, mn, mx, dec, suf in (
            ("parfumo_scent", "Zapach", _NONE_RATING, 10.0, 2, " /10"),
            ("parfumo_longevity", "Trwałość", _NONE_RATING, 10.0, 2, " /10"),
            ("parfumo_sillage", "Projekcja", _NONE_RATING, 10.0, 2, " /10"),
            ("parfumo_bottle", "Flakon", _NONE_RATING, 10.0, 2, " /10"),
            ("parfumo_value", "Cena/Jakość", _NONE_RATING, 10.0, 2, " /10"),
            ("parfumo_masculine", "Masculine", _NONE_PCT, 100.0, 0, " %"),
            ("parfumo_modern", "Modern", _NONE_PCT, 100.0, 0, " %"),
        ):
            cell = QWidget()
            cell.setObjectName("PfCell")
            cell.setStyleSheet("#PfCell { background: transparent; }")
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(6)
            lb = QLabel(label + ":")
            lb.setProperty("muted", True)
            sp = QDoubleSpinBox()
            sp.setRange(mn, mx)
            sp.setDecimals(dec)
            sp.setSingleStep(0.1 if dec else 1.0)
            sp.setSuffix(suf)
            sp.setSpecialValueText("—")
            sp.setValue(mn)
            sp.setFixedWidth(96)
            install_no_wheel_without_focus(sp)
            sp.valueChanged.connect(self._schedule_metrics_save)
            self._pf_spins[attr] = (sp, mn)
            cl.addWidget(lb)
            cl.addWidget(sp)
            pf_flow.addWidget(cell)

        pf_body_layout.addWidget(pf_flow_holder)

        pf_tip_row = QHBoxLayout()
        pf_tip = QLabel("„—” oznacza brak wartości; dla Masculine/Modern możesz wpisać także 0% (100% Feminine/Classic).")
        pf_tip.setProperty("muted", True)
        pf_tip.setWordWrap(True)
        pf_tip.setStyleSheet("font-size: 11px; background: transparent;")
        btn_clear_pf = QPushButton("Wyczyść")
        btn_clear_pf.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        btn_clear_pf.clicked.connect(self._clear_parfumo_inputs)
        pf_tip_row.addWidget(pf_tip, 1)
        pf_tip_row.addWidget(btn_clear_pf)
        pf_body_layout.addLayout(pf_tip_row)

        self._pf_body.setVisible(self._pf_expanded)
        pfl.addWidget(self._pf_body)
        self._content_layout.addWidget(pf_card)

    def _toggle_parfumo_card(self) -> None:
        self._pf_expanded = not self._pf_expanded
        self._pf_body.setVisible(self._pf_expanded)
        self._update_parfumo_toggle_label()

    def _snapshot_parfumo_state(self) -> dict[str, object] | None:
        if self._perfume is None:
            return None
        from src.models import PARFUMO_METRIC_ATTRS  # noqa: PLC0415

        return {
            "parfumo_url": self._perfume.parfumo_url,
            "metrics": {a: getattr(self._perfume.metrics, a) for a in PARFUMO_METRIC_ATTRS},
        }

    def _clear_parfumo_inputs(self) -> None:
        prev = self._snapshot_parfumo_state()
        if prev is not None and hasattr(self, "parfumoUndoSnapshot"):
            self.parfumoUndoSnapshot.emit(self._perfume, prev, "Wyczyszczono dane Parfumo")
        for sp, mn in self._pf_spins.values():
            sp.setValue(mn)
        if self._perfume is not None:
            self._perfume.metrics.parfumo_scent_votes = 0
            self._perfume.metrics.parfumo_longevity_votes = 0
            self._perfume.metrics.parfumo_sillage_votes = 0
        self._pf_paste_status.hide()
        self._schedule_metrics_save()

    def _open_parfumo_in_browser(self) -> None:
        if self._perfume is None:
            return
        if self._perfume.parfumo_url:
            open_external_url(self._perfume.parfumo_url)
            return
        qs = urlencode({"in": 1, "filter": self._perfume.display_title})
        open_external_url(f"https://www.parfumo.com/s_perfumes_x.php?{qs}")

    def _on_paste_parfumo_clicked(self) -> None:
        self.paste_parfumo_from_clipboard()

    def paste_parfumo_from_clipboard(self, text: str | None = None) -> tuple[bool, str]:
        """Wkleja dane z Parfumo ze schowka (Ctrl+A → Ctrl+C na stronie Parfumo)."""
        if self._perfume is None:
            return False, "Wybierz najpierw perfum z listy."

        raw = text
        if raw is None:
            cb = QApplication.clipboard()
            raw = cb.text() if cb is not None else ""

        parsed = parse_parfumo_text(raw)
        metric_keys = tuple(self._pf_spins.keys())
        found_keys = [k for k in metric_keys if parsed.get(k) is not None]
        pasted_url = parsed.get("parfumo_url") or ""
        if not found_keys and not pasted_url:
            msg = (
                "⚠ Nie rozpoznano danych Parfumo w schowku — kliknij przycisk skryptu Tampermonkey "
                "na Parfumo albo naciśnij Ctrl+A → Ctrl+C."
            )
            self._pf_paste_status.setText(msg)
            self._pf_paste_status.setProperty("tone", "danger")
            self._pf_paste_status.setStyleSheet("font-size: 11px; background: transparent;")
            self._pf_paste_status.style().unpolish(self._pf_paste_status)
            self._pf_paste_status.style().polish(self._pf_paste_status)
            self._pf_paste_status.show()
            return False, msg

        prev = self._snapshot_parfumo_state()
        if prev is not None and hasattr(self, "parfumoUndoSnapshot"):
            self.parfumoUndoSnapshot.emit(self._perfume, prev, "Wklejono dane Parfumo")

        self._loading = True
        try:
            for attr in found_keys:
                sp, _mn = self._pf_spins[attr]
                sp.setValue(float(parsed[attr]))  # type: ignore[literal-required]
            for vote_attr in ("parfumo_scent_votes", "parfumo_longevity_votes", "parfumo_sillage_votes"):
                if parsed.get(vote_attr) is not None:
                    setattr(self._perfume.metrics, vote_attr, int(parsed[vote_attr]))  # type: ignore[literal-required]
            if pasted_url:
                self._perfume.parfumo_url = pasted_url
                self._render_header_and_links(self._perfume, update_name=False)
            if "Parfumo" not in self._perfume.enrichment_sources:
                self._perfume.enrichment_sources.append("Parfumo")
            if self._perfume.enrichment_status in ("", "pending", "not_found", "partial", "error"):
                self._perfume.enrichment_status = "done"
                self._perfume.enrichment_error = ""
        finally:
            self._loading = False

        self._metrics_dirty = True
        self._save_timer.stop()
        self._flush_user_edits()

        labels_map = {
            "parfumo_scent": ("Zapach", False),
            "parfumo_longevity": ("Trwałość", False),
            "parfumo_sillage": ("Projekcja", False),
            "parfumo_bottle": ("Flakon", False),
            "parfumo_value": ("Cena/Jakość", False),
            "parfumo_masculine": ("Masc", True),
            "parfumo_modern": ("Mod", True),
        }
        parts: list[str] = []
        for k in found_keys:
            lbl, is_pct = labels_map[k]
            val = float(parsed[k])  # type: ignore[literal-required]
            parts.append(f"{lbl} {round(val)}%" if is_pct else f"{lbl} {val:.2f}".rstrip("0").rstrip("."))
        if pasted_url:
            parts.append("Link URL")
        msg = f"✓ Wklejono z Parfumo ({len(parts)}): " + " · ".join(parts)
        self._pf_paste_status.setText(msg)
        self._pf_paste_status.setProperty("tone", "success")
        self._pf_paste_status.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")
        self._pf_paste_status.style().unpolish(self._pf_paste_status)
        self._pf_paste_status.style().polish(self._pf_paste_status)
        self._pf_paste_status.show()
        return True, msg

    def _update_parfumo_toggle_label(self) -> None:
        arrow = "▾" if self._pf_expanded else "▸"
        summary_parts: list[str] = []
        if self._perfume is not None:
            m = self._perfume.metrics
            if m.parfumo_scent is not None:
                summary_parts.append(f"Zapach {m.parfumo_scent:.1f}")
            if m.parfumo_longevity is not None:
                summary_parts.append(f"Trwałość {m.parfumo_longevity:.1f}")
            if m.parfumo_sillage is not None:
                summary_parts.append(f"Projekcja {m.parfumo_sillage:.1f}")
            if m.parfumo_bottle is not None:
                summary_parts.append(f"Flakon {m.parfumo_bottle:.1f}")
            if m.parfumo_value is not None:
                summary_parts.append(f"C/J {m.parfumo_value:.1f}")
            if m.parfumo_masculine is not None:
                summary_parts.append(f"Masc {round(m.parfumo_masculine)}%")
            if m.parfumo_modern is not None:
                summary_parts.append(f"Mod {round(m.parfumo_modern)}%")
        suffix = f"  —  {' · '.join(summary_parts)}" if summary_parts else ""
        self._btn_pf_toggle.setText(f"{arrow} DANE Z PARFUMO (WPISZ RĘCZNIE){suffix}")
