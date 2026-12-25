"""Testy regresyjne dla poprawek z Audytu v6 (błędy, bezpieczeństwo, wydajność, UX)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.backup_merge import plan_extras_import
from src.collection_filter import matches_gender_filter
from src.database import PerfumeDatabase
from src.deduplicator import compare_perfume_names
from src.enrichment.http_client import HttpClient
from src.enrichment.parfumo import parse_parfumo_html
from src.enrichment.perfumehub import parse_perfumehub_html
from src.enrichment.scento import fetch_scento_ex
from src.exporter import export_csv, export_markdown, import_from_json_archive
from src.models import (
    Accord,
    PerformanceMetrics,
    Perfume,
    PerfumeNoteEntry,
    PerfumeNotes,
    compute_note_timelines,
    parse_price_pln,
    parse_volume_ml,
)
from src.parfumo_bridge import ParfumoBridgeServer, ParfumoSyncItem, _canonical_allowed_origin
from src.pricing import format_cross_shop_offers
from src.ranking_engine import RankingSession, RankingSessionItem, compute_rankings, suggest_test_group
from src.similarity_checker import CollectionSimilarityIndex, find_similar_in_collection
from src.sotd_recommender import recommend_sotd
from src.ui.theme import LIGHT_PALETTE, build_stylesheet


def test_compute_note_timelines_multiple_invalid_timestamps():
    """1.1: Dwa wpisy z nieparsowalnym created_at nie mogą rzucać TypeError."""
    entries = [
        PerfumeNoteEntry(id=1, perfume_id=10, entry_type="note", content="A", created_at="bad-date-1"),
        PerfumeNoteEntry(id=2, perfume_id=10, entry_type="note", content="B", created_at="bad-date-2"),
        PerfumeNoteEntry(id=3, perfume_id=10, entry_type="start", content="Start", created_at="2026-12-01T10:00:00"),
    ]
    res = compute_note_timelines(entries)
    assert len(res) == 3
    assert res[0][1] == ""
    assert res[1][1] == ""
    assert res[2][1] == "+0h 00m"


def test_ranking_last_delta_first_session_and_debutant():
    """1.2: Pierwsza sesja i debiutant w kolejnej sesji muszą mieć niezerowe last_delta."""
    p1 = Perfume(id=1, name="A")
    p2 = Perfume(id=2, name="B")
    p3 = Perfume(id=3, name="C")

    s1 = RankingSession(
        id=1,
        status="completed",
        items=[
            RankingSessionItem(perfume_id=1, slot_index=0, rank_place=1),
            RankingSessionItem(perfume_id=2, slot_index=1, rank_place=2),
        ],
    )
    stats1, _ = compute_rankings([p1, p2, p3], [s1])
    by_id1 = {st.perfume_id: st for st in stats1}
    assert by_id1[1].last_delta > 0
    assert by_id1[2].last_delta < 0

    s2 = RankingSession(
        id=2,
        status="completed",
        items=[
            RankingSessionItem(perfume_id=1, slot_index=0, rank_place=1),
            RankingSessionItem(perfume_id=3, slot_index=1, rank_place=2),
        ],
    )
    stats2, _ = compute_rankings([p1, p2, p3], [s1, s2])
    by_id2 = {st.perfume_id: st for st in stats2}
    # Debiutant p3 przegrał w swojej 1. sesji -> ujemna delta względem 1500
    assert by_id2[3].last_delta < 0


def test_suggest_test_group_deduplicates_candidates():
    """1.15: Zduplikowane ID w candidates nie zwracają 1-elementowej grupy."""
    p1 = Perfume(id=1, name="A")
    res = suggest_test_group([p1, p1], [], [], group_size=2)
    assert res == []


def test_parse_price_pln_rejects_foreign_currencies_and_partial_volumes():
    """1.3: Obce waluty nie są traktowane jako PLN, a 50/100ml zwraca 50 ml + obsługa fl. oz."""
    assert parse_price_pln("75€") is None
    assert parse_price_pln("$85") is None
    assert parse_price_pln("50 EUR") is None
    assert parse_price_pln("£40") is None
    assert parse_price_pln("250 zł") == 250.0
    assert parse_price_pln("1.250 PLN") == 1250.0

    assert parse_volume_ml("50/100ml") == 50.0
    assert parse_volume_ml("35 / 100 ml") == 35.0
    assert parse_volume_ml("100 ml") == 100.0
    oz_ml = parse_volume_ml("3.4 fl. oz.")
    assert oz_ml is not None and 100.0 <= oz_ml <= 101.0


def test_format_cross_shop_offers_no_duplicate_and_no_perfumehub_fallback():
    """4.1: Sklep bez własnej ceny nie przejmuje ceny PerfumeHub i nie duplikuje zł/100ml."""
    cand = Perfume(id=1, name="Sauvage", list_type="wishlist")
    shop_no_price = Perfume(
        id=2,
        name="Sauvage",
        list_type="shop",
        shop_name="Sklep Bez Ceny",
        price="",
        volume="100ml",
        metrics=PerformanceMetrics(perfumehub_price_per_100ml=350.0, perfumehub_price_pln=350.0, perfumehub_volume_ml=100.0),
    )
    shop_with_price = Perfume(
        id=3,
        name="Sauvage",
        list_type="shop",
        shop_name="Sklep Z Ceną",
        price="400 zł",
        volume="100ml",
    )
    txt = format_cross_shop_offers(cand, [shop_no_price, shop_with_price])
    assert "Sklep Bez Ceny: brak ceny (100ml)" in txt
    assert "350 zł/100ml · 350 zł/100ml" not in txt
    assert "🏆 Sklep Z Ceną: 400 zł (100ml) · 400 zł/100ml" in txt


def test_deduplicator_polish_concentrations_and_pure_parfum():
    """1.14: Polskie nazwy stężeń i Pure Parfum są poprawnie normalizowane."""
    is_dup_edp, _, _ = compare_perfume_names("Dior Sauvage Woda Perfumowana", "Dior Sauvage EDP", mode="smart")
    assert is_dup_edp is True
    is_dup_pure, _, _ = compare_perfume_names("Dior Sauvage Pure Parfum", "Dior Sauvage Parfum", mode="smart")
    assert is_dup_pure is True


def test_sotd_word_boundary_and_soft_filter():
    """4.2: SOTD nie dopasowuje 'oud' w 'cloud' i preferuje perfumy pasujące do wybranego tagu."""
    p_cloud = Perfume(
        id=1,
        name="Cloud Perfume",
        tier="S",
        user_rating=10.0,
        accords=[Accord("poudree", 90.0), Accord("cloud", 85.0)],
    )
    p_oud = Perfume(
        id=2,
        name="Real Oud",
        tier="C",
        user_rating=6.0,
        accords=[Accord("oud", 80.0)],
    )
    recs = recommend_sotd([p_cloud, p_oud], tag="oud", top_k=3)
    assert len(recs) == 1
    assert recs[0].perfume.id == 2


def test_collection_filter_plural_gender_forms():
    """4.7: Filtr płci obsługuje formy 'męskie' i 'damskie'."""
    assert matches_gender_filter(Perfume(name="A", gender="męskie"), "male") is True
    assert matches_gender_filter(Perfume(name="B", gender="damskie"), "female") is True


def test_similarity_index_matches_direct_and_accords():
    """2.1: CollectionSimilarityIndex wykrywa bezpośrednich klonów i zgodność akordów."""
    owned = [
        Perfume(
            id=1,
            name="Dior Sauvage Elixir",
            accords=[Accord("korzenny", 95.0), Accord("drzewny", 80.0)],
            notes=PerfumeNotes(base=["paczula"]),
        ),
        Perfume(id=2, name="Acqua di Gio", accords=[Accord("cytrusowy", 95.0)]),
    ]
    idx = CollectionSimilarityIndex(owned)
    cand = Perfume(
        id=10,
        name="Lattafa Asad",
        list_type="wishlist",
        similar_perfumes=["Dior Sauvage Elixir"],
        accords=[Accord("korzenny", 90.0), Accord("drzewny", 75.0)],
    )
    hits = find_similar_in_collection(cand, owned, similarity_index=idx)
    assert len(hits) == 1
    assert hits[0].owned_perfume.id == 1
    assert hits[0].is_fragrantica_similar is True


def test_http_client_soft_block_http_200_trips_breaker():
    """1.5: Strona Cloudflare HTTP 200 musi otwierać Circuit Breaker zamiast resetować go jako sukces."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.url = "https://www.fragrantica.com/perfume/Dior/Sauvage-31861.html"
    fake_resp.headers = {"Content-Type": "text/html; charset=utf-8"}
    fake_resp.iter_content.return_value = [b"<html><title>Just a moment...</title><body>cf-challenge</body></html>"]
    fake_resp.close = MagicMock()

    fake_sess = MagicMock()
    fake_sess.get.return_value = fake_resp
    fake_sess.proxies = {}

    client = HttpClient(min_interval_sec=0.0, verify_dns=False)
    client._custom_session = fake_sess
    res = client.get("https://www.fragrantica.com/perfume/Dior/Sauvage-31861.html")
    assert res.ok is False
    assert "Cloudflare" in res.blocked_reason
    is_open, _, _ = client.breaker.status("https://www.fragrantica.com/perfume/Dior/Sauvage-31861.html")
    assert is_open is True


