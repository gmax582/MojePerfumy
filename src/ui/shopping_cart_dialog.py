"""Dialog „🛒 Planer zakupów i koszyk budżetowy” dla ofert ze Sklepów i Listy Życzeń."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume
from src.shopping_cart import CartLine, CartSummary, auto_fill_cart_for_budget, build_cart_summary, format_order_text
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format


class ShoppingCartDialog(QDialog):
    """Budżetowy koszyk zakupowy z auto-dobieraniem pod limit PLN, alertami i eksportem zamówienia."""

    def __init__(
        self,
        candidates: Sequence[Perfume],
        *,
        initial_selected_ids: set[int] | None = None,
        initial_budget_pln: float = 250.0,
        initial_priority: str = "value",
        owned_perfumes: Sequence[Perfume] = (),
        all_shop_perfumes: Sequence[Perfume] = (),
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🛒 Planer zakupów i koszyk budżetowy")
        self.resize(880, 600)
        self._candidates = list(candidates)
        self._owned = list(owned_perfumes)
        self._all_shop = list(all_shop_perfumes)
        self._palette = palette
        self._selected_ids: set[int] = set(initial_selected_ids or ())
        self._initial_budget = max(0.0, float(initial_budget_pln))
        self._initial_priority = initial_priority
        self.purchased_perfumes: list[Perfume] = []
        self._updating_table = False
        self._visible_candidates: list[Perfume] = list(self._candidates)
        # Prekomputuj CartLine (ceny + alerty podobieństwa i tańszego sklepu) raz przy otwarciu okna
        pre_summary = build_cart_summary(
            self._candidates,
            owned_perfumes=self._owned,
            all_shop_perfumes=self._all_shop,
        )
        self._line_by_obj: dict[int, CartLine] = {id(ln.perfume): ln for ln in pre_summary.lines}
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._populate_table)
        self._build_ui()
        self._populate_table()
        self._recompute_summary()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🛒 Planer zakupów i koszyk budżetowy")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        ctrl_card = QFrame()
        ctrl_card.setProperty("card", "subtle")
        cl = QHBoxLayout(ctrl_card)
        cl.setContentsMargins(12, 8, 12, 8)
        cl.setSpacing(8)

        cl.addWidget(QLabel("Budżet:"))
        self._budget_spin = QDoubleSpinBox()
        self._budget_spin.setRange(0.0, 50000.0)
        self._budget_spin.setSingleStep(50.0)
        self._budget_spin.setDecimals(0)
        self._budget_spin.setSuffix(" zł")
        self._budget_spin.setValue(self._initial_budget)
        self._budget_spin.valueChanged.connect(self._recompute_summary)
        cl.addWidget(self._budget_spin)

        self._prio_combo = QComboBox()
        self._prio_combo.addItem("Priorytet: najlepsza cena/100ml", "value")
        self._prio_combo.addItem("Priorytet: najwyższy Tier / ocena", "tier")
        self._prio_combo.addItem("Priorytet: kolejność na liście", "rank")
        p_idx = self._prio_combo.findData(self._initial_priority)
        if p_idx >= 0:
            self._prio_combo.setCurrentIndex(p_idx)
        cl.addWidget(self._prio_combo)

        btn_auto = QPushButton("✨ Dobierz pod budżet")
        btn_auto.setProperty("variant", "primary")
        btn_auto.clicked.connect(self._on_auto_fill)
        cl.addWidget(btn_auto)

        btn_clear = QPushButton("Wyczyść zaznaczenie")
        btn_clear.clicked.connect(self._on_clear_selection)
        cl.addWidget(btn_clear)
        cl.addStretch()
        root.addWidget(ctrl_card)

        # Filtr źródła (Sklep / Lista Życzeń) + szybkie wyszukiwanie
        flt_row = QHBoxLayout()
        flt_row.setSpacing(8)
        self._source_combo = QComboBox()
        self._source_combo.addItem("Źródło: Wszystkie (Sklepy + Życzenia)", "")
        self._source_combo.addItem("✨ Tylko Lista Życzeń", "__wishlist__")
        shop_names = sorted({p.shop_name for p in self._candidates if p.list_type == "shop" and p.shop_name})
        for sname in shop_names:
            self._source_combo.addItem(f"🏪 Sklep: {sname}", f"shop:{sname}")
        self._source_combo.currentIndexChanged.connect(self._populate_table)

        self._search_edit = QLineEdit()
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setPlaceholderText("🔎 Szukaj w ofertach po nazwie lub sklepie...")
        self._search_edit.textChanged.connect(lambda _t: self._search_timer.start())
        flt_row.addWidget(self._source_combo)
        flt_row.addWidget(self._search_edit, 1)
        root.addLayout(flt_row)

        self._table = QTableWidget(0, 6)
        self._table.setHorizontalHeaderLabels(["✓", "Perfum", "Sklep / Lista", "Pojemność", "Cena", "Alerty"])
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self._table.verticalHeader().setVisible(False)
        self._table.itemChanged.connect(self._on_item_changed)
        root.addWidget(self._table, 1)

        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setWordWrap(True)
        self._summary_lbl.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent;")
        root.addWidget(self._summary_lbl)

        btn_row = QHBoxLayout()
        self._btn_copy = QPushButton("📋 Kopiuj zamówienie")
        self._btn_copy.clicked.connect(self._on_copy_order)

        self._btn_buy = QPushButton("✓ Przenieś kupione do Kolekcji")
        self._btn_buy.setProperty("variant", "primary")
        self._btn_buy.clicked.connect(self._on_mark_purchased)

        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.reject)

        btn_row.addWidget(self._btn_copy)
        btn_row.addWidget(self._btn_buy)
        btn_row.addStretch()
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _filtered_candidates(self) -> list[Perfume]:
        src = str(self._source_combo.currentData() or "") if hasattr(self, "_source_combo") else ""
        q = self._search_edit.text().strip().casefold() if hasattr(self, "_search_edit") else ""
        out: list[Perfume] = []
        for p in self._candidates:
            if src == "__wishlist__" and p.list_type != "wishlist":
                continue
            if src.startswith("shop:") and (p.list_type != "shop" or p.shop_name != src[5:]):
                continue
            if q and q not in p.display_title.casefold() and q not in (p.shop_name or "").casefold():
                continue
            out.append(p)
        return out

    def _populate_table(self) -> None:
        self._updating_table = True
        try:
            self._visible_candidates = self._filtered_candidates()
            self._table.setRowCount(len(self._visible_candidates))
            for row, p in enumerate(self._visible_candidates):
                line = self._line_by_obj.get(id(p))
                if line is None:
                    line = CartLine(perfume=p, price_pln=None, volume_ml=None, per_100ml=None)
                pid = int(p.id) if p.id is not None else -row - 1
                chk = QTableWidgetItem("")
                chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                chk.setCheckState(Qt.CheckState.Checked if pid in self._selected_ids else Qt.CheckState.Unchecked)
                chk.setData(Qt.ItemDataRole.UserRole, pid)

                title_it = QTableWidgetItem(p.display_title)
                title_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                src_lbl = p.shop_name if p.list_type == "shop" else "Lista Życzeń"
                src_it = QTableWidgetItem(src_lbl)
                src_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                vol_it = QTableWidgetItem(p.volume or "—")
                vol_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                pr_txt = f"{line.price_pln:.2f} zł" if line.price_pln is not None else (p.price or "brak ceny")
                pr_it = QTableWidgetItem(pr_txt)
                pr_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                alerts = [x for x in (line.cheaper_shop_hint, line.similar_owned_hint) if x]
                al_it = QTableWidgetItem(" · ".join(alerts) if alerts else "—")
                al_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)

                for col, it in enumerate((chk, title_it, src_it, vol_it, pr_it, al_it)):
                    self._table.setItem(row, col, it)
        finally:
            self._updating_table = False

    def selected_ids(self) -> list[int]:
        return sorted(pid for pid in self._selected_ids if pid > 0)

    def current_budget(self) -> float:
        return float(self._budget_spin.value())

    def current_priority(self) -> str:
        return str(self._prio_combo.currentData() or "value")

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table or item.column() != 0:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(pid, int):
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._selected_ids.add(pid)
        else:
            self._selected_ids.discard(pid)
        self._recompute_summary()

    def _selected_perfumes(self) -> list[Perfume]:
        out: list[Perfume] = []
        for idx, p in enumerate(self._candidates):
            pid = int(p.id) if p.id is not None else -idx - 1
            if pid in self._selected_ids:
                out.append(p)
        return out

    def _recompute_summary(self) -> None:
        budget = float(self._budget_spin.value())
        sel = self._selected_perfumes()
        sel_lines: list[CartLine] = []
        total_pln = 0.0
        total_ml = 0.0
        paired_pln = 0.0
        paired_ml = 0.0
        priced_count = 0
        unpriced_count = 0
        for p in sel:
            ln = self._line_by_obj.get(id(p)) or CartLine(perfume=p, price_pln=None, volume_ml=None, per_100ml=None)
            sel_lines.append(ln)
            if ln.price_pln is not None:
                total_pln += ln.price_pln
                priced_count += 1
            else:
                unpriced_count += 1
            if ln.volume_ml is not None and ln.volume_ml > 0:
                total_ml += ln.volume_ml
            if ln.price_pln is not None and ln.volume_ml is not None and ln.volume_ml > 0:
                paired_pln += ln.price_pln
                paired_ml += ln.volume_ml
        avg_per_100 = round((paired_pln / paired_ml) * 100.0, 2) if (paired_pln > 0 and paired_ml > 0) else None
        b_opt = budget if budget > 0 else None
        over_budget = max(0.0, round(total_pln - b_opt, 2)) if b_opt is not None else 0.0
        summary = CartSummary(
            lines=sel_lines,
            total_pln=round(total_pln, 2),
            total_ml=round(total_ml, 1),
            priced_count=priced_count,
            unpriced_count=unpriced_count,
            avg_per_100ml=avg_per_100,
            budget_pln=b_opt,
            over_budget_pln=over_budget,
        )
        self._last_summary = summary
        ml_part = f" · {summary.total_ml:g} ml" if summary.total_ml > 0 else ""
        avg_part = f" · śr. {summary.avg_per_100ml:.0f} zł/100ml" if summary.avg_per_100ml else ""
        if summary.over_budget_pln > 0:
            budget_part = f"  ⚠ Przekroczono budżet o {summary.over_budget_pln:.2f} zł!"
            color = self._palette.danger
        elif budget > 0 and summary.lines:
            rem = max(0.0, budget - summary.total_pln)
            budget_part = f"  (zostaje {rem:.2f} zł z budżetu)"
            color = self._palette.success
        else:
            budget_part = ""
            color = self._palette.text
        self._summary_lbl.setText(
            f"Koszyk: {len(summary.lines)} poz. · Suma: {summary.total_pln:.2f} zł{ml_part}{avg_part}{budget_part}"
        )
        self._summary_lbl.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {color}; background: transparent;")
        self._btn_copy.setEnabled(bool(summary.lines))
        self._btn_buy.setEnabled(bool(summary.lines))

    def _on_auto_fill(self) -> None:
        budget = float(self._budget_spin.value())
        prio = str(self._prio_combo.currentData() or "value")
        chosen = auto_fill_cart_for_budget(self._visible_candidates, budget, priority=prio)
        chosen_set = {id(p) for p in chosen}
        self._selected_ids.clear()
        self._updating_table = True
        try:
            for row, p in enumerate(self._visible_candidates):
                pid = int(p.id) if p.id is not None else -row - 1
                is_in = id(p) in chosen_set
                if is_in:
                    self._selected_ids.add(pid)
                if cell := self._table.item(row, 0):
                    cell.setCheckState(Qt.CheckState.Checked if is_in else Qt.CheckState.Unchecked)
        finally:
            self._updating_table = False
        self._recompute_summary()

    def _on_clear_selection(self) -> None:
        self._selected_ids.clear()
        self._updating_table = True
        try:
            for row in range(self._table.rowCount()):
                if cell := self._table.item(row, 0):
                    cell.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self._updating_table = False
        self._recompute_summary()

    def _on_copy_order(self) -> None:
        txt = format_order_text(self._last_summary)
        copy_text_with_button_feedback(
            self._btn_copy,
            txt,
            feedback_text="✓ Skopiowano zamówienie",
            reset_text="📋 Kopiuj zamówienie",
        )

    def _on_mark_purchased(self) -> None:
        self.purchased_perfumes = self._selected_perfumes()
        if self.purchased_perfumes:
            self.accept()
