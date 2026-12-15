"""Zakładka Eksportu (.json, .txt, .csv, .md, .xlsx) oraz Importu kopii zapasowej JSON."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from pathlib import Path

from PySide6.QtCore import QMetaMethod, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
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
    export_csv,
    export_json,
    export_markdown,
    export_txt,
    import_from_json_archive,
    save_export,
)
from src.models import VALID_LIST_TYPES, Perfume, Shop
from src.profiles import sanitize_profile_slug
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
    toastRequested = Signal(str)

    def __init__(
        self,
        get_perfumes_cb: Callable[[str | None], list[Perfume]],
        get_profile_name_cb: Callable[[], str] | None = None,
        get_shops_cb: Callable[[], list[Shop]] | None = None,
        *,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        get_ranking_sessions_cb: Callable[[], list[object]] | None = None,
        get_perfume_notes_cb: Callable[[], list[object]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_perfumes = get_perfumes_cb
        self._get_profile_name = get_profile_name_cb or (lambda: "")
        self._get_shops = get_shops_cb
        self._get_setting = get_setting_cb
        self._set_setting = set_setting_cb
        self._get_ranking_sessions = get_ranking_sessions_cb
        self._get_perfume_notes = get_perfume_notes_cb
        self._shops_snapshot: list[Shop] = []
        self._last_full_text = ""
        self._dirty = True
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self.refresh_preview)
        self._build_ui()

    def reset_for_profile_switch(self) -> None:
        self._preview_timer.stop()
        self._last_full_text = ""
        self._shops_snapshot = []
        self._shop_scope_combo.blockSignals(True)
        self._shop_scope_combo.clear()
        self._shop_scope_combo.blockSignals(False)
        self._preview_edit.clear()
        self._dirty = True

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
        self._chk_owned.toggled.connect(self._schedule_refresh_preview)

        self._chk_wishlist = QCheckBox("✨ Lista Życzeń (0)")
        self._chk_wishlist.setChecked(False)
        self._chk_wishlist.toggled.connect(self._schedule_refresh_preview)

        self._chk_shop = QCheckBox("🛒 Sklepy (0)")
        self._chk_shop.setChecked(False)
        self._chk_shop.toggled.connect(self._schedule_refresh_preview)

        self._shop_scope_combo = QComboBox()
        self._shop_scope_combo.setToolTip("Wybierz wszystkie sklepy lub pojedynczego sprzedawcę do eksportu")
        self._shop_scope_combo.setMinimumWidth(160)
        self._shop_scope_combo.currentIndexChanged.connect(self._schedule_refresh_preview)
        self._shop_scope_combo.hide()

        self._btn_select_all_scopes = QPushButton("Zaznacz wszystkie")
        self._btn_select_all_scopes.setToolTip("Zaznacza Kolekcję, Listę Życzeń i Sklepy naraz (pełny backup)")
        self._btn_select_all_scopes.clicked.connect(lambda: self.set_selected_scopes(VALID_LIST_TYPES))

        scope_row.addWidget(s_lbl)
        scope_row.addWidget(self._chk_owned)
        scope_row.addWidget(self._chk_wishlist)
        scope_row.addWidget(self._chk_shop)
        scope_row.addWidget(self._shop_scope_combo)
        scope_row.addStretch()
        scope_row.addWidget(self._btn_select_all_scopes)
        cl.addLayout(scope_row)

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
            "Dołącza historię sesji z Areny Testów oraz wpisy Dziennika notatek z datą i godziną do kopii JSON."
        )
        self._chk_json_include_extras.setChecked(True)
        self._chk_json_include_extras.toggled.connect(self._schedule_refresh_preview)

        btn_style = "padding: 2px 8px; font-size: 11px;"
        self._btn_jf_default = QPushButton("↺ Domyślne")
        self._btn_jf_default.setStyleSheet(btn_style)
        self._btn_jf_default.setToolTip(
            "Przywraca domyślny zestaw 8 pól (marka, specyfikacja, opis, podobne, akordy, nuty, oceny Fragrantica i Parfumo)"
        )
        self._btn_jf_default.clicked.connect(self.reset_json_export_options_to_defaults)

        btn_jf_all = QPushButton("Wszystkie")
        btn_jf_all.setStyleSheet(btn_style)
        btn_jf_all.setToolTip("Zaznacza wszystkie pola (pełna kopia zapasowa JSON)")
        btn_jf_all.clicked.connect(lambda: self.set_json_export_options(ALL_JSON_EXPORT_FIELDS, omit_empty=False))

        btn_jf_compact = QPushButton("Kompaktowy")
        btn_jf_compact.setStyleSheet(btn_style)
        btn_jf_compact.setToolTip("Marka, specyfikacja, akordy, nuty, oceny Fragrantica/Parfumo, ceny PerfumeHub i linki bez pustych pól")
        btn_jf_compact.clicked.connect(
            lambda: self.set_json_export_options(COMPACT_JSON_EXPORT_FIELDS, omit_empty=True)
        )

        btn_jf_public = QPushButton("Bez prywatnych")
        btn_jf_public.setStyleSheet(btn_style)
        btn_jf_public.setToolTip("Ukrywa prywatne notatki, ocenę, Tier, tagi oraz surowy tekst wejściowy")
        btn_jf_public.clicked.connect(lambda: self.set_json_export_options(PUBLIC_JSON_EXPORT_FIELDS, omit_empty=False))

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
        jfl.addLayout(jf_grid)
        cl.addWidget(self._json_fields_card)
        self._update_json_fields_header()

        # Opcje formatu CSV (widoczne wyłącznie dla CSV)
        self._csv_opts_card = QFrame()
        self._csv_opts_card.setProperty("card", "subtle")
        csv_l = QHBoxLayout(self._csv_opts_card)
        csv_l.setContentsMargins(12, 8, 12, 8)
        csv_l.setSpacing(10)
        init_comma = True if self._get_setting is None else (self._get_setting("export_csv_decimal_comma", "1") == "1")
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

        for btn in (
            self._btn_save,
            self._btn_share_png,
            self._btn_copy,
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
        p_hdr = QLabel("Podgląd na żywo")
        p_hdr.setProperty("cardHeader", True)
        self._count_lbl = set_plain_text_format(QLabel("0 perfum"))
        self._count_lbl.setProperty("muted", True)
        ph_row.addWidget(p_hdr)
        ph_row.addStretch()
        ph_row.addWidget(self._count_lbl)
        pl.addLayout(ph_row)

        self._preview_edit = QPlainTextEdit()
        self._preview_edit.setReadOnly(True)
        self._preview_edit.setStyleSheet('font-family: "Cascadia Code", "Consolas", monospace; font-size: 12px;')
        pl.addWidget(self._preview_edit, 1)

        root.addWidget(prev_card, 1)

        self._on_format_changed()

    def _on_format_changed(self) -> None:
        fmt = self._fmt_combo.currentData()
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
        self._on_template_changed()

    def _schedule_refresh_preview(self) -> None:
        self._dirty = True
        self._preview_timer.start(180 if self.isVisible() else 0)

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
        self.refresh_preview()

    def _on_csv_options_changed(self, checked: bool) -> None:
        if self._set_setting is not None:
            self._set_setting("export_csv_decimal_comma", "1" if checked else "0")
        self._schedule_refresh_preview()

    def csv_decimal_comma(self) -> bool:
        return self._chk_csv_decimal_comma.isChecked()

    def set_csv_decimal_comma(self, enabled: bool) -> None:
        self._chk_csv_decimal_comma.setChecked(bool(enabled))

    def _update_json_fields_header(self) -> None:
        checked = sum(1 for chk in self._json_field_checks.values() if chk.isChecked())
        total = len(self._json_field_checks)
        self._json_fields_lbl.setText(f"Pola w JSON ({checked}/{total} · nazwa zawsze):")
        has_wrapper = bool(
            self._json_field_checks.get("metadata_wrapper")
            and self._json_field_checks["metadata_wrapper"].isChecked()
        )
        self._chk_json_include_extras.setEnabled(has_wrapper)
        if has_wrapper:
            self._chk_json_include_extras.setToolTip(
                "Dołącza historię sesji z Areny Testów, sklepy oraz wpisy Dziennika notatek z datą i godziną do kopii JSON."
            )
        else:
            self._chk_json_include_extras.setToolTip(
                "Zaznacz pole „Nagłówek kopii (metadata)” poniżej, aby dołączyć Arenę Testów, sklepy i Dziennik."
            )

    def _on_json_options_changed(self) -> None:
        self._update_json_fields_header()
        self._schedule_refresh_preview()

    def selected_json_fields(self) -> set[str]:
        return {key for key, chk in self._json_field_checks.items() if chk.isChecked()}

    def json_omit_empty(self) -> bool:
        return self._chk_json_omit_empty.isChecked()

    def reset_json_export_options_to_defaults(self) -> None:
        """Przywraca domyślny zestaw pól JSON i wyłącza pomijanie pustych pól."""
        self.set_json_export_options(UI_DEFAULT_JSON_EXPORT_FIELDS, omit_empty=False)

    def set_json_export_options(
        self,
        fields: Iterable[str],
        *,
        omit_empty: bool | None = None,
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
        self._update_json_fields_header()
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
        prev_data = self._shop_scope_combo.currentData()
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

    def _scope_slug(self) -> str:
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
        out: list[Perfume] = []
        selected_sid = self.selected_shop_filter_id()
        for lt in self.selected_scopes():
            items = self._get_perfumes(lt)
            if lt == "shop" and selected_sid is not None:
                items = [p for p in items if p.shop_id == selected_sid]
            out.extend(items)
        return out

    def _extra_backup_data(self) -> tuple[list[object] | None, list[object] | None, list[Shop] | None]:
        has_wrapper = "metadata_wrapper" in self.selected_json_fields()
        if not has_wrapper:
            return None, None, None
        shops = list(self._shops_snapshot) if self._get_shops is not None else None
        if not self._chk_json_include_extras.isChecked():
            return None, None, shops
        sessions = self._get_ranking_sessions() if self._get_ranking_sessions is not None else None
        notes = self._get_perfume_notes() if self._get_perfume_notes is not None else None
        return sessions, notes, shops

    def _generate_text(self, items: list[Perfume], fmt: str, tmpl: str, profile_name: str = "") -> str:
        if fmt == "json":
            sessions, notes, shops = self._extra_backup_data()
            return export_json(
                items,
                template=tmpl,
                profile_name=profile_name,
                fields=self.selected_json_fields(),
                omit_empty=self.json_omit_empty(),
                ranking_sessions=sessions,
                perfume_notes=notes,
                shops=shops,
            )
        if fmt == "txt":
            return export_txt(items, template=tmpl)
        if fmt == "csv":
            return export_csv(items, decimal_comma=self.csv_decimal_comma())
        if fmt == "md":
            return export_markdown(items, profile_name=profile_name)
        return (
            "[Podgląd arkusza Excel .xlsx — kolumny: Ranking, Nazwa, Marka, Lista, Tier, Pojemność, "
            "Moja ocena, Fragrantica, Trwałość, Projekcja, Cena/Jakość, Masculine %, Modern %, "
            "Akordy, Piramida nut, Notatki, Cena, Cena/100ml, Linki]\n\n"
            + export_txt(items, template="ranking")
        )

    def refresh_preview(self) -> None:
        self._preview_timer.stop()
        self._dirty = False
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
        items: list[Perfume] = []
        for lt in scopes:
            chunk = by_scope.get(lt, [])
            if lt == "shop" and selected_sid is not None:
                chunk = [p for p in chunk if p.shop_id == selected_sid]
            items.extend(chunk)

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

        if not scopes:
            self._last_full_text = ""
            self._preview_edit.setPlainText(
                "Zaznacz co najmniej jedną listę powyżej (Moja Kolekcja, Lista Życzeń lub Oferta sklepu)."
            )
            self._btn_copy.setEnabled(False)
            self._btn_copy.setToolTip("Zaznacz co najmniej jedną listę do eksportu")
            self._btn_save.setEnabled(False)
            return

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
        can_copy = fmt != "xlsx" and bool(items)
        self._btn_copy.setEnabled(can_copy)
        self._btn_copy.setToolTip(
            "Kopiowanie do schowka nie jest obsługiwane dla arkuszy Excel (.xlsx) — użyj „Zapisz eksport do pliku...”"
            if fmt == "xlsx"
            else "Kopiuje pełną treść eksportu do schowka"
        )
        self._btn_save.setEnabled(bool(items))

    def _on_save(self) -> None:
        if self._preview_timer.isActive() or self._dirty:
            self.refresh_preview()
        elif self._get_shops is not None:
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
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz eksport", default_name, filter_map.get(fmt, "Wszystkie (*.*)"))
        if not path:
            return
        if not Path(path).suffix:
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
                shops=shops,
            )
            self.toastRequested.emit(f"✓ Zapisano {len(items)} perfum do {saved.name}")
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

    def _on_export_share_png(self) -> None:
        from src.ui.share_card_renderer import ShareCardConfigDialog, render_collection_share_card  # noqa: PLC0415

        items = self._current_perfumes()
        if not items:
            self.toastRequested.emit("⚠ Brak perfum do wygenerowania karty PNG")
            return
        prof = self._get_profile_name()
        default_title = f"Top Perfumy — {prof}" if prof else "Moje Top Perfumy"
        cfg = ShareCardConfigDialog(default_title=default_title, parent=self)
        if cfg.exec() != ShareCardConfigDialog.DialogCode.Accepted:
            return
        img = render_collection_share_card(
            items,
            title=cfg.selected_title(),
            palette=cfg.selected_palette(),
            max_items=cfg.selected_count(),
        )
        if cb := QApplication.clipboard():
            cb.setImage(img)
        if cfg.action_mode == "copy":
            self.toastRequested.emit("📋 Skopiowano kartę PNG do schowka")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Zapisz kartę kolekcjonerską PNG",
            f"moje_perfumy_top{cfg.selected_count()}.png",
            "Obraz PNG (*.png)",
        )
        if not path:
            self.toastRequested.emit("📋 Skopiowano kartę PNG do schowka")
            return
        if not path.lower().endswith(".png"):
            path = f"{path}.png"
        if img.save(path, "PNG"):
            self.toastRequested.emit(f"🖼️ Zapisano kartę PNG ({Path(path).name}) i skopiowano do schowka")
        else:
            self.toastRequested.emit("⚠ Nie udało się zapisać pliku PNG (obraz jest w schowku)")

    def _on_backup_db(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Zapisz pełną kopię bazy danych (.db)",
            "moje_perfumy_backup.db",
            "Baza SQLite (*.db)",
        )
        if not path:
            return
        if not Path(path).suffix:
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
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Wybierz kopię bazy danych (.db / .bak)",
            "",
            "Baza SQLite (*.db *.bak);;Wszystkie pliki (*.*)",
        )
        if not path:
            return
        self.restoreDatabaseRequested.emit(path)

    def _on_import_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Wybierz plik JSON do importu", "", "Pliki JSON (*.json)")
        if not path:
            return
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
