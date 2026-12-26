"""Kontekstowy pasek akcji zbiorczych (F4) wyświetlany przy zaznaczeniu ≥ 2 perfum."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.models import ITEM_KINDS, REMAINING_PCT_PRESETS, VALID_TIERS, Shop, UserProfile
from src.ui.detail_panel import QUICK_TAGS
from src.ui.widgets import (
    FlowLayout,
    escape_qt_mnemonic,
    populate_copy_to_menu,
    populate_other_profiles_menu,
)


class BatchActionBar(QFrame):
    """Pasek masowej edycji pojawiający się nad listą, gdy zaznaczono co najmniej 2 pozycje."""

    setTierRequested = Signal(str)  # "S".."D" lub "" (wyczyść)
    setKindRequested = Signal(str)  # "Flakon"... lub "" (wyczyść)
    setRatingRequested = Signal(object)
    setVolumeRequested = Signal(str)  # np. "100ml" lub "" (wyczyść)
    setPriceRequested = Signal(str)  # np. "18 zł" lub "" (wyczyść)
    setRemainingPctRequested = Signal(object)  # int (0..100) lub None (wyczyść)
    copyNamesRequested = Signal(str)  # "plain" | "details" | "links"
    exportSelectedRequested = Signal()
    shareCardSelectedRequested = Signal()
    addToCapsuleRequested = Signal()
    createPriceAlertsRequested = Signal()
    addTagRequested = Signal(str)
    removeTagRequested = Signal(str)
    addTagsRequested = Signal(list)
    removeTagsRequested = Signal(list)
    refreshRequested = Signal()
    refreshSourceRequested = Signal(str)
    compareRequested = Signal()
    sendToArenaRequested = Signal()
    sendToCartRequested = Signal()
    moveListRequested = Signal()
    moveToShopRequested = Signal(int)  # target_shop_id
    copyToTargetRequested = Signal(str, object)  # target_list ('owned'|'wishlist'|'shop'), target_shop_id | None
    copyToProfileRequested = Signal(int, str)  # target_profile_id, target_list ('owned'|'wishlist'|'shop')
    deleteRequested = Signal()
    clearSelectionRequested = Signal()

    def __init__(self, list_type: str = "owned", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._list_type = list_type
        self._count = 0
        self._other_profiles: list[UserProfile] = []
        self._available_shops: list[Shop] = []
        self._current_shop_id: int | None = None
        self._move_shop_menu: QMenu | None = None
        self._btn_move_shop: QPushButton | None = None
        self._quick_tags: list[str] = list(QUICK_TAGS)
        self._item_kinds: list[str] = list(ITEM_KINDS)

        self.setProperty("card", "subtle")
        self._build_ui()
        self.hide()

    def _build_ui(self) -> None:
        # FlowLayout zapobiega obcinaniu i przelewaniu 12 przycisków przy minimalnej szerokości okna (1060 px)
        row = FlowLayout(self, margin=8, h_spacing=6, v_spacing=6)

        self._count_lbl = QLabel("✓ Zaznaczono 0")
        self._count_lbl.setProperty("tone", "accent")
        self._count_lbl.setStyleSheet("font-size: 12px; font-weight: 700; background: transparent; padding: 4px 4px;")
        row.addWidget(self._count_lbl)

        self._btn_tier = QPushButton("Tier ▾")
        self._btn_tier.setToolTip("Ustaw lub wyczyść tier dla wszystkich zaznaczonych pozycji")
        self._btn_tier.setMenu(self._build_tier_menu())
        row.addWidget(self._btn_tier)

        self._btn_rating = QPushButton("Ocena ▾")
        self._btn_rating.setToolTip("Ustaw lub wyczyść ocenę własną dla zaznaczonych pozycji")
        self._btn_rating.setMenu(self._build_rating_menu())
        row.addWidget(self._btn_rating)

        self._btn_form = QPushButton("Forma / Poj. ▾")
        self._btn_form.setToolTip("Ustaw formę (Flakon/Odlewka/Próbka) lub pojemność dla zaznaczonych")
        self._btn_form.setMenu(self._build_form_menu())
        row.addWidget(self._btn_form)

        self._btn_tags = QPushButton("Tagi ▾")
        self._btn_tags.setToolTip("Dodaj lub usuń tag dla wszystkich zaznaczonych pozycji")
        self._btn_tags.setMenu(self._build_tags_menu())
        row.addWidget(self._btn_tags)

        self._btn_copy_clip = QPushButton("📋 Kopiuj ▾")
        self._btn_copy_clip.setToolTip("Skopiuj listę zaznaczonych pozycji do schowka")
        copy_clip_menu = QMenu(self._btn_copy_clip)
        copy_clip_menu.addAction("Czyste nazwy", lambda: self.copyNamesRequested.emit("plain"))
        copy_clip_menu.addAction("Nazwy z pojemnością i ceną", lambda: self.copyNamesRequested.emit("details"))
        copy_clip_menu.addAction("Lista z linkami Fragrantica", lambda: self.copyNamesRequested.emit("links"))
        copy_clip_menu.addSeparator()
        copy_clip_menu.addAction("📤 Otwórz zaznaczone w Eksporcie...", self.exportSelectedRequested.emit)
        copy_clip_menu.addAction("🖼️ Generuj Kartę PNG z zaznaczonych...", self.shareCardSelectedRequested.emit)
        self._btn_copy_clip.setMenu(copy_clip_menu)
        row.addWidget(self._btn_copy_clip)

        if self._list_type == "owned":
            self._btn_add_capsule = QPushButton("🧳 Do Kapsuły")
            self._btn_add_capsule.setToolTip("Dodaj zaznaczone flakony do istniejącej Kapsuły / Tacy Miesiąca")
            self._btn_add_capsule.clicked.connect(self.addToCapsuleRequested.emit)
            row.addWidget(self._btn_add_capsule)

        if self._list_type in ("wishlist", "owned"):
            self._btn_batch_alerts = QPushButton("🔔 Alerty cen.")
            self._btn_batch_alerts.setToolTip("Utwórz lub zaktualizuj alerty cenowe dla zaznaczonych pozycji")
            self._btn_batch_alerts.clicked.connect(self.createPriceAlertsRequested.emit)
            row.addWidget(self._btn_batch_alerts)

        self._btn_refresh = QPushButton("🔄 Odśwież ▾")
        self._btn_refresh.setToolTip("Pobierz lub odśwież dane z sieci dla zaznaczonych perfum")
        ref_menu = QMenu(self._btn_refresh)
        from src.ui.perfume_actions import add_refresh_source_menu  # noqa: PLC0415

        src_sub = add_refresh_source_menu(
            ref_menu,
            self.refreshRequested.emit,
            self.refreshSourceRequested.emit,
            label="Źródła",
        )
        self._btn_refresh.setMenu(src_sub)
        row.addWidget(self._btn_refresh)

        self._btn_compare = QPushButton("⚖️ Porównaj")
        self._btn_compare.setToolTip("Porównaj 2–4 zaznaczone zapachy obok siebie (nuty, akordy, oceny, ceny)")
        self._btn_compare.clicked.connect(self.compareRequested.emit)
        row.addWidget(self._btn_compare)

        self._btn_arena: QPushButton | None = None
        if self._list_type in ("owned", "wishlist"):
            self._btn_arena = QPushButton("⚔️ Na Arenę")
            self._btn_arena.setToolTip("Otwórz Arenę Testów z zaznaczonymi 2–4 zapachami")
            self._btn_arena.clicked.connect(self.sendToArenaRequested.emit)
            row.addWidget(self._btn_arena)

        self._btn_cart: QPushButton | None = None
        if self._list_type in ("shop", "wishlist"):
            self._btn_cart = QPushButton("🛒 Do Koszyka")
            self._btn_cart.setToolTip("Otwórz Planer zakupów z zaznaczonymi pozycjami")
            self._btn_cart.clicked.connect(self.sendToCartRequested.emit)
            row.addWidget(self._btn_cart)

        if self._list_type == "shop":
            self._btn_move_wl = QPushButton("📋 Na Życzenia")
            self._btn_move_wl.setToolTip("Kopiuje zaznaczone pozycje na Listę Życzeń (oryginały pozostają w sklepie)")
            self._btn_move_wl.clicked.connect(lambda: self.copyToTargetRequested.emit("wishlist", None))
            row.addWidget(self._btn_move_wl)

            self._btn_move = QPushButton("📋 Do Kolekcji")
            self._btn_move.setToolTip("Kopiuje zaznaczone pozycje do Mojej Kolekcji (oryginały pozostają w sklepie)")
            self._btn_move.clicked.connect(lambda: self.copyToTargetRequested.emit("owned", None))
            row.addWidget(self._btn_move)

            self._btn_copy_to = QPushButton("📋 Kopiuj do... ▾")
            self._btn_copy_to.setToolTip("Skopiuj zaznaczone pozycje do innego sklepu, na Listę Życzeń lub do Kolekcji")
            self._copy_to_menu = QMenu(self)
            self._btn_copy_to.setMenu(self._copy_to_menu)
            row.addWidget(self._btn_copy_to)

            self._btn_move_shop = QPushButton("🏪 Przenieś ▾")
            self._btn_move_shop.setToolTip("Przenieś zaznaczone pozycje do innego sklepu w tym profilu")
            self._move_shop_menu = QMenu(self)
            self._btn_move_shop.setMenu(self._move_shop_menu)
            self._btn_move_shop.hide()
            row.addWidget(self._btn_move_shop)
        else:
            move_lbl = "✓ Do Kolekcji" if self._list_type == "wishlist" else "☆ Na Życzenia"
            self._btn_move = QPushButton(move_lbl)
            self._btn_move.setToolTip(
                "Przenieś zaznaczone pozycje do Kolekcji"
                if self._list_type == "wishlist"
                else "Przenieś zaznaczone pozycje na Listę Życzeń"
            )
            self._btn_move.clicked.connect(self.moveListRequested.emit)
            row.addWidget(self._btn_move)

            self._btn_copy_to = QPushButton("📋 Kopiuj do... ▾")
            self._btn_copy_to.setToolTip("Skopiuj zaznaczone pozycje do dowolnego sklepu, na Listę Życzeń lub do Kolekcji")
            self._copy_to_menu = QMenu(self)
            self._btn_copy_to.setMenu(self._copy_to_menu)
            row.addWidget(self._btn_copy_to)

        self._btn_copy = QPushButton("📤 Inny profil ▾")
        self._btn_copy.setToolTip("Skopiuj zaznaczone zapachy do innego profilu domownika")
        self._copy_menu = QMenu(self)
        self._btn_copy.setMenu(self._copy_menu)
        self._btn_copy.hide()
        row.addWidget(self._btn_copy)

        self._rebuild_copy_to_menu()

        self._btn_delete = QPushButton("🗑 Usuń")
        self._btn_delete.setProperty("variant", "danger")
        self._btn_delete.setToolTip("Usuń wszystkie zaznaczone pozycje [Delete]")
        self._btn_delete.clicked.connect(self.deleteRequested.emit)
        row.addWidget(self._btn_delete)

        self._btn_clear = QPushButton("✕")
        self._btn_clear.setProperty("variant", "icon")
        self._btn_clear.setFixedSize(30, 28)
        self._btn_clear.setToolTip("Zakończ zaznaczenie wielokrotne")
        self._btn_clear.clicked.connect(self.clearSelectionRequested.emit)
        row.addWidget(self._btn_clear)

    def _build_tier_menu(self) -> QMenu:
        menu = QMenu(self)
        for tier in VALID_TIERS:
            act = menu.addAction(f"Ustaw Tier {tier}")
            act.triggered.connect(lambda _=False, t=tier: self.setTierRequested.emit(t))
        menu.addSeparator()
        act_clear = menu.addAction("✕ Wyczyść tier")
        act_clear.triggered.connect(lambda: self.setTierRequested.emit(""))
        return menu

    def _build_form_menu(self) -> QMenu:
        menu = QMenu(self)
        for kind in self._item_kinds:
            if not kind:
                continue
            act = menu.addAction(f"Forma: {escape_qt_mnemonic(kind)}")
            act.triggered.connect(lambda _=False, k=kind: self.setKindRequested.emit(k))
        act_clear_kind = menu.addAction("✕ Wyczyść formę")
        act_clear_kind.triggered.connect(lambda: self.setKindRequested.emit(""))
        menu.addSeparator()
        act_vol = menu.addAction("📏 Ustaw pojemność...")
        act_vol.triggered.connect(self._prompt_volume)
        vol_pre_sub = menu.addMenu("📏 Szybka pojemność")
        for vtxt in ("1ml", "2ml", "5ml", "10ml", "30ml", "50ml", "75ml", "100ml", "125ml", "200ml"):
            vol_pre_sub.addAction(vtxt, lambda _=False, v=vtxt: self.setVolumeRequested.emit(v))
        act_clear_vol = menu.addAction("✕ Wyczyść pojemność")
        act_clear_vol.triggered.connect(lambda: self.setVolumeRequested.emit(""))
        menu.addSeparator()
        act_price = menu.addAction("💰 Ustaw cenę (zł)...")
        act_price.triggered.connect(self._prompt_price)
        act_clear_price = menu.addAction("✕ Wyczyść cenę")
        act_clear_price.triggered.connect(lambda: self.setPriceRequested.emit(""))
        if self._list_type == "owned":
            menu.addSeparator()
            lvl_sub = menu.addMenu("💧 Poziom flakonu")
            for pct, lbl in REMAINING_PCT_PRESETS:
                act_p = lvl_sub.addAction(lbl)
                act_p.triggered.connect(lambda _=False, v=pct: self.setRemainingPctRequested.emit(v))
            lvl_sub.addSeparator()

            def _prompt_pct() -> None:
                val, ok = QInputDialog.getInt(self, "Własny poziom flakonu", f"Pozostało (%) dla {self._count} pozycji:", 50, 0, 100, 1)
                if ok:
                    self.setRemainingPctRequested.emit(val)

            lvl_sub.addAction("Własny %...", _prompt_pct)
            act_clr_lvl = lvl_sub.addAction("✕ Wyczyść poziom")
            act_clr_lvl.triggered.connect(lambda: self.setRemainingPctRequested.emit(None))
        return menu

    def _build_rating_menu(self) -> QMenu:
        menu = QMenu(self)
        act_clr = menu.addAction("— Wyczyść ocenę")
        act_clr.triggered.connect(lambda: self.setRatingRequested.emit(0.0))
        menu.addSeparator()
        for val in (10, 9, 8, 7, 6, 5, 4, 3, 2, 1):
            act = menu.addAction(f"♥ {val}/10")
            act.triggered.connect(lambda _=False, v=float(val): self.setRatingRequested.emit(v))
        menu.addSeparator()
        menu.addAction("Własna ocena...", self._prompt_rating)
        return menu

    def _prompt_rating(self) -> None:
        val, ok = QInputDialog.getDouble(
            self,
            "Ustaw ocenę zbiorczo",
            f"Ocena własna (0.0–10.0) dla {self._count} zaznaczonych pozycji:",
            7.0,
            0.0,
            10.0,
            1,
        )
        if ok:
            self.setRatingRequested.emit(round(float(val), 1))

    def set_selected_tags(self, tags: list[str]) -> None:
        """Zawęża podmenu usuwania tagów do tagów realnie występujących na zaznaczonych pozycjach."""
        self._selected_tags = sorted({t.strip() for t in tags if t and t.strip()}, key=str.casefold)
        if hasattr(self, "_btn_tags"):
            old_menu = self._btn_tags.menu()
            self._btn_tags.setMenu(self._build_tags_menu())
            if old_menu is not None:
                old_menu.deleteLater()

    def _build_tags_menu(self) -> QMenu:
        menu = QMenu(self)
        add_sub = menu.addMenu("＋ Dodaj tag")
        for tag in self._quick_tags:
            act = add_sub.addAction(escape_qt_mnemonic(tag))
            act.triggered.connect(lambda _=False, t=tag: self.addTagRequested.emit(t))
        add_sub.addSeparator()
        act_custom_add = add_sub.addAction("Własny tag...")
        act_custom_add.triggered.connect(self._prompt_add_tag)

        rem_sub = menu.addMenu("− Usuń tag")
        present_tags = getattr(self, "_selected_tags", None)
        if present_tags is None:
            present_tags = list(self._quick_tags)
        if present_tags:
            for tag in present_tags:
                act = rem_sub.addAction(escape_qt_mnemonic(tag))
                act.triggered.connect(lambda _=False, t=tag: self.removeTagRequested.emit(t))
        else:
            empty_act = rem_sub.addAction("Brak tagów na zaznaczonych pozycjach")
            empty_act.setEnabled(False)
        rem_sub.addSeparator()
        act_custom_rem = rem_sub.addAction("Wpisz tag do usunięcia...")
        act_custom_rem.triggered.connect(self._prompt_remove_tag)
        return menu

    def _prompt_volume(self) -> None:
        from src.ui.perfume_actions import _validate_volume_input  # noqa: PLC0415

        text, ok = QInputDialog.getText(
            self,
            "Ustaw pojemność zbiorczo",
            f"Podaj pojemność dla {self._count} zaznaczonych pozycji (np. 100ml, 5ml; puste = wyczyść):",
        )
        if ok and (val := _validate_volume_input(self, text)) is not None:
            self.setVolumeRequested.emit(val)

    def _prompt_price(self) -> None:
        from src.ui.perfume_actions import _validate_price_input  # noqa: PLC0415

        text, ok = QInputDialog.getText(
            self,
            "Ustaw cenę zbiorczo",
            f"Podaj cenę dla {self._count} zaznaczonych pozycji (np. 18 zł, 249.50 zł; puste = wyczyść):",
        )
        if ok and (val := _validate_price_input(self, text)) is not None:
            self.setPriceRequested.emit(val)

    def _prompt_tag_with_completer(self, title: str, prompt: str, suggestions: list[str]) -> str | None:
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setMinimumWidth(360)
        lay = QVBoxLayout(dlg)
        lbl = QLabel(prompt)
        lbl.setWordWrap(True)
        lay.addWidget(lbl)
        ed = QLineEdit()
        ed.setPlaceholderText("np. do biura, na zimę")
        unique_sugg = sorted({s.strip() for s in suggestions if s and s.strip()}, key=str.casefold)
        if unique_sugg:
            comp = QCompleter(unique_sugg, ed)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            ed.setCompleter(comp)
        lay.addWidget(ed)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        ed.setFocus()
        if dlg.exec() == QDialog.DialogCode.Accepted:
            return ed.text().strip()
        return None

    def _prompt_add_tag(self) -> None:
        text = self._prompt_tag_with_completer(
            "Dodaj własne tagi",
            f"Nazwa tagu (lub kilka po przecinku) dla {self._count} zaznaczonych pozycji:",
            self._quick_tags,
        )
        if text:
            cleaned = [raw_t.strip() for raw_t in text.split(",") if raw_t.strip()]
            if len(cleaned) == 1:
                self.addTagRequested.emit(cleaned[0])
            elif cleaned:
                self.addTagsRequested.emit(cleaned)

    def _prompt_remove_tag(self) -> None:
        pool = getattr(self, "_selected_tags", None) or self._quick_tags
        text = self._prompt_tag_with_completer(
            "Usuń tag zbiorczo",
            f"Nazwa tagu (lub kilka po przecinku) do usunięcia z {self._count} zaznaczonych pozycji:",
            pool,
        )
        if text:
            cleaned = [raw_t.strip() for raw_t in text.split(",") if raw_t.strip()]
            if len(cleaned) == 1:
                self.removeTagRequested.emit(cleaned[0])
            elif cleaned:
                self.removeTagsRequested.emit(cleaned)

    def set_selection_count(self, count: int) -> None:
        self._count = max(0, int(count))
        self._count_lbl.setText(f"✓ Zaznaczono {self._count}")
        self.setVisible(self._count >= 2)
        in_range = 2 <= self._count <= 4
        self._btn_compare.setVisible(True)
        self._btn_compare.setEnabled(in_range)
        self._btn_compare.setToolTip(
            "Porównaj 2–4 zaznaczone zapachy obok siebie (nuty, akordy, oceny, ceny)"
            if in_range
            else f"Wybierz od 2 do 4 pozycji, aby porównać (obecnie: {self._count})"
        )
        if self._btn_arena is not None:
            self._btn_arena.setVisible(True)
            self._btn_arena.setEnabled(in_range)
            self._btn_arena.setToolTip(
                "Otwórz Arenę Testów z zaznaczonymi 2–4 zapachami"
                if in_range
                else f"Wybierz od 2 do 4 pozycji, aby wysłać na Arenę (obecnie: {self._count})"
            )

    def set_dynamic_options(
        self,
        *,
        quick_tags: list[str] | None = None,
        item_kinds: list[str] | None = None,
    ) -> None:
        if quick_tags is not None:
            new_tags = list(dict.fromkeys([t for t in quick_tags if t and t.strip()]))
            if new_tags != self._quick_tags:
                self._quick_tags = new_tags
                old_menu = self._btn_tags.menu()
                self._btn_tags.setMenu(self._build_tags_menu())
                if old_menu is not None:
                    old_menu.deleteLater()
        if item_kinds is not None:
            new_kinds = list(dict.fromkeys([k for k in item_kinds if k and k.strip()]))
            if new_kinds != self._item_kinds:
                self._item_kinds = new_kinds
                old_form = self._btn_form.menu()
                self._btn_form.setMenu(self._build_form_menu())
                if old_form is not None:
                    old_form.deleteLater()

    def set_other_profiles(self, profiles: list[UserProfile]) -> None:
        self._other_profiles = [p for p in profiles if p.id is not None]
        populate_other_profiles_menu(
            self._copy_menu,
            profiles=self._other_profiles,
            on_copy_profile=self.copyToProfileRequested.emit,
        )
        self._btn_copy.setVisible(bool(self._other_profiles))

    def _rebuild_copy_to_menu(self) -> None:
        populate_copy_to_menu(
            self._copy_to_menu,
            list_type=self._list_type,
            available_shops=self._available_shops,
            current_shop_id=self._current_shop_id,
            on_copy_target=self.copyToTargetRequested.emit,
        )

    def set_available_shops(self, shops: list[Shop], *, current_shop_id: int | None = None) -> None:
        self._available_shops = [s for s in shops if s.id is not None]
        self._current_shop_id = current_shop_id
        self._rebuild_copy_to_menu()
        if self._btn_move_shop is None or self._move_shop_menu is None:
            return
        self._move_shop_menu.clear()
        targets = [s for s in self._available_shops if s.id is not None and s.id != current_shop_id]
        for shop in targets:
            if shop.id is None:
                continue
            sid = int(shop.id)
            act = self._move_shop_menu.addAction(f"🏪  {escape_qt_mnemonic(shop.name)}  ({shop.item_count})")
            act.triggered.connect(lambda _=False, target_sid=sid: self.moveToShopRequested.emit(target_sid))
        self._btn_move_shop.setVisible(bool(targets))
