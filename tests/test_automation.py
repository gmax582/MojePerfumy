"""Testy automatycznego odzyskiwania linków, wyszukiwania Fragrantica/PerfumeHub oraz mostka Parfumo Auto-Sync."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.database import PerfumeDatabase
from src.enrichment import (
    HttpResult,
    PerfumeEnricher,
    parse_fragrantica_brand_catalog_html,
    parse_perfumehub_search_html,
    query_from_parfumo_url,
    search_fragrantica_candidates,
    search_perfumehub_candidates,
)
from src.models import Perfume
from src.name_cleaner import clean_perfume_line, extract_supported_urls_from_text
from src.parfumo_bridge import (
    ParfumoBridgeServer,
    ParfumoSyncItem,
    build_parfumo_sync_url,
    normalize_parfumo_match_key,
)
from src.ui.main_window import MainWindow
from src.ui.parfumo_sync_dialog import ParfumoAutoSyncDialog


def _get_qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _http_request(url: str, *, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return int(err.code), json.loads(err.read().decode("utf-8"))


def test_extract_supported_urls_from_raw_input_and_clean_perfume_line() -> None:
    stragan_line = (
        "16. [Ard Al Zaafaran Saheb Intense]"
        "(https://www.parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense) **1.80/ml**"
    )
    entry = clean_perfume_line(stragan_line)
    assert entry is not None
    assert entry.clean_name == "Ard Al Zaafaran Saheb Intense"
    assert entry.extracted_price == ""
    assert entry.extracted_volume == ""
    assert entry.extracted_parfumo_url == "https://www.parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense"
    assert entry.extracted_fragrantica_url == ""

    multi_line = (
        "[Dior Sauvage](https://www.fragrantica.pl/perfumy/Dior/Sauvage-(2015)-31861.html) "
        "https://www.fragrantica.com/perfume/Dior/Sauvage-31861.html "
        "https://perfumehub.pl/dior-sauvage-woda-toaletowa-dla-mezczyzn "
        "https://evil.example/perfume/x javascript:alert(1)"
    )
    urls = extract_supported_urls_from_text(multi_line)
    assert urls["fragrantica_url"] == "https://www.fragrantica.pl/perfumy/Dior/Sauvage-(2015)-31861.html"
    assert urls["fragrantica_en_url"] == "https://www.fragrantica.com/perfume/Dior/Sauvage-31861.html"
    assert urls["perfumehub_url"] == "https://perfumehub.pl/dior-sauvage-woda-toaletowa-dla-mezczyzn"
    assert "scento_url" not in urls


def test_perfumehub_search_html_parsing_polish_concentration_and_brand_guard() -> None:
    search_html = """
    <html><body>
      <div class="list-item d-flex">
        <a href="/marki/dior"><h5 class="title">Dior</h5></a>
      </div>
      <div class="list-item d-flex">
        <a href="/dior-sauvage-woda-toaletowa-dla-mezczyzn">
          <img alt="Dior Sauvage woda toaletowa dla mężczyzn" />
        </a>
        <a href="/dior-sauvage-woda-toaletowa-dla-mezczyzn">
          <h5 class="title">Dior Sauvage</h5>
        </a>
      </div>
      <div class="list-item d-flex">
        <a href="/dior-sauvage-woda-perfumowana-dla-mezczyzn">
          <img alt="Dior Sauvage woda perfumowana dla mężczyzn" />
        </a>
        <a href="/dior-sauvage-woda-perfumowana-dla-mezczyzn">
          <h5 class="title">Dior Sauvage</h5>
        </a>
      </div>
      <div class="list-item d-flex">
        <a href="/armaf-club-de-nuit-intense-man-woda-toaletowa-dla-mezczyzn">
          <img alt="Armaf Club de Nuit Intense Man woda toaletowa dla mężczyzn" />
        </a>
        <a href="/armaf-club-de-nuit-intense-man-woda-toaletowa-dla-mezczyzn">
          <h5 class="title">Armaf Club de Nuit Intense Man</h5>
        </a>
      </div>
    </body></html>
    """
    cands_edp = parse_perfumehub_search_html(search_html, "Dior Sauvage EDP")
    assert cands_edp
    assert cands_edp[0].url == "https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn"
    assert cands_edp[0].score > cands_edp[1].score
    assert all("/marki/" not in c.url for c in cands_edp)

    # Samo dopasowanie marki bez nazwy zapachu nie może dawać wysokiego score (>= 0.50)
    cands_brand_only = parse_perfumehub_search_html(search_html, "Armaf Totally Unknown Fragrance")
    assert not cands_brand_only or cands_brand_only[0].score < 0.50


def test_perfumehub_search_candidates_uses_fallback_queries() -> None:
    calls: list[str] = []

    class _FakeHttp:
        def get(self, url: str, params=None, headers=None, max_bytes=None):  # noqa: ARG002
            q = (params or {}).get("q", "")
            calls.append(q)
            if q == "Armaf king":
                html = """
                <div class="list-item d-flex">
                  <a href="/armaf-king-woda-perfumowana-dla-mezczyzn">
                    <img alt="Armaf King woda perfumowana dla mężczyzn" />
                  </a>
                  <a href="/armaf-king-woda-perfumowana-dla-mezczyzn">
                    <h5 class="title">Armaf King</h5>
                  </a>
                </div>
                """
                return HttpResult(ok=True, status_code=200, text=html)
            return HttpResult(ok=True, status_code=200, text="<html><body>Brak wyników</body></html>")

    cands = search_perfumehub_candidates(_FakeHttp(), "Armaf Check Mate King", fallback_queries=("Armaf king",))  # type: ignore[arg-type]
    assert calls == ["Armaf Check Mate King", "Armaf king"]
    assert cands
    assert cands[0].url == "https://perfumehub.pl/armaf-king-woda-perfumowana-dla-mezczyzn"
    assert cands[0].score >= 0.50


def test_fragrantica_brand_catalog_parser_parfumo_hint_and_session_cache() -> None:
    assert query_from_parfumo_url("https://www.parfumo.com/Perfumes/Armaf/king") == "Armaf king"
    assert (
        query_from_parfumo_url("https://www.parfumo.de/Parfums/Ard_Al_Zaafaran/saheb-intense")
        == "Ard Al Zaafaran saheb intense"
    )

    catalog_html = (
        """
    <html><body>
      <a href="/perfumy/Armaf/King-98725.html">King 2024 42</a>
      <a href="/perfumy/Armaf/Club-de-Nuit-Untold-78476.html">Club de Nuit Untold 2022 310</a>
      <a href="/perfumy/Armaf/Club-de-Nuit-Intense-Man-34696.html">Club de Nuit Intense Man 2015 999</a>
      <a href="/marki/Armaf.html">Armaf</a>
    </body></html>
    """
        + (" " * 1200)
    )
    entries = parse_fragrantica_brand_catalog_html(catalog_html)
    assert len(entries) == 3
    assert entries[0] == ("https://www.fragrantica.pl/perfumy/Armaf/King-98725.html", "Armaf King")
    assert entries[1] == (
        "https://www.fragrantica.pl/perfumy/Armaf/Club-de-Nuit-Untold-78476.html",
        "Armaf Club de Nuit Untold",
    )

    requested: list[str] = []

    class _FakeHttp:
        def get(self, url: str, params=None, headers=None, max_bytes=None):  # noqa: ARG002
            requested.append(url)
            if url.endswith("/marki/Armaf.html"):
                return HttpResult(ok=True, status_code=200, text=catalog_html)
            return HttpResult(ok=False, status_code=404, error="HTTP 404")

    http = _FakeHttp()
    # 1. Alias nazwy + wskazówka z Parfumo URL (bez DDG ani Bing!)
    cands_king = search_fragrantica_candidates(
        http,  # type: ignore[arg-type]
        "Armaf Check Mate King",
        parfumo_url="https://www.parfumo.com/Perfumes/Armaf/king",
    )
    assert cands_king
    assert cands_king[0].url == "https://www.fragrantica.pl/perfumy/Armaf/King-98725.html"
    assert cands_king[0].score >= 0.80

    # 2. Drugi zapach tej samej marki z nietypowymi znakami diakrytycznymi -> trafia w cache bez ponownego HTTP!
    cands_untold = search_fragrantica_candidates(http, "Armaf Club De Nuit Uńtōld")  # type: ignore[arg-type]
    assert cands_untold
    assert cands_untold[0].url == "https://www.fragrantica.pl/perfumy/Armaf/Club-de-Nuit-Untold-78476.html"
    assert requested == ["https://www.fragrantica.pl/marki/Armaf.html"]


def test_enricher_full_auto_synergy_perfumehub_only_and_skip_existing(tmp_path: Path) -> None:
    frag_catalog = (
        """
    <html><body>
      <a href="/perfumy/Ard-Al-Zaafaran/Saheb-Intense-103351.html">Saheb Intense 2023</a>
    </body></html>
    """
        + (" " * 1200)
    )
    frag_detail = """
    <html lang="pl"><head><title>Saheb Intense Ard Al Zaafaran — Fragrantica.pl</title></head><body>
      <h1>Saheb Intense Ard Al Zaafaran dla kobiet i mężczyzn</h1>
      <span itemprop="brand"><span itemprop="name">Ard Al Zaafaran</span></span>
      <span itemprop="ratingValue">4.21</span><span itemprop="ratingCount">250</span>
      <div class="accord-bar" style="width: 100%">cytrusowy</div>
      <h4>Nuty głowy</h4><div class="notes-box"><a href="/nuty/Bergamotka">Bergamotka</a></div>
      <div itemprop="description">Świeży zapach cytrusowy na lato i wiosnę.</div>
      """ + (" " * 1500) + """
    </body></html>
    """
    parfumo_detail = (
        """
    <html><body>
      <div class="rating-item" data-type="scent">8.2 95 Ratings 0 10</div>
      <div class="rating-item" data-type="durability">7.0 85 Ratings 0 10</div>
      <div class="rating-item" data-type="sillage">6.9 84 Ratings 0 10</div>
      <div class="rating-item" data-type="bottle">7.3 0 10</div>
      <div class="rating-item" data-type="pricing">9.2 0 10</div>
    </body></html>
    """
        + (" " * 1200)
    )
    ph_search = """
    <div class="list-item d-flex">
      <a href="/ard-al-zaafaran-saheb-intense-woda-perfumowana-dla-mezczyzn">
        <img alt="Ard Al Zaafaran Saheb Intense woda perfumowana dla mężczyzn" />
      </a>
      <a href="/ard-al-zaafaran-saheb-intense-woda-perfumowana-dla-mezczyzn">
        <h5 class="title">Ard Al Zaafaran Saheb Intense</h5>
      </a>
    </div>
    """
    ph_detail = (
        """
    <html><head>
      <script type="application/ld+json">
      {"@type":"Product","name":"Ard Al Zaafaran Saheb Intense woda perfumowana 70 ml",
       "brand":{"@type":"Brand","name":"Ard Al Zaafaran"},"size":"70 ml",
       "offers":{"@type":"AggregateOffer","priceCurrency":"PLN","lowPrice":"67.49","offerCount":9}}
      </script>
    </head><body>
      <a class="variant-tile d-block active" href="/ard-al-zaafaran-saheb-intense-woda-perfumowana-dla-mezczyzn-70-ml">
        <div class="variant-tile-title">70 ml</div>
        <div>od 67.49 zł</div>
      </a>
    </body></html>
    """
        + (" " * 1200)
    )

    requested: list[str] = []

    def fake_get(url: str, **_kwargs):
        requested.append(url)
        if url.endswith("/marki/Ard-Al-Zaafaran.html"):
            return HttpResult(ok=True, status_code=200, text=frag_catalog)
        if "Saheb-Intense-103351.html" in url:
            return HttpResult(ok=True, status_code=200, text=frag_detail)
        if "parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense" in url:
            return HttpResult(ok=True, status_code=200, text=parfumo_detail)
        if "perfumehub.pl/search" in url:
            return HttpResult(ok=True, status_code=200, text=ph_search)
        if "perfumehub.pl/ard-al-zaafaran-saheb-intense" in url:
            return HttpResult(ok=True, status_code=200, text=ph_detail)
        return HttpResult(ok=False, status_code=404, error="HTTP 404")

    enr = PerfumeEnricher(images_dir=tmp_path)
    enr.http.get = fake_get  # type: ignore[method-assign]
    enr.http.get_json = lambda *_a, **_k: None  # type: ignore[method-assign]

    # 1. Pełny automatyczny przebieg: raw_input -> Parfumo URL + Fragrantica /marki/ + Parfumo 5 ocen + PerfumeHub
    p = Perfume(
        name="Ard Al Zaafaran Saheb Intense",
        raw_input="16. [Ard Al Zaafaran Saheb Intense](https://www.parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense) **1.80/ml**",
    )
    out = enr.enrich_perfume(p)
    assert out.success is True
    assert p.parfumo_url == "https://www.parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense"
    assert p.fragrantica_url == "https://www.fragrantica.pl/perfumy/Ard-Al-Zaafaran/Saheb-Intense-103351.html"
    assert p.perfumehub_url == "https://perfumehub.pl/ard-al-zaafaran-saheb-intense-woda-perfumowana-dla-mezczyzn"
    assert p.metrics.fragrantica_rating == pytest.approx(4.21)
    assert p.metrics.parfumo_scent == pytest.approx(8.2)
    assert p.metrics.perfumehub_price_per_100ml == pytest.approx(96.41)

    # 2. skip_existing_sources=True pomija gotowe Fragrantica/Parfumo i pobiera wyłącznie brakujący PerfumeHub
    requested.clear()
    p.perfumehub_url = ""
    p.metrics.perfumehub_price_per_100ml = None
    out2 = enr.enrich_perfume(p, skip_existing_sources=True)
    assert out2.success is True
    assert out2.fetched_sources == ["PerfumeHub"]
    assert all("fragrantica" not in u and "parfumo.com" not in u for u in requested)
    assert p.metrics.perfumehub_price_per_100ml == pytest.approx(96.41)

    # 3. perfumehub_only=True z brakiem dopasowania nie psuje statusu 'done'
    requested.clear()
    p_niche = Perfume(
        name="Obscure Niche Perfume",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Niche/Obscure-1.html",
        enrichment_sources=["Fragrantica.pl"],
        enrichment_status="done",
    )
    enr.http.get = lambda _url, **_k: HttpResult(ok=True, status_code=200, text="<html></html>")  # type: ignore[method-assign]
    out3 = enr.enrich_perfume(p_niche, perfumehub_only=True)
    assert out3.success is False
    assert p_niche.enrichment_status == "done"

    # 4. Synergia: gdy nazwa nie ma marki, ale PerfumeHub zwraca markę w JSON-LD -> ponowna próba katalogu Fragrantica
    enr.http.get = fake_get  # type: ignore[method-assign]
    p_short = Perfume(name="Saheb Intense")
    out4 = enr.enrich_perfume(p_short)
    assert out4.success is True
    assert p_short.brand == "Ard Al Zaafaran"
    assert p_short.fragrantica_url == "https://www.fragrantica.pl/perfumy/Ard-Al-Zaafaran/Saheb-Intense-103351.html"
    enr.close()


def test_parfumo_bridge_http_server_single_queue_skip_and_stop() -> None:
    _get_qapp()
    assert normalize_parfumo_match_key("https://www.parfumo.com/Perfumes/Armaf/club-de-nuit-untold") == (
        "armaf/club-de-nuit-untold"
    )
    assert normalize_parfumo_match_key("https://www.parfumo.net/pl/Perfumes/Armaf/club-de-nuit-untold") == (
        "armaf/club-de-nuit-untold"
    )
    assert normalize_parfumo_match_key("https://www.parfumo.de/Parfums/Armaf/club-de-nuit-untold") == (
        "armaf/club-de-nuit-untold"
    )
    assert normalize_parfumo_match_key("https://evil.example/Perfumes/Armaf/king") == ""

    sync_direct = build_parfumo_sync_url(
        ParfumoSyncItem(10, 1, "Saheb Intense", url="https://www.parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense"),
        "tok123",
    )
    assert sync_direct == (
        "https://www.parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense#mp_sync=1&mp_id=10&mp_token=tok123"
    )
    sync_search = build_parfumo_sync_url(ParfumoSyncItem(11, 1, "Dior Sauvage", url=""), "tok123")
    assert "s_perfumes_x.php?" in sync_search
    assert "#mp_sync=1&mp_id=11&mp_token=tok123" in sync_search

    bridge = ParfumoBridgeServer()
    assert bridge.start(port=0) is True
    received: list[tuple[int, int, dict]] = []
    finished: list[tuple[int, int, bool]] = []
    bridge.parfumoDataReceived.connect(lambda pid, prof, data: received.append((pid, prof, data)))
    bridge.syncFinished.connect(lambda saved, total, stopped: finished.append((saved, total, stopped)))

    try:
        # 1. Ping
        code, body = _http_request(f"{bridge.base_url}/api/ping")
        assert code == 200
        assert body["app"] == "MojePerfumy"
        assert body["sync_active"] is False

        # 2. Odrzucenie nieprawidłowego ładunku bez znacznika
        code, body = _http_request(f"{bridge.base_url}/api/parfumo", method="POST", payload={"parfumo_scent": 8.0})
        assert code == 400

        # 3. Pojedyncze wysłanie bez kolejki
        code, body = _http_request(
            f"{bridge.base_url}/api/parfumo",
            method="POST",
            payload={
                "moje_perfumy_parfumo": 1,
                "parfumo_url": "https://www.parfumo.com/Perfumes/Armaf/king",
                "parfumo_scent": 8.5,
                "parfumo_masculine": 82,
                "parfumo_modern": 74,
            },
        )
        assert code == 200
        assert body["ok"] is True
        assert body["saved_fields"] == 3
        _get_qapp().processEvents()
        assert len(received) == 1
        assert received[0][0] == 0
        assert received[0][2]["parfumo_masculine"] == pytest.approx(82.0)

        # 4. Kolejka Auto-Sync (2 elementy: pierwszy zapisany, drugi pominięty)
        first_url = bridge.start_queue(
            [
                ParfumoSyncItem(101, 2, "Zapach 1", url="https://www.parfumo.com/Perfumes/Armaf/king"),
                ParfumoSyncItem(102, 2, "Zapach 2", url=""),
            ],
            delay_ms=2200,
        )
        tok = bridge.sync_token
        assert f"mp_token={tok}" in first_url

        code, body = _http_request(
            f"{bridge.base_url}/api/parfumo",
            method="POST",
            payload={
                "moje_perfumy_parfumo": 1,
                "mp_id": 101,
                "mp_token": tok,
                "parfumo_url": "https://www.parfumo.com/Perfumes/Armaf/king",
                "parfumo_scent": 8.1,
                "parfumo_masculine": 90,
                "parfumo_modern": 80,
            },
        )
        assert code == 200
        assert body["sync_active"] is True
        assert body["done"] == 1
        assert body["total"] == 2
        assert body["remaining"] == 1
        assert "mp_id=102" in body["next_url"]

        # Zły token dla skip -> 403
        code_bad, _ = _http_request(
            f"{bridge.base_url}/api/parfumo/skip",
            method="POST",
            payload={"mp_id": 102, "mp_token": "wrong"},
        )
        assert code_bad == 403

        # Poprawny token dla skip -> kończy kolejkę
        code_skip, body_skip = _http_request(
            f"{bridge.base_url}/api/parfumo/skip",
            method="POST",
            payload={"mp_id": 102, "mp_token": tok},
        )
        assert code_skip == 200
        assert body_skip["sync_active"] is False
        assert body_skip["remaining"] == 0

        _get_qapp().processEvents()
        assert received[-1][0] == 101
        assert received[-1][1] == 2
        assert finished[-1] == (1, 2, False)

        # 5. Stop kolejki przez HTTP
        bridge.start_queue([ParfumoSyncItem(201, 1, "Zapach 3", url="")])
        tok2 = bridge.sync_token
        code_stop, body_stop = _http_request(
            f"{bridge.base_url}/api/parfumo/stop",
            method="POST",
            payload={"mp_token": tok2},
        )
        assert code_stop == 200
        assert body_stop["sync_active"] is False
        assert bridge.is_sync_active is False
    finally:
        bridge.stop()


def test_mainwindow_raw_link_recovery_bridge_save_and_sync_dialog() -> None:
    app = _get_qapp()
    db = PerfumeDatabase(":memory:")
    win = MainWindow(db=db)
    try:
        # 1. Import z linkiem Markdown w _build_perfume_from_cleaned od razu zapisuje parfumo_url
        cleaned = clean_perfume_line(
            "1. [Armaf Check Mate King](https://www.parfumo.com/Perfumes/Armaf/king) **1.80/ml**"
        )
        assert cleaned is not None
        built = win._build_perfume_from_cleaned(cleaned, "shop")
        assert built.parfumo_url == "https://www.parfumo.com/Perfumes/Armaf/king"

        # 2. Istniejąca pozycja w sklepie bez wyciągniętego parfumo_url -> offline recovery
        shop = db.ensure_default_shop()
        p1 = db.add_perfume(
            Perfume(
                name="Ard Al Zaafaran Saheb Intense",
                raw_input="16. [Ard Al Zaafaran Saheb Intense](https://www.parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense) **1.80/ml**",
                list_type="shop",
                fragrantica_url="https://www.fragrantica.pl/perfumy/Ard-Al-Zaafaran/Saheb-Intense-103351.html",
                enrichment_sources=["Fragrantica.pl"],
                enrichment_status="done",
                user_notes="Moja prywatna notatka",
            ),
            shop_id=shop.id,
        )
        p2 = db.add_perfume(
            Perfume(
                name="Armaf Club De Nuit Untold",
                list_type="shop",
                parfumo_url="https://www.parfumo.com/Perfumes/Armaf/club-de-nuit-untold",
                enrichment_status="pending",
            ),
            shop_id=shop.id,
        )
        win._reload_all()

        recovered = win._extract_raw_links_for("shop", silent_if_none=True)
        assert recovered == 1
        p1_db = db.get_perfume(p1.id)
        assert p1_db is not None
        assert p1_db.parfumo_url == "https://www.parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense"
        assert p1_db.user_notes == "Moja prywatna notatka"

        # _needs_auto_enrichment wykrywa brak PerfumeHub mimo statusu 'done' z Fragrantica!
        assert win._needs_auto_enrichment(p1_db) is True

        # 3. Zapis z mostka po ID (tryb wsadowy) + po znormalizowanym URL .net -> .com (tryb pojedynczy)
        win._on_bridge_parfumo_data(
            int(p1.id),
            int(win._current_profile.id),
            {
                "parfumo_url": "https://www.parfumo.com/Perfumes/Ard_Al_Zaafaran/saheb-intense",
                "parfumo_scent": 8.2,
                "parfumo_scent_votes": 500,
                "parfumo_longevity": 7.0,
                "parfumo_sillage": 6.9,
                "parfumo_bottle": 7.3,
                "parfumo_value": 9.2,
                "parfumo_masculine": 84.0,
                "parfumo_modern": 76.0,
            },
        )
        p1_after = db.get_perfume(p1.id)
        assert p1_after is not None
        assert p1_after.metrics.parfumo_scent == pytest.approx(8.2)
        assert p1_after.metrics.parfumo_masculine == pytest.approx(84.0)
        assert p1_after.metrics.parfumo_modern == pytest.approx(76.0)
        assert "Parfumo" in p1_after.enrichment_sources
        assert p1_after.user_notes == "Moja prywatna notatka"

        # Pojedynczy klik w przeglądarce z domeny .net (bez ID) dopasowuje p2 (.com) po kluczu marka/slug!
        win._on_bridge_parfumo_data(
            0,
            0,
            {
                "parfumo_url": "https://www.parfumo.net/Perfumes/Armaf/club-de-nuit-untold",
                "parfumo_scent": 7.7,
                "parfumo_scent_votes": 300,
                "parfumo_longevity": 8.3,
                "parfumo_masculine": 38.0,
                "parfumo_modern": 85.0,
            },
        )
        p2_after = db.get_perfume(p2.id)
        assert p2_after is not None
        assert p2_after.metrics.parfumo_scent == pytest.approx(7.7)
        assert p2_after.metrics.parfumo_masculine == pytest.approx(38.0)

        # 4. Dialog ParfumoAutoSyncDialog: p1 i p2 mają już pełne metryki, p3 (bez linku) jest do synchronizacji
        p3 = db.add_perfume(Perfume(name="Dior Sauvage", list_type="shop"), shop_id=shop.id)
        win._reload_all()
        dlg = ParfumoAutoSyncDialog(
            win._active_shop_perfumes(),
            scope_label=shop.name,
            bridge_running=True,
            bridge_url="http://127.0.0.1:47621",
            parent=win,
        )
        assert [it.perfume_id for it in dlg.selected_items] == [p3.id]
        dlg._chk_include_search.setChecked(False)
        assert dlg.selected_items == []
        assert dlg._btn_start.isEnabled() is False
        dlg.close()
        app.processEvents()
    finally:
        win.close()
        app.processEvents()
