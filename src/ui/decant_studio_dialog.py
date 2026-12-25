"""Dialog Kreatora Straganu, Rozlewek i Rezerwacji z edycją, walidacją i księgowaniem w Księdze."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.database import PerfumeDatabase
from src.db_decant_studio_mixin import DecantReservation
from src.db_transactions_mixin import LedgerTransaction
from src.decant_studio import (
    DEFAULT_GLASS_COSTS,
    OfferAvailability,
    compute_offer_availability,
    format_stragan_listing,
    render_decant_pricelist_card,
)
from src.models import Perfume, parse_volume_ml
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format, show_plain_message

_RES_STATUS_LABELS = {
    "reserved": "Zarezerwowane",
    "paid": "Opłacone",
    "shipped": "Wysłane",
    "cancelled": "Anulowane",
}


class _NumericSortItem(QTableWidgetItem):
    """Element tabeli sortujący po wartości liczbowej; None trafia zawsze na koniec."""

    def __init__(self, text: str, sort_val: float | None = None) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericSortItem):
            hdr = self.tableWidget().horizontalHeader() if self.tableWidget() is not None else None
            is_desc = hdr is not None and hdr.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
            if self._sort_val is None and other._sort_val is None:
                return False
            if self._sort_val is None:
                return is_desc
            if other._sort_val is None:
                return not is_desc
            return self._sort_val < other._sort_val
        return super().__lt__(other)


class DecantStudioDialog(QDialog):
    """Menedżer rozlewek (dekanty, rezerwy, rezerwacje kupujących, księgowanie, eksport ogłoszeń i PNG)."""

    def __init__(
        self,
        db: PerfumeDatabase,
        owned_perfumes: Sequence[Perfume],
        *,
        on_perfume_remaining_changed: Callable[[int, int], None] | None = None,
        on_open_labels: Callable[[], None] | None = None,
        initial_perfume_id: int | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🧪 Kreator Straganu i Rozlewek")
        self.resize(960, 660)
        self._db = db
        self._owned = list(owned_perfumes)
        self._owned_by_id = {int(p.id): p for p in self._owned if p.id is not None}
        self._on_rem_changed = on_perfume_remaining_changed
        self._on_open_labels = on_open_labels
        self._initial_perfume_id = int(initial_perfume_id) if initial_perfume_id is not None else None
        self._palette = palette
        self._avail_items: list[OfferAvailability] = []
        self._avail_by_offer_id: dict[int, OfferAvailability] = {}
        self._editing_res_id: int | None = None
        self._temp_paused_offer_idx: int | None = None
        self._build_ui()
        self._refresh()
        if self._initial_perfume_id is not None:
            idx_p = self._perf_combo.findData(self._initial_perfume_id)
            if idx_p >= 0:
                self._perf_combo.setCurrentIndex(idx_p)
            for r in range(self._offers_tbl.rowCount()):
                it = self._offers_tbl.item(r, 0)
                oid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
                av = self._avail_by_offer_id.get(int(oid)) if isinstance(oid, int) else None
                if av is not None and av.offer.perfume_id == self._initial_perfume_id:
                    self._offers_tbl.selectRow(r)
                    self._on_load_offer_to_form()
                    break

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🧪 Kreator Straganu, Rozlewek i Rezerwacji")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        self._tabs = QTabWidget()

        # Tab 1: Oferty rozlewki
        t_off = QWidget()
        ol = QVBoxLayout(t_off)
        row = QHBoxLayout()
        self._perf_combo = QComboBox()
        self._perf_combo.setEditable(True)
        self._perf_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        for p in self._owned:
            if p.id is not None:
                self._perf_combo.addItem(f"{p.display_title} ({p.volume or '?'})", int(p.id))
        if (comp := self._perf_combo.completer()) is not None:
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._ppm_spin = QDoubleSpinBox()
        self._ppm_spin.setRange(0.1, 200.0)
        self._ppm_spin.setValue(4.0)
        self._ppm_spin.setSuffix(" zł/ml")
        self._keep_spin = QDoubleSpinBox()
        self._keep_spin.setRange(0.0, 500.0)
        self._keep_spin.setValue(20.0)
        self._keep_spin.setPrefix("zostaw ")
        self._keep_spin.setSuffix(" ml")
        self._chk_active = QCheckBox("Aktywna")
        self._chk_active.setChecked(True)
        btn_save_off = QPushButton("＋ Dodaj / aktualizuj")
        btn_save_off.setProperty("variant", "primary")
        btn_save_off.clicked.connect(self._on_upsert_offer)
        row.addWidget(self._perf_combo, 1)
        row.addWidget(self._ppm_spin)
        row.addWidget(self._keep_spin)
        row.addWidget(self._chk_active)
        row.addWidget(btn_save_off)
        ol.addLayout(row)

        self._offer_note_edit = QLineEdit()
        self._offer_note_edit.setPlaceholderText("Opcjonalna notatka do oferty (np. flakon z pudełkiem, batch)...")
        self._offers_search = QLineEdit()
        self._offers_search.setClearButtonEnabled(True)
        self._offers_search.setMaximumWidth(260)
        self._offers_search.setPlaceholderText("🔎 Szukaj oferty / notatki...")
        self._offers_search.textChanged.connect(self._refresh)
        off_note_row = QHBoxLayout()
        off_note_row.addWidget(self._offer_note_edit, 1)
        off_note_row.addWidget(self._offers_search)
        ol.addLayout(off_note_row)

        self._offers_tbl = QTableWidget(0, 6)
        self._offers_tbl.setHorizontalHeaderLabels(["Perfum", "Stawka", "Stan (ml)", "Rezerwa / Zarez.", "Dostępne ml", "Status / Notatka"])
        self._offers_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._offers_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._offers_tbl.verticalHeader().setVisible(False)
        self._offers_tbl.itemDoubleClicked.connect(lambda _it: self._on_load_offer_to_form())
        self._offers_tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._offers_tbl.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self._offers_tbl.setSortingEnabled(True)
        ol.addWidget(self._offers_tbl, 1)

        off_acts = QHBoxLayout()
        btn_edit_off = QPushButton("✏️ Edytuj ofertę")
        btn_edit_off.clicked.connect(self._on_load_offer_to_form)
        self._btn_toggle_offer = QPushButton("⏯ Wstrzymaj / Wznów")
        self._btn_toggle_offer.clicked.connect(self._on_toggle_offer_active)
        btn_del_off = QPushButton("🗑 Usuń wybraną ofertę")
        btn_del_off.setProperty("variant", "danger")
        btn_del_off.clicked.connect(self._on_delete_offer)
        off_acts.addWidget(btn_edit_off)
        off_acts.addWidget(self._btn_toggle_offer)
        off_acts.addWidget(btn_del_off)
        off_acts.addStretch()
        ol.addLayout(off_acts)
        self._tabs.addTab(t_off, "🧴 Oferty rozlewki")

        # Tab 2: Rezerwacje
        t_res = QWidget()
        rl = QVBoxLayout(t_res)
        r_row = QHBoxLayout()
        self._res_offer_combo = QComboBox()
        self._buyer_edit = QLineEdit()
        self._buyer_edit.setPlaceholderText("Nick kupującego...")
        self._res_vol_spin = QDoubleSpinBox()
        self._res_vol_spin.setRange(0.5, 200.0)
        self._res_vol_spin.setValue(10.0)
        self._res_vol_spin.setSuffix(" ml")
        self._res_vol_spin.valueChanged.connect(self._sync_default_glass_cost)
        self._glass_spin = QDoubleSpinBox()
        self._glass_spin.setRange(0.0, 50.0)
        self._glass_spin.setValue(DEFAULT_GLASS_COSTS.get(10, 3.5))
        self._glass_spin.setPrefix("szkło ")
        self._glass_spin.setSuffix(" zł")
        self._btn_save_res = QPushButton("＋ Dodaj rezerwację")
        self._btn_save_res.setProperty("variant", "primary")
        self._btn_save_res.clicked.connect(self._on_save_reservation)
        self._btn_cancel_res_edit = QPushButton("Anuluj")
        self._btn_cancel_res_edit.clicked.connect(self._reset_res_form)
        self._btn_cancel_res_edit.hide()
        r_row.addWidget(self._res_offer_combo, 1)
        r_row.addWidget(self._buyer_edit)
        r_row.addWidget(self._res_vol_spin)
        r_row.addWidget(self._glass_spin)
        r_row.addWidget(self._btn_cancel_res_edit)
        r_row.addWidget(self._btn_save_res)
        rl.addLayout(r_row)

        r_row2 = QHBoxLayout()
        self._res_note_edit = QLineEdit()
        self._res_note_edit.setPlaceholderText("Notatka do rezerwacji (paczkomat, adres, ustalenia)...")
        self._res_search = QLineEdit()
        self._res_search.setClearButtonEnabled(True)
        self._res_search.setPlaceholderText("🔎 Szukaj kupującego / zapachu...")
        self._res_search.textChanged.connect(self._refresh)
        self._res_status_flt = QComboBox()
        self._res_status_flt.addItem("Status: wszystkie", "all")
        self._res_status_flt.addItem("Status: aktywne i otwarte", "open")
        for st_k, st_l in _RES_STATUS_LABELS.items():
            self._res_status_flt.addItem(st_l, st_k)
        self._res_status_flt.currentIndexChanged.connect(self._refresh)
        self._chk_hide_closed = QCheckBox("Ukryj wysłane i anulowane")
        self._chk_hide_closed.setChecked(False)
        self._chk_hide_closed.toggled.connect(self._refresh)
        r_row2.addWidget(self._res_note_edit, 1)
        r_row2.addWidget(self._res_search)
        r_row2.addWidget(self._res_status_flt)
        r_row2.addWidget(self._chk_hide_closed)
        rl.addLayout(r_row2)

        self._res_tbl = QTableWidget(0, 6)
        self._res_tbl.setHorizontalHeaderLabels(["Kupujący", "Perfum", "ml", "Razem (ze szkłem)", "Status", "Notatka"])
        self._res_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._res_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._res_tbl.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._res_tbl.verticalHeader().setVisible(False)
        self._res_tbl.itemDoubleClicked.connect(lambda _it: self._on_edit_reservation())
        self._res_tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._res_tbl.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self._res_tbl.setSortingEnabled(True)
        rl.addWidget(self._res_tbl, 1)

        r_acts = QHBoxLayout()
        self._chk_book_ledger = QCheckBox("Zaksięguj sprzedaż w Księdze")
        self._chk_book_ledger.setChecked(True)
        btn_edit_res = QPushButton("✏️ Edytuj")
        btn_edit_res.clicked.connect(self._on_edit_reservation)
        btn_paid = QPushButton("💰 Opłacone")
        btn_paid.setToolTip("Oznacza wszystkie zaznaczone rezerwacje jako Opłacone")
        btn_paid.clicked.connect(lambda: self._set_res_status("paid"))
        btn_ship = QPushButton("📦 Wysłane")
        btn_ship.setToolTip("Oznacza wszystkie zaznaczone rezerwacje jako Wysłane (odejmuje ml i księguje)")
        btn_ship.clicked.connect(self._on_mark_shipped)
        btn_buyer_summary = QPushButton("🧾 Podsumowanie PM")
        btn_buyer_summary.setToolTip("Grupuje aktywne/opłacone rezerwacje wybranego kupującego z kosztem wysyłki i kopiuje wiadomość")
        btn_buyer_summary.clicked.connect(self._on_copy_buyer_summary)
        btn_unship = QPushButton("↩ Cofnij wysyłkę")
        btn_unship.clicked.connect(self._on_revert_shipped)
        btn_cancel = QPushButton("✕ Anuluj rez.")
        btn_cancel.clicked.connect(lambda: self._set_res_status("cancelled"))
        btn_rm_res = QPushButton("🗑 Usuń")
        btn_rm_res.setProperty("variant", "danger")
        btn_rm_res.clicked.connect(self._on_delete_reservation)
        btn_labels = QPushButton("🏷 Etykiety...")
        btn_labels.setToolTip("Otwórz Generator Etykiet A4 dla rezerwacji")
        btn_labels.setVisible(self._on_open_labels is not None)
        btn_labels.clicked.connect(self._on_open_labels_clicked)
        r_acts.addWidget(self._chk_book_ledger)
        r_acts.addWidget(btn_edit_res)
        r_acts.addWidget(btn_paid)
        r_acts.addWidget(btn_ship)
        r_acts.addWidget(btn_buyer_summary)
        r_acts.addWidget(btn_unship)
        r_acts.addWidget(btn_cancel)
        r_acts.addWidget(btn_rm_res)
        r_acts.addWidget(btn_labels)
        rl.addLayout(r_acts)
        self._tabs.addTab(t_res, "📋 Rezerwacje kupujących")

        # Tab 3: Eksport ogłoszenia
        t_exp = QWidget()
        el = QVBoxLayout(t_exp)
        l_cfg = QHBoxLayout()
        self._listing_header_edit = QLineEdit("Rozlewka / Stragan — dostępne dekanty")
        self._listing_header_edit.setPlaceholderText("Nagłówek ogłoszenia...")
        self._listing_header_edit.textChanged.connect(self._refresh_export_preview)
        self._listing_ship_edit = QLineEdit("Wysyłka: InPost 17 zł | Szkło/atomizer: 3–4 zł")
        self._listing_ship_edit.setPlaceholderText("Info o wysyłce i szkle...")
        self._listing_ship_edit.textChanged.connect(self._refresh_export_preview)
        self._listing_sizes_edit = QLineEdit("5, 10")
        self._listing_sizes_edit.setMaximumWidth(100)
        self._listing_sizes_edit.setPlaceholderText("ml np. 5, 10")
        self._listing_sizes_edit.textChanged.connect(self._refresh_export_preview)
        l_cfg.addWidget(self._listing_header_edit, 1)
        l_cfg.addWidget(self._listing_ship_edit, 1)
        l_cfg.addWidget(QLabel("Rozmiary ml:"))
        l_cfg.addWidget(self._listing_sizes_edit)
        el.addLayout(l_cfg)
        erow = QHBoxLayout()
        self._fmt_combo = QComboBox()
        self._fmt_combo.addItem("Markdown", "markdown")
        self._fmt_combo.addItem("Zwykły tekst", "text")
        self._fmt_combo.addItem("BBCode (forum)", "bbcode")
        self._fmt_combo.addItem("CSV", "csv")
        self._fmt_combo.currentIndexChanged.connect(self._refresh_export_preview)
        self._btn_copy_listing = QPushButton("📋 Kopiuj ogłoszenie")
        self._btn_copy_listing.clicked.connect(self._on_copy_listing)
        btn_png = QPushButton("🖼️ Zapisz cennik PNG...")
        btn_png.clicked.connect(self._on_save_png)
        erow.addWidget(self._fmt_combo)
        erow.addWidget(self._btn_copy_listing)
        erow.addWidget(btn_png)
        erow.addStretch()
        el.addLayout(erow)
        self._listing_preview = QPlainTextEdit()
        self._listing_preview.setReadOnly(True)
        el.addWidget(self._listing_preview, 1)
        self._tabs.addTab(t_exp, "📤 Ogłoszenie i Cennik PNG")

        root.addWidget(self._tabs, 1)
        b_row = QHBoxLayout()
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        b_row.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        b_row.addWidget(btn_close)
        root.addLayout(b_row)

    def _sync_default_glass_cost(self, vol: float) -> None:
        if self._editing_res_id is None and round(vol) in DEFAULT_GLASS_COSTS:
            self._glass_spin.setValue(DEFAULT_GLASS_COSTS[round(vol)])

    def _on_upsert_offer(self) -> None:
        pid = self._perf_combo.currentData()
        cur_txt = self._perf_combo.currentText().strip()
        if not isinstance(pid, int) or (
            cur_txt and self._perf_combo.itemText(self._perf_combo.currentIndex()).strip() != cur_txt
        ):
            self._status_lbl.setText("⚠ Wybierz istniejący zapach z listy rozwijanej.")
            return
        self._db.upsert_decant_offer(
            pid,
            price_per_ml=float(self._ppm_spin.value()),
            keep_ml=float(self._keep_spin.value()),
            active=self._chk_active.isChecked(),
            note=self._offer_note_edit.text().strip(),
        )
        self._offer_note_edit.clear()
        self._status_lbl.setText("✓ Zapisano ofertę rozlewki")
        self._refresh()

    def _on_load_offer_to_form(self) -> None:
        row = self._offers_tbl.currentRow()
        if row < 0:
            return
        it = self._offers_tbl.item(row, 0)
        oid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        av = self._avail_by_offer_id.get(int(oid)) if isinstance(oid, int) else None
        if av is None:
            return
        idx = self._perf_combo.findData(int(av.offer.perfume_id))
        if idx >= 0:
            self._perf_combo.setCurrentIndex(idx)
        self._ppm_spin.setValue(float(av.offer.price_per_ml))
        self._keep_spin.setValue(float(av.offer.keep_ml))
        self._chk_active.setChecked(bool(av.offer.active))
        self._offer_note_edit.setText(av.offer.note)
        self._status_lbl.setText(f"Edycja oferty: {av.perfume.display_title}")

    def _on_delete_offer(self, *, confirm: bool = True) -> None:
        row = self._offers_tbl.currentRow()
        if row < 0:
            return
        it = self._offers_tbl.item(row, 0)
        oid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if not isinstance(oid, int):
            return
        linked_res = [r for r in self._db.list_decant_reservations() if r.offer_id == oid]
        shipped_res = [r for r in linked_res if r.status == "shipped"]
        open_res = [r for r in linked_res if r.status in ("reserved", "paid")]
        if confirm:
            av = self._avail_by_offer_id.get(oid)
            title = av.perfume.display_title if av is not None else f"#{oid}"
            extra_info = ""
            if open_res or shipped_res:
                extra_info = (
                    f"\n\nPowiązane rezerwacje: {len(open_res)} aktywnych, {len(shipped_res)} wysłanych."
                    + (" Dla wysłanych cofnięte zostaną odjęcia z flakonu i wpisy [rez#...] w Księdze." if shipped_res else "")
                )
            reply = show_plain_message(
                self,
                "Usuń ofertę rozlewki",
                f"Usunąć ofertę „{title}” wraz ze wszystkimi jej rezerwacjami?{extra_info}",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        for sres in shipped_res:
            self._revert_shipped_effects(sres, target_status="cancelled")
        if self._editing_res_id is not None:
            editing_res = next((r for r in self._db.list_decant_reservations() if r.id == self._editing_res_id), None)
            if editing_res is None or editing_res.offer_id == oid:
                self._reset_res_form()
        self._db.delete_decant_offer(oid)
        self._refresh()

    def _on_toggle_offer_active(self) -> None:
        row = self._offers_tbl.currentRow()
        if row < 0:
            return
        it = self._offers_tbl.item(row, 0)
        oid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        av = self._avail_by_offer_id.get(int(oid)) if isinstance(oid, int) else None
        if av is None:
            return
        new_active = not bool(av.offer.active)
        self._db.upsert_decant_offer(
            av.offer.perfume_id,
            price_per_ml=av.offer.price_per_ml,
            keep_ml=av.offer.keep_ml,
            active=new_active,
            note=av.offer.note,
        )
        state_lbl = "Wznowiono" if new_active else "Wstrzymano"
        self._status_lbl.setText(f"⏯ {state_lbl} ofertę: {av.perfume.display_title}")
        self._refresh()

    def _on_open_labels_clicked(self) -> None:
        if self._on_open_labels is not None:
            self._on_open_labels()

    def _clear_temp_paused_offer(self) -> None:
        if self._temp_paused_offer_idx is not None and 0 <= self._temp_paused_offer_idx < self._res_offer_combo.count():
            self._res_offer_combo.removeItem(self._temp_paused_offer_idx)
        self._temp_paused_offer_idx = None

    def _reset_res_form(self) -> None:
        self._editing_res_id = None
        self._clear_temp_paused_offer()
        self._buyer_edit.clear()
        self._res_note_edit.clear()
        self._res_vol_spin.setValue(10.0)
        self._glass_spin.setValue(DEFAULT_GLASS_COSTS.get(10, 3.5))
        self._btn_save_res.setText("＋ Dodaj rezerwację")
        self._btn_cancel_res_edit.hide()

    def _on_add_reservation(self, *, force_overbook: bool = False) -> None:
        self._editing_res_id = None
        self._on_save_reservation(force_overbook=force_overbook)

    def _on_save_reservation(self, *, force_overbook: bool = False) -> None:
        oid = self._res_offer_combo.currentData()
        buyer = self._buyer_edit.text().strip()
        if not isinstance(oid, int) or not buyer:
            self._status_lbl.setText("⚠ Wybierz aktywną ofertę i wpisz nick kupującego.")
            return
        vol = float(self._res_vol_spin.value())
        glass = float(self._glass_spin.value())
        note = self._res_note_edit.text().strip()

        if self._editing_res_id is not None:
            existing = next((r for r in self._db.list_decant_reservations() if r.id == self._editing_res_id), None)
            av = self._avail_by_offer_id.get(oid)
            if av is not None and not force_overbook:
                eff_avail = av.available_ml
                if (
                    existing is not None
                    and int(existing.offer_id) == oid
                    and existing.status in ("reserved", "paid", "shipped")
                ):
                    eff_avail += float(existing.volume_ml)
                if vol > eff_avail + 1e-6:
                    reply = show_plain_message(
                        self,
                        "Brak wystarczającej ilości płynu",
                        f"Edytowana rezerwacja ({vol:g} ml) przekracza dostępne {eff_avail:g} ml.\n\nZapisać mimo to?",
                        icon=QMessageBox.Icon.Warning,
                        buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        default_button=QMessageBox.StandardButton.No,
                    )
                    if reply != QMessageBox.StandardButton.Yes:
                        self._status_lbl.setText(f"Anulowano edycję: dostępne tylko {eff_avail:g} ml.")
                        return
            res = self._db.update_decant_reservation(
                self._editing_res_id,
                offer_id=oid,
                buyer_name=buyer,
                volume_ml=vol,
                glass_cost_pln=glass,
                note=note,
            )
            if res is not None and existing is not None and existing.status == "shipped":
                offers_by_id = {int(o.id): o for o in self._db.list_decant_offers() if o.id is not None}
                old_off = offers_by_id.get(int(existing.offer_id))
                new_off = offers_by_id.get(oid)
                if int(existing.offer_id) == oid and new_off is not None:
                    delta = float(existing.volume_ml) - vol
                    if abs(delta) > 1e-6:
                        self._adjust_bottle_ml(new_off.perfume_id, delta)
                else:
                    if old_off is not None:
                        self._adjust_bottle_ml(old_off.perfume_id, float(existing.volume_ml))
                    if new_off is not None:
                        self._adjust_bottle_ml(new_off.perfume_id, -vol)
                linked_txs = self._db.find_transactions_by_note_token(f"[rez#{self._editing_res_id}]", tx_type="sell")
                if linked_txs and new_off is not None:
                    p_new = self._owned_by_id.get(new_off.perfume_id)
                    for ltx in linked_txs:
                        if ltx.id is None:
                            continue
                        self._db.update_transaction(
                            int(ltx.id),
                            LedgerTransaction(
                                perfume_id=new_off.perfume_id,
                                shop_id=ltx.shop_id,
                                perfume_name_snapshot=p_new.display_title if p_new is not None else ltx.perfume_name_snapshot,
                                tx_type="sell",
                                status=ltx.status,
                                amount_pln=float(res.total_pln),
                                volume_ml=float(res.volume_ml),
                                tx_date=ltx.tx_date,
                                batch_code=ltx.batch_code,
                                tracking_note=f"Rozlewka dla: {res.buyer_name} [rez#{self._editing_res_id}]",
                            ),
                        )
            if res is not None:
                self._status_lbl.setText(f"✓ Zaktualizowano rezerwację: {buyer} ({vol:g} ml)")
            self._reset_res_form()
            self._refresh()
            return

        av = self._avail_by_offer_id.get(oid)
        if not force_overbook and av is not None and vol > av.available_ml + 1e-6:
            reply = show_plain_message(
                self,
                "Brak wystarczającej ilości płynu",
                f"Rezerwacja {vol:g} ml przekracza dostępne {av.available_ml:g} ml.\n\nDodać mimo to?",
                icon=QMessageBox.Icon.Warning,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self._status_lbl.setText(f"Anulowano: dostępne tylko {av.available_ml:g} ml.")
                return
        self._db.add_decant_reservation(oid, buyer, vol, glass_cost_pln=glass, note=note)
        self._reset_res_form()
        self._status_lbl.setText(f"✓ Dodano rezerwację: {buyer} ({vol:g} ml)")
        self._refresh()

    def _selected_res(self) -> DecantReservation | None:
        row = self._res_tbl.currentRow()
        if row < 0:
            return None
        it = self._res_tbl.item(row, 0)
        res = it.data(Qt.ItemDataRole.UserRole + 1) if it is not None else None
        return res if isinstance(res, DecantReservation) else None

    def _selected_res_ids(self) -> list[int]:
        sm = self._res_tbl.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}) if sm is not None else []
        if not rows and self._res_tbl.currentRow() >= 0:
            rows = [self._res_tbl.currentRow()]
        ids: list[int] = []
        for r in rows:
            it = self._res_tbl.item(r, 0)
            val = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(val, int):
                ids.append(int(val))
        return ids

    def _selected_res_id(self) -> int | None:
        ids = self._selected_res_ids()
        return ids[0] if ids else None

    def _on_edit_reservation(self) -> None:
        res = self._selected_res()
        if res is None or res.id is None:
            return
        self._editing_res_id = int(res.id)
        self._clear_temp_paused_offer()
        idx = self._res_offer_combo.findData(int(res.offer_id))
        if idx < 0:
            av = self._avail_by_offer_id.get(int(res.offer_id))
            if av is not None:
                self._temp_paused_offer_idx = self._res_offer_combo.count()
                self._res_offer_combo.addItem(
                    f"{av.perfume.display_title} [wstrzymana] ({av.available_ml:g} ml dost.)",
                    int(res.offer_id),
                )
                idx = self._temp_paused_offer_idx
        if idx >= 0:
            self._res_offer_combo.setCurrentIndex(idx)
        self._buyer_edit.setText(res.buyer_name)
        self._res_vol_spin.setValue(float(res.volume_ml))
        self._glass_spin.setValue(float(res.glass_cost_pln))
        self._res_note_edit.setText(res.note)
        self._btn_save_res.setText("💾 Zapisz zmiany")
        self._btn_cancel_res_edit.show()

    def _set_res_status(self, status: str, *, confirm: bool = True) -> None:
        if status == "shipped":
            self._on_mark_shipped()
            return
        rids = self._selected_res_ids()
        if not rids:
            return
        all_res = {int(r.id): r for r in self._db.list_decant_reservations() if r.id is not None}
        shipped_selected = [all_res[rid] for rid in rids if rid in all_res and all_res[rid].status == "shipped"]
        if confirm and shipped_selected:
            if len(shipped_selected) == 1 and len(rids) == 1:
                s0 = shipped_selected[0]
                msg = (
                    f"Rezerwacja kupującego „{s0.buyer_name}” ({s0.volume_ml:g} ml) ma status „Wysłane”.\n"
                    "Zmiana statusu przywróci płyn do flakonu i usunie wpis sprzedaży [rez#...] z Księgi. Kontynuować?"
                )
            else:
                total_ml = sum(float(s.volume_ml) for s in shipped_selected)
                msg = (
                    f"{len(shipped_selected)} z {len(rids)} zaznaczonych rezerwacji ma status „Wysłane” (łącznie {total_ml:g} ml).\n"
                    "Zmiana statusu przywróci płyn do flakonów i usunie powiązane wpisy sprzedaży [rez#...] z Księgi. Kontynuować?"
                )
            reply = show_plain_message(
                self,
                "Cofnij status „Wysłane”",
                msg,
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        changed = 0
        for rid in rids:
            res = all_res.get(rid)
            if res is None:
                continue
            if res.status == "shipped":
                self._revert_shipped_effects(res, target_status=status)
            else:
                self._db.update_decant_reservation_status(rid, status)
            changed += 1
        if changed:
            self._status_lbl.setText(f"✓ Zmieniono status dla {changed} rezerwacji → {_RES_STATUS_LABELS.get(status, status)}")
        self._refresh()

    def _adjust_bottle_ml(self, perfume_id: int, delta_ml: float) -> None:
        if perfume_id not in self._owned_by_id:
            return
        p = self._owned_by_id[perfume_id]
        full_vol = parse_volume_ml(p.volume) or 0.0
        if full_vol > 0:
            cur_pct = 100 if p.remaining_pct is None else int(p.remaining_pct)
            cur_ml = full_vol * (cur_pct / 100.0)
            new_pct = max(0, min(100, round(((cur_ml + delta_ml) / full_vol) * 100.0)))
            p.remaining_pct = new_pct
            if self._on_rem_changed is not None:
                self._on_rem_changed(perfume_id, new_pct)

    def _on_mark_shipped(self) -> None:
        rids = self._selected_res_ids()
        if not rids:
            return
        all_res = {int(r.id): r for r in self._db.list_decant_reservations() if r.id is not None}
        offers_by_id = {int(o.id): o for o in self._db.list_decant_offers() if o.id is not None}
        shipped_cnt = 0
        total_ml = 0.0
        for rid in rids:
            res = all_res.get(rid)
            if res is None or res.status == "shipped":
                continue
            self._db.update_decant_reservation_status(rid, "shipped")
            offer = offers_by_id.get(int(res.offer_id))
            if offer is not None:
                self._adjust_bottle_ml(offer.perfume_id, -float(res.volume_ml))
                if self._chk_book_ledger.isChecked():
                    p = self._owned_by_id.get(offer.perfume_id)
                    self._db.add_transaction(
                        LedgerTransaction(
                            perfume_id=offer.perfume_id,
                            perfume_name_snapshot=p.display_title if p is not None else f"Odlewka #{offer.perfume_id}",
                            tx_type="sell",
                            status="completed",
                            amount_pln=float(res.total_pln),
                            volume_ml=float(res.volume_ml),
                            tracking_note=f"Rozlewka dla: {res.buyer_name} [rez#{rid}]",
                        )
                    )
            shipped_cnt += 1
            total_ml += float(res.volume_ml)
        if shipped_cnt:
            self._status_lbl.setText(f"✓ Wysłano {shipped_cnt} odlewek (łącznie {total_ml:g} ml)")
        self._refresh()

    def _on_copy_buyer_summary(self) -> None:
        from PySide6.QtWidgets import QApplication, QInputDialog  # noqa: PLC0415

        sel = self._selected_res()
        if sel is None:
            self._status_lbl.setText("Wybierz rezerwację kupującego, aby wygenerować podsumowanie PM.")
            return
        buyer_cf = sel.buyer_name.strip().casefold()
        buyer_rows = [
            r
            for r in self._db.list_decant_reservations()
            if r.buyer_name.strip().casefold() == buyer_cf and r.status in ("reserved", "paid")
        ]
        if not buyer_rows:
            self._status_lbl.setText(f"Brak aktywnych/opłaconych rezerwacji dla {sel.buyer_name}.")
            return
        saved_ship = self._db.get_setting("decant_default_shipping_pln", "17.0").strip()
        try:
            def_ship = float(saved_ship.replace(",", "."))
        except ValueError:
            def_ship = 17.0
        ship_pln, ok = QInputDialog.getDouble(
            self,
            "Koszt wysyłki do podsumowania",
            f"Wysyłka dla {sel.buyer_name} (zł, wpisz 0 jeśli odbiór/bez wysyłki):",
            def_ship,
            0.0,
            200.0,
            2,
        )
        if not ok:
            return
        self._db.set_setting("decant_default_shipping_pln", f"{ship_pln:.2f}")
        offers_by_id = {int(o.id): o for o in self._db.list_decant_offers() if o.id is not None}
        lines = [f"Cześć {sel.buyer_name}! Podsumowanie Twojej rozlewki:"]
        subtotal = 0.0
        for r in buyer_rows:
            offer = offers_by_id.get(int(r.offer_id))
            p = self._owned_by_id.get(offer.perfume_id) if offer is not None else None
            name = p.display_title if p is not None else f"Odlewka #{r.offer_id}"
            subtotal += float(r.total_pln)
            glass_info = f" (w tym szkło {r.glass_cost_pln:.2f} zł)" if r.glass_cost_pln > 0 else ""
            lines.append(f"• {name} — {r.volume_ml:g} ml: {r.total_pln:.2f} zł{glass_info}")
        lines.append(f"Suma za odlewki: {subtotal:.2f} zł")
        if ship_pln > 0:
            lines.append(f"Wysyłka: {ship_pln:.2f} zł")
        lines.append(f"Razem do zapłaty: {subtotal + ship_pln:.2f} zł")
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(lines))
        self._status_lbl.setText(
            f"🧾 Skopiowano podsumowanie PM dla {sel.buyer_name}: {len(buyer_rows)} poz. = {subtotal + ship_pln:.2f} zł"
        )

    def _revert_shipped_effects(self, res: DecantReservation, *, target_status: str = "paid") -> None:
        if res.id is None:
            return
        rid = int(res.id)
        self._db.update_decant_reservation_status(rid, target_status)
        offer = next((o for o in self._db.list_decant_offers() if o.id == res.offer_id), None)
        if offer is not None:
            self._adjust_bottle_ml(offer.perfume_id, float(res.volume_ml))
        removed_tx = self._db.delete_transactions_by_note_token(f"[rez#{rid}]", tx_type="sell")
        tx_part = f" i usunięto wpis sprzedaży z Księgi ({removed_tx})" if removed_tx else ""
        status_lbl = _RES_STATUS_LABELS.get(target_status, target_status)
        self._status_lbl.setText(
            f"↩ Zmieniono status na „{status_lbl}” ({res.buyer_name}), przywrócono {res.volume_ml:g} ml{tx_part}"
        )

    def _on_revert_shipped(self) -> None:
        rids = self._selected_res_ids()
        if not rids:
            return
        all_res = {int(r.id): r for r in self._db.list_decant_reservations() if r.id is not None}
        targets = [all_res[rid] for rid in rids if rid in all_res and all_res[rid].status == "shipped"]
        if not targets:
            return
        reverted = 0
        for res in targets:
            self._revert_shipped_effects(res, target_status="paid")
            reverted += 1
        if reverted > 1:
            total_ml = sum(float(r.volume_ml) for r in targets)
            self._status_lbl.setText(f"↩ Cofnięto wysyłkę dla {reverted} rezerwacji (przywrócono łącznie {total_ml:g} ml)")
        self._refresh()

    def _on_delete_reservation(self, *, confirm: bool = True) -> None:
        rids = self._selected_res_ids()
        if not rids:
            return
        all_res = {int(r.id): r for r in self._db.list_decant_reservations() if r.id is not None}
        targets = [all_res[rid] for rid in rids if rid in all_res]
        if not targets:
            return
        shipped_targets = [r for r in targets if r.status == "shipped"]
        if confirm:
            if len(targets) == 1:
                res = targets[0]
                extra_warn = (
                    "\n\nTa rezerwacja ma status „Wysłane” — usunięcie przywróci płyn do flakonu i usunie wpis sprzedaży [rez#...] z Księgi."
                    if shipped_targets
                    else ""
                )
                msg = f"Usunąć rezerwację kupującego „{res.buyer_name}” ({res.volume_ml:g} ml)?{extra_warn}"
            else:
                extra_warn = (
                    f"\n\n{len(shipped_targets)} z nich ma status „Wysłane” — usunięcie przywróci płyn do flakonów i usunie wpisy [rez#...] z Księgi."
                    if shipped_targets
                    else ""
                )
                msg = f"Usunąć {len(targets)} zaznaczone rezerwacje?{extra_warn}"
            reply = show_plain_message(
                self,
                "Usuń rezerwację" if len(targets) == 1 else "Usuń rezerwacje",
                msg,
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        offers_by_id = {int(o.id): o for o in self._db.list_decant_offers() if o.id is not None}
        for res in targets:
            if res.id is None:
                continue
            if res.status == "shipped":
                offer = offers_by_id.get(int(res.offer_id))
                if offer is not None:
                    self._adjust_bottle_ml(offer.perfume_id, float(res.volume_ml))
                self._db.delete_transactions_by_note_token(f"[rez#{int(res.id)}]", tx_type="sell")
            self._db.delete_decant_reservation(int(res.id))
            if self._editing_res_id == res.id:
                self._reset_res_form()
        self._refresh()

    def _refresh(self) -> None:
        offers = self._db.list_decant_offers()
        reservations = self._db.list_decant_reservations()
        self._avail_items = []
        self._avail_by_offer_id = {}
        offer_names: dict[int, str] = {}
        prev_oid = self._res_offer_combo.currentData()
        self._temp_paused_offer_idx = None
        self._res_offer_combo.clear()
        for off in offers:
            p = self._owned_by_id.get(off.perfume_id)
            if p is None or off.id is None:
                continue
            av = compute_offer_availability(off, p, reservations)
            self._avail_items.append(av)
            self._avail_by_offer_id[int(off.id)] = av
            offer_names[int(off.id)] = p.display_title
            if off.active:
                self._res_offer_combo.addItem(f"{p.display_title} ({av.available_ml:g} ml dost.)", int(off.id))
        if isinstance(prev_oid, int):
            p_idx = self._res_offer_combo.findData(prev_oid)
            if p_idx < 0 and self._editing_res_id is not None:
                av = self._avail_by_offer_id.get(prev_oid)
                if av is not None:
                    self._temp_paused_offer_idx = self._res_offer_combo.count()
                    self._res_offer_combo.addItem(
                        f"{av.perfume.display_title} [wstrzymana] ({av.available_ml:g} ml dost.)",
                        prev_oid,
                    )
                    p_idx = self._temp_paused_offer_idx
            if p_idx >= 0:
                self._res_offer_combo.setCurrentIndex(p_idx)

        off_q = self._offers_search.text().strip().casefold() if hasattr(self, "_offers_search") else ""
        shown_offers = [
            av
            for av in self._avail_items
            if not off_q or off_q in f"{av.perfume.display_title} {av.offer.note}".casefold()
        ]
        prev_off_sort = self._offers_tbl.isSortingEnabled()
        self._offers_tbl.setSortingEnabled(False)
        try:
            self._offers_tbl.setRowCount(len(shown_offers))
            for r, av in enumerate(shown_offers):
                it_n = QTableWidgetItem(av.perfume.display_title)
                it_n.setData(Qt.ItemDataRole.UserRole, int(av.offer.id))  # type: ignore[arg-type]
                self._offers_tbl.setItem(r, 0, it_n)
                self._offers_tbl.setItem(r, 1, _NumericSortItem(f"{av.offer.price_per_ml:.2f} zł/ml", float(av.offer.price_per_ml)))
                self._offers_tbl.setItem(r, 2, _NumericSortItem(f"{av.current_ml:g} ml", float(av.current_ml)))
                self._offers_tbl.setItem(r, 3, _NumericSortItem(f"{av.keep_ml:g} / {av.reserved_ml:g} ml", float(av.reserved_ml)))
                self._offers_tbl.setItem(r, 4, _NumericSortItem(f"{av.available_ml:g} ml", float(av.available_ml)))
                st_lbl = "Aktywna" if av.offer.active else "Wstrzymana"
                extra = f"{st_lbl} · {av.offer.note}" if av.offer.note else st_lbl
                self._offers_tbl.setItem(r, 5, QTableWidgetItem(extra))
        finally:
            self._offers_tbl.setSortingEnabled(prev_off_sort)

        q = self._res_search.text().strip().casefold()
        hide_closed = self._chk_hide_closed.isChecked()
        st_flt = str(self._res_status_flt.currentData() or "all") if hasattr(self, "_res_status_flt") else "all"
        shown_res = []
        for res in reservations:
            if hide_closed and res.status in ("shipped", "cancelled"):
                continue
            if st_flt == "open" and res.status == "cancelled":
                continue
            if st_flt in _RES_STATUS_LABELS and res.status != st_flt:
                continue
            p_name = offer_names.get(res.offer_id, f"#{res.offer_id}")
            if q and q not in f"{res.buyer_name} {p_name} {res.note}".casefold():
                continue
            shown_res.append(res)
        total_pln = sum(float(r.total_pln) for r in shown_res if r.status != "cancelled")
        self._tabs.setTabText(1, f"📋 Rezerwacje ({len(shown_res)} · {total_pln:.0f} zł)" if shown_res else "📋 Rezerwacje kupujących")

        prev_res_sort = self._res_tbl.isSortingEnabled()
        self._res_tbl.setSortingEnabled(False)
        try:
            self._res_tbl.setRowCount(len(shown_res))
            for r, res in enumerate(shown_res):
                it_b = QTableWidgetItem(res.buyer_name)
                if res.id is not None:
                    it_b.setData(Qt.ItemDataRole.UserRole, int(res.id))
                it_b.setData(Qt.ItemDataRole.UserRole + 1, res)
                self._res_tbl.setItem(r, 0, it_b)
                self._res_tbl.setItem(r, 1, QTableWidgetItem(offer_names.get(res.offer_id, f"#{res.offer_id}")))
                self._res_tbl.setItem(r, 2, _NumericSortItem(f"{res.volume_ml:g} ml", float(res.volume_ml)))
                self._res_tbl.setItem(r, 3, _NumericSortItem(f"{res.total_pln:.2f} zł", float(res.total_pln)))
                self._res_tbl.setItem(r, 4, QTableWidgetItem(_RES_STATUS_LABELS.get(res.status, res.status)))
                self._res_tbl.setItem(r, 5, QTableWidgetItem(res.note or "—"))
        finally:
            self._res_tbl.setSortingEnabled(prev_res_sort)

        self._refresh_export_preview()

    def _parsed_listing_sizes(self) -> tuple[int, ...]:
        raw = self._listing_sizes_edit.text() if hasattr(self, "_listing_sizes_edit") else "5, 10"
        vals: list[int] = []
        for tok in raw.replace(";", ",").split(","):
            tok = tok.strip().lower().replace("ml", "").strip()
            if tok.isdigit() and int(tok) > 0:
                vals.append(int(tok))
        return tuple(dict.fromkeys(vals)) or (5, 10)

    def _refresh_export_preview(self) -> None:
        fmt = str(self._fmt_combo.currentData() or "markdown")
        hdr = self._listing_header_edit.text().strip() if hasattr(self, "_listing_header_edit") else "Rozlewka / Stragan — dostępne dekanty"
        ship = self._listing_ship_edit.text().strip() if hasattr(self, "_listing_ship_edit") else "Wysyłka: InPost 17 zł | Szkło/atomizer: 3–4 zł"
        sizes = self._parsed_listing_sizes()
        self._listing_preview.setPlainText(
            format_stragan_listing(self._avail_items, fmt=fmt, header=hdr, shipping_note=ship, sizes_ml=sizes)
        )

    def _on_copy_listing(self) -> None:
        txt = self._listing_preview.toPlainText().strip()
        if txt:
            copy_text_with_button_feedback(
                self._btn_copy_listing,
                txt,
                feedback_text="✓ Skopiowano!",
                reset_text="📋 Kopiuj ogłoszenie",
            )

    def _on_save_png(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz cennik rozlewek PNG", "cennik_rozlewek.png", "PNG (*.png)")
        if not path:
            return
        out_path = Path(path)
        if out_path.suffix.lower() != ".png":
            out_path = out_path.with_suffix(".png")
        hdr = self._listing_header_edit.text().strip() if hasattr(self, "_listing_header_edit") else "Cennik Rozlewek"
        sizes_txt = " / ".join(str(s) for s in self._parsed_listing_sizes())
        img = render_decant_pricelist_card(
            self._avail_items,
            title=hdr or "Cennik Rozlewek",
            subtitle=f"Dostępne pojemności: {sizes_txt} ml",
            palette=self._palette,
        )
        if img.save(str(out_path), "PNG"):
            self._status_lbl.setText(f"✓ Zapisano cennik PNG do {out_path.name}")
        else:
            self._status_lbl.setText(f"⚠ Nie udało się zapisać do {out_path.name}")
