"""Testy scoringu, bezpieczeństwa URL, Circuit Breakera, parserów HTML oraz regresji GUI."""

import os

from src.backup_merge import merge_worker_result, plan_backup_import
from src.collection_filter import filter_perfumes
from src.enrichment import (
    HostCircuitBreaker,
    HttpClient,
    PerfumeEnricher,
    _score_candidate,
    classify_supported_url,
    css_color_to_hex,
    gender_label_from_votes,
    is_safe_http_url,
    normalize_http_url,
    parse_fragrantica_html,
    parse_parfumo_html,
    parse_parfumo_text,
)
from src.enrichment.http_client import HttpResult, _is_valid_image_bytes
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes


def test_url_safety_and_classification():
    assert is_safe_http_url("https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html") is True
    assert is_safe_http_url("file:///C:/Windows/System32/calc.exe") is False
    assert is_safe_http_url("javascript:alert(1)") is False
    assert is_safe_http_url(r"\\attacker\share\evil.exe") is False
    # SSRF: prywatne / lokalne adresy muszą być zablokowane!
    assert is_safe_http_url("http://127.0.0.1/admin") is False
    assert is_safe_http_url("http://localhost:8080/test") is False
    assert is_safe_http_url("http://169.254.169.254/latest/meta-data/") is False
    assert is_safe_http_url("http://[::1]/secret") is False
    assert is_safe_http_url("http://192.168.1.10/img.jpg") is False

    # Walidacja magic bytes obrazów
    assert _is_valid_image_bytes(b"\xff\xd8\xff\xe0" + b"0" * 600) is True
    assert _is_valid_image_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 600) is True
    assert _is_valid_image_bytes(b"<html><body>Error 403</body></html>" * 20) is False

    # Normalizacja bez schematu
    src, norm = classify_supported_url("www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html")
    assert src == "fragrantica"
    assert norm == "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html"

    # SSRF / substring spoofing musi być odrzucony!
    src_spoof, _ = classify_supported_url("http://127.0.0.1/fragrantica.pl/perfumy/Asad-1.html")
    assert src_spoof is None
    src_spoof2, _ = classify_supported_url("https://evilfragrantica.pl/perfumy/Asad-1.html")
    assert src_spoof2 is None
    assert normalize_http_url(r"C:\Windows\calc.exe") == ""


def test_candidate_scoring_prefers_exact_over_flankers_and_rejects_wrong_name():
    sc_exact = _score_candidate(
        "Lattafa Asad",
        "Asad Lattafa Perfumes zapach - to perfumy dla mężczyzn 2021",
        "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html",
    )
    sc_bourbon = _score_candidate(
        "Lattafa Asad",
        "Asad Bourbon Lattafa Perfumes dla mężczyzn",
        "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-Bourbon-101124.html",
    )
    sc_zanzibar = _score_candidate(
        "Lattafa Asad",
        "Asad Zanzibar Lattafa Perfumes dla mężczyzn",
        "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-Zanzibar-90713.html",
    )
    assert sc_exact > sc_bourbon
    assert sc_exact > sc_zanzibar

    # Ochrona przed trafieniem samej marki (Lattafa Nebras != Lattafa Dynasty)
    sc_dynasty = _score_candidate(
        "Lattafa Nebras",
        "Dynasty Lattafa Perfumes dla kobiet i mężczyzn",
        "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Dynasty-112859.html",
    )
    assert sc_dynasty == 0.0

    sc_b_for_b = _score_candidate(
        "Lattafa Asad Bourbon",
        "Asad Bourbon Lattafa Perfumes dla mężczyzn",
        "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-Bourbon-101124.html",
    )
    sc_e_for_b = _score_candidate(
        "Lattafa Asad Bourbon",
        "Asad Lattafa Perfumes zapach",
        "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html",
    )
    assert sc_b_for_b > sc_e_for_b


