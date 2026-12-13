"""Kompleksowe testy regresyjne wszystkich ulepszeń wdrożonych po audycie projektu MojePerfumy."""

from __future__ import annotations

import json
import os
import threading
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from src.backup_merge import merge_worker_result, plan_backup_import
from src.database import PerfumeDatabase
from src.deduplicator import PerfumeMatchIndex, compare_perfume_names
from src.enrichment import (
    HttpClient,
    PerfumeEnricher,
    css_color_to_hex,
    fetch_scento_by_url,
    is_public_hostname,
    is_safe_http_url,
    is_valid_fragrantica_page,
    is_valid_parfumo_page,
    parse_fragrantica_html,
    parse_parfumo_html,
)
from src.enrichment.http_client import HttpResult, _HostRateLimiter
from src.exporter import export_csv, import_from_json_with_meta, save_export
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.name_cleaner import clean_perfume_line
from src.profiles import MAX_PBKDF2_ITERATIONS, hash_pin, verify_pin
from src.url_utils import bottle_image_path, resolve_and_verify_public_host


# ======================================================================
# 1.1 SSRF (niekanoniczne IP, przekierowania, DNS) i limit rozmiaru body
# ======================================================================
def test_ssrf_non_canonical_ips_and_ipv4_mapped():
    for bad in (
        "127.1",
        "127.000.000.1",
        "0177.0.0.1",
        "0x7f000001",
        "2130706433",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "localhost.",
        "intranet",
    ):
        assert is_public_hostname(bad) is False, f"Powinno odrzucić: {bad}"

    assert is_safe_http_url("http://127.1/admin") is False
    assert is_safe_http_url("http://127.000.000.1/secret") is False
    assert is_safe_http_url("http://[::ffff:127.0.0.1]/secret") is False
    assert is_public_hostname("www.fragrantica.pl") is True


def test_http_client_blocks_redirect_to_private_before_connecting(monkeypatch):
    client = HttpClient(min_interval_sec=0.0, verify_dns=False)
    called_urls: list[str] = []

    class FakeResp:
        def __init__(self, status_code: int, headers: dict[str, str], body: bytes = b"") -> None:
            self.status_code = status_code
            self.headers = headers
            self._body = body
            self.encoding = "utf-8"
            self.url = ""

        def iter_content(self, chunk_size: int = 16384):  # noqa: ARG002
            if self._body:
                yield self._body

        def close(self) -> None:
            pass

    def fake_session_get(url, **_kwargs):
        called_urls.append(url)
        return FakeResp(302, {"Location": "http://127.0.0.1:8080/internal"})

    monkeypatch.setattr(client.session, "get", fake_session_get)
    try:
        res = client.get("https://example.com/start")
        assert res.ok is False
        assert "przekierowanie" in res.error.lower()
        # Krytyczne: requests NIE połączył się z 127.0.0.1!
        assert called_urls == ["https://example.com/start"]
    finally:
        client.close()


def test_http_client_response_size_limit_and_dns_check(monkeypatch):
    import src.enrichment.http_client as hc_mod  # noqa: PLC0415

    monkeypatch.setattr(hc_mod, "MAX_RESPONSE_BYTES", 64)
    client = HttpClient(min_interval_sec=0.0, verify_dns=False)

    class BigResp:
        def __init__(self) -> None:
            self.status_code = 200
            self.headers = {"Content-Type": "text/html"}
            self.encoding = "utf-8"
            self.url = "https://example.com/big"

        def iter_content(self, chunk_size: int = 16384):  # noqa: ARG002
            yield b"A" * 100

        def close(self) -> None:
            pass

    monkeypatch.setattr(client.session, "get", lambda *_a, **_kw: BigResp())
    try:
        res = client.get("https://example.com/big")
        assert res.ok is False
        assert "limit" in res.error.lower()
    finally:
        client.close()

    # Weryfikacja DNS blokuje domenę wskazującą na prywatne IP
    import socket  # noqa: PLC0415

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))],
    )
    assert resolve_and_verify_public_host("evil.example.com", 443) is False


