"""Testy silnika odkrywania perfum (Fragrantica.pl + odlewki PerfumeHub.pl) oraz zakładki DiscoveryTab."""

from __future__ import annotations

import json
import threading
from typing import Any

from PySide6.QtWidgets import QApplication

from src.database import PerfumeDatabase
from src.discovery import (
    DiscoveryCriteria,
    DiscoveryResult,
    build_perfume_from_discovery,
    extract_fragrantica_algolia_creds,
    extract_perfumehub_all_variants,
    filter_matching_bottles,
    filter_matching_decants,
    matches_fragrantica_criteria,
    parse_fragrantica_group_perfumes,
    parse_fragrantica_groups_index,
    parse_perfumehub_decant_candidates,
    resolve_gender_key,
    run_discovery,
)
from src.discovery_cache import DiscoveryCache
from src.enrichment.http_client import HttpResult
from src.enrichment.perfumehub import PerfumeHubVariant
from src.models import Accord, PerfumeNotes
from src.ui.discovery_tab import DiscoveryTab
from src.ui.main_window import MainWindow


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def _make_fragrantica_html(
    brand: str,
    name: str,
    *,
    rating: float = 4.42,
    votes: int = 320,
    header_gender: str = "dla kobiet i mężczyzn",
    gender_vote_key: str = "female_unisex",
    accords: tuple[str, ...] = ("waniliowy", "słodki", "cytrusowy"),
    year: str = "2011",
) -> str:
    vote_divs = "".join(
        f'<div perfume-votes=\'{json.dumps({"gender": gender_vote_key, "winter": 1, "day": 1, "longevity": 4, "sillage": 4})}\'></div>'
        for _ in range(6)
    )
    accord_divs = "".join(
        f'<div class="accord-box"><div class="accord-bar" style="width: 90%; background: rgb(200, 150, 100);">{a}</div></div>'
        for a in accords
    )
    return f"""
    <html><body>
      <h1>{name} {brand} {header_gender}</h1>
      <span itemprop="brand"><span itemprop="name">{brand}</span></span>
      <span itemprop="ratingValue">{rating:.2f}</span>
      <span itemprop="ratingCount">{votes}</span>
      <div itemprop="description">{name} marki {brand} to perfumy wydane w {year} roku. Nutami głowy są bergamotka i lawenda; nutami serca są cynamon i jaśmin; nutami bazy są wanilia i karmel.</div>
      {accord_divs}
      {vote_divs}
    </body></html>
    """


def _make_perfumehub_html(
    product_name: str,
    brand: str,
    *,
    decants: list[tuple[str, str, str]] | None = None,
    bottle_count: int = 12,
) -> str:
    tiles: list[str] = []
    for i in range(bottle_count):
        vol = 30 + i * 10
        price = 150 + i * 20
        tiles.append(
            f'<a class="variant-tile" href="/prod-{vol}-ml">'
            f'<span class="variant-tile-title">{vol} ml</span> od {price:.2f} zł</a>'
        )
    for label, price_str, href in (decants or []):
        tiles.append(
            f'<a class="variant-tile" href="{href}">'
            f'<span class="variant-tile-title">{label}</span> od {price_str} zł</a>'
        )
    jsonld = json.dumps(
        {
            "@type": "Product",
            "name": product_name,
            "brand": {"name": brand},
            "offers": {"lowPrice": "150.00", "offerCount": 5},
        }
    )
    return f"""
    <html><head><script type="application/ld+json">{jsonld}</script></head>
    <body>{''.join(tiles)}</body></html>
    """


class _FakeHttp:
    def __init__(self, responses: dict[str, str], post_responses: dict[str, str] | None = None) -> None:
        self.responses = responses
        self.post_responses = post_responses or {}
        self.calls: list[str] = []

    def get(self, url: str, params: dict[str, Any] | None = None, **_kwargs: Any) -> HttpResult:
        full = url
        if params:
            qs = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
            full = f"{url}?{qs}"
        self.calls.append(full)
        if full in self.responses:
            return HttpResult(ok=True, status_code=200, text=self.responses[full])
        if url in self.responses:
            return HttpResult(ok=True, status_code=200, text=self.responses[url])
        return HttpResult(ok=False, status_code=404, text="")

    def post_json(self, url: str, payload: dict[str, Any], **_kwargs: Any) -> HttpResult:
        self.calls.append(f"POST:{url}:p={payload.get('page')}")
        if url in self.post_responses:
            return HttpResult(ok=True, status_code=200, text=self.post_responses[url])
        return HttpResult(ok=False, status_code=404, text="")


