"""Porównywarka 2–4 zapachów obok siebie (Side-by-Side Comparison Matrix)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume, effective_offer_price_per_100ml
from src.ranking_engine import PerfumeRatingStats
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import PixmapCache, set_plain_text_format


def _best_longevity_str(p: Perfume) -> str:
    if p.metrics.parfumo_longevity is not None:
        return f"{p.metrics.parfumo_longevity:.1f} / 10 (Parfumo)"
    if p.metrics.longevity_score_5 is not None and p.metrics.longevity_score_5 > 0:
        return f"{p.metrics.longevity_score_5:.1f} / 5 (Fragr.)"
    return "—"


def _best_sillage_str(p: Perfume) -> str:
    if p.metrics.parfumo_sillage is not None:
        return f"{p.metrics.parfumo_sillage:.1f} / 10 (Parfumo)"
    if p.metrics.sillage_score_5 is not None and p.metrics.sillage_score_5 > 0:
        return f"{p.metrics.sillage_score_5:.1f} / 5 (Fragr.)"
    return "—"


def _seasons_str(p: Perfume) -> str:
    s_map = p.metrics.seasons or {}
    pairs = [
        ("Zima", float(s_map.get("winter", 0.0) or 0.0)),
        ("Wiosna", float(s_map.get("spring", 0.0) or 0.0)),
        ("Lato", float(s_map.get("summer", 0.0) or 0.0)),
        ("Jesień", float(s_map.get("autumn", 0.0) or 0.0)),
    ]
    top = [f"{lbl} {round(v)}%" for lbl, v in sorted(pairs, key=lambda x: -x[1]) if v >= 45]
    if not top:
        return "—"
    tod_map = p.metrics.time_of_day or {}
    tod = []
    if float(tod_map.get("day", 0.0) or 0.0) >= 55:
        tod.append("☀️ Dzień")
    if float(tod_map.get("night", 0.0) or 0.0) >= 55:
        tod.append("🌙 Wieczór")
    return ", ".join(top) + (f"\n{' · '.join(tod)}" if tod else "")


def _price_str(p: Perfume) -> str:
    parts: list[str] = []
    if p.price:
        parts.append(p.price)
    if p.metrics.perfumehub_price_per_100ml is not None:
        parts.append(f"{p.metrics.perfumehub_price_per_100ml:.0f} zł / 100 ml")
    elif p.metrics.perfumehub_price_pln is not None and p.metrics.perfumehub_volume_ml:
        per100 = p.metrics.perfumehub_price_pln * 100.0 / p.metrics.perfumehub_volume_ml
        parts.append(f"{per100:.0f} zł / 100 ml")
    return " · ".join(parts) if parts else "—"


class ComparePerfumesDialog(QDialog):
    """Wyświetla 2–4 wybrane perfumy obok siebie z podświetleniem wspólnych akordów."""

    def __init__(
        self,
        perfumes: Sequence[Perfume],
        *,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        avg_longevity_hours: dict[int, float] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._perfumes = list(perfumes)[:4]
        self._arena_stats = arena_stats_by_id or {}
        self._measured_longevity = avg_longevity_hours or {}
        self._palette = palette
        self.send_to_arena_ids: list[int] = []
        self._rows_for_export: list[tuple[str, list[str]]] = []
        self.setWindowTitle(f"⚖️ Porównanie zapachów ({len(self._perfumes)})")
        self.resize(min(1180, 310 * max(2, len(self._perfumes)) + 160), 680)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel(f"⚖️ Porównanie {len(self._perfumes)} zapachów obok siebie")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        # Wyznacz wspólne akordy (występujące u >= 2 porównywanych zapachów)
        accord_counts: Counter[str] = Counter()
        for p in self._perfumes:
            seen_local = {a.name.strip().casefold() for a in p.accords[:6] if a.name.strip()}
            accord_counts.update(seen_local)
        common_accords = {k for k, cnt in accord_counts.items() if cnt >= 2}

        if common_accords:
            comm_lbl = set_plain_text_format(
                QLabel("✦ Wspólne akordy (podświetlone): " + ", ".join(sorted(common_accords)))
            )
            comm_lbl.setStyleSheet(
                f"font-size: 11.5px; font-weight: 700; color: {self._palette.accent}; background: transparent;"
            )
            comm_lbl.setWordWrap(True)
            root.addWidget(comm_lbl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        body = QWidget()
        grid = QGridLayout(body)
        grid.setContentsMargins(0, 0, 6, 8)
        grid.setSpacing(8)
        grid.setColumnStretch(0, 0)
        for col in range(1, len(self._perfumes) + 1):
            grid.setColumnStretch(col, 1)

        # Wiersz 0: Miniatury i nazwy
        grid.addWidget(self._row_header("Perfum"), 0, 0)
        for idx, p in enumerate(self._perfumes, start=1):
            card = QFrame()
            card.setProperty("card", "true")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 10, 10, 10)
            cl.setSpacing(6)
            cl.setAlignment(Qt.AlignmentFlag.AlignHCenter)

            thumb = set_plain_text_format(QLabel())
            thumb.setFixedSize(64, 82)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pix = PixmapCache.get(p.image_local_path, 58, 76, dpr=self.devicePixelRatioF())
            if pix is not None:
                thumb.setStyleSheet(
                    f"background-color: #FFFFFF; border-radius: 8px; border: 1px solid {self._palette.border_strong};"
                )
                thumb.setPixmap(pix)
            else:
                thumb.setStyleSheet(
                    f"background-color: {self._palette.surface_alt}; border-radius: 8px; "
                    f"border: 1px solid {self._palette.border_strong}; "
                    f"color: {self._palette.accent}; font-size: 16px; font-weight: 800;"
                )
                thumb.setText("".join(w[0].upper() for w in p.display_title.split()[:2]) or "P")
            cl.addWidget(thumb, 0, Qt.AlignmentFlag.AlignHCenter)

            t_lbl = set_plain_text_format(QLabel(p.display_title))
            t_lbl.setWordWrap(True)
            t_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t_lbl.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent;")
            cl.addWidget(t_lbl)

            sub_parts = [x for x in (p.brand, p.concentration, p.release_year, p.volume) if x]
            if sub_parts:
                s_lbl = set_plain_text_format(QLabel(" · ".join(sub_parts)))
                s_lbl.setProperty("muted", True)
                s_lbl.setWordWrap(True)
                s_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                s_lbl.setStyleSheet("font-size: 10.5px; background: transparent;")
                cl.addWidget(s_lbl)
            grid.addWidget(card, 0, idx)

        rows: list[tuple[str, list[str]]] = [
            ("⚔️ Arena Testów", [self._arena_cell(p) for p in self._perfumes]),
            ("⭐ Oceny / Tier", [self._ratings_cell(p) for p in self._perfumes]),
            ("💰 Cena", [_price_str(p) for p in self._perfumes]),
            ("⏱ Trwałość", [self._longevity_cell(p) for p in self._perfumes]),
            ("📡 Projekcja", [_best_sillage_str(p) for p in self._perfumes]),
            ("🌦 Pory roku", [_seasons_str(p) for p in self._perfumes]),
            ("🎨 Główne akordy", [self._accords_cell(p, common_accords) for p in self._perfumes]),
            ("🍋 Nuty głowy", [", ".join(p.notes.top) or "—" for p in self._perfumes]),
            ("💐 Nuty serca", [", ".join(p.notes.middle) or "—" for p in self._perfumes]),
            ("🪵 Nuty bazy", [", ".join(p.notes.base) or "—" for p in self._perfumes]),
        ]
        if any(p.notes.general for p in self._perfumes):
            rows.append(("🌿 Nuty (ogólne)", [", ".join(p.notes.general) or "—" for p in self._perfumes]))

        self._rows_for_export = list(rows)
        # Wyznacz indeksy liderów w wierszach numerycznych (wyższy = lepszy, dla ceny niższy = lepszy)
        winner_cols: dict[str, set[int]] = {}
        arena_vals = [
            (self._arena_stats[int(p.id)].display_score if (p.id is not None and int(p.id) in self._arena_stats and self._arena_stats[int(p.id)].sessions_count > 0) else None)
            for p in self._perfumes
        ]
        if sum(1 for v in arena_vals if v is not None) >= 2:
            mx = max(v for v in arena_vals if v is not None)
            winner_cols["⚔️ Arena Testów"] = {i + 1 for i, v in enumerate(arena_vals) if v == mx}
        price_vals = [effective_offer_price_per_100ml(p) for p in self._perfumes]
        if sum(1 for v in price_vals if v is not None) >= 2:
            mn = min(v for v in price_vals if v is not None)
            winner_cols["💰 Cena"] = {i + 1 for i, v in enumerate(price_vals) if v == mn}
        lon_vals = [p.metrics.effective_longevity_10() for p in self._perfumes]
        if sum(1 for v in lon_vals if v is not None) >= 2:
            mx_l = max(v for v in lon_vals if v is not None)
            winner_cols["⏱ Trwałość"] = {i + 1 for i, v in enumerate(lon_vals) if v == mx_l}

        for r_idx, (label, values) in enumerate(rows, start=1):
            grid.addWidget(self._row_header(label), r_idx, 0)
            is_accords_row = label == "🎨 Główne akordy"
            row_winners = winner_cols.get(label, set())
            for c_idx, val in enumerate(values, start=1):
                cell = QFrame()
                cell.setProperty("card", "subtle")
                cl = QVBoxLayout(cell)
                cl.setContentsMargins(10, 8, 10, 8)
                cl.setSpacing(2)
                if is_accords_row and val != "—":
                    for line in val.splitlines():
                        lbl = set_plain_text_format(QLabel(line))
                        lbl.setWordWrap(True)
                        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                        if line.startswith("✦ "):
                            lbl.setStyleSheet(
                                f"font-size: 11.5px; font-weight: 700; color: {self._palette.accent}; "
                                "background: transparent;"
                            )
                        else:
                            lbl.setStyleSheet("font-size: 11.5px; background: transparent;")
                        cl.addWidget(lbl)
                else:
                    disp_val = f"🏆 {val}" if (c_idx in row_winners and val != "—") else val
                    lbl = set_plain_text_format(QLabel(disp_val))
                    lbl.setWordWrap(True)
                    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    if c_idx in row_winners and val != "—":
                        lbl.setStyleSheet(
                            f"font-size: 11.5px; font-weight: 700; color: {self._palette.success}; background: transparent;"
                        )
                    else:
                        lbl.setStyleSheet("font-size: 11.5px; background: transparent;")
                    cl.addWidget(lbl)
                grid.addWidget(cell, r_idx, c_idx)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        btns = QHBoxLayout()
        self._btn_copy_md = QPushButton("📋 Kopiuj tabelę (Markdown)")
        self._btn_copy_md.clicked.connect(self._copy_markdown_table)
        btns.addWidget(self._btn_copy_md)

        arena_ids = [int(p.id) for p in self._perfumes if p.id is not None]
        if len(arena_ids) >= 2:
            btn_arena = QPushButton("⚔️ Przetestuj tę grupę w Arenie")
            btn_arena.clicked.connect(lambda: self._send_to_arena(arena_ids))
            btns.addWidget(btn_arena)

        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.setProperty("variant", "primary")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _copy_markdown_table(self) -> None:
        hdr = "| Cecha | " + " | ".join(p.display_title.replace("|", "/") for p in self._perfumes) + " |"
        sep = "|---|" + "|".join("---" for _ in self._perfumes) + "|"
        lines = [hdr, sep]
        for label, values in self._rows_for_export:
            clean_vals = [" / ".join(v.splitlines()).replace("|", "/") for v in values]
            lines.append(f"| {label} | " + " | ".join(clean_vals) + " |")
        if cb := QApplication.clipboard():
            cb.setText("\n".join(lines))
            self._btn_copy_md.setText("✓ Skopiowano Markdown")

    def _send_to_arena(self, ids: list[int]) -> None:
        self.send_to_arena_ids = list(ids)
        self.accept()

    def _row_header(self, text: str) -> QLabel:
        lbl = set_plain_text_format(QLabel(text))
        lbl.setProperty("muted", True)
        lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; padding: 6px 4px; background: transparent;")
        lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        return lbl

    def _arena_cell(self, p: Perfume) -> str:
        st = self._arena_stats.get(int(p.id)) if p.id is not None else None
        if st is None or st.sessions_count == 0:
            return "Nietestowany w Arenie"
        return f"#{st.rank_index} · {st.display_score} pkt\nPewność {st.confidence_pct}% · Winrate {st.winrate_pct:.0f}% ({st.sessions_count} test.)"

    def _ratings_cell(self, p: Perfume) -> str:
        parts: list[str] = []
        if p.tier:
            parts.append(f"Tier {p.tier}")
        if p.user_rating > 0:
            parts.append(f"Moja: {p.user_rating:.1f}/10")
        if p.metrics.fragrantica_rating is not None and p.metrics.fragrantica_rating > 0:
            parts.append(f"Fragr.: {p.metrics.fragrantica_rating:.2f}/5")
        if p.metrics.parfumo_scent is not None:
            parts.append(f"Parfumo: {p.metrics.parfumo_scent:.1f}/10")
        return "\n".join(parts) if parts else "—"

    def _longevity_cell(self, p: Perfume) -> str:
        base = _best_longevity_str(p)
        meas = self._measured_longevity.get(int(p.id)) if p.id is not None else None
        if meas is not None:
            return f"🕒 Twoja: ~{meas:.1f} h\n{base}"
        return base

    def _accords_cell(self, p: Perfume, common_accords: set[str]) -> str:
        if not p.accords:
            return "—"
        out: list[str] = []
        for a in p.accords[:6]:
            prefix = "✦ " if a.name.strip().casefold() in common_accords else "• "
            out.append(f"{prefix}{a.name} ({a.percentage:.0f}%)")
        return "\n".join(out)