def test_rate_limiter_is_interruptible():
    limiter = _HostRateLimiter(min_interval_sec=5.0)
    ev = threading.Event()
    assert limiter.wait("https://example.com/a", ev) is True
    ev.set()
    assert limiter.wait("https://example.com/b", ev) is False


# ======================================================================
# 1.3 CSV końce linii na Windows, notes.general, XLSX kolumny, round()
# ======================================================================
def test_csv_has_no_double_cr_and_exports_general_notes_and_xlsx_columns(tmp_path):
    p = Perfume(
        name="Linear Scent",
        brand="Niche House",
        concentration="Extrait de Parfum",
        perfumer="Master Nose",
        family="Amber",
        user_tags=["Zima", "Wieczór"],
        notes=PerfumeNotes(general=["Wanilia", "Ambra"]),
        metrics=PerformanceMetrics(parfumo_scent=8.7, parfumo_masculine=92.6, parfumo_modern=69.7),
    )

    csv_path = save_export([p], tmp_path / "out.csv", "csv")
    raw_bytes = csv_path.read_bytes()
    assert b"\r\r\n" not in raw_bytes

    csv_text = export_csv([p])
    assert "Nuty ogólne" in csv_text
    assert "Wanilia, Ambra" in csv_text
    assert "93%" in csv_text  # round(92.6) == 93
    assert "70%" in csv_text  # round(69.7) == 70

    xlsx_path = save_export([p], tmp_path / "out.xlsx", "xlsx")
    wb = load_workbook(str(xlsx_path))
    ws = wb.active
    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "Nuty ogólne" in headers
    assert "Koncentracja" in headers
    assert "Perfumiarz" in headers
    assert "Rodzina" in headers
    assert "Tagi" in headers
    assert "Parfumo Zapach (/10)" in headers
    assert ws.cell(row=2, column=headers.index("Nuty ogólne") + 1).value == "Wanilia, Ambra"
    assert ws.cell(row=2, column=headers.index("Parfumo Zapach (/10)") + 1).value == 8.7


# ======================================================================
# 1.4 Odporność enrichera, soft-block 200, ręczny Scento i merge URL
# ======================================================================
def test_enrichment_soft_block_preservation_and_manual_scento(monkeypatch, tmp_path):
    # Soft-block Cloudflare zwracający HTTP 200 (>5 KB) musi być odrzucony!
    cf_html = "<html><head><title>Just a moment...</title></head><body>" + ("x" * 6000) + "</body></html>"
    parsed_cf = parse_fragrantica_html(cf_html, "https://www.fragrantica.pl/perfumy/Lattafa/Asad-72821.html")
    assert is_valid_fragrantica_page(parsed_cf, cf_html) is False
    parsed_pf_cf = parse_parfumo_html(cf_html, "https://www.parfumo.com/Perfumes/Lattafa/asad")
    assert is_valid_parfumo_page(parsed_pf_cf, cf_html) is False

    # Odświeżenie przy 429 nie kasuje istniejących źródeł i statusu "done"
    enricher = PerfumeEnricher(images_dir=tmp_path / "img")
    monkeypatch.setattr(
        enricher.http,
        "get",
        lambda *_a, **_kw: HttpResult(ok=False, status_code=429, blocked_reason="HTTP 429"),
    )
    existing = Perfume(
        name="Lattafa Asad",
        brand="Lattafa Perfumes",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Lattafa-Perfumes/Asad-72821.html",
        enrichment_status="done",
        enrichment_sources=["Fragrantica.pl", "Parfumo"],
        accords=[Accord("ambrowy", 95.0)],
    )
    out = enricher.enrich_perfume(existing, manual_parfumo_url="https://evil.example.com/nope")
    assert existing.enrichment_status == "done"
    assert "Fragrantica.pl" in existing.enrichment_sources
    assert "Parfumo" in existing.enrichment_sources
    assert any("nieprawidłowy link parfumo" in w.lower() for w in out.warnings)

    # Ręczny link Scento pobiera bezpośrednio ze sluga, a nie po wyszukiwaniu nazwy
    called: list[str] = []

    def fake_scento_get(url, **_kw):
        called.append(url)
        return HttpResult(
            ok=True,
            status_code=200,
            text=json.dumps(
                {
                    "detail": {
                        "name": "Asad",
                        "house": "Lattafa",
                        "family": "Amber",
                        "character_words": ["spicy", "warm"],
                    }
                }
            ),
        )

    monkeypatch.setattr(enricher.http, "get", fake_scento_get)
    p_sc = Perfume(name="Moja własna nazwa")
    enricher.enrich_perfume(p_sc, manual_url="https://www.scento.com/perfume/lattafa-asad")
    assert p_sc.family == "Amber"
    assert called == ["https://www.scento.com/api/perfume/v1/perfumes/lattafa-asad"]
    # Path traversal w slugu jest odrzucany
    assert fetch_scento_by_url(enricher.http, "https://www.scento.com/perfume/..%2Fadmin") is None

    # merge_worker_result chroni ręcznie zmieniony/wyczyszczony link podczas kolejki
    fresh = Perfume(
        id=5,
        name="Asad",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Lattafa/Asad-NEW-999.html",
        parfumo_url="",
    )
    old_worker = Perfume(
        id=5,
        name="Asad",
        fragrantica_url="https://www.fragrantica.pl/perfumy/Lattafa/Asad-OLD-111.html",
        parfumo_url="https://www.parfumo.com/Perfumes/Lattafa/old",
    )
    merged = merge_worker_result(
        old_worker,
        fresh,
        fetched_sources={"Fragrantica.pl"},
        initial_urls={
            "fragrantica_url": "https://www.fragrantica.pl/perfumy/Lattafa/Asad-OLD-111.html",
            "fragrantica_en_url": "",
            "parfumo_url": "https://www.parfumo.com/Perfumes/Lattafa/old",
            "scento_url": "",
        },
    )
    assert merged.fragrantica_url == "https://www.fragrantica.pl/perfumy/Lattafa/Asad-NEW-999.html"
    assert merged.parfumo_url == ""