def test_perfumehub_title_fallback_thousands_without_grosze():
    """1.8: Tytuł PerfumeHub '100 ml – od 1.250 zł' musi dać 1250.0 PLN, a nie 1.25 PLN."""
    html = "<html><head><title>Creed Aventus 100 ml – od 1.250 zł | PerfumeHub</title></head><body></body></html>"
    parsed = parse_perfumehub_html(html, "https://perfumehub.pl/creed-aventus")
    assert parsed.price_pln == 1250.0
    assert parsed.volume_ml == 100.0
    assert parsed.price_per_100ml == 1250.0


def test_parfumo_html_ignores_reviews_for_style_pct():
    """1.11: Procenty z recenzji użytkowników nie mogą zanieczyszczać parfumo_masculine."""
    html = (
        "<html><body><main>"
        "<div class='rating-item' data-type='scent'>8.5 120 Ratings</div>"
        "<div class='reviews'><div class='review'>This is 100% Masculine and 99% Modern!</div></div>"
        "</main></body></html>"
    )
    parsed = parse_parfumo_html(html, "https://www.parfumo.com/Perfumes/Dior/Sauvage")
    assert parsed.get("parfumo_scent") == 8.5
    assert "parfumo_masculine" not in parsed
    assert "parfumo_modern" not in parsed