def test_circuit_breaker_and_manual_parfumo_preserves_fragrantica(monkeypatch, tmp_path):
    breaker = HostCircuitBreaker(cooldown_sec=60.0)
    assert breaker.is_open("https://www.parfumo.com/Perfumes/Lattafa/asad") == (False, "")
    breaker.trip("https://www.parfumo.com/Perfumes/Lattafa/asad", "Cloudflare HTTP 403")
    is_open, reason = breaker.is_open("https://www.parfumo.com/s_perfumes_x.php")
    assert is_open is True
    assert "403" in reason
    # Normalizacja hostów: warianty bez www i .de też są objęte blokadą!
    assert breaker.is_open("https://parfumo.com/Perfumes/Lattafa/asad")[0] is True
    assert breaker.is_open("https://www.parfumo.de/Parfums/Lattafa/asad")[0] is True

    # Redirect SSRF check w HttpClient
    client = HttpClient(min_interval_sec=0.0)
    try:
        res_priv = client.get("http://127.0.0.1/test")
        assert res_priv.ok is False
    finally:
        client.close()

    # Regresja 1.4: podanie ręcznego linku Parfumo NIE może uruchamiać ponownego szukania Fragrantica!
    enricher = PerfumeEnricher(images_dir=tmp_path / "img")
    called_urls: list[str] = []

    def fake_get(url, **_kwargs):
        called_urls.append(url)
        return HttpResult(ok=False, status_code=403, blocked_reason="Cloudflare HTTP 403")

    monkeypatch.setattr(enricher.http, "get", fake_get)
    p = Perfume(
        name="Lattafa Asad",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html",
        enrichment_sources=["Fragrantica.pl"],
    )
    enricher.enrich_perfume(p, manual_url="www.parfumo.com/Perfumes/Lattafa/asad-1")
    assert p.parfumo_url == "https://www.parfumo.com/Perfumes/Lattafa/asad-1"
    assert p.fragrantica_url == "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html"
    assert all("duckduckgo" not in u and "bing" not in u and "fragrantica" not in u for u in called_urls)

    # Zmiana ręcznego linku Fragrantica na inny zapach NIE czyści starych danych po błędzie HTTP (B-06)
    p2 = Perfume(
        name="Lattafa Nebras",
        brand="Old Brand",
        perfumer="Old Perfumer",
        accords=[Accord("stary", 90.0)],
        fragrantica_url="https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Dynasty-112859.html",
    )
    enricher.enrich_perfume(p2, manual_url="https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Nebras-78560.html")
    assert p2.perfumer == "Old Perfumer"
    assert p2.accords == [Accord("stary", 90.0)]
    assert p2.fragrantica_url == "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Dynasty-112859.html"


def test_parse_parfumo_html_votes_and_audience_style():
    sample_html = """
    <html><body>
      <main>
        <h1>Asad <span>Eau de Parfum</span></h1>
        <div class="rating-item" data-type="scent">Scent 7.6 2,462 Ratings 0 10</div>
        <div class="rating-item" data-type="durability">Longevity 7.9 2,346 Ratings 0 10</div>
        <div class="rating-item" data-type="sillage">Sillage 7.7 2,338 Ratings 0 10</div>
        <div class="rating-item" data-type="bottle">Bottle 6.6 2,336 Ratings 0 10</div>
        <div class="rating-item" data-type="pricing">Value for money 8.9 2,299 Ratings 0 10</div>
        <div>Audience &amp; Style Masculine 92% Feminine 8% Modern 70% Classic 30%</div>
      </main>
    </body></html>
    """
    parsed = parse_parfumo_html(sample_html, "https://www.parfumo.com/Perfumes/Lattafa/asad")
    assert parsed["parfumo_scent"] == 7.6
    assert parsed["parfumo_scent_votes"] == 2462
    assert parsed["parfumo_longevity"] == 7.9
    assert parsed["parfumo_longevity_votes"] == 2346
    assert parsed["parfumo_sillage"] == 7.7
    assert parsed["parfumo_bottle"] == 6.6
    assert parsed["parfumo_value"] == 8.9
    assert parsed["parfumo_masculine"] == 92.0
    assert parsed["parfumo_modern"] == 70.0
    assert parsed["concentration"] == "Eau de Parfum"


