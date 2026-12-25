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
    QStyledItemDelegate,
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
from src.ui.widgets import FlowLayout, set_plain_text_format, show_plain_message

SAMPLE_BULK_TEXT = """Lattafa Asad (1ml)
1. Dior Sauvage EDP 100ml
2) Yves Saint Laurent Y Eau de Parfum - odlewka 5ml (25 zł)
• Lattafa Khamrah [tester] 100 ml
3. Jean Paul Gaultier Le Male Le Parfum (2ml próbka)
4. Afnan 9pm woda perfumowana dla mężczyzn 100ml - 119 zł
"""


class _ItemKindDelegate(QStyledItemDelegate):
    """Rozwijana lista ITEM_KINDS dla kolumny „Forma” w tabeli podglądu."""

    def createEditor(self, parent, _option, _index):  # type: ignore[override]
        combo = QComboBox(parent)
        combo.setEditable(True)
        combo.addItems(list(ITEM_KINDS))
        return combo

    def setEditorData(self, editor, index) -> None:  # type: ignore[override]
        if isinstance(editor, QComboBox):
            editor.setCurrentText(str(index.data() or ""))

    def setModelData(self, editor, model, index) -> None:  # type: ignore[override]
        if isinstance(editor, QComboBox):
            model.setData(index, editor.currentText().strip())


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
        self._orig_kind_vol: list[tuple[str, str]] = []
        self._orig_price: list[str] = []
        self._cleared_fields: set[tuple[int, str]] = set()
        self._has_manual_edits = False
        self._last_imported_text: str = ""
        self._updating_table = False
        self._shops_snapshot: list[Shop] = []

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self._on_preview_timer_timeout)

        self._build_ui()

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._recompute_statuses_in_table()

    def reset_for_profile_switch(self) -> None:
        """Czyści tymczasowy tekst importu, edycje i filtry dla nowo zalogowanego profilu."""
        self._preview_timer.stop()
        self._input_edit.clear()
        self._new_shop_edit.clear()
        self._last_imported_text = ""
        self._has_manual_edits = False
        self._cleared_fields.clear()
        self._row_override_checked.clear()
        if hasattr(self, "_manual_edits_warn_lbl"):
            self._manual_edits_warn_lbl.hide()
        self._btn_restore_last.hide()
        self._target_combo.setCurrentIndex(0)
        self._default_kind_combo.setCurrentIndex(0)
        self._default_vol_edit.clear()
        self._default_price_edit.clear()
        self._chk_skip_dups.setChecked(True)
        self._chk_auto_enrich.setChecked(True)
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
        btn_clear.clicked.connect(self._clear_input_with_backup)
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

        defaults_host = QWidget()
        defaults_host.setObjectName("BulkDefaultsHost")
        defaults_host.setStyleSheet("#BulkDefaultsHost { background: transparent; }")
        defaults_row = FlowLayout(defaults_host, margin=0, h_spacing=8, v_spacing=6)
        d_lbl = QLabel("Domyślnie (gdy brak w linii):")
        d_lbl.setProperty("muted", True)
        self._default_kind_combo = QComboBox()
        self._default_kind_combo.addItem("Forma: auto", "")
        for kind in ITEM_KINDS:
            if kind:
                self._default_kind_combo.addItem(kind, kind)
        self._default_kind_combo.currentIndexChanged.connect(self._apply_defaults_without_losing_edits)
        self._default_vol_edit = QLineEdit()
        self._default_vol_edit.setPlaceholderText("Poj. np. 2ml, 100ml...")
        self._default_vol_edit.setMaximumWidth(130)
        self._default_vol_edit.textChanged.connect(self._apply_defaults_without_losing_edits)
        self._default_price_edit = QLineEdit()
        self._default_price_edit.setPlaceholderText("Cena np. 35 zł")
        self._default_price_edit.setMaximumWidth(110)
        self._default_price_edit.textChanged.connect(self._apply_defaults_without_losing_edits)
        self._default_tags_edit = QLineEdit()
        self._default_tags_edit.setPlaceholderText("Tagi dla partii (np. Discovery Set, Wiosna)")
        self._default_tags_edit.setMaximumWidth(210)
        self._default_tier_combo = QComboBox()
        self._default_tier_combo.addItem("Tier: brak", "")
        for t_code in ("S", "A", "B", "C", "D"):
            self._default_tier_combo.addItem(f"Tier {t_code}", t_code)
        self._btn_overwrite_defaults = QPushButton("Zastosuj do zazn.")
        self._btn_overwrite_defaults.setToolTip("Nadpisuje pojemność, formę, cenę, tagi i Tier we wszystkich zaznaczonych wierszach")
        self._btn_overwrite_defaults.clicked.connect(self._apply_defaults_overwrite_checked)
        defaults_row.addWidget(d_lbl)
        defaults_row.addWidget(self._default_kind_combo)
        defaults_row.addWidget(self._default_vol_edit)
        defaults_row.addWidget(self._default_price_edit)
        defaults_row.addWidget(self._default_tags_edit)
        defaults_row.addWidget(self._default_tier_combo)
        defaults_row.addWidget(self._btn_overwrite_defaults)
        ll.addWidget(defaults_host)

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

        sel_bar = QHBoxLayout()
        sel_bar.setSpacing(6)
        btn_all = QPushButton("Wszystkie")
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_none = QPushButton("Żadne")
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        btn_only_new = QPushButton("Tylko nowe")
        btn_only_new.setToolTip("Zaznacza wyłącznie pozycje, które nie są duplikatami")
        btn_only_new.clicked.connect(self._check_only_new)
        btn_drop_unchecked = QPushButton("🗑 Usuń odznaczone")
        btn_drop_unchecked.setToolTip("Usuwa odznaczone wiersze z tabeli podglądu")
        btn_drop_unchecked.clicked.connect(self._remove_unchecked_rows)
        self._btn_restore_last = QPushButton("↩ Przywróć ostatnią listę")
        self._btn_restore_last.setToolTip("Przywraca ostatnio wklejoną listę sprzed importu")
        self._btn_restore_last.clicked.connect(self.restore_last_imported_text)
        self._btn_restore_last.hide()
        sel_bar.addWidget(btn_all)
        sel_bar.addWidget(btn_none)
        sel_bar.addWidget(btn_only_new)
        sel_bar.addWidget(btn_drop_unchecked)
        sel_bar.addStretch()
        sel_bar.addWidget(self._btn_restore_last)
        rl.addLayout(sel_bar)

        self._table = QTableWidget(0, 6)
        self._table.setHorizontalHeaderLabels(["Oczyszczona nazwa", "Pojemność", "Forma", "Status", "Surowy wpis", "Cena"])
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemChanged.connect(self._on_table_item_changed)
        self._table.setItemDelegateForColumn(2, _ItemKindDelegate(self._table))
        self._row_override_checked: dict[int, bool] = {}
        warn_row = QHBoxLayout()
        warn_row.setSpacing(8)
        self._manual_edits_warn_lbl = set_plain_text_format(QLabel(""))
        self._manual_edits_warn_lbl.setProperty("tone", "warning")
        self._manual_edits_warn_lbl.setWordWrap(True)
        self._manual_edits_warn_lbl.hide()
        self._btn_reparse_force = QPushButton("↺ Przeparsuj")
        self._btn_reparse_force.setToolTip("Ponownie parsuje tekst z lewej strony (zastąpi ręczne poprawki w tabeli)")
        self._btn_reparse_force.clicked.connect(self.refresh_preview)
        self._btn_reparse_force.hide()
        warn_row.addWidget(self._manual_edits_warn_lbl, 1)
        warn_row.addWidget(self._btn_reparse_force)
        rl.addWidget(self._table, 1)
        rl.addLayout(warn_row)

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
            fsize = Path(path).stat().st_size
            if fsize > 2 * 1024 * 1024:
                show_plain_message(
                    self,
                    "Plik jest zbyt duży",
                    f"Wybrany plik ma {fsize // (1024 * 1024)} MB (limit dla importu tekstowego: 2 MB).",
                    icon=QMessageBox.Icon.Warning,
                )
                return
            content = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            show_plain_message(self, "Błąd odczytu pliku", str(exc), icon=QMessageBox.Icon.Warning)
            return
        self._input_edit.setPlainText(content)

    def _clear_input_with_backup(self) -> None:
        raw = self._input_edit.toPlainText()
        if raw.strip():
            self._last_imported_text = raw
            self._btn_restore_last.show()
        self._has_manual_edits = False
        self._manual_edits_warn_lbl.hide()
        if hasattr(self, "_btn_reparse_force"):
            self._btn_reparse_force.hide()
        self._input_edit.clear()

    def _on_preview_timer_timeout(self) -> None:
        if self._has_manual_edits and self._parsed_entries:
            self._manual_edits_warn_lbl.setText(
                "⚠ Wprowadzono ręczne poprawki w tabeli — zmiana tekstu po lewej ich jeszcze nie nadpisała. "
                "Kliknij „↺ Przeparsuj”, aby ponownie sparsować cały tekst."
            )
            self._manual_edits_warn_lbl.show()
            if hasattr(self, "_btn_reparse_force"):
                self._btn_reparse_force.show()
            return
        self.refresh_preview()

    def refresh_preview(self) -> None:
        self._preview_timer.stop()
        self._sync_shop_picker(prefer_active=False)
        raw = self._input_edit.toPlainText()
        entries = parse_perfume_list(raw)
        # Zachowaj PRAWDZIWE jawnie sparsowane wartości (sprzed nałożenia wartości domyślnych)
        self._orig_kind_vol: list[tuple[str, str]] = [
            (entry.extracted_kind, entry.extracted_volume)
            for entry in entries
        ]
        self._orig_price: list[str] = [entry.extracted_price for entry in entries]
        self._cleared_fields = set()
        self._has_manual_edits = False
        self._manual_edits_warn_lbl.hide()
        if hasattr(self, "_btn_reparse_force"):
            self._btn_reparse_force.hide()
        def_kind = str(self._default_kind_combo.currentData() or "").strip()
        def_vol = self._default_vol_edit.text().strip()
        def_price = self._default_price_edit.text().strip()
        if def_kind or def_vol or def_price:
            for entry in entries:
                if def_kind and not entry.extracted_kind:
                    entry.extracted_kind = def_kind
                if def_vol and not entry.extracted_volume:
                    entry.extracted_volume = def_vol
                if def_price and not entry.extracted_price:
                    entry.extracted_price = def_price
        self._parsed_entries = entries
        self._row_override_checked = {}

        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            self._table.setRowCount(len(entries))
            for row, entry in enumerate(entries):
                item_name = QTableWidgetItem(entry.clean_name)
                item_name.setFlags(item_name.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item_name.setCheckState(Qt.CheckState.Checked)
                self._table.setItem(row, 0, item_name)

                item_vol = QTableWidgetItem(entry.extracted_volume)
                self._table.setItem(row, 1, item_vol)

                item_kind = QTableWidgetItem(entry.extracted_kind)
                self._table.setItem(row, 2, item_kind)

                item_status = QTableWidgetItem("")
                item_status.setFlags(item_status.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 3, item_status)

                item_raw = QTableWidgetItem(entry.raw_line)
                item_raw.setFlags(item_raw.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 4, item_raw)

                item_price = QTableWidgetItem(entry.extracted_price)
                self._table.setItem(row, 5, item_price)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)

        self._recompute_statuses_in_table()

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table:
            return
        row = item.row()
        if not (0 <= row < len(self._parsed_entries)):
            return
        col = item.column()
        entry = self._parsed_entries[row]
        if col == 0:
            edited = item.text().strip()
            name_changed = edited != entry.clean_name
            entry.clean_name = edited
            entry.search_query = edited
            if name_changed:
                self._has_manual_edits = True
            else:
                self._row_override_checked[row] = item.checkState() == Qt.CheckState.Checked
            self._recompute_statuses_in_table()
        elif col == 1:
            vol = item.text().strip()
            entry.extracted_volume = "" if vol == "—" else vol
            self._has_manual_edits = True
            if not entry.extracted_volume:
                self._cleared_fields.add((row, "vol"))
            else:
                self._cleared_fields.discard((row, "vol"))
            if row < len(self._orig_kind_vol):
                orig_k, _orig_v = self._orig_kind_vol[row]
                self._orig_kind_vol[row] = (orig_k, entry.extracted_volume)
        elif col == 2:
            kind = item.text().strip()
            entry.extracted_kind = "" if kind == "—" else kind
            self._has_manual_edits = True
            if not entry.extracted_kind:
                self._cleared_fields.add((row, "kind"))
            else:
                self._cleared_fields.discard((row, "kind"))
            if row < len(self._orig_kind_vol):
                _orig_k, orig_v = self._orig_kind_vol[row]
                self._orig_kind_vol[row] = (entry.extracted_kind, orig_v)
        elif col == 5:
            pr = item.text().strip()
            entry.extracted_price = "" if pr == "—" else pr
            self._has_manual_edits = True
            if not entry.extracted_price:
                self._cleared_fields.add((row, "price"))
            else:
                self._cleared_fields.discard((row, "price"))
            if row < len(self._orig_price):
                self._orig_price[row] = entry.extracted_price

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
        if target_list in ("wishlist", "shop"):
            other_list, other_label = "owned", "już w Kolekcji"
        else:
            other_list, other_label = "wishlist", "na Liście Życzeń"
        other_index = (
            self._get_match_index(other_list)
            if self._get_match_index is not None
            else PerfumeMatchIndex(self._get_existing(other_list))
        )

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
                        if other_index.find_match(name, mode="smart") is not None:
                            status_text = f"Nowy ✓ · {other_label}"
                        status_color = col_ok
                        batch_index.add(name)

                self._dup_flags.append(is_dup)
                override = self._row_override_checked.get(row)
                if not name:
                    should_import = False
                    empty_count += 1
                elif override is not None:
                    should_import = override
                    if should_import:
                        ready_count += 1
                    else:
                        dup_count += 1
                elif is_dup and self._chk_skip_dups.isChecked():
                    should_import = False
                    dup_count += 1
                else:
                    should_import = True
                    ready_count += 1

                name_item = self._table.item(row, 0)
                if name_item is not None:
                    name_item.setCheckState(Qt.CheckState.Checked if should_import else Qt.CheckState.Unchecked)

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

    def _set_all_checked(self, checked: bool) -> None:
        if not self._parsed_entries:
            return
        for row, entry in enumerate(self._parsed_entries):
            if entry.clean_name.strip():
                self._row_override_checked[row] = bool(checked)
        self._recompute_statuses_in_table()

    def _check_only_new(self) -> None:
        if not self._parsed_entries:
            return
        for row, entry in enumerate(self._parsed_entries):
            is_dup = row < len(self._dup_flags) and self._dup_flags[row]
            self._row_override_checked[row] = bool(entry.clean_name.strip()) and (not is_dup)
        self._recompute_statuses_in_table()

    def _remove_unchecked_rows(self) -> None:
        if not self._parsed_entries:
            return
        kept_entries: list[CleanedPerfumeEntry] = []
        kept_kv: list[tuple[str, str]] = []
        kept_pr: list[str] = []
        new_cleared: set[tuple[int, str]] = set()
        for row, entry in enumerate(self._parsed_entries):
            it0 = self._table.item(row, 0)
            if it0 is not None and it0.checkState() == Qt.CheckState.Checked:
                new_idx = len(kept_entries)
                for col_key in ("vol", "kind", "price"):
                    if (row, col_key) in self._cleared_fields:
                        new_cleared.add((new_idx, col_key))
                kept_entries.append(entry)
                if row < len(self._orig_kind_vol):
                    kept_kv.append(self._orig_kind_vol[row])
                else:
                    kept_kv.append((entry.extracted_kind, entry.extracted_volume))
                kept_pr.append(self._orig_price[row] if row < len(self._orig_price) else entry.extracted_price)
        if len(kept_entries) == len(self._parsed_entries):
            return
        self._parsed_entries = kept_entries
        self._orig_kind_vol = kept_kv
        self._orig_price = kept_pr
        self._cleared_fields = new_cleared
        self._row_override_checked = {}
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            self._table.setRowCount(len(kept_entries))
            for row, entry in enumerate(kept_entries):
                item_name = QTableWidgetItem(entry.clean_name)
                item_name.setFlags(item_name.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item_name.setCheckState(Qt.CheckState.Checked)
                self._table.setItem(row, 0, item_name)
                self._table.setItem(row, 1, QTableWidgetItem(entry.extracted_volume))
                self._table.setItem(row, 2, QTableWidgetItem(entry.extracted_kind))
                item_status = QTableWidgetItem("")
                item_status.setFlags(item_status.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 3, item_status)
                item_raw = QTableWidgetItem(entry.raw_line)
                item_raw.setFlags(item_raw.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 4, item_raw)
                self._table.setItem(row, 5, QTableWidgetItem(entry.extracted_price))
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)
        self._recompute_statuses_in_table()

    def _apply_defaults_overwrite_checked(self) -> None:
        if not self._parsed_entries:
            return
        def_kind = str(self._default_kind_combo.currentData() or "").strip()
        def_vol = self._default_vol_edit.text().strip()
        def_price = self._default_price_edit.text().strip()
        def_tags = self.default_batch_tags()
        def_tier = self.default_batch_tier()
        if not (def_kind or def_vol or def_price or def_tags or def_tier):
            return
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            for row, entry in enumerate(self._parsed_entries):
                it0 = self._table.item(row, 0)
                if it0 is None or it0.checkState() != Qt.CheckState.Checked:
                    continue
                if def_vol:
                    entry.extracted_volume = def_vol
                    if row < len(self._orig_kind_vol):
                        ok, _ov = self._orig_kind_vol[row]
                        self._orig_kind_vol[row] = (ok, def_vol)
                    if (it1 := self._table.item(row, 1)) is not None:
                        it1.setText(def_vol)
                if def_kind:
                    entry.extracted_kind = def_kind
                    if row < len(self._orig_kind_vol):
                        _ok, ov = self._orig_kind_vol[row]
                        self._orig_kind_vol[row] = (def_kind, ov)
                    if (it2 := self._table.item(row, 2)) is not None:
                        it2.setText(def_kind)
                if def_price:
                    entry.extracted_price = def_price
                    if row < len(self._orig_price):
                        self._orig_price[row] = def_price
                    if (it5 := self._table.item(row, 5)) is not None:
                        it5.setText(def_price)
        finally:
            self._table.setUpdatesEnabled(True)
            self._updating_table = False
        if def_tags or def_tier:
            parts: list[str] = []
            if def_tags:
                parts.append(f"tagi: {', '.join(def_tags)}")
            if def_tier:
                parts.append(f"Tier {def_tier}")
            base_lbl = self._summary_lbl.text().split(" · domyślne przy imporcie:")[0]
            self._summary_lbl.setText(f"{base_lbl} · domyślne przy imporcie: {', '.join(parts)}")

    def restore_last_imported_text(self) -> None:
        if self._last_imported_text:
            self._input_edit.setPlainText(self._last_imported_text)
            self.refresh_preview()

    def _apply_defaults_without_losing_edits(self) -> None:
        if not self._parsed_entries:
            return
        def_kind = str(self._default_kind_combo.currentData() or "").strip()
        def_vol = self._default_vol_edit.text().strip()
        def_price = self._default_price_edit.text().strip()
        orig_pairs = getattr(self, "_orig_kind_vol", [])
        orig_prices = getattr(self, "_orig_price", [])
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            for row, entry in enumerate(self._parsed_entries):
                orig_k, orig_v = orig_pairs[row] if row < len(orig_pairs) else (entry.extracted_kind, entry.extracted_volume)
                orig_p = orig_prices[row] if row < len(orig_prices) else entry.extracted_price
                entry.extracted_kind = "" if (row, "kind") in self._cleared_fields else (orig_k or def_kind)
                entry.extracted_volume = "" if (row, "vol") in self._cleared_fields else (orig_v or def_vol)
                entry.extracted_price = "" if (row, "price") in self._cleared_fields else (orig_p or def_price)
                if (vol_item := self._table.item(row, 1)) is not None:
                    vol_item.setText(entry.extracted_volume)
                if (kind_item := self._table.item(row, 2)) is not None:
                    kind_item.setText(entry.extracted_kind)
                if (price_item := self._table.item(row, 5)) is not None:
                    price_item.setText(entry.extracted_price)
        finally:
            self._table.setUpdatesEnabled(True)
            self._updating_table = False
        self._recompute_statuses_in_table()

    def default_batch_tags(self) -> list[str]:
        raw = self._default_tags_edit.text().strip() if hasattr(self, "_default_tags_edit") else ""
        return [t.strip() for t in raw.split(",") if t.strip()]

    def default_batch_tier(self) -> str:
        return str(self._default_tier_combo.currentData() or "") if hasattr(self, "_default_tier_combo") else ""

    def _on_import_clicked(self) -> None:
        if self._preview_timer.isActive():
            self._preview_timer.stop()
            if not self._has_manual_edits:
                self.refresh_preview()
        skip_dups = self._chk_skip_dups.isChecked()
        to_add: list[CleanedPerfumeEntry] = []
        for row, entry in enumerate(self._parsed_entries):
            override = self._row_override_checked.get(row)
            if override is False:
                continue
            if override is None and skip_dups and row < len(self._dup_flags) and self._dup_flags[row]:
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
        raw_backup = self._input_edit.toPlainText()
        if target_list == "shop" and self._get_shops is not None:
            data = self._shop_combo.currentData()
            target_shop_id: int | None = None
            new_shop_name = ""
            if data == NEW_SHOP_SENTINEL:
                raw_name = self._new_shop_edit.text().strip()
                clean_name, err_msg = validate_new_shop_name(raw_name, self._shops_snapshot, allow_empty=False)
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
            self._last_imported_text = raw_backup
            self._btn_restore_last.setVisible(bool(self._last_imported_text.strip()))
            self.importToShopRequested.emit(to_add, auto_enrich, target_shop_id, new_shop_name)
            self._new_shop_edit.clear()
        else:
            self._last_imported_text = raw_backup
            self._btn_restore_last.setVisible(bool(self._last_imported_text.strip()))
            self.importRequested.emit(to_add, target_list, auto_enrich)
        self._input_edit.clear()
        self.refresh_preview()