def test_scento_propagates_detail_error():
    """1.13: Błąd pobierania szczegółów sluga Scento nie może znikać jako (None, '', '')."""
    mock_http = MagicMock()
    search_res = MagicMock(
        ok=True,
        text=json.dumps({"detail": {"matches": [{"house": "Dior", "name": "Sauvage", "page": "https://www.scento.com/perfume/dior-sauvage"}]}}),
        blocked_reason="",
        error="",
    )
    detail_res = MagicMock(ok=False, text="", blocked_reason="HTTP 429", error="Rate limited")
    mock_http.get.side_effect = [search_res, detail_res]

    data, blocked, err = fetch_scento_ex(mock_http, "Dior Sauvage")
    assert data is None
    assert blocked == "HTTP 429"
    assert err == "Rate limited"


def test_parfumo_bridge_pending_count_and_canonical_origin():
    """1.10 & 1.13: pending_count działa poprawnie, a CORS odrzuca Origin ze ścieżką/query."""
    assert _canonical_allowed_origin("https://www.parfumo.com") == "https://www.parfumo.com"
    assert _canonical_allowed_origin("https://www.parfumo.com/evil") == ""
    assert _canonical_allowed_origin("https://www.parfumo.com?x=1") == ""
    assert _canonical_allowed_origin("https://evil.com") == ""

    bridge = ParfumoBridgeServer()
    assert bridge.pending_count == 0
    bridge.start_queue(
        [ParfumoSyncItem(perfume_id=1, profile_id=1, name="A"), ParfumoSyncItem(perfume_id=2, profile_id=1, name="B")]
    )
    assert bridge.pending_count == 2
    bridge.stop_queue(emit_finished=False)
    assert bridge.pending_count == 0