def test_parsers_groups_and_perfumehub_all_variants() -> None:
    idx_html = """
    <a href="/grupy/orientalno-waniliowe.html">orientalno-waniliowe ( 1143 ) →</a>
    <a href="/grupy/kwiatowo-owocowe.html">kwiatowo-owocowe ( 1078 ) →</a>
    """
    groups = parse_fragrantica_groups_index(idx_html)
    assert len(groups) == 2
    assert groups[0][0] == "orientalno-waniliowe"
    assert groups[0][1] == "Orientalno-waniliowe"

    grp_html = """
    <a href="/perfumy/Xerjoff/Lira-11801.html">Lira Xerjoff 2011 450</a>
    <a href="/perfumy/Xerjoff/Lira-11801.html">Xerjoff Lira dup</a>
    <a href="/perfumy/Dior/Sauvage-31861.html">Sauvage Dior 2015 9999</a>
    """
    perfs = parse_fragrantica_group_perfumes(grp_html)
    assert len(perfs) == 2
    assert perfs[0] == ("https://www.fragrantica.pl/perfumy/Xerjoff/Lira-11801.html", "Xerjoff Lira")

    # 13 flakonów + 2 odlewki -> extract_perfumehub_all_variants nie może obciąć odlewek!
    ph_html = _make_perfumehub_html(
        "Xerjoff Lira woda perfumowana dla kobiet 100 ml",
        "Xerjoff",
        bottle_count=13,
        decants=[
            ("1 ml odlewka", "14,90", "/xerjoff-lira-1-ml-odlewka"),
            ("2 ml odlewka", "28,50", "/xerjoff-lira-2-ml-odlewka"),
            ("5 ml odlewka", "64,00", "/xerjoff-lira-5-ml-odlewka"),
        ],
    )
    ph_data, all_vars = extract_perfumehub_all_variants(ph_html, "https://perfumehub.pl/xerjoff-lira")
    assert ph_data.brand == "Xerjoff"
    assert len(all_vars) == 16
    decants = filter_matching_decants(all_vars, DiscoveryCriteria(min_decant_ml=2.0, max_decant_price_pln=50.0))
    assert len(decants) == 1
    assert decants[0].volume_ml == 2.0
    assert decants[0].price_pln == 28.50
    bottles = filter_matching_bottles(all_vars, DiscoveryCriteria(min_bottle_ml=50.0))
    assert all(b.volume_ml >= 50.0 and b.kind == "flakon" for b in bottles)
    assert len(bottles) == 11  # 30 ml i 40 ml odfiltrowane, zostaje 50..150 ml

    # Filtr zakresu ceny za 100 ml (np. 250..350 zł / 100 ml)
    bottles_ranged = filter_matching_bottles(
        all_vars,
        DiscoveryCriteria(min_bottle_ml=50.0, min_price_per_100ml_pln=250.0, max_price_per_100ml_pln=350.0),
    )
    assert bottles_ranged
    assert all(250.0 <= b.per_100ml <= 350.0 for b in bottles_ranged)


def test_parse_perfumehub_decant_candidates_gender_hints() -> None:
    html = """
    <div class="list-item">
      <a href="/xerjoff-lira-woda-perfumowana-dla-kobiet">
        <img alt="xerjoff lira woda perfumowana dla kobiet" />
      </a>
    </div>
    <div class="list-item">
      <a href="/xerjoff-naxos-woda-perfumowana-unisex">
        <img alt="xerjoff naxos woda perfumowana unisex" />
      </a>
    </div>
    """
    cands = parse_perfumehub_decant_candidates(html)
    assert len(cands) == 2
    assert cands[0] == ("https://perfumehub.pl/xerjoff-lira-woda-perfumowana-dla-kobiet", "xerjoff lira", "female")
    assert cands[1] == ("https://perfumehub.pl/xerjoff-naxos-woda-perfumowana-unisex", "xerjoff naxos", "unisex")


