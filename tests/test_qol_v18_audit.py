"""Testy regresyjne i weryfikacyjne dla pakietu poprawek z audytu — Runda 2 (Fale 1–4)."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.database import PerfumeDatabase
from src.db_backup_mixin import cleanup_orphan_images_from_file
from src.db_batches_mixin import BatchRecord
from src.db_capsules_mixin import CapsuleItem, FragranceCapsule
from src.db_layering_mixin import LayeringRecipe, LayeringRecipeItem
from src.db_tournaments_mixin import TournamentMatch
from src.db_transactions_mixin import LedgerTransaction
from src.decant_studio import OfferAvailability, format_stragan_listing
from src.enrichment.scoring import _score_candidate
from src.exporter import export_csv, export_json, export_markdown, export_txt, export_xlsx
from src.ical_exporter import _fmt_dt
from src.label_sheet_renderer import LabelItem, compute_labels_per_page, export_labels_pdf
from src.lan_companion import LanCompanionServer
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.pocket_html_exporter import build_pocket_html
from src.similarity_checker import CollectionSimilarityIndex
from src.ui.decant_labels_dialog import DecantLabelsDialog
from src.ui.decant_studio_dialog import DecantStudioDialog
from src.ui.undo_controller import UndoController
from src.year_review import build_year_review


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_wave1_undo_snapshot_restores_all_linked_records(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "undo_full.db") as db:
        p = db.add_perfume(Perfume(name="Lattafa Khamrah", brand="Lattafa", list_type="owned", volume="100ml"))
        p2 = db.add_perfume(Perfume(name="Dior Sauvage", brand="Dior", list_type="owned", volume="100ml"))
        assert p.id is not None and p2.id is not None

        db.upsert_price_alert(p.id, target_per_100ml=120.0, min_drop_pct=15.0, enabled=True)
        offer = db.upsert_decant_offer(p.id, price_per_ml=3.5, keep_ml=20.0, active=True, note="rozlewka")
        assert offer.id is not None
        db.add_decant_reservation(offer.id, "Jan", 10.0, glass_cost_pln=3.0, status="reserved", note="odbiór")

        cap = db.create_capsule(FragranceCapsule(name="Zima", items=[CapsuleItem(perfume_id=p.id, role_label="wieczór")]))
        assert cap.id is not None

        br = db.add_batch_record(BatchRecord(perfume_id=p.id, batch_code="L2025A", notes="pierwszy flakon"))
        assert br.id is not None
        db.add_maceration_log(br.id, "po 2 tyg. bardziej słodki", longevity_hours=8.5)

        rec = db.create_layering_recipe(
            LayeringRecipe(name="Słodka Baza", items=[LayeringRecipeItem(perfume_id=p.id, sprays=2, zone_label="baza")])
        )
        assert rec.id is not None

        note_entry = db.add_perfume_note(p.id, "Aplikacja", entry_type="start")
        assert note_entry.id is not None
        db.record_wear_weather(note_entry.id, 4.5, humidity_pct=78.0, condition="Pochmurno", location_name="Warszawa")

        tx = db.add_transaction(
            LedgerTransaction(tx_type="buy", perfume_id=p.id, amount_pln=140.0, tracking_note="zakup", tx_date="2026-01-10")
        )
        assert tx.id is not None

        tour = db.create_tournament(
            "Cup",
            2,
            "bt",
            [TournamentMatch(round_index=0, match_index=0, perfume_a_id=p.id, perfume_b_id=p2.id, winner_id=p.id)],
        )
        assert tour.id is not None

        snapshots = db.snapshot_perfumes_for_undo([p.id])
        assert len(snapshots) == 1
        snap = snapshots[0]
        assert len(snap.price_alerts) == 1
        assert len(snap.decant_offers) == 1
        assert len(snap.capsule_items) == 1
        assert len(snap.batch_records) == 1
        assert len(snap.layering_items) == 1
        assert len(snap.wear_weather) == 1
        assert tx.id in snap.tx_ids
        assert snap.tournament_refs

        db.delete_perfume(p.id)
        assert db.get_perfume(p.id) is None

        restored = db.restore_deleted_snapshots(snapshots)
        assert len(restored) == 1
        new_id = restored[0].id
        assert new_id is not None

        assert len(db.list_price_alerts()) == 1
        assert db.list_price_alerts()[0].perfume_id == new_id

        offers = db.list_decant_offers()
        assert len(offers) == 1 and offers[0].perfume_id == new_id
        res = db.list_decant_reservations()
        assert len(res) == 1 and res[0].offer_id == offers[0].id and res[0].buyer_name == "Jan"

        cap_after = db.get_capsule(cap.id)
        assert cap_after is not None and len(cap_after.items) == 1 and cap_after.items[0].perfume_id == new_id

        batches = db.list_batch_records(perfume_id=new_id)
        assert len(batches) == 1 and batches[0].batch_code == "L2025A"
        assert len(batches[0].logs) == 1 and batches[0].logs[0].longevity_hours == 8.5

        rec_after = db.get_layering_recipe(rec.id)
        assert rec_after is not None and len(rec_after.items) == 1 and rec_after.items[0].perfume_id == new_id

        wmap = db.get_wear_weather_map()
        assert len(wmap) == 1
        assert next(iter(wmap.values())).location_name == "Warszawa"

        txs = db.list_transactions()
        assert len(txs) == 1 and txs[0].perfume_id == new_id

        tour_after = db.get_tournament(tour.id)
        assert tour_after is not None and len(tour_after.matches) == 1
        assert tour_after.matches[0].perfume_a_id == new_id
        assert tour_after.matches[0].winner_id == new_id


def test_wave1_undo_move_skips_deleted_shop(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "undo_shop.db") as db:
        shop = db.create_shop("Usunięty Sklep")
        assert shop.id is not None
        p = db.add_perfume(Perfume(name="Test", list_type="shop", shop_id=shop.id, shop_name=shop.name))
        assert p.id is not None
        db.move_to_list(p.id, "owned")
        db.delete_shop(shop.id)

        reloaded: list[str] = []
        ctrl = UndoController()
        restored = ctrl.undo_move(db, [(p.id, "shop", shop.id, 0)], "owned", reloaded.append)
        assert restored == 0
        after = db.get_perfume(p.id)
        assert after is not None and after.list_type == "owned"


def test_wave1_cleanup_orphan_images_respects_protected_names(tmp_path: Path) -> None:
    db_path = tmp_path / "img.db"
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    with PerfumeDatabase(db_path) as db:
        db.add_perfume(Perfume(name="Keep", list_type="owned"))
    protected = img_dir / "bottle_undo123.jpg"
    orphan = img_dir / "bottle_dead999.jpg"
    protected.write_bytes(b"keep")
    orphan.write_bytes(b"drop")
    old_ts = 1_600_000_000.0
    os.utime(protected, (old_ts, old_ts))
    os.utime(orphan, (old_ts, old_ts))

    removed = cleanup_orphan_images_from_file(
        db_path,
        img_dir,
        protected_names={"bottle_undo123.jpg"},
        min_age_seconds=3600.0,
    )
    assert removed == 1
    assert protected.exists()
    assert not orphan.exists()


def test_wave1_label_sheet_63x38_pdf_fits_18_on_single_page(tmp_path: Path) -> None:
    _app()
    cols, rows, per_page = compute_labels_per_page(63.0, 38.0)
    assert (cols, rows, per_page) == (3, 6, 18)
    items = [LabelItem(perfume=Perfume(name=f"Zapach #{i}", brand="Marka"), volume_text="5ml") for i in range(18)]
    pdf_path = export_labels_pdf(items, tmp_path / "labels_18.pdf", label_w_mm=63.0, label_h_mm=38.0)
    data = pdf_path.read_bytes()
    page_count = len(re.findall(rb"/Type\s*/Page\b", data))
    assert page_count == 1


def test_wave1_ical_fmt_dt_uses_per_date_dst_offset() -> None:
    winter = datetime(2026, 1, 15, 12, 0, 0)  # noqa: DTZ001
    summer = datetime(2026, 7, 15, 12, 0, 0)  # noqa: DTZ001
    expected_w = winter.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    expected_s = summer.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    assert _fmt_dt(winter, use_utc=True) == expected_w
    assert _fmt_dt(summer, use_utc=True) == expected_s


def test_wave1_decant_studio_refresh_preserves_paused_offer_and_dynamic_sizes(tmp_path: Path) -> None:
    _app()
    with PerfumeDatabase(tmp_path / "decant.db") as db:
        p1 = db.add_perfume(Perfume(name="Alpha", list_type="owned", volume="100ml", remaining_pct=100))
        p2 = db.add_perfume(Perfume(name="Beta", list_type="owned", volume="100ml", remaining_pct=100))
        assert p1.id is not None and p2.id is not None
        off1 = db.upsert_decant_offer(p1.id, price_per_ml=5.0, active=False)
        db.upsert_decant_offer(p2.id, price_per_ml=3.0, active=True)
        assert off1.id is not None
        res = db.add_decant_reservation(off1.id, "Anna", 5.0, status="reserved")
        assert res.id is not None

        dlg = DecantStudioDialog(db, [p1, p2])
        try:
            assert dlg._res_tbl.rowCount() == 1
            dlg._res_tbl.selectRow(0)
            dlg._on_edit_reservation()
            assert dlg._editing_res_id == res.id
            assert dlg._temp_paused_offer_idx is not None
            assert dlg._res_offer_combo.currentData() == off1.id

            dlg._refresh()
            assert dlg._temp_paused_offer_idx is not None
            assert dlg._res_offer_combo.currentData() == off1.id
        finally:
            dlg.close()

        avail_active = OfferAvailability(
            offer=type(off1)(id=off1.id, profile_id=1, perfume_id=p1.id, price_per_ml=5.0, active=True),
            perfume=p1,
            current_ml=100.0,
            keep_ml=0.0,
            reserved_ml=5.0,
            available_ml=95.0,
        )
        csv_out = format_stragan_listing([avail_active], fmt="csv", sizes_ml=(3, 15))
        assert "3 ml;15 ml" in csv_out
        assert "15.00;75.00" in csv_out
        md_out = format_stragan_listing([avail_active], fmt="markdown", sizes_ml=(3, 15))
        assert "[3ml: 15 zł, 15ml: 75 zł]" in md_out


def test_wave1_decant_labels_dialog_offset_limit_and_dynamic_batch(tmp_path: Path) -> None:
    _app()
    with PerfumeDatabase(tmp_path / "lbl.db") as db:
        p = db.add_perfume(Perfume(name="Baccarat", brand="MFK", list_type="owned", volume="70ml"))
        assert p.id is not None
        db.add_batch_record(BatchRecord(perfume_id=p.id, batch_code="B2026X"))
        dlg = DecantLabelsDialog([p], db=db)
        try:
            idx_63 = next(
                i for i in range(dlg._preset_combo.count()) if dlg._preset_combo.itemData(i) == (63.0, 38.0)
            )
            dlg._preset_combo.setCurrentIndex(idx_63)
            assert dlg._offset_spin.maximum() == 17

            dlg._custom_items = [LabelItem(perfume=p, volume_text="5ml", batch_code="")]
            dlg._chk_batch.setChecked(True)
            assert dlg._selected_items()[0].batch_code == "B2026X"
            dlg._chk_batch.setChecked(False)
            assert dlg._selected_items()[0].batch_code == ""
        finally:
            dlg.close()


def test_wave2_scoring_fuzzy_typos_and_similarity_without_vectors() -> None:
    s1 = _score_candidate("Khamra", "Lattafa Khamrah", "https://example.com/lattafa-khamrah")
    s2 = _score_candidate("Lattafa Khamra", "Lattafa Khamrah", "https://example.com/lattafa-khamrah")
    assert s1 > 0.0
    assert s2 >= 0.52

    owned = Perfume(
        id=1,
        name="Dior Sauvage",
        brand="Dior",
        list_type="owned",
        similar_perfumes=["Prada Luna Rossa Carbon"],
    )
    cand = Perfume(
        id=2,
        name="Prada Luna Rossa Carbon",
        brand="Prada",
        list_type="wishlist",
    )
    hits = CollectionSimilarityIndex([owned]).find_similar(cand, min_score_pct=58)
    assert len(hits) == 1
    assert hits[0].score_pct >= 58


def test_wave2_delete_profile_clears_exact_p_suffix_only(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "profiles.db") as db:
        created_ids: list[int] = []
        for idx in range(10):
            prof = db.create_profile(f"Profil {idx + 2}")
            assert prof.id is not None
            created_ids.append(prof.id)
        p10_id = max(created_ids)
        assert p10_id >= 10
        db.set_setting("weather_city_p1", "Warszawa")
        db.set_setting(f"weather_city_p{p10_id}", "Kraków")
        db.delete_profile(1)
        assert db.get_setting("weather_city_p1", "") == ""
        assert db.get_setting(f"weather_city_p{p10_id}", "") == "Kraków"


def test_wave3_restore_price_history_entry_bypasses_dedup(tmp_path: Path) -> None:
    with PerfumeDatabase(tmp_path / "price_restore.db") as db:
        p = db.add_perfume(Perfume(name="Eros", list_type="wishlist", volume="100ml"))
        assert p.id is not None
        eid = db.record_price_snapshot(p.id, 250.0, 100.0, 250.0)
        assert eid is not None
        history = db.list_price_history(p.id)
        assert len(history) == 1
        db.record_price_snapshot(p.id, 250.0, 100.0, 250.0)
        # Normal snapshot deduplicates within 24h; restore bypasses dedup
        assert len(db.list_price_history(p.id)) == 1
        restored_id = db.restore_price_history_entry(p.id, history[0])
        assert restored_id is not None
        assert len(db.list_price_history(p.id)) == 2


def test_wave4_pocket_html_year_review_lan_and_exporter_scento(tmp_path: Path) -> None:
    shop_p = Perfume(
        id=42,
        name="Róża Piżmo",
        brand="Tester",
        list_type="shop",
        shop_name="Notino",
        tier="S",
        volume="50ml",
        price="199 zł",
        user_rating=9.0,
        scento_url="https://scento.pl/roza-pizmo",
        notes=PerfumeNotes(top=["Bergamotka"] * 25),
        accords=[Accord(name="rose", percentage=80.0)],
        metrics=PerformanceMetrics(perfumehub_price_pln=200.0, perfumehub_volume_ml=50.0),
    )
    html = build_pocket_html([shop_p])
    assert "function norm(" in html
    assert '"…"' in html or "…" in html
    assert 'value="__none__"' in html
    assert "Notino" in html
    assert "400" in html  # 200 zł / 50ml -> 400 zł / 100ml
    assert '"rt":' in html

    owned = Perfume(id=1, name="Owned One", list_type="owned")
    note = type(
        "N",
        (),
        {"perfume_id": 42, "entry_type": "start", "content": "test", "created_at": "2026-05-01T10:00:00"},
    )()
    rep = build_year_review([owned], [note], [], year=2026, all_perfumes=[owned, shop_p])
    assert rep.top_worn[0][0] == "Róża Piżmo"

    srv = LanCompanionServer()
    srv.set_items_snapshot([owned, shop_p])
    assert srv.has_owned_item(1) is True
    assert srv.has_owned_item(42) is False
    assert srv.has_wishlist_name("Nowy Zapach") is False
    srv.record_wishlist_name("Nowy Zapach")
    assert srv.has_wishlist_name("nowy zapach") is True

    txt_det = export_txt([shop_p], template="detailed")
    assert "Scento: https://scento.pl/roza-pizmo" in txt_det
    nl = json.loads(export_json([shop_p], template="names_links"))
    assert nl[0]["scento_url"] == "https://scento.pl/roza-pizmo"
    csv_out = export_csv([shop_p])
    assert "Scento URL" in csv_out
    assert "https://scento.pl/roza-pizmo" in csv_out
    md_out = export_markdown([shop_p])
    assert "Sklep: Notino" in md_out
    assert "Tier" in md_out
    assert "50ml" in md_out
    assert "400 zł" in md_out
    xlsx_path = export_xlsx([shop_p], tmp_path / "scento.xlsx")
    wb = load_workbook(str(xlsx_path))
    ws = wb.active
    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "Link Scento" in headers
    sc_col = headers.index("Link Scento") + 1
    assert ws.cell(row=2, column=sc_col).hyperlink.target == "https://scento.pl/roza-pizmo"
    wb.close()
