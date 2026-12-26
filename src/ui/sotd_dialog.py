"""Dialog „✨ Co dziś nałożyć?” (SOTD — Scent of the Day)."""

from __future__ import annotations

import contextlib
import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import ClassVar

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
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
    QVBoxLayout,
    QWidget,
)

from src.database import PerfumeDatabase
from src.models import Perfume
from src.ranking_engine import PerfumeRatingStats
from src.sotd_recommender import detect_current_season, recommend_sotd
from src.ui.filter_options import (
    SEASON_FILTER_OPTIONS,
    TIME_OF_DAY_FILTER_OPTIONS,
    populate_combo_options,
)
from src.ui.layering_dialog import is_full_bottle_candidate
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    FlowLayout,
    PixmapCache,
    clear_layout_widgets,
    escape_qt_mnemonic,
    set_plain_text_format,
    show_plain_message,
)


class _WeatherFetchThread(QThread):
    """Nieblokujący wątek pobierający pogodę z Open-Meteo dla miasta."""

    weatherLoaded = Signal(object)

    def __init__(self, city: str, *, force: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._city = city
        self._force = force

    def run(self) -> None:
        from src.weather_service import fetch_weather_for_city  # noqa: PLC0415

        self.weatherLoaded.emit(fetch_weather_for_city(self._city, force=self._force))


class SotdDialog(QDialog):
    """Proponuje Top 3 zapachy z kolekcji na dziś z opcją 1-klikowego zapisu aplikacji w Dzienniku."""

    _DETACHED_WEATHER_THREADS: ClassVar[list[QThread]] = []

    def __init__(
        self,
        db: PerfumeDatabase,
        owned_perfumes: Sequence[Perfume],
        *,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("✨ Co dziś nałożyć? — Doradca Dnia (SOTD)")
        self.resize(700, 560)
        self._db = db
        self._perfumes = list(owned_perfumes)
        self._arena_stats = arena_stats_by_id or {}
        self._on_jump_perfume = on_jump_perfume
        self._palette = palette
        self._wear_summary = db.get_wear_analytics()
        self.selected_worn_id: int | None = None
        self.selected_reminder_minutes: int = 0
        self.jump_to_perfume_id: int | None = None
        self.layering_perfume: Perfume | None = None
        self.created_note_id: int | None = None
        self.deducted_ml_info: str = ""
        self.deducted_pct_changed: bool = False
        self.prev_remaining_pct: int | None = None
        self.prev_worn_ml_acc: float | None = None
        self._dismissed_ids: set[int] = self._load_today_dismissed_ids()
        self._dismissed_stack: list[int] = []
        self._pinned_ids: set[int] = set()
        self._reroll_avoid_ids: set[int] = set()
        self._reroll_history: list[list[int]] = []
        self._undo_actions_stack: list[str] = []
        self._season_manually_chosen: bool = False
        self._last_shown_ids: list[int] = []
        self._current_weather: object | None = None
        self._weather_thread: _WeatherFetchThread | None = None

        self._tag_debounce = QTimer(self)
        self._tag_debounce.setSingleShot(True)
        self._tag_debounce.setInterval(220)
        self._tag_debounce.timeout.connect(self._refresh_recommendations)

        self._build_ui()
        self._refresh_recommendations()
        if self._chk_auto_weather.isChecked() and self._weather_city_edit.text().strip():
            QTimer.singleShot(0, lambda: self._on_fetch_weather_async(force=False))

    def done(self, result: int) -> None:
        self._tag_debounce.stop()
        t = self._weather_thread
        if t is not None and t.isRunning():
            with contextlib.suppress(RuntimeError, TypeError):
                t.weatherLoaded.disconnect(self._apply_weather_result)
            t.setParent(None)
            SotdDialog._DETACHED_WEATHER_THREADS.append(t)
            t.finished.connect(lambda thr=t: SotdDialog._DETACHED_WEATHER_THREADS.remove(thr) if thr in SotdDialog._DETACHED_WEATHER_THREADS else None)
            self._weather_thread = None
        super().done(result)

    def _skip_days_setting_key(self) -> str:
        pid = self._db.active_profile_id
        return f"sotd_skip_days_p{int(pid)}" if pid is not None else "sotd_skip_days"

    def _full_bottles_setting_key(self) -> str:
        pid = self._db.active_profile_id
        return f"sotd_full_bottles_p{int(pid)}" if pid is not None else "sotd_full_bottles"

    def _dismissed_setting_key(self) -> str:
        pid = self._db.active_profile_id
        return f"sotd_dismissed_p{int(pid)}" if pid is not None else "sotd_dismissed"

    def _auto_weather_setting_key(self) -> str:
        pid = self._db.active_profile_id
        return f"sotd_auto_weather_p{int(pid)}" if pid is not None else "sotd_auto_weather"

    def _top_k_setting_key(self) -> str:
        pid = self._db.active_profile_id
        return f"sotd_top_k_p{int(pid)}" if pid is not None else "sotd_top_k"

    def _capsule_setting_key(self) -> str:
        pid = self._db.active_profile_id
        return f"sotd_capsule_p{int(pid)}" if pid is not None else "sotd_capsule"

    def _auto_deduct_setting_key(self) -> str:
        pid = self._db.active_profile_id
        return f"auto_deduct_sprays_p{int(pid)}" if pid is not None else "auto_deduct_sprays"

    def _sprays_per_wear_default(self) -> int:
        from src.ledger_analytics import resolve_sprays_per_wear  # noqa: PLC0415

        return resolve_sprays_per_wear(self._db, self._db.active_profile_id)

    def _on_auto_weather_toggled(self, checked: bool) -> None:
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._auto_weather_setting_key(), "1" if checked else "0")

    def _sync_subtitle_top_k(self) -> None:
        if hasattr(self, "_sub_lbl") and hasattr(self, "_top_k_combo"):
            val = int(self._top_k_combo.currentData() or 3)
            self._sub_lbl.setText(
                f"Dobiera Top {val} zapachy z Twojej kolekcji na podstawie pory roku, pory dnia, rankingu Areny "
                "oraz historii aplikacji z Dziennika."
            )

    def _on_top_k_changed(self) -> None:
        val = int(self._top_k_combo.currentData() or 3)
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._top_k_setting_key(), str(val))
        self._sync_subtitle_top_k()
        self._refresh_recommendations()

    def _on_capsule_pool_changed(self) -> None:
        cid = self._capsule_combo.currentData()
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._capsule_setting_key(), str(cid) if isinstance(cid, int) else "")
        self._refresh_recommendations()

    def _on_auto_deduct_toggled(self, checked: bool) -> None:
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._auto_deduct_setting_key(), "1" if checked else "0")

    def _load_today_dismissed_ids(self) -> set[int]:
        import json  # noqa: PLC0415

        today_iso = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d")
        raw = self._db.get_setting(self._dismissed_setting_key(), "").strip()
        if not raw:
            return set()
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("date") == today_iso and isinstance(data.get("ids"), list):
                return {int(x) for x in data["ids"] if isinstance(x, int)}
        except (ValueError, TypeError):
            pass
        return set()

    def _save_today_dismissed_ids(self) -> None:
        import json  # noqa: PLC0415

        today_iso = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d")
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(
                self._dismissed_setting_key(),
                json.dumps({"date": today_iso, "ids": sorted(self._dismissed_ids)}),
            )

    def _drop_last_undo_action(self, kind: str) -> None:
        for idx in range(len(self._undo_actions_stack) - 1, -1, -1):
            if self._undo_actions_stack[idx] == kind:
                self._undo_actions_stack.pop(idx)
                return

    def _on_reroll_clicked(self) -> None:
        if self._last_shown_ids:
            self._reroll_history.append(list(self._last_shown_ids))
            self._undo_actions_stack.append("reroll")
        unpinned = [pid for pid in self._last_shown_ids if pid not in self._pinned_ids]
        self._reroll_avoid_ids.update(unpinned)
        self._refresh_recommendations(from_reroll=True)

    def _on_prev_reroll_clicked(self) -> None:
        if not self._reroll_history:
            return
        prev_ids = self._reroll_history.pop()
        self._drop_last_undo_action("reroll")
        self._reroll_avoid_ids.difference_update(prev_ids)
        self._refresh_recommendations(from_reroll=True, forced_ids=prev_ids)

    def _toggle_pin(self, perfume_id: int) -> None:
        if perfume_id in self._pinned_ids:
            self._pinned_ids.discard(perfume_id)
        else:
            self._pinned_ids.add(perfume_id)
        self._refresh_recommendations(from_reroll=True, forced_ids=list(self._last_shown_ids))

    def _on_season_user_changed(self) -> None:
        self._season_manually_chosen = True
        self._refresh_recommendations()

    def _on_clear_weather_clicked(self) -> None:
        self._current_weather = None
        self._weather_city_edit.clear()
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._weather_city_key, "")
        self._weather_lbl.setProperty("tone", "")
        self._weather_lbl.setProperty("muted", True)
        self._weather_lbl.style().unpolish(self._weather_lbl)
        self._weather_lbl.style().polish(self._weather_lbl)
        self._weather_lbl.setText("")
        if hasattr(self, "_btn_clear_weather"):
            self._btn_clear_weather.hide()
        self._season_manually_chosen = False
        self._refresh_recommendations()

    def _on_sotd_shortcut_reroll(self) -> None:
        from PySide6.QtWidgets import QAbstractButton, QComboBox  # noqa: PLC0415

        if not isinstance(self.focusWidget(), (QLineEdit, QSpinBox, QComboBox, QAbstractButton)):
            self._on_reroll_clicked()

    def _on_sotd_shortcut_undo(self) -> None:
        if isinstance(self.focusWidget(), QLineEdit):
            return
        while self._undo_actions_stack:
            kind = self._undo_actions_stack.pop()
            if kind == "dismiss" and self._dismissed_stack:
                self._undo_actions_stack.append(kind)
                self._on_undo_dismiss()
                return
            if kind == "reroll" and self._reroll_history:
                self._undo_actions_stack.append(kind)
                self._on_prev_reroll_clicked()
                return
        if self._dismissed_stack:
            self._on_undo_dismiss()
        elif self._reroll_history:
            self._on_prev_reroll_clicked()

    def _on_sotd_shortcut_pick(self, idx: int) -> None:
        from PySide6.QtWidgets import QAbstractButton, QComboBox  # noqa: PLC0415

        if isinstance(self.focusWidget(), (QLineEdit, QSpinBox, QComboBox, QAbstractButton)):
            return
        if 0 <= idx < len(self._last_shown_ids):
            self._on_wear_today(self._last_shown_ids[idx], confirm_duplicate=True)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = QLabel("✨ Co dziś nałożyć?")
        hdr.setProperty("sectionTitle", True)
        self._sub_lbl = QLabel(
            "Dobiera Top 3 zapachy z Twojej kolekcji na podstawie pory roku, pory dnia, rankingu Areny "
            "oraz historii aplikacji z Dziennika."
        )
        self._sub_lbl.setProperty("muted", True)
        self._sub_lbl.setWordWrap(True)
        root.addWidget(hdr)
        root.addWidget(self._sub_lbl)

        from src.models import parse_note_timestamp  # noqa: PLC0415

        today_date = datetime.now(tz=UTC).astimezone().date()
        worn_today = [
            p.display_title
            for p in self._perfumes
            if p.id is not None
            and (ts := self._wear_summary.last_worn_at.get(int(p.id), ""))
            and (dt := parse_note_timestamp(ts)) is not None
            and dt.date() == today_date
        ]
        if worn_today:
            today_banner = set_plain_text_format(QLabel(f"🧴 Dziś już zalogowano: {', '.join(worn_today[:4])}"))
            today_banner.setWordWrap(True)
            today_banner.setStyleSheet(
                f"font-size: 11.5px; font-weight: 600; color: {self._palette.success}; background: transparent;"
            )
            root.addWidget(today_banner)

        # Panel filtrów SOTD
        flt_card = QFrame()
        flt_card.setProperty("card", "subtle")
        fl_outer = QVBoxLayout(flt_card)
        fl_outer.setContentsMargins(12, 10, 12, 10)
        fl_holder = QWidget()
        fl_holder.setObjectName("SotdFilterHolder")
        fl_holder.setStyleSheet("#SotdFilterHolder { background: transparent; }")
        fl = FlowLayout(fl_holder, margin=0, h_spacing=8, v_spacing=6)
        fl_outer.addWidget(fl_holder)

        self._season_combo = QComboBox()
        populate_combo_options(self._season_combo, SEASON_FILTER_OPTIONS, all_label="Pora roku: dowolna")
        cur_s = detect_current_season()
        idx_s = self._season_combo.findData(cur_s)
        if idx_s >= 0:
            self._season_combo.setCurrentIndex(idx_s)
        self._season_combo.currentIndexChanged.connect(self._on_season_user_changed)

        self._time_combo = QComboBox()
        populate_combo_options(self._time_combo, TIME_OF_DAY_FILTER_OPTIONS, all_label="Pora dnia: dowolna")
        cur_hour = datetime.now(tz=UTC).astimezone().hour
        auto_tod = "day" if 6 <= cur_hour < 17 else "night"
        idx_t = self._time_combo.findData(auto_tod)
        if idx_t >= 0:
            self._time_combo.setCurrentIndex(idx_t)
        self._time_combo.currentIndexChanged.connect(self._refresh_recommendations)

        self._tag_edit = QLineEdit()
        self._tag_edit.setClearButtonEnabled(True)
        self._tag_edit.setPlaceholderText("Okazja / tag / akord (np. Biuro, Randka)...")
        self._tag_edit.textChanged.connect(self._tag_debounce.start)
        self._tag_edit.returnPressed.connect(self._refresh_recommendations)

        skip_lbl = QLabel("Pomiń z ost.")
        skip_lbl.setProperty("muted", True)
        self._skip_spin = QSpinBox()
        self._skip_spin.setRange(0, 60)
        saved_skip = self._db.get_setting(self._skip_days_setting_key(), "").strip()
        if not saved_skip:
            saved_skip = self._db.get_setting("sotd_skip_days", "5").strip()
        self._skip_spin.setValue(int(saved_skip) if (saved_skip.isascii() and saved_skip.isdigit()) else 5)
        self._skip_spin.setSuffix(" dni")
        self._skip_spin.valueChanged.connect(self._on_skip_changed)

        self._pool_mode_combo = QComboBox()
        self._pool_mode_combo.addItem("Wszystkie formy", "all")
        self._pool_mode_combo.addItem("🧴 Tylko pełne flakony", "full")
        self._pool_mode_combo.addItem("🧪 Tylko odlewki i próbki", "samples")
        self._pool_mode_combo.addItem("📉 Denkowanie (≤20% lub próbki)", "pan")
        self._pool_mode_combo.setToolTip("Zawęża pulę propozycji na dziś do wybranej formy lub końcówek do zdenkowania")
        saved_fb = self._db.get_setting(self._full_bottles_setting_key(), "").strip()
        initial_mode = saved_fb if saved_fb in ("all", "full", "samples", "pan") else ("full" if saved_fb == "1" else "all")
        pm_idx = self._pool_mode_combo.findData(initial_mode)
        self._pool_mode_combo.setCurrentIndex(pm_idx if pm_idx >= 0 else 0)
        self._pool_mode_combo.currentIndexChanged.connect(self._on_pool_mode_changed)

        # Ukryty alias dla kompatybilności z istniejącymi wywołaniami/testami
        self._chk_full_bottles = QCheckBox("Tylko pełne flakony")
        self._chk_full_bottles.setChecked(initial_mode == "full")
        self._chk_full_bottles.toggled.connect(self._on_full_bottles_changed)
        self._chk_full_bottles.hide()

        self._top_k_combo = QComboBox()
        for k in (3, 5, 10):
            self._top_k_combo.addItem(f"Top {k}", k)
        saved_k = self._db.get_setting(self._top_k_setting_key(), "3").strip()
        if saved_k.isascii() and saved_k.isdigit():
            k_idx = self._top_k_combo.findData(int(saved_k))
            if k_idx >= 0:
                self._top_k_combo.setCurrentIndex(k_idx)
        self._top_k_combo.currentIndexChanged.connect(self._on_top_k_changed)
        self._sync_subtitle_top_k()

        self._capsule_combo = QComboBox()
        self._capsule_combo.setToolTip("Ogranicz propozycje dnia do zapisanej Kapsuły / Tacy Miesiąca lub wyjazdu")
        self._capsule_combo.addItem("Pula: cała kolekcja", None)
        for cap in self._db.list_capsules():
            if cap.id is not None:
                self._capsule_combo.addItem(f"🧳 {cap.name} ({len(cap.items)})", int(cap.id))
        saved_cap = self._db.get_setting(self._capsule_setting_key(), "").strip()
        if saved_cap.isascii() and saved_cap.isdigit():
            cap_idx = self._capsule_combo.findData(int(saved_cap))
            if cap_idx >= 0:
                self._capsule_combo.setCurrentIndex(cap_idx)
        self._capsule_combo.currentIndexChanged.connect(self._on_capsule_pool_changed)

        btn_reroll = QPushButton("🎲 Losuj")
        btn_reroll.setToolTip("Losuje kolejną pulę propozycji (R), pomijając już pokazane nieprzypięte karty")
        btn_reroll.clicked.connect(self._on_reroll_clicked)
        self._btn_prev_reroll = QPushButton("← Poprzednie")
        self._btn_prev_reroll.setToolTip("Wraca do poprzedniego zestawu propozycji (Ctrl+Z)")
        self._btn_prev_reroll.clicked.connect(self._on_prev_reroll_clicked)
        self._btn_prev_reroll.hide()

        fl.addWidget(self._season_combo)
        fl.addWidget(self._time_combo)
        fl.addWidget(self._capsule_combo)
        self._tag_edit.setMinimumWidth(190)
        fl.addWidget(self._tag_edit)
        fl.addWidget(self._pool_mode_combo)
        fl.addWidget(self._top_k_combo)
        fl.addWidget(skip_lbl)
        fl.addWidget(self._skip_spin)
        fl.addWidget(btn_reroll)
        fl.addWidget(self._btn_prev_reroll)
        root.addWidget(flt_card)

        # Opcjonalny kontekst pogodowy Open-Meteo (domyślnie wyłączony — pobierany tylko na kliknięcie)
        w_row = QHBoxLayout()
        w_row.setSpacing(6)
        pid_w = self._db.active_profile_id
        self._weather_city_key = f"weather_city_p{int(pid_w)}" if pid_w is not None else "weather_city"
        self._weather_city_edit = QLineEdit(self._db.get_setting(self._weather_city_key, ""))
        self._weather_city_edit.setClearButtonEnabled(True)
        self._weather_city_edit.setPlaceholderText("Miasto dla Open-Meteo (np. Warszawa)...")
        self._weather_city_edit.setMaximumWidth(230)
        self._weather_city_edit.returnPressed.connect(lambda: self._on_fetch_weather_async(force=True))
        self._weather_city_edit.textChanged.connect(
            lambda txt: (not txt.strip()) and self._current_weather is not None and self._on_clear_weather_clicked()
        )
        self._btn_weather = QPushButton("🌦 Pobierz pogodę")
        self._btn_weather.setToolTip("Opcjonalnie pobiera bieżącą pogodę z Open-Meteo w tle i dostosowuje porę roku")
        self._btn_weather.clicked.connect(lambda: self._on_fetch_weather_async(force=True))
        self._btn_clear_weather = QPushButton("✕ Wyczyść pogodę")
        self._btn_clear_weather.setToolTip("Usuwa pobraną pogodę i zapisane miasto")
        self._btn_clear_weather.clicked.connect(self._on_clear_weather_clicked)
        self._btn_clear_weather.hide()
        self._chk_auto_weather = QCheckBox("Auto")
        self._chk_auto_weather.setToolTip("Automatycznie pobiera pogodę z Open-Meteo przy otwarciu okna SOTD (korzysta z 30-min cache)")
        self._chk_auto_weather.setChecked(self._db.get_setting(self._auto_weather_setting_key(), "0").strip() == "1")
        self._chk_auto_weather.toggled.connect(self._on_auto_weather_toggled)
        self._weather_lbl = set_plain_text_format(QLabel(""))
        self._weather_lbl.setWordWrap(True)
        self._weather_lbl.setProperty("muted", True)
        w_row.addWidget(self._weather_city_edit)
        w_row.addWidget(self._btn_weather)
        w_row.addWidget(self._btn_clear_weather)
        w_row.addWidget(self._chk_auto_weather)
        w_row.addWidget(self._weather_lbl, 1)
        root.addLayout(w_row)

        wear_row = QHBoxLayout()
        wear_row.setSpacing(8)
        self._wear_note_edit = QLineEdit()
        self._wear_note_edit.setClearButtonEnabled(True)
        self._wear_note_edit.setPlaceholderText("Opcjonalna notatka przy „Zakładam dziś!” (np. 3 psiknięcia, biuro)...")
        self._sprays_spin = QSpinBox()
        self._sprays_spin.setRange(1, 30)
        pid_prof = self._db.active_profile_id
        sp_key = f"sotd_sprays_p{int(pid_prof)}" if pid_prof is not None else "sotd_sprays"
        saved_sp = self._db.get_setting(sp_key, "").strip()
        self._sprays_spin.setValue(int(saved_sp) if saved_sp.isdigit() else self._sprays_per_wear_default())
        self._sprays_spin.setSuffix(" psik.")
        self._sprays_spin.setToolTip("Liczba psików przy aplikacji (używana do opcjonalnego odliczania % flakonu; 10 psik. = 1 ml)")
        self._sprays_spin.valueChanged.connect(self._on_sprays_changed)
        self._chk_auto_deduct = QCheckBox("💧 Odejmuj z %")
        self._chk_auto_deduct.setToolTip(
            "Opcjonalnie: po kliknięciu „Zakładam dziś!” zmniejsza poziom flakonu (%) proporcjonalnie do wpisanych psików (tylko gdy znana jest pojemność ml)."
        )
        self._chk_auto_deduct.setChecked(self._db.get_setting(self._auto_deduct_setting_key(), "0").strip() == "1")
        self._chk_auto_deduct.toggled.connect(self._on_auto_deduct_toggled)
        self._remind_combo = QComboBox()
        self._remind_combo.setToolTip("Opcjonalny timer kontroli projekcji / drydownu uruchamiany po kliknięciu „Zakładam dziś!”")
        self._remind_combo.addItem("⏰ Przypomnienie: brak", 0)
        self._remind_combo.addItem("⏰ za 30 min", 30)
        self._remind_combo.addItem("⏰ za 1h", 60)
        self._remind_combo.addItem("⏰ za 2h", 120)
        self._remind_combo.addItem("⏰ za 4h", 240)
        rm_key = f"sotd_reminder_min_p{int(pid_prof)}" if pid_prof is not None else "sotd_reminder_min"
        saved_rm = self._db.get_setting(rm_key, "0").strip()
        if saved_rm.isdigit() and (rm_idx := self._remind_combo.findData(int(saved_rm))) >= 0:
            self._remind_combo.setCurrentIndex(rm_idx)
        self._remind_combo.currentIndexChanged.connect(
            lambda _i, k=rm_key: self._safe_set_setting(k, str(int(self._remind_combo.currentData() or 0)))
        )
        wear_row.addWidget(self._wear_note_edit, 1)
        wear_row.addWidget(self._sprays_spin)
        wear_row.addWidget(self._chk_auto_deduct)
        wear_row.addWidget(self._remind_combo)
        root.addLayout(wear_row)

        # Klikalne chipy najpopularniejszych tagów z kolekcji użytkownika
        tag_counts: Counter[str] = Counter()
        for p in self._perfumes:
            for t in p.user_tags:
                if t.strip():
                    tag_counts[t.strip()] += 1
        if tag_counts:
            chip_row = QHBoxLayout()
            chip_row.setSpacing(6)
            for tag_name, _cnt in tag_counts.most_common(6):
                chip = QPushButton(f"#{escape_qt_mnemonic(tag_name)}")
                chip.setProperty("variant", "chip")
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setStyleSheet("padding: 2px 8px; font-size: 11px;")
                chip.clicked.connect(lambda _=False, tn=tag_name: self._on_tag_chip_clicked(tn))
                chip_row.addWidget(chip)
            chip_row.addStretch()
            root.addLayout(chip_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._results_holder = QWidget()
        self._results_holder.setObjectName("SotdResultsHolder")
        self._results_holder.setStyleSheet("#SotdResultsHolder { background: transparent; }")
        self._results_layout = QVBoxLayout(self._results_holder)
        self._results_layout.setContentsMargins(0, 0, 4, 0)
        self._results_layout.setSpacing(10)
        scroll.setWidget(self._results_holder)
        root.addWidget(scroll, 1)

        btns = QHBoxLayout()
        self._btn_undo_dismiss = QPushButton("↩ Cofnij odrzucenie")
        self._btn_undo_dismiss.setProperty("variant", "chip")
        self._btn_undo_dismiss.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_undo_dismiss.clicked.connect(self._on_undo_dismiss)
        self._btn_undo_dismiss.hide()
        self._btn_reset_dismissed = QPushButton("↺ Resetuj pominięte")
        self._btn_reset_dismissed.setProperty("variant", "chip")
        self._btn_reset_dismissed.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reset_dismissed.clicked.connect(self._on_reset_dismissed)
        self._btn_reset_dismissed.hide()
        self._pool_status_lbl = set_plain_text_format(QLabel(""))
        self._pool_status_lbl.setProperty("muted", True)
        btns.addWidget(self._btn_undo_dismiss)
        btns.addWidget(self._btn_reset_dismissed)
        btns.addWidget(self._pool_status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.reject)
        btns.addWidget(btn_close)
        root.addLayout(btns)
        from PySide6.QtGui import QKeySequence, QShortcut  # noqa: PLC0415

        QShortcut(QKeySequence("R"), self, activated=self._on_sotd_shortcut_reroll)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self._on_sotd_shortcut_undo)
        for idx_k, key_s in [*((i, str(i + 1)) for i in range(9)), (9, "0")]:
            QShortcut(QKeySequence(key_s), self, activated=lambda i=idx_k: self._on_sotd_shortcut_pick(i))

    def _safe_set_setting(self, key: str, value: str) -> None:
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(key, value)

    def _refresh_recommendations(self, *, from_reroll: bool = False, forced_ids: list[int] | None = None) -> None:
        self._tag_debounce.stop()
        clear_layout_widgets(self._results_layout)
        if not from_reroll:
            self._reroll_avoid_ids.clear()
            self._reroll_history.clear()
            self._undo_actions_stack = [k for k in self._undo_actions_stack if k != "reroll"]
        if hasattr(self, "_btn_prev_reroll"):
            self._btn_prev_reroll.setVisible(bool(self._reroll_history))
        if hasattr(self, "_btn_reset_dismissed"):
            if self._dismissed_ids:
                from PySide6.QtWidgets import QMenu  # noqa: PLC0415

                self._btn_reset_dismissed.setText(f"↺ Pominięte ({len(self._dismissed_ids)}) ▾")
                rmenu = QMenu(self._btn_reset_dismissed)
                by_id_p = {int(p.id): p for p in self._perfumes if p.id is not None}
                for d_id in sorted(self._dismissed_ids):
                    p_d = by_id_p.get(int(d_id))
                    lbl_d = p_d.display_title if p_d is not None else f"Perfum #{d_id}"
                    rmenu.addAction(f"Przywróć: {lbl_d}", lambda _c=False, pid=int(d_id): self._on_restore_single_dismissed(pid))
                rmenu.addSeparator()
                rmenu.addAction("Przywróć wszystkie", self._on_reset_dismissed)
                self._btn_reset_dismissed.setMenu(rmenu)
                self._btn_reset_dismissed.show()
            else:
                self._btn_reset_dismissed.setMenu(None)
                self._btn_reset_dismissed.hide()
        if hasattr(self, "_btn_undo_dismiss"):
            self._btn_undo_dismiss.setVisible(bool(self._dismissed_stack))
        if hasattr(self, "_pool_status_lbl"):
            self._pool_status_lbl.setText("")
        pool = self._perfumes
        if hasattr(self, "_capsule_combo"):
            cap_id = self._capsule_combo.currentData()
            if isinstance(cap_id, int):
                cap = self._db.get_capsule(cap_id)
                if cap is not None:
                    allowed = {int(it.perfume_id) for it in cap.items}
                    pool = [p for p in pool if p.id is not None and int(p.id) in allowed]
        pool_mode = str(self._pool_mode_combo.currentData() or "all") if hasattr(self, "_pool_mode_combo") else "all"
        if pool_mode == "all" and hasattr(self, "_chk_full_bottles") and self._chk_full_bottles.isChecked():
            pool_mode = "full"
        if pool_mode == "full":
            pool = [p for p in pool if is_full_bottle_candidate(p)]
        elif pool_mode == "samples":
            pool = [p for p in pool if not is_full_bottle_candidate(p)]
        elif pool_mode == "pan":
            pool = [
                p
                for p in pool
                if (not is_full_bottle_candidate(p))
                or (p.remaining_pct is not None and 0 < int(p.remaining_pct) <= 20)
            ]
        excluded = (set(self._dismissed_ids) | set(self._reroll_avoid_ids)) - set(self._pinned_ids)
        top_k = int(self._top_k_combo.currentData() or 3) if hasattr(self, "_top_k_combo") else 3
        pinned_recs = []
        pool_by_id = {int(p.id): p for p in pool if p.id is not None}
        if forced_ids:
            recs = recommend_sotd(
                [pool_by_id[pid] for pid in forced_ids if pid in pool_by_id and pid not in self._dismissed_ids],
                season=str(self._season_combo.currentData() or ""),
                time_of_day=str(self._time_combo.currentData() or ""),
                tag=self._tag_edit.text().strip(),
                skip_recent_days=self._skip_spin.value(),
                last_worn_at=self._wear_summary.last_worn_at,
                arena_stats_by_id=self._arena_stats,
                top_k=max(top_k, len(forced_ids)),
                excluded_ids=self._dismissed_ids,
                weather=self._current_weather,
            )
            order_map = {pid: i for i, pid in enumerate(forced_ids)}
            recs.sort(key=lambda r: order_map.get(int(r.perfume.id or -1), 999))
            recs = recs[:top_k]
        else:
            if self._pinned_ids:
                pinned_pool = [pool_by_id[pid] for pid in sorted(self._pinned_ids) if pid in pool_by_id and pid not in self._dismissed_ids]
                if pinned_pool:
                    pinned_recs = recommend_sotd(
                        pinned_pool,
                        season=str(self._season_combo.currentData() or ""),
                        time_of_day=str(self._time_combo.currentData() or ""),
                        tag=self._tag_edit.text().strip(),
                        skip_recent_days=self._skip_spin.value(),
                        last_worn_at=self._wear_summary.last_worn_at,
                        arena_stats_by_id=self._arena_stats,
                        top_k=len(pinned_pool),
                        excluded_ids=(),
                        weather=self._current_weather,
                    )
            pinned_id_set = {int(r.perfume.id) for r in pinned_recs if r.perfume.id is not None}
            rem_k = max(0, top_k - len(pinned_recs))
            extra_recs = (
                recommend_sotd(
                    pool,
                    season=str(self._season_combo.currentData() or ""),
                    time_of_day=str(self._time_combo.currentData() or ""),
                    tag=self._tag_edit.text().strip(),
                    skip_recent_days=self._skip_spin.value(),
                    last_worn_at=self._wear_summary.last_worn_at,
                    arena_stats_by_id=self._arena_stats,
                    top_k=rem_k,
                    excluded_ids=excluded | pinned_id_set,
                    weather=self._current_weather,
                )
                if rem_k > 0
                else []
            )
            if not extra_recs and rem_k > 0 and self._reroll_avoid_ids:
                self._reroll_avoid_ids.clear()
                extra_recs = recommend_sotd(
                    pool,
                    season=str(self._season_combo.currentData() or ""),
                    time_of_day=str(self._time_combo.currentData() or ""),
                    tag=self._tag_edit.text().strip(),
                    skip_recent_days=self._skip_spin.value(),
                    last_worn_at=self._wear_summary.last_worn_at,
                    arena_stats_by_id=self._arena_stats,
                    top_k=rem_k,
                    excluded_ids=self._dismissed_ids | pinned_id_set,
                    weather=self._current_weather,
                )
                if extra_recs and hasattr(self, "_pool_status_lbl"):
                    self._pool_status_lbl.setText("↻ Przejrzano całą pasującą pulę — zaczynam od nowa.")
            recs = [*pinned_recs, *extra_recs]
        self._last_shown_ids = [int(r.perfume.id) for r in recs if r.perfume.id is not None]
        if not recs:
            unfiltered_matches = recommend_sotd(
                pool,
                season=str(self._season_combo.currentData() or ""),
                time_of_day=str(self._time_combo.currentData() or ""),
                tag=self._tag_edit.text().strip(),
                skip_recent_days=self._skip_spin.value(),
                last_worn_at=self._wear_summary.last_worn_at,
                arena_stats_by_id=self._arena_stats,
                top_k=1,
                excluded_ids=(),
                weather=self._current_weather,
            )
            has_dismissed_match = bool(self._dismissed_ids and unfiltered_matches)
            if not self._perfumes:
                msg = "Dodaj co najmniej jeden zapach do Kolekcji, aby otrzymać propozycje."
            elif has_dismissed_match:
                msg = (
                    f"Pominięto wszystkie pasujące propozycje ({len(self._dismissed_ids)}). "
                    "Zresetuj pominięte lub zmień filtry powyżej."
                )
            else:
                msg = "Brak zapachów spełniających bieżące kryteria — zmień tag, porę roku lub próg dni."
            empty = QLabel(msg)
            empty.setProperty("muted", True)
            empty.setWordWrap(True)
            self._results_layout.addWidget(empty)
            if has_dismissed_match:
                btn_reset_d = QPushButton(f"↺ Resetuj pominięte ({len(self._dismissed_ids)})")
                btn_reset_d.setProperty("variant", "chip")
                btn_reset_d.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_reset_d.clicked.connect(self._on_reset_dismissed)
                self._results_layout.addWidget(btn_reset_d, 0, Qt.AlignmentFlag.AlignLeft)
            return

        medals = ("🥇", "🥈", "🥉")
        for idx, rec in enumerate(recs):
            rank_badge = medals[idx] if idx < len(medals) else f"#{idx + 1}"
            p = rec.perfume
            card = QFrame()
            card.setProperty("card", "true")
            cl = QHBoxLayout(card)
            cl.setContentsMargins(14, 12, 14, 12)
            cl.setSpacing(12)

            thumb = set_plain_text_format(QLabel())
            thumb.setFixedSize(48, 62)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pix = PixmapCache.get(p.image_local_path, 44, 58, dpr=self.devicePixelRatioF())
            if pix is not None:
                thumb.setStyleSheet(
                    f"background-color: #FFFFFF; border-radius: 8px; border: 1px solid {self._palette.border_strong};"
                )
                thumb.setPixmap(pix)
            else:
                thumb.setStyleSheet(
                    f"background-color: {self._palette.surface_alt}; border-radius: 8px; "
                    f"border: 1px solid {self._palette.border_strong}; "
                    f"color: {self._palette.accent}; font-size: 18px; font-weight: 700;"
                )
                thumb.setText(rank_badge)
            cl.addWidget(thumb)

            info = QVBoxLayout()
            info.setSpacing(3)
            title = set_plain_text_format(QLabel(f"{rank_badge} {p.display_title}"))
            title.setWordWrap(True)
            title.setStyleSheet("font-size: 14px; font-weight: 700; background: transparent;")
            reasons_txt = " · ".join(rec.reasons) if rec.reasons else "Dobre dopasowanie do kolekcji"
            reason_lbl = set_plain_text_format(QLabel(reasons_txt))
            reason_lbl.setWordWrap(True)
            reason_lbl.setStyleSheet(
                f"font-size: 11.5px; font-weight: 600; color: {self._palette.accent}; background: transparent;"
            )
            accords_txt = ", ".join(a.name for a in p.accords[:4])
            bottle_bits = [x for x in (p.item_kind, p.volume, f"{p.remaining_pct}%" if p.remaining_pct is not None else "") if x]
            meta_parts = [x for x in (" · ".join(bottle_bits), accords_txt or p.brand) if x]
            wear_cnt = int(self._wear_summary.wear_counts.get(int(p.id), 0)) if (p.id is not None and hasattr(self._wear_summary, "wear_counts")) else 0
            if wear_cnt > 0:
                meta_parts.append(f"Noszony: {wear_cnt}×")
            meta_lbl = set_plain_text_format(QLabel("  |  ".join(meta_parts)))
            meta_lbl.setWordWrap(True)
            meta_lbl.setProperty("muted", True)
            meta_lbl.setStyleSheet("font-size: 11px; background: transparent;")

            info.addWidget(title)
            info.addWidget(reason_lbl)
            info.addWidget(meta_lbl)
            note_short = (p.user_notes or "").strip().splitlines()[0][:90] if (p.user_notes or "").strip() else ""
            if note_short:
                note_lbl = set_plain_text_format(QLabel(f"📝 {note_short}"))
                note_lbl.setProperty("muted", True)
                note_lbl.setStyleSheet("font-size: 10.5px; font-style: italic; background: transparent;")
                info.addWidget(note_lbl)
            recipe_hit = self._find_layering_recipe_for(int(p.id)) if p.id is not None else None
            if recipe_hit is not None:
                btn_rec = QPushButton(f"🧪 Przepis: {recipe_hit.name}")
                btn_rec.setProperty("variant", "chip")
                btn_rec.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_rec.setToolTip("Jednym kliknięciem zaloguj dziś cały przepis z Laboratorium Layeringu")
                btn_rec.clicked.connect(lambda _=False, r=recipe_hit: self._on_apply_layering_recipe(r))
                info.addWidget(btn_rec)
            cl.addLayout(info, 1)

            btn_col = QVBoxLayout()
            btn_col.setSpacing(6)
            btn_wear = QPushButton("🧴 Zakładam dziś!")
            btn_wear.setProperty("variant", "primary")
            btn_wear.setEnabled(p.id is not None)
            if p.id is not None:
                btn_wear.clicked.connect(lambda _=False, pid=int(p.id): self._on_wear_today(pid, confirm_duplicate=True))
            sub_btns = QHBoxLayout()
            sub_btns.setSpacing(4)
            is_pinned = p.id is not None and int(p.id) in self._pinned_ids
            btn_pin = QPushButton("📌" if not is_pinned else "📍")
            btn_pin.setCheckable(True)
            btn_pin.setChecked(is_pinned)
            btn_pin.setToolTip("Przypnij kandydata — nie zniknie podczas losowania (🎲 Losuj)")
            btn_pin.setEnabled(p.id is not None)
            if p.id is not None:
                btn_pin.clicked.connect(lambda _=False, pid=int(p.id): self._toggle_pin(pid))
            btn_show = QPushButton("👁 Pokaż")
            btn_show.setEnabled(p.id is not None)
            if p.id is not None:
                btn_show.clicked.connect(lambda _=False, pid=int(p.id): self._on_jump_to(pid))
            btn_layer = QPushButton("🧪")
            btn_layer.setToolTip("Dobierz partnera do layeringu dla tego zapachu")
            btn_layer.clicked.connect(lambda _=False, perf=p: self._on_layering_for(perf))
            btn_dismiss = QPushButton("✕ Nie dziś")
            btn_dismiss.setToolTip("Pomiń ten zapach dziś i zaproponuj kolejny")
            btn_dismiss.setEnabled(p.id is not None)
            if p.id is not None:
                btn_dismiss.clicked.connect(lambda _=False, pid=int(p.id): self._on_dismiss(pid))
            sub_btns.addWidget(btn_pin)
            sub_btns.addWidget(btn_show)
            sub_btns.addWidget(btn_layer)
            sub_btns.addWidget(btn_dismiss)
            btn_col.addWidget(btn_wear)
            btn_col.addLayout(sub_btns)
            cl.addLayout(btn_col)
            self._results_layout.addWidget(card)

        self._results_layout.addStretch()

    def _on_skip_changed(self, value: int) -> None:
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._skip_days_setting_key(), str(int(value)))
        self._refresh_recommendations()

    def _find_layering_recipe_for(self, perfume_id: int):
        try:
            recipes = getattr(self, "_cached_layering_recipes", None)
            if recipes is None:
                recipes = list(self._db.list_layering_recipes())
                self._cached_layering_recipes = recipes
            for rec in recipes:
                if any(int(it.perfume_id) == int(perfume_id) for it in rec.items):
                    return rec
        except Exception:  # noqa: BLE001
            return None
        return None

    def _on_apply_layering_recipe(self, rec) -> None:
        from src.ledger_analytics import (  # noqa: PLC0415
            apply_spray_deduction,
            resolve_sprays_per_wear,
            snapshot_bottle_ml_accumulators,
        )

        pid_prof = self._db.active_profile_id
        ded_key = f"auto_deduct_sprays_p{int(pid_prof)}" if pid_prof is not None else "auto_deduct_sprays"
        do_deduct = (
            (hasattr(self, "_chk_auto_deduct") and self._chk_auto_deduct.isChecked())
            or self._db.get_setting(ded_key, "0").strip() == "1"
        )
        first_pid = None
        note_ids: list[int] = []
        deduct_snaps: list[tuple[int, int | None, dict[str, object]]] = []
        for it in rec.items:
            p_cur = self._db.get_perfume(int(it.perfume_id))
            if p_cur is None or p_cur.id is None:
                continue
            if first_pid is None:
                first_pid = int(p_cur.id)
            z_part = f" [{it.zone_label}]" if (it.zone_label or "").strip() else ""
            n_obj = self._db.add_perfume_note(
                int(p_cur.id),
                f"Layering: {rec.name} ({it.sprays} psik){z_part}",
                entry_type="start",
            )
            if n_obj is not None and n_obj.id is not None:
                note_ids.append(int(n_obj.id))
            if do_deduct and p_cur.list_type == "owned":
                prev_rem = p_cur.remaining_pct
                prev_acc = snapshot_bottle_ml_accumulators(self._db, int(p_cur.id))
                sprays = max(1, int(it.sprays or resolve_sprays_per_wear(self._db, pid_prof)))
                changed, _info = apply_spray_deduction(self._db, int(p_cur.id), sprays)
                deduct_snaps.append((int(p_cur.id), prev_rem, prev_acc))
                if changed:
                    self.deducted_pct_changed = True
        self.selected_worn_id = first_pid
        self.applied_recipe_name = str(rec.name)
        self.applied_recipe_undo = {
            "recipe_name": str(rec.name),
            "note_ids": note_ids,
            "deduct_snaps": deduct_snaps,
        }
        self.accept()

    def _on_pool_mode_changed(self) -> None:
        mode = str(self._pool_mode_combo.currentData() or "all")
        if hasattr(self, "_chk_full_bottles"):
            self._chk_full_bottles.blockSignals(True)
            self._chk_full_bottles.setChecked(mode == "full")
            self._chk_full_bottles.blockSignals(False)
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._full_bottles_setting_key(), "1" if mode == "full" else ("0" if mode == "all" else mode))
        self._refresh_recommendations()

    def _on_full_bottles_changed(self, checked: bool) -> None:
        if hasattr(self, "_pool_mode_combo"):
            target = "full" if checked else "all"
            idx = self._pool_mode_combo.findData(target)
            if idx >= 0:
                self._pool_mode_combo.blockSignals(True)
                self._pool_mode_combo.setCurrentIndex(idx)
                self._pool_mode_combo.blockSignals(False)
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._full_bottles_setting_key(), "1" if checked else "0")
        self._refresh_recommendations()

    def _on_tag_chip_clicked(self, tag_name: str) -> None:
        if self._tag_edit.text().strip().casefold() == tag_name.strip().casefold():
            self._tag_edit.clear()
        else:
            self._tag_edit.setText(tag_name)

    def _on_dismiss(self, perfume_id: int) -> None:
        if perfume_id not in self._dismissed_ids:
            self._dismissed_ids.add(perfume_id)
            self._dismissed_stack.append(perfume_id)
            self._undo_actions_stack.append("dismiss")
            self._save_today_dismissed_ids()
        self._refresh_recommendations(from_reroll=True)

    def _on_undo_dismiss(self) -> None:
        if not self._dismissed_stack:
            return
        last_id = self._dismissed_stack.pop()
        self._drop_last_undo_action("dismiss")
        self._dismissed_ids.discard(last_id)
        self._save_today_dismissed_ids()
        self._refresh_recommendations(from_reroll=True)

    def _on_restore_single_dismissed(self, perfume_id: int) -> None:
        self._dismissed_ids.discard(perfume_id)
        self._dismissed_stack = [pid for pid in self._dismissed_stack if pid != perfume_id]
        if not self._dismissed_stack:
            self._undo_actions_stack = [k for k in self._undo_actions_stack if k != "dismiss"]
        self._save_today_dismissed_ids()
        self._refresh_recommendations(from_reroll=True)

    def _on_reset_dismissed(self) -> None:
        self._dismissed_ids.clear()
        self._dismissed_stack.clear()
        self._undo_actions_stack = [k for k in self._undo_actions_stack if k != "dismiss"]
        self._save_today_dismissed_ids()
        self._refresh_recommendations()

    def _on_layering_for(self, perfume: Perfume) -> None:
        self.layering_perfume = perfume
        self.accept()

    def _apply_weather_result(self, weather: object | None) -> None:
        if hasattr(self, "_btn_weather"):
            self._btn_weather.setEnabled(True)
            self._btn_weather.setText("🌦 Pobierz pogodę")
        if weather is None:
            from src.weather_service import last_weather_error  # noqa: PLC0415

            self._current_weather = None
            if hasattr(self, "_btn_clear_weather"):
                self._btn_clear_weather.hide()
            err = last_weather_error(self._weather_city_edit.text().strip())
            self._weather_lbl.setProperty("muted", False)
            self._weather_lbl.setProperty("tone", "danger")
            self._weather_lbl.style().unpolish(self._weather_lbl)
            self._weather_lbl.style().polish(self._weather_lbl)
            self._weather_lbl.setText(err or "Nie udało się pobrać pogody (brak sieci lub nieznane miasto).")
            self._refresh_recommendations()
            return
        self._current_weather = weather
        if hasattr(self, "_btn_clear_weather"):
            self._btn_clear_weather.show()
        self._weather_lbl.setProperty("tone", "")
        self._weather_lbl.setProperty("muted", True)
        self._weather_lbl.style().unpolish(self._weather_lbl)
        self._weather_lbl.style().polish(self._weather_lbl)
        summary = weather.summary_text()  # type: ignore[attr-defined]
        advice = weather.advisory_text() if hasattr(weather, "advisory_text") else ""
        self._weather_lbl.setText(f"{summary}  |  {advice}" if advice else summary)
        s_idx = self._season_combo.findData(weather.suggested_season())  # type: ignore[attr-defined]
        if not self._season_manually_chosen and s_idx >= 0 and self._season_combo.currentIndex() != s_idx:
            self._season_combo.blockSignals(True)
            self._season_combo.setCurrentIndex(s_idx)
            self._season_combo.blockSignals(False)
        self._refresh_recommendations()

    def _on_fetch_weather_async(self, *, force: bool = True) -> None:
        city = self._weather_city_edit.text().strip()
        if not city:
            self._current_weather = None
            with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
                self._db.set_setting(self._weather_city_key, "")
            if hasattr(self, "_btn_clear_weather"):
                self._btn_clear_weather.hide()
            self._weather_lbl.setText("Wpisz nazwę miasta.")
            self._refresh_recommendations()
            return
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._weather_city_key, city)
        if self._weather_thread is not None and self._weather_thread.isRunning():
            return
        self._btn_weather.setEnabled(False)
        self._btn_weather.setText("Pobieram...")
        self._weather_lbl.setText("Łączę z Open-Meteo...")
        t = _WeatherFetchThread(city, force=force, parent=self)
        t.weatherLoaded.connect(self._apply_weather_result)
        self._weather_thread = t
        t.start()

    def _on_fetch_weather(self) -> None:
        from src.weather_service import fetch_weather_for_city  # noqa: PLC0415

        city = self._weather_city_edit.text().strip()
        if not city:
            self._current_weather = None
            with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
                self._db.set_setting(self._weather_city_key, "")
            self._weather_lbl.setText("Wpisz nazwę miasta.")
            self._refresh_recommendations()
            return
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self._db.set_setting(self._weather_city_key, city)
        self._apply_weather_result(fetch_weather_for_city(city, force=True))

    def _on_sprays_changed(self, value: int) -> None:
        from src.ledger_analytics import sync_sprays_per_wear  # noqa: PLC0415

        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            sync_sprays_per_wear(self._db, float(value), self._db.active_profile_id)

    def _on_wear_today(self, perfume_id: int, *, confirm_duplicate: bool = False) -> None:
        from src.models import parse_note_timestamp  # noqa: PLC0415

        today_date = datetime.now(tz=UTC).astimezone().date()
        last_raw = self._wear_summary.last_worn_at.get(perfume_id, "") or ""
        last_parsed = parse_note_timestamp(last_raw) if last_raw else None
        if confirm_duplicate and last_parsed is not None and last_parsed.date() == today_date:
            reply = show_plain_message(
                self,
                "Już zalogowano dzisiaj",
                "Ten zapach był już dzisiaj zalogowany w Dzienniku. Zapisać kolejną aplikację?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        custom_note = self._wear_note_edit.text().strip() if hasattr(self, "_wear_note_edit") else ""
        note_text = custom_note or "Aplikacja — wybór dnia (SOTD)"
        entry = None
        try:
            entry = self._db.add_perfume_note(perfume_id, note_text, entry_type="start")
            if self._current_weather is not None and entry.id is not None:
                w = self._current_weather
                self._db.record_wear_weather(
                    int(entry.id),
                    float(w.temp_c),  # type: ignore[attr-defined]
                    humidity_pct=w.humidity_pct,  # type: ignore[attr-defined]
                    condition=w.condition,  # type: ignore[attr-defined]
                    location_name=w.location_name,  # type: ignore[attr-defined]
                )
        except (sqlite3.Error, ValueError, RuntimeError, OSError) as exc:
            if entry is not None:
                self._wear_summary = self._db.get_wear_analytics()
                show_plain_message(
                    self,
                    "Częściowy zapis",
                    f"Zapisano aplikację w Dzienniku, ale nie udało się dołączyć pogody:\n{exc}",
                    icon=QMessageBox.Icon.Warning,
                )
            else:
                show_plain_message(self, "Błąd zapisu", f"Nie udało się zapisać wpisu aplikacji:\n{exc}")
                return
        self.selected_worn_id = perfume_id
        self.created_note_id = int(entry.id) if (entry is not None and entry.id is not None) else None
        self.selected_reminder_minutes = int(self._remind_combo.currentData() or 0) if hasattr(self, "_remind_combo") else 0
        self.deducted_ml_info = ""
        self.deducted_pct_changed = False
        self.prev_remaining_pct = None
        self.prev_worn_ml_acc = None
        if hasattr(self, "_chk_auto_deduct") and self._chk_auto_deduct.isChecked():
            from src.ledger_analytics import apply_spray_deduction  # noqa: PLC0415

            p_before = self._db.get_perfume(perfume_id)
            self.prev_remaining_pct = p_before.remaining_pct if p_before is not None else None
            pid_prof = self._db.active_profile_id
            acc_key = f"worn_ml_acc_p{int(pid_prof)}" if pid_prof is not None else "worn_ml_acc"
            raw_acc = self._db.get_setting(acc_key, "")
            if raw_acc.strip():
                try:
                    import json  # noqa: PLC0415

                    parsed_acc = json.loads(raw_acc)
                    if isinstance(parsed_acc, dict) and str(perfume_id) in parsed_acc:
                        self.prev_worn_ml_acc = float(parsed_acc[str(perfume_id)])
                    else:
                        self.prev_worn_ml_acc = 0.0
                except (ValueError, TypeError):
                    self.prev_worn_ml_acc = 0.0
            else:
                self.prev_worn_ml_acc = 0.0
            sprays = int(self._sprays_spin.value()) if hasattr(self, "_sprays_spin") else self._sprays_per_wear_default()
            try:
                pct_changed, info_txt = apply_spray_deduction(self._db, perfume_id, sprays)
                self.deducted_pct_changed = bool(pct_changed)
                if info_txt:
                    self.deducted_ml_info = info_txt
                elif p_before is not None and not (p_before.volume or "").strip():
                    self.deducted_ml_info = "brak pojemności — nie odjęto psików"
            except (sqlite3.Error, ValueError, RuntimeError, OSError) as exc:
                self.deducted_ml_info = f"błąd odliczania psików: {exc}"
        self.accept()

    def _on_jump_to(self, perfume_id: int) -> None:
        if self._on_jump_perfume is not None:
            self._on_jump_perfume(perfume_id)
            self.accept()
            return
        self.jump_to_perfume_id = perfume_id
        self.accept()