def test_resolve_gender_and_matches_fragrantica_criteria() -> None:
    data = {
        "fragrantica_rating": 4.35,
        "fragrantica_votes": 210,
        "gender": "Unisex",
        "vote_stats": {"gender_votes": {"female_unisex": 62.0, "unisex": 30.0, "female": 8.0}},
        "accords": [Accord(name="waniliowy"), Accord(name="karmelowy")],
        "notes": PerfumeNotes(top=["bergamotka"], middle=["róża"], base=["wanilia"]),
    }
    assert resolve_gender_key(data) == ("female_unisex", "Unisex w stronę damską")

    crit = DiscoveryCriteria(
        allowed_genders={"female", "female_unisex"},
        min_rating=4.25,
        min_votes=50,
        accord_keywords=["wanilia"],
    )
    assert matches_fragrantica_criteria(data, crit) == (True, "")

    # Za niska ocena
    assert matches_fragrantica_criteria({**data, "fragrantica_rating": 4.10}, crit) == (False, "rating")
    # Za mało głosów
    assert matches_fragrantica_criteria({**data, "fragrantica_votes": 12}, crit) == (False, "votes")
    # Niezgodna płeć
    assert matches_fragrantica_criteria(
        {**data, "vote_stats": {"gender_votes": {"male": 90.0}}},
        crit,
    ) == (False, "gender")
    # Fallback na nagłówek gdy brak głosów
    assert resolve_gender_key({"gender": "Dla kobiet"}) == ("female", "Damski")


