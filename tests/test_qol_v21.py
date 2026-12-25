"""Testy regresyjne dla pakietu 16 ulepszeń UX/QoL (v21)."""

from __future__ import annotations

import os
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QInputDialog

from src.database import PerfumeDatabase
from src.db_capsules_mixin import CapsuleItem, FragranceCapsule
from src.db_transactions_mixin import LedgerTransaction
from src.lan_companion import LanCompanionServer
from src.models import Accord, PerformanceMetrics, Perfume
from src.pocket_html_exporter import build_pocket_html
from src.ranking_engine import PerfumeRatingStats
from src.ui.bulk_import_tab import BulkImportTab
from src.ui.capsule_planner_dialog import CapsulePlannerDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.discovery_tab import DiscoveryTab
from src.ui.ledger_dialog import LedgerDialog
from src.ui.order_optimizer_dialog import OrderOptimizerDialog
from src.ui.quick_jump_dialog import QuickJumpDialog
from src.ui.shop_tab import ShopTab
from src.ui.sotd_dialog import SotdDialog
from src.ui.tabular_import_dialog import TabularImportDialog
from src.ui.wishlist_tab import WishlistAndDedupeTab


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def _make_stat(pid: int, rank_idx: int, score: int, rating: float, sessions: int = 3) -> PerfumeRatingStats:
    return PerfumeRatingStats(
        perfume_id=pid,
        mu=rating,
        sigma=1.0,
        conservative_rating=rating - 1.0,
        display_score=score,
        confidence_pct=70,
        sessions_count=sessions,
        wins_1st=sessions,
        podiums_top2=sessions,
        winrate_pct=100.0,
        rank_index=rank_idx,
    )


def test_qol21_sotd_top5_no_index_error_and_capsule_pool() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        items = [db.add_perfume(Perfume(name=f"Zapach {i}", list_type="owned", volume="100ml")) for i in range(6)]
        cap = db.create_capsule(
            FragranceCapsule(
                name="Wyjazd",
                kind="travel",
                items=[CapsuleItem(perfume_id=int(items[0].id), role_label="Dzień"), CapsuleItem(perfume_id=int(items[1].id), role_label="Noc")],
            )
        )
        dlg = SotdDialog(db, items)
        idx_k5 = dlg._top_k_combo.findData(5)
        assert idx_k5 >= 0
        dlg._top_k_combo.setCurrentIndex(idx_k5)
        assert len(dlg._last_shown_ids) == 5
        assert dlg._remind_combo.findData(30) >= 0
        # Pula ograniczona do kapsuły
        idx_cap = dlg._capsule_combo.findData(int(cap.id))
        assert idx_cap >= 0
        dlg._capsule_combo.setCurrentIndex(idx_cap)
        assert set(dlg._last_shown_ids).issubset({int(items[0].id), int(items[1].id)})
        # Opcjonalne odliczanie psików z %
        dlg._chk_auto_deduct.setChecked(True)
        dlg._sprays_spin.setValue(10)  # 1 ml ze 100 ml -> 99%
        with patch.object(dlg, "accept"):
            dlg._on_wear_today(int(items[0].id))
        fresh = db.get_perfume(int(items[0].id))
        assert fresh is not None and fresh.remaining_pct == 99
    finally:
        db.close()


def test_qol21_wishlist_arena_and_shop_tier_price_filters() -> None:
    _ensure_qapp()
    wl = WishlistAndDedupeTab(lambda: [], lambda: [])
    p1 = Perfume(id=1, name="W1", list_type="wishlist", rank_position=0)
    p2 = Perfume(id=2, name="W2", list_type="wishlist", rank_position=1)
    wl.load_wishlist([p1, p2])
    wl.set_arena_stats({2: _make_stat(2, 1, 1800, 8.2)})
    idx_in = wl._wl_status_filter.findData("in_arena")
    wl._wl_status_filter.setCurrentIndex(idx_in)
    assert wl.wishlist_list.count() == 1

    shop = ShopTab(get_owned_cb=lambda: [], get_wishlist_cb=lambda: [])
    s1 = Perfume(id=10, name="Tanio", list_type="shop", tier="A", price="90 zł", volume="50ml")
    s2 = Perfume(id=11, name="Drogo", list_type="shop", tier="C", price="450 zł", volume="100ml")
    shop.load_shop([s1, s2], haystack_cache={})
    shop._max_price_spin.setValue(150.0)
    assert len(shop._last_shown) == 1
    assert shop._last_shown[0].name == "Tanio"


def test_qol21_bulk_update_price_and_price_alert() -> None:
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Sample 1", list_type="owned", volume="2ml"))
        p2 = db.add_perfume(Perfume(name="Sample 2", list_type="owned", volume="2ml"))
        db.bulk_update_user_fields([int(p1.id), int(p2.id)], price="18 zł")
        assert db.get_perfume(int(p1.id)).price == "18 zł"
        assert db.get_perfume(int(p2.id)).price == "18 zł"
        db.upsert_price_alert(int(p1.id), min_drop_pct=15.0, enabled=True)
        alerts = db.list_price_alerts(enabled_only=True)
        assert len(alerts) == 1 and alerts[0].min_drop_pct == 15.0
    finally:
        db.close()