# ======================================================================
# 1.5 Deduplikator (Man/Woman, pre-filtr >25 elementów) & name_cleaner
# ======================================================================
def test_deduplicator_gender_flankers_and_large_index_prefilter():
    assert compare_perfume_names("Armaf Club de Nuit Intense Man", "Armaf Club de Nuit Intense Woman", mode="smart")[0] is False
    assert compare_perfume_names("Parfums de Marly Layton", "Parfums de Marly Layton Exclusif", mode="smart")[0] is False
    assert compare_perfume_names("Dior Homme", "Dior Homme Cologne", mode="smart")[0] is False
    assert compare_perfume_names("Jean Paul Gaultier Scandal Pour Homme", "Jean Paul Gaultier Scandal Pour Femme", mode="smart")[0] is False

    # Pre-filtr fuzzy dla kolekcji > 25 pozycji nadal trafia literówki i złączenia
    many = [Perfume(id=i, name=f"Marka{i} Zapach{i}") for i in range(1, 40)]
    many.append(Perfume(id=100, name="Lattafa Asad"))
    many.append(Perfume(id=101, name="Jean Paul Gaultier Le Male"))
    idx = PerfumeMatchIndex(many)
    hit_typo = idx.find_match_with_id("Latafa Asad", mode="smart")
    assert hit_typo is not None and hit_typo[0] == 100
    hit_join = idx.find_match_with_id("JeanPaul Gaultier Le Male", mode="smart")
    assert hit_join is not None and hit_join[0] == 101
    assert idx.find_match_with_id("Lattafa Asad Bourbon", mode="smart") is None


def test_name_cleaner_007_mililitrow_and_high_prices():
    e_007 = clean_perfume_line("007 - James Bond 100ml")
    assert e_007 is not None
    assert e_007.clean_name == "007 James Bond"
    assert e_007.extracted_volume == "100ml"

    e_ml = clean_perfume_line("Dior Sauvage ok. 100 mililitrów")
    assert e_ml is not None
    assert e_ml.clean_name == "Dior Sauvage"
    assert e_ml.extracted_volume == "100ml"

    e_hi = clean_perfume_line("Roja Dove Diaghilev 100ml - 5 200 zł")
    assert e_hi is not None
    assert e_hi.clean_name == "Roja Dove Diaghilev"
    assert e_hi.extracted_volume == "100ml"