def test_run_discovery_fragrantica_groups_pipeline() -> None:
    grp_html = """
    <a href="/perfumy/Xerjoff/Lira-11801.html">Lira Xerjoff 2011</a>
    <a href="/perfumy/Dior/Sauvage-31861.html">Sauvage Dior 2015</a>
    <a href="/perfumy/Test/LowRated-999.html">LowRated Test</a>
    <a href="/perfumy/Test/NoDecant-888.html">NoDecant Test</a>
    <a href="/perfumy/Test/SmallBottle-777.html">SmallBottle Test</a>
    <a href="/perfumy/Test/NotOnPH-666.html">NotOnPH Test</a>
    """
    ph_search_lira = """
    <div class="list-item">
      <a href="/xerjoff-lira-woda-perfumowana-dla-kobiet"><img alt="Xerjoff Lira woda perfumowana dla kobiet" /></a>
    </div>
    """
    ph_search_sauvage = """
    <div class="list-item">
      <a href="/dior-sauvage-woda-perfumowana-dla-mezczyzn"><img alt="Dior Sauvage woda perfumowana dla mężczyzn" /></a>
    </div>
    """
    ph_search_low = """
    <div class="list-item">
      <a href="/test-lowrated-woda-perfumowana-dla-kobiet"><img alt="Test LowRated woda perfumowana dla kobiet" /></a>
    </div>
    """
    ph_search_nodec = """
    <div class="list-item">
      <a href="/test-nodecant-woda-perfumowana-dla-kobiet"><img alt="Test NoDecant woda perfumowana dla kobiet" /></a>
    </div>
    """
    ph_search_smallbot = """
    <div class="list-item">
      <a href="/test-smallbottle-woda-perfumowana-dla-kobiet"><img alt="Test SmallBottle woda perfumowana dla kobiet" /></a>
    </div>
    """
    fake_http = _FakeHttp(
        {
            "https://www.fragrantica.pl/grupy/orientalno-waniliowe.html": grp_html,
            "https://www.fragrantica.pl/perfumy/Xerjoff/Lira-11801.html": _make_fragrantica_html(
                "Xerjoff", "Lira", rating=4.44, votes=500, gender_vote_key="female_unisex"
            ),
            "https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html": _make_fragrantica_html(
                "Dior", "Sauvage", rating=4.30, votes=5000, gender_vote_key="male"
            ),
            "https://www.fragrantica.pl/perfumy/Test/LowRated-999.html": _make_fragrantica_html(
                "Test", "LowRated", rating=3.80, votes=300, gender_vote_key="female"
            ),
            "https://www.fragrantica.pl/perfumy/Test/NoDecant-888.html": _make_fragrantica_html(
                "Test", "NoDecant", rating=4.50, votes=300, gender_vote_key="female"
            ),
            "https://www.fragrantica.pl/perfumy/Test/SmallBottle-777.html": _make_fragrantica_html(
                "Test", "SmallBottle", rating=4.60, votes=300, gender_vote_key="female"
            ),
            "https://perfumehub.pl/search?q=Xerjoff Lira": ph_search_lira,
            "https://perfumehub.pl/xerjoff-lira-woda-perfumowana-dla-kobiet": _make_perfumehub_html(
                "Xerjoff Lira woda perfumowana dla kobiet",
                "Xerjoff",
                bottle_count=4,  # 30, 40, 50, 60 ml
                decants=[
                    ("1 ml odlewka", "15,00", "/xerjoff-lira-1ml"),
                    ("2 ml odlewka", "29,00", "/xerjoff-lira-2ml"),
                    ("5 ml odlewka", "62,00", "/xerjoff-lira-5ml"),
                ],
            ),
            "https://perfumehub.pl/search?q=Dior Sauvage": ph_search_sauvage,
            "https://perfumehub.pl/dior-sauvage-woda-perfumowana-dla-mezczyzn": _make_perfumehub_html(
                "Dior Sauvage",
                "Dior",
                bottle_count=4,
                decants=[("2 ml odlewka", "19,00", "/dior-sauvage-2ml")],
            ),
            "https://perfumehub.pl/search?q=Test LowRated": ph_search_low,
            "https://perfumehub.pl/test-lowrated-woda-perfumowana-dla-kobiet": _make_perfumehub_html(
                "Test LowRated",
                "Test",
                bottle_count=4,
                decants=[("2 ml odlewka", "19,00", "/test-low-2ml")],
            ),
            "https://perfumehub.pl/search?q=Test NoDecant": ph_search_nodec,
            "https://perfumehub.pl/test-nodecant-woda-perfumowana-dla-kobiet": _make_perfumehub_html(
                "Test NoDecant woda perfumowana dla kobiet",
                "Test",
                bottle_count=4,
                decants=[("1 ml odlewka", "12,00", "/test-nodecant-1ml")],
            ),
            "https://perfumehub.pl/search?q=Test SmallBottle": ph_search_smallbot,
            "https://perfumehub.pl/test-smallbottle-woda-perfumowana-dla-kobiet": _make_perfumehub_html(
                "Test SmallBottle woda perfumowana dla kobiet",
                "Test",
                bottle_count=1,  # tylko 30 ml (< 50 ml!)
                decants=[("2 ml odlewka", "22,00", "/test-small-2ml")],
            ),
        }
    )
    criteria = DiscoveryCriteria(
        source_mode="fragrantica_groups",
        group_slugs=["orientalno-waniliowe"],
        allowed_genders={"female", "female_unisex"},
        min_rating=4.25,
        min_votes=100,
        require_decant=True,
        min_decant_ml=2.0,
        require_bottle=True,
        min_bottle_ml=50.0,
        shuffle_candidates=False,
    )
    matched_live: list[DiscoveryResult] = []
    summary = run_discovery(fake_http, criteria, on_match=matched_live.append)  # type: ignore[arg-type]

    assert not summary.cancelled
    assert len(summary.results) == 1
    assert len(matched_live) == 1
    res = summary.results[0]
    assert res.brand == "Xerjoff"
    assert res.fragrantica_rating == 4.44
    assert res.gender_key == "female_unisex"
    assert len(res.matching_decants) == 2
    assert res.best_decant is not None
    assert res.best_decant.volume_ml == 2.0
    assert res.best_bottle is not None
    assert res.best_bottle.volume_ml >= 50.0
    assert summary.progress.rejected_gender == 1
    assert summary.progress.rejected_rating == 1
    assert summary.progress.rejected_decant == 1
    assert summary.progress.rejected_bottle == 1
    assert summary.progress.rejected_not_on_ph == 1

    # KLUCZOWE: dla perfum bez odlewki >= 2ml, bez flakonu >= 50ml lub nieobecnych na PerfumeHub
    # silnik NIE wchodzi w link Fragrantica.pl (oszczędza requesty i chroni przed limitem!)
    assert "https://www.fragrantica.pl/perfumy/Test/NoDecant-888.html" not in fake_http.calls
    assert "https://www.fragrantica.pl/perfumy/Test/SmallBottle-777.html" not in fake_http.calls
    assert "https://www.fragrantica.pl/perfumy/Test/NotOnPH-666.html" not in fake_http.calls

    # Konwersja wyniku na Perfume zachowuje pełne dane
    perf = build_perfume_from_discovery(res, list_type="wishlist")
    assert perf.list_type == "wishlist"
    assert perf.brand == "Xerjoff"
    assert perf.metrics.fragrantica_rating == 4.44
    assert perf.fragrantica_url == "https://www.fragrantica.pl/perfumy/Xerjoff/Lira-11801.html"
    assert perf.perfumehub_url.startswith("https://perfumehub.pl/")
    assert perf.enrichment_status == "done"