def test_parse_parfumo_text_en_de_edge_cases():
    # 1. Standardowy Ctrl+A -> Ctrl+C z parfumo.com (wieloliniowy, z głosami i skalą 0 10)
    en_copied = """
    Asad by Lattafa
    Ratings
    Scent
    7.6
    2,462 Ratings
    0
    10
    Longevity
    7.9
    2,346 Ratings
    0
    10
    Sillage
    7.7
    2,338 Ratings
    0
    10
    Bottle
    6.6
    2,336 Ratings
    0
    10
    Value for money
    8.9
    2,299 Ratings
    0
    10
    Audience & Style
    Masculine
    92%
    Feminine
    8%
    Modern
    70%
    Classic
    30%
    Reviews: Longevity is 5 hours, Scent is great 9/10.
    """
    parsed = parse_parfumo_text(en_copied)
    assert parsed["parfumo_scent"] == 7.6
    assert parsed["parfumo_scent_votes"] == 2462
    assert parsed["parfumo_longevity"] == 7.9
    assert parsed["parfumo_longevity_votes"] == 2346
    assert parsed["parfumo_sillage"] == 7.7
    assert parsed["parfumo_sillage_votes"] == 2338
    assert parsed["parfumo_bottle"] == 6.6
    assert parsed["parfumo_value"] == 8.9
    assert parsed["parfumo_masculine"] == 92.0
    assert parsed["parfumo_modern"] == 70.0

    # 2. Wersja niemiecka (parfumo.de) z przecinkami dziesiętnymi i kropkami w tysiącach
    de_copied = """
    Duft 8,4 (1.520 Bewertungen)
    Haltbarkeit 8,1 (1.410 Bewertungen)
    Sillage 7,8 (1.390 Bewertungen)
    Flakon 7,2
    Preis-Leistung 8,5
    85% Maskulin  15% Feminin
    60% Modern  40% Klassisch
    """
    parsed_de = parse_parfumo_text(de_copied)
    assert parsed_de["parfumo_scent"] == 8.4
    assert parsed_de["parfumo_scent_votes"] == 1520
    assert parsed_de["parfumo_longevity"] == 8.1
    assert parsed_de["parfumo_longevity_votes"] == 1410
    assert parsed_de["parfumo_sillage"] == 7.8
    assert parsed_de["parfumo_bottle"] == 7.2
    assert parsed_de["parfumo_value"] == 8.5
    assert parsed_de["parfumo_masculine"] == 85.0
    assert parsed_de["parfumo_modern"] == 60.0

    # 3. Uzupełnienie z Feminine / Classic (100% Feminine -> 0% Masculine) + ochrona przed skalą "0 10"
    edge_copied = """
    Bottle
    0
    10
    Feminine 100%
    Classic 75%
    """
    parsed_edge = parse_parfumo_text(edge_copied)
    assert "parfumo_bottle" not in parsed_edge
    assert parsed_edge["parfumo_masculine"] == 0.0
    assert parsed_edge["parfumo_modern"] == 25.0

    # 4. Losowy tekst ze schowka nie daje fałszywych trafień
    assert parse_parfumo_text("https://google.com\nZakupy: mleko 2, chleb 1") == {}
    assert parse_parfumo_text("") == {}

    # 4b. Poprzedzająca etykieta z innego wykresu (np. "Daily 38%", "Unisex 38%", "Evening 38%") nie może kraść % z Masculine 82%
    for prefix in ("Unisex", "Daily", "Evening", "Leisure", "Synthetic", "Autumn", "Adults"):
        sample = f"{prefix} 38% Masculine 82% Feminine 18%"
        parsed_mix = parse_parfumo_text(sample)
        assert parsed_mix["parfumo_masculine"] == 82.0, f"Failed for prefix={prefix}: {parsed_mix}"

    # Format Parfumo (SVG) z zdublowanymi wartościami: "Fall 38% 38% Masculine 82% 82% Feminine 18% 18%" (rifaaqat-adorn)
    real_svg = (
        "Winter 34% | 34% | Fall 38% | 38% | Masculine 82% | 82% | Feminine 18% | 18% | "
        "Modern 37% | 37% | Classic 63% | 63%"
    ).replace(" | ", " ")
    parsed_real = parse_parfumo_text(real_svg)
    assert parsed_real["parfumo_masculine"] == 82.0
    assert parsed_real["parfumo_modern"] == 37.0

    # Format niemiecki po etykiecie sekcji nadal poprawnie daje 85%
    assert parse_parfumo_text("Audience 85% Maskulin 15% Feminin")["parfumo_masculine"] == 85.0

    # 5. Ładunek JSON ze skryptu Tampermonkey (z walidacją URL i zakresów)
    tm_json = (
        '{"moje_perfumy_parfumo": 1, "parfumo_url": "https://www.parfumo.com/Perfumes/Lattafa/asad", '
        '"parfumo_scent": 7.6, "parfumo_scent_votes": 2462, "parfumo_longevity": 7.9, '
        '"parfumo_masculine": 92, "parfumo_modern": 70}'
    )
    parsed_tm = parse_parfumo_text(tm_json)
    assert parsed_tm["parfumo_url"] == "https://www.parfumo.com/Perfumes/Lattafa/asad"
    assert parsed_tm["parfumo_scent"] == 7.6
    assert parsed_tm["parfumo_scent_votes"] == 2462
    assert parsed_tm["parfumo_masculine"] == 92.0
    assert parsed_tm["parfumo_modern"] == 70.0

    # Odrzucenie fałszywego/lokalnego URL w JSON
    tm_bad_url = '{"moje_perfumy_parfumo": 1, "parfumo_url": "http://127.0.0.1/evil", "parfumo_scent": 8.0}'
    parsed_bad = parse_parfumo_text(tm_bad_url)
    assert "parfumo_url" not in parsed_bad
    assert parsed_bad["parfumo_scent"] == 8.0

    # 6. Rozdzielone ułamki (np. 7\n.8) i preferowanie głównej oceny z głosami nad pojedynczą liczbą z recenzji
    split_and_review = """
    User review: Scent 7
    Scent
    7
    .8
    177 Ratings
    0
    10
    Longevity
    8.2
    153 Ratings
    Sillage
    8.1
    148 Ratings
    Bottle
    7.8
    151 Ratings
    Value for money
    8.4
    """
    parsed_sr = parse_parfumo_text(split_and_review)
    assert parsed_sr["parfumo_scent"] == 7.8
    assert parsed_sr["parfumo_scent_votes"] == 177
    assert parsed_sr["parfumo_longevity"] == 8.2
    assert parsed_sr["parfumo_sillage"] == 8.1
    assert parsed_sr["parfumo_bottle"] == 7.8
    assert parsed_sr["parfumo_value"] == 8.4


