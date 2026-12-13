"""Dialog „🧹 Przegląd kolekcji — co sprzedać lub oddać?” (Declutter & Rotation)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.declutter_analyzer import DeclutterCandidate, analyze_collection_declutter
from src.models import Perfume, effective_pln_price
from src.ranking_engine import PerfumeRatingStats
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import clear_layout_widgets, set_plain_text_format


class DeclutterDialog(QDialog):
    """Wskazuje zapachy zdublowane, zapomniane i nisko oceniane w Arenie z szybkimi akcjami."""

    def __init__(
        self,
        owned_perfumes: Sequence[Perfume],
        *,
        last_worn_at: dict[int, str] | None = None,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        on_toggle_sell_tag: Callable[[int], bool] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🧹 Przegląd kolekcji — Co sprzedać lub oddać?")
        self.resize(780, 560)
        self._owned = list(owned_perfumes)
        self._last_worn = last_worn_at or {}
        self._arena_stats = arena_stats_by_id or {}
        self._on_toggle_sell_tag = on_toggle_sell_tag
        self._palette = palette
        self._sell_tagged_ids: set[int] = {
            int(p.id) for p in self._owned if p.id is not None and "Do sprzedaży" in (p.user_tags or [])
        }
        self._est_price_by_id: dict[int, float] = {}
        self._tag_buttons: dict[int, list[QPushButton]] = {}
        self.action_result: tuple[str, int] | None = None  # ("tag_sell" | "arena" | "jump", perfume_id)
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(2000)
        self._copy_reset_timer.timeout.connect(self._update_copy_sell_button)
        self._build_ui()
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🧹 Przegląd kolekcji (Declutter & Rotation)")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        top = QHBoxLayout()
        top.addWidget(QLabel("Próg zapomnianych:"))
        self._days_spin = QSpinBox()
        self._days_spin.setRange(14, 365)
        self._days_spin.setValue(60)
        self._days_spin.setSuffix(" dni")
        self._days_spin.valueChanged.connect(self._refresh)
        top.addWidget(self._days_spin)
        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setProperty("muted", True)
        top.addWidget(self._summary_lbl, 1)
        root.addLayout(top)

        self._tabs = QTabWidget()
        self._boxes: dict[str, QVBoxLayout] = {}
        for key, title in (
            ("redundant", "🧬 Zdublowane DNA"),
            ("forgotten", "🕰️ Zapomniane"),
            ("low_arena", "📉 Nisko w Arenie / Tier D"),
        ):
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.Shape.NoFrame)
            w = QWidget()
            bl = QVBoxLayout(w)
            bl.setContentsMargins(6, 8, 6, 8)
            bl.setSpacing(8)
            sc.setWidget(w)
            self._boxes[key] = bl
            self._tabs.addTab(sc, title)
        root.addWidget(self._tabs, 1)

        btn_row = QHBoxLayout()
        self._btn_copy_sell = QPushButton("📋 Kopiuj listę „Do sprzedaży”")
        self._btn_copy_sell.setAutoDefault(False)
        self._btn_copy_sell.setToolTip(
            "Kopiuje wszystkie zapachy oznaczone tagiem „Do sprzedaży” jako gotową listę ogłoszeniową"
        )
        self._btn_copy_sell.clicked.connect(self._on_copy_sell_list)
        btn_row.addWidget(self._btn_copy_sell)
        btn_row.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.reject)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _refresh(self) -> None:
        report = analyze_collection_declutter(
            self._owned,
            last_worn_at=self._last_worn,
            arena_stats_by_id=self._arena_stats,
            forgotten_days=int(self._days_spin.value()),
        )
        self._est_price_by_id = {}
        for group in (report.redundant, report.forgotten, report.low_arena):
            for c in group:
                if c.perfume.id is not None and c.estimated_recovery_pln:
                    self._est_price_by_id[int(c.perfume.id)] = float(c.estimated_recovery_pln)
        rec_txt = (
            f" · Szacowany odzysk z kandydatów: ~{report.total_estimated_recovery_pln:.0f} zł"
            if report.total_estimated_recovery_pln > 0
            else ""
        )
        self._summary_lbl.setText(
            f"Zdublowane: {len(report.redundant)} · Zapomniane: {len(report.forgotten)} · Nisko: {len(report.low_arena)}{rec_txt}"
        )
        self._tabs.setTabText(0, f"🧬 Zdublowane DNA ({len(report.redundant)})")
        self._tabs.setTabText(1, f"🕰️ Zapomniane ({len(report.forgotten)})")
        self._tabs.setTabText(2, f"📉 Nisko w Arenie ({len(report.low_arena)})")

        self._tag_buttons.clear()
        self._fill_section("redundant", report.redundant)
        self._fill_section("forgotten", report.forgotten)
        self._fill_section("low_arena", report.low_arena)
        self._update_copy_sell_button()

    def _fill_section(self, key: str, items: Sequence[DeclutterCandidate]) -> None:
        box = self._boxes[key]
        clear_layout_widgets(box)
        if not items:
            lbl = QLabel("Brak kandydatów w tej kategorii — Twoja kolekcja wygląda świetnie!")
            lbl.setProperty("muted", True)
            box.addWidget(lbl)
            box.addStretch()
            return
        for cand in items[:40]:
            card = QFrame()
            card.setProperty("card", "true")
            cl = QHBoxLayout(card)
            cl.setContentsMargins(12, 8, 12, 8)
            cl.setSpacing(10)

            info = QVBoxLayout()
            price_str = f"  (~{cand.estimated_recovery_pln:.0f} zł)" if cand.estimated_recovery_pln else ""
            title = set_plain_text_format(QLabel(f"{cand.perfume.display_title}{price_str}"))
            title.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent;")
            reason = set_plain_text_format(QLabel(cand.reason))
            reason.setProperty("muted", True)
            reason.setWordWrap(True)
            info.addWidget(title)
            info.addWidget(reason)
            cl.addLayout(info, 1)

            pid = int(cand.perfume.id or 0)
            is_tagged = pid in self._sell_tagged_ids
            btn_tag = QPushButton("✓ Do sprzedaży" if is_tagged else "🏷️ Do sprzedaży")
            btn_tag.setProperty("variant", "chip")
            btn_tag.setCheckable(self._on_toggle_sell_tag is not None)
            if self._on_toggle_sell_tag is not None:
                btn_tag.setChecked(is_tagged)
            btn_tag.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_tag.clicked.connect(lambda _=False, i=pid: self._on_tag_sell_clicked(i))
            if pid > 0:
                self._tag_buttons.setdefault(pid, []).append(btn_tag)

            btn_arena = QPushButton("⚔️ Arena")
            btn_arena.setProperty("variant", "chip")
            btn_arena.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_arena.clicked.connect(lambda _=False, i=pid: self._pick("arena", i))

            cl.addWidget(btn_tag)
            cl.addWidget(btn_arena)
            box.addWidget(card)
        box.addStretch()

    def _on_tag_sell_clicked(self, perfume_id: int) -> None:
        if perfume_id <= 0:
            return
        if self._on_toggle_sell_tag is None:
            self._pick("tag_sell", perfume_id)
            return
        now_tagged = bool(self._on_toggle_sell_tag(perfume_id))
        if now_tagged:
            self._sell_tagged_ids.add(perfume_id)
        else:
            self._sell_tagged_ids.discard(perfume_id)
        for btn in self._tag_buttons.get(perfume_id, []):
            btn.blockSignals(True)
            btn.setChecked(now_tagged)
            btn.setText("✓ Do sprzedaży" if now_tagged else "🏷️ Do sprzedaży")
            btn.blockSignals(False)
        self._update_copy_sell_button()

    def _update_copy_sell_button(self) -> None:
        count = len(self._sell_tagged_ids)
        self._btn_copy_sell.setText(f"📋 Kopiuj listę „Do sprzedaży” ({count})")
        self._btn_copy_sell.setEnabled(count > 0)

    def format_sell_list_text(self) -> str:
        """Buduje czytelną listę ogłoszeniową dla wszystkich pozycji oznaczonych tagiem „Do sprzedaży”."""
        lines: list[str] = []
        total = 0.0
        for p in self._owned:
            if p.id is None or int(p.id) not in self._sell_tagged_ids:
                continue
            pid = int(p.id)
            meta_parts: list[str] = []
            if p.item_kind:
                meta_parts.append(p.item_kind)
            if p.volume:
                meta_parts.append(p.volume)
            if p.remaining_pct is not None:
                meta_parts.append(f"ok. {p.remaining_pct}%")
            est = self._est_price_by_id.get(pid)
            if est is None:
                base_pln = effective_pln_price(p)
                if base_pln:
                    pct = (p.remaining_pct if p.remaining_pct is not None else 80) / 100.0
                    est = max(10.0, float(base_pln) * pct * 0.7)
            price_part = ""
            if est and est > 0:
                total += est
                price_part = f" — ok. {est:.0f} zł"
            meta_str = f" ({', '.join(meta_parts)})" if meta_parts else ""
            lines.append(f"• {p.display_title}{meta_str}{price_part}")
        if not lines:
            return ""
        header = f"Perfumy do sprzedaży ({len(lines)} poz.):"
        if total > 0:
            lines.append(f"\nŁącznie szacunkowo: ~{total:.0f} zł")
        return header + "\n" + "\n".join(lines)

    def _on_copy_sell_list(self) -> None:
        txt = self.format_sell_list_text()
        if not txt:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(txt)
            self._btn_copy_sell.setText(f"✓ Skopiowano ({len(self._sell_tagged_ids)})")
            self._copy_reset_timer.start()

    def _pick(self, action: str, perfume_id: int) -> None:
        if perfume_id > 0:
            self.action_result = (action, perfume_id)
            self.accept()
