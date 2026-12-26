"""Testy regresyjne i funkcjonalne dla 16 ulepszeń QoL z implementation_plan.md (v30)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QDialog, QLabel

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.collection_filter import append_filter_term, format_filter_term
from src.database import PerfumeDatabase
from src.db_batches_mixin import BatchRecord
from src.db_layering_mixin import LayeringRecipe, LayeringRecipeItem
from src.discovery import DiscoveryResult
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes, Shop
from src.ui.batch_tracker_dialog import BatchTrackerDialog
from src.ui.collection_tab import CollectionTab
from src.ui.decant_labels_dialog import DecantLabelsDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.declutter_dialog import DeclutterDialog
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.discovery_tab import DiscoveryTab
from src.ui.dupe_finder_dialog import DupeFinderDialog
from src.ui.export_tab import ExportTab
from src.ui.gift_concierge_dialog import GiftConciergeDialog
from src.ui.health_auditor_dialog import HealthAuditorDialog
from src.ui.layering_lab_dialog import LayeringLabDialog
from src.ui.ledger_dialog import LedgerDialog
from src.ui.order_optimizer_dialog import OrderOptimizerDialog
from src.ui.perfume_actions import DisposeBottleDialog, UpgradeBottleDialog, is_upgradeable_sample
from src.ui.quick_jump_dialog import QuickJumpDialog
from src.ui.shelf_gallery_dialog import ShelfGalleryDialog, _group_perfumes, render_shelf_poster_png
from src.ui.shopping_cart_dialog import ShoppingCartDialog
from src.ui.sotd_dialog import SotdDialog
from src.ui.stats_tab import StatsTab
from src.ui.wear_log_tab import WearLogTab
from src.ui.widgets.metric_widgets import AccordBarsWidget, NotePyramidWidget


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_mouse_press(modifiers: Qt.KeyboardModifier) -> QMouseEvent:
    return QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(8, 8),
        QPointF(8, 8),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        modifiers,
    )


@pytest.mark.usefixtures("qapp")
def test_qol_1_multi_criteria_term_clicking_ctrl_and_shift() -> None:
    assert format_filter_term("biała herbata", exclude=True) == '-"biała herbata"'
    assert format_filter_term("oud", exclude=True) == "-oud"
    assert format_filter_term("biała herbata", quote_multiword=True) == '"biała herbata"'
    assert append_filter_term("wanilia", '"biała herbata"') == 'wanilia "biała herbata"'
    assert append_filter_term("wanilia oud", "wanilia") == "wanilia oud"
    assert append_filter_term("wanilia -oud", "-oud") == "wanilia -oud"

    acc_w = AccordBarsWidget()
    acc_w.set_accords([Accord(name="biała herbata", percentage=80.0)])
    emitted: list[tuple[str, bool]] = []
    acc_w.termActionClicked.connect(lambda t, app: emitted.append((t, app)))
    row = acc_w._layout.itemAt(0).widget()
    row.mousePressEvent(_make_mouse_press(Qt.KeyboardModifier.ControlModifier))
    row.mousePressEvent(_make_mouse_press(Qt.KeyboardModifier.ShiftModifier))
    assert emitted == [('"biała herbata"', True), ('-"biała herbata"', False)]

    pyr = NotePyramidWidget()
    pyr.set_notes(PerfumeNotes(top=["bergamotka"]))
    pyr_emitted: list[tuple[str, bool]] = []
    pyr.termActionClicked.connect(lambda t, app: pyr_emitted.append((t, app)))
    labels = [w for w in pyr.findChildren(QLabel) if w.text() == "bergamotka"]
    assert labels
    labels[0].mousePressEvent(_make_mouse_press(Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))
    assert pyr_emitted == [("-bergamotka", True)]


@pytest.mark.usefixtures("qapp")
def test_qol_2_season_threshold_combo_and_stats_radar(tmp_path: Path) -> None:
    p_univ = Perfume(
        id=1,
        name="Versatile Scents",
        list_type="owned",
        metrics=PerformanceMetrics(seasons={"summer": 50.0, "spring": 55.0}, time_of_day={"day": 52.0}),
    )
    p_strict = Perfume(
        id=2,
        name="Pure Summer",
        list_type="owned",
        metrics=PerformanceMetrics(seasons={"summer": 85.0}, time_of_day={"day": 80.0}),
    )

    tab = CollectionTab()
    tab.load_collection([p_univ, p_strict], haystack_cache={})
    tab.season_filter.setCurrentIndex(tab.season_filter.findData("summer"))
    assert len(tab._last_filtered) == 1  # domyślny próg >= 60%
    tab.set_season_threshold_pct(50)
    assert len(tab._last_filtered) == 2

    with PerfumeDatabase(tmp_path / "stats.db") as db:
        st_tab = StatsTab(
            lambda lt: [p_univ, p_strict] if lt == "owned" else [],
            get_setting_cb=db.get_setting,
            set_setting_cb=db.set_setting,
            get_profile_id_cb=lambda: db.active_profile_id,
        )
        st_tab._refresh_analytics_only()
        btn_60 = st_tab._radar_buttons[("summer", "day")]
        assert "1 szt." in btn_60.text()
        st_tab.set_season_threshold_pct(50)
        st_tab._refresh_analytics_only()
        btn_50 = st_tab._radar_buttons[("summer", "day")]
        assert "2 szt." in btn_50.text()


@pytest.mark.usefixtures("qapp")
def test_qol_3_similar_chips_shop_aware() -> None:
    panel = PerfumeDetailPanel()
    shop_item = Perfume(id=77, name="Dior Sauvage", list_type="shop", shop_name="Notino", price="299 zł")
    panel.set_owned_perfumes_provider(lambda: [])
    panel.set_wishlist_perfumes_provider(lambda: [])
    panel.set_shop_perfumes_provider(lambda: [shop_item])
    panel._render_similar_chips(["Dior Sauvage", "Unseen Perfume"])
    btns = [panel._similar_flow.itemAt(i).widget() for i in range(panel._similar_flow.count())]
    texts = [b.text() for b in btns if b is not None]
    assert any(t.startswith("🏪") and "Sauvage" in t for t in texts)
    assert "Unseen Perfume" in texts


@pytest.mark.usefixtures("qapp")
def test_qol_4_and_14_upgrade_and_dispose_dialogs() -> None:
    sample = Perfume(id=1, name="Creed Aventus", item_kind="Odlewka", volume="5ml", remaining_pct=60, list_type="owned")
    bottle = Perfume(id=2, name="Dior Homme", item_kind="Flakon", volume="100ml", remaining_pct=80, price="400 zł", list_type="owned")
    wl_match = Perfume(id=3, name="Creed Aventus", item_kind="Flakon", volume="100ml", price="1100 zł", list_type="wishlist")

    assert is_upgradeable_sample(sample) is True
    assert is_upgradeable_sample(bottle) is False

    upg = UpgradeBottleDialog(sample, default_volume="100ml", default_price="1100 zł", wishlist_match=wl_match)
    assert upg.chk_rm_wishlist.isVisible() is False or upg.chk_rm_wishlist.isChecked() is True
    assert upg.values()["remove_wishlist"] is True
    assert upg.values()["add_ledger"] is True

    disp = DisposeBottleDialog(bottle)
    assert disp.values()["mode"] == "delete"
    disp.tx_type_combo.setCurrentIndex(1)  # gift_out
    assert disp.values()["amount_pln"] == 0.0
    disp.rb_zero.setChecked(True)
    assert disp.values()["mode"] == "zero"


@pytest.mark.usefixtures("qapp")
def test_qol_5_layering_lab_spray_deduction_and_wear_log_single_toast(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "lay.db") as db:
        pid_prof = db.active_profile_id
        db.set_setting(f"auto_deduct_sprays_p{int(pid_prof)}", "1")
        p1 = db.add_perfume(Perfume(name="Alpha", volume="10ml", remaining_pct=100, list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Beta", volume="10ml", remaining_pct=100, list_type="owned"))

        rec = db.create_layering_recipe(
            LayeringRecipe(
                name="Test Duo",
                items=[
                    LayeringRecipeItem(perfume_id=int(p1.id), layer_order=0, sprays=10, zone_label="Szyja"),
                    LayeringRecipeItem(perfume_id=int(p2.id), layer_order=1, sprays=5, zone_label="Nadgarstki"),
                ],
            )
        )
        lab = LayeringLabDialog(db, [p1, p2])
        # Zaznacz zapisany przepis w tabeli
        assert lab._table.rowCount() >= 1
        lab._table.selectRow(0)
        lab._on_apply_today()
        p1_after = db.get_perfume(int(p1.id))
        assert p1_after is not None and p1_after.remaining_pct is not None and p1_after.remaining_pct < 100
        assert lab.last_apply_undo["recipe_name"] == rec.name

        # Pojedynczy toast w WearLogTab
        wl_tab = WearLogTab(lambda: [p1, p2], db.list_all_perfume_notes)
        wl_tab._db = db
        toasts: list[str] = []
        wl_tab.toastRequested.connect(toasts.append)
        with patch("src.ui.wear_log_tab._QuickWearLogDialog") as mock_dlg_cls:
            inst = mock_dlg_cls.return_value
            inst.exec.return_value = QDialog.DialogCode.Accepted
            inst.selected_perfume = p1
            inst.selected_entry_type = "start"
            inst.note_text = "Test"
            inst.deduct_from_pct = False
            inst.sprays_count = 3
            inst.created_at_iso = "2026-12-20T10:00:00+00:00"
            wl_tab._on_quick_log_wear()
        assert len(toasts) == 1
        assert "Ctrl+Z" in toasts[0]


@pytest.mark.usefixtures("qapp")
def test_qol_6_sotd_pool_modes_and_layering_recipe(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "sotd.db") as db:
        p_full = db.add_perfume(Perfume(name="Full Bottle", item_kind="Flakon", volume="100ml", remaining_pct=80, user_notes="Super do biura", list_type="owned"))
        p_smp = db.add_perfume(Perfume(name="Tiny Sample", item_kind="Próbka", volume="2ml", remaining_pct=100, list_type="owned"))
        p_low = db.add_perfume(Perfume(name="Almost Empty", item_kind="Flakon", volume="100ml", remaining_pct=15, list_type="owned"))

        db.create_layering_recipe(
            LayeringRecipe(
                name="Office Combo",
                items=[LayeringRecipeItem(perfume_id=int(p_full.id), layer_order=0, sprays=3)],
            )
        )
        dlg = SotdDialog(db, [p_full, p_smp, p_low])
        assert dlg._find_layering_recipe_for(int(p_full.id)) is not None

        dlg._pool_mode_combo.setCurrentIndex(dlg._pool_mode_combo.findData("samples"))
        # Ukryty alias zsynchronizowany
        assert dlg._chk_full_bottles.isChecked() is False
        dlg._pool_mode_combo.setCurrentIndex(dlg._pool_mode_combo.findData("pan"))
        assert dlg._pool_mode_combo.currentData() == "pan"
        dlg._chk_full_bottles.setChecked(True)
        assert dlg._pool_mode_combo.currentData() == "full"


@pytest.mark.usefixtures("qapp")
def test_qol_7_quick_jump_prices_and_empty_state_quick_add() -> None:
    p_shop = Perfume(id=1, name="Dior Sauvage", list_type="shop", shop_name="ShopA", price="300 zł", volume="100ml")
    dlg = QuickJumpDialog([p_shop])
    dlg._populate("sauvage")
    assert dlg.list_widget.count() >= 1
    assert "300 zł" in dlg.list_widget.item(0).text()
    assert "300/100ml" in dlg.list_widget.item(0).text()

    dlg._populate("Nieistniejacy Zapach XYZ")
    actions = [dlg.list_widget.item(i).data(Qt.ItemDataRole.UserRole) for i in range(dlg.list_widget.count())]
    assert ("quick_add_owned", "Nieistniejacy Zapach XYZ") in actions
    assert ("quick_add_wishlist", "Nieistniejacy Zapach XYZ") in actions


@pytest.mark.usefixtures("qapp")
def test_qol_9_shelf_gallery_grouping_and_custom_title() -> None:
    items = [
        Perfume(id=1, name="A", remaining_pct=90, user_tags=["Biuro"], list_type="owned"),
        Perfume(id=2, name="B", remaining_pct=15, user_tags=["Wieczór"], list_type="owned"),
        Perfume(id=3, name="C", remaining_pct=0, list_type="owned"),
    ]
    by_tags = dict(_group_perfumes(items, "tags"))
    assert "Biuro" in by_tags and "Bez tagów" in by_tags
    by_rem = dict(_group_perfumes(items, "remaining"))
    assert any("Pełne" in k for k in by_rem)
    assert any("Końcówki" in k for k in by_rem)
    assert any("Puste" in k for k in by_rem)

    img = render_shelf_poster_png(items, group_by="remaining", title="Moja Letnia Półka")
    assert not img.isNull()

    dlg = ShelfGalleryDialog(items)
    dlg._poster_title_edit.setText("Kolekcja Testowa")
    assert dlg._current_poster_title() == "Kolekcja Testowa"


@pytest.mark.usefixtures("qapp")
def test_qol_10_export_tab_custom_scope() -> None:
    p1 = Perfume(id=1, name="One", list_type="owned")
    p2 = Perfume(id=2, name="Two", list_type="owned")
    tab = ExportTab(lambda lt: [p1, p2] if lt == "owned" else [])
    tab.set_custom_scope([p1], "Filtr: Lato")
    assert tab._current_perfumes() == [p1]
    assert tab._custom_scope_banner.isHidden() is False
    assert "Filtr: Lato" in tab._custom_scope_lbl.text()
    tab.clear_custom_scope()
    assert len(tab._current_perfumes()) == 2
    assert tab._custom_scope_banner.isHidden() is True


@pytest.mark.usefixtures("qapp")
def test_qol_11_smart_matching_and_swap_cheaper_in_cart_and_optimizer() -> None:
    sh1 = Shop(id=1, name="Drogi")
    sh2 = Shop(id=2, name="Tani")
    target = Perfume(
        id=10,
        name="YSL La Nuit de L'Homme",
        list_type="wishlist",
        item_kind="Flakon",
        volume="100ml",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Yves-Saint-Laurent/La-Nuit.html",
    )
    offer_exp = Perfume(
        id=20,
        name="YSL La Nuit de L'Homme",
        list_type="shop",
        shop_id=1,
        shop_name="Drogi",
        item_kind="Flakon",
        volume="100ml",
        price="400 zł",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Yves-Saint-Laurent/La-Nuit.html",
    )
    offer_chp = Perfume(
        id=21,
        name="Yves Saint Laurent La Nuit de L'Homme",
        list_type="shop",
        shop_id=2,
        shop_name="Tani",
        item_kind="Flakon",
        volume="100ml",
        price="290 zł",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Yves-Saint-Laurent/La-Nuit.html",
    )
    opt = OrderOptimizerDialog([target], [sh1, sh2], [offer_exp, offer_chp])
    found = opt._find_matching_offers_for_target(target)
    assert len(found) == 2 and found[0][0].name == "Tani"

    cart = ShoppingCartDialog([offer_exp], all_shop_perfumes=[offer_exp, offer_chp], shops=[sh1, sh2], initial_selected_ids={20})
    assert cart._find_cheaper_shop_offer(offer_exp) is offer_chp
    assert cart._btn_swap_cheaper.isEnabled() is True
    cart._qty_map[20] = 3
    cart._on_swap_all_cheaper()
    assert 21 in cart._selected_ids
    assert cart._qty_map.get(21) == 3

    # Dwie zaznaczone oferty podmieniające się na tę samą najtańszą ofertę powinny sumować sztuki i czyścić price_overrides
    offer_exp_dup = Perfume(
        id=22,
        name="YSL La Nuit de L'Homme",
        list_type="shop",
        shop_id=1,
        shop_name="Drogi",
        item_kind="Flakon",
        volume="100ml",
        price="420 zł",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Yves-Saint-Laurent/La-Nuit.html",
    )
    cart2 = ShoppingCartDialog(
        [offer_exp, offer_exp_dup],
        all_shop_perfumes=[offer_exp, offer_exp_dup, offer_chp],
        shops=[sh1, sh2],
        initial_selected_ids={20, 22},
    )
    cart2._qty_map[20] = 2
    cart2._qty_map[22] = 3
    cart2._price_overrides[20] = 399.0
    cart2._on_swap_all_cheaper()
    assert cart2._selected_ids == {21}
    assert cart2._qty_map.get(21) == 5
    assert 20 not in cart2._price_overrides


@pytest.mark.usefixtures("qapp")
def test_qol_12_bridges_discovery_dupe_gift(tmp_path: Path) -> None:
    p_own = Perfume(id=1, name="Creed Aventus", list_type="owned", price="1000 zł", volume="100ml", accords=[Accord(name="owocowy", percentage=90)])
    p_wl = Perfume(id=2, name="Armaf CDNIM", list_type="wishlist", price="150 zł", volume="100ml", accords=[Accord(name="owocowy", percentage=90)])
    p_shop = Perfume(id=3, name="Al Haramain L'Aventure", list_type="shop", shop_name="S1", price="180 zł", volume="100ml", accords=[Accord(name="owocowy", percentage=88)])

    arena_called: list[list[int]] = []
    cart_called: list[int] = []
    dupe_dlg = DupeFinderDialog(
        [p_own, p_wl, p_shop],
        initial_target_id=1,
        on_add_to_cart=lambda pid: cart_called.append(pid),
        on_send_to_arena=lambda ids: arena_called.append(ids),
    )
    assert hasattr(dupe_dlg, "_btn_cart") and hasattr(dupe_dlg, "_btn_arena")

    disc = DiscoveryTab()
    assert hasattr(disc, "_btn_compare")
    compared: list[list[Perfume]] = []
    disc.compareItemsRequested.connect(compared.append)
    disc.append_result(DiscoveryResult(display_name="Alpha", official_name="Alpha", brand="B1", fragrantica_url="https://www.fragrantica.pl/perfumy/B1/Alpha.html"))
    disc.append_result(DiscoveryResult(display_name="Beta", official_name="Beta", brand="B2", fragrantica_url="https://www.fragrantica.pl/perfumy/B2/Beta.html"))
    disc._table.selectAll()
    disc._on_compare_selected()
    assert len(compared) == 1 and len(compared[0]) == 2

    with PerfumeDatabase(tmp_path / "gift.db") as db:
        gift_dlg = GiftConciergeDialog(
            db,
            [p_wl, p_shop],
            on_add_to_cart=lambda pid: cart_called.append(pid),
            on_compare_items=lambda items: compared.append(items),
        )
        assert hasattr(gift_dlg, "_btn_cart") and hasattr(gift_dlg, "_btn_compare")


@pytest.mark.usefixtures("qapp")
def test_qol_13_decant_studio_passes_selected_reservations_to_labels(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "dec.db") as db:
        p = db.add_perfume(Perfume(name="Tobacco Vanille", volume="100ml", remaining_pct=100, list_type="owned"))
        off = db.upsert_decant_offer(int(p.id), price_per_ml=8.0, keep_ml=10.0)
        r1 = db.add_decant_reservation(int(off.id), "Janek", 10.0, status="paid")
        r2 = db.add_decant_reservation(int(off.id), "Ania", 5.0, status="reserved")

        captured: dict[str, object] = {}

        def _fake_open_labels(*, start_from_reservations: bool = False, selected_reservation_ids=None):
            captured["start"] = start_from_reservations
            captured["ids"] = selected_reservation_ids

        studio = DecantStudioDialog(db, [p], on_open_labels=_fake_open_labels)
        studio._res_tbl.selectRow(0)
        studio._on_open_labels_clicked()
        assert captured["start"] is True
        assert captured["ids"] is not None and len(captured["ids"]) == 1

        lbl_dlg = DecantLabelsDialog([p], db=db, start_from_reservations=True, initial_reservation_ids={int(r1.id)})
        assert len(lbl_dlg._custom_items) == 1
        assert lbl_dlg._custom_items[0].buyer_note == "Janek"
        assert r2.id != r1.id


@pytest.mark.usefixtures("qapp")
def test_qol_14_declutter_bulk_stragan_button() -> None:
    p1 = Perfume(id=1, name="Sell Me", user_tags=["Do sprzedaży"], list_type="owned")
    called: list[list[int]] = []
    dlg = DeclutterDialog([p1], on_bulk_create_decant_drafts=lambda ids: called.append(ids), on_dispose_bottle=lambda _p: True)
    assert dlg._btn_bulk_stragan.isEnabled() is True
    dlg._on_bulk_stragan_clicked()
    assert called == [[1]]


@pytest.mark.usefixtures("qapp")
def test_qol_15_ledger_syncs_bottle_meta_and_batch_and_batch_tracker_chip(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "ldg.db") as db:
        p = db.add_perfume(Perfume(name="New Bottle", list_type="owned"))
        ldg = LedgerDialog(db, [p], (), wishlist_perfumes=[])
        ldg._type_combo.setCurrentIndex(ldg._type_combo.findData("buy"))
        ldg._perf_combo.setCurrentIndex(ldg._perf_combo.findData(int(p.id)))
        ldg._amt_spin.setValue(250.0)
        ldg._vol_spin.setValue(100.0)
        ldg._batch_edit.setText("XYZ123")
        ldg._on_submit_form()
        assert ldg.collection_changed is True
        fresh = db.get_perfume(int(p.id))
        assert fresh is not None
        assert "250" in fresh.price
        assert "100" in fresh.volume
        batches = db.list_batch_records()
        assert any(b.batch_code == "XYZ123" and b.perfume_id == int(p.id) for b in batches)

        p2 = db.add_perfume(Perfume(name="Other Bottle", list_type="owned"))
        db.add_batch_record(BatchRecord(perfume_id=int(p2.id), batch_code="OTH999", status="ready"))
        bt = BatchTrackerDialog(db, [p, p2], initial_perfume_id=int(p.id))
        assert bt._btn_clear_id_filter.isHidden() is False
        assert "New Bottle" in bt._btn_clear_id_filter.text()
        assert bt._table.rowCount() == 1
        bt._clear_initial_perfume_filter()
        assert bt._table.rowCount() == 2


@pytest.mark.usefixtures("qapp")
def test_qol_16_health_auditor_inline_meta_fix_and_undo(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "aud.db") as db:
        p = db.add_perfume(Perfume(name="Incomplete Bottle", list_type="owned"))
        dlg = HealthAuditorDialog(db)
        missing_row = -1
        for r in range(dlg._table.rowCount()):
            iss = dlg._table.item(r, 0).data(Qt.ItemDataRole.UserRole + 1)
            if iss is not None and iss.category == "missing_meta" and iss.perfume_id == int(p.id):
                missing_row = r
                break
        assert missing_row >= 0
        dlg._table.selectRow(missing_row)
        assert dlg._inline_bar.isHidden() is False
        dlg._inline_vol_edit.setText("100ml")
        dlg._inline_kind_combo.setCurrentIndex(dlg._inline_kind_combo.findData("Flakon"))
        dlg._inline_tier_combo.setCurrentIndex(dlg._inline_tier_combo.findData("A"))
        dlg._on_inline_save_next()
        after = db.get_perfume(int(p.id))
        assert after is not None and after.volume == "100ml" and after.item_kind == "Flakon" and after.tier == "A"
        dlg._on_undo_last_fix()
        reverted = db.get_perfume(int(p.id))
        assert reverted is not None and not reverted.volume and not reverted.tier
