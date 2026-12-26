"""Okna dialogowe zakładki Sklepy: edytor sklepu, wybór sklepu docelowego oraz wklejanie oferty sklepu."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.deduplicator import deduplicate_store_list
from src.models import (
    MAX_SHOP_NAME_LEN,
    MAX_SHOP_NOTES_LEN,
    CleanedPerfumeEntry,
    DuplicateMatch,
    Perfume,
    Shop,
    UserProfile,
    validate_shop_name,
    validate_shop_notes,
)
from src.ui.shop_picker_widget import populate_shop_target_combo, validate_new_shop_name
from src.ui.widgets import escape_qt_mnemonic, plain_tooltip, set_plain_text_format, show_plain_message

ALL_SHOPS_ID = -1
NEW_SHOP_SENTINEL = -2


def _confirm_replace_shop_offer(parent: QWidget, shop_name: str, existing_count: int) -> bool:
    """Wymaga jawnego potwierdzenia przed nadpisaniem niepustej oferty wybranego sklepu."""
    if existing_count <= 0:
        return True
    reply = show_plain_message(
        parent,
        "Potwierdź zastąpienie oferty sklepu",
        f"Sklep „{shop_name}” zawiera obecnie {existing_count} pozycji.\n"
        "Zastąpienie trwale usunie dotychczasową ofertę tego sklepu i wstawi nową listę.\n\n"
        "Czy na pewno chcesz zastąpić obecną ofertę?",
        icon=QMessageBox.Icon.Question,
        buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        default_button=QMessageBox.StandardButton.No,
    )
    return reply == QMessageBox.StandardButton.Yes


class ShopEditorDialog(QDialog):
    """Kompaktowe okno tworzenia lub edycji nazwy i notatki sklepu/sprzedawcy (np. dv44)."""

    def __init__(
        self,
        existing_names: list[str],
        *,
        shop: Shop | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._shop = shop
        self._existing_cf = {
            n.strip().casefold()
            for n in existing_names
            if shop is None or n.strip().casefold() != shop.name.strip().casefold()
        }
        self.saved_name: str = ""
        self.saved_notes: str = ""
        self.saved_shipping_cost_pln: float = float(shop.shipping_cost_pln or 0.0) if shop else 0.0
        self.saved_free_shipping_threshold_pln: float | None = shop.free_shipping_threshold_pln if shop else None

        is_edit = shop is not None
        self.setWindowTitle(f"Edytuj sklep „{shop.name}”" if is_edit and shop else "Nowy sklep / sprzedawca")
        self.setMinimumWidth(420)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        hdr = QLabel("Edytuj dane sklepu lub sprzedawcy" if is_edit else "Dodaj nowy sklep lub sprzedawcę")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        lbl_name = QLabel("Nazwa sklepu / sprzedawcy *")
        lbl_name.setProperty("muted", True)
        self.name_edit = QLineEdit(shop.name if shop else "")
        self.name_edit.setMaxLength(MAX_SHOP_NAME_LEN)
        self.name_edit.setPlaceholderText("np. dv44, stragan Wykop, Notino, rozlewnia...")
        self.name_edit.textChanged.connect(lambda: self._error_lbl.hide())
        root.addWidget(lbl_name)
        root.addWidget(self.name_edit)

        lbl_notes = QLabel("Notatka (opcjonalnie: kontakt, szkło, wysyłka)")
        lbl_notes.setProperty("muted", True)
        self.notes_edit = QLineEdit(shop.notes if shop else "")
        self.notes_edit.setMaxLength(MAX_SHOP_NOTES_LEN)
        self.notes_edit.setPlaceholderText("np. Szkło 3 zł, InPost 11.50, kontakt Wykop/FB...")
        root.addWidget(lbl_notes)
        root.addWidget(self.notes_edit)

        lbl_url = QLabel("Adres sklepu / ogłoszenia (opcjonalnie, http/https)")
        lbl_url.setProperty("muted", True)
        self.url_edit = QLineEdit(getattr(shop, "store_url", "") if shop else "")
        self.url_edit.setMaxLength(500)
        self.url_edit.setPlaceholderText("np. https://www.olx.pl/... lub https://sklep.pl")
        self.url_edit.textChanged.connect(lambda: self._error_lbl.hide())
        root.addWidget(lbl_url)
        root.addWidget(self.url_edit)

        from PySide6.QtWidgets import QDoubleSpinBox  # noqa: PLC0415

        ship_row = QHBoxLayout()
        lbl_ship = QLabel("Wysyłka (PLN):")
        lbl_ship.setProperty("muted", True)
        self.shipping_spin = QDoubleSpinBox()
        self.shipping_spin.setRange(0.0, 500.0)
        self.shipping_spin.setDecimals(2)
        self.shipping_spin.setSuffix(" zł")
        self.shipping_spin.setValue(float(shop.shipping_cost_pln or 0.0) if shop else 0.0)
        lbl_thr = QLabel("Gratis od:")
        lbl_thr.setProperty("muted", True)
        self.free_thr_spin = QDoubleSpinBox()
        self.free_thr_spin.setRange(0.0, 5000.0)
        self.free_thr_spin.setDecimals(0)
        self.free_thr_spin.setSpecialValueText("brak")
        self.free_thr_spin.setSuffix(" zł")
        self.free_thr_spin.setValue(float(shop.free_shipping_threshold_pln or 0.0) if (shop and shop.free_shipping_threshold_pln) else 0.0)
        ship_row.addWidget(lbl_ship)
        ship_row.addWidget(self.shipping_spin)
        ship_row.addWidget(lbl_thr)
        ship_row.addWidget(self.free_thr_spin)
        root.addLayout(ship_row)

        self._error_lbl = set_plain_text_format(QLabel(""))
        self._error_lbl.setProperty("tone", "danger")
        self._error_lbl.setWordWrap(True)
        self._error_lbl.hide()
        root.addWidget(self._error_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("💾 Zapisz zmiany" if is_edit else "＋ Utwórz sklep")
        btn_save.setProperty("variant", "primary")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self._on_accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        root.addLayout(btns)

        self.name_edit.setFocus()
        if is_edit:
            self.name_edit.selectAll()

    def _on_accept(self) -> None:
        try:
            clean_name = validate_shop_name(self.name_edit.text())
        except ValueError as exc:
            self._error_lbl.setText(str(exc))
            self._error_lbl.show()
            self.name_edit.setFocus()
            return
        if clean_name.casefold() in self._existing_cf:
            self._error_lbl.setText(f"Sklep o nazwie „{clean_name}” już istnieje w tym profilu.")
            self._error_lbl.show()
            self.name_edit.setFocus()
            self.name_edit.selectAll()
            return
        try:
            self.saved_notes = validate_shop_notes(self.notes_edit.text())
            from src.models import validate_shop_store_url  # noqa: PLC0415

            self.saved_store_url = validate_shop_store_url(self.url_edit.text())
        except ValueError as exc:
            err_txt = str(exc)
            self._error_lbl.setText(err_txt)
            self._error_lbl.show()
            if "url" in err_txt.casefold() or "http" in err_txt.casefold() or "adres" in err_txt.casefold():
                self.url_edit.setFocus()
                self.url_edit.selectAll()
            else:
                self.notes_edit.setFocus()
            return
        self.saved_name = clean_name
        self.saved_shipping_cost_pln = round(float(self.shipping_spin.value()), 2)
        thr = float(self.free_thr_spin.value())
        self.saved_free_shipping_threshold_pln = round(thr, 2) if thr > 0 else None
        self.accept()


class SaveToShopTargetDialog(QDialog):
    """Okno wyboru istniejącego sklepu lub utworzenia nowego przy wysyłaniu listy z Filtra Duplikatów."""

    def __init__(
        self,
        shops: list[Shop],
        *,
        active_shop_id: int | None = None,
        item_count: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._shops = list(shops)
        self._shops_by_id: dict[int, Shop] = {int(s.id): s for s in self._shops if s.id is not None}
        self._existing_cf = {s.name.strip().casefold() for s in self._shops}

        self.selected_shop_id: int | None = None
        self.new_shop_name: str = ""
        self.replace_existing: bool = False

        self.setWindowTitle("Zapisz listę do sklepu")
        self.setMinimumWidth(440)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        hdr = QLabel(f"Wybierz docelowy sklep ({item_count} poz.)" if item_count > 0 else "Wybierz docelowy sklep")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        self.shop_combo = QComboBox()
        populate_shop_target_combo(
            self.shop_combo,
            self._shops,
            active_shop_id=active_shop_id,
            new_shop_sentinel=NEW_SHOP_SENTINEL,
            all_shops_id=ALL_SHOPS_ID,
            prefix="🏪 ",
        )
        self.shop_combo.currentIndexChanged.connect(self._on_target_changed)
        root.addWidget(self.shop_combo)

        self.new_name_edit = QLineEdit()
        self.new_name_edit.setMaxLength(MAX_SHOP_NAME_LEN)
        self.new_name_edit.setPlaceholderText("Nazwa nowego sklepu / sprzedawcy (np. dv44)...")
        self.new_name_edit.textChanged.connect(lambda: self._error_lbl.hide())
        root.addWidget(self.new_name_edit)

        self.chk_replace = QCheckBox("Zastąp obecną ofertę wybranego sklepu")
        self.chk_replace.setChecked(False)
        root.addWidget(self.chk_replace)

        self._error_lbl = set_plain_text_format(QLabel(""))
        self._error_lbl.setProperty("tone", "danger")
        self._error_lbl.setWordWrap(True)
        self._error_lbl.hide()
        root.addWidget(self._error_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("🛒 Zapisz do sklepu")
        btn_save.setProperty("variant", "primary")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self._on_accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        root.addLayout(btns)

        self._on_target_changed()

    def _on_target_changed(self) -> None:
        self._error_lbl.hide()
        data = self.shop_combo.currentData()
        is_new = data == NEW_SHOP_SENTINEL
        self.new_name_edit.setVisible(is_new)
        self.chk_replace.setChecked(False)
        self.chk_replace.setVisible(not is_new)
        if is_new:
            self.new_name_edit.setFocus()
        elif isinstance(data, int) and data in self._shops_by_id:
            shop = self._shops_by_id[data]
            safe_name = escape_qt_mnemonic(shop.name)
            self.chk_replace.setText(
                f"Zastąp obecną ofertę sklepu „{safe_name}” ({shop.item_count} poz.)"
                if shop.item_count > 0
                else f"Zastąp obecną ofertę sklepu „{safe_name}”"
            )

    def _on_accept(self) -> None:
        data = self.shop_combo.currentData()
        if data == NEW_SHOP_SENTINEL:
            clean_name, err_msg = validate_new_shop_name(self.new_name_edit.text(), self._shops, allow_empty=False)
            if err_msg:
                self._error_lbl.setText(err_msg)
                self._error_lbl.show()
                self.new_name_edit.setFocus()
                return
            self.selected_shop_id = None
            self.new_shop_name = clean_name
            self.replace_existing = False
        else:
            target_id = int(data) if isinstance(data, int) else None
            replace = self.chk_replace.isChecked()
            if replace and target_id is not None and target_id in self._shops_by_id:
                shop = self._shops_by_id[target_id]
                if not _confirm_replace_shop_offer(self, shop.name, shop.item_count):
                    return
            self.selected_shop_id = target_id
            self.new_shop_name = ""
            self.replace_existing = replace
        self.accept()


@dataclass
class PasteShopOfferResult:
    entries: list[CleanedPerfumeEntry]
    replace_existing: bool
    auto_enrich: bool
    target_shop_id: int | None = None
    new_shop_name: str = ""


class PasteShopOfferDialog(QDialog):
    """Okno szybkiego wklejenia nowej oferty sklepu z wyborem sklepu (istniejącego lub nowego) i deduplikacją."""

    def __init__(
        self,
        owned_perfumes: list[Perfume],
        wishlist_perfumes: list[Perfume],
        *,
        existing_shop_count: int = 0,
        shops: list[Shop] | None = None,
        active_shop_id: int | None = None,
        existing_shop_perfumes: list[Perfume] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        profile_id: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._owned = owned_perfumes
        self._wishlist = wishlist_perfumes
        self._existing_shop_count = existing_shop_count
        self._existing_shop_perfumes: list[Perfume] = list(existing_shop_perfumes or [])
        self._get_setting = get_setting_cb
        self._set_setting = set_setting_cb
        self._profile_id = profile_id
        self._has_shop_picker = shops is not None
        self._shops: list[Shop] = list(shops or [])
        self._shops_by_id: dict[int, Shop] = {int(s.id): s for s in self._shops if s.id is not None}
        self._active_shop_id = active_shop_id
        self._kept_entries: list[CleanedPerfumeEntry] = []
        self._removed_matches: list[DuplicateMatch] = []
        self._skip_flags: list[bool] = []  # True = pomiń duplikat, False = zachowaj (użytkownik odznaczył)
        self._manual_keep_keys: set[tuple[str, str]] = set()
        self._excluded_kept_keys: set[tuple[str, str]] = set()
        self._kept_undo_stack: list[tuple[list[CleanedPerfumeEntry], set[tuple[str, str]]]] = []
        self._has_manual_edits = False
        self._syncing_filter_controls = False
        self._updating_dups_table = False
        self._updating_kept_table = False
        self._total_input = 0
        self.result_data: PasteShopOfferResult | None = None

        self.setWindowTitle("Wklej ofertę sklepu")
        self.resize(800, 650)
        self.setMinimumSize(640, 500)
        self.setModal(True)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(160)
        self._timer.timeout.connect(self._recompute_preview)

        self._build_ui()

    @staticmethod
    def _match_key(match: DuplicateMatch) -> tuple[str, str]:
        return (
            match.entry.clean_name.strip().casefold(),
            (match.entry.raw_line or "").strip().casefold(),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        hdr = QLabel("Wklej listę perfum z oferty sklepu lub rozlewni")
        hdr.setProperty("sectionTitle", True)
        sub = QLabel(
            "Program wyciąga nazwy, pojemności, formy, ceny oraz linki (Fragrantica / Parfumo / PerfumeHub). "
            "Zaznacz poniżej, czy pominąć duplikaty."
        )
        sub.setProperty("muted", True)
        sub.setWordWrap(True)
        root.addWidget(hdr)
        root.addWidget(sub)

        self._shop_target_combo: QComboBox | None = None
        self._new_shop_name_edit: QLineEdit | None = None
        self._shop_error_lbl: QLabel | None = None

        if self._has_shop_picker:
            shop_box = QFrame()
            shop_box.setProperty("card", "subtle")
            sbl = QVBoxLayout(shop_box)
            sbl.setContentsMargins(12, 8, 12, 8)
            sbl.setSpacing(6)

            row = QHBoxLayout()
            row.setSpacing(8)
            s_lbl = QLabel("🏪 Docelowy sklep:")
            s_lbl.setStyleSheet("font-weight: 700; background: transparent;")

            self._shop_target_combo = QComboBox()
            populate_shop_target_combo(
                self._shop_target_combo,
                self._shops,
                active_shop_id=self._active_shop_id,
                new_shop_sentinel=NEW_SHOP_SENTINEL,
                all_shops_id=ALL_SHOPS_ID,
                prefer_new_when_all=True,
            )
            self._shop_target_combo.currentIndexChanged.connect(self._on_shop_target_changed)

            self._new_shop_name_edit = QLineEdit()
            self._new_shop_name_edit.setMaxLength(MAX_SHOP_NAME_LEN)
            self._new_shop_name_edit.setPlaceholderText("Nazwa nowego sklepu / sprzedawcy (np. dv44)...")
            self._new_shop_name_edit.textChanged.connect(self._clear_shop_error)

            row.addWidget(s_lbl)
            row.addWidget(self._shop_target_combo, 1)
            row.addWidget(self._new_shop_name_edit, 1)
            sbl.addLayout(row)

            self._shop_error_lbl = set_plain_text_format(QLabel(""))
            self._shop_error_lbl.setProperty("tone", "danger")
            self._shop_error_lbl.setStyleSheet("font-size: 11px; background: transparent;")
            self._shop_error_lbl.hide()
            sbl.addWidget(self._shop_error_lbl)

            root.addWidget(shop_box)

        text_hdr_row = QHBoxLayout()
        text_hdr_row.setSpacing(6)
        btn_paste_txt = QPushButton("📋 Wklej")
        btn_paste_txt.setAutoDefault(False)
        btn_paste_txt.setToolTip("Wkleja listę ze schowka i od razu analizuje")
        btn_paste_txt.clicked.connect(self._paste_from_clipboard)
        btn_load_txt = QPushButton("📂 Plik .txt")
        btn_load_txt.setAutoDefault(False)
        btn_load_txt.setToolTip("Wczytuje ofertę z pliku .txt / .csv (UTF-8 / Windows-1250, maks. 2 MB)")
        btn_load_txt.clicked.connect(self._load_text_file)
        mode_lbl = QLabel("Tryb:")
        mode_lbl.setProperty("muted", True)
        self._mode_combo = QComboBox()
        self._mode_combo.addItem("Inteligentny (Zalecany)", "smart")
        self._mode_combo.addItem("Ścisły", "strict")
        self._mode_combo.addItem("Agresywny", "aggressive")
        saved_mode = self._load_str_pref("paste_shop_mode", "smart")
        if (m_idx := self._mode_combo.findData(saved_mode)) >= 0:
            self._mode_combo.setCurrentIndex(m_idx)
        self._mode_combo.currentIndexChanged.connect(self._on_pref_or_filter_changed)
        text_hdr_row.addWidget(btn_paste_txt)
        text_hdr_row.addWidget(btn_load_txt)
        text_hdr_row.addStretch()
        text_hdr_row.addWidget(mode_lbl)
        text_hdr_row.addWidget(self._mode_combo)
        root.addLayout(text_hdr_row)

        self._text_edit = QPlainTextEdit()
        self._text_edit.setPlaceholderText(
            "Wklej tutaj cennik lub listę ze sklepu (1 pozycja w linii):\n\n"
            "1. Lattafa Asad 100ml - 79 zł\n"
            "2. Dior Sauvage EDP (5ml odlewka) - 29 zł\n"
            "3. Parfums de Marly Layton 125ml - 789 zł"
        )
        self._text_edit.textChanged.connect(self._on_raw_text_changed)
        root.addWidget(self._text_edit, 1)

        opts = QFrame()
        opts.setProperty("card", "subtle")
        ol = QVBoxLayout(opts)
        ol.setContentsMargins(12, 10, 12, 10)
        ol.setSpacing(6)

        self._chk_replace = QCheckBox(
            f"Zastąp obecną ofertę sklepu ({self._existing_shop_count} poz.)"
            if self._existing_shop_count > 0
            else "Zastąp obecną ofertę sklepu"
        )
        self._chk_replace.setChecked(False)
        self._chk_replace.toggled.connect(self._on_pref_or_filter_changed)

        self._chk_skip_owned = QCheckBox("Pomiń perfumy, które już mam w Mojej Kolekcji")
        self._chk_skip_owned.setChecked(self._load_bool_pref("paste_shop_skip_owned", True))
        self._chk_skip_owned.toggled.connect(self._on_pref_or_filter_changed)

        self._chk_skip_wishlist = QCheckBox("Pomiń też perfumy z mojej Listy Życzeń")
        self._chk_skip_wishlist.setChecked(self._load_bool_pref("paste_shop_skip_wl", False))
        self._chk_skip_wishlist.toggled.connect(self._on_pref_or_filter_changed)

        self._chk_skip_internal = QCheckBox("Usuń powtórzenia wewnątrz wklejonej listy")
        self._chk_skip_internal.setChecked(self._load_bool_pref("paste_shop_skip_internal", True))
        self._chk_skip_internal.toggled.connect(self._on_pref_or_filter_changed)

        self._chk_auto_enrich = QCheckBox("Automatycznie pobierz linki Fragrantica, nuty i parametry w tle")
        self._chk_auto_enrich.setChecked(self._load_bool_pref("paste_shop_auto_enrich", True))
        self._chk_auto_enrich.toggled.connect(self._save_prefs)

        ol.addWidget(self._chk_replace)
        ol.addWidget(self._chk_skip_owned)
        ol.addWidget(self._chk_skip_wishlist)
        ol.addWidget(self._chk_skip_internal)
        ol.addWidget(self._chk_auto_enrich)
        root.addWidget(opts)

        # Podgląd wykrytych duplikatów z indywidualnymi checkboxami „Pomiń” dla każdego wiersza
        self._dups_box = QFrame()
        self._dups_box.setProperty("card", "subtle")
        dl = QVBoxLayout(self._dups_box)
        dl.setContentsMargins(10, 8, 10, 8)
        dl.setSpacing(6)

        dups_hdr_row = QHBoxLayout()
        self._dups_hdr = set_plain_text_format(
            QLabel("⚠ Wykryte duplikaty (0) — odznacz wiersz, jeśli chcesz go zapisać:")
        )
        self._dups_hdr.setProperty("tone", "danger")
        self._dups_hdr.setStyleSheet("font-size: 12px; font-weight: 700; background: transparent;")
        self._btn_skip_all_dups = QPushButton("Zaznacz wszystkie")
        self._btn_skip_all_dups.setAutoDefault(False)
        self._btn_skip_all_dups.setToolTip("Zaznacza wszystkie wykryte duplikaty do pominięcia")
        self._btn_skip_all_dups.clicked.connect(lambda: self._set_all_duplicates_skipped(True))
        self._btn_keep_all_dups = QPushButton("Odznacz wszystkie")
        self._btn_keep_all_dups.setAutoDefault(False)
        self._btn_keep_all_dups.setToolTip("Odznacza wszystkie wiersze — żaden z nich nie zostanie pominięty")
        self._btn_keep_all_dups.clicked.connect(lambda: self._set_all_duplicates_skipped(False))
        dups_hdr_row.addWidget(self._dups_hdr)
        dups_hdr_row.addStretch()
        dups_hdr_row.addWidget(self._btn_skip_all_dups)
        dups_hdr_row.addWidget(self._btn_keep_all_dups)
        dl.addLayout(dups_hdr_row)

        self._dups_table = QTableWidget(0, 5)
        self._dups_table.setHorizontalHeaderLabels(["Pomiń", "Linia", "Pozycja", "Dopasowano do", "Powód"])
        self._dups_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._dups_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._dups_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._dups_table.verticalHeader().setVisible(False)
        self._dups_table.setMinimumHeight(110)
        dh = self._dups_table.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        dh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        dh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self._preview_split = QSplitter(Qt.Orientation.Vertical)
        self._kept_box = QFrame()
        self._kept_box.setProperty("card", "subtle")
        kbl = QVBoxLayout(self._kept_box)
        kbl.setContentsMargins(10, 8, 10, 8)
        kbl.setSpacing(6)
        self._kept_hdr = set_plain_text_format(QLabel("✓ Pozycje do zapisania (0):"))
        self._kept_hdr.setProperty("tone", "success")
        self._kept_hdr.setStyleSheet("font-size: 12px; font-weight: 700; background: transparent;")
        kept_hdr_row = QHBoxLayout()
        kept_hdr_row.setSpacing(6)
        kept_hdr_row.addWidget(self._kept_hdr, 1)
        self._kept_search = QLineEdit()
        self._kept_search.setPlaceholderText("🔎 Filtruj...")
        self._kept_search.setClearButtonEnabled(True)
        self._kept_search.setMaximumWidth(200)
        self._kept_search.textChanged.connect(self._apply_kept_search_filter)
        self._btn_kept_remove = QPushButton("🗑 Usuń zaznaczone")
        self._btn_kept_remove.setAutoDefault(False)
        self._btn_kept_remove.clicked.connect(self._remove_selected_kept_rows)
        self._btn_kept_undo = QPushButton("↩ Cofnij")
        self._btn_kept_undo.setAutoDefault(False)
        self._btn_kept_undo.clicked.connect(self._undo_kept_change)
        self._btn_kept_undo.hide()
        kept_hdr_row.addWidget(self._kept_search)
        kept_hdr_row.addWidget(self._btn_kept_remove)
        kept_hdr_row.addWidget(self._btn_kept_undo)
        self._kept_table = QTableWidget(0, 5)
        self._kept_table.setHorizontalHeaderLabels(["Nazwa", "Pojemność", "Forma", "Cena", "zł/100ml"])
        self._kept_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._kept_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._kept_table.verticalHeader().setVisible(False)
        self._kept_table.setMinimumHeight(110)
        self._kept_table.setSortingEnabled(True)
        from src.ui.bulk_import_tab import _ItemKindDelegate  # noqa: PLC0415

        self._kept_table.setItemDelegateForColumn(2, _ItemKindDelegate(self._kept_table))
        kh = self._kept_table.horizontalHeader()
        kh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        kh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self._kept_table.itemChanged.connect(self._on_kept_item_changed)
        self._manual_edits_banner = QWidget()
        mbl = QHBoxLayout(self._manual_edits_banner)
        mbl.setContentsMargins(0, 0, 0, 0)
        self._manual_edits_lbl = QLabel(
            "⚠ Masz ręczne poprawki w tabeli — zmiana tekstu nie nadpisała ich automatycznie."
        )
        self._manual_edits_lbl.setProperty("tone", "warning")
        self._manual_edits_lbl.setWordWrap(True)
        self._btn_reparse_kept = QPushButton("↺ Przeparsuj")
        self._btn_reparse_kept.setAutoDefault(False)
        self._btn_reparse_kept.clicked.connect(self._force_reparse_preview)
        mbl.addWidget(self._manual_edits_lbl, 1)
        mbl.addWidget(self._btn_reparse_kept)
        self._manual_edits_banner.hide()
        kbl.addWidget(self._manual_edits_banner)
        kbl.addLayout(kept_hdr_row)
        kbl.addWidget(self._kept_table)
        self._kept_box.hide()
        self._preview_split.addWidget(self._kept_box)

        self._dups_table.itemChanged.connect(self._on_dup_checkbox_changed)
        from PySide6.QtGui import QKeySequence, QShortcut  # noqa: PLC0415

        self._kept_del_sc = QShortcut(QKeySequence(Qt.Key.Key_Delete), self._kept_table)
        self._kept_del_sc.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._kept_del_sc.activated.connect(self._remove_selected_kept_rows)
        self._dups_space_sc = QShortcut(QKeySequence(Qt.Key.Key_Space), self._dups_table)
        self._dups_space_sc.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._dups_space_sc.activated.connect(self._toggle_selected_dup_rows)
        self._kept_undo_sc = QShortcut(QKeySequence.StandardKey.Undo, self)
        self._kept_undo_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._kept_undo_sc.activated.connect(self._on_kept_undo_shortcut)
        dl.addWidget(self._dups_table)
        self._dups_box.hide()
        self._preview_split.addWidget(self._dups_box)
        self._preview_split.setSizes([200, 200])
        root.addWidget(self._preview_split)

        self._summary_lbl = set_plain_text_format(QLabel("Wklej listę powyżej, aby zobaczyć podsumowanie."))
        self._summary_lbl.setProperty("muted", True)
        root.addWidget(self._summary_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        self._btn_save = QPushButton("🛒 Zapisz ofertę sklepu (0)")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.setAutoDefault(False)
        self._btn_save.setEnabled(False)
        self._btn_save.clicked.connect(self._on_save)
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_save)
        root.addLayout(btns)

        if self._has_shop_picker:
            self._on_shop_target_changed()

    def _pref_key(self, base_key: str) -> str:
        from src.ui.saved_views import profile_pref_key  # noqa: PLC0415

        return profile_pref_key(base_key, self._profile_id)

    def _load_str_pref(self, key: str, default: str) -> str:
        from src.ui.saved_views import read_profile_pref  # noqa: PLC0415

        val = read_profile_pref(self._get_setting, key, self._profile_id, default)
        return val if val else default

    def _load_bool_pref(self, key: str, default: bool) -> bool:
        from src.ui.saved_views import read_profile_pref  # noqa: PLC0415

        raw = read_profile_pref(self._get_setting, key, self._profile_id, "1" if default else "0")
        return raw == "1"

    def _save_prefs(self) -> None:
        if self._set_setting is None:
            return
        self._set_setting(self._pref_key("paste_shop_skip_owned"), "1" if self._chk_skip_owned.isChecked() else "0")
        self._set_setting(self._pref_key("paste_shop_skip_wl"), "1" if self._chk_skip_wishlist.isChecked() else "0")
        self._set_setting(self._pref_key("paste_shop_skip_internal"), "1" if self._chk_skip_internal.isChecked() else "0")
        self._set_setting(self._pref_key("paste_shop_auto_enrich"), "1" if self._chk_auto_enrich.isChecked() else "0")
        if hasattr(self, "_mode_combo"):
            self._set_setting(self._pref_key("paste_shop_mode"), str(self._mode_combo.currentData() or "smart"))

    def _snapshot_filter_state(self) -> tuple[bool, bool, bool, bool, int]:
        return (
            self._chk_replace.isChecked(),
            self._chk_skip_owned.isChecked(),
            self._chk_skip_wishlist.isChecked(),
            self._chk_skip_internal.isChecked(),
            self._mode_combo.currentIndex() if hasattr(self, "_mode_combo") else 0,
        )

    def _restore_filter_state(self, st: tuple[bool, bool, bool, bool, int]) -> None:
        self._syncing_filter_controls = True
        try:
            self._chk_replace.setChecked(st[0])
            self._chk_skip_owned.setChecked(st[1])
            self._chk_skip_wishlist.setChecked(st[2])
            self._chk_skip_internal.setChecked(st[3])
            if hasattr(self, "_mode_combo"):
                self._mode_combo.setCurrentIndex(st[4])
        finally:
            self._syncing_filter_controls = False

    def _confirm_discard_manual_edits(self) -> bool:
        if not (self._has_manual_edits and self._kept_entries):
            return True
        reply = show_plain_message(
            self,
            "Nadpisać ręczne poprawki?",
            "Zmiana opcji lub wklejenie nowej listy przeliczy podgląd od nowa i zastąpi ręczne poprawki w tabeli.\nKontynuować?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _on_pref_or_filter_changed(self) -> None:
        if self._syncing_filter_controls:
            return
        if self._text_edit.toPlainText().strip() and not self._confirm_discard_manual_edits():
            prev = getattr(self, "_last_filter_state", None)
            if prev is not None:
                self._restore_filter_state(prev)
            return
        self._save_prefs()
        self._recompute_preview()

    def _clear_shop_error(self) -> None:
        if self._shop_error_lbl is not None:
            self._shop_error_lbl.hide()

    def _on_shop_target_changed(self) -> None:
        if self._shop_target_combo is None or self._new_shop_name_edit is None:
            return
        self._clear_shop_error()
        data = self._shop_target_combo.currentData()
        is_new = data == NEW_SHOP_SENTINEL
        self._new_shop_name_edit.setVisible(is_new)
        self._manual_keep_keys.clear()
        self._chk_replace.blockSignals(True)
        self._chk_replace.setChecked(False)
        self._chk_replace.setVisible(not is_new)
        self._chk_replace.blockSignals(False)
        if not is_new and isinstance(data, int) and data in self._shops_by_id:
            shop = self._shops_by_id[data]
            safe_name = escape_qt_mnemonic(shop.name)
            self._chk_replace.setText(
                f"Zastąp obecną ofertę sklepu „{safe_name}” ({shop.item_count} poz.)"
                if shop.item_count > 0
                else f"Zastąp obecną ofertę sklepu „{safe_name}”"
            )
        if self._text_edit.toPlainText().strip():
            if self._has_manual_edits and self._kept_entries:
                self._rematch_duplicates_preserving_kept()
            else:
                self._recompute_preview()

    def _on_raw_text_changed(self) -> None:
        if self._has_manual_edits and self._kept_entries:
            if hasattr(self, "_manual_edits_banner"):
                self._manual_edits_banner.show()
            return
        self._timer.start()

    def _force_reparse_preview(self) -> None:
        if hasattr(self, "_manual_edits_banner"):
            self._manual_edits_banner.hide()
        self._recompute_preview()

    def _rematch_duplicates_preserving_kept(self) -> None:
        raw = self._text_edit.toPlainText()
        target_shop_items = self._current_target_shop_items()
        mode = str(self._mode_combo.currentData() or "smart") if hasattr(self, "_mode_combo") else "smart"
        report = deduplicate_store_list(
            raw,
            self._owned if self._chk_skip_owned.isChecked() else (),
            wishlist_perfumes=self._wishlist if self._chk_skip_wishlist.isChecked() else (),
            remove_wishlist_duplicates=self._chk_skip_wishlist.isChecked(),
            remove_internal_duplicates=self._chk_skip_internal.isChecked(),
            target_shop_perfumes=target_shop_items,
            mode=mode,
        )
        self._removed_matches = list(report.removed)
        self._skip_flags = [self._match_key(m) not in self._manual_keep_keys for m in self._removed_matches]
        self._render_duplicates_table()
        self._render_kept_table()
        self._update_summary_counts()

    def _on_kept_undo_shortcut(self) -> None:
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QPlainTextEdit)):
            return
        self._undo_kept_change()

    def _current_target_shop_items(self) -> list[Perfume]:
        if not self._existing_shop_perfumes or self._chk_replace.isChecked():
            return []
        if self._has_shop_picker and self._shop_target_combo is not None:
            data = self._shop_target_combo.currentData()
            if data == NEW_SHOP_SENTINEL or not isinstance(data, int):
                return []
            return [p for p in self._existing_shop_perfumes if p.shop_id == data]
        return list(self._existing_shop_perfumes)

    @staticmethod
    def _entry_key(entry: CleanedPerfumeEntry) -> tuple[str, str]:
        return (
            entry.clean_name.strip().casefold(),
            (entry.raw_line or "").strip().casefold(),
        )

    def _paste_from_clipboard(self) -> None:
        cb = QApplication.clipboard()
        txt = cb.text() if cb is not None else ""
        if txt.strip():
            if self._text_edit.toPlainText().strip() and not self._confirm_discard_manual_edits():
                return
            self._has_manual_edits = False
            if hasattr(self, "_manual_edits_banner"):
                self._manual_edits_banner.hide()
            self._text_edit.setPlainText(txt)
            self._recompute_preview()

    def _load_text_file(self) -> None:
        if self._text_edit.toPlainText().strip() and not self._confirm_discard_manual_edits():
            return
        path_str, _flt = QFileDialog.getOpenFileName(
            self,
            "Wczytaj ofertę sklepu",
            "",
            "Pliki tekstowe (*.txt *.csv);;Wszystkie pliki (*)",
        )
        if not path_str:
            return
        path = Path(path_str)
        try:
            if path.stat().st_size > 2 * 1024 * 1024:
                show_plain_message(
                    self,
                    "Plik jest za duży",
                    "Maksymalny obsługiwany rozmiar pliku tekstowego to 2 MB.",
                    icon=QMessageBox.Icon.Warning,
                )
                return
            raw_bytes = path.read_bytes()
        except OSError as exc:
            show_plain_message(self, "Błąd odczytu pliku", str(exc), icon=QMessageBox.Icon.Warning)
            return
        try:
            content = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            content = raw_bytes.decode("cp1250", errors="replace")
        self._text_edit.setPlainText(content)
        self._recompute_preview()

    def _recompute_preview(self) -> None:
        self._timer.stop()
        raw = self._text_edit.toPlainText()
        if not raw.strip():
            self._kept_entries = []
            self._removed_matches = []
            self._skip_flags = []
            self._manual_keep_keys.clear()
            self._excluded_kept_keys.clear()
            self._total_input = 0
            self._render_duplicates_table()
            self._render_kept_table()
            self._update_summary_counts()
            return

        target_shop_items = self._current_target_shop_items()
        mode = str(self._mode_combo.currentData() or "smart") if hasattr(self, "_mode_combo") else "smart"
        report = deduplicate_store_list(
            raw,
            self._owned if self._chk_skip_owned.isChecked() else (),
            wishlist_perfumes=self._wishlist if self._chk_skip_wishlist.isChecked() else (),
            remove_wishlist_duplicates=self._chk_skip_wishlist.isChecked(),
            remove_internal_duplicates=self._chk_skip_internal.isChecked(),
            target_shop_perfumes=target_shop_items,
            mode=mode,
        )
        self._kept_entries = [e for e in report.kept if self._entry_key(e) not in self._excluded_kept_keys]
        self._removed_matches = list(report.removed)
        # Zachowaj ręcznie odznaczone wiersze przy zmianie opcji filtrowania
        self._skip_flags = [self._match_key(m) not in self._manual_keep_keys for m in self._removed_matches]
        self._total_input = report.total_input
        self._has_manual_edits = False
        if hasattr(self, "_manual_edits_banner"):
            self._manual_edits_banner.hide()
        self._last_filter_state = self._snapshot_filter_state()
        self._render_duplicates_table()
        self._render_kept_table()
        self._update_summary_counts()

    def _make_p100_item(self, entry: CleanedPerfumeEntry) -> QTableWidgetItem:
        from src.models import parse_price_pln, parse_volume_ml  # noqa: PLC0415

        class _NumSortItem(QTableWidgetItem):
            def __lt__(self, other: object) -> bool:
                if isinstance(other, QTableWidgetItem):
                    a = self.data(Qt.ItemDataRole.UserRole)
                    b = other.data(Qt.ItemDataRole.UserRole)
                    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                        return float(a) < float(b)
                return super().__lt__(other)  # type: ignore[arg-type]

        pr = parse_price_pln(entry.extracted_price or "")
        vl = parse_volume_ml(entry.extracted_volume or "")
        if pr is not None and vl is not None and vl > 0:
            rate = (pr / vl) * 100.0
            it = _NumSortItem(f"{rate:.0f} zł")
            it.setData(Qt.ItemDataRole.UserRole, float(rate))
        else:
            it = _NumSortItem("—")
            it.setData(Qt.ItemDataRole.UserRole, float("inf"))
        it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
        return it

    def _render_kept_table(self) -> None:
        if not hasattr(self, "_kept_table"):
            return
        final_items = self._final_entries_to_save()
        kept_ids = {id(e) for e in self._kept_entries}
        restored_cnt = sum(1 for e in final_items if id(e) not in kept_ids)
        self._kept_box.setVisible(bool(final_items))
        hdr_extra = f" (w tym przywrócone: {restored_cnt})" if restored_cnt > 0 else ""
        self._kept_hdr.setText(f"✓ Pozycje do zapisania ({len(final_items)}){hdr_extra}:")
        was_sorting = self._kept_table.isSortingEnabled()
        self._updating_kept_table = True
        self._kept_table.setSortingEnabled(False)
        self._kept_table.setUpdatesEnabled(False)
        try:
            self._kept_table.setRowCount(len(final_items))
            for row, entry in enumerate(final_items):
                is_restored = id(entry) not in kept_ids
                c0 = QTableWidgetItem(f"↩ {entry.clean_name}" if is_restored else entry.clean_name)
                c0.setData(Qt.ItemDataRole.UserRole, entry)
                if is_restored:
                    c0.setToolTip("Przywrócone z wykrytych duplikatów")
                self._kept_table.setItem(row, 0, c0)
                self._kept_table.setItem(row, 1, QTableWidgetItem(entry.extracted_volume or ""))
                self._kept_table.setItem(row, 2, QTableWidgetItem(entry.extracted_kind or ""))
                self._kept_table.setItem(row, 3, QTableWidgetItem(entry.extracted_price or ""))
                self._kept_table.setItem(row, 4, self._make_p100_item(entry))
        finally:
            self._kept_table.setSortingEnabled(was_sorting)
            self._kept_table.setUpdatesEnabled(True)
            self._updating_kept_table = False
        self._apply_kept_search_filter()

    def _apply_kept_search_filter(self) -> None:
        if not hasattr(self, "_kept_search"):
            return
        from src.collection_filter import matches_parsed_query  # noqa: PLC0415

        q = self._kept_search.text().strip()
        for row in range(self._kept_table.rowCount()):
            c0 = self._kept_table.item(row, 0)
            entry = c0.data(Qt.ItemDataRole.UserRole) if c0 is not None else None
            if isinstance(entry, CleanedPerfumeEntry):
                hay = f"{c0.text() if c0 is not None else ''} {entry.extracted_volume or ''} {entry.extracted_kind or ''} {entry.extracted_price or ''} {entry.raw_line or ''}"
            else:
                hay = c0.text() if c0 is not None else ""
            self._kept_table.setRowHidden(row, bool(q and not matches_parsed_query(hay, q)))

    def _on_kept_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_kept_table:
            return
        row = item.row()
        c0 = self._kept_table.item(row, 0)
        entry = c0.data(Qt.ItemDataRole.UserRole) if c0 is not None else None
        if not isinstance(entry, CleanedPerfumeEntry):
            return
        col = item.column()
        val = item.text().strip()
        was_sorting = self._kept_table.isSortingEnabled()
        self._kept_table.setSortingEnabled(False)
        try:
            if col == 0:
                clean_val = val.removeprefix("↩ ").strip()
                if not clean_val:
                    self._updating_kept_table = True
                    try:
                        item.setText(entry.clean_name)
                    finally:
                        self._updating_kept_table = False
                    return
                entry.clean_name = clean_val
                entry.search_query = clean_val
                self._has_manual_edits = True
            elif col == 1:
                entry.extracted_volume = "" if val == "—" else val
                self._has_manual_edits = True
            elif col == 2:
                entry.extracted_kind = "" if val == "—" else val
                self._has_manual_edits = True
            elif col == 3:
                entry.extracted_price = "" if val == "—" else val
                self._has_manual_edits = True
            if col in (1, 3):
                self._updating_kept_table = True
                try:
                    self._kept_table.setItem(row, 4, self._make_p100_item(entry))
                finally:
                    self._updating_kept_table = False
        finally:
            self._kept_table.setSortingEnabled(was_sorting)

    def _undo_kept_change(self) -> None:
        if not self._kept_undo_stack:
            return
        snap = self._kept_undo_stack.pop()
        if len(snap) >= 4:
            prev_kept, prev_excl, prev_skip, prev_manual = snap[:4]
            self._skip_flags = list(prev_skip)
            self._manual_keep_keys = set(prev_manual)
            self._updating_dups_table = True
            try:
                for i, flag in enumerate(self._skip_flags):
                    cell = self._dups_table.item(i, 0)
                    if cell is not None:
                        cell.setCheckState(Qt.CheckState.Checked if flag else Qt.CheckState.Unchecked)
                        cell.setText("Pomiń" if flag else "Zachowaj")
            finally:
                self._updating_dups_table = False
        else:
            prev_kept, prev_excl = snap[:2]
        self._kept_entries = prev_kept
        self._excluded_kept_keys = prev_excl
        if hasattr(self, "_btn_kept_undo"):
            self._btn_kept_undo.setVisible(bool(self._kept_undo_stack))
        self._render_kept_table()
        self._update_summary_counts()

    def _remove_selected_kept_rows(self) -> None:
        sm = self._kept_table.selectionModel()
        rows = sorted(
            {idx.row() for idx in sm.selectedRows() if not self._kept_table.isRowHidden(idx.row())}
        ) if sm is not None else []
        if not rows and self._kept_table.currentRow() >= 0 and not self._kept_table.isRowHidden(self._kept_table.currentRow()):
            rows = [self._kept_table.currentRow()]
        if rows:
            self._kept_undo_stack.append(
                (
                    list(self._kept_entries),
                    set(self._excluded_kept_keys),
                    list(self._skip_flags),
                    set(self._manual_keep_keys),
                )
            )
            if hasattr(self, "_btn_kept_undo"):
                self._btn_kept_undo.show()
        removed_any = False
        for row in rows:
            c0 = self._kept_table.item(row, 0)
            entry = c0.data(Qt.ItemDataRole.UserRole) if c0 is not None else None
            if not isinstance(entry, CleanedPerfumeEntry):
                continue
            ekey = self._entry_key(entry)
            if entry in self._kept_entries:
                self._kept_entries.remove(entry)
                self._excluded_kept_keys.add(ekey)
                removed_any = True
            else:
                for i, m in enumerate(self._removed_matches):
                    if m.entry is entry:
                        self._skip_flags[i] = True
                        self._manual_keep_keys.discard(self._match_key(m))
                        cell = self._dups_table.item(i, 0)
                        if cell is not None:
                            self._updating_dups_table = True
                            try:
                                cell.setCheckState(Qt.CheckState.Checked)
                                cell.setText("Pomiń")
                            finally:
                                self._updating_dups_table = False
                        removed_any = True
                        break
        if removed_any:
            self._render_kept_table()
            self._update_summary_counts()

    def _render_duplicates_table(self) -> None:
        removed = self._removed_matches
        self._dups_box.setVisible(bool(removed))
        self._updating_dups_table = True
        self._dups_table.setUpdatesEnabled(False)
        try:
            self._dups_table.setRowCount(len(removed))
            for row, match in enumerate(removed):
                is_skipped = self._skip_flags[row] if row < len(self._skip_flags) else True
                chk_item = QTableWidgetItem("Pomiń" if is_skipped else "Zapisz")
                chk_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
                )
                chk_item.setCheckState(Qt.CheckState.Checked if is_skipped else Qt.CheckState.Unchecked)
                chk_item.setToolTip("Zaznaczone = pomiń duplikat; odznaczone = zachowaj i zapisz w ofercie sklepu")

                ln_txt = f"#{match.entry.source_line_no}" if match.entry.source_line_no > 0 else "—"
                c1 = QTableWidgetItem(ln_txt)
                c1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                c2 = QTableWidgetItem(match.entry.clean_name)
                c2.setToolTip(plain_tooltip(match.entry.raw_line))

                if match.match_source == "internal":
                    prefix = f"linia #{match.matched_line_no}: " if match.matched_line_no > 0 else "wklejona lista: "
                    matched_txt = f"{prefix}{match.matched_against}"
                elif match.match_source == "collection":
                    matched_txt = f"Kolekcja: {match.matched_against}"
                elif match.match_source == "shop":
                    matched_txt = f"Ten sklep: {match.matched_against}"
                else:
                    matched_txt = f"Lista Życzeń: {match.matched_against}"
                c3 = QTableWidgetItem(matched_txt)

                c4 = QTableWidgetItem(f"{match.reason} ({int(match.similarity * 100)}%)")
                for col, item in enumerate((chk_item, c1, c2, c3, c4)):
                    self._dups_table.setItem(row, col, item)
        finally:
            self._updating_dups_table = False
            self._dups_table.setUpdatesEnabled(True)

    def _on_dup_checkbox_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_dups_table or item.column() != 0:
            return
        row = item.row()
        if 0 <= row < len(self._skip_flags):
            is_skipped = item.checkState() == Qt.CheckState.Checked
            self._skip_flags[row] = is_skipped
            if row < len(self._removed_matches):
                mkey = self._match_key(self._removed_matches[row])
                if is_skipped:
                    self._manual_keep_keys.discard(mkey)
                else:
                    self._manual_keep_keys.add(mkey)
            self._updating_dups_table = True
            try:
                item.setText("Pomiń" if is_skipped else "Zapisz")
            finally:
                self._updating_dups_table = False
            self._render_kept_table()
            self._update_summary_counts()

    def _toggle_selected_dup_rows(self) -> None:
        sm = self._dups_table.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedRows()}) if sm is not None else []
        if not rows and self._dups_table.currentRow() >= 0:
            rows = [self._dups_table.currentRow()]
        if not rows:
            return
        # Jeśli choć jeden jest zaznaczony jako "Pomiń", odznacz wszystkie wybrane; w przeciwnym razie zaznacz.
        target_skip = not any(self._skip_flags[r] for r in rows if 0 <= r < len(self._skip_flags))
        state = Qt.CheckState.Checked if target_skip else Qt.CheckState.Unchecked
        lbl = "Pomiń" if target_skip else "Zapisz"
        self._updating_dups_table = True
        try:
            for r in rows:
                if 0 <= r < len(self._skip_flags):
                    self._skip_flags[r] = target_skip
                    mkey = self._match_key(self._removed_matches[r])
                    if target_skip:
                        self._manual_keep_keys.discard(mkey)
                    else:
                        self._manual_keep_keys.add(mkey)
                    if (cell := self._dups_table.item(r, 0)) is not None:
                        cell.setCheckState(state)
                        cell.setText(lbl)
        finally:
            self._updating_dups_table = False
        self._render_kept_table()
        self._update_summary_counts()

    def _set_all_duplicates_skipped(self, skip: bool) -> None:
        self._timer.stop()
        self._skip_flags = [skip] * len(self._removed_matches)
        if skip:
            self._manual_keep_keys.clear()
        else:
            self._manual_keep_keys = {self._match_key(m) for m in self._removed_matches}
        self._updating_dups_table = True
        self._dups_table.setUpdatesEnabled(False)
        try:
            state = Qt.CheckState.Checked if skip else Qt.CheckState.Unchecked
            label = "Pomiń" if skip else "Zapisz"
            for row in range(self._dups_table.rowCount()):
                cell = self._dups_table.item(row, 0)
                if cell is not None:
                    cell.setCheckState(state)
                    cell.setText(label)
        finally:
            self._updating_dups_table = False
            self._dups_table.setUpdatesEnabled(True)
        self._render_kept_table()
        self._update_summary_counts()

    def _final_entries_to_save(self) -> list[CleanedPerfumeEntry]:
        out = list(self._kept_entries)
        for match, skip in zip(self._removed_matches, self._skip_flags, strict=False):
            if not skip:
                out.append(match.entry)
        out.sort(key=lambda e: e.source_line_no or 10**9)
        return out

    def _update_summary_counts(self) -> None:
        total_dups = len(self._removed_matches)
        skipped_cnt = sum(1 for flag in self._skip_flags if flag)
        kept_cnt = len(self._kept_entries) + (total_dups - skipped_cnt)

        self._dups_hdr.setText(
            f"⚠ Wykryte duplikaty ({total_dups}, do pominięcia: {skipped_cnt}) — odznacz wiersz, aby go zapisać:"
        )
        if self._total_input == 0:
            self._summary_lbl.setText("Wklej listę powyżej, aby zobaczyć podsumowanie.")
            self._btn_save.setText("🛒 Zapisz ofertę sklepu (0)")
            self._btn_save.setEnabled(False)
            return

        self._summary_lbl.setText(
            f"Rozpoznano: {self._total_input} | Do zapisania: {kept_cnt} | Pominięte duplikaty: {skipped_cnt}"
        )
        self._btn_save.setText(f"🛒 Zapisz ofertę sklepu ({kept_cnt})")
        self._btn_save.setEnabled(kept_cnt > 0)

    def _on_save(self) -> None:
        if self._timer.isActive():
            self._timer.stop()
            if not self._has_manual_edits:
                self._recompute_preview()
        final_entries = self._final_entries_to_save()
        if not final_entries:
            return

        target_shop_id: int | None = None
        new_shop_name = ""
        replace_existing = self._chk_replace.isChecked()
        replace_shop_name = "wybrany sklep"
        replace_existing_count = self._existing_shop_count

        if self._has_shop_picker and self._shop_target_combo is not None and self._new_shop_name_edit is not None:
            data = self._shop_target_combo.currentData()
            if data == NEW_SHOP_SENTINEL:
                clean_name, err_msg = validate_new_shop_name(
                    self._new_shop_name_edit.text(), self._shops, allow_empty=False
                )
                if err_msg:
                    if self._shop_error_lbl is not None:
                        self._shop_error_lbl.setText(err_msg)
                        self._shop_error_lbl.show()
                    self._new_shop_name_edit.setFocus()
                    return
                new_shop_name = clean_name
                replace_existing = False
                target_shop_id = NEW_SHOP_SENTINEL
            elif isinstance(data, int):
                target_shop_id = data
                if data in self._shops_by_id:
                    replace_shop_name = self._shops_by_id[data].name
                    replace_existing_count = self._shops_by_id[data].item_count

        if replace_existing and not _confirm_replace_shop_offer(self, replace_shop_name, replace_existing_count):
            return

        self.result_data = PasteShopOfferResult(
            entries=final_entries,
            replace_existing=replace_existing,
            auto_enrich=self._chk_auto_enrich.isChecked(),
            target_shop_id=target_shop_id,
            new_shop_name=new_shop_name,
        )
        self.accept()

    def done(self, result: int) -> None:
        if self._timer.isActive():
            self._timer.stop()
        super().done(result)


@dataclass
class CopyShopToProfileResult:
    """Wybrane ustawienia kopiowania sklepu do innego profilu."""

    target_profile_id: int
    target_shop_id: int | None
    new_shop_name: str
    mode: str  # "merge_skip_dups" | "merge_all" | "replace"
    preserve_offer_fields: bool
    preserve_shop_meta: bool


class CopyShopToProfileDialog(QDialog):
    """Okno kopiowania całego sklepu (wraz z pozycjami i opcjonalnie cenami/wysyłką) do innego profilu."""

    def __init__(
        self,
        source_shop: Shop,
        other_profiles: list[UserProfile],
        *,
        list_shops_cb: Callable[[int], list[Shop]] | None = None,
        unlock_profile_cb: Callable[[UserProfile], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._source_shop = source_shop
        self._profiles = list(other_profiles)
        self._list_shops_cb = list_shops_cb
        self._unlock_profile_cb = unlock_profile_cb
        self._unlocked_ids: set[int] = {int(p.id) for p in self._profiles if p.id is not None and not p.has_pin}
        self._target_shops: list[Shop] = []
        self._target_shops_by_id: dict[int, Shop] = {}
        self.result_data: CopyShopToProfileResult | None = None

        self.setWindowTitle(f"Kopiuj sklep „{source_shop.name}” do innego profilu")
        self.setMinimumWidth(480)
        self.setModal(True)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        hdr = QLabel(f"📤 Kopiuj sklep „{escape_qt_mnemonic(self._source_shop.name)}”")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        ship_txt = (
            f" · wysyłka {self._source_shop.shipping_cost_pln:.2f} zł"
            if self._source_shop.shipping_cost_pln > 0
            else ""
        )
        sub = set_plain_text_format(
            QLabel(f"Źródło: {self._source_shop.item_count} pozycji{ship_txt}. Prywatne notatki, oceny, tagi i tiery nie są kopiowane.")
        )
        sub.setProperty("muted", True)
        sub.setWordWrap(True)
        root.addWidget(sub)

        lbl_prof = QLabel("Profil docelowy:")
        lbl_prof.setProperty("muted", True)
        root.addWidget(lbl_prof)

        prof_row = QHBoxLayout()
        self._profile_combo = QComboBox()
        for prof in self._profiles:
            if prof.id is None:
                continue
            lock = "🔒 " if prof.has_pin else ""
            self._profile_combo.addItem(f"{lock}{prof.name}", int(prof.id))
        self._profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        prof_row.addWidget(self._profile_combo, 1)

        self._btn_unlock = QPushButton("🔓 Odblokuj sklepy")
        self._btn_unlock.setToolTip("Zweryfikuj PIN wybranego profilu, aby wyświetlić listę jego sklepów")
        self._btn_unlock.clicked.connect(self._on_unlock_clicked)
        prof_row.addWidget(self._btn_unlock)
        root.addLayout(prof_row)

        lbl_shop = QLabel("Sklep w profilu docelowym:")
        lbl_shop.setProperty("muted", True)
        root.addWidget(lbl_shop)

        self._shop_combo = QComboBox()
        self._shop_combo.currentIndexChanged.connect(self._on_target_shop_changed)
        root.addWidget(self._shop_combo)

        self._new_name_edit = QLineEdit(self._source_shop.name)
        self._new_name_edit.setMaxLength(MAX_SHOP_NAME_LEN)
        self._new_name_edit.setPlaceholderText("Nazwa nowego sklepu w profilu docelowym...")
        self._new_name_edit.textChanged.connect(lambda: self._err_lbl.hide())
        root.addWidget(self._new_name_edit)

        self._mode_lbl = QLabel("Gdy sklep już istnieje w profilu docelowym:")
        self._mode_lbl.setProperty("muted", True)
        self._mode_combo = QComboBox()
        self._mode_combo.addItem("Scal (pomiń duplikaty — zalecane)", "merge_skip_dups")
        self._mode_combo.addItem("Dodaj wszystkie pozycje (także duplikaty)", "merge_all")
        self._mode_combo.addItem("Zastąp obecną ofertę docelowego sklepu", "replace")
        root.addWidget(self._mode_lbl)
        root.addWidget(self._mode_combo)

        self._chk_preserve_offer = QCheckBox("Zachowaj ceny, pojemności i formę oferty (flakon / odlewka)")
        self._chk_preserve_offer.setChecked(True)
        root.addWidget(self._chk_preserve_offer)

        self._chk_preserve_meta = QCheckBox("Zachowaj notatkę i koszty wysyłki sklepu (dla nowego sklepu)")
        self._chk_preserve_meta.setChecked(True)
        root.addWidget(self._chk_preserve_meta)

        self._err_lbl = set_plain_text_format(QLabel(""))
        self._err_lbl.setProperty("tone", "danger")
        self._err_lbl.setWordWrap(True)
        self._err_lbl.hide()
        root.addWidget(self._err_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("📤 Kopiuj sklep")
        btn_ok.setProperty("variant", "primary")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._on_accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        root.addLayout(btns)

        self._on_profile_changed()

    def _current_profile(self) -> UserProfile | None:
        pid = self._profile_combo.currentData()
        if not isinstance(pid, int):
            return None
        for prof in self._profiles:
            if prof.id is not None and int(prof.id) == pid:
                return prof
        return None

    def _on_unlock_clicked(self) -> None:
        prof = self._current_profile()
        if prof is None or prof.id is None or self._unlock_profile_cb is None:
            return
        if self._unlock_profile_cb(prof):
            self._unlocked_ids.add(int(prof.id))
            self._on_profile_changed()

    def _on_profile_changed(self) -> None:
        self._err_lbl.hide()
        prof = self._current_profile()
        unlocked = prof is not None and prof.id is not None and int(prof.id) in self._unlocked_ids
        self._btn_unlock.setVisible(prof is not None and prof.has_pin and not unlocked)

        self._target_shops = []
        self._target_shops_by_id = {}
        if unlocked and prof is not None and prof.id is not None and self._list_shops_cb is not None:
            self._target_shops = list(self._list_shops_cb(int(prof.id)))
            self._target_shops_by_id = {int(s.id): s for s in self._target_shops if s.id is not None}

        self._shop_combo.blockSignals(True)
        self._shop_combo.clear()
        self._shop_combo.addItem("✨ Utwórz nowy sklep", NEW_SHOP_SENTINEL)
        matching_idx = -1
        src_cf = self._source_shop.name.strip().casefold()
        for shop in self._target_shops:
            if shop.id is None:
                continue
            self._shop_combo.addItem(f"{shop.name} ({shop.item_count} poz.)", int(shop.id))
            if shop.name.strip().casefold() == src_cf:
                matching_idx = self._shop_combo.count() - 1
        self._shop_combo.setCurrentIndex(matching_idx if matching_idx >= 0 else 0)
        self._shop_combo.blockSignals(False)
        self._on_target_shop_changed()

    def _on_target_shop_changed(self) -> None:
        self._err_lbl.hide()
        is_new = self._shop_combo.currentData() == NEW_SHOP_SENTINEL
        self._new_name_edit.setVisible(is_new)
        self._chk_preserve_meta.setVisible(is_new)
        self._mode_lbl.setVisible(not is_new)
        self._mode_combo.setVisible(not is_new)

    def _on_accept(self) -> None:
        prof = self._current_profile()
        if prof is None or prof.id is None:
            return
        if int(prof.id) not in self._unlocked_ids and self._unlock_profile_cb is not None:
            if not self._unlock_profile_cb(prof):
                return
            self._unlocked_ids.add(int(prof.id))
            if self._list_shops_cb is not None:
                self._target_shops = list(self._list_shops_cb(int(prof.id)))
                self._target_shops_by_id = {int(s.id): s for s in self._target_shops if s.id is not None}
                self._on_profile_changed()
                self._err_lbl.setText("✓ Odblokowano profil — wybierz docelowy sklep i kliknij ponownie.")
                self._err_lbl.show()
                return

        data = self._shop_combo.currentData()
        mode = str(self._mode_combo.currentData() or "merge_skip_dups")
        if data == NEW_SHOP_SENTINEL:
            clean_name, err_msg = validate_new_shop_name(
                self._new_name_edit.text(),
                self._target_shops,
                allow_empty=False,
            )
            if err_msg:
                self._err_lbl.setText(err_msg)
                self._err_lbl.show()
                self._new_name_edit.setFocus()
                return
            target_shop_id: int | None = None
            new_shop_name = clean_name
            mode = "merge_all"
        elif isinstance(data, int) and data in self._target_shops_by_id:
            target_shop_id = data
            new_shop_name = ""
            shop = self._target_shops_by_id[data]
            if mode == "replace" and not _confirm_replace_shop_offer(self, shop.name, shop.item_count):
                return
        else:
            return

        self.result_data = CopyShopToProfileResult(
            target_profile_id=int(prof.id),
            target_shop_id=target_shop_id,
            new_shop_name=new_shop_name,
            mode=mode,
            preserve_offer_fields=self._chk_preserve_offer.isChecked(),
            preserve_shop_meta=self._chk_preserve_meta.isChecked(),
        )
        self.accept()

