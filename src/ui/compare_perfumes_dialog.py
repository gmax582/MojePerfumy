"""Porównywarka 2–4 zapachów obok siebie (Side-by-Side Comparison Matrix)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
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

from src.models import (
    LIST_TYPE_LABELS,
    Perfume,
    effective_offer_price_per_100ml,
    effective_perfumehub_price_per_100ml,
    parse_price_pln,
    parse_volume_ml,
)
from src.ranking_engine import PerfumeRatingStats
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import PixmapCache, copy_text_with_button_feedback, set_plain_text_format


def _best_longevity_str(p: Perfume) -> str:
    if p.metrics.parfumo_longevity is not None:
        return f"{p.metrics.parfumo_longevity:.1f} / 10 (Parfumo)"
    if p.metrics.longevity_score_5 is not None and p.metrics.longevity_score_5 > 0:
        eq10 = p.metrics.effective_longevity_10()
        eq_part = f" ≈{eq10:.1f}/10" if eq10 is not None else ""
        return f"{p.metrics.longevity_score_5:.1f} / 5 (Fragr.{eq_part})"
    return "—"


def _best_sillage_str(p: Perfume) -> str:
    if p.metrics.parfumo_sillage is not None:
        return f"{p.metrics.parfumo_sillage:.1f} / 10 (Parfumo)"
    if p.metrics.sillage_score_5 is not None and p.metrics.sillage_score_5 > 0:
        eq10 = p.metrics.effective_sillage_10()
        eq_part = f" ≈{eq10:.1f}/10" if eq10 is not None else ""
        return f"{p.metrics.sillage_score_5:.1f} / 5 (Fragr.{eq_part})"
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
    own_pr = parse_price_pln(p.price)
    own_vol = parse_volume_ml(p.volume)
    if p.price:
        if own_pr is not None and own_vol is not None and own_vol > 0:
            own_per100 = (own_pr / own_vol) * 100.0
            parts.append(f"{p.price.strip()} ({own_per100:.0f} zł / 100 ml)")
        else:
            parts.append(p.price.strip())
    ph_per100 = effective_perfumehub_price_per_100ml(p.metrics)
    if ph_per100 is not None:
        prefix = "PH: " if parts else ""
        parts.append(f"{prefix}{ph_per100:.0f} zł / 100 ml")
    return " · ".join(parts) if parts else "—"


class ComparePerfumesDialog(QDialog):
    """Wyświetla 2–4 wybrane perfumy obok siebie z podświetleniem wspólnych akordów, nut i liderów."""

    def __init__(
        self,
        perfumes: Sequence[Perfume],
        *,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        avg_longevity_hours: dict[int, float] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._truncated_count = max(0, len(perfumes) - 4)
        self._perfumes = list(perfumes)[:4]
        self._arena_stats = arena_stats_by_id or {}
        self._measured_longevity = avg_longevity_hours or {}
        self._on_jump_perfume = on_jump_perfume
        self._palette = palette
        self.send_to_arena_ids: list[int] = []
        self._rows_for_export: list[tuple[str, list[str]]] = []
        self._diff_row_widgets: list[tuple[bool, list[QWidget]]] = []
        self.setWindowTitle(f"⚖️ Porównanie zapachów ({len(self._perfumes)})")
        self.resize(min(1180, 310 * max(2, len(self._perfumes)) + 160), 700)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        hdr = QLabel(f"⚖️ Porównanie {len(self._perfumes)} zapachów obok siebie")
        hdr.setProperty("sectionTitle", True)
        self._chk_only_diff = QCheckBox("Tylko różnice")
        self._chk_only_diff.toggled.connect(self._apply_only_diff)
        top.addWidget(hdr, 1)
        top.addWidget(self._chk_only_diff)
        root.addLayout(top)

        if getattr(self, "_truncated_count", 0) > 0:
            trunc_lbl = set_plain_text_format(
                QLabel(f"⚠ Porównywarka obsługuje maksymalnie 4 zapachy — pominięto {self._truncated_count} dodatkowe zaznaczone pozycje.")
            )
            trunc_lbl.setStyleSheet(f"font-size: 11px; color: {self._palette.warning}; background: transparent;")
            root.addWidget(trunc_lbl)

        # Wspólne akordy i nuty z zachowaniem oryginalnej wielkości liter
        accord_counts: Counter[str] = Counter()
        accord_display: dict[str, str] = {}
        for p in self._perfumes:
            seen_local: set[str] = set()
            for a in p.accords:
                clean = a.name.strip()
                if clean:
                    k = clean.casefold()
                    accord_display.setdefault(k, clean)
                    seen_local.add(k)
            accord_counts.update(seen_local)
        common_accords = {k for k, cnt in accord_counts.items() if cnt >= 2}

        note_counts: Counter[str] = Counter()
        note_display: dict[str, str] = {}
        for p in self._perfumes:
            seen_n: set[str] = set()
            for n in p.notes.all_notes():
                clean = n.strip()
                if clean:
                    k = clean.casefold()
                    note_display.setdefault(k, clean)
                    seen_n.add(k)
            note_counts.update(seen_n)
        common_notes = {k for k, cnt in note_counts.items() if cnt >= 2}

        self._common_accords_display = [accord_display[k] for k in sorted(common_accords)]
        self._common_notes_display = [note_display[k] for k in sorted(common_notes)]
        if common_accords or common_notes:
            comm_parts: list[str] = []
            if common_accords:
                comm_parts.append("✦ Wspólne akordy: " + ", ".join(self._common_accords_display))
            if common_notes:
                more_cnt = max(0, len(self._common_notes_display) - 12)
                more_sfx = f" (+{more_cnt} więcej)" if more_cnt else ""
                comm_parts.append("✦ Wspólne nuty: " + ", ".join(self._common_notes_display[:12]) + more_sfx)
            comm_lbl = set_plain_text_format(QLabel("\n".join(comm_parts)))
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

        # Wiersz 0: Miniatury, nazwy i kontekst listy/formy/poziomu
        grid.addWidget(self._row_header("Perfum"), 0, 0)
        for idx, p in enumerate(self._perfumes, start=1):
            card = QFrame()
            card.setProperty("card", "true")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 10, 10, 10)
            cl.setSpacing(5)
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

            scope_lbl = f"Sklep: {p.shop_name}" if (p.list_type == "shop" and p.shop_name) else LIST_TYPE_LABELS.get(p.list_type, p.list_type)
            ctx_parts = [x for x in (scope_lbl, p.item_kind, f"{p.remaining_pct}%" if (p.list_type == "owned" and p.remaining_pct is not None) else "") if x]
            c_lbl = set_plain_text_format(QLabel(" · ".join(ctx_parts)))
            c_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            c_lbl.setStyleSheet(f"font-size: 10.5px; font-weight: 600; color: {self._palette.blue}; background: transparent;")
            cl.addWidget(c_lbl)

            sub_parts = [x for x in (p.brand, p.concentration, p.release_year, p.volume) if x]
            if sub_parts:
                s_lbl = set_plain_text_format(QLabel(" · ".join(sub_parts)))
                s_lbl.setProperty("muted", True)
                s_lbl.setWordWrap(True)
                s_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                s_lbl.setStyleSheet("font-size: 10.5px; background: transparent;")
                cl.addWidget(s_lbl)
            p_link = p.primary_link
            has_jump = self._on_jump_perfume is not None and p.id is not None
            if has_jump or p_link:
                act_row = QHBoxLayout()
                act_row.setSpacing(4)
                act_row.addStretch()
                if has_jump:
                    btn_jmp = QPushButton("👁 Pokaż")
                    btn_jmp.setProperty("variant", "ghost")
                    btn_jmp.setToolTip("Przejdź do tego zapachu w aplikacji")
                    btn_jmp.setStyleSheet("font-size: 10px; padding: 1px 6px;")
                    btn_jmp.clicked.connect(lambda _=False, pid=int(p.id): self._jump_to_perfume(pid))  # type: ignore[arg-type]
                    act_row.addWidget(btn_jmp)
                if p_link:
                    from src.enrichment import open_external_url  # noqa: PLC0415

                    btn_lnk = QPushButton("↗ Link")
                    btn_lnk.setProperty("variant", "ghost")
                    btn_lnk.setToolTip(p_link)
                    btn_lnk.setStyleSheet("font-size: 10px; padding: 1px 6px;")
                    btn_lnk.clicked.connect(lambda _=False, u=p_link: open_external_url(u))
                    act_row.addWidget(btn_lnk)
                act_row.addStretch()
                cl.addLayout(act_row)
            if len(self._perfumes) > 2:
                btn_rm = QPushButton("✕ Usuń z porównania")
                btn_rm.setProperty("variant", "ghost")
                btn_rm.setStyleSheet("font-size: 10px; padding: 1px 6px;")
                btn_rm.clicked.connect(lambda _=False, rm_idx=idx - 1: self._remove_at_index(rm_idx))
                cl.addWidget(btn_rm)
            grid.addWidget(card, 0, idx)

        rows: list[tuple[str, list[str]]] = [
            ("⚔️ Arena Testów", [self._arena_cell(p) for p in self._perfumes]),
            ("👤 Moja ocena / Tier", [self._user_rating_cell(p) for p in self._perfumes]),
            ("🌐 Ocena społeczności", [self._community_rating_cell(p) for p in self._perfumes]),
            ("💰 Cena", [self._price_cell(p) for p in self._perfumes]),
            ("⏱ Trwałość", [self._longevity_cell(p) for p in self._perfumes]),
            ("📡 Projekcja", [_best_sillage_str(p) for p in self._perfumes]),
            ("🌦 Pory roku", [_seasons_str(p) for p in self._perfumes]),
            ("🎨 Główne akordy", [self._accords_cell(p, common_accords) for p in self._perfumes]),
            ("🍋 Nuty głowy", [self._notes_cell(p.notes.top, common_notes) for p in self._perfumes]),
            ("💐 Nuty serca", [self._notes_cell(p.notes.middle, common_notes) for p in self._perfumes]),
            ("🪵 Nuty bazy", [self._notes_cell(p.notes.base, common_notes) for p in self._perfumes]),
            ("👃 Perfumiarz", [p.perfumer or "—" for p in self._perfumes]),
            ("🌿 Rodzina", [(f"{p.family} / {p.subfamily}" if p.subfamily else p.family) or "—" for p in self._perfumes]),
            ("⚧ Płeć", [p.gender or "—" for p in self._perfumes]),
            ("🏷 Tagi", [", ".join(p.user_tags) if p.user_tags else "—" for p in self._perfumes]),
        ]
        if any(p.notes.general for p in self._perfumes):
            rows.append(("🌿 Nuty (ogólne)", [self._notes_cell(p.notes.general, common_notes) for p in self._perfumes]))

        self._rows_for_export = list(rows)
        winner_cols = self._compute_winners()

        self._winner_cols = winner_cols

        for r_idx, (label, values) in enumerate(rows, start=1):
            hdr_w = self._row_header(label)
            grid.addWidget(hdr_w, r_idx, 0)
            row_widgets: list[QWidget] = [hdr_w]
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
                row_widgets.append(cell)
            is_same = len({v.strip() for v in values}) <= 1
            self._diff_row_widgets.append((is_same, row_widgets))

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        btns = QHBoxLayout()
        self._btn_copy_md = QPushButton("📋 Kopiuj tabelę (Markdown)")
        self._btn_copy_md.clicked.connect(self._copy_markdown_table)
        btns.addWidget(self._btn_copy_md)

        arena_ids = [
            int(p.id)
            for p in self._perfumes
            if p.id is not None and p.list_type in ("owned", "wishlist")
        ]
        skipped_shop = sum(1 for p in self._perfumes if p.list_type == "shop")
        if len(arena_ids) >= 2:
            btn_label = (
                f"⚔️ Przetestuj {len(arena_ids)} z Kolekcji/Życzeń w Arenie"
                if skipped_shop
                else "⚔️ Przetestuj tę grupę w Arenie"
            )
            btn_arena = QPushButton(btn_label)
            if skipped_shop:
                btn_arena.setToolTip("Oferty sklepowe zostaną pominięte — Arena obsługuje Kolekcję i Listę Życzeń.")
            btn_arena.clicked.connect(lambda: self._send_to_arena(arena_ids))
            btns.addWidget(btn_arena)
        elif skipped_shop:
            btn_arena = QPushButton("⚔️ Przetestuj tę grupę w Arenie")
            btn_arena.setEnabled(False)
            btn_arena.setToolTip("Arena Testów obsługuje tylko pozycje z Kolekcji i Listy Życzeń (wymagane min. 2).")
            btns.addWidget(btn_arena)

        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.setProperty("variant", "primary")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _compute_winners(self) -> dict[str, set[int]]:
        winners: dict[str, set[int]] = {}
        arena_vals = [
            (
                self._arena_stats[int(p.id)].display_score
                if (p.id is not None and int(p.id) in self._arena_stats and self._arena_stats[int(p.id)].sessions_count > 0)
                else None
            )
            for p in self._perfumes
        ]
        if sum(1 for v in arena_vals if v is not None) >= 2:
            mx = max(v for v in arena_vals if v is not None)
            winners["⚔️ Arena Testów"] = {i + 1 for i, v in enumerate(arena_vals) if v == mx}

        price_entries = [self._price_val_with_source(p) for p in self._perfumes]
        valid_prices = [(v, src) for v, src in price_entries if v is not None]
        if len(valid_prices) >= 2:
            sources_present = {src for _v, src in valid_prices}
            if len(sources_present) == 1:
                mn = min(v for v, _s in valid_prices)
                winners["💰 Cena"] = {i + 1 for i, (v, _s) in enumerate(price_entries) if v == mn}

        # Trwałość: użyj zmierzonych godzin gdy wszystkie mające dane mają pomiar; w przeciwnym razie nie wykluczaj Fragrantica/Parfumo
        meas_vals = [self._measured_longevity.get(int(p.id)) if p.id is not None else None for p in self._perfumes]
        lon_vals = [p.metrics.effective_longevity_10() for p in self._perfumes]
        has_any_lon = [m is not None or lon is not None for m, lon in zip(meas_vals, lon_vals, strict=False)]
        if sum(1 for m in meas_vals if m is not None) >= 2 and all(
            (m is not None) for m, any_l in zip(meas_vals, has_any_lon, strict=False) if any_l
        ):
            mx_m = max(v for v in meas_vals if v is not None)
            winners["⏱ Trwałość"] = {i + 1 for i, v in enumerate(meas_vals) if v == mx_m}
        elif sum(1 for v in lon_vals if v is not None) >= 2:
            mx_l = max(v for v in lon_vals if v is not None)
            winners["⏱ Trwałość"] = {i + 1 for i, v in enumerate(lon_vals) if v == mx_l}

        sil_vals = [p.metrics.effective_sillage_10() for p in self._perfumes]
        if sum(1 for v in sil_vals if v is not None) >= 2:
            mx_s = max(v for v in sil_vals if v is not None)
            winners["📡 Projekcja"] = {i + 1 for i, v in enumerate(sil_vals) if v == mx_s}

        user_vals = [p.user_rating if p.user_rating > 0 else None for p in self._perfumes]
        if sum(1 for v in user_vals if v is not None) >= 2:
            mx_u = max(v for v in user_vals if v is not None)
            winners["👤 Moja ocena / Tier"] = {i + 1 for i, v in enumerate(user_vals) if v == mx_u}

        comm_vals = [p.metrics.smart_community_score() for p in self._perfumes]
        if sum(1 for v in comm_vals if v is not None) >= 2:
            mx_c = max(v for v in comm_vals if v is not None)
            winners["🌐 Ocena społeczności"] = {i + 1 for i, v in enumerate(comm_vals) if v == mx_c}

        return winners

    def _apply_only_diff(self, only_diff: bool) -> None:
        for is_same, widgets in self._diff_row_widgets:
            hide = only_diff and is_same
            for w in widgets:
                w.setVisible(not hide)

    def _jump_to_perfume(self, perfume_id: int) -> None:
        if self._on_jump_perfume is not None:
            self._on_jump_perfume(perfume_id)
            self.accept()

    def _remove_at_index(self, idx: int) -> None:
        if len(self._perfumes) <= 2 or not (0 <= idx < len(self._perfumes)):
            return
        keep_only_diff = hasattr(self, "_chk_only_diff") and self._chk_only_diff.isChecked()
        remaining = [p for i, p in enumerate(self._perfumes) if i != idx]
        self._perfumes = remaining
        self._truncated_count = max(0, self._truncated_count + 1) if self._truncated_count > 0 else 0
        # Przebuduj dialog zaktualizowaną listą
        old_layout = self.layout()
        if old_layout is not None:
            from PySide6.QtWidgets import QWidget as _QW  # noqa: PLC0415

            _tmp = _QW()
            _tmp.setLayout(old_layout)
            _tmp.deleteLater()
        self._diff_row_widgets = []
        self.setWindowTitle(f"⚖️ Porównanie zapachów ({len(self._perfumes)})")
        self._build_ui()
        if keep_only_diff and hasattr(self, "_chk_only_diff"):
            self._chk_only_diff.setChecked(True)

    def _copy_markdown_table(self) -> None:
        lines: list[str] = []
        if getattr(self, "_common_accords_display", None):
            lines.append("**Wspólne akordy:** " + ", ".join(self._common_accords_display))
        if getattr(self, "_common_notes_display", None):
            more_cnt = max(0, len(self._common_notes_display) - 12)
            more_sfx = f" (+{more_cnt} więcej)" if more_cnt else ""
            lines.append("**Wspólne nuty:** " + ", ".join(self._common_notes_display[:12]) + more_sfx)
        if lines:
            lines.append("")
        hdr = (
            "| Cecha | "
            + " | ".join(
                " ".join(p.display_title.splitlines()).replace("|", "/")
                for p in self._perfumes
            )
            + " |"
        )
        sep = "|---|" + "|".join("---" for _ in self._perfumes) + "|"
        lines.extend([hdr, sep])
        only_diff = hasattr(self, "_chk_only_diff") and self._chk_only_diff.isChecked()
        w_cols = getattr(self, "_winner_cols", {})
        for label, values in self._rows_for_export:
            if only_diff and len({v.strip() for v in values}) <= 1:
                continue
            row_w = w_cols.get(label, set())
            clean_vals = [
                ("🏆 " if (c_i in row_w and v != "—") else "") + " / ".join(v.splitlines()).replace("|", "/")
                for c_i, v in enumerate(values, start=1)
            ]
            lines.append(f"| {label} | " + " | ".join(clean_vals) + " |")
        copy_text_with_button_feedback(
            self._btn_copy_md,
            "\n".join(lines),
            feedback_text="✓ Skopiowano Markdown",
            reset_text="📋 Kopiuj tabelę (Markdown)",
        )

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

    @staticmethod
    def _price_val_with_source(p: Perfume) -> tuple[float | None, str]:
        own_pr = parse_price_pln(p.price)
        own_vol = parse_volume_ml(p.volume)
        if own_pr is not None and own_pr > 0 and own_vol is not None and own_vol > 0:
            return round((own_pr / own_vol) * 100.0, 2), "own"
        ph_p100 = effective_perfumehub_price_per_100ml(p.metrics)
        if ph_p100 is not None and ph_p100 > 0:
            return round(float(ph_p100), 2), "ph"
        eff = effective_offer_price_per_100ml(p)
        return (round(float(eff), 2), "own") if eff is not None else (None, "")

    @staticmethod
    def _price_cell(p: Perfume) -> str:
        base = _price_str(p)
        if base == "—":
            return base
        own_pr = parse_price_pln(p.price)
        ph_p100 = effective_perfumehub_price_per_100ml(p.metrics)
        if own_pr is not None and own_pr > 0 and ph_p100 is None:
            return f"{base}\n(źródło: własna)"
        if (own_pr is None or own_pr <= 0) and ph_p100 is not None:
            return f"{base}\n(źródło: szac. PH)"
        return base

    @staticmethod
    def _user_rating_cell(p: Perfume) -> str:
        parts: list[str] = []
        if p.tier:
            parts.append(f"Tier {p.tier}")
        if p.user_rating > 0:
            parts.append(f"Moja: {p.user_rating:.1f}/10")
        return "\n".join(parts) if parts else "—"

    @staticmethod
    def _community_rating_cell(p: Perfume) -> str:
        parts: list[str] = []
        if p.metrics.fragrantica_rating is not None and p.metrics.fragrantica_rating > 0:
            parts.append(f"Fragr.: {p.metrics.fragrantica_rating:.2f}/5")
        if p.metrics.parfumo_scent is not None:
            parts.append(f"Parfumo: {p.metrics.parfumo_scent:.1f}/10")
        return "\n".join(parts) if parts else "—"

    def _ratings_cell(self, p: Perfume) -> str:
        parts = [x for x in (self._user_rating_cell(p), self._community_rating_cell(p)) if x != "—"]
        return "\n".join(parts) if parts else "—"

    def _longevity_cell(self, p: Perfume) -> str:
        base = _best_longevity_str(p)
        meas = self._measured_longevity.get(int(p.id)) if p.id is not None else None
        if meas is not None:
            return f"🕒 Twoja: ~{meas:.1f} h\n{base}"
        return base

    @staticmethod
    def _notes_cell(notes: Sequence[str], common_notes: set[str]) -> str:
        if not notes:
            return "—"
        return ", ".join(f"✦ {n}" if n.strip().casefold() in common_notes else n for n in notes)

    def _accords_cell(self, p: Perfume, common_accords: set[str]) -> str:
        if not p.accords:
            return "—"
        out: list[str] = []
        shown_keys: set[str] = set()
        for a in p.accords[:6]:
            key = a.name.strip().casefold()
            shown_keys.add(key)
            prefix = "✦ " if key in common_accords else "• "
            out.append(f"{prefix}{a.name} ({a.percentage:.0f}%)")
        hidden_cnt = 0
        for a in p.accords[6:]:
            key = a.name.strip().casefold()
            if key in common_accords and key not in shown_keys:
                shown_keys.add(key)
                out.append(f"✦ {a.name} ({a.percentage:.0f}%)")
            elif key not in shown_keys:
                hidden_cnt += 1
        if hidden_cnt:
            out.append(f"… (+{hidden_cnt} więcej)")
        return "\n".join(out)