def test_qol21_discovery_dna_and_accord_type() -> None:
    _ensure_qapp()
    owned = [Perfume(id=1, name="Base", list_type="owned", accords=[Accord(name="amber", percentage=100.0), Accord(name="vanilla", percentage=80.0)])]
    tab = DiscoveryTab(get_owned_cb=lambda: owned)
    pct = tab._compute_dna_match_pct(["amber", "vanilla"])
    assert pct is not None and pct > 50


def test_qol21_ledger_receive_package_moves_wishlist_and_adds_batch() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        wl_p = db.add_perfume(Perfume(name="Paczka Test", list_type="wishlist"))
        tx = db.add_transaction(
            LedgerTransaction(
                perfume_id=int(wl_p.id),
                perfume_name_snapshot="Paczka Test",
                tx_type="buy",
                status="ordered",
                amount_pln=220.0,
                volume_ml=100.0,
                batch_code="ABC123",
            )
        )
        dlg = LedgerDialog(db, [], wishlist_perfumes=[wl_p])
        dlg._tx_table.selectRow(0)
        with patch.object(QInputDialog, "getText", return_value=("", False)):
            dlg._on_receive_package(confirm=False)
        updated_tx = next(t for t in db.list_transactions() if t.id == tx.id)
        assert updated_tx.status == "completed"
        fresh_p = db.get_perfume(int(wl_p.id))
        assert fresh_p is not None and fresh_p.list_type == "owned"
        assert fresh_p.remaining_pct == 100
        assert fresh_p.price == "220.00 zł"
        batches = db.list_batch_records(perfume_id=int(wl_p.id))
        assert len(batches) == 1 and batches[0].batch_code == "ABC123"
    finally:
        db.close()


def test_qol21_decant_studio_buyer_summary() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Decant A", list_type="owned", volume="100ml"))
        o1 = db.upsert_decant_offer(int(p1.id), price_per_ml=5.0, keep_ml=20.0)
        db.add_decant_reservation(int(o1.id), "Janek", 5.0, glass_cost_pln=3.0)
        db.add_decant_reservation(int(o1.id), "Janek", 10.0, glass_cost_pln=4.0)
        dlg = DecantStudioDialog(db, [p1])
        dlg._res_tbl.selectRow(0)
        with patch.object(QInputDialog, "getDouble", return_value=(17.0, True)):
            dlg._on_copy_buyer_summary()
        clip = QApplication.clipboard().text()
        assert "Janek" in clip
        assert "17.00 zł" in clip
    finally:
        db.close()


def test_qol21_pocket_html_and_lan_companion_features() -> None:
    p = Perfume(
        id=1,
        name="Dior Homme",
        list_type="owned",
        remaining_pct=80,
        accords=[Accord(name="iris", percentage=100.0)],
        metrics=PerformanceMetrics(seasons={"winter": 80.0}),
    )
    html_doc = build_pocket_html([p])
    assert 'id="so"' in html_doc
    assert "exc.every" in html_doc
    assert "❄️" in html_doc

    srv = LanCompanionServer()
    srv.set_items_snapshot([p])
    snap = srv.snapshot_items()
    assert snap[0]["remaining_pct"] == 80
    assert snap[0]["accords"] == ["iris"]


def test_qol21_quick_jump_recent_cmds_and_dynamic_hints() -> None:
    _ensure_qapp()
    p = Perfume(id=1, name="Creed Aventus", list_type="owned")
    dlg = QuickJumpDialog([p], recent_cmd_keys=["cmd:sotd"])
    assert dlg.list_widget.count() > 0
    assert "⏱" in dlg.list_widget.item(0).text()
    dlg._restore_hint()
    assert "Enter = Uruchom polecenie" in dlg._hint_lbl.text()


def test_qol21_capsule_reorder_and_import_defaults() -> None:
    _ensure_qapp()
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="One", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Two", list_type="owned"))
        dlg = CapsulePlannerDialog(db, [p1, p2])
        assert len(dlg._current_picks) == 2
        first_id = dlg._current_picks[0].perfume.id
        dlg._list.setCurrentRow(0)
        dlg._move_selected_pick(1)
        assert dlg._current_picks[1].perfume.id == first_id

        bulk = BulkImportTab(get_existing_cb=lambda _lt: [])
        bulk._default_tags_edit.setText("Discovery Set, Wiosna")
        assert bulk.default_batch_tags() == ["Discovery Set", "Wiosna"]

        tab_imp = TabularImportDialog(db)
        assert hasattr(tab_imp, "_chk_auto_enrich")

        opt = OrderOptimizerDialog([], [], [])
        assert hasattr(opt, "_target_source_combo")
    finally:
        db.close()
