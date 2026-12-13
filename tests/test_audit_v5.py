"""Testy regresyjne audytu v5 — domena, bezpieczeństwo, wydajność, algorytmy i rdzeń UI."""

from __future__ import annotations

import os
import sqlite3
from collections import OrderedDict
from pathlib import Path

import pytest

from src.backup_merge import plan_backup_import
from src.database import PerfumeDatabase
from src.deduplicator import deduplicate_store_list
from src.enrichment.fragrantica import search_fragrantica_candidates
from src.enrichment.http_client import HttpClient
from src.enrichment.parfumo import parse_parfumo_text
from src.enrichment.perfumehub import parse_perfumehub_html
from src.enrichment.service import PerfumeEnricher
from src.exporter import (
    ALL_JSON_EXPORT_FIELDS,
    export_csv,
    export_json,
    import_from_json_archive,
)
from src.models import (
    Accord,
    PerformanceMetrics,
    Perfume,
    PerfumeNotes,
    UserProfile,
    parse_price_pln,
)
from src.name_cleaner import clean_perfume_line
from src.profile_compare import compare_profiles
from src.ranking_engine import RankingSession, RankingSessionItem, compute_rankings, suggest_test_group
from src.similarity_checker import find_similar_in_collection
from src.sotd_recommender import recommend_sotd


def test_name_cleaner_and_price_parser_v5():
    e1 = clean_perfume_line("1. Maison Francis Kurkdjian Baccarat Rouge 540 EDP 3.4 fl. oz. - €260")
    assert e1 is not None
    assert "540" in e1.clean_name
    assert "fl" not in e1.clean_name.lower()
    assert "260" not in e1.clean_name

    e2 = clean_perfume_line("Carolina Herrera 212 Men 100ml $89")
    assert e2 is not None
    assert "212" in e2.clean_name
    assert "89" not in e2.clean_name

    e3 = clean_perfume_line("Le Labo Santal 33 miniaturkę 5ml")
    assert e3 is not None
    assert "33" in e3.clean_name
    assert "miniatur" not in e3.clean_name.lower()

    e4 = clean_perfume_line("18.21 Man Made Sweet Tobacco 100ml")
    assert e4 is not None
    assert "18.21" in e4.clean_name

    assert parse_price_pln("1,200 zł") == 1200.0
    assert parse_price_pln("1 200.50 zł") == 1200.5
    assert parse_price_pln("-50 zł") is None
    assert parse_price_pln("0 zł") is None


def test_deduplicator_and_similarity_v5():
    owned = [
        Perfume(
            id=1,
            name="Maison Francis Kurkdjian Oud Satin Mood",
            brand="Maison Francis Kurkdjian",
            accords=[Accord("oud", 95.0), Accord("różany", 80.0)],
            notes=PerfumeNotes(base=["oud", "wanilia"]),
        )
    ]
    report = deduplicate_store_list(
        "1. Maison Francis Kurkdjian Oud Silk Mood 70ml\n2. Maison Francis Kurkdjian Oud Satin Mood 70ml",
        owned,
        mode="smart",
    )
    kept_names = [e.clean_name for e in report.kept]
    assert any("Silk Mood" in n for n in kept_names)
    assert not any("Satin Mood" in n for n in kept_names)

    # Słowo "oud" nie może dopasowywać podciągu w "Cloud Pink"
    cloud = Perfume(
        id=2,
        name="Ariana Grande Cloud Pink",
        brand="Ariana Grande",
        accords=[Accord("słodki", 90.0)],
        notes=PerfumeNotes(top=["cloud pink"], base=["piżmo"]),
    )
    matches = find_similar_in_collection(cloud, owned)
    for m in matches:
        assert "oud" not in [n.lower() for n in m.shared_notes]


