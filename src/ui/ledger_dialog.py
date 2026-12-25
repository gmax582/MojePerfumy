"""Dialog Księgi Transakcji, śledzenia paczek w drodze, Cost-Per-Wear i prognozy zużycia flakonów."""

from __future__ import annotations

import csv
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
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
from src.db_transactions_mixin import LedgerTransaction
from src.ledger_analytics import DEFAULT_SPRAYS_PER_WEAR, compute_ledger_summary
from src.models import Perfume, Shop, parse_price_pln, parse_volume_ml
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format, show_plain_message

_TX_TYPE_LABELS = {
    "buy": "🛒 Zakup",
    "sell": "💸 Sprzedaż",
    "shipping": "📦 Wysyłka / szkło",
    "gift_in": "🎁 Prezent (otrzym.)",
    "gift_out": "🎀 Prezent (oddany)",
}
_TX_STATUS_LABELS = {
    "ordered": "🚚 W drodze",
    "delivered": "📬 Dostarczona",
    "completed": "✓ Zakończona",
}


class _NumericSortItem(QTableWidgetItem):
    """Element tabeli sortujący po wartości liczbowej; None ('—') trafia zawsze na koniec."""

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


class LedgerDialog(QDialog):
    """Księga finansowa kolekcji: transakcje, paczki w drodze oraz Cost-Per-Wear / Burn-Rate."""

    def __init__(
        self,
        db: PerfumeDatabase,
        owned_perfumes: Sequence[Perfume],
        shops: Sequence[Shop] = (),
        *,
        wishlist_perfumes: Sequence[Perfume] = (),
        initial_perfume_id: int | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("💰 Księga Transakcji & Cost-Per-Wear")
        self.resize(980, 660)
        self._db = db
        self._owned = list(owned_perfumes)
        self._wishlist = list(wishlist_perfumes)
        self._shops = list(shops)
        self._on_jump_perfume = on_jump_perfume
        self._palette = palette
        self.collection_changed: bool = False
        self._editing_tx_id: int | None = None
        self._editing_tx_orig: LedgerTransaction | None = None
        self._temp_perf_idx: int | None = None
        self._temp_shop_idx: int | None = None
        self._deleted_batches: list[list[LedgerTransaction]] = []
        self._perfumes_by_id: dict[int, Perfume] = {
            int(p.id): p for p in [*self._owned, *self._wishlist] if p.id is not None
        }
        self._all_txs: list[LedgerTransaction] = []
        self._visible_txs: list[LedgerTransaction] = []
        self._visible_cpw_rows: list[object] = []
        self._build_ui()
        if initial_perfume_id is not None and int(initial_perfume_id) in self._perfumes_by_id:
            target_p = self._perfumes_by_id[int(initial_perfume_id)]
            self._flt_search.setText(target_p.display_title)
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("💰 Księga Transakcji, Paczki w drodze i Koszt za Noszenie")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        self._kpi_lbl = set_plain_text_format(QLabel(""))
        self._kpi_lbl.setWordWrap(True)
        self._kpi_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; background: transparent;")
        self._kpi_filtered_lbl = set_plain_text_format(QLabel(""))
        self._kpi_filtered_lbl.setWordWrap(True)
        self._kpi_filtered_lbl.setProperty("muted", True)
        self._kpi_filtered_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._kpi_filtered_lbl.hide()
        kpi_card = QFrame()
        kpi_card.setProperty("card", "subtle")
        kl = QVBoxLayout(kpi_card)
        kl.setContentsMargins(12, 8, 12, 8)
        kl.setSpacing(2)
        kl.addWidget(self._kpi_lbl)
        kl.addWidget(self._kpi_filtered_lbl)
        root.addWidget(kpi_card)

        self._tabs = QTabWidget()

        # Tab 1: Transakcje
        t_tx = QWidget()
        tl = QVBoxLayout(t_tx)
        tl.setSpacing(8)

        form_row = QHBoxLayout()
        form_row.setSpacing(6)
        self._date_edit = QDateEdit(QDate.currentDate())
        self._date_edit.setCalendarPopup(True)
        self._date_edit.setDisplayFormat("yyyy-MM-dd")
        self._date_edit.setMaximumWidth(115)
        self._type_combo = QComboBox()
        for k, lbl in _TX_TYPE_LABELS.items():
            self._type_combo.addItem(lbl, k)
        self._perf_combo = QComboBox()
        self._perf_combo.setEditable(True)
        self._perf_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._perf_combo.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self._perf_combo.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._perf_combo.addItem("— (pozycja ogólna)", None)
        for p in self._owned:
            if p.id is not None:
                self._perf_combo.addItem(p.display_title, int(p.id))
        for p in self._wishlist:
            if p.id is not None:
                self._perf_combo.addItem(f"[Życzenia] {p.display_title}", int(p.id))
        self._shop_combo = QComboBox()
        self._shop_combo.addItem("— Sklep", None)
        for s in self._shops:
            if s.id is not None:
                self._shop_combo.addItem(s.name, int(s.id))
        self._amt_spin = QDoubleSpinBox()
        self._amt_spin.setRange(0.0, 50_000.0)
        self._amt_spin.setDecimals(2)
        self._amt_spin.setSuffix(" zł")
        self._vol_spin = QDoubleSpinBox()
        self._vol_spin.setRange(0.0, 2000.0)
        self._vol_spin.setDecimals(1)
        self._vol_spin.setSpecialValueText("ml")
        self._vol_spin.setSuffix(" ml")
        self._status_combo = QComboBox()
        for k, lbl in _TX_STATUS_LABELS.items():
            self._status_combo.addItem(lbl, k)
        self._status_combo.setCurrentIndex(2)
        self._batch_edit = QLineEdit()
        self._batch_edit.setPlaceholderText("Batch code")
        self._batch_edit.setMaximumWidth(100)
        self._note_edit = QLineEdit()
        self._note_edit.setPlaceholderText("Nr paczki / notatka...")
        self._btn_save = QPushButton("＋ Dodaj wpis")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.clicked.connect(self._on_submit_form)
        self._btn_cancel_edit = QPushButton("Anuluj")
        self._btn_cancel_edit.clicked.connect(self._reset_form)
        self._btn_cancel_edit.hide()

        form_row.addWidget(self._date_edit)
        form_row.addWidget(self._type_combo)
        form_row.addWidget(self._perf_combo, 1)
        self._btn_prefill_perf = QPushButton("↳ Cena/poj.")
        self._btn_prefill_perf.setToolTip("Uzupełnia kwotę i pojemność z wybranego perfuma")
        self._btn_prefill_perf.clicked.connect(self._on_prefill_from_perfume)
        form_row.addWidget(self._btn_prefill_perf)
        form_row.addWidget(self._amt_spin)
        form_row.addWidget(self._vol_spin)
        form_row.addWidget(self._status_combo)
        tl.addLayout(form_row)

        form_row2 = QHBoxLayout()
        form_row2.addWidget(self._shop_combo)
        form_row2.addWidget(self._batch_edit)
        form_row2.addWidget(self._note_edit, 1)
        form_row2.addWidget(self._btn_cancel_edit)
        form_row2.addWidget(self._btn_save)
        tl.addLayout(form_row2)

        # Pasek filtrów i eksportu
        flt_row = QHBoxLayout()
        flt_row.setSpacing(6)
        self._flt_search = QLineEdit()
        self._flt_search.setClearButtonEnabled(True)
        self._flt_search.setPlaceholderText("🔎 Szukaj (bez diakrytyków, -wyklucz, batch, notatka)...")
        self._flt_search.textChanged.connect(self._apply_tx_filters)
        self._flt_year = QComboBox()
        self._flt_year.addItem("Rok: wszystkie", "")
        self._flt_year.currentIndexChanged.connect(self._apply_tx_filters)
        self._flt_shop = QComboBox()
        self._flt_shop.addItem("Sklep: wszystkie", None)
        for s in self._shops:
            if s.id is not None:
                self._flt_shop.addItem(f"🏪 {s.name}", int(s.id))
        self._flt_shop.currentIndexChanged.connect(self._apply_tx_filters)
        self._flt_type = QComboBox()
        self._flt_type.addItem("Wszystkie typy", "")
        for k, lbl in _TX_TYPE_LABELS.items():
            self._flt_type.addItem(lbl, k)
        self._flt_type.currentIndexChanged.connect(self._apply_tx_filters)
        self._flt_status = QComboBox()
        self._flt_status.addItem("Wszystkie statusy", "")
        for k, lbl in _TX_STATUS_LABELS.items():
            self._flt_status.addItem(lbl, k)
        self._flt_status.currentIndexChanged.connect(self._apply_tx_filters)
        self._chk_csv_comma = QCheckBox("CSV: przecinek PL")
        self._chk_csv_comma.setChecked(self._db.get_setting("export_csv_decimal_comma", "1") == "1")
        self._chk_csv_comma.setToolTip("Zapisuje liczby w CSV z przecinkiem dziesiętnym dla polskiego Excela")
        self._chk_csv_comma.toggled.connect(
            lambda checked: self._db.set_setting("export_csv_decimal_comma", "1" if checked else "0")
        )
        btn_csv = QPushButton("📥 Eksport CSV")
        btn_csv.clicked.connect(self._on_export_csv)
        flt_row.addWidget(self._flt_search, 1)
        flt_row.addWidget(self._flt_year)
        flt_row.addWidget(self._flt_shop)
        flt_row.addWidget(self._flt_type)
        flt_row.addWidget(self._flt_status)
        flt_row.addWidget(self._chk_csv_comma)
        flt_row.addWidget(btn_csv)
        tl.addLayout(flt_row)

        self._tx_table = QTableWidget(0, 8)
        self._tx_table.setHorizontalHeaderLabels(["Data", "Typ", "Perfum", "Sklep", "Kwota", "Poj.", "Status", "Batch / Notatka"])
        self._tx_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tx_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tx_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._tx_table.setSortingEnabled(True)
        self._tx_table.verticalHeader().setVisible(False)
        self._tx_table.itemDoubleClicked.connect(lambda _it: self._on_edit_selected())
        self._tx_table.itemSelectionChanged.connect(self._update_tx_batch_button)
        hh = self._tx_table.horizontalHeader()
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        tl.addWidget(self._tx_table, 1)

        act_row = QHBoxLayout()
        btn_edit = QPushButton("✏️ Edytuj")
        btn_edit.clicked.connect(self._on_edit_selected)
        self._status_apply_combo = QComboBox()
        for k, lbl in _TX_STATUS_LABELS.items():
            self._status_apply_combo.addItem(lbl, k)
        self._status_apply_combo.setCurrentIndex(1)
        btn_set_status = QPushButton("Ustaw status")
        btn_set_status.clicked.connect(self._on_apply_status)
        btn_mark_done = QPushButton("✓ Zakończona")
        btn_mark_done.clicked.connect(self._on_mark_completed)
        btn_receive = QPushButton("📬 Odbierz paczkę")
        btn_receive.setProperty("variant", "primary")
        btn_receive.setToolTip(
            "Oznacza zaznaczone transakcje „W drodze” jako Zakończone, przenosi powiązane zapachy z Życzeń do Kolekcji (100%, cena/pojemność) "
            "i opcjonalnie rejestruje kod partii (batch) w Maceracji."
        )
        btn_receive.clicked.connect(self._on_receive_package)
        self._btn_add_batch_from_tx = QPushButton("🧴 Dodaj batch do Maceracji")
        self._btn_add_batch_from_tx.setToolTip(
            "Zakłada kartę partii w Dzienniku Maceracji z kodu partii i daty zaznaczonej transakcji"
        )
        self._btn_add_batch_from_tx.setEnabled(False)
        self._btn_add_batch_from_tx.clicked.connect(self._on_add_batch_from_tx)
        btn_jump_tx = QPushButton("👁 Pokaż zapach")
        btn_jump_tx.setEnabled(self._on_jump_perfume is not None)
        btn_jump_tx.clicked.connect(self._on_jump_from_tx)
        btn_del = QPushButton("🗑 Usuń wpis")
        btn_del.setProperty("variant", "danger")
        btn_del.clicked.connect(self._on_delete_tx)
        self._btn_undo_del = QPushButton("↩ Cofnij usunięcie")
        self._btn_undo_del.setEnabled(False)
        self._btn_undo_del.clicked.connect(self._on_undo_delete)
        act_row.addWidget(btn_edit)
        act_row.addWidget(self._status_apply_combo)
        act_row.addWidget(btn_set_status)
        act_row.addWidget(btn_mark_done)
        act_row.addWidget(btn_receive)
        act_row.addWidget(self._btn_add_batch_from_tx)
        act_row.addWidget(btn_jump_tx)
        act_row.addWidget(btn_del)
        act_row.addWidget(self._btn_undo_del)
        act_row.addStretch()
        tl.addLayout(act_row)
        self._tabs.addTab(t_tx, "📒 Transakcje i paczki")

        # Tab 2: Cost-Per-Wear & Burn-Rate
        t_cpw = QWidget()
        cl = QVBoxLayout(t_cpw)
        cpw_top = QHBoxLayout()
        self._cpw_search = QLineEdit()
        self._cpw_search.setClearButtonEnabled(True)
        self._cpw_search.setPlaceholderText("🔎 Szukaj perfuma / batcha...")
        self._cpw_search.textChanged.connect(self._apply_cpw_filter)
        cpw_top.addWidget(self._cpw_search, 1)
        cpw_top.addWidget(QLabel("Psików na użycie (do prognozy):"))
        self._sprays_spin = QDoubleSpinBox()
        self._sprays_spin.setRange(1.0, 20.0)
        self._sprays_spin.setSingleStep(0.5)
        try:
            saved_sprays = float(
                self._db.get_setting(
                    self._sprays_setting_key(),
                    self._db.get_setting("ledger_sprays_per_wear", str(DEFAULT_SPRAYS_PER_WEAR)),
                )
            )
        except (TypeError, ValueError):
            saved_sprays = DEFAULT_SPRAYS_PER_WEAR
        self._sprays_spin.setValue(max(1.0, min(20.0, saved_sprays)))
        self._sprays_spin.valueChanged.connect(self._on_sprays_changed)
        cpw_top.addWidget(self._sprays_spin)
        btn_cpw_csv = QPushButton("📥 Eksport CSV")
        btn_cpw_csv.clicked.connect(self._on_export_cpw_csv)
        cpw_top.addWidget(btn_cpw_csv)
        btn_jump_cpw = QPushButton("👁 Pokaż zapach")
        btn_jump_cpw.setEnabled(self._on_jump_perfume is not None)
        btn_jump_cpw.clicked.connect(self._on_jump_from_cpw)
        cpw_top.addWidget(btn_jump_cpw)
        cl.addLayout(cpw_top)

        self._cpw_table = QTableWidget(0, 8)
        self._cpw_table.setHorizontalHeaderLabels(
            ["Perfum", "Koszt netto", "Noszenia", "Koszt / noszenie", "Pozostało ml", "Prognoza (mies.)", "Batch", "Data nabycia"]
        )
        self._cpw_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._cpw_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._cpw_table.setSortingEnabled(True)
        self._cpw_table.verticalHeader().setVisible(False)
        self._cpw_table.itemDoubleClicked.connect(lambda _it: self._on_jump_from_cpw())
        self._cpw_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        cl.addWidget(self._cpw_table, 1)
        self._tabs.addTab(t_cpw, "📊 Cost-Per-Wear i zużycie")

        root.addWidget(self._tabs, 1)

        btns = QHBoxLayout()
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        self._btn_copy_md = QPushButton("📋 Kopiuj raport (MD)")
        self._btn_copy_md.setToolTip("Kopiuje podsumowanie KPI i aktualnie otwartą tabelę jako Markdown")
        self._btn_copy_md.clicked.connect(self._on_copy_markdown_report)
        btns.addWidget(self._btn_copy_md)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _clear_temp_combo_items(self) -> None:
        if self._temp_perf_idx is not None and 0 <= self._temp_perf_idx < self._perf_combo.count():
            self._perf_combo.removeItem(self._temp_perf_idx)
        self._temp_perf_idx = None
        if self._temp_shop_idx is not None and 0 <= self._temp_shop_idx < self._shop_combo.count():
            self._shop_combo.removeItem(self._temp_shop_idx)
        self._temp_shop_idx = None

    def _sprays_setting_key(self) -> str:
        pid = getattr(self._db, "active_profile_id", None)
        return f"ledger_sprays_per_wear_p{int(pid)}" if pid is not None else "ledger_sprays_per_wear"

    def _on_sprays_changed(self, value: float) -> None:
        self._db.set_setting(self._sprays_setting_key(), f"{float(value):.1f}")
        self._refresh()

    def _build_tx_from_form(self) -> LedgerTransaction:
        cur_txt = self._perf_combo.currentText().strip()
        cur_idx = self._perf_combo.currentIndex()
        pid = self._perf_combo.currentData()
        if cur_txt and (cur_idx < 0 or self._perf_combo.itemText(cur_idx).strip() != cur_txt):
            matched_idx = next(
                (
                    i
                    for i in range(self._perf_combo.count())
                    if self._perf_combo.itemText(i).strip().casefold() == cur_txt.casefold()
                ),
                -1,
            )
            if matched_idx >= 0:
                self._perf_combo.setCurrentIndex(matched_idx)
                pid = self._perf_combo.itemData(matched_idx)
            else:
                pid = None
        raw_name = self._perf_combo.currentText()
        for pfx in ("[Życzenia] ", "[archiwum] "):
            if raw_name.startswith(pfx):
                raw_name = raw_name[len(pfx):]
        orig = self._editing_tx_orig
        if pid is not None:
            name_snap = raw_name
        elif orig is not None and orig.perfume_id is None and orig.perfume_name_snapshot:
            note_txt = self._note_edit.text().strip()
            name_snap = orig.perfume_name_snapshot if orig.perfume_name_snapshot != orig.tracking_note else (note_txt or orig.perfume_name_snapshot)
        else:
            name_snap = self._note_edit.text().strip() or "Pozycja ogólna"
        vol_val = float(self._vol_spin.value())
        return LedgerTransaction(
            perfume_id=int(pid) if isinstance(pid, int) else None,
            shop_id=int(self._shop_combo.currentData()) if isinstance(self._shop_combo.currentData(), int) else None,
            perfume_name_snapshot=name_snap,
            tx_type=str(self._type_combo.currentData() or "buy"),
            status=str(self._status_combo.currentData() or "completed"),
            amount_pln=float(self._amt_spin.value()),
            volume_ml=vol_val if vol_val > 0 else None,
            tx_date=self._date_edit.date().toString("yyyy-MM-dd"),
            batch_code=self._batch_edit.text().strip(),
            tracking_note=self._note_edit.text().strip(),
        )

    def _reset_form(self) -> None:
        self._editing_tx_id = None
        self._editing_tx_orig = None
        self._clear_temp_combo_items()
        self._date_edit.setDate(QDate.currentDate())
        self._amt_spin.setValue(0.0)
        self._vol_spin.setValue(0.0)
        self._batch_edit.clear()
        self._note_edit.clear()
        self._perf_combo.setCurrentIndex(0)
        self._shop_combo.setCurrentIndex(0)
        self._type_combo.setCurrentIndex(0)
        self._status_combo.setCurrentIndex(2)
        self._btn_save.setText("＋ Dodaj wpis")
        self._btn_cancel_edit.hide()

    def _on_submit_form(self) -> None:
        tx = self._build_tx_from_form()
        if self._editing_tx_id is not None:
            self._db.update_transaction(self._editing_tx_id, tx)
            self._status_lbl.setText(f"✓ Zaktualizowano wpis #{self._editing_tx_id}")
        else:
            self._db.add_transaction(tx)
            self._status_lbl.setText("✓ Dodano nowy wpis do księgi")
        self._reset_form()
        self._refresh()

    def _on_add_tx(self) -> None:
        self._editing_tx_id = None
        self._on_submit_form()

    def _selected_tx(self) -> LedgerTransaction | None:
        row = self._tx_table.currentRow()
        if row < 0:
            return None
        it = self._tx_table.item(row, 0)
        tx = it.data(Qt.ItemDataRole.UserRole + 1) if it is not None else None
        return tx if isinstance(tx, LedgerTransaction) else None

    def _selected_tx_id(self) -> int | None:
        row = self._tx_table.currentRow()
        if row < 0:
            return None
        it = self._tx_table.item(row, 0)
        val = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        return int(val) if isinstance(val, int) else None

    def _on_edit_selected(self) -> None:
        tx = self._selected_tx()
        if tx is None or tx.id is None:
            return
        self._clear_temp_combo_items()
        self._editing_tx_id = int(tx.id)
        self._editing_tx_orig = tx
        d = QDate.fromString((tx.tx_date or "")[:10], "yyyy-MM-dd")
        if d.isValid():
            self._date_edit.setDate(d)
        t_idx = self._type_combo.findData(tx.tx_type)
        if t_idx >= 0:
            self._type_combo.setCurrentIndex(t_idx)
        if tx.perfume_id is not None:
            p_idx = self._perf_combo.findData(int(tx.perfume_id))
            if p_idx < 0:
                self._temp_perf_idx = self._perf_combo.count()
                self._perf_combo.addItem(f"[archiwum] {tx.perfume_name_snapshot or f'ID {tx.perfume_id}'}", int(tx.perfume_id))
                p_idx = self._temp_perf_idx
            self._perf_combo.setCurrentIndex(p_idx)
        else:
            self._perf_combo.setCurrentIndex(0)
        if tx.shop_id is not None:
            s_idx = self._shop_combo.findData(int(tx.shop_id))
            if s_idx < 0:
                self._temp_shop_idx = self._shop_combo.count()
                self._shop_combo.addItem(f"[archiwum] {tx.shop_name or f'ID {tx.shop_id}'}", int(tx.shop_id))
                s_idx = self._temp_shop_idx
            self._shop_combo.setCurrentIndex(s_idx)
        else:
            self._shop_combo.setCurrentIndex(0)
        self._amt_spin.setValue(float(tx.amount_pln))
        self._vol_spin.setValue(float(tx.volume_ml or 0.0))
        st_idx = self._status_combo.findData(tx.status)
        if st_idx >= 0:
            self._status_combo.setCurrentIndex(st_idx)
        self._batch_edit.setText(tx.batch_code)
        self._note_edit.setText(tx.tracking_note)
        self._btn_save.setText("💾 Zapisz zmiany")
        self._btn_cancel_edit.show()
        self._status_lbl.setText(f"Edycja wpisu #{tx.id} — kliknij „Zapisz zmiany”")

    def _on_prefill_from_perfume(self) -> None:
        pid = self._perf_combo.currentData()
        if not isinstance(pid, int):
            return
        p = self._perfumes_by_id.get(pid)
        if p is None:
            return
        price = parse_price_pln(p.price)
        if price is None or price <= 0:
            price = p.metrics.perfumehub_price_pln
        vol = parse_volume_ml(p.volume)
        if vol is None or vol <= 0:
            vol = p.metrics.perfumehub_volume_ml
        if price is not None and price > 0:
            self._amt_spin.setValue(float(price))
        if vol is not None and vol > 0:
            self._vol_spin.setValue(float(vol))

    def _selected_txs(self) -> list[LedgerTransaction]:
        sm = self._tx_table.selectionModel()
        if sm is not None:
            rows = sorted({idx.row() for idx in sm.selectedRows()})
            out: list[LedgerTransaction] = []
            for row in rows:
                it = self._tx_table.item(row, 0)
                tx = it.data(Qt.ItemDataRole.UserRole + 1) if it is not None else None
                if isinstance(tx, LedgerTransaction):
                    out.append(tx)
            if out:
                return out
        single = self._selected_tx()
        return [single] if single is not None else []

    def _update_undo_button(self) -> None:
        depth = len(self._deleted_batches)
        self._btn_undo_del.setEnabled(depth > 0)
        self._btn_undo_del.setText(f"↩ Cofnij usunięcie ({depth})" if depth > 1 else "↩ Cofnij usunięcie")

    def _on_apply_status(self) -> None:
        txs = [tx for tx in self._selected_txs() if tx.id is not None]
        if not txs:
            return
        status = str(self._status_apply_combo.currentData() or "completed")
        for tx in txs:
            self._db.update_transaction_status(int(tx.id), status)  # type: ignore[arg-type]
        self._status_lbl.setText(f"✓ Zmieniono status ({len(txs)} poz.) na: {_TX_STATUS_LABELS.get(status, status)}")
        self._refresh()

    def _on_mark_completed(self) -> None:
        txs = [tx for tx in self._selected_txs() if tx.id is not None]
        if not txs:
            return
        for tx in txs:
            self._db.update_transaction_status(int(tx.id), "completed")  # type: ignore[arg-type]
        self._status_lbl.setText(f"✓ Oznaczono jako zakończone ({len(txs)} poz.)")
        self._refresh()

    def _on_delete_tx(self, *, confirm: bool = True) -> None:
        txs = [tx for tx in self._selected_txs() if tx.id is not None]
        if not txs:
            return
        if confirm:
            if len(txs) == 1:
                tx0 = txs[0]
                msg = f"Usunąć wpis „{tx0.perfume_name_snapshot}” ({tx0.amount_pln:.2f} zł, {tx0.tx_date})?"
            else:
                msg = f"Usunąć {len(txs)} zaznaczone wpisy z Księgi Transakcji?"
            reply = show_plain_message(
                self,
                "Usuń transakcje",
                msg,
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        deleted: list[LedgerTransaction] = []
        for tx in txs:
            if self._db.delete_transaction(int(tx.id)):  # type: ignore[arg-type]
                deleted.append(tx)
                if self._editing_tx_id == tx.id:
                    self._reset_form()
        if deleted:
            self._deleted_batches.append(deleted)
            self._update_undo_button()
            self._status_lbl.setText(f"🗑 Usunięto {len(deleted)} wpis(ów) (możesz cofnąć)")
            self._refresh()

    def _on_undo_delete(self) -> None:
        if not self._deleted_batches:
            return
        batch = self._deleted_batches.pop()
        for tx in batch:
            self._db.add_transaction(tx)
        self._update_undo_button()
        self._status_lbl.setText(f"↩ Przywrócono {len(batch)} wpis(ów)")
        self._refresh()

    def _update_tx_batch_button(self) -> None:
        if not hasattr(self, "_btn_add_batch_from_tx"):
            return
        tx = self._selected_tx()
        owned_ids = {int(p.id) for p in self._owned if p.id is not None}
        enabled = (
            tx is not None
            and tx.perfume_id is not None
            and int(tx.perfume_id) in owned_ids
            and bool((tx.batch_code or "").strip())
        )
        self._btn_add_batch_from_tx.setEnabled(enabled)

    def _on_add_batch_from_tx(self) -> None:
        from src.db_batches_mixin import BatchRecord  # noqa: PLC0415

        tx = self._selected_tx()
        if tx is None or tx.perfume_id is None:
            return
        code = (tx.batch_code or "").strip()
        if not code:
            self._status_lbl.setText("⚠ Zaznaczona transakcja nie zawiera kodu partii.")
            return
        pid = int(tx.perfume_id)
        owned_ids = {int(p.id) for p in self._owned if p.id is not None}
        if pid not in owned_ids:
            self._status_lbl.setText("⚠ Przenieś najpierw ten zapach do Kolekcji, aby śledzić partię.")
            return
        existing = self._db.list_batch_records(perfume_id=pid)
        if any(b.batch_code.strip().casefold() == code.casefold() for b in existing):
            self._status_lbl.setText(f"ℹ Partia „{code}” istnieje już w Dzienniku Maceracji dla tego zapachu.")
            return
        note = tx.tracking_note.strip() or f"Dodano z Księgi ({tx.tx_date})"
        self._db.add_batch_record(
            BatchRecord(
                perfume_id=pid,
                batch_code=code,
                opened_date=tx.tx_date or "",
                status="resting",
                notes=note,
            )
        )
        self._status_lbl.setText(f"✓ Dodano batch „{code}” do Dziennika Maceracji ({tx.perfume_name_snapshot}).")

    def _build_markdown_report(self) -> str:
        def _md(txt: str) -> str:
            return txt.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()

        lines = ["# Księga Transakcji — Raport", "", f"**KPI:** {self._kpi_lbl.text()}"]
        if hasattr(self, "_kpi_filtered_lbl") and self._kpi_filtered_lbl.isVisible() and self._kpi_filtered_lbl.text().strip():
            lines.append(f"**Filtr:** {self._kpi_filtered_lbl.text()}")
        lines.append("")
        tbl = self._tx_table if self._tabs.currentIndex() == 0 else self._cpw_table
        sec_title = "Transakcje i paczki" if self._tabs.currentIndex() == 0 else "Cost-Per-Wear i zużycie"
        lines.append(f"## {sec_title}")
        cols = tbl.columnCount()
        hdrs = [_md(tbl.horizontalHeaderItem(c).text() if tbl.horizontalHeaderItem(c) is not None else "") for c in range(cols)]
        lines.append("| " + " | ".join(hdrs) + " |")
        lines.append("| " + " | ".join("---" for _ in range(cols)) + " |")
        for r in range(tbl.rowCount()):
            vals = [_md(tbl.item(r, c).text() if tbl.item(r, c) is not None else "") for c in range(cols)]
            lines.append("| " + " | ".join(vals) + " |")
        return "\n".join(lines)

    def _on_copy_markdown_report(self) -> None:
        txt = self._build_markdown_report()
        copy_text_with_button_feedback(
            self._btn_copy_md,
            txt,
            feedback_text="✓ Skopiowano MD",
            reset_text="📋 Kopiuj raport (MD)",
        )
        self._status_lbl.setText("📋 Skopiowano raport Markdown z Księgi Transakcji.")

    def _on_jump_from_tx(self) -> None:
        tx = self._selected_tx()
        if tx is not None and tx.perfume_id is not None and self._on_jump_perfume is not None:
            self._on_jump_perfume(int(tx.perfume_id))
            self.accept()

    def _on_jump_from_cpw(self) -> None:
        row = self._cpw_table.currentRow()
        if row < 0 or self._on_jump_perfume is None:
            return
        it = self._cpw_table.item(row, 0)
        pid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if isinstance(pid, int):
            self._on_jump_perfume(pid)
            self.accept()

    def _on_receive_package(self) -> None:
        from datetime import UTC, datetime  # noqa: PLC0415

        from PySide6.QtWidgets import QInputDialog  # noqa: PLC0415

        from src.db_batches_mixin import BatchRecord  # noqa: PLC0415

        sel = self._selected_txs()
        if not sel:
            self._status_lbl.setText("Zaznacz najpierw transakcję w statusie „W drodze”.")
            return
        eligible = [tx for tx in sel if tx.tx_type == "buy" and tx.status != "completed"]
        skipped = len(sel) - len(eligible)
        if not eligible:
            self._status_lbl.setText("⚠ Odbiór paczki dotyczy wyłącznie zakupów, które nie są jeszcze „Zakończone”.")
            return
        received = 0
        moved_wl = 0
        batches_added = 0
        today_iso = datetime.now(tz=UTC).astimezone().date().isoformat()
        for tx in eligible:
            if tx.id is None:
                continue
            tx.status = "completed"
            note = (tx.tracking_note or "").strip()
            if f"Odebrano {today_iso}" not in note:
                tx.tracking_note = f"{note} · Odebrano {today_iso}".strip(" ·")
            self._db.update_transaction(int(tx.id), tx)
            received += 1
            if tx.perfume_id is not None:
                perf = self._db.get_perfume(int(tx.perfume_id))
                if perf is not None:
                    changed_p = False
                    if perf.list_type == "wishlist":
                        self._db.move_to_list(int(perf.id), "owned")  # type: ignore[arg-type]
                        perf.list_type = "owned"
                        moved_wl += 1
                        self.collection_changed = True
                        if perf.remaining_pct is None:
                            perf.remaining_pct = 100
                            changed_p = True
                        self._wishlist = [w for w in self._wishlist if w.id != perf.id]
                        if not any(o.id == perf.id for o in self._owned):
                            self._owned.append(perf)
                        c_idx = self._perf_combo.findData(int(perf.id))
                        if c_idx >= 0:
                            self._perf_combo.setItemText(c_idx, perf.display_title)
                    if not perf.price and tx.amount_pln > 0:
                        perf.price = f"{tx.amount_pln:.2f} zł"
                        changed_p = True
                    if not perf.volume and tx.volume_ml and tx.volume_ml > 0:
                        perf.volume = f"{tx.volume_ml:g}ml"
                        changed_p = True
                    if changed_p:
                        self._db.update_perfume(perf)
                        self.collection_changed = True
                    if perf.id is not None:
                        self._perfumes_by_id[int(perf.id)] = perf
                        for idx_o, o_item in enumerate(self._owned):
                            if o_item.id == perf.id:
                                self._owned[idx_o] = perf
                                break
                    if not tx.batch_code and len(eligible) == 1:
                        bc, ok = QInputDialog.getText(
                            self,
                            "Kod partii (opcjonalnie)",
                            f"Wpisz kod batch z pudełka dla „{perf.display_title}” (lub zostaw puste):",
                        )
                        if ok and bc.strip():
                            tx.batch_code = bc.strip()
                            self._db.update_transaction(int(tx.id), tx)
                    if tx.batch_code and perf.id is not None:
                        existing = self._db.list_batch_records(perfume_id=int(perf.id))
                        if not any(b.batch_code.casefold() == tx.batch_code.casefold() for b in existing):
                            self._db.add_batch_record(
                                BatchRecord(
                                    perfume_id=int(perf.id),
                                    batch_code=tx.batch_code,
                                    opened_date=today_iso,
                                    notes=f"Odebrano z Księgi ({tx.tx_date})",
                                )
                            )
                            batches_added += 1
        self._update_tx_batch_button()
        self._refresh()
        parts = [f"📬 Odebrano {received} poz."]
        if moved_wl:
            parts.append(f"przeniesiono {moved_wl} do Kolekcji")
        if batches_added:
            parts.append(f"dodano {batches_added} batch")
        if skipped:
            parts.append(f"pominięto {skipped}")
        self._status_lbl.setText(" · ".join(parts))

    @staticmethod
    def _plain_label(label: str) -> str:
        parts = label.split(" ", 1)
        if len(parts) == 2 and not parts[0][0].isalnum():
            return parts[1].strip()
        return label.strip()

    def _on_export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Eksportuj księgę do CSV", "ksiega_transakcji.csv", "CSV (*.csv)")
        if not path:
            return
        out_path = Path(path)
        if out_path.suffix.lower() != ".csv":
            out_path = out_path.with_suffix(".csv")
        use_comma = self._chk_csv_comma.isChecked()
        ordered_txs: list[LedgerTransaction] = []
        for row_idx in range(self._tx_table.rowCount()):
            it0 = self._tx_table.item(row_idx, 0)
            tx_obj = it0.data(Qt.ItemDataRole.UserRole + 1) if it0 is not None else None
            if isinstance(tx_obj, LedgerTransaction):
                ordered_txs.append(tx_obj)
        if not ordered_txs:
            ordered_txs = list(self._visible_txs)
        try:
            with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(["Data", "Typ", "Perfum", "Sklep", "Kwota PLN", "Pojemnosc ml", "Status", "Batch", "Notatka"])
                for tx in ordered_txs:
                    amt_s = f"{tx.amount_pln:.2f}"
                    vol_s = f"{tx.volume_ml:g}" if tx.volume_ml else ""
                    if use_comma:
                        amt_s = amt_s.replace(".", ",")
                        vol_s = vol_s.replace(".", ",")
                    w.writerow(
                        [
                            tx.tx_date,
                            self._plain_label(_TX_TYPE_LABELS.get(tx.tx_type, tx.tx_type)),
                            tx.perfume_name_snapshot,
                            tx.shop_name,
                            amt_s,
                            vol_s,
                            self._plain_label(_TX_STATUS_LABELS.get(tx.status, tx.status)),
                            tx.batch_code,
                            tx.tracking_note,
                        ]
                    )
        except OSError as exc:
            show_plain_message(self, "Błąd eksportu CSV", str(exc), icon=QMessageBox.Icon.Critical)
            return
        self._status_lbl.setText(f"✓ Wyeksportowano {len(ordered_txs)} wpisów do {out_path.name}")

    def _on_export_cpw_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Eksportuj Cost-Per-Wear do CSV", "cost_per_wear.csv", "CSV (*.csv)")
        if not path:
            return
        out_path = Path(path)
        if out_path.suffix.lower() != ".csv":
            out_path = out_path.with_suffix(".csv")
        use_comma = self._chk_csv_comma.isChecked()

        def _fmt(v: float | None, dec: int = 2) -> str:
            if v is None:
                return ""
            s = f"{v:.{dec}f}"
            return s.replace(".", ",") if use_comma else s

        cpw_by_pid = {
            int(cr.perfume.id): cr  # type: ignore[attr-defined]
            for cr in self._visible_cpw_rows
            if getattr(getattr(cr, "perfume", None), "id", None) is not None
        }
        ordered_cpw = []
        for row_idx in range(self._cpw_table.rowCount()):
            it0 = self._cpw_table.item(row_idx, 0)
            pid_val = it0.data(Qt.ItemDataRole.UserRole) if it0 is not None else None
            if isinstance(pid_val, int) and pid_val in cpw_by_pid:
                ordered_cpw.append(cpw_by_pid[pid_val])
        if not ordered_cpw:
            ordered_cpw = list(self._visible_cpw_rows)
        try:
            with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(["Perfum", "Koszt netto PLN", "Noszenia", "Koszt / noszenie PLN", "Pozostało ml", "Prognoza mies.", "Batch", "Data nabycia"])
                for cr in ordered_cpw:
                    w.writerow([
                        cr.perfume.display_title,  # type: ignore[attr-defined]
                        _fmt(cr.basis_price_pln if cr.basis_price_pln > 0 else None, 2),  # type: ignore[attr-defined]
                        cr.wear_count,  # type: ignore[attr-defined]
                        _fmt(cr.cost_per_wear_pln, 2),  # type: ignore[attr-defined]
                        _fmt(cr.remaining_ml, 1),  # type: ignore[attr-defined]
                        _fmt(cr.est_months_left, 1),  # type: ignore[attr-defined]
                        cr.batch_code,  # type: ignore[attr-defined]
                        cr.acquired_date,  # type: ignore[attr-defined]
                    ])
        except OSError as exc:
            show_plain_message(self, "Błąd eksportu CSV", str(exc), icon=QMessageBox.Icon.Critical)
            return
        self._status_lbl.setText(f"✓ Wyeksportowano {len(ordered_cpw)} pozycji CPW do {out_path.name}")

    def _apply_tx_filters(self) -> None:
        inc, exc = parse_search_query(self._flt_search.text())
        f_year = str(self._flt_year.currentData() or "")
        f_shop = self._flt_shop.currentData()
        f_type = str(self._flt_type.currentData() or "")
        f_status = str(self._flt_status.currentData() or "")
        filtered = []
        for tx in self._all_txs:
            if f_year and not (tx.tx_date or "").startswith(f_year):
                continue
            if isinstance(f_shop, int) and tx.shop_id != f_shop:
                continue
            if f_type and tx.tx_type != f_type:
                continue
            if f_status and tx.status != f_status:
                continue
            if inc or exc:
                hay = normalize_search_text(f"{tx.perfume_name_snapshot} {tx.shop_name} {tx.batch_code} {tx.tracking_note} {tx.tx_date}")
                if any(tok not in hay for tok in inc) or any(tok in hay for tok in exc):
                    continue
            filtered.append(tx)
        self._visible_txs = filtered
        was_sorting = self._tx_table.isSortingEnabled()
        self._tx_table.setSortingEnabled(False)
        self._tx_table.setRowCount(len(filtered))
        for r, tx in enumerate(filtered):
            it_dt = QTableWidgetItem(tx.tx_date)
            if tx.id is not None:
                it_dt.setData(Qt.ItemDataRole.UserRole, int(tx.id))
            it_dt.setData(Qt.ItemDataRole.UserRole + 1, tx)
            self._tx_table.setItem(r, 0, it_dt)
            self._tx_table.setItem(r, 1, QTableWidgetItem(_TX_TYPE_LABELS.get(tx.tx_type, tx.tx_type)))
            self._tx_table.setItem(r, 2, QTableWidgetItem(tx.perfume_name_snapshot))
            self._tx_table.setItem(r, 3, QTableWidgetItem(tx.shop_name or "—"))
            self._tx_table.setItem(r, 4, _NumericSortItem(f"{tx.amount_pln:.2f} zł", float(tx.amount_pln)))
            self._tx_table.setItem(
                r,
                5,
                _NumericSortItem(f"{tx.volume_ml:g} ml" if tx.volume_ml else "—", float(tx.volume_ml) if tx.volume_ml else None),
            )
            self._tx_table.setItem(r, 6, QTableWidgetItem(_TX_STATUS_LABELS.get(tx.status, tx.status)))
            extra = " · ".join(x for x in (f"batch:{tx.batch_code}" if tx.batch_code else "", tx.tracking_note) if x)
            self._tx_table.setItem(r, 7, QTableWidgetItem(extra or "—"))
        self._tx_table.setSortingEnabled(was_sorting)
        has_filter = bool(inc or exc or f_year or isinstance(f_shop, int) or f_type or f_status)
        if has_filter:
            f_spent = sum(t.amount_pln for t in filtered if t.tx_type in ("buy", "shipping") and t.status != "ordered")
            f_ordered = sum(t.amount_pln for t in filtered if t.tx_type in ("buy", "shipping") and t.status == "ordered")
            f_rec = sum(t.amount_pln for t in filtered if t.tx_type == "sell")
            ord_part = f"  ·  W drodze: {f_ordered:.2f} zł" if f_ordered > 0 else ""
            self._kpi_filtered_lbl.setText(
                f"Widok przefiltrowany: {len(filtered)}/{len(self._all_txs)} wpisów  ·  "
                f"Wydatki: {f_spent:.2f} zł{ord_part}  ·  Sprzedaż: {f_rec:.2f} zł  ·  Netto: {f_spent - f_rec:.2f} zł"
            )
            self._kpi_filtered_lbl.show()
        else:
            self._kpi_filtered_lbl.hide()

    def _apply_cpw_filter(self) -> None:
        if not hasattr(self, "_last_cpw_rows"):
            return
        inc, exc = parse_search_query(self._cpw_search.text()) if hasattr(self, "_cpw_search") else ([], [])
        shown = []
        for cr in self._last_cpw_rows:
            if inc or exc:
                hay = normalize_search_text(f"{cr.perfume.display_title} {cr.perfume.brand} {cr.batch_code}")  # type: ignore[attr-defined]
                if any(tok not in hay for tok in inc) or any(tok in hay for tok in exc):
                    continue
            shown.append(cr)
        self._visible_cpw_rows = shown
        was_cpw_sort = self._cpw_table.isSortingEnabled()
        self._cpw_table.setSortingEnabled(False)
        self._cpw_table.setRowCount(len(shown))
        for r, cr in enumerate(shown):
            it_name = QTableWidgetItem(cr.perfume.display_title)  # type: ignore[attr-defined]
            if cr.perfume.id is not None:  # type: ignore[attr-defined]
                it_name.setData(Qt.ItemDataRole.UserRole, int(cr.perfume.id))  # type: ignore[attr-defined]
            self._cpw_table.setItem(r, 0, it_name)
            self._cpw_table.setItem(
                r, 1, _NumericSortItem(f"{cr.basis_price_pln:.2f} zł" if cr.basis_price_pln > 0 else "—", cr.basis_price_pln if cr.basis_price_pln > 0 else None)  # type: ignore[attr-defined]
            )
            self._cpw_table.setItem(r, 2, _NumericSortItem(str(cr.wear_count), float(cr.wear_count)))  # type: ignore[attr-defined]
            self._cpw_table.setItem(
                r,
                3,
                _NumericSortItem(
                    f"{cr.cost_per_wear_pln:.2f} zł" if cr.cost_per_wear_pln is not None else "—",  # type: ignore[attr-defined]
                    cr.cost_per_wear_pln,  # type: ignore[attr-defined]
                ),
            )
            self._cpw_table.setItem(
                r,
                4,
                _NumericSortItem(
                    f"{cr.remaining_ml:g} ml" if cr.remaining_ml is not None else "—",  # type: ignore[attr-defined]
                    cr.remaining_ml,  # type: ignore[attr-defined]
                ),
            )
            self._cpw_table.setItem(
                r,
                5,
                _NumericSortItem(
                    f"~{cr.est_months_left:.1f} mies." if cr.est_months_left is not None else "—",  # type: ignore[attr-defined]
                    cr.est_months_left,  # type: ignore[attr-defined]
                ),
            )
            self._cpw_table.setItem(r, 6, QTableWidgetItem(cr.batch_code or "—"))  # type: ignore[attr-defined]
            self._cpw_table.setItem(r, 7, QTableWidgetItem(cr.acquired_date or "—"))  # type: ignore[attr-defined]
        self._cpw_table.setSortingEnabled(was_cpw_sort)

    def _refresh(self) -> None:
        self._all_txs = self._db.list_transactions()
        prev_year = str(self._flt_year.currentData() or "")
        years = sorted({(tx.tx_date or "")[:4] for tx in self._all_txs if len(tx.tx_date or "") >= 4 and (tx.tx_date or "")[:4].isdigit()}, reverse=True)
        self._flt_year.blockSignals(True)
        self._flt_year.clear()
        self._flt_year.addItem("Rok: wszystkie", "")
        for yr in years:
            self._flt_year.addItem(yr, yr)
        y_idx = self._flt_year.findData(prev_year)
        self._flt_year.setCurrentIndex(y_idx if y_idx >= 0 else 0)
        self._flt_year.blockSignals(False)
        wear = self._db.get_wear_analytics()
        first_worn: dict[int, str] = {}
        for n in self._db.list_all_perfume_notes():
            if n.entry_type == "start" and n.created_at:
                prev = first_worn.get(int(n.perfume_id))
                if prev is None or n.created_at < prev:
                    first_worn[int(n.perfume_id)] = n.created_at

        summary = compute_ledger_summary(
            self._all_txs,
            self._owned,
            wear.wear_counts,
            first_worn_dates=first_worn,
            sprays_per_wear=float(self._sprays_spin.value()),
        )
        cpw_txt = f"{summary.avg_cost_per_wear_pln:.2f} zł" if summary.avg_cost_per_wear_pln is not None else "—"
        self._kpi_lbl.setText(
            f"Zrealizowane zakupy: {summary.total_spent_pln:.2f} zł (YTD: {summary.spent_ytd_pln:.2f} zł)  ·  "
            f"Wysyłki: {summary.total_shipping_pln:.2f} zł  ·  Odzysk: {summary.total_recovered_pln:.2f} zł  ·  "
            f"Bilans netto: {summary.net_spend_pln:.2f} zł  |  "
            f"Zamówione w drodze: {summary.ordered_in_transit_count} szt. ({summary.ordered_in_transit_pln:.2f} zł)  ·  "
            f"Śr. koszt/noszenie: {cpw_txt}"
        )

        self._apply_tx_filters()
        self._last_cpw_rows = list(summary.cpw_rows)
        self._apply_cpw_filter()
