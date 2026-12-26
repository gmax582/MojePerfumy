"""Dialog Turnieju Pucharowego (Knockout Bracket 4/8/16/32 z idempotentną synchronizacją Areny i kartą mistrza PNG)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.database import PerfumeDatabase
from src.db_tournaments_mixin import TournamentMatch, TournamentRecord
from src.models import VALID_TIERS, Perfume
from src.ranking_engine import PerfumeRatingStats, RankingSession, RankingSessionItem
from src.tournament_engine import (
    build_bracket_matches,
    clear_match_winner,
    record_match_winner,
    render_champion_card,
    reset_bracket_matches,
    seed_participants,
)
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import clear_layout_widgets, set_plain_text_format, show_plain_message


class TournamentDialog(QDialog):
    """Kreator i rozgrywka Turnieju Pucharowego 4/8/16/32 z zapisem w SQLite i ochroną przed duplikatami Areny."""

    def __init__(
        self,
        db: PerfumeDatabase,
        perfumes: Sequence[Perfume],
        *,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        all_perfumes: Sequence[Perfume] | None = None,
        on_compare_pair: Callable[[Perfume, Perfume], None] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🏆 Turniej Pucharowy (Knockout Bracket)")
        self.resize(980, 660)
        self._db = db
        self._perfumes = [p for p in perfumes if p.id is not None]
        self._filtered_pool = list(self._perfumes)
        lookup_src = all_perfumes if all_perfumes is not None else self._perfumes
        self._all_owned_pool = [p for p in lookup_src if p.id is not None and p.list_type == "owned"] or list(self._perfumes)
        self._by_id = {int(p.id): p for p in lookup_src if p.id is not None}
        self._stats = arena_stats_by_id or {}
        self._on_compare_pair = on_compare_pair
        self._palette = palette
        self._active: TournamentRecord | None = None
        self._move_stack: list[tuple[int, int]] = []
        self.arena_sessions_created = False
        self._build_ui()
        self._reload_saved_list()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🏆 Turniej Pucharowy — Drabinka Eliminacji")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        cfg = QHBoxLayout()
        self._name_edit = QLineEdit("Mistrzostwa Kolekcji")
        self._size_combo = QComboBox()
        for sz in (4, 8, 16, 32):
            self._size_combo.addItem(f"{sz} zapachów", sz)
        self._size_combo.setCurrentIndex(1)
        self._seed_combo = QComboBox()
        self._seed_combo.addItem("Rozstawienie: Arena BT", "bt")
        self._seed_combo.addItem("Rozstawienie: Tier S–D", "tier")
        self._seed_combo.addItem("Rozstawienie: Losowe", "random")
        self._chk_feed_arena = QCheckBox("Zapisuj mecze też do Areny")
        self._chk_feed_arena.setChecked(False)
        btn_preview_parts = QPushButton("👥 Podgląd uczestników...")
        btn_preview_parts.setToolTip("Sprawdź, odznacz lub podmień uczestników przed startem turnieju")
        btn_preview_parts.clicked.connect(self._on_preview_participants)
        btn_new = QPushButton("🚀 Start nowego turnieju")
        btn_new.setProperty("variant", "primary")
        btn_new.clicked.connect(self._on_create_tournament)
        for w in (self._name_edit, self._size_combo, self._seed_combo, self._chk_feed_arena, btn_preview_parts, btn_new):
            cfg.addWidget(w)
        root.addLayout(cfg)

        # Filtry uczestników przed startem nowego turnieju
        flt_row = QHBoxLayout()
        self._tier_flt = QComboBox()
        self._tier_flt.addItem("Tier: wszystkie", "")
        for t in VALID_TIERS:
            self._tier_flt.addItem(f"Tier {t}", t)
        self._season_flt = QComboBox()
        self._season_flt.addItem("Sezon: wszystkie", "")
        for lbl, val in (("Wiosna", "spring"), ("Lato", "summer"), ("Jesień", "autumn"), ("Zima", "winter")):
            self._season_flt.addItem(lbl, val)
        self._gender_flt = QComboBox()
        self._gender_flt.addItem("Płeć: wszystkie", "")
        for lbl, val in (("Męski", "male"), ("Unisex (męski)", "male_unisex"), ("Unisex", "unisex"), ("Unisex (damski)", "female_unisex"), ("Damski", "female")):
            self._gender_flt.addItem(lbl, val)
        self._brand_flt = QLineEdit()
        self._brand_flt.setClearButtonEnabled(True)
        self._brand_flt.setPlaceholderText("Filtr marki / nazwy (opcjonalnie)...")
        self._chk_no_decants = QCheckBox("Tylko pełne flakony")
        self._chk_skip_empty = QCheckBox("Pomiń puste (0%)")
        self._chk_skip_empty.setChecked(True)
        self._chk_skip_empty.setToolTip("Wyklucza z turnieju flakony z poziomem pozostałego płynu 0%")
        self._chk_full_collection = QCheckBox("Cała Kolekcja")
        self._chk_full_collection.setChecked(False)
        self._chk_full_collection.setToolTip(
            f"Domyślnie używana jest pula z Areny ({len(self._filtered_pool)} poz.) — zaznacz, aby objąć całą Kolekcję ({len(self._all_owned_pool)} poz.)"
        )
        self._filter_count_lbl = set_plain_text_format(QLabel(""))
        self._filter_count_lbl.setProperty("muted", True)
        flt_row.addWidget(self._tier_flt)
        flt_row.addWidget(self._season_flt)
        flt_row.addWidget(self._gender_flt)
        flt_row.addWidget(self._brand_flt, 1)
        flt_row.addWidget(self._chk_no_decants)
        flt_row.addWidget(self._chk_skip_empty)
        flt_row.addWidget(self._chk_full_collection)
        flt_row.addWidget(self._filter_count_lbl)
        root.addLayout(flt_row)
        self._size_combo.currentIndexChanged.connect(self._on_creation_criteria_changed)
        self._seed_combo.currentIndexChanged.connect(self._on_creation_criteria_changed)
        self._gender_flt.currentIndexChanged.connect(self._on_creation_criteria_changed)
        self._tier_flt.currentIndexChanged.connect(self._on_creation_criteria_changed)
        self._season_flt.currentIndexChanged.connect(self._on_creation_criteria_changed)
        self._brand_flt.textChanged.connect(self._on_creation_criteria_changed)
        self._chk_no_decants.toggled.connect(self._on_creation_criteria_changed)
        self._chk_skip_empty.toggled.connect(self._on_creation_criteria_changed)
        self._chk_full_collection.toggled.connect(self._on_source_pool_toggled)
        self._update_filter_preview_count()

        load_row = QHBoxLayout()
        self._saved_combo = QComboBox()
        self._btn_load_t = QPushButton("📂 Wczytaj")
        self._btn_load_t.clicked.connect(self._on_load_selected)
        self._btn_rename_t = QPushButton("✏️ Zmień nazwę")
        self._btn_rename_t.clicked.connect(self._on_rename_selected)
        self._btn_undo_match = QPushButton("↩ Cofnij mecz")
        self._btn_undo_match.setToolTip("Cofa ostatni rozstrzygnięty mecz w bieżącej sesji dialogu")
        self._btn_undo_match.setEnabled(False)
        self._btn_undo_match.clicked.connect(self._on_undo_last_match)
        self._btn_reset_t = QPushButton("↺ Resetuj drabinkę")
        self._btn_reset_t.clicked.connect(self._on_reset_bracket)
        self._btn_del_t = QPushButton("🗑 Usuń")
        self._btn_del_t.setProperty("variant", "danger")
        self._btn_del_t.clicked.connect(self._on_delete_selected)
        self._btn_export_png = QPushButton("🖼️ Karta PNG...")
        self._btn_export_png.setEnabled(False)
        self._btn_export_png.clicked.connect(self._on_export_champion_png)
        self._btn_copy_png = QPushButton("📋 Kopiuj kartę")
        self._btn_copy_png.setEnabled(False)
        self._btn_copy_png.clicked.connect(self._on_copy_champion_png)
        load_row.addWidget(self._saved_combo, 1)
        load_row.addWidget(self._btn_load_t)
        load_row.addWidget(self._btn_rename_t)
        load_row.addWidget(self._btn_undo_match)
        load_row.addWidget(self._btn_reset_t)
        load_row.addWidget(self._btn_del_t)
        load_row.addWidget(self._btn_export_png)
        load_row.addWidget(self._btn_copy_png)
        root.addLayout(load_row)

        self._status_lbl = set_plain_text_format(QLabel("Utwórz nowy turniej lub wczytaj zapisany powyżej."))
        self._status_lbl.setProperty("muted", True)
        root.addWidget(self._status_lbl)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        holder = QWidget()
        self._bracket_layout = QHBoxLayout(holder)
        self._bracket_layout.setSpacing(18)
        self._scroll.setWidget(holder)
        root.addWidget(self._scroll, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)
        QShortcut(
            QKeySequence("Ctrl+Z"),
            self,
            activated=self._on_undo_shortcut,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )

    def _on_source_pool_toggled(self, checked: bool) -> None:
        self._perfumes = list(self._all_owned_pool) if checked else list(self._filtered_pool)
        self._on_creation_criteria_changed()

    def _on_creation_criteria_changed(self) -> None:
        if getattr(self, "_custom_participants_override", None) is not None:
            self._custom_participants_override = None
            if hasattr(self, "_status_lbl"):
                self._status_lbl.setText("ℹ Zmieniono filtry lub rozmiar — zresetowano ręczny wybór uczestników.")
        self._update_filter_preview_count()

    def _on_undo_shortcut(self) -> None:
        if isinstance(self.focusWidget(), QLineEdit):
            return
        self._on_undo_last_match()

    def _update_filter_preview_count(self) -> None:
        size = int(self._size_combo.currentData() or 8)
        matched = seed_participants(
            self._perfumes,
            32,
            seeding="bt",
            arena_stats_by_id=self._stats,
            tier_filter=str(self._tier_flt.currentData() or ""),
            season_filter=str(self._season_flt.currentData() or ""),
            gender_filter=str(self._gender_flt.currentData() or ""),
            brand_filter=self._brand_flt.text().strip(),
            exclude_decants=self._chk_no_decants.isChecked(),
            skip_empty=self._chk_skip_empty.isChecked(),
        )
        cnt = len(matched)
        if cnt < 2:
            self._filter_count_lbl.setText(f"Pasuje: {cnt} (min. 2)")
        elif cnt < size:
            self._filter_count_lbl.setText(f"Pasuje: {cnt}/{size} (z wolnymi losami)")
        else:
            self._filter_count_lbl.setText(f"Pasuje: {cnt} (wejdzie {size})")

    @staticmethod
    def _match_note_tag(tournament_id: int, r: int, mi: int) -> str:
        return f"[T#{tournament_id}:R{r + 1}M{mi + 1}]"

    def _delete_arena_sessions_for_matches(self, tournament_id: int, pairs: Sequence[tuple[int, int]] | None = None) -> None:
        prefix = f"[T#{tournament_id}:"
        tags = {self._match_note_tag(tournament_id, r, mi) for r, mi in pairs} if pairs is not None else None
        for sess in self._db.list_ranking_sessions():
            if sess.id is None:
                continue
            note = sess.notes or ""
            if tags is not None:
                if any(t in note for t in tags):
                    self._db.delete_ranking_session(int(sess.id))
            elif prefix in note:
                self._db.delete_ranking_session(int(sess.id))

    def _on_preview_participants(self) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QListWidget, QListWidgetItem  # noqa: PLC0415

        size = int(self._size_combo.currentData() or 8)
        seed_mode = str(self._seed_combo.currentData() or "bt")
        parts = seed_participants(
            self._perfumes,
            size,
            seeding=seed_mode,
            arena_stats_by_id=self._stats,
            tier_filter=str(self._tier_flt.currentData() or ""),
            season_filter=str(self._season_flt.currentData() or ""),
            gender_filter=str(self._gender_flt.currentData() or ""),
            brand_filter=self._brand_flt.text().strip(),
            exclude_decants=self._chk_no_decants.isChecked(),
            skip_empty=self._chk_skip_empty.isChecked(),
        )
        all_candidates = list(parts)
        chosen_ids = {int(p.id) for p in parts if p.id is not None}
        all_candidates.extend(p for p in self._perfumes if p.id is not None and int(p.id) not in chosen_ids)
        dlg = QDialog(self)
        dlg.setWindowTitle("👥 Podgląd i edycja uczestników turnieju")
        dlg.resize(500, 480)
        vl = QVBoxLayout(dlg)
        top_r = QHBoxLayout()
        search_e = QLineEdit()
        search_e.setClearButtonEnabled(True)
        search_e.setPlaceholderText("🔎 Szukaj uczestnika...")
        btn_all = QPushButton("Wszystkie")
        btn_none = QPushButton("Żadne")
        btn_seed_up = QPushButton("↑")
        btn_seed_up.setToolTip("Przesuń zaznaczonego uczestnika wyżej w rozstawieniu")
        btn_seed_dn = QPushButton("↓")
        btn_seed_dn.setToolTip("Przesuń zaznaczonego uczestnika niżej w rozstawieniu")
        cnt_lbl = set_plain_text_format(QLabel(""))
        cnt_lbl.setProperty("muted", True)
        top_r.addWidget(search_e, 1)
        top_r.addWidget(btn_all)
        top_r.addWidget(btn_none)
        top_r.addWidget(btn_seed_up)
        top_r.addWidget(btn_seed_dn)
        top_r.addWidget(cnt_lbl)
        vl.addLayout(top_r)
        err_lbl = QLabel("")
        err_lbl.setProperty("tone", "danger")
        err_lbl.setWordWrap(True)
        err_lbl.hide()
        lw = QListWidget()
        for p in all_candidates:
            it = QListWidgetItem(f"{p.display_title} ({p.tier or '—'})")
            it.setData(Qt.ItemDataRole.UserRole, int(p.id))  # type: ignore[arg-type]
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if int(p.id) in chosen_ids else Qt.CheckState.Unchecked)  # type: ignore[arg-type]
            lw.addItem(it)

        vl.addWidget(err_lbl)
        vl.addWidget(lw, 1)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        vl.addWidget(btns)

        def _sync_cnt() -> None:
            checked = sum(
                1
                for i in range(lw.count())
                if (item := lw.item(i)) is not None and item.checkState() == Qt.CheckState.Checked
            )
            cnt_lbl.setText(f"Wybrano {checked}/{size}")
            ok_b = btns.button(QDialogButtonBox.StandardButton.Ok)
            if checked > size:
                err_lbl.setText(f"⚠ Wybrano {checked} uczestników, a rozmiar drabinki to {size}. Odznacz {checked - size} lub powiększ drabinkę.")
                err_lbl.show()
                if ok_b is not None:
                    ok_b.setEnabled(False)
            elif checked < 2:
                err_lbl.setText("⚠ Zaznacz co najmniej 2 uczestników.")
                err_lbl.show()
                if ok_b is not None:
                    ok_b.setEnabled(False)
            else:
                err_lbl.hide()
                if ok_b is not None:
                    ok_b.setEnabled(True)

        def _move_seed(delta: int) -> None:
            row = lw.currentRow()
            target = row + int(delta)
            if not (0 <= row < lw.count()) or not (0 <= target < lw.count()):
                return
            lw.blockSignals(True)
            try:
                it_m = lw.takeItem(row)
                lw.insertItem(target, it_m)
                lw.setCurrentRow(target)
            finally:
                lw.blockSignals(False)
            _sync_cnt()

        def _filter_lw(txt: str) -> None:
            q = txt.strip().casefold()
            for i in range(lw.count()):
                item = lw.item(i)
                if item is not None:
                    item.setHidden(bool(q) and q not in item.text().casefold())

        def _set_visible(checked: bool) -> None:
            st = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            lw.blockSignals(True)
            try:
                for i in range(lw.count()):
                    item = lw.item(i)
                    if item is not None and not item.isHidden():
                        item.setCheckState(st)
            finally:
                lw.blockSignals(False)
            _sync_cnt()

        search_e.textChanged.connect(_filter_lw)
        btn_all.clicked.connect(lambda: _set_visible(True))
        btn_none.clicked.connect(lambda: _set_visible(False))
        btn_seed_up.clicked.connect(lambda: _move_seed(-1))
        btn_seed_dn.clicked.connect(lambda: _move_seed(1))
        lw.itemChanged.connect(lambda _it: _sync_cnt())
        _sync_cnt()
        if dlg.exec() == QDialog.DialogCode.Accepted:
            custom_ids = [
                int(lw.item(i).data(Qt.ItemDataRole.UserRole))
                for i in range(lw.count())
                if lw.item(i) is not None and lw.item(i).checkState() == Qt.CheckState.Checked
            ]
            self._custom_participants_override = [self._by_id[pid] for pid in custom_ids if pid in self._by_id]
            self._status_lbl.setText(f"✓ Wybrano ręcznie {len(self._custom_participants_override)} uczestników — kliknij Start nowego turnieju.")

    def _on_create_tournament(self) -> None:
        size = int(self._size_combo.currentData() or 8)
        seed_mode = str(self._seed_combo.currentData() or "bt")
        custom_override = getattr(self, "_custom_participants_override", None)
        if custom_override is not None:
            parts = list(custom_override)[:size]
            self._custom_participants_override = None
        else:
            parts = seed_participants(
                self._perfumes,
                size,
                seeding=seed_mode,
                arena_stats_by_id=self._stats,
                tier_filter=str(self._tier_flt.currentData() or ""),
                season_filter=str(self._season_flt.currentData() or ""),
                gender_filter=str(self._gender_flt.currentData() or ""),
                brand_filter=self._brand_flt.text().strip(),
                exclude_decants=self._chk_no_decants.isChecked(),
                skip_empty=self._chk_skip_empty.isChecked(),
            )
        if len(parts) < 2:
            self._status_lbl.setText("Potrzebujesz co najmniej 2 perfum spełniających wybrane filtry.")
            return
        matches = build_bracket_matches(parts)
        bracket_size = max(2, min(32, 1 << (len(parts) - 1).bit_length()))
        rec = self._db.create_tournament(
            self._name_edit.text().strip() or "Turniej",
            bracket_size,
            seed_mode,
            matches,
            feed_arena=self._chk_feed_arena.isChecked(),
        )
        self._active = rec
        self._move_stack.clear()
        self._btn_undo_match.setEnabled(False)
        self._reload_saved_list(select_id=rec.id)
        self._render_bracket()

    def _reload_saved_list(self, *, select_id: int | None = None) -> None:
        self._saved_combo.clear()
        for t in self._db.list_tournaments():
            champ = self._by_id.get(t.champion_id).display_title if (t.champion_id and t.champion_id in self._by_id) else "w toku"
            done_cnt = sum(1 for m in t.matches if m.winner_id is not None)
            total_cnt = max(1, len(t.matches))
            arena_tag = " [Arena]" if t.feed_arena else ""
            self._saved_combo.addItem(f"{t.name} ({t.size}, {done_cnt}/{total_cnt}){arena_tag} — {champ}", t.id)
        if select_id is not None:
            idx = self._saved_combo.findData(select_id)
            if idx >= 0:
                self._saved_combo.setCurrentIndex(idx)
        has_saved = self._saved_combo.count() > 0
        for attr in ("_btn_load_t", "_btn_rename_t", "_btn_reset_t", "_btn_del_t"):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setEnabled(has_saved)

    def _on_load_selected(self) -> None:
        tid = self._saved_combo.currentData()
        if isinstance(tid, int):
            self._active = self._db.get_tournament(tid)
            self._move_stack.clear()
            self._btn_undo_match.setEnabled(False)
            self._render_bracket()

    def _target_tournament_id(self) -> int | None:
        tid = self._saved_combo.currentData()
        if isinstance(tid, int):
            return int(tid)
        if self._active is not None and self._active.id is not None:
            return int(self._active.id)
        return None

    @staticmethod
    def _has_decided_descendant(matches: Sequence[TournamentMatch], r: int, mi: int) -> bool:
        by_key = {(m.round_index, m.match_index): m for m in matches}
        cur_r, cur_mi = r + 1, mi // 2
        while (cur_r, cur_mi) in by_key:
            nxt = by_key[(cur_r, cur_mi)]
            if nxt.winner_id is not None:
                return True
            cur_r += 1
            cur_mi //= 2
        return False

    def _on_rename_selected(self) -> None:
        tid = self._target_tournament_id()
        if not isinstance(tid, int):
            return
        rec = self._db.get_tournament(tid)
        if rec is None:
            return
        new_name, ok = QInputDialog.getText(self, "Zmień nazwę turnieju", "Nowa nazwa:", text=rec.name)
        if ok and new_name.strip():
            self._db.rename_tournament(tid, new_name.strip())
            if self._active is not None and self._active.id == tid:
                self._active.name = new_name.strip()
            self._reload_saved_list(select_id=tid)
            self._render_bracket()

    def _on_reset_bracket(self) -> None:
        tid = self._target_tournament_id()
        if not isinstance(tid, int):
            return
        target = self._active if self._active is not None and self._active.id == tid else self._db.get_tournament(tid)
        if target is None or target.id is None:
            return
        reply = show_plain_message(
            self,
            "Resetuj drabinkę",
            f"Wyczyścić wszystkie wyniki turnieju „{target.name}”?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        reset_matches = reset_bracket_matches(target.matches)
        target.matches = reset_matches
        target.champion_id = None
        self._db.save_tournament_state(target.id, reset_matches, champion_id=None)
        if target.feed_arena:
            self._delete_arena_sessions_for_matches(int(target.id))
            self.arena_sessions_created = True
        if self._active is not None and self._active.id == target.id:
            self._active = target
            self._move_stack.clear()
            self._btn_undo_match.setEnabled(False)
        self._reload_saved_list(select_id=target.id)
        self._render_bracket()

    def _on_delete_selected(self, *, confirm: bool = True) -> None:
        tid = self._target_tournament_id()
        if not isinstance(tid, int):
            return
        rec = self._db.get_tournament(tid)
        if confirm:
            tname = rec.name if rec is not None else f"ID {tid}"
            arena_note = (
                "\nUsunięte zostaną również powiązane sesje zapisane w Arenie Testów."
                if (rec is not None and rec.feed_arena)
                else ""
            )
            reply = show_plain_message(
                self,
                "Usuń turniej",
                f"Czy na pewno trwale usunąć turniej „{tname}”?{arena_note}",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        if rec is not None and rec.feed_arena:
            self._delete_arena_sessions_for_matches(tid)
            self.arena_sessions_created = True
        self._db.delete_tournament(tid)
        if self._active and self._active.id == tid:
            self._active = None
            self._move_stack.clear()
            self._btn_undo_match.setEnabled(False)
        self._reload_saved_list()
        self._render_bracket()

    def _on_undo_last_match(self) -> None:
        if self._active is None or self._active.id is None or not self._move_stack:
            return
        r, mi = self._move_stack.pop()
        matches = self._active.matches
        before = {(m.round_index, m.match_index): m.winner_id for m in matches}
        clear_match_winner(matches, r, mi)
        cleared_pairs = [(m.round_index, m.match_index) for m in matches if before.get((m.round_index, m.match_index)) is not None and m.winner_id is None]
        self._active.champion_id = None
        self._db.save_tournament_state(self._active.id, matches, champion_id=None)
        if self._active.feed_arena and cleared_pairs:
            self._delete_arena_sessions_for_matches(int(self._active.id), cleared_pairs)
            self.arena_sessions_created = True
        self._btn_undo_match.setEnabled(bool(self._move_stack))
        self._reload_saved_list(select_id=self._active.id)
        self._render_bracket()

    def _clear_single_match(self, r: int, mi: int, *, confirm: bool = True) -> None:
        if self._active is None or self._active.id is None:
            return
        matches = self._active.matches
        target = next((m for m in matches if m.round_index == r and m.match_index == mi), None)
        if target is None or target.winner_id is None:
            return
        if confirm:
            downstream_decided = self._has_decided_descendant(matches, r, mi)
            msg = (
                "Wyczyścić wynik tego meczu? Usunie to również zależne rozstrzygnięcia w dalszych rundach."
                if downstream_decided
                else "Wyczyścić wynik tego meczu i przywrócić go jako nierozstrzygnięty?"
            )
            reply = show_plain_message(
                self,
                "Cofnij wynik meczu",
                msg,
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        before = {(m.round_index, m.match_index): m.winner_id for m in matches}
        clear_match_winner(matches, r, mi)
        cleared_pairs = [
            (m.round_index, m.match_index)
            for m in matches
            if before.get((m.round_index, m.match_index)) is not None and m.winner_id is None
        ]
        cleared_set = set(cleared_pairs) | {(r, mi)}
        self._move_stack = [pair for pair in self._move_stack if pair not in cleared_set]
        self._active.champion_id = None
        self._db.save_tournament_state(self._active.id, matches, champion_id=None)
        if self._active.feed_arena and cleared_pairs:
            self._delete_arena_sessions_for_matches(int(self._active.id), cleared_pairs)
            self.arena_sessions_created = True
        self._btn_undo_match.setEnabled(bool(self._move_stack))
        self._reload_saved_list(select_id=self._active.id)
        self._render_bracket()

    def _on_pick_winner(self, r: int, mi: int, winner_id: int, *, confirm_overwrite: bool = True) -> None:
        if self._active is None or self._active.id is None:
            return
        matches = self._active.matches
        target = next((m for m in matches if m.round_index == r and m.match_index == mi), None)
        if target is None or target.perfume_a_id is None or target.perfume_b_id is None:
            return
        if target.winner_id == winner_id:
            return
        if confirm_overwrite and target.winner_id is not None:
            downstream_decided = self._has_decided_descendant(matches, r, mi)
            if downstream_decided:
                reply = show_plain_message(
                    self,
                    "Zmiana wyniku wcześniejszej rundy",
                    "Zmiana zwycięzcy tego meczu wyczyści powiązane wyniki w kolejnych rundach"
                    + (" (oraz ich sesje w Arenie)." if self._active.feed_arena else ".")
                    + "\n\nKontynuować?",
                    icon=QMessageBox.Icon.Warning,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
        prev_winners = {(m.round_index, m.match_index): m.winner_id for m in matches}
        champ_id = record_match_winner(matches, r, mi, winner_id)
        invalidated_pairs = [
            (m.round_index, m.match_index)
            for m in matches
            if prev_winners.get((m.round_index, m.match_index)) is not None and m.winner_id is None
        ]
        self._active.champion_id = champ_id
        self._db.save_tournament_state(self._active.id, matches, champion_id=champ_id)
        invalid_set = set(invalidated_pairs) | {(r, mi)}
        self._move_stack = [pair for pair in self._move_stack if pair not in invalid_set]
        self._move_stack.append((r, mi))
        self._btn_undo_match.setEnabled(True)
        if self._active.feed_arena:
            tid = int(self._active.id)
            to_remove = [(r, mi), *invalidated_pairs]
            self._delete_arena_sessions_for_matches(tid, to_remove)
            loser_id = target.perfume_b_id if winner_id == target.perfume_a_id else target.perfume_a_id
            tag = self._match_note_tag(tid, r, mi)
            self._db.create_ranking_session(
                RankingSession(
                    status="completed",
                    group_size=2,
                    mode="manual",
                    notes=f"Turniej: {self._active.name} {tag}",
                    items=[
                        RankingSessionItem(perfume_id=winner_id, slot_index=0, spot_label="Turniej A", rank_place=1),
                        RankingSessionItem(perfume_id=loser_id, slot_index=1, spot_label="Turniej B", rank_place=2),
                    ],
                )
            )
            self.arena_sessions_created = True
        self._reload_saved_list(select_id=self._active.id)
        self._render_bracket()

    def _perfume_button_label(self, pid: int | None, is_winner: bool) -> tuple[str, str]:
        if pid is None or pid not in self._by_id:
            return "—", ""
        p = self._by_id[pid]
        badge = f"[{p.tier}] " if p.tier else ""
        st = self._stats.get(pid)
        bt_tip = (
            f"Arena: {st.display_score} pkt ({st.pairwise_wins:g}/{st.pairwise_total} poj.)"
            if (st is not None and st.sessions_count > 0)
            else "Brak gier w Arenie"
        )
        lbl = f"✓ {badge}{p.display_title}" if is_winner else f"{badge}{p.display_title}"
        return lbl, f"{p.display_title}\nTier: {p.tier or '—'} | {bt_tip}"

    def _render_bracket(self) -> None:
        prev_h = self._scroll.horizontalScrollBar().value() if hasattr(self, "_scroll") else 0
        prev_v = self._scroll.verticalScrollBar().value() if hasattr(self, "_scroll") else 0
        clear_layout_widgets(self._bracket_layout)
        rec = self._active
        if rec is None or not rec.matches:
            self._btn_export_png.setEnabled(False)
            self._btn_copy_png.setEnabled(False)
            if self._saved_combo.count() == 0:
                self._status_lbl.setText("Brak zapisanych turniejów — utwórz nowy powyżej.")
            else:
                self._status_lbl.setText("Wybierz zapisany turniej i kliknij „📂 Wczytaj” albo utwórz nowy powyżej.")
            return

        by_round: dict[int, list[TournamentMatch]] = {}
        for m in rec.matches:
            by_round.setdefault(m.round_index, []).append(m)
        max_r = max(by_round)

        for r in sorted(by_round):
            col = QVBoxLayout()
            col.setSpacing(10)
            if r == max_r:
                r_name = "🏆 Finał"
            elif r == max_r - 1:
                r_name = "Półfinał"
            elif r == max_r - 2:
                r_name = "Ćwierćfinał"
            elif r == max_r - 3:
                r_name = "1/8 finału"
            else:
                r_name = f"Runda {r + 1}"
            hdr = QLabel(r_name)
            hdr.setStyleSheet("font-weight: 700; font-size: 12px;")
            hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
            col.addWidget(hdr)
            col.addStretch()
            for m in by_round[r]:
                for pid in (m.perfume_a_id, m.perfume_b_id):
                    lbl, tip = self._perfume_button_label(pid, pid is not None and m.winner_id == pid)
                    btn = QPushButton(lbl)
                    if tip:
                        btn.setToolTip(tip)
                    btn.setEnabled(m.perfume_a_id is not None and m.perfume_b_id is not None and pid is not None)
                    if pid is not None and m.winner_id == pid:
                        btn.setProperty("variant", "primary")
                    if pid is not None:
                        btn.clicked.connect(lambda _=False, ri=r, mii=m.match_index, wid=pid: self._on_pick_winner(ri, mii, wid))
                    col.addWidget(btn)
                if (
                    (self._on_compare_pair is not None and m.perfume_a_id in self._by_id and m.perfume_b_id in self._by_id)
                    or m.winner_id is not None
                ):
                    match_actions = QHBoxLayout()
                    match_actions.setSpacing(4)
                    match_actions.addStretch()
                    if self._on_compare_pair is not None and m.perfume_a_id in self._by_id and m.perfume_b_id in self._by_id:
                        pa, pb = self._by_id[m.perfume_a_id], self._by_id[m.perfume_b_id]
                        btn_cmp = QPushButton("⚖️ Porównaj parę")
                        btn_cmp.setProperty("variant", "chip")
                        btn_cmp.setStyleSheet("font-size: 10.5px; padding: 1px 6px;")
                        btn_cmp.clicked.connect(lambda _=False, a=pa, b=pb: self._on_compare_pair(a, b))  # type: ignore[misc]
                        match_actions.addWidget(btn_cmp)
                    if m.winner_id is not None:
                        btn_clr = QPushButton("↺ Cofnij")
                        btn_clr.setProperty("variant", "chip")
                        btn_clr.setToolTip("Przywróć ten mecz jako nierozstrzygnięty")
                        btn_clr.setStyleSheet("font-size: 10.5px; padding: 1px 6px;")
                        btn_clr.clicked.connect(lambda _=False, ri=r, mii=m.match_index: self._clear_single_match(ri, mii))
                        match_actions.addWidget(btn_clr)
                    match_actions.addStretch()
                    col.addLayout(match_actions)
                col.addSpacing(8)
            col.addStretch()
            wrap = QWidget()
            wrap.setLayout(col)
            self._bracket_layout.addWidget(wrap)

        champ = self._by_id.get(rec.champion_id) if rec.champion_id is not None else None
        self._btn_export_png.setEnabled(champ is not None)
        self._btn_copy_png.setEnabled(champ is not None)
        arena_badge = " [Arena BT: WŁ.]" if rec.feed_arena else " [Arena BT: WYŁ.]"
        self._status_lbl.setText(
            f"🏆 Zwycięzca turnieju „{rec.name}”: {champ.display_title}{arena_badge}"
            if champ is not None
            else f"Turniej „{rec.name}”{arena_badge} — kliknij zwycięzcę każdego meczu."
        )
        if hasattr(self, "_scroll"):
            self._scroll.horizontalScrollBar().setValue(prev_h)
            self._scroll.verticalScrollBar().setValue(prev_v)

    def _on_export_champion_png(self) -> None:
        if self._active is None or self._active.champion_id not in self._by_id:
            return
        safe_name = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "_" for ch in self._active.name.strip()).strip("_") or "turniej"
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz kartę mistrza PNG", f"mistrz_{safe_name}.png", "PNG (*.png)")
        if not path:
            return
        out_path = Path(path)
        if out_path.suffix.lower() != ".png":
            out_path = out_path.with_suffix(".png")
        img = render_champion_card(self._active.name, self._by_id[self._active.champion_id], palette=self._palette)
        if img.save(str(out_path), "PNG"):
            self._status_lbl.setText(f"✓ Zapisano kartę mistrza do {out_path.name}")
        else:
            self._status_lbl.setText(f"⚠ Nie udało się zapisać karty PNG do {out_path.name}")

    def _on_copy_champion_png(self) -> None:
        if self._active is None or self._active.champion_id not in self._by_id:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            img = render_champion_card(self._active.name, self._by_id[self._active.champion_id], palette=self._palette)
            cb.setImage(img)
            self._status_lbl.setText("✓ Skopiowano kartę mistrza PNG do schowka")
