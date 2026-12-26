"""Dialog Kreatora Straganu, Rozlewek i Rezerwacji z edycją, walidacją i księgowaniem w Księdze."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QStringListModel, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QCompleter,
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

from src.collection_filter import normalize_search_text, parse_search_query
from src.database import PerfumeDatabase
from src.db_decant_studio_mixin import DecantReservation
from src.db_transactions_mixin import LedgerTransaction
from src.decant_studio import (
    DEFAULT_GLASS_COSTS,
    OfferAvailability,
    compute_offer_availability,
    format_stragan_listing,
    render_decant_pricelist_pages,
)
from src.models import Perfume, effective_offer_price_per_100ml
from src.ui.saved_views import profile_pref_key, read_profile_pref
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
        self._editing_offer_id: int | None = None
        self._editing_res_id: int | None = None
        self._temp_paused_offer_idx: int | None = None
        self._undo_stack: list[tuple[str, object]] = []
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
        self._btn_suggest_ppm = QPushButton("↳ Sugeruj zł/ml")
        self._btn_suggest_ppm.setToolTip("Wylicza stawkę z ostatniego zakupu w Księdze lub ceny PerfumeHub (zaokr. do 0.10 zł)")
        self._btn_suggest_ppm.clicked.connect(self._on_suggest_ppm)
        self._keep_spin = QDoubleSpinBox()
        self._keep_spin.setRange(0.0, 500.0)
        self._keep_spin.setValue(20.0)
        self._keep_spin.setPrefix("zostaw ")
        self._keep_spin.setSuffix(" ml")
        self._chk_active = QCheckBox("Aktywna")
        self._chk_active.setChecked(True)
        self._btn_save_offer = QPushButton("＋ Dodaj / aktualizuj")
        self._btn_save_offer.setProperty("variant", "primary")
        self._btn_save_offer.clicked.connect(self._on_upsert_offer)
        self._btn_cancel_offer_edit = QPushButton("Anuluj edycję")
        self._btn_cancel_offer_edit.clicked.connect(self._reset_offer_form)
        self._btn_cancel_offer_edit.hide()
        row.addWidget(self._perf_combo, 1)
        row.addWidget(self._ppm_spin)
        row.addWidget(self._btn_suggest_ppm)
        row.addWidget(self._keep_spin)
        row.addWidget(self._chk_active)
        row.addWidget(self._btn_cancel_offer_edit)
        row.addWidget(self._btn_save_offer)
        ol.addLayout(row)

        self._offer_note_edit = QLineEdit()
        self._offer_note_edit.setPlaceholderText("Opcjonalna notatka do oferty (np. flakon z pudełkiem, batch)...")
        self._offers_search = QLineEdit()
        self._offers_search.setClearButtonEnabled(True)
        self._offers_search.setMaximumWidth(260)
        self._offers_search.setPlaceholderText("🔎 Szukaj oferty / notatki...")
        self._offers_search.textChanged.connect(self._refresh)
        off_note_row = QHBoxLayout()
        self._btn_offers_clear_flt = QPushButton("✕ Wyczyść")
        self._btn_offers_clear_flt.setToolTip("Czyści wyszukiwarkę ofert")
        self._btn_offers_clear_flt.clicked.connect(lambda: self._offers_search.clear())
        self._btn_offers_clear_flt.hide()
        off_note_row.addWidget(self._offer_note_edit, 1)
        off_note_row.addWidget(self._offers_search)
        off_note_row.addWidget(self._btn_offers_clear_flt)
        ol.addLayout(off_note_row)

        self._offers_tbl = QTableWidget(0, 6)
        self._offers_tbl.setHorizontalHeaderLabels(["Perfum", "Stawka", "Stan (ml)", "Rezerwa / Zarez.", "Dostępne ml", "Status / Notatka"])
        self._offers_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._offers_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._offers_tbl.verticalHeader().setVisible(False)
        self._offers_tbl.itemDoubleClicked.connect(lambda _it: self._on_load_offer_to_form())
        self._offers_tbl.itemSelectionChanged.connect(self._sync_action_buttons)
        self._offers_tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._offers_tbl.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self._offers_tbl.setSortingEnabled(True)
        ol.addWidget(self._offers_tbl, 1)
        self._offers_empty_lbl = set_plain_text_format(QLabel(""))
        self._offers_empty_lbl.setProperty("muted", True)
        self._offers_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._offers_empty_lbl.hide()
        ol.addWidget(self._offers_empty_lbl)

        off_acts = QHBoxLayout()
        self._btn_edit_offer = QPushButton("✏️ Edytuj ofertę")
        self._btn_edit_offer.clicked.connect(self._on_load_offer_to_form)
        self._btn_toggle_offer = QPushButton("⏯ Wstrzymaj / Wznów")
        self._btn_toggle_offer.clicked.connect(self._on_toggle_offer_active)
        self._btn_del_offer = QPushButton("🗑 Usuń wybraną ofertę")
        self._btn_del_offer.setProperty("variant", "danger")
        self._btn_del_offer.clicked.connect(self._on_delete_offer)
        self._btn_undo_off = QPushButton("↩ Cofnij")
        self._btn_undo_off.setToolTip("Cofa ostatnie usunięcie oferty lub rezerwacji (Ctrl+Z)")
        self._btn_undo_off.clicked.connect(self._on_undo)
        self._btn_undo_off.hide()
        off_acts.addWidget(self._btn_edit_offer)
        off_acts.addWidget(self._btn_toggle_offer)
        off_acts.addWidget(self._btn_del_offer)
        off_acts.addWidget(self._btn_undo_off)
        off_acts.addStretch()
        ol.addLayout(off_acts)
        self._tabs.addTab(t_off, "🧴 Oferty rozlewki")

        # Tab 2: Rezerwacje
        t_res = QWidget()
        rl = QVBoxLayout(t_res)
        r_row = QHBoxLayout()
        self._res_offer_combo = QComboBox()
        self._res_offer_combo.setEditable(True)
        self._res_offer_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if (rcomp := self._res_offer_combo.completer()) is not None:
            rcomp.setFilterMode(Qt.MatchFlag.MatchContains)
            rcomp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._buyer_edit = QLineEdit()
        self._buyer_edit.setPlaceholderText("Nick kupującego...")
        self._buyer_completer_model = QStringListModel([], self)
        self._buyer_completer = QCompleter(self._buyer_completer_model, self)
        self._buyer_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._buyer_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._buyer_edit.setCompleter(self._buyer_completer)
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
        self._btn_res_clear_flt = QPushButton("✕ Wyczyść")
        self._btn_res_clear_flt.setToolTip("Resetuje wyszukiwarkę i filtry rezerwacji")
        self._btn_res_clear_flt.clicked.connect(self._clear_res_filters)
        self._btn_res_clear_flt.hide()
        r_row2.addWidget(self._res_note_edit, 1)
        r_row2.addWidget(self._res_search)
        r_row2.addWidget(self._res_status_flt)
        r_row2.addWidget(self._chk_hide_closed)
        r_row2.addWidget(self._btn_res_clear_flt)
        rl.addLayout(r_row2)

        self._res_tbl = QTableWidget(0, 8)
        self._res_tbl.setHorizontalHeaderLabels(["Kupujący", "Perfum", "ml", "Płyn", "Szkło", "Razem", "Status", "Notatka"])
        self._res_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._res_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._res_tbl.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._res_tbl.verticalHeader().setVisible(False)
        self._res_tbl.itemDoubleClicked.connect(lambda _it: self._on_edit_reservation())
        self._res_tbl.itemSelectionChanged.connect(self._sync_action_buttons)
        self._res_tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._res_tbl.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self._res_tbl.setSortingEnabled(True)
        rl.addWidget(self._res_tbl, 1)
        self._res_empty_lbl = set_plain_text_format(QLabel(""))
        self._res_empty_lbl.setProperty("muted", True)
        self._res_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._res_empty_lbl.hide()
        rl.addWidget(self._res_empty_lbl)

        r_acts = QHBoxLayout()
        self._chk_book_ledger = QCheckBox("Zaksięguj sprzedaż w Księdze")
        self._chk_book_ledger.setChecked(True)
        self._btn_edit_res = QPushButton("✏️ Edytuj")
        self._btn_edit_res.clicked.connect(self._on_edit_reservation)
        self._btn_paid_res = QPushButton("💰 Opłacone")
        self._btn_paid_res.setToolTip("Oznacza wszystkie zaznaczone rezerwacje jako Opłacone")
        self._btn_paid_res.clicked.connect(lambda: self._set_res_status("paid"))
        self._btn_ship_res = QPushButton("📦 Wysłane")
        self._btn_ship_res.setToolTip("Oznacza wszystkie zaznaczone rezerwacje jako Wysłane (odejmuje ml i księguje)")
        self._btn_ship_res.clicked.connect(self._on_mark_shipped)
        self._btn_buyer_summary = QPushButton("🧾 Podsumowanie PM")
        self._btn_buyer_summary.setToolTip("Grupuje aktywne/opłacone rezerwacje wybranego kupującego z kosztem wysyłki i kopiuje wiadomość")
        self._btn_buyer_summary.clicked.connect(self._on_copy_buyer_summary)
        self._btn_unship_res = QPushButton("↩ Cofnij wysyłkę")
        self._btn_unship_res.clicked.connect(self._on_revert_shipped)
        self._btn_cancel_res = QPushButton("✕ Anuluj rez.")
        self._btn_cancel_res.clicked.connect(lambda: self._set_res_status("cancelled"))
        self._btn_rm_res = QPushButton("🗑 Usuń")
        self._btn_rm_res.setProperty("variant", "danger")
        self._btn_rm_res.clicked.connect(self._on_delete_reservation)
        self._btn_undo_res = QPushButton("↩ Cofnij")
        self._btn_undo_res.setToolTip("Cofa ostatnie usunięcie oferty lub rezerwacji (Ctrl+Z)")
        self._btn_undo_res.clicked.connect(self._on_undo)
        self._btn_undo_res.hide()
        btn_labels = QPushButton("🏷 Etykiety...")
        btn_labels.setToolTip("Otwórz Generator Etykiet A4 dla rezerwacji")
        btn_labels.setVisible(self._on_open_labels is not None)
        btn_labels.clicked.connect(self._on_open_labels_clicked)
        r_acts.addWidget(self._chk_book_ledger)
        r_acts.addWidget(self._btn_edit_res)
        r_acts.addWidget(self._btn_paid_res)
        r_acts.addWidget(self._btn_ship_res)
        r_acts.addWidget(self._btn_buyer_summary)
        r_acts.addWidget(self._btn_unship_res)
        r_acts.addWidget(self._btn_cancel_res)
        r_acts.addWidget(self._btn_rm_res)
        r_acts.addWidget(self._btn_undo_res)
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
        self._fmt_combo.currentIndexChanged.connect(self._on_listing_pref_changed)
        self._chk_include_glass = QCheckBox("Dolicz koszt szkła")
        self._chk_include_glass.setChecked(False)
        self._chk_include_glass.toggled.connect(self._on_listing_pref_changed)
        self._chk_include_low_ml = QCheckBox("Pokaż resztki (< min ml)")
        self._chk_include_low_ml.setChecked(True)
        self._chk_include_low_ml.toggled.connect(self._on_listing_pref_changed)
        self._listing_skipped_lbl = set_plain_text_format(QLabel(""))
        self._listing_skipped_lbl.setProperty("muted", True)
        self._btn_copy_listing = QPushButton("📋 Kopiuj ogłoszenie")
        self._btn_copy_listing.clicked.connect(self._on_copy_listing)
        btn_png = QPushButton("🖼️ Zapisz cennik PNG...")
        btn_png.clicked.connect(self._on_save_png)
        erow.addWidget(self._fmt_combo)
        erow.addWidget(self._chk_include_glass)
        erow.addWidget(self._chk_include_low_ml)
        erow.addWidget(self._btn_copy_listing)
        erow.addWidget(btn_png)
        erow.addStretch()
        erow.addWidget(self._listing_skipped_lbl)
        el.addLayout(erow)
        self._listing_preview = QPlainTextEdit()
        self._listing_preview.setReadOnly(True)
        el.addWidget(self._listing_preview, 1)
        self._tabs.addTab(t_exp, "📤 Ogłoszenie i Cennik PNG")
        self._load_listing_prefs()

        root.addWidget(self._tabs, 1)
        b_row = QHBoxLayout()
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        b_row.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        b_row.addWidget(btn_close)
        root.addLayout(b_row)
        QShortcut(
            QKeySequence("Ctrl+Z"),
            self,
            activated=self._on_undo_shortcut,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )
        from src.ui.widgets import bind_table_delete_shortcut  # noqa: PLC0415

        bind_table_delete_shortcut(self._offers_tbl, self._on_delete_offer)
        bind_table_delete_shortcut(self._res_tbl, self._on_delete_reservation)

    def _listing_prefs_key(self) -> str:
        pid = getattr(self._db, "active_profile_id", None)
        return profile_pref_key("decant_listing_prefs", pid)

    def _load_listing_prefs(self) -> None:
        import json  # noqa: PLC0415

        getter = getattr(self._db, "get_setting", None)
        if getter is None:
            return
        pid = getattr(self._db, "active_profile_id", None)
        raw = read_profile_pref(getter, "decant_listing_prefs", pid, "")
        loaded = False
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    loaded = True
                    for widget, key in (
                        (self._listing_header_edit, "header"),
                        (self._listing_ship_edit, "shipping_note"),
                        (self._listing_sizes_edit, "sizes_ml"),
                    ):
                        if isinstance(data.get(key), str):
                            widget.blockSignals(True)
                            widget.setText(data[key])
                            widget.blockSignals(False)
                    if isinstance(data.get("fmt"), str):
                        pos = self._fmt_combo.findData(data["fmt"])
                        if pos >= 0:
                            self._fmt_combo.blockSignals(True)
                            self._fmt_combo.setCurrentIndex(pos)
                            self._fmt_combo.blockSignals(False)
                    if isinstance(data.get("include_glass"), bool):
                        self._chk_include_glass.blockSignals(True)
                        self._chk_include_glass.setChecked(data["include_glass"])
                        self._chk_include_glass.blockSignals(False)
                    if isinstance(data.get("include_low_ml"), bool):
                        self._chk_include_low_ml.blockSignals(True)
                        self._chk_include_low_ml.setChecked(data["include_low_ml"])
                        self._chk_include_low_ml.blockSignals(False)
            except (ValueError, TypeError):
                pass
        if not loaded or not self._listing_ship_edit.text().strip():
            def_ship = read_profile_pref(getter, "decant_default_shipping_pln", pid, "")
            if def_ship.replace(".", "", 1).isdigit() and float(def_ship) > 0:
                self._listing_ship_edit.blockSignals(True)
                self._listing_ship_edit.setText(f"Wysyłka: {float(def_ship):g} zł | Szkło/atomizer: 3–4 zł")
                self._listing_ship_edit.blockSignals(False)

    def _save_listing_prefs(self) -> None:
        import json  # noqa: PLC0415

        setter = getattr(self._db, "set_setting", None)
        if setter is None:
            return
        payload = {
            "header": self._listing_header_edit.text(),
            "shipping_note": self._listing_ship_edit.text(),
            "sizes_ml": self._listing_sizes_edit.text(),
            "fmt": str(self._fmt_combo.currentData() or "markdown"),
            "include_glass": self._chk_include_glass.isChecked(),
            "include_low_ml": self._chk_include_low_ml.isChecked(),
        }
        setter(self._listing_prefs_key(), json.dumps(payload, ensure_ascii=False))

    def _on_listing_pref_changed(self) -> None:
        self._save_listing_prefs()
        self._refresh_export_preview()

    def _on_suggest_ppm(self) -> None:
        pid = self._resolve_combo_data(self._perf_combo)
        if not isinstance(pid, int):
            self._status_lbl.setText("⚠ Wybierz lub wpisz poprawną nazwę flakonu z Kolekcji.")
            return
        perf = self._owned_by_id.get(pid)
        suggested: float | None = None
        source = ""
        if hasattr(self._db, "list_transactions"):
            for tx in self._db.list_transactions(perfume_id=pid, tx_type="buy"):
                if tx.amount_pln > 0 and tx.volume_ml and tx.volume_ml > 0:
                    suggested = float(tx.amount_pln) / float(tx.volume_ml)
                    source = "ostatni zakup w Księdze"
                    break
        if suggested is None and perf is not None:
            p100 = effective_offer_price_per_100ml(perf)
            if p100 is not None and p100 > 0:
                suggested = p100 / 100.0
                source = "PerfumeHub / cena własna"
        if suggested is not None and suggested > 0:
            rounded = max(0.1, round(suggested * 10.0) / 10.0)
            self._ppm_spin.setValue(rounded)
            self._status_lbl.setText(f"↳ Zasugerowano {rounded:.2f} zł/ml ({source})")
        else:
            self._status_lbl.setText("⚠ Brak ceny zakupu w Księdze i ceny PerfumeHub dla tego flakonu.")

    def _sync_default_glass_cost(self, vol: float) -> None:
        if self._editing_res_id is None and round(vol) in DEFAULT_GLASS_COSTS:
            self._glass_spin.setValue(DEFAULT_GLASS_COSTS[round(vol)])

    def _reset_offer_form(self) -> None:
        self._editing_offer_id = None
        self._perf_combo.setEnabled(True)
        self._ppm_spin.setValue(4.0)
        self._keep_spin.setValue(20.0)
        self._chk_active.setChecked(True)
        self._offer_note_edit.clear()
        self._btn_save_offer.setText("＋ Dodaj / aktualizuj")
        self._btn_cancel_offer_edit.hide()

    def _resolve_combo_data(self, combo: QComboBox) -> int | None:
        cur_txt = combo.currentText().strip()
        cur_idx = combo.currentIndex()
        pid = combo.currentData()
        if isinstance(pid, int) and (not cur_txt or (0 <= cur_idx < combo.count() and combo.itemText(cur_idx).strip() == cur_txt)):
            return int(pid)
        if cur_txt:
            cf = cur_txt.casefold()
            for i in range(combo.count()):
                if combo.itemText(i).strip().casefold() == cf:
                    combo.setCurrentIndex(i)
                    data = combo.itemData(i)
                    return int(data) if isinstance(data, int) else None
        return None

    def _clear_res_filters(self) -> None:
        self._res_search.blockSignals(True)
        self._res_search.clear()
        self._res_search.blockSignals(False)
        self._res_status_flt.blockSignals(True)
        self._res_status_flt.setCurrentIndex(0)
        self._res_status_flt.blockSignals(False)
        self._chk_hide_closed.blockSignals(True)
        self._chk_hide_closed.setChecked(False)
        self._chk_hide_closed.blockSignals(False)
        self._refresh()

    def _on_upsert_offer(self) -> None:
        if self._editing_offer_id is not None:
            av_edit = self._avail_by_offer_id.get(self._editing_offer_id)
            pid: int | None = int(av_edit.offer.perfume_id) if av_edit is not None else self._resolve_combo_data(self._perf_combo)
        else:
            pid = self._resolve_combo_data(self._perf_combo)
        if not isinstance(pid, int):
            self._status_lbl.setText("⚠ Wybierz istniejący zapach z listy rozwijanej.")
            return
        new_ppm = float(self._ppm_spin.value())
        new_keep = float(self._keep_spin.value())
        new_active = self._chk_active.isChecked()
        new_note = self._offer_note_edit.text().strip()
        existing_av = next((av for av in self._avail_by_offer_id.values() if int(av.offer.perfume_id) == int(pid)), None)
        if existing_av is not None:
            if self._editing_offer_id is None:
                reply = show_plain_message(
                    self,
                    "Oferta już istnieje",
                    f"„{existing_av.perfume.display_title}” ma już zapisaną ofertę:\n"
                    f"• Obecna: {existing_av.offer.price_per_ml:.2f} zł/ml · zostaw {existing_av.offer.keep_ml:g} ml\n"
                    f"• Nowa: {new_ppm:.2f} zł/ml · zostaw {new_keep:g} ml\n\n"
                    "Nadpisać istniejącą ofertę?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            from dataclasses import replace  # noqa: PLC0415

            self._undo_stack.append(("offer_overwrite", replace(existing_av.offer)))
            self._sync_undo_buttons()
        self._db.upsert_decant_offer(
            pid,
            price_per_ml=new_ppm,
            keep_ml=new_keep,
            active=new_active,
            note=new_note,
        )
        self._reset_offer_form()
        self._status_lbl.setText(
            "✓ Zaktualizowano ofertę rozlewki (Ctrl+Z aby cofnąć)" if existing_av is not None else "✓ Zapisano ofertę rozlewki"
        )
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
        self._editing_offer_id = int(av.offer.id) if av.offer.id is not None else None
        idx = self._perf_combo.findData(int(av.offer.perfume_id))
        if idx >= 0:
            self._perf_combo.setCurrentIndex(idx)
        self._perf_combo.setEnabled(False)
        self._ppm_spin.setValue(float(av.offer.price_per_ml))
        self._keep_spin.setValue(float(av.offer.keep_ml))
        self._chk_active.setChecked(bool(av.offer.active))
        self._offer_note_edit.setText(av.offer.note)
        self._btn_save_offer.setText("💾 Zapisz ofertę")
        self._btn_cancel_offer_edit.show()
        self._status_lbl.setText(f"✎ Edytujesz ofertę: {av.perfume.display_title}")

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
        av_backup = self._avail_by_offer_id.get(oid)
        if av_backup is not None:
            self._undo_stack.append(("offer", (av_backup.offer, list(linked_res))))
            self._sync_undo_buttons()
        for sres in shipped_res:
            self._revert_shipped_effects(sres, target_status="cancelled")
        if self._editing_res_id is not None:
            editing_res = next((r for r in self._db.list_decant_reservations() if r.id == self._editing_res_id), None)
            if editing_res is None or editing_res.offer_id == oid:
                self._reset_res_form()
        if self._editing_offer_id == oid:
            self._reset_offer_form()
        self._db.delete_decant_offer(oid)
        self._refresh()

    def _sync_undo_buttons(self) -> None:
        has_u = bool(self._undo_stack)
        txt = f"↩ Cofnij ({len(self._undo_stack)})" if len(self._undo_stack) > 1 else "↩ Cofnij"
        for b in (getattr(self, "_btn_undo_off", None), getattr(self, "_btn_undo_res", None)):
            if b is not None:
                b.setText(txt)
                b.setVisible(has_u)

    def _on_undo_shortcut(self) -> None:
        if isinstance(self.focusWidget(), (QLineEdit, QDoubleSpinBox, QPlainTextEdit)):
            return
        self._on_undo()

    def _on_undo(self) -> None:
        if not self._undo_stack:
            return
        kind, payload = self._undo_stack.pop()
        if kind == "offer_overwrite" and hasattr(payload, "perfume_id"):
            prev_off = payload
            self._db.upsert_decant_offer(
                int(prev_off.perfume_id),
                price_per_ml=float(prev_off.price_per_ml),
                keep_ml=float(prev_off.keep_ml),
                active=bool(prev_off.active),
                note=str(prev_off.note or ""),
            )
            self._status_lbl.setText("↩ Przywrócono poprzednie parametry oferty")
        elif kind == "offer" and isinstance(payload, tuple):
            off, res_list = payload
            restored = self._db.upsert_decant_offer(
                int(off.perfume_id),
                price_per_ml=float(off.price_per_ml),
                keep_ml=float(off.keep_ml),
                active=bool(off.active),
                note=str(off.note or ""),
            )
            shipped_downgraded = 0
            if restored.id is not None:
                for rr in reversed(res_list):
                    if rr.status == "shipped":
                        shipped_downgraded += 1
                    self._db.add_decant_reservation(
                        int(restored.id),
                        rr.buyer_name,
                        float(rr.volume_ml),
                        glass_cost_pln=float(rr.glass_cost_pln),
                        total_pln=float(rr.total_pln),
                        status="paid" if rr.status == "shipped" else rr.status,
                        note=rr.note,
                        created_at=rr.created_at or None,
                    )
            warn_s = (
                f" · ⚠ {shipped_downgraded} wysłanych przywrócono jako „Opłacone” (bez wpisu w Księdze / odjęcia ml)"
                if shipped_downgraded
                else ""
            )
            self._status_lbl.setText(f"↩ Przywrócono ofertę ({len(res_list)} rezerwacji){warn_s}")
        elif kind == "res" and isinstance(payload, list):
            restored_cnt = 0
            skipped_missing = 0
            shipped_downgraded = 0
            for rr in payload:
                try:
                    self._db.add_decant_reservation(
                        int(rr.offer_id),
                        rr.buyer_name,
                        float(rr.volume_ml),
                        glass_cost_pln=float(rr.glass_cost_pln),
                        total_pln=float(rr.total_pln),
                        status="paid" if rr.status == "shipped" else rr.status,
                        note=rr.note,
                        created_at=rr.created_at or None,
                    )
                    if rr.status == "shipped":
                        shipped_downgraded += 1
                    restored_cnt += 1
                except ValueError:
                    skipped_missing += 1
            parts_u = [f"↩ Przywrócono {restored_cnt} rezerwacji"]
            if skipped_missing:
                parts_u.append(f"pominięto {skipped_missing} (usunięta oferta)")
            if shipped_downgraded:
                parts_u.append(f"⚠ {shipped_downgraded} wysłanych przywrócono jako „Opłacone” (bez wpisu w Księdze / odjęcia ml)")
            self._status_lbl.setText(" · ".join(parts_u))
        self._sync_undo_buttons()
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
            sel_res_ids = {int(rid) for rid in self._selected_res_ids()}
            try:
                self._on_open_labels(  # type: ignore[call-arg]
                    start_from_reservations=True,
                    selected_reservation_ids=sel_res_ids if sel_res_ids else None,
                )
            except TypeError:
                try:
                    self._on_open_labels(start_from_reservations=True)  # type: ignore[call-arg]
                except TypeError:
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
        oid = self._resolve_combo_data(self._res_offer_combo)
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
            preserve_total = (
                existing is not None
                and int(existing.offer_id) == oid
                and abs(float(existing.volume_ml) - vol) < 1e-6
                and abs(float(existing.glass_cost_pln) - glass) < 1e-6
            )
            res = self._db.update_decant_reservation(
                self._editing_res_id,
                offer_id=oid,
                buyer_name=buyer,
                volume_ml=vol,
                glass_cost_pln=glass,
                total_pln=float(existing.total_pln) if preserve_total and existing is not None else None,
                note=note,
            )
            ml_warnings: list[str] = []
            if res is not None and existing is not None and existing.status == "shipped":
                offers_by_id = {int(o.id): o for o in self._db.list_decant_offers() if o.id is not None}
                old_off = offers_by_id.get(int(existing.offer_id))
                new_off = offers_by_id.get(oid)
                if int(existing.offer_id) == oid and new_off is not None:
                    delta = float(existing.volume_ml) - vol
                    if abs(delta) > 1e-6 and (w := self._adjust_bottle_ml(new_off.perfume_id, delta)):
                        ml_warnings.append(w)
                else:
                    if old_off is not None and (w := self._adjust_bottle_ml(old_off.perfume_id, float(existing.volume_ml))):
                        ml_warnings.append(w)
                    if new_off is not None and (w := self._adjust_bottle_ml(new_off.perfume_id, -vol)):
                        ml_warnings.append(w)
                linked_txs = self._db.find_transactions_by_note_token(f"[rez#{self._editing_res_id}]", tx_type="sell")
                if linked_txs and new_off is not None:
                    p_new = self._owned_by_id.get(new_off.perfume_id)
                    tag_token = f"[rez#{self._editing_res_id}]"
                    buyer_pat = re.compile(r"Rozlewka dla:\s*.*?(?=\s*\[rez#\d+\]|$)")
                    for ltx in linked_txs:
                        if ltx.id is None:
                            continue
                        old_tn = (ltx.tracking_note or "").strip()
                        if buyer_pat.search(old_tn):
                            new_tn = buyer_pat.sub(lambda _m, bn=res.buyer_name: f"Rozlewka dla: {bn}", old_tn, count=1)
                        elif old_tn and tag_token in old_tn:
                            new_tn = f"Rozlewka dla: {res.buyer_name} {tag_token}"
                        else:
                            new_tn = f"Rozlewka dla: {res.buyer_name} {tag_token}"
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
                                tracking_note=new_tn,
                            ),
                        )
            if res is not None:
                warn_tail = f" · {' · '.join(ml_warnings)}" if ml_warnings else ""
                self._status_lbl.setText(f"✓ Zaktualizowano rezerwację: {buyer} ({vol:g} ml){warn_tail}")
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

    def _adjust_bottle_ml(self, perfume_id: int, delta_ml: float, *, pending_updates: dict[int, int] | None = None) -> str:
        if perfume_id not in self._owned_by_id:
            return ""
        from src.models import parse_bottle_ml_state  # noqa: PLC0415

        p = self._owned_by_id[perfume_id]
        ml_state = parse_bottle_ml_state(p.volume, p.remaining_pct)
        if ml_state is None or ml_state[1] <= 0:
            return f"⚠ brak pojemności dla „{p.display_title}” — nie odjęto ml"
        cur_ml, cap_ml = ml_state
        pid_prof = getattr(self._db, "active_profile_id", None)
        acc_key = f"decant_ml_acc_p{int(pid_prof)}_{perfume_id}" if pid_prof is not None else f"decant_ml_acc_{perfume_id}"
        try:
            acc = float(self._db.get_setting(acc_key, "0") or 0.0)
        except ValueError:
            acc = 0.0
        target_ml = max(0.0, min(cap_ml, cur_ml + delta_ml + acc))
        exact_pct = (target_ml / cap_ml) * 100.0
        new_pct = max(0, min(100, round(exact_pct)))
        rem_ml = target_ml - (new_pct / 100.0) * cap_ml
        self._db.set_setting(acc_key, f"{rem_ml:.4f}")
        if new_pct != p.remaining_pct:
            p.remaining_pct = new_pct
            if pending_updates is not None:
                pending_updates[perfume_id] = new_pct
            elif self._on_rem_changed is not None:
                self._on_rem_changed(perfume_id, new_pct)
        return ""

    def _on_mark_shipped(self) -> None:
        rids = self._selected_res_ids()
        if not rids:
            return
        all_res = {int(r.id): r for r in self._db.list_decant_reservations() if r.id is not None}
        offers_by_id = {int(o.id): o for o in self._db.list_decant_offers() if o.id is not None}
        shipped_cnt = 0
        skipped_cancelled = 0
        total_ml = 0.0
        warnings: list[str] = []
        pending_rem: dict[int, int] = {}
        for rid in rids:
            res = all_res.get(rid)
            if res is None or res.status == "shipped":
                continue
            if res.status == "cancelled":
                skipped_cancelled += 1
                continue
            self._db.update_decant_reservation_status(rid, "shipped")
            offer = offers_by_id.get(int(res.offer_id))
            if offer is not None:
                warn_ml = self._adjust_bottle_ml(offer.perfume_id, -float(res.volume_ml), pending_updates=pending_rem)
                if warn_ml:
                    warnings.append(warn_ml)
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
        if self._on_rem_changed is not None:
            for pid, new_pct in pending_rem.items():
                self._on_rem_changed(pid, new_pct)
        parts: list[str] = []
        if shipped_cnt:
            parts.append(f"✓ Wysłano {shipped_cnt} odlewek (łącznie {total_ml:g} ml)")
        if skipped_cancelled:
            parts.append(f"pominięto anulowane: {skipped_cancelled}")
        parts.extend(warnings)
        if parts:
            self._status_lbl.setText(" · ".join(parts))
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
        pid_prof = getattr(self._db, "active_profile_id", None)
        ship_key = profile_pref_key("decant_default_shipping_pln", pid_prof)
        saved_ship = read_profile_pref(self._db.get_setting, "decant_default_shipping_pln", pid_prof, "17.0").strip()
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
        self._db.set_setting(ship_key, f"{ship_pln:.2f}")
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

    def _revert_shipped_effects(
        self,
        res: DecantReservation,
        *,
        target_status: str = "paid",
        pending_updates: dict[int, int] | None = None,
    ) -> str:
        if res.id is None:
            return ""
        rid = int(res.id)
        self._db.update_decant_reservation_status(rid, target_status)
        offer = next((o for o in self._db.list_decant_offers() if o.id == res.offer_id), None)
        warn_ml = ""
        if offer is not None:
            warn_ml = self._adjust_bottle_ml(offer.perfume_id, float(res.volume_ml), pending_updates=pending_updates)
        removed_tx = self._db.delete_transactions_by_note_token(f"[rez#{rid}]", tx_type="sell")
        tx_part = f" i usunięto wpis sprzedaży z Księgi ({removed_tx})" if removed_tx else ""
        status_lbl = _RES_STATUS_LABELS.get(target_status, target_status)
        warn_tail = f" · {warn_ml}" if warn_ml else ""
        self._status_lbl.setText(
            f"↩ Zmieniono status na „{status_lbl}” ({res.buyer_name}), przywrócono {res.volume_ml:g} ml{tx_part}{warn_tail}"
        )
        return warn_ml

    def _on_revert_shipped(self, *, confirm: bool = True) -> None:
        rids = self._selected_res_ids()
        if not rids:
            return
        all_res = {int(r.id): r for r in self._db.list_decant_reservations() if r.id is not None}
        targets = [all_res[rid] for rid in rids if rid in all_res and all_res[rid].status == "shipped"]
        if not targets:
            return
        if confirm:
            total_ml = sum(float(r.volume_ml) for r in targets)
            reply = show_plain_message(
                self,
                "Cofnij wysyłkę",
                f"Cofnąć status „Wysłane” dla {len(targets)} rezerwacji (przywróci {total_ml:g} ml do flakonów i usunie wpisy [rez#...] z Księgi)?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        reverted = 0
        pending_rem: dict[int, int] = {}
        warnings: list[str] = []
        for res in targets:
            if w := self._revert_shipped_effects(res, target_status="paid", pending_updates=pending_rem):
                warnings.append(w)
            reverted += 1
        if self._on_rem_changed is not None:
            for pid, new_pct in pending_rem.items():
                self._on_rem_changed(pid, new_pct)
        if reverted > 1:
            total_ml = sum(float(r.volume_ml) for r in targets)
            warn_tail = f" · {' · '.join(warnings)}" if warnings else ""
            self._status_lbl.setText(f"↩ Cofnięto wysyłkę dla {reverted} rezerwacji (przywrócono łącznie {total_ml:g} ml){warn_tail}")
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
        deleted_backup = [r for r in targets if r.id is not None]
        if deleted_backup:
            self._undo_stack.append(("res", deleted_backup))
            self._sync_undo_buttons()
        pending_rem: dict[int, int] = {}
        ml_warnings: list[str] = []
        for res in targets:
            if res.id is None:
                continue
            if res.status == "shipped":
                offer = offers_by_id.get(int(res.offer_id))
                if offer is not None and (w := self._adjust_bottle_ml(offer.perfume_id, float(res.volume_ml), pending_updates=pending_rem)):
                    ml_warnings.append(w)
                self._db.delete_transactions_by_note_token(f"[rez#{int(res.id)}]", tx_type="sell")
            self._db.delete_decant_reservation(int(res.id))
            if self._editing_res_id == res.id:
                self._reset_res_form()
        if self._on_rem_changed is not None:
            for pid, new_pct in pending_rem.items():
                self._on_rem_changed(pid, new_pct)
        if ml_warnings:
            self._status_lbl.setText(" · ".join(ml_warnings))
        self._refresh()

    def _sync_action_buttons(self) -> None:
        has_off_sel = self._offers_tbl.currentRow() >= 0 and self._offers_tbl.rowCount() > 0
        for b in (getattr(self, "_btn_edit_offer", None), getattr(self, "_btn_toggle_offer", None), getattr(self, "_btn_del_offer", None)):
            if b is not None:
                b.setEnabled(has_off_sel)
        rids = self._selected_res_ids()
        has_res_sel = bool(rids)
        for b in (
            getattr(self, "_btn_edit_res", None),
            getattr(self, "_btn_paid_res", None),
            getattr(self, "_btn_ship_res", None),
            getattr(self, "_btn_buyer_summary", None),
            getattr(self, "_btn_unship_res", None),
            getattr(self, "_btn_cancel_res", None),
            getattr(self, "_btn_rm_res", None),
        ):
            if b is not None:
                b.setEnabled(has_res_sel)

    def _refresh(self) -> None:
        prev_offer_id = None
        if self._offers_tbl.currentRow() >= 0 and (it0 := self._offers_tbl.item(self._offers_tbl.currentRow(), 0)) is not None:
            prev_offer_id = it0.data(Qt.ItemDataRole.UserRole)
        prev_res_ids = set(self._selected_res_ids())
        offers = self._db.list_decant_offers()
        reservations = self._db.list_decant_reservations()
        if hasattr(self, "_buyer_completer_model"):
            buyers = sorted({r.buyer_name.strip() for r in reservations if r.buyer_name.strip()}, key=str.casefold)
            self._buyer_completer_model.setStringList(buyers)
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

        raw_off_q = self._offers_search.text().strip() if hasattr(self, "_offers_search") else ""
        if hasattr(self, "_btn_offers_clear_flt"):
            self._btn_offers_clear_flt.setVisible(bool(raw_off_q))
        o_inc, o_exc = parse_search_query(raw_off_q) if raw_off_q else ([], [])
        shown_offers = [
            av
            for av in self._avail_items
            if (not o_inc and not o_exc)
            or (
                (hay := normalize_search_text(f"{av.perfume.display_title} {av.offer.note}")) is not None
                and all(t in hay for t in o_inc)
                and not any(t in hay for t in o_exc)
            )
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
        if prev_offer_id is not None:
            for r in range(self._offers_tbl.rowCount()):
                if (it_p := self._offers_tbl.item(r, 0)) is not None and it_p.data(Qt.ItemDataRole.UserRole) == prev_offer_id:
                    self._offers_tbl.selectRow(r)
                    break
        if hasattr(self, "_offers_empty_lbl"):
            if not shown_offers:
                self._offers_empty_lbl.setText(
                    "Brak ofert rozlewek — dodaj pierwszą powyżej."
                    if not self._avail_items
                    else "Brak ofert pasujących do wyszukiwania."
                )
                self._offers_empty_lbl.show()
            else:
                self._offers_empty_lbl.hide()

        raw_q = self._res_search.text().strip()
        r_inc, r_exc = parse_search_query(raw_q) if raw_q else ([], [])
        hide_closed = self._chk_hide_closed.isChecked()
        st_flt = str(self._res_status_flt.currentData() or "all") if hasattr(self, "_res_status_flt") else "all"
        if hasattr(self, "_btn_res_clear_flt"):
            self._btn_res_clear_flt.setVisible(bool(raw_q or hide_closed or st_flt != "all"))
        shown_res = []
        for res in reservations:
            if hide_closed and res.status in ("shipped", "cancelled"):
                continue
            if st_flt == "open" and res.status not in ("reserved", "paid"):
                continue
            if st_flt in _RES_STATUS_LABELS and res.status != st_flt:
                continue
            p_name = offer_names.get(res.offer_id, f"#{res.offer_id}")
            if r_inc or r_exc:
                hay = normalize_search_text(f"{res.buyer_name} {p_name} {res.note}")
                if any(t not in hay for t in r_inc) or any(t in hay for t in r_exc):
                    continue
            shown_res.append(res)
        if hide_closed and st_flt in ("shipped", "cancelled"):
            self._status_lbl.setText("ℹ Pole „Ukryj wysłane i anulowane” wyklucza aktualnie wybrany filtr statusu.")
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
                glass_v = float(res.glass_cost_pln or 0.0)
                liquid_v = max(0.0, float(res.total_pln) - glass_v)
                self._res_tbl.setItem(r, 0, it_b)
                self._res_tbl.setItem(r, 1, QTableWidgetItem(offer_names.get(res.offer_id, f"#{res.offer_id}")))
                self._res_tbl.setItem(r, 2, _NumericSortItem(f"{res.volume_ml:g} ml", float(res.volume_ml)))
                self._res_tbl.setItem(r, 3, _NumericSortItem(f"{liquid_v:.2f} zł", liquid_v))
                self._res_tbl.setItem(r, 4, _NumericSortItem(f"{glass_v:.2f} zł", glass_v))
                self._res_tbl.setItem(r, 5, _NumericSortItem(f"{res.total_pln:.2f} zł", float(res.total_pln)))
                self._res_tbl.setItem(r, 6, QTableWidgetItem(_RES_STATUS_LABELS.get(res.status, res.status)))
                self._res_tbl.setItem(r, 7, QTableWidgetItem(res.note or "—"))
        finally:
            self._res_tbl.setSortingEnabled(prev_res_sort)
        if prev_res_ids:
            from PySide6.QtCore import QItemSelectionModel  # noqa: PLC0415

            sm = self._res_tbl.selectionModel()
            mdl = self._res_tbl.model()
            if sm is not None and mdl is not None:
                for r in range(self._res_tbl.rowCount()):
                    if (it_r := self._res_tbl.item(r, 0)) is not None and it_r.data(Qt.ItemDataRole.UserRole) in prev_res_ids:
                        sm.select(mdl.index(r, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        if hasattr(self, "_res_empty_lbl"):
            if not shown_res:
                self._res_empty_lbl.setText(
                    "Brak rezerwacji — dodaj pierwszą powyżej."
                    if not reservations
                    else "Brak rezerwacji pasujących do aktywnych filtrów."
                )
                self._res_empty_lbl.show()
            else:
                self._res_empty_lbl.hide()
        self._sync_action_buttons()
        self._refresh_export_preview()

    def _parsed_listing_sizes(self) -> tuple[float, ...]:
        raw = self._listing_sizes_edit.text() if hasattr(self, "_listing_sizes_edit") else "5, 10"
        vals: list[float] = []
        for tok in raw.replace(";", ",").split(","):
            tok_c = tok.strip().lower().replace("ml", "").replace(",", ".").strip()
            if not tok_c:
                continue
            try:
                v = float(tok_c)
            except ValueError:
                continue
            if v > 0:
                vals.append(int(v) if v.is_integer() else round(v, 1))
        return tuple(dict.fromkeys(vals)) or (5, 10)

    def _refresh_export_preview(self) -> None:
        fmt = str(self._fmt_combo.currentData() or "markdown")
        hdr = self._listing_header_edit.text().strip() if hasattr(self, "_listing_header_edit") else "Rozlewka / Stragan — dostępne dekanty"
        ship = self._listing_ship_edit.text().strip() if hasattr(self, "_listing_ship_edit") else "Wysyłka: InPost 17 zł | Szkło/atomizer: 3–4 zł"
        sizes = self._parsed_listing_sizes()
        inc_glass = self._chk_include_glass.isChecked() if hasattr(self, "_chk_include_glass") else False
        inc_low = self._chk_include_low_ml.isChecked() if hasattr(self, "_chk_include_low_ml") else True
        min_sz = min(sizes)
        active_all = [it for it in self._avail_items if it.offer.active]
        shown = [it for it in active_all if (it.available_ml > 0 if inc_low else it.available_ml >= min_sz)]
        skipped = max(0, len(active_all) - len(shown))
        if hasattr(self, "_listing_skipped_lbl"):
            self._listing_skipped_lbl.setText(f"Pominięto ofert: {skipped}" if skipped else "")
        self._listing_preview.setPlainText(
            format_stragan_listing(
                self._avail_items,
                fmt=fmt,
                header=hdr,
                shipping_note=ship,
                sizes_ml=sizes,
                include_glass=inc_glass,
                include_low_ml=inc_low,
            )
        )

    def _on_copy_listing(self) -> None:
        self._save_listing_prefs()
        txt = self._listing_preview.toPlainText().strip()
        if txt:
            copy_text_with_button_feedback(
                self._btn_copy_listing,
                txt,
                feedback_text="✓ Skopiowano!",
                reset_text="📋 Kopiuj ogłoszenie",
            )

    def _on_save_png(self) -> None:
        self._save_listing_prefs()
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz cennik rozlewek PNG", "cennik_rozlewek.png", "PNG (*.png)")
        if not path:
            return
        out_path = Path(path)
        if out_path.suffix.lower() != ".png":
            out_path = out_path.with_suffix(".png")
        hdr = self._listing_header_edit.text().strip() if hasattr(self, "_listing_header_edit") else "Cennik Rozlewek"
        sizes = self._parsed_listing_sizes()
        sizes_txt = " / ".join(str(s) for s in sizes)
        pages = render_decant_pricelist_pages(
            self._avail_items,
            title=hdr or "Cennik Rozlewek",
            subtitle=f"Dostępne pojemności: {sizes_txt} ml",
            sizes_ml=sizes,
            include_glass=self._chk_include_glass.isChecked() if hasattr(self, "_chk_include_glass") else False,
            include_low_ml=self._chk_include_low_ml.isChecked() if hasattr(self, "_chk_include_low_ml") else True,
            palette=self._palette,
        )
        existing_targets = [
            (out_path if len(pages) == 1 else out_path.with_name(f"{out_path.stem}_s{idx}{out_path.suffix}"))
            for idx in range(1, len(pages) + 1)
        ]
        existing_extra = [t for t in existing_targets[1:] if t.exists()]
        if existing_extra:
            names = ", ".join(t.name for t in existing_extra[:4])
            reply = show_plain_message(
                self,
                "Nadpisać dodatkowe strony PNG?",
                f"Następujące pliki stron już istnieją:\n{names}\n\nCzy je nadpisać?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        saved_paths: list[Path] = []
        for target, img in zip(existing_targets, pages, strict=False):
            if img.save(str(target), "PNG"):
                saved_paths.append(target)
        if saved_paths:
            self._status_lbl.setText(
                f"✓ Zapisano {len(saved_paths)} str. cennika PNG ({saved_paths[0].name})"
                if len(saved_paths) > 1
                else f"✓ Zapisano cennik PNG do {saved_paths[0].name}"
            )
        else:
            self._status_lbl.setText(f"⚠ Nie udało się zapisać do {out_path.name}")
