"""Testy integracyjne i jednostkowe dla 7 nowych modułów z planu new_features_plan_v9.md."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import pytest
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.capsule_planner import format_capsule_checklist, generate_capsule_plan
from src.database import PerfumeDatabase
from src.db_transactions_mixin import LedgerTransaction
from src.decant_studio import compute_offer_availability, format_stragan_listing, render_decant_pricelist_card
from src.lan_companion import LanCompanionServer
from src.ledger_analytics import compute_ledger_summary
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.order_optimizer import optimize_split_order
from src.pocket_html_exporter import build_pocket_html
from src.price_watchlist import evaluate_watchlist_deals
from src.taste_profile import analyze_taste_profile, compute_scent_map_2d, predict_taste_score
from src.ui.capsule_planner_dialog import CapsulePlannerDialog
from src.ui.deals_center_dialog import DealsCenterDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.ledger_dialog import LedgerDialog
from src.ui.main_window import MainWindow
from src.ui.order_optimizer_dialog import OrderOptimizerDialog
from src.ui.pocket_companion_dialog import PocketCompanionDialog
from src.ui.taste_map_dialog import TasteMapDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_m1_ledger_transactions_cpw_burn_rate_and_dialog() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Dior Homme Intense", volume="100 ml", remaining_pct=80, list_type="owned"))
    shop = db.create_shop("dv44", shipping_cost_pln=17.0, free_shipping_threshold_pln=250.0)
    assert shop.shipping_cost_pln == pytest.approx(17.0)
    assert shop.free_shipping_threshold_pln == pytest.approx(250.0)

    tx1 = db.add_transaction(
        LedgerTransaction(
            perfume_id=p.id,
            shop_id=shop.id,
            perfume_name_snapshot=p.display_title,
            tx_type="buy",
            status="ordered",
            amount_pln=400.0,
            volume_ml=100.0,
            tx_date="2026-01-10",
            batch_code="3A01",
        )
    )
    db.add_transaction(LedgerTransaction(tx_type="shipping", status="completed", amount_pln=17.0, tx_date="2026-01-10"))
    db.add_transaction(LedgerTransaction(tx_type="sell", status="completed", amount_pln=120.0, tx_date="2026-03-01"))
    assert tx1.id is not None

    txs = db.list_transactions()
    summary_ordered = compute_ledger_summary(
        txs,
        [p],
        {int(p.id): 20},
        first_worn_dates={int(p.id): "2026-01-15T10:00:00"},
        year=2026,
    )
    assert summary_ordered.total_spent_pln == pytest.approx(0.0)
    assert summary_ordered.ordered_in_transit_count == 1
    assert summary_ordered.ordered_in_transit_pln == pytest.approx(400.0)
    assert summary_ordered.total_shipping_pln == pytest.approx(17.0)
    assert summary_ordered.total_recovered_pln == pytest.approx(120.0)
    assert summary_ordered.net_spend_pln == pytest.approx(-103.0)

    dlg = LedgerDialog(db, [p], shops=[shop])
    try:
        assert dlg._tx_table.rowCount() == 3
        dlg._tx_table.selectRow(2)
        dlg._on_mark_completed()
        assert all(t.status != "ordered" for t in db.list_transactions())
        summary_done = compute_ledger_summary(
            db.list_transactions(),
            [p],
            {int(p.id): 20},
            first_worn_dates={int(p.id): "2026-01-15T10:00:00"},
            year=2026,
        )
        assert summary_done.total_spent_pln == pytest.approx(400.0)
        assert summary_done.ordered_in_transit_count == 0
        assert summary_done.net_spend_pln == pytest.approx(297.0)
        assert summary_done.cpw_rows[0].cost_per_wear_pln == pytest.approx(20.0)
        assert summary_done.cpw_rows[0].est_months_left is not None and summary_done.cpw_rows[0].est_months_left > 0
    finally:
        dlg.close()


def test_m2_taste_profile_pca_2d_map_predictor_and_dialog() -> None:
    _app()
    p1 = Perfume(id=1, name="Iris S1", tier="S", accords=[Accord("irysowy", 90)], notes=PerfumeNotes(middle=["irys"]))
    p2 = Perfume(id=2, name="Iris S2", tier="S", accords=[Accord("irysowy", 85)], notes=PerfumeNotes(middle=["irys"]))
    p3 = Perfume(id=3, name="Oud D1", tier="D", accords=[Accord("oud", 95)], notes=PerfumeNotes(base=["oud"]))
    p4 = Perfume(id=4, name="Oud D2", tier="D", accords=[Accord("oud", 90)], notes=PerfumeNotes(base=["oud"]))
    wish_good = Perfume(id=10, name="Iris Candidate", list_type="wishlist", accords=[Accord("irysowy", 90)], notes=PerfumeNotes(middle=["irys"]))
    wish_bad = Perfume(id=11, name="Oud Candidate", list_type="wishlist", accords=[Accord("oud", 90)], notes=PerfumeNotes(base=["oud"]))

    rep = analyze_taste_profile([p1, p2, p3, p4], min_samples=2)
    assert any("irys" in a.label.casefold() for a in rep.loved_accords)
    assert any("oud" in a.label.casefold() for a in rep.disliked_accords)

    pred_good = predict_taste_score(wish_good, rep)
    pred_bad = predict_taste_score(wish_bad, rep)
    assert pred_good.predicted_score_10 > pred_bad.predicted_score_10

    pts = compute_scent_map_2d([p1, p2, p3, p4], overlay_perfumes=[wish_good])
    assert len(pts) == 5
    assert all(-1.0 <= pt.x <= 1.0 and -1.0 <= pt.y <= 1.0 for pt in pts)

    dlg = TasteMapDialog([p1, p2, p3, p4], wishlist_perfumes=[wish_good, wish_bad])
    try:
        assert dlg._dna_table.rowCount() >= 2
        assert dlg._pred_table.rowCount() == 2
    finally:
        dlg.close()


def test_m3_deals_center_alerts_atl_and_list_price_drops() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(
        Perfume(
            name="Aventus",
            list_type="wishlist",
            metrics=PerformanceMetrics(perfumehub_price_per_100ml=700.0, perfumehub_best_per_100ml=700.0),
        )
    )
    db.record_price_snapshot(int(p.id), 1000.0, 100.0, 1000.0, recorded_at="2026-01-01T10:00:00")
    db.record_price_snapshot(int(p.id), 700.0, 100.0, 700.0, recorded_at="2026-02-01T10:00:00")
    db.upsert_price_alert(int(p.id), target_per_100ml=750.0, min_drop_pct=10.0)
    shop = db.create_shop("TaniSklep")
    sp = db.add_perfume(Perfume(name="Aventus", list_type="shop", volume="100 ml", price="600 zł"), shop_id=shop.id)

    drops = db.list_price_drops(min_drop_pct=5.0)
    assert int(p.id) in drops
    hits = evaluate_watchlist_deals(
        [p],
        alerts=db.list_price_alerts(enabled_only=True),
        drops_vs_avg=drops,
        list_history_cb=lambda pid: db.list_price_history(pid, limit=30),
        shop_perfumes=[sp],
    )
    assert len(hits) == 1
    assert hits[0].is_atl is True
    assert any("Osiągnięto cel" in r for r in hits[0].reasons)
    assert "TaniSklep" in hits[0].cheaper_shop_hint

    dlg = DealsCenterDialog(db, [p], shop_perfumes=[sp])
    try:
        assert dlg._table.rowCount() == 1
    finally:
        dlg.close()


def test_m4_order_optimizer_split_vs_single_with_shipping() -> None:
    _app()
    s1 = Perfume(id=1, name="Alpha", list_type="wishlist", item_kind="Odlewka")
    s2 = Perfume(id=2, name="Beta", list_type="wishlist", item_kind="Odlewka")
    db = PerfumeDatabase(":memory:")
    shop_a = db.create_shop("ShopA", shipping_cost_pln=20.0)
    shop_b = db.create_shop("ShopB", shipping_cost_pln=15.0)
    o_a1 = db.add_perfume(Perfume(name="Alpha", list_type="shop", item_kind="Odlewka", volume="10 ml", price="50 zł"), shop_id=shop_a.id)
    o_a2 = db.add_perfume(Perfume(name="Beta", list_type="shop", item_kind="Odlewka", volume="10 ml", price="90 zł"), shop_id=shop_a.id)
    o_b2 = db.add_perfume(Perfume(name="Beta", list_type="shop", item_kind="Odlewka", volume="10 ml", price="40 zł"), shop_id=shop_b.id)

    plans = optimize_split_order([s1, s2], [shop_a, shop_b], [o_a1, o_a2, o_b2])
    assert plans
    # Split: 50 + 40 + 20 + 15 = 125 zł vs Single ShopA: 50 + 90 + 20 = 160 zł
    assert plans[0].grand_total_pln == pytest.approx(125.0)
    assert any(p.grand_total_pln == pytest.approx(160.0) for p in plans)
    assert "ShopA" in plans[0].format_seller_message(plans[0].groups[0]) or "ShopB" in plans[0].format_seller_message(plans[0].groups[0])

    dlg = OrderOptimizerDialog([s1, s2], [shop_a, shop_b], [o_a1, o_a2, o_b2])
    try:
        assert "125.00" in dlg._plan_text.toPlainText()
    finally:
        dlg.close()


def test_m5_decant_studio_availability_reservations_and_png() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Nishane Ani", volume="100 ml", remaining_pct=80, list_type="owned"))
    offer = db.upsert_decant_offer(int(p.id), price_per_ml=7.5, keep_ml=20.0)
    res = db.add_decant_reservation(int(offer.id), "Janek", 10.0, glass_cost_pln=3.5)
    assert res.total_pln == pytest.approx(78.5)

    av = compute_offer_availability(offer, p, [res])
    assert av.current_ml == pytest.approx(80.0)
    assert av.reserved_ml == pytest.approx(10.0)
    assert av.available_ml == pytest.approx(50.0)
    assert "[*]" in format_stragan_listing([av], fmt="bbcode")
    assert render_decant_pricelist_card([av]).width() == 840

    updated_rem: list[tuple[int, int]] = []
    dlg = DecantStudioDialog(db, [p], on_perfume_remaining_changed=lambda pid, pct: updated_rem.append((pid, pct)))
    try:
        dlg._res_tbl.selectRow(0)
        dlg._on_mark_shipped()
        assert updated_rem == [(int(p.id), 70)]
    finally:
        dlg.close()


def test_m6_capsule_planner_diversity_limit_and_persistence() -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(Perfume(name="Citrus Travel", item_kind="Odlewka", volume="10 ml", remaining_pct=100, tier="S", accords=[Accord("cytrusowy", 95)], list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Amber Travel", item_kind="Odlewka", volume="10 ml", remaining_pct=100, tier="A", accords=[Accord("ambrowy", 95)], list_type="owned"))
    p3 = db.add_perfume(Perfume(name="Huge Bottle", item_kind="Flakon", volume="200 ml", remaining_pct=100, tier="S", accords=[Accord("drzewny", 95)], list_type="owned"))

    picks = generate_capsule_plan([p1, p2, p3], kind="travel", count=3, days=4, max_total_ml=50.0)
    assert {pk.perfume.id for pk in picks} == {p1.id, p2.id}
    assert "Citrus Travel" in format_capsule_checklist("Wyjazd", picks, max_total_ml=50.0)

    dlg = CapsulePlannerDialog(db, [p1, p2, p3])
    try:
        dlg._name_edit.setText("Moja Taca")
        dlg._save_capsule()
        assert len(db.list_capsules()) == 1
    finally:
        dlg.close()


def test_m7_pocket_html_and_lan_companion_auth_and_wiring() -> None:
    app = _app()
    db = PerfumeDatabase(":memory:")
    p = db.add_perfume(Perfume(name="Bleu <Script>", tier="S", volume="100 ml", accords=[Accord("cytrusowy", 90)], list_type="owned"))
    html_out = build_pocket_html([p], title="Moja Kolekcja")
    assert "Kalkulator półki sklepowej" in html_out
    assert "<Script>" not in html_out  # escaped HTML title/data safely

    comp = LanCompanionServer()
    comp.set_items_snapshot([p])
    assert comp.start(port=0, allow_lan=False) is True
    try:
        base = f"http://127.0.0.1:{comp.port}"
        # Bez tokenu -> 403
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{base}/api/items", timeout=2)
        assert exc.value.code == 403

        # Z poprawnym tokenem -> 200 i lista
        with urllib.request.urlopen(f"{base}/api/items?token={comp.token}", timeout=2) as resp:
            items = json.loads(resp.read().decode("utf-8"))
            assert items[0]["id"] == int(p.id)

        logged: list[tuple[int, str, str]] = []
        comp.wearLogged.connect(lambda pid, et, txt: logged.append((pid, et, txt)))
        req = urllib.request.Request(
            f"{base}/api/wear?token={comp.token}",
            data=json.dumps({"perfume_id": int(p.id), "entry_type": "start", "content": "Test"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            assert resp.status == 200
        app.processEvents()
        assert logged == [(int(p.id), "start", "Test")]

        dlg = PocketCompanionDialog([p], comp, profile_name="Test")
        try:
            assert comp.token in dlg._url_edit.text()
        finally:
            dlg.close()
    finally:
        comp.stop()

    # MainWindow podłącza nowe moduły i zatrzymuje serwer przy zamknięciu
    win = MainWindow(db)
    try:
        assert win.lan_companion.is_running is False
    finally:
        win.close()
