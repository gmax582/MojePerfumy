"""Dialog Garderoby Kapsułowej, Tacy Miesiąca i Planera Wyjazdu (set-cover różnorodności)."""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.capsule_planner import CapsulePick, _available_ml, format_capsule_checklist, generate_capsule_plan
from src.database import PerfumeDatabase
from src.db_capsules_mixin import CapsuleItem, FragranceCapsule
from src.models import Perfume, parse_note_timestamp
from src.ranking_engine import PerfumeRatingStats
from src.ui.widgets import FlowLayout, copy_text_with_button_feedback, set_plain_text_format, show_plain_message


class CapsulePlannerDialog(QDialog):
    """Tworzy, aktualizuje i zapisuje zdywersyfikowane Tace Miesiąca oraz bagaże wyjazdowe z limitem ml."""

    def __init__(
        self,
        db: PerfumeDatabase,
        owned_perfumes: Sequence[Perfume],
        *,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        on_send_to_arena: Callable[[list[int]], None] | None = None,
        palette=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🧳 Garderoba Kapsułowa, Taca Miesiąca & Wyjazd")
        self.resize(880, 620)
        self._db = db
        self._owned = list(owned_perfumes)
        self._owned_by_id = {int(p.id): p for p in self._owned if p.id is not None}
        self._stats = arena_stats_by_id or {}
        self._on_jump = on_jump_perfume
        self._on_send_to_arena = on_send_to_arena
        self._palette = palette
        self._current_picks: list[CapsulePick] = []
        self._removed_undo_stack: list[tuple[str, int, object]] = []
        self._loaded_capsule_id: int | None = None
        self._loaded_created_at: str = ""
        self._loaded_missing_count: int = 0
        self._dirty: bool = False
        self._dirty_from_non_undo: bool = False
        self.notes_changed: bool = False
        self.collection_changed: bool = False
        self._build_ui()
        self._update_mode_controls()
        self._refresh_saved()
        if not self._restore_last_prefs():
            self._generate()

    def _prefs_key(self) -> str:
        prof_id = getattr(self._db, "active_profile_id", None)
        return f"capsule_planner_prefs_p{int(prof_id)}" if prof_id is not None else "capsule_planner_prefs"

    def _save_last_prefs(self) -> None:
        import json as _json  # noqa: PLC0415

        if not hasattr(self._db, "set_setting"):
            return
        payload = {
            "kind": str(self._kind_combo.currentData() or "monthly_tray"),
            "season": str(self._season_combo.currentData() or ""),
            "loaded_capsule_id": self._loaded_capsule_id,
        }
        self._db.set_setting(self._prefs_key(), _json.dumps(payload, ensure_ascii=False))

    def _restore_last_prefs(self) -> bool:
        import json as _json  # noqa: PLC0415

        if not hasattr(self._db, "get_setting"):
            return False
        raw = (self._db.get_setting(self._prefs_key(), "") or "").strip()
        if not raw:
            return False
        try:
            data = _json.loads(raw)
        except (ValueError, TypeError):
            return False
        if not isinstance(data, dict):
            return False
        for combo, key in ((self._kind_combo, "kind"), (self._season_combo, "season")):
            val = str(data.get(key) or "")
            idx = combo.findData(val)
            if idx >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)
        self._update_mode_controls()
        last_cid = data.get("loaded_capsule_id")
        if isinstance(last_cid, int) and self._db.get_capsule(last_cid) is not None:
            idx_c = self._saved_combo.findData(last_cid)
            if idx_c >= 0:
                self._saved_combo.setCurrentIndex(idx_c)
                self._load_selected_capsule()
                return True
        return False

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🧳 Garderoba Kapsułowa, Taca Miesiąca & Planer Wyjazdu")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        cfg_host = QWidget()
        cfg = FlowLayout(cfg_host, margin=0, h_spacing=8, v_spacing=6)
        self._kind_combo = QComboBox()
        self._kind_combo.addItem("📅 Taca Miesiąca", "monthly_tray")
        self._kind_combo.addItem("✈️ Wyjazd (bagaż)", "travel")
        self._kind_combo.currentIndexChanged.connect(self._on_meta_changed)
        self._season_combo = QComboBox()
        self._season_combo.addItem("Pora roku: auto", "")
        self._season_combo.addItem("Zima", "winter")
        self._season_combo.addItem("Wiosna", "spring")
        self._season_combo.addItem("Lato", "summer")
        self._season_combo.addItem("Jesień", "autumn")
        self._season_combo.currentIndexChanged.connect(self._on_meta_changed)
        self._count_spin = QSpinBox()
        self._count_spin.setRange(2, 16)
        self._count_spin.setValue(6)
        self._count_spin.setPrefix("szt: ")
        self._days_spin = QSpinBox()
        self._days_spin.setRange(1, 60)
        self._days_spin.setValue(5)
        self._days_spin.setSuffix(" dni")
        self._days_spin.valueChanged.connect(self._on_meta_changed)
        self._max_ml_spin = QDoubleSpinBox()
        self._max_ml_spin.setRange(0.0, 500.0)
        self._max_ml_spin.setSpecialValueText("bez limitu ml")
        self._max_ml_spin.setValue(100.0)
        self._max_ml_spin.setSuffix(" ml")
        self._max_ml_spin.valueChanged.connect(self._on_meta_changed)
        self._chk_decants = QCheckBox("Preferuj odlewki/próbki")
        self._chk_excl_unknown = QCheckBox("Ukryj bez pojemności")
        btn_gen = QPushButton("🎲 Dobierz zestaw")
        btn_gen.setProperty("variant", "primary")
        btn_gen.clicked.connect(self._generate)
        for w in (
            self._kind_combo,
            self._season_combo,
            self._count_spin,
            self._days_spin,
            self._max_ml_spin,
            self._chk_decants,
            self._chk_excl_unknown,
            btn_gen,
        ):
            cfg.addWidget(w)
        root.addWidget(cfg_host)

        save_row = QHBoxLayout()
        self._name_edit = QLineEdit("Taca bieżąca")
        self._name_edit.textEdited.connect(self._on_meta_changed)
        self._btn_update = QPushButton("💾 Aktualizuj wczytaną")
        self._btn_update.setEnabled(False)
        self._btn_update.clicked.connect(self._update_loaded_capsule)
        btn_save = QPushButton("＋ Zapisz nową")
        btn_save.clicked.connect(self._save_capsule)
        self._saved_combo = QComboBox()
        btn_load = QPushButton("📂 Wczytaj")
        btn_load.clicked.connect(self._load_selected_capsule)
        btn_del = QPushButton("🗑")
        btn_del.setProperty("variant", "danger")
        btn_del.clicked.connect(self._delete_selected_capsule)
        save_row.addWidget(self._name_edit, 1)
        save_row.addWidget(self._btn_update)
        save_row.addWidget(btn_save)
        save_row.addWidget(self._saved_combo, 1)
        save_row.addWidget(btn_load)
        save_row.addWidget(btn_del)
        root.addLayout(save_row)

        self._progress_lbl = set_plain_text_format(QLabel(""))
        self._progress_lbl.setProperty("muted", True)
        root.addWidget(self._progress_lbl)

        self._list = QListWidget()
        self._list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self._list.itemDoubleClicked.connect(lambda _it: self._on_jump_selected())
        self._list.itemSelectionChanged.connect(self._sync_action_buttons)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._show_pick_context_menu)
        root.addWidget(self._list, 1)
        from PySide6.QtGui import QKeySequence, QShortcut  # noqa: PLC0415

        QShortcut(
            QKeySequence("Ctrl+Z"),
            self,
            activated=self._on_undo_shortcut,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )
        from src.ui.widgets import bind_table_delete_shortcut  # noqa: PLC0415

        bind_table_delete_shortcut(self._list, self._on_remove_selected_pick)

        list_acts_host = QWidget()
        list_acts = FlowLayout(list_acts_host, margin=0, h_spacing=6, v_spacing=6)
        self._manual_add_combo = QComboBox()
        self._manual_add_combo.setEditable(True)
        self._manual_add_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._manual_add_combo.setMinimumWidth(200)
        for p in self._owned:
            if p.id is not None:
                self._manual_add_combo.addItem(p.display_title, int(p.id))
        if (comp := self._manual_add_combo.completer()) is not None:
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        btn_add_pick = QPushButton("＋ Dodaj do zestawu")
        btn_add_pick.clicked.connect(self._on_add_manual_pick)
        self._btn_wear_today = QPushButton("🧴 Załóż dziś!")
        self._btn_wear_today.setProperty("variant", "primary")
        self._btn_wear_today.setToolTip("Zapisuje aplikację wybranego zapachu z Tacy w Dzienniku Noszenia")
        self._btn_wear_today.clicked.connect(self._on_wear_selected_pick)
        self._btn_roll_pending = QPushButton("🎲 Wylosuj z oczekujących")
        self._btn_roll_pending.setToolTip("Losowo wybiera zapach ze statusem [○ czeka] z bieżącego zestawu")
        self._btn_roll_pending.clicked.connect(self._on_roll_pending_pick)
        self._btn_edit_role = QPushButton("✎ Zmień rolę")
        self._btn_edit_role.setToolTip("Edytuje etykietę roli wybranej pozycji (np. Biuro, Ślub, Kolacja)")
        self._btn_edit_role.clicked.connect(self._on_edit_selected_role)
        self._btn_swap_pick = QPushButton("🎲 Wymień")
        self._btn_swap_pick.setToolTip("Losuje zamiennik z kolekcji dla zaznaczonej pozycji w tej samej roli")
        self._btn_swap_pick.clicked.connect(self._on_swap_selected_pick)
        self._btn_move_up = QPushButton("↑")
        self._btn_move_up.setToolTip("Przesuń pozycję wyżej w kolejności rotacji (zapisywane dla .ics)")
        self._btn_move_up.setFixedWidth(34)
        self._btn_move_up.clicked.connect(lambda: self._move_selected_pick(-1))
        self._btn_move_down = QPushButton("↓")
        self._btn_move_down.setToolTip("Przesuń pozycję niżej w kolejności rotacji (zapisywane dla .ics)")
        self._btn_move_down.setFixedWidth(34)
        self._btn_move_down.clicked.connect(lambda: self._move_selected_pick(1))
        self._btn_compare = QPushButton("⚖️ Porównaj (2–4)")
        self._btn_compare.setToolTip("Porównuje 2–4 zaznaczone zapachy z kapsuły obok siebie")
        self._btn_compare.clicked.connect(self._on_compare_selected_picks)
        self._btn_remove_pick = QPushButton("✕ Usuń z listy")
        self._btn_remove_pick.clicked.connect(self._on_remove_selected_pick)
        self._btn_undo_rm = QPushButton("↩ Cofnij")
        self._btn_undo_rm.setToolTip("Cofa ostatnie usunięcie lub wymianę pozycji (Ctrl+Z)")
        self._btn_undo_rm.setEnabled(False)
        self._btn_undo_rm.clicked.connect(self._on_undo_remove_pick)
        self._btn_jump = QPushButton("👁 Pokaż zapach")
        self._btn_jump.setEnabled(self._on_jump is not None)
        self._btn_jump.clicked.connect(self._on_jump_selected)
        list_acts.addWidget(self._manual_add_combo)
        list_acts.addWidget(btn_add_pick)
        list_acts.addWidget(self._btn_wear_today)
        list_acts.addWidget(self._btn_roll_pending)
        list_acts.addWidget(self._btn_edit_role)
        list_acts.addWidget(self._btn_swap_pick)
        list_acts.addWidget(self._btn_move_up)
        list_acts.addWidget(self._btn_move_down)
        list_acts.addWidget(self._btn_compare)
        list_acts.addWidget(self._btn_remove_pick)
        list_acts.addWidget(self._btn_undo_rm)
        list_acts.addWidget(self._btn_jump)
        root.addWidget(list_acts_host)

        self._checklist_edit = QPlainTextEdit()
        self._checklist_edit.setReadOnly(True)
        self._checklist_edit.setMaximumHeight(120)
        root.addWidget(self._checklist_edit)

        btns = QHBoxLayout()
        self._btn_copy = QPushButton("📋 Kopiuj listę pakowania")
        self._btn_copy.clicked.connect(self._copy_checklist)
        self._btn_export_ics = QPushButton("📅 Eksportuj do .ics...")
        self._btn_export_ics.setToolTip("Otwiera eksport kalendarza iCalendar (.ics) ustawiony na bieżącą kapsułę")
        self._btn_export_ics.clicked.connect(self._on_export_ics)
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btns.addWidget(self._btn_copy)
        btns.addWidget(self._btn_export_ics)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self._on_close_clicked)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _on_close_clicked(self) -> None:
        if not self._confirm_discard_dirty("zamknąć okno bez zapisywania"):
            return
        self.accept()

    def _on_undo_shortcut(self) -> None:
        if isinstance(self.focusWidget(), (QLineEdit, QSpinBox, QDoubleSpinBox)):
            return
        self._on_undo_remove_pick()

    def _sync_action_buttons(self) -> None:
        has_picks = bool(self._current_picks)
        sel_rows = [self._list.row(it) for it in self._list.selectedItems()]
        has_sel = any(0 <= r < len(self._current_picks) for r in sel_rows) or (
            0 <= self._list.currentRow() < len(self._current_picks)
        )
        cur_row = self._list.currentRow()
        if hasattr(self, "_btn_wear_today"):
            self._btn_wear_today.setEnabled(has_sel)
        if hasattr(self, "_btn_edit_role"):
            self._btn_edit_role.setEnabled(has_sel)
        if hasattr(self, "_btn_swap_pick"):
            self._btn_swap_pick.setEnabled(has_sel)
        if hasattr(self, "_btn_remove_pick"):
            self._btn_remove_pick.setEnabled(has_sel)
        if hasattr(self, "_btn_move_up"):
            self._btn_move_up.setEnabled(has_sel and cur_row > 0)
        if hasattr(self, "_btn_move_down"):
            self._btn_move_down.setEnabled(has_sel and 0 <= cur_row < len(self._current_picks) - 1)
        if hasattr(self, "_btn_compare"):
            self._btn_compare.setEnabled(len(set(sel_rows)) >= 2)
        if hasattr(self, "_btn_roll_pending"):
            self._btn_roll_pending.setEnabled(has_picks)
        if hasattr(self, "_btn_jump"):
            self._btn_jump.setEnabled(self._on_jump is not None and has_sel)
        if hasattr(self, "_btn_copy"):
            self._btn_copy.setEnabled(has_picks)
        if hasattr(self, "_btn_export_ics"):
            self._btn_export_ics.setEnabled(has_picks)

    def _update_mode_controls(self) -> None:
        is_travel = str(self._kind_combo.currentData() or "monthly_tray") == "travel"
        self._days_spin.setEnabled(is_travel)
        self._max_ml_spin.setEnabled(is_travel)
        self._chk_excl_unknown.setEnabled(is_travel)

    def _is_worn_in_period(self, perfume_id: int | None, last_worn_map: dict[int, str]) -> bool:
        if perfume_id is None or perfume_id not in last_worn_map:
            return False
        dt = parse_note_timestamp(last_worn_map[perfume_id])
        if dt is None:
            return True
        kind = str(self._kind_combo.currentData() or "monthly_tray")
        if kind == "monthly_tray":
            now_d = datetime.now(tz=UTC).astimezone().date()
            return dt.year == now_d.year and dt.month == now_d.month
        if self._loaded_created_at:
            ref_dt = parse_note_timestamp(self._loaded_created_at)
            if ref_dt is not None:
                return dt.date() >= ref_dt.date()
        now_d = datetime.now(tz=UTC).astimezone().date()
        return dt.year == now_d.year and dt.month == now_d.month

    def _confirm_discard_dirty(self, action_label: str) -> bool:
        if not getattr(self, "_dirty", False):
            return True
        reply = show_plain_message(
            self,
            "Niezapisane zmiany",
            f"Masz niezapisane zmiany w bieżącej kapsule.\nCzy na pewno chcesz {action_label}?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def reject(self) -> None:
        if not self._confirm_discard_dirty("zamknąć okno bez zapisywania"):
            return
        super().reject()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if not self._confirm_discard_dirty("zamknąć okno bez zapisywania"):
            event.ignore()
            return
        super().closeEvent(event)

    def _on_meta_changed(self) -> None:
        self._update_mode_controls()
        if self._current_picks:
            self._dirty = True
            self._dirty_from_non_undo = True
            self._render_picks(max_ml=self._current_max_ml())

    def _on_swap_selected_pick(self) -> None:
        row = self._list.currentRow()
        if not (0 <= row < len(self._current_picks)):
            self._status_lbl.setText("Wybierz najpierw pozycję do wymiany.")
            return
        cur_pk = self._current_picks[row]
        existing_ids = {int(pk.perfume.id) for pk in self._current_picks if pk.perfume.id is not None}
        wear = self._db.get_wear_analytics()
        max_total = self._current_max_ml()
        other_ml = sum(float(pk.volume_ml or 0.0) for i, pk in enumerate(self._current_picks) if i != row)
        rem_ml = max(0.0, max_total - other_ml) if max_total is not None else None
        if max_total is not None and rem_ml is not None and rem_ml <= 1e-6:
            self._status_lbl.setText(
                f"Brak wolnego miejsca w limicie {max_total:g} ml (pozostałe pozycje zajmują {other_ml:g} ml)."
            )
            return
        candidates = generate_capsule_plan(
            [p for p in self._owned if p.id is not None and int(p.id) not in existing_ids],
            kind=str(self._kind_combo.currentData() or "monthly_tray"),
            count=1,
            season=str(self._season_combo.currentData() or ""),
            days=self._days_spin.value(),
            max_total_ml=rem_ml,
            prefer_decants=self._chk_decants.isChecked(),
            exclude_unknown_volume=self._chk_excl_unknown.isChecked(),
            last_worn_at=wear.last_worn_at,
            arena_stats_by_id=self._stats,
            rng=random.Random(),
            avoid_ids=existing_ids,
        )
        if not candidates:
            self._status_lbl.setText("Brak dostępnego zamiennika spełniającego kryteria i limit ml.")
            return
        rep = candidates[0]
        if max_total is not None and rep.volume_ml is not None and other_ml + float(rep.volume_ml) > max_total + 1e-6:
            self._status_lbl.setText(
                f"Brak zamiennika mieszczącego się w limicie {max_total:g} ml (zostaje {max(0.0, max_total - other_ml):g} ml)."
            )
            return
        self._removed_undo_stack.append(("swap", row, cur_pk))
        self._btn_undo_rm.setEnabled(True)
        self._current_picks[row] = CapsulePick(perfume=rep.perfume, role_label=cur_pk.role_label, volume_ml=rep.volume_ml)
        self._dirty = True
        self._render_picks(max_ml=max_total)
        self._list.setCurrentRow(row)
        self._status_lbl.setText(f"🎲 Wymieniono „{cur_pk.perfume.display_title}” → „{rep.perfume.display_title}”")

    def _generate(self) -> None:
        if not self._confirm_discard_dirty("wylosować nowy zestaw i odrzucić zmiany"):
            return
        wear = self._db.get_wear_analytics()
        kind = str(self._kind_combo.currentData() or "monthly_tray")
        max_ml = float(self._max_ml_spin.value()) if kind == "travel" else 0.0
        prev_ids = {int(pk.perfume.id) for pk in self._current_picks if pk.perfume.id is not None}
        self._loaded_capsule_id = None
        self._loaded_created_at = ""
        self._loaded_missing_count = 0
        self._dirty = False
        self._dirty_from_non_undo = False
        self._removed_undo_stack.clear()
        self._btn_update.setEnabled(False)
        self._btn_undo_rm.setEnabled(False)
        self._current_picks = generate_capsule_plan(
            self._owned,
            kind=kind,
            count=self._count_spin.value(),
            season=str(self._season_combo.currentData() or ""),
            days=self._days_spin.value(),
            max_total_ml=max_ml if max_ml > 0 else None,
            prefer_decants=self._chk_decants.isChecked(),
            exclude_unknown_volume=self._chk_excl_unknown.isChecked(),
            last_worn_at=wear.last_worn_at,
            arena_stats_by_id=self._stats,
            rng=random.Random() if prev_ids else None,
            avoid_ids=prev_ids or None,
        )
        self._render_picks(max_ml=max_ml if max_ml > 0 else None)

    def _render_picks(self, *, max_ml: float | None = None) -> None:
        wear = self._db.get_wear_analytics()
        worn_in_cap = 0
        total_ml = 0.0
        self._list.clear()
        for pk in self._current_picks:
            vol_txt = f" · {pk.volume_ml:g} ml" if pk.volume_ml is not None else ""
            if pk.volume_ml is not None:
                total_ml += float(pk.volume_ml)
            worn = self._is_worn_in_period(pk.perfume.id, wear.last_worn_at)
            if worn:
                worn_in_cap += 1
            w_mark = "✓ noszony w okresie" if worn else "○ czeka"
            it = QListWidgetItem(f"{pk.role_label}:  {pk.perfume.display_title}{vol_txt}  [{w_mark}]")
            if pk.perfume.id is not None:
                it.setData(Qt.ItemDataRole.UserRole, int(pk.perfume.id))
            self._list.addItem(it)
        if max_ml and max_ml > 0:
            over_warn = " ⚠ przekroczono limit!" if total_ml > max_ml + 1e-6 else ""
            ml_txt = f"  ·  Pojemność: {total_ml:g} / {max_ml:g} ml{over_warn}"
        elif total_ml > 0:
            ml_txt = f"  ·  Łącznie: {total_ml:g} ml"
        else:
            ml_txt = ""
        if not self._current_picks:
            empty_msg = (
                "Dodaj zapachy do Kolekcji, aby ułożyć kapsułę."
                if not self._owned
                else "Zestaw jest pusty — kliknij „🎲 Dobierz zestaw” lub dodaj zapach ręcznie."
            )
            self._progress_lbl.setText(empty_msg)
        else:
            self._progress_lbl.setText(f"Postęp użycia w okresie: {worn_in_cap}/{len(self._current_picks)} zapachów z zestawu.{ml_txt}")
        self._checklist_edit.setPlainText(
            format_capsule_checklist(self._name_edit.text().strip() or "Kapsuła", self._current_picks, max_total_ml=max_ml)
        )
        self._sync_action_buttons()

    def _current_max_ml(self) -> float | None:
        kind = str(self._kind_combo.currentData() or "monthly_tray")
        max_ml = float(self._max_ml_spin.value()) if kind == "travel" else 0.0
        return max_ml if max_ml > 0 else None

    def _on_add_manual_pick(self) -> None:
        cur_txt = self._manual_add_combo.currentText().strip()
        cur_idx = self._manual_add_combo.currentIndex()
        pid = self._manual_add_combo.currentData()
        if not isinstance(pid, int) or (
            cur_txt and (cur_idx < 0 or self._manual_add_combo.itemText(cur_idx).strip() != cur_txt)
        ):
            matched_idx = next(
                (
                    i
                    for i in range(self._manual_add_combo.count())
                    if self._manual_add_combo.itemText(i).strip().casefold() == cur_txt.casefold()
                ),
                -1,
            )
            if matched_idx >= 0:
                self._manual_add_combo.setCurrentIndex(matched_idx)
                pid = self._manual_add_combo.itemData(matched_idx)
            else:
                self._status_lbl.setText("⚠ Wybierz istniejący zapach z listy rozwijanej.")
                return
        if not isinstance(pid, int) or pid not in self._owned_by_id:
            return
        if any(pk.perfume.id == pid for pk in self._current_picks):
            self._status_lbl.setText("Ten zapach jest już w bieżącym zestawie.")
            return
        p = self._owned_by_id[pid]
        if p.remaining_pct == 0:
            reply = show_plain_message(
                self,
                "Pusty flakon (0%)",
                f"Flakon „{p.display_title}” ma 0% zawartości. Dodać go do zestawu mimo to?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        add_ml = _available_ml(p)
        max_total = self._current_max_ml()
        cur_ml = sum(float(pk.volume_ml or 0.0) for pk in self._current_picks)
        over_note = ""
        if max_total is not None and add_ml is not None and cur_ml + float(add_ml) > max_total + 1e-6:
            over_note = f" (⚠ przekroczono limit {max_total:g} ml: {cur_ml + float(add_ml):g} ml)"
        self._current_picks.append(CapsulePick(perfume=p, role_label="Ręczny wybór", volume_ml=add_ml))
        self._removed_undo_stack.append(("add", len(self._current_picks) - 1, pid))
        self._btn_undo_rm.setEnabled(True)
        self._dirty = True
        self._dirty_from_non_undo = True
        self._render_picks(max_ml=max_total)
        self._status_lbl.setText(f"＋ Dodano „{p.display_title}” do zestawu{over_note}")

    def _on_remove_selected_pick(self) -> None:
        sm = self._list.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}, reverse=True) if sm is not None else []
        if not rows and 0 <= self._list.currentRow() < len(self._current_picks):
            rows = [self._list.currentRow()]
        removed_items: list[tuple[int, CapsulePick]] = []
        for row in rows:
            if 0 <= row < len(self._current_picks):
                removed = self._current_picks.pop(row)
                removed_items.append((row, removed))
        if removed_items:
            if len(removed_items) == 1:
                r0, pk0 = removed_items[0]
                self._removed_undo_stack.append(("remove", r0, pk0))
            else:
                self._removed_undo_stack.append(("remove_batch", 0, list(reversed(removed_items))))
            self._dirty = True
            self._btn_undo_rm.setEnabled(True)
            self._render_picks(max_ml=self._current_max_ml())

    def _on_undo_remove_pick(self) -> None:
        if not self._removed_undo_stack:
            return
        action, row, payload = self._removed_undo_stack.pop()
        if action == "wear" and isinstance(payload, tuple) and len(payload) == 4:
            note_id, perf_id, prev_pct, prev_acc = payload
            if isinstance(note_id, int):
                self._db.delete_perfume_note(note_id)
            if isinstance(perf_id, int) and isinstance(prev_acc, dict):
                from src.ledger_analytics import restore_bottle_ml_accumulators  # noqa: PLC0415

                restore_bottle_ml_accumulators(self._db, perf_id, prev_acc)
            if isinstance(perf_id, int) and prev_pct is not None:
                self._db.update_user_fields(perf_id, remaining_pct=prev_pct, update_remaining_pct=True)
                if perf_id in self._owned_by_id:
                    self._owned_by_id[perf_id].remaining_pct = prev_pct
                self.collection_changed = True
            self.notes_changed = True
            self._status_lbl.setText("↩ Cofnięto zapis aplikacji z kapsuły")
        elif action == "add" and isinstance(payload, int):
            idx = next((i for i, pk in enumerate(self._current_picks) if pk.perfume.id == payload), row)
            if 0 <= idx < len(self._current_picks):
                self._current_picks.pop(idx)
            self._status_lbl.setText("↩ Cofnięto dodanie pozycji do zestawu")
        elif action == "move" and isinstance(payload, int):
            if 0 <= row < len(self._current_picks) and 0 <= payload < len(self._current_picks):
                self._current_picks[row], self._current_picks[payload] = self._current_picks[payload], self._current_picks[row]
                self._list.setCurrentRow(row)
            self._status_lbl.setText("↩ Cofnięto zmianę kolejności")
        elif action == "role" and isinstance(payload, str) and 0 <= row < len(self._current_picks):
            pk = self._current_picks[row]
            self._current_picks[row] = CapsulePick(perfume=pk.perfume, role_label=payload, volume_ml=pk.volume_ml)
            self._status_lbl.setText("↩ Cofnięto zmianę roli")
        elif action == "delete_capsule" and isinstance(payload, FragranceCapsule):
            created = self._db.create_capsule(payload)
            self._refresh_saved(select_id=created.id)
            self._status_lbl.setText(f"↩ Przywrócono kapsułę „{payload.name}”")
        elif action == "swap" and isinstance(payload, CapsulePick) and 0 <= row < len(self._current_picks):
            self._current_picks[row] = payload
        elif action == "remove_batch" and isinstance(payload, list):
            for r_orig, pk in sorted(payload, key=lambda pair: pair[0]):
                pos = max(0, min(int(r_orig), len(self._current_picks)))
                self._current_picks.insert(pos, pk)
        elif isinstance(payload, CapsulePick):
            pos = max(0, min(row, len(self._current_picks)))
            self._current_picks.insert(pos, payload)
        self._btn_undo_rm.setEnabled(bool(self._removed_undo_stack))
        if not self._removed_undo_stack and not self._dirty_from_non_undo:
            self._dirty = False
        self._render_picks(max_ml=self._current_max_ml())

    def _on_jump_selected(self) -> None:
        it = self._list.currentItem()
        pid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if isinstance(pid, int) and self._on_jump is not None:
            if not self._confirm_discard_dirty("przejść do karty zapachu i zamknąć okno"):
                return
            self._on_jump(pid)
            self.accept()

    def _on_wear_selected_pick(self) -> None:
        row = self._list.currentRow()
        if not (0 <= row < len(self._current_picks)):
            self._status_lbl.setText("Wybierz najpierw pozycję na liście zestawu.")
            return
        pk = self._current_picks[row]
        if pk.perfume.id is None:
            return
        today_iso = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d")
        wear_now = self._db.get_wear_analytics()
        if (wear_now.last_worn_at.get(int(pk.perfume.id), "") or "")[:10] == today_iso:
            reply = show_plain_message(
                self,
                "Już zalogowano dzisiaj",
                f"Zapach „{pk.perfume.display_title}” został już dzisiaj zalogowany. Dodać kolejny wpis?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        cap_name = self._name_edit.text().strip() or "Kapsuła"
        saved_note = self._db.add_perfume_note(int(pk.perfume.id), f"Aplikacja z kapsuły: {cap_name}", entry_type="start")
        ded_msg = ""
        prev_pct: int | None = None
        prev_acc: dict[str, object] = {}
        pid_prof = getattr(self._db, "active_profile_id", None)
        ad_key = f"auto_deduct_sprays_p{int(pid_prof)}" if pid_prof is not None else "auto_deduct_sprays"
        if self._db.get_setting(ad_key, "0").strip() == "1":
            from src.ledger_analytics import (  # noqa: PLC0415
                apply_spray_deduction,
                resolve_sprays_per_wear,
                snapshot_bottle_ml_accumulators,
            )

            perf_before = self._db.get_perfume(int(pk.perfume.id))
            prev_pct = perf_before.remaining_pct if perf_before is not None else None
            prev_acc = snapshot_bottle_ml_accumulators(self._db, int(pk.perfume.id))
            sprays = resolve_sprays_per_wear(self._db, pid_prof)
            pct_changed, info_txt = apply_spray_deduction(self._db, int(pk.perfume.id), sprays)
            if pct_changed:
                fresh = self._db.get_perfume(int(pk.perfume.id))
                if fresh is not None:
                    pk.perfume.remaining_pct = fresh.remaining_pct
                self.collection_changed = True
            if info_txt:
                ded_msg = f" · {info_txt}"
            elif not pk.perfume.volume:
                ded_msg = " (brak pojemności — nie odjęto psików)"
        if saved_note is not None and saved_note.id is not None:
            self._removed_undo_stack.append(
                ("wear", row, (int(saved_note.id), int(pk.perfume.id), prev_pct, prev_acc))
            )
            self._btn_undo_rm.setEnabled(True)
        self.notes_changed = True
        self._render_picks(max_ml=self._current_max_ml())
        self._list.setCurrentRow(min(row, self._list.count() - 1))
        self._status_lbl.setText(f"🧴 Zalogowano aplikację: „{pk.perfume.display_title}”{ded_msg} (Ctrl+Z aby cofnąć)")

    def _on_roll_pending_pick(self) -> None:
        if not self._current_picks:
            return
        wear = self._db.get_wear_analytics()
        pending_rows = [
            idx
            for idx, pk in enumerate(self._current_picks)
            if not self._is_worn_in_period(pk.perfume.id, wear.last_worn_at)
        ]
        pool = pending_rows if pending_rows else list(range(len(self._current_picks)))
        chosen_row = random.choice(pool)
        self._list.setCurrentRow(chosen_row)
        pk = self._current_picks[chosen_row]
        prefix = "🎲 Wylosowano oczekujący" if pending_rows else "🎲 Wszystkie już noszone — wylosowano"
        self._status_lbl.setText(f"{prefix}: „{pk.perfume.display_title}” ({pk.role_label})")

    def _on_edit_selected_role(self) -> None:
        row = self._list.currentRow()
        if not (0 <= row < len(self._current_picks)):
            return
        pk = self._current_picks[row]
        new_role, ok = QInputDialog.getText(
            self,
            "Zmień rolę w kapsule",
            f"Nowa etykieta roli dla „{pk.perfume.display_title}”:",
            text=pk.role_label,
        )
        clean = new_role.strip()
        if ok and clean and clean != pk.role_label:
            self._removed_undo_stack.append(("role", row, pk.role_label))
            self._btn_undo_rm.setEnabled(True)
            self._current_picks[row] = CapsulePick(perfume=pk.perfume, role_label=clean, volume_ml=pk.volume_ml)
            self._dirty = True
            self._dirty_from_non_undo = True
            self._render_picks(max_ml=self._current_max_ml())
            self._list.setCurrentRow(min(row, self._list.count() - 1))
            self._status_lbl.setText(f"✎ Zmieniono rolę „{pk.perfume.display_title}” → {clean}")

    def _move_selected_pick(self, delta: int) -> None:
        row = self._list.currentRow()
        if not (0 <= row < len(self._current_picks)):
            return
        target = row + int(delta)
        if not (0 <= target < len(self._current_picks)):
            return
        self._removed_undo_stack.append(("move", row, target))
        self._btn_undo_rm.setEnabled(True)
        self._current_picks[row], self._current_picks[target] = self._current_picks[target], self._current_picks[row]
        self._dirty = True
        self._dirty_from_non_undo = True
        self._render_picks(max_ml=self._current_max_ml())
        self._list.setCurrentRow(target)
        save_hint = (
            "Kliknij „Aktualizuj wczytaną”, aby zapisać."
            if self._loaded_capsule_id is not None
            else "Kliknij „Zapisz nową”, aby utrwalić kolejność."
        )
        self._status_lbl.setText(f"Kolejność zmieniona (#{row + 1} → #{target + 1}). {save_hint}")

    def _on_compare_selected_picks(self) -> None:
        from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415

        rows = sorted({self._list.row(it) for it in self._list.selectedItems()})
        picks = [self._current_picks[r].perfume for r in rows if 0 <= r < len(self._current_picks)][:4]
        if len(picks) < 2:
            self._status_lbl.setText("Zaznacz od 2 do 4 zapachów (Ctrl+klik), aby je porównać.")
            return
        wear = self._db.get_wear_analytics()
        kw: dict[str, object] = {
            "arena_stats_by_id": self._stats,
            "avg_longevity_hours": wear.avg_longevity_hours,
            "on_jump_perfume": self._on_jump,
            "parent": self,
        }
        if self._palette is not None:
            kw["palette"] = self._palette
        dlg = ComparePerfumesDialog(picks, **kw)  # type: ignore[arg-type]
        dlg.exec()
        if dlg.send_to_arena_ids and self._on_send_to_arena is not None:
            if not self._confirm_discard_dirty("przejść do Areny Testów i zamknąć okno"):
                return
            self._on_send_to_arena(list(dlg.send_to_arena_ids))
            self.accept()

    def _on_export_ics(self) -> None:
        from src.ui.calendar_export_dialog import CalendarExportDialog  # noqa: PLC0415

        if not self._current_picks:
            self._status_lbl.setText("Dodaj najpierw zapachy do kapsuły.")
            return
        temp_cap = FragranceCapsule(
            id=self._loaded_capsule_id if self._loaded_capsule_id is not None else -999,
            name=self._name_edit.text().strip() or "Kapsuła",
            kind=str(self._kind_combo.currentData() or "monthly_tray"),
            season=str(self._season_combo.currentData() or ""),
            days=self._days_spin.value(),
            max_total_ml=self._current_max_ml(),
            items=[
                CapsuleItem(perfume_id=int(pk.perfume.id), role_label=pk.role_label)
                for pk in self._current_picks
                if pk.perfume.id is not None
            ],
        )
        all_caps = list(self._db.list_capsules())
        if not any(c.id == temp_cap.id for c in all_caps):
            all_caps.insert(0, temp_cap)
        else:
            all_caps = [temp_cap if c.id == temp_cap.id else c for c in all_caps]
        prof_id = getattr(self._db, "active_profile_id", None)
        ics_key = f"calendar_export_prefs_p{int(prof_id)}" if prof_id is not None else "calendar_export_prefs"
        dlg = CalendarExportDialog(
            self._owned,
            notes=self._db.list_all_perfume_notes(),
            weather_map=self._db.get_wear_weather_map(),
            capsules=all_caps,
            initial_capsule_id=temp_cap.id,
            get_setting_cb=self._db.get_setting,
            set_setting_cb=self._db.set_setting,
            settings_key=ics_key,
            parent=self,
        )
        dlg.exec()
        if temp_cap.id == -999:
            import json as _json  # noqa: PLC0415

            raw_p = self._db.get_setting(ics_key, "")
            if raw_p:
                try:
                    dp = _json.loads(raw_p)
                    if isinstance(dp, dict) and dp.get("source") == ["capsule", -999]:
                        dp["source"] = ["collection", None]
                        self._db.set_setting(ics_key, _json.dumps(dp, ensure_ascii=False))
                except (ValueError, TypeError):
                    pass

    def _show_pick_context_menu(self, pos) -> None:
        it = self._list.itemAt(pos)
        if it is None:
            return
        row = self._list.row(it)
        self._list.setCurrentRow(row)
        pk = self._current_picks[row] if 0 <= row < len(self._current_picks) else None
        menu = QMenu(self._list)
        act_wear = menu.addAction("🧴 Załóż dziś!")
        act_role = menu.addAction("✎ Zmień rolę...")
        other_caps = [
            c for c in self._db.list_capsules() if c.id is not None and c.id != self._loaded_capsule_id
        ]
        copy_cap_actions: dict[object, tuple[FragranceCapsule, bool]] = {}
        if other_caps and pk is not None and pk.perfume.id is not None:
            menu.addSeparator()
            mv_sub = menu.addMenu("↗ Przenieś do kapsuły...")
            cp_sub = menu.addMenu("📋 Kopiuj do kapsuły...")
            for cap in other_caps:
                a_mv = mv_sub.addAction(f"{cap.name} ({len(cap.items)} poz.)")
                a_cp = cp_sub.addAction(f"{cap.name} ({len(cap.items)} poz.)")
                copy_cap_actions[a_mv] = (cap, True)
                copy_cap_actions[a_cp] = (cap, False)
        menu.addSeparator()
        act_rm = menu.addAction("✕ Usuń z listy")
        chosen = menu.exec(self._list.mapToGlobal(pos))
        if chosen == act_wear:
            self._on_wear_selected_pick()
        elif chosen == act_role:
            self._on_edit_selected_role()
        elif chosen == act_rm:
            self._on_remove_selected_pick()
        elif chosen in copy_cap_actions and pk is not None and pk.perfume.id is not None:
            tgt_cap, do_move = copy_cap_actions[chosen]
            if tgt_cap.id is None:
                return
            if any(int(x.perfume_id) == int(pk.perfume.id) for x in tgt_cap.items):
                self._status_lbl.setText(f"„{pk.perfume.display_title}” już jest w kapsule „{tgt_cap.name}”.")
                return
            self._db.replace_capsule_items(
                int(tgt_cap.id),
                [*tgt_cap.items, CapsuleItem(perfume_id=int(pk.perfume.id), role_label=pk.role_label)],
            )
            if do_move:
                self._on_remove_selected_pick()
                self._status_lbl.setText(f"↗ Przeniesiono „{pk.perfume.display_title}” → „{tgt_cap.name}”")
            else:
                self._status_lbl.setText(f"📋 Skopiowano „{pk.perfume.display_title}” → „{tgt_cap.name}”")
            self._refresh_saved(select_id=self._loaded_capsule_id)

    def _save_capsule(self) -> None:
        if not self._current_picks:
            return
        cap_name = self._name_edit.text().strip() or "Kapsuła"
        if any(c.name.strip().casefold() == cap_name.casefold() for c in self._db.list_capsules()):
            show_plain_message(
                self,
                "Nazwa już istnieje",
                f"Kapsuła „{cap_name}” już istnieje. Zmień nazwę lub kliknij „💾 Aktualizuj wczytaną”.",
                icon=QMessageBox.Icon.Warning,
            )
            self._name_edit.setFocus()
            return
        kind = str(self._kind_combo.currentData() or "monthly_tray")
        max_ml = float(self._max_ml_spin.value()) if kind == "travel" else 0.0
        cap = FragranceCapsule(
            name=cap_name,
            kind=kind,
            season=str(self._season_combo.currentData() or ""),
            days=self._days_spin.value(),
            max_total_ml=max_ml if max_ml > 0 else None,
            items=[CapsuleItem(perfume_id=int(pk.perfume.id), role_label=pk.role_label) for pk in self._current_picks if pk.perfume.id is not None],
        )
        created = self._db.create_capsule(cap)
        self._loaded_capsule_id = created.id
        self._loaded_created_at = created.created_at
        self._loaded_missing_count = 0
        self._dirty = False
        self._dirty_from_non_undo = False
        self._btn_update.setEnabled(created.id is not None)
        self._save_last_prefs()
        self._refresh_saved(select_id=created.id)
        self._status_lbl.setText(f"✓ Zapisano nową kapsułę „{created.name}”")

    def _update_loaded_capsule(self) -> None:
        if self._loaded_capsule_id is None or not self._current_picks:
            return
        cap_name = self._name_edit.text().strip() or "Kapsuła"
        if any(
            c.id != self._loaded_capsule_id and c.name.strip().casefold() == cap_name.casefold()
            for c in self._db.list_capsules()
        ):
            show_plain_message(
                self,
                "Nazwa już istnieje",
                f"Inna kapsuła ma już nazwę „{cap_name}”. Wybierz unikalną nazwę.",
                icon=QMessageBox.Icon.Warning,
            )
            self._name_edit.setFocus()
            return
        if self._loaded_missing_count > 0:
            reply = show_plain_message(
                self,
                "Brakujące pozycje w kapsule",
                f"Wczytana kapsuła zawierała {self._loaded_missing_count} pozycje, których nie ma już w Twojej Kolekcji.\n"
                "Zaktualizowanie kapsuły zapisze wyłącznie obecnie widoczne pozycje.\n\nKontynuować?",
                icon=QMessageBox.Icon.Warning,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        kind = str(self._kind_combo.currentData() or "monthly_tray")
        max_ml = float(self._max_ml_spin.value()) if kind == "travel" else 0.0
        items = [
            CapsuleItem(perfume_id=int(pk.perfume.id), role_label=pk.role_label)
            for pk in self._current_picks
            if pk.perfume.id is not None
        ]
        cap = FragranceCapsule(
            id=self._loaded_capsule_id,
            name=cap_name,
            kind=kind,
            season=str(self._season_combo.currentData() or ""),
            days=self._days_spin.value(),
            max_total_ml=max_ml if max_ml > 0 else None,
            items=items,
        )
        updated = self._db.update_capsule(self._loaded_capsule_id, cap)
        if updated is None:
            self._status_lbl.setText("⚠ Nie udało się zaktualizować kapsuły (mogła zostać usunięta).")
            self._refresh_saved()
            return
        self._loaded_missing_count = 0
        self._dirty = False
        self._dirty_from_non_undo = False
        self._refresh_saved(select_id=self._loaded_capsule_id)
        self._status_lbl.setText(f"✓ Zaktualizowano kapsułę „{cap.name}” ({len(items)} szt.)")

    def _refresh_saved(self, *, select_id: int | None = None) -> None:
        self._saved_combo.clear()
        for cap in self._db.list_capsules():
            self._saved_combo.addItem(f"{cap.name} ({len(cap.items)} poz.)", cap.id)
        if select_id is not None:
            idx = self._saved_combo.findData(select_id)
            if idx >= 0:
                self._saved_combo.setCurrentIndex(idx)

    def _load_selected_capsule(self) -> None:
        if not self._confirm_discard_dirty("wczytać inną kapsułę i odrzucić zmiany"):
            return
        cid = self._saved_combo.currentData()
        if not isinstance(cid, int):
            return
        cap = self._db.get_capsule(cid)
        if cap is None:
            return
        self._loaded_capsule_id = cap.id
        self._loaded_created_at = cap.created_at
        self._dirty = False
        self._dirty_from_non_undo = False
        self._btn_update.setEnabled(cap.id is not None)

        self._name_edit.setText(cap.name)
        for w in (self._kind_combo, self._season_combo, self._count_spin, self._days_spin, self._max_ml_spin):
            w.blockSignals(True)
        k_idx = self._kind_combo.findData(cap.kind)
        if k_idx >= 0:
            self._kind_combo.setCurrentIndex(k_idx)
        s_idx = self._season_combo.findData(cap.season)
        if s_idx >= 0:
            self._season_combo.setCurrentIndex(s_idx)
        self._days_spin.setValue(max(1, int(cap.days or 5)))
        self._max_ml_spin.setValue(float(cap.max_total_ml or 0.0))
        if cap.items:
            self._count_spin.setValue(max(2, min(16, len(cap.items))))
        for w in (self._kind_combo, self._season_combo, self._count_spin, self._days_spin, self._max_ml_spin):
            w.blockSignals(False)
        self._update_mode_controls()

        self._current_picks = [
            CapsulePick(
                perfume=self._owned_by_id[it.perfume_id],
                role_label=it.role_label,
                volume_ml=_available_ml(self._owned_by_id[it.perfume_id]),
            )
            for it in cap.items
            if it.perfume_id in self._owned_by_id
        ]
        missing_cnt = len(cap.items) - len(self._current_picks)
        self._loaded_missing_count = missing_cnt
        self._removed_undo_stack.clear()
        self._btn_undo_rm.setEnabled(False)
        self._save_last_prefs()
        self._render_picks(max_ml=cap.max_total_ml)
        if missing_cnt > 0:
            self._status_lbl.setText(
                f"⚠ Wczytano kapsułę „{cap.name}” — brakuje w Kolekcji {missing_cnt} zapisanych pozycji."
            )
        else:
            self._status_lbl.setText(f"Wczytano kapsułę „{cap.name}”")

    def _delete_selected_capsule(self, *, confirm: bool = True) -> None:
        cid = self._saved_combo.currentData()
        if not isinstance(cid, int):
            return
        name = self._saved_combo.currentText()
        if confirm:
            reply = show_plain_message(
                self,
                "Usuń kapsułę",
                f"Usunąć zapisaną kapsułę „{name}”?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        cap_snap = self._db.get_capsule(cid)
        self._db.delete_capsule(cid)
        if cap_snap is not None:
            self._removed_undo_stack.append(("delete_capsule", 0, cap_snap))
            self._btn_undo_rm.setEnabled(True)
        if self._loaded_capsule_id == cid:
            self._loaded_capsule_id = None
            self._loaded_created_at = ""
            self._btn_update.setEnabled(False)
        self._save_last_prefs()
        self._refresh_saved()
        self._status_lbl.setText(f"🗑 Usunięto kapsułę „{name}” (Ctrl+Z aby cofnąć)")

    def _copy_checklist(self) -> None:
        txt = self._checklist_edit.toPlainText().strip()
        if txt:
            copy_text_with_button_feedback(
                self._btn_copy,
                txt,
                feedback_text="✓ Skopiowano!",
                reset_text="📋 Kopiuj listę pakowania",
            )