def test_run_discovery_perfumehub_decants_mode_and_cancel() -> None:
    ph_search = """
    <div class="list-item">
      <a href="/xerjoff-lira-woda-perfumowana-dla-kobiet"><img alt="Xerjoff Lira woda perfumowana dla kobiet" /></a>
    </div>
    """
    brand_cat = '<a href="/perfumy/Xerjoff/Lira-11801.html">Lira</a>'
    fake_http = _FakeHttp(
        {
            "https://perfumehub.pl/search?q=odlewka Xerjoff": ph_search,
            "https://perfumehub.pl/xerjoff-lira-woda-perfumowana-dla-kobiet": _make_perfumehub_html(
                "Xerjoff Lira",
                "Xerjoff",
                bottle_count=4,
                decants=[("2 ml odlewka", "27,00", "/xerjoff-lira-2ml")],
            ),
            "https://www.fragrantica.pl/marki/Xerjoff.html": brand_cat + (" " * 1200),
            "https://www.fragrantica.pl/perfumy/Xerjoff/Lira-11801.html": _make_fragrantica_html(
                "Xerjoff", "Lira", rating=4.40, votes=400, gender_vote_key="female"
            ),
        }
    )
    criteria = DiscoveryCriteria(
        source_mode="perfumehub_decants",
        brands=["Xerjoff"],
        allowed_genders={"female", "female_unisex"},
        min_rating=4.25,
        min_votes=50,
        require_decant=True,
        min_decant_ml=2.0,
        require_bottle=True,
        min_bottle_ml=50.0,
        shuffle_candidates=False,
    )
    cache = DiscoveryCache(":memory:")
    try:
        summary = run_discovery(fake_http, criteria, cache=cache)  # type: ignore[arg-type]
        assert len(summary.results) == 1
        assert summary.results[0].brand == "Xerjoff"

        # Natychmiastowe filtrowanie z lokalnego cache — ZERO zapytań HTTP!
        empty_http = _FakeHttp({})
        cache_crit = DiscoveryCriteria(
            source_mode="local_cache",
            allowed_genders={"female"},
            min_rating=4.30,
            min_votes=100,
            require_decant=True,
            min_decant_ml=2.0,
            require_bottle=True,
            min_bottle_ml=50.0,
        )
        cached_summary = run_discovery(empty_http, cache_crit, cache=cache)  # type: ignore[arg-type]
        assert len(cached_summary.results) == 1
        assert cached_summary.results[0].brand == "Xerjoff"
        assert empty_http.calls == []

        # Gdy podniesiemy min_rating powyżej 4.40, lokalny cache odfiltruje wynik bez sieci
        strict_crit = DiscoveryCriteria(
            source_mode="local_cache",
            allowed_genders={"female"},
            min_rating=4.80,
            min_votes=100,
        )
        strict_summary = run_discovery(empty_http, strict_crit, cache=cache)  # type: ignore[arg-type]
        assert strict_summary.results == []
    finally:
        cache.close()

    # Anulowanie przed startem
    ev = threading.Event()
    ev.set()
    cancelled = run_discovery(fake_http, criteria, cancel_event=ev)  # type: ignore[arg-type]
    assert cancelled.cancelled is True
    assert cancelled.results == []


