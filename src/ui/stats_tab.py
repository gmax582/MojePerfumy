"""Zakładka Statystyk i Analityki kolekcji perfum."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.declutter_analyzer import estimate_perfume_value_pln
from src.models import ITEM_KINDS, Perfume
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.wear_log_tab import WearLogTab
from src.ui.widgets import (
    FlowLayout,
    LabeledProgressBar,
    clear_layout_widgets,
    copy_text_with_button_feedback,
    plain_tooltip,
    set_plain_text_format,
)

_PERFUMER_SPLIT_RE = re.compile(r"[,;/]+")
_PERFUMER_IGNORE = frozenset({"", "-", "—", "n/a", "unknown", "nieznany", "brak"})


def _extract_pln_price(p: Perfume, *, include_remaining_pct: bool = True) -> float | None:
    val = estimate_perfume_value_pln(p, include_remaining_pct=include_remaining_pct)
    return val if (val is not None and val > 0) else None


class StatsTab(QWidget):
    """Wyświetla podsumowanie statystyk: KPI, top akordy, pory roku, marki, tiery, płeć i formy (klikalne filtry)."""

    filterRequested = Signal(str, str)  # filter_kind ("query"|"tier"|"season"|"season_time"|"time_of_day"|"gender"|"kind"), value
    jumpToPerfumeRequested = Signal(int)  # perfume_id (z Dziennika Noszenia)
    declutterRequested = Signal()
    ledgerRequested = Signal()
    tasteMapRequested = Signal()
    yearReviewRequested = Signal()
    scentAtlasRequested = Signal()
    seasonThresholdChanged = Signal(int)  # 40 | 50 | 60
    perfumeUpdated = Signal(int)
    toastRequested = Signal(str)

    def __init__(
        self,
        get_perfumes_cb: Callable[[str | None], list[Perfume]],
        palette: ThemePalette = DARK_PALETTE,
        get_profile_name_cb: Callable[[], str] | None = None,
        *,
        get_wear_analytics_cb: Callable[[], object] | None = None,
        get_ranking_sessions_cb: Callable[[], list[object]] | None = None,
        get_all_notes_cb: Callable[[], list[object]] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        get_profile_id_cb: Callable[[], int | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_perfumes = get_perfumes_cb
        self._get_profile_name = get_profile_name_cb or (lambda: "")
        self._get_wear_analytics = get_wear_analytics_cb
        self._get_ranking_sessions = get_ranking_sessions_cb
        self._get_all_notes = get_all_notes_cb
        self._get_setting = get_setting_cb
        self._set_setting = set_setting_cb
        self._get_profile_id = get_profile_id_cb
        self._palette = palette
        self._radar_buttons: dict[tuple[str, str], QPushButton] = {}
        self._dirty = True
        self._analytics_dirty = True
        self._wear_log_dirty = True
        self._build_ui()
        self._load_filter_prefs()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        self._title_lbl = set_plain_text_format(QLabel("Statystyki Twojej Kolekcji"))
        self._title_lbl.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Podsumowanie profili zapachowych, dominujących akordów, sezonowości, tierów oraz Twoich ocen. "
            "Kliknij dowolny pasek, aby przefiltrować kolekcję."
        )
        subtitle.setProperty("muted", True)
        subtitle.setWordWrap(True)
        hdr_host = QWidget()
        hdr_host.setObjectName("StatsHdrHost")
        hdr_host.setStyleSheet("#StatsHdrHost { background: transparent; }")
        hdr_row = FlowLayout(hdr_host, margin=0, h_spacing=8, v_spacing=6)
        hdr_row.addWidget(self._title_lbl)

        self._chk_exclude_empty = QCheckBox("Ukryj puste (0%)")
        self._chk_exclude_empty.setToolTip("Pomija zużyte flakony (0%) w wykresach, Radarze i wycenie kolekcji")
        self._chk_exclude_empty.toggled.connect(self._on_filter_pref_toggled)
        self._chk_bottles_only = QCheckBox("Tylko pełne flakony")
        self._chk_bottles_only.setToolTip("Wyklucza odlewki, próbki i miniatury z wykresów i Radaru")
        self._chk_bottles_only.toggled.connect(self._on_filter_pref_toggled)
        self._season_thr_combo = QComboBox()
        self._season_thr_combo.addItem("Próg sez.: ≥60%", 60)
        self._season_thr_combo.addItem("Próg sez.: ≥50%", 50)
        self._season_thr_combo.addItem("Próg sez.: ≥40%", 40)
        self._season_thr_combo.setToolTip(
            "Minimalny % głosów dla wykresu pór roku i Radaru luk (niższy próg uwzględnia zapachy uniwersalne)"
        )
        self._season_thr_combo.currentIndexChanged.connect(self._on_season_thr_changed)
        self._btn_clear_stats_flt = QPushButton("✕ Wyczyść filtry statystyk")
        self._btn_clear_stats_flt.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._btn_clear_stats_flt.clicked.connect(self._on_clear_stats_filters)
        self._btn_clear_stats_flt.hide()
        self._btn_copy_summary = QPushButton("📋 Kopiuj podsumowanie")
        self._btn_copy_summary.clicked.connect(self._copy_stats_summary)
        btn_ledger = QPushButton("💰 Księga")
        btn_ledger.setToolTip("Rejestr transakcji, paczki w drodze, Cost-Per-Wear i prognoza zużycia")
        btn_ledger.clicked.connect(self.ledgerRequested.emit)
        btn_taste = QPushButton("🧬 DNA i Mapa 2D")
        btn_taste.setToolTip("Wpływ nut/akordów na Twoje oceny, interaktywna Mapa 2D (PCA) i predyktor")
        btn_taste.clicked.connect(self.tasteMapRequested.emit)
        btn_wrapped = QPushButton("✨ Rocznik")
        btn_wrapped.setToolTip("Podsumowanie roku / kwartału (Perfume Wrapped) i eksport karty PNG")
        btn_wrapped.clicked.connect(self.yearReviewRequested.emit)
        btn_atlas = QPushButton("🧭 Atlas")
        btn_atlas.setToolTip("Przekrojowy Atlas nut, materiałów, słów charakteru i perfumiarzy")
        btn_atlas.clicked.connect(self.scentAtlasRequested.emit)
        btn_declutter = QPushButton("🧹 Przegląd kolekcji (Do sprzedaży)")
        btn_declutter.setToolTip("Wskazuje zdublowane DNA, zapomniane flakony i najsłabsze wyniki Areny")
        btn_declutter.clicked.connect(self.declutterRequested.emit)
        hdr_row.addWidget(btn_ledger)
        hdr_row.addWidget(btn_taste)
        hdr_row.addWidget(btn_wrapped)
        hdr_row.addWidget(btn_atlas)
        hdr_row.addWidget(btn_declutter)
        root.addWidget(hdr_host)
        root.addWidget(subtitle)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        body = QWidget()
        self._body_layout = QVBoxLayout(body)
        self._body_layout.setContentsMargins(0, 0, 6, 12)
        self._body_layout.setSpacing(14)

        analytics_flt_host = QWidget()
        analytics_flt_host.setObjectName("StatsAnalyticsFltHost")
        analytics_flt_host.setStyleSheet("#StatsAnalyticsFltHost { background: transparent; }")
        analytics_flt_row = FlowLayout(analytics_flt_host, margin=0, h_spacing=10, v_spacing=6)
        analytics_flt_row.addWidget(self._chk_exclude_empty)
        analytics_flt_row.addWidget(self._chk_bottles_only)
        analytics_flt_row.addWidget(self._season_thr_combo)
        analytics_flt_row.addWidget(self._btn_clear_stats_flt)
        analytics_flt_row.addWidget(self._btn_copy_summary)
        self._body_layout.addWidget(analytics_flt_host)

        self._kpi_grid = QGridLayout()
        self._kpi_grid.setSpacing(10)
        self._kpi_labels: dict[str, QLabel] = {}
        self._kpi_color_keys = [
            ("owned", "W kolekcji", "accent"),
            ("wishlist", "Na liście życzeń", "blue"),
            ("avg_user", "Średnia moja ocena", "success"),
            ("avg_frag", "Średnia Fragrantica", "warning"),
            ("avg_long", "Średnia trwałość (/10)", "purple"),
            ("with_notes", "Z notatkami stałymi", "pink"),
        ]
        kpi_clicks = {
            "owned": ("clear", ""),
            "wishlist": ("switch_wishlist", ""),
            "avg_user": ("status", "rated"),
            "avg_frag": ("sort_key", "fragrantica"),
            "avg_long": ("sort_key", "longevity"),
            "with_notes": ("status", "with_notes"),
        }
        kpi_tips = {
            "owned": "Kliknij, aby otworzyć całą Kolekcję (bez filtrów)",
            "wishlist": "Kliknij, aby przejść do Listy Życzeń",
            "avg_user": "Kliknij, aby pokazać ocenione zapachy w Kolekcji",
            "avg_frag": "Kliknij, aby posortować Kolekcję wg oceny Fragrantica",
            "avg_long": "Kliknij, aby posortować Kolekcję wg trwałości",
            "with_notes": "Kliknij, aby pokazać zapachy z notatkami stałymi",
        }
        for i, (key, label, _ckey) in enumerate(self._kpi_color_keys):
            card = QFrame()
            card.setProperty("card", "true")
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setToolTip(kpi_tips[key])
            fk_k, fv_k = kpi_clicks[key]
            card.mousePressEvent = lambda ev, fk=fk_k, fv=fv_k: (  # type: ignore[method-assign]
                self.filterRequested.emit(fk, fv) if ev.button() == Qt.MouseButton.LeftButton else None
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 12, 14, 12)
            cl.setSpacing(4)
            lbl = QLabel(label)
            lbl.setProperty("muted", True)
            lbl.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")
            val = set_plain_text_format(QLabel("0"))
            cl.addWidget(lbl)
            cl.addWidget(val)
            self._kpi_labels[key] = val
            self._kpi_grid.addWidget(card, i // 3, i % 3)
        self._body_layout.addLayout(self._kpi_grid)
        self._apply_kpi_colors()

        charts_row = QHBoxLayout()
        charts_row.setSpacing(12)

        acc_card, self._accords_box = self._make_chart_card("Dominujące akordy w kolekcji")
        charts_row.addWidget(acc_card, 1)

        right_col = QVBoxLayout()
        right_col.setSpacing(12)
        season_card, self._seasons_box = self._make_chart_card("Pokrycie pór roku", stretch=False)
        brands_card, self._brands_box = self._make_chart_card("Najczęstsze marki w kolekcji")
        right_col.addWidget(season_card)
        right_col.addWidget(brands_card, 1)

        charts_row.addLayout(right_col, 1)
        self._body_layout.addLayout(charts_row)

        # Radar luk kolekcji (macierz 4×2: Sezon × Pora dnia)
        radar_card = QFrame()
        radar_card.setProperty("card", "true")
        rl = QVBoxLayout(radar_card)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.setSpacing(8)
        radar_hdr = QLabel("Radar luk w kolekcji (Sezon × Pora dnia)")
        radar_hdr.setProperty("cardHeader", True)
        self._radar_sub_lbl = QLabel(
            "Liczba perfum z wynikiem ≥ 60% dla danej pory roku i pory dnia. "
            "Kliknij dowolny kafelek, aby wyświetlić pasujące zapachy w Kolekcji."
        )
        self._radar_sub_lbl.setProperty("muted", True)
        self._radar_sub_lbl.setWordWrap(True)
        self._radar_sub_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._radar_grid = QGridLayout()
        self._radar_grid.setSpacing(8)
        self._radar_summary_lbl = set_plain_text_format(QLabel(""))
        self._radar_summary_lbl.setProperty("muted", True)
        self._radar_summary_lbl.setWordWrap(True)
        self._radar_summary_lbl.setStyleSheet("font-size: 12px; background: transparent;")
        rl.addWidget(radar_hdr)
        rl.addWidget(self._radar_sub_lbl)
        rl.addLayout(self._radar_grid)
        rl.addWidget(self._radar_summary_lbl)
        self._body_layout.addWidget(radar_card)

        extra_row = QHBoxLayout()
        extra_row.setSpacing(12)
        tier_card, self._tiers_box = self._make_chart_card("Rozkład Tierów (S / A / B / C / D)")
        gender_card, self._genders_box = self._make_chart_card("Profil płci w kolekcji")
        kind_card, self._kinds_box = self._make_chart_card("Formy (Flakon / Odlewka / Próbka)")
        extra_row.addWidget(tier_card, 1)
        extra_row.addWidget(gender_card, 1)
        extra_row.addWidget(kind_card, 1)
        self._body_layout.addLayout(extra_row)

        # Top nuty zapachowe + najczęstsi perfumiarze (Nosy)
        deep_row = QHBoxLayout()
        deep_row.setSpacing(12)
        notes_card, self._notes_box = self._make_chart_card("Najczęstsze nuty zapachowe (Top 10)")
        perfumers_card, self._perfumers_box = self._make_chart_card("Najczęstsi perfumiarze (Nosy)")
        deep_row.addWidget(notes_card, 1)
        deep_row.addWidget(perfumers_card, 1)
        self._body_layout.addLayout(deep_row)

        live_row = QHBoxLayout()
        live_row.setSpacing(12)
        wear_card, self._wear_box = self._make_chart_card("🧴 Twoje noszenie i trwałość (Dziennik)")
        arena_card, self._arena_box = self._make_chart_card("⚔️ Postęp Areny Testów (TOP 4)")
        budget_card, self._budget_box = self._make_chart_card("💰 Wartość i budżet (szacunek)")
        live_row.addWidget(wear_card, 1)
        live_row.addWidget(arena_card, 1)
        live_row.addWidget(budget_card, 1)
        self._body_layout.addLayout(live_row)

        self._body_layout.addStretch()

        scroll.setWidget(body)

        self._subtabs = QTabWidget()
        self._subtabs.addTab(scroll, "📊 Analityka kolekcji")
        self.wear_log_tab = WearLogTab(
            get_all_perfumes_cb=lambda: [
                *self._get_perfumes("owned"),
                *self._get_perfumes("wishlist"),
                *self._get_perfumes("shop"),
            ],
            get_all_notes_cb=self._get_all_notes,  # type: ignore[arg-type]
            palette=self._palette,
        )
        self.wear_log_tab.jumpToPerfumeRequested.connect(self.jumpToPerfumeRequested.emit)
        self.wear_log_tab.toastRequested.connect(self.toastRequested.emit)
        self.wear_log_tab.perfumeUpdated.connect(self.perfumeUpdated.emit)
        self._subtabs.addTab(self.wear_log_tab, "📅 Dziennik noszenia")
        self._subtabs.currentChanged.connect(self._on_subtab_changed)
        root.addWidget(self._subtabs, 1)

    @staticmethod
    def _make_chart_card(title: str, *, stretch: bool = True) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setProperty("card", "true")
        vl = QVBoxLayout(card)
        vl.setContentsMargins(16, 14, 16, 14)
        vl.setSpacing(8)
        hdr = QLabel(title)
        hdr.setProperty("cardHeader", True)
        vl.addWidget(hdr)
        box = QVBoxLayout()
        box.setSpacing(6)
        vl.addLayout(box)
        if stretch:
            vl.addStretch()
        return card, box

    def _apply_kpi_colors(self) -> None:
        for key, _label, ckey in self._kpi_color_keys:
            col = getattr(self._palette, ckey, self._palette.accent)
            self._kpi_labels[key].setStyleSheet(
                f"color: {col}; font-size: 22px; font-weight: 800; background: transparent;"
            )

    def mark_dirty(self) -> None:
        self._dirty = True
        self._analytics_dirty = True
        self._wear_log_dirty = True

    def show_wear_log_subtab(self) -> None:
        """Przełącza wewnętrzną zakładkę Statystyk na Dziennik noszenia."""
        self._subtabs.setCurrentIndex(1)

    def active_collection_filter_flags(self) -> tuple[bool, bool]:
        """Zwraca (hide_empty, full_bottles_only) aktualnie zaznaczone w Statystykach."""
        return (
            bool(hasattr(self, "_chk_exclude_empty") and self._chk_exclude_empty.isChecked()),
            bool(hasattr(self, "_chk_bottles_only") and self._chk_bottles_only.isChecked()),
        )

    def _pref_key(self, suffix: str) -> str:
        pid = self._get_profile_id() if self._get_profile_id is not None else None
        return f"stats_{suffix}_p{int(pid)}" if pid is not None else f"stats_{suffix}"

    def season_threshold_pct(self) -> int:
        if hasattr(self, "_season_thr_combo"):
            val = self._season_thr_combo.currentData()
            if isinstance(val, int) and val in (40, 50, 60):
                return val
        return 60

    def set_season_threshold_pct(self, pct: int, *, emit_signal: bool = False) -> None:
        if not hasattr(self, "_season_thr_combo"):
            return
        norm = int(pct) if int(pct) in (40, 50, 60) else 60
        idx = self._season_thr_combo.findData(norm)
        if idx < 0:
            return
        self._season_thr_combo.blockSignals(not emit_signal)
        self._season_thr_combo.setCurrentIndex(idx)
        self._season_thr_combo.blockSignals(False)
        if hasattr(self, "_radar_sub_lbl"):
            self._radar_sub_lbl.setText(
                f"Liczba perfum z wynikiem ≥ {norm}% dla danej pory roku i pory dnia. "
                "Kliknij dowolny kafelek, aby wyświetlić pasujące zapachy w Kolekcji."
            )
        if not emit_signal and self.isVisible():
            self._refresh_analytics_only()

    def _on_season_thr_changed(self) -> None:
        pct = self.season_threshold_pct()
        if hasattr(self, "_radar_sub_lbl"):
            self._radar_sub_lbl.setText(
                f"Liczba perfum z wynikiem ≥ {pct}% dla danej pory roku i pory dnia. "
                "Kliknij dowolny kafelek, aby wyświetlić pasujące zapachy w Kolekcji."
            )
        if self._set_setting is not None:
            self._set_setting(self._pref_key("season_threshold_pct"), str(pct))
        self.seasonThresholdChanged.emit(pct)
        self._refresh_analytics_only()

    def _load_filter_prefs(self) -> None:
        if self._get_setting is None:
            return
        ex_empty = self._get_setting(self._pref_key("exclude_empty"), "0") == "1"
        bot_only = self._get_setting(self._pref_key("bottles_only"), "0") == "1"
        raw_thr = str(self._get_setting(self._pref_key("season_threshold_pct"), "60") or "60").strip()
        thr = int(raw_thr) if raw_thr.isdigit() and int(raw_thr) in (40, 50, 60) else 60
        self._chk_exclude_empty.blockSignals(True)
        self._chk_bottles_only.blockSignals(True)
        self._season_thr_combo.blockSignals(True)
        self._chk_exclude_empty.setChecked(ex_empty)
        self._chk_bottles_only.setChecked(bot_only)
        idx_t = self._season_thr_combo.findData(thr)
        self._season_thr_combo.setCurrentIndex(idx_t if idx_t >= 0 else 0)
        self._chk_exclude_empty.blockSignals(False)
        self._chk_bottles_only.blockSignals(False)
        self._season_thr_combo.blockSignals(False)
        if hasattr(self, "_radar_sub_lbl"):
            self._radar_sub_lbl.setText(
                f"Liczba perfum z wynikiem ≥ {thr}% dla danej pory roku i pory dnia. "
                "Kliknij dowolny kafelek, aby wyświetlić pasujące zapachy w Kolekcji."
            )

    def _on_filter_pref_toggled(self) -> None:
        if self._set_setting is not None:
            self._set_setting(self._pref_key("exclude_empty"), "1" if self._chk_exclude_empty.isChecked() else "0")
            self._set_setting(self._pref_key("bottles_only"), "1" if self._chk_bottles_only.isChecked() else "0")
        self._refresh_analytics_only()

    def reset_for_profile_switch(self) -> None:
        self._load_filter_prefs()
        self.wear_log_tab.reset_for_profile_switch()
        self.mark_dirty()

    def _on_subtab_changed(self, _index: int) -> None:
        self.refresh_if_dirty()

    def refresh_if_dirty(self) -> None:
        if not self._dirty and not self._analytics_dirty and not self._wear_log_dirty:
            return
        if not self.isVisible():
            self.refresh()
            return
        if self._subtabs.currentIndex() == 1:
            if self._wear_log_dirty:
                self.wear_log_tab.refresh()
                self._wear_log_dirty = False
            self._dirty = self._analytics_dirty
        else:
            if self._analytics_dirty:
                self._refresh_analytics_only()
                self._analytics_dirty = False
            self._dirty = self._wear_log_dirty

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._apply_kpi_colors()
        self.wear_log_tab.set_palette_theme(palette)
        if self.isVisible():
            self.refresh()
        else:
            self.mark_dirty()

    def _on_clear_stats_filters(self) -> None:
        self._chk_exclude_empty.blockSignals(True)
        self._chk_bottles_only.blockSignals(True)
        self._chk_exclude_empty.setChecked(False)
        self._chk_bottles_only.setChecked(False)
        self._chk_exclude_empty.blockSignals(False)
        self._chk_bottles_only.blockSignals(False)
        self._on_filter_pref_toggled()

    @staticmethod
    def _empty_reason_text(default_msg: str, *, has_raw: bool, filtered_empty: bool) -> str:
        if has_raw and filtered_empty:
            return "Aktywne filtry statystyk ukryły wszystkie pozycje — kliknij „✕ Wyczyść filtry statystyk”."
        return default_msg

    def _add_bar(
        self,
        layout: QVBoxLayout,
        label: str,
        val_text: str,
        pct: int,
        color: str,
        *,
        filter_kind: str = "",
        filter_value: str = "",
        jump_perfume_id: int | None = None,
        on_click=None,
        tooltip: str = "",
    ) -> None:
        clickable = bool((filter_kind and filter_value) or jump_perfume_id is not None or on_click is not None)
        tip = tooltip or (
            f"Kliknij, aby otworzyć zapach: {label}"
            if jump_perfume_id is not None
            else (
                f"Kliknij, aby przefiltrować kolekcję tekstowo: {label}"
                if clickable and filter_kind == "query"
                else (f"Kliknij, aby przefiltrować kolekcję: {label}" if clickable else "")
            )
        )
        bar = LabeledProgressBar(
            label,
            val_text,
            pct,
            color,
            palette=self._palette,
            min_bar_pct=4,
            clickable=clickable,
            tooltip=tip,
        )
        if on_click is not None:
            bar.clicked.connect(on_click)
        elif jump_perfume_id is not None:
            bar.clicked.connect(lambda pid=int(jump_perfume_id): self.jumpToPerfumeRequested.emit(pid))
        elif clickable:
            bar.clicked.connect(lambda fk=filter_kind, fv=filter_value: self.filterRequested.emit(fk, fv))
        layout.addWidget(bar)

    @staticmethod
    def _add_empty(layout: QVBoxLayout, text: str) -> None:
        lbl = QLabel(text)
        lbl.setProperty("muted", True)
        layout.addWidget(lbl)

    def _refresh_analytics_only(self) -> None:
        has_app = QApplication.instance() is not None
        if has_app:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.setUpdatesEnabled(False)
        try:
            profile_name = (self._get_profile_name() or "").strip()
            self._title_lbl.setText(
                f"Statystyki Kolekcji — {profile_name}" if profile_name else "Statystyki Twojej Kolekcji"
            )
            owned_raw: list[Perfume] = self._get_perfumes("owned")
            owned = list(owned_raw)
            if hasattr(self, "_chk_exclude_empty") and self._chk_exclude_empty.isChecked():
                owned = [p for p in owned if not (p.remaining_pct is not None and p.remaining_pct == 0)]
            if hasattr(self, "_chk_bottles_only") and self._chk_bottles_only.isChecked():
                from src.ui.layering_dialog import is_full_bottle_candidate  # noqa: PLC0415

                owned = [p for p in owned if is_full_bottle_candidate(p)]
            wishlist: list[Perfume] = self._get_perfumes("wishlist")
            self._stats_has_raw = bool(owned_raw)
            self._stats_filtered_empty = bool(owned_raw) and not owned
            if hasattr(self, "_btn_clear_stats_flt"):
                self._btn_clear_stats_flt.setVisible(self._stats_filtered_empty)
            self._last_stats_owned = owned
            self._last_stats_wishlist = wishlist
            self._refresh_kpis(owned, wishlist)
            self._refresh_accords(owned)
            self._refresh_seasons(owned)
            self._refresh_brands(owned)
            self._refresh_radar(owned)
            self._refresh_tiers(owned)
            self._refresh_genders(owned)
            self._refresh_kinds(owned)
            self._refresh_top_notes(owned)
            self._refresh_perfumers(owned)
            self._refresh_wear_analytics(owned, is_filtered=len(owned_raw) != len(owned))
            self._refresh_arena_summary(owned, owned_raw=owned_raw)
            self._refresh_budget(owned, wishlist)
        finally:
            self.setUpdatesEnabled(True)
            if has_app:
                QApplication.restoreOverrideCursor()

    def _copy_stats_summary(self) -> None:
        raw_owned = getattr(self, "_last_stats_owned", None)
        owned = raw_owned if raw_owned is not None else self._get_perfumes("owned")
        raw_wish = getattr(self, "_last_stats_wishlist", None)
        wishlist = raw_wish if raw_wish is not None else self._get_perfumes("wishlist")
        total_val = sum(v for p in owned if (v := _extract_pln_price(p)) is not None)
        active_flt_bits: list[str] = []
        if hasattr(self, "_chk_exclude_empty") and self._chk_exclude_empty.isChecked():
            active_flt_bits.append("bez pustych 0%")
        if hasattr(self, "_chk_bottles_only") and self._chk_bottles_only.isChecked():
            active_flt_bits.append("tylko pełne flakony")
        flt_suffix = f" ({', '.join(active_flt_bits)})" if active_flt_bits else ""
        lines = [
            f"Statystyki kolekcji — {self._get_profile_name() or 'Profil'}{flt_suffix}",
            f"• Kolekcja: {len(owned)} poz. (szacowana wartość: {total_val:,.0f} zł)".replace(",", " "),
            f"• Lista życzeń: {len(wishlist)} poz.",
        ]
        if (avg_u := self._kpi_labels["avg_user"].text()) and avg_u != "—":
            lines.append(f"• Średnia moja ocena: {avg_u}")
        if (avg_f := self._kpi_labels["avg_frag"].text()) and avg_f != "—":
            lines.append(f"• Średnia Fragrantica: {avg_f}")
        if (avg_l := self._kpi_labels["avg_long"].text()) and avg_l != "—":
            lines.append(f"• Średnia trwałość: {avg_l}")
        acc_c = Counter(a.name.strip().capitalize() for p in owned for a in p.accords[:5] if a.name.strip())
        if acc_c:
            lines.append("• Top akordy: " + ", ".join(f"{n} ({c})" for n, c in acc_c.most_common(5)))
        brand_c = Counter(p.brand.strip() for p in owned if p.brand.strip())
        if brand_c:
            lines.append("• Top marki: " + ", ".join(f"{n} ({c})" for n, c in brand_c.most_common(5)))
        note_c = Counter()
        note_canon: dict[str, str] = {}
        for p in owned:
            for n in p.notes.all_notes():
                clean_n = n.strip()
                if not clean_n:
                    continue
                low_n = clean_n.lower()
                note_canon.setdefault(low_n, clean_n)
                note_c[low_n] += 1
        if note_c:
            lines.append("• Top nuty: " + ", ".join(f"{note_canon[k]} ({c})" for k, c in note_c.most_common(5)))
        tier_c = Counter(p.tier.strip() for p in owned if p.tier.strip())
        if tier_c:
            lines.append("• Tiery: " + ", ".join(f"{t}: {tier_c[t]}" for t in ("S", "A", "B", "C", "D") if tier_c.get(t)))
        season_parts: list[str] = []
        for sk, slbl in (("winter", "Zima"), ("spring", "Wiosna"), ("summer", "Lato"), ("autumn", "Jesień")):
            vals = [float(p.metrics.seasons[sk]) for p in owned if sk in p.metrics.seasons]
            if vals:
                season_parts.append(f"{slbl} {int(sum(vals) / len(vals))}%")
        if season_parts:
            lines.append("• Pory roku (śr.): " + ", ".join(season_parts))
        if (radar_txt := self._radar_summary_lbl.text().strip()):
            lines.append(f"• Radar: {radar_txt}")
        if (arena_top := getattr(self, "_last_arena_top_lines", None)):
            lines.append("• Arena TOP 4: " + "; ".join(arena_top))
        copy_text_with_button_feedback(
            self._btn_copy_summary,
            "\n".join(lines),
            feedback_text="✓ Skopiowano",
            reset_text="📋 Kopiuj podsumowanie",
        )

    def refresh(self) -> None:
        self._dirty = False
        self._analytics_dirty = False
        self._wear_log_dirty = False
        self._refresh_analytics_only()
        self.wear_log_tab.refresh()

    def _refresh_kpis(self, owned: list[Perfume], wishlist: list[Perfume]) -> None:
        self._kpi_labels["owned"].setText(str(len(owned)))
        self._kpi_labels["wishlist"].setText(str(len(wishlist)))

        user_ratings = [item.user_rating for item in owned if item.user_rating > 0]
        self._kpi_labels["avg_user"].setText(f"{sum(user_ratings)/len(user_ratings):.1f}/10" if user_ratings else "—")

        frag_ratings = [item.metrics.fragrantica_rating for item in owned if item.metrics.fragrantica_rating]
        self._kpi_labels["avg_frag"].setText(f"{sum(frag_ratings)/len(frag_ratings):.2f}/5" if frag_ratings else "—")

        long_ratings = [
            v for item in owned if (v := item.metrics.effective_longevity_10()) is not None and v > 0
        ]
        self._kpi_labels["avg_long"].setText(f"{sum(long_ratings)/len(long_ratings):.1f}/10" if long_ratings else "—")

        with_notes = sum(1 for item in owned if item.user_notes.strip())
        self._kpi_labels["with_notes"].setText(str(with_notes))

    def _refresh_accords(self, owned: list[Perfume]) -> None:
        clear_layout_widgets(self._accords_box)
        acc_counter: Counter[str] = Counter()
        acc_colors: dict[str, str] = {}
        for item in owned:
            for a in item.accords[:5]:
                key = a.name.strip().lower()
                if key:
                    acc_counter[key] += 1
                    acc_colors.setdefault(key, a.color)
        if not acc_counter:
            self._add_empty(
                self._accords_box,
                self._empty_reason_text(
                    "Dodaj perfumy i pobierz dane z sieci, aby zobaczyć profil akordów.",
                    has_raw=getattr(self, "_stats_has_raw", False),
                    filtered_empty=getattr(self, "_stats_filtered_empty", False),
                ),
            )
            return
        top_acc = acc_counter.most_common(10)
        mx = top_acc[0][1]
        for name, cnt in top_acc:
            self._add_bar(
                self._accords_box,
                name.capitalize(),
                f"{cnt} szt.",
                int((cnt / mx) * 100),
                acc_colors.get(name, self._palette.accent),
                filter_kind="query",
                filter_value=name,
            )

    def _refresh_seasons(self, owned: list[Perfume]) -> None:
        clear_layout_widgets(self._seasons_box)
        p = self._palette
        season_sums: dict[str, list[float]] = {"winter": [], "spring": [], "summer": [], "autumn": []}
        season_ge60: dict[str, int] = {"winter": 0, "spring": 0, "summer": 0, "autumn": 0}
        thr = float(self.season_threshold_pct())
        thr_i = int(thr)
        for item in owned:
            for sk, bucket in season_sums.items():
                if sk in item.metrics.seasons:
                    sv = float(item.metrics.seasons[sk])
                    bucket.append(sv)
                    if sv >= thr:
                        season_ge60[sk] += 1
        if not any(season_sums.values()):
            self._add_empty(
                self._seasons_box,
                self._empty_reason_text(
                    "Brak danych o porach roku.",
                    has_raw=getattr(self, "_stats_has_raw", False),
                    filtered_empty=getattr(self, "_stats_filtered_empty", False),
                ),
            )
            return
        total_owned = max(1, len(owned))
        for sk, title, col in (
            ("winter", "Zima", p.blue),
            ("spring", "Wiosna", p.success),
            ("summer", "Lato", p.warning),
            ("autumn", "Jesień", p.orange),
        ):
            vals = season_sums[sk]
            avg = int(sum(vals) / len(vals)) if vals else 0
            cnt_ge60 = season_ge60[sk]
            bar_pct = int((cnt_ge60 / total_owned) * 100) if owned else 0
            self._add_bar(
                self._seasons_box,
                title,
                f"{cnt_ge60} szt. (≥{thr_i}%)",
                bar_pct,
                col,
                filter_kind="season",
                filter_value=sk,
                tooltip=f"{title}: {cnt_ge60} szt. z wynikiem ≥{thr_i}% (średnia: {avg}%). Kliknij, aby przefiltrować Kolekcję.",
            )

    def _refresh_brands(self, owned: list[Perfume]) -> None:
        clear_layout_widgets(self._brands_box)
        brand_counter = Counter(item.brand.strip() for item in owned if item.brand.strip())
        if not brand_counter:
            self._add_empty(
                self._brands_box,
                self._empty_reason_text(
                    "Brak rozpoznanych marek.",
                    has_raw=getattr(self, "_stats_has_raw", False),
                    filtered_empty=getattr(self, "_stats_filtered_empty", False),
                ),
            )
            return
        top_b = brand_counter.most_common(8)
        mx = top_b[0][1]
        for bname, cnt in top_b:
            self._add_bar(
                self._brands_box,
                bname,
                f"{cnt} szt.",
                int((cnt / mx) * 100),
                self._palette.accent,
                filter_kind="query",
                filter_value=bname,
            )

    def _refresh_tiers(self, owned: list[Perfume]) -> None:
        clear_layout_widgets(self._tiers_box)
        p = self._palette
        tier_counter = Counter(item.tier.strip() for item in owned if item.tier.strip())
        if not tier_counter:
            self._add_empty(
                self._tiers_box,
                self._empty_reason_text(
                    "Przypisz tiery S–D w inspektorze.",
                    has_raw=getattr(self, "_stats_has_raw", False),
                    filtered_empty=getattr(self, "_stats_filtered_empty", False),
                ),
            )
            return
        mx = max(tier_counter.values())
        tier_colors = {"S": p.accent, "A": p.success, "B": p.blue, "C": p.purple, "D": p.danger}
        for t in ("S", "A", "B", "C", "D"):
            if cnt := tier_counter.get(t, 0):
                self._add_bar(
                    self._tiers_box,
                    f"Tier {t}",
                    f"{cnt} szt.",
                    int((cnt / mx) * 100),
                    tier_colors[t],
                    filter_kind="tier",
                    filter_value=t,
                )

    def _refresh_genders(self, owned: list[Perfume]) -> None:
        clear_layout_widgets(self._genders_box)
        p = self._palette
        gender_counter = Counter(item.gender.strip() for item in owned if item.gender.strip())
        if not gender_counter:
            self._add_empty(
                self._genders_box,
                self._empty_reason_text(
                    "Brak danych o płci zapachów.",
                    has_raw=getattr(self, "_stats_has_raw", False),
                    filtered_empty=getattr(self, "_stats_filtered_empty", False),
                ),
            )
            return
        mx = max(gender_counter.values())
        for gname, cnt in gender_counter.most_common(6):
            low = gname.lower()
            if "stronę męską" in low or "more male" in low:
                col, gkey = p.indigo, "male_unisex"
            elif "stronę damską" in low or "more female" in low:
                col, gkey = p.pink, "female_unisex"
            elif (
                "unisex" in low
                or "uniseks" in low
                or ("kobiet" in low and "mężczyzn" in low)
                or ("women" in low and "men" in low)
            ):
                col, gkey = p.purple, "unisex"
            elif "męsk" in low or "mężczyzn" in low or "men" in low:
                col, gkey = p.blue, "male"
            elif "damsk" in low or "kobiet" in low or "women" in low:
                col, gkey = p.pink, "female"
            else:
                col, gkey = p.purple, ""
            self._add_bar(
                self._genders_box,
                gname,
                f"{cnt} szt.",
                int((cnt / mx) * 100),
                col,
                filter_kind="gender" if gkey else "",
                filter_value=gkey,
            )

    def _refresh_kinds(self, owned: list[Perfume]) -> None:
        clear_layout_widgets(self._kinds_box)
        kind_counter = Counter((item.item_kind.strip() or "Nieokreślona") for item in owned)
        if not kind_counter:
            self._add_empty(
                self._kinds_box,
                self._empty_reason_text(
                    "Brak perfum w kolekcji.",
                    has_raw=getattr(self, "_stats_has_raw", False),
                    filtered_empty=getattr(self, "_stats_filtered_empty", False),
                ),
            )
            return
        mx = max(kind_counter.values())
        standard_kinds = {k for k in ITEM_KINDS if k}
        for kname, cnt in kind_counter.most_common(6):
            fk = "kind" if kname in standard_kinds else ""
            self._add_bar(
                self._kinds_box,
                kname,
                f"{cnt} szt.",
                int((cnt / mx) * 100),
                self._palette.indigo,
                filter_kind=fk,
                filter_value=kname if fk else "",
            )

    def _refresh_radar(self, owned: list[Perfume]) -> None:
        clear_layout_widgets(self._radar_grid)
        self._radar_buttons.clear()
        p = self._palette

        has_seasons = any(item.metrics.seasons for item in owned)
        has_tod = any(item.metrics.time_of_day for item in owned)
        if not has_seasons:
            empty = QLabel(
                self._empty_reason_text(
                    "Pobierz dane z Fragrantica, aby zobaczyć radar luk Sezon × Pora dnia.",
                    has_raw=getattr(self, "_stats_has_raw", False),
                    filtered_empty=getattr(self, "_stats_filtered_empty", False),
                )
            )
            empty.setProperty("muted", True)
            self._radar_grid.addWidget(empty, 0, 0)
            self._radar_summary_lbl.setText("")
            return

        thr = float(self.season_threshold_pct())
        thr_i = int(thr)
        seasons = (("winter", "❄ Zima"), ("spring", "🌸 Wiosna"), ("summer", "☀ Lato"), ("autumn", "🍂 Jesień"))
        if not has_tod:
            corner = QLabel("")
            self._radar_grid.addWidget(corner, 0, 0)
            for col_i, (sk, s_label) in enumerate(seasons, start=1):
                cnt = sum(1 for item in owned if float(item.metrics.seasons.get(sk, 0.0)) >= thr)
                btn = QPushButton(f"{s_label}\n{cnt} szt.")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setMinimumHeight(52)
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {p.surface_alt}; color: {p.text}; "
                    f"border: 1.5px solid {p.border_strong}; border-radius: 10px; font-size: 12px; font-weight: 700; padding: 6px; }}"
                    f"QPushButton:hover {{ background-color: {p.surface_hover}; border-color: {p.accent}; }}"
                )
                btn.clicked.connect(lambda _=False, fval=sk: self.filterRequested.emit("season", fval))
                self._radar_grid.addWidget(btn, 0, col_i)
            self._radar_summary_lbl.setText(
                f"ℹ Brak danych o porze dnia (dzień/noc) — pokazano pokrycie samych pór roku (≥{thr_i}%)."
            )
            return
        times = (("day", "☀ Dzień"), ("night", "🌙 Noc / Wieczór"))

        counts: dict[tuple[str, str], int] = {}
        for sk, _ in seasons:
            for tk, _ in times:
                counts[(sk, tk)] = sum(
                    1
                    for item in owned
                    if float(item.metrics.seasons.get(sk, 0.0)) >= thr
                    and float(item.metrics.time_of_day.get(tk, 0.0)) >= thr
                )

        min_cnt = min(counts.values())
        max_cnt = max(counts.values())

        # Nagłówki kolumn (pory roku)
        corner = QLabel("")
        self._radar_grid.addWidget(corner, 0, 0)
        for col_i, (_sk, s_label) in enumerate(seasons, start=1):
            lbl = QLabel(s_label)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("font-size: 12px; font-weight: 700; background: transparent;")
            self._radar_grid.addWidget(lbl, 0, col_i)

        gap_labels: list[str] = []
        for row_i, (tk, t_label) in enumerate(times, start=1):
            row_hdr = QLabel(t_label)
            row_hdr.setStyleSheet("font-size: 12px; font-weight: 600; background: transparent;")
            self._radar_grid.addWidget(row_hdr, row_i, 0)

            for col_i, (sk, s_label) in enumerate(seasons, start=1):
                cnt = counts[(sk, tk)]
                is_zero_gap = cnt == 0
                is_low_gap = (not is_zero_gap) and len(owned) >= 8 and cnt == min_cnt and cnt <= 2 and min_cnt < max_cnt
                is_strong = cnt == max_cnt and cnt > 0 and max_cnt > min_cnt

                if is_zero_gap:
                    btn_text = "0 szt.\n⚠ Luka"
                    border_col, text_col = p.danger, p.danger
                    gap_labels.append(f"{s_label.split()[-1]} ({t_label.split()[1]})")
                elif is_low_gap:
                    btn_text = f"{cnt} szt.\n⚠ Słabe pokrycie"
                    border_col, text_col = p.warning, p.warning
                    gap_labels.append(f"{s_label.split()[-1]} ({t_label.split()[1]}: {cnt})")
                elif is_strong:
                    btn_text = f"{cnt} szt.\n★ Najmocniejsze"
                    border_col, text_col = p.accent, p.accent
                else:
                    btn_text = f"{cnt} szt."
                    border_col, text_col = p.border_strong, p.text

                btn = QPushButton(btn_text)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setMinimumHeight(52)
                btn.setToolTip(plain_tooltip(f"Kliknij, aby przefiltrować kolekcję: {s_label} + {t_label}"))
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {p.surface_alt}; color: {text_col}; "
                    f"border: 1.5px solid {border_col}; border-radius: 10px; "
                    f"font-size: 12px; font-weight: 700; padding: 6px; }}"
                    f"QPushButton:hover {{ background-color: {p.surface_hover}; border-color: {p.accent}; }}"
                )
                btn.clicked.connect(
                    lambda _=False, fval=f"{sk}:{tk}": self.filterRequested.emit("season_time", fval)
                )
                self._radar_buttons[(sk, tk)] = btn
                self._radar_grid.addWidget(btn, row_i, col_i)

        if gap_labels:
            self._radar_summary_lbl.setText("⚠ Największe luki do uzupełnienia: " + ", ".join(gap_labels))
        else:
            self._radar_summary_lbl.setText(
                "✓ Świetny balans — masz zapachy na każdą kombinację pory roku i pory dnia."
            )

    def _refresh_top_notes(self, owned: list[Perfume]) -> None:
        clear_layout_widgets(self._notes_box)
        note_counts: Counter[str] = Counter()
        note_labels: dict[str, str] = {}
        for item in owned:
            for note in item.notes.all_notes():
                key = note.strip().lower()
                if key:
                    note_counts[key] += 1
                    note_labels.setdefault(key, note.strip())
        if not note_counts:
            self._add_empty(
                self._notes_box,
                self._empty_reason_text(
                    "Pobierz piramidy nut z sieci, aby zobaczyć najczęstsze nuty.",
                    has_raw=getattr(self, "_stats_has_raw", False),
                    filtered_empty=getattr(self, "_stats_filtered_empty", False),
                ),
            )
            return
        top_notes = note_counts.most_common(10)
        mx = top_notes[0][1]
        for key, cnt in top_notes:
            label = note_labels[key]
            self._add_bar(
                self._notes_box,
                label,
                f"{cnt} szt.",
                int((cnt / mx) * 100),
                self._palette.success,
                filter_kind="query",
                filter_value=label,
            )

    def _refresh_perfumers(self, owned: list[Perfume]) -> None:
        clear_layout_widgets(self._perfumers_box)
        perf_counts: Counter[str] = Counter()
        perf_labels: dict[str, str] = {}
        for item in owned:
            raw = (item.perfumer or "").strip()
            if not raw:
                continue
            seen_in_item: set[str] = set()
            for part in _PERFUMER_SPLIT_RE.split(raw):
                clean = part.strip()
                key = clean.lower()
                if key in _PERFUMER_IGNORE or key in seen_in_item:
                    continue
                seen_in_item.add(key)
                perf_counts[key] += 1
                perf_labels.setdefault(key, clean)
        if not perf_counts:
            self._add_empty(
                self._perfumers_box,
                self._empty_reason_text(
                    "Brak rozpoznanych perfumiarzy w pobranych danych.",
                    has_raw=getattr(self, "_stats_has_raw", False),
                    filtered_empty=getattr(self, "_stats_filtered_empty", False),
                ),
            )
            return
        top_perf = perf_counts.most_common(8)
        mx = top_perf[0][1]
        for key, cnt in top_perf:
            label = perf_labels[key]
            self._add_bar(
                self._perfumers_box,
                label,
                f"{cnt} szt.",
                int((cnt / mx) * 100),
                self._palette.purple,
                filter_kind="query",
                filter_value=label,
            )

    def _refresh_wear_analytics(self, owned: list[Perfume], *, is_filtered: bool = False) -> None:
        clear_layout_widgets(self._wear_box)
        if self._get_wear_analytics is None:
            self._add_empty(self._wear_box, "Zaloguj aplikacje w Dzienniku notatek, aby śledzić noszenie i trwałość.")
            return
        summary = self._get_wear_analytics()
        wear_counts: dict[int, int] = getattr(summary, "wear_counts", {}) or {}
        avg_long: dict[int, float] = getattr(summary, "avg_longevity_hours", {}) or {}
        total_notes = int(getattr(summary, "total_notes", 0) or 0)
        if not wear_counts and total_notes == 0:
            self._add_empty(
                self._wear_box,
                "Brak wpisów w Dzienniku. Użyj „🧴 Start aplikacji” lub „✨ Co dziś nałożyć?”, aby zbierać statystyki.",
            )
            return

        by_id = {int(p.id): p for p in owned if p.id is not None}
        top_worn = sorted(
            ((pid, cnt) for pid, cnt in wear_counts.items() if pid in by_id),
            key=lambda x: (-x[1], by_id[x[0]].display_title),
        )[:5]
        if top_worn:
            mx = top_worn[0][1]
            for pid, cnt in top_worn:
                p = by_id[pid]
                h_txt = f" · ~{avg_long[pid]:.1f}h" if pid in avg_long else ""
                self._add_bar(
                    self._wear_box,
                    p.display_title,
                    f"{cnt}×{h_txt}",
                    int((cnt / mx) * 100),
                    self._palette.accent,
                    jump_perfume_id=pid,
                )
        forgotten_cnt = sum(1 for pid in by_id if pid not in wear_counts)
        filtered_wear_total = sum(cnt for pid, cnt in wear_counts.items() if pid in by_id)
        filtered_avg_long = [avg_long[pid] for pid in by_id if pid in avg_long]
        notes_lbl = "Wpisy (cały profil)" if is_filtered else "Wpisy w dzienniku"
        info_parts = [f"Aplikacje (filtr): {filtered_wear_total} · {notes_lbl}: {total_notes}"]
        if filtered_avg_long:
            mean_h = sum(filtered_avg_long) / len(filtered_avg_long)
            info_parts.append(f"Śr. Twoja trwałość: ~{mean_h:.1f} h")
        if by_id:
            info_parts.append(f"Nielogowane w kolekcji: {forgotten_cnt}/{len(by_id)}")
        lbl = set_plain_text_format(QLabel(" · ".join(info_parts)))
        lbl.setProperty("muted", True)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._wear_box.addWidget(lbl)
        if forgotten_cnt > 0:
            btn_unworn = QPushButton("🧹 Przeglądaj nielogowane")
            btn_unworn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
            btn_unworn.clicked.connect(self.declutterRequested.emit)
            self._wear_box.addWidget(btn_unworn, 0, Qt.AlignmentFlag.AlignLeft)

    def _refresh_arena_summary(self, owned: list[Perfume], *, owned_raw: list[Perfume] | None = None) -> None:
        clear_layout_widgets(self._arena_box)
        self._last_arena_top_lines: list[str] = []
        if self._get_ranking_sessions is None:
            self._add_empty(self._arena_box, "Rozegraj pierwsze czwórki w ⚔️ Arenie Testów.")
            return
        from src.ranking_engine import compute_rankings  # noqa: PLC0415

        sessions = self._get_ranking_sessions()
        completed = [s for s in sessions if getattr(s, "status", "completed") == "completed"]
        base_pool = owned_raw if owned_raw is not None else owned
        is_filtered = len(base_pool) != len(owned)
        tested_ids = {int(it.perfume_id) for s in completed for it in getattr(s, "items", ())}
        extra_wl = self._get_perfumes("wishlist") if self._get_perfumes is not None else []
        extra_sh = self._get_perfumes("shop") if self._get_perfumes is not None else []
        seen_pids: set[int] = set()
        universe: list[Perfume] = []
        for p in (*base_pool, *extra_wl, *extra_sh):
            if p.id is None:
                continue
            pid = int(p.id)
            if pid in seen_pids:
                continue
            if p.list_type == "owned" or pid in tested_ids:
                universe.append(p)
                seen_pids.add(pid)
        if not universe:
            universe = list(base_pool)
        stats, ov = compute_rankings(universe, completed, compute_last_delta=False)  # type: ignore[arg-type]
        if ov.completed_sessions == 0:
            self._add_empty(self._arena_box, "Brak zakończonych sesji w Arenie Testów.")
            return
        by_id = {int(p.id): p for p in universe if p.id is not None}
        tested_top = [st for st in stats if st.sessions_count > 0 and st.perfume_id in by_id][:4]
        if tested_top:
            mx_score = max(1, max(st.display_score for st in tested_top))
            for st in tested_top:
                p = by_id[st.perfume_id]
                self._last_arena_top_lines.append(f"#{st.rank_index} {p.display_title} ({st.display_score} pkt)")
                self._add_bar(
                    self._arena_box,
                    f"#{st.rank_index} {p.display_title}",
                    f"{st.display_score} pkt ({st.confidence_pct}%)",
                    max(10, int((st.display_score / mx_score) * 100)),
                    self._palette.blue,
                    jump_perfume_id=st.perfume_id,
                )
        scope_note = " · wyniki globalne z pełnej kolekcji" if is_filtered else ""
        meta = set_plain_text_format(
            QLabel(
                f"Sesje: {ov.completed_sessions} · Przetestowane: {ov.tested_perfumes}/{ov.total_perfumes} "
                f"· Śr. pewność: {ov.avg_confidence_pct}%{scope_note}"
            )
        )
        meta.setProperty("muted", True)
        meta.setWordWrap(True)
        meta.setStyleSheet("font-size: 11px; background: transparent;")
        self._arena_box.addWidget(meta)

    def _refresh_budget(self, owned: list[Perfume], wishlist: list[Perfume]) -> None:
        clear_layout_widgets(self._budget_box)
        owned_prices = [v for p in owned if (v := _extract_pln_price(p, include_remaining_pct=True)) is not None]
        owned_priced_count = sum(1 for p in owned if _extract_pln_price(p, include_remaining_pct=False) is not None)
        non_empty_priced = sum(
            1
            for p in owned
            if _extract_pln_price(p, include_remaining_pct=False) is not None and p.remaining_pct != 0
        )
        empty_priced = max(0, owned_priced_count - non_empty_priced)
        wish_prices = [v for p in wishlist if (v := _extract_pln_price(p, include_remaining_pct=False)) is not None]
        if not owned_prices and owned_priced_count == 0 and not wish_prices:
            self._add_empty(
                self._budget_box,
                "Uzupełnij ceny perfum lub pobierz dane z PerfumeHub, aby zobaczyć wartość kolekcji i życzeń.",
            )
            return
        total_owned = sum(owned_prices)
        total_wish = sum(wish_prices)
        mx = max(1.0, total_owned, total_wish)
        if owned_priced_count > 0:
            avg_o = total_owned / non_empty_priced if non_empty_priced > 0 else 0.0
            empty_sfx = f", {empty_priced} pustych 0%" if empty_priced else ""
            self._add_bar(
                self._budget_box,
                f"Kolekcja ({non_empty_priced}/{len(owned)} niepustych z ceną{empty_sfx})",
                f"{total_owned:,.0f} zł (śr. {avg_o:.0f} zł)".replace(",", " "),
                int((total_owned / mx) * 100),
                self._palette.success,
                on_click=self.ledgerRequested.emit,
                tooltip="Kliknij, aby otworzyć Księgę Transakcji i CPW",
            )
        if wish_prices:
            avg_w = total_wish / len(wish_prices)
            wl_scope_note = (
                " — wszystkie (Kolekcja: pełne)"
                if (hasattr(self, "_chk_full_bottles") and self._chk_full_bottles.isChecked())
                else ""
            )
            self._add_bar(
                self._budget_box,
                f"Lista życzeń ({len(wish_prices)}/{len(wishlist)} z ceną{wl_scope_note})",
                f"{total_wish:,.0f} zł (śr. {avg_w:.0f} zł)".replace(",", " "),
                int((total_wish / mx) * 100),
                self._palette.warning,
                on_click=self.ledgerRequested.emit,
                tooltip="Kliknij, aby otworzyć Księgę Transakcji i CPW",
            )
