"""Dialog „🛒 Planer zakupów i koszyk budżetowy” dla ofert ze Sklepów i Listy Życzeń."""

from __future__ import annotations

from collections.abc import Callable, Sequence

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

from src.collection_filter import normalize_search_text, parse_search_query
from src.models import Perfume, Shop
from src.order_optimizer import _shipping_for
from src.shopping_cart import CartLine, CartSummary, auto_fill_cart_for_budget, build_cart_summary, format_order_text
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import copy_text_with_button_feedback, escape_qt_mnemonic, set_plain_text_format, show_plain_message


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
        initial_allow_ph_fallback: bool = True,
        initial_qty_map: dict[int, int] | None = None,
        initial_price_overrides: dict[int, float] | None = None,
        avg_longevity_hours: dict[int, float] | None = None,
        owned_perfumes: Sequence[Perfume] = (),
        all_shop_perfumes: Sequence[Perfume] = (),
        shops: Sequence[Shop] = (),
        on_jump_perfume: Callable[[int], None] | None = None,
        on_send_to_arena: Callable[[list[int]], None] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🛒 Planer zakupów i koszyk budżetowy")
        self.resize(920, 640)
        self._candidates = list(candidates)
        self._owned = list(owned_perfumes)
        self._all_shop = list(all_shop_perfumes)
        self._avg_longevity_hours = dict(avg_longevity_hours or {})
        self._shops_by_id = {int(s.id): s for s in shops if s.id is not None}
        self._on_jump_perfume = on_jump_perfume
        self._on_send_to_arena = on_send_to_arena
        self._palette = palette
        self._selected_ids: set[int] = set(initial_selected_ids or ())
        self._qty_map: dict[int, int] = {
            int(k): max(1, min(20, int(v)))
            for k, v in (initial_qty_map or {}).items()
            if isinstance(k, (int, str)) and str(k).lstrip("-").isdigit()
        }
        self._price_overrides: dict[int, float] = {
            int(k): round(float(v), 2)
            for k, v in (initial_price_overrides or {}).items()
            if isinstance(k, (int, str)) and str(k).lstrip("-").isdigit() and float(v) > 0
        }
        self._prev_selection_snapshot: dict[str, object] | None = None
        self._selection_undo_stack: list[dict[str, object]] = []
        self._initial_allow_ph_fallback = bool(initial_allow_ph_fallback)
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
        self._line_by_obj: dict[int, CartLine] = {}
        self._rebuild_cart_lines(allow_ph_fallback=self._initial_allow_ph_fallback)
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
            self._btn_calc_ship = QPushButton("🚚 Wylicz wysyłkę")
            self._btn_calc_ship.setToolTip("Wylicza łączny koszt wysyłki ze sklepów dla zaznaczonych pozycji (z progami darmowej dostawy)")
            self._btn_calc_ship.clicked.connect(self._on_auto_calc_shipping)
            cl.addWidget(self._btn_calc_ship)

        btn_auto = QPushButton("✨ Dobierz pod budżet")
        btn_auto.setProperty("variant", "primary")
        btn_auto.clicked.connect(self._on_auto_fill)
        self._btn_auto_fill = btn_auto
        cl.addWidget(btn_auto)

        btn_clear = QPushButton("Wyczyść zaznaczenie")
        btn_clear.setToolTip("Odznacza wszystkie pozycje w koszyku (także ukryte filtrem)")
        btn_clear.clicked.connect(self._on_clear_selection)
        cl.addWidget(btn_clear)
        self._btn_select_visible = QPushButton("☑ Zaznacz widoczne")
        self._btn_select_visible.setToolTip("Zaznacza wszystkie obecnie widoczne wiersze (bez usuwania ukrytych zaznaczeń)")
        self._btn_select_visible.clicked.connect(self._on_select_visible)
        cl.addWidget(self._btn_select_visible)
        self._btn_clear_visible = QPushButton("Odznacz widoczne")
        self._btn_clear_visible.setToolTip("Odznacza tylko obecnie widoczne wiersze, zostawiając ukryte zaznaczenia")
        self._btn_clear_visible.clicked.connect(self._on_clear_visible_selection)
        self._btn_clear_visible.hide()
        cl.addWidget(self._btn_clear_visible)
        self._btn_undo_sel = QPushButton("↩ Cofnij")
        self._btn_undo_sel.setToolTip("Cofa ostatni auto-dobór lub wyczyszczenie zaznaczenia (Ctrl+Z)")
        self._btn_undo_sel.clicked.connect(self._on_undo_selection)
        self._btn_undo_sel.hide()
        cl.addWidget(self._btn_undo_sel)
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
        self._chk_ph_fallback = QCheckBox("Uwzględnij szac. ceny PH")
        self._chk_ph_fallback.setChecked(self._initial_allow_ph_fallback)
        self._chk_ph_fallback.setToolTip("Gdy oferta nie ma własnej ceny, używa szacunkowej ceny z PerfumeHub.pl")
        self._chk_ph_fallback.toggled.connect(self._on_ph_fallback_toggled)
        flt_row.addWidget(self._chk_ph_fallback)
        root.addLayout(flt_row)

        self._table = QTableWidget(0, 10)
        self._table.setHorizontalHeaderLabels(["✓", "Perfum", "Sklep / Lista", "Forma", "Pojemność", "Cena", "zł/100ml", "Tier / Ocena", "Alerty", "Szt."])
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
        hh.setSectionResizeMode(9, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionsClickable(True)
        hh.sectionClicked.connect(self._on_header_clicked)
        self._table.verticalHeader().setVisible(False)
        self._table.itemChanged.connect(self._on_item_changed)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_row_context_menu)
        self._table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        root.addWidget(self._table, 1)
        self._empty_lbl = set_plain_text_format(QLabel(""))
        self._empty_lbl.setProperty("muted", True)
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.hide()
        root.addWidget(self._empty_lbl)
        from PySide6.QtGui import QKeySequence, QShortcut  # noqa: PLC0415

        QShortcut(
            QKeySequence("Ctrl+Z"),
            self,
            activated=self._on_undo_selection_shortcut,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )

        self._ship_breakdown_lbl = set_plain_text_format(QLabel(""))
        self._ship_breakdown_lbl.setProperty("muted", True)
        self._ship_breakdown_lbl.setWordWrap(True)
        self._ship_breakdown_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._ship_breakdown_lbl.hide()
        root.addWidget(self._ship_breakdown_lbl)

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
        self._chk_defer_owned = QCheckBox("Przenieś do Kolekcji dopiero przy odbiorze paczki")
        self._chk_defer_owned.setToolTip(
            "Gdy status to „🚚 W drodze”, pozycje z Listy Życzeń zostają na niej do momentu kliknięcia „📬 Odbierz paczkę” w Księdze."
        )
        self._was_defer_ordered = self._initial_ledger_status == "ordered"
        self._chk_defer_owned.setChecked(self._was_defer_ordered)
        self._sync_defer_owned_state()
        self._chk_book_ledger.toggled.connect(lambda _c: self._sync_defer_owned_state())
        self._ledger_status_combo.currentIndexChanged.connect(lambda _i: self._sync_defer_owned_state())
        ledger_row.addWidget(self._chk_book_ledger)
        ledger_row.addWidget(QLabel("Status:"))
        ledger_row.addWidget(self._ledger_status_combo)
        ledger_row.addWidget(self._chk_defer_owned)
        ledger_row.addStretch()
        root.addLayout(ledger_row)

        btn_row = QHBoxLayout()
        self._btn_copy = QPushButton("📋 Kopiuj zamówienie")
        self._btn_copy.clicked.connect(self._on_copy_order)

        self._btn_optimize_cart = QPushButton("🧮 Optymalizuj koszyk...")
        self._btn_optimize_cart.setToolTip("Otwiera Optymalizator Multi-Shop dla aktualnie zaznaczonych pozycji w koszyku")
        self._btn_optimize_cart.clicked.connect(self._on_optimize_cart)

        self._btn_swap_cheaper = QPushButton("🔄 Podmień na tańsze sklepy (0)")
        self._btn_swap_cheaper.setToolTip("Podmienia zaznaczone pozycje na tańsze odpowiedniki z innych zapisanych sklepów (cofalne)")
        self._btn_swap_cheaper.setEnabled(False)
        self._btn_swap_cheaper.clicked.connect(self._on_swap_all_cheaper)

        self._btn_buy = QPushButton("✓ Przenieś kupione do Kolekcji")
        self._btn_buy.setProperty("variant", "primary")
        self._btn_buy.clicked.connect(lambda: self._on_mark_purchased(confirm=True))

        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.reject)

        btn_row.addWidget(self._btn_copy)
        btn_row.addWidget(self._btn_optimize_cart)
        btn_row.addWidget(self._btn_swap_cheaper)
        btn_row.addWidget(self._btn_buy)
        btn_row.addStretch()
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _filtered_candidates(self) -> list[Perfume]:
        src = str(self._source_combo.currentData() or "") if hasattr(self, "_source_combo") else ""
        raw_q = self._search_edit.text().strip() if hasattr(self, "_search_edit") else ""
        inc_t, exc_t = parse_search_query(raw_q) if raw_q else ([], [])
        out: list[Perfume] = []
        for p in self._candidates:
            if src == "__wishlist__" and p.list_type != "wishlist":
                continue
            if src.startswith("shop:") and (p.list_type != "shop" or p.shop_name != src[5:]):
                continue
            if inc_t or exc_t:
                hay = normalize_search_text(f"{p.display_title} {p.shop_name or ''} {p.item_kind or ''}")
                if any(t not in hay for t in inc_t) or any(t in hay for t in exc_t):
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
            pid = self._key_for(p, 0)
            ln = self._effective_line(p, pid)
            if col == 1:
                return p.display_title.casefold()
            if col == 2:
                return (p.shop_name if p.list_type == "shop" else "Lista Życzeń").casefold()
            if col == 3:
                return (p.item_kind or "").casefold() or None
            if col == 4:
                return ln.volume_ml
            if col == 5:
                return ln.price_pln
            if col == 6:
                return ln.per_100ml
            if col == 7:
                tier_ord = {"S": 5, "A": 4, "B": 3, "C": 2, "D": 1}.get((p.tier or "").upper(), 0)
                if tier_ord or p.user_rating > 0:
                    return (tier_ord, float(p.user_rating or 0.0))
                return None
            if col == 9:
                return self._qty_map.get(pid, 1)
            alerts = [x for x in (ln.cheaper_shop_hint, ln.similar_owned_hint) if x]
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
                pid = self._key_for(p, row)
                line = self._effective_line(p, pid)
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
                pr_txt = self._format_price_cell(p, pid, line, self._price_overrides)
                pr_it = QTableWidgetItem(pr_txt)
                pr_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable)
                if pid in self._price_overrides:
                    pr_it.setToolTip("Lokalna korekta ceny dla tego koszyka (wyczyść pole, aby przywrócić cenę bazową)")
                elif line.price_source == "perfumehub":
                    pr_it.setToolTip("Cena szacowana na podstawie PerfumeHub.pl — możesz wpisać lokalną korektę")
                else:
                    pr_it.setToolTip("Możesz wpisać lokalną cenę (zł) dla tego koszyka")
                rate_txt = f"{line.per_100ml:.0f} zł" if line.per_100ml is not None else "—"
                rate_it = QTableWidgetItem(rate_txt)
                rate_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                tr_bits = [x for x in (f"Tier {p.tier}" if p.tier else "", f"♥ {p.user_rating:.1f}" if p.user_rating > 0 else "") if x]
                tr_it = QTableWidgetItem(" · ".join(tr_bits) if tr_bits else "—")
                tr_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                alerts = [x for x in (line.cheaper_shop_hint, line.similar_owned_hint) if x]
                al_it = QTableWidgetItem(" · ".join(alerts) if alerts else "—")
                al_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                qty_val = self._qty_map.get(pid, 1)
                qty_it = QTableWidgetItem(str(qty_val))
                qty_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                qty_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable)
                qty_it.setToolTip("Ilość sztuk w koszyku (1–20)")

                for col, it in enumerate((chk, title_it, src_it, kind_it, vol_it, pr_it, rate_it, tr_it, al_it, qty_it)):
                    self._table.setItem(row, col, it)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)
        if hasattr(self, "_empty_lbl"):
            if not self._visible_candidates:
                msg = (
                    "Brak pozycji na Liście Życzeń ani w Sklepach."
                    if not self._candidates
                    else "Brak ofert pasujących do bieżącego źródła lub wyszukiwania."
                )
                self._empty_lbl.setText(msg)
                self._empty_lbl.show()
            else:
                self._empty_lbl.hide()
        if hasattr(self, "_btn_auto_fill"):
            self._btn_auto_fill.setEnabled(bool(self._visible_candidates))
        if hasattr(self, "_btn_optimize_cart"):
            self._btn_optimize_cart.setEnabled(bool(self._candidates))
        if hasattr(self, "_summary_lbl"):
            self._recompute_summary()

    @staticmethod
    def _format_price_cell(p: Perfume, pid: int, line: CartLine, overrides: dict[int, float] | None = None) -> str:
        if line.price_pln is not None:
            if overrides and pid in overrides:
                return f"{line.price_pln:.2f} zł *"
            suffix = " (PH)" if line.price_source == "perfumehub" else ""
            return f"{line.price_pln:.2f} zł{suffix}"
        return p.price or "brak ceny"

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

    def _sync_defer_owned_state(self) -> None:
        if not hasattr(self, "_chk_defer_owned"):
            return
        is_ordered = self.should_book_ledger() and self.ledger_status() == "ordered"
        was_ordered = getattr(self, "_was_defer_ordered", False)
        if is_ordered and not was_ordered:
            self._chk_defer_owned.setChecked(True)
        self._was_defer_ordered = is_ordered
        self._chk_defer_owned.setVisible(is_ordered)
        self._chk_defer_owned.setEnabled(is_ordered)

    def should_defer_to_collection(self) -> bool:
        return (
            hasattr(self, "_chk_defer_owned")
            and self.should_book_ledger()
            and self.ledger_status() == "ordered"
            and self._chk_defer_owned.isChecked()
        )

    def ledger_status(self) -> str:
        val = str(self._ledger_status_combo.currentData() or "completed")
        return val if val in ("completed", "ordered") else "completed"

    def _rebuild_cart_lines(self, *, allow_ph_fallback: bool) -> None:
        pre_summary = build_cart_summary(
            self._candidates,
            owned_perfumes=self._owned,
            all_shop_perfumes=self._all_shop,
            allow_ph_fallback=allow_ph_fallback,
        )
        self._line_by_obj = {id(ln.perfume): ln for ln in pre_summary.lines}
        self._line_by_id = {int(ln.perfume.id): ln for ln in pre_summary.lines if ln.perfume.id is not None}

    def _on_ph_fallback_toggled(self, checked: bool) -> None:
        self._rebuild_cart_lines(allow_ph_fallback=checked)
        self._populate_table()

    def current_allow_ph_fallback(self) -> bool:
        return bool(self._chk_ph_fallback.isChecked()) if hasattr(self, "_chk_ph_fallback") else self._initial_allow_ph_fallback

    def current_qty_map(self) -> dict[str, int]:
        return {str(k): int(v) for k, v in self._qty_map.items() if k > 0 and v != 1}

    def qty_for(self, perfume_id: int) -> int:
        return max(1, min(20, int(self._qty_map.get(int(perfume_id), 1))))

    def current_price_overrides(self) -> dict[str, float]:
        return {str(k): round(float(v), 2) for k, v in self._price_overrides.items() if k > 0 and v > 0}

    def effective_pricing_for(self, p: Perfume) -> tuple[float | None, float | None, float | None]:
        pid = int(p.id) if p.id is not None else -1
        ln = self._effective_line(p, pid)
        return ln.price_pln, ln.volume_ml, ln.per_100ml

    def _effective_line(self, p: Perfume, pid: int) -> CartLine:
        ln = (
            self._line_by_obj.get(id(p))
            or self._line_by_id.get(pid)
            or CartLine(perfume=p, price_pln=None, volume_ml=None, per_100ml=None)
        )
        qty = self._qty_map.get(pid, 1)
        if pid in self._price_overrides:
            ovr = self._price_overrides[pid]
            p100 = round((ovr / ln.volume_ml) * 100.0, 2) if (ln.volume_ml and ln.volume_ml > 0) else None
            cheaper_hint = ln.cheaper_shop_hint
            if cheaper_hint and p100 is not None:
                cheaper_p = self._find_cheaper_shop_offer(ln.perfume)
                ch_p100 = None
                if cheaper_p is not None:
                    from src.shopping_cart import _resolve_offer_pricing  # noqa: PLC0415

                    _cp, _cv, ch_p100 = _resolve_offer_pricing(cheaper_p, allow_ph_fallback=False)
                if ch_p100 is None or ch_p100 >= p100 * 0.99:
                    cheaper_hint = ""
            elif cheaper_hint:
                cheaper_hint = ""
            return CartLine(
                perfume=ln.perfume,
                price_pln=ovr,
                volume_ml=ln.volume_ml,
                per_100ml=p100,
                cheaper_shop_hint=cheaper_hint,
                similar_owned_hint=ln.similar_owned_hint,
                price_source="override",
                qty=qty,
            )
        return CartLine(
            perfume=ln.perfume,
            price_pln=ln.price_pln,
            volume_ml=ln.volume_ml,
            per_100ml=ln.per_100ml,
            cheaper_shop_hint=ln.cheaper_shop_hint,
            similar_owned_hint=ln.similar_owned_hint,
            price_source=ln.price_source,
            qty=qty,
        )

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table:
            return
        row = item.row()
        chk = self._table.item(row, 0)
        pid = chk.data(Qt.ItemDataRole.UserRole) if chk is not None else None
        if not isinstance(pid, int):
            return
        if item.column() == 0:
            self._capture_selection_snapshot()
            if item.checkState() == Qt.CheckState.Checked:
                self._selected_ids.add(pid)
            else:
                self._selected_ids.discard(pid)
            self._flag_shipping_stale()
            self._recompute_summary()
        elif item.column() == 9:
            self._capture_selection_snapshot()
            raw = item.text().strip()
            try:
                qty = max(1, min(20, int(raw)))
            except ValueError:
                qty = self._qty_map.get(pid, 1)
            self._qty_map[pid] = qty
            self._updating_table = True
            try:
                item.setText(str(qty))
            finally:
                self._updating_table = False
            self._flag_shipping_stale()
            self._recompute_summary()
        elif item.column() == 5:
            from src.models import parse_price_pln  # noqa: PLC0415

            self._capture_selection_snapshot()

            perf = self._visible_candidates[row] if 0 <= row < len(self._visible_candidates) else None
            raw_txt = item.text().strip()
            if not raw_txt:
                self._price_overrides.pop(pid, None)
            else:
                pr = parse_price_pln(raw_txt)
                if pr is not None and pr > 0:
                    self._price_overrides[pid] = round(float(pr), 2)
                elif hasattr(self, "_ship_breakdown_lbl"):
                    self._ship_breakdown_lbl.setText(
                        f"⚠ Nieprawidłowa cena „{raw_txt}” — przywrócono poprzednią wartość (wpisz np. 199,90)."
                    )
                    self._ship_breakdown_lbl.show()
            if perf is not None:
                eff = self._effective_line(perf, pid)
                self._updating_table = True
                try:
                    item.setText(self._format_price_cell(perf, pid, eff, self._price_overrides))
                    rate_it = self._table.item(row, 6)
                    if rate_it is not None:
                        rate_it.setText(f"{eff.per_100ml:.0f} zł" if eff.per_100ml is not None else "—")
                    al_it = self._table.item(row, 8)
                    if al_it is not None:
                        alerts = [x for x in (eff.cheaper_shop_hint, eff.similar_owned_hint) if x]
                        al_it.setText(" · ".join(alerts) if alerts else "—")
                finally:
                    self._updating_table = False
            self._flag_shipping_stale()
            self._recompute_summary()

    def _flag_shipping_stale(self) -> None:
        if hasattr(self, "_extra_cost_spin") and self._extra_cost_spin.value() > 0 and hasattr(self, "_ship_breakdown_lbl"):
            self._ship_breakdown_lbl.setText(
                "ℹ Zawartość koszyka uległa zmianie — kliknij „🚚 Wylicz wysyłkę”, aby zaktualizować koszt dostawy."
            )
            self._ship_breakdown_lbl.show()

    def _selected_perfumes(self) -> list[Perfume]:
        out: list[Perfume] = []
        for idx, p in enumerate(self._candidates):
            pid = self._key_for(p, idx)
            if pid in self._selected_ids:
                out.append(p)
        return out

    def _recompute_summary(self) -> None:
        budget = float(self._budget_spin.value())
        sel_lines: list[CartLine] = []
        total_pln = 0.0
        total_ml = 0.0
        paired_pln = 0.0
        paired_ml = 0.0
        priced_count = 0
        unpriced_count = 0
        for idx, p in enumerate(self._candidates):
            pid = self._key_for(p, idx)
            if pid not in self._selected_ids:
                continue
            qty = self._qty_map.get(pid, 1)
            ln = self._effective_line(p, pid)
            sel_lines.append(ln)
            if ln.price_pln is not None:
                total_pln += ln.price_pln * qty
                priced_count += 1
            else:
                unpriced_count += 1
            if ln.volume_ml is not None and ln.volume_ml > 0:
                total_ml += ln.volume_ml * qty
            if ln.price_pln is not None and ln.volume_ml is not None and ln.volume_ml > 0:
                paired_pln += ln.price_pln * qty
                paired_ml += ln.volume_ml * qty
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
        if hasattr(self, "_btn_calc_ship"):
            self._btn_calc_ship.setEnabled(bool(summary.lines))
        if hasattr(self, "_btn_swap_cheaper"):
            swap_cnt = 0
            for idx_s, p_s in enumerate(self._candidates):
                if self._key_for(p_s, idx_s) in self._selected_ids and self._find_cheaper_shop_offer(p_s) is not None:
                    swap_cnt += 1
            self._btn_swap_cheaper.setText(f"🔄 Podmień na tańsze sklepy ({swap_cnt})")
            self._btn_swap_cheaper.setEnabled(swap_cnt > 0)

    def done(self, result: int) -> None:
        if hasattr(self, "_search_timer"):
            self._search_timer.stop()
        super().done(result)

    def _on_auto_calc_shipping(self) -> None:
        if not self._shops_by_id:
            return
        sub_by_shop: dict[int, float] = {}
        for idx, p in enumerate(self._candidates):
            pid = self._key_for(p, idx)
            if pid not in self._selected_ids:
                continue
            if p.list_type != "shop" or p.shop_id is None or int(p.shop_id) not in self._shops_by_id:
                continue
            ln = self._effective_line(p, pid)
            if ln.price_pln is not None and ln.price_pln > 0:
                sid = int(p.shop_id)
                sub_by_shop[sid] = sub_by_shop.get(sid, 0.0) + float(ln.price_pln) * self._qty_map.get(pid, 1)
        parts: list[str] = []
        total_ship = 0.0
        for sid, sub in sorted(sub_by_shop.items(), key=lambda pair: self._shops_by_id[pair[0]].name.casefold()):
            sh = self._shops_by_id[sid]
            ship = _shipping_for(sh, sub)
            total_ship += ship
            thr = sh.free_shipping_threshold_pln
            gap = f" (brakuje {thr - sub:.0f} zł do darmowej)" if (ship > 0 and thr and thr > 0 and sub < thr) else ""
            parts.append(f"{sh.name}: {sub:.0f} zł + {ship:.2f} zł wysyłki{gap}")
        self._extra_cost_spin.setValue(round(total_ship, 2))
        if hasattr(self, "_ship_breakdown_lbl"):
            if parts:
                txt = " · ".join(parts)
                self._ship_breakdown_lbl.setText(txt)
                self._ship_breakdown_lbl.show()
                if hasattr(self, "_btn_calc_ship"):
                    self._btn_calc_ship.setToolTip(txt)
            elif total_ship == 0.0:
                self._ship_breakdown_lbl.setText("ℹ Ustawiono 0,00 zł — wybrane pozycje pochodzą wyłącznie z Listy Życzeń lub nie mają przypisanego sklepu z kosztem wysyłki.")
                self._ship_breakdown_lbl.show()
            else:
                self._ship_breakdown_lbl.hide()

    def _capture_selection_snapshot(self) -> None:
        snap = {
            "selected_ids": set(self._selected_ids),
            "qty_map": dict(self._qty_map),
            "price_overrides": dict(self._price_overrides),
            "extra_cost_pln": float(self._extra_cost_spin.value()) if hasattr(self, "_extra_cost_spin") else 0.0,
            "candidates": list(self._candidates),
        }
        if not hasattr(self, "_selection_undo_stack"):
            self._selection_undo_stack = []
        self._selection_undo_stack.append(snap)
        if len(self._selection_undo_stack) > 20:
            del self._selection_undo_stack[:-20]
        self._prev_selection_snapshot = snap
        if hasattr(self, "_btn_undo_sel"):
            self._btn_undo_sel.show()

    def _on_undo_selection_shortcut(self) -> None:
        if isinstance(self.focusWidget(), (QLineEdit, QDoubleSpinBox)):
            return
        self._on_undo_selection()

    def _on_undo_selection(self) -> None:
        stack = getattr(self, "_selection_undo_stack", None)
        snap = stack.pop() if stack else self._prev_selection_snapshot
        if snap is None:
            return
        self._prev_selection_snapshot = stack[-1] if stack else None
        if hasattr(self, "_btn_undo_sel"):
            self._btn_undo_sel.setVisible(bool(stack))
        if isinstance(snap, dict):
            self._selected_ids = set(snap.get("selected_ids") or ())  # type: ignore[arg-type]
            self._qty_map = dict(snap.get("qty_map") or {})  # type: ignore[arg-type]
            self._price_overrides = dict(snap.get("price_overrides") or {})  # type: ignore[arg-type]
            if hasattr(self, "_extra_cost_spin") and "extra_cost_pln" in snap:
                self._extra_cost_spin.blockSignals(True)
                self._extra_cost_spin.setValue(float(snap.get("extra_cost_pln") or 0.0))  # type: ignore[arg-type]
                self._extra_cost_spin.blockSignals(False)
            prev_cands = snap.get("candidates")
            if isinstance(prev_cands, list) and len(prev_cands) != len(self._candidates):
                self._candidates = list(prev_cands)
                self._rebuild_cart_lines(allow_ph_fallback=self.current_allow_ph_fallback())
        else:
            self._selected_ids = set(snap)
        prev_scroll = self._table.verticalScrollBar().value()
        cur_row = self._table.currentRow()
        self._populate_table()
        if 0 <= cur_row < self._table.rowCount():
            self._table.setCurrentCell(cur_row, 0)
        sb = self._table.verticalScrollBar()
        if prev_scroll > 0 and sb.maximum() > 0:
            sb.setValue(min(prev_scroll, sb.maximum()))

    def _on_select_visible(self) -> None:
        visible_keys = {self._key_for(p, row) for row, p in enumerate(self._visible_candidates)}
        if not visible_keys or visible_keys.issubset(self._selected_ids):
            return
        self._capture_selection_snapshot()
        self._selected_ids.update(visible_keys)
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            for row in range(self._table.rowCount()):
                if cell := self._table.item(row, 0):
                    cell.setCheckState(Qt.CheckState.Checked)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)
        self._flag_shipping_stale()
        self._recompute_summary()

    def _on_auto_fill(self) -> None:
        from src.shopping_cart import _is_decant_item  # noqa: PLC0415

        budget = float(self._budget_spin.value())
        prio = str(self._prio_combo.currentData() or "value")
        allow_ph = self.current_allow_ph_fallback()
        visible_keys = {self._key_for(p, row) for row, p in enumerate(self._visible_candidates)}
        hidden_spent = 0.0
        hidden_identities: set[tuple[str, bool]] = set()
        if self._selected_ids - visible_keys:
            for row, p in enumerate(self._candidates):
                key = self._key_for(p, row)
                if key in self._selected_ids and key not in visible_keys:
                    ln = self._effective_line(p, key)
                    if ln.price_pln is not None:
                        hidden_spent += ln.price_pln * self._qty_map.get(key, 1)
                    ident_name = normalize_search_text(p.display_title)
                    if ident_name:
                        hidden_identities.add((ident_name, _is_decant_item(p)))
        extra_cost = round(float(self._extra_cost_spin.value()), 2) if hasattr(self, "_extra_cost_spin") else 0.0
        remaining_budget = max(0.0, budget - hidden_spent - extra_cost)
        self._capture_selection_snapshot()
        chosen = auto_fill_cart_for_budget(
            self._visible_candidates,
            remaining_budget,
            priority=prio,
            allow_ph_fallback=allow_ph,
            exclude_identities=hidden_identities or None,
        )
        # Uwzględnij bieżące ilości (qty) i ręczne nadpisania cen, aby nie przekroczyć budżetu
        chosen_set: set[int] = set()
        spent_now = 0.0
        obj_to_key = {id(p): self._key_for(p, row) for row, p in enumerate(self._visible_candidates)}
        for p in chosen:
            pk = obj_to_key.get(id(p))
            if pk is None:
                continue
            eff_ln = self._effective_line(p, pk)
            line_cost = float(eff_ln.price_pln or 0.0) * self._qty_map.get(pk, 1)
            if line_cost <= 0 or spent_now + line_cost <= remaining_budget + 1e-6:
                chosen_set.add(id(p))
                spent_now += line_cost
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
        if not self._selected_ids:
            return
        self._capture_selection_snapshot()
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
        if not (self._selected_ids & visible_keys):
            return
        self._capture_selection_snapshot()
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
            initial_qty_map=dict(self._qty_map),
            initial_price_overrides=dict(self._price_overrides),
            parent=self,
        )
        dlg.exec()
        if pending_ids:
            self._apply_optimizer_selection(
                pending_ids[0],
                replace=bool(getattr(dlg, "replace_cart", True)),
                shipping_pln=float(getattr(dlg, "selected_plan_shipping_pln", 0.0)),
                mapped_qty=dict(getattr(dlg, "mapped_qty_by_offer_id", {})),
                mapped_price_overrides=dict(getattr(dlg, "mapped_price_overrides_by_offer_id", {})),
            )

    def _apply_optimizer_selection(
        self,
        ids: set[int],
        *,
        replace: bool = True,
        shipping_pln: float | None = None,
        mapped_qty: dict[int, int] | None = None,
        mapped_price_overrides: dict[int, float] | None = None,
    ) -> None:
        if not ids:
            return
        self._capture_selection_snapshot()
        existing_ids = {int(c.id) for c in self._candidates if c.id is not None}
        missing_offers = [p for p in self._all_shop if p.id is not None and int(p.id) in ids and int(p.id) not in existing_ids]
        if missing_offers:
            self._candidates.extend(missing_offers)
            self._rebuild_cart_lines(allow_ph_fallback=self.current_allow_ph_fallback())
        if replace:
            self._selected_ids = set(ids)
        else:
            self._selected_ids = set(self._selected_ids) | set(ids)
        if mapped_qty:
            for oid, qv in mapped_qty.items():
                if oid in ids and int(qv) > 1:
                    self._qty_map[int(oid)] = int(qv)
        if mapped_price_overrides:
            for oid, pv in mapped_price_overrides.items():
                if oid in ids:
                    self._price_overrides[int(oid)] = float(pv)
        if shipping_pln is not None and hasattr(self, "_extra_cost_spin"):
            self._extra_cost_spin.setValue(max(0.0, float(shipping_pln)))
        if missing_offers:
            if hasattr(self, "_search_edit"):
                self._search_edit.blockSignals(True)
                self._search_edit.clear()
                self._search_edit.blockSignals(False)
            if hasattr(self, "_source_combo"):
                self._source_combo.blockSignals(True)
                self._source_combo.setCurrentIndex(0)
                self._source_combo.blockSignals(False)
            self._populate_table()
            return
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
        from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume  # noqa: PLC0415
        from src.shopping_cart import _is_decant_item, _resolve_offer_pricing_with_source  # noqa: PLC0415

        allow_ph = self.current_allow_ph_fallback()
        _p, _v, cur_p100, _src = _resolve_offer_pricing_with_source(perfume, allow_ph_fallback=allow_ph)
        target_is_decant = _is_decant_item(perfume)
        target_idx = PerfumeMatchIndex([perfume])
        target_frag_url = (perfume.fragrantica_url or perfume.fragrantica_en_url or "").strip().rstrip("/").casefold()
        pool = list(self._all_shop) if getattr(self, "_all_shop", None) else [c for c in self._candidates if c.list_type == "shop"]
        best: tuple[float, Perfume] | None = None
        for cand in pool:
            if cand is perfume or cand.list_type != "shop":
                continue
            if perfume.id is not None and cand.id is not None and int(cand.id) == int(perfume.id):
                continue
            cand_frag_url = (cand.fragrantica_url or cand.fragrantica_en_url or "").strip().rstrip("/").casefold()
            matched = bool(target_frag_url and cand_frag_url and target_frag_url == cand_frag_url)
            if not matched:
                for cand_nm in (*candidate_names_for_perfume(cand), cand.display_title):
                    if cand_nm and target_idx.find_match(cand_nm, mode="smart") is not None:
                        matched = True
                        break
            if not matched:
                continue
            if _is_decant_item(cand) != target_is_decant:
                continue
            _cp, _cv, cp100, csrc = _resolve_offer_pricing_with_source(cand, allow_ph_fallback=False)
            if cp100 is None or csrc != "own":
                continue
            if (cur_p100 is None or cp100 < cur_p100 - 0.5) and (best is None or cp100 < best[0]):
                best = (cp100, cand)
        return best[1] if best is not None else None

    def _on_swap_all_cheaper(self) -> None:
        swaps: list[tuple[int, Perfume]] = []
        for idx, p in enumerate(self._candidates):
            key = self._key_for(p, idx)
            if key not in self._selected_ids:
                continue
            cheaper = self._find_cheaper_shop_offer(p)
            if cheaper is not None and cheaper.id is not None:
                swaps.append((key, cheaper))
        if not swaps:
            return
        self._capture_selection_snapshot()
        added_any = False
        for old_key, cheaper in swaps:
            new_key = int(cheaper.id)  # type: ignore[arg-type]
            if new_key == old_key:
                continue
            old_qty = self._qty_map.pop(old_key, 1)
            self._price_overrides.pop(old_key, None)
            already_sel = new_key in self._selected_ids
            self._selected_ids.discard(old_key)
            self._selected_ids.add(new_key)
            if already_sel:
                prev_new_qty = self._qty_map.get(new_key, 1)
                self._qty_map[new_key] = prev_new_qty + old_qty
            elif old_qty > 1:
                self._qty_map[new_key] = old_qty
            if all(c.id != cheaper.id for c in self._candidates):
                self._candidates.append(cheaper)
                added_any = True
        if added_any:
            self._rebuild_cart_lines(allow_ph_fallback=self.current_allow_ph_fallback())
        self._flag_shipping_stale()
        self._populate_table()
        self._recompute_summary()

    def _on_cell_double_clicked(self, row: int, col: int) -> None:
        if col != 8 or not (0 <= row < len(self._visible_candidates)):
            return
        perf = self._visible_candidates[row]
        cheaper = self._find_cheaper_shop_offer(perf)
        if cheaper is not None and cheaper.id is not None:
            self._capture_selection_snapshot()
            old_key = self._key_for(perf, row)
            new_key = int(cheaper.id)
            if new_key == old_key:
                return
            old_qty = self._qty_map.pop(old_key, 1)
            self._price_overrides.pop(old_key, None)
            already_sel = new_key in self._selected_ids
            self._selected_ids.discard(old_key)
            self._selected_ids.add(new_key)
            if already_sel:
                prev_new_qty = self._qty_map.get(new_key, 1)
                self._qty_map[new_key] = prev_new_qty + old_qty
            elif old_qty > 1:
                self._qty_map[new_key] = old_qty
            if all(c.id != cheaper.id for c in self._candidates):
                self._candidates.append(cheaper)
                self._rebuild_cart_lines(allow_ph_fallback=self.current_allow_ph_fallback())
            self._flag_shipping_stale()
            self._populate_table()
            self._recompute_summary()
            return
        sim_owned = self._find_similar_owned(perf)
        if sim_owned is not None:
            from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415

            cmp_dlg = ComparePerfumesDialog(
                [perf, sim_owned],
                avg_longevity_hours=self._avg_longevity_hours or None,
                on_jump_perfume=self._on_jump_perfume,
                palette=self._palette,
                parent=self,
            )
            cmp_dlg.exec()
            if cmp_dlg.send_to_arena_ids and self._on_send_to_arena is not None:
                self._on_send_to_arena(list(cmp_dlg.send_to_arena_ids))
                self.accept()

    def _find_similar_owned(self, perfume: Perfume) -> Perfume | None:
        if not self._owned:
            return None
        from src.similarity_checker import CollectionSimilarityIndex  # noqa: PLC0415

        hits = CollectionSimilarityIndex(self._owned).find_similar(perfume, min_score_pct=72, top_k=1)
        return hits[0].owned_perfume if hits else None

    def _show_row_context_menu(self, pos) -> None:
        from PySide6.QtWidgets import QMenu  # noqa: PLC0415

        row = self._table.rowAt(pos.y())
        if not (0 <= row < len(self._visible_candidates)):
            return
        perf = self._visible_candidates[row]
        pid_key = self._key_for(perf, row)
        cheaper = self._find_cheaper_shop_offer(perf)
        sim_owned = self._find_similar_owned(perf)
        menu = QMenu(self._table)
        act_jump = None
        if self._on_jump_perfume is not None and perf.id is not None:
            act_jump = menu.addAction("👁 Pokaż zapach")
        act_swap = None
        if cheaper is not None and cheaper.id is not None:
            act_swap = menu.addAction(f"🔄 Podmień na tańszą ofertę ({escape_qt_mnemonic(cheaper.shop_name or 'Sklep')})")
        act_cmp = None
        if sim_owned is not None:
            act_cmp = menu.addAction(f"⚖️ Porównaj z podobnym w Kolekcji ({escape_qt_mnemonic(sim_owned.display_title)})")
        act_reset_qty = None
        if self._qty_map.get(pid_key, 1) > 1:
            act_reset_qty = menu.addAction("↺ Resetuj ilość (→ 1)")
        act_clear_ovr = None
        if pid_key in self._price_overrides:
            act_clear_ovr = menu.addAction("✕ Usuń własną cenę")
        if menu.isEmpty():
            return
        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen == act_jump and self._on_jump_perfume is not None and perf.id is not None:
            self._on_jump_perfume(int(perf.id))
            self.accept()
        elif chosen == act_reset_qty:
            self._capture_selection_snapshot()
            self._qty_map.pop(pid_key, None)
            self._flag_shipping_stale()
            self._populate_table()
            self._recompute_summary()
        elif chosen == act_clear_ovr:
            self._capture_selection_snapshot()
            self._price_overrides.pop(pid_key, None)
            self._flag_shipping_stale()
            self._populate_table()
            self._recompute_summary()
        elif chosen == act_swap and cheaper is not None and cheaper.id is not None:
            self._capture_selection_snapshot()
            old_key = self._key_for(perf, row)
            new_key = int(cheaper.id)
            old_qty = self._qty_map.pop(old_key, 1)
            self._selected_ids.discard(old_key)
            self._selected_ids.add(new_key)
            if old_qty > 1:
                self._qty_map[new_key] = old_qty
            if all(c.id != cheaper.id for c in self._candidates):
                self._candidates.append(cheaper)
                self._rebuild_cart_lines(allow_ph_fallback=self.current_allow_ph_fallback())
            self._flag_shipping_stale()
            self._populate_table()
            if all(c.id != cheaper.id for c in self._visible_candidates) and hasattr(self, "_ship_breakdown_lbl"):
                self._ship_breakdown_lbl.setText(
                    f"🔄 Podmieniono na ofertę „{cheaper.shop_name or 'Sklep'}” (ukryta przez aktywny filtr źródła/wyszukiwania)."
                )
                self._ship_breakdown_lbl.show()
        elif chosen == act_cmp and sim_owned is not None:
            from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415

            cmp_dlg = ComparePerfumesDialog(
                [perf, sim_owned],
                avg_longevity_hours=self._avg_longevity_hours or None,
                on_jump_perfume=self._on_jump_perfume,
                palette=self._palette,
                parent=self,
            )
            cmp_dlg.exec()
            if cmp_dlg.send_to_arena_ids and self._on_send_to_arena is not None:
                self._on_send_to_arena(list(cmp_dlg.send_to_arena_ids))
                self.accept()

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
            from_wl = sum(self.qty_for(int(p.id)) if p.id is not None else 1 for p in selected if p.list_type == "wishlist")
            from_shop = sum(self.qty_for(int(p.id)) if p.id is not None else 1 for p in selected if p.list_type == "shop")
            total_units = sum(self.qty_for(int(p.id)) if p.id is not None else 1 for p in selected)
            unpriced = sum(
                1
                for idx, p in enumerate(selected)
                if self._effective_line(p, self._key_for(p, idx)).price_pln is None
            )
            if self.should_defer_to_collection():
                details = [
                    f"Wybrano {len(selected)} poz. ({total_units} szt.) na łączną kwotę {self._last_summary.total_pln:.2f} zł.",
                    "• Status „🚚 W drodze”: pozycje z Listy Życzeń zostaną na niej do czasu kliknięcia „📬 Odbierz paczkę” w Księdze.",
                    "• Pozycje ze Sklepów zostaną zaksięgowane jako wpisy „W drodze” bez natychmiastowej kopii do Kolekcji.",
                ]
            else:
                details = [
                    f"Wybrano {len(selected)} poz. ({total_units} szt.) na łączną kwotę {self._last_summary.total_pln:.2f} zł.",
                    f"• Z Listy Życzeń (przeniesienie / kopie szt.): {from_wl} szt.",
                    f"• Ze Sklepów (kopia do Kolekcji): {from_shop} szt.",
                ]
            if self.should_book_ledger() and unpriced > 0:
                details.append(f"• Uwaga: {unpriced} poz. bez ceny zostanie pominiętych w Księdze.")
            reply = show_plain_message(
                self,
                "Potwierdź zakup z koszyka",
                "\n".join(details),
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self.purchased_perfumes = selected
        self.accept()
