"""Dialog „🛒 Planer zakupów i koszyk budżetowy” dla ofert ze Sklepów i Listy Życzeń."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume, Shop
from src.order_optimizer import _shipping_for
from src.shopping_cart import CartLine, CartSummary, auto_fill_cart_for_budget, build_cart_summary, format_order_text
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format, show_plain_message


class ShoppingCartDialog(QDialog):
    """Budżetowy koszyk zakupowy z auto-dobieraniem pod limit PLN, alertami i eksportem zamówienia."""

    def __init__(
        self,
        candidates: Sequence[Perfume],
        *,
        initial_selected_ids: set[int] | None = None,
        initial_budget_pln: float = 250.0,
        initial_priority: str = "value",
        initial_extra_cost_pln: float = 0.0,
        initial_book_ledger: bool = False,
        initial_ledger_status: str = "completed",
        owned_perfumes: Sequence[Perfume] = (),
        all_shop_perfumes: Sequence[Perfume] = (),
        shops: Sequence[Shop] = (),
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🛒 Planer zakupów i koszyk budżetowy")
        self.resize(880, 620)
        self._candidates = list(candidates)
        self._owned = list(owned_perfumes)
        self._all_shop = list(all_shop_perfumes)
        self._shops_by_id = {int(s.id): s for s in shops if s.id is not None}
        self._palette = palette
        self._selected_ids: set[int] = set(initial_selected_ids or ())
        self._initial_budget = max(0.0, float(initial_budget_pln))
        self._initial_priority = initial_priority
        self._initial_extra_cost = max(0.0, float(initial_extra_cost_pln))
        self._initial_book_ledger = bool(initial_book_ledger)
        self._initial_ledger_status = initial_ledger_status if initial_ledger_status in ("completed", "ordered") else "completed"
        self._sort_col: int = -1
        self._sort_desc: bool = False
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

        cl.addWidget(QLabel("Wysyłka / szkło:"))
        self._extra_cost_spin = QDoubleSpinBox()
        self._extra_cost_spin.setRange(0.0, 2000.0)
        self._extra_cost_spin.setSingleStep(5.0)
        self._extra_cost_spin.setDecimals(2)
        self._extra_cost_spin.setSuffix(" zł")
        self._extra_cost_spin.setValue(self._initial_extra_cost)
        self._extra_cost_spin.setToolTip("Dodatkowy koszt wysyłki lub atomizerów uwzględniany w sumie i budżecie")
        self._extra_cost_spin.valueChanged.connect(self._recompute_summary)
        cl.addWidget(self._extra_cost_spin)

        if self._shops_by_id:
            btn_calc_ship = QPushButton("🚚 Wylicz wysyłkę")
            btn_calc_ship.setToolTip("Wylicza łączny koszt wysyłki ze sklepów dla zaznaczonych pozycji (z progami darmowej dostawy)")
            btn_calc_ship.clicked.connect(self._on_auto_calc_shipping)
            cl.addWidget(btn_calc_ship)

        btn_auto = QPushButton("✨ Dobierz pod budżet")
        btn_auto.setProperty("variant", "primary")
        btn_auto.clicked.connect(self._on_auto_fill)
        cl.addWidget(btn_auto)

        btn_clear = QPushButton("Wyczyść zaznaczenie")
        btn_clear.setToolTip("Odznacza wszystkie pozycje w koszyku (także ukryte filtrem)")
        btn_clear.clicked.connect(self._on_clear_selection)
        cl.addWidget(btn_clear)
        self._btn_clear_visible = QPushButton("Odznacz widoczne")
        self._btn_clear_visible.setToolTip("Odznacza tylko obecnie widoczne wiersze, zostawiając ukryte zaznaczenia")
        self._btn_clear_visible.clicked.connect(self._on_clear_visible_selection)
        self._btn_clear_visible.hide()
        cl.addWidget(self._btn_clear_visible)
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

        self._table = QTableWidget(0, 9)
        self._table.setHorizontalHeaderLabels(["✓", "Perfum", "Sklep / Lista", "Forma", "Pojemność", "Cena", "zł/100ml", "Tier / Ocena", "Alerty"])
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        hh.setSectionsClickable(True)
        hh.sectionClicked.connect(self._on_header_clicked)
        self._table.verticalHeader().setVisible(False)
        self._table.itemChanged.connect(self._on_item_changed)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_row_context_menu)
        root.addWidget(self._table, 1)

        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setWordWrap(True)
        self._summary_lbl.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent;")
        root.addWidget(self._summary_lbl)

        ledger_row = QHBoxLayout()
        ledger_row.setSpacing(8)
        self._chk_book_ledger = QCheckBox("Zaksięguj zakupy w Księdze Transakcji")
        self._chk_book_ledger.setChecked(self._initial_book_ledger)
        self._chk_book_ledger.setToolTip(
            "Automatycznie tworzy wpisy zakupu (buy) oraz opcjonalny wpis wysyłki/szkła (shipping) w Księdze Transakcji"
        )
        self._ledger_status_combo = QComboBox()
        self._ledger_status_combo.addItem("✓ Zakończona", "completed")
        self._ledger_status_combo.addItem("🚚 W drodze", "ordered")
        ls_idx = self._ledger_status_combo.findData(self._initial_ledger_status)
        if ls_idx >= 0:
            self._ledger_status_combo.setCurrentIndex(ls_idx)
        self._ledger_status_combo.setEnabled(self._initial_book_ledger)
        self._chk_book_ledger.toggled.connect(self._ledger_status_combo.setEnabled)
        ledger_row.addWidget(self._chk_book_ledger)
        ledger_row.addWidget(QLabel("Status:"))
        ledger_row.addWidget(self._ledger_status_combo)
        ledger_row.addStretch()
        root.addLayout(ledger_row)

        btn_row = QHBoxLayout()
        self._btn_copy = QPushButton("📋 Kopiuj zamówienie")
        self._btn_copy.clicked.connect(self._on_copy_order)

        self._btn_optimize_cart = QPushButton("🧮 Optymalizuj koszyk...")
        self._btn_optimize_cart.setToolTip("Otwiera Optymalizator Multi-Shop dla aktualnie zaznaczonych pozycji w koszyku")
        self._btn_optimize_cart.clicked.connect(self._on_optimize_cart)

        self._btn_buy = QPushButton("✓ Przenieś kupione do Kolekcji")
        self._btn_buy.setProperty("variant", "primary")
        self._btn_buy.clicked.connect(lambda: self._on_mark_purchased(confirm=True))

        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.reject)

        btn_row.addWidget(self._btn_copy)
        btn_row.addWidget(self._btn_optimize_cart)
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

    def _key_for(self, p: Perfume, fallback_idx: int) -> int:
        if p.id is not None:
            return int(p.id)
        kmap = getattr(self, "_synthetic_keys", None)
        if kmap is None:
            kmap = {id(cand): -i - 1 for i, cand in enumerate(self._candidates) if cand.id is None}
            self._synthetic_keys = kmap
        return kmap.get(id(p), -fallback_idx - 1)

    def _on_header_clicked(self, col: int) -> None:
        if col == 0:
            return
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = col
            self._sort_desc = False
        hh = self._table.horizontalHeader()
        hh.setSortIndicatorShown(True)
        hh.setSortIndicator(col, Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder)
        self._populate_table()

    def _sort_visible(self, items: list[Perfume]) -> list[Perfume]:
        col = self._sort_col
        if col <= 0:
            return items

        def sort_value(p: Perfume):
            ln = self._line_by_obj.get(id(p))
            if col == 1:
                return p.display_title.casefold()
            if col == 2:
                return (p.shop_name if p.list_type == "shop" else "Lista Życzeń").casefold()
            if col == 3:
                return (p.item_kind or "").casefold() or None
            if col == 4:
                return ln.volume_ml if ln else None
            if col == 5:
                return ln.price_pln if ln else None
            if col == 6:
                return ln.per_100ml if ln else None
            if col == 7:
                tier_ord = {"S": 5, "A": 4, "B": 3, "C": 2, "D": 1}.get((p.tier or "").upper(), 0)
                if tier_ord or p.user_rating > 0:
                    return (tier_ord, float(p.user_rating or 0.0))
                return None
            alerts = [x for x in ((ln.cheaper_shop_hint if ln else ""), (ln.similar_owned_hint if ln else "")) if x]
            return " · ".join(alerts).casefold() if alerts else None

        non_empty = [p for p in items if sort_value(p) is not None]
        empty = [p for p in items if sort_value(p) is None]
        non_empty.sort(key=sort_value, reverse=self._sort_desc)
        return non_empty + empty

    def _populate_table(self) -> None:
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            self._visible_candidates = self._sort_visible(self._filtered_candidates())
            self._table.setRowCount(len(self._visible_candidates))
            for row, p in enumerate(self._visible_candidates):
                line = self._line_by_obj.get(id(p))
                if line is None:
                    line = CartLine(perfume=p, price_pln=None, volume_ml=None, per_100ml=None)
                pid = self._key_for(p, row)
                chk = QTableWidgetItem("")
                chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                chk.setCheckState(Qt.CheckState.Checked if pid in self._selected_ids else Qt.CheckState.Unchecked)
                chk.setData(Qt.ItemDataRole.UserRole, pid)

                title_it = QTableWidgetItem(p.display_title)
                title_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                src_lbl = p.shop_name if p.list_type == "shop" else "Lista Życzeń"
                src_it = QTableWidgetItem(src_lbl)
                src_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                kind_it = QTableWidgetItem(p.item_kind or "—")
                kind_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if line.price_source == "perfumehub" and line.volume_ml is not None and line.volume_ml > 0:
                    vol_txt = f"{line.volume_ml:g} ml (PH)"
                else:
                    vol_txt = p.volume or "—"
                vol_it = QTableWidgetItem(vol_txt)
                vol_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if line.price_pln is not None:
                    suffix = " (PH)" if line.price_source == "perfumehub" else ""
                    pr_txt = f"{line.price_pln:.2f} zł{suffix}"
                else:
                    pr_txt = p.price or "brak ceny"
                pr_it = QTableWidgetItem(pr_txt)
                pr_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if line.price_source == "perfumehub":
                    pr_it.setToolTip("Cena szacowana na podstawie PerfumeHub.pl (brak własnej ceny oferty)")
                rate_txt = f"{line.per_100ml:.0f} zł" if line.per_100ml is not None else "—"
                rate_it = QTableWidgetItem(rate_txt)
                rate_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                tr_bits = [x for x in (f"Tier {p.tier}" if p.tier else "", f"♥ {p.user_rating:.1f}" if p.user_rating > 0 else "") if x]
                tr_it = QTableWidgetItem(" · ".join(tr_bits) if tr_bits else "—")
                tr_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                alerts = [x for x in (line.cheaper_shop_hint, line.similar_owned_hint) if x]
                al_it = QTableWidgetItem(" · ".join(alerts) if alerts else "—")
                al_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)

                for col, it in enumerate((chk, title_it, src_it, kind_it, vol_it, pr_it, rate_it, tr_it, al_it)):
                    self._table.setItem(row, col, it)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)
        if hasattr(self, "_summary_lbl"):
            self._recompute_summary()

    def selected_ids(self) -> list[int]:
        return sorted(pid for pid in self._selected_ids if pid > 0)

    def current_budget(self) -> float:
        return float(self._budget_spin.value())

    def current_priority(self) -> str:
        return str(self._prio_combo.currentData() or "value")

    def current_extra_cost(self) -> float:
        return round(float(self._extra_cost_spin.value()), 2)

    def should_book_ledger(self) -> bool:
        return bool(self._chk_book_ledger.isChecked())

    def ledger_status(self) -> str:
        val = str(self._ledger_status_combo.currentData() or "completed")
        return val if val in ("completed", "ordered") else "completed"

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
            pid = self._key_for(p, idx)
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
        extra_cost = round(float(self._extra_cost_spin.value()), 2) if hasattr(self, "_extra_cost_spin") else 0.0
        grand_total = round(total_pln + extra_cost, 2)
        avg_per_100 = round((paired_pln / paired_ml) * 100.0, 2) if (paired_pln > 0 and paired_ml > 0) else None
        b_opt = budget if budget > 0 else None
        over_budget = max(0.0, round(grand_total - b_opt, 2)) if b_opt is not None else 0.0
        summary = CartSummary(
            lines=sel_lines,
            total_pln=grand_total,
            total_ml=round(total_ml, 1),
            priced_count=priced_count,
            unpriced_count=unpriced_count,
            avg_per_100ml=avg_per_100,
            budget_pln=b_opt,
            over_budget_pln=over_budget,
            extra_cost_pln=extra_cost,
        )
        self._last_summary = summary
        ml_part = f" · {summary.total_ml:g} ml" if summary.total_ml > 0 else ""
        avg_part = f" · śr. {summary.avg_per_100ml:.0f} zł/100ml" if summary.avg_per_100ml else ""
        extra_part = f" (w tym wysyłka/szkło {summary.extra_cost_pln:.2f} zł)" if summary.extra_cost_pln > 0 else ""
        unpriced_part = f" · ⚠ bez ceny: {summary.unpriced_count}" if summary.unpriced_count > 0 else ""
        if summary.over_budget_pln > 0:
            budget_part = f"  ⚠ Przekroczono budżet o {summary.over_budget_pln:.2f} zł!"
            color = self._palette.danger
        elif budget > 0 and summary.lines:
            rem = max(0.0, budget - summary.total_pln)
            if summary.unpriced_count > 0:
                budget_part = f"  (zostaje ~{rem:.2f} zł — nie obejmuje pozycji bez ceny)"
                color = self._palette.warning
            else:
                budget_part = f"  (zostaje {rem:.2f} zł z budżetu)"
                color = self._palette.success
        else:
            budget_part = ""
            color = self._palette.warning if summary.unpriced_count > 0 else self._palette.text
        visible_keys = {self._key_for(p, row) for row, p in enumerate(self._visible_candidates)}
        hidden_checked = len(self._selected_ids - visible_keys)
        if hasattr(self, "_btn_clear_visible"):
            self._btn_clear_visible.setVisible(hidden_checked > 0)
        hidden_part = f" (w tym ukryte filtrem: {hidden_checked})" if hidden_checked > 0 else ""
        self._summary_lbl.setText(
            f"Koszyk: {len(summary.lines)} poz.{hidden_part}{unpriced_part} · Suma: {summary.total_pln:.2f} zł{extra_part}{ml_part}{avg_part}{budget_part}"
        )
        self._summary_lbl.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {color}; background: transparent;")
        self._btn_copy.setEnabled(bool(summary.lines))
        self._btn_buy.setEnabled(bool(summary.lines))

    def done(self, result: int) -> None:
        if hasattr(self, "_search_timer"):
            self._search_timer.stop()
        super().done(result)

    def _on_auto_calc_shipping(self) -> None:
        if not self._shops_by_id:
            return
        sub_by_shop: dict[int, float] = {}
        for p in self._selected_perfumes():
            if p.list_type != "shop" or p.shop_id is None or int(p.shop_id) not in self._shops_by_id:
                continue
            ln = self._line_by_obj.get(id(p))
            if ln is not None and ln.price_pln is not None and ln.price_pln > 0:
                sid = int(p.shop_id)
                sub_by_shop[sid] = sub_by_shop.get(sid, 0.0) + float(ln.price_pln)
        total_ship = round(sum(_shipping_for(self._shops_by_id[sid], sub) for sid, sub in sub_by_shop.items()), 2)
        self._extra_cost_spin.setValue(total_ship)

    def _on_auto_fill(self) -> None:
        budget = float(self._budget_spin.value())
        prio = str(self._prio_combo.currentData() or "value")
        visible_keys = {self._key_for(p, row) for row, p in enumerate(self._visible_candidates)}
        # Odejmij koszt zaznaczonych pozycji spoza bieżącego filtra, żeby auto-dobór nie przekroczył budżetu
        hidden_spent = 0.0
        if self._selected_ids - visible_keys:
            from src.shopping_cart import _resolve_offer_pricing  # noqa: PLC0415

            for row, p in enumerate(self._candidates):
                key = self._key_for(p, row)
                if key in self._selected_ids and key not in visible_keys:
                    pr, _v, _p100 = _resolve_offer_pricing(p)
                    if pr is not None:
                        hidden_spent += pr
        extra_cost = round(float(self._extra_cost_spin.value()), 2) if hasattr(self, "_extra_cost_spin") else 0.0
        remaining_budget = max(0.0, budget - hidden_spent - extra_cost)
        chosen = auto_fill_cart_for_budget(self._visible_candidates, remaining_budget, priority=prio)
        chosen_set = {id(p) for p in chosen}
        self._selected_ids.difference_update(visible_keys)
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            for row, p in enumerate(self._visible_candidates):
                pid = self._key_for(p, row)
                is_in = id(p) in chosen_set
                if is_in:
                    self._selected_ids.add(pid)
                if cell := self._table.item(row, 0):
                    cell.setCheckState(Qt.CheckState.Checked if is_in else Qt.CheckState.Unchecked)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)
        self._recompute_summary()

    def _on_clear_selection(self) -> None:
        self._selected_ids.clear()
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            for row in range(self._table.rowCount()):
                if cell := self._table.item(row, 0):
                    cell.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)
        self._recompute_summary()

    def _on_clear_visible_selection(self) -> None:
        visible_keys = {self._key_for(p, row) for row, p in enumerate(self._visible_candidates)}
        self._selected_ids.difference_update(visible_keys)
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            for row in range(self._table.rowCount()):
                if cell := self._table.item(row, 0):
                    cell.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)
        self._recompute_summary()

    def _on_optimize_cart(self) -> None:
        from src.ui.order_optimizer_dialog import OrderOptimizerDialog  # noqa: PLC0415

        selected = self._selected_perfumes()
        if not selected:
            selected = list(self._candidates)
        shop_offers = list(self._all_shop) if self._all_shop else [p for p in self._candidates if p.list_type == "shop"]
        pending_ids: list[set[int]] = []
        dlg = OrderOptimizerDialog(
            selected,
            list(self._shops_by_id.values()),
            shop_offers,
            on_send_to_cart=lambda ids: pending_ids.append(set(ids)),
            parent=self,
        )
        dlg.exec()
        if pending_ids:
            self._apply_optimizer_selection(
                pending_ids[0],
                replace=bool(getattr(dlg, "replace_cart", True)),
                shipping_pln=float(getattr(dlg, "selected_plan_shipping_pln", 0.0)),
            )

    def _apply_optimizer_selection(
        self,
        ids: set[int],
        *,
        replace: bool = True,
        shipping_pln: float | None = None,
    ) -> None:
        if not ids:
            return
        if replace:
            self._selected_ids = set(ids)
        else:
            self._selected_ids = set(self._selected_ids) | set(ids)
        if shipping_pln is not None and hasattr(self, "_extra_cost_spin"):
            self._extra_cost_spin.setValue(max(0.0, float(shipping_pln)))
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            for row, p in enumerate(self._visible_candidates):
                key = self._key_for(p, row)
                if cell := self._table.item(row, 0):
                    cell.setCheckState(Qt.CheckState.Checked if key in self._selected_ids else Qt.CheckState.Unchecked)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)
        self._recompute_summary()

    def _find_cheaper_shop_offer(self, perfume: Perfume) -> Perfume | None:
        from src.shopping_cart import _resolve_offer_pricing  # noqa: PLC0415
        from src.text_utils import normalize_key  # noqa: PLC0415

        _p, _v, cur_p100 = _resolve_offer_pricing(perfume)
        target_key = normalize_key(perfume.display_title)
        if not target_key:
            return None
        best: tuple[float, Perfume] | None = None
        for cand in self._candidates:
            if cand is perfume or cand.list_type != "shop":
                continue
            if normalize_key(cand.display_title) != target_key:
                continue
            _cp, _cv, cp100 = _resolve_offer_pricing(cand)
            if cp100 is None:
                continue
            if (cur_p100 is None or cp100 < cur_p100 - 0.5) and (best is None or cp100 < best[0]):
                best = (cp100, cand)
        return best[1] if best is not None else None

    def _find_similar_owned(self, perfume: Perfume) -> Perfume | None:
        if not self._owned:
            return None
        from src.profile_compare import compute_pairwise_similarity  # noqa: PLC0415

        best = max(self._owned, key=lambda op: compute_pairwise_similarity(perfume, op)[0])
        score = compute_pairwise_similarity(perfume, best)[0]
        return best if score >= 35.0 else None

    def _show_row_context_menu(self, pos) -> None:
        from PySide6.QtWidgets import QMenu  # noqa: PLC0415

        row = self._table.rowAt(pos.y())
        if not (0 <= row < len(self._visible_candidates)):
            return
        perf = self._visible_candidates[row]
        cheaper = self._find_cheaper_shop_offer(perf)
        sim_owned = self._find_similar_owned(perf)
        menu = QMenu(self._table)
        act_swap = None
        if cheaper is not None and cheaper.id is not None:
            act_swap = menu.addAction(f"🔄 Podmień na tańszą ofertę ({cheaper.shop_name or 'Sklep'})")
        act_cmp = None
        if sim_owned is not None:
            act_cmp = menu.addAction(f"⚖️ Porównaj z podobnym w Kolekcji ({sim_owned.display_title})")
        if menu.isEmpty():
            return
        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen == act_swap and cheaper is not None and cheaper.id is not None:
            old_key = self._key_for(perf, row)
            self._selected_ids.discard(old_key)
            self._selected_ids.add(int(cheaper.id))
            self._populate_table()
        elif chosen == act_cmp and sim_owned is not None:
            from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415

            ComparePerfumesDialog([perf, sim_owned], palette=self._palette, parent=self).exec()

    def _on_copy_order(self) -> None:
        txt = format_order_text(self._last_summary)
        copy_text_with_button_feedback(
            self._btn_copy,
            txt,
            feedback_text="✓ Skopiowano zamówienie",
            reset_text="📋 Kopiuj zamówienie",
        )

    def _on_mark_purchased(self, *, confirm: bool = False) -> None:
        selected = self._selected_perfumes()
        if not selected:
            return
        if confirm:
            from_wl = sum(1 for p in selected if p.list_type == "wishlist")
            from_shop = sum(1 for p in selected if p.list_type == "shop")
            unpriced = sum(
                1
                for p in selected
                if (ln := self._line_by_obj.get(id(p))) is None or ln.price_pln is None
            )
            details = [
                f"Wybrano {len(selected)} pozycji na łączną kwotę {self._last_summary.total_pln:.2f} zł.",
                f"• Z Listy Życzeń (przeniesienie): {from_wl}",
                f"• Ze Sklepów (kopia do Kolekcji): {from_shop}",
            ]
            if self.should_book_ledger() and unpriced > 0:
                details.append(f"• Uwaga: {unpriced} poz. bez ceny zostanie pominiętych w Księdze.")
            reply = show_plain_message(
                self,
                "Potwierdź zakup z koszyka",
                "\n".join(details),
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self.purchased_perfumes = selected
        self.accept()