def test_restore_database_rejects_missing_columns_and_virtual_table_spacing(tmp_path: Path):
    """1.7: restore_database odrzuca obcą bazę z niepełnymi kolumnami oraz virtual table z podwójną spacją."""
    db = PerfumeDatabase(tmp_path / "live.db")
    try:
        # 1. Obca tabela perfumes mająca tylko name i list_type
        bad_cols_db = tmp_path / "bad_cols.db"
        conn = sqlite3.connect(str(bad_cols_db))
        conn.execute("CREATE TABLE perfumes (id INTEGER PRIMARY KEY, name TEXT, list_type TEXT)")
        conn.commit()
        conn.close()
        with pytest.raises(ValueError, match=r"nie zawiera wymaganych kolumn|Nieprawidłowa struktura bazy"):
            db.restore_database(bad_cols_db)

        # 2. Tabela wirtualna z dodatkową spacją
        vt_db = tmp_path / "vt.db"
        conn2 = sqlite3.connect(str(vt_db))
        conn2.execute("CREATE  VIRTUAL  TABLE fts_evil USING fts5(x)")
        conn2.commit()
        conn2.close()
        with pytest.raises(ValueError, match="nieobsługiwane obiekty schematu"):
            db.restore_database(vt_db)
    finally:
        db.close()


def test_pin_lockout_clamped_on_clock_jump(tmp_path: Path):
    """1.9: Lockout PIN po skoku zegara nie może przekroczyć 30 s."""
    db_path = tmp_path / "pin_clamp.db"
    db = PerfumeDatabase(db_path)
    try:
        prof = db.get_active_profile()
        assert prof.id is not None
        # Symuluj zapis lockoutu z datą za 10 dni
        db.set_setting(
            f"pin_lockout_{prof.id}",
            json.dumps({"fails": 5, "locked_until_utc": time.time() + 10 * 86400}),
        )
    finally:
        db.close()

    db2 = PerfumeDatabase(db_path)
    try:
        prof2 = db2.get_active_profile()
        assert prof2.id is not None
        rem = db2.pin_lockout_remaining(prof2.id)
        assert 0.0 < rem <= 30.5
    finally:
        db2.close()


def test_exporter_shops_limit_and_zero_fragrantica_rating(tmp_path: Path):
    """1.9 & 1.15: Limit shops w imporcie JSON oraz obsługa fragrantica_rating == 0.0."""
    p = Perfume(id=1, name="Zero Rated", metrics=PerformanceMetrics(fragrantica_rating=0.0, fragrantica_votes=5))
    assert "0.00" in export_csv([p])
    assert "★ 0.00" in export_markdown([p])

    bad_json = tmp_path / "too_many_shops.json"
    bad_json.write_text(
        json.dumps({"perfumes": [], "shops": [{"name": f"S{i}"} for i in range(2005)]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="zbyt wiele sklepów"):
        import_from_json_archive(bad_json)


def test_add_perfumes_bulk_preserve_rank_syncs_in_memory_ranks(tmp_path: Path):
    """1.12: Zwrócone obiekty po preserve_rank=True mają zsynchronizowane rank_position po reindeksacji."""
    db = PerfumeDatabase(tmp_path / "ranks.db")
    try:
        p1 = Perfume(name="A", list_type="owned", rank_position=10)
        p2 = Perfume(name="B", list_type="owned", rank_position=50)
        db.add_perfumes_bulk([p1, p2], preserve_rank=True)
        assert p1.rank_position == 0
        assert p2.rank_position == 1
    finally:
        db.close()


def test_backup_merge_unmatched_counts_and_timestamp_validation():
    """1.1 & 4.5: plan_extras_import zlicza niedopasowane wpisy i oczyszcza nieprawidłowy created_at."""
    perfumes = [Perfume(id=1, name="Dior Sauvage", list_type="owned")]
    plan = plan_extras_import(
        raw_sessions=[{"items": [{"perfume_name": "Nieistniejący A"}, {"perfume_name": "Nieistniejący B"}]}],
        raw_notes=[
            {"perfume_name": "Nieistniejący", "content": "x"},
            {"perfume_name": "Dior Sauvage", "content": "OK", "created_at": "INVALID_TS"},
        ],
        perfumes=perfumes,
        existing_sessions=[],
        existing_notes=[],
    )
    assert plan.unmatched_sessions == 1
    assert plan.unmatched_notes == 1
    assert len(plan.notes_to_add) == 1
    assert plan.notes_to_add[0].created_at == ""


def test_light_theme_wcag_accent_contrast_and_focus_rules():
    """4.3: Jasny motyw ma ciemniejszy akcent (WCAG AA) i reguły :focus dla primary/tab."""
    assert LIGHT_PALETTE.accent == "#946519"
    qss = build_stylesheet(LIGHT_PALETTE)
    assert 'QPushButton[variant="primary"]:focus' in qss
    assert "QTabBar::tab:focus" in qss
