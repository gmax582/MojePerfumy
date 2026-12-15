"""Zakładka masowego wklejania perfum z żywym podglądem czyszczenia nazw i szybką deduplikacją."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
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

from src.deduplicator import PerfumeMatchIndex
from src.models import ITEM_KINDS, MAX_SHOP_NAME_LEN, CleanedPerfumeEntry, Perfume, Shop
from src.name_cleaner import parse_perfume_list
from src.ui.shop_dialogs import NEW_SHOP_SENTINEL
from src.ui.shop_picker_widget import populate_shop_target_combo, validate_new_shop_name
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import set_plain_text_format, show_plain_message

SAMPLE_BULK_TEXT = """Lattafa Asad (1ml)
1. Dior Sauvage EDP 100ml
2) Yves Saint Laurent Y Eau de Parfum - odlewka 5ml (25 zł)
• Lattafa Khamrah [tester] 100 ml
3. Jean Paul Gaultier Le Male Le Parfum (2ml próbka)
4. Afnan 9pm woda perfumowana dla mężczyzn 100ml - 119 zł
"""


class BulkImportTab(QWidget):
    """Pozwala wkleić dowolnie sformatowaną listę perfum, podgląda jej oczyszczenie i dodaje do bazy."""

    importRequested = Signal(list, str, bool)  # list[CleanedPerfumeEntry], target_list_type, auto_enrich
    importToShopRequested = Signal(list, bool, object, str)  # entries, auto_enrich, shop_id | None, new_shop_name

    def __init__(
        self,
        get_existing_cb: Callable[[str], list[Perfume]],
        palette: ThemePalette = DARK_PALETTE,
        *,
        get_match_index_cb: Callable[[str], PerfumeMatchIndex] | None = None,
        get_shops_cb: Callable[[], list[Shop]] | None = None,
        get_active_shop_id_cb: Callable[[], int | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_existing = get_existing_cb
        self._get_match_index = get_match_index_cb
        self._get_shops = get_shops_cb
        self._get_active_shop_id = get_active_shop_id_cb
        self._palette = palette
        self._parsed_entries: list[CleanedPerfumeEntry] = []
        self._dup_flags: list[bool] = []
        self._updating_table = False
        self._shops_snapshot: list[Shop] = []

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self.refresh_preview)

        self._build_ui()

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._recompute_statuses_in_table()

    def reset_for_profile_switch(self) -> None:
        """Czyści tymczasowy tekst importu i przelicza duplikaty dla nowo zalogowanego profilu."""
        self._preview_timer.stop()
        self._input_edit.clear()
        self._new_shop_edit.clear()
        self._sync_shop_picker(prefer_active=True)
        self.refresh_preview()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        title = QLabel("Wklej i Dodaj Perfumy")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Wklej listę swoich perfum w dowolnym formacie — numerowaną, ze sklepu, z pojemnościami typu „(1ml)”, "
            "cenami czy dopiskami „odlewka / tester”. Program automatycznie wyciągnie czystą nazwę i znajdzie linki na Fragrantica."
        )
        subtitle.setProperty("muted", True)
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        left_card = QFrame()
        left_card.setProperty("card", "true")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(14, 14, 14, 14)
        ll.setSpacing(10)

        l_top = QHBoxLayout()
        l_hdr = QLabel("1. Wklej surową listę (1 perfum w linii)")
        l_hdr.setProperty("cardHeader", True)
        btn_paste = QPushButton("📋 Wklej")
        btn_paste.setToolTip("Wkleja listę ze schowka systemowego")
        btn_paste.clicked.connect(self._paste_from_clipboard)
        btn_load = QPushButton("📂 Plik .txt")
        btn_load.setToolTip("Wczytuje listę perfum z pliku tekstowego (.txt / .csv)")
        btn_load.clicked.connect(self._load_from_file)
        btn_sample = QPushButton("Przykład")
        btn_sample.clicked.connect(self._insert_sample)
        btn_clear = QPushButton("Wyczyść")
        btn_clear.clicked.connect(lambda: self._input_edit.clear())
        l_top.addWidget(l_hdr)
        l_top.addStretch()
        l_top.addWidget(btn_paste)
        l_top.addWidget(btn_load)
        l_top.addWidget(btn_sample)
        l_top.addWidget(btn_clear)
        ll.addLayout(l_top)

        self._input_edit = QPlainTextEdit()
        self._input_edit.setPlaceholderText(
            "Przykład:\n"
            "Lattafa Asad (1ml)\n"
            "1. Dior Sauvage\n"
            "2) Lattafa Khamrah 100ml woda perfumowana - 129 zł\n"
            "• Afnan 9pm (próbka 2ml)"
        )
        self._input_edit.textChanged.connect(self._preview_timer.start)
        ll.addWidget(self._input_edit, 1)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(12)
        t_lbl = QLabel("Dodaj do:")
        t_lbl.setProperty("muted", True)
        self._target_combo = QComboBox()
        self._target_combo.addItem("Mojej Kolekcji (posiadane)", "owned")
        self._target_combo.addItem("Listy Życzeń (chcę mieć)", "wishlist")
        self._target_combo.addItem("Sklepu (do sprawdzenia)", "shop")
        self._target_combo.currentIndexChanged.connect(self._on_target_list_changed)
        opts_row.addWidget(t_lbl)
        opts_row.addWidget(self._target_combo)
        opts_row.addStretch()
        ll.addLayout(opts_row)

        self._shop_picker_row = QWidget()
        spr = QHBoxLayout(self._shop_picker_row)
        spr.setContentsMargins(0, 0, 0, 0)
        spr.setSpacing(8)
        s_lbl = QLabel("🏪 Sklep:")
        s_lbl.setProperty("muted", True)
        self._shop_combo = QComboBox()
        self._shop_combo.currentIndexChanged.connect(self._on_shop_choice_changed)
        self._new_shop_edit = QLineEdit()
        self._new_shop_edit.setMaxLength(MAX_SHOP_NAME_LEN)
        self._new_shop_edit.setPlaceholderText("Nazwa sklepu / sprzedawcy (np. dv44)...")
        self._new_shop_edit.hide()
        spr.addWidget(s_lbl)
        spr.addWidget(self._shop_combo, 1)
        spr.addWidget(self._new_shop_edit, 1)
        self._shop_picker_row.hide()
        ll.addWidget(self._shop_picker_row)

        defaults_row = QHBoxLayout()
        defaults_row.setSpacing(8)
        d_lbl = QLabel("Domyślnie (gdy brak w linii):")
        d_lbl.setProperty("muted", True)
        self._default_kind_combo = QComboBox()
        self._default_kind_combo.addItem("Forma: auto", "")
        for kind in ITEM_KINDS:
            if kind:
                self._default_kind_combo.addItem(kind, kind)
        self._default_kind_combo.currentIndexChanged.connect(self.refresh_preview)
        self._default_vol_edit = QLineEdit()
        self._default_vol_edit.setPlaceholderText("Poj. np. 2ml, 100ml...")
        self._default_vol_edit.setMaximumWidth(140)
        self._default_vol_edit.textChanged.connect(self._preview_timer.start)
        defaults_row.addWidget(d_lbl)
        defaults_row.addWidget(self._default_kind_combo)
        defaults_row.addWidget(self._default_vol_edit)
        defaults_row.addStretch()
        ll.addLayout(defaults_row)

        self._chk_skip_dups = QCheckBox("Pomiń perfumy, które już są na docelowej liście")
        self._chk_skip_dups.setChecked(True)
        self._chk_skip_dups.toggled.connect(self._recompute_statuses_in_table)
        ll.addWidget(self._chk_skip_dups)

        self._chk_auto_enrich = QCheckBox(
            "Automatycznie pobierz dane (Fragrantica, Parfumo, PerfumeHub, Scento) w tle"
        )
        self._chk_auto_enrich.setChecked(True)
        ll.addWidget(self._chk_auto_enrich)

        self.splitter.addWidget(left_card)

        right_card = QFrame()
        right_card.setProperty("card", "true")
        rl = QVBoxLayout(right_card)
        rl.setContentsMargins(14, 14, 14, 14)
        rl.setSpacing(10)

        r_top = QHBoxLayout()
        r_hdr = QLabel("2. Podgląd oczyszczonych nazw (możesz edytować)")
        r_hdr.setProperty("cardHeader", True)
        self._summary_lbl = set_plain_text_format(QLabel("Wklej listę po lewej"))
        self._summary_lbl.setProperty("muted", True)
        r_top.addWidget(r_hdr)
        r_top.addStretch()
        r_top.addWidget(self._summary_lbl)
        rl.addLayout(r_top)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["Oczyszczona nazwa", "Pojemność", "Forma", "Status", "Surowy wpis"])
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self._table.itemChanged.connect(self._on_table_item_changed)
        rl.addWidget(self._table, 1)

        bottom_bar = QHBoxLayout()
        bottom_bar.addStretch()
        self._btn_import = QPushButton("＋ Dodaj do kolekcji (0)")
        self._btn_import.setProperty("variant", "primary")
        self._btn_import.setEnabled(False)
        self._btn_import.clicked.connect(self._on_import_clicked)
        bottom_bar.addWidget(self._btn_import)
        rl.addLayout(bottom_bar)

        self.splitter.addWidget(right_card)
        self.splitter.setSizes([420, 620])
        root.addWidget(self.splitter, 1)

    def _on_target_list_changed(self) -> None:
        self._sync_shop_picker(prefer_active=True)
        # Przelicz wyłącznie duplikaty/statusy, aby nie utracić ręcznych edycji nazw w tabeli
        self._recompute_statuses_in_table()

    def _on_shop_choice_changed(self) -> None:
        is_new = self._shop_combo.currentData() == NEW_SHOP_SENTINEL
        self._new_shop_edit.setVisible(is_new)
        self._recompute_statuses_in_table()

    def _sync_shop_picker(self, *, prefer_active: bool = False) -> None:
        is_shop = str(self._target_combo.currentData() or "owned") == "shop"
        if not is_shop or self._get_shops is None:
            self._shop_picker_row.hide()
            return
        self._shop_picker_row.show()
        prev_data = None if prefer_active else self._shop_combo.currentData()
        shops = list(self._get_shops())
        self._shops_snapshot = shops
        act_id = self._get_active_shop_id() if self._get_active_shop_id is not None else None
        target_id = int(prev_data) if isinstance(prev_data, int) else act_id
        self._shop_combo.blockSignals(True)
        try:
            populate_shop_target_combo(
                self._shop_combo,
                shops,
                active_shop_id=target_id,
                new_shop_sentinel=NEW_SHOP_SENTINEL,
            )
        finally:
            self._shop_combo.blockSignals(False)
        self._new_shop_edit.setVisible(self._shop_combo.currentData() == NEW_SHOP_SENTINEL)

    def refresh_existing_state(self) -> None:
        """Odświeża sklepy i duplikaty po powrocie do zakładki BEZ nadpisywania ręcznych edycji nazw."""
        self._sync_shop_picker(prefer_active=False)
        if self._parsed_entries:
            self._recompute_statuses_in_table()
        else:
            self.refresh_preview()

    def _insert_sample(self) -> None:
        self._input_edit.setPlainText(SAMPLE_BULK_TEXT)

    def _paste_from_clipboard(self) -> None:
        if cb := QApplication.clipboard():
            txt = cb.text()
            if txt:
                self._input_edit.setPlainText(txt)

    def _load_from_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Wczytaj listę perfum z pliku tekstowego",
            "",
            "Pliki tekstowe (*.txt *.csv *.md);;Wszystkie pliki (*.*)",
        )
        if not path:
            return
        try:
            content = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            show_plain_message(self, "Błąd odczytu pliku", str(exc), icon=QMessageBox.Icon.Warning)
            return
        self._input_edit.setPlainText(content)

    def refresh_preview(self) -> None:
        self._preview_timer.stop()
        self._sync_shop_picker(prefer_active=False)
        raw = self._input_edit.toPlainText()
        entries = parse_perfume_list(raw)
        def_kind = str(self._default_kind_combo.currentData() or "").strip()
        def_vol = self._default_vol_edit.text().strip()
        if def_kind or def_vol:
            for entry in entries:
                if def_kind and not entry.extracted_kind:
                    entry.extracted_kind = def_kind
                if def_vol and not entry.extracted_volume:
                    entry.extracted_volume = def_vol
        self._parsed_entries = entries

        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            self._table.setRowCount(len(entries))
            for row, entry in enumerate(entries):
                self._table.setItem(row, 0, QTableWidgetItem(entry.clean_name))

                item_vol = QTableWidgetItem(entry.extracted_volume or "—")
                item_vol.setFlags(item_vol.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 1, item_vol)

                item_kind = QTableWidgetItem(entry.extracted_kind or "—")
                item_kind.setFlags(item_kind.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 2, item_kind)

                item_status = QTableWidgetItem("")
                item_status.setFlags(item_status.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 3, item_status)

                item_raw = QTableWidgetItem(entry.raw_line)
                item_raw.setFlags(item_raw.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 4, item_raw)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)

        self._recompute_statuses_in_table()

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table or item.column() != 0:
            return
        row = item.row()
        if 0 <= row < len(self._parsed_entries):
            edited = item.text().strip()
            self._parsed_entries[row].clean_name = edited
            self._parsed_entries[row].search_query = edited
            self._recompute_statuses_in_table()

    def _recompute_statuses_in_table(self) -> None:
        """Przelicza duplikaty (O(1) exact + fuzzy) i aktualizuje statusy w tabeli bez utraty edycji."""
        target_list = str(self._target_combo.currentData() or "owned")
        selected_shop_data = self._shop_combo.currentData() if (target_list == "shop" and self._get_shops is not None) else None
        if target_list == "shop" and self._get_shops is not None:
            if selected_shop_data == NEW_SHOP_SENTINEL:
                match_index = PerfumeMatchIndex()
            elif isinstance(selected_shop_data, int):
                shop_items = [p for p in self._get_existing("shop") if p.shop_id == selected_shop_data]
                match_index = PerfumeMatchIndex(shop_items)
            else:
                match_index = PerfumeMatchIndex(self._get_existing("shop"))
        elif self._get_match_index is not None:
            match_index = self._get_match_index(target_list)
        else:
            existing: list[Perfume] = self._get_existing(target_list)
            match_index = PerfumeMatchIndex(existing)
        batch_index = PerfumeMatchIndex()

        self._dup_flags = []
        ready_count = 0
        dup_count = 0
        empty_count = 0
        col_ok = QColor(self._palette.success)
        col_warn = QColor(self._palette.warning)
        col_err = QColor(self._palette.danger)

        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            for row, entry in enumerate(self._parsed_entries):
                name = entry.clean_name.strip()
                is_dup = False
                if not name:
                    is_dup = True
                    status_text = "Pusta nazwa"
                    status_color = col_err
                else:
                    hit = match_index.find_match(name, mode="smart")
                    if hit is not None:
                        is_dup = True
                        status_text = f"Już istnieje ({hit[0]})"
                        status_color = col_warn
                    elif (batch_hit := batch_index.find_match(name, mode="smart")) is not None:
                        is_dup = True
                        status_text = f"Duplikat w tekście ({batch_hit[0]})"
                        status_color = col_warn
                    else:
                        status_text = "Nowy ✓"
                        status_color = col_ok
                        batch_index.add(name)

                self._dup_flags.append(is_dup)
                if not name:
                    empty_count += 1
                elif is_dup and self._chk_skip_dups.isChecked():
                    dup_count += 1
                else:
                    ready_count += 1

                st_item = self._table.item(row, 3)
                if st_item is not None:
                    st_item.setText(status_text)
                    st_item.setForeground(status_color)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)

        label_target = (
            "Kolekcji"
            if target_list == "owned"
            else ("Listy Życzeń" if target_list == "wishlist" else "Oferty sklepu")
        )
        self._btn_import.setText(f"＋ Dodaj do {label_target} ({ready_count})")
        self._btn_import.setEnabled(ready_count > 0)
        if not self._parsed_entries:
            self._summary_lbl.setText("Wklej listę po lewej")
        else:
            empty_part = f" | Puste: {empty_count}" if empty_count else ""
            self._summary_lbl.setText(
                f"Rozpoznano: {len(self._parsed_entries)} | Do dodania: {ready_count} | "
                f"Pominięte duplikaty: {dup_count}{empty_part}"
            )

    def _on_import_clicked(self) -> None:
        if self._preview_timer.isActive():
            self._preview_timer.stop()
            self.refresh_preview()
        skip_dups = self._chk_skip_dups.isChecked()
        to_add: list[CleanedPerfumeEntry] = []
        for row, entry in enumerate(self._parsed_entries):
            if skip_dups and row < len(self._dup_flags) and self._dup_flags[row]:
                continue
            cell = self._table.item(row, 0)
            edited_name = cell.text().strip() if cell else entry.clean_name
            if not edited_name:
                continue
            entry.clean_name = edited_name
            entry.search_query = edited_name
            to_add.append(entry)

        if not to_add:
            return

        target_list = str(self._target_combo.currentData() or "owned")
        auto_enrich = self._chk_auto_enrich.isChecked()
        if target_list == "shop" and self._get_shops is not None:
            data = self._shop_combo.currentData()
            target_shop_id: int | None = None
            new_shop_name = ""
            if data == NEW_SHOP_SENTINEL:
                raw_name = self._new_shop_edit.text().strip()
                if raw_name:
                    clean_name, err_msg = validate_new_shop_name(raw_name, self._shops_snapshot)
                    if err_msg:
                        show_plain_message(
                            self,
                            "Nieprawidłowa nazwa sklepu",
                            err_msg,
                            icon=QMessageBox.Icon.Warning,
                        )
                        self._new_shop_edit.setFocus()
                        return
                    new_shop_name = clean_name
                target_shop_id = NEW_SHOP_SENTINEL
            elif isinstance(data, int):
                target_shop_id = data
            self.importToShopRequested.emit(to_add, auto_enrich, target_shop_id, new_shop_name)
            self._new_shop_edit.clear()
        else:
            self.importRequested.emit(to_add, target_list, auto_enrich)
        self._input_edit.clear()
        self.refresh_preview()