def test_detail_panel_smart_paste_parfumo():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.detail_panel import PerfumeDetailPanel  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    panel = PerfumeDetailPanel()
    emitted: list[Perfume] = []
    panel.userFieldsChanged.connect(emitted.append)

    p = Perfume(id=1, name="Lattafa Asad")
    panel.set_perfume(p)

    ok_bad, msg_bad = panel.paste_parfumo_from_clipboard("Zwykły tekst bez ocen")
    assert ok_bad is False
    assert "Nie rozpoznano" in msg_bad
    assert len(emitted) == 0

    ok, msg = panel.paste_parfumo_from_clipboard(
        "Scent 7.6 2,462 Ratings\nLongevity 7.9 2,346 Ratings\nSillage 7.7 2,338 Ratings\n"
        "Bottle 6.6\nValue for money 8.9\nMasculine 92%\nModern 70%"
    )
    assert ok is True
    assert "Wklejono z Parfumo (7)" in msg
    assert len(emitted) == 1
    assert p.metrics.parfumo_scent == 7.6
    assert p.metrics.parfumo_scent_votes == 2462
    assert p.metrics.parfumo_longevity == 7.9
    assert p.metrics.parfumo_sillage == 7.7
    assert p.metrics.parfumo_bottle == 6.6
    assert p.metrics.parfumo_value == 8.9
    assert p.metrics.parfumo_masculine == 92.0
    assert p.metrics.parfumo_modern == 70.0

    # Wklejenie JSON z Tampermonkey zapisuje też link parfumo_url
    ok_tm, msg_tm = panel.paste_parfumo_from_clipboard(
        '{"moje_perfumy_parfumo": 1, "parfumo_url": "https://www.parfumo.com/Perfumes/Lattafa/asad", '
        '"parfumo_masculine": 88, "parfumo_modern": 65}'
    )
    assert ok_tm is True
    assert "Link URL" in msg_tm
    assert p.parfumo_url == "https://www.parfumo.com/Perfumes/Lattafa/asad"
    assert p.metrics.parfumo_masculine == 88.0
    panel.close()
    app.processEvents()