def test_discovery_tab_and_mainwindow_integration(tmp_path) -> None:
    _ensure_qapp()
    tab = DiscoveryTab()
    crit_default = tab.build_criteria()
    assert crit_default.min_price_per_100ml_pln == 60.0
    assert crit_default.max_price_per_100ml_pln == 300.0
    assert crit_default.max_results == 1000
    assert crit_default.max_checked == 10000

    tab._min_price_100ml_spin.setValue(200.0)
    tab._max_price_100ml_spin.setValue(800.0)
    crit = tab.build_criteria()
    assert crit.min_rating == 4.25
    assert crit.min_votes == 100
    assert crit.min_decant_ml == 2.0
    assert crit.require_bottle is True
    assert crit.min_bottle_ml == 50.0
    assert crit.min_price_per_100ml_pln == 200.0
    assert crit.max_price_per_100ml_pln == 800.0
    assert crit.allowed_genders == {"female", "female_unisex"}

    sample = DiscoveryResult(
        brand="Xerjoff",
        official_name="Lira",
        display_name="Xerjoff Lira",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Xerjoff/Lira-11801.html",
        fragrantica_rating=4.44,
        fragrantica_votes=500,
        gender_key="female_unisex",
        gender_label="Unisex w stronę damską",
        accords=["waniliowy", "cytrusowy"],
        perfumehub_url="https://perfumehub.pl/xerjoff-lira-2ml",
        matching_decants=[
            PerfumeHubVariant(
                label="2 ml odlewka",
                volume_ml=2.0,
                price_pln=29.0,
                per_100ml=1450.0,
                kind="odlewka",
                url="https://perfumehub.pl/xerjoff-lira-2ml",
            )
        ],
    )
    tab.append_result(sample)
    tab.append_result(sample)  # deduplikacja w tabeli
    assert tab._table.rowCount() == 1

    # Integracja z MainWindow
    db = PerfumeDatabase(tmp_path / "discovery_ui.db")
    win = MainWindow(db=db)
    try:
        win._switch_page(7)
        assert win._pages.currentWidget() is win._discovery_tab
        win._on_add_discovery_results([sample], "wishlist")
        wish = db.list_perfumes("wishlist")
        assert len(wish) == 1
        assert wish[0].brand == "Xerjoff"
        assert wish[0].metrics.fragrantica_rating == 4.44
        assert wish[0].perfumehub_url == "https://perfumehub.pl/xerjoff-lira-2ml"

        # Sprawdź realny existing_checker oparty o PerfumeMatchIndex (regresja find_match)
        checker = win._discovery_tab._make_existing_checker()
        assert checker is not None
        assert checker("Xerjoff Lira", sample.fragrantica_url) is True
        assert checker("Nishane Ani", "") is False
    finally:
        win.close()


