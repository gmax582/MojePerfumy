"""Dialog Optymalizatora Zamówień Multi-Shop (porównanie planów podziału z wysyłką i kopiowanie zamówień)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume, Shop
from src.order_optimizer import MatchedOffer, OrderPlan, SellerOrderGroup, _evaluate_assignment, optimize_split_order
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
        initial_qty_map: dict[int, int] | None = None,
        initial_price_overrides: dict[int, float] | None = None,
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
        self._initial_qty_map: dict[int, int] = dict(initial_qty_map or {})
        self._initial_price_overrides: dict[int, float] = dict(initial_price_overrides or {})
        self.mapped_qty_by_offer_id: dict[int, int] = {}
        self.mapped_price_overrides_by_offer_id: dict[int, float] = {}
        self._plans: list[OrderPlan] = []
        self._excluded_shop_ids: set[int] = set()
        self._manual_shop_overrides: dict[int, int] = {}
        self._updating_plan_table = False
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
        self._opt_mode_combo = QComboBox()
        self._opt_mode_combo.addItem("Cel: Najniższa kwota", "total")
        self._opt_mode_combo.addItem("Cel: Najlepsza cena / 100 ml", "per_100ml")
        self._opt_mode_combo.currentIndexChanged.connect(self._recompute)
        self._btn_shops_filter = QPushButton("Sklepy ▾")
        self._btn_shops_filter.setToolTip("Wyklucz tymczasowo niedostępne sklepy z optymalizacji")
        self._shops_menu = QMenu(self._btn_shops_filter)
        self._shop_filter_actions: dict[int, object] = {}
        for sh in self._shops:
            if sh.id is not None:
                sid = int(sh.id)
                act = self._shops_menu.addAction(sh.name)
                act.setCheckable(True)
                act.setChecked(True)
                act.toggled.connect(lambda checked, s_id=sid: self._on_shop_filter_toggled(s_id, checked))
                self._shop_filter_actions[sid] = act
        self._btn_shops_filter.setMenu(self._shops_menu)
        if not self._shop_filter_actions:
            self._btn_shops_filter.hide()
        opts_row.addWidget(self._chk_same_kind)
        opts_row.addWidget(self._chk_allow_decants_unset)
        opts_row.addWidget(self._chk_ph_fallback)
        opts_row.addWidget(self._opt_mode_combo)
        opts_row.addWidget(self._btn_shops_filter)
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
        self._plan_tabs = QTabWidget()
        self._plan_table = QTableWidget(0, 5)
        self._plan_table.setHorizontalHeaderLabels(["Pozycja", "Sklep (zmień)", "Cena", "zł/100ml", "Wysyłka sklepu"])
        ph = self._plan_table.horizontalHeader()
        ph.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        ph.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        ph.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ph.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        ph.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self._plan_table.verticalHeader().setVisible(False)
        self._plan_tabs.addTab(self._plan_table, "📊 Tabela planu")
        self._plan_text = QPlainTextEdit()
        self._plan_text.setReadOnly(True)
        self._plan_tabs.addTab(self._plan_text, "📨 Podgląd wiadomości")
        rl.addWidget(self._plan_tabs, 1)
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
        prev_states: dict[int, Qt.CheckState] = {}
        for i in range(self._target_list.count()):
            prev_it = self._target_list.item(i)
            if prev_it is not None:
                prev_p = prev_it.data(Qt.ItemDataRole.UserRole)
                if isinstance(prev_p, Perfume) and prev_p.id is not None:
                    prev_states[int(prev_p.id)] = prev_it.checkState()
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
            init_state = prev_states.get(int(p.id), Qt.CheckState.Checked) if p.id is not None else Qt.CheckState.Checked
            it.setCheckState(init_state)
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

    def _on_shop_filter_toggled(self, shop_id: int, checked: bool) -> None:
        if checked:
            self._excluded_shop_ids.discard(shop_id)
        else:
            self._excluded_shop_ids.add(shop_id)
            self._manual_shop_overrides = {
                tk: sv for tk, sv in self._manual_shop_overrides.items() if sv != shop_id
            }
        self._recompute()

    def _find_matching_offers_for_target(self, target: Perfume) -> list[tuple[Shop, Perfume, float, float | None]]:
        from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume  # noqa: PLC0415
        from src.shopping_cart import _resolve_offer_pricing_with_source  # noqa: PLC0415

        shops_by_id = {int(s.id): s for s in self._shops if s.id is not None and int(s.id) not in self._excluded_shop_ids}
        allow_ph = self._chk_ph_fallback.isChecked()
        target_idx = PerfumeMatchIndex([target])
        target_frag_url = (target.fragrantica_url or target.fragrantica_en_url or "").strip().rstrip("/").casefold()
        matches: dict[int, tuple[Shop, Perfume, float, float | None]] = {}
        for sp in self._shop_perfumes:
            if sp.shop_id is None or int(sp.shop_id) not in shops_by_id:
                continue
            sp_frag_url = (sp.fragrantica_url or sp.fragrantica_en_url or "").strip().rstrip("/").casefold()
            matched = bool(target_frag_url and sp_frag_url and target_frag_url == sp_frag_url)
            if not matched:
                for cand_nm in (*candidate_names_for_perfume(sp), sp.display_title):
                    if cand_nm and target_idx.find_match(cand_nm, mode="smart") is not None:
                        matched = True
                        break
            if not matched:
                continue
            pr, _v, per100, _src = _resolve_offer_pricing_with_source(sp, allow_ph_fallback=allow_ph)
            if pr is None or pr <= 0:
                continue
            sid = int(sp.shop_id)
            prev = matches.get(sid)
            if prev is None or pr < prev[2]:
                matches[sid] = (shops_by_id[sid], sp, float(pr), per100)
        return sorted(matches.values(), key=lambda x: x[2])

    def _apply_manual_overrides(self, base_plan: OrderPlan) -> OrderPlan:
        if not self._manual_shop_overrides:
            return base_plan
        chosen_targets = self._selected_targets()
        chosen_offers: list[MatchedOffer] = []
        missing: list[Perfume] = []
        base_map: dict[int, MatchedOffer] = {}
        for grp in base_plan.groups:
            for item in grp.items:
                if item.target.id is not None:
                    base_map[int(item.target.id)] = item
        for tgt in chosen_targets:
            tid = int(tgt.id) if tgt.id is not None else id(tgt)
            ovr_sid = self._manual_shop_overrides.get(tid)
            offers = self._find_matching_offers_for_target(tgt)
            picked: MatchedOffer | None = None
            if ovr_sid is not None:
                found = next((o for o in offers if o[0].id == ovr_sid), None)
                if found is not None:
                    sh, off, pr, p100 = found
                    picked = MatchedOffer(target=tgt, offer=off, shop=sh, price_pln=pr, per_100ml=p100)
            if picked is None and tgt.id is not None and int(tgt.id) in base_map:
                picked = base_map[int(tgt.id)]
            if picked is None:
                missing.append(tgt)
                continue
            chosen_offers.append(picked)
        return _evaluate_assignment(f"{base_plan.label} (edytowany)", chosen_offers, missing)

    def _on_override_shop_changed(self, target_key: int, shop_id: int) -> None:
        if self._updating_plan_table:
            return
        self._manual_shop_overrides[target_key] = shop_id
        self._render_plan_text()

    def _recompute(self) -> None:
        chosen = self._selected_targets()
        self._plans = optimize_split_order(
            chosen,
            self._shops,
            self._shop_perfumes,
            prefer_same_kind=self._chk_same_kind.isChecked(),
            allow_ph_fallback=self._chk_ph_fallback.isChecked(),
            allow_decants_when_kind_unset=self._chk_allow_decants_unset.isChecked(),
            optimize_by=str(self._opt_mode_combo.currentData() or "total") if hasattr(self, "_opt_mode_combo") else "total",
            excluded_shop_ids=set(self._excluded_shop_ids),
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
            if hasattr(self, "_plan_table"):
                self._plan_table.setRowCount(0)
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
        active_raw = self._active_plans()
        rendered_plans = [
            self._apply_manual_overrides(p) if i == 0 else p for i, p in enumerate(active_raw)
        ]
        if rendered_plans and self._manual_shop_overrides:
            top = rendered_plans[0]
            self._status_lbl.setText(
                f"Plan edytowany: {top.covered_count}/{chosen_cnt} poz. w {len(top.groups)} paczkach "
                f"— razem {top.grand_total_pln:.2f} zł (w tym wysyłki: {top.shipping_total_pln:.2f} zł)."
            )
        blocks: list[str] = []
        for plan in rendered_plans:
            blocks.append(f"=== {plan.label} ({plan.grand_total_pln:.2f} zł | {plan.covered_count}/{chosen_cnt} poz.) ===")
            for grp in plan.groups:
                blocks.append(plan.format_seller_message(grp))
                blocks.append("")
            if plan.missing_targets:
                miss_names = ", ".join(p.display_title for p in plan.missing_targets)
                blocks.append(f"Brak oferty w sklepach: {miss_names}")
            blocks.append("")
        self._plan_text.setPlainText("\n".join(blocks).strip())
        if hasattr(self, "_plan_table"):
            self._updating_plan_table = True
            self._plan_table.setRowCount(0)
            if rendered_plans:
                plan0 = rendered_plans[0]
                rows_list: list[tuple[SellerOrderGroup, MatchedOffer]] = [
                    (grp, item) for grp in plan0.groups for item in grp.items
                ]
                self._plan_table.setRowCount(len(rows_list))
                for r, (grp, m) in enumerate(rows_list):
                    tgt, pr, p100 = m.target, m.price_pln, m.per_100ml
                    self._plan_table.setItem(r, 0, QTableWidgetItem(tgt.display_title))
                    cb = QComboBox()
                    tkey = int(tgt.id) if tgt.id is not None else id(tgt)
                    offers = self._find_matching_offers_for_target(tgt)
                    for sh, _o, opr, _op100 in offers:
                        if sh.id is not None:
                            cb.addItem(f"{sh.name} ({opr:.2f} zł)", int(sh.id))
                    cur_sid = int(grp.shop.id) if grp.shop.id is not None else -1
                    pos = cb.findData(cur_sid)
                    if pos >= 0:
                        cb.setCurrentIndex(pos)
                    cb.currentIndexChanged.connect(
                        lambda _i, combo=cb, tk=tkey: self._on_override_shop_changed(tk, int(combo.currentData()))
                        if isinstance(combo.currentData(), int)
                        else None
                    )
                    self._plan_table.setCellWidget(r, 1, cb)
                    self._plan_table.setItem(r, 2, QTableWidgetItem(f"{pr:.2f} zł"))
                    self._plan_table.setItem(r, 3, QTableWidgetItem(f"{p100:.0f} zł" if p100 else "—"))
                    thr = grp.shop.free_shipping_threshold_pln
                    if grp.shipping_pln > 0 and thr and thr > 0 and grp.subtotal_pln < thr:
                        ship_txt = f"{grp.shipping_pln:.2f} zł (+{thr - grp.subtotal_pln:.0f} zł do gratis)"
                    elif grp.shipping_pln > 0:
                        ship_txt = f"{grp.shipping_pln:.2f} zł"
                    else:
                        ship_txt = "0.00 zł (gratis)"
                    self._plan_table.setItem(r, 4, QTableWidgetItem(ship_txt))
            self._updating_plan_table = False
        if rendered_plans:
            target_plan = rendered_plans[0]
            self._last_rendered_plan = target_plan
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
            self._last_rendered_plan = None
            self._seller_copy_combo.hide()
            self._btn_copy_seller.hide()

    def _copy_single_seller(self) -> None:
        plan = getattr(self, "_last_rendered_plan", None)
        if plan is None:
            active = self._active_plans()
            if not active:
                return
            plan = active[0]
        idx = self._seller_copy_combo.currentData()
        if not isinstance(idx, int) or not (0 <= idx < len(plan.groups)):
            return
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
        active = getattr(self, "_last_rendered_plan", None) or self._active_plans()[0]
        offer_ids = {int(m.offer.id) for g in active.groups for m in g.items if m.offer.id is not None}
        if offer_ids:
            self.mapped_qty_by_offer_id = {}
            self.mapped_price_overrides_by_offer_id = {}
            for g in active.groups:
                for m in g.items:
                    if m.offer.id is None:
                        continue
                    oid = int(m.offer.id)
                    if m.target.id is not None:
                        tid = int(m.target.id)
                        if tid in self._initial_qty_map and int(self._initial_qty_map[tid]) > 1:
                            self.mapped_qty_by_offer_id[oid] = int(self._initial_qty_map[tid])
                        if tid in self._initial_price_overrides:
                            self.mapped_price_overrides_by_offer_id[oid] = float(self._initial_price_overrides[tid])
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
