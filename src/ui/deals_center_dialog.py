"""Dialog Centrum Okazji & Strażnika Cen (wykorzystuje price_alerts, db.list_price_drops i ATL)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import normalize_search_text, parse_search_query
from src.database import PerfumeDatabase
from src.db_alerts_mixin import PriceAlertRule
from src.db_schema import utc_now_iso
from src.models import Perfume, effective_perfumehub_price_per_100ml
from src.price_watchlist import DealHit, evaluate_watchlist_deals
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format, show_plain_message

_LIST_LABELS_PL = {
    "wishlist": "Lista Życzeń",
    "owned": "Kolekcja",
    "shop": "Sklep",
}


class _NumericSortItem(QTableWidgetItem):
    """Komórka tabeli sortowana numerycznie po wartości `_sort_val`."""

    def __init__(self, text: str, sort_val: float | None = None) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericSortItem):
            hdr = self.tableWidget().horizontalHeader() if self.tableWidget() is not None else None
            is_desc = hdr is not None and hdr.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
            if self._sort_val is None and other._sort_val is None:
                return super().__lt__(other)
            if self._sort_val is None:
                return is_desc
            if other._sort_val is None:
                return not is_desc
            return self._sort_val < other._sort_val
        return super().__lt__(other)


class DealsCenterDialog(QDialog):
    """Centrum okazji cenowych: aktywne spadki, historyczne minima (ATL) i zarządzanie wszystkimi regułami alertów."""

    def __init__(
        self,
        db: PerfumeDatabase,
        watched_perfumes: Sequence[Perfume],
        shop_perfumes: Sequence[Perfume] = (),
        *,
        on_scan_requested: Callable[[list[Perfume]], None] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        on_send_to_cart: Callable[[set[int]], None] | None = None,
        initial_perfume_id: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🔥 Centrum Okazji & Strażnik Cen")
        self.resize(960, 620)
        self._db = db
        self._watched = list(watched_perfumes)
        self._watched_by_id = {int(p.id): p for p in self._watched if p.id is not None}
        self._shop_perfumes = list(shop_perfumes)
        self._initial_perfume_id = int(initial_perfume_id) if initial_perfume_id is not None else None
        self._on_scan = on_scan_requested
        self._on_jump = on_jump_perfume
        self._on_send_to_cart = on_send_to_cart
        self._all_hits: list[DealHit] = []
        self._visible_hits: list[DealHit] = []
        self._all_alerts: list[PriceAlertRule] = []
        self._editing_alert_pid: int | None = None
        self._temp_alert_idx: int | None = None
        self._deleted_alerts_stack: list[list[PriceAlertRule]] = []
        self._build_ui()
        undo_sc = QShortcut(QKeySequence.StandardKey.Undo, self)
        undo_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        undo_sc.activated.connect(self._on_undo_shortcut)
        self._refresh(mark_triggered=False)
        self._restore_ui_prefs()
        self._tabs.currentChanged.connect(lambda _i: self._save_ui_prefs())
        self._deal_filter.currentIndexChanged.connect(lambda _i: self._save_ui_prefs())
        if self._initial_perfume_id is not None:
            self._apply_initial_perfume(self._initial_perfume_id)

    def _prefs_key(self) -> str:
        pid = getattr(self._db, "active_profile_id", None)
        return f"deals_center_prefs_p{int(pid)}" if pid is not None else "deals_center_prefs"

    def _save_ui_prefs(self) -> None:
        import json as _json  # noqa: PLC0415

        if not hasattr(self._db, "set_setting"):
            return
        self._db.set_setting(
            self._prefs_key(),
            _json.dumps(
                {
                    "tab": int(self._tabs.currentIndex()),
                    "deal_filter": str(self._deal_filter.currentData() or "all"),
                },
                ensure_ascii=False,
            ),
        )

    def _restore_ui_prefs(self) -> None:
        import json as _json  # noqa: PLC0415

        if not hasattr(self._db, "get_setting"):
            return
        raw = (self._db.get_setting(self._prefs_key(), "") or "").strip()
        if not raw:
            return
        try:
            data = _json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        flt = str(data.get("deal_filter") or "all")
        f_idx = self._deal_filter.findData(flt)
        if f_idx >= 0:
            self._deal_filter.blockSignals(True)
            self._deal_filter.setCurrentIndex(f_idx)
            self._deal_filter.blockSignals(False)
            self._render_deals_table()
        tab_i = data.get("tab")
        if isinstance(tab_i, int) and 0 <= tab_i < self._tabs.count():
            self._tabs.setCurrentIndex(tab_i)

    def _apply_initial_perfume(self, pid: int) -> None:
        existing = next((a for a in self._all_alerts if int(a.perfume_id) == pid), None)
        if existing is not None:
            self._clear_temp_alert_combo_item()
            if self._perf_combo.findData(pid) < 0 and self._perf_search.text():
                self._perf_search.clear()
            idx = self._perf_combo.findData(pid)
            if idx < 0:
                self._temp_alert_idx = self._perf_combo.count()
                p = self._watched_by_id.get(pid) or self._db.get_perfume(pid)
                lbl = p.display_title if p is not None else f"[archiwum] ID {pid}"
                self._perf_combo.addItem(lbl, pid)
                idx = self._temp_alert_idx
            self._perf_combo.setCurrentIndex(idx)
            self._perf_combo.setEnabled(False)
            self._perf_search.setEnabled(False)
            self._editing_alert_pid = pid
            self._btn_save_alert.setText("💾 Aktualizuj alert")
            self._btn_cancel_alert_edit.show()
            self._target_spin.setValue(float(existing.target_per_100ml or 0.0))
            self._drop_spin.setValue(max(1.0, float(existing.min_drop_pct)))
            return
        idx = self._perf_combo.findData(pid)
        if idx >= 0:
            self._perf_combo.setCurrentIndex(idx)
            p = self._watched_by_id.get(pid)
            if p is not None:
                ph_rate = effective_perfumehub_price_per_100ml(p.metrics)
                if ph_rate is not None and ph_rate > 0:
                    tip = f"Wybrano: {p.display_title} · aktualna cena PerfumeHub: {ph_rate:.2f} zł/100ml"
                    self._perf_combo.setToolTip(tip)
                    if hasattr(self, "_summary_lbl"):
                        self._summary_lbl.setText(f"{self._summary_lbl.text()}  |  {tip}")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr_row = QHBoxLayout()
        hdr = QLabel("🔥 Centrum Okazji, ATL i Alerty Cenowe")
        hdr.setProperty("sectionTitle", True)
        hdr_row.addWidget(hdr, 1)
        prof_id = getattr(self._db, "active_profile_id", None)
        self._digest_setting_key = f"deals_digest_on_start_p{int(prof_id)}" if prof_id is not None else "deals_digest_on_start"
        self._chk_daily = QCheckBox("Sprawdzaj lokalne okazje przy starcie")
        self._chk_daily.setChecked(self._db.get_setting(self._digest_setting_key, self._db.get_setting("deals_digest_on_start", "0")) == "1")
        self._chk_daily.toggled.connect(lambda c: self._db.set_setting(self._digest_setting_key, "1" if c else "0"))
        hdr_row.addWidget(self._chk_daily)
        self._btn_scan = QPushButton("🔍 Skanuj obserwowane ceny")
        self._btn_scan.setProperty("variant", "primary")
        self._btn_scan.setEnabled(self._on_scan is not None)
        self._btn_scan.clicked.connect(self._on_scan_clicked)
        hdr_row.addWidget(self._btn_scan)
        root.addLayout(hdr_row)

        # Dodaj / edytuj regułę alertu
        add_row = QHBoxLayout()
        self._perf_search = QLineEdit()
        self._perf_search.setClearButtonEnabled(True)
        self._perf_search.setMaximumWidth(200)
        self._perf_search.setPlaceholderText("🔎 Filtruj listę perfum...")
        self._perf_search.textChanged.connect(self._refill_perf_combo)
        self._perf_combo = QComboBox()
        self._refill_perf_combo("")
        self._target_spin = QDoubleSpinBox()
        self._target_spin.setRange(0.0, 10_000.0)
        self._target_spin.setDecimals(2)
        self._target_spin.setSpecialValueText("cel: brak")
        self._target_spin.setSuffix(" zł/100ml")
        self._drop_spin = QDoubleSpinBox()
        self._drop_spin.setRange(1.0, 90.0)
        self._drop_spin.setDecimals(1)
        self._drop_spin.setValue(10.0)
        self._drop_spin.setPrefix("spadek ≥ ")
        self._drop_spin.setSuffix("%")
        self._btn_save_alert = QPushButton("🔔 Zapisz alert")
        self._btn_save_alert.clicked.connect(self._on_save_alert)
        self._btn_cancel_alert_edit = QPushButton("Anuluj")
        self._btn_cancel_alert_edit.clicked.connect(self._reset_alert_form)
        self._btn_cancel_alert_edit.hide()
        add_row.addWidget(self._perf_search)
        add_row.addWidget(self._perf_combo, 1)
        add_row.addWidget(self._target_spin)
        add_row.addWidget(self._drop_spin)
        add_row.addWidget(self._btn_cancel_alert_edit)
        add_row.addWidget(self._btn_save_alert)
        root.addLayout(add_row)

        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setProperty("muted", True)
        root.addWidget(self._summary_lbl)

        self._tabs = QTabWidget()

        # Zakładka 1: Wykryte okazje
        t_deals = QWidget()
        dl = QVBoxLayout(t_deals)
        flt_row = QHBoxLayout()
        flt_row.addWidget(QLabel("Filtr:"))
        self._deal_filter = QComboBox()
        self._deal_filter.addItem("Wszystkie okazje", "all")
        self._deal_filter.addItem("Lista życzeń", "wishlist")
        self._deal_filter.addItem("Kolekcja", "owned")
        self._deal_filter.addItem("🎯 Osiągnięto cel", "target")
        self._deal_filter.addItem("Tylko ATL (historyczne minimum)", "atl")
        self._deal_filter.addItem("Taniej w sklepie", "shop")
        self._deal_filter.currentIndexChanged.connect(self._render_deals_table)
        self._deal_search = QLineEdit()
        self._deal_search.setClearButtonEnabled(True)
        self._deal_search.setPlaceholderText("🔎 Szukaj w okazjach...")
        self._deal_search.textChanged.connect(self._render_deals_table)
        flt_row.addWidget(self._deal_filter)
        flt_row.addWidget(self._deal_search, 1)
        dl.addLayout(flt_row)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["Perfum", "PH zł/100ml", "Cel", "Spadek vs śr.", "Powód okazji"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setSortingEnabled(True)
        self._table.verticalHeader().setVisible(False)
        self._table.itemSelectionChanged.connect(self._update_deal_buttons)
        self._table.itemDoubleClicked.connect(lambda _it: self._on_jump_clicked())
        from src.ui.widgets import bind_table_delete_shortcut  # noqa: PLC0415

        bind_table_delete_shortcut(self._table, self._on_delete_alert)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        dl.addWidget(self._table, 1)
        self._deals_empty_lbl = QLabel("")
        self._deals_empty_lbl.setProperty("muted", True)
        self._deals_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._deals_empty_lbl.setWordWrap(True)
        self._deals_empty_lbl.hide()
        dl.addWidget(self._deals_empty_lbl)

        d_btns = QHBoxLayout()
        self._btn_jump_deal = QPushButton("👁 Pokaż zapach")
        self._btn_jump_deal.clicked.connect(self._on_jump_clicked)
        self._btn_jump_shop = QPushButton("🏪 Pokaż tańszą ofertę")
        self._btn_jump_shop.setEnabled(False)
        self._btn_jump_shop.clicked.connect(self._on_jump_shop_clicked)
        self._btn_cart = QPushButton("🛒 Otwórz w Koszyku")
        self._btn_cart.setEnabled(False)
        self._btn_cart.setToolTip("Otwiera Koszyk zakupowy z zaznaczoną okazją (lub wszystkimi widocznymi okazjami)")
        self._btn_cart.clicked.connect(self._on_send_to_cart_clicked)
        self._btn_copy_deals = QPushButton("📋 Kopiuj okazje")
        self._btn_copy_deals.setEnabled(False)
        self._btn_copy_deals.clicked.connect(self._on_copy_deals)
        self._btn_edit_deal_alert = QPushButton("✏️ Edytuj alert")
        self._btn_edit_deal_alert.setToolTip("Wczytuje regułę alertu dla zaznaczonej okazji do formularza")
        self._btn_edit_deal_alert.clicked.connect(self._on_edit_deal_alert_from_tab1)
        self._btn_rm_deal_alert = QPushButton("🗑 Usuń alert")
        self._btn_rm_deal_alert.clicked.connect(self._on_delete_alert)
        self._btn_undo_del_tab1 = QPushButton("↩ Cofnij")
        self._btn_undo_del_tab1.setToolTip("Przywraca ostatnio usunięte reguły alertów (Ctrl+Z)")
        self._btn_undo_del_tab1.setEnabled(False)
        self._btn_undo_del_tab1.clicked.connect(self._on_undo_delete_alert)
        d_btns.addWidget(self._btn_jump_deal)
        d_btns.addWidget(self._btn_jump_shop)
        d_btns.addWidget(self._btn_cart)
        d_btns.addWidget(self._btn_copy_deals)
        d_btns.addWidget(self._btn_edit_deal_alert)
        d_btns.addWidget(self._btn_rm_deal_alert)
        d_btns.addWidget(self._btn_undo_del_tab1)
        d_btns.addStretch()
        dl.addLayout(d_btns)
        self._tabs.addTab(t_deals, "🔥 Wykryte okazje")

        # Zakładka 2: Wszystkie zapisane alerty (także jeszcze niespełnione i wyłączone)
        t_alerts = QWidget()
        al = QVBoxLayout(t_alerts)
        a_flt_row = QHBoxLayout()
        self._alerts_search = QLineEdit()
        self._alerts_search.setClearButtonEnabled(True)
        self._alerts_search.setPlaceholderText("🔎 Szukaj alertu...")
        self._alerts_search.textChanged.connect(self._render_alerts_table)
        self._alerts_status_flt = QComboBox()
        self._alerts_status_flt.addItem("Wszystkie alerty", "all")
        self._alerts_status_flt.addItem("Tylko aktywne", "enabled")
        self._alerts_status_flt.addItem("Tylko wyłączone", "disabled")
        self._alerts_status_flt.currentIndexChanged.connect(self._render_alerts_table)
        a_flt_row.addWidget(self._alerts_search, 1)
        a_flt_row.addWidget(self._alerts_status_flt)
        al.addLayout(a_flt_row)
        self._alerts_table = QTableWidget(0, 8)
        self._alerts_table.setHorizontalHeaderLabels(
            ["Perfum", "Aktualna cena PH", "Lista", "Sklep", "Cel zł/100ml", "Min. spadek", "Aktywny", "Ostatnie trafienie"]
        )
        self._alerts_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._alerts_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._alerts_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._alerts_table.setSortingEnabled(True)
        self._alerts_table.verticalHeader().setVisible(False)
        ah = self._alerts_table.horizontalHeader()
        ah.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._alerts_table.itemDoubleClicked.connect(lambda _it: self._on_load_alert_into_form())
        self._alerts_table.itemSelectionChanged.connect(self._update_alert_buttons)
        bind_table_delete_shortcut(self._alerts_table, self._on_delete_alert_from_tab)
        al.addWidget(self._alerts_table, 1)
        self._alerts_empty_lbl = QLabel("")
        self._alerts_empty_lbl.setProperty("muted", True)
        self._alerts_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._alerts_empty_lbl.setWordWrap(True)
        self._alerts_empty_lbl.hide()
        al.addWidget(self._alerts_empty_lbl)

        a_btns = QHBoxLayout()
        self._btn_edit_alert = QPushButton("✏️ Edytuj w formularzu")
        self._btn_edit_alert.clicked.connect(self._on_load_alert_into_form)
        self._btn_toggle_alert = QPushButton("⏯ Włącz / Wyłącz zaznaczone")
        self._btn_toggle_alert.clicked.connect(self._on_toggle_alert_enabled)
        self._btn_del_alert = QPushButton("🗑 Usuń zaznaczone")
        self._btn_del_alert.setProperty("variant", "danger")
        self._btn_del_alert.clicked.connect(self._on_delete_alert_from_tab)
        self._btn_undo_del = QPushButton("↩ Cofnij usunięcie")
        self._btn_undo_del.setToolTip("Przywraca ostatnio usunięte reguły alertów (Ctrl+Z)")
        self._btn_undo_del.setEnabled(False)
        self._btn_undo_del.clicked.connect(self._on_undo_delete_alert)
        btn_bulk_wl = QPushButton("🔔 Alert dla całej Listy Życzeń")
        btn_bulk_wl.setToolTip("Dodaje regułę spadku cenowego (z pola „spadek ≥ %”) dla pozycji z Listy Życzeń bez alertu")
        btn_bulk_wl.clicked.connect(self._on_bulk_add_wishlist_alerts)
        a_btns.addWidget(self._btn_edit_alert)
        a_btns.addWidget(self._btn_toggle_alert)
        a_btns.addWidget(self._btn_del_alert)
        a_btns.addWidget(self._btn_undo_del)
        self._btn_jump_alert: QPushButton | None = None
        if self._on_jump is not None:
            self._btn_jump_alert = QPushButton("👁 Pokaż zapach")
            self._btn_jump_alert.clicked.connect(self._on_jump_from_alerts_tab)
            a_btns.addWidget(self._btn_jump_alert)
        self._btn_cart_alert: QPushButton | None = None
        if self._on_send_to_cart is not None:
            self._btn_cart_alert = QPushButton("🛒 Do Koszyka")
            self._btn_cart_alert.clicked.connect(self._on_cart_from_alerts_tab)
            a_btns.addWidget(self._btn_cart_alert)
        self._btn_copy_alerts = QPushButton("📋 Kopiuj alerty")
        self._btn_copy_alerts.clicked.connect(self._on_copy_alerts_tab)
        a_btns.addWidget(self._btn_copy_alerts)
        a_btns.addStretch()
        a_btns.addWidget(btn_bulk_wl)
        al.addLayout(a_btns)
        self._update_alert_buttons()
        self._tabs.addTab(t_alerts, "🔔 Wszystkie alerty")

        root.addWidget(self._tabs, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _refill_perf_combo(self, query: str) -> None:
        prev_pid = self._perf_combo.currentData()
        inc, exc = parse_search_query(query)
        self._perf_combo.clear()
        for p in self._watched:
            if p.id is None:
                continue
            list_lbl = _LIST_LABELS_PL.get(p.list_type, p.list_type)
            hay = normalize_search_text(f"{p.display_title} {p.brand} {list_lbl}")
            if any(tok not in hay for tok in inc) or any(tok in hay for tok in exc):
                continue
            self._perf_combo.addItem(f"{p.display_title} ({list_lbl})", int(p.id))
        if isinstance(prev_pid, int):
            idx = self._perf_combo.findData(prev_pid)
            if idx >= 0:
                self._perf_combo.setCurrentIndex(idx)

    def _clear_temp_alert_combo_item(self) -> None:
        if self._temp_alert_idx is not None and 0 <= self._temp_alert_idx < self._perf_combo.count():
            self._perf_combo.removeItem(self._temp_alert_idx)
        self._temp_alert_idx = None

    def _reset_alert_form(self) -> None:
        self._editing_alert_pid = None
        self._clear_temp_alert_combo_item()
        self._perf_combo.setEnabled(True)
        self._perf_search.setEnabled(True)
        self._btn_save_alert.setText("🔔 Zapisz alert")
        self._btn_cancel_alert_edit.hide()
        self._target_spin.setValue(0.0)
        self._drop_spin.setValue(10.0)

    def _on_save_alert(self) -> None:
        pid = self._perf_combo.currentData()
        if self._editing_alert_pid is not None:
            pid = self._editing_alert_pid
        if not isinstance(pid, int):
            return
        tgt = float(self._target_spin.value())
        new_drop = float(self._drop_spin.value())
        existing_rule = next((r for r in self._all_alerts if int(r.perfume_id) == int(pid)), None)
        keep_enabled = True
        if self._editing_alert_pid is not None and int(pid) == self._editing_alert_pid:
            if existing_rule is not None:
                keep_enabled = bool(existing_rule.enabled)
        elif existing_rule is not None:
            p = self._watched_by_id.get(int(pid)) or self._db.get_perfume(int(pid))
            title = p.display_title if p is not None else f"ID {pid}"
            extra = (
                "\nReguła była wyłączona — po nadpisaniu zostanie ponownie włączona."
                if not existing_rule.enabled
                else ""
            )
            reply = show_plain_message(
                self,
                "Nadpisać istniejący alert?",
                f"Dla „{title}” istnieje już reguła alertu "
                f"(cel: {existing_rule.target_per_100ml or 0:.2f} zł/100ml, spadek ≥ {existing_rule.min_drop_pct:.1f}%)."
                f"{extra}\n\nCzy nadpisać ją nowymi wartościami?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._db.upsert_price_alert(
            pid,
            target_per_100ml=tgt if tgt > 0 else None,
            min_drop_pct=new_drop,
            enabled=keep_enabled,
        )
        self._reset_alert_form()
        self._refresh(mark_triggered=False)

    def _selected_deal_row_data(self) -> tuple[int | None, int | None]:
        row = self._table.currentRow()
        if row < 0:
            return None, None
        it = self._table.item(row, 0)
        if it is None:
            return None, None
        pid = it.data(Qt.ItemDataRole.UserRole)
        sp_pid = it.data(Qt.ItemDataRole.UserRole + 1)
        return (
            int(pid) if isinstance(pid, int) else None,
            int(sp_pid) if isinstance(sp_pid, int) else None,
        )

    def _update_deal_buttons(self) -> None:
        pid, sp_pid = self._selected_deal_row_data()
        has_sel = pid is not None or bool(self._selected_deal_rows_data())
        if hasattr(self, "_btn_jump_deal"):
            self._btn_jump_deal.setEnabled(pid is not None and self._on_jump is not None)
        if hasattr(self, "_btn_edit_deal_alert"):
            self._btn_edit_deal_alert.setEnabled(pid is not None)
        if hasattr(self, "_btn_rm_deal_alert"):
            self._btn_rm_deal_alert.setEnabled(has_sel)
        self._btn_jump_shop.setEnabled(sp_pid is not None and self._on_jump is not None)
        if hasattr(self, "_btn_cart"):
            self._btn_cart.setEnabled(self._on_send_to_cart is not None and bool(self._visible_hits))
        if hasattr(self, "_btn_copy_deals"):
            self._btn_copy_deals.setEnabled(bool(self._visible_hits))

    def _update_undo_buttons(self) -> None:
        depth = len(self._deleted_alerts_stack)
        lbl = f"↩ Cofnij usunięcie ({depth})" if depth > 1 else "↩ Cofnij usunięcie"
        if hasattr(self, "_btn_undo_del"):
            self._btn_undo_del.setEnabled(depth > 0)
            self._btn_undo_del.setText(lbl)
        if hasattr(self, "_btn_undo_del_tab1"):
            self._btn_undo_del_tab1.setEnabled(depth > 0)
            self._btn_undo_del_tab1.setText(f"↩ Cofnij ({depth})" if depth > 1 else "↩ Cofnij")

    def _on_undo_shortcut(self) -> None:
        fw = self.focusWidget()
        if isinstance(fw, QLineEdit) and fw.isUndoAvailable():
            fw.undo()
            return
        self._on_undo_delete_alert()

    def _on_undo_delete_alert(self) -> None:
        if not self._deleted_alerts_stack:
            return
        batch = self._deleted_alerts_stack.pop()
        if isinstance(batch, tuple) and len(batch) == 2 and batch[0] == "bulk_add":
            for pid in batch[1]:
                self._db.delete_price_alert(int(pid))
            self._update_undo_buttons()
            self._refresh(mark_triggered=False)
            return
        for rule in batch:
            self._db.upsert_price_alert(
                int(rule.perfume_id),
                target_per_100ml=rule.target_per_100ml,
                min_drop_pct=float(rule.min_drop_pct),
                enabled=bool(rule.enabled),
            )
            if rule.last_triggered_at:
                self._db.mark_price_alert_triggered(int(rule.perfume_id), str(rule.last_triggered_at))
        self._update_undo_buttons()
        self._refresh(mark_triggered=False)

    def _selected_alerts(self) -> list[PriceAlertRule]:
        sm = self._alerts_table.selectionModel()
        if sm is None:
            return []
        out: list[PriceAlertRule] = []
        for row in sorted({idx.row() for idx in sm.selectedRows()}):
            it = self._alerts_table.item(row, 0)
            rule = it.data(Qt.ItemDataRole.UserRole + 1) if it is not None else None
            if isinstance(rule, PriceAlertRule):
                out.append(rule)
        return out

    def _selected_alert(self) -> PriceAlertRule | None:
        row = self._alerts_table.currentRow()
        if row >= 0:
            it = self._alerts_table.item(row, 0)
            rule = it.data(Qt.ItemDataRole.UserRole + 1) if it is not None else None
            if isinstance(rule, PriceAlertRule):
                return rule
        sel = self._selected_alerts()
        return sel[0] if sel else None

    def _confirm_delete_alert(self, pid: int) -> bool:
        p = self._watched_by_id.get(pid)
        title = p.display_title if p is not None else f"ID {pid}"
        reply = show_plain_message(
            self,
            "Usuń alert cenowy",
            f"Usunąć regułę alertu dla „{title}”?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _selected_deal_rows_data(self) -> list[tuple[int | None, int | None]]:
        sm = self._table.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}) if sm is not None else []
        if not rows and self._table.currentRow() >= 0:
            rows = [self._table.currentRow()]
        out: list[tuple[int | None, int | None]] = []
        for row in rows:
            it = self._table.item(row, 0)
            if it is None:
                continue
            pid = it.data(Qt.ItemDataRole.UserRole)
            sp_pid = it.data(Qt.ItemDataRole.UserRole + 1)
            out.append((int(pid) if isinstance(pid, int) else None, int(sp_pid) if isinstance(sp_pid, int) else None))
        return out

    def _on_edit_deal_alert_from_tab1(self) -> None:
        pid, _sp = self._selected_deal_row_data()
        if pid is None:
            return
        rule = next((r for r in self._all_alerts if int(r.perfume_id) == int(pid)), None)
        if rule is None:
            idx = self._perf_combo.findData(int(pid))
            if idx < 0 and self._perf_search.text():
                self._perf_search.clear()
                idx = self._perf_combo.findData(int(pid))
            if idx >= 0:
                self._perf_combo.setCurrentIndex(idx)
            return
        self._load_rule_into_form(rule)

    def _on_delete_alert(self) -> None:
        rows_data = self._selected_deal_rows_data()
        existing_pids = {int(r.perfume_id) for r in self._all_alerts}
        pids = list(dict.fromkeys(pid for pid, _sp in rows_data if pid is not None))
        if not pids:
            return
        rule_pids = [pid for pid in pids if pid in existing_pids]
        if not rule_pids:
            show_plain_message(
                self,
                "Brak ręcznej reguły alertu",
                "Ta okazja została wykryta automatycznie (np. ATL, spadek względem średniej lub tańsza oferta w sklepie) "
                "i nie ma zapisanej ręcznej reguły alertu do usunięcia.",
                icon=QMessageBox.Icon.Information,
            )
            return
        if len(rule_pids) == 1:
            if not self._confirm_delete_alert(rule_pids[0]):
                return
        else:
            reply = show_plain_message(
                self,
                "Usuń alerty cenowe",
                f"Usunąć {len(rule_pids)} zaznaczone reguły alertów cenowych?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        by_pid = {int(r.perfume_id): r for r in self._all_alerts}
        deleted_rules: list[PriceAlertRule] = []
        for pid in rule_pids:
            if pid in by_pid:
                deleted_rules.append(by_pid[pid])
            self._db.delete_price_alert(pid)
            if self._editing_alert_pid == pid:
                self._reset_alert_form()
        if deleted_rules:
            self._deleted_alerts_stack.append(deleted_rules)
            self._update_undo_buttons()
        self._refresh(mark_triggered=False)

    def _on_delete_alert_from_tab(self, *, confirm: bool = True) -> None:
        rules = self._selected_alerts()
        if not rules:
            single = self._selected_alert()
            rules = [single] if single is not None else []
        if not rules:
            return
        if confirm:
            if len(rules) == 1:
                if not self._confirm_delete_alert(int(rules[0].perfume_id)):
                    return
            else:
                reply = show_plain_message(
                    self,
                    "Usuń alerty cenowe",
                    f"Usunąć {len(rules)} zaznaczone reguły alertów?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
        deleted_rules: list[PriceAlertRule] = []
        for rule in rules:
            self._db.delete_price_alert(int(rule.perfume_id))
            deleted_rules.append(rule)
            if self._editing_alert_pid == int(rule.perfume_id):
                self._reset_alert_form()
        if deleted_rules:
            self._deleted_alerts_stack.append(deleted_rules)
            self._update_undo_buttons()
        self._refresh(mark_triggered=False)

    def _on_load_alert_into_form(self) -> None:
        rule = self._selected_alert()
        if rule is None:
            return
        self._load_rule_into_form(rule)

    def _load_rule_into_form(self, rule: PriceAlertRule) -> None:
        self._clear_temp_alert_combo_item()
        target_pid = int(rule.perfume_id)
        if self._perf_combo.findData(target_pid) < 0 and self._perf_search.text():
            self._perf_search.clear()
        idx = self._perf_combo.findData(target_pid)
        if idx < 0:
            self._temp_alert_idx = self._perf_combo.count()
            db_p = self._db.get_perfume(target_pid)
            lbl = db_p.display_title if db_p is not None else f"[archiwum] ID {target_pid}"
            self._perf_combo.addItem(lbl, target_pid)
            idx = self._temp_alert_idx
        self._perf_combo.setCurrentIndex(idx)
        self._perf_combo.setEnabled(False)
        self._perf_search.setEnabled(False)
        self._editing_alert_pid = target_pid
        self._btn_save_alert.setText("💾 Aktualizuj alert")
        self._btn_cancel_alert_edit.show()
        self._target_spin.setValue(float(rule.target_per_100ml or 0.0))
        self._drop_spin.setValue(max(1.0, float(rule.min_drop_pct)))

    def _on_jump_from_alerts_tab(self) -> None:
        if self._on_jump is None:
            return
        rule = self._selected_alert()
        if rule is not None:
            self._on_jump(int(rule.perfume_id))
            self.accept()

    def _update_alert_buttons(self) -> None:
        has_sel = bool(self._selected_alerts()) or self._selected_alert() is not None
        if hasattr(self, "_btn_edit_alert"):
            self._btn_edit_alert.setEnabled(has_sel)
        if hasattr(self, "_btn_toggle_alert"):
            self._btn_toggle_alert.setEnabled(has_sel)
        if hasattr(self, "_btn_del_alert"):
            self._btn_del_alert.setEnabled(has_sel)
        if getattr(self, "_btn_jump_alert", None) is not None:
            self._btn_jump_alert.setEnabled(has_sel)
        if getattr(self, "_btn_cart_alert", None) is not None:
            self._btn_cart_alert.setEnabled(has_sel)
        if hasattr(self, "_btn_copy_alerts"):
            self._btn_copy_alerts.setEnabled(self._alerts_table.rowCount() > 0)

    def _on_cart_from_alerts_tab(self) -> None:
        if self._on_send_to_cart is None:
            return
        rules = self._selected_alerts()
        if not rules:
            single = self._selected_alert()
            rules = [single] if single is not None else []
        ids: set[int] = set()
        for r in rules:
            pid = int(r.perfume_id)
            p = self._watched_by_id.get(pid) or self._db.get_perfume(pid)
            if p is not None and p.list_type == "owned":
                continue
            ids.add(pid)
        if not ids:
            self._summary_lbl.setText("ℹ Wybrane alerty dotyczą już posiadanych perfum — brak pozycji do Koszyka.")
            return
        self._on_send_to_cart(ids)
        self.accept()

    def _on_copy_alerts_tab(self) -> None:
        from src.ui.widgets import copy_text_with_button_feedback  # noqa: PLC0415

        sel_rows = (
            sorted(
                {
                    idx.row()
                    for idx in self._alerts_table.selectionModel().selectedRows()
                    if not self._alerts_table.isRowHidden(idx.row())
                }
            )
            if self._alerts_table.selectionModel()
            else []
        )
        rows_to_copy = (
            sel_rows
            if sel_rows
            else [r for r in range(self._alerts_table.rowCount()) if not self._alerts_table.isRowHidden(r)]
        )
        col_count = self._alerts_table.columnCount()
        headers = [
            (hdr.text().strip() if (hdr := self._alerts_table.horizontalHeaderItem(c)) is not None else "")
            for c in range(col_count)
        ]
        lines = [" | ".join(headers)]
        for r in rows_to_copy:
            vals = [self._alerts_table.item(r, c).text() if self._alerts_table.item(r, c) else "" for c in range(col_count)]
            lines.append(" | ".join(vals))
        if len(lines) > 1:
            copy_text_with_button_feedback(
                self._btn_copy_alerts,
                "\n".join(lines),
                feedback_text=f"✓ Skopiowano ({len(lines) - 1})",
                reset_text="📋 Kopiuj alerty",
            )

    def _on_toggle_alert_enabled(self) -> None:
        rules = self._selected_alerts()
        if not rules:
            single = self._selected_alert()
            rules = [single] if single is not None else []
        if not rules:
            return
        prev_rules = list(rules)
        for rule in rules:
            self._db.upsert_price_alert(
                int(rule.perfume_id),
                target_per_100ml=rule.target_per_100ml,
                min_drop_pct=float(rule.min_drop_pct),
                enabled=not rule.enabled,
            )
        self._deleted_alerts_stack.append(prev_rules)
        self._update_undo_buttons()
        self._refresh(mark_triggered=False)

    def _on_bulk_add_wishlist_alerts(self, *, confirm: bool = True) -> None:
        existing_pids = {int(a.perfume_id) for a in self._all_alerts}
        wl_missing = [
            p for p in self._watched if p.id is not None and p.list_type == "wishlist" and int(p.id) not in existing_pids
        ]
        if not wl_missing:
            show_plain_message(
                self,
                "Brak nowych pozycji",
                "Wszystkie perfumy z Listy Życzeń mają już utworzone alerty cenowe.",
                icon=QMessageBox.Icon.Information,
            )
            return
        drop_pct = float(self._drop_spin.value())
        if confirm:
            reply = show_plain_message(
                self,
                "Alert dla całej Listy Życzeń",
                f"Utworzyć alert spadku ≥ {drop_pct:.1f}% dla {len(wl_missing)} pozycji z Listy Życzeń bez reguły?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        added_pids: list[int] = []
        for p in wl_missing:
            self._db.upsert_price_alert(int(p.id), target_per_100ml=None, min_drop_pct=drop_pct, enabled=True)  # type: ignore[arg-type]
            if p.id is not None:
                added_pids.append(int(p.id))
        if added_pids:
            self._deleted_alerts_stack.append(("bulk_add", added_pids))  # type: ignore[arg-type]
            self._update_undo_buttons()
        self._refresh(mark_triggered=False)

    def _on_send_to_cart_clicked(self) -> None:
        if self._on_send_to_cart is None:
            return
        ids: set[int] = set()
        owned_ids = {int(p.id) for p in self._watched if p.id is not None and p.list_type == "owned"}
        sel_rows = self._selected_deal_rows_data()
        if sel_rows:
            for pid, sp_pid in sel_rows:
                # Preferuj konkretną tańszą ofertę sklepową zamiast podwójnie dodawać ten sam zapach do koszyka
                if sp_pid is not None:
                    ids.add(sp_pid)
                elif pid is not None and pid not in owned_ids:
                    ids.add(pid)
        else:
            pid, sp_pid = self._selected_deal_row_data()
            if pid is not None or sp_pid is not None:
                if sp_pid is not None:
                    ids.add(sp_pid)
                elif pid is not None and pid not in owned_ids:
                    ids.add(pid)
            else:
                for h in self._visible_hits:
                    if h.cheaper_shop_perfume_id is not None:
                        ids.add(int(h.cheaper_shop_perfume_id))
                    elif h.perfume.id is not None and h.perfume.list_type != "owned":
                        ids.add(int(h.perfume.id))
        if ids:
            self._on_send_to_cart(ids)
            self.accept()
        else:
            self._summary_lbl.setText("ℹ Koszyk obsługuje pozycje z Listy Życzeń i Sklepów (brak pasujących ofert do dodania).")

    def _on_copy_deals(self) -> None:
        if not self._visible_hits:
            return
        rows_data = self._selected_deal_rows_data()
        hits_to_copy = self._visible_hits
        if len(rows_data) >= 1:
            sel_pids = {pid for pid, _sp in rows_data if pid is not None}
            sel_hits = [h for h in self._visible_hits if h.perfume.id is not None and int(h.perfume.id) in sel_pids]
            if sel_hits:
                hits_to_copy = sel_hits
        lines: list[str] = []
        for idx, h in enumerate(hits_to_copy, start=1):
            cur_s = f"{h.current_per_100ml:.0f} zł/100ml" if h.current_per_100ml else "brak ceny PH"
            drop_s = f" ({h.drop_vs_avg_pct:.1f}% vs śr.)" if h.drop_vs_avg_pct is not None else ""
            reasons = " · ".join(h.reasons)
            lines.append(f"{idx}. {h.perfume.display_title} — {cur_s}{drop_s}" + (f" [{reasons}]" if reasons else ""))
        copy_text_with_button_feedback(
            self._btn_copy_deals,
            "\n".join(lines),
            feedback_text=f"✓ Skopiowano ({len(lines)})",
            reset_text="📋 Kopiuj okazje",
        )

    def _on_jump_clicked(self) -> None:
        pid, _sp = self._selected_deal_row_data()
        if pid is not None and self._on_jump is not None:
            self._on_jump(pid)
            self.accept()

    def _on_jump_shop_clicked(self) -> None:
        _pid, sp_pid = self._selected_deal_row_data()
        if sp_pid is not None and self._on_jump is not None:
            self._on_jump(sp_pid)
            self.accept()

    def _on_scan_clicked(self) -> None:
        if self._on_scan is None:
            return
        alert_pids = {int(a.perfume_id) for a in self._db.list_price_alerts(enabled_only=True)}
        targets = [p for p in self._watched if p.id is not None and (int(p.id) in alert_pids or p.perfumehub_url)]
        self._on_scan(targets or list(self._watched))
        self.accept()

    def _render_deals_table(self) -> None:
        mode = str(self._deal_filter.currentData() or "all")
        inc, exc = parse_search_query(self._deal_search.text()) if hasattr(self, "_deal_search") else ([], [])
        rows = []
        for h in self._all_hits:
            if mode == "wishlist" and h.perfume.list_type != "wishlist":
                continue
            if mode == "owned" and h.perfume.list_type != "owned":
                continue
            if mode == "target" and not any("Osiągnięto cel" in rs for rs in h.reasons):
                continue
            if mode == "atl" and not h.is_atl:
                continue
            if mode == "shop" and h.cheaper_shop_perfume_id is None:
                continue
            if inc or exc:
                hay = normalize_search_text(f"{h.perfume.display_title} {h.perfume.brand} {' '.join(h.reasons)}")
                if any(tok not in hay for tok in inc) or any(tok in hay for tok in exc):
                    continue
            rows.append(h)

        self._visible_hits = rows
        was_sorting = self._table.isSortingEnabled()
        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(rows))
        for r, h in enumerate(rows):
            it_n = QTableWidgetItem(h.perfume.display_title)
            if h.perfume.id is not None:
                it_n.setData(Qt.ItemDataRole.UserRole, int(h.perfume.id))
            if h.cheaper_shop_perfume_id is not None:
                it_n.setData(Qt.ItemDataRole.UserRole + 1, int(h.cheaper_shop_perfume_id))
            self._table.setItem(r, 0, it_n)
            self._table.setItem(
                r,
                1,
                _NumericSortItem(
                    f"{h.current_per_100ml:.0f} zł" if h.current_per_100ml else "—",
                    float(h.current_per_100ml) if h.current_per_100ml else None,
                ),
            )
            self._table.setItem(
                r,
                2,
                _NumericSortItem(
                    f"{h.target_per_100ml:.2f} zł" if h.target_per_100ml else "—",
                    float(h.target_per_100ml) if h.target_per_100ml else None,
                ),
            )
            self._table.setItem(
                r,
                3,
                _NumericSortItem(
                    f"{h.drop_vs_avg_pct:.1f}%" if h.drop_vs_avg_pct is not None else "—",
                    float(h.drop_vs_avg_pct) if h.drop_vs_avg_pct is not None else None,
                ),
            )
            self._table.setItem(r, 4, QTableWidgetItem(" · ".join(h.reasons)))
        self._table.setSortingEnabled(was_sorting)
        if hasattr(self, "_deals_empty_lbl"):
            if not rows:
                if self._all_hits:
                    self._deals_empty_lbl.setText("Brak okazji pasujących do wybranych filtrów.")
                else:
                    self._deals_empty_lbl.setText("Brak wykrytych okazji cenowych — zeskanuj ceny lub dodaj alert powyżej.")
                self._deals_empty_lbl.show()
            else:
                self._deals_empty_lbl.hide()
        self._update_deal_buttons()

    def _render_alerts_table(self) -> None:
        inc, exc = parse_search_query(self._alerts_search.text()) if hasattr(self, "_alerts_search") else ([], [])
        status_mode = str(self._alerts_status_flt.currentData() or "all") if hasattr(self, "_alerts_status_flt") else "all"
        shown = []
        for rule in self._all_alerts:
            if status_mode == "enabled" and not rule.enabled:
                continue
            if status_mode == "disabled" and rule.enabled:
                continue
            p = self._watched_by_id.get(int(rule.perfume_id))
            if p is None:
                p = self._db.get_perfume(int(rule.perfume_id))
                if p is not None:
                    self._watched_by_id[int(rule.perfume_id)] = p
            title = p.display_title if p is not None else f"ID {rule.perfume_id}"
            if inc or exc:
                hay = normalize_search_text(f"{title} {p.brand if p else ''}")
                if any(tok not in hay for tok in inc) or any(tok in hay for tok in exc):
                    continue
            shown.append((rule, title))
        was_sorting = self._alerts_table.isSortingEnabled()
        self._alerts_table.setSortingEnabled(False)
        self._alerts_table.setRowCount(len(shown))
        hits_by_pid = {int(h.perfume.id): h for h in self._all_hits if h.perfume.id is not None}
        for r, (rule, title) in enumerate(shown):
            it_n = QTableWidgetItem(title)
            it_n.setData(Qt.ItemDataRole.UserRole, int(rule.perfume_id))
            it_n.setData(Qt.ItemDataRole.UserRole + 1, rule)
            p_obj = self._watched_by_id.get(int(rule.perfume_id))
            ph_now = effective_perfumehub_price_per_100ml(p_obj.metrics) if p_obj is not None else None
            list_lbl = {"owned": "Kolekcja", "wishlist": "Życzenia", "shop": "Sklep"}.get(
                p_obj.list_type if p_obj is not None else "", "—"
            )
            hit_obj = hits_by_pid.get(int(rule.perfume_id))
            shop_hint = (hit_obj.cheaper_shop_hint if hit_obj is not None else "") or (
                p_obj.shop_name if (p_obj is not None and p_obj.list_type == "shop") else "—"
            )
            self._alerts_table.setItem(r, 0, it_n)
            self._alerts_table.setItem(
                r,
                1,
                _NumericSortItem(f"{ph_now:.0f} zł" if ph_now else "—", float(ph_now) if ph_now else None),
            )
            self._alerts_table.setItem(r, 2, QTableWidgetItem(list_lbl))
            self._alerts_table.setItem(r, 3, QTableWidgetItem(shop_hint))
            self._alerts_table.setItem(
                r,
                4,
                _NumericSortItem(
                    f"{rule.target_per_100ml:.2f} zł" if rule.target_per_100ml else "—",
                    float(rule.target_per_100ml) if rule.target_per_100ml else None,
                ),
            )
            self._alerts_table.setItem(r, 5, _NumericSortItem(f"{rule.min_drop_pct:.1f}%", float(rule.min_drop_pct)))
            self._alerts_table.setItem(r, 6, QTableWidgetItem("✓ Tak" if rule.enabled else "✕ Nie"))
            last_hit = (rule.last_triggered_at or "").replace("T", " ")[:16] or "—"
            self._alerts_table.setItem(r, 7, QTableWidgetItem(last_hit))
        self._alerts_table.setSortingEnabled(was_sorting)
        if hasattr(self, "_alerts_empty_lbl"):
            if not shown:
                if self._all_alerts:
                    self._alerts_empty_lbl.setText("Brak alertów pasujących do wyszukiwania lub wybranego statusu.")
                else:
                    self._alerts_empty_lbl.setText("Brak zapisanych alertów cenowych — dodaj regułę w formularzu powyżej.")
                self._alerts_empty_lbl.show()
            else:
                self._alerts_empty_lbl.hide()
        self._update_alert_buttons()

    def _refresh(self, *, mark_triggered: bool = False) -> None:
        self._all_alerts = self._db.list_price_alerts(enabled_only=False)
        enabled_alerts = [a for a in self._all_alerts if a.enabled]
        muted_pids = {int(a.perfume_id) for a in self._all_alerts if not a.enabled}
        # Nie filtruj wstępnie powyżej najniższego skonfigurowanego progu (np. 2%)
        min_drop_query = min([5.0, *(abs(float(a.min_drop_pct)) for a in enabled_alerts)])
        drops = self._db.list_price_drops(min_drop_pct=min_drop_query)
        self._all_hits = evaluate_watchlist_deals(
            self._watched,
            alerts=enabled_alerts,
            drops_vs_avg=drops,
            list_history_cb=lambda pid: self._db.list_price_history(pid, limit=30),
            shop_perfumes=self._shop_perfumes,
            muted_pids=muted_pids,
        )
        if mark_triggered:
            enabled_pids = {int(a.perfume_id) for a in enabled_alerts}
            if enabled_pids:
                now_iso = utc_now_iso()
                changed = False
                for h in self._all_hits:
                    if h.perfume.id is not None and int(h.perfume.id) in enabled_pids:
                        self._db.mark_price_alert_triggered(int(h.perfume.id), now_iso)
                        changed = True
                if changed:
                    self._all_alerts = self._db.list_price_alerts(enabled_only=False)

        self._summary_lbl.setText(
            f"Zapisane alerty: {len(self._all_alerts)} (aktywne: {len(enabled_alerts)})  ·  "
            f"Wykryte okazje: {len(self._all_hits)}"
        )
        self._tabs.setTabText(0, f"🔥 Wykryte okazje ({len(self._all_hits)})")
        self._tabs.setTabText(1, f"🔔 Wszystkie alerty ({len(self._all_alerts)})")
        self._render_deals_table()
        self._render_alerts_table()