def test_run_discovery_fragrantica_search_algolia_mode() -> None:
    szukaj_html = '<script>window.fragranticaRuntime={"algoliaAppId":"TESTAPP"}; var toAbby = "TESTKEY123";</script>'
    assert extract_fragrantica_algolia_creds(szukaj_html) == ("TESTAPP", "TESTKEY123")

    algolia_resp = json.dumps(
        {
            "nbHits": 2,
            "nbPages": 1,
            "hits": [
                {
                    "dizajner": "Xerjoff",
                    "naslov": "Lira",
                    "godina": 2011,
                    "spol": "female",
                    "rating": 4.44,
                    "votes": 1200,
                    "id": 11801,
                    "slug": "Xerjoff/Lira",
                },
                {
                    "dizajner": "By Kilian",
                    "naslov": "Angels Share",
                    "godina": 2020,
                    "spol": "unisex",
                    "rating": 4.35,
                    "votes": 23000,
                    "id": 62615,
                    "slug": "By-Kilian/Angels-Share",
                },
            ],
        }
    )
    ph_search_lira = '<div class="list-item"><a href="/xerjoff-lira-woda-perfumowana-dla-kobiet"><img alt="Xerjoff Lira woda perfumowana dla kobiet" /></a></div>'
    ph_search_kilian = '<div class="list-item"><a href="/by-kilian-angels-share-woda-perfumowana-unisex"><img alt="By Kilian Angels Share woda perfumowana unisex" /></a></div>'
    fake_http = _FakeHttp(
        responses={
            "https://www.fragrantica.pl/szukaj/": szukaj_html,
            "https://perfumehub.pl/search?q=Xerjoff Lira": ph_search_lira,
            "https://perfumehub.pl/xerjoff-lira-woda-perfumowana-dla-kobiet": _make_perfumehub_html(
                "Xerjoff Lira",
                "Xerjoff",
                bottle_count=4,
                decants=[("2 ml odlewka", "29,00", "/xerjoff-lira-2ml")],
            ),
            "https://perfumehub.pl/search?q=By Kilian Angels Share": ph_search_kilian,
            "https://perfumehub.pl/by-kilian-angels-share-woda-perfumowana-unisex": _make_perfumehub_html(
                "By Kilian Angels Share",
                "By Kilian",
                bottle_count=4,
                decants=[("2 ml odlewka", "35,00", "/kilian-2ml")],
            ),
            # Unisex musi wejść na Fragrantica, żeby sprawdzić czy jest female_unisex
            "https://www.fragrantica.pl/perfumy/By-Kilian/Angels-Share-62615.html": _make_fragrantica_html(
                "By Kilian", "Angels Share", rating=4.35, votes=23000, gender_vote_key="female_unisex"
            ),
        },
        post_responses={
            "https://testapp-dsn.algolia.net/1/indexes/fragrantica_perfumes/query": algolia_resp,
        },
    )
    crit = DiscoveryCriteria(
        source_mode="fragrantica_search",
        allowed_genders={"female", "female_unisex"},
        min_rating=4.25,
        min_votes=100,
        require_decant=True,
        min_decant_ml=2.0,
        require_bottle=True,
        min_bottle_ml=50.0,
    )
    summary = run_discovery(fake_http, crit)  # type: ignore[arg-type]
    assert len(summary.results) == 2
    # Dla spol=="female" (Xerjoff Lira) nie było potrzeby wchodzić w stronę Fragrantica.pl!
    assert "https://www.fragrantica.pl/perfumy/Xerjoff/Lira-11801.html" not in fake_http.calls
    # Dla spol=="unisex" (Angels Share) weszło na Fragrantica.pl, żeby zweryfikować female_unisex!
    assert "https://www.fragrantica.pl/perfumy/By-Kilian/Angels-Share-62615.html" in fake_http.calls


def test_discovery_cache_persistence_restart_and_stub_upgrade(tmp_path) -> None:
    cache_file = tmp_path / "discovery_cache.db"
    url = "https://www.fragrantica.pl/perfumy/Xerjoff/Lira-11801.html"

    # Sesja 1: zapis stuba (is_full=False), potem pełnego HTML (is_full=True), potem ponowny stub nie może go nadpisać!
    c1 = DiscoveryCache(cache_file)
    try:
        c1.put_fragrantica(url, {"brand": "Xerjoff", "official_name": "Lira", "fragrantica_rating": 4.44}, norm_name="xerjoff lira", is_full=False)
        assert c1.get_fragrantica(url, require_full=False) is not None
        assert c1.get_fragrantica(url, require_full=True) is None

        c1.put_fragrantica(
            url,
            {
                "brand": "Xerjoff",
                "official_name": "Lira",
                "fragrantica_rating": 4.44,
                "accords": [Accord(name="waniliowy")],
                "vote_stats": {"gender_votes": {"female_unisex": 70.0}},
            },
            norm_name="xerjoff lira",
            is_full=True,
        )
        # Ponowny zapis stuba (is_full=False) NIE może skasować akordów ani vote_stats!
        c1.put_fragrantica(url, {"brand": "Xerjoff", "official_name": "Lira", "fragrantica_rating": 4.44}, norm_name="xerjoff lira", is_full=False)
        full_after = c1.get_fragrantica(url, require_full=True)
        assert full_after is not None
        assert [a.name for a in full_after.get("accords", [])] == ["waniliowy"]
    finally:
        c1.close()

    # Sesja 2 (po restarcie aplikacji): dane muszą nadal być na dysku i dostępne z require_full=True
    c2 = DiscoveryCache(cache_file)
    try:
        reloaded = c2.get_fragrantica(url, require_full=True)
        assert reloaded is not None
        assert reloaded.get("brand") == "Xerjoff"
        assert [a.name for a in reloaded.get("accords", [])] == ["waniliowy"]
        assert c2.stats() == (1, 0)
    finally:
        c2.close()
