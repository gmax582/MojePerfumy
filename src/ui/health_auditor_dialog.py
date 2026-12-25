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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🏥 Audytor Jakości i Higieny Danych Kolekcji")
        self.resize(920, 600)
        self._db = db
        self._on_jump = on_jump_perfume
        self._on_enrich = on_enrich_perfumes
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
        self._btn_jump = QPushButton("👁 Pokaż pozycję")
        self._btn_jump.setEnabled(False)
        self._btn_jump.clicked.connect(self._on_jump_clicked)
        btns.addWidget(self._btn_fix_sel)
        btns.addWidget(self._btn_fix_all)
        btns.addWidget(self._btn_enrich_missing)
        btns.addWidget(self._btn_undo)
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
                it_s = QTableWidgetItem(_SEVERITY_LABELS.get(iss.severity, iss.severity.upper()))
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
        if row < 0:
            self._detail_lbl.setText(status_msg or "Zaznacz wiersz, aby podejrzeć szczegóły.")
            return
        it = self._table.item(row, 0)
        iss = it.data(Qt.ItemDataRole.UserRole + 1) if it is not None else None
        if not isinstance(iss, AuditIssue) or iss.perfume_id is None:
            self._detail_lbl.setText("")
            return
        p = self._db.get_perfume(int(iss.perfume_id))
        if p is None:
            self._detail_lbl.setText("")
            return
        if iss.autofix_kind == "clear_broken_image":
            self._detail_lbl.setText(f"Ścieżka do wyczyszczenia: {p.image_local_path}")
        elif iss.autofix_kind == "extract_raw_links":
            urls = extract_supported_urls_from_text(p.raw_input)
            preview = ", ".join(f"{k}={v}" for k, v in urls.items() if v)
            self._detail_lbl.setText(f"Wykryte linki w raw_input: {preview or 'brak'}")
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
            self._detail_lbl.setText("\n".join(lines_d))
        else:
            self._detail_lbl.setText(iss.message)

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
            elif kind == "delete_wl_dup":
                snaps = list(item.get("snapshots") or [])  # type: ignore[arg-type]
                if snaps:
                    self._db.restore_deleted_snapshots(snaps)
        self._btn_undo.setEnabled(bool(self._undo_fixes))
        self.fixed_any = bool(self._undo_fixes)
        self._refresh(status_msg="↩ Cofnięto ostatnią paczkę napraw.")

    def _on_jump_clicked(self) -> None:
        row = self._table.currentRow()
        if row < 0 or self._on_jump is None:
            return
        it = self._table.item(row, 0)
        pid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if isinstance(pid, int):
            self._on_jump(pid)
            self.accept()
