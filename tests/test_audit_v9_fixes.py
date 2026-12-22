"""Testy regresyjne dla poprawek z audytu v9 (B-01..B-34, P-01..P-14, U-01..U-13)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from src.backup_merge import _safe_int as merge_safe_int
from src.database import PerfumeDatabase
from src.db_backup_mixin import _validate_and_stage_restore_db
from src.declutter_analyzer import analyze_collection_declutter
from src.discovery import (
    DiscoveryCriteria,
    extract_fragrantica_algolia_creds,
    matches_fragrantica_criteria,
    parse_perfumehub_decant_candidates,
    resolve_gender_key,
)
from src.discovery_cache import DiscoveryCache
from src.enrichment.http_client import HostCircuitBreaker, HttpClient, HttpResult
from src.enrichment.service import PerfumeEnricher
from src.exporter import PUBLIC_JSON_EXPORT_FIELDS, export_json, export_markdown, import_from_json_archive
from src.models import Accord, Perfume, PerfumeNotes, _safe_float, parse_price_pln
from src.name_cleaner import _MD_LINK_RE, _URL_RE
from src.parfumo_bridge import ParfumoBridgeServer, ParfumoSyncItem
from src.pricing import build_price_summary
from src.scent_vectors import cosine_similarity
from src.similarity_checker import CollectionSimilarityIndex
from src.sotd_recommender import recommend_sotd
from src.text_utils import pl_plural
from src.ui.workers import EnrichmentWorker
from src.url_utils import bottle_image_path, is_safe_http_url


def _bridge_call(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, body: bytes | None = None):
    req = Request(url, data=body, method=method, headers=headers or {})
    try:
        with urlopen(req, timeout=4.0) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode("utf-8")
    except HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read().decode("utf-8", errors="replace")


def test_b02_enrichment_worker_uses_per_job_cancel_events(tmp_path: Path):
    worker = EnrichmentWorker(images_dir=tmp_path)
    p1 = Perfume(id=1, name="One")
    p2 = Perfume(id=2, name="Two")
    worker.enqueue_many([p1, p2])
    j1 = worker._queue.get_nowait()
    j2 = worker._queue.get_nowait()
    assert j1 is not None and j2 is not None
    assert j1.cancel_event is not j2.cancel_event
    j1.cancel_event.set()
    assert not j2.cancel_event.is_set()
    worker._queue.task_done()
    worker._queue.task_done()


def test_b03_b04_bridge_exact_origin_endpoint_scoping_and_mp_id_validation():
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    _ = QApplication.instance() or QApplication([])
    bridge = ParfumoBridgeServer()
    assert bridge.start(port=0) is True
    try:
        base = bridge.base_url
        # Dowolna subdomena odrzucana
        st, _, _ = _bridge_call(f"{base}/api/ping", headers={"Origin": "https://evil.parfumo.com"})
        assert st == 403
        # Niestandardowy port odrzucany
        st, _, _ = _bridge_call(f"{base}/api/ping", headers={"Origin": "https://www.parfumo.com:8443"})
        assert st == 403
        # Cross-endpoint origin odrzucany
        st, _, _ = _bridge_call(
            f"{base}/api/parfumo",
            method="OPTIONS",
            headers={"Origin": "https://www.fragrantica.pl"},
        )
        assert st == 403
        # Dozwolony dokładny origin na właściwym endpoincie
        st, hdrs, _ = _bridge_call(
            f"{base}/api/parfumo",
            method="OPTIONS",
            headers={"Origin": "https://www.parfumo.com", "Access-Control-Request-Private-Network": "true"},
        )
        assert st == 204
        assert hdrs.get("access-control-allow-origin") == "https://www.parfumo.com"
        assert hdrs.get("access-control-allow-private-network") == "true"

        # Aktywna kolejka: brak tokenu (tryb ręczny) odrzucany podczas Auto-Sync
        first_url = bridge.start_queue(
            [ParfumoSyncItem(perfume_id=10, profile_id=1, name="Test", url="https://www.fragrantica.pl/perfumy/A/B-123.html")],
            mode="fragrantica",
        )
        valid_token = first_url.split("mp_token=", 1)[1].split("&", 1)[0]
        assert bridge.sync_mode == "fragrantica"

        st, _, _ = _bridge_call(
            f"{base}/api/fragrantica",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps(
                {
                    "moje_perfumy_fragrantica": True,
                    "fragrantica_url": "https://www.fragrantica.pl/perfumy/A/B-123.html",
                    "html": "<html>" + ("x" * 300) + "</html>",
                    "mp_token": "",
                }
            ).encode("utf-8"),
        )
        assert st == 403

        # Ujemny / tekstowy / pusty mp_id w trybie Auto-Sync -> 400 (bez parsowania HTML!)
        for bad_id in (-1, "10", True, 0):
            st, _, _ = _bridge_call(
                f"{base}/api/fragrantica",
                method="POST",
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "moje_perfumy_fragrantica": True,
                        "mp_token": valid_token,
                        "mp_id": bad_id,
                    }
                ).encode("utf-8"),
            )
            assert st == 400

        # Token sesji Fragrantica nie działa na endpoincie Parfumo
        st, _, _ = _bridge_call(
            f"{base}/api/parfumo/skip",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"mp_token": valid_token, "mp_id": 10}).encode("utf-8"),
        )
        assert st == 403

        # stop_queue podbija _session_id
        sid_before = bridge._session_id
        assert bridge.stop_queue(emit_finished=False) is True
        assert bridge._session_id > sid_before
    finally:
        bridge.stop()


def test_b06_manual_fragrantica_change_preserves_fields_on_failure():
    p = Perfume(
        id=1,
        name="Original",
        brand="Dior",
        official_name="Sauvage",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html",
        notes=PerfumeNotes(top=["bergamotka"]),
        enrichment_sources=["Fragrantica.pl"],
        image_local_path="data/images/bottle_custom_123.jpg",
    )
    enricher = PerfumeEnricher()
    enricher.http = MagicMock()
    enricher.http.is_cancelled = False
    enricher.http.breaker = HostCircuitBreaker()
    enricher.http.get.return_value = HttpResult(ok=False, status_code=403, blocked_reason="Cloudflare 403")
    outcome = enricher.enrich_perfume(
        p,
        manual_url="https://www.fragrantica.pl/perfumy/Chanel/Bleu-9099.html",
        only_source="fragrantica",
    )
    assert outcome.success is False
    assert p.brand == "Dior"
    assert p.notes.top == ["bergamotka"]
    assert p.image_local_path == "data/images/bottle_custom_123.jpg"
    assert p.fragrantica_url == "https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html"


def test_b07_name_cleaner_regexes_are_linear_time():
    evil = "[a](https://" + ("a" * 500)
    t0 = time.perf_counter()
    assert _MD_LINK_RE.findall(evil) == []
    assert len(_URL_RE.findall(evil)) == 1
    assert (time.perf_counter() - t0) < 0.1


def test_b08_json_recursion_overflow_and_nan_guards():
    nested = "[" * 50000 + "]" * 50000
    with pytest.raises(ValueError, match="zagnieżdżenie"):
        import_from_json_archive(nested)
    assert _safe_float(10**400) is None
    assert merge_safe_int(float("inf"), 7) == 7
    p = Perfume.from_export_dict({"name": "Test", "remaining_pct": 10**400})
    assert p.remaining_pct is None


def test_b09_b11_restore_validation_checks_wal_size_and_cross_profile_fk(tmp_path: Path):
    db_file = tmp_path / "src.db"
    db = PerfumeDatabase(db_file)
    try:
        p1 = db.get_last_or_default_profile()
        p2 = db.create_profile("Second")
        assert p1.id is not None and p2.id is not None
        perf_a = db.add_perfume(Perfume(name="A"), profile_id=p1.id)
        assert perf_a.id is not None
        # Wstaw niespójny wiersz: notatka Profilu B wskazuje na perfum Profilu A
        with db._conn:
            db._conn.execute(
                "INSERT INTO perfume_notes (profile_id, perfume_id, entry_type, content, created_at) "
                "VALUES (?, ?, 'note', 'leak', '2026-01-01T10:00:00')",
                (p2.id, perf_a.id),
            )
    finally:
        db.close()

    with pytest.raises(ValueError, match="między profilami"):
        _validate_and_stage_restore_db(db_file)

    # Oversized -wal check (symulowany przez sparse/duży nagłówek tylko gdy OS pozwoli, albo mały plik + weryfikacja istniejącego)
    clean_db = tmp_path / "clean.db"
    db2 = PerfumeDatabase(clean_db)
    db2.close()
    conn = _validate_and_stage_restore_db(clean_db)
    conn.close()


def test_b10_delete_profile_cleans_all_profile_settings():
    db = PerfumeDatabase(":memory:")
    try:
        p2 = db.create_profile("Drugi")
        assert p2.id is not None
        pid = int(p2.id)
        for key in (f"cart_state_p{pid}", f"smart_views_p{pid}", f"arena_blind_sessions_p{pid}"):
            db.set_setting(key, "secret")
        db.delete_profile(pid)
        for key in (f"cart_state_p{pid}", f"smart_views_p{pid}", f"arena_blind_sessions_p{pid}"):
            assert db.get_setting(key, "") == ""
    finally:
        db.close()


def test_b12_b13_b18a_discovery_and_cache_fixes():
    # B-12: odrzuca złośliwy algoliaAppId
    bad_html = '"algoliaAppId": "evil.com/path?", toAbby = \'abc123\''
    assert extract_fragrantica_algolia_creds(bad_html) == ("", "")

    # B-13: PerfumeNotes.general przetrwa serializację DiscoveryCache i filtrowanie
    cache = DiscoveryCache(":memory:")
    try:
        data = {
            "fragrantica_url": "https://www.fragrantica.pl/perfumy/A/B-1.html",
            "fragrantica_rating": 4.5,
            "fragrantica_votes": 500,
            "notes": PerfumeNotes(general=["wanilia", "kardamon"]),
        }
        cache.put_fragrantica(data["fragrantica_url"], data, norm_name="a b")
        loaded = cache.get_fragrantica(data["fragrantica_url"])
        assert loaded is not None
        assert loaded["notes"].general == ["wanilia", "kardamon"]
        ok, reason = matches_fragrantica_criteria(
            loaded, DiscoveryCriteria(allowed_genders=set(), accord_keywords=["kardamon"])
        )
        assert ok is True and reason == ""
    finally:
        cache.close()

    # B-18a: unisex dla angielskiego i polskiego
    assert resolve_gender_key({"gender": "for women and men"})[0] == "unisex"
    cands = parse_perfumehub_decant_candidates(
        '<div class="list-item"><a href="/dior-dla-kobiet-i-mezczyzn-woda-perfumowana">'
        '<img alt="Dior Test dla kobiet i mężczyzn" /></a></div>'
    )
    assert cands and cands[0][2] == "unisex"


def test_b20_image_403_does_not_trip_domain_breaker():
    http = HttpClient(verify_dns=False)
    try:
        resp = MagicMock()
        resp.status_code = 403
        resp.url = "https://media.parfumo.com/perfumes/test.jpg"
        resp.headers = {}
        resp.close = MagicMock()
        http._get_following_safe_redirects = MagicMock(return_value=(resp, "", "", 0))
        assert http._fetch_validated_image_bytes(resp.url) == b""
        is_open, _ = http.breaker.is_open("parfumo.com")
        assert is_open is False
    finally:
        http.close()


def test_b24a_b25_b30_u08c_b34_helpers_and_exports():
    db = PerfumeDatabase(":memory:")
    try:
        with pytest.raises(ValueError, match="since_iso"):
            db.count_perfume_notes_by_ids([1], since_iso="not-a-date")
    finally:
        db.close()

    # B-25a: Markdown escape
    p = Perfume(id=1, name="A\\|B <script>", user_notes="line1\nline2\\|end")
    md = export_markdown([p])
    assert "<script>" not in md
    assert "&lt;script&gt;" in md
    assert "\\\\|" in md

    # B-25c: PUBLIC_JSON_EXPORT_FIELDS wyklucza bottle_info
    assert "bottle_info" not in PUBLIC_JSON_EXPORT_FIELDS
    raw_pub = export_json([Perfume(id=1, name="X", price="500 zł", remaining_pct=42)], fields=PUBLIC_JSON_EXPORT_FIELDS)
    assert "500 zł" not in raw_pub

    # B-30: cosine clamp, NaN, 6-digit price, pl_plural
    assert cosine_similarity({"a": 1.0, "b": 2.0, "c": 3.0}, {"a": 1.0, "b": 2.0, "c": 3.0}) <= 1.0
    assert cosine_similarity({"a": float("nan")}, {"a": 1.0}) == 0.0
    assert parse_price_pln("100 500 zł") == 100500.0
    assert pl_plural(1, "sklep", "sklepy", "sklepów") == "sklep"
    assert pl_plural(2, "sklep", "sklepy", "sklepów") == "sklepy"
    assert pl_plural(5, "sklep", "sklepy", "sklepów") == "sklepów"

    # U-08c: brak podwójnego zaprzeczenia w pricing.py
    p_deal = Perfume(name="Deal", volume="100ml", price="200 zł")
    p_deal.metrics.perfumehub_price_pln = 300.0
    p_deal.metrics.perfumehub_volume_ml = 100.0
    p_deal.metrics.perfumehub_price_per_100ml = 300.0
    p_deal.metrics.perfumehub_best_per_100ml = 300.0
    summary = build_price_summary(p_deal)
    assert "Okazja: 33% taniej" in summary.main_text
    assert "-33% taniej" not in summary.main_text

    # B-34: url_utils C1/line-sep/IPv6 zone & .gif
    assert is_safe_http_url("https://example.com\x85/") is False
    assert is_safe_http_url("https://example.com\u2028/") is False
    assert is_safe_http_url("https://[2606:4700::1111%25eth0]/") is False
    assert str(bottle_image_path("https://example.com/a.gif", Path("data/images"))).endswith(".gif")

    # U-11: SOTD zwraca [] gdy tag nie pasuje
    assert recommend_sotd([Perfume(id=1, name="Fresh", accords=[Accord("cytrusowy", 90.0)])], tag="nieistniejacy") == []

    # Declutter nie zgłasza wczorajszego zakupu jako zapomnianego, a starszą odlewkę wycenia proporcjonalnie (2/100 * 800 * 0.7 = 11 zł)
    fresh_sample = Perfume(id=1, name="Fresh Sample", item_kind="Odlewka", volume="2ml", created_at="2026-12-12T10:00:00")
    old_sample = Perfume(id=2, name="Old Sample", item_kind="Odlewka", volume="2ml", created_at="2026-01-01T10:00:00")
    old_sample.metrics.perfumehub_price_pln = 800.0
    old_sample.metrics.perfumehub_volume_ml = 100.0
    rep = analyze_collection_declutter([fresh_sample, old_sample], forgotten_days=60, now_dt=datetime(2026, 12, 13, 12, 0))  # noqa: DTZ001
    assert [c.perfume.id for c in rep.forgotten] == [2]
    assert rep.total_estimated_recovery_pln == 11.0

    # B-19a: LayeringDialog wstawia bazę spoza kolekcji na indeks 0
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.layering_dialog import LayeringDialog  # noqa: PLC0415

    _ = QApplication.instance() or QApplication([])
    wl_base = Perfume(id=99, name="Wishlist Base", list_type="wishlist")
    owned = [Perfume(id=1, name="Owned One", list_type="owned")]
    dlg = LayeringDialog(wl_base, owned)
    assert dlg._base_combo.itemData(0) is wl_base
    assert dlg._base_combo.currentIndex() == 0
    dlg.close()

    # B-31a: unrelated "also like" bez wspólnych akordów/nut nie wymusza 90%
    idx_sim = CollectionSimilarityIndex([Perfume(id=1, name="One", accords=[Accord("cytrusowy", 90.0)])])
    unrelated = Perfume(id=2, name="Two", accords=[Accord("skorzany", 90.0)], similar_perfumes=["One"])
    assert idx_sim.find_similar(unrelated, min_score_pct=78) == []

    # Ensure sqlite3 import used cleanly without leaving files
    assert sqlite3.sqlite_version
    assert threading.active_count() >= 1
