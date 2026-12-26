"""Zakładka Eksportu (.json, .txt, .csv, .md, .xlsx) oraz Importu kopii zapasowej JSON."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from pathlib import Path

from PySide6.QtCore import QMetaMethod, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.exporter import (
    ALL_JSON_EXPORT_FIELDS,
    COMPACT_JSON_EXPORT_FIELDS,
    JSON_EXPORT_FIELD_SPECS,
    PUBLIC_JSON_EXPORT_FIELDS,
    UI_DEFAULT_JSON_EXPORT_FIELDS,
    XLSX_COLUMNS,
    export_csv,
    export_json,
    export_markdown,
    export_txt,
    import_from_json_archive,
    save_export,
)
from src.models import VALID_LIST_TYPES, Perfume, Shop
from src.profiles import sanitize_profile_slug
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import FlowLayout, escape_qt_mnemonic, set_plain_text_format, show_plain_message

MAX_PREVIEW_CHARS = 150_000
_SCOPE_SLUGS: dict[str, str] = {
    "owned": "kolekcja",
    "wishlist": "zyczenia",
    "shop": "sklep",
}


class ExportTab(QWidget):
    """Centrum eksportu nazw, rankingu i pełnych danych oraz importu kopii JSON."""

    importPerfumesFromBackup = Signal(list)  # list[Perfume] (kompatybilność wsteczna)
    importPerfumesFromBackupWithMeta = Signal(list, str)  # list[Perfume], source_profile_name
    importExtrasFromBackup = Signal(list, list)  # raw_ranking_sessions, raw_perfume_notes
    importBackupArchiveRequested = Signal(list, str, list, list, list)  # perfumes, profile, sessions, notes, shops
    backupDatabaseRequested = Signal(str)  # destination .db path
    restoreDatabaseRequested = Signal(str)  # source .db/.bak path
    pocketCompanionRequested = Signal()
    calendarExportRequested = Signal()
    tabularImportRequested = Signal()
    decantLabelsRequested = Signal()
    toastRequested = Signal(str)
    toastActionRequested = Signal(str, str, object)  # msg, action_label, callback

    def __init__(
        self,
        get_perfumes_cb: Callable[[str | None], list[Perfume]],
        get_profile_name_cb: Callable[[], str] | None = None,
        get_shops_cb: Callable[[], list[Shop]] | None = None,
        *,
        get_profile_id_cb: Callable[[], int | None] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        get_ranking_sessions_cb: Callable[[], list[object]] | None = None,
        get_perfume_notes_cb: Callable[[], list[object]] | None = None,
        get_wear_weather_map_cb: Callable[[], dict[int, object]] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._get_perfumes = get_perfumes_cb
        self._get_profile_name = get_profile_name_cb or (lambda: "")
        self._get_profile_id = get_profile_id_cb
        self._get_shops = get_shops_cb
        self._get_setting = get_setting_cb
        self._set_setting = set_setting_cb
        self._get_ranking_sessions = get_ranking_sessions_cb
        self._get_perfume_notes = get_perfume_notes_cb
        self._get_wear_weather_map = get_wear_weather_map_cb
        self._toast_action_enabled = False
        self._loading_prefs = False
        self._shops_snapshot: list[Shop] = []
        self._custom_scope_items: list[Perfume] | None = None
        self._custom_scope_label: str = ""
        self._last_full_text = ""
        self._dirty = True
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self.refresh_preview)
        self._build_ui()
        self.load_saved_prefs()

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        if hasattr(self, "_json_extras_warn_lbl"):
            self._json_extras_warn_lbl.setStyleSheet(
                f"font-size: 11px; font-weight: 600; color: {self._palette.warning}; background: transparent;"
            )

    def reset_for_profile_switch(self) -> None:
        self._preview_timer.stop()
        self._last_full_text = ""
        self._shops_snapshot = []
        self._custom_scope_items = None
        self._custom_scope_label = ""
        if hasattr(self, "_custom_scope_banner"):
            self._custom_scope_banner.hide()
        self._set_scope_controls_enabled(True)
        self._shop_scope_combo.blockSignals(True)
        self._shop_scope_combo.clear()
        self._shop_scope_combo.blockSignals(False)
        self._preview_edit.clear()
        self._preview_search.clear()
        self._find_status_lbl.setText("")
        self._dirty = True
        self.load_saved_prefs()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        title = QLabel("Eksport i Kopia Zapasowa")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Eksportuj same nazwy perfum, swój ułożony ranking albo pełną bazę z linkami Fragrantica, "
            "nutami, akordami, parametrami i notatkami do plików .txt, .json, .csv, .md lub Excel (.xlsx)."
        )
        subtitle.setProperty("muted", True)
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        self._profile_banner = set_plain_text_format(QLabel(""))
        self._profile_banner.setProperty("tone", "accent")
        self._profile_banner.setStyleSheet("font-size: 12px; font-weight: 600; background: transparent;")
        self._profile_banner.hide()
        root.addWidget(self._profile_banner)

        cfg_card = QFrame()
        cfg_card.setProperty("card", "true")
        cl = QVBoxLayout(cfg_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(12)

        scope_row = QHBoxLayout()
        scope_row.setSpacing(14)

        s_lbl = QLabel("Uwzględnij listy:")
        s_lbl.setProperty("muted", True)
        self._chk_owned = QCheckBox("🏆 Moja Kolekcja (0)")
        self._chk_owned.setChecked(True)
        self._chk_owned.toggled.connect(self._on_scope_toggled)

        self._chk_wishlist = QCheckBox("✨ Lista Życzeń (0)")
        self._chk_wishlist.setChecked(False)
        self._chk_wishlist.toggled.connect(self._on_scope_toggled)

        self._chk_shop = QCheckBox("🛒 Sklepy (0)")
        self._chk_shop.setChecked(False)
        self._chk_shop.toggled.connect(self._on_scope_toggled)

        self._shop_scope_combo = QComboBox()
        self._shop_scope_combo.setToolTip("Wybierz wszystkie sklepy lub pojedynczego sprzedawcę do eksportu")
        self._shop_scope_combo.setMinimumWidth(160)
        self._shop_scope_combo.currentIndexChanged.connect(self._on_shop_scope_changed)
        self._shop_scope_combo.hide()

        self._btn_select_all_scopes = QPushButton("Zaznacz wszystkie")
        self._btn_select_all_scopes.setToolTip("Zaznacza Kolekcję, Listę Życzeń i Sklepy naraz (wszystkie sklepy)")
        self._btn_select_all_scopes.clicked.connect(self._on_select_all_scopes)

        self._btn_full_backup = QPushButton("🛡 Pełny backup (wszystkie pola)")
        self._btn_full_backup.setToolTip("Włącza wszystkie 3 listy, wszystkie sklepy, wszystkie pola JSON, Arenę, Dziennik i pogodę")
        self._btn_full_backup.clicked.connect(self._on_full_backup_preset)

        scope_row.addWidget(s_lbl)
        scope_row.addWidget(self._chk_owned)
        scope_row.addWidget(self._chk_wishlist)
        scope_row.addWidget(self._chk_shop)
        scope_row.addWidget(self._shop_scope_combo)
        scope_row.addStretch()
        scope_row.addWidget(self._btn_full_backup)
        scope_row.addWidget(self._btn_select_all_scopes)
        cl.addLayout(scope_row)

        self._custom_scope_banner = QFrame()
        self._custom_scope_banner.setProperty("card", "subtle")
        csb = QHBoxLayout(self._custom_scope_banner)
        csb.setContentsMargins(10, 6, 10, 6)
        csb.setSpacing(8)
        self._custom_scope_lbl = set_plain_text_format(QLabel(""))
        self._custom_scope_lbl.setProperty("tone", "accent")
        self._custom_scope_lbl.setStyleSheet("font-size: 12px; font-weight: 600; background: transparent;")
        btn_clr_scope = QPushButton("✕ Wróć do pełnych list")
        btn_clr_scope.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        btn_clr_scope.clicked.connect(self.clear_custom_scope)
        csb.addWidget(self._custom_scope_lbl, 1)
        csb.addWidget(btn_clr_scope)
        self._custom_scope_banner.hide()
        cl.addWidget(self._custom_scope_banner)

        row1 = QHBoxLayout()
        row1.setSpacing(12)

        f_lbl = QLabel("Format pliku:")
        f_lbl.setProperty("muted", True)
        self._fmt_combo = QComboBox()
        self._fmt_combo.addItem("JSON (.json)", "json")
        self._fmt_combo.addItem("Tekst (.txt)", "txt")
        self._fmt_combo.addItem("CSV dla Excel (.csv)", "csv")
        self._fmt_combo.addItem("Excel (.xlsx)", "xlsx")
        self._fmt_combo.addItem("Markdown (.md)", "md")
        self._fmt_combo.currentIndexChanged.connect(self._on_format_changed)

        t_lbl = QLabel("Szablon:")
        t_lbl.setProperty("muted", True)
        self._tmpl_combo = QComboBox()
        self._tmpl_combo.currentIndexChanged.connect(self._on_template_changed)

        row1.addWidget(f_lbl)
        row1.addWidget(self._fmt_combo, 1)
        row1.addWidget(t_lbl)
        row1.addWidget(self._tmpl_combo, 2)
        cl.addLayout(row1)

        # Panel wyboru pól JSON (checkboxy ON/OFF widoczne dla JSON -> Konfigurowalny / Pełna baza)
        self._json_fields_card = QFrame()
        self._json_fields_card.setProperty("card", "subtle")
        jfl = QVBoxLayout(self._json_fields_card)
        jfl.setContentsMargins(12, 10, 12, 10)
        jfl.setSpacing(8)

        jf_hdr = QHBoxLayout()
        jf_hdr.setSpacing(8)
        self._json_fields_lbl = set_plain_text_format(QLabel(""))
        self._json_fields_lbl.setProperty("muted", True)
        self._json_fields_lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; background: transparent;")

        self._chk_json_omit_empty = QCheckBox("Pomiń puste pola")
        self._chk_json_omit_empty.setToolTip(
            "Ukrywa puste wartości (null, \"\", [], {}) dla mniejszego i czytelniejszego JSON (zachowuje zera liczbowe)."
        )
        self._chk_json_omit_empty.setChecked(False)
        self._chk_json_omit_empty.toggled.connect(self._on_json_options_changed)

        self._chk_json_include_extras = QCheckBox("⚔️ Dołącz Arenę i Dziennik")
        self._chk_json_include_extras.setToolTip(
            "Dołącza historię sesji z Areny Testów, sklepy oraz wpisy Dziennika notatek (z pogodą) do kopii JSON."
        )
        self._extras_explicitly_off = False
        self._chk_json_include_extras.setChecked("metadata_wrapper" in UI_DEFAULT_JSON_EXPORT_FIELDS)
        self._chk_json_include_extras.toggled.connect(self._on_extras_toggled)

        btn_style = "padding: 2px 8px; font-size: 11px;"
        self._btn_jf_default = QPushButton("↺ Domyślne")
        self._btn_jf_default.setStyleSheet(btn_style)
        self._btn_jf_default.setToolTip(
            "Przywraca domyślny zestaw 8 pól (marka, specyfikacja, opis, podobne, akordy, nuty, oceny Fragrantica i Parfumo)"
        )
        self._btn_jf_default.clicked.connect(self.reset_json_export_options_to_defaults)

        btn_jf_all = QPushButton("Wszystkie")
        btn_jf_all.setStyleSheet(btn_style)
        btn_jf_all.setToolTip(
            "Zaznacza wszystkie pola (JSON: perfumy, sklepy, Arena i Dziennik; "
            "Księgę, alerty/historię cen, przepisy layeringu, batche, kapsuły i stragan kopiuje plik .db)"
        )
        btn_jf_all.clicked.connect(
            lambda: self.set_json_export_options(ALL_JSON_EXPORT_FIELDS, omit_empty=False, include_extras=True)
        )

        btn_jf_compact = QPushButton("Kompaktowy")
        btn_jf_compact.setStyleSheet(btn_style)
        btn_jf_compact.setToolTip("Marka, specyfikacja, akordy, nuty, oceny Fragrantica/Parfumo, ceny PerfumeHub i linki bez pustych pól")
        btn_jf_compact.clicked.connect(
            lambda: self.set_json_export_options(COMPACT_JSON_EXPORT_FIELDS, omit_empty=True, include_extras=False)
        )

        btn_jf_public = QPushButton("Bez prywatnych")
        btn_jf_public.setStyleSheet(btn_style)
        btn_jf_public.setToolTip("Ukrywa prywatne notatki, ocenę, Tier, tagi oraz surowy tekst wejściowy")
        btn_jf_public.clicked.connect(
            lambda: self.set_json_export_options(PUBLIC_JSON_EXPORT_FIELDS, omit_empty=False, include_extras=False)
        )

        btn_jf_none = QPushButton("Odznacz")
        btn_jf_none.setStyleSheet(btn_style)
        btn_jf_none.setToolTip("Odznacza wszystkie sekcje — zostaje sama nazwa, aby zaznaczyć tylko wybrane pola")
        btn_jf_none.clicked.connect(lambda: self.set_json_export_options((), omit_empty=False))

        jf_hdr.addWidget(self._json_fields_lbl)
        jf_hdr.addSpacing(6)
        jf_hdr.addWidget(self._chk_json_omit_empty)
        jf_hdr.addWidget(self._chk_json_include_extras)
        jf_hdr.addStretch()
        jf_hdr.addWidget(self._btn_jf_default)
        jf_hdr.addWidget(btn_jf_all)
        jf_hdr.addWidget(btn_jf_compact)
        jf_hdr.addWidget(btn_jf_public)
        jf_hdr.addWidget(btn_jf_none)
        jfl.addLayout(jf_hdr)

        jf_grid = QGridLayout()
        jf_grid.setContentsMargins(0, 0, 0, 0)
        jf_grid.setHorizontalSpacing(14)
        jf_grid.setVerticalSpacing(4)
        self._json_field_checks: dict[str, QCheckBox] = {}
        cols = 3
        for idx, (key, label, tip) in enumerate(JSON_EXPORT_FIELD_SPECS):
            chk = QCheckBox(escape_qt_mnemonic(label))
            chk.setChecked(key in UI_DEFAULT_JSON_EXPORT_FIELDS)
            chk.setToolTip(tip)
            chk.toggled.connect(self._on_json_options_changed)
            self._json_field_checks[key] = chk
            jf_grid.addWidget(chk, idx // cols, idx % cols)
        if "metadata_wrapper" in self._json_field_checks:
            self._json_field_checks["metadata_wrapper"].toggled.connect(self._on_wrapper_field_toggled)
        jfl.addLayout(jf_grid)

        self._json_extras_warn_row = QWidget()
        warn_l = QHBoxLayout(self._json_extras_warn_row)
        warn_l.setContentsMargins(0, 2, 0, 0)
        warn_l.setSpacing(8)
        self._json_extras_warn_lbl = set_plain_text_format(QLabel(""))
        self._json_extras_warn_lbl.setWordWrap(True)
        self._json_extras_warn_lbl.setStyleSheet(
            f"font-size: 11px; font-weight: 600; color: {self._palette.warning}; background: transparent;"
        )
        self._btn_enable_extras_deps = QPushButton("Zaznacz wymagane pola")
        self._btn_enable_extras_deps.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._btn_enable_extras_deps.clicked.connect(self._enable_json_extras_dependencies)
        warn_l.addWidget(self._json_extras_warn_lbl, 1)
        warn_l.addWidget(self._btn_enable_extras_deps)
        self._json_extras_warn_row.hide()
        jfl.addWidget(self._json_extras_warn_row)

        cl.addWidget(self._json_fields_card)
        self._update_json_fields_header()

        # Opcje formatu CSV (widoczne wyłącznie dla CSV)
        self._csv_opts_card = QFrame()
        self._csv_opts_card.setProperty("card", "subtle")
        csv_l = QHBoxLayout(self._csv_opts_card)
        csv_l.setContentsMargins(12, 8, 12, 8)
        csv_l.setSpacing(10)
        init_comma = True if self._get_setting is None else (self._get_setting(self._csv_comma_setting_key(), "1") == "1")
        self._chk_csv_decimal_comma = QCheckBox("Przecinek dziesiętny w CSV (Excel PL)")
        self._chk_csv_decimal_comma.setToolTip(
            "Zapisuje oceny i ceny z przecinkiem (np. 8,5 zamiast 8.5), dzięki czemu polski Excel "
            "rozpoznaje liczby poprawnie zamiast zamieniać je na daty."
        )
        self._chk_csv_decimal_comma.setChecked(init_comma)
        self._chk_csv_decimal_comma.toggled.connect(self._on_csv_options_changed)
        csv_l.addWidget(self._chk_csv_decimal_comma)
        csv_l.addStretch()
        self._csv_opts_card.hide()
        cl.addWidget(self._csv_opts_card)

        btn_row_host = QWidget()
        btn_row_host.setObjectName("ExportBtnRow")
        btn_row_host.setStyleSheet("#ExportBtnRow { background: transparent; }")
        btn_row = FlowLayout(btn_row_host, margin=0, h_spacing=8, v_spacing=6)
        self._btn_save = QPushButton("💾 Zapisz eksport do pliku...")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.clicked.connect(self._on_save)

        self._btn_share_png = QPushButton("🖼️ Karta PNG...")
        self._btn_share_png.setToolTip("Generuje gotową grafikę PNG z okładkami i akordami (zapis do pliku + schowek)")
        self._btn_share_png.clicked.connect(self._on_export_share_png)

        self._btn_copy = QPushButton("📋 Kopiuj pełny eksport do schowka")
        self._btn_copy.clicked.connect(self._on_copy)

        self._btn_import_json = QPushButton("📂 Importuj z pliku JSON...")
        self._btn_import_json.clicked.connect(self._on_import_json)

        self._btn_backup_db = QPushButton("🗄️ Kopia bazy (.db)...")
        self._btn_backup_db.setToolTip("Zapisuje pełną, atomową kopię pliku bazy SQLite (wszystkie profile, Arena, Dziennik)")
        self._btn_backup_db.clicked.connect(self._on_backup_db)

        self._btn_restore_db = QPushButton("📥 Przywróć bazę (.db)...")
        self._btn_restore_db.setToolTip(
            "Przywraca pełną bazę z pliku .db lub .bak (przed podmianą tworzy automatyczną kopię obecnej bazy)"
        )
        self._btn_restore_db.clicked.connect(self._on_restore_db)

        self._btn_pocket = QPushButton("📱 Katalog HTML / Telefon (LAN)...")
        self._btn_pocket.setToolTip("Eksport kieszonkowego katalogu offline .html lub opcjonalny serwer LAN")
        self._btn_pocket.clicked.connect(self.pocketCompanionRequested.emit)

        self._btn_ics = QPushButton("📅 Kalendarz .ics...")
        self._btn_ics.setToolTip("Eksport rotacji lub Dziennika noszenia do pliku iCalendar (.ics)")
        self._btn_ics.clicked.connect(self.calendarExportRequested.emit)

        self._btn_tab_imp = QPushButton("📥 Import CSV/XLSX...")
        self._btn_tab_imp.setToolTip("Kreator importu arkuszy CSV/TSV/XLSX z mapowaniem kolumn")
        self._btn_tab_imp.clicked.connect(self.tabularImportRequested.emit)

        self._btn_labels = QPushButton("🏷 Etykiety PDF/PNG...")
        self._btn_labels.setToolTip("Arkusz A4 etykiet na odlewki i próbki do druku")
        self._btn_labels.clicked.connect(self.decantLabelsRequested.emit)

        for btn in (
            self._btn_save,
            self._btn_share_png,
            self._btn_copy,
            self._btn_pocket,
            self._btn_ics,
            self._btn_labels,
            self._btn_tab_imp,
            self._btn_backup_db,
            self._btn_restore_db,
            self._btn_import_json,
        ):
            btn_row.addWidget(btn)
        cl.addWidget(btn_row_host)

        root.addWidget(cfg_card)

        prev_card = QFrame()
        prev_card.setProperty("card", "true")
        pl = QVBoxLayout(prev_card)
        pl.setContentsMargins(16, 14, 16, 14)
        pl.setSpacing(8)

        ph_row = QHBoxLayout()
        ph_row.setSpacing(8)
        p_hdr = QLabel("Podgląd na żywo")
        p_hdr.setProperty("cardHeader", True)
        self._preview_search = QLineEdit()
        self._preview_search.setPlaceholderText("🔎 Znajdź w podglądzie...")
        self._preview_search.setClearButtonEnabled(True)
        self._preview_search.setMaximumWidth(230)
        self._preview_search.textChanged.connect(lambda _t: self._find_status_lbl.setText(""))
        self._preview_search.returnPressed.connect(self._on_find_in_preview)
        self._btn_find_next = QPushButton("Następne")
        self._btn_find_next.setStyleSheet("padding: 3px 10px; font-size: 11px;")
        self._btn_find_next.setToolTip("Znajdź kolejne wystąpienie wpisanej frazy w podglądzie (Enter)")
        self._btn_find_next.clicked.connect(self._on_find_in_preview)
        self._find_status_lbl = set_plain_text_format(QLabel(""))
        self._find_status_lbl.setProperty("muted", True)
        self._find_status_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._btn_refresh_preview = QPushButton("🔄 Odśwież")
        self._btn_refresh_preview.setStyleSheet("padding: 3px 10px; font-size: 11px;")
        self._btn_refresh_preview.setToolTip("Ręcznie odśwież podgląd eksportu na żywo")
        self._btn_refresh_preview.clicked.connect(self.refresh_preview)
        self._count_lbl = set_plain_text_format(QLabel("0 perfum"))
        self._count_lbl.setProperty("muted", True)
        ph_row.addWidget(p_hdr)
        ph_row.addSpacing(6)
        ph_row.addWidget(self._preview_search)
        ph_row.addWidget(self._btn_find_next)
        ph_row.addWidget(self._find_status_lbl)
        ph_row.addWidget(self._btn_refresh_preview)
        ph_row.addStretch()
        ph_row.addWidget(self._count_lbl)
        pl.addLayout(ph_row)

        self._preview_edit = QPlainTextEdit()
        self._preview_edit.setReadOnly(True)
        self._preview_edit.setStyleSheet('font-family: "Cascadia Code", "Consolas", monospace; font-size: 12px;')
        pl.addWidget(self._preview_edit, 1)

        root.addWidget(prev_card, 1)

        self._loading_prefs = True
        try:
            self._on_format_changed()
        finally:
            self._loading_prefs = False

    def _prefs_key(self) -> str:
        if self._get_profile_id is not None:
            pid = self._get_profile_id()
            if isinstance(pid, int):
                return f"export_prefs_p{pid}"
        return "export_prefs"

    def _csv_comma_setting_key(self) -> str:
        if self._get_profile_id is not None:
            pid = self._get_profile_id()
            if isinstance(pid, int):
                return f"export_csv_decimal_comma_p{pid}"
        return "export_csv_decimal_comma"

    def _on_shop_scope_changed(self) -> None:
        self.save_prefs()
        self._schedule_refresh_preview()

    def save_prefs(self) -> None:
        """Zapisuje ustawienia eksportu (zakresy, format, szablon, pola JSON) per profil."""
        if self._loading_prefs or self._set_setting is None:
            return
        payload = {
            "scopes": self.selected_scopes(),
            "fmt": str(self._fmt_combo.currentData() or "json"),
            "tmpl": str(self._tmpl_combo.currentData() or "full"),
            "json_fields": sorted(self.selected_json_fields()),
            "omit_empty": self.json_omit_empty(),
            "include_extras": self._chk_json_include_extras.isChecked(),
            "csv_decimal_comma": self.csv_decimal_comma(),
            "shop_filter_id": (
                int(self._shop_scope_combo.currentData())
                if (self._shop_scope_combo.count() > 0 and isinstance(self._shop_scope_combo.currentData(), int))
                else None
            ),
        }
        self._set_setting(self._prefs_key(), json.dumps(payload, ensure_ascii=False))

    def load_saved_prefs(self) -> None:
        """Wczytuje zapisane ustawienia eksportu aktywnego profilu."""
        if self._get_setting is None:
            return
        raw = self._get_setting(self._prefs_key(), "")
        if not raw:
            # Brak zapisanych ustawień tego profilu — zresetuj do domyślnych, by nie dziedziczyć z poprzedniego profilu
            self._pending_shop_filter_id = None
            self._loading_prefs = True
            try:
                self._chk_owned.setChecked(True)
                self._chk_wishlist.setChecked(False)
                self._chk_shop.setChecked(False)
                idx_f = self._fmt_combo.findData("json")
                if idx_f >= 0:
                    self._fmt_combo.setCurrentIndex(idx_f)
                self._populate_templates("json")
                self._on_template_changed()
                self.set_json_export_options(
                    UI_DEFAULT_JSON_EXPORT_FIELDS,
                    omit_empty=False,
                    include_extras="metadata_wrapper" in UI_DEFAULT_JSON_EXPORT_FIELDS,
                )
                self._extras_explicitly_off = False
                self._chk_csv_decimal_comma.blockSignals(True)
                try:
                    self._chk_csv_decimal_comma.setChecked(
                        self._get_setting(self._csv_comma_setting_key(), "1") == "1"
                    )
                finally:
                    self._chk_csv_decimal_comma.blockSignals(False)
            finally:
                self._loading_prefs = False
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        self._loading_prefs = True
        try:
            scopes_raw = data.get("scopes")
            if isinstance(scopes_raw, list):
                valid_scopes = {s for s in scopes_raw if isinstance(s, str) and s in VALID_LIST_TYPES}
                for chk, key in (
                    (self._chk_owned, "owned"),
                    (self._chk_wishlist, "wishlist"),
                    (self._chk_shop, "shop"),
                ):
                    chk.blockSignals(True)
                    chk.setChecked(key in valid_scopes)
                    chk.blockSignals(False)

            fmt = data.get("fmt")
            if isinstance(fmt, str):
                f_idx = self._fmt_combo.findData(fmt)
                if f_idx >= 0:
                    self._fmt_combo.blockSignals(True)
                    self._fmt_combo.setCurrentIndex(f_idx)
                    self._fmt_combo.blockSignals(False)
                    self._populate_templates(fmt)

            tmpl = data.get("tmpl")
            if isinstance(tmpl, str):
                t_idx = self._tmpl_combo.findData(tmpl)
                if t_idx >= 0:
                    self._tmpl_combo.blockSignals(True)
                    self._tmpl_combo.setCurrentIndex(t_idx)
                    self._tmpl_combo.blockSignals(False)

            fields_raw = data.get("json_fields")
            if isinstance(fields_raw, list):
                chosen_fields = {k for k in fields_raw if isinstance(k, str) and k in self._json_field_checks}
                for key, chk in self._json_field_checks.items():
                    chk.blockSignals(True)
                    chk.setChecked(key in chosen_fields)
                    chk.blockSignals(False)

            if isinstance(data.get("omit_empty"), bool):
                self._chk_json_omit_empty.blockSignals(True)
                self._chk_json_omit_empty.setChecked(data["omit_empty"])
                self._chk_json_omit_empty.blockSignals(False)

            if isinstance(data.get("include_extras"), bool):
                self._chk_json_include_extras.blockSignals(True)
                self._chk_json_include_extras.setChecked(data["include_extras"])
                self._chk_json_include_extras.blockSignals(False)
                self._extras_explicitly_off = not data["include_extras"]

            if isinstance(data.get("csv_decimal_comma"), bool):
                self._chk_csv_decimal_comma.blockSignals(True)
                self._chk_csv_decimal_comma.setChecked(data["csv_decimal_comma"])
                self._chk_csv_decimal_comma.blockSignals(False)

            raw_sid = data.get("shop_filter_id")
            self._pending_shop_filter_id = int(raw_sid) if isinstance(raw_sid, int) else None

            self._update_json_fields_header()
            cur_fmt = str(self._fmt_combo.currentData() or "json")
            cur_tmpl = str(self._tmpl_combo.currentData() or "full")
            self._json_fields_card.setVisible(cur_fmt == "json" and cur_tmpl == "full")
            self._csv_opts_card.setVisible(cur_fmt == "csv")
        finally:
            self._loading_prefs = False
        self.refresh_preview()

    def _on_find_in_preview(self) -> bool:
        query = self._preview_search.text().strip()
        if not query:
            self._find_status_lbl.setText("")
            return False
        if self._preview_edit.find(query):
            self._find_status_lbl.setText("")
            return True
        cursor = self._preview_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self._preview_edit.setTextCursor(cursor)
        if self._preview_edit.find(query):
            self._find_status_lbl.setText("Od góry")
            return True
        full = self._last_full_text or ""
        if len(full) > MAX_PREVIEW_CHARS and query.casefold() in full.casefold():
            cnt = full.casefold().count(query.casefold())
            self._find_status_lbl.setText(f"Poza podglądem ({cnt}× w pełnym pliku)")
            return True
        self._find_status_lbl.setText("Brak wyników")
        return False

    def _emit_saved_toast(self, message: str, folder: Path) -> None:
        if self._toast_action_enabled:
            target_dir = str(folder)
            self.toastActionRequested.emit(
                message,
                "📂 Otwórz folder",
                lambda d=target_dir: QDesktopServices.openUrl(QUrl.fromLocalFile(d)),
            )
        else:
            self.toastRequested.emit(message)

    def _on_scope_toggled(self) -> None:
        self.save_prefs()
        self._schedule_refresh_preview()

    def _populate_templates(self, fmt: str) -> None:
        self._tmpl_combo.blockSignals(True)
        self._tmpl_combo.clear()
        if fmt == "json":
            self._tmpl_combo.addItem("Konfigurowalny / Pełna baza JSON (wybór pól poniżej)", "full")
            self._tmpl_combo.addItem('Tylko lista nazw ["Lattafa Asad", ...]', "names")
            self._tmpl_combo.addItem("Nazwy + linki + oceny + notatki", "names_links")
            self._tmpl_combo.setEnabled(True)
        elif fmt == "txt":
            self._tmpl_combo.addItem("Numerowany ranking (#1, #2...)", "ranking")
            self._tmpl_combo.addItem("Tylko czyste nazwy perfum (1 w linii)", "names")
            self._tmpl_combo.addItem("Lista z linkami Fragrantica", "links")
            self._tmpl_combo.addItem("Pełny raport (nuty, akordy, parametry, notatki)", "detailed")
            self._tmpl_combo.setEnabled(True)
        else:
            self._tmpl_combo.addItem("Standardowa tabela pełnych danych", "full")
            self._tmpl_combo.setEnabled(False)
        self._tmpl_combo.blockSignals(False)

    def _on_format_changed(self) -> None:
        fmt = str(self._fmt_combo.currentData() or "json")
        self._populate_templates(fmt)
        self._on_template_changed()

    def _schedule_refresh_preview(self) -> None:
        self._dirty = True
        self._preview_timer.start(0)

    def mark_dirty(self) -> None:
        self._dirty = True

    def refresh_if_dirty(self) -> None:
        if self._dirty:
            self.refresh_preview()

    def _on_template_changed(self) -> None:
        fmt = self._fmt_combo.currentData() or "json"
        tmpl = self._tmpl_combo.currentData() or "full"
        self._json_fields_card.setVisible(fmt == "json" and tmpl == "full")
        self._csv_opts_card.setVisible(fmt == "csv")
        self.save_prefs()
        self.refresh_preview()

    def _on_csv_options_changed(self, checked: bool) -> None:
        if self._set_setting is not None:
            self._set_setting(self._csv_comma_setting_key(), "1" if checked else "0")
        self.save_prefs()
        self._schedule_refresh_preview()

    def csv_decimal_comma(self) -> bool:
        return self._chk_csv_decimal_comma.isChecked()

    def set_csv_decimal_comma(self, enabled: bool) -> None:
        self._chk_csv_decimal_comma.setChecked(bool(enabled))

    def _enable_json_extras_dependencies(self) -> None:
        for req_key in ("metadata_wrapper", "user_rating_tier", "user_notes"):
            chk = self._json_field_checks.get(req_key)
            if chk is not None:
                chk.blockSignals(True)
                chk.setChecked(True)
                chk.blockSignals(False)
        self._on_json_options_changed()

    def _update_json_fields_header(self) -> None:
        checked = sum(1 for chk in self._json_field_checks.values() if chk.isChecked())
        total = len(self._json_field_checks)
        self._json_fields_lbl.setText(f"Pola w JSON ({checked}/{total} · nazwa zawsze):")
        has_wrapper = bool(
            self._json_field_checks.get("metadata_wrapper")
            and self._json_field_checks["metadata_wrapper"].isChecked()
        )
        has_ratings = bool(
            self._json_field_checks.get("user_rating_tier")
            and self._json_field_checks["user_rating_tier"].isChecked()
        )
        has_notes = bool(
            self._json_field_checks.get("user_notes")
            and self._json_field_checks["user_notes"].isChecked()
        )
        self._chk_json_include_extras.setEnabled(has_wrapper or self._chk_json_include_extras.isChecked())
        if has_wrapper:
            self._chk_json_include_extras.setToolTip(
                "Dołącza historię sesji z Areny Testów, sklepy oraz wpisy Dziennika notatek z datą i godziną do kopii JSON."
            )
        else:
            self._chk_json_include_extras.setToolTip(
                "Zaznacz pole „Nagłówek pliku (app/count)” poniżej, aby dołączyć Arenę Testów, sklepy i Dziennik."
            )
        if hasattr(self, "_json_extras_warn_row"):
            missing_parts: list[str] = []
            if self._chk_json_include_extras.isChecked():
                if not has_wrapper:
                    missing_parts.append("Arena, sklepy i Dziennik wymagają „Nagłówek pliku (app/count)”")
                if not has_ratings:
                    missing_parts.append("Arena Testów wymaga „Moja ocena, Tier i tagi”")
                if not has_notes:
                    missing_parts.append("Dziennik notatek oraz notatki sklepów/Areny wymagają „Moje notatki”")
            if missing_parts:
                self._json_extras_warn_lbl.setText("⚠ Zostanie pominięte w JSON: " + " · ".join(missing_parts) + ".")
                self._json_extras_warn_row.show()
            else:
                self._json_extras_warn_row.hide()

    def _on_extras_toggled(self, checked: bool) -> None:
        if not self._loading_prefs:
            self._extras_explicitly_off = not bool(checked)
        self._on_json_options_changed()

    def _on_wrapper_field_toggled(self, checked: bool) -> None:
        if (
            checked
            and not self._loading_prefs
            and not getattr(self, "_extras_explicitly_off", False)
            and not self._chk_json_include_extras.isChecked()
        ):
            self._chk_json_include_extras.blockSignals(True)
            self._chk_json_include_extras.setChecked(True)
            self._chk_json_include_extras.blockSignals(False)
            self._update_json_fields_header()

    def _on_json_options_changed(self) -> None:
        self._update_json_fields_header()
        self.save_prefs()
        self._schedule_refresh_preview()

    def selected_json_fields(self) -> set[str]:
        return {key for key, chk in self._json_field_checks.items() if chk.isChecked()}

    def json_omit_empty(self) -> bool:
        return self._chk_json_omit_empty.isChecked()

    def reset_json_export_options_to_defaults(self) -> None:
        """Przywraca domyślny zestaw pól JSON i wyłącza pomijanie pustych pól."""
        self.set_json_export_options(
            UI_DEFAULT_JSON_EXPORT_FIELDS,
            omit_empty=False,
            include_extras="metadata_wrapper" in UI_DEFAULT_JSON_EXPORT_FIELDS,
        )

    def set_json_export_options(
        self,
        fields: Iterable[str],
        *,
        omit_empty: bool | None = None,
        include_extras: bool | None = None,
    ) -> None:
        chosen = set(fields)
        for key, chk in self._json_field_checks.items():
            chk.blockSignals(True)
            chk.setChecked(key in chosen)
            chk.blockSignals(False)
        if omit_empty is not None:
            self._chk_json_omit_empty.blockSignals(True)
            self._chk_json_omit_empty.setChecked(bool(omit_empty))
            self._chk_json_omit_empty.blockSignals(False)
        if include_extras is not None:
            self._extras_explicitly_off = not bool(include_extras)
            self._chk_json_include_extras.blockSignals(True)
            self._chk_json_include_extras.setChecked(bool(include_extras))
            self._chk_json_include_extras.blockSignals(False)
        self._update_json_fields_header()
        self.save_prefs()
        self.refresh_preview()

    def selected_scopes(self) -> list[str]:
        scopes: list[str] = []
        if self._chk_owned.isChecked():
            scopes.append("owned")
        if self._chk_wishlist.isChecked():
            scopes.append("wishlist")
        if self._chk_shop.isChecked():
            scopes.append("shop")
        return scopes

    def set_selected_scopes(self, scopes: Iterable[str]) -> None:
        chosen = set(scopes)
        for chk, key in (
            (self._chk_owned, "owned"),
            (self._chk_wishlist, "wishlist"),
            (self._chk_shop, "shop"),
        ):
            chk.blockSignals(True)
            chk.setChecked(key in chosen)
            chk.blockSignals(False)
        self.save_prefs()
        self.refresh_preview()

    def selected_shop_filter_id(self) -> int | None:
        if not self._chk_shop.isChecked() or self._shop_scope_combo.count() == 0:
            return None
        data = self._shop_scope_combo.currentData()
        return int(data) if isinstance(data, int) else None

    def set_selected_shop_filter(self, shop_id: int | None) -> None:
        self._sync_shop_scope_combo()
        idx = self._shop_scope_combo.findData(shop_id)
        if idx >= 0:
            self._shop_scope_combo.setCurrentIndex(idx)

    def _sync_shop_scope_combo(self, *, total_shop: int | None = None) -> None:
        if self._get_shops is None:
            self._shop_scope_combo.hide()
            return
        shops = list(self._get_shops())
        self._shops_snapshot = shops
        prev_data = getattr(self, "_pending_shop_filter_id", None)
        if prev_data is None:
            prev_data = self._shop_scope_combo.currentData()
        else:
            self._pending_shop_filter_id = None
        total_shop_cnt = len(self._get_perfumes("shop")) if total_shop is None else total_shop
        self._shop_scope_combo.blockSignals(True)
        try:
            self._shop_scope_combo.clear()
            self._shop_scope_combo.addItem(f"Wszystkie sklepy ({total_shop_cnt})", None)
            for s in shops:
                if s.id is not None:
                    self._shop_scope_combo.addItem(f"🏪 {s.name} ({s.item_count})", int(s.id))
            idx = self._shop_scope_combo.findData(prev_data)
            self._shop_scope_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._shop_scope_combo.blockSignals(False)
        self._shop_scope_combo.setVisible(self._chk_shop.isChecked() and bool(shops))

    def _set_scope_controls_enabled(self, enabled: bool) -> None:
        for w in (
            self._chk_owned,
            self._chk_wishlist,
            self._chk_shop,
            self._shop_scope_combo,
            self._btn_select_all_scopes,
        ):
            w.setEnabled(enabled)

    def set_custom_scope(self, items: list[Perfume], label: str = "Przekazany wybór / filtr") -> None:
        """Ustawia tymczasowy zakres eksportu (np. przefiltrowany widok lub zaznaczone pozycje)."""
        self._custom_scope_items = list(items)
        self._custom_scope_label = (label or "Przekazany wybór").strip()
        if hasattr(self, "_custom_scope_lbl"):
            self._custom_scope_lbl.setText(
                f"🔎 Przekazany wybór / filtr: {self._custom_scope_label} ({len(self._custom_scope_items)} poz.)"
            )
            self._custom_scope_banner.show()
        self._set_scope_controls_enabled(False)
        self.refresh_preview()

    def clear_custom_scope(self) -> None:
        """Usuwa tymczasowy zakres eksportu i wraca do pełnych zaznaczonych list."""
        self._custom_scope_items = None
        self._custom_scope_label = ""
        if hasattr(self, "_custom_scope_banner"):
            self._custom_scope_banner.hide()
        self._set_scope_controls_enabled(True)
        self.refresh_preview()

    def _scope_slug(self) -> str:
        if self._custom_scope_items is not None:
            return sanitize_profile_slug(self._custom_scope_label or "wybor") or "wybor"
        scopes = self.selected_scopes()
        selected_sid = self.selected_shop_filter_id()
        if len(scopes) == len(VALID_LIST_TYPES) and selected_sid is None:
            return "wszystkie"
        if not scopes:
            return "puste"
        parts: list[str] = []
        for s in scopes:
            if s == "shop" and selected_sid is not None:
                shop_obj = next((sh for sh in self._shops_snapshot if sh.id == selected_sid), None)
                if shop_obj is not None:
                    parts.append(f"sklep_{sanitize_profile_slug(shop_obj.name)}")
                    continue
            parts.append(_SCOPE_SLUGS.get(s, s))
        return "_".join(parts)

    def _current_perfumes(self) -> list[Perfume]:
        if self._custom_scope_items is not None:
            return list(self._custom_scope_items)
        out: list[Perfume] = []
        selected_sid = self.selected_shop_filter_id()
        for lt in self.selected_scopes():
            items = self._get_perfumes(lt)
            if lt == "shop" and selected_sid is not None:
                items = [p for p in items if p.shop_id == selected_sid]
            out.extend(items)
        return out

    def _on_select_all_scopes(self) -> None:
        if self._shop_scope_combo.count() > 0:
            self._shop_scope_combo.blockSignals(True)
            self._shop_scope_combo.setCurrentIndex(0)
            self._shop_scope_combo.blockSignals(False)
        self.set_selected_scopes(VALID_LIST_TYPES)

    def _on_full_backup_preset(self) -> None:
        idx_f = self._fmt_combo.findData("json")
        if idx_f >= 0:
            self._fmt_combo.blockSignals(True)
            self._fmt_combo.setCurrentIndex(idx_f)
            self._fmt_combo.blockSignals(False)
            self._populate_templates("json")
            self._json_fields_card.setVisible(True)
            self._csv_opts_card.setVisible(False)
        self._on_select_all_scopes()
        self.set_json_export_options(ALL_JSON_EXPORT_FIELDS, omit_empty=False, include_extras=True)
        self.toastRequested.emit("🛡 Ustawiono pełny backup JSON (wszystkie pola, listy, sklepy, Arena, Dziennik i pogoda)")

    def _extra_backup_data(self) -> tuple[list[object] | None, list[object] | None, list[Shop] | None]:
        has_wrapper = "metadata_wrapper" in self.selected_json_fields()
        if not has_wrapper or not self._chk_json_include_extras.isChecked():
            return None, None, None
        selected_sid = self.selected_shop_filter_id()
        if self._get_shops is not None and self._chk_shop.isChecked():
            shops: list[Shop] | None = (
                [s for s in self._shops_snapshot if s.id == selected_sid]
                if selected_sid is not None
                else list(self._shops_snapshot)
            )
        else:
            shops = None
        sessions = self._get_ranking_sessions() if self._get_ranking_sessions is not None else None
        notes = self._get_perfume_notes() if self._get_perfume_notes is not None else None
        return sessions, notes, shops

    def _extra_weather_map(self) -> dict[int, object] | None:
        has_wrapper = "metadata_wrapper" in self.selected_json_fields()
        if not has_wrapper or not self._chk_json_include_extras.isChecked():
            return None
        return self._get_wear_weather_map() if self._get_wear_weather_map is not None else None

    def _generate_text(self, items: list[Perfume], fmt: str, tmpl: str, profile_name: str = "") -> str:
        if fmt == "json":
            sessions, notes, shops = self._extra_backup_data()
            weather_map = self._extra_weather_map()
            return export_json(
                items,
                template=tmpl,
                profile_name=profile_name,
                fields=self.selected_json_fields(),
                omit_empty=self.json_omit_empty(),
                ranking_sessions=sessions,
                perfume_notes=notes,
                wear_weather_by_note_id=weather_map,
                shops=shops,
            )
        if fmt == "txt":
            return export_txt(items, template=tmpl)
        if fmt == "csv":
            return export_csv(items, decimal_comma=self.csv_decimal_comma())
        if fmt == "md":
            return export_markdown(items, profile_name=profile_name)
        cols_preview = ", ".join(h for h, _w in XLSX_COLUMNS)
        return (
            f"[Podgląd arkusza Excel .xlsx — {len(XLSX_COLUMNS)} kolumn: {cols_preview}]\n\n"
            + export_txt(items, template="ranking")
        )

    def refresh_preview(self) -> None:
        self._preview_timer.stop()
        self._dirty = False
        if hasattr(self, "_find_status_lbl"):
            self._find_status_lbl.setText("")
        owned_items = self._get_perfumes("owned")
        wl_items = self._get_perfumes("wishlist")
        shop_items = self._get_perfumes("shop")
        self._chk_owned.setText(f"🏆 Moja Kolekcja ({len(owned_items)})")
        self._chk_wishlist.setText(f"✨ Lista Życzeń ({len(wl_items)})")
        self._chk_shop.setText(f"🛒 Sklepy ({len(shop_items)})")
        self._sync_shop_scope_combo(total_shop=len(shop_items))

        scopes = self.selected_scopes()
        selected_sid = self.selected_shop_filter_id()
        by_scope = {"owned": owned_items, "wishlist": wl_items, "shop": shop_items}
        if self._custom_scope_items is not None:
            items: list[Perfume] = list(self._custom_scope_items)
            has_scope = True
        else:
            items = []
            for lt in scopes:
                chunk = by_scope.get(lt, [])
                if lt == "shop" and selected_sid is not None:
                    chunk = [p for p in chunk if p.shop_id == selected_sid]
                items.extend(chunk)
            has_scope = bool(scopes)

        fmt = self._fmt_combo.currentData() or "json"
        tmpl = self._tmpl_combo.currentData() or "full"
        profile_name = (self._get_profile_name() or "").strip()
        if profile_name:
            self._profile_banner.setText(
                f"👤 Aktywny profil: {profile_name} — eksport i import dotyczą wyłącznie tego profilu."
            )
            self._profile_banner.show()
        else:
            self._profile_banner.hide()

        self._count_lbl.setText(f"Pozycji do eksportu: {len(items)}")

        if not has_scope:
            self._last_full_text = ""
            self._preview_edit.setPlainText(
                "Zaznacz co najmniej jedną listę powyżej (Moja Kolekcja, Lista Życzeń lub Oferta sklepu)."
            )
            self._btn_copy.setEnabled(False)
            self._btn_copy.setToolTip("Zaznacz co najmniej jedną listę do eksportu")
            self._btn_save.setEnabled(False)
            if hasattr(self, "_btn_share_png"):
                self._btn_share_png.setEnabled(False)
            return

        if not items:
            self._last_full_text = ""
            self._preview_edit.setPlainText(
                "Wybrane listy są obecnie puste (0 pozycji do eksportu) — przycisk „Zapisz” i „Kopiuj” są nieaktywne."
            )
            self._btn_copy.setEnabled(False)
            self._btn_copy.setToolTip("Brak pozycji w zaznaczonym zakresie eksportu")
            self._btn_save.setEnabled(False)
            if hasattr(self, "_btn_share_png"):
                self._btn_share_png.setEnabled(False)
            return

        prev_scroll = self._preview_edit.verticalScrollBar().value()
        txt = self._generate_text(items, fmt, tmpl, profile_name=profile_name)
        self._last_full_text = txt
        if len(txt) > MAX_PREVIEW_CHARS:
            shown = (
                txt[:MAX_PREVIEW_CHARS]
                + f"\n\n... [Podgląd skrócony do {MAX_PREVIEW_CHARS // 1000} KB dla płynności UI — "
                f"zapis do pliku oraz kopiowanie obejmują wszystkie {len(items)} pozycji] ..."
            )
            self._preview_edit.setPlainText(shown)
        else:
            self._preview_edit.setPlainText(txt)
        sb = self._preview_edit.verticalScrollBar()
        if prev_scroll > 0 and sb.maximum() > 0:
            sb.setValue(min(prev_scroll, sb.maximum()))
        can_copy = fmt != "xlsx" and bool(items)
        self._btn_copy.setEnabled(can_copy)
        self._btn_copy.setToolTip(
            "Kopiowanie do schowka nie jest obsługiwane dla arkuszy Excel (.xlsx) — użyj „Zapisz eksport do pliku...”"
            if fmt == "xlsx"
            else "Kopiuje pełną treść eksportu do schowka"
        )
        self._btn_save.setEnabled(bool(items))
        if hasattr(self, "_btn_share_png"):
            self._btn_share_png.setEnabled(bool(items))

    def _on_save(self) -> None:
        self._preview_timer.stop()
        if self._get_shops is not None:
            self._shops_snapshot = list(self._get_shops())
        items = self._current_perfumes()
        if not items:
            return
        fmt = self._fmt_combo.currentData() or "json"
        tmpl = self._tmpl_combo.currentData() or "full"
        scope = self._scope_slug()

        profile_name = (self._get_profile_name() or "").strip()
        if profile_name:
            slug = sanitize_profile_slug(profile_name)
            default_name = f"moje_perfumy_{slug}_{scope}.{fmt}"
        else:
            default_name = f"moje_perfumy_{scope}.{fmt}"
        filter_map = {
            "json": "Plik JSON (*.json)",
            "txt": "Plik tekstowy (*.txt)",
            "csv": "Plik CSV (*.csv)",
            "xlsx": "Arkusz Excel (*.xlsx)",
            "md": "Dokument Markdown (*.md)",
        }
        last_dir = self._get_setting("export_last_dir", "") if self._get_setting is not None else ""
        initial_save = str(Path(last_dir) / default_name) if last_dir else default_name
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz eksport", initial_save, filter_map.get(fmt, "Wszystkie (*.*)"))
        if not path:
            return
        if self._set_setting is not None:
            self._set_setting("export_last_dir", str(Path(path).parent))
        cur_suffix = Path(path).suffix.lower()
        known_exts = {".json", ".txt", ".csv", ".xlsx", ".md", ".db", ".bak"}
        if cur_suffix != f".{fmt}" and cur_suffix not in known_exts:
            path = f"{path}.{fmt}"
            if Path(path).exists():
                reply = show_plain_message(
                    self,
                    "Nadpisać istniejący plik?",
                    f"Plik „{Path(path).name}” już istnieje. Czy chcesz go zastąpić?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
        has_app = QApplication.instance() is not None
        if has_app:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            sessions, notes, shops = self._extra_backup_data() if fmt == "json" else (None, None, None)
            weather_map = self._extra_weather_map() if fmt == "json" else None
            saved = save_export(
                items,
                path,
                fmt,
                template=tmpl,
                profile_name=profile_name,
                json_fields=self.selected_json_fields(),
                omit_empty=self.json_omit_empty(),
                csv_decimal_comma=self.csv_decimal_comma(),
                ranking_sessions=sessions,
                perfume_notes=notes,
                wear_weather_by_note_id=weather_map,
                shops=shops,
            )
            self._emit_saved_toast(f"✓ Zapisano {len(items)} perfum do {saved.name}", saved.parent)
        except (OSError, ValueError) as exc:
            show_plain_message(
                self,
                "Błąd eksportu",
                f"Nie udało się zapisać pliku:\n{exc}",
                icon=QMessageBox.Icon.Critical,
            )
        finally:
            if has_app:
                QApplication.restoreOverrideCursor()

    def _on_copy(self) -> None:
        if self._preview_timer.isActive() or self._dirty:
            self.refresh_preview()
        txt = self._last_full_text or self._preview_edit.toPlainText()
        if txt:
            cb = QApplication.clipboard()
            if cb is None:
                self.toastRequested.emit("⚠ Schowek systemowy jest niedostępny")
                return
            cb.setText(txt)
            self.toastRequested.emit("✓ Skopiowano pełny eksport do schowka")

    def open_share_card_for_items(self, items: list[Perfume], default_title: str = "") -> None:
        """Otwiera kreator Karty PNG dla przekazanego zbioru perfum (np. przefiltrowanego widoku)."""
        from src.ui.share_card_renderer import ShareCardConfigDialog, render_collection_share_card  # noqa: PLC0415

        if not items:
            self.toastRequested.emit("⚠ Brak perfum do wygenerowania karty PNG")
            return
        prof = self._get_profile_name()
        title_txt = (default_title or "").strip() or (f"Top Perfumy — {prof}" if prof else "Moje Top Perfumy")
        default_theme = self._palette.name if hasattr(self, "_palette") and self._palette is not None else "dark"
        cfg = ShareCardConfigDialog(
            default_title=title_txt,
            default_theme=default_theme,
            preview_perfumes=items,
            default_medals=False,
            parent=self,
        )
        if cfg.exec() != ShareCardConfigDialog.DialogCode.Accepted:
            return
        opts = cfg.render_options() if hasattr(cfg, "render_options") else {}
        img = render_collection_share_card(
            items,
            title=cfg.selected_title(),
            palette=cfg.selected_palette(),
            max_items=cfg.selected_count(),
            **opts,
        )
        if cfg.action_mode == "copy":
            if cb := QApplication.clipboard():
                cb.setImage(img)
            self.toastRequested.emit("📋 Skopiowano kartę PNG do schowka")
            return
        slug = sanitize_profile_slug(title_txt) or "wybor"
        default_png = f"moje_perfumy_{slug}_top{cfg.selected_count()}.png"
        last_dir = self._get_setting("export_last_dir", "") if self._get_setting is not None else ""
        initial_png = str(Path(last_dir) / default_png) if last_dir else default_png
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz kartę PNG", initial_png, "Obrazy PNG (*.png)")
        if not path:
            return
        if Path(path).suffix.lower() != ".png":
            path = f"{path}.png"
        if self._set_setting is not None:
            self._set_setting("export_last_dir", str(Path(path).parent))
        if img.save(path, "PNG"):
            self.toastRequested.emit(f"✓ Zapisano kartę PNG: {Path(path).name}")
        else:
            show_plain_message(self, "Błąd zapisu", "Nie udało się zapisać pliku PNG.", icon=QMessageBox.Icon.Warning)

    def _on_export_share_png(self) -> None:
        from src.ui.share_card_renderer import ShareCardConfigDialog, render_collection_share_card  # noqa: PLC0415

        items = self._current_perfumes()
        if not items:
            self.toastRequested.emit("⚠ Brak perfum do wygenerowania karty PNG")
            return
        prof = self._get_profile_name()
        default_title = f"Top Perfumy — {prof}" if prof else "Moje Top Perfumy"
        default_theme = self._palette.name if hasattr(self, "_palette") and self._palette is not None else "dark"
        cfg = ShareCardConfigDialog(
            default_title=default_title,
            default_theme=default_theme,
            preview_perfumes=items,
            default_medals=False,
            parent=self,
        )
        if cfg.exec() != ShareCardConfigDialog.DialogCode.Accepted:
            return
        opts = cfg.render_options() if hasattr(cfg, "render_options") else {}
        img = render_collection_share_card(
            items,
            title=cfg.selected_title(),
            palette=cfg.selected_palette(),
            max_items=cfg.selected_count(),
            **opts,
        )
        if cfg.action_mode == "copy":
            if cb := QApplication.clipboard():
                cb.setImage(img)
            self.toastRequested.emit("📋 Skopiowano kartę PNG do schowka")
            return
        scope = self._scope_slug()
        if prof:
            default_png = f"moje_perfumy_{sanitize_profile_slug(prof)}_{scope}_top{cfg.selected_count()}.png"
        else:
            default_png = f"moje_perfumy_{scope}_top{cfg.selected_count()}.png"
        last_dir = self._get_setting("export_last_dir", "") if self._get_setting is not None else ""
        initial_png = str(Path(last_dir) / default_png) if last_dir else default_png
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Zapisz kartę kolekcjonerską PNG",
            initial_png,
            "Obraz PNG (*.png)",
        )
        if not path:
            return
        if self._set_setting is not None:
            self._set_setting("export_last_dir", str(Path(path).parent))
        if not path.lower().endswith(".png"):
            path = f"{path}.png"
            if Path(path).exists():
                reply = show_plain_message(
                    self,
                    "Plik już istnieje",
                    f"Plik „{Path(path).name}” już istnieje.\nCzy chcesz go nadpisać?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
        if img.save(path, "PNG"):
            if cb := QApplication.clipboard():
                cb.setImage(img)
            self._emit_saved_toast(
                f"🖼️ Zapisano kartę PNG ({Path(path).name}) i skopiowano do schowka",
                Path(path).parent,
            )
        else:
            self.toastRequested.emit("⚠ Nie udało się zapisać pliku PNG")

    def _on_backup_db(self) -> None:
        from datetime import UTC, datetime  # noqa: PLC0415

        today_s = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d")
        default_bak = f"moje_perfumy_backup_{today_s}.db"
        last_dir = self._get_setting("export_last_dir", "") if self._get_setting is not None else ""
        initial_bak = str(Path(last_dir) / default_bak) if last_dir else default_bak
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Zapisz pełną kopię bazy danych (.db)",
            initial_bak,
            "Baza SQLite (*.db)",
        )
        if not path:
            return
        if self._set_setting is not None:
            self._set_setting("export_last_dir", str(Path(path).parent))
        if Path(path).suffix.lower() != ".db":
            path = f"{path}.db"
            if Path(path).exists():
                reply = show_plain_message(
                    self,
                    "Nadpisać plik kopii bazy?",
                    f"Plik „{Path(path).name}” już istnieje.\nCzy chcesz go nadpisać?",
                    icon=QMessageBox.Icon.Warning,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
        self.backupDatabaseRequested.emit(path)

    def _on_restore_db(self) -> None:
        last_dir = self._get_setting("export_last_dir", "") if self._get_setting is not None else ""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Wybierz kopię bazy danych (.db / .bak)",
            last_dir,
            "Baza SQLite (*.db *.bak);;Wszystkie pliki (*.*)",
        )
        if not path:
            return
        self.restoreDatabaseRequested.emit(path)

    def _on_import_json(self) -> None:
        last_dir = self._get_setting("export_last_dir", "") if self._get_setting is not None else ""
        path, _ = QFileDialog.getOpenFileName(self, "Wybierz plik JSON do importu", last_dir, "Pliki JSON (*.json)")
        if not path:
            return
        if self._set_setting is not None:
            self._set_setting("export_last_dir", str(Path(path).parent))
        try:
            perfumes, source_profile, raw_sessions, raw_notes, raw_shops = import_from_json_archive(Path(path))
            if not perfumes:
                show_plain_message(
                    self,
                    "Pusty plik",
                    "Nie znaleziono żadnych perfum w wybranym pliku JSON.",
                    icon=QMessageBox.Icon.Warning,
                )
                return
            if self.isSignalConnected(QMetaMethod.fromSignal(self.importBackupArchiveRequested)):
                self.importBackupArchiveRequested.emit(
                    perfumes, source_profile, raw_sessions, raw_notes, raw_shops
                )
            else:
                self.importPerfumesFromBackupWithMeta.emit(perfumes, source_profile)
                self.importPerfumesFromBackup.emit(perfumes)
                if raw_sessions or raw_notes:
                    self.importExtrasFromBackup.emit(raw_sessions, raw_notes)
            self.refresh_preview()
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            show_plain_message(
                self,
                "Błąd importu",
                f"Nie udało się odczytać pliku JSON:\n{exc}",
                icon=QMessageBox.Icon.Critical,
            )