def test_parse_fragrantica_html_and_gender_votes():
    votes_divs = "".join(
        [
            """<div perfume-votes='{"winter":1,"autumn":1,"spring":0,"summer":0,"day":0,"night":1,"longevity":4,"sillage":4,"gender":"male_unisex"}'></div>"""
            for _ in range(4)
        ]
        + ["""<div perfume-votes='{"winter":1,"gender":"unisex","longevity":4,"sillage":4}'></div>"""]
    )
    sample_html = f"""
    <html lang="pl">
    <head>
      <title>Asad Lattafa Perfumes zapach</title>
      <link rel="alternate" hreflang="en" href="//www.fragrantica.com/perfume/Lattafa-Perfumes/Asad-72821.html"/>
    </head>
    <body>
      <h1>Asad Lattafa Perfumes dla mężczyzn</h1>
      <img itemprop="image" src="//fimgs.net/mdimg/perfume-thumbs/375x500.72821.jpg"/>
      <span itemprop="ratingValue">4.01</span>
      <span itemprop="ratingCount">15,075</span>
      <div itemprop="description">Asad marki Lattafa Perfumes to bursztynowe perfumy dla mężczyzn. Perfumy zostały wydane w 2021 roku.</div>
      <div>
        <h6>główne akordy</h6>
        <div style="color: rgb(255, 255, 255); background: rgb(188, 77, 16); width: 100%;">ambrowy</div>
        <div style="color: #000000; background: #FFFEC0; width: .%;">waniliowy</div>
      </div>
      <div id="pyramid">
        <pyramid-level-new notes="top"><a href="/nuty/Pieprz.html">Czarny pieprz</a></pyramid-level-new>
        <pyramid-level-new notes="middle"><a href="/nuty/Kawa.html">Kawa</a></pyramid-level-new>
        <pyramid-level-new notes="base"><a href="/nuty/Wanilia.html">Wanilia</a></pyramid-level-new>
      </div>
      {votes_divs}
      <div perfume-votes='{{"longevity":true,"sillage":false}}'></div>
    </body>
    </html>
    """
    parsed = parse_fragrantica_html(sample_html, "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html")
    assert parsed["fragrantica_en_url"] == "https://www.fragrantica.com/perfume/Lattafa-Perfumes/Asad-72821.html"
    assert parsed["image_url"] == "https://fimgs.net/mdimg/perfume-thumbs/375x500.72821.jpg"
    assert parsed["release_year"] == "2021"
    assert parsed["fragrantica_rating"] == 4.01
    assert parsed["fragrantica_votes"] == 15075
    assert [a.name for a in parsed["accords"]] == ["ambrowy", "waniliowy"]
    assert parsed["accords"][0].color == "#bc4d10"
    assert parsed["accords"][0].text_color == "#ffffff"
    assert parsed["accords"][1].percentage == 50.0  # odporność na uszkodzone width: .%
    assert css_color_to_hex("rgb(188, 77, 16)") == "#bc4d10"
    assert parsed["notes"].top == ["Czarny pieprz"]
    assert parsed["notes"].middle == ["Kawa"]
    assert parsed["notes"].base == ["Wanilia"]
    assert parsed["vote_stats"]["longevity_score_5"] == 4.0  # bool longevity:true nie zaniża średniej!
    assert gender_label_from_votes(parsed["vote_stats"]["gender_votes"]) == "Unisex w stronę męską"


