"""Dialog „🧹 Przegląd kolekcji — co sprzedać lub oddać?” (Declutter & Rotation)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import normalize_search_text, parse_search_query
from src.declutter_analyzer import DeclutterCandidate, analyze_collection_declutter, estimate_perfume_value_pln
from src.models import SAMPLE_KIND_KEYS, Perfume
from src.ranking_engine import PerfumeRatingStats
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import FlowLayout, clear_layout_widgets, set_plain_text_format, show_plain_message


class DeclutterDialog(QDialog):
    """Wskazuje zapachy zdublowane, zapomniane i nisko oceniane w Arenie z szybkimi akcjami."""

    def __init__(
        self,
        owned_perfumes: Sequence[Perfume],
        *,
        last_worn_at: dict[int, str] | None = None,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        on_toggle_sell_tag: Callable[[int], bool] | None = None,
        on_open_decant_studio: Callable[[], None] | None = None,
        on_dispose_bottle: Callable[[Perfume], bool] | None = None,
        on_bulk_create_decant_drafts: Callable[[list[int]], None] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        settings_key: str = "declutter_prefs",
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🧹 Przegląd kolekcji — Co sprzedać lub oddać?")
        self.resize(820, 580)
        self._owned = list(owned_perfumes)
        self._last_worn = last_worn_at or {}
        self._arena_stats = arena_stats_by_id or {}
        self._on_toggle_sell_tag = on_toggle_sell_tag
        self._on_open_decant_studio = on_open_decant_studio
        self._on_dispose_bottle = on_dispose_bottle
        self._on_bulk_create_decant_drafts = on_bulk_create_decant_drafts
        self._get_setting_cb = get_setting_cb
        self._set_setting_cb = set_setting_cb
        self._settings_key = settings_key
        self._loading_prefs = False
        self._palette = palette
        self._sell_tagged_ids: set[int] = {
            int(p.id) for p in self._owned if p.id is not None and "Do sprzedaży" in (p.user_tags or [])
        }
        self._est_price_by_id: dict[int, float] = {}
        self._tag_buttons: dict[int, list[QPushButton]] = {}
        self._visible_by_key: dict[str, list[DeclutterCandidate]] = {"redundant": [], "forgotten": [], "low_arena": []}
        self._bulk_undo_stack: list[list[int]] = []
        self._expanded_sections: set[str] = set()
        self.action_result: tuple[str, int] | None = None  # ("tag_sell" | "arena" | "jump", perfume_id)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self._refresh)
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(2000)
        self._copy_reset_timer.timeout.connect(self._update_copy_sell_button)
        self._build_ui()
        self._load_prefs()
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🧹 Przegląd kolekcji (Declutter & Rotation)")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        top_wrap = QWidget()
        top = FlowLayout(top_wrap, margin=0, h_spacing=8, v_spacing=6)
        top.addWidget(QLabel("Próg zapomnianych:"))
        self._days_spin = QSpinBox()
        self._days_spin.setRange(14, 365)
        self._days_spin.setValue(60)
        self._days_spin.setSuffix(" dni")
        self._days_spin.valueChanged.connect(self._on_prefs_changed)
        top.addWidget(self._days_spin)
        self._search_edit = QLineEdit()
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setPlaceholderText("🔎 Filtruj (bez diakrytyków, -wyklucz)...")
        self._search_edit.setMinimumWidth(190)
        self._search_edit.setMaximumWidth(240)
        self._search_edit.textChanged.connect(lambda _t: self._search_timer.start())
        self._kind_filter_combo = QComboBox()
        self._kind_filter_combo.addItem("Forma: wszystkie", "all")
        self._kind_filter_combo.addItem("Pełne flakony (>10 ml)", "bottles")
        self._kind_filter_combo.addItem("Odlewki / próbki", "samples")
        self._kind_filter_combo.currentIndexChanged.connect(self._refresh)
        self._sort_combo = QComboBox()
        self._sort_combo.addItem("Sortowanie: domyślnie", "")
        self._sort_combo.addItem("Najwyższy odzysk zł", "value_desc")
        self._sort_combo.addItem("Najniższy odzysk zł", "value_asc")
        self._sort_combo.addItem("Alfabetycznie A→Z", "alpha")
        self._sort_combo.currentIndexChanged.connect(self._on_prefs_changed)
        self._resale_pct_spin = QSpinBox()
        self._resale_pct_spin.setRange(30, 100)
        self._resale_pct_spin.setSingleStep(5)
        self._resale_pct_spin.setValue(70)
        self._resale_pct_spin.setPrefix("Wycena: ")
        self._resale_pct_spin.setSuffix("%")
        self._resale_pct_spin.setToolTip("Procent szacowanej wartości rynkowej używany do wyceny ogłoszenia sprzedaży")
        self._resale_pct_spin.valueChanged.connect(self._on_prefs_changed)
        self._chk_hide_tagged = QCheckBox("Ukryj już „Do sprzedaży”")
        self._chk_hide_tagged.toggled.connect(self._on_prefs_changed)
        top.addWidget(self._search_edit)
        top.addWidget(self._kind_filter_combo)
        top.addWidget(self._sort_combo)
        top.addWidget(self._resale_pct_spin)
        top.addWidget(self._chk_hide_tagged)
        root.addWidget(top_wrap)
        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setProperty("muted", True)
        self._summary_lbl.setWordWrap(True)
        root.addWidget(self._summary_lbl)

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
        self._tabs.currentChanged.connect(lambda _i: self._sync_bulk_button_labels())
        root.addWidget(self._tabs, 1)

        btn_row = QHBoxLayout()
        self._btn_bulk_tag = QPushButton("🏷️ Oznacz widoczne")
        self._btn_bulk_tag.setAutoDefault(False)
        self._btn_bulk_tag.setEnabled(self._on_toggle_sell_tag is not None)
        self._btn_bulk_tag.clicked.connect(lambda: self._bulk_set_visible_sell_tag(True))
        self._btn_bulk_untag = QPushButton("Zdejmij z widocznych")
        self._btn_bulk_untag.setAutoDefault(False)
        self._btn_bulk_untag.setEnabled(self._on_toggle_sell_tag is not None)
        self._btn_bulk_untag.clicked.connect(lambda: self._bulk_set_visible_sell_tag(False))
        self._btn_bulk_undo = QPushButton("↩ Cofnij")
        self._btn_bulk_undo.setAutoDefault(False)
        self._btn_bulk_undo.hide()
        self._btn_bulk_undo.clicked.connect(self._undo_bulk_tag)
        self._btn_copy_sell = QPushButton("📋 Kopiuj listę „Do sprzedaży”")
        self._btn_copy_sell.setAutoDefault(False)
        self._btn_copy_sell.setToolTip(
            "Kopiuje wszystkie zapachy oznaczone tagiem „Do sprzedaży” jako gotową listę ogłoszeniową"
        )
        self._btn_copy_sell.clicked.connect(self._on_copy_sell_list)
        self._btn_copy_sell_csv = QPushButton("CSV")
        self._btn_copy_sell_csv.setAutoDefault(False)
        self._btn_copy_sell_csv.setToolTip("Kopiuje listę „Do sprzedaży” w formacie CSV (separator ;)")
        self._btn_copy_sell_csv.clicked.connect(self._on_copy_sell_csv)
        btn_row.addWidget(self._btn_bulk_tag)
        btn_row.addWidget(self._btn_bulk_untag)
        btn_row.addWidget(self._btn_bulk_undo)
        btn_row.addWidget(self._btn_copy_sell)
        btn_row.addWidget(self._btn_copy_sell_csv)
        if self._on_bulk_create_decant_drafts is not None:
            self._btn_bulk_stragan = QPushButton("🧪 Utwórz oferty w Straganie (0)")
            self._btn_bulk_stragan.setAutoDefault(False)
            self._btn_bulk_stragan.setToolTip(
                "Dla flakonów oznaczonych tagiem „Do sprzedaży” tworzy szkice ofert w Straganie i otwiera Decant Studio"
            )
            self._btn_bulk_stragan.clicked.connect(self._on_bulk_stragan_clicked)
            btn_row.addWidget(self._btn_bulk_stragan)
        if self._on_open_decant_studio is not None:
            btn_dec = QPushButton("🧪 Stragan")
            btn_dec.setAutoDefault(False)
            btn_dec.setToolTip("Otwórz Stragan Odlewek")
            btn_dec.clicked.connect(self._open_decant_studio)
            btn_row.addWidget(btn_dec)
        btn_row.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.reject)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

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
            if isinstance(data.get("days"), int):
                self._days_spin.setValue(max(14, min(365, data["days"])))
            if isinstance(data.get("resale_pct"), int):
                self._resale_pct_spin.setValue(max(30, min(100, data["resale_pct"])))
            if isinstance(data.get("hide_tagged"), bool):
                self._chk_hide_tagged.setChecked(data["hide_tagged"])
            if isinstance(data.get("sort"), str):
                idx = self._sort_combo.findData(data["sort"])
                if idx >= 0:
                    self._sort_combo.setCurrentIndex(idx)
        finally:
            self._loading_prefs = False

    def _on_prefs_changed(self) -> None:
        if self._loading_prefs:
            return
        if self._set_setting_cb is not None:
            payload = {
                "days": int(self._days_spin.value()),
                "resale_pct": int(self._resale_pct_spin.value()),
                "hide_tagged": bool(self._chk_hide_tagged.isChecked()),
                "sort": str(self._sort_combo.currentData() or ""),
            }
            self._set_setting_cb(self._settings_key, json.dumps(payload))
        self._refresh()

    def _open_decant_studio(self) -> None:
        if self._on_open_decant_studio is not None:
            cb = self._on_open_decant_studio
            self.accept()
            cb()

    def _resale_ratio(self) -> float:
        return (float(self._resale_pct_spin.value()) / 100.0) if hasattr(self, "_resale_pct_spin") else 0.7

    def _estimate_recovery(self, p: Perfume, fallback: float | None = None) -> float | None:
        val = estimate_perfume_value_pln(p, include_remaining_pct=True)
        if val is not None and val > 0:
            raw_est = round(val * self._resale_ratio(), 0)
            kind_low = (p.item_kind or "").strip().casefold()
            is_sample = kind_low in SAMPLE_KIND_KEYS
            return max(1.0, raw_est) if is_sample else max(10.0, raw_est)
        if fallback is not None and fallback > 0:
            return round(fallback * (self._resale_ratio() / 0.7), 0)
        return None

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
                if c.perfume.id is not None:
                    est = self._estimate_recovery(c.perfume, c.estimated_recovery_pln)
                    if est is not None and est > 0:
                        self._est_price_by_id[int(c.perfume.id)] = float(est)

        self._tag_buttons.clear()
        vis_red = self._fill_section("redundant", report.redundant)
        vis_for = self._fill_section("forgotten", report.forgotten)
        vis_low = self._fill_section("low_arena", report.low_arena)
        is_flt = bool(
            (hasattr(self, "_search_edit") and self._search_edit.text().strip())
            or (hasattr(self, "_chk_hide_tagged") and self._chk_hide_tagged.isChecked())
        )

        def _cnt_lbl(vis: int, tot: int) -> str:
            return f"{vis}/{tot}" if is_flt else str(tot)

        seen_pids: set[int] = set()
        vis_total_est = 0.0
        for group in (vis_red, vis_for, vis_low):
            for c in group:
                if c.perfume.id is not None and int(c.perfume.id) not in seen_pids:
                    seen_pids.add(int(c.perfume.id))
                    vis_total_est += self._est_price_by_id.get(int(c.perfume.id), 0.0)
        rec_txt = f" · Szacowany odzysk: ~{vis_total_est:.0f} zł" if vis_total_est > 0 else ""
        self._summary_lbl.setText(
            f"Zdublowane: {_cnt_lbl(len(vis_red), len(report.redundant))} · "
            f"Zapomniane: {_cnt_lbl(len(vis_for), len(report.forgotten))} · "
            f"Nisko: {_cnt_lbl(len(vis_low), len(report.low_arena))}{rec_txt}"
        )
        self._tabs.setTabText(0, f"🧬 Zdublowane DNA ({_cnt_lbl(len(vis_red), len(report.redundant))})")
        self._tabs.setTabText(1, f"🕰️ Zapomniane ({_cnt_lbl(len(vis_for), len(report.forgotten))})")
        self._tabs.setTabText(2, f"📉 Nisko w Arenie ({_cnt_lbl(len(vis_low), len(report.low_arena))})")
        self._sync_bulk_button_labels()
        self._update_copy_sell_button()

    def _sync_bulk_button_labels(self) -> None:
        if not hasattr(self, "_btn_bulk_tag"):
            return
        sec_key = self._active_section_key()
        vis = self._visible_by_key.get(sec_key, [])
        cnt = len({int(c.perfume.id) for c in vis if c.perfume.id is not None})
        self._btn_bulk_tag.setText(f"🏷️ Oznacz dopasowane ({cnt})" if cnt else "🏷️ Oznacz dopasowane")
        self._btn_bulk_untag.setText(f"Zdejmij z dopasowanych ({cnt})" if cnt else "Zdejmij z dopasowanych")

    def _filter_candidates(self, items: Sequence[DeclutterCandidate]) -> list[DeclutterCandidate]:
        raw_q = self._search_edit.text() if hasattr(self, "_search_edit") else ""
        inc, exc = parse_search_query(raw_q)
        kind_flt = str(self._kind_filter_combo.currentData() or "all") if hasattr(self, "_kind_filter_combo") else "all"
        hide_tagged = hasattr(self, "_chk_hide_tagged") and self._chk_hide_tagged.isChecked()
        out: list[DeclutterCandidate] = []
        for c in items:
            pid = int(c.perfume.id or 0)
            if hide_tagged and pid in self._sell_tagged_ids:
                continue
            if kind_flt != "all":
                from src.models import parse_volume_ml  # noqa: PLC0415

                k_low = (c.perfume.item_kind or "").strip().casefold()
                vol_ml = parse_volume_ml(c.perfume.volume or "")
                is_sample = k_low in SAMPLE_KIND_KEYS or (vol_ml is not None and vol_ml <= 10.0)
                if kind_flt == "samples" and not is_sample:
                    continue
                if kind_flt == "bottles" and is_sample:
                    continue
            if inc or exc:
                hay = normalize_search_text(f"{c.perfume.display_title} {c.reason}")
                if any(tok not in hay for tok in inc) or any(tok in hay for tok in exc):
                    continue
            out.append(c)
        sort_key = str(self._sort_combo.currentData() or "") if hasattr(self, "_sort_combo") else ""
        if sort_key == "value_desc":
            out.sort(key=lambda c: -(self._est_price_by_id.get(int(c.perfume.id or 0), -1.0)))
        elif sort_key == "value_asc":
            out.sort(key=lambda c: (self._est_price_by_id.get(int(c.perfume.id or 0), 1e9)))
        elif sort_key == "alpha":
            out.sort(key=lambda c: normalize_search_text(c.perfume.display_title))
        return out

    def _expand_section(self, key: str) -> None:
        self._expanded_sections.add(key)
        self._refresh()

    def _fill_section(self, key: str, items: Sequence[DeclutterCandidate]) -> list[DeclutterCandidate]:
        box = self._boxes[key]
        clear_layout_widgets(box)
        filtered = self._filter_candidates(items)
        self._visible_by_key[key] = filtered
        if not filtered:
            lbl = QLabel("Brak kandydatów w tej kategorii — Twoja kolekcja wygląda świetnie!")
            lbl.setProperty("muted", True)
            box.addWidget(lbl)
            box.addStretch()
            return filtered
        show_all = key in self._expanded_sections
        shown = filtered if show_all else filtered[:40]
        for cand in shown:
            p = cand.perfume
            card = QFrame()
            card.setProperty("card", "true")
            cl = QHBoxLayout(card)
            cl.setContentsMargins(12, 8, 12, 8)
            cl.setSpacing(10)

            info = QVBoxLayout()
            est_val = self._est_price_by_id.get(int(p.id or 0))
            price_str = f"  (~{est_val:.0f} zł)" if est_val else ""
            meta_bits = [x for x in (p.item_kind, p.volume, f"{p.remaining_pct}%" if p.remaining_pct is not None else "", f"Tier {p.tier}" if p.tier else "") if x]
            meta_str = f"  [{(' · '.join(meta_bits))}]" if meta_bits else ""
            title = set_plain_text_format(QLabel(f"{p.display_title}{meta_str}{price_str}"))
            title.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent;")
            reason = set_plain_text_format(QLabel(cand.reason))
            reason.setProperty("muted", True)
            reason.setWordWrap(True)
            info.addWidget(title)
            info.addWidget(reason)
            cl.addLayout(info, 1)

            pid = int(p.id or 0)
            is_tagged = pid in self._sell_tagged_ids
            btn_jump = QPushButton("👁 Pokaż")
            btn_jump.setProperty("variant", "chip")
            btn_jump.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_jump.setToolTip("Przejdź do tego zapachu w Kolekcji")
            btn_jump.clicked.connect(lambda _=False, i=pid: self._pick("jump", i))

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

            cl.addWidget(btn_jump)
            cl.addWidget(btn_tag)
            if self._on_open_decant_studio is not None and pid > 0:
                btn_dec_card = QPushButton("🧪 Stragan")
                btn_dec_card.setProperty("variant", "chip")
                btn_dec_card.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_dec_card.setToolTip("Wystaw część tego flakonu jako odlewkę w Straganie")
                btn_dec_card.clicked.connect(lambda _=False, i=pid: self._pick("decant", i))
                cl.addWidget(btn_dec_card)
            if self._on_dispose_bottle is not None and pid > 0:
                btn_disp = QPushButton("💸 Sprzedano / Oddano")
                btn_disp.setProperty("variant", "chip")
                btn_disp.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_disp.setToolTip("Zaksięguj sprzedaż lub oddanie w Księdze Transakcji w 1 kroku")
                btn_disp.clicked.connect(lambda _=False, perf=p: self._on_dispose_card_clicked(perf))
                cl.addWidget(btn_disp)
            cl.addWidget(btn_arena)
            box.addWidget(card)
        if not show_all and len(filtered) > 40:
            btn_more = QPushButton(f"Pokaż wszystkie ({len(filtered)})")
            btn_more.setProperty("variant", "ghost")
            btn_more.clicked.connect(lambda _=False, k=key: self._expand_section(k))
            box.addWidget(btn_more)
        box.addStretch()
        return filtered

    def _active_section_key(self) -> str:
        idx = self._tabs.currentIndex()
        return ("redundant", "forgotten", "low_arena")[idx if 0 <= idx < 3 else 0]

    def _bulk_set_visible_sell_tag(self, target_tagged: bool, *, confirm: bool = True) -> None:
        if self._on_toggle_sell_tag is None:
            return
        sec_key = self._active_section_key()
        vis = self._visible_by_key.get(sec_key, [])
        to_change: list[int] = []
        seen: set[int] = set()
        for c in vis:
            pid = int(c.perfume.id or 0)
            if pid <= 0 or pid in seen:
                continue
            seen.add(pid)
            if (pid in self._sell_tagged_ids) == target_tagged:
                continue
            to_change.append(pid)
        if not to_change:
            return
        hidden_extra = 0 if sec_key in self._expanded_sections else max(0, len(vis) - 40)
        if confirm and (hidden_extra > 0 or not target_tagged):
            action_txt = "oznaczyć jako „Do sprzedaży”" if target_tagged else "zdjąć tag „Do sprzedaży” z"
            reply = show_plain_message(
                self,
                "Masowa zmiana tagów",
                f"Czy chcesz {action_txt} {len(to_change)} pozycji w bieżącej zakładce?\n"
                f"Uwaga: obejmuje to także pozycje poza pierwszymi 40 widocznymi kartami (łącznie {len(vis)} dopasowanych).",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        changed: list[int] = []
        for pid in to_change:
            try:
                now_tagged = bool(self._on_toggle_sell_tag(pid))
            except (sqlite3.Error, ValueError, RuntimeError, OSError):
                continue
            if now_tagged:
                self._sell_tagged_ids.add(pid)
            else:
                self._sell_tagged_ids.discard(pid)
            changed.append(pid)
        if changed:
            self._bulk_undo_stack.append(changed)
            self._btn_bulk_undo.show()
            self._refresh()

    def _undo_bulk_tag(self) -> None:
        if self._on_toggle_sell_tag is None or not self._bulk_undo_stack:
            return
        pids = self._bulk_undo_stack.pop()
        for pid in pids:
            try:
                now_tagged = bool(self._on_toggle_sell_tag(pid))
            except (sqlite3.Error, ValueError, RuntimeError, OSError):
                continue
            if now_tagged:
                self._sell_tagged_ids.add(pid)
            else:
                self._sell_tagged_ids.discard(pid)
        self._btn_bulk_undo.setVisible(bool(self._bulk_undo_stack))
        self._refresh()

    def _on_tag_sell_clicked(self, perfume_id: int) -> None:
        if perfume_id <= 0:
            return
        if self._on_toggle_sell_tag is None:
            self._pick("tag_sell", perfume_id)
            return
        try:
            now_tagged = bool(self._on_toggle_sell_tag(perfume_id))
        except (sqlite3.Error, ValueError, RuntimeError, OSError) as exc:
            from src.ui.widgets import show_plain_message  # noqa: PLC0415

            show_plain_message(self, "Błąd zapisu tagu", f"Nie udało się zaktualizować tagu „Do sprzedaży”:\n{exc}")
            return
        if now_tagged:
            self._sell_tagged_ids.add(perfume_id)
        else:
            self._sell_tagged_ids.discard(perfume_id)
        self._bulk_undo_stack.append([perfume_id])
        self._btn_bulk_undo.show()
        for btn in self._tag_buttons.get(perfume_id, []):
            btn.blockSignals(True)
            btn.setChecked(now_tagged)
            btn.setText("✓ Do sprzedaży" if now_tagged else "🏷️ Do sprzedaży")
            btn.blockSignals(False)
        if now_tagged and hasattr(self, "_chk_hide_tagged") and self._chk_hide_tagged.isChecked():
            self._refresh()
            return
        self._update_copy_sell_button()

    def _on_dispose_card_clicked(self, perfume: Perfume) -> None:
        if self._on_dispose_bottle is not None and self._on_dispose_bottle(perfume):
            self._owned = [x for x in self._owned if x.id != perfume.id]
            if perfume.id is not None:
                self._sell_tagged_ids.discard(int(perfume.id))
            self._refresh()

    def _on_bulk_stragan_clicked(self) -> None:
        if self._on_bulk_create_decant_drafts is None or not self._sell_tagged_ids:
            return
        pids = sorted(self._sell_tagged_ids)
        self._on_bulk_create_decant_drafts(pids)
        self.accept()

    def _update_copy_sell_button(self) -> None:
        count = len(self._sell_tagged_ids)
        self._btn_copy_sell.setText(f"📋 Kopiuj listę „Do sprzedaży” ({count})")
        self._btn_copy_sell.setEnabled(count > 0)
        if hasattr(self, "_btn_copy_sell_csv"):
            self._btn_copy_sell_csv.setEnabled(count > 0)
        if hasattr(self, "_btn_bulk_stragan"):
            self._btn_bulk_stragan.setText(f"🧪 Utwórz oferty w Straganie ({count})")
            self._btn_bulk_stragan.setEnabled(count > 0)

    def _ordered_sell_perfumes(self) -> list[Perfume]:
        raw_q = self._search_edit.text() if hasattr(self, "_search_edit") else ""
        inc, exc = parse_search_query(raw_q)
        items = [p for p in self._owned if p.id is not None and int(p.id) in self._sell_tagged_ids]
        if inc or exc:
            items = [
                p
                for p in items
                if all(t in normalize_search_text(p.display_title) for t in inc)
                and not any(t in normalize_search_text(p.display_title) for t in exc)
            ]
        sort_key = str(self._sort_combo.currentData() or "") if hasattr(self, "_sort_combo") else ""
        if sort_key == "value_desc":
            items.sort(key=lambda p: -(self._est_price_by_id.get(int(p.id or 0), -1.0)))
        elif sort_key == "value_asc":
            items.sort(key=lambda p: (self._est_price_by_id.get(int(p.id or 0), 1e9)))
        elif sort_key == "alpha":
            items.sort(key=lambda p: normalize_search_text(p.display_title))
        return items

    def format_sell_list_text(self) -> str:
        """Buduje czytelną listę ogłoszeniową dla pozycji „Do sprzedaży” (respektuje sortowanie i filtr)."""
        lines: list[str] = []
        total = 0.0
        for p in self._ordered_sell_perfumes():
            pid = int(p.id)  # type: ignore[arg-type]
            meta_parts: list[str] = []
            if p.item_kind:
                meta_parts.append(p.item_kind)
            if p.volume:
                meta_parts.append(p.volume)
            if p.remaining_pct is not None:
                meta_parts.append(f"ok. {p.remaining_pct}%")
            est = self._est_price_by_id.get(pid)
            if est is None:
                val = estimate_perfume_value_pln(p, include_remaining_pct=True)
                if val is not None:
                    est = 0.0 if val <= 0 else max(10.0, round(val * self._resale_ratio(), 0))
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

    def _on_copy_sell_csv(self) -> None:
        import csv  # noqa: PLC0415
        import io  # noqa: PLC0415

        from src.exporter import _sanitize_csv_cell  # noqa: PLC0415

        items = self._ordered_sell_perfumes()
        if not items:
            return
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\n")
        writer.writerow(["Nazwa", "Forma", "Pojemność", "Poziom %", "Szac. cena (zł)"])
        for p in items:
            est = self._est_price_by_id.get(int(p.id or 0))
            writer.writerow([
                _sanitize_csv_cell(p.display_title),
                _sanitize_csv_cell(p.item_kind or ""),
                _sanitize_csv_cell(p.volume or ""),
                str(p.remaining_pct) if p.remaining_pct is not None else "",
                f"{est:.0f}" if est else "",
            ])
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(buf.getvalue().rstrip("\n"))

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

    def done(self, result: int) -> None:
        if hasattr(self, "_search_timer") and self._search_timer.isActive():
            self._search_timer.stop()
        if self._copy_reset_timer.isActive():
            self._copy_reset_timer.stop()
        super().done(result)
