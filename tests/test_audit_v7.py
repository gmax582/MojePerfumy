"""Testy regresyjne dla audytu v2 (audit_plan_v2.md)."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton

from src.database import PerfumeDatabase
from src.declutter_analyzer import analyze_collection_declutter
from src.enrichment.fragrantica import _extract_alternate_urls, make_soup
from src.enrichment.http_client import _HostRateLimiter
from src.enrichment.parfumo import parse_parfumo_html
from src.layering_recommender import recommend_layering_partners
from src.models import Accord, Perfume, parse_note_timestamp
from src.ranking_engine import PerfumeRatingStats, RankingOverview, format_ranking_report
from src.shopping_cart import build_cart_summary
from src.ui import price_history_dialog as phd
from src.ui.collection_tab import CollectionTab
from src.ui.detail_panel import PerfumeDetailPanel
from src.ui.ranking_arena_tab import RankingArenaTab
from src.ui.sotd_dialog import SotdDialog
from src.ui.widgets import copy_text_with_button_feedback


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_collection_tab_smart_preset_no_crash():
    tab = CollectionTab()
    tab.load_collection([Perfume(id=1, name="Test", list_type="owned", remaining_pct=15)], haystack_cache={})
    # Wcześniej wywoływało nieistniejące apply_preset_filter -> AttributeError
    tab._apply_preset_dict({"status": "low_level"})
    assert tab.collection_list.count() == 1
    tab.close()


def test_detail_panel_price_history_button_uses_self_perfume(tmp_path: Path, monkeypatch):
    db = PerfumeDatabase(str(tmp_path / "dp.db"))
    try:
        added = db.add_perfume(Perfume(name="Dior Homme", list_type="owned"))
        assert added.id is not None
        assert db.record_price_snapshot(added.id, 390.0, 100.0, 390.0) is True

        panel = PerfumeDetailPanel()
        panel.notes_timeline.set_database(db)
        panel.set_perfume(added)
        assert not panel._btn_price_history.isHidden()

        opened_titles: list[str] = []
        monkeypatch.setattr(phd.PriceHistoryDialog, "exec", lambda self: opened_titles.append(self._title) or 1)
        panel._on_show_price_history()
        assert opened_titles == ["Dior Homme"]
        panel.close()
    finally:
        db.close()


def test_ranking_arena_load_custom_group_no_crash(tmp_path: Path):
    db = PerfumeDatabase(str(tmp_path / "arena.db"))
    try:
        p1 = db.add_perfume(Perfume(name="Alpha", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Beta", list_type="owned"))
        assert p1.id is not None and p2.id is not None
        all_p = [p1, p2]
        tab = RankingArenaTab(db, lambda lt: all_p if lt == "owned" else [])
        tab.load_custom_group([p1.id, p2.id])
        assert len(tab._current_items) == 2
        assert tab._current_items[0].selection_reason == "📌 Wybrany ręcznie"
        tab.close()
    finally:
        db.close()


def test_record_price_snapshot_profile_isolation_and_mixed_tz(tmp_path: Path):
    db = PerfumeDatabase(str(tmp_path / "iso.db"))
    try:
        p1 = db.add_perfume(Perfume(name="Only Profile 1", list_type="owned"))
        prof2 = db.create_profile("Drugi")
        assert p1.id is not None and prof2.id is not None

        # Próba zapisu historii cen dla perfuma z profilu 1 w kontekście profilu 2 -> odrzucona
        assert db.record_price_snapshot(p1.id, 250.0, 100.0, 250.0, profile_id=prof2.id) is False
        assert db.list_price_history(p1.id, profile_id=prof2.id) == []

        # Mieszane naive i aware timestampy nie rzucają TypeError
        assert db.record_price_snapshot(p1.id, 250.0, 100.0, 250.0, recorded_at="2026-05-01T10:00:00") is True
        assert db.record_price_snapshot(p1.id, 250.0, 100.0, 250.0, recorded_at="2026-05-01T10:05:00+00:00") is False
        # NaN volume_ml zostaje zsanityzowane do 0.0
        assert db.record_price_snapshot(p1.id, 200.0, float("nan"), 200.0, recorded_at="2026-05-05T10:00:00") is True
        hist = db.list_price_history(p1.id)
        assert hist[0]["volume_ml"] == 0.0
    finally:
        db.close()


def test_delete_undo_preserves_price_history(tmp_path: Path):
    db = PerfumeDatabase(str(tmp_path / "undo_ph.db"))
    try:
        p = db.add_perfume(Perfume(name="Undo Price", list_type="owned"))
        assert p.id is not None
        assert db.record_price_snapshot(p.id, 300.0, 100.0, 300.0, recorded_at="2026-01-01T10:00:00") is True
        assert db.record_price_snapshot(p.id, 280.0, 100.0, 280.0, recorded_at="2026-02-01T10:00:00") is True

        snaps = db.snapshot_perfumes_for_undo([p.id])
        assert len(snaps[0].price_history) == 2
        db.delete_perfume(p.id)
        restored = db.restore_deleted_snapshots(snaps)
        assert len(restored) == 1 and restored[0].id is not None
        hist = db.list_price_history(restored[0].id)
        assert len(hist) == 2
    finally:
        db.close()


def test_parse_note_timestamp_extreme_utc_no_oserror():
    # Na Windows przed 1970 r. .astimezone() rzuca OSError — funkcja powinna bezpiecznie zwrócić None
    res = parse_note_timestamp("1969-12-31T00:00:00Z")
    assert res is None or res.year in (1969, 1970)


def test_shopping_cart_does_not_mix_perfumehub_price_with_sample_volume():
    sample = Perfume(
        id=1,
        name="Aventus",
        list_type="wishlist",
        volume="2 ml",
        price="",
    )
    sample.metrics.perfumehub_price_pln = 900.0
    sample.metrics.perfumehub_volume_ml = 100.0
    sample.metrics.perfumehub_price_per_100ml = 900.0
    unpriced = Perfume(id=2, name="Brak ceny", list_type="wishlist", volume="100 ml", price="")
    summary = build_cart_summary([sample, unpriced])
    # Stawka za 100 ml powinna wynosić 900 zł/100ml, a nie (900/2)*100 = 45000 zł/100ml
    assert summary.lines[0].per_100ml == 900.0
    # Średnia avg_per_100ml nie jest zaniżana przez nieocenione 100 ml
    assert summary.avg_per_100ml == 900.0


def test_declutter_excludes_empty_anchor_and_accurate_rating_label():
    empty_top = Perfume(
        id=1,
        name="Empty King",
        tier="S",
        remaining_pct=0,
        accords=[Accord(name="drzewny", percentage=90.0)],
    )
    full_low = Perfume(
        id=2,
        name="Full Low",
        tier="B",
        user_rating=4.0,
        remaining_pct=80,
        accords=[Accord(name="drzewny", percentage=90.0)],
    )
    rep = analyze_collection_declutter([empty_top, full_low])
    assert rep.redundant == []  # pusty flakon nie może wypychać pełnego jako duplikat
    assert len(rep.low_arena) == 1
    assert "Tier D" not in rep.low_arena[0].reason
    assert "4.0" in rep.low_arena[0].reason


def test_layering_contrast_penalizes_unenriched_candidates():
    base = Perfume(id=1, name="Citrus", accords=[Accord(name="cytrusowy", percentage=80.0)])
    unenriched = Perfume(id=2, name="Empty Data", accords=[])
    warm = Perfume(id=3, name="Amber", accords=[Accord(name="bursztynowy", percentage=85.0)])
    sugs = recommend_layering_partners(base, [base, unenriched, warm], mode="contrast", top_k=2)
    assert sugs[0].partner.id == 3
    assert sugs[0].score_pct > sugs[1].score_pct


def test_rate_limiter_wait_is_cancellable_concurrently():
    limiter = _HostRateLimiter(min_interval_sec=5.0)
    assert limiter.wait("https://example.com/a") is True

    cancel = threading.Event()
    result: list[bool] = []

    def _worker():
        result.append(limiter.wait("https://example.com/b", stop_event=cancel))

    t = threading.Thread(target=_worker)
    t0 = time.monotonic()
    t.start()
    time.sleep(0.05)
    cancel.set()
    t.join(timeout=1.0)
    assert not t.is_alive()
    assert result == [False]
    assert time.monotonic() - t0 < 1.0


def test_parfumo_ignores_direct_review_nodes_and_html_comments():
    html = """
    <main>
      <!-- Masculine 99% Modern 99% -->
      <div class="review">Masculine 88% Feminine 12%</div>
      <div class="p_details"><span>Masculine 60%</span><span>Modern 70%</span></div>
    </main>
    """
    parsed = parse_parfumo_html(html, "https://www.parfumo.com/Perfumes/Test/Scent")
    assert parsed.get("parfumo_masculine") == 60
    assert parsed.get("parfumo_modern") == 70


def test_fragrantica_alternate_url_rejects_foreign_domain():
    html = '<link rel="alternate" hreflang="en" href="https://evil.example/perfume/Fake-1.html">'
    data = _extract_alternate_urls(make_soup(html), "https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html")
    assert "fragrantica_en_url" not in data


def test_ranking_markdown_strips_newlines():
    p = Perfume(id=1, name="Line1\nLine2|Pipe", list_type="owned")
    st = PerfumeRatingStats(perfume_id=1, mu=1.0, sigma=1.0, display_score=1500, sessions_count=1, rank_index=1)
    md = format_ranking_report({1: p}, [st], RankingOverview(total_perfumes=1, tested_perfumes=1))
    assert "Line1 Line2\\|Pipe" in md


def test_copy_feedback_helper_and_sotd_reset_dismissed(tmp_path: Path):
    btn = QPushButton("Kopiuj")
    assert copy_text_with_button_feedback(btn, "hello", feedback_text="OK!", reset_text="Kopiuj") is True
    assert btn.text() == "OK!"
    assert QApplication.clipboard().text() == "hello"

    db = PerfumeDatabase(str(tmp_path / "sotd.db"))
    try:
        p = db.add_perfume(Perfume(name="Solo", list_type="owned"))
        assert p.id is not None
        dlg = SotdDialog(db, [p], arena_stats_by_id={})
        dlg._on_dismiss(p.id)
        assert p.id in dlg._dismissed_ids
        dlg._on_reset_dismissed()
        assert not dlg._dismissed_ids
        dlg.close()
    finally:
        db.close()
