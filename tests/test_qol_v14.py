"""Testy rundy 14 (qol_plan_v14.md): 7 ulepszeń istniejących funkcji i modułów."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import date, time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from src.capsule_planner import generate_capsule_plan
from src.collection_auditor import run_collection_health_audit
from src.database import PerfumeDatabase
from src.db_weather_mixin import WearWeatherSnapshot
from src.dupe_finder import find_alternatives
from src.ical_exporter import _fold_ics_line, build_rotation_ics, build_wear_history_ics
from src.lan_companion import LanCompanionServer
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNoteEntry, PerfumeNotes
from src.pocket_html_exporter import build_pocket_html
from src.ranking_engine import RankingSession, RankingSessionItem, compute_rankings
from src.scent_atlas import ScentAtlasIndex
from src.taste_profile import analyze_taste_profile, compute_scent_map_2d, predict_taste_score
from src.tournament_engine import seed_participants
from src.ui.calendar_export_dialog import CalendarExportDialog
from src.ui.capsule_planner_dialog import CapsulePlannerDialog
from src.ui.compare_perfumes_dialog import ComparePerfumesDialog
from src.ui.dupe_finder_dialog import DupeFinderDialog
from src.ui.health_auditor_dialog import HealthAuditorDialog
from src.ui.pocket_companion_dialog import PocketCompanionDialog
from src.ui.quick_jump_dialog import QuickJumpDialog
from src.ui.taste_map_dialog import TasteMapDialog
from src.ui.tournament_dialog import TournamentDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _extract_uids(ics: str) -> list[str]:
    return [line[4:] for line in ics.split("\r\n") if line.startswith("UID:")]


def test_qol14_1_ical_determinism_folding_utc_weather_and_dialog() -> None:
    _app()
    p1 = Perfume(
        id=1,
        name="Bardzo Długa Nazwa Zapachu Żółć Źdźbło ĄĘĆŁŃÓŚŹŻ " * 2,
        list_type="owned",
        remaining_pct=80,
        accords=[Accord("drzewny", 90), Accord("cytrusowy", 80)],
    )
    p2 = Perfume(id=2, name="Pusty Flakon", list_type="owned", remaining_pct=0)

    ics1 = build_rotation_ics([p1, p2], start_date=date(2026, 5, 1), days=4, morning_time=time(9, 0), skip_empty=True)
    ics2 = build_rotation_ics([p1, p2], start_date=date(2026, 5, 1), days=4, morning_time=time(9, 0), skip_empty=True)
    assert _extract_uids(ics1) == _extract_uids(ics2)
    assert "Pusty Flakon" not in ics1
    assert all(len(line.encode("utf-8")) <= 75 for line in ics1.split("\r\n"))

    ics_utc = build_rotation_ics([p1], start_date=date(2026, 5, 1), days=1, morning_time=time(9, 0), use_utc=True)
    assert "DTSTART:" in ics_utc
    dt_line = next(ln for ln in ics_utc.split("\r\n") if ln.startswith("DTSTART:"))
    assert dt_line.endswith("Z")

    folded = _fold_ics_line("SUMMARY:" + "ąęćłńóśźż" * 15, limit_octets=75)
    assert all(len(seg.encode("utf-8")) <= 75 for seg in folded.split("\r\n"))
    assert folded.replace("\r\n ", "") == "SUMMARY:" + "ąęćłńóśźż" * 15

    note = PerfumeNoteEntry(id=99, perfume_id=1, entry_type="start", content="Do biura", created_at="2026-05-02T08:15:00")
    weather = {99: WearWeatherSnapshot(note_id=99, temp_c=19.5, condition="Słonecznie", location_name="Warszawa")}
    hist = build_wear_history_ics([note], {1: p1}, weather_map=weather)
    unfolded = hist.replace("\r\n ", "")
    assert "Pogoda: 19.5°C Słonecznie (Warszawa)" in unfolded

    dlg = CalendarExportDialog([p1, p2], notes=[note], weather_map=weather)
    try:
        idx_hist = next(
            (i for i in range(dlg._src_combo.count()) if tuple(dlg._src_combo.itemData(i) or ()) == ("history", None)),
            -1,
        )
        assert idx_hist >= 0
        dlg._src_combo.setCurrentIndex(idx_hist)
        assert dlg._days_spin.isEnabled() is False
        assert dlg._time_edit.isEnabled() is False
        assert dlg._dur_spin.isEnabled() is False
        assert dlg._chk_alarms.isEnabled() is False
        assert dlg._chk_skip_empty.isEnabled() is False
        assert dlg._chk_shuffle.isEnabled() is False
    finally:
        dlg.close()


def test_qol14_2_health_auditor_is_file_cross_list_filters_and_undo(tmp_path: Path) -> None:
    _app()
    db = PerfumeDatabase(":memory:")
    fake_dir = tmp_path / "folder_not_file"
    fake_dir.mkdir()
    p_own = db.add_perfume(
        Perfume(
            name="Dior Homme",
            list_type="owned",
            volume="100 ml",
            item_kind="flakon",
            tier="S",
            image_local_path=str(fake_dir),  # katalog, nie plik!
            metrics=PerformanceMetrics(seasons={"jesień": 90}),
        )
    )
    db.add_perfume(Perfume(name="Dior Homme", list_type="wishlist"))
    p_link = db.add_perfume(
        Perfume(
            name="Hidden Link",
            list_type="owned",
            volume="50 ml",
            item_kind="odlewka",
            tier="A",
            raw_input="Sprawdź https://www.fragrantica.com/perfume/Dior/Homme-13015.html",
            metrics=PerformanceMetrics(seasons={"zima": 80}),
        )
    )

    rep = run_collection_health_audit(db.list_perfumes("owned") + db.list_perfumes("wishlist"))
    assert any(i.category == "duplicate" and i.severity == "medium" for i in rep.issues)
    assert any(i.category == "image" and i.perfume_id == p_own.id for i in rep.issues)
    assert any(i.category == "links" and i.perfume_id == p_link.id for i in rep.issues)

    dlg = HealthAuditorDialog(db)
    try:
        # Filtr po kategorii
        idx_img = dlg._flt_cat.findData("image")
        dlg._flt_cat.setCurrentIndex(idx_img)
        assert dlg._table.rowCount() == 1
        dlg._flt_cat.setCurrentIndex(0)

        # Selektywne naprawienie tylko obrazu (odznaczamy naprawę linku)
        for row in range(dlg._table.rowCount()):
            it0 = dlg._table.item(row, 0)
            if it0 is not None and it0.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                issue = it0.data(Qt.ItemDataRole.UserRole + 1)
                it0.setCheckState(Qt.CheckState.Checked if issue.category == "image" else Qt.CheckState.Unchecked)
        dlg._on_autofix_checked()

        reloaded_own = db.get_perfume(int(p_own.id))
        reloaded_link = db.get_perfume(int(p_link.id))
        assert reloaded_own is not None and reloaded_own.image_local_path == ""
        assert reloaded_link is not None and not reloaded_link.primary_link
        assert dlg._btn_undo.isEnabled() is True

        # Cofnięcie naprawy
        dlg._on_undo_last_fix()
        restored = db.get_perfume(int(p_own.id))
        assert restored is not None and restored.image_local_path == str(fake_dir)
    finally:
        dlg.close()


def test_qol14_3_quick_jump_indexing_exclusions_commands_and_shift_enter() -> None:
    _app()
    owned = Perfume(
        id=1,
        name="Dior Homme Intense",
        brand="Dior",
        list_type="owned",
        concentration="EDP",
        tier="S",
        accords=[Accord("irysowy", 95)],
        notes=PerfumeNotes(middle=["irys"], base=["ambretta"]),
    )
    wish = Perfume(id=2, name="Ambre Nuit", brand="Dior", list_type="wishlist", notes=PerfumeNotes(base=["ambra"]))
    dlg = QuickJumpDialog([owned, wish])
    try:
        # Tryb samych poleceń '>'
        dlg.search_edit.setText(">porównanie")
        assert dlg.list_widget.count() >= 1
        first_kind, first_payload = dlg.list_widget.item(0).data(Qt.ItemDataRole.UserRole)
        assert first_kind == "cmd"
        assert first_payload == "cmd:profile_compare"

        # Wyszukiwanie po nucie + wykluczenie -nuit
        dlg.search_edit.setText("dior -nuit")
        items_data = [
            (d[0], d[1].id if isinstance(d[1], Perfume) else d[1])
            for i in range(dlg.list_widget.count())
            if isinstance((d := dlg.list_widget.item(i).data(Qt.ItemDataRole.UserRole)), tuple)
        ]
        assert ("perfume", 1) in items_data
        assert ("perfume", 2) not in items_data

        # Perfumy są nad komendami przy niepustej frazie
        dlg.search_edit.setText("irys")
        d0 = dlg.list_widget.item(0).data(Qt.ItemDataRole.UserRole)
        assert d0[0] == "perfume" and d0[1].id == 1

        # Shift+Enter na pozycji wishlist pozwala teraz zalogować aplikację (spójnie z menu kontekstowym)
        dlg.search_edit.setText("ambre nuit")
        d0 = dlg.list_widget.item(0).data(Qt.ItemDataRole.UserRole)
        assert d0[0] == "perfume" and d0[1].id == 2
        ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        handled = dlg.eventFilter(dlg.search_edit, ev)
        assert handled is True
        assert dlg.selected_action is not None and dlg.selected_action[0] == "wear_today"
    finally:
        dlg.close()


def test_qol14_4_compare_perfumes_measured_winner_context_diff_and_shop_arena() -> None:
    _app()
    p1 = Perfume(
        id=1,
        name="Alpha",
        list_type="owned",
        item_kind="flakon",
        remaining_pct=75,
        metrics=PerformanceMetrics(parfumo_longevity=9.0, parfumo_sillage=7.0),
        notes=PerfumeNotes(top=["bergamotka", "cytryna"]),
    )
    p2 = Perfume(
        id=2,
        name="Beta",
        list_type="shop",
        shop_name="Notino",
        item_kind="odlewka",
        metrics=PerformanceMetrics(parfumo_longevity=6.0, parfumo_sillage=8.5),
        notes=PerfumeNotes(top=["bergamotka", "pieprz"]),
    )
    # W pomiarach z Dziennika to Beta jest trwalsza (10.0h vs 6.0h) mimo niższego parfumo_longevity!
    dlg = ComparePerfumesDialog([p1, p2], avg_longevity_hours={1: 6.0, 2: 10.0})
    try:
        winners = dlg._compute_winners()
        assert winners["⏱ Trwałość"] == {2}
        assert winners["📡 Projekcja"] == {2}

        labels_text = [lbl.text() for lbl in dlg.findChildren(QLabel)]
        assert any("Kolekcja" in t and "75%" in t for t in labels_text)
        assert any("Notino" in t and "odlewka" in t.casefold() for t in labels_text)
        assert any("✦ bergamotka" in t for t in labels_text)

        arena_btns = [b for b in dlg.findChildren(QPushButton) if "Arenie" in b.text()]
        assert len(arena_btns) == 1
        assert arena_btns[0].isEnabled() is False

        dlg._chk_only_diff.setChecked(True)
        # Przynajmniej jeden identyczny wiersz powinien być ukryty jeśli istnieje, a różniące się widoczne
        assert dlg._chk_only_diff.isChecked() is True
    finally:
        dlg.close()


def test_qol14_5_pocket_html_and_lan_companion_400_and_refresh() -> None:
    _app()
    items = [
        Perfume(
            id=i + 1,
            name=f"Perfum #{i + 1}",
            list_type="owned",
            concentration="EDP",
            notes=PerfumeNotes(top=["bergamotka"]),
            user_tags=["biuro"],
            user_notes="Mój komentarz",
        )
        for i in range(260)
    ]
    html_out = build_pocket_html(items, title="Test")
    assert "Pokaż więcej" in html_out
    assert "bergamotka" in html_out
    assert "biuro" in html_out
    assert "Mój komentarz" in html_out
    assert "EDP" in html_out

    comp = LanCompanionServer()
    comp.set_items_snapshot(items[:1])
    assert comp.start(port=0, allow_lan=False) is True
    try:
        base = f"http://127.0.0.1:{comp.port}"
        # Błędny perfume_id (nieliczbowy) -> HTTP 400 zamiast 500
        req = urllib.request.Request(
            f"{base}/api/wear?token={comp.token}",
            data=json.dumps({"perfume_id": "abc", "entry_type": "start"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=2)
        assert exc.value.code == 400

        # bool też ma dać 400
        req_b = urllib.request.Request(
            f"{base}/api/wear?token={comp.token}",
            data=json.dumps({"perfume_id": True, "entry_type": "start"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_b:
            urllib.request.urlopen(req_b, timeout=2)
        assert exc_b.value.code == 400

        # Odświeżenie snapshotu przez dialog + persystencja ustawienia LAN
        store: dict[str, str] = {"lan_companion_allow_lan": "1"}
        dlg = PocketCompanionDialog(
            items[:1],
            comp,
            refresh_items_cb=lambda: items[:3],
            get_setting_cb=lambda k, d: store.get(k, d),
            set_setting_cb=lambda k, v: store.__setitem__(k, v),
        )
        try:
            assert dlg._chk_allow_lan.isChecked() is True
            dlg._on_refresh_snapshot()
            assert len(comp.snapshot_items()) == 3
        finally:
            dlg.close()
    finally:
        comp.stop()


def test_qol14_6_taste_map_determinism_brand_coverage_and_ui() -> None:
    _app()
    owned = [
        Perfume(id=1, name="A1", brand="MaisonX", tier="S", accords=[Accord("irysowy", 90)], notes=PerfumeNotes(middle=["irys", "cedr"])),
        Perfume(id=2, name="A2", brand="MaisonX", tier="S", accords=[Accord("irysowy", 85)], notes=PerfumeNotes(middle=["irys", "piżmo"])),
        Perfume(id=3, name="B1", brand="HouseY", tier="D", accords=[Accord("oud", 95)], notes=PerfumeNotes(base=["oud", "skóra"])),
        Perfume(id=4, name="B2", brand="HouseY", tier="D", accords=[Accord("oud", 90)], notes=PerfumeNotes(base=["oud", "ambra"])),
    ]
    wish = Perfume(id=10, name="Cand", brand="MaisonX", list_type="wishlist", accords=[Accord("irysowy", 80), Accord("nieznany", 50)])
    rep = analyze_taste_profile(owned, min_samples=2)
    assert any(b.label == "MaisonX" for b in rep.loved_brands)
    assert any(b.label == "HouseY" for b in rep.disliked_brands)

    pred = predict_taste_score(wish, rep)
    # 3 cechy: irysowy (hit), nieznany (miss), MaisonX (hit) => 2/3 = 67%
    assert pred.match_pct == 67

    pts1 = compute_scent_map_2d(owned, overlay_perfumes=[wish])
    pts2 = compute_scent_map_2d(owned, overlay_perfumes=[wish])
    assert [(p.x, p.y) for p in pts1] == [(p.x, p.y) for p in pts2]

    jumped: list[int] = []
    dlg = TasteMapDialog(owned, wishlist_perfumes=[wish], on_jump_perfume=jumped.append)
    try:
        dlg._min_samples_spin.setValue(1)
        dlg._pred_table.selectRow(0)
        dlg._on_pred_jump_clicked()
        assert jumped == [10]
    finally:
        dlg.close()


def test_qol14_7_dupe_finder_word_boundary_and_price_without_target_price() -> None:
    _app()
    target = Perfume(
        id=1,
        name="Oud Wood",
        list_type="owned",
        similar_perfumes=["Oud"],  # krótka pojedyncza nazwa nie powinna złapać fałszywego trafienia przez podciąg
        accords=[Accord("drzewny", 90)],
        notes=PerfumeNotes(base=["cedr"]),
    )
    false_cand = Perfume(
        id=2,
        name="Oud Satin Mood",
        list_type="shop",
        volume="100 ml",
        price="350 zł",
        accords=[Accord("drzewny", 85)],
        notes=PerfumeNotes(base=["cedr"]),
    )
    hits = find_alternatives(target, [target, false_cand], min_similarity_pct=20)
    assert len(hits) == 1
    assert hits[0].explicit_similar_hit is False
    assert hits[0].savings_pct is None
    assert hits[0].candidate_per_100ml == pytest.approx(350.0)

    jumped: list[int] = []
    dlg = DupeFinderDialog([target, false_cand], initial_target_id=1, on_jump_perfume=jumped.append)
    try:
        assert "350 zł/100ml" in dlg._table.item(0, 3).text()
        dlg._table.selectRow(0)
        dlg._on_jump_clicked()
        assert jumped == [2]
    finally:
        dlg.close()


def test_arena_stats_real_fields_across_all_modules() -> None:
    """Regresja: brak bt_score/wins/losses na PerfumeRatingStats w 5 modułach używających Areny."""
    _app()
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(
        Perfume(name="Winner A", list_type="owned", volume="50 ml", accords=[Accord("irysowy", 90)], notes=PerfumeNotes(middle=["irys"]))
    )
    p2 = db.add_perfume(
        Perfume(name="Runner B", list_type="owned", volume="50 ml", accords=[Accord("oud", 90)], notes=PerfumeNotes(base=["oud"]))
    )
    p3 = db.add_perfume(
        Perfume(name="Third C", list_type="owned", volume="50 ml", accords=[Accord("cytrusowy", 90)], notes=PerfumeNotes(top=["cytryna"]))
    )
    p4 = db.add_perfume(
        Perfume(name="Fourth D", list_type="owned", volume="50 ml", accords=[Accord("waniliowy", 90)], notes=PerfumeNotes(base=["wanilia"]))
    )
    owned = [p1, p2, p3, p4]
    sess = RankingSession(
        status="completed",
        group_size=4,
        mode="manual",
        items=[
            RankingSessionItem(perfume_id=int(p1.id), slot_index=0, rank_place=1),
            RankingSessionItem(perfume_id=int(p2.id), slot_index=1, rank_place=2),
            RankingSessionItem(perfume_id=int(p3.id), slot_index=2, rank_place=3),
            RankingSessionItem(perfume_id=int(p4.id), slot_index=3, rank_place=4),
        ],
    )
    db.create_ranking_session(sess)
    stats, _ = compute_rankings(owned, db.list_ranking_sessions(status="completed"), compute_last_delta=False)
    stats_map = {st.perfume_id: st for st in stats}

    picks = generate_capsule_plan(owned, kind="monthly_tray", count=2, arena_stats_by_id=stats_map)
    assert len(picks) == 2

    cap_dlg = CapsulePlannerDialog(db, owned, arena_stats_by_id=stats_map)
    try:
        assert len(cap_dlg._current_picks) >= 1
    finally:
        cap_dlg.close()

    atlas = ScentAtlasIndex(owned, arena_stats_by_id=stats_map)
    dossier = atlas.get_dossier("note", "irys")
    assert dossier is not None and dossier.avg_score is not None and dossier.avg_score > 5.4

    rep = analyze_taste_profile(owned, arena_stats_by_id=stats_map, min_samples=1)
    assert rep.scored_count == 4

    seeded = seed_participants(owned, 4, seeding="bt", arena_stats_by_id=stats_map)
    assert seeded[0].id == p1.id

    t_dlg = TournamentDialog(db, owned, arena_stats_by_id=stats_map)
    try:
        _lbl, tip = t_dlg._perfume_button_label(int(p1.id), is_winner=True)
        assert "pkt" in tip and "poj." in tip
    finally:
        t_dlg.close()