def test_collection_filter_multiword_diacritics_and_backup_merge():
    p1 = Perfume(
        id=1,
        name="Lattafa Asad",
        brand="Lattafa Perfumes",
        gender="Dla mężczyzn",
        accords=[Accord("różany", 80.0)],
        notes=PerfumeNotes(base=["Wanilia"]),
        user_tags=["Zima"],
        volume="",
        metrics=PerformanceMetrics(parfumo_longevity=8.5, parfumo_masculine=0.0),
        created_at="2025-01-01T00:00:00+00:00",
    )
    p2 = Perfume(id=2, name="Dior Sauvage", brand="Dior", gender="Dla mężczyzn")

    # Szukanie wielowyrazowe i bez polskich znaków
    assert [p.id for p in filter_perfumes([p1, p2], query="lattafa wanilia roza zima")] == [1]
    assert [p.id for p in filter_perfumes([p1, p2], query="dior wanilia")] == []

    # Merge po workerze: nie nadpisuje wyczyszczonego volume="" ani zmienionego ręcznie Parfumo (8.5)!
    old_worker = Perfume(
        id=1,
        name="Stara",
        volume="100ml",
        brand="Lattafa Perfumes",
        metrics=PerformanceMetrics(parfumo_longevity=7.0, fragrantica_rating=4.05),
    )
    merged = merge_worker_result(old_worker, p1, fetched_sources={"Fragrantica.pl"})
    assert merged.volume == ""
    assert merged.metrics.parfumo_longevity == 8.5
    assert merged.metrics.parfumo_masculine == 0.0
    assert merged.metrics.fragrantica_rating == 4.05

    # Plan importu backupu: nadpisanie dopasowuje po ID i zachowuje created_at, a duplikat wewnątrz JSON jest pomijany
    inc = [
        Perfume(name="Asad Lattafa Perfumes", user_notes="Nowa notatka", rank_position=0),
        Perfume(name="Nowy Zapach", rank_position=1),
        Perfume(name="Nowy Zapach", rank_position=2),
    ]
    plan = plan_backup_import(inc, [p1], [], strategy="overwrite")
    assert len(plan.to_update) == 1
    assert plan.to_update[0].id == 1
    assert plan.to_update[0].created_at == "2025-01-01T00:00:00+00:00"
    assert len(plan.to_add) == 1  # drugi identyczny "Nowy Zapach" z JSON nie jest duplikowany!


