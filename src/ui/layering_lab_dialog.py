"""Dialog Laboratorium Przepisów Layeringu (CRUD, edycja, 1-klikowe zastosowanie i pełny eksport Markdown)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.database import PerfumeDatabase
from src.db_layering_mixin import LayeringRecipe, LayeringRecipeItem
from src.models import Perfume
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format, show_plain_message


class _NumSortItem(QTableWidgetItem):
    """Komórka tabeli sortowana numerycznie (dla ocen i trwałości w godzinach)."""

    def __init__(self, text: str, val: float) -> None:
        super().__init__(text)
        self._val = val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        return self._val < other._val if isinstance(other, _NumSortItem) else super().__lt__(other)


class LayeringLabDialog(QDialog):
    """Zapisywanie, edycja, ocenianie i 1-klikowe stosowanie sprawdzonych przepisów layeringu."""

    def __init__(
        self,
        db: PerfumeDatabase,
        owned_perfumes: Sequence[Perfume],
        *,
        initial_pair: tuple[int, int] | None = None,
        on_recipe_applied: Callable[[str], None] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🧪 Laboratorium Przepisów Layeringu")
        self.resize(920, 620)
        self._db = db
        self._owned = [p for p in owned_perfumes if p.id is not None]
        self._by_id = {int(p.id): p for p in self._owned if p.id is not None}
        self._on_applied = on_recipe_applied
        self._on_jump = on_jump_perfume
        self._editing_recipe_id: int | None = None
        self._editing_zones: tuple[str, str] = ("baza", "wierzch")
        self._editing_extra_items: list[LayeringRecipeItem] = []
        self._deleted_recipes_stack: list[LayeringRecipe] = []
        self._shown_recipes: list[LayeringRecipe] = []
        self._recipes_by_id: dict[int, LayeringRecipe] = {}
        self._build_ui()
        if initial_pair is not None:
            b_idx = self._base_combo.findData(int(initial_pair[0]))
            t_idx = self._top_combo.findData(int(initial_pair[1]))
            if b_idx >= 0:
                self._base_combo.setCurrentIndex(b_idx)
            if t_idx >= 0:
                self._top_combo.setCurrentIndex(t_idx)
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🧪 Księga sprawdzonych kombinacji Layeringu")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        r1 = QHBoxLayout()
        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText("Nazwa przepisu (np. Świeża Baza na Lato)...")
        self._base_combo = QComboBox()
        self._top_combo = QComboBox()
        for combo in (self._base_combo, self._top_combo):
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        for p in self._owned:
            self._base_combo.addItem(p.display_title, int(p.id))  # type: ignore[arg-type]
            self._top_combo.addItem(p.display_title, int(p.id))  # type: ignore[arg-type]
        for combo in (self._base_combo, self._top_combo):
            if (comp := combo.completer()) is not None:
                comp.setFilterMode(Qt.MatchFlag.MatchContains)
                comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        if self._top_combo.count() > 1:
            self._top_combo.setCurrentIndex(1)
        r1.addWidget(self._name_edit, 1)
        r1.addWidget(QLabel("Baza:"))
        r1.addWidget(self._base_combo, 1)
        self._btn_swap_layers = QPushButton("⇄")
        self._btn_swap_layers.setToolTip("Zamień bazę z wierzchem (nazwa, psiki, strefa)")
        self._btn_swap_layers.setFixedWidth(34)
        self._btn_swap_layers.clicked.connect(self._on_swap_base_top)
        r1.addWidget(self._btn_swap_layers)
        r1.addWidget(QLabel("Wierzch:"))
        r1.addWidget(self._top_combo, 1)
        root.addLayout(r1)

        r2 = QHBoxLayout()
        self._base_sprays = QSpinBox()
        self._base_sprays.setRange(1, 10)
        self._base_sprays.setValue(2)
        self._base_sprays.setPrefix("Baza: ")
        self._base_sprays.setSuffix(" psik")
        self._base_zone_edit = QLineEdit("baza")
        self._base_zone_edit.setPlaceholderText("Strefa bazy")
        self._base_zone_edit.setMaximumWidth(110)
        self._top_sprays = QSpinBox()
        self._top_sprays.setRange(1, 10)
        self._top_sprays.setValue(3)
        self._top_sprays.setPrefix("Wierzch: ")
        self._top_sprays.setSuffix(" psik")
        self._top_zone_edit = QLineEdit("wierzch")
        self._top_zone_edit.setPlaceholderText("Strefa wierzchu")
        self._top_zone_edit.setMaximumWidth(110)
        self._rating_spin = QDoubleSpinBox()
        self._rating_spin.setRange(0.0, 10.0)
        self._rating_spin.setValue(8.5)
        self._rating_spin.setSuffix("/10")
        self._hours_spin = QDoubleSpinBox()
        self._hours_spin.setRange(0.0, 24.0)
        self._hours_spin.setSpecialValueText("h")
        self._hours_spin.setSuffix(" h")
        self._btn_add_extra_layer = QPushButton("＋ Dodaj warstwę")
        self._btn_add_extra_layer.setToolTip("Dodaj kolejną warstwę (3+) do przepisu")
        self._btn_add_extra_layer.clicked.connect(lambda: self._add_extra_layer_row())
        self._btn_save = QPushButton("💾 Zapisz przepis")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.clicked.connect(self._on_save)
        self._btn_cancel_edit = QPushButton("Anuluj")
        self._btn_cancel_edit.clicked.connect(self._reset_form)
        self._btn_cancel_edit.hide()
        for w in (
            self._base_sprays,
            self._base_zone_edit,
            self._top_sprays,
            self._top_zone_edit,
            self._rating_spin,
            self._hours_spin,
            self._btn_add_extra_layer,
            self._btn_cancel_edit,
            self._btn_save,
        ):
            r2.addWidget(w)
        root.addLayout(r2)

        self._extra_layers_container = QVBoxLayout()
        self._extra_layers_rows: list[tuple[QWidget, QComboBox, QSpinBox, QLineEdit]] = []
        root.addLayout(self._extra_layers_container)

        r3 = QHBoxLayout()
        self._occasion_edit = QLineEdit()
        self._occasion_edit.setPlaceholderText("Okazja (np. Biuro, Randka, Chłodne dni)...")
        self._notes_edit = QLineEdit()
        self._notes_edit.setPlaceholderText("Notatki (kolejność, strefy, wrażenia)...")
        self._search_edit = QLineEdit()
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setPlaceholderText("🔎 Szukaj przepisu...")
        self._search_edit.textChanged.connect(self._refresh)
        r3.addWidget(self._occasion_edit)
        r3.addWidget(self._notes_edit, 1)
        r3.addWidget(self._search_edit)
        root.addLayout(r3)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["Przepis", "Skład (psiki)", "Ocena", "Trwałość", "Okazja / Notatka"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSortingEnabled(True)
        self._table.verticalHeader().setVisible(False)
        self._table.itemSelectionChanged.connect(self._sync_row_buttons)
        self._table.itemDoubleClicked.connect(lambda _it: self._on_edit_selected())
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self._table, 1)

        btns = QHBoxLayout()
        self._btn_edit = QPushButton("✏️ Edytuj")
        self._btn_edit.setEnabled(False)
        self._btn_edit.clicked.connect(self._on_edit_selected)
        self._btn_jump = QPushButton("👁 Pokaż ▾")
        self._btn_jump.setEnabled(False)
        self._btn_jump.clicked.connect(self._on_jump_layer_menu)
        self._btn_apply = QPushButton("🧴 Zastosuj przepis dziś!")
        self._btn_apply.setProperty("variant", "primary")
        self._btn_apply.setEnabled(False)
        self._btn_apply.clicked.connect(self._on_apply_today)
        self._btn_copy_md = QPushButton("📋 Kopiuj księgę (MD)")
        self._btn_copy_md.clicked.connect(self._on_copy_md)
        self._btn_del = QPushButton("🗑 Usuń")
        self._btn_del.setProperty("variant", "danger")
        self._btn_del.setEnabled(False)
        self._btn_del.clicked.connect(self._on_delete)
        self._btn_undo_del = QPushButton("↩ Cofnij")
        self._btn_undo_del.setEnabled(False)
        self._btn_undo_del.clicked.connect(self._on_undo_delete)
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btns.addWidget(self._btn_edit)
        btns.addWidget(self._btn_jump)
        btns.addWidget(self._btn_apply)
        btns.addWidget(self._btn_copy_md)
        btns.addWidget(self._btn_del)
        btns.addWidget(self._btn_undo_del)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _on_swap_base_top(self) -> None:
        bi = self._base_combo.currentIndex()
        ti = self._top_combo.currentIndex()
        bs = self._base_sprays.value()
        ts = self._top_sprays.value()
        bz = self._base_zone_edit.text()
        tz = self._top_zone_edit.text()
        self._base_combo.setCurrentIndex(ti)
        self._top_combo.setCurrentIndex(bi)
        self._base_sprays.setValue(ts)
        self._top_sprays.setValue(bs)
        self._base_zone_edit.setText(tz)
        self._top_zone_edit.setText(bz)

    def _add_extra_layer_row(self, item: LayeringRecipeItem | None = None) -> None:
        rw = QWidget()
        rl = QHBoxLayout(rw)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        cb = QComboBox()
        cb.setEditable(True)
        cb.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        for p in self._owned:
            cb.addItem(p.display_title, int(p.id))  # type: ignore[arg-type]
        if item is not None:
            pos = cb.findData(int(item.perfume_id))
            if pos >= 0:
                cb.setCurrentIndex(pos)
        sp = QSpinBox()
        sp.setRange(1, 10)
        sp.setValue(max(1, int(item.sprays)) if item is not None else 2)
        sp.setSuffix(" psik")
        ze = QLineEdit(item.zone_label if item is not None else f"warstwa {len(self._extra_layers_rows) + 3}")
        ze.setMaximumWidth(130)
        btn_rm = QPushButton("✕")
        btn_rm.setFixedWidth(28)
        entry_tuple = (rw, cb, sp, ze)
        btn_rm.clicked.connect(lambda: self._remove_extra_layer_row(entry_tuple))
        rl.addWidget(QLabel(f"Warstwa {len(self._extra_layers_rows) + 3}:"))
        rl.addWidget(cb, 1)
        rl.addWidget(sp)
        rl.addWidget(ze)
        rl.addWidget(btn_rm)
        self._extra_layers_rows.append(entry_tuple)
        self._extra_layers_container.addWidget(rw)

    def _remove_extra_layer_row(self, entry_tuple: tuple[QWidget, QComboBox, QSpinBox, QLineEdit]) -> None:
        if entry_tuple in self._extra_layers_rows:
            self._extra_layers_rows.remove(entry_tuple)
        rw = entry_tuple[0]
        self._extra_layers_container.removeWidget(rw)
        rw.deleteLater()

    def _clear_extra_layer_rows(self) -> None:
        for tup in list(self._extra_layers_rows):
            self._remove_extra_layer_row(tup)

    def _on_jump_layer_menu(self) -> None:
        from PySide6.QtWidgets import QMenu  # noqa: PLC0415

        rid = self._selected_recipe_id()
        rec = self._recipes_by_id.get(rid) if rid is not None else None
        if rec is None or not rec.items or self._on_jump is None:
            return
        if len(rec.items) == 1:
            self._on_jump(int(rec.items[0].perfume_id))
            self.accept()
            return
        menu = QMenu(self._btn_jump)
        for idx, it in enumerate(rec.items, start=1):
            p = self._by_id.get(int(it.perfume_id))
            lbl = p.display_title if p is not None else f"[brak #{it.perfume_id}]"
            act = menu.addAction(f"{idx}. {lbl}")
            act.setEnabled(p is not None)
            if p is not None:
                act.triggered.connect(lambda _c=False, pid=int(it.perfume_id): (self._on_jump(pid), self.accept()))  # type: ignore[misc]
        menu.exec(self._btn_jump.mapToGlobal(self._btn_jump.rect().bottomLeft()))

    def _reset_form(self) -> None:
        self._editing_recipe_id = None
        self._editing_zones = ("baza", "wierzch")
        self._editing_extra_items = []
        self._clear_extra_layer_rows()
        self._name_edit.clear()
        self._occasion_edit.clear()
        self._notes_edit.clear()
        self._base_zone_edit.setText("baza")
        self._top_zone_edit.setText("wierzch")
        self._rating_spin.setValue(8.5)
        self._hours_spin.setValue(0.0)
        self._base_sprays.setValue(2)
        self._top_sprays.setValue(3)
        self._btn_save.setText("💾 Zapisz przepis")
        self._btn_cancel_edit.hide()

    def _resolve_combo_pid(self, combo: QComboBox) -> int | None:
        cur_txt = combo.currentText().strip()
        cur_idx = combo.currentIndex()
        pid = combo.currentData()
        if isinstance(pid, int) and (not cur_txt or (cur_idx >= 0 and combo.itemText(cur_idx).strip() == cur_txt)):
            return pid
        if cur_txt:
            matched = next(
                (i for i in range(combo.count()) if combo.itemText(i).strip().casefold() == cur_txt.casefold()),
                -1,
            )
            if matched >= 0:
                combo.setCurrentIndex(matched)
                val = combo.itemData(matched)
                return int(val) if isinstance(val, int) else None
        return None

    def _on_save(self) -> None:
        bid = self._resolve_combo_pid(self._base_combo)
        tid = self._resolve_combo_pid(self._top_combo)
        prev_rec = self._recipes_by_id.get(self._editing_recipe_id) if self._editing_recipe_id is not None else None
        allow_missing_meta = (
            prev_rec is not None
            and any(it.perfume_id not in self._by_id for it in prev_rec.items)
        )
        if allow_missing_meta and (not isinstance(bid, int) or not isinstance(tid, int)):
            name = self._name_edit.text().strip() or prev_rec.name
            mh = float(self._hours_spin.value())
            updated_items = list(prev_rec.items)
            if len(updated_items) >= 1:
                updated_items[0] = LayeringRecipeItem(
                    perfume_id=bid if isinstance(bid, int) else updated_items[0].perfume_id,
                    layer_order=0,
                    sprays=self._base_sprays.value(),
                    zone_label=self._base_zone_edit.text().strip() or "baza",
                )
            if len(updated_items) >= 2:
                updated_items[1] = LayeringRecipeItem(
                    perfume_id=tid if isinstance(tid, int) else updated_items[1].perfume_id,
                    layer_order=1,
                    sprays=self._top_sprays.value(),
                    zone_label=self._top_zone_edit.text().strip() or "wierzch",
                )
            recipe = LayeringRecipe(
                name=name,
                rating=float(self._rating_spin.value()),
                measured_hours=mh if mh > 0 else None,
                occasion_tag=self._occasion_edit.text().strip(),
                notes=self._notes_edit.text().strip(),
                items=updated_items,
            )
            self._db.update_layering_recipe(self._editing_recipe_id, recipe)  # type: ignore[arg-type]
            self._status_lbl.setText(f"✓ Zaktualizowano metadane przepisu „{name}”")
            self._reset_form()
            self._refresh()
            return
        if not isinstance(bid, int) or not isinstance(tid, int):
            self._status_lbl.setText("⚠ Wybierz oba istniejące zapachy z listy rozwijanej.")
            return
        used_ids = [bid, tid]
        extra_built: list[LayeringRecipeItem] = []
        for idx, (_rw, cb, sp, ze) in enumerate(self._extra_layers_rows, start=2):
            epid = self._resolve_combo_pid(cb)
            if not isinstance(epid, int):
                self._status_lbl.setText(f"⚠ Wybierz istniejący zapach w warstwie {idx + 1}.")
                return
            used_ids.append(epid)
            extra_built.append(
                LayeringRecipeItem(
                    perfume_id=epid,
                    layer_order=idx,
                    sprays=sp.value(),
                    zone_label=ze.text().strip() or f"warstwa {idx + 1}",
                )
            )
        if len(set(used_ids)) != len(used_ids):
            self._status_lbl.setText("⚠ Każda warstwa musi wskazywać inny zapach (brak duplikatów).")
            return
        name = self._name_edit.text().strip() or f"{self._by_id[bid].display_title} + {self._by_id[tid].display_title}"
        mh = float(self._hours_spin.value())
        items = [
            LayeringRecipeItem(
                perfume_id=bid,
                layer_order=0,
                sprays=self._base_sprays.value(),
                zone_label=self._base_zone_edit.text().strip() or "baza",
            ),
            LayeringRecipeItem(
                perfume_id=tid,
                layer_order=1,
                sprays=self._top_sprays.value(),
                zone_label=self._top_zone_edit.text().strip() or "wierzch",
            ),
            *extra_built,
        ]
        recipe = LayeringRecipe(
            name=name,
            rating=float(self._rating_spin.value()),
            measured_hours=mh if mh > 0 else None,
            occasion_tag=self._occasion_edit.text().strip(),
            notes=self._notes_edit.text().strip(),
            items=items,
        )
        if self._editing_recipe_id is not None:
            self._db.update_layering_recipe(self._editing_recipe_id, recipe)
            self._status_lbl.setText(f"✓ Zaktualizowano przepis „{name}” ({len(items)} warstwy)")
        else:
            self._db.create_layering_recipe(recipe)
            self._status_lbl.setText(f"✓ Zapisano przepis „{name}”")
        self._reset_form()
        self._refresh()

    def _selected_recipe_id(self) -> int | None:
        row = self._table.currentRow()
        if row < 0:
            return None
        it = self._table.item(row, 0)
        val = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        return int(val) if isinstance(val, int) else None

    def _sync_row_buttons(self) -> None:
        has_sel = self._selected_recipe_id() is not None
        for attr in ("_btn_edit", "_btn_apply", "_btn_del"):
            if (b := getattr(self, attr, None)) is not None:
                b.setEnabled(has_sel)
        if hasattr(self, "_btn_jump"):
            self._btn_jump.setEnabled(has_sel and self._on_jump is not None)

    def _on_edit_selected(self) -> None:
        rid = self._selected_recipe_id()
        rec = self._recipes_by_id.get(rid) if rid is not None else None
        if rec is None or rec.id is None:
            return
        self._editing_recipe_id = int(rec.id)
        self._name_edit.setText(rec.name)
        self._rating_spin.setValue(float(rec.rating))
        self._hours_spin.setValue(float(rec.measured_hours or 0.0))
        self._occasion_edit.setText(rec.occasion_tag)
        self._notes_edit.setText(rec.notes)
        missing_labels: list[str] = []
        if len(rec.items) >= 1:
            b_idx = self._base_combo.findData(int(rec.items[0].perfume_id))
            if b_idx >= 0:
                self._base_combo.setCurrentIndex(b_idx)
            else:
                self._base_combo.setCurrentIndex(-1)
                self._base_combo.setEditText("")
                missing_labels.append(f"baza #{rec.items[0].perfume_id}")
            self._base_sprays.setValue(max(1, int(rec.items[0].sprays)))
        if len(rec.items) >= 2:
            t_idx = self._top_combo.findData(int(rec.items[1].perfume_id))
            if t_idx >= 0:
                self._top_combo.setCurrentIndex(t_idx)
            else:
                self._top_combo.setCurrentIndex(-1)
                self._top_combo.setEditText("")
                missing_labels.append(f"wierzch #{rec.items[1].perfume_id}")
            self._top_sprays.setValue(max(1, int(rec.items[1].sprays)))
        z0 = rec.items[0].zone_label if len(rec.items) >= 1 and rec.items[0].zone_label else "baza"
        z1 = rec.items[1].zone_label if len(rec.items) >= 2 and rec.items[1].zone_label else "wierzch"
        self._editing_zones = (z0, z1)
        self._base_zone_edit.setText(z0)
        self._top_zone_edit.setText(z1)
        self._clear_extra_layer_rows()
        self._editing_extra_items = list(rec.items[2:])
        for ex_it in self._editing_extra_items:
            self._add_extra_layer_row(ex_it)
        if missing_labels:
            self._status_lbl.setText(
                f"⚠ Usunięto z Kolekcji: {', '.join(missing_labels)} — wybierz zamiennik przed zapisem."
            )
        elif self._editing_extra_items:
            self._status_lbl.setText(
                f"Edycja przepisu „{rec.name}” — dodatkowe warstwy ({len(self._editing_extra_items)}) zostaną zachowane."
            )
        self._btn_save.setText("💾 Zapisz zmiany")
        self._btn_cancel_edit.show()

    def _on_apply_today(self) -> None:
        rid = self._selected_recipe_id()
        if rid is None:
            self._status_lbl.setText("⚠ Zaznacz przepis w tabeli, aby go zastosować.")
            return
        rec = self._db.get_layering_recipe(rid)
        if rec is None:
            return
        from src.ledger_analytics import (  # noqa: PLC0415
            apply_spray_deduction,
            resolve_sprays_per_wear,
            snapshot_bottle_ml_accumulators,
        )

        pid_prof = self._db.active_profile_id
        ded_key = f"auto_deduct_sprays_p{int(pid_prof)}" if pid_prof is not None else "auto_deduct_sprays"
        do_deduct = self._db.get_setting(ded_key, "0").strip() == "1"
        created_note_ids: list[int] = []
        deduct_snaps: list[tuple[int, int | None, dict[str, object]]] = []
        ded_infos: list[str] = []
        for it in rec.items:
            if it.perfume_id in self._by_id:
                z_part = f" [{it.zone_label}]" if (it.zone_label or "").strip() else ""
                note = self._db.add_perfume_note(
                    it.perfume_id,
                    f"Layering: {rec.name} ({it.sprays} psik){z_part}",
                    entry_type="start",
                )
                if note is not None and note.id is not None:
                    created_note_ids.append(int(note.id))
                if do_deduct:
                    p_cur = self._db.get_perfume(it.perfume_id)
                    if p_cur is not None and p_cur.list_type == "owned":
                        prev_rem = p_cur.remaining_pct
                        prev_acc = snapshot_bottle_ml_accumulators(self._db, it.perfume_id)
                        sprays = max(1, int(it.sprays or resolve_sprays_per_wear(self._db, pid_prof)))
                        changed, info_txt = apply_spray_deduction(self._db, it.perfume_id, sprays)
                        deduct_snaps.append((int(it.perfume_id), prev_rem, prev_acc))
                        if info_txt:
                            ded_infos.append(f"{p_cur.display_title}: {info_txt}")
                        if changed:
                            updated = self._db.get_perfume(it.perfume_id)
                            if updated is not None:
                                self._by_id[it.perfume_id] = updated
        self.last_apply_undo: dict[str, object] = {
            "recipe_name": rec.name,
            "note_ids": created_note_ids,
            "deduct_snaps": deduct_snaps,
        }
        ded_suffix = f" · {' | '.join(ded_infos[:2])}" if ded_infos else ""
        self._status_lbl.setText(f"✓ Zalogowano aplikację przepisu „{rec.name}”{ded_suffix}")
        if self._on_applied is not None:
            self._on_applied(rec.name)

    def _on_delete(self, *, confirm: bool = True) -> None:
        rid = self._selected_recipe_id()
        if rid is None:
            return
        rec = self._recipes_by_id.get(rid)
        if confirm:
            name = rec.name if rec is not None else f"#{rid}"
            reply = show_plain_message(
                self,
                "Usuń przepis layeringu",
                f"Usunąć przepis „{name}”?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        if rec is not None:
            self._deleted_recipes_stack.append(rec)
            self._btn_undo_del.setEnabled(True)
        self._db.delete_layering_recipe(rid)
        if self._editing_recipe_id == rid:
            self._reset_form()
        self._status_lbl.setText("🗑 Usunięto przepis (możesz cofnąć)")
        self._refresh()

    def _on_undo_delete(self) -> None:
        if not self._deleted_recipes_stack:
            return
        rec = self._deleted_recipes_stack.pop()
        self._db.create_layering_recipe(rec)
        self._btn_undo_del.setEnabled(bool(self._deleted_recipes_stack))
        self._status_lbl.setText(f"↩ Przywrócono przepis „{rec.name}”")
        self._refresh()

    def _format_ingredient(self, it: LayeringRecipeItem) -> str:
        p = self._by_id.get(it.perfume_id)
        name = p.display_title if p is not None else f"[brak #{it.perfume_id}]"
        zone = f" [{it.zone_label}]" if it.zone_label else ""
        return f"{name}{zone} ({it.sprays}×)"

    def _on_copy_md(self) -> None:
        lines = ["## Księga przepisów Layeringu"]
        source = self._shown_recipes if self._search_edit.text().strip() else self._db.list_layering_recipes()
        for rec in source:
            parts = [self._format_ingredient(it) for it in rec.items]
            extras = []
            if rec.measured_hours:
                extras.append(f"trwałość: {rec.measured_hours:.1f} h")
            if rec.occasion_tag:
                extras.append(f"okazja: {rec.occasion_tag}")
            if rec.notes:
                extras.append(rec.notes)
            tail = f" — *{' · '.join(extras)}*" if extras else ""
            lines.append(f"- **{rec.name}** ({rec.rating:.1f}/10): " + " → ".join(parts) + tail)
        copy_text_with_button_feedback(self._btn_copy_md, "\n".join(lines), feedback_text="✓ Skopiowano!", reset_text="📋 Kopiuj księgę (MD)")

    def _refresh(self) -> None:
        recipes = self._db.list_layering_recipes()
        self._recipes_by_id = {int(rec.id): rec for rec in recipes if rec.id is not None}
        q = self._search_edit.text().strip().casefold()
        shown = []
        for rec in recipes:
            parts = [self._format_ingredient(it) for it in rec.items]
            hay = f"{rec.name} {' '.join(parts)} {rec.occasion_tag} {rec.notes}".casefold()
            if q and q not in hay:
                continue
            shown.append((rec, parts))
        self._shown_recipes = [rec for rec, _parts in shown]
        was_sorting = self._table.isSortingEnabled()
        self._table.setSortingEnabled(False)
        try:
            self._table.setRowCount(len(shown))
            for r, (rec, parts) in enumerate(shown):
                it_n = QTableWidgetItem(rec.name)
                if rec.id is not None:
                    it_n.setData(Qt.ItemDataRole.UserRole, int(rec.id))
                self._table.setItem(r, 0, it_n)
                self._table.setItem(r, 1, QTableWidgetItem(" → ".join(parts)))
                self._table.setItem(r, 2, _NumSortItem(f"{rec.rating:.1f}/10", float(rec.rating)))
                self._table.setItem(
                    r,
                    3,
                    _NumSortItem(f"{rec.measured_hours:.1f} h" if rec.measured_hours else "—", float(rec.measured_hours or -1.0)),
                )
                extra = " · ".join(x for x in (rec.occasion_tag, rec.notes) if x)
                self._table.setItem(r, 4, QTableWidgetItem(extra or "—"))
        finally:
            self._table.setSortingEnabled(was_sorting)