def test_enrichment_parsers_and_bounded_executor_v5():
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Dior Sauvage EDP 100 ml",
        "offers": [
          {"@type": "Offer", "price": "1.250,00", "priceCurrency": "PLN", "name": "100 ml"}
        ]
      }
      </script>
    </head><body><h1>Dior Sauvage EDP 100 ml</h1><div>1.250,00 zł</div></body></html>
    """
    parsed_ph = parse_perfumehub_html(html, "https://perfumehub.pl/dior-sauvage-edp")
    assert parsed_ph is not None
    assert parsed_ph.price_pln == pytest.approx(1250.0, abs=0.5)

    # Parfumo: wieloliniowe % w EN/DE/PL oraz same głosy bez fałszywej oceny 10.0
    en_txt = "Scent 8.5\n120 Ratings\nLongevity 8.0\nSillage 7.5\nMasculine\n92%\nFeminine\n8%\nModern\n70%\nClassic\n30%"
    p_en = parse_parfumo_text(en_txt)
    assert p_en["parfumo_scent"] == pytest.approx(8.5)
    assert p_en["parfumo_masculine"] == pytest.approx(92.0)
    assert p_en["parfumo_modern"] == pytest.approx(70.0)

    votes_only = "Scent\n10 Ratings\nLongevity\n10 Ratings"
    p_votes = parse_parfumo_text(votes_only)
    assert p_votes.get("parfumo_scent") is None
    assert p_votes.get("parfumo_longevity") is None

    # Krótkie nazwy katalogowe Fragrantica (YSL Y) z lokalnego cache (bez sieci)
    catalog_cache: OrderedDict[str, list[tuple[str, str]]] = OrderedDict(
        {
            "https://www.fragrantica.pl/projektanci/Yves-Saint-Laurent.html": [
                ("https://www.fragrantica.pl/perfumy/Yves-Saint-Laurent/Y-Eau-de-Parfum-50757.html", "Y Eau de Parfum"),
                ("https://www.fragrantica.pl/perfumy/Yves-Saint-Laurent/La-Nuit-de-l-Homme-5521.html", "La Nuit de l'Homme"),
            ]
        }
    )
    client = HttpClient(catalog_cache=catalog_cache)
    try:
        short_hits = search_fragrantica_candidates(
            client,
            "Yves Saint Laurent Y Eau de Parfum",
            brand_hint="Yves Saint Laurent",
            catalog_only=True,
        )
    finally:
        client.close()
    assert any("Y-Eau-de-Parfum" in c.url for c in short_hits)

    # PerfumeEnricher: reużywalna pula wątków (ograniczona liczba sesji) i czyste close()
    enricher = PerfumeEnricher()
    try:
        pool1 = enricher._get_pool()
        pool2 = enricher._get_pool()
        assert pool1 is not None and pool1 is pool2
    finally:
        enricher.close()
    assert enricher._pool is None


def test_database_restore_validation_indexes_and_json_archive_v5(tmp_path: Path):
    db_path = tmp_path / "main.db"
    db = PerfumeDatabase(db_path)
    try:
        # Indeksy używane przez SQLite EXPLAIN QUERY PLAN
        plan_notes = " ".join(
            str(r[3])
            for r in db._conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM perfume_notes WHERE perfume_id = 1 AND profile_id = 1"
            ).fetchall()
        )
        plan_shop = " ".join(
            str(r[3])
            for r in db._conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM perfumes WHERE profile_id = 1 AND list_type = 'shop'"
            ).fetchall()
        )
        assert "idx_perfume_notes_perfume" in plan_notes or "SEARCH" in plan_notes
        assert "SEARCH" in plan_shop

        shop = db.create_shop("dv44", notes="Szkło 3 zł")
        assert shop.id is not None
        p_own = db.add_perfume(
            Perfume(
                name="Dior Sauvage",
                list_type="owned",
                remaining_pct=65,
                user_rating=8.5,
                user_notes="=CMD|' /C calc'!A0",
            )
        )
        p_shop = db.add_perfume(Perfume(name="Lattafa Asad", list_type="shop", shop_id=shop.id, price="99 zł"))
        assert p_own.id is not None and p_shop.id is not None

        sess = db.create_ranking_session(
            RankingSession(
                status="completed",
                items=[
                    RankingSessionItem(perfume_id=p_own.id, slot_index=0, spot_label="L. nadgarstek", rank_place=1),
                    RankingSessionItem(perfume_id=p_shop.id, slot_index=1, spot_label="P. nadgarstek", rank_place=2),
                ],
            )
        )
        assert sess.id is not None
        db.add_perfume_note(p_own.id, "Test z sesji", entry_type="start", session_id=sess.id)

        # CSV formula injection (również z białym znakiem i znakiem formatującym Cf)
        csv_text = export_csv(
            [
                Perfume(name="\u200b=SUM(A1:A2)", user_notes="  +1+1"),
                p_own,
            ]
        )
        assert "'\u200b=SUM(A1:A2)" in csv_text or "'=SUM(A1:A2)" in csv_text
        assert "'  +1+1" in csv_text or "'+1+1" in csv_text
        assert "'=CMD" in csv_text

        # Pełny roundtrip archiwum JSON (remaining_pct, created_at, shops, session_id)
        raw_json = export_json(
            db.list_perfumes(None),
            template="full",
            profile_name="Tester",
            fields=ALL_JSON_EXPORT_FIELDS,
            ranking_sessions=db.list_ranking_sessions(),
            perfume_notes=db.list_all_perfume_notes(),
            shops=db.list_shops(),
        )
        archive_path = tmp_path / "archive.json"
        archive_path.write_text(raw_json, encoding="utf-8")
        perfumes_in, _src_prof, raw_sessions, raw_notes, raw_shops = import_from_json_archive(archive_path)
        assert any(p.remaining_pct == 65 for p in perfumes_in)
        assert any(s.get("name") == "dv44" for s in raw_shops)
        assert any(n.get("session_export_id") is not None for n in raw_notes)

        # Atomowy import do świeżego profilu
        p2 = db.create_profile("Drugi")
        assert p2.id is not None
        db.set_active_profile(p2.id)
        plan = plan_backup_import(perfumes_in, [], [], existing_shop=[], strategy="skip")
        added, _updated, imp_sessions, imp_notes = db.apply_full_backup_import(
            plan,
            raw_sessions=raw_sessions,
            raw_notes=raw_notes,
            shops_meta=raw_shops,
            profile_id=p2.id,
        )
        assert added == 2
        assert imp_sessions == 1
        assert imp_notes >= 1
        assert db.get_shop_by_name("dv44", profile_id=p2.id) is not None

        # restore_database: odrzuca złośliwy plik z triggerem bez psucia głównej bazy
        bad_db = tmp_path / "malicious.db"
        with sqlite3.connect(bad_db) as conn:
            conn.execute("CREATE TABLE perfumes (id INTEGER PRIMARY KEY, name TEXT)")
            conn.execute("CREATE TABLE profiles (id INTEGER PRIMARY KEY, name TEXT)")
            conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("CREATE TABLE ranking_sessions (id INTEGER PRIMARY KEY)")
            conn.execute("CREATE TABLE ranking_entries (id INTEGER PRIMARY KEY)")
            conn.execute("CREATE TABLE perfume_notes (id INTEGER PRIMARY KEY)")
            conn.execute("CREATE TABLE shops (id INTEGER PRIMARY KEY)")
            conn.execute(
                "CREATE TRIGGER evil AFTER INSERT ON perfumes BEGIN SELECT 1; END"
            )
            conn.commit()
        with pytest.raises(ValueError):
            db.restore_database(bad_db)
        assert len(db.list_profiles()) == 2
    finally:
        db.close()


def test_ranking_sotd_and_profile_compare_v5():
    perfumes = [
        Perfume(id=i, name=f"Zapach {i}", list_type="owned", remaining_pct=(0 if i == 4 else 80))
        for i in range(1, 5)
    ]
    perfumes[0].metrics = PerformanceMetrics(
        fragrantica_rating=4.5,
        seasons={"winter": 90.0},
        time_of_day={"night": 85.0},
    )
    perfumes[3].metrics = PerformanceMetrics(
        fragrantica_rating=4.9,
        seasons={"winter": 95.0},
        time_of_day={"night": 95.0},
    )

    # Symetria rankingu Newton-Cholesky
    s1 = RankingSession(
        id=1,
        status="completed",
        items=[
            RankingSessionItem(perfume_id=1, slot_index=0, rank_place=1),
            RankingSessionItem(perfume_id=2, slot_index=1, rank_place=2),
        ],
    )
    s2 = RankingSession(
        id=2,
        status="completed",
        items=[
            RankingSessionItem(perfume_id=3, slot_index=0, rank_place=1),
            RankingSessionItem(perfume_id=4, slot_index=1, rank_place=2),
        ],
    )
    stats, _ov = compute_rankings(perfumes, [s1, s2], compute_last_delta=False)
    by_id = {st.perfume_id: st for st in stats}
    assert by_id[1].display_score == pytest.approx(by_id[3].display_score, abs=1)
    assert by_id[2].display_score == pytest.approx(by_id[4].display_score, abs=1)

    # Łączenie rozłącznych komponentów w suggest_test_group
    group = suggest_test_group(perfumes, by_id, [s1, s2], group_size=2)
    g_ids = {it.perfume_id for it in group}
    assert len(g_ids) == 2
    assert bool(g_ids & {1, 2}) and bool(g_ids & {3, 4})

    # SOTD wyklucza pusty flakon (remaining_pct == 0)
    recs = recommend_sotd(perfumes, season="winter", time_of_day="night", top_k=3)
    assert all(r.perfume.id != 4 for r in recs)

    # Monotoniczność porównania profili
    my_prof = UserProfile(id=1, name="Ja")
    other_prof = UserProfile(id=2, name="Inny")
    my_owned = [
        Perfume(
            id=10,
            name="Mój",
            user_rating=9.0,
            accords=[Accord("wanilia", 95.0), Accord("drzewny", 85.0)],
            notes=PerfumeNotes(base=["wanilia", "cedr"]),
        )
    ]
    cand_weak = Perfume(id=20, name="Słaby", accords=[Accord("cytrusowy", 90.0)])
    cand_strong = Perfume(
        id=21,
        name="Mocny",
        accords=[Accord("wanilia", 95.0), Accord("drzewny", 85.0)],
        notes=PerfumeNotes(base=["wanilia", "cedr"]),
    )
    rep = compare_profiles(my_prof, my_owned, [], other_prof, [cand_weak, cand_strong], [])
    scores = {r.perfume.id: r.match_score for r in rep.recommendations_to_try}
    assert scores[21] > scores[20]


def test_worker_cancel_pending_and_plain_tooltip_v5(tmp_path: Path):
    from src.ui.widgets import plain_tooltip  # noqa: PLC0415
    from src.ui.workers import EnrichmentWorker  # noqa: PLC0415

    tip = plain_tooltip("<b>Tom & Jerry</b>")
    assert "&lt;b&gt;Tom &amp; Jerry&lt;/b&gt;" in tip

    w = EnrichmentWorker(images_dir=tmp_path)
    w._pending_counts[42] = 1
    cancelled = w.cancel_pending(emit_signals=False)
    assert 42 in cancelled


def test_gui_v5_detail_delete_tags_dnd_filters_quickjump_and_cover_clear(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt  # noqa: PLC0415
    from PySide6.QtGui import QKeyEvent  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415
    from src.ui.quick_jump_dialog import QuickJumpDialog  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "gui_v5.db")
    p1 = db.add_perfume(Perfume(name="Dior Sauvage", list_type="owned", image_url="https://example.com/a.jpg"))
    p2 = db.add_perfume(Perfume(name="Lattafa Asad", list_type="owned"))
    assert p1.id is not None and p2.id is not None

    win = MainWindow(db=db)
    try:
        app.processEvents()
        panel = win._collection_tab.detail_panel

        # 1. _on_delete_clicked emituje deleteRequested bez AttributeError (standalone panel)
        from src.ui.detail_panel import PerfumeDetailPanel  # noqa: PLC0415

        standalone_panel = PerfumeDetailPanel()
        emitted: list[Perfume] = []
        standalone_panel.deleteRequested.connect(emitted.append)
        standalone_panel.set_perfume(p1)
        standalone_panel._on_delete_clicked()
        assert len(emitted) == 1 and emitted[0].id == p1.id
        standalone_panel.close()

        # 2. Dodawanie i usuwanie własnego tagu bez błędu usuniętego widżetu
        panel.set_perfume(p1)
        panel._custom_tag_edit.setText("MójTagV5")
        panel._on_add_custom_tag()
        assert "MójTagV5" in panel._tag_buttons
        panel._tag_buttons["MójTagV5"].setChecked(False)
        panel._flush_user_edits()
        app.processEvents()

        # 3. Usunięcie okładki czyści image_url i nie przywraca z cache
        win._on_custom_image_requested(p1, None)
        refreshed_p1 = db.get_perfume(p1.id)
        assert refreshed_p1 is not None
        assert refreshed_p1.image_local_path == ""
        assert refreshed_p1.image_url == ""

        # 4. Drag & drop sync_order przetrwa filtrowanie
        win._on_order_changed([p2.id, p1.id], "owned")
        win._collection_tab.search_edit.setText("Dior")
        win._collection_tab.apply_filter()
        win._collection_tab.clear_all_filters()
        from src.ui.widgets.perfume_list import PERFUME_DATA_ROLE  # noqa: PLC0415

        cl = win._collection_tab.collection_list
        ids_after = [cl.item(i).data(PERFUME_DATA_ROLE).id for i in range(cl.count())]
        assert ids_after == [p2.id, p1.id]

        # 5. Skok do perfuma czyści filtry bez AttributeError
        win._collection_tab.search_edit.setText("nieistnieje")
        win._collection_tab.apply_filter()
        win._jump_to_perfume_by_id(p1.id)
        assert win._collection_tab.search_edit.text() == ""

        # 6. QuickJumpDialog przekazuje Key_Down z search_edit do list_widget
        dlg = QuickJumpDialog([p1, p2], parent=win)
        try:
            assert dlg.list_widget.currentRow() == 0
            ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier)
            app.sendEvent(dlg.search_edit, ev)
            assert dlg.list_widget.currentRow() == 1
        finally:
            dlg.close()
    finally:
        win.close()
        db.close()
