"""Okno importu wszystkich perfum z linku PerfumeHub.pl (np. /marki/..., tylko pełne flakony >= 50 ml)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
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
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import normalize_search_text, parse_search_query
from src.deduplicator import PerfumeMatchIndex
from src.enrichment.http_client import HttpClient, open_external_url
from src.enrichment.perfumehub import PerfumeHubVariant
from src.models import MAX_SHOP_NAME_LEN, Perfume, Shop
from src.perfumehub_importer import (
    PerfumeHubImportedOffer,
    PerfumeHubListingFilter,
    PerfumeHubScanSummary,
    is_valid_perfumehub_listing_url,
    scan_perfumehub_listing,
)
from src.ui.saved_views import profile_pref_key, read_profile_pref
from src.ui.shop_dialogs import ALL_SHOPS_ID, NEW_SHOP_SENTINEL
from src.ui.shop_picker_widget import populate_shop_target_combo, validate_new_shop_name
from src.ui.widgets import install_no_wheel_without_focus, set_plain_text_format, show_plain_message


class _NumericSortItem(QTableWidgetItem):
    """Komórka tabeli sortowana po wartości liczbowej."""

    def __init__(self, text: str, sort_val: float | None = None) -> None:
        super().__init__(text)
        self._sort_val = sort_val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericSortItem):
            if self._sort_val is None and other._sort_val is None:
                return False
            if self._sort_val is None:
                return False
            if other._sort_val is None:
                return True
            return self._sort_val < other._sort_val
        return super().__lt__(other)


@dataclass
class PerfumeHubImportResult:
    """Wybrane oferty z listingu PerfumeHub.pl wraz z celem zapisu w zakładce Sklepy."""

    offers: list[PerfumeHubImportedOffer]
    target_shop_id: int | None
    new_shop_name: str
    auto_enrich_rest: bool


class _PerfumeHubScanWorker(QThread):
    """Wątek tła skanujący listing PerfumeHub.pl i sprawdzający dostępność pełnych flakonów."""

    progress = Signal(int, int, str)  # current, total, product_name
    matchFound = Signal(object)  # PerfumeHubImportedOffer
    finishedSummary = Signal(object)  # PerfumeHubScanSummary

    def __init__(
        self,
        url: str,
        flt: PerfumeHubListingFilter,
        *,
        breaker=None,
        limiter=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._url = url
        self._flt = flt
        self._cancel_event = threading.Event()
        self._http = HttpClient(stop_event=self._cancel_event, breaker=breaker, limiter=limiter)

    def cancel(self) -> None:
        self._cancel_event.set()
        self._http.close()

    def run(self) -> None:
        try:
            summary = scan_perfumehub_listing(
                self._url,
                self._flt,
                http=self._http,
                cancel_event=self._cancel_event,
                on_progress=lambda cur, tot, name: self.progress.emit(cur, tot, name),
                on_match=lambda offer: self.matchFound.emit(offer),
            )
        finally:
            self._http.close()
        self.finishedSummary.emit(summary)


class PerfumeHubImportDialog(QDialog):
    """Dialog skanowania linku PerfumeHub.pl i masowego dodawania dostępnych pełnych flakonów do sklepu."""

    def __init__(
        self,
        shops: list[Shop],
        *,
        active_shop_id: int | None = None,
        owned_perfumes: list[Perfume] | None = None,
        all_shop_perfumes: list[Perfume] | None = None,
        initial_url: str = "",
        get_setting_cb=None,
        set_setting_cb=None,
        profile_id: int | None = None,
        breaker=None,
        limiter=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🌐 Importuj wszystkie perfumy z linku PerfumeHub.pl")
        self.resize(980, 680)
        self.setMinimumSize(760, 520)
        self.setModal(True)

        self._shops = list(shops)
        self._active_shop_id = active_shop_id
        self._owned_idx = PerfumeMatchIndex(owned_perfumes or [])
        self._shop_perfumes = list(all_shop_perfumes or [])
        self._get_setting = get_setting_cb
        self._set_setting = set_setting_cb
        self._profile_id = profile_id
        self._breaker = breaker
        self._limiter = limiter
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(100)
        self._filter_timer.timeout.connect(self._apply_results_filter)
        self._recent_urls: list[str] = []
        self._manual_check_overrides: set[int] = set()
        self._shop_idx_cache: dict[int | None, PerfumeMatchIndex] = {}
        self._offers: list[PerfumeHubImportedOffer] = []
        self._chosen_variants: dict[int, PerfumeHubVariant] = {}
        self._seen_offer_urls: set[str] = set()
        self._worker: _PerfumeHubScanWorker | None = None
        self.result_data: PerfumeHubImportResult | None = None

        prefill = initial_url.strip()
        if not prefill:
            cb = QApplication.clipboard()
            clip = cb.text().strip() if cb is not None else ""
            if is_valid_perfumehub_listing_url(clip):
                prefill = clip

        self._build_ui(prefill)
        self._load_scan_prefs()
        self._on_target_changed()

    def _build_ui(self, prefill_url: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🌐 Dodaj wszystkie dostępne flakony z linku PerfumeHub.pl")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        sub = QLabel(
            "Wklej link do marki lub wyszukiwania PerfumeHub.pl (np. /marki/al-haramain?genders[]=male&genders[]=unisex). "
            "Program sprawdzi każdą stronę produktu i wybierze wyłącznie oferty z dostępnymi pełnymi flakonami."
        )
        sub.setProperty("muted", True)
        sub.setWordWrap(True)
        root.addWidget(sub)

        # Wybór docelowego sklepu
        shop_box = QFrame()
        shop_box.setProperty("card", "subtle")
        sbl = QVBoxLayout(shop_box)
        sbl.setContentsMargins(12, 8, 12, 8)
        sbl.setSpacing(6)

        srow = QHBoxLayout()
        srow.addWidget(QLabel("🏪 Docelowy sklep:"))
        self._shop_combo = QComboBox()
        populate_shop_target_combo(
            self._shop_combo,
            self._shops,
            active_shop_id=self._active_shop_id,
            new_shop_sentinel=NEW_SHOP_SENTINEL,
            all_shops_id=ALL_SHOPS_ID,
            prefer_new_when_all=True,
        )
        self._shop_combo.currentIndexChanged.connect(self._on_target_changed)
        self._new_shop_edit = QLineEdit()
        self._new_shop_edit.setMaxLength(MAX_SHOP_NAME_LEN)
        self._new_shop_edit.setPlaceholderText("Nazwa nowego sklepu (np. PerfumeHub — Al Haramain)...")
        self._new_shop_edit.textChanged.connect(lambda: self._shop_err_lbl.hide())
        srow.addWidget(self._shop_combo, 1)
        srow.addWidget(self._new_shop_edit, 1)
        sbl.addLayout(srow)

        self._shop_err_lbl = set_plain_text_format(QLabel(""))
        self._shop_err_lbl.setProperty("tone", "danger")
        self._shop_err_lbl.hide()
        sbl.addWidget(self._shop_err_lbl)
        root.addWidget(shop_box)

        # URL + opcje
        url_row = QHBoxLayout()
        url_row.addWidget(QLabel("Link PerfumeHub:"))
        self._url_combo = QComboBox()
        self._url_combo.setEditable(True)
        self._url_edit = QLineEdit(prefill_url)
        self._url_edit.setPlaceholderText("https://perfumehub.pl/marki/al-haramain?genders%5B%5D=male&genders%5B%5D=unisex")
        self._url_edit.setClearButtonEnabled(True)
        self._url_combo.setLineEdit(self._url_edit)
        if prefill_url:
            self._url_edit.setText(prefill_url)
        url_row.addWidget(self._url_combo, 1)
        self._btn_scan = QPushButton("🔍 Skanuj link")
        self._btn_scan.setProperty("variant", "primary")
        self._btn_scan.clicked.connect(self._on_start_scan)
        self._btn_stop = QPushButton("⏹ Zatrzymaj")
        self._btn_stop.setEnabled(False)
        self._btn_stop.clicked.connect(self._on_stop_scan)
        url_row.addWidget(self._btn_scan)
        url_row.addWidget(self._btn_stop)
        root.addLayout(url_row)

        flt_box = QFrame()
        flt_box.setProperty("card", "subtle")
        fl = QVBoxLayout(flt_box)
        fl.setContentsMargins(12, 8, 12, 8)
        fl.setSpacing(6)

        f1 = QHBoxLayout()
        f1.addWidget(QLabel("Min. pojemność flakonu:"))
        self._min_ml_spin = QSpinBox()
        self._min_ml_spin.setRange(1, 500)
        self._min_ml_spin.setValue(50)
        self._min_ml_spin.setSuffix(" ml")
        f1.addWidget(self._min_ml_spin)

        f1.addSpacing(12)
        f1.addWidget(QLabel("Cena / 100 ml:"))
        self._min_p100_spin = QDoubleSpinBox()
        self._min_p100_spin.setRange(0.0, 10_000.0)
        self._min_p100_spin.setSingleStep(50.0)
        self._min_p100_spin.setDecimals(0)
        self._min_p100_spin.setPrefix("od ")
        self._min_p100_spin.setSuffix(" zł")
        self._min_p100_spin.setSpecialValueText("od: brak")
        self._max_p100_spin = QDoubleSpinBox()
        self._max_p100_spin.setRange(0.0, 10_000.0)
        self._max_p100_spin.setSingleStep(50.0)
        self._max_p100_spin.setDecimals(0)
        self._max_p100_spin.setPrefix("do ")
        self._max_p100_spin.setSuffix(" zł")
        self._max_p100_spin.setSpecialValueText("do: brak")
        f1.addWidget(self._min_p100_spin)
        f1.addWidget(self._max_p100_spin)

        f1.addSpacing(12)
        f1.addWidget(QLabel("Limit sprawdzanych (0 = wszystkie):"))
        self._max_items_spin = QSpinBox()
        self._max_items_spin.setRange(0, 500)
        self._max_items_spin.setValue(0)
        f1.addWidget(self._max_items_spin)
        f1.addStretch()
        fl.addLayout(f1)

        f2 = QHBoxLayout()
        self._chk_testers = QCheckBox("Uwzględnij testery")
        self._chk_damaged = QCheckBox("Uwzględnij uszkodzone (uszk.)")
        self._chk_refills = QCheckBox("Uwzględnij wkłady (refill)")
        self._chk_sets = QCheckBox("Uwzględnij zestawy")
        for chk in (self._chk_testers, self._chk_damaged, self._chk_refills, self._chk_sets):
            f2.addWidget(chk)
        f2.addStretch()
        fl.addLayout(f2)

        f3 = QHBoxLayout()
        self._chk_skip_shop_dups = QCheckBox("Pomiń już obecne w docelowym sklepie")
        self._chk_skip_shop_dups.setChecked(True)
        self._chk_skip_shop_dups.toggled.connect(self._reapply_duplicate_checks)
        self._chk_skip_owned = QCheckBox("Pomiń już posiadane w Kolekcji")
        self._chk_skip_owned.setChecked(False)
        self._chk_skip_owned.toggled.connect(self._reapply_duplicate_checks)
        self._chk_enrich_rest = QCheckBox("Po dodaniu pobierz nuty/oceny (Fragrantica/Parfumo)")
        self._chk_enrich_rest.setChecked(False)
        f3.addWidget(self._chk_skip_shop_dups)
        f3.addWidget(self._chk_skip_owned)
        f3.addWidget(self._chk_enrich_rest)
        f3.addStretch()
        fl.addLayout(f3)
        root.addWidget(flt_box)

        # Postęp
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        root.addWidget(self._progress)

        self._status_lbl = set_plain_text_format(QLabel("Wklej link PerfumeHub.pl i kliknij „Skanuj link”."))
        self._status_lbl.setProperty("muted", True)
        self._status_lbl.setWordWrap(True)
        root.addWidget(self._status_lbl)

        # Akcje zaznaczania i filtrowanie wyników
        sel_row = QHBoxLayout()
        self._search_edit = QLineEdit()
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setPlaceholderText("🔎 Filtruj wyniki (nazwa, marka, -wyklucz)...")
        self._search_edit.textChanged.connect(self._apply_results_filter)
        self._dup_filter_combo = QComboBox()
        self._dup_filter_combo.addItem("Status: wszystkie", "")
        self._dup_filter_combo.addItem("Tylko nowe", "new")
        self._dup_filter_combo.addItem("Tylko duplikaty", "dup")
        self._dup_filter_combo.currentIndexChanged.connect(self._apply_results_filter)
        self._btn_refilter_local = QPushButton("↺ Filtruj pobrane")
        self._btn_refilter_local.setToolTip("Ponownie stosuje filtry pojemności/ceny/formy lokalnie na już pobranych ofertach")
        self._btn_refilter_local.clicked.connect(self._apply_results_filter)
        self._btn_sel_new = QPushButton("Zaznacz nowe")
        self._btn_sel_new.setToolTip("Zaznacza wyłącznie widoczne oferty, których nie ma jeszcze w sklepie/Kolekcji")
        self._btn_sel_new.clicked.connect(self._set_visible_new_checked)
        self._btn_sel_all = QPushButton("Zaznacz widoczne")
        self._btn_sel_all.clicked.connect(lambda: self._set_all_checked(True))
        self._btn_sel_none = QPushButton("Odznacz widoczne")
        self._btn_sel_none.clicked.connect(lambda: self._set_all_checked(False))
        from PySide6.QtWidgets import QMenu  # noqa: PLC0415

        self._btn_variants_preset = QPushButton("Warianty ▾")
        self._btn_variants_preset.setToolTip("Zbiorczo wybiera wariant (respektując filtry rozmiaru/formy)")
        var_menu = QMenu(self._btn_variants_preset)
        var_menu.addAction("Najtańsze zł/100ml", lambda: self._apply_variant_preset("per_100ml"))
        var_menu.addAction("Najtańsza cena całkowita", lambda: self._apply_variant_preset("price_total"))
        var_menu.addAction("Największa pojemność (ml)", lambda: self._apply_variant_preset("max_ml"))
        self._btn_variants_preset.setMenu(var_menu)
        self._btn_open_offer = QPushButton("↗ Otwórz ofertę")
        self._btn_open_offer.setEnabled(False)
        self._btn_open_offer.clicked.connect(self._on_open_selected_offer)
        self._selected_lbl = set_plain_text_format(QLabel("Zaznaczono: 0"))
        self._selected_lbl.setProperty("muted", True)
        sel_row.addWidget(self._search_edit, 1)
        sel_row.addWidget(self._dup_filter_combo)
        sel_row.addWidget(self._btn_refilter_local)
        sel_row.addWidget(self._btn_variants_preset)
        sel_row.addWidget(self._btn_sel_new)
        sel_row.addWidget(self._btn_sel_all)
        sel_row.addWidget(self._btn_sel_none)
        sel_row.addWidget(self._btn_open_offer)
        sel_row.addWidget(self._selected_lbl)
        root.addLayout(sel_row)

        # Tabela wyników
        self._table = QTableWidget(0, 9)
        self._table.setHorizontalHeaderLabels(
            ["✓", "Nazwa", "Marka", "Płeć", "Status", "Wybrany wariant", "Cena (zł)", "zł/100ml", "Dostępne pojemności"]
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSortingEnabled(False)
        self._table.verticalHeader().setVisible(False)
        self._table.itemSelectionChanged.connect(self._update_open_offer_button)
        self._table.doubleClicked.connect(lambda _idx: self._on_open_selected_offer())
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        self._table.itemChanged.connect(self._on_table_item_changed)
        root.addWidget(self._table, 1)
        self._empty_lbl = set_plain_text_format(
            QLabel("Wklej adres marki lub wyszukiwania PerfumeHub.pl powyżej i kliknij „Skanuj”.")
        )
        self._empty_lbl.setProperty("muted", True)
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setWordWrap(True)
        self._empty_lbl.setStyleSheet("font-size: 12px; padding: 14px;")
        root.addWidget(self._empty_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.clicked.connect(self.reject)
        self._btn_save = QPushButton("🛒 Dodaj zaznaczone (0)")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.setEnabled(False)
        self._btn_save.clicked.connect(self._on_accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_save)
        root.addLayout(btns)

    def _on_target_changed(self) -> None:
        self._shop_err_lbl.hide()
        if hasattr(self, "_manual_check_overrides"):
            self._manual_check_overrides.clear()
        is_new = self._shop_combo.currentData() == NEW_SHOP_SENTINEL
        self._new_shop_edit.setVisible(is_new)
        self._reapply_duplicate_checks()

    def _target_shop_index(self) -> PerfumeMatchIndex | None:
        data = self._shop_combo.currentData()
        if not isinstance(data, int) or data < 0:
            return None
        if data not in self._shop_idx_cache:
            bucket = [p for p in self._shop_perfumes if p.shop_id == data]
            self._shop_idx_cache[data] = PerfumeMatchIndex(bucket)
        return self._shop_idx_cache[data]

    def _is_duplicate_offer(self, offer: PerfumeHubImportedOffer) -> str:
        if self._chk_skip_shop_dups.isChecked():
            s_idx = self._target_shop_index()
            if s_idx is not None and s_idx.find_match(offer.display_name, mode="smart") is not None:
                return "już w sklepie"
        if self._chk_skip_owned.isChecked() and self._owned_idx.find_match(offer.display_name, mode="smart") is not None:
            return "już w Kolekcji"
        return ""

    def _offer_index_for_row(self, row: int) -> int | None:
        it0 = self._table.item(row, 0)
        val = it0.data(Qt.ItemDataRole.UserRole) if it0 is not None else None
        if isinstance(val, int) and 0 <= val < len(self._offers):
            return val
        return None

    def _update_open_offer_button(self) -> None:
        row = self._table.currentRow()
        idx = self._offer_index_for_row(row) if row >= 0 else None
        self._btn_open_offer.setEnabled(idx is not None and bool(self._offers[idx].url))

    def _on_open_selected_offer(self) -> None:
        row = self._table.currentRow()
        idx = self._offer_index_for_row(row) if row >= 0 else None
        if idx is not None and self._offers[idx].url:
            open_external_url(self._offers[idx].url)

    def _prefs_key(self) -> str:
        return profile_pref_key("ph_import_prefs", self._profile_id)

    def _load_scan_prefs(self) -> None:
        if self._get_setting is None:
            return
        import json  # noqa: PLC0415

        raw = read_profile_pref(self._get_setting, "ph_import_prefs", self._profile_id, "")
        if not raw:
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        if isinstance(data.get("recent_urls"), list):
            self._recent_urls = [str(u).strip() for u in data["recent_urls"] if str(u).strip()][:10]
            if hasattr(self, "_url_combo"):
                cur_text = self._url_edit.text()
                self._url_combo.blockSignals(True)
                self._url_combo.clear()
                self._url_combo.addItems(self._recent_urls)
                self._url_edit.setText(cur_text)
                self._url_combo.blockSignals(False)
        if isinstance(data.get("min_ml"), (int, float)):
            self._min_ml_spin.setValue(int(data["min_ml"]))
        if isinstance(data.get("min_p100"), (int, float)):
            self._min_p100_spin.setValue(float(data["min_p100"]))
        if isinstance(data.get("max_p100"), (int, float)):
            self._max_p100_spin.setValue(float(data["max_p100"]))
        if hasattr(self, "_max_items_spin") and isinstance(data.get("max_items"), (int, float)):
            self._max_items_spin.setValue(int(data["max_items"]))
        for chk, key in (
            (self._chk_testers, "testers"),
            (self._chk_damaged, "damaged"),
            (self._chk_refills, "refills"),
            (self._chk_sets, "sets"),
            (self._chk_skip_shop_dups, "skip_shop"),
            (self._chk_skip_owned, "skip_owned"),
            (self._chk_enrich_rest, "enrich_rest"),
        ):
            if isinstance(data.get(key), bool):
                chk.setChecked(data[key])

    def _save_scan_prefs(self) -> None:
        if self._set_setting is None:
            return
        import json  # noqa: PLC0415

        payload = {
            "min_ml": int(self._min_ml_spin.value()),
            "min_p100": float(self._min_p100_spin.value()),
            "max_p100": float(self._max_p100_spin.value()),
            "testers": self._chk_testers.isChecked(),
            "damaged": self._chk_damaged.isChecked(),
            "refills": self._chk_refills.isChecked(),
            "sets": self._chk_sets.isChecked(),
            "skip_shop": self._chk_skip_shop_dups.isChecked(),
            "skip_owned": self._chk_skip_owned.isChecked(),
            "enrich_rest": self._chk_enrich_rest.isChecked(),
            "max_items": int(self._max_items_spin.value()) if hasattr(self, "_max_items_spin") else 0,
            "recent_urls": list(self._recent_urls[:10]),
        }
        self._set_setting(self._prefs_key(), json.dumps(payload, ensure_ascii=False))

    def _record_recent_url(self, url: str) -> None:
        clean = url.strip()
        if not clean:
            return
        self._recent_urls = [clean, *[u for u in self._recent_urls if u != clean]][:10]
        if hasattr(self, "_url_combo"):
            self._url_combo.blockSignals(True)
            self._url_combo.clear()
            self._url_combo.addItems(self._recent_urls)
            self._url_edit.setText(clean)
            self._url_combo.blockSignals(False)

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == 0:
            idx = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(idx, int):
                self._manual_check_overrides.add(idx)
        self._update_selected_counter()

    def _apply_variant_preset(self, mode: str) -> None:
        from src.perfumehub_importer import is_damaged_variant  # noqa: PLC0415

        min_ml = float(self._min_ml_spin.value())
        min_p100 = float(self._min_p100_spin.value())
        max_p100 = float(self._max_p100_spin.value())
        allow_testers = self._chk_testers.isChecked()
        allow_damaged = self._chk_damaged.isChecked()
        allow_refills = self._chk_refills.isChecked()
        allow_sets = self._chk_sets.isChecked()
        for row in range(self._table.rowCount()):
            idx = self._offer_index_for_row(row)
            if idx is None:
                continue
            off = self._offers[idx]
            candidates = [
                (vi, v)
                for vi, v in enumerate(off.matching_variants)
                if v.volume_ml >= min_ml
                and (min_p100 <= 0 or v.per_100ml >= min_p100 - 1e-6)
                and (max_p100 <= 0 or v.per_100ml <= max_p100 + 1e-6)
                and ((v.kind or "").strip().casefold() != "tester" or allow_testers)
                and ((v.kind or "").strip().casefold() not in ("wkład", "wklad", "refill") or allow_refills)
                and ((v.kind or "").strip().casefold() != "zestaw" or allow_sets)
                and (
                    allow_damaged
                    or not is_damaged_variant(v, product_name=off.display_name if len(off.matching_variants) == 1 else "")
                )
            ]
            if not candidates:
                continue
            if mode == "per_100ml":
                best_vi, _best_v = min(candidates, key=lambda pair: (pair[1].per_100ml, pair[1].price_pln))
            elif mode == "price_total":
                best_vi, _best_v = min(candidates, key=lambda pair: (pair[1].price_pln, pair[1].per_100ml))
            else:
                best_vi, _best_v = max(candidates, key=lambda pair: (pair[1].volume_ml, -pair[1].per_100ml))
            w = self._table.cellWidget(row, 5)
            if isinstance(w, QComboBox):
                w.blockSignals(True)
                w.setCurrentIndex(best_vi)
                w.blockSignals(False)
            self._on_variant_combo_changed(idx, best_vi)

    def _apply_results_filter(self, *, keep_visible_offer_idx: int | None = None) -> None:
        from src.perfumehub_importer import is_damaged_variant  # noqa: PLC0415

        inc, exc = parse_search_query(self._search_edit.text())
        dup_mode = str(self._dup_filter_combo.currentData() or "") if hasattr(self, "_dup_filter_combo") else ""
        min_ml = float(self._min_ml_spin.value())
        min_p100 = float(self._min_p100_spin.value())
        max_p100 = float(self._max_p100_spin.value())
        allow_testers = self._chk_testers.isChecked()
        allow_damaged = self._chk_damaged.isChecked()
        allow_refills = self._chk_refills.isChecked()
        allow_sets = self._chk_sets.isChecked()
        for row in range(self._table.rowCount()):
            idx = self._offer_index_for_row(row)
            if idx is None:
                continue
            if keep_visible_offer_idx is not None and idx == keep_visible_offer_idx:
                self._table.setRowHidden(row, False)
                continue
            off = self._offers[idx]
            hay = normalize_search_text(f"{off.display_name} {off.brand} {off.gender_label}")
            hidden = any(tok not in hay for tok in inc) or any(tok in hay for tok in exc)
            if not hidden and dup_mode:
                is_dup = bool(self._is_duplicate_offer(off))
                if (dup_mode == "new" and is_dup) or (dup_mode == "dup" and not is_dup):
                    hidden = True
            if not hidden:
                def _var_matches(v, *, _off=off) -> bool:
                    kl = (v.kind or "").strip().casefold()
                    return not (
                        (kl == "tester" and not allow_testers)
                        or (kl in ("wkład", "wklad", "refill") and not allow_refills)
                        or (kl == "zestaw" and not allow_sets)
                        or (
                            not allow_damaged
                            and is_damaged_variant(
                                v,
                                product_name=_off.display_name if len(_off.matching_variants) == 1 else "",
                            )
                        )
                        or v.volume_ml < min_ml
                        or (min_p100 > 0 and v.per_100ml < min_p100)
                        or (max_p100 > 0 and v.per_100ml > max_p100)
                    )

                sel_var = self._chosen_variants.get(idx, off.best_variant)
                if not _var_matches(sel_var):
                    alt_candidates = [v for v in off.matching_variants if _var_matches(v)]
                    if alt_candidates:
                        best_alt = min(alt_candidates, key=lambda v: v.per_100ml)
                        best_vi = off.matching_variants.index(best_alt)
                        self._on_variant_combo_changed(idx, best_vi)
                    else:
                        hidden = True
            self._table.setRowHidden(row, hidden)
        self._update_selected_counter()

    def _reapply_duplicate_checks(self) -> None:
        self._table.blockSignals(True)
        for row in range(self._table.rowCount()):
            it0 = self._table.item(row, 0)
            idx = self._offer_index_for_row(row)
            if it0 is None or idx is None:
                continue
            offer = self._offers[idx]
            dup = self._is_duplicate_offer(offer)
            if idx not in self._manual_check_overrides:
                it0.setCheckState(Qt.CheckState.Unchecked if dup else Qt.CheckState.Checked)
                it0.setToolTip(f"Pominięto domyślnie ({dup})" if dup else "Zaznaczono do dodania")
            it_st = self._table.item(row, 4)
            if it_st is not None:
                it_st.setText(f"⚠ {dup}" if dup else "✓ Nowy")
        self._table.blockSignals(False)
        self._apply_results_filter()

    def _set_visible_new_checked(self) -> None:
        self._table.blockSignals(True)
        for row in range(self._table.rowCount()):
            if self._table.isRowHidden(row):
                continue
            it0 = self._table.item(row, 0)
            idx = self._offer_index_for_row(row)
            if it0 is None or idx is None:
                continue
            dup = self._is_duplicate_offer(self._offers[idx])
            it0.setCheckState(Qt.CheckState.Unchecked if dup else Qt.CheckState.Checked)
        self._table.blockSignals(False)
        self._apply_results_filter()

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._table.blockSignals(True)
        for row in range(self._table.rowCount()):
            if self._table.isRowHidden(row):
                continue
            it0 = self._table.item(row, 0)
            if it0 is not None:
                it0.setCheckState(state)
        self._table.blockSignals(False)
        self._apply_results_filter()

    def _update_selected_counter(self) -> None:
        selected = 0
        hidden_selected = 0
        for row in range(self._table.rowCount()):
            it0 = self._table.item(row, 0)
            if it0 is not None and it0.checkState() == Qt.CheckState.Checked:
                selected += 1
                if self._table.isRowHidden(row):
                    hidden_selected += 1
        extra = f" (ukrytych: {hidden_selected})" if hidden_selected else ""
        self._selected_lbl.setText(f"Zaznaczono: {selected} / {len(self._offers)}{extra}")
        scanning = self._worker is not None and self._worker.isRunning()
        self._btn_save.setText(f"🛒 Dodaj zaznaczone ({selected})")
        self._btn_save.setEnabled(selected > 0 and not scanning)

    def _on_start_scan(self) -> None:
        url = self._url_edit.text().strip()
        if not is_valid_perfumehub_listing_url(url):
            self._status_lbl.setProperty("tone", "danger")
            self._status_lbl.setStyleSheet("font-weight: 600;")
            self._status_lbl.style().unpolish(self._status_lbl)
            self._status_lbl.style().polish(self._status_lbl)
            self._status_lbl.setText("⚠ Podaj poprawny adres listingu z domeny https://perfumehub.pl/...")
            return
        min_p100 = float(self._min_p100_spin.value())
        max_p100 = float(self._max_p100_spin.value())
        if min_p100 > 0 and max_p100 > 0 and min_p100 > max_p100:
            self._status_lbl.setProperty("tone", "danger")
            self._status_lbl.setStyleSheet("font-weight: 600;")
            self._status_lbl.style().unpolish(self._status_lbl)
            self._status_lbl.style().polish(self._status_lbl)
            self._status_lbl.setText("⚠ Minimalna cena za 100 ml nie może być większa od maksymalnej.")
            return
        self._status_lbl.setProperty("tone", "")
        self._status_lbl.setStyleSheet("")
        self._status_lbl.style().unpolish(self._status_lbl)
        self._status_lbl.style().polish(self._status_lbl)
        self._record_recent_url(url)
        self._save_scan_prefs()
        self._stop_worker()
        self._search_edit.blockSignals(True)
        self._search_edit.clear()
        self._search_edit.blockSignals(False)
        if hasattr(self, "_dup_filter_combo"):
            self._dup_filter_combo.blockSignals(True)
            self._dup_filter_combo.setCurrentIndex(0)
            self._dup_filter_combo.blockSignals(False)
        if hasattr(self, "_empty_lbl"):
            self._empty_lbl.hide()

        self._offers.clear()
        self._chosen_variants.clear()
        self._seen_offer_urls.clear()
        self._manual_check_overrides.clear()
        self._table.setSortingEnabled(False)
        self._table.setRowCount(0)
        self._progress.setRange(0, 0)  # tryb nieokreślony podczas pobierania listingu
        self._status_lbl.setText("Pobieranie listy produktów z PerfumeHub.pl...")
        self._btn_scan.setEnabled(False)
        self._btn_stop.setEnabled(True)
        self._btn_save.setEnabled(False)

        min_p100 = float(self._min_p100_spin.value())
        max_p100 = float(self._max_p100_spin.value())
        flt = PerfumeHubListingFilter(
            min_bottle_ml=float(self._min_ml_spin.value()),
            min_price_per_100ml=min_p100 if min_p100 > 0 else None,
            max_price_per_100ml=max_p100 if max_p100 > 0 else None,
            include_testers=self._chk_testers.isChecked(),
            include_refills=self._chk_refills.isChecked(),
            include_sets=self._chk_sets.isChecked(),
            include_damaged=self._chk_damaged.isChecked(),
            max_items=int(self._max_items_spin.value()),
        )
        self._worker = _PerfumeHubScanWorker(
            url,
            flt,
            breaker=self._breaker,
            limiter=self._limiter,
            parent=self,
        )
        self._worker.progress.connect(self._on_scan_progress)
        self._worker.matchFound.connect(self._on_match_found)
        self._worker.finishedSummary.connect(self._on_scan_finished)
        self._worker.start()

    def _on_stop_scan(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._status_lbl.setText("Zatrzymywanie skanowania...")
            self._btn_stop.setEnabled(False)
            self._worker.cancel()

    def _stop_worker(self) -> None:
        if self._worker is not None:
            if self._worker.isRunning():
                self._worker.cancel()
                self._worker.wait(5000)
            self._worker.deleteLater()
            self._worker = None

    def _on_scan_progress(self, current: int, total: int, name: str) -> None:
        if self._progress.maximum() != total:
            self._progress.setRange(0, max(1, total))
        self._progress.setValue(current)
        self._status_lbl.setText(
            f"Skanowanie {current} / {total}: {name}  ·  znaleziono pasujących: {len(self._offers)}"
        )

    def _on_variant_combo_changed(self, offer_idx: int, variant_idx: int) -> None:
        if not (0 <= offer_idx < len(self._offers)):
            return
        variants = self._offers[offer_idx].matching_variants
        if not (0 <= variant_idx < len(variants)):
            return
        chosen = variants[variant_idx]
        self._chosen_variants[offer_idx] = chosen
        for row in range(self._table.rowCount()):
            if self._offer_index_for_row(row) == offer_idx:
                self._table.blockSignals(True)
                self._table.setItem(
                    row,
                    5,
                    _NumericSortItem("", float(chosen.volume_ml)),
                )
                self._table.setItem(
                    row,
                    6,
                    _NumericSortItem(f"{chosen.price_pln:.2f} zł", float(chosen.price_pln)),
                )
                self._table.setItem(
                    row,
                    7,
                    _NumericSortItem(f"{chosen.per_100ml:.0f} zł/100ml", float(chosen.per_100ml)),
                )
                self._table.blockSignals(False)
                break
        self._apply_results_filter(keep_visible_offer_idx=offer_idx)

    def _on_match_found(self, offer_obj: object) -> None:
        if not isinstance(offer_obj, PerfumeHubImportedOffer):
            return
        key = offer_obj.url.casefold()
        if key in self._seen_offer_urls:
            return
        self._seen_offer_urls.add(key)
        offer_idx = len(self._offers)
        self._offers.append(offer_obj)
        best = offer_obj.best_variant
        self._chosen_variants[offer_idx] = best

        was_sorting = self._table.isSortingEnabled()
        if was_sorting:
            self._table.setSortingEnabled(False)
        self._table.blockSignals(True)
        row = self._table.rowCount()
        self._table.insertRow(row)
        dup = self._is_duplicate_offer(offer_obj)
        chk_it = QTableWidgetItem("")
        chk_it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
        chk_it.setCheckState(Qt.CheckState.Unchecked if dup else Qt.CheckState.Checked)
        chk_it.setData(Qt.ItemDataRole.UserRole, offer_idx)
        if dup:
            chk_it.setToolTip(f"Pominięto domyślnie ({dup})")
        self._table.setItem(row, 0, chk_it)

        avail_txt = ", ".join(
            f"{v.volume_ml:g} ml ({v.price_pln:.0f} zł)" for v in offer_obj.matching_variants[:5]
        )
        self._table.setItem(row, 1, QTableWidgetItem(offer_obj.display_name))
        self._table.setItem(row, 2, QTableWidgetItem(offer_obj.brand or "—"))
        self._table.setItem(row, 3, QTableWidgetItem(offer_obj.gender_label or "—"))
        self._table.setItem(row, 4, QTableWidgetItem(f"⚠ {dup}" if dup else "✓ Nowy"))
        if len(offer_obj.matching_variants) > 1:
            combo = QComboBox()
            install_no_wheel_without_focus(combo)
            for v in offer_obj.matching_variants:
                combo.addItem(f"{v.volume_ml:g} ml ({v.kind}) — {v.price_pln:.0f} zł")
            combo.currentIndexChanged.connect(lambda vi, oi=offer_idx: self._on_variant_combo_changed(oi, vi))
            self._table.setCellWidget(row, 5, combo)
            self._table.setItem(row, 5, _NumericSortItem("", float(best.volume_ml)))
        else:
            self._table.setItem(row, 5, _NumericSortItem(f"{best.volume_ml:g} ml ({best.kind})", float(best.volume_ml)))
        self._table.setItem(
            row,
            6,
            _NumericSortItem(f"{best.price_pln:.2f} zł", float(best.price_pln)),
        )
        self._table.setItem(
            row,
            7,
            _NumericSortItem(f"{best.per_100ml:.0f} zł/100ml", float(best.per_100ml)),
        )
        self._table.setItem(row, 8, QTableWidgetItem(avail_txt))
        self._table.blockSignals(False)
        if was_sorting:
            self._table.setSortingEnabled(True)
        self._update_selected_counter()
        if not self._filter_timer.isActive():
            self._filter_timer.start()

    def _on_scan_finished(self, summary_obj: object) -> None:
        if self._filter_timer.isActive():
            self._filter_timer.stop()
        self._apply_results_filter()
        self._btn_scan.setEnabled(True)
        self._btn_stop.setEnabled(False)
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        self._table.setSortingEnabled(True)
        if hasattr(self, "_empty_lbl"):
            if not self._offers:
                warn = summary_obj.warning if isinstance(summary_obj, PerfumeHubScanSummary) else ""
                self._empty_lbl.setText(
                    f"⚠ {warn}" if warn else "Nie znaleziono flakonów spełniających kryteria filtrowania."
                )
                self._empty_lbl.show()
            else:
                self._empty_lbl.hide()
        if isinstance(summary_obj, PerfumeHubScanSummary):
            if summary_obj.scanned_total > 0:
                self._progress.setRange(0, summary_obj.scanned_total)
                self._progress.setValue(summary_obj.scanned_total)
            else:
                self._progress.setRange(0, 100)
                self._progress.setValue(0)
            prefix = "⏹ Zatrzymano" if summary_obj.cancelled else "✓ Zakończono"
            msg = (
                f"{prefix}: sprawdzono {summary_obj.scanned_total}/{summary_obj.listing_count} · "
                f"pasuje {len(self._offers)} · pominięto (rozmiar/forma): {summary_obj.skipped_size_or_kind} · "
                f"brak ofert: {summary_obj.skipped_no_offers}"
            )
            if summary_obj.failed:
                msg += f" · błędy HTTP: {summary_obj.failed}"
            if summary_obj.warning:
                msg += f"\n⚠ {summary_obj.warning}"
            self._status_lbl.setText(msg)
        self._update_selected_counter()

    def _on_accept(self) -> None:
        chosen: list[PerfumeHubImportedOffer] = []
        hidden_checked = 0
        for row in range(self._table.rowCount()):
            it = self._table.item(row, 0)
            if it is None or it.checkState() != Qt.CheckState.Checked:
                continue
            if self._table.isRowHidden(row):
                hidden_checked += 1
            idx = self._offer_index_for_row(row)
            if idx is None:
                continue
            off = self._offers[idx]
            sel_var = self._chosen_variants.get(idx)
            chosen.append(replace(off, best_variant=sel_var) if sel_var is not None and sel_var != off.best_variant else off)
        if hidden_checked > 0:
            reply_hid = show_plain_message(
                self,
                "Ukryte zaznaczone oferty",
                f"Masz zaznaczonych {hidden_checked} pozycji ukrytych przez aktywny filtr widoku.\n\n"
                "• Tak — pomiń ukryte i dodaj tylko widoczne\n"
                "• Nie — dodaj wszystkie zaznaczone (w tym ukryte)\n"
                "• Anuluj — wróć do tabeli",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                default_button=QMessageBox.StandardButton.Yes,
            )
            if reply_hid == QMessageBox.StandardButton.Cancel:
                return
            if reply_hid == QMessageBox.StandardButton.Yes:
                chosen = []
                for row in range(self._table.rowCount()):
                    if self._table.isRowHidden(row):
                        continue
                    it = self._table.item(row, 0)
                    if it is None or it.checkState() != Qt.CheckState.Checked:
                        continue
                    idx = self._offer_index_for_row(row)
                    if idx is None:
                        continue
                    off = self._offers[idx]
                    sel_var = self._chosen_variants.get(idx)
                    chosen.append(replace(off, best_variant=sel_var) if sel_var is not None and sel_var != off.best_variant else off)
        if not chosen:
            return
        data = self._shop_combo.currentData()
        if data == NEW_SHOP_SENTINEL:
            clean_name, err_msg = validate_new_shop_name(self._new_shop_edit.text(), self._shops, allow_empty=False)
            if err_msg:
                self._shop_err_lbl.setText(err_msg)
                self._shop_err_lbl.show()
                self._new_shop_edit.setFocus()
                return
            target_shop_id: int | None = None
            new_shop_name = clean_name
        else:
            target_shop_id = int(data) if isinstance(data, int) and data >= 0 else None
            new_shop_name = ""

        self.result_data = PerfumeHubImportResult(
            offers=chosen,
            target_shop_id=target_shop_id,
            new_shop_name=new_shop_name,
            auto_enrich_rest=self._chk_enrich_rest.isChecked(),
        )
        self._save_scan_prefs()
        self.accept()

    def reject(self) -> None:
        self._stop_worker()
        super().reject()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._stop_worker()
        super().closeEvent(event)
