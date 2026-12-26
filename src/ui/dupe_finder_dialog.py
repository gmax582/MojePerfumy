"""Dialog Wyszukiwarki Tańszych Zamienników i Klonów (Dupe & Alternative Finder)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.dupe_finder import DupeCandidate, best_per_100ml, find_alternatives
from src.models import LIST_TYPE_LABELS, Perfume
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format


class _NumericSortItem(QTableWidgetItem):
    """Komórka tabeli sortowana liczbowo."""

    def __init__(self, text: str, sort_val: float | None = None) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericSortItem):
            if self._sort_val is None:
                return False
            if other._sort_val is None:
                return True
            return self._sort_val < other._sort_val
        return super().__lt__(other)


class DupeFinderDialog(QDialog):
    """Znajduje najbliższe DNA i tańsze alternatywy w Kolekcji, Liście Życzeń i Sklepach."""

    def __init__(
        self,
        all_perfumes: Sequence[Perfume],
        *,
        initial_target_id: int | None = None,
        on_compare_pair: Callable[[Perfume, Perfume], None] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        on_add_wishlist: Callable[[Perfume], None] | None = None,
        on_add_to_cart: Callable[[int], None] | None = None,
        on_send_to_arena: Callable[[list[int]], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🔍 Wyszukiwarka Tańszych Zamienników i Klonów")
        self.resize(920, 600)
        self._all = list(all_perfumes)
        self._on_compare = on_compare_pair
        self._on_jump = on_jump_perfume
        self._on_add_wishlist = on_add_wishlist
        self._on_add_to_cart = on_add_to_cart
        self._on_send_to_arena = on_send_to_arena
        self._added_wl_keys: set[int] = set()
        self._hits: list[DupeCandidate] = []
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self._refill_target_combo)
        self._build_ui(initial_target_id)
        self._recompute()

    def _build_ui(self, initial_target_id: int | None) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🔍 Tańsze zamienniki i alternatywy DNA")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        top = QHBoxLayout()
        self._target_search = QLineEdit()
        self._target_search.setPlaceholderText("Filtruj cel...")
        self._target_search.setClearButtonEnabled(True)
        self._target_search.setMaximumWidth(210)
        self._target_search.textChanged.connect(lambda _t: self._search_timer.start())
        self._target_combo = QComboBox()
        self._target_combo.currentIndexChanged.connect(self._recompute)
        top.addWidget(self._target_search)
        top.addWidget(self._target_combo, 1)
        root.addLayout(top)

        self._refill_target_combo(preferred_id=initial_target_id, trigger_recompute=False)

        flt = QHBoxLayout()
        flt.addWidget(QLabel("Lista:"))
        self._list_filter = QComboBox()
        self._list_filter.addItem("Wszystkie", "all")
        self._list_filter.addItem("Kolekcja", "owned")
        self._list_filter.addItem("Lista życzeń", "wishlist")
        self._list_filter.addItem("Sklepy", "shop")
        self._list_filter.currentIndexChanged.connect(self._recompute)
        flt.addWidget(self._list_filter)

        flt.addWidget(QLabel("Min. podob.:"))
        self._min_sim_spin = QSpinBox()
        self._min_sim_spin.setRange(0, 95)
        self._min_sim_spin.setValue(25)
        self._min_sim_spin.setSuffix("%")
        self._min_sim_spin.valueChanged.connect(self._recompute)
        flt.addWidget(self._min_sim_spin)

        flt.addWidget(QLabel("Limit:"))
        self._limit_spin = QSpinBox()
        self._limit_spin.setRange(5, 100)
        self._limit_spin.setValue(20)
        self._limit_spin.valueChanged.connect(self._recompute)
        flt.addWidget(self._limit_spin)

        flt.addWidget(QLabel("Sortuj:"))
        self._sort_combo = QComboBox()
        self._sort_combo.addItem("Podobieństwo", "sim")
        self._sort_combo.addItem("Oszczędność %", "savings")
        self._sort_combo.addItem("Najniższe zł/100ml", "price")
        self._sort_combo.currentIndexChanged.connect(self._recompute)
        flt.addWidget(self._sort_combo)

        self._chk_cheaper = QCheckBox("Tylko tańsze (zł/100ml)")
        self._chk_cheaper.toggled.connect(self._recompute)
        flt.addWidget(self._chk_cheaper)
        flt.addStretch()
        root.addLayout(flt)

        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        root.addWidget(self._status_lbl)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["Alternatywa", "Lista", "Podobieństwo", "Oszczędność / Cena", "Powody"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self._table.cellDoubleClicked.connect(self._on_row_double_clicked)
        self._table.itemSelectionChanged.connect(self._sync_action_buttons)
        root.addWidget(self._table, 1)

        btns = QHBoxLayout()
        self._btn_cmp = QPushButton("⚖️ Porównaj 1:1")
        self._btn_cmp.clicked.connect(self._on_compare_clicked)
        self._btn_jump = QPushButton("👁 Pokaż")
        self._btn_jump.clicked.connect(self._on_jump_clicked)
        self._btn_set_target = QPushButton("🎯 Ustaw jako cel")
        self._btn_set_target.setToolTip("Szuka zamienników dla zaznaczonej alternatywy")
        self._btn_set_target.clicked.connect(self._on_set_selected_as_target)
        self._btn_wl = QPushButton("☆ Na Listę Życzeń")
        self._btn_wl.clicked.connect(self._on_add_wishlist_clicked)
        self._btn_cart = QPushButton("🛒 Do Koszyka")
        self._btn_cart.setEnabled(False)
        self._btn_cart.clicked.connect(self._on_add_cart_clicked)
        self._btn_arena = QPushButton("⚔️ Pojedynek 1:1")
        self._btn_arena.setToolTip("Wyślij cel i zaznaczony zamiennik prosto do Areny Testów (gdy oba są w Kolekcji/Życzeniach)")
        self._btn_arena.setEnabled(False)
        self._btn_arena.clicked.connect(self._on_send_arena_clicked)
        self._btn_copy = QPushButton("📋 Kopiuj wyniki")
        self._btn_copy.clicked.connect(self._on_copy_results)
        btns.addWidget(self._btn_cmp)
        btns.addWidget(self._btn_jump)
        btns.addWidget(self._btn_set_target)
        btns.addWidget(self._btn_wl)
        btns.addWidget(self._btn_cart)
        btns.addWidget(self._btn_arena)
        btns.addWidget(self._btn_copy)
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _refill_target_combo(
        self,
        _text: str = "",
        *,
        preferred_id: int | None = None,
        trigger_recompute: bool = True,
    ) -> None:
        cur_idx = self._target_combo.currentData()
        keep_id = preferred_id
        if keep_id is None and isinstance(cur_idx, int) and 0 <= cur_idx < len(self._all):
            keep_id = self._all[cur_idx].id
        q = self._target_search.text().strip().casefold()
        self._target_combo.blockSignals(True)
        self._target_combo.clear()
        select_pos = 0
        for idx, p in enumerate(self._all):
            lbl = f"{p.display_title} ({LIST_TYPE_LABELS.get(p.list_type, p.list_type)})"
            if q and q not in lbl.casefold() and q not in (p.brand or "").casefold():
                continue
            if keep_id is not None and p.id == keep_id:
                select_pos = self._target_combo.count()
            self._target_combo.addItem(lbl, idx)
        if self._target_combo.count() > 0:
            self._target_combo.setCurrentIndex(select_pos)
        self._target_combo.blockSignals(False)
        if trigger_recompute and preferred_id is None:
            self._recompute()

    def _current_target(self) -> Perfume | None:
        idx = self._target_combo.currentData()
        return self._all[idx] if isinstance(idx, int) and 0 <= idx < len(self._all) else None

    def _recompute(self) -> None:
        tgt = self._current_target()
        if tgt is None:
            self._table.setRowCount(0)
            self._hits = []
            self._status_lbl.setText("Brak pasujących perfum docelowych.")
            self._sync_action_buttons()
            return
        lf = str(self._list_filter.currentData() or "all")
        pool = self._all if lf == "all" else [p for p in self._all if p.list_type == lf]
        limit_val = int(self._limit_spin.value())
        sort_mode = str(self._sort_combo.currentData() or "sim")
        hits = find_alternatives(
            tgt,
            pool,
            min_similarity_pct=int(self._min_sim_spin.value()),
            only_cheaper=self._chk_cheaper.isChecked(),
            limit=max(len(pool), limit_val) if sort_mode != "sim" else limit_val,
        )
        if sort_mode == "savings":
            hits.sort(key=lambda c: (c.savings_pct is None, -(c.savings_pct or 0.0), -c.similarity_pct))
        elif sort_mode == "price":
            hits.sort(key=lambda c: (c.candidate_per_100ml is None, c.candidate_per_100ml or float("inf"), -c.similarity_pct))
        else:
            hits.sort(key=lambda c: (not c.explicit_similar_hit, -c.similarity_pct, -(c.savings_pct or -999.0)))
        hits = hits[:limit_val]

        self._hits = hits
        tgt_p100 = best_per_100ml(tgt)
        ref_txt = f" (cena ref.: {tgt_p100:.0f} zł/100ml)" if tgt_p100 is not None else " (brak ceny ref.)"
        note = ""
        if self._chk_cheaper.isChecked() and not hits:
            note = " — upewnij się, że cel ma wpisaną cenę zł/100ml"
        self._status_lbl.setText(f"Znaleziono {len(hits)} podobnych zapachów dla „{tgt.display_title}”{ref_txt}{note}.")
        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(hits))
        for r, h in enumerate(hits):
            it_n = QTableWidgetItem(h.perfume.display_title)
            it_n.setData(Qt.ItemDataRole.UserRole, r)
            self._table.setItem(r, 0, it_n)
            self._table.setItem(r, 1, QTableWidgetItem(LIST_TYPE_LABELS.get(h.perfume.list_type, h.perfume.list_type)))
            self._table.setItem(r, 2, _NumericSortItem(f"{h.similarity_pct}%", float(h.similarity_pct)))
            if h.savings_pct is not None and h.candidate_per_100ml is not None:
                sav_txt = f"{h.savings_pct:+.0f}% ({h.candidate_per_100ml:.0f} zł/100ml)"
                sav_sort: float | None = float(h.savings_pct)
            elif h.candidate_per_100ml is not None:
                sav_txt = f"— ({h.candidate_per_100ml:.0f} zł/100ml)"
                sav_sort = -9999.0 - float(h.candidate_per_100ml)
            else:
                sav_txt = "—"
                sav_sort = None
            self._table.setItem(r, 3, _NumericSortItem(sav_txt, sav_sort))
            self._table.setItem(r, 4, QTableWidgetItem(" · ".join(h.reasons)))
        self._table.setSortingEnabled(True)
        self._sync_action_buttons()

    def _hit_for_row(self, row: int) -> DupeCandidate | None:
        if row < 0:
            return None
        it = self._table.item(row, 0)
        idx = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        return self._hits[idx] if isinstance(idx, int) and 0 <= idx < len(self._hits) else None

    def _selected_hit(self) -> DupeCandidate | None:
        return self._hit_for_row(self._table.currentRow())

    def _sync_action_buttons(self) -> None:
        hit = self._selected_hit()
        self._btn_cmp.setEnabled(self._on_compare is not None and hit is not None)
        self._btn_jump.setEnabled(self._on_jump is not None and hit is not None and hit.perfume.id is not None)
        if hasattr(self, "_btn_set_target"):
            self._btn_set_target.setEnabled(hit is not None)
        if hasattr(self, "_btn_copy"):
            self._btn_copy.setEnabled(bool(self._hits))
        already_wl = hit is not None and (hit.perfume.list_type == "wishlist" or id(hit.perfume) in self._added_wl_keys)
        self._btn_wl.setText("✓ Na Liście Życzeń" if already_wl else "☆ Na Listę Życzeń")
        self._btn_wl.setEnabled(self._on_add_wishlist is not None and hit is not None and not already_wl)
        if hasattr(self, "_btn_cart"):
            self._btn_cart.setEnabled(
                self._on_add_to_cart is not None
                and hit is not None
                and hit.perfume.id is not None
                and hit.perfume.list_type in ("wishlist", "shop")
            )
        if hasattr(self, "_btn_arena"):
            tgt = self._current_target()
            can_arena = (
                self._on_send_to_arena is not None
                and tgt is not None
                and hit is not None
                and tgt.id is not None
                and hit.perfume.id is not None
                and tgt.id != hit.perfume.id
                and tgt.list_type in ("owned", "wishlist")
                and hit.perfume.list_type in ("owned", "wishlist")
            )
            self._btn_arena.setEnabled(can_arena)

    def _on_set_selected_as_target(self) -> None:
        hit = self._selected_hit()
        if hit is None:
            return
        try:
            all_idx = self._all.index(hit.perfume)
        except ValueError:
            return
        if self._target_search.text().strip():
            self._target_search.blockSignals(True)
            self._target_search.clear()
            self._target_search.blockSignals(False)
            self._refill_target_combo(preferred_id=hit.perfume.id)
        cb_idx = self._target_combo.findData(all_idx)
        if cb_idx >= 0:
            if cb_idx == self._target_combo.currentIndex():
                self._recompute()
            else:
                self._target_combo.setCurrentIndex(cb_idx)

    def _on_copy_results(self) -> None:
        tgt = self._current_target()
        if tgt is None or not self._hits:
            return
        lines = [f"Zamienniki dla: {tgt.display_title}"]
        for r in range(self._table.rowCount()):
            h = self._hit_for_row(r)
            if h is None:
                continue
            pr = f"{h.candidate_per_100ml:.0f} zł/100ml" if h.candidate_per_100ml is not None else "brak ceny"
            sav = f", {h.savings_pct:+.0f}%" if h.savings_pct is not None else ""
            lines.append(f"- {h.perfume.display_title} ({h.similarity_pct}%, {pr}{sav})")
        copy_text_with_button_feedback(
            self._btn_copy,
            "\n".join(lines),
            feedback_text="✓ Skopiowano",
            reset_text="📋 Kopiuj wyniki",
        )

    def _on_compare_clicked(self) -> None:
        tgt = self._current_target()
        hit = self._selected_hit()
        if tgt is None or hit is None or self._on_compare is None:
            return
        self._on_compare(hit.perfume, tgt)

    def _on_jump_clicked(self) -> None:
        hit = self._selected_hit()
        if hit is not None and self._on_jump is not None and hit.perfume.id is not None:
            self._on_jump(int(hit.perfume.id))
            self.accept()

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        hit = self._hit_for_row(row)
        if hit is not None and self._on_jump is not None and hit.perfume.id is not None:
            self._on_jump(int(hit.perfume.id))
            self.accept()

    def _on_add_cart_clicked(self) -> None:
        hit = self._selected_hit()
        if hit is not None and hit.perfume.id is not None and self._on_add_to_cart is not None:
            self._on_add_to_cart(int(hit.perfume.id))
            self.accept()

    def _on_send_arena_clicked(self) -> None:
        tgt = self._current_target()
        hit = self._selected_hit()
        if (
            tgt is not None
            and hit is not None
            and tgt.id is not None
            and hit.perfume.id is not None
            and self._on_send_to_arena is not None
        ):
            self._on_send_to_arena([int(tgt.id), int(hit.perfume.id)])
            self.accept()

    def _on_add_wishlist_clicked(self) -> None:
        hit = self._selected_hit()
        if (
            hit is not None
            and self._on_add_wishlist is not None
            and hit.perfume.list_type != "wishlist"
            and id(hit.perfume) not in self._added_wl_keys
        ):
            self._on_add_wishlist(hit.perfume)
            self._added_wl_keys.add(id(hit.perfume))
            self._sync_action_buttons()

    def done(self, result: int) -> None:
        if hasattr(self, "_search_timer") and self._search_timer.isActive():
            self._search_timer.stop()
        super().done(result)