# ======================================================================
# 1.6 & 1.8 & 1.9 DB, PIN, CSS named colors, Parfumo DE, Backup plan
# ======================================================================
def test_db_validation_cached_image_resolve_and_chunked_reset(tmp_path):
    with PerfumeDatabase(tmp_path / "v.db") as db:
        img_url = "https://fimgs.net/mdimg/perfume-thumbs/375x500.72821.jpg"
        cached = bottle_image_path(img_url, db.images_dir)
        assert cached is not None
        cached.write_bytes(b"\xff\xd8\xff" + b"0" * 1000)

        p = db.add_perfume(Perfume(name="Asad"))
        assert p.id is not None
        p.image_url = img_url
        p.image_local_path = ""
        db.update_perfume(p)
        reloaded = db.get_perfume(p.id)
        assert reloaded is not None
        assert reloaded.image_local_path == str(cached)

        # Walidacja w update_user_fields: clamping ratingu, ignorowanie pustej nazwy i złego tieru
        db.update_user_fields(p.id, name="   ", user_rating=99.0, tier="Z")
        after = db.get_perfume(p.id)
        assert after is not None
        assert after.name == "Asad"
        assert after.user_rating == 10.0
        assert after.tier == ""

        # Porcjowanie IN (...) powyżej 500 ID
        many = db.add_perfumes_bulk([Perfume(name=f"P{i}", enrichment_status="fetching") for i in range(520)])
        ids = [int(x.id) for x in many if x.id is not None]
        assert db.reset_stuck_fetching(ids) == 520


def test_pin_whitespace_and_iteration_limit_and_css_parfumo_de():
    with pytest.raises(ValueError):
        hash_pin("   ")
    huge_hash = f"pbkdf2_sha256${MAX_PBKDF2_ITERATIONS + 1}$00112233$44556677"
    assert verify_pin("1234", huge_hash) is False

    assert css_color_to_hex("black") == "#000000"
    assert css_color_to_hex("white") == "#ffffff"
    html_named = """
    <html><body>
      <h6>główne akordy</h6>
      <div style="color: black; background: #FFFEC0; width: 85%;">waniliowy</div>
    </body></html>
    """
    parsed_fr = parse_fragrantica_html(html_named, "https://www.fragrantica.pl/perfumy/Test/Vanilla-1.html")
    assert parsed_fr["accords"][0].text_color == "#000000"

    html_de = """
    <html><body><main>
      <div class="rating-item" data-type="scent">Duft 8,4 2.462 Bewertungen 0 10</div>
      <div class="rating-item" data-type="durability">Haltbarkeit 10 500 Bewertungen 0 10</div>
      <div>Maskulin 88% Feminin 12% Modern 74% Klassisch 26%</div>
    </main></body></html>
    """
    parsed_de = parse_parfumo_html(html_de, "https://www.parfumo.de/Parfums/Lattafa/asad")
    assert parsed_de["parfumo_scent"] == 8.4
    assert parsed_de["parfumo_scent_votes"] == 2462
    assert parsed_de["parfumo_longevity"] == 10.0
    assert parsed_de["parfumo_masculine"] == 88.0
    assert parsed_de["parfumo_modern"] == 74.0