def test_gui_mainwindow_regressions(monkeypatch, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.database import PerfumeDatabase  # noqa: PLC0415
    from src.enrichment.service import EnrichmentOutcome, PerfumeEnricher  # noqa: PLC0415
    from src.ui.main_window import MainWindow  # noqa: PLC0415

    # Mockuj zapytania sieciowe workera, aby test GUI nigdy nie wykonywał realnego ruchu HTTP
    def _stub_enrich(_self, perfume, **_kwargs):
        return EnrichmentOutcome(perfume=perfume, success=False, summary="stub")

    monkeypatch.setattr(PerfumeEnricher, "enrich_perfume", _stub_enrich)

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "gui_test.db")
    p1 = db.add_perfume(
        Perfume(
            name="Lattafa Asad",
            user_notes="Super na zimę",
            user_rating=9.0,
            tier="S",
            gender="Męski",
            metrics=PerformanceMetrics(seasons={"winter": 95.0, "summer": 20.0}),
        )
    )
    db.add_perfume(Perfume(name="Dior Sauvage", user_rating=8.0, tier="A", gender="Unisex"))

    win = MainWindow(db=db)
    try:
        for i in range(5):
            win._switch_page(i)
            app.processEvents()

        # 1. Przesuwanie klocków rankingu (w tym move_selected_to)
        win._switch_page(0)
        win._collection_list.setCurrentRow(1)
        assert win._collection_list.move_selected_to(0) is True
        reordered = db.list_perfumes("owned")
        assert [p.name for p in reordered] == ["Dior Sauvage", "Lattafa Asad"]

        # 2. Obsługa 0% dla Masculine + flush przy zamykaniu
        win._collection_list.select_by_id(p1.id)
        app.processEvents()
        sp_masc, _mn = win._detail_panel._pf_spins["parfumo_masculine"]
        sp_masc.setValue(0.0)
        win._detail_panel._notes_edit.setPlainText("Notatka tuż przed zamknięciem")
        win._detail_panel.flush_pending_edits()
        saved_p1 = db.get_perfume(p1.id)
        assert saved_p1 is not None
        assert saved_p1.metrics.parfumo_masculine == 0.0
        assert saved_p1.user_notes == "Notatka tuż przed zamknięciem"

        # 3. Race-free merge + zachowanie kursora w notatkach podczas odświeżania w tle!
        cursor = win._detail_panel._notes_edit.textCursor()
        cursor.setPosition(10)
        win._detail_panel._notes_edit.setTextCursor(cursor)

        worker_copy = Perfume(
            id=p1.id,
            name="Stara Nazwa",
            brand="Lattafa Perfumes",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html",
            accords=[Accord("ambrowy", 95.0, "rgb(188, 77, 16)", "#ffffff")],
            metrics=PerformanceMetrics(seasons={"winter": 95.0, "summer": 20.0}, parfumo_masculine=55.0),
            enrichment_status="done",
            enrichment_sources=["Fragrantica.pl"],
        )
        win._on_worker_finished(worker_copy, True, "OK", {"fetched_sources": {"Fragrantica.pl"}})
        merged = db.get_perfume(p1.id)
        assert merged is not None
        assert merged.name == "Lattafa Asad"
        assert merged.metrics.parfumo_masculine == 0.0  # ręczne 0% nie zostało nadpisane przez stare 55.0!
        assert merged.brand == "Lattafa Perfumes"
        assert win._detail_panel._notes_edit.textCursor().position() == 10  # kursor nie uciekł!

        # 4. Zaawansowany filtr pory roku (Zima) + szukanie wielowyrazowe bez polskich znaków
        win._season_filter.setCurrentIndex(1)  # Zima
        app.processEvents()
        assert win._collection_list.count() == 1
        win._clear_all_filters()
        app.processEvents()
        assert win._collection_list.count() == 2

        win._search_edit.setText("lattafa zamknieciem")
        win._apply_collection_filter()
        assert win._collection_list.count() == 1
        win._clear_all_filters()

        # 5. Undo auto-sortowania rankingu
        orig_ids = [p.id for p in db.list_perfumes("owned")]
        win._pre_sort_owned_order = orig_ids
        db.reorder_perfumes(list(reversed(orig_ids)), list_type="owned")
        win._reload_all()
        assert [p.id for p in db.list_perfumes("owned")] == list(reversed(orig_ids))
        win._undo_auto_sort()
        assert [p.id for p in db.list_perfumes("owned")] == orig_ids

        # 6. Deduplikator sklepowy w GUI: edycja nazwy w tabeli + wielokrotne przywracanie
        win._switch_page(2)
        win._wishlist_tab._store_input.setPlainText(
            "1. Lattafa Asad (1ml)\n2. Dior Sauvage (2ml)\n3. Lattafa Asad Bourbon (2ml)"
        )
        win._wishlist_tab.run_deduplication()
        assert [e.clean_name for e in win._wishlist_tab._report.kept] == ["Lattafa Asad Bourbon"]
        assert len(win._wishlist_tab._report.removed) == 2
        # Edycja nazwy w kolumnie 0 musi przetrwać przywrócenie duplikatów!
        win._wishlist_tab._kept_table.item(0, 0).setText("Lattafa Asad Bourbon Edited")
        win._wishlist_tab._removed_table.selectAll()
        win._wishlist_tab._restore_selected_removed()
        kept_names = [e.clean_name for e in win._wishlist_tab._report.kept]
        assert "Lattafa Asad Bourbon Edited" in kept_names
        assert len(kept_names) == 3

        # 7. BulkImportTab: poprawienie nazwy duplikatu odblokowuje wiersz
        win._switch_page(1)
        win._bulk_tab._input_edit.setPlainText("Lattafa Asad\nUnikalny Zapach")
        win._bulk_tab.refresh_preview()
        assert win._bulk_tab._dup_flags[0] is True
        win._bulk_tab._table.item(0, 0).setText("Lattafa Asad Bourbon")
        assert win._bulk_tab._dup_flags[0] is False

        # 8. Deduplikacja kolejki w EnrichmentWorker
        assert win.worker.enqueue(merged) is True
        assert win.worker.enqueue(merged) is False  # ten sam ID nie jest kolejkowany dwukrotnie
        win.worker.cancel_pending()

        # 9. Bezpieczne otwarcie i odrzucenie ManageLinksDialog
        from src.ui.link_dialog import ManageLinksDialog  # noqa: PLC0415

        dlg = ManageLinksDialog(merged, parent=win)
        dlg.reject()
        assert dlg.result_data is None

        # 10. Przełączanie motywu ciemny/jasny
        win._toggle_theme()
        win._toggle_theme()
    finally:
        win.close()
        app.processEvents()


