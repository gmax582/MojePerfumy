"""Dialog Asystenta Prezentowego (Gift Concierge) dla osób spoza aplikacji."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.database import PerfumeDatabase
from src.db_gifts_mixin import GiftRecipient
from src.gift_concierge import GiftSuggestion, recommend_gifts
from src.models import LIST_TYPE_LABELS, Perfume
from src.ui.widgets import set_plain_text_format, show_plain_message

_PREFS_SETTING_KEY = "gift_concierge_prefs"


class _NumSortItem(QTableWidgetItem):
    """Komórka tabeli sortowana numerycznie."""

    def __init__(self, text: str, val: float | None) -> None:
        super().__init__(text)
        self._val = val

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumSortItem):
            if self._val is None and other._val is None:
                return False
            if self._val is None:
                return False
            if other._val is None:
                return True
            return self._val < other._val
        return super().__lt__(other)


class GiftConciergeDialog(QDialog):
    """Dobiera prezenty na podstawie gustu, twardych wykluczeń nut, płci i budżetu PLN."""

    def __init__(
        self,
        db: PerfumeDatabase,
        candidates: Sequence[Perfume],
        *,
        on_jump_perfume: Callable[[int], None] | None = None,
        on_add_wishlist: Callable[[Perfume], None] | None = None,
        on_add_to_cart: Callable[[int], None] | None = None,
        on_compare_items: Callable[[list[Perfume]], None] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🎁 Asystent Prezentowy (Gift Concierge)")
        self.resize(960, 620)
        self._db = db
        self._candidates = list(candidates)
        self._on_jump_perfume = on_jump_perfume
        self._on_add_wishlist = on_add_wishlist
        self._on_add_to_cart = on_add_to_cart
        self._on_compare_items = on_compare_items
        self._get_setting_cb = get_setting_cb or (getattr(db, "get_setting", None) if db is not None else None)
        self._set_setting_cb = set_setting_cb or (getattr(db, "set_setting", None) if db is not None else None)
        self._editing_recipient_id: int | None = None
        self._loading_recipient = False
        self._added_wl_keys: set[int] = set()
        self._deleted_recipients_stack: list[GiftRecipient] = []
        self._last_hits: list[GiftSuggestion] = []
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(180)
        self._filter_timer.timeout.connect(self._recompute)
        self._build_ui()
        self._load_filter_prefs()
        self._refresh_saved()
        self._recompute()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🎁 Dobór prezentu dla osoby spoza bazy")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        r1 = QHBoxLayout()
        self._name_edit = QLineEdit()
        self._name_edit.setClearButtonEnabled(True)
        self._name_edit.setPlaceholderText("Dla kogo (np. Mama, Kasia)...")
        self._liked_edit = QLineEdit()
        self._liked_edit.setClearButtonEnabled(True)
        self._liked_edit.setPlaceholderText("Lubiane nuty/akordy (np. wanilia, róża, cytrusy)...")
        self._liked_edit.textChanged.connect(lambda _t: self._filter_timer.start())
        self._avoid_edit = QLineEdit()
        self._avoid_edit.setClearButtonEnabled(True)
        self._avoid_edit.setPlaceholderText("Wyklucz (np. oud, kadzidło, skóra)...")
        self._avoid_edit.textChanged.connect(lambda _t: self._filter_timer.start())
        r1.addWidget(self._name_edit)
        r1.addWidget(self._liked_edit, 1)
        r1.addWidget(self._avoid_edit, 1)
        root.addLayout(r1)

        r_hist = QHBoxLayout()
        self._history_edit = QLineEdit()
        self._history_edit.setClearButtonEnabled(True)
        self._history_edit.setPlaceholderText("Notatki o poprzednich prezentach / preferencjach (np. uwielbia Chanel Chance)...")
        r_hist.addWidget(self._history_edit, 1)
        root.addLayout(r_hist)

        r2 = QHBoxLayout()
        self._gender_combo = QComboBox()
        self._gender_combo.addItem("Płeć: dowolna", "")
        self._gender_combo.addItem("Kobiety", "kobiety")
        self._gender_combo.addItem("Mężczyźni", "mężczyźni")
        self._gender_combo.addItem("Unisex", "unisex")
        self._gender_combo.currentIndexChanged.connect(self._on_gender_changed)
        self._chk_strict_gender = QCheckBox("Ścisły filtr płci")
        self._chk_strict_gender.setEnabled(False)
        self._chk_strict_gender.setToolTip("Ukrywa zapachy o przeciwnej płci zamiast obniżać ich wynik")
        self._chk_strict_gender.toggled.connect(self._on_pref_changed)
        self._budget_spin = QDoubleSpinBox()
        self._budget_spin.setRange(0.0, 5000.0)
        self._budget_spin.setValue(350.0)
        self._budget_spin.setSpecialValueText("bez limitu")
        self._budget_spin.setSuffix(" zł")
        self._budget_spin.valueChanged.connect(self._on_pref_changed)
        self._chk_unpriced = QCheckBox("Pokaż też bez ceny (na końcu)")
        self._chk_unpriced.setChecked(False)
        self._chk_unpriced.toggled.connect(self._on_pref_changed)
        self._list_filter = QComboBox()
        self._list_filter.addItem("Źródło: wszystkie listy", "")
        self._list_filter.addItem("Kolekcja", "owned")
        self._list_filter.addItem("Lista życzeń", "wishlist")
        self._list_filter.addItem("Sklepy", "shop")
        self._list_filter.currentIndexChanged.connect(self._on_pref_changed)
        self._sort_combo = QComboBox()
        self._sort_combo.addItem("Sort: dopasowanie", "score")
        self._sort_combo.addItem("Sort: najtańsze", "cheapest")
        self._sort_combo.currentIndexChanged.connect(self._recompute)
        self._limit_spin = QSpinBox()
        self._limit_spin.setRange(3, 100)
        self._limit_spin.setValue(12)
        self._limit_spin.setPrefix("Top ")
        self._limit_spin.valueChanged.connect(self._on_pref_changed)
        r2.addWidget(self._gender_combo)
        r2.addWidget(self._chk_strict_gender)
        r2.addWidget(self._budget_spin)
        r2.addWidget(self._chk_unpriced)
        r2.addWidget(self._list_filter)
        r2.addWidget(self._sort_combo)
        r2.addWidget(self._limit_spin)
        root.addLayout(r2)

        r3 = QHBoxLayout()
        self._btn_save = QPushButton("💾 Zapisz profil osoby")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.clicked.connect(self._on_save_recipient)
        self._btn_new = QPushButton("＋ Nowa osoba")
        self._btn_new.clicked.connect(self._on_clear_recipient_form)
        self._saved_combo = QComboBox()
        self._saved_combo.currentIndexChanged.connect(self._sync_action_buttons)
        self._btn_load = QPushButton("📂 Wczytaj")
        self._btn_load.clicked.connect(self._on_load_recipient)
        self._btn_del = QPushButton("🗑 Usuń osobę")
        self._btn_del.setProperty("variant", "danger")
        self._btn_del.clicked.connect(self._on_delete_recipient)
        self._btn_undo_del = QPushButton("↩ Cofnij")
        self._btn_undo_del.setToolTip("Przywróć ostatnio usunięty profil osoby")
        self._btn_undo_del.hide()
        self._btn_undo_del.clicked.connect(self._on_undo_delete_recipient)
        r3.addWidget(self._btn_save)
        r3.addWidget(self._btn_new)
        r3.addWidget(self._saved_combo, 1)
        r3.addWidget(self._btn_load)
        r3.addWidget(self._btn_del)
        r3.addWidget(self._btn_undo_del)
        root.addLayout(r3)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["Propozycja", "Lista", "Dopasowanie", "Cena", "Powody"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.verticalHeader().setVisible(False)
        self._table.itemSelectionChanged.connect(self._sync_action_buttons)
        self._table.itemDoubleClicked.connect(lambda _it: self._on_jump_selected())
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self._table, 1)

        self._empty_lbl = set_plain_text_format(QLabel("Brak propozycji spełniających obecne kryteria — zwiększ budżet, zmień źródło lub zaznacz „Pokaż też bez ceny”."))
        self._empty_lbl.setProperty("muted", True)
        self._empty_lbl.setWordWrap(True)
        self._empty_lbl.hide()
        root.addWidget(self._empty_lbl)

        btns = QHBoxLayout()
        self._btn_jump = QPushButton("👁 Pokaż zapach")
        self._btn_jump.setEnabled(False)
        self._btn_jump.clicked.connect(self._on_jump_selected)
        self._btn_wl = QPushButton("＋ Na Listę życzeń")
        self._btn_wl.setEnabled(False)
        self._btn_wl.clicked.connect(self._on_add_selected_wishlist)
        self._btn_cart = QPushButton("🛒 Do Koszyka")
        self._btn_cart.setEnabled(False)
        self._btn_cart.clicked.connect(self._on_add_selected_cart)
        self._btn_compare = QPushButton("⚖️ Porównaj (2–4)")
        self._btn_compare.setEnabled(False)
        self._btn_compare.clicked.connect(self._on_compare_selected)
        self._btn_copy = QPushButton("📋 Kopiuj krótką listę")
        self._btn_copy.clicked.connect(self._on_copy_shortlist)
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        btns.addWidget(self._btn_jump)
        btns.addWidget(self._btn_wl)
        btns.addWidget(self._btn_cart)
        btns.addWidget(self._btn_compare)
        btns.addWidget(self._btn_copy)
        btns.addWidget(self._status_lbl, 1)
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _load_filter_prefs(self) -> None:
        if self._get_setting_cb is None:
            return
        try:
            raw = str(self._get_setting_cb(_PREFS_SETTING_KEY, "") or "").strip()
            data = json.loads(raw) if raw else {}
        except (ValueError, TypeError, OSError):
            return
        if not isinstance(data, dict):
            return
        self._loading_recipient = True
        try:
            if isinstance(data.get("budget"), (int, float)):
                self._budget_spin.setValue(float(data["budget"]))
            if isinstance(data.get("include_unpriced"), bool):
                self._chk_unpriced.setChecked(data["include_unpriced"])
            if isinstance(data.get("list_filter"), str):
                idx = self._list_filter.findData(data["list_filter"])
                if idx >= 0:
                    self._list_filter.setCurrentIndex(idx)
            if isinstance(data.get("limit"), int):
                self._limit_spin.setValue(max(3, min(100, data["limit"])))
            if isinstance(data.get("strict_gender"), bool):
                self._chk_strict_gender.setChecked(data["strict_gender"])
            if isinstance(data.get("sort_mode"), str):
                idx_s = self._sort_combo.findData(data["sort_mode"])
                if idx_s >= 0:
                    self._sort_combo.setCurrentIndex(idx_s)
        finally:
            self._loading_recipient = False

    def _save_filter_prefs(self) -> None:
        if self._set_setting_cb is None or self._loading_recipient:
            return
        payload = {
            "budget": float(self._budget_spin.value()),
            "include_unpriced": self._chk_unpriced.isChecked(),
            "list_filter": str(self._list_filter.currentData() or ""),
            "limit": int(self._limit_spin.value()),
            "strict_gender": self._chk_strict_gender.isChecked(),
            "sort_mode": str(self._sort_combo.currentData() or "score"),
        }
        try:
            self._set_setting_cb(_PREFS_SETTING_KEY, json.dumps(payload))
        except (TypeError, OSError):
            return

    def _on_gender_changed(self) -> None:
        self._chk_strict_gender.setEnabled(bool(self._gender_combo.currentData()))
        self._recompute()

    def _on_pref_changed(self) -> None:
        self._save_filter_prefs()
        self._recompute()

    def _recompute(self) -> None:
        if self._loading_recipient:
            return
        src_filter = str(self._list_filter.currentData() or "")
        pool = [p for p in self._candidates if not src_filter or p.list_type == src_filter]
        bud = float(self._budget_spin.value())
        gender_pref = str(self._gender_combo.currentData() or "")
        strict_g = self._chk_strict_gender.isChecked() and bool(gender_pref)
        inc_unpriced = self._chk_unpriced.isChecked()
        sort_mode = str(self._sort_combo.currentData() or "score")
        limit_val = int(self._limit_spin.value())
        hits = recommend_gifts(
            pool,
            liked_keywords=self._liked_edit.text(),
            avoided_keywords=self._avoid_edit.text(),
            gender_pref=gender_pref,
            strict_gender=strict_g,
            budget_pln=bud if bud > 0 else None,
            include_unpriced=inc_unpriced,
            limit=max(len(pool), limit_val) if sort_mode == "cheapest" else limit_val,
        )
        if sort_mode == "cheapest":
            hits.sort(key=lambda g: (g.price_pln is None, g.price_pln if g.price_pln is not None else 1e9, -g.score))
            hits = hits[:limit_val]
        self._last_hits = hits
        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(hits))
        for r, h in enumerate(hits):
            it_n = QTableWidgetItem(h.perfume.display_title)
            it_n.setData(Qt.ItemDataRole.UserRole, h.perfume)
            self._table.setItem(r, 0, it_n)
            self._table.setItem(r, 1, QTableWidgetItem(LIST_TYPE_LABELS.get(h.perfume.list_type, h.perfume.list_type)))
            self._table.setItem(r, 2, _NumSortItem(f"{h.score}%", float(h.score)))
            pr_txt = f"{h.price_pln:.0f} zł" if h.price_pln is not None else "—"
            self._table.setItem(r, 3, _NumSortItem(pr_txt, h.price_pln))
            self._table.setItem(r, 4, QTableWidgetItem(" · ".join(h.reasons) or "—"))
        self._table.setSortingEnabled(True)
        unpriced_hidden = 0
        if bud > 0 and not inc_unpriced:
            from src.shopping_cart import _resolve_offer_pricing_with_source  # noqa: PLC0415

            unpriced_hidden = sum(1 for p in pool if _resolve_offer_pricing_with_source(p)[0] is None)
        excluded_est = max(0, len(pool) - len(hits) - unpriced_hidden)
        if hasattr(self, "_status_lbl"):
            self._status_lbl.setText(
                f"Pokazano: {len(hits)} / {len(pool)} · bez ceny ukryto: {unpriced_hidden} · odrzucono/limit: {excluded_est}"
            )
        if hasattr(self, "_empty_lbl"):
            if not hits:
                self._empty_lbl.setText(
                    "Brak propozycji spełniających obecne kryteria — zwiększ budżet, zmień źródło lub zaznacz „Pokaż też bez ceny”."
                    if bud > 0
                    else "Brak propozycji spełniających obecne kryteria — zmień filtry nut, płci lub źródła."
                )
            self._empty_lbl.setVisible(not hits)
        self._sync_action_buttons()

    def _sync_action_buttons(self) -> None:
        has_saved = self._saved_combo.count() > 0
        if hasattr(self, "_btn_load"):
            self._btn_load.setEnabled(has_saved)
        if hasattr(self, "_btn_del"):
            self._btn_del.setEnabled(has_saved)
        p = self._selected_perfume()
        if hasattr(self, "_btn_jump"):
            self._btn_jump.setEnabled(self._on_jump_perfume is not None and p is not None and p.id is not None)
        if hasattr(self, "_btn_wl"):
            already = p is not None and (p.list_type == "wishlist" or id(p) in self._added_wl_keys)
            self._btn_wl.setText("✓ Na Liście życzeń" if already else "＋ Na Listę życzeń")
            self._btn_wl.setEnabled(self._on_add_wishlist is not None and p is not None and not already)
        if hasattr(self, "_btn_cart"):
            self._btn_cart.setEnabled(
                self._on_add_to_cart is not None
                and p is not None
                and p.id is not None
                and p.list_type in ("wishlist", "shop")
            )
        if hasattr(self, "_btn_compare"):
            sel_items = self._selected_perfumes()
            self._btn_compare.setEnabled(self._on_compare_items is not None and 2 <= len(sel_items) <= 4)
        if hasattr(self, "_btn_copy"):
            self._btn_copy.setEnabled(bool(self._last_hits))

    def _selected_perfumes(self) -> list[Perfume]:
        sm = self._table.selectionModel()
        if sm is None:
            return []
        rows = sorted({idx.row() for idx in sm.selectedRows()})
        out: list[Perfume] = []
        for r in rows:
            it = self._table.item(r, 0)
            p = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(p, Perfume):
                out.append(p)
        return out

    def _on_add_selected_cart(self) -> None:
        p = self._selected_perfume()
        if p is not None and p.id is not None and self._on_add_to_cart is not None:
            self._on_add_to_cart(int(p.id))
            self.accept()

    def _on_compare_selected(self) -> None:
        sel = self._selected_perfumes()
        if 2 <= len(sel) <= 4 and self._on_compare_items is not None:
            self._on_compare_items(sel)

    def _selected_perfume(self) -> Perfume | None:
        row = self._table.currentRow()
        if row < 0:
            return None
        it = self._table.item(row, 0)
        p = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        return p if isinstance(p, Perfume) else None

    def _on_jump_selected(self) -> None:
        p = self._selected_perfume()
        if p is not None and p.id is not None and self._on_jump_perfume is not None:
            self._on_jump_perfume(int(p.id))
            self.accept()

    def _on_add_selected_wishlist(self) -> None:
        p = self._selected_perfume()
        if p is not None and self._on_add_wishlist is not None and p.list_type != "wishlist" and id(p) not in self._added_wl_keys:
            self._on_add_wishlist(p)
            self._added_wl_keys.add(id(p))
            self._status_lbl.setText(f"✓ Dodano „{p.display_title}” na Listę życzeń")
            self._sync_action_buttons()

    def _on_copy_shortlist(self) -> None:
        if self._table.rowCount() == 0:
            return
        by_obj = {id(h.perfume): h for h in self._last_hits}
        who = self._name_edit.text().strip() or "Prezent"
        lines = [f"Pomysły na prezent ({who}):"]
        cnt = 0
        for r in range(self._table.rowCount()):
            it0 = self._table.item(r, 0)
            p = it0.data(Qt.ItemDataRole.UserRole) if it0 is not None else None
            h = by_obj.get(id(p)) if isinstance(p, Perfume) else None
            if h is None:
                continue
            cnt += 1
            pr_txt = f"{h.price_pln:.0f} zł" if h.price_pln is not None else "brak ceny"
            lines.append(f"{cnt}. {h.perfume.display_title} ({h.score}%, {pr_txt})")
        cb = QApplication.clipboard()
        if cb is not None and cnt > 0:
            cb.setText("\n".join(lines))
            self._status_lbl.setText(f"✓ Skopiowano {cnt} pomysłów do schowka")

    def _on_clear_recipient_form(self) -> None:
        self._editing_recipient_id = None
        self._loading_recipient = True
        self._name_edit.clear()
        self._liked_edit.clear()
        self._avoid_edit.clear()
        self._history_edit.clear()
        self._budget_spin.setValue(350.0)
        self._gender_combo.setCurrentIndex(0)
        self._loading_recipient = False
        self._btn_save.setText("💾 Zapisz profil osoby")
        self._recompute()

    def _on_save_recipient(self) -> None:
        name = self._name_edit.text().strip()
        if not name:
            self._status_lbl.setText("⚠ Podaj nazwę osoby (np. Mama, Kasia) przed zapisaniem profilu.")
            self._name_edit.setFocus()
            return
        bud = float(self._budget_spin.value())
        rec = GiftRecipient(
            name=name,
            liked_keywords=self._liked_edit.text().strip(),
            avoided_keywords=self._avoid_edit.text().strip(),
            gender_pref=str(self._gender_combo.currentData() or ""),
            budget_pln=bud if bud > 0 else None,
            history_notes=self._history_edit.text().strip(),
        )
        if self._editing_recipient_id is not None:
            old_rec = next((r for r in self._db.list_gift_recipients() if r.id == self._editing_recipient_id), None)
            if old_rec is not None and old_rec.name.strip().casefold() != name.casefold():
                reply_ow = show_plain_message(
                    self,
                    "Zmieniono imię profilu",
                    f"Masz wczytany profil „{old_rec.name}”, a wpisano „{name}”.\n\n"
                    f"• Tak — nadpisz istniejący profil „{old_rec.name}”\n"
                    f"• Nie — zapisz „{name}” jako NOWĄ osobę\n"
                    "• Anuluj — wróć bez zmian",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply_ow == QMessageBox.StandardButton.Cancel:
                    return
                if reply_ow == QMessageBox.StandardButton.No:
                    self._editing_recipient_id = None
            if self._editing_recipient_id is not None:
                updated = self._db.update_gift_recipient(self._editing_recipient_id, rec)
                if updated is None:
                    self._status_lbl.setText("⚠ Nie udało się zaktualizować profilu (mógł zostać usunięty).")
                    self._refresh_saved()
                    return
                saved_id = self._editing_recipient_id
                self._status_lbl.setText(f"✓ Zaktualizowano profil „{name}”")
            else:
                created = self._db.add_gift_recipient(rec)
                saved_id = created.id
                self._editing_recipient_id = saved_id
                self._btn_save.setText("💾 Zaktualizuj profil osoby")
                self._status_lbl.setText(f"✓ Zapisano nowy profil „{name}”")
        else:
            created = self._db.add_gift_recipient(rec)
            saved_id = created.id
            self._editing_recipient_id = saved_id
            self._btn_save.setText("💾 Zaktualizuj profil osoby")
            self._status_lbl.setText(f"✓ Zapisano nowy profil „{name}”")
        self._refresh_saved(select_id=saved_id)

    def _refresh_saved(self, *, select_id: int | None = None) -> None:
        self._saved_combo.clear()
        for rec in self._db.list_gift_recipients():
            self._saved_combo.addItem(rec.name, rec.id)
        if select_id is not None:
            idx = self._saved_combo.findData(select_id)
            if idx >= 0:
                self._saved_combo.setCurrentIndex(idx)
        self._sync_action_buttons()

    def _on_load_recipient(self) -> None:
        rid = self._saved_combo.currentData()
        rec = next((x for x in self._db.list_gift_recipients() if x.id == rid), None)
        if rec is None:
            return
        self._editing_recipient_id = int(rec.id) if rec.id is not None else None
        self._loading_recipient = True
        self._name_edit.setText(rec.name)
        self._liked_edit.setText(rec.liked_keywords)
        self._avoid_edit.setText(rec.avoided_keywords)
        self._history_edit.setText(rec.history_notes)
        self._budget_spin.setValue(float(rec.budget_pln or 0.0))
        idx = self._gender_combo.findData(rec.gender_pref)
        if idx >= 0:
            self._gender_combo.setCurrentIndex(idx)
        self._loading_recipient = False
        self._btn_save.setText("💾 Zaktualizuj profil osoby")
        self._status_lbl.setText(f"Wczytano profil „{rec.name}”")
        self._recompute()

    def _on_delete_recipient(self, *, confirm: bool = True) -> None:
        rid = self._saved_combo.currentData()
        if not isinstance(rid, int):
            return
        name = self._saved_combo.currentText()
        if confirm:
            reply = show_plain_message(
                self,
                "Usuń profil obdarowywanej osoby",
                f"Usunąć zapisany profil „{name}”?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        deleted_rec = next((x for x in self._db.list_gift_recipients() if x.id == rid), None)
        if self._db.delete_gift_recipient(rid):
            if deleted_rec is not None:
                self._deleted_recipients_stack.append(deleted_rec)
                if hasattr(self, "_btn_undo_del"):
                    self._btn_undo_del.show()
            if self._editing_recipient_id == rid:
                self._on_clear_recipient_form()
            self._refresh_saved()
            self._status_lbl.setText(f"🗑 Usunięto profil „{name}” (możesz cofnąć)")

    def _on_undo_delete_recipient(self) -> None:
        if not self._deleted_recipients_stack:
            return
        rec = self._deleted_recipients_stack.pop()
        restored = self._db.add_gift_recipient(rec)
        if hasattr(self, "_btn_undo_del"):
            self._btn_undo_del.setVisible(bool(self._deleted_recipients_stack))
        self._refresh_saved(select_id=restored.id)
        self._status_lbl.setText(f"↩ Przywrócono profil „{rec.name}”")

    def done(self, result: int) -> None:
        if hasattr(self, "_filter_timer") and self._filter_timer.isActive():
            self._filter_timer.stop()
        super().done(result)