def test_backup_plan_dedup_overwrite_and_per_list_preserve_rank(tmp_path):
    existing_owned = [Perfume(id=1, name="Lattafa Asad", image_url="https://img/a.jpg", image_local_path="/tmp/a.jpg")]
    incoming = [
        Perfume(name="Lattafa Asad", list_type="owned", user_notes="First", image_url="https://img/a.jpg"),
        Perfume(name="Asad Lattafa Perfumes", list_type="owned", user_notes="Second dup"),
        Perfume(name="Layton", list_type="wishlist", rank_position=3),
    ]
    plan = plan_backup_import(incoming, existing_owned, [], strategy="overwrite")
    assert len(plan.to_update) == 1
    assert plan.to_update[0].image_local_path == "/tmp/a.jpg"
    assert plan.skipped == 1
    assert plan.preserve_owned_rank is False
    assert plan.preserve_wishlist_rank is True

    # import_from_json_with_meta zwraca nazwę profilu źródłowego
    p = save_export(existing_owned, tmp_path / "b.json", "json", template="full", profile_name="Mama")
    items, src_prof = import_from_json_with_meta(p)
    assert len(items) == 1
    assert src_prof == "Mama"


# ======================================================================
# 1.7, 2.1, 2.2, 4.1–4.6 Regresje GUI (offscreen PySide6)
# ======================================================================
def test_gui_audit_improvements(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt  # noqa: PLC0415
    from PySide6.QtGui import QKeyEvent  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication, QLineEdit  # noqa: PLC0415

    from src.models import CleanedPerfumeEntry  # noqa: PLC0415
    from src.ui.diagnostics_dialog import read_log_tail  # noqa: PLC0415
    from src.ui.link_dialog import ManageLinksDialog  # noqa: PLC0415
    from src.ui.main_window import MainWindow  # noqa: PLC0415
    from src.ui.profile_dialogs import ProfileEditorDialog  # noqa: PLC0415
    from src.ui.profile_widgets import ProfileTileCard  # noqa: PLC0415
    from src.ui.widgets import PixmapCache, escape_qt_mnemonic  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])

    # 2.2 PixmapCache negative cache + invalidate
    PixmapCache.clear()
    missing_path = str(tmp_path / "does_not_exist.jpg")
    assert PixmapCache.get(missing_path, 40, 50) is None
    assert f"{missing_path}|40x50" in PixmapCache._cache
    PixmapCache.invalidate(missing_path)
    assert f"{missing_path}|40x50" not in PixmapCache._cache

    # 2.5 read_log_tail
    big_log = tmp_path / "test.log"
    big_log.write_text("\n".join(f"line {i}" for i in range(500)), encoding="utf-8")
    tail = read_log_tail(big_log, max_lines=5)
    assert tail.splitlines() == ["line 495", "line 496", "line 497", "line 498", "line 499"]

    # 4.1 escape_qt_mnemonic
    assert escape_qt_mnemonic("Dolce & Gabbana") == "Dolce && Gabbana"

    db = PerfumeDatabase(tmp_path / "gui_audit.db")
    p_dg = db.add_perfume(
        Perfume(
            name="Dolce & Gabbana The One",
            brand="Dolce & Gabbana",
            tier="S",
            similar_perfumes=["Dolce & Gabbana Light Blue"],
            user_tags=["Dzień & Noc"],
            fragrantica_url="https://www.fragrantica.pl/perfumy/Dolce-Gabbana/The-One-2056.html",
            enrichment_sources=["Fragrantica.pl", "Scento API"],
            enrichment_status="done",
            accords=[Accord("ambrowy", 90.0)],
        )
    )
    p_pl = db.add_perfume(Perfume(name="Łąka Wiosenna", brand="Polska Marka", tier="A"))
    p_z = db.add_perfume(Perfume(name="Zara Vibrant Leather", brand="Zara", tier="B"))
    w1 = db.add_perfume(
        Perfume(
            name="PDM Layton",
            list_type="wishlist",
            accords=[Accord("waniliowy", 95.0)],
        )
    )

    win = MainWindow(db=db)
    try:
        # 4.1 Escaping '&' w panelu detali + przywracanie pustej nazwy
        win._collection_list.select_by_id(p_dg.id)
        app.processEvents()
        sim_btns = [
            win._detail_panel._similar_flow.itemAt(i).widget()
            for i in range(win._detail_panel._similar_flow.count())
        ]
        assert any(btn.text() == "Dolce && Gabbana Light Blue" for btn in sim_btns)
        assert win._detail_panel._tag_buttons["Dzień & Noc"].text() == "Dzień && Noc ✕"

        win._detail_panel._name_edit.setText("   ")
        win._detail_panel._on_name_editing_finished()
        assert win._detail_panel._name_edit.text() == "Dolce & Gabbana The One"

        # 4.5 Klikalny filtr ze Statystyk -> przełącza do Kolekcji i filtruje Tier S
        win._switch_page(4)
        win._stats_tab.filterRequested.emit("tier", "S")
        app.processEvents()
        assert win._pages.currentIndex() == 0
        assert win._collection_list.count() == 1
        assert win._collection_list.current_perfume().id == p_dg.id
        win._clear_all_filters()

        # 4.2 Bulk import na Listę Życzeń przełącza od razu na podzakładkę Listy Życzeń (index 1)
        win._on_bulk_import(
            [CleanedPerfumeEntry(raw_line="Khamrah", clean_name="Khamrah", search_query="Khamrah")],
            "wishlist",
            False,
        )
        assert win._pages.currentIndex() == 2
        assert win._wishlist_tab.is_wishlist_subtab_active() is True

        # 2.1 Edycja notatki na Liście Życzeń NIE przebudowuje widgetów panelu detali!
        win._wishlist_tab.select_wishlist_perfume(w1.id)
        app.processEvents()
        first_accord_widget = win._wishlist_tab.wishlist_detail._accord_bars._layout.itemAt(0).widget()
        w1_fresh = db.get_perfume(w1.id)
        assert w1_fresh is not None
        w1_fresh.user_notes = "Test notatki bez przebudowy"
        win._on_user_fields_changed(w1_fresh)
        after_accord_widget = win._wishlist_tab.wishlist_detail._accord_bars._layout.itemAt(0).widget()
        assert after_accord_widget is first_accord_widget

        # 1.7 Undo sortowania odporne na usunięty element
        win._pre_sort_owned_order = [p_z.id, 999999, p_dg.id, p_pl.id]
        win._undo_auto_sort()
        assert [p.id for p in db.list_perfumes("owned")] == [p_z.id, p_dg.id, p_pl.id]

        # 4.3 ManageLinksDialog bez zmiany URL ustawia force_refresh=True
        dlg = ManageLinksDialog(p_dg, parent=win)
        dlg._on_accept()
        assert dlg.result_data is not None
        assert dlg.result_data.force_refresh is True

        # 4.4 ProfileEditorDialog: podgląd PIN-u i odrzucenie samych spacji
        ed = ProfileEditorDialog(db, profile=None, parent=win)
        ed._name_edit.setText("Gość")
        ed._chk_pin.setChecked(True)
        ed._chk_show_pin.setChecked(True)
        assert ed._new_pin_edit.echoMode() == QLineEdit.EchoMode.Normal
        ed._new_pin_edit.setText("   ")
        ed._confirm_pin_edit.setText("   ")
        ed._on_save()
        assert ed.saved_profile is None
        assert not ed._err_lbl.isHidden()
        ed.reject()

        # 4.4 Kafelek profilu obsługuje Enter z klawiatury
        tile = ProfileTileCard(db.get_active_profile())
        picked: list[int] = []
        tile.selected.connect(picked.append)
        tile.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
        assert picked == [1]

        # 4.6 Sortowanie alfabetyczne traktuje 'Ł' przed 'Z'
        win._pre_sort_owned_order = [p_dg.id, p_pl.id, p_z.id]
        sorted_names = [
            p.name
            for p in sorted(
                db.list_perfumes("owned"),
                key=lambda x: SimpleNamespace(k=x.display_title).k,
            )
        ]
        # Z normalize_search_text 'Łąka' jest przed 'Zara' (w przeciwieństwie do zwykłego .lower())
        from src.collection_filter import normalize_search_text  # noqa: PLC0415

        norm_sorted = [p.name for p in sorted(db.list_perfumes("owned"), key=lambda x: normalize_search_text(x.display_title))]
        assert norm_sorted.index("Łąka Wiosenna") < norm_sorted.index("Zara Vibrant Leather")
        assert sorted_names[-1] == "Łąka Wiosenna"
    finally:
        win.close()
        app.processEvents()
