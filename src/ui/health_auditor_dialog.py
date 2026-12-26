"""Dialog Audytora Jakości i Higieny Danych Kolekcji (wynik 0–100%, filtry, podgląd i Cofnij napraw)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.collection_auditor import AuditIssue, run_collection_health_audit
from src.database import PerfumeDatabase
from src.models import LIST_TYPE_LABELS, Perfume
from src.name_cleaner import extract_supported_urls_from_text
from src.ui.widgets import set_plain_text_format, show_plain_message

_SEVERITY_LABELS = {"high": "Wysoka", "medium": "Średnia", "low": "Niska"}
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}


class _SeveritySortItem(QTableWidgetItem):
    """Komórka wagi sortująca po priorytecie (Wysoka → Średnia → Niska)."""

    def __init__(self, text: str, rank: int) -> None:
        super().__init__(text)
        self._rank = int(rank)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _SeveritySortItem):
            return self._rank < other._rank
        return super().__lt__(other)
_CATEGORY_LABELS = {
    "duplicate": "Duplikat",
    "empty_offer": "Pusta oferta",
    "image": "Obrazek",
    "links": "Linki",
    "missing_meta": "Brak metadanych",
    "seasons": "Pory roku",
}


class HealthAuditorDialog(QDialog):
    """Ocenia higienę danych w bazie i oferuje selektywne, odwracalne naprawy z podglądem."""

    def __init__(
        self,
        db: PerfumeDatabase,
        *,
        on_jump_perfume: Callable[[int], None] | None = None,
        on_enrich_perfumes: Callable[[list[Perfume]], None] | None = None,
        on_compare_perfumes: Callable[[list[Perfume]], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🏥 Audytor Jakości i Higieny Danych Kolekcji")
        self.resize(920, 600)
        self._db = db
        self._on_jump = on_jump_perfume
        self._on_enrich = on_enrich_perfumes
        self._on_compare = on_compare_perfumes
        self._issues: list[AuditIssue] = []
        self._undo_fixes: list[list[dict[str, object]]] = []
        self.fixed_any = False
        self._build_ui()
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self._score_lbl = set_plain_text_format(QLabel(""))
        self._score_lbl.setProperty("sectionTitle", True)
        root.addWidget(self._score_lbl)

        flt_row = QHBoxLayout()
        self._flt_search = QLineEdit()
        self._flt_search.setClearButtonEnabled(True)
        self._flt_search.setPlaceholderText("🔎 Szukaj problemu lub nazwy zapachu...")
        self._flt_search.textChanged.connect(self._render_table)
        self._flt_sev = QComboBox()
        self._flt_sev.addItem("Waga: wszystkie", "")
        for sev_key in ("high", "medium", "low"):
            self._flt_sev.addItem(_SEVERITY_LABELS[sev_key], sev_key)
        self._flt_sev.currentIndexChanged.connect(self._render_table)
        self._flt_cat = QComboBox()
        self._flt_cat.addItem("Kategoria: wszystkie", "")
        for cat in ("duplicate", "empty_offer", "image", "links", "missing_meta", "seasons"):
            self._flt_cat.addItem(_CATEGORY_LABELS[cat], cat)
        self._flt_cat.currentIndexChanged.connect(self._render_table)
        btn_sel_all = QPushButton("Zaznacz wszystkie")
        btn_sel_all.setAutoDefault(False)
        btn_sel_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_desel_all = QPushButton("Odznacz wszystkie")
        btn_desel_all.setAutoDefault(False)
        btn_desel_all.clicked.connect(lambda: self._set_all_checked(False))
        flt_row.addWidget(self._flt_search, 1)
        flt_row.addWidget(self._flt_sev)
        flt_row.addWidget(self._flt_cat)
        flt_row.addWidget(btn_sel_all)
        flt_row.addWidget(btn_desel_all)
        root.addLayout(flt_row)

        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Waga", "Kategoria", "Problem", "Autofix"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSortingEnabled(True)
        self._table.verticalHeader().setVisible(False)
        self._table.itemSelectionChanged.connect(self._update_detail_preview)
        self._table.itemChanged.connect(lambda _it: self._update_fix_button_label())
        self._table.itemDoubleClicked.connect(lambda _it: self._on_jump_clicked())
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self._table, 1)

        self._detail_lbl = set_plain_text_format(QLabel("Zaznacz wiersz, aby podejrzeć szczegóły autofixu (np. wykryte linki lub ścieżkę)."))
        self._detail_lbl.setProperty("muted", True)
        self._detail_lbl.setWordWrap(True)
        root.addWidget(self._detail_lbl)

        # Kontekstowy pasek szybkiego uzupełniania braków metadanych inline (bez zamykania Audytora)
        from src.models import ITEM_KINDS, VALID_TIERS  # noqa: PLC0415

        self._inline_bar = QWidget()
        il = QHBoxLayout(self._inline_bar)
        il.setContentsMargins(0, 2, 0, 2)
        il.setSpacing(6)
        il.addWidget(QLabel("Szybka poprawa:"))
        self._inline_vol_edit = QLineEdit()
        self._inline_vol_edit.setPlaceholderText("Poj. np. 100ml")
        self._inline_vol_edit.setMaximumWidth(120)
        self._inline_kind_combo = QComboBox()
        self._inline_kind_combo.addItem("— Forma —", "")
        for k in ITEM_KINDS:
            if k:
                self._inline_kind_combo.addItem(k, k)
        self._inline_tier_combo = QComboBox()
        self._inline_tier_combo.addItem("— Tier —", "")
        for t in VALID_TIERS:
            if t:
                self._inline_tier_combo.addItem(f"Tier {t}", t)
        self._btn_inline_save = QPushButton("💾 Zapisz i następny")
        self._btn_inline_save.setProperty("variant", "primary")
        self._btn_inline_save.clicked.connect(self._on_inline_save_next)
        il.addWidget(self._inline_vol_edit)
        il.addWidget(self._inline_kind_combo)
        il.addWidget(self._inline_tier_combo)
        il.addWidget(self._btn_inline_save)
        il.addStretch()
        self._inline_bar.hide()
        root.addWidget(self._inline_bar)

        btns = QHBoxLayout()
        self._btn_fix_sel = QPushButton("🔧 Napraw zaznaczone")
        self._btn_fix_sel.setProperty("variant", "primary")
        self._btn_fix_sel.clicked.connect(self._on_autofix_checked)
        self._btn_fix_all = QPushButton("Napraw wszystkie bezpieczne")
        self._btn_fix_all.clicked.connect(self._on_autofix_all)
        self._btn_undo = QPushButton("↩ Cofnij naprawy")
        self._btn_undo.setEnabled(False)
        self._btn_undo.clicked.connect(self._on_undo_last_fix)
        self._btn_enrich_missing = QPushButton("🔄 Pobierz dane z sieci dla braków (0)")
        self._btn_enrich_missing.setToolTip("Wysyła pozycje z brakującymi porami roku lub linkami do kolejki pobierania danych")
        self._btn_enrich_missing.setVisible(self._on_enrich is not None)
        self._btn_enrich_missing.clicked.connect(self._on_enrich_missing_clicked)
        self._btn_compare_dup = QPushButton("⚖️ Porównaj duplikaty")
        self._btn_compare_dup.setEnabled(False)
        self._btn_compare_dup.hide()
        self._btn_compare_dup.clicked.connect(self._on_compare_duplicates_clicked)
        self._btn_peek = QPushButton("👁 Pokaż w tle")
        self._btn_peek.setToolTip("Przełącza zaznaczony zapach w głównym oknie bez zamykania Audytora")
        self._btn_peek.setEnabled(False)
        self._btn_peek.clicked.connect(self._on_peek_clicked)
        self._btn_jump = QPushButton("👁 Przejdź i zamknij")
        self._btn_jump.setEnabled(False)
        self._btn_jump.clicked.connect(self._on_jump_clicked)
        btns.addWidget(self._btn_fix_sel)
        btns.addWidget(self._btn_fix_all)
        btns.addWidget(self._btn_enrich_missing)
        btns.addWidget(self._btn_compare_dup)
        btns.addWidget(self._btn_undo)
        btns.addWidget(self._btn_peek)
        btns.addWidget(self._btn_jump)
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _refresh(self, *, status_msg: str = "") -> None:
        perfumes = [*self._db.list_perfumes("owned"), *self._db.list_perfumes("wishlist"), *self._db.list_perfumes("shop")]
        offers = self._db.list_decant_offers(active_only=True)
        rep = run_collection_health_audit(perfumes, decant_offers=offers)
        self._issues = rep.issues
        self._score_lbl.setText(f"🏥 Zdrowie kolekcji: {rep.score_pct}%  ({len(rep.issues)} uwag na {rep.checked_count} pozycji)")
        missing_pids = self._missing_enrich_perfume_ids()
        if hasattr(self, "_btn_enrich_missing"):
            self._btn_enrich_missing.setText(f"🔄 Pobierz dane z sieci dla braków ({len(missing_pids)})")
            self._btn_enrich_missing.setEnabled(self._on_enrich is not None and bool(missing_pids))
        if hasattr(self, "_btn_fix_all"):
            has_safe_fix = any(iss.autofix_kind and iss.autofix_kind != "remove_wishlist_owned_dup" for iss in self._issues)
            self._btn_fix_all.setEnabled(has_safe_fix)
        self._render_table(status_msg=status_msg)

    def _missing_enrich_perfume_ids(self) -> list[int]:
        seen: set[int] = set()
        out: list[int] = []
        for iss in self._issues:
            if iss.perfume_id is not None and iss.category in ("seasons", "links") and iss.autofix_kind != "extract_raw_links":
                pid = int(iss.perfume_id)
                if pid not in seen:
                    seen.add(pid)
                    out.append(pid)
        return out

    def _on_enrich_missing_clicked(self) -> None:
        if self._on_enrich is None:
            return
        targets: list[Perfume] = []
        for pid in self._missing_enrich_perfume_ids():
            p = self._db.get_perfume(pid)
            if p is not None:
                targets.append(p)
        if targets:
            self._on_enrich(targets)
            self._detail_lbl.setText(f"🔄 Wysłano {len(targets)} pozycji do pobierania danych z sieci.")
            self.accept()

    @staticmethod
    def _issue_check_key(iss: AuditIssue) -> tuple[str, int | None, str, tuple[int, ...]]:
        return (iss.autofix_kind, iss.perfume_id, iss.category, iss.related_perfume_ids)

    def _render_table(self, *, status_msg: str = "") -> None:
        prev_checked: dict[tuple[str, int | None, str, tuple[int, ...]], bool] = getattr(self, "_checked_issue_keys", {})
        if self._table.rowCount() > 0:
            for r in range(self._table.rowCount()):
                it = self._table.item(r, 0)
                if it is None or not (it.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                    continue
                old_iss = it.data(Qt.ItemDataRole.UserRole + 1)
                if isinstance(old_iss, AuditIssue):
                    prev_checked[self._issue_check_key(old_iss)] = it.checkState() == Qt.CheckState.Checked
        self._checked_issue_keys = prev_checked
        q = self._flt_search.text().strip().casefold()
        f_sev = str(self._flt_sev.currentData() or "")
        f_cat = str(self._flt_cat.currentData() or "")
        shown = [
            iss
            for iss in self._issues
            if (not f_sev or iss.severity == f_sev)
            and (not f_cat or iss.category == f_cat)
            and (
                not q
                or q in f"{iss.category} {_CATEGORY_LABELS.get(iss.category, '')} {_SEVERITY_LABELS.get(iss.severity, '')} {iss.message}".casefold()
            )
        ]
        was_sort = self._table.isSortingEnabled()
        self._table.setSortingEnabled(False)
        self._table.blockSignals(True)
        try:
            self._table.setRowCount(len(shown))
            for r, iss in enumerate(shown):
                it_s = _SeveritySortItem(
                    _SEVERITY_LABELS.get(iss.severity, iss.severity.upper()),
                    _SEVERITY_RANK.get(iss.severity, 9),
                )
                if iss.perfume_id is not None:
                    it_s.setData(Qt.ItemDataRole.UserRole, int(iss.perfume_id))
                it_s.setData(Qt.ItemDataRole.UserRole + 1, iss)
                if iss.autofix_kind:
                    it_s.setFlags(it_s.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    ikey = self._issue_check_key(iss)
                    if ikey in prev_checked:
                        default_state = Qt.CheckState.Checked if prev_checked[ikey] else Qt.CheckState.Unchecked
                    else:
                        # Usuwanie duplikatu z Listy Życzeń wymaga świadomego zaznaczenia użytkownika
                        default_state = (
                            Qt.CheckState.Unchecked
                            if iss.autofix_kind == "remove_wishlist_owned_dup"
                            else Qt.CheckState.Checked
                        )
                    it_s.setCheckState(default_state)
                self._table.setItem(r, 0, it_s)
                self._table.setItem(r, 1, QTableWidgetItem(_CATEGORY_LABELS.get(iss.category, iss.category)))
                self._table.setItem(r, 2, QTableWidgetItem(iss.message))
                if iss.autofix_kind == "remove_wishlist_owned_dup":
                    fix_lbl = "Usuń z Życzeń (Cofnij)"
                elif iss.autofix_kind:
                    fix_lbl = "Dostępny"
                else:
                    fix_lbl = "Ręcznie"
                self._table.setItem(r, 3, QTableWidgetItem(fix_lbl))
        finally:
            self._table.blockSignals(False)
            self._table.setSortingEnabled(was_sort)
        self._update_fix_button_label()
        self._update_detail_preview(status_msg=status_msg)

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._table.blockSignals(True)
        try:
            for r in range(self._table.rowCount()):
                it = self._table.item(r, 0)
                if it is not None and (it.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                    it.setCheckState(state)
        finally:
            self._table.blockSignals(False)
        self._update_fix_button_label()

    def _update_fix_button_label(self) -> None:
        cnt = 0
        visible_keys: set[tuple[str, int | None, str, tuple[int, ...]]] = set()
        for r in range(self._table.rowCount()):
            it = self._table.item(r, 0)
            if it is not None and (it.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                iss_row = it.data(Qt.ItemDataRole.UserRole + 1)
                if isinstance(iss_row, AuditIssue):
                    visible_keys.add(self._issue_check_key(iss_row))
                if it.checkState() == Qt.CheckState.Checked:
                    cnt += 1
        prev_checked: dict[tuple[str, int | None, str, tuple[int, ...]], bool] = getattr(self, "_checked_issue_keys", {})
        all_fixable_keys = {self._issue_check_key(iss) for iss in self._issues if iss.autofix_kind}
        hidden_checked = sum(
            1 for k, is_on in prev_checked.items() if is_on and k in all_fixable_keys and k not in visible_keys
        )
        if cnt and hidden_checked:
            self._btn_fix_sel.setText(f"🔧 Napraw zaznaczone ({cnt}, +{hidden_checked} ukrytych)")
            self._btn_fix_sel.setToolTip(
                f"Naprawia {cnt} widocznych zaznaczonych pozycji ({hidden_checked} innych zaznaczonych jest ukrytych przez filtr)."
            )
        elif cnt:
            self._btn_fix_sel.setText(f"🔧 Napraw zaznaczone ({cnt})")
            self._btn_fix_sel.setToolTip("")
        elif hidden_checked:
            self._btn_fix_sel.setText(f"🔧 Napraw zaznaczone (0, +{hidden_checked} ukrytych)")
            self._btn_fix_sel.setToolTip(f"{hidden_checked} zaznaczonych pozycji jest ukrytych przez aktywny filtr.")
        else:
            self._btn_fix_sel.setText("🔧 Napraw zaznaczone")
            self._btn_fix_sel.setToolTip("")
        self._btn_fix_sel.setEnabled(cnt > 0)

    def _update_detail_preview(self, *, status_msg: str = "") -> None:
        row = self._table.currentRow()
        if hasattr(self, "_btn_jump"):
            self._btn_jump.setEnabled(row >= 0 and self._on_jump is not None)
        if hasattr(self, "_btn_peek"):
            self._btn_peek.setEnabled(row >= 0 and self._on_jump is not None)
        iss = None
        if row >= 0:
            it_cur = self._table.item(row, 0)
            maybe_iss = it_cur.data(Qt.ItemDataRole.UserRole + 1) if it_cur is not None else None
            if isinstance(maybe_iss, AuditIssue):
                iss = maybe_iss
        if hasattr(self, "_inline_bar"):
            show_inline = iss is not None and iss.category == "missing_meta" and iss.perfume_id is not None
            self._inline_bar.setVisible(show_inline)
            if show_inline and iss is not None and iss.perfume_id is not None:
                p_obj = self._db.get_perfume(int(iss.perfume_id))
                if p_obj is not None:
                    self._inline_vol_edit.setText(p_obj.volume or "")
                    ik = self._inline_kind_combo.findData(p_obj.item_kind or "")
                    self._inline_kind_combo.setCurrentIndex(ik if ik >= 0 else 0)
                    it_t = self._inline_tier_combo.findData(p_obj.tier or "")
                    self._inline_tier_combo.setCurrentIndex(it_t if it_t >= 0 else 0)
        if hasattr(self, "_btn_compare_dup"):
            dup_ids: list[int] = []
            if iss is not None and iss.category == "duplicate":
                seen_d: set[int] = set()
                for cand_id in (iss.perfume_id, *iss.related_perfume_ids):
                    if cand_id is not None and int(cand_id) not in seen_d:
                        seen_d.add(int(cand_id))
                        dup_ids.append(int(cand_id))
            can_cmp = len(dup_ids) >= 2
            self._btn_compare_dup.setVisible(can_cmp)
            self._btn_compare_dup.setEnabled(can_cmp)
        if row < 0:
            self._detail_lbl.setText(status_msg or "Zaznacz wiersz, aby podejrzeć szczegóły.")
            return
        it = self._table.item(row, 0)
        iss = it.data(Qt.ItemDataRole.UserRole + 1) if it is not None else None
        if not isinstance(iss, AuditIssue) or iss.perfume_id is None:
            self._detail_lbl.setText(status_msg)
            return
        p = self._db.get_perfume(int(iss.perfume_id))
        if p is None:
            self._detail_lbl.setText(status_msg)
            return
        if iss.autofix_kind == "clear_broken_image":
            detail = f"Ścieżka do wyczyszczenia: {p.image_local_path}"
        elif iss.autofix_kind == "extract_raw_links":
            urls = extract_supported_urls_from_text(p.raw_input)
            preview = ", ".join(f"{k}={v}" for k, v in urls.items() if v)
            detail = f"Wykryte linki w raw_input: {preview or 'brak'}"
        elif iss.category == "duplicate":
            ids_to_show = list(iss.related_perfume_ids) if iss.related_perfume_ids else [int(p.id)]
            lines_d = [iss.message]
            for rid in ids_to_show[:4]:
                rp = self._db.get_perfume(int(rid))
                if rp is None:
                    continue
                meta = " · ".join(
                    x
                    for x in (
                        LIST_TYPE_LABELS.get(rp.list_type, rp.list_type),
                        rp.brand,
                        rp.item_kind,
                        rp.volume,
                        f"Ocena: {rp.user_rating:.1f}" if rp.user_rating > 0 else "",
                        f"Tier {rp.tier}" if rp.tier else "",
                    )
                    if x
                )
                lines_d.append(f"• #{rp.id}: {rp.display_title} ({meta})")
            detail = "\n".join(lines_d)
        else:
            detail = iss.message
        self._detail_lbl.setText(f"{status_msg}\n{detail}" if status_msg else detail)

    def _apply_fixes_for(self, issues: list[AuditIssue]) -> None:
        undo_batch: list[dict[str, object]] = []
        changed = 0
        for iss in issues:
            if not iss.autofix_kind or iss.perfume_id is None:
                continue
            if iss.autofix_kind == "clear_broken_image":
                p = self._db.get_perfume(iss.perfume_id)
                if p is not None and p.image_local_path:
                    undo_batch.append({"kind": "image", "perfume_id": int(p.id), "prev_path": p.image_local_path})  # type: ignore[arg-type]
                    p.image_local_path = ""
                    self._db.update_perfume(p)
                    changed += 1
            elif iss.autofix_kind == "extract_raw_links":
                p = self._db.get_perfume(iss.perfume_id)
                if p is not None:
                    urls = extract_supported_urls_from_text(p.raw_input)
                    prev_fields: dict[str, str] = {}
                    for fk, val in urls.items():
                        if val and not getattr(p, fk, ""):
                            prev_fields[fk] = str(getattr(p, fk, ""))
                            setattr(p, fk, val)
                    if prev_fields:
                        undo_batch.append({"kind": "links", "perfume_id": int(p.id), "prev_fields": prev_fields})  # type: ignore[arg-type]
                        self._db.update_perfume(p)
                        changed += 1
            elif iss.autofix_kind == "deactivate_empty_offer":
                for off in self._db.list_decant_offers(active_only=True):
                    if off.perfume_id == iss.perfume_id:
                        undo_batch.append(
                            {
                                "kind": "offer",
                                "perfume_id": int(off.perfume_id),
                                "price_per_ml": off.price_per_ml,
                                "keep_ml": off.keep_ml,
                                "note": off.note,
                            }
                        )
                        self._db.upsert_decant_offer(off.perfume_id, price_per_ml=off.price_per_ml, keep_ml=off.keep_ml, active=False, note=off.note)
                        changed += 1
            elif iss.autofix_kind == "remove_wishlist_owned_dup":
                p = self._db.get_perfume(iss.perfume_id)
                if p is not None and p.list_type == "wishlist" and p.id is not None:
                    snaps = self._db.snapshot_perfumes_for_undo([int(p.id)])
                    self._db.delete_perfume(int(p.id))
                    undo_batch.append({"kind": "delete_wl_dup", "snapshots": snaps})
                    changed += 1
        msg = ""
        if changed:
            self.fixed_any = True
            self._undo_fixes.append(undo_batch)
            self._btn_undo.setEnabled(True)
            msg = f"✓ Wykonano {changed} napraw (możesz cofnąć)."
        self._refresh(status_msg=msg)

    def _on_autofix_checked(self) -> None:
        selected: list[AuditIssue] = []
        for r in range(self._table.rowCount()):
            it = self._table.item(r, 0)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                iss = it.data(Qt.ItemDataRole.UserRole + 1)
                if isinstance(iss, AuditIssue) and iss.autofix_kind:
                    selected.append(iss)
        self._apply_fixes_for(selected)

    def _on_autofix_all(self) -> None:
        safe_all = [iss for iss in self._issues if iss.autofix_kind and iss.autofix_kind != "remove_wishlist_owned_dup"]
        if not safe_all:
            return
        if self._flt_search.text().strip() or self._flt_sev.currentData() or self._flt_cat.currentData():
            reply = show_plain_message(
                self,
                "Napraw wszystkie bezpieczne problemy",
                f"Aktywny filtr ukrywa część listy. Naprawić wszystkie {len(safe_all)} bezpieczne problemy w całej kolekcji?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._apply_fixes_for(safe_all)

    def _on_undo_last_fix(self) -> None:
        if not self._undo_fixes:
            return
        batch = self._undo_fixes.pop()
        for item in reversed(batch):
            kind = item.get("kind")
            if kind == "image":
                p = self._db.get_perfume(int(item["perfume_id"]))  # type: ignore[arg-type]
                if p is not None:
                    p.image_local_path = str(item.get("prev_path") or "")
                    self._db.update_perfume(p)
            elif kind == "links":
                p = self._db.get_perfume(int(item["perfume_id"]))  # type: ignore[arg-type]
                prev_fields = dict(item.get("prev_fields") or {})  # type: ignore[arg-type]
                if p is not None:
                    for fk, old_val in prev_fields.items():
                        setattr(p, fk, old_val)
                    self._db.update_perfume(p)
            elif kind == "offer":
                self._db.upsert_decant_offer(
                    int(item["perfume_id"]),  # type: ignore[arg-type]
                    price_per_ml=float(item["price_per_ml"]),  # type: ignore[arg-type]
                    keep_ml=float(item["keep_ml"]),  # type: ignore[arg-type]
                    active=True,
                    note=str(item.get("note") or ""),
                )
            elif kind == "meta":
                self._db.update_user_fields(
                    int(item["perfume_id"]),  # type: ignore[arg-type]
                    volume=str(item.get("prev_volume") or ""),
                    item_kind=str(item.get("prev_item_kind") or ""),
                    tier=str(item.get("prev_tier") or ""),
                )
            elif kind == "delete_wl_dup":
                snaps = list(item.get("snapshots") or [])  # type: ignore[arg-type]
                if snaps:
                    self._db.restore_deleted_snapshots(snaps)
        self._btn_undo.setEnabled(bool(self._undo_fixes))
        self.fixed_any = bool(self._undo_fixes)
        self._refresh(status_msg="↩ Cofnięto ostatnią paczkę napraw.")

    def _on_inline_save_next(self) -> None:
        from src.ui.perfume_actions import _validate_volume_input  # noqa: PLC0415

        row = self._table.currentRow()
        if row < 0:
            return
        it = self._table.item(row, 0)
        iss = it.data(Qt.ItemDataRole.UserRole + 1) if it is not None else None
        if not isinstance(iss, AuditIssue) or iss.perfume_id is None:
            return
        p = self._db.get_perfume(int(iss.perfume_id))
        if p is None or p.id is None:
            return
        validated_vol = _validate_volume_input(self, self._inline_vol_edit.text())
        if validated_vol is None:
            return
        new_vol = validated_vol
        new_kind = str(self._inline_kind_combo.currentData() or "")
        new_tier = str(self._inline_tier_combo.currentData() or "")
        if new_vol == (p.volume or "") and new_kind == (p.item_kind or "") and new_tier == (p.tier or ""):
            self._detail_lbl.setText("ℹ Nie wprowadzono żadnych zmian.")
            return
        prev_key = self._issue_check_key(iss)
        undo_entry: dict[str, object] = {
            "kind": "meta",
            "perfume_id": int(p.id),
            "prev_volume": p.volume or "",
            "prev_item_kind": p.item_kind or "",
            "prev_tier": p.tier or "",
        }
        self._db.update_user_fields(int(p.id), volume=new_vol, item_kind=new_kind, tier=new_tier)
        self._undo_fixes.append([undo_entry])
        self._btn_undo.setEnabled(True)
        self.fixed_any = True
        self._refresh(status_msg=f"✓ Zapisano metadane dla „{p.display_title}”.")
        if self._table.rowCount() > 0:
            same_row_still_there = False
            if row < self._table.rowCount():
                cur_it = self._table.item(row, 0)
                cur_iss = cur_it.data(Qt.ItemDataRole.UserRole + 1) if cur_it is not None else None
                if isinstance(cur_iss, AuditIssue) and self._issue_check_key(cur_iss) == prev_key:
                    same_row_still_there = True
            next_row = min(row + 1 if same_row_still_there else row, self._table.rowCount() - 1)
            self._table.selectRow(next_row)

    def _on_compare_duplicates_clicked(self) -> None:
        row = self._table.currentRow()
        if row < 0:
            return
        it = self._table.item(row, 0)
        iss = it.data(Qt.ItemDataRole.UserRole + 1) if it is not None else None
        if not isinstance(iss, AuditIssue) or iss.category != "duplicate":
            return
        seen: set[int] = set()
        items: list[Perfume] = []
        for cid in (iss.perfume_id, *iss.related_perfume_ids):
            if cid is not None and int(cid) not in seen:
                seen.add(int(cid))
                p = self._db.get_perfume(int(cid))
                if p is not None:
                    items.append(p)
        if len(items) < 2:
            return
        if self._on_compare is not None:
            self._on_compare(items[:4])
            return
        from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415

        dlg = ComparePerfumesDialog(items[:4], parent=self)
        dlg.exec()

    def _on_peek_clicked(self) -> None:
        row = self._table.currentRow()
        if row < 0 or self._on_jump is None:
            return
        it = self._table.item(row, 0)
        pid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if isinstance(pid, int):
            self._on_jump(pid)

    def _on_jump_clicked(self) -> None:
        row = self._table.currentRow()
        if row < 0 or self._on_jump is None:
            return
        it = self._table.item(row, 0)
        pid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if isinstance(pid, int):
            self._on_jump(pid)
            self.accept()
