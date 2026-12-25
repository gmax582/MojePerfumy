"""Dialog Optymalizatora Zamówień Multi-Shop (porównanie planów podziału z wysyłką i kopiowanie zamówień)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume, Shop
from src.order_optimizer import OrderPlan, optimize_split_order
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format


class OrderOptimizerDialog(QDialog):
    """Wyznacza najtańszy podział Listy Życzeń między zapisane sklepy z uwzględnieniem wysyłki."""

    def __init__(
        self,
        targets: Sequence[Perfume],
        shops: Sequence[Shop],
        shop_perfumes: Sequence[Perfume],
        *,
        on_send_to_cart: Callable[[set[int]], None] | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🧮 Optymalizator Zamówień Multi-Shop")
        self.resize(900, 600)
        self._targets = list(targets)
        self._shops = list(shops)
        self._shop_perfumes = list(shop_perfumes)
        self._tagged_targets = [p for p in self._shop_perfumes if "Do dokupienia" in (p.user_tags or [])]
        self._on_send_to_cart = on_send_to_cart
        self._on_jump_perfume = on_jump_perfume
        self._plans: list[OrderPlan] = []
        self.selected_plan_shipping_pln: float = 0.0
        self.replace_cart: bool = False
        self._build_ui()
        self._recompute()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("🧮 Optymalizator Podziału Zamówienia między Sklepy")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        hint = QLabel("Zaznacz docelowe zapachy (np. z Listy Życzeń). Algorytm porównuje koszt z wysyłkami, progiem darmowej dostawy i liczbą paczek.")
        hint.setProperty("muted", True)
        hint.setWordWrap(True)
        root.addWidget(hint)

        opts_row = QHBoxLayout()
        opts_row.addWidget(QLabel("Źródło celów:"))
        self._target_source_combo = QComboBox()
        self._target_source_combo.addItem("Bieżąca lista / Lista Życzeń", "base")
        if self._tagged_targets:
            self._target_source_combo.addItem("Tag „Do dokupienia” (Sklepy)", "tagged")
            self._target_source_combo.addItem("Lista Życzeń + Do dokupienia", "both")
        self._target_source_combo.currentIndexChanged.connect(self._reload_target_list)
        opts_row.addWidget(self._target_source_combo)
        self._chk_same_kind = QCheckBox("Tylko ten sam rodzaj (flakon / odlewka)")
        self._chk_same_kind.setChecked(True)
        self._chk_same_kind.toggled.connect(self._recompute)
        self._chk_ph_fallback = QCheckBox("Uwzględnij ceny PH jako fallback")
        self._chk_ph_fallback.setChecked(False)
        self._chk_ph_fallback.toggled.connect(self._recompute)
        self._chk_allow_decants_unset = QCheckBox("Uwzględnij odlewki przy braku formy")
        self._chk_allow_decants_unset.setChecked(False)
        self._chk_allow_decants_unset.setToolTip(
            "Gdy pozycja docelowa nie ma ustawionej formy (Flakon/Odlewka), domyślnie preferowane są pełne flakony."
        )
        self._chk_allow_decants_unset.toggled.connect(self._recompute)
        opts_row.addWidget(self._chk_same_kind)
        opts_row.addWidget(self._chk_allow_decants_unset)
        opts_row.addWidget(self._chk_ph_fallback)
        opts_row.addStretch()
        root.addLayout(opts_row)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel("Pozycje docelowe:"))
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("🔎 Filtruj pozycje...")
        self._search_edit.textChanged.connect(self._apply_target_filter)
        ll.addWidget(self._search_edit)

        sel_row = QHBoxLayout()
        btn_all = QPushButton("Wszystkie")
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_none = QPushButton("Żadne")
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        sel_row.addWidget(btn_all)
        sel_row.addWidget(btn_none)
        sel_row.addStretch()
        ll.addLayout(sel_row)

        self._target_list = QListWidget()
        for p in self._targets:
            it = QListWidgetItem(p.display_title)
            it.setData(Qt.ItemDataRole.UserRole, p)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self._target_list.addItem(it)
        self._target_list.itemChanged.connect(lambda _it: self._recompute())
        self._target_list.itemDoubleClicked.connect(self._on_jump_selected_target)
        ll.addWidget(self._target_list, 1)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        plan_hdr = QHBoxLayout()
        plan_hdr.addWidget(QLabel("Widok planu:"))
        self._plan_combo = QComboBox()
        self._plan_combo.currentIndexChanged.connect(self._render_plan_text)
        plan_hdr.addWidget(self._plan_combo, 1)
        rl.addLayout(plan_hdr)

        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setWordWrap(True)
        rl.addWidget(self._status_lbl)
        self._plan_text = QPlainTextEdit()
        self._plan_text.setReadOnly(True)
        rl.addWidget(self._plan_text, 1)
        split.addWidget(right)
        split.setSizes([300, 580])
        root.addWidget(split, 1)

        btns = QHBoxLayout()
        self._btn_copy = QPushButton("📋 Kopiuj wybrany plan")
        self._btn_copy.clicked.connect(self._copy_plan)
        self._seller_copy_combo = QComboBox()
        self._seller_copy_combo.hide()
        self._btn_copy_seller = QPushButton("📨 Kopiuj 1 sprzedawcę")
        self._btn_copy_seller.clicked.connect(self._copy_single_seller)
        self._btn_copy_seller.hide()
        self._chk_replace_cart = QCheckBox("Zastąp koszyk")
        self._chk_replace_cart.setToolTip("Zastępuje wcześniej zaznaczone pozycje w Koszyku wybranym planem i ustawia koszt wysyłki")
        self._chk_replace_cart.setChecked(True)
        self._btn_cart = QPushButton("🛒 Otwórz oferty w Koszyku")
        self._btn_cart.setEnabled(False)
        self._btn_cart.clicked.connect(self._on_open_in_cart)
        btns.addWidget(self._btn_copy)
        btns.addWidget(self._seller_copy_combo)
        btns.addWidget(self._btn_copy_seller)
        btns.addWidget(self._chk_replace_cart)
        btns.addWidget(self._btn_cart)
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _reload_target_list(self) -> None:
        mode = str(self._target_source_combo.currentData() or "base") if hasattr(self, "_target_source_combo") else "base"
        if mode == "tagged":
            pool = list(self._tagged_targets)
        elif mode == "both":
            seen: set[int] = set()
            pool = []
            for p in (*self._targets, *self._tagged_targets):
                if p.id is not None and int(p.id) in seen:
                    continue
                if p.id is not None:
                    seen.add(int(p.id))
                pool.append(p)
        else:
            pool = list(self._targets)
        self._target_list.blockSignals(True)
        self._target_list.clear()
        for p in pool:
            it = QListWidgetItem(p.display_title)
            it.setData(Qt.ItemDataRole.UserRole, p)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self._target_list.addItem(it)
        self._target_list.blockSignals(False)
        self._recompute()

    def _apply_target_filter(self) -> None:
        q = self._search_edit.text().strip().casefold()
        for i in range(self._target_list.count()):
            it = self._target_list.item(i)
            if it is not None:
                it.setHidden(bool(q and q not in it.text().casefold()))

    def _set_all_checked(self, checked: bool) -> None:
        self._target_list.blockSignals(True)
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self._target_list.count()):
            it = self._target_list.item(i)
            if it is not None and not it.isHidden():
                it.setCheckState(state)
        self._target_list.blockSignals(False)
        self._recompute()

    def _on_jump_selected_target(self, item: QListWidgetItem) -> None:
        p = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(p, Perfume) and p.id is not None and self._on_jump_perfume is not None:
            self._on_jump_perfume(int(p.id))
            self.accept()

    def _selected_targets(self) -> list[Perfume]:
        out: list[Perfume] = []
        for i in range(self._target_list.count()):
            it = self._target_list.item(i)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                p = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(p, Perfume):
                    out.append(p)
        return out

    def _active_plans(self) -> list[OrderPlan]:
        idx = self._plan_combo.currentData()
        if isinstance(idx, int) and 0 <= idx < len(self._plans):
            return [self._plans[idx]]
        return list(self._plans)

    def _recompute(self) -> None:
        chosen = self._selected_targets()
        self._plans = optimize_split_order(
            chosen,
            self._shops,
            self._shop_perfumes,
            prefer_same_kind=self._chk_same_kind.isChecked(),
            allow_ph_fallback=self._chk_ph_fallback.isChecked(),
            allow_decants_when_kind_unset=self._chk_allow_decants_unset.isChecked(),
        )
        self._plan_combo.blockSignals(True)
        self._plan_combo.clear()
        if self._plans:
            self._plan_combo.addItem("Wszystkie plany (porównanie)", "all")
            for i, pl in enumerate(self._plans):
                self._plan_combo.addItem(f"{pl.label} — {pl.grand_total_pln:.2f} zł", i)
        self._plan_combo.blockSignals(False)

        if not self._plans:
            self._status_lbl.setText("Brak dopasowanych ofert z wpisaną ceną w sklepach dla zaznaczonych pozycji.")
            self._plan_text.clear()
            self._btn_copy.setEnabled(False)
            self._btn_cart.setEnabled(False)
            if hasattr(self, "_seller_copy_combo"):
                self._seller_copy_combo.clear()
                self._seller_copy_combo.hide()
            if hasattr(self, "_btn_copy_seller"):
                self._btn_copy_seller.hide()
            return

        best = self._plans[0]
        self._status_lbl.setText(
            f"Najlepszy plan pokrywa {best.covered_count}/{len(chosen)} poz. w {len(best.groups)} paczkach "
            f"— razem {best.grand_total_pln:.2f} zł (w tym wysyłki: {best.shipping_total_pln:.2f} zł)."
        )
        self._render_plan_text()
        self._btn_copy.setEnabled(True)
        self._btn_cart.setEnabled(self._on_send_to_cart is not None)

    def _render_plan_text(self) -> None:
        chosen_cnt = len(self._selected_targets())
        blocks: list[str] = []
        for plan in self._active_plans():
            blocks.append(f"=== {plan.label} ({plan.grand_total_pln:.2f} zł | {plan.covered_count}/{chosen_cnt} poz.) ===")
            for grp in plan.groups:
                blocks.append(plan.format_seller_message(grp))
                blocks.append("")
            if plan.missing_targets:
                miss_names = ", ".join(p.display_title for p in plan.missing_targets)
                blocks.append(f"Brak oferty w sklepach: {miss_names}")
            blocks.append("")
        self._plan_text.setPlainText("\n".join(blocks).strip())
        active = self._active_plans()
        if active:
            target_plan = active[0]
            if self._plan_combo.currentData() == "all":
                self._btn_cart.setText(f"🛒 Wyślij Plan #1 ({target_plan.grand_total_pln:.0f} zł)")
            else:
                self._btn_cart.setText("🛒 Otwórz plan w Koszyku")
            self._seller_copy_combo.clear()
            for idx, grp in enumerate(target_plan.groups):
                self._seller_copy_combo.addItem(f"{grp.shop.name} ({grp.total_pln:.0f} zł)", idx)
            show_single = len(target_plan.groups) >= 2
            self._seller_copy_combo.setVisible(show_single)
            self._btn_copy_seller.setVisible(show_single)
        else:
            self._seller_copy_combo.hide()
            self._btn_copy_seller.hide()

    def _copy_single_seller(self) -> None:
        active = self._active_plans()
        idx = self._seller_copy_combo.currentData()
        if not active or not isinstance(idx, int) or not (0 <= idx < len(active[0].groups)):
            return
        plan = active[0]
        txt = plan.format_seller_message(plan.groups[idx])
        copy_text_with_button_feedback(
            self._btn_copy_seller,
            txt,
            feedback_text="✓ Skopiowano!",
            reset_text="📨 Kopiuj 1 sprzedawcę",
        )

    def _on_open_in_cart(self) -> None:
        if not self._plans or self._on_send_to_cart is None:
            return
        active = self._active_plans()[0]
        offer_ids = {int(m.offer.id) for g in active.groups for m in g.items if m.offer.id is not None}
        if offer_ids:
            self.selected_plan_shipping_pln = float(active.shipping_total_pln)
            self.replace_cart = self._chk_replace_cart.isChecked()
            self._on_send_to_cart(offer_ids)
            self.accept()

    def _copy_plan(self) -> None:
        txt = self._plan_text.toPlainText().strip()
        if txt:
            copy_text_with_button_feedback(
                self._btn_copy,
                txt,
                feedback_text="✓ Skopiowano plan!",
                reset_text="📋 Kopiuj wybrany plan",
            )
