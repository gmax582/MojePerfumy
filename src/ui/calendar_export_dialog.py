"""Dialog eksportu kalendarza rotacji, testów Areny i Dziennika do pliku .ics (RFC 5545)."""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Mapping, Sequence
from datetime import date, time
from pathlib import Path

from PySide6.QtCore import QDate, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from src.db_capsules_mixin import FragranceCapsule
from src.ical_exporter import build_rotation_ics, build_wear_history_ics, save_ics_file
from src.models import Perfume, PerfumeNoteEntry
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format, show_plain_message


class CalendarExportDialog(QDialog):
    """Eksportuje harmonogram rotacji lub Dziennik noszenia do standardu iCalendar (.ics)."""

    def __init__(
        self,
        owned_perfumes: Sequence[Perfume],
        *,
        all_perfumes: Sequence[Perfume] | None = None,
        capsules: Sequence[FragranceCapsule] = (),
        notes: Sequence[PerfumeNoteEntry] = (),
        weather_map: Mapping[int, object] | None = None,
        initial_capsule_id: int | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        settings_key: str = "calendar_export_prefs",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("📅 Eksport Kalendarza (.ics — iCalendar)")
        self.resize(760, 580)
        self._owned = list(owned_perfumes)
        lookup_src = all_perfumes if all_perfumes is not None else self._owned
        self._by_id = {int(p.id): p for p in lookup_src if p.id is not None}
        self._capsules = list(capsules)
        self._notes = list(notes)
        self._weather_map = dict(weather_map or {})
        self._get_setting_cb = get_setting_cb
        self._set_setting_cb = set_setting_cb
        self._settings_key = settings_key
        self._loading_prefs = False
        self._shuffle_seed: int | None = None
        self._rng = random.SystemRandom()
        self._last_saved_path: Path | None = None
        self._build_ui()
        self._load_prefs()
        if initial_capsule_id is not None:
            idx_c = self._src_combo.findData(("capsule", int(initial_capsule_id)))
            if idx_c >= 0:
                self._src_combo.setCurrentIndex(idx_c)
        self._sync_mode_controls()
        self._refresh_preview()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("📅 Harmonogram rotacji i eksport .ics (Google / Apple / Outlook)")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        row = QHBoxLayout()
        self._src_combo = QComboBox()
        self._src_combo.addItem("Rotacja: cała kolekcja", ("owned", None))
        for cap in self._capsules:
            self._src_combo.addItem(f"Kapsuła: {cap.name}", ("capsule", cap.id))
        self._src_combo.addItem("Historia Dziennika noszenia", ("history", None))
        self._src_combo.currentIndexChanged.connect(self._on_source_changed)
        self._start_date = QDateEdit(QDate.currentDate())
        self._start_date.setCalendarPopup(True)
        self._start_date.setDisplayFormat("yyyy-MM-dd")
        self._start_date.dateChanged.connect(self._refresh_preview)
        self._days_spin = QSpinBox()
        self._days_spin.setRange(1, 90)
        self._days_spin.setValue(14)
        self._days_spin.setSuffix(" dni")
        self._days_spin.valueChanged.connect(self._on_prefs_changed)
        self._time_edit = QTimeEdit(time(8, 0))
        self._time_edit.timeChanged.connect(self._on_prefs_changed)
        self._dur_spin = QSpinBox()
        self._dur_spin.setRange(5, 240)
        self._dur_spin.setValue(30)
        self._dur_spin.setSuffix(" min")
        self._dur_spin.valueChanged.connect(self._on_prefs_changed)
        for w in (self._src_combo, self._start_date, self._days_spin, self._time_edit, self._dur_spin):
            row.addWidget(w)
        root.addLayout(row)

        opt_row = QHBoxLayout()
        self._chk_alarms = QCheckBox("Alarmy:")
        self._chk_alarms.toggled.connect(self._on_alarms_toggled)
        self._alarm1_h = QSpinBox()
        self._alarm1_h.setRange(0, 24)
        self._alarm1_h.setValue(3)
        self._alarm1_h.setPrefix("+")
        self._alarm1_h.setSuffix("h")
        self._alarm1_h.valueChanged.connect(self._on_prefs_changed)
        self._alarm2_h = QSpinBox()
        self._alarm2_h.setRange(0, 24)
        self._alarm2_h.setValue(8)
        self._alarm2_h.setPrefix("+")
        self._alarm2_h.setSuffix("h")
        self._alarm2_h.valueChanged.connect(self._on_prefs_changed)
        self._chk_weekdays_only = QCheckBox("Tylko dni robocze (Pn–Pt)")
        self._chk_weekdays_only.toggled.connect(self._on_prefs_changed)
        self._chk_skip_empty = QCheckBox("Pomiń puste flakony (0%)")
        self._chk_skip_empty.setChecked(True)
        self._chk_skip_empty.toggled.connect(self._on_prefs_changed)
        self._chk_shuffle = QCheckBox("Losowa kolejność")
        self._chk_shuffle.toggled.connect(self._on_shuffle_toggled)
        self._btn_reroll = QPushButton("🎲 Przelosuj")
        self._btn_reroll.setEnabled(False)
        self._btn_reroll.clicked.connect(self._on_reroll_seed)
        self._chk_utc = QCheckBox("Eksportuj czas jako UTC (Z)")
        self._chk_utc.toggled.connect(self._on_prefs_changed)
        for w in (self._chk_alarms, self._alarm1_h, self._alarm2_h, self._chk_weekdays_only, self._chk_skip_empty, self._chk_shuffle, self._btn_reroll, self._chk_utc):
            opt_row.addWidget(w)
        opt_row.addStretch()
        root.addLayout(opt_row)

        self._hist_row_widget = QWidget()
        hr = QHBoxLayout(self._hist_row_widget)
        hr.setContentsMargins(0, 0, 0, 0)
        hr.setSpacing(6)
        self._chk_hist_range = QCheckBox("Zakres dat:")
        self._chk_hist_range.toggled.connect(self._refresh_preview)
        self._hist_from = QDateEdit(QDate.currentDate().addDays(-30))
        self._hist_from.setCalendarPopup(True)
        self._hist_from.setDisplayFormat("yyyy-MM-dd")
        self._hist_from.dateChanged.connect(self._refresh_preview)
        self._hist_to = QDateEdit(QDate.currentDate())
        self._hist_to.setCalendarPopup(True)
        self._hist_to.setDisplayFormat("yyyy-MM-dd")
        self._hist_to.dateChanged.connect(self._refresh_preview)
        self._hist_perf_combo = QComboBox()
        self._hist_perf_combo.addItem("Wszystkie zapachy", None)
        for p in self._owned:
            if p.id is not None:
                self._hist_perf_combo.addItem(p.display_title, int(p.id))
        self._hist_perf_combo.currentIndexChanged.connect(self._refresh_preview)
        self._chk_ht_start = QCheckBox("Start")
        self._chk_ht_start.setChecked(True)
        self._chk_ht_open = QCheckBox("Otwarcie")
        self._chk_ht_heart = QCheckBox("Serce")
        self._chk_ht_dry = QCheckBox("Baza")
        self._chk_ht_proj = QCheckBox("Projekcja")
        self._chk_ht_fade = QCheckBox("Zanik")
        self._chk_ht_note = QCheckBox("Notatki")
        for c_ht in (
            self._chk_ht_start,
            self._chk_ht_open,
            self._chk_ht_heart,
            self._chk_ht_dry,
            self._chk_ht_proj,
            self._chk_ht_fade,
            self._chk_ht_note,
        ):
            c_ht.toggled.connect(self._refresh_preview)
        for w in (
            self._chk_hist_range,
            self._hist_from,
            self._hist_to,
            self._hist_perf_combo,
            self._chk_ht_start,
            self._chk_ht_open,
            self._chk_ht_heart,
            self._chk_ht_dry,
            self._chk_ht_proj,
            self._chk_ht_fade,
            self._chk_ht_note,
        ):
            hr.addWidget(w)
        hr.addStretch()
        self._hist_row_widget.hide()
        root.addWidget(self._hist_row_widget)

        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setProperty("muted", True)
        root.addWidget(self._summary_lbl)

        self._preview = QPlainTextEdit()
        self._preview.setReadOnly(True)
        root.addWidget(self._preview, 1)

        btns = QHBoxLayout()
        self._btn_save = QPushButton("💾 Zapisz plik .ics...")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.clicked.connect(lambda: self._on_save(offer_open=True))
        self._btn_copy = QPushButton("📋 Kopiuj")
        self._btn_copy.clicked.connect(self._on_copy_preview)
        self._btn_open_saved = QPushButton("📂 Otwórz plik")
        self._btn_open_saved.hide()
        self._btn_open_saved.clicked.connect(self._on_open_saved)
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btns.addWidget(self._btn_save)
        btns.addWidget(self._btn_copy)
        btns.addWidget(self._btn_open_saved)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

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
                self._days_spin.setValue(max(1, min(90, data["days"])))
            if isinstance(data.get("duration"), int):
                self._dur_spin.setValue(max(5, min(240, data["duration"])))
            if isinstance(data.get("time"), str) and ":" in data["time"]:
                parts = data["time"].split(":")
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    self._time_edit.setTime(time(max(0, min(23, int(parts[0]))), max(0, min(59, int(parts[1])))))
            if isinstance(data.get("source"), list) and len(data["source"]) == 2:
                src_tuple = (str(data["source"][0]), data["source"][1])
                idx_src = self._src_combo.findData(src_tuple)
                if idx_src >= 0:
                    self._src_combo.setCurrentIndex(idx_src)
            if isinstance(data.get("alarms"), bool):
                self._chk_alarms.setChecked(data["alarms"])
            if isinstance(data.get("alarm1_h"), int) and hasattr(self, "_alarm1_h"):
                self._alarm1_h.setValue(max(1, min(24, data["alarm1_h"])))
            if isinstance(data.get("alarm2_h"), int) and hasattr(self, "_alarm2_h"):
                self._alarm2_h.setValue(max(1, min(24, data["alarm2_h"])))
            if isinstance(data.get("weekdays_only"), bool) and hasattr(self, "_chk_weekdays_only"):
                self._chk_weekdays_only.setChecked(data["weekdays_only"])
            if isinstance(data.get("skip_empty"), bool):
                self._chk_skip_empty.setChecked(data["skip_empty"])
            if isinstance(data.get("shuffle"), bool):
                self._chk_shuffle.setChecked(data["shuffle"])
                if data["shuffle"]:
                    self._shuffle_seed = self._rng.randint(1, 10_000_000)
            if isinstance(data.get("utc"), bool):
                self._chk_utc.setChecked(data["utc"])
        finally:
            self._loading_prefs = False

    def _on_prefs_changed(self) -> None:
        if self._loading_prefs:
            return
        if self._set_setting_cb is not None:
            cur_src = self._src_combo.currentData()
            payload = {
                "days": int(self._days_spin.value()),
                "duration": int(self._dur_spin.value()),
                "time": self._time_edit.time().toString("HH:mm"),
                "source": list(cur_src) if isinstance(cur_src, tuple) else ["owned", None],
                "alarms": bool(self._chk_alarms.isChecked()),
                "alarm1_h": int(self._alarm1_h.value()) if hasattr(self, "_alarm1_h") else 3,
                "alarm2_h": int(self._alarm2_h.value()) if hasattr(self, "_alarm2_h") else 8,
                "weekdays_only": bool(self._chk_weekdays_only.isChecked()) if hasattr(self, "_chk_weekdays_only") else False,
                "skip_empty": bool(self._chk_skip_empty.isChecked()),
                "shuffle": bool(self._chk_shuffle.isChecked()),
                "utc": bool(self._chk_utc.isChecked()),
            }
            self._set_setting_cb(self._settings_key, json.dumps(payload))
        self._refresh_preview()

    def _on_shuffle_toggled(self, checked: bool) -> None:
        if checked and self._shuffle_seed is None:
            self._shuffle_seed = self._rng.randint(1, 10_000_000)
        elif not checked:
            self._shuffle_seed = None
        if hasattr(self, "_btn_reroll"):
            mode, _ = self._src_combo.currentData() or ("owned", None)
            self._btn_reroll.setEnabled(checked and mode != "history")
        self._on_prefs_changed()

    def _on_reroll_seed(self) -> None:
        self._shuffle_seed = self._rng.randint(1, 10_000_000)
        self._refresh_preview()

    def _on_alarms_toggled(self, _checked: bool) -> None:
        self._sync_mode_controls()
        self._on_prefs_changed()

    def _on_source_changed(self) -> None:
        self._sync_mode_controls()
        self._on_prefs_changed()

    def _sync_mode_controls(self) -> None:
        mode, _cap_id = self._src_combo.currentData() or ("owned", None)
        is_rot = mode != "history"
        for w in (
            self._start_date,
            self._days_spin,
            self._time_edit,
            self._dur_spin,
            self._chk_alarms,
            self._chk_weekdays_only,
            self._chk_skip_empty,
            self._chk_shuffle,
        ):
            w.setEnabled(is_rot)
        alarms_on = is_rot and self._chk_alarms.isChecked()
        self._alarm1_h.setEnabled(alarms_on)
        self._alarm2_h.setEnabled(alarms_on)
        if hasattr(self, "_hist_row_widget"):
            self._hist_row_widget.setVisible(not is_rot)
        if hasattr(self, "_btn_reroll"):
            self._btn_reroll.setEnabled(is_rot and self._chk_shuffle.isChecked())

    def _build_ics(self) -> str:
        mode, cap_id = self._src_combo.currentData() or ("owned", None)
        use_utc = self._chk_utc.isChecked()
        if mode == "history":
            d_from = d_to = None
            if hasattr(self, "_chk_hist_range") and self._chk_hist_range.isChecked():
                qf = self._hist_from.date()
                qt = self._hist_to.date()
                d_from = date(qf.year(), qf.month(), qf.day())
                d_to = date(qt.year(), qt.month(), qt.day())
            types: list[str] = []
            if not hasattr(self, "_chk_ht_start") or self._chk_ht_start.isChecked():
                types.append("start")
            if hasattr(self, "_chk_ht_open") and self._chk_ht_open.isChecked():
                types.append("opening")
            if hasattr(self, "_chk_ht_heart") and self._chk_ht_heart.isChecked():
                types.append("heart")
            if hasattr(self, "_chk_ht_dry") and self._chk_ht_dry.isChecked():
                types.append("drydown")
            if hasattr(self, "_chk_ht_proj") and self._chk_ht_proj.isChecked():
                types.append("projection")
            if hasattr(self, "_chk_ht_fade") and self._chk_ht_fade.isChecked():
                types.append("fade")
            if hasattr(self, "_chk_ht_note") and self._chk_ht_note.isChecked():
                types.append("note")
            perf_flt = self._hist_perf_combo.currentData() if hasattr(self, "_hist_perf_combo") else None
            return build_wear_history_ics(
                self._notes,
                self._by_id,
                weather_map=self._weather_map,
                date_from=d_from,
                date_to=d_to,
                entry_types=tuple(types),
                perfume_id_filter=int(perf_flt) if isinstance(perf_flt, int) else None,
                use_utc=use_utc,
            )
        pool = self._owned
        roles_by_id: dict[int, str] = {}
        cal_name = "MojePerfumy — Rotacja"
        if mode == "capsule" and cap_id is not None:
            cap = next((c for c in self._capsules if c.id == cap_id), None)
            if cap is not None:
                pool = [self._by_id[it.perfume_id] for it in cap.items if it.perfume_id in self._by_id]
                roles_by_id = {int(it.perfume_id): it.role_label for it in cap.items if it.role_label}
                cal_name = f"MojePerfumy — {cap.name}"
        qd = self._start_date.date()
        qt_t = self._time_edit.time()
        if self._chk_shuffle.isChecked() and self._shuffle_seed is None:
            self._shuffle_seed = self._rng.randint(1, 10_000_000)
        alarm_mins: tuple[int, ...] = ()
        if self._chk_alarms.isChecked():
            a1 = int(self._alarm1_h.value()) * 60 if hasattr(self, "_alarm1_h") else 180
            a2 = int(self._alarm2_h.value()) * 60 if hasattr(self, "_alarm2_h") else 480
            alarm_mins = tuple(dict.fromkeys(m for m in (a1, a2) if m > 0))
        return build_rotation_ics(
            pool,
            start_date=date(qd.year(), qd.month(), qd.day()),
            days=self._days_spin.value(),
            morning_time=time(qt_t.hour(), qt_t.minute()),
            duration_minutes=self._dur_spin.value(),
            arena_alarms=self._chk_alarms.isChecked(),
            alarm_offsets_minutes=alarm_mins,
            weekdays_only=self._chk_weekdays_only.isChecked() if hasattr(self, "_chk_weekdays_only") else False,
            skip_empty=self._chk_skip_empty.isChecked(),
            shuffle_order=self._chk_shuffle.isChecked(),
            use_utc=use_utc,
            rng_seed=self._shuffle_seed if self._chk_shuffle.isChecked() else None,
            role_labels_by_id=roles_by_id or None,
            cal_name=cal_name,
        )

    def _refresh_preview(self) -> None:
        ics = self._build_ics()
        self._preview.setPlainText(ics)
        ev_cnt = ics.count("BEGIN:VEVENT")
        if hasattr(self, "_summary_lbl"):
            seed_txt = f" · seed {self._shuffle_seed}" if self._chk_shuffle.isChecked() and self._shuffle_seed is not None else ""
            if ev_cnt == 0:
                self._summary_lbl.setText("⚠ Brak wydarzeń do wyeksportowania (sprawdź filtr lub pulę zapachów).")
            else:
                self._summary_lbl.setText(f"Podsumowanie: {ev_cnt} wydarzeń · {self._src_combo.currentText()}{seed_txt}")
        if hasattr(self, "_btn_save"):
            self._btn_save.setEnabled(ev_cnt > 0)
        if hasattr(self, "_btn_copy"):
            self._btn_copy.setEnabled(ev_cnt > 0)

    def _on_copy_preview(self) -> None:
        txt = self._preview.toPlainText()
        if txt:
            copy_text_with_button_feedback(self._btn_copy, txt, feedback_text="✓ Skopiowano", reset_text="📋 Kopiuj")

    def _on_open_saved(self) -> None:
        if self._last_saved_path is not None and self._last_saved_path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_saved_path)))

    def _on_save(self, *, offer_open: bool = False) -> None:
        ics = self._build_ics()
        if "BEGIN:VEVENT" not in ics:
            self._status_lbl.setText("⚠ Brak wydarzeń do zapisania.")
            return
        mode, _cap_id = self._src_combo.currentData() or ("owned", None)
        default_name = "moje_perfumy_historia.ics" if mode == "history" else "moje_perfumy_rotacja.ics"
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz kalendarz iCalendar", default_name, "iCalendar (*.ics)")
        if not path:
            return
        out_path = Path(path)
        if out_path.suffix.lower() != ".ics":
            out_path = out_path.with_suffix(".ics")
        if out_path.exists() and not str(path).lower().endswith(".ics"):
            ov = show_plain_message(
                self,
                "Plik już istnieje",
                f"Plik „{out_path.name}” już istnieje. Nadpisać go?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if ov != QMessageBox.StandardButton.Yes:
                return
        try:
            saved = save_ics_file(ics, out_path)
        except OSError as exc:
            show_plain_message(self, "Błąd zapisu .ics", str(exc), icon=QMessageBox.Icon.Critical)
            return
        self._last_saved_path = saved
        if hasattr(self, "_btn_open_saved"):
            self._btn_open_saved.show()
        self._status_lbl.setText(f"✓ Zapisano kalendarz do {saved.name}")
        if offer_open:
            reply = show_plain_message(
                self,
                "Kalendarz zapisany",
                f"Zapisano plik {saved.name}. Otworzyć go teraz w domyślnej aplikacji?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._on_open_saved()
