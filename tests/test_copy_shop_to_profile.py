"""Testy kopiowania wybranego sklepu wraz z ofertą do innego profilu."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from src.database import PerfumeDatabase
from src.models import PerformanceMetrics, Perfume, Shop, UserProfile
from src.ui.shop_dialogs import ALL_SHOPS_ID, NEW_SHOP_SENTINEL, CopyShopToProfileDialog
from src.ui.shop_tab import ShopTab


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_db_copy_shop_to_profile_new_and_merge_and_replace() -> None:
    db = PerfumeDatabase(":memory:")
    p1 = db.get_active_profile()
    p2 = db.create_profile("Żona")

    src_shop = db.create_shop(
        "Al Haramain PH",
        notes="Szybka wysyłka",
        shipping_cost_pln=14.99,
        free_shipping_threshold_pln=250.0,
        profile_id=p1.id,
    )
    db.add_perfume(
        Perfume(
            name="Al Haramain Amber Oud",
            brand="Al Haramain",
            list_type="shop",
            item_kind="Flakon",
            volume="100 ml",
            price="189,00 zł",
            tier="S",
            user_rating=9.5,
            user_notes="Prywatna notatka",
            user_tags=["ulubiony"],
            perfumehub_url="https://perfumehub.pl/test",
            metrics=PerformanceMetrics(perfumehub_price_pln=189.0, perfumehub_volume_ml=100.0, perfumehub_best_per_100ml=189.0),
        ),
        profile_id=p1.id,
        shop_id=src_shop.id,
    )
    db.add_perfume(
        Perfume(
            name="Al Haramain L'Aventure",
            brand="Al Haramain",
            list_type="shop",
            item_kind="Flakon",
            volume="100 ml",
            price="129,00 zł",
        ),
        profile_id=p1.id,
        shop_id=src_shop.id,
    )

    # 1. Utworzenie nowego sklepu w drugim profilu z zachowaniem oferty i metadanych
    tgt_shop, copied, skipped = db.copy_shop_to_profile(
        int(src_shop.id),
        int(p2.id),
        source_profile_id=p1.id,
        preserve_offer_fields=True,
        preserve_shop_meta=True,
    )
    assert tgt_shop.name == "Al Haramain PH"
    assert tgt_shop.notes == "Szybka wysyłka"
    assert tgt_shop.shipping_cost_pln == pytest.approx(14.99)
    assert tgt_shop.free_shipping_threshold_pln == pytest.approx(250.0)
    assert len(copied) == 2
    assert skipped == 0
    assert tgt_shop.item_count == 2

    tgt_items = db.list_perfumes("shop", shop_id=tgt_shop.id, profile_id=p2.id)
    amber = next(x for x in tgt_items if "Amber Oud" in x.name)
    assert amber.volume == "100 ml"
    assert amber.item_kind == "Flakon"
    assert amber.price == "189,00 zł"
    assert amber.metrics.perfumehub_price_pln == pytest.approx(189.0)
    # Pola prywatne są czyszczone
    assert amber.tier == ""
    assert amber.user_rating == 0.0
    assert amber.user_notes == ""
    assert amber.user_tags == []

    # 2. Scalanie z pominięciem duplikatów
    _s2, copied2, skipped2 = db.copy_shop_to_profile(
        int(src_shop.id),
        int(p2.id),
        source_profile_id=p1.id,
        target_shop_id=tgt_shop.id,
        mode="merge_skip_dups",
    )
    assert len(copied2) == 0
    assert skipped2 == 2

    # 3. Scalanie z zachowaniem duplikatów
    _s3, copied3, skipped3 = db.copy_shop_to_profile(
        int(src_shop.id),
        int(p2.id),
        source_profile_id=p1.id,
        target_shop_id=tgt_shop.id,
        mode="merge_all",
    )
    assert len(copied3) == 2
    assert skipped3 == 0
    assert len(db.list_perfumes("shop", shop_id=tgt_shop.id, profile_id=p2.id)) == 4

    # 4. Zastąpienie istniejącego sklepu + bez zachowywania pól oferty
    _s4, copied4, skipped4 = db.copy_shop_to_profile(
        int(src_shop.id),
        int(p2.id),
        source_profile_id=p1.id,
        target_shop_id=tgt_shop.id,
        mode="replace",
        preserve_offer_fields=False,
    )
    assert len(copied4) == 2
    assert skipped4 == 0
    replaced_items = db.list_perfumes("shop", shop_id=tgt_shop.id, profile_id=p2.id)
    assert len(replaced_items) == 2
    assert all(x.price == "" and x.volume == "" and x.item_kind == "" for x in replaced_items)

    # Sklep źródłowy nietknięty
    assert len(db.list_perfumes("shop", shop_id=src_shop.id, profile_id=p1.id)) == 2


def test_copy_shop_dialog_pin_privacy_and_validation() -> None:
    _app()
    src = Shop(id=1, name="Notino", item_count=5, shipping_cost_pln=12.0)
    open_prof = UserProfile(id=2, name="Anna", has_pin=False)
    locked_prof = UserProfile(id=3, name="Tajny", has_pin=True)
    listed_calls: list[int] = []

    def _list_shops(pid: int) -> list[Shop]:
        listed_calls.append(pid)
        return [Shop(id=10, profile_id=pid, name="Notino", item_count=3)]

    dlg = CopyShopToProfileDialog(
        src,
        [open_prof, locked_prof],
        list_shops_cb=_list_shops,
        unlock_profile_cb=lambda _p: True,
    )
    try:
        # Dla otwartego profilu automatycznie dopasowuje istniejący sklep o tej samej nazwie
        assert listed_calls == [2]
        assert dlg._shop_combo.currentData() == 10

        # Próba utworzenia nowego sklepu o istniejącej nazwie -> walidacja blokuje
        idx_new = dlg._shop_combo.findData(NEW_SHOP_SENTINEL)
        dlg._shop_combo.setCurrentIndex(idx_new)
        dlg._new_name_edit.setText("Notino")
        dlg._on_accept()
        assert dlg.result_data is None
        assert dlg._err_lbl.isHidden() is False

        # Zmiana na profil z PIN-em NIE pobiera jego sklepów przed odblokowaniem
        dlg._profile_combo.setCurrentIndex(1)
        assert listed_calls == [2]
        assert dlg._btn_unlock.isHidden() is False

        # Po kliknięciu odblokowania pobiera sklepy i pozwala zaakceptować
        dlg._on_unlock_clicked()
        assert listed_calls == [2, 3]
        dlg._on_accept()
        assert dlg.result_data is not None
        assert dlg.result_data.target_profile_id == 3
        assert dlg.result_data.target_shop_id == 10
        assert dlg.result_data.mode == "merge_skip_dups"
    finally:
        dlg.close()


def test_shop_tab_copy_button_state_and_signal() -> None:
    _app()
    shop1 = Shop(id=1, name="Sklep A", item_count=2)
    shop2 = Shop(id=2, name="Sklep B", item_count=1)
    tab = ShopTab(lambda: [], lambda: [])
    emitted: list[int] = []
    tab.copyShopToProfileRequested.connect(emitted.append)
    try:
        tab.load_shop([], haystack_cache={}, shops=[shop1, shop2], active_shop_id=1)
        # Brak innych profili -> wyłączony
        assert tab._btn_copy_shop.isEnabled() is False

        # Po ustawieniu innego profilu -> aktywny i emituje shop_id
        tab.set_other_profiles([UserProfile(id=2, name="Bartek")])
        assert tab._btn_copy_shop.isEnabled() is True
        tab._btn_copy_shop.click()
        assert emitted == [1]

        # W widoku wszystkich sklepów -> wyłączony
        tab.load_shop([], haystack_cache={}, shops=[shop1, shop2], active_shop_id=ALL_SHOPS_ID)
        assert tab._btn_copy_shop.isEnabled() is False
    finally:
        tab.close()
