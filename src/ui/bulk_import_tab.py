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

from src.collection_filter import normalize_search_text, parse_search_query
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
        self._drop_undo_state = None
        if hasattr(self, "_btn_undo_drop"):
            self._btn_undo_drop.hide()
        if hasattr(self, "_manual_edits_warn_lbl"):
            self._manual_edits_warn_lbl.hide()
        if hasattr(self, "_btn_reparse_force"):
            self._btn_reparse_force.hide()
        self._btn_restore_last.hide()
        self._target_combo.setCurrentIndex(0)
        self._default_kind_combo.setCurrentIndex(0)
        self._default_vol_edit.clear()
        self._default_price_edit.clear()
        if hasattr(self, "_default_tags_edit"):
            self._default_tags_edit.clear()
        if hasattr(self, "_default_tier_combo"):
            self._default_tier_combo.setCurrentIndex(0)
        if hasattr(self, "_preview_search"):
            self._preview_search.blockSignals(True)
            self._preview_search.clear()
            self._preview_search.blockSignals(False)
        self._chk_skip_dups.setChecked(True)
        self._chk_auto_enrich.setChecked(True)
        self._sync_shop_picker(prefer_active=True)
        self._p100_sort_asc = True
        if hasattr(self, "_table"):
            self._table.horizontalHeader().setSortIndicatorShown(False)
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
        self._default_tags_edit.textChanged.connect(self._update_defaults_summary_label)
        self._default_tier_combo = QComboBox()
        self._default_tier_combo.addItem("Tier: brak", "")
        for t_code in ("S", "A", "B", "C", "D"):
            self._default_tier_combo.addItem(f"Tier {t_code}", t_code)
        self._default_tier_combo.currentIndexChanged.connect(self._update_defaults_summary_label)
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

        dup_row = QHBoxLayout()
        dup_lbl = QLabel("Duplikaty:")
        dup_lbl.setProperty("muted", True)
        self._dup_mode_combo = QComboBox()
        self._dup_mode_combo.addItem("Pomiń istniejące", "skip")
        self._dup_mode_combo.addItem("Uzupełnij puste pola (cena/poj./forma/linki)", "merge_empty")
        self._dup_mode_combo.addItem("Dodaj jako kopie", "duplicate")
        self._dup_mode_combo.currentIndexChanged.connect(self._on_dup_mode_combo_changed)
        self._chk_skip_dups = QCheckBox("Pomiń perfumy, które już są na docelowej liście")
        self._chk_skip_dups.setChecked(True)
        self._chk_skip_dups.hide()
        self._chk_skip_dups.toggled.connect(self._sync_dup_combo_from_chk)
        dup_row.addWidget(dup_lbl)
        dup_row.addWidget(self._dup_mode_combo, 1)
        ll.addLayout(dup_row)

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
        btn_drop_selected = QPushButton("🗑 Usuń zaznaczone")
        btn_drop_selected.setToolTip("Usuwa zaznaczone wiersze z tabeli podglądu (klawisz Delete)")
        btn_drop_selected.clicked.connect(self._remove_selected_preview_rows)
        btn_drop_unchecked = QPushButton("🗑 Usuń odznaczone")
        btn_drop_unchecked.setToolTip("Usuwa odznaczone wiersze z tabeli podglądu")
        btn_drop_unchecked.clicked.connect(self._remove_unchecked_rows)
        self._btn_undo_drop = QPushButton("↩ Cofnij usunięcie")
        self._btn_undo_drop.setToolTip("Przywraca ostatnio usunięte wiersze z podglądu (Ctrl+Z)")
        self._btn_undo_drop.clicked.connect(self._undo_remove_unchecked_rows)
        self._btn_undo_drop.hide()
        self._preview_search = QLineEdit()
        self._preview_search.setClearButtonEnabled(True)
        self._preview_search.setPlaceholderText("🔎 Filtruj podgląd...")
        self._preview_search.setMaximumWidth(200)
        self._preview_search.textChanged.connect(self._apply_preview_search_filter)
        self._btn_restore_last = QPushButton("↩ Przywróć ostatnią listę")
        self._btn_restore_last.setToolTip("Przywraca ostatnio wklejoną listę sprzed importu")
        self._btn_restore_last.clicked.connect(self.restore_last_imported_text)
        self._btn_restore_last.hide()
        sel_bar.addWidget(btn_all)
        sel_bar.addWidget(btn_none)
        sel_bar.addWidget(btn_only_new)
        sel_bar.addWidget(btn_drop_selected)
        sel_bar.addWidget(btn_drop_unchecked)
        sel_bar.addWidget(self._btn_undo_drop)
        sel_bar.addWidget(self._preview_search)
        sel_bar.addStretch()
        sel_bar.addWidget(self._btn_restore_last)
        rl.addLayout(sel_bar)

        self._table = QTableWidget(0, 7)
        self._table.setHorizontalHeaderLabels(["Oczyszczona nazwa", "Pojemność", "Forma", "Status", "Surowy wpis", "Cena", "zł/100ml"])
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionsClickable(True)
        hdr.sectionClicked.connect(self._on_preview_header_clicked)
        self._p100_sort_asc = True
        self._preview_sort_asc: dict[int, bool] = {}
        self._table.itemChanged.connect(self._on_table_item_changed)
        self._table.setItemDelegateForColumn(2, _ItemKindDelegate(self._table))
        from PySide6.QtGui import QKeySequence, QShortcut  # noqa: PLC0415

        QShortcut(
            QKeySequence("Delete"),
            self._table,
            activated=self._remove_selected_preview_rows,
            context=Qt.ShortcutContext.WidgetShortcut,
        )
        undo_drop_sc = QShortcut(
            QKeySequence.StandardKey.Undo,
            self._table,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )

        def _on_preview_undo_shortcut() -> None:
            fw = QApplication.focusWidget()
            if fw is getattr(self, "_input_edit", None) or fw is getattr(self, "_preview_search", None):
                return
            if self._drop_undo_state is not None:
                self._undo_remove_unchecked_rows()

        undo_drop_sc.activated.connect(_on_preview_undo_shortcut)
        self._row_override_checked: dict[int, bool] = {}
        self._drop_undo_state: dict[str, object] | None = None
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
        self._defaults_status_lbl = set_plain_text_format(QLabel(""))
        self._defaults_status_lbl.setProperty("muted", True)
        self._defaults_status_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._defaults_status_lbl.hide()
        bottom_bar.addWidget(self._defaults_status_lbl, 1)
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
        self._row_override_checked.clear()
        self._sync_shop_picker(prefer_active=True)
        # Przelicz wyłącznie duplikaty/statusy, aby nie utracić ręcznych edycji nazw w tabeli
        self._recompute_statuses_in_table()

    def _on_shop_choice_changed(self) -> None:
        self._row_override_checked.clear()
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
            raw_bytes = Path(path).read_bytes()
            try:
                content = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                content = raw_bytes.decode("cp1250", errors="replace")
        except OSError as exc:
            show_plain_message(self, "Błąd odczytu pliku", str(exc), icon=QMessageBox.Icon.Warning)
            return
        self._input_edit.setPlainText(content)

    def _clear_input_with_backup(self) -> None:
        raw = self._input_edit.toPlainText()
        if self._has_manual_edits and self._parsed_entries:
            reply = show_plain_message(
                self,
                "Wyczyścić ręczne poprawki?",
                "W tabeli znajdują się ręczne poprawki. Wyczyścić listę mimo to?\n(Surowy tekst pozostanie pod „↩ Przywróć ostatnią listę”.)",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        if raw.strip():
            self._last_imported_text = raw
            self._btn_restore_last.show()
        self._has_manual_edits = False
        self._drop_undo_state = None
        if hasattr(self, "_btn_undo_drop"):
            self._btn_undo_drop.hide()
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
        self._drop_undo_state = None
        if hasattr(self, "_btn_undo_drop"):
            self._btn_undo_drop.hide()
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

                self._set_preview_p100_cell(row, entry)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)

        self._recompute_statuses_in_table()
        self._apply_preview_search_filter()

    @staticmethod
    def _compute_entry_p100(entry: CleanedPerfumeEntry) -> float | None:
        from src.models import parse_price_pln, parse_volume_ml  # noqa: PLC0415

        vol = parse_volume_ml(entry.extracted_volume or "")
        pr = parse_price_pln(entry.extracted_price or "")
        if vol and vol > 0 and pr is not None and pr > 0:
            return (float(pr) / float(vol)) * 100.0
        return None

    def _set_preview_p100_cell(self, row: int, entry: CleanedPerfumeEntry) -> None:
        p100 = self._compute_entry_p100(entry)
        item_p100 = QTableWidgetItem(f"{p100:.0f} zł" if p100 is not None else "—")
        item_p100.setData(Qt.ItemDataRole.UserRole, float(p100) if p100 is not None else float("inf"))
        item_p100.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item_p100.setFlags(item_p100.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self._table.setItem(row, 6, item_p100)

    def _on_preview_header_clicked(self, col: int) -> None:
        if not (0 <= col <= 6) or not self._parsed_entries:
            return
        from src.models import parse_price_pln, parse_volume_ml  # noqa: PLC0415

        sort_map = getattr(self, "_preview_sort_asc", None)
        if not isinstance(sort_map, dict):
            sort_map = {}
            self._preview_sort_asc = sort_map
        asc = self._p100_sort_asc if col == 6 else sort_map.get(col, True)
        if col == 6:
            self._p100_sort_asc = not asc
        sort_map[col] = not asc

        def _sort_key(r: int):
            ent = self._parsed_entries[r]
            if col == 0:
                val = (self._table.item(r, 0).text() if self._table.item(r, 0) else ent.clean_name).strip().casefold()
                return (not val, val)
            if col == 1:
                txt = self._table.item(r, 1).text().strip() if self._table.item(r, 1) else ent.extracted_volume
                ml = parse_volume_ml("" if txt == "—" else txt)
                return (ml is None, ml if (asc and ml is not None) else (-(ml or 0.0) if ml is not None else 0.0))
            if col == 2:
                val = (self._table.item(r, 2).text() if self._table.item(r, 2) else ent.extracted_kind).strip().casefold()
                val = "" if val == "—" else val
                return (not val, val)
            if col == 3:
                val = (self._table.item(r, 3).text() if self._table.item(r, 3) else "").strip().casefold()
                return (not val, val)
            if col == 4:
                val = (ent.raw_line or "").strip().casefold()
                return (not val, val)
            if col == 5:
                txt = self._table.item(r, 5).text().strip() if self._table.item(r, 5) else ent.extracted_price
                pr = parse_price_pln("" if txt == "—" else txt)
                return (pr is None, pr if (asc and pr is not None) else (-(pr or 0.0) if pr is not None else 0.0))
            rate = self._compute_entry_p100(ent)
            return (rate is None, rate if (asc and rate is not None) else (-(rate or 0.0) if rate is not None else 0.0))

        order = list(range(len(self._parsed_entries)))
        if col in (1, 5, 6):
            order.sort(key=_sort_key)
        else:
            non_empty = [r for r in order if not _sort_key(r)[0]]
            empties = [r for r in order if _sort_key(r)[0]]
            non_empty.sort(key=lambda r: _sort_key(r)[1], reverse=not asc)
            order = non_empty + empties
        texts_now = [
            (
                self._table.item(r, 0).text() if self._table.item(r, 0) else "",
                self._table.item(r, 1).text() if self._table.item(r, 1) else "",
                self._table.item(r, 2).text() if self._table.item(r, 2) else "",
                self._table.item(r, 5).text() if self._table.item(r, 5) else "",
                self._table.item(r, 0).checkState() if self._table.item(r, 0) else Qt.CheckState.Checked,
            )
            for r in order
        ]
        old_cleared = set(self._cleared_fields)
        old_overrides = dict(self._row_override_checked)
        self._parsed_entries = [self._parsed_entries[r] for r in order]
        self._orig_kind_vol = [self._orig_kind_vol[r] for r in order if r < len(self._orig_kind_vol)]
        self._orig_price = [self._orig_price[r] for r in order if r < len(self._orig_price)]
        new_cleared: set[tuple[int, str]] = set()
        new_overrides: dict[int, bool] = {}
        for new_r, old_r in enumerate(order):
            for col_key in ("vol", "kind", "price"):
                if (old_r, col_key) in old_cleared:
                    new_cleared.add((new_r, col_key))
            if old_r in old_overrides:
                new_overrides[new_r] = old_overrides[old_r]
        self._cleared_fields = new_cleared
        self._row_override_checked = new_overrides
        self._rebuild_preview_rows_from_state(saved_texts=texts_now)
        self._table.horizontalHeader().setSortIndicator(
            col, Qt.SortOrder.AscendingOrder if asc else Qt.SortOrder.DescendingOrder
        )
        self._recompute_statuses_in_table()
        self._apply_preview_search_filter()

    def _capture_preview_backup(self) -> dict[str, object]:
        return {
            "entries": list(self._parsed_entries),
            "orig_kv": list(self._orig_kind_vol),
            "orig_pr": list(self._orig_price),
            "cleared": set(self._cleared_fields),
            "overrides": dict(self._row_override_checked),
            "texts": [
                (
                    self._table.item(r, 0).text() if self._table.item(r, 0) else "",
                    self._table.item(r, 1).text() if self._table.item(r, 1) else "",
                    self._table.item(r, 2).text() if self._table.item(r, 2) else "",
                    self._table.item(r, 5).text() if self._table.item(r, 5) else "",
                    self._table.item(r, 0).checkState() if self._table.item(r, 0) else Qt.CheckState.Checked,
                )
                for r in range(len(self._parsed_entries))
            ],
        }

    def _remove_selected_preview_rows(self) -> None:
        if not self._parsed_entries:
            return
        sm = self._table.selectionModel()
        rows = sorted({idx.row() for idx in sm.selectedIndexes() if not self._table.isRowHidden(idx.row())}) if sm else []
        if not rows:
            cur = self._table.currentRow()
            if cur >= 0 and not self._table.isRowHidden(cur):
                rows = [cur]
        if not rows:
            return
        drop_set = set(rows)
        self._drop_undo_state = self._capture_preview_backup()
        if hasattr(self, "_btn_undo_drop"):
            self._btn_undo_drop.show()
        kept_entries: list[CleanedPerfumeEntry] = []
        kept_kv: list[tuple[str, str]] = []
        kept_pr: list[str] = []
        new_cleared: set[tuple[int, str]] = set()
        new_overrides: dict[int, bool] = {}
        for row, entry in enumerate(self._parsed_entries):
            if row in drop_set:
                continue
            new_idx = len(kept_entries)
            for col_key in ("vol", "kind", "price"):
                if (row, col_key) in self._cleared_fields:
                    new_cleared.add((new_idx, col_key))
            if row in self._row_override_checked:
                new_overrides[new_idx] = self._row_override_checked[row]
            kept_entries.append(entry)
            kept_kv.append(self._orig_kind_vol[row] if row < len(self._orig_kind_vol) else (entry.extracted_kind, entry.extracted_volume))
            kept_pr.append(self._orig_price[row] if row < len(self._orig_price) else entry.extracted_price)
        self._parsed_entries = kept_entries
        self._orig_kind_vol = kept_kv
        self._orig_price = kept_pr
        self._cleared_fields = new_cleared
        self._row_override_checked = new_overrides
        self._rebuild_preview_rows_from_state()
        self._recompute_statuses_in_table()
        self._apply_preview_search_filter()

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
            self._updating_table = True
            try:
                self._set_preview_p100_cell(row, entry)
            finally:
                self._updating_table = False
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
            self._updating_table = True
            try:
                self._set_preview_p100_cell(row, entry)
            finally:
                self._updating_table = False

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
                is_internal_dup = False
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
                        is_internal_dup = True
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
                elif is_dup and self.duplicate_mode() == "skip":
                    should_import = False
                    dup_count += 1
                elif is_dup and self.duplicate_mode() == "merge_empty":
                    if is_internal_dup:
                        should_import = False
                        dup_count += 1
                    else:
                        should_import = True
                        ready_count += 1
                        status_text = status_text.replace("Już istnieje", "Uzupełni puste")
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

        self._update_import_action_counts()

    def _update_import_action_counts(self) -> None:
        target_list = str(self._target_combo.currentData() or "owned")
        label_target = (
            "Kolekcji"
            if target_list == "owned"
            else ("Listy Życzeń" if target_list == "wishlist" else "Oferty sklepu")
        )
        visible_checked = 0
        visible_total = 0
        skipped_dups = 0
        empty_count = 0
        for row, entry in enumerate(self._parsed_entries):
            hidden = self._table.isRowHidden(row)
            name = entry.clean_name.strip()
            if not name:
                empty_count += 1
                continue
            it0 = self._table.item(row, 0)
            is_checked = it0 is not None and it0.checkState() == Qt.CheckState.Checked
            if not hidden:
                visible_total += 1
                if is_checked:
                    visible_checked += 1
                else:
                    skipped_dups += 1
        self._btn_import.setText(f"＋ Dodaj do {label_target} ({visible_checked})")
        self._btn_import.setEnabled(visible_checked > 0)
        if hasattr(self, "_btn_overwrite_defaults"):
            self._btn_overwrite_defaults.setText(f"Zastosuj do zazn. ({visible_checked})")
            self._btn_overwrite_defaults.setEnabled(visible_checked > 0)
        if not self._parsed_entries:
            self._summary_lbl.setText("Wklej listę po lewej")
        else:
            empty_part = f" | Puste: {empty_count}" if empty_count else ""
            filt_part = f" (widoczne: {visible_total}/{len(self._parsed_entries)})" if visible_total != len(self._parsed_entries) - empty_count else ""
            self._summary_lbl.setText(
                f"Rozpoznano: {len(self._parsed_entries)}{filt_part} | Do dodania: {visible_checked} | "
                f"Odznaczone/pominięte: {skipped_dups}{empty_part}"
            )

    def _set_all_checked(self, checked: bool) -> None:
        if not self._parsed_entries:
            return
        for row, entry in enumerate(self._parsed_entries):
            if self._table.isRowHidden(row):
                continue
            if entry.clean_name.strip():
                self._row_override_checked[row] = bool(checked)
        self._recompute_statuses_in_table()

    def _check_only_new(self) -> None:
        if not self._parsed_entries:
            return
        for row, entry in enumerate(self._parsed_entries):
            if self._table.isRowHidden(row):
                continue
            is_dup = row < len(self._dup_flags) and self._dup_flags[row]
            self._row_override_checked[row] = bool(entry.clean_name.strip()) and (not is_dup)
        self._recompute_statuses_in_table()

    def duplicate_mode(self) -> str:
        return str(self._dup_mode_combo.currentData() or "skip") if hasattr(self, "_dup_mode_combo") else ("skip" if self._chk_skip_dups.isChecked() else "duplicate")

    def _on_dup_mode_combo_changed(self) -> None:
        mode = self.duplicate_mode()
        self._row_override_checked.clear()
        self._chk_skip_dups.blockSignals(True)
        self._chk_skip_dups.setChecked(mode == "skip")
        self._chk_skip_dups.blockSignals(False)
        self._recompute_statuses_in_table()

    def _sync_dup_combo_from_chk(self, checked: bool) -> None:
        if hasattr(self, "_dup_mode_combo"):
            target = "skip" if checked else "duplicate"
            idx = self._dup_mode_combo.findData(target)
            if idx >= 0:
                self._dup_mode_combo.blockSignals(True)
                self._dup_mode_combo.setCurrentIndex(idx)
                self._dup_mode_combo.blockSignals(False)
        self._recompute_statuses_in_table()

    def _update_defaults_summary_label(self) -> None:
        if not hasattr(self, "_defaults_status_lbl"):
            return
        tags = self.default_batch_tags()
        tier = self.default_batch_tier()
        parts: list[str] = []
        if tier:
            parts.append(f"Tier {tier}")
        if tags:
            parts.append(f"tagi: {', '.join(tags)}")
        if parts:
            self._defaults_status_lbl.setText("Domyślnie dla nowych pozycji: " + " · ".join(parts))
            self._defaults_status_lbl.show()
        else:
            self._defaults_status_lbl.hide()

    def _apply_preview_search_filter(self) -> None:
        if not hasattr(self, "_preview_search"):
            return
        inc, exc = parse_search_query(self._preview_search.text())
        for row, entry in enumerate(self._parsed_entries):
            if not inc and not exc:
                self._table.setRowHidden(row, False)
                continue
            hay = normalize_search_text(
                f"{entry.clean_name} {entry.extracted_volume} {entry.extracted_kind} {entry.extracted_price} {entry.raw_line}"
            )
            hide = any(tok not in hay for tok in inc) or any(tok in hay for tok in exc)
            self._table.setRowHidden(row, hide)
        self._update_import_action_counts()

    def _remove_unchecked_rows(self) -> None:
        if not self._parsed_entries:
            return
        backup = self._capture_preview_backup()
        kept_entries: list[CleanedPerfumeEntry] = []
        kept_kv: list[tuple[str, str]] = []
        kept_pr: list[str] = []
        new_cleared: set[tuple[int, str]] = set()
        new_overrides: dict[int, bool] = {}
        for row, entry in enumerate(self._parsed_entries):
            it0 = self._table.item(row, 0)
            is_hidden = self._table.isRowHidden(row)
            if is_hidden or (it0 is not None and it0.checkState() == Qt.CheckState.Checked):
                new_idx = len(kept_entries)
                for col_key in ("vol", "kind", "price"):
                    if (row, col_key) in self._cleared_fields:
                        new_cleared.add((new_idx, col_key))
                if row in self._row_override_checked:
                    new_overrides[new_idx] = self._row_override_checked[row]
                kept_entries.append(entry)
                if row < len(self._orig_kind_vol):
                    kept_kv.append(self._orig_kind_vol[row])
                else:
                    kept_kv.append((entry.extracted_kind, entry.extracted_volume))
                kept_pr.append(self._orig_price[row] if row < len(self._orig_price) else entry.extracted_price)
        if len(kept_entries) == len(self._parsed_entries):
            return
        self._drop_undo_state = backup
        if hasattr(self, "_btn_undo_drop"):
            self._btn_undo_drop.show()
        self._parsed_entries = kept_entries
        self._orig_kind_vol = kept_kv
        self._orig_price = kept_pr
        self._cleared_fields = new_cleared
        self._row_override_checked = new_overrides
        self._rebuild_preview_rows_from_state()
        self._recompute_statuses_in_table()
        self._apply_preview_search_filter()

    def _undo_remove_unchecked_rows(self) -> None:
        st = getattr(self, "_drop_undo_state", None)
        if not st:
            return
        self._drop_undo_state = None
        if hasattr(self, "_btn_undo_drop"):
            self._btn_undo_drop.hide()
        self._parsed_entries = list(st["entries"])  # type: ignore[arg-type]
        self._orig_kind_vol = list(st["orig_kv"])  # type: ignore[arg-type]
        self._orig_price = list(st["orig_pr"])  # type: ignore[arg-type]
        self._cleared_fields = set(st["cleared"])  # type: ignore[arg-type]
        self._row_override_checked = dict(st["overrides"])  # type: ignore[arg-type]
        self._rebuild_preview_rows_from_state(saved_texts=st["texts"])  # type: ignore[arg-type]
        self._recompute_statuses_in_table()
        self._apply_preview_search_filter()

    def _rebuild_preview_rows_from_state(self, *, saved_texts=None) -> None:
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            self._table.setRowCount(len(self._parsed_entries))
            for row, entry in enumerate(self._parsed_entries):
                t0, t1, t2, t5, cs = (
                    saved_texts[row]
                    if (saved_texts is not None and row < len(saved_texts))
                    else (entry.clean_name, entry.extracted_volume, entry.extracted_kind, entry.extracted_price, Qt.CheckState.Checked)
                )
                item_name = QTableWidgetItem(t0)
                item_name.setFlags(item_name.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item_name.setCheckState(cs)
                self._table.setItem(row, 0, item_name)
                self._table.setItem(row, 1, QTableWidgetItem(t1))
                self._table.setItem(row, 2, QTableWidgetItem(t2))
                item_status = QTableWidgetItem("")
                item_status.setFlags(item_status.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 3, item_status)
                item_raw = QTableWidgetItem(entry.raw_line)
                item_raw.setFlags(item_raw.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row, 4, item_raw)
                self._table.setItem(row, 5, QTableWidgetItem(t5))
                self._set_preview_p100_cell(row, entry)
        finally:
            self._updating_table = False
            self._table.setUpdatesEnabled(True)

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
        touched_any = False
        self._updating_table = True
        self._table.setUpdatesEnabled(False)
        try:
            for row, entry in enumerate(self._parsed_entries):
                if self._table.isRowHidden(row):
                    continue
                it0 = self._table.item(row, 0)
                if it0 is None or it0.checkState() != Qt.CheckState.Checked:
                    continue
                if def_vol:
                    entry.extracted_volume = def_vol
                    self._cleared_fields.discard((row, "vol"))
                    if row < len(self._orig_kind_vol):
                        ok, _ov = self._orig_kind_vol[row]
                        self._orig_kind_vol[row] = (ok, def_vol)
                    if (it1 := self._table.item(row, 1)) is not None:
                        it1.setText(def_vol)
                    touched_any = True
                if def_kind:
                    entry.extracted_kind = def_kind
                    self._cleared_fields.discard((row, "kind"))
                    if row < len(self._orig_kind_vol):
                        _ok, ov = self._orig_kind_vol[row]
                        self._orig_kind_vol[row] = (def_kind, ov)
                    if (it2 := self._table.item(row, 2)) is not None:
                        it2.setText(def_kind)
                    touched_any = True
                if def_price:
                    entry.extracted_price = def_price
                    self._cleared_fields.discard((row, "price"))
                    if row < len(self._orig_price):
                        self._orig_price[row] = def_price
                    if (it5 := self._table.item(row, 5)) is not None:
                        it5.setText(def_price)
                    touched_any = True
                if def_vol or def_price:
                    self._set_preview_p100_cell(row, entry)
        finally:
            self._table.setUpdatesEnabled(True)
            self._updating_table = False
        if touched_any:
            self._has_manual_edits = True
        if def_tags or def_tier:
            parts: list[str] = []
            if def_tags:
                parts.append(f"tagi: {', '.join(def_tags)}")
            if def_tier:
                parts.append(f"Tier {def_tier}")
            base_lbl = self._summary_lbl.text().split(" · domyślne przy imporcie:")[0]
            self._summary_lbl.setText(f"{base_lbl} · domyślne przy imporcie: {', '.join(parts)}")

    def restore_last_imported_text(self) -> None:
        if not self._last_imported_text:
            return
        if self._has_manual_edits and self._parsed_entries:
            reply = show_plain_message(
                self,
                "Nadpisać ręczne poprawki?",
                "Przywrócenie ostatnio importowanej listy zastąpi bieżące ręczne poprawki w tabeli.\nKontynuować?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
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
                self._set_preview_p100_cell(row, entry)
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
        to_add: list[CleanedPerfumeEntry] = []
        for row, entry in enumerate(self._parsed_entries):
            if self._table.isRowHidden(row):
                continue
            cell = self._table.item(row, 0)
            if cell is not None and cell.checkState() != Qt.CheckState.Checked:
                continue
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
        hidden_checked_count = 0
        if hasattr(self, "_preview_search") and self._preview_search.text().strip():
            for row, entry in enumerate(self._parsed_entries):
                if not self._table.isRowHidden(row):
                    continue
                cell_h = self._table.item(row, 0)
                if cell_h is not None and cell_h.checkState() != Qt.CheckState.Checked:
                    continue
                name_h = cell_h.text().strip() if cell_h else entry.clean_name.strip()
                if not name_h:
                    continue
                hidden_checked_count += 1
        keep_hidden_raw_lines: list[str] = []
        if hidden_checked_count > 0:
            reply = show_plain_message(
                self,
                "Ukryte pozycje w filtrze",
                f"Aktywny filtr ukrywa {hidden_checked_count} gotowych do importu pozycji.\n\n"
                "• Tak — importuj tylko widoczne i zostaw ukryte zaznaczone w polu tekstowym\n"
                "• Nie — importuj tylko widoczne i wyczyść całe pole\n"
                "• Anuluj — wróć bez importowania",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                default_button=QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Cancel:
                return
            if reply == QMessageBox.StandardButton.Yes:
                for row, entry in enumerate(self._parsed_entries):
                    if not self._table.isRowHidden(row):
                        continue
                    cell_h = self._table.item(row, 0)
                    if cell_h is not None and cell_h.checkState() != Qt.CheckState.Checked:
                        continue
                    edited_h = cell_h.text().strip() if cell_h else entry.clean_name.strip()
                    if not edited_h:
                        continue
                    parts_h = [edited_h]
                    if entry.extracted_volume:
                        parts_h.append(entry.extracted_volume)
                    if entry.extracted_kind:
                        parts_h.append(entry.extracted_kind)
                    if entry.extracted_price:
                        parts_h.append(entry.extracted_price)
                    keep_hidden_raw_lines.append(" ".join(parts_h))

        self._last_imported_text = raw_backup
        self._btn_restore_last.setVisible(bool(self._last_imported_text.strip()))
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
            self.importToShopRequested.emit(to_add, auto_enrich, target_shop_id, new_shop_name)
            self._new_shop_edit.clear()
        else:
            self.importRequested.emit(to_add, target_list, auto_enrich)
        self._drop_undo_state = None
        if hasattr(self, "_btn_undo_drop"):
            self._btn_undo_drop.hide()
        if hasattr(self, "_preview_search"):
            self._preview_search.blockSignals(True)
            self._preview_search.clear()
            self._preview_search.blockSignals(False)
        self._default_kind_combo.setCurrentIndex(0)
        self._default_vol_edit.clear()
        self._default_price_edit.clear()
        if hasattr(self, "_default_tags_edit"):
            self._default_tags_edit.clear()
        if hasattr(self, "_default_tier_combo"):
            self._default_tier_combo.setCurrentIndex(0)
        self._input_edit.setPlainText("\n".join(keep_hidden_raw_lines))
        self.refresh_preview()