def test_fragrantica_prefers_pl_over_com(monkeypatch, tmp_path):
    from src.enrichment.fragrantica import to_fragrantica_pl_url  # noqa: PLC0415

    assert (
        to_fragrantica_pl_url("https://www.fragrantica.com/perfume/Lattafa-Perfumes/Khamrah-75805.html")
        == "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Khamrah-75805.html"
    )
    assert to_fragrantica_pl_url("https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Khamrah-75805.html") == ""
    assert to_fragrantica_pl_url("https://example.com/perfume/foo") == ""

    pl_html = (
        "<html><head>"
        '<link rel="alternate" hreflang="en" href="https://www.fragrantica.com/perfume/Lattafa-Perfumes/Khamrah-75805.html">'
        "</head><body>"
        "<h1>Khamrah Lattafa Perfumes dla kobiet i mężczyzn</h1>"
        '<span itemprop="brand">Lattafa Perfumes</span>'
        '<div itemprop="description">Khamrah marki Lattafa Perfumes to aromatyczno-przyprawowe perfumy wydane w 2022 roku. '
        "Nutami głowy są Cynamon, Gałka muszkatołowa i Bergamotka; nutami serca są Daktyle, Pralina; nutami bazy są Wanilia.</div>"
        "<h6>Główne akordy</h6><div>"
        '<div style="width: 100%; background: #ee363b; color: #ffffff;">słodki</div>'
        "</div>" + (" " * 1400) + "</body></html>"
    )
    en_html = (
        "<html><head>"
        '<link rel="alternate" hreflang="pl" href="https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Khamrah-75805.html">'
        "</head><body>"
        "<h1>Khamrah Lattafa Perfumes for women and men</h1>"
        '<span itemprop="brand">Lattafa Perfumes</span>'
        '<div itemprop="description">Khamrah by Lattafa Perfumes was launched in 2022. '
        "Top notes are Cinnamon, Nutmeg and Bergamot; middle notes are Dates, Praline; base notes are Vanilla.</div>"
        "<h6>main accords</h6><div>"
        '<div style="width: 100%; background: #ee363b; color: #ffffff;">sweet</div>'
        "</div>" + (" " * 1400) + "</body></html>"
    )

    # 1. Ręczny link .com -> automatycznie pobiera .pl i usuwa stare Fragrantica.com ze źródeł
    enricher = PerfumeEnricher(images_dir=tmp_path / "img")
    requested: list[str] = []

    def fake_get_pl_ok(url, **_kwargs):
        requested.append(url)
        if "fragrantica.pl" in url:
            return HttpResult(ok=True, status_code=200, text=pl_html)
        if "fragrantica.com" in url:
            return HttpResult(ok=True, status_code=200, text=en_html)
        return HttpResult(ok=False, status_code=404)

    monkeypatch.setattr(enricher.http, "get", fake_get_pl_ok)
    monkeypatch.setattr(enricher, "fetch_scento", lambda *_a, **_kw: None)
    monkeypatch.setattr(enricher, "search_parfumo_candidates", lambda *_a, **_kw: [])

    p = Perfume(name="Lattafa Khamrah", enrichment_sources=["Fragrantica.com"])
    enricher.enrich_perfume(
        p,
        manual_url="https://www.fragrantica.com/perfume/Lattafa-Perfumes/Khamrah-75805.html",
    )
    assert requested[0] == "https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Khamrah-75805.html"
    assert p.accords[0].name == "słodki"
    assert "Cynamon" in p.notes.top
    assert "Fragrantica.pl" in p.enrichment_sources
    assert "Fragrantica.com" not in p.enrichment_sources
    assert p.fragrantica_en_url == "https://www.fragrantica.com/perfume/Lattafa-Perfumes/Khamrah-75805.html"

    # 2. Gdy .pl zwróci 403/404, bezpiecznie wraca do .com
    def fake_get_pl_fail(url, **_kwargs):
        if "fragrantica.pl" in url:
            return HttpResult(ok=False, status_code=403, blocked_reason="HTTP 403")
        if "fragrantica.com" in url:
            return HttpResult(ok=True, status_code=200, text=en_html)
        return HttpResult(ok=False, status_code=404)

    monkeypatch.setattr(enricher.http, "get", fake_get_pl_fail)
    p2 = Perfume(name="Lattafa Khamrah")
    enricher.enrich_perfume(
        p2,
        manual_url="https://www.fragrantica.com/perfume/Lattafa-Perfumes/Khamrah-75805.html",
    )
    assert p2.accords[0].name == "sweet"
    assert "Fragrantica.com" in p2.enrichment_sources
    enricher.close()
