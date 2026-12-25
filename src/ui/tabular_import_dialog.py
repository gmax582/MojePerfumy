"""Kreator importu plików tabelarycznych (.csv / .tsv / .xlsx) z mapowaniem kolumn."""

from __future__ import annotations

from collections import Counter

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.database import PerfumeDatabase
from src.deduplicator import PerfumeMatchIndex
from src.tabular_importer import (
    TARGET_FIELDS,
    TabularSheetData,
    build_perfumes_from_rows,
    guess_column_mapping,
    load_tabular_file,
)
from src.ui.saved_views import profile_pref_key
from src.ui.shop_dialogs import NEW_SHOP_SENTINEL
from src.ui.shop_picker_widget import populate_shop_target_combo
from src.ui.widgets import set_plain_text_format, show_plain_message


class TabularImportDialog(QDialog):
    """Importuje arkusz CSV/TSV/XLSX z automatycznym i ręcznym mapowaniem kolumn."""

    def __init__(self, db: PerfumeDatabase, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("📥 Import CSV / TSV / XLSX z mapowaniem kolumn")
        self.resize(900, 600)
        self._db = db
        self._filepath = ""
        self._sheet = TabularSheetData(headers=[], rows=[])
        self._combos: list[QComboBox] = []
        self.imported_count = 0
        self.updated_count = 0
        self.imported_perfumes: list[object] = []
        self.should_auto_enrich = False
        self._dry_run_timer = QTimer(self)
        self._dry_run_timer.setSingleShot(True)
        self._dry_run_timer.setInterval(150)
        self._dry_run_timer.timeout.connect(self._update_dry_run_preview)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        btn_open = QPushButton("📂 Wybierz plik CSV / TSV / XLSX...")
        btn_open.setProperty("variant", "primary")
        btn_open.clicked.connect(self._on_open_file)
        self._target_list = QComboBox()
        self._target_list.addItem("Cel: Kolekcja", "owned")
        self._target_list.addItem("Cel: Lista Życzeń", "wishlist")
        self._target_list.addItem("Cel: Oferta sklepu", "shop")
        self._target_list.currentIndexChanged.connect(self._update_shop_picker_visibility)
        self._shop_combo = QComboBox()
        populate_shop_target_combo(
            self._shop_combo,
            self._db.list_shops(),
            active_shop_id=None,
            new_shop_sentinel=NEW_SHOP_SENTINEL,
        )
        self._shop_combo.currentIndexChanged.connect(self._update_shop_picker_visibility)
        self._shop_combo.hide()
        self._new_shop_edit = QLineEdit()
        self._new_shop_edit.setPlaceholderText("Nazwa nowego sklepu...")
        self._new_shop_edit.setMaximumWidth(190)
        self._new_shop_edit.hide()
        self._dup_combo = QComboBox()
        self._dup_combo.addItem("Duplikaty: Pomiń istniejące", "skip")
        self._dup_combo.addItem("Duplikaty: Uzupełnij puste pola", "merge_empty")
        self._dup_combo.addItem("Duplikaty: Nadpisz niepuste pola", "overwrite")
        self._dup_combo.addItem("Duplikaty: Dodaj kopię", "duplicate")
        self._dup_combo.currentIndexChanged.connect(self._on_dup_mode_changed)
        self._chk_merge_tx = QCheckBox("Dodaj też transakcję zakupu")
        self._chk_merge_tx.setToolTip("Tworzy wpis w Księdze także dla wierszy dopasowanych w trybie uzupełniania/nadpisywania (z ochroną przed duplikatem)")
        self._chk_merge_tx.hide()
        self._enc_combo = QComboBox()
        self._enc_combo.addItem("Kodowanie: Auto", "")
        self._enc_combo.addItem("UTF-8", "utf-8-sig")
        self._enc_combo.addItem("Windows-1250", "cp1250")
        self._enc_combo.addItem("Latin-1", "latin-1")
        self._enc_combo.setToolTip("Wymusza kodowanie znaków przy wczytywaniu plików CSV/TSV")
        self._enc_combo.currentIndexChanged.connect(self._on_encoding_changed)
        self._sheet_combo = QComboBox()
        self._sheet_combo.currentTextChanged.connect(self._on_sheet_changed)
        self._sheet_combo.hide()
        top.addWidget(btn_open)
        top.addWidget(self._target_list)
        top.addWidget(self._shop_combo)
        top.addWidget(self._new_shop_edit)
        top.addWidget(self._dup_combo)
        top.addWidget(self._chk_merge_tx)
        top.addWidget(self._enc_combo)
        top.addWidget(self._sheet_combo)
        top.addStretch()
        root.addLayout(top)

        # Przewijalny pasek mapowania kolumn (bez rozciągania okna przy szerokich arkuszach)
        self._map_scroll = QScrollArea()
        self._map_scroll.setWidgetResizable(True)
        self._map_scroll.setMaximumHeight(64)
        self._map_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._map_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._map_holder = QWidget()
        self._map_row = QHBoxLayout(self._map_holder)
        self._map_row.setContentsMargins(0, 2, 0, 2)
        self._map_row.setSpacing(6)
        self._map_scroll.setWidget(self._map_holder)
        root.addWidget(self._map_scroll)

        self._preview = QTableWidget(0, 0)
        self._preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._preview.verticalHeader().setVisible(False)
        root.addWidget(self._preview, 1)

        self._status_lbl = set_plain_text_format(QLabel("Wybierz plik źródłowy, aby zmapować kolumny."))
        self._status_lbl.setProperty("muted", True)
        root.addWidget(self._status_lbl)

        btns = QHBoxLayout()
        self._chk_auto_enrich = QCheckBox("🌐 Pobierz automatycznie dane z sieci dla nowych pozycji")
        self._chk_auto_enrich.setChecked(False)
        self._btn_import = QPushButton("✓ Importuj pozycje")
        self._btn_import.setProperty("variant", "primary")
        self._btn_import.setEnabled(False)
        self._btn_import.clicked.connect(lambda: self._on_import(show_summary=True))
        btns.addWidget(self._btn_import)
        btns.addWidget(self._chk_auto_enrich)
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.reject)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _update_shop_picker_visibility(self) -> None:
        is_shop = str(self._target_list.currentData() or "") == "shop"
        self._shop_combo.setVisible(is_shop)
        is_new = is_shop and self._shop_combo.currentData() == NEW_SHOP_SENTINEL
        self._new_shop_edit.setVisible(is_new)
        if self._sheet.rows:
            self._dry_run_timer.start()

    def _on_dup_mode_changed(self) -> None:
        mode = str(self._dup_combo.currentData() or "")
        self._chk_merge_tx.setVisible(mode in ("merge_empty", "overwrite"))
        if mode == "overwrite":
            self._status_lbl.setText("⚠ Tryb „Nadpisz niepuste pola” zastąpi istniejące dane wartościami z arkusza.")
        if self._sheet.rows:
            self._dry_run_timer.start()

    def _update_merge_tx_visibility(self) -> None:
        self._on_dup_mode_changed()

    def _on_encoding_changed(self) -> None:
        if self._filepath and not self._filepath.lower().endswith(".xlsx"):
            self.load_file(self._filepath)

    def _preset_key(self) -> str:
        pid = getattr(self._db, "active_profile_id", None)
        return profile_pref_key("tabular_map_presets", pid)

    def _header_signature(self, headers: list[str]) -> str:
        return "|".join(h.strip().casefold() for h in headers)

    def _load_saved_mapping(self, headers: list[str]) -> dict[int, str]:
        import json  # noqa: PLC0415

        getter = getattr(self._db, "get_setting", None)
        if getter is None or not headers:
            return {}
        try:
            presets = json.loads(getter(self._preset_key(), "") or "{}")
        except (ValueError, TypeError):
            return {}
        sig = self._header_signature(headers)
        saved = presets.get(sig) if isinstance(presets, dict) else None
        if not isinstance(saved, dict):
            return {}
        out: dict[int, str] = {}
        for k, v in saved.items():
            try:
                ci = int(k)
            except (TypeError, ValueError):
                continue
            if 0 <= ci < len(headers) and isinstance(v, str):
                out[ci] = v
        return out

    def _save_mapping_preset(self, headers: list[str], col_map: dict[int, str]) -> None:
        import json  # noqa: PLC0415

        getter = getattr(self._db, "get_setting", None)
        setter = getattr(self._db, "set_setting", None)
        if getter is None or setter is None or not headers:
            return
        try:
            presets = json.loads(getter(self._preset_key(), "") or "{}")
        except (ValueError, TypeError):
            presets = {}
        if not isinstance(presets, dict):
            presets = {}
        sig = self._header_signature(headers)
        presets.pop(sig, None)
        presets[sig] = {str(k): v for k, v in col_map.items()}
        while len(presets) > 20:
            presets.pop(next(iter(presets)))
        setter(self._preset_key(), json.dumps(presets, ensure_ascii=False))

    def _refresh_preview_headers(self) -> None:
        if not self._sheet.headers:
            return
        field_labels = dict(TARGET_FIELDS)
        counts = Counter(str(cb.currentData() or "") for cb in self._combos if str(cb.currentData() or ""))
        new_headers: list[str] = ["Status"]
        for idx, hdr in enumerate(self._sheet.headers):
            fk = str(self._combos[idx].currentData() or "") if idx < len(self._combos) else ""
            if not fk:
                new_headers.append(f"{hdr}\n(pomiń)")
            elif counts[fk] > 1:
                new_headers.append(f"⚠ {hdr}\n→ {field_labels.get(fk, fk)} (duplikat!)")
            else:
                new_headers.append(f"{hdr}\n→ {field_labels.get(fk, fk)}")
        self._preview.setHorizontalHeaderLabels(new_headers)
        for idx in range(len(self._sheet.headers)):
            hi = self._preview.horizontalHeaderItem(idx + 1)
            fk = str(self._combos[idx].currentData() or "") if idx < len(self._combos) else ""
            if hi is not None:
                pal = getattr(self, "_palette", None)
                if fk and counts[fk] > 1:
                    hi.setForeground(QColor(pal.danger if pal is not None else "#f87171"))
                elif fk:
                    hi.setForeground(QColor(pal.blue if pal is not None else "#60a5fa"))
                else:
                    hi.setForeground(QColor(pal.text_muted if pal is not None else "#94a3b8"))
        self._dry_run_timer.start()

    def _update_dry_run_preview(self) -> None:
        if not self._sheet.rows or not self._combos:
            return
        col_map = {idx: str(cb.currentData() or "") for idx, cb in enumerate(self._combos)}
        if "name" not in col_map.values():
            for r in range(self._preview.rowCount()):
                self._preview.setItem(r, 0, QTableWidgetItem("⚠ brak nazwy"))
            self._status_lbl.setText("⚠ Zmapuj najpierw kolumnę „Nazwa (wymagane)”.")
            return
        list_type = str(self._target_list.currentData() or "owned")
        raw_sid = self._shop_combo.currentData() if list_type == "shop" else None
        shop_id = int(raw_sid) if (isinstance(raw_sid, int) and raw_sid >= 0) else None
        dup_mode = str(self._dup_combo.currentData() or "skip")
        existing = (
            self._db.list_perfumes(list_type, shop_id=shop_id)
            if (list_type != "shop" or shop_id is not None)
            else []
        )
        idx = PerfumeMatchIndex()
        for ex in existing:
            if ex.id is not None:
                idx.add(ex.display_title, [ex.display_title, ex.official_name], perfume_id=int(ex.id))
        parsed_all = build_perfumes_from_rows(self._sheet.rows, col_map, list_type=list_type, shop_id=shop_id)
        empty_cnt = max(0, len(self._sheet.rows) - len(parsed_all))
        name_col = next((ci for ci, fk in col_map.items() if fk == "name"), None)
        add_cnt = upd_cnt = skip_cnt = 0
        row_statuses: list[str] = []
        for row_idx, row in enumerate(self._sheet.rows):
            raw_nm = row[name_col].strip() if (name_col is not None and name_col < len(row)) else ""
            if not raw_nm:
                row_statuses.append("⚠ bez nazwy")
                continue
            hit = idx.find_match_with_id(raw_nm, mode="smart")
            if hit is not None and hit[0] is not None and dup_mode != "duplicate":
                if dup_mode == "merge_empty":
                    upd_cnt += 1
                    row_statuses.append("~ do uzup.")
                elif dup_mode == "overwrite":
                    upd_cnt += 1
                    row_statuses.append("↻ nadpisz")
                else:
                    skip_cnt += 1
                    row_statuses.append("= pomiń")
            else:
                add_cnt += 1
                row_statuses.append("+ nowy")
                idx.add(raw_nm, [raw_nm], perfume_id=-(row_idx + 1))
        for r in range(min(self._preview.rowCount(), len(row_statuses))):
            it = QTableWidgetItem(row_statuses[r])
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._preview.setItem(r, 0, it)
        err_part = f" · !{empty_cnt} bez nazwy" if empty_cnt else ""
        self._status_lbl.setText(
            f"Podgląd: +{add_cnt} nowych · ~{upd_cnt} do aktualizacji · ={skip_cnt} pominiętych{err_part}"
        )

    def _on_sheet_changed(self, sheet_name: str) -> None:
        if self._filepath and sheet_name:
            self.load_file(self._filepath, sheet_name=sheet_name, _from_sheet_combo=True)

    def load_file(self, filepath: str, *, sheet_name: str | None = None, _from_sheet_combo: bool = False) -> None:
        enc = str(self._enc_combo.currentData() or "") if hasattr(self, "_enc_combo") else ""
        try:
            sheet = load_tabular_file(filepath, sheet_name=sheet_name, encoding=enc or None)
        except Exception as exc:  # noqa: BLE001 — bezpieczna granica dla uszkodzonych/zablokowanych plików xlsx
            show_plain_message(self, "Błąd odczytu pliku", f"Nie udało się wczytać arkusza:\n{exc}", icon=QMessageBox.Icon.Critical)
            return
        self._filepath = filepath
        self._sheet = sheet
        if not _from_sheet_combo:
            self._sheet_combo.blockSignals(True)
            self._sheet_combo.clear()
            if len(sheet.sheet_names) > 1:
                self._sheet_combo.addItems(sheet.sheet_names)
                if sheet.active_sheet in sheet.sheet_names:
                    self._sheet_combo.setCurrentText(sheet.active_sheet)
                self._sheet_combo.show()
            else:
                self._sheet_combo.hide()
            self._sheet_combo.blockSignals(False)

        while self._map_row.count():
            item = self._map_row.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._combos.clear()
        saved_map = self._load_saved_mapping(self._sheet.headers)
        guessed = saved_map or guess_column_mapping(self._sheet.headers)
        for col_idx, hdr in enumerate(self._sheet.headers):
            cb = QComboBox()
            cb.setMinimumWidth(155)
            cb.setToolTip(f"Kolumna: {hdr}")
            for fk, flbl in TARGET_FIELDS:
                cb.addItem(f"{hdr} → {flbl}", fk)
            if col_idx in guessed:
                pos = cb.findData(guessed[col_idx])
                if pos >= 0:
                    cb.setCurrentIndex(pos)
            cb.currentIndexChanged.connect(self._refresh_preview_headers)
            self._combos.append(cb)
            self._map_row.addWidget(cb)
        self._map_row.addStretch()

        self._preview.setColumnCount(len(self._sheet.headers) + 1)
        self._preview.setHorizontalHeaderLabels(["Status", *self._sheet.headers])
        shown = self._sheet.rows[:15]
        self._preview.setRowCount(len(shown))
        for r, row in enumerate(shown):
            self._preview.setItem(r, 0, QTableWidgetItem("..."))
            for c, val in enumerate(row[: len(self._sheet.headers)]):
                self._preview.setItem(r, c + 1, QTableWidgetItem(val))
        self._refresh_preview_headers()
        self._update_dry_run_preview()
        trunc_note = f" (podgląd: pierwsze 15 z {len(self._sheet.rows)})" if len(self._sheet.rows) > 15 else ""
        if trunc_note:
            self._status_lbl.setText(self._status_lbl.text() + trunc_note)
        self._btn_import.setEnabled(bool(self._sheet.rows))

    def _on_open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Wybierz plik arkusza", "", "Arkusze (*.csv *.tsv *.xlsx)")
        if path:
            self.load_file(path)

    def _on_import(self, *, show_summary: bool = False) -> None:
        col_map = {idx: str(cb.currentData() or "") for idx, cb in enumerate(self._combos)}
        mapped_fields = [v for v in col_map.values() if v]
        if "name" not in mapped_fields:
            self._status_lbl.setText("⚠ Zmapuj najpierw kolumnę „Nazwa (wymagane)”.")
            return
        dups_mapped = [fk for fk, cnt in Counter(mapped_fields).items() if cnt > 1]
        if dups_mapped:
            labels_map = dict(TARGET_FIELDS)
            nice_dups = [labels_map.get(fk, fk) for fk in dups_mapped]
            self._status_lbl.setText(f"⚠ Pole zmapowane wielokrotnie: {', '.join(nice_dups)}. Popraw mapowanie kolumn.")
            return

        list_type = str(self._target_list.currentData() or "owned")
        target_shop_id: int | None = None
        if list_type == "shop":
            raw_sid = self._shop_combo.currentData()
            if raw_sid == NEW_SHOP_SENTINEL:
                from src.ui.shop_picker_widget import validate_new_shop_name  # noqa: PLC0415

                clean_name, err_msg = validate_new_shop_name(
                    self._new_shop_edit.text(),
                    self._db.list_shops(),
                    allow_empty=False,
                )
                if err_msg:
                    self._status_lbl.setText(f"⚠ {err_msg}")
                    return
                created_shop = self._db.get_or_create_shop(clean_name)
                target_shop_id = int(created_shop.id) if created_shop.id is not None else None
            elif isinstance(raw_sid, int) and raw_sid >= 0:
                target_shop_id = raw_sid
            else:
                default_shop = self._db.ensure_default_shop()
                target_shop_id = int(default_shop.id) if default_shop.id is not None else None
        dup_mode = str(self._dup_combo.currentData() or "skip")
        self._save_mapping_preset(self._sheet.headers, col_map)
        parsed = build_perfumes_from_rows(self._sheet.rows, col_map, list_type=list_type, shop_id=target_shop_id)
        skipped_empty = max(0, len(self._sheet.rows) - len(parsed))
        existing = self._db.list_perfumes(list_type, shop_id=target_shop_id if list_type == "shop" else None)
        idx = PerfumeMatchIndex()
        by_id = {}
        for ex in existing:
            if ex.id is not None:
                by_id[int(ex.id)] = ex
                idx.add(ex.display_title, [ex.display_title, ex.official_name], perfume_id=int(ex.id))
        existing_tx_keys: set[tuple[int, str, float, str]] = set()
        if self._chk_merge_tx.isChecked() and dup_mode in ("merge_empty", "overwrite"):
            for etx in self._db.list_transactions():
                if etx.perfume_id is not None:
                    existing_tx_keys.add(
                        (int(etx.perfume_id), str(etx.tx_date or ""), round(float(etx.amount_pln or 0.0), 2), str(etx.tx_type or ""))
                    )

        merge_attrs = (
            "volume",
            "item_kind",
            "price",
            "user_notes",
            "brand",
            "concentration",
            "release_year",
            "gender",
            "official_name",
            "fragrantica_url",
            "perfumehub_url",
            "parfumo_url",
            "scento_url",
            "tier",
        )
        added = 0
        updated = 0
        skipped = 0
        for p, tx in parsed:
            hit = idx.find_match_with_id(p.display_title, mode="smart")
            if hit is not None and hit[0] is not None and dup_mode != "duplicate":
                if dup_mode in ("merge_empty", "overwrite"):
                    ex_p = by_id.get(int(hit[0]))
                    if ex_p is not None:
                        changed = False
                        force_ovr = dup_mode == "overwrite"
                        for attr in merge_attrs:
                            new_val = getattr(p, attr)
                            cur_val = getattr(ex_p, attr)
                            if new_val and ((force_ovr and new_val != cur_val) or (not cur_val)):
                                setattr(ex_p, attr, new_val)
                                changed = True
                        if p.user_rating > 0 and ((force_ovr and p.user_rating != ex_p.user_rating) or ex_p.user_rating <= 0):
                            ex_p.user_rating = p.user_rating
                            changed = True
                        if p.remaining_pct is not None and ((force_ovr and p.remaining_pct != ex_p.remaining_pct) or ex_p.remaining_pct is None):
                            ex_p.remaining_pct = p.remaining_pct
                            changed = True
                        if p.user_tags and ((force_ovr and list(p.user_tags) != list(ex_p.user_tags)) or not ex_p.user_tags):
                            ex_p.user_tags = list(p.user_tags)
                            changed = True
                        if changed:
                            self._db.update_perfume(ex_p)
                        tx_added = False
                        if self._chk_merge_tx.isChecked() and tx is not None and ex_p.id is not None:
                            tkey = (int(ex_p.id), str(tx.tx_date or ""), round(float(tx.amount_pln or 0.0), 2), str(tx.tx_type or ""))
                            if tkey not in existing_tx_keys:
                                tx.perfume_id = ex_p.id
                                self._db.add_transaction(tx)
                                existing_tx_keys.add(tkey)
                                tx_added = True
                        if changed or tx_added:
                            updated += 1
                        else:
                            skipped += 1
                        continue
                skipped += 1
                continue
            created = self._db.add_perfume(p)
            self.imported_perfumes.append(created)
            if created.id is not None:
                by_id[int(created.id)] = created
                idx.add(created.display_title, [created.display_title, created.official_name], perfume_id=int(created.id))
            if tx is not None and created.id is not None:
                tx.perfume_id = created.id
                self._db.add_transaction(tx)
            added += 1

        self.imported_count = added + updated
        self.updated_count = updated
        self.should_auto_enrich = bool(self._chk_auto_enrich.isChecked()) if hasattr(self, "_chk_auto_enrich") else False
        empty_note = f" · Pominięto bez nazwy: {skipped_empty}" if skipped_empty else ""
        msg = f"✓ Dodano: {added} · Uzupełniono: {updated} · Pominięto duplikatów: {skipped}{empty_note}"
        self._status_lbl.setText(msg)
        if show_summary:
            show_plain_message(self, "Wynik importu arkusza", msg, icon=QMessageBox.Icon.Information)
        if self.imported_count > 0:
            self.accept()
