"""Testy regresyjne dla pakietu 17 poprawek integralności, parserów, kontrastu i QoL (v25)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QLineEdit

from src.database import PerfumeDatabase
from src.db_backup_mixin import _validate_and_stage_restore_db
from src.db_batches_mixin import BatchRecord
from src.db_layering_mixin import LayeringRecipe
from src.db_tournaments_mixin import TournamentMatch
from src.db_transactions_mixin import LedgerTransaction
from src.enrichment.fragrantica import _extract_brand_and_official_name
from src.enrichment.parfumo import parse_parfumo_text
from src.enrichment.perfumehub import parse_perfumehub_html_with_variants
from src.enrichment.scoring import _score_candidate
from src.layering_recommender import recommend_layering_partners
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes, parse_price_pln, parse_volume_ml
from src.perfumehub_importer import clean_perfumehub_product_title
from src.scent_vectors import build_accord_vector, build_note_set
from src.shopping_cart import _resolve_offer_pricing_with_source, auto_fill_cart_for_budget, build_cart_summary, format_order_text
from src.similarity_checker import CollectionSimilarityIndex
from src.text_utils import canonicalize_scent_token
from src.ui.main_window import MainWindow
from src.ui.theme import DARK_PALETTE, LIGHT_PALETTE, build_stylesheet
from src.ui.widgets.colors import ensure_contrast_text_color, readable_label_color, wcag_contrast_ratio
from src.ui.widgets.pixmap_cache import PixmapCache


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_v25_1_2_undo_preserves_tournament_champion_and_rez_links() -> None:
    db = PerfumeDatabase(":memory:")
    try:
        p1 = db.add_perfume(Perfume(name="Champ", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Runner", list_type="owned"))
        assert p1.id is not None and p2.id is not None

        t = db.create_tournament(
            "Cup",
            2,
            "bt",
            [TournamentMatch(round_index=0, match_index=0, perfume_a_id=int(p1.id), perfume_b_id=int(p2.id), winner_id=int(p1.id))],
        )
        assert t.id is not None
        db.save_tournament_state(
            int(t.id),
            [TournamentMatch(round_index=0, match_index=0, perfume_a_id=int(p1.id), perfume_b_id=int(p2.id), winner_id=int(p1.id))],
            champion_id=int(p1.id),
        )

        # Rozlewka + transakcja sprzedaży [rez#<id>]
        off = db.upsert_decant_offer(int(p1.id), price_per_ml=3.0, keep_ml=0.0, active=True)
        assert off.id is not None
        rez = db.add_decant_reservation(int(off.id), "Jan", 5.0, glass_cost_pln=3.0, status="shipped")
        assert rez.id is not None
        old_rid = int(rez.id)
        db.add_transaction(
            LedgerTransaction(
                perfume_id=int(p1.id),
                perfume_name_snapshot="Champ",
                tx_type="sell",
                status="completed",
                amount_pln=18.0,
                tracking_note=f"Rozlewka [rez#{old_rid}]",
            )
        )

        snaps = db.snapshot_perfumes_for_undo([int(p1.id)])
        db.delete_perfume(int(p1.id))
        t_after_del = db.get_tournament(int(t.id))
        assert t_after_del is not None and t_after_del.champion_id is None

        restored = db.restore_deleted_snapshots(snaps)
        assert len(restored) == 1 and restored[0].id is not None
        new_pid = int(restored[0].id)

        t_after_undo = db.get_tournament(int(t.id))
        assert t_after_undo is not None and t_after_undo.champion_id == new_pid

        new_res = db.list_decant_reservations()
        assert len(new_res) == 1 and new_res[0].id is not None
        txs = db.list_transactions()
        assert len(txs) == 1
        assert f"[rez#{int(new_res[0].id)}]" in txs[0].tracking_note
    finally:
        db.close()


def test_v25_3_4_delete_shop_protects_images_and_copy_shop_replace_and_isolation(tmp_path: Path) -> None:
    db = PerfumeDatabase(tmp_path / "test.db")
    try:
        prof_a = db.get_active_profile()
        prof_b = db.create_profile("Drugi")
        assert prof_a.id is not None and prof_b.id is not None

        img_file = db.images_dir / "bottle_custom_keep.jpg"
        img_file.parent.mkdir(parents=True, exist_ok=True)
        img_file.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 32)

        shop_a = db.get_or_create_shop("ShopA")
        assert shop_a.id is not None
        p_a = db.add_perfume(
            Perfume(name="ItemA", list_type="shop", shop_id=int(shop_a.id), image_local_path=str(img_file))
        )
        assert p_a.id is not None

        # Copy shop to self with replace rejected
        with pytest.raises(ValueError, match="samym sobą"):
            db.copy_shop_to_profile(int(shop_a.id), int(prof_a.id), target_shop_id=int(shop_a.id), mode="replace")

        # Copy to profile B -> mode=replace sets created_at / updated_at
        shop_b = db.create_shop("ShopB", profile_id=int(prof_b.id))
        assert shop_b.id is not None
        _tshop, copied, _skip = db.copy_shop_to_profile(
            int(shop_a.id), int(prof_b.id), target_shop_id=int(shop_b.id), mode="replace"
        )
        assert len(copied) == 1
        assert copied[0].created_at != ""
        assert copied[0].updated_at != ""

        # delete_shop z protected_names nie usuwa pliku okładki
        db.delete_shop(int(shop_a.id), protected_names=[str(img_file)])
        assert img_file.is_file()

        # Izolacja profile_id w wear_weather i batch_records
        p_b = db.add_perfume(Perfume(name="ItemB", list_type="owned"), profile_id=int(prof_b.id))
        assert p_b.id is not None
        note_a = db.add_perfume_note(
            db.add_perfume(Perfume(name="OwnA", list_type="owned")).id,  # type: ignore[arg-type]
            "ok",
            entry_type="start",
        )
        with pytest.raises(ValueError):
            db.record_wear_weather(int(note_a.id), 20.0, profile_id=int(prof_b.id))
        with pytest.raises(ValueError):
            db.add_batch_record(BatchRecord(perfume_id=int(p_b.id), batch_code="X1"), profile_id=int(prof_a.id))
    finally:
        db.close()


def test_v25_4_restore_cross_checks_catch_v22_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "cross.db"
    db = PerfumeDatabase(db_path)
    try:
        pa = db.get_active_profile()
        pb = db.create_profile("B")
        p1 = db.add_perfume(Perfume(name="A_Only", list_type="owned"))
        assert pa.id is not None and pb.id is not None and p1.id is not None
        # Wstaw nieprawidłowy cross-profile price_alert bezpośrednio przez SQL
        db._conn.execute(
            "INSERT INTO price_alerts (profile_id, perfume_id, target_per_100ml, min_drop_pct, enabled) VALUES (?, ?, ?, ?, ?)",
            (int(pb.id), int(p1.id), 200.0, 10.0, 1),
        )
        db._conn.commit()
    finally:
        db.close()
    with pytest.raises(ValueError, match="price_alerts"):
        _validate_and_stage_restore_db(db_path)


def test_v25_5_decant_update_and_nan_guards() -> None:
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(Perfume(name="AlertTest", list_type="owned"))
        assert p.id is not None
        rule = db.upsert_price_alert(int(p.id), target_per_100ml=float("nan"), min_drop_pct=float("nan"))
        assert rule.target_per_100ml is None
        assert rule.min_drop_pct == 10.0

        rec = db.create_layering_recipe(LayeringRecipe(name="NaN Test", rating=float("nan"), measured_hours=float("nan")))
        assert rec.rating == 0.0
        assert rec.measured_hours is None

        # Mieszane offsety UTC w historii cen są kanonizowane do UTC ISO
        db.record_price_snapshot(int(p.id), 300.0, 100.0, 300.0, recorded_at="2026-01-01T12:00:00+02:00")
        db.record_price_snapshot(int(p.id), 250.0, 100.0, 250.0, recorded_at="2026-01-01T11:00:00+00:00")
        hist = db.list_price_history(int(p.id))
        assert hist[0]["price_pln"] == 250.0
    finally:
        db.close()


def test_v25_6_models_price_and_volume_edge_cases() -> None:
    assert parse_price_pln("0.500 zł") == 0.5
    assert parse_price_pln("0,999 zł") == 0.999
    assert parse_price_pln("12 zł/ml") is None
    assert parse_price_pln("50 ml + szkło 5 zł = 80 zł") == 80.0
    assert parse_price_pln("2024 350") == 350.0

    assert parse_volume_ml("2x50ml") == 100.0
    assert parse_volume_ml("3 x 10 ml") == 30.0
    assert parse_volume_ml("1/2 ml") == 0.5


def test_v25_7_8_9_enrichment_parsers_and_scoring() -> None:
    # Parfumo 8.0 10 Ratings
    pf = parse_parfumo_text("Scent 8.0 10 Ratings")
    assert pf.get("parfumo_scent") == 8.0
    assert pf.get("parfumo_scent_votes") == 10

    # Scoring: silny flanker nie przypnie bazy
    sc_elixir = _score_candidate("Dior Sauvage Elixir", "Dior Sauvage", "https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html")
    assert sc_elixir < 0.40

    # PerfumeHub: Parfum z "perfumy dla mężczyzn"
    sc_parfum = _score_candidate(
        "Dior Sauvage Parfum",
        "Dior Sauvage perfumy dla mężczyzn 100 ml",
        "https://perfumehub.pl/dior-sauvage-perfumy-dla-mezczyzn-100-ml",
    )
    assert sc_parfum >= 0.50

    # Fragrantica brand selector priority
    soup = BeautifulSoup(
        '<nav><a href="/projektanci/Chanel.html">Chanel</a></nav>'
        '<span itemprop="brand"><span itemprop="name">Dior</span></span><h1>Sauvage</h1>',
        "html.parser",
    )
    brand, _off, _ = _extract_brand_and_official_name(soup, "Dior", "Sauvage")
    assert brand == "Dior"

    # PerfumeHub lowPrice bez .active + dekant/uszk.
    ph_html = """
    <script type="application/ld+json">
      {"@type":"Product","name":"Dior Sauvage 100 ml","offers":{"@type":"AggregateOffer","lowPrice":"15.00","offerCount":5}}
    </script>
    <a class="variant-tile" href="/v1">2 ml odlewka od 15,00 zł</a>
    <a class="variant-tile" href="/v2">100 ml uszk. od 199,00 zł</a>
    <a class="variant-tile" href="/v3">20 ml dekant od 50,00 zł</a>
    <a class="variant-tile" href="/v4">100 ml od 450,00 zł</a>
    """
    ph_data, _vars = parse_perfumehub_html_with_variants(ph_html, "https://perfumehub.pl/x")
    assert ph_data.price_pln == 450.0
    assert ph_data.best_per_100ml == 450.0

    # PerfumeHub importer: Elixir + marka bez duplikacji
    nm1, conc1, _ = clean_perfumehub_product_title("Jean Paul Gaultier Le Male Elixir perfumy dla mężczyzn 125 ml", brand="Jean Paul Gaultier")
    assert conc1 == "Elixir" and "Jean Paul Gaultier" in nm1
    nm2, _conc2, _ = clean_perfumehub_product_title("Lattafa Asad woda perfumowana 100 ml", brand="Lattafa Perfumes")
    assert nm2 == "Lattafa Asad"


def test_v25_11_12_13_canon_pl_en_layering_and_cart() -> None:
    assert canonicalize_scent_token("cytrusowy") == "citrus"
    assert canonicalize_scent_token("wanilia") == "vanilla"

    p_pl = Perfume(
        id=1,
        name="Fresh PL",
        list_type="owned",
        accords=[Accord("cytrusowy", 100.0), Accord("świeży", 95.0), Accord("wodny", 90.0), Accord("drzewny", 20.0)],
        notes=PerfumeNotes(top=["bergamotka"], base=["wanilia"]),
    )
    p_en = Perfume(
        id=2,
        name="Fresh EN",
        list_type="owned",
        accords=[Accord("citrus", 100.0), Accord("fresh", 95.0), Accord("aquatic", 90.0)],
        notes=PerfumeNotes(top=["bergamot"], base=["vanilla"]),
    )
    assert build_accord_vector(p_pl)["citrus"] == 100.0
    assert "bergamot" in build_note_set(p_pl)

    sim_idx = CollectionSimilarityIndex([p_pl])
    hits = sim_idx.find_similar(p_en, min_score_pct=60)
    assert hits and hits[0].score_pct >= 60

    # Ważona klasyfikacja świeży/ciepły w layeringu
    p_warm = Perfume(id=3, name="Warm", list_type="owned", accords=[Accord("amber", 90.0), Accord("vanilla", 85.0)])
    p_fresh_base = Perfume(
        id=4,
        name="BaseFresh",
        list_type="owned",
        accords=[
            Accord("citrus", 100.0),
            Accord("fresh", 95.0),
            Accord("aquatic", 90.0),
            Accord("amber", 20.0),
            Accord("woody", 18.0),
            Accord("vanilla", 15.0),
            Accord("sweet", 10.0),
        ],
    )
    sugs = recommend_layering_partners(p_fresh_base, [p_warm, p_en], mode="contrast")
    assert sugs and sugs[0].partner.id == 3

    # Shopping cart spójne skalowanie PH, (szac. PH), auto-fill dedupe
    p_ph = Perfume(
        id=10,
        name="Scaled PH",
        list_type="wishlist",
        item_kind="Flakon",
        volume="50 ml",
        metrics=PerformanceMetrics(perfumehub_price_pln=400.0, perfumehub_volume_ml=100.0, perfumehub_price_per_100ml=350.0),
    )
    pr, vol, per100, src = _resolve_offer_pricing_with_source(p_ph)
    assert src == "perfumehub" and pr == 200.0 and vol == 50.0 and per100 == 400.0
    order_txt = format_order_text(build_cart_summary([p_ph]))
    assert "(szac. PH)" in order_txt

    d1 = Perfume(id=20, name="Dior Sauvage", list_type="wishlist", item_kind="", price="300 zł", volume="100 ml")
    d2 = Perfume(id=21, name="Dior Sauvage", list_type="shop", item_kind="Flakon", price="310 zł", volume="100 ml")
    picked = auto_fill_cart_for_budget([d1, d2], 700.0)
    assert len(picked) == 1


def test_v25_14_15_16_17_db_user_fields_wcag_cache_and_shortcuts() -> None:
    _ensure_qapp()
    # WCAG contrast for avatar colors & dark black label fallback
    for hex_bg in ("#60A5FA", "#F97316", "#818CF8", "#F87171"):
        fg = ensure_contrast_text_color(QColor(hex_bg))
        assert wcag_contrast_ratio(fg, QColor(hex_bg)) >= 4.5
    assert readable_label_color(QColor("#000000"), DARK_PALETTE) != "#000000"
    assert LIGHT_PALETTE.accent == "#946519"
    qss_light = build_stylesheet(LIGHT_PALETTE)
    assert "#6B470F" in qss_light

    # PixmapCache monotonic generation reset
    PixmapCache._global_generation = 0
    PixmapCache._path_generations.clear()
    for i in range(PixmapCache._MAX_PATH_GENERATIONS):
        PixmapCache._path_generations[f"p{i}"] = 10
    PixmapCache.invalidate("p_overflow")
    assert PixmapCache._global_generation >= 11

    # DB update_user_fields zapisuje perfumehub_url / enrichment_sources / status
    db = PerfumeDatabase(":memory:")
    try:
        p = db.add_perfume(
            Perfume(name="Clear PH", list_type="owned", perfumehub_url="https://perfumehub.pl/a", enrichment_sources=["PerfumeHub"], enrichment_status="done")
        )
        assert p.id is not None
        db.update_user_fields(
            int(p.id),
            perfumehub_url="",
            enrichment_sources=[],
            enrichment_status="pending",
            enrichment_error="",
        )
        reloaded = db.get_perfume(int(p.id))
        assert reloaded is not None and reloaded.perfumehub_url == "" and reloaded.enrichment_sources == []

        win = MainWindow(db=db)
        try:
            # _stop_reminder_timer czyści _reminder_meta
            win._reminder_meta[1] = {"due_at": "2099-01-01T00:00:00+00:00", "message": "Secret"}
            win._stop_reminder_timer()
            assert not win._reminder_meta

            # Ctrl+Z na polu read-only nie blokuje Undo aplikacji
            ro = QLineEdit(win)
            ro.setReadOnly(True)
            win.show()
            ro.setFocus()
            QApplication.processEvents()
            with patch.object(win, "_undo_last_action") as mock_undo:
                win._undo_shortcut_triggered()
                mock_undo.assert_called_once()
        finally:
            win.close()
            win.deleteLater()
    finally:
        db.close()
