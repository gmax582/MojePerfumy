"""Okna dialogowe pomocnicze dla Areny Testów (wybór perfuma do slotu oraz podgląd planu serii)."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume
from src.ranking_engine import HeadToHeadRecord, PerfumeRatingStats, RankingSessionItem
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format


class _IntSortItem(QTableWidgetItem):
    """Komórka tabeli sortowana numerycznie po wartości całkowitej."""

    def __init__(self, text: str, val: int) -> None:
        super().__init__(text)
        self._val = int(val)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _IntSortItem):
            return self._val < other._val
        return super().__lt__(other)


class _PickPerfumeDialog(QDialog):
    """Kompaktowy dialog ręcznego wyboru perfuma do pojedynczego slotu czwórki."""

    def __init__(
        self,
        candidates: list[Perfume],
        stats_by_id: dict[int, PerfumeRatingStats],
        *,
        exclude_ids: set[int] | None = None,
        flagged_excluded_ids: set[int] | None = None,
        extra_candidates: list[Perfume] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._exclude_ids = set(exclude_ids or ())
        self._flagged_excluded_ids = {int(x) for x in (flagged_excluded_ids or ())}
        self._base_candidates = [p for p in candidates if p.id is not None and int(p.id) not in self._exclude_ids]
        base_pids = {int(p.id) for p in self._base_candidates if p.id is not None}
        self._extra_candidates = [
            p for p in (extra_candidates or ())
            if p.id is not None and int(p.id) not in self._exclude_ids and int(p.id) not in base_pids
        ]
        self._candidates = list(self._base_candidates)
        self._stats_by_id = stats_by_id
        self.selected_perfume_id: int | None = None

        self.setWindowTitle("Wybierz zapach do slotu")
        self.resize(460, 480)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self._search = QLineEdit()
        self._search.setPlaceholderText("🔎 Filtruj po nazwie lub marce...")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._refill)
        root.addWidget(self._search)

        flt_row = QHBoxLayout()
        flt_row.setSpacing(8)
        self._chk_untested = QCheckBox("Tylko nieprzetestowane (0 testów)")
        self._chk_untested.toggled.connect(self._refill)
        flt_row.addWidget(self._chk_untested)
        self._chk_other_lists: QCheckBox | None = None
        if self._extra_candidates:
            self._chk_other_lists = QCheckBox("Inne listy")
            self._chk_other_lists.setToolTip("Uwzględnij też zapachy spoza bieżącego filtra puli")
            self._chk_other_lists.toggled.connect(self._refill)
            flt_row.addWidget(self._chk_other_lists)
        flt_row.addStretch()
        self._sort_combo = QComboBox()
        self._sort_combo.addItem("Sortuj: Domyślne", "default")
        self._sort_combo.addItem("Sortuj: Najmniej testów", "fewest_tests")
        self._sort_combo.addItem("Sortuj: Najwyższy wynik", "highest_score")
        self._sort_combo.currentIndexChanged.connect(self._refill)
        flt_row.addWidget(self._sort_combo)
        root.addLayout(flt_row)

        self._list = QListWidget()
        self._list.itemDoubleClicked.connect(self._on_accept)
        root.addWidget(self._list, 1)

        btns = QHBoxLayout()
        self._count_lbl = set_plain_text_format(QLabel(""))
        self._count_lbl.setProperty("muted", True)
        btns.addWidget(self._count_lbl)
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        self._btn_ok = QPushButton("Wybierz")
        self._btn_ok.setProperty("variant", "primary")
        self._btn_ok.setDefault(True)
        self._btn_ok.clicked.connect(self._on_accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_ok)
        root.addLayout(btns)

        self._refill()
        self._search.setFocus()

    def _refill(self) -> None:
        from src.collection_filter import matches_parsed_query  # noqa: PLC0415

        raw_q = self._search.text().strip()
        only_untested = self._chk_untested.isChecked()
        sort_mode = str(self._sort_combo.currentData() or "default")
        include_extra = bool(self._chk_other_lists is not None and self._chk_other_lists.isChecked())
        self._candidates = (
            [*self._base_candidates, *self._extra_candidates]
            if include_extra
            else list(self._base_candidates)
        )

        filtered: list[Perfume] = []
        for p in self._candidates:
            if p.id is None:
                continue
            hay = " ".join(
                [
                    p.display_title,
                    p.brand or "",
                    p.item_kind or "",
                    p.tier or "",
                    " ".join(a.name for a in p.accords),
                    " ".join(p.notes.all_notes()),
                    " ".join(p.user_tags),
                ]
            )
            if raw_q and not matches_parsed_query(hay, raw_q):
                continue
            st = self._stats_by_id.get(int(p.id))
            tests_cnt = st.sessions_count if st else 0
            if only_untested and tests_cnt > 0:
                continue
            filtered.append(p)

        if sort_mode == "fewest_tests":
            filtered.sort(
                key=lambda p: (
                    (self._stats_by_id.get(int(p.id)).sessions_count if (p.id is not None and self._stats_by_id.get(int(p.id))) else 0),
                    p.display_title.casefold(),
                )
            )
        elif sort_mode == "highest_score":
            filtered.sort(
                key=lambda p: (
                    -(
                        self._stats_by_id.get(int(p.id)).display_score
                        if (p.id is not None and self._stats_by_id.get(int(p.id)) and self._stats_by_id.get(int(p.id)).sessions_count > 0)
                        else -1.0
                    ),
                    p.display_title.casefold(),
                )
            )

        self._list.clear()
        for p in filtered:
            if p.id is None:
                continue
            st = self._stats_by_id.get(int(p.id))
            meta = f"{st.display_score} pkt · {st.sessions_count} test." if (st and st.sessions_count > 0) else "nowy"
            excl_mark = "  [wykluczony]" if int(p.id) in self._flagged_excluded_ids else ""
            item = QListWidgetItem(f"{p.display_title}  ({meta}){excl_mark}")
            item.setData(Qt.ItemDataRole.UserRole, int(p.id))
            self._list.addItem(item)
        if self._list.count() > 0:
            self._list.setCurrentRow(0)
        if hasattr(self, "_count_lbl"):
            self._count_lbl.setText(f"Znaleziono: {self._list.count()} / {len(self._candidates)}")
        if hasattr(self, "_btn_ok"):
            self._btn_ok.setEnabled(self._list.count() > 0)

    def _on_accept(self) -> None:
        cur = self._list.currentItem()
        if cur is None:
            return
        data = cur.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, int):
            self.selected_perfume_id = data
            self.accept()


class _SessionPlanDialog(QDialog):
    """Podgląd wygenerowanej serii kolejnych czwórek/par z wyborem liczby rund i podzbioru do zapisania."""

    def __init__(
        self,
        plan: list[list[RankingSessionItem]],
        perfumes_by_id: dict[int, Perfume],
        *,
        generate_cb=None,
        parent: QWidget | None = None,
    ) -> None:
        from PySide6.QtWidgets import QSpinBox  # noqa: PLC0415

        super().__init__(parent)
        self._plan = list(plan)
        self._perfumes_by_id = perfumes_by_id
        self._generate_cb = generate_cb
        self.save_as_active = False
        self.load_first_round = False
        self.selected_rounds: list[list[RankingSessionItem]] = list(plan)

        self.setWindowTitle(f"Plan serii testów ({len(self._plan)} rund)")
        self.resize(720, 480)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top_row = QHBoxLayout()
        self._hdr = QLabel(f"📅 Wygenerowany plan {len(self._plan)} optymalnych rund (bez powtarzania par)")
        self._hdr.setProperty("sectionTitle", True)
        top_row.addWidget(self._hdr, 1)
        if self._generate_cb is not None:
            top_row.addWidget(QLabel("Rund:"))
            self._count_spin = QSpinBox()
            self._count_spin.setRange(1, 20)
            self._count_spin.setValue(max(1, min(20, len(self._plan) or 5)))
            self._btn_regen = QPushButton("🔄 Przelicz")
            self._btn_regen.setAutoDefault(False)
            self._btn_regen.clicked.connect(self._regenerate_plan)
            top_row.addWidget(self._count_spin)
            top_row.addWidget(self._btn_regen)
        root.addLayout(top_row)

        self._tbl = QTableWidget(0, 2)
        self._tbl.setHorizontalHeaderLabels(["Runda (zaznacz do zapisu)", "Skład i strefy aplikacji"])
        self._tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tbl.verticalHeader().setVisible(False)
        self._tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self._tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._tbl.itemChanged.connect(lambda _it: self._sync_save_btn_label())
        self._tbl.itemDoubleClicked.connect(self._on_double_click_round)
        root.addWidget(self._tbl, 1)

        btns = QHBoxLayout()
        btn_all = QPushButton("Wszystkie")
        btn_all.setAutoDefault(False)
        btn_all.clicked.connect(lambda: self._set_all_rounds_checked(True))
        btn_none = QPushButton("Żadne")
        btn_none.setAutoDefault(False)
        btn_none.clicked.connect(lambda: self._set_all_rounds_checked(False))
        btn_up = QPushButton("↑")
        btn_up.setToolTip("Przesuń zaznaczoną rundę wyżej")
        btn_up.setAutoDefault(False)
        btn_up.clicked.connect(lambda: self._move_selected_round(-1))
        btn_dn = QPushButton("↓")
        btn_dn.setToolTip("Przesuń zaznaczoną rundę niżej")
        btn_dn.setAutoDefault(False)
        btn_dn.clicked.connect(lambda: self._move_selected_round(1))
        btn_del_r = QPushButton("✕ Usuń rundę")
        btn_del_r.setToolTip("Usuwa zaznaczoną rundę z planu")
        btn_del_r.setAutoDefault(False)
        btn_del_r.clicked.connect(self._remove_selected_round)
        self._btn_copy = QPushButton("📋 Kopiuj plan")
        self._btn_copy.setAutoDefault(False)
        self._btn_copy.clicked.connect(self._copy_plan)
        self._btn_load_first = QPushButton("▶ Wczytaj Rundę #1")
        self._btn_load_first.setAutoDefault(False)
        self._btn_load_first.clicked.connect(self._on_load_first)
        self._btn_load_and_save = QPushButton("▶ Start #1 + zapisz resztę")
        self._btn_load_and_save.setToolTip("Wczytuje pierwszą zaznaczoną rundę do stołu i zapisuje pozostałe jako testy w toku")
        self._btn_load_and_save.setAutoDefault(False)
        self._btn_load_and_save.clicked.connect(self._on_load_first_and_save_rest)
        btns.addWidget(btn_all)
        btns.addWidget(btn_none)
        btns.addWidget(btn_up)
        btns.addWidget(btn_dn)
        btns.addWidget(btn_del_r)
        btns.addWidget(self._btn_copy)
        btns.addWidget(self._btn_load_first)
        btns.addWidget(self._btn_load_and_save)
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.setAutoDefault(False)
        btn_close.clicked.connect(self.reject)
        self._btn_save = QPushButton("⏳ Zapisz zaznaczone jako testy w toku")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.setDefault(True)
        self._btn_save.clicked.connect(self._on_save_all)
        btns.addWidget(btn_close)
        btns.addWidget(self._btn_save)
        root.addLayout(btns)

        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(2000)
        self._copy_reset_timer.timeout.connect(lambda: self._btn_copy.setText("📋 Kopiuj plan"))
        self._populate_plan()

    def _populate_plan(self) -> None:
        self._tbl.blockSignals(True)
        try:
            self._tbl.setRowCount(len(self._plan))
            for row, items in enumerate(self._plan):
                r_it = QTableWidgetItem(f"Runda #{row + 1}")
                r_it.setFlags(r_it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                r_it.setCheckState(Qt.CheckState.Checked)
                r_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                parts = []
                for it in items:
                    p = self._perfumes_by_id.get(it.perfume_id)
                    title = p.display_title if p else f"ID {it.perfume_id}"
                    parts.append(f"{it.spot_label}: {title}")
                self._tbl.setItem(row, 0, r_it)
                self._tbl.setItem(row, 1, QTableWidgetItem("  |  ".join(parts)))
                self._tbl.setRowHeight(row, 34)
        finally:
            self._tbl.blockSignals(False)
        self.setWindowTitle(f"Plan serii testów ({len(self._plan)} rund)")
        self._hdr.setText(f"📅 Wygenerowany plan {len(self._plan)} optymalnych rund (bez powtarzania par)")
        self._btn_copy.setEnabled(bool(self._plan))
        self._btn_load_first.setEnabled(bool(self._plan))
        self._sync_save_btn_label()

    def _set_all_rounds_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._tbl.blockSignals(True)
        for row in range(self._tbl.rowCount()):
            it = self._tbl.item(row, 0)
            if it is not None:
                it.setCheckState(state)
        self._tbl.blockSignals(False)
        self._sync_save_btn_label()

    def _move_selected_round(self, delta: int) -> None:
        row = self._tbl.currentRow()
        target = row + int(delta)
        if not (0 <= row < len(self._plan)) or not (0 <= target < len(self._plan)):
            return
        self._plan[row], self._plan[target] = self._plan[target], self._plan[row]
        self._populate_plan()
        self._tbl.setCurrentCell(target, 1)

    def _remove_selected_round(self) -> None:
        row = self._tbl.currentRow()
        if not (0 <= row < len(self._plan)) or len(self._plan) <= 1:
            return
        self._plan.pop(row)
        self._populate_plan()
        self._tbl.setCurrentCell(min(row, len(self._plan) - 1), 1)

    def _selected_plan_indices(self) -> list[int]:
        out: list[int] = []
        for row in range(len(self._plan)):
            it = self._tbl.item(row, 0)
            if it is None or it.checkState() == Qt.CheckState.Checked:
                out.append(row)
        return out

    def _selected_plan_rounds(self) -> list[list[RankingSessionItem]]:
        return [self._plan[row] for row in self._selected_plan_indices()]

    def _sync_save_btn_label(self) -> None:
        idxs = self._selected_plan_indices()
        cnt = len(idxs)
        self._btn_save.setEnabled(cnt > 0)
        self._btn_save.setText(f"⏳ Zapisz zaznaczone jako testy w toku ({cnt})")
        self._btn_copy.setEnabled(cnt > 0)
        self._btn_load_first.setEnabled(cnt > 0)
        self._btn_load_first.setText(f"▶ Wczytaj Rundę #{idxs[0] + 1}" if cnt > 0 else "▶ Wczytaj Rundę")
        if hasattr(self, "_btn_load_and_save"):
            self._btn_load_and_save.setEnabled(cnt >= 2)

    def _regenerate_plan(self) -> None:
        if self._generate_cb is None:
            return
        new_plan = list(self._generate_cb(int(self._count_spin.value())))
        if new_plan:
            self._plan = new_plan
            self._populate_plan()

    def _copy_plan(self) -> None:
        chosen = self._selected_plan_rounds()
        if not chosen:
            return
        lines = []
        for idx, items in enumerate(chosen, start=1):
            parts = []
            for it in items:
                p = self._perfumes_by_id.get(it.perfume_id)
                parts.append(f"{it.spot_label}: {p.display_title if p else it.perfume_id}")
            lines.append(f"Runda #{idx}: " + " | ".join(parts))
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(lines))
            self._btn_copy.setText("✓ Skopiowano")
            self._copy_reset_timer.start()

    def _on_double_click_round(self, item: QTableWidgetItem) -> None:
        if item.column() == 0:
            return
        row = item.row()
        if 0 <= row < len(self._plan):
            self.selected_rounds = [self._plan[row]]
            self.load_first_round = True
            self.save_as_active = False
            self.accept()

    def _on_load_first(self) -> None:
        chosen = self._selected_plan_rounds()
        if not chosen:
            return
        self.selected_rounds = [chosen[0]]
        self.load_first_round = True
        self.save_as_active = False
        self.accept()

    def _on_load_first_and_save_rest(self) -> None:
        chosen = self._selected_plan_rounds()
        if not chosen:
            return
        self.selected_rounds = chosen
        self.load_first_round = True
        self.save_as_active = True
        self.accept()

    def _on_save_all(self) -> None:
        chosen = self._selected_plan_rounds()
        if not chosen:
            return
        self.selected_rounds = chosen
        self.load_first_round = False
        self.save_as_active = True
        self.accept()

    def done(self, result: int) -> None:
        if self._copy_reset_timer.isActive():
            self._copy_reset_timer.stop()
        super().done(result)


class HeadToHeadDialog(QDialog):
    """Okno bilansu bezpośrednich pojedynków (W / P / R) dla wybranego zapachu w Arenie."""

    def __init__(
        self,
        title: str,
        records: list[HeadToHeadRecord],
        perfumes_by_id: dict[int, Perfume],
        *,
        target_id: int | None = None,
        initial_opponent_id: int | None = None,
        sessions: list[object] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.rematch_opponent_id: int | None = None
        self._records = list(records)
        self._target_id = target_id
        self._sessions = list(sessions or [])
        self._tbl: QTableWidget | None = None
        self._duels_tbl: QTableWidget | None = None
        self.setWindowTitle(f"🔍 Bilans pojedynków (H2H) — {title}")
        self.resize(620, 520)
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 14, 16, 14)
        vl.setSpacing(10)

        hdr = set_plain_text_format(QLabel(f"🔍 Bezpośrednie pojedynki: {title}"))
        hdr.setProperty("sectionTitle", True)
        vl.addWidget(hdr)

        self._h2h_title = title
        self._h2h_perfumes_by_id = perfumes_by_id
        tot_w = sum(r.wins for r in records)
        tot_l = sum(r.losses for r in records)
        tot_t = sum(r.ties for r in records)
        if records:
            sum_lbl = set_plain_text_format(
                QLabel(f"Łącznie: {tot_w} W – {tot_l} P – {tot_t} R (bilans {tot_w - tot_l:+d} · {len(records)} rywali)")
            )
            sum_lbl.setProperty("muted", True)
            vl.addWidget(sum_lbl)

        if not records:
            empty = QLabel("Ten zapach nie ma jeszcze żadnych zakończonych pojedynków w Arenie Testów.")
            empty.setProperty("muted", True)
            vl.addWidget(empty, 1)
        else:
            self._h2h_search = QLineEdit()
            self._h2h_search.setPlaceholderText("🔎 Filtruj rywali...")
            self._h2h_search.setClearButtonEnabled(True)
            self._h2h_search.textChanged.connect(self._apply_h2h_filter)
            vl.addWidget(self._h2h_search)
            tbl = QTableWidget(len(records), 5)
            self._tbl = tbl
            tbl.setHorizontalHeaderLabels(["Rywal", "Wygrane", "Porażki", "Remisy", "Bilans"])
            tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            tbl.verticalHeader().setVisible(False)
            th = tbl.horizontalHeader()
            th.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for c in (1, 2, 3, 4):
                th.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
            tbl.setSortingEnabled(False)
            for row, r in enumerate(records):
                opp = perfumes_by_id.get(r.opponent_id)
                opp_name = opp.display_title if opp else f"ID {r.opponent_id}"
                name_it = QTableWidgetItem(opp_name)
                name_it.setData(Qt.ItemDataRole.UserRole, int(r.opponent_id))
                tbl.setItem(row, 0, name_it)
                for col_i, txt, raw_v in (
                    (1, str(r.wins), r.wins),
                    (2, str(r.losses), r.losses),
                    (3, str(r.ties), r.ties),
                    (4, f"{r.net:+d}", r.net),
                ):
                    it = _IntSortItem(txt, raw_v)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if col_i == 4:
                        if r.net > 0:
                            it.setForeground(QColor(palette.success))
                        elif r.net < 0:
                            it.setForeground(QColor(palette.danger))
                    tbl.setItem(row, col_i, it)
            tbl.setSortingEnabled(True)
            tbl.itemDoubleClicked.connect(lambda _it: self._on_rematch())
            tbl.itemSelectionChanged.connect(self._sync_rematch_btn)
            vl.addWidget(tbl, 1)
            if self._target_id is not None and self._sessions:
                duels_lbl = QLabel("Wspólne pojedynki wybranej pary:")
                duels_lbl.setProperty("muted", True)
                vl.addWidget(duels_lbl)
                self._duels_tbl = QTableWidget(0, 5)
                self._duels_tbl.setHorizontalHeaderLabels(["Data", "Tryb", "Miejsca", "Strefy", "Notatka"])
                self._duels_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
                self._duels_tbl.verticalHeader().setVisible(False)
                dh = self._duels_tbl.horizontalHeader()
                dh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
                self._duels_tbl.setMaximumHeight(160)
                vl.addWidget(self._duels_tbl)

        row_b = QHBoxLayout()
        self._btn_rematch = QPushButton("⚔️ Rewanż w Arenie")
        self._btn_rematch.setAutoDefault(False)
        self._btn_rematch.setToolTip("Ustawia bezpośredni pojedynek 1-na-1 z zaznaczonym rywalem w Arenie Testów")
        self._btn_rematch.setEnabled(False)
        self._btn_rematch.clicked.connect(self._on_rematch)
        self._btn_copy_h2h = QPushButton("📋 Kopiuj bilans")
        self._btn_copy_h2h.setAutoDefault(False)
        self._btn_copy_h2h.clicked.connect(self._on_copy_h2h)
        if not records:
            self._btn_rematch.hide()
            self._btn_copy_h2h.hide()
        row_b.addWidget(self._btn_rematch)
        row_b.addWidget(self._btn_copy_h2h)
        row_b.addStretch()
        btn_ok = QPushButton("Zamknij")
        btn_ok.setProperty("variant", "primary")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self.accept)
        row_b.addWidget(btn_ok)
        vl.addLayout(row_b)

        if self._tbl is not None and self._tbl.rowCount() > 0:
            target_row = 0
            if initial_opponent_id is not None:
                for r in range(self._tbl.rowCount()):
                    it = self._tbl.item(r, 0)
                    if it is not None and it.data(Qt.ItemDataRole.UserRole) == initial_opponent_id:
                        target_row = r
                        break
            self._tbl.selectRow(target_row)
            self._sync_rematch_btn()

    def _apply_h2h_filter(self) -> None:
        if self._tbl is None or not hasattr(self, "_h2h_search"):
            return
        q = self._h2h_search.text().strip().casefold()
        for r in range(self._tbl.rowCount()):
            it = self._tbl.item(r, 0)
            txt = it.text().casefold() if it is not None else ""
            self._tbl.setRowHidden(r, bool(q and q not in txt))
        self._sync_rematch_btn()

    def _selected_opponent_id(self) -> int | None:
        if self._tbl is None:
            return None
        row = self._tbl.currentRow()
        if row < 0 or self._tbl.isRowHidden(row):
            return None
        it = self._tbl.item(row, 0)
        if it is None:
            return None
        val = it.data(Qt.ItemDataRole.UserRole)
        return int(val) if isinstance(val, int) else None

    def _sync_rematch_btn(self) -> None:
        opp_id = self._selected_opponent_id()
        self._btn_rematch.setEnabled(opp_id is not None)
        if self._duels_tbl is None or self._target_id is None:
            return
        if opp_id is None:
            self._duels_tbl.setRowCount(0)
            return
        duels: list[tuple[str, str, str, str, str]] = []
        for s in self._sessions:
            if getattr(s, "status", "") != "completed":
                continue
            items = getattr(s, "items", []) or []
            a_it = next((x for x in items if x.perfume_id == self._target_id), None)
            b_it = next((x for x in items if x.perfume_id == opp_id), None)
            if a_it is None or b_it is None:
                continue
            dt = str(getattr(s, "completed_at", "") or getattr(s, "created_at", "") or "")[:10]
            mode_s = "1v1" if len(items) == 2 else f"grupa ({len(items)})"
            pa = f"#{a_it.rank_place}" if a_it.rank_place else "—"
            pb = f"#{b_it.rank_place}" if b_it.rank_place else "—"
            spots = f"{a_it.spot_label or '—'} / {b_it.spot_label or '—'}"
            note = str(getattr(s, "notes", "") or "")
            duels.append((dt, mode_s, f"{pa} vs {pb}", spots, note))
        self._duels_tbl.setRowCount(len(duels))
        for r, row_vals in enumerate(duels):
            for c, txt in enumerate(row_vals):
                self._duels_tbl.setItem(r, c, QTableWidgetItem(txt))

    def _on_copy_h2h(self) -> None:
        if not self._records:
            return
        tot_w = sum(r.wins for r in self._records)
        tot_l = sum(r.losses for r in self._records)
        tot_t = sum(r.ties for r in self._records)
        lines = [f"Bilans H2H — {self._h2h_title} ({tot_w}W–{tot_l}P–{tot_t}R, netto {tot_w - tot_l:+d}):"]
        for r in self._records:
            opp = self._h2h_perfumes_by_id.get(r.opponent_id)
            opp_name = opp.display_title if opp else f"ID {r.opponent_id}"
            lines.append(f"- vs {opp_name}: {r.wins}W / {r.losses}P / {r.ties}R ({r.net:+d})")
        copy_text_with_button_feedback(
            self._btn_copy_h2h,
            "\n".join(lines),
            feedback_text="✓ Skopiowano",
            reset_text="📋 Kopiuj bilans",
        )

    def _on_rematch(self) -> None:
        opp_id = self._selected_opponent_id()
        if opp_id is not None:
            self.rematch_opponent_id = opp_id
            self.accept()
