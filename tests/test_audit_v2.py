"""Kompleksowe testy regresyjne wszystkich 30 punktów audytu v2 (bezpieczeństwo, wydajność, architektura, UX)."""

from __future__ import annotations

import json
import math
import os
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import openpyxl
import pytest
import requests

from src.backup_merge import apply_backup_plan, merge_worker_result, plan_backup_import
from src.collection_filter import build_search_haystack, filter_perfumes, matches_gender_filter
from src.database import PerfumeDatabase
from src.deduplicator import PerfumeMatchIndex, compare_perfume_names
from src.enrichment.fragrantica import parse_fragrantica_html
from src.enrichment.http_client import HttpClient, HttpResult
from src.enrichment.parfumo import parse_parfumo_html, parse_parfumo_text
from src.enrichment.perfumehub import parse_perfumehub_html
from src.enrichment.scento import fetch_scento_by_url
from src.enrichment.scoring import _score_candidate
from src.exporter import export_csv, export_markdown, export_txt, import_from_json, save_export
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes
from src.name_cleaner import clean_perfume_line, parse_perfume_list
from src.parfumo_bridge import ParfumoBridgeServer, ParfumoSyncItem
from src.profile_compare import build_accord_vector, build_note_vector, score_candidate_recommendation
from src.profiles import MIN_PBKDF2_ITERATIONS, hash_pin, validate_avatar_icon, verify_pin
from src.url_utils import (
    bottle_image_path,
    css_color_to_hex,
    is_public_hostname,
    is_safe_http_url,
    normalize_http_url,
)


# ------------------------------------------------------------------
# 1.1 ParfumoAutoSyncDialog & has_parfumo_metrics
# ------------------------------------------------------------------
def test_1_1_parfumo_sync_dialog_only_empty_radio_no_crash():
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.parfumo_sync_dialog import ParfumoAutoSyncDialog  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    p_empty = Perfume(id=1, name="Empty One", parfumo_url="https://www.parfumo.com/Perfumes/A/Empty")
    p_partial = Perfume(
        id=2,
        name="Partial One",
        parfumo_url="https://www.parfumo.com/Perfumes/A/Partial",
        metrics=PerformanceMetrics(parfumo_scent=8.5),
    )
    p_full = Perfume(
        id=3,
        name="Full One",
        parfumo_url="https://www.parfumo.com/Perfumes/A/Full",
        metrics=PerformanceMetrics(
            parfumo_scent=8.5,
            parfumo_scent_votes=100,
            parfumo_longevity=8.0,
            parfumo_masculine=70.0,
            parfumo_modern=65.0,
        ),
    )
    assert p_empty.metrics.has_parfumo_metrics() is False
    assert p_partial.metrics.has_parfumo_metrics() is True
    assert p_full.metrics.has_parfumo_metrics() is True

    dlg = ParfumoAutoSyncDialog(
        [p_empty, p_partial, p_full],
        scope_label="Test",
        bridge_running=True,
        bridge_url="http://127.0.0.1:47621",
    )
    try:
        assert len(dlg.selected_items) == 2
        dlg._rb_missing_none.setChecked(True)
        app.processEvents()
        assert [it.perfume_id for it in dlg.selected_items] == [1]
    finally:
        dlg.close()


# ------------------------------------------------------------------
# 1.2 & 1.3 ParfumoBridgeServer: Host, Origin, Content-Type, token, PNA
# ------------------------------------------------------------------
def _bridge_http_call(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], str]:
    req = Request(url, data=body, method=method, headers=headers or {})
    try:
        with urlopen(req, timeout=4.0) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode("utf-8")
    except HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read().decode("utf-8", errors="replace")


def test_1_2_and_1_3_parfumo_bridge_security_and_queue():
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    _ = QApplication.instance() or QApplication([])
    bridge = ParfumoBridgeServer()
    assert bridge.start(port=0) is True
    try:
        base = bridge.base_url
        assert bridge.port > 0
        if os.name == "nt":
            assert bridge._server is not None
            assert bridge._server.allow_reuse_address is False

        # Zły Host (DNS rebinding) -> 403
        st, _, _ = _bridge_http_call(f"{base}/api/ping", headers={"Host": "evil.example:12345"})
        assert st == 403

        # Zły Origin -> 403
        st, _, _ = _bridge_http_call(f"{base}/api/ping", headers={"Origin": "https://evil.example"})
        assert st == 403

        # Dozwolony Origin Parfumo -> 200 + echo ACAO
        st, hdrs, body = _bridge_http_call(f"{base}/api/ping", headers={"Origin": "https://www.parfumo.com"})
        assert st == 200
        assert hdrs.get("access-control-allow-origin") == "https://www.parfumo.com"
        assert json.loads(body)["ok"] is True

        # OPTIONS z Private Network Access -> 204 + nagłówek PNA
        st, hdrs, _ = _bridge_http_call(
            f"{base}/api/parfumo",
            method="OPTIONS",
            headers={
                "Origin": "https://www.parfumo.net",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        assert st == 204
        assert hdrs.get("access-control-allow-private-network") == "true"

        # POST bez Content-Type: application/json -> 415
        st, _, _ = _bridge_http_call(
            f"{base}/api/parfumo",
            method="POST",
            headers={"Content-Type": "text/plain"},
            body=b'{"moje_perfumy_parfumo": true, "scent": 8.0}',
        )
        assert st == 415

        # Aktywna kolejka: nieprawidłowy niepusty token -> 403
        first_url = bridge.start_queue(
            [
                ParfumoSyncItem(perfume_id=10, profile_id=1, name="One", url="https://www.parfumo.com/Perfumes/A/One"),
                ParfumoSyncItem(perfume_id=20, profile_id=1, name="Two", url="https://www.parfumo.com/Perfumes/A/Two"),
            ],
            delay_ms=1000,
        )
        assert "mp_token=" in first_url
        valid_token = first_url.split("mp_token=", 1)[1].split("&", 1)[0]

        st, _, _ = _bridge_http_call(
            f"{base}/api/parfumo",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps(
                {"moje_perfumy_parfumo": True, "mp_token": "WRONG_TOKEN", "mp_id": 10, "scent": 8.5}
            ).encode("utf-8"),
        )
        assert st == 403

        # Nieznany mp_id przy poprawnym tokenie -> 404 (bez nadpisania elementu nr 10!)
        st, _, _ = _bridge_http_call(
            f"{base}/api/parfumo",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps(
                {"moje_perfumy_parfumo": True, "mp_token": valid_token, "mp_id": 9999, "scent": 8.5}
            ).encode("utf-8"),
        )
        assert st == 404

        # Pusty payload (0 metryk) -> _saved nie rośnie, has_metrics=False
        st, _, resp_txt = _bridge_http_call(
            f"{base}/api/parfumo",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"moje_perfumy_parfumo": True, "mp_token": valid_token, "mp_id": 10}).encode("utf-8"),
        )
        assert st == 200
        resp_j = json.loads(resp_txt)
        assert resp_j["has_metrics"] is False
        assert bridge._saved == 0

        # Poprawne metryki dla drugiego elementu -> _saved=1, has_metrics=True
        st, _, resp_txt = _bridge_http_call(
            f"{base}/api/parfumo",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps(
                {
                    "moje_perfumy_parfumo": True,
                    "mp_token": valid_token,
                    "mp_id": 20,
                    "parfumo_scent": 8.8,
                    "parfumo_longevity": 8.2,
                    "parfumo_url": "https://www.parfumo.com/Perfumes/A/Two",
                }
            ).encode("utf-8"),
        )
        assert st == 200
        resp_j = json.loads(resp_txt)
        assert resp_j["has_metrics"] is True
        assert bridge._saved == 1
        assert resp_j["done"] == 2
        assert resp_j["remaining"] == 0
    finally:
        bridge.stop()


# ------------------------------------------------------------------
# 1.6 PlainText ochrona przed HTML
# ------------------------------------------------------------------
def test_1_6_plaintext_html_injection_protection():
    from PySide6.QtCore import Qt  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication, QLabel, QWidget  # noqa: PLC0415

    from src.models import UserProfile  # noqa: PLC0415
    from src.ui.detail_panel import PerfumeDetailPanel  # noqa: PLC0415
    from src.ui.profile_dialogs import PinPromptDialog  # noqa: PLC0415
    from src.ui.profile_widgets import ProfileTileCard  # noqa: PLC0415
    from src.ui.widgets import LabeledProgressBar, ToastNotification  # noqa: PLC0415

    _ = QApplication.instance() or QApplication([])
    host = QWidget()
    toast = ToastNotification(host)
    assert toast._label.textFormat() == Qt.TextFormat.PlainText

    bar = LabeledProgressBar("<b>XSS</b>", "<i>100%</i>", 80, "#d4af37")
    bar_labels = bar.findChildren(QLabel)
    assert len(bar_labels) >= 2
    assert all(lbl.textFormat() == Qt.TextFormat.PlainText for lbl in bar_labels)

    prof = UserProfile(id=1, name="<img src=x>Test", pin_hint="<b>hint</b>")
    tile = ProfileTileCard(prof)
    name_labels = [lbl for lbl in tile.findChildren(QLabel) if "<img src=x>Test" in lbl.text()]
    assert len(name_labels) == 1
    assert name_labels[0].textFormat() == Qt.TextFormat.PlainText

    pin_dlg = PinPromptDialog(prof, lambda _c: False)
    assert pin_dlg._err_lbl.textFormat() == Qt.TextFormat.PlainText

    panel = PerfumeDetailPanel()
    assert panel._meta_label.textFormat() == Qt.TextFormat.PlainText
    assert panel._desc_label.textFormat() == Qt.TextFormat.PlainText
    assert panel._price_main_lbl.textFormat() == Qt.TextFormat.PlainText


# ------------------------------------------------------------------
# 1.7 SSRF, IDNA, userinfo, porty, css_color_to_hex, profiles PBKDF2
# ------------------------------------------------------------------
def test_1_7_ssrf_url_validation_and_profiles_security(tmp_path):
    assert is_public_hostname("100.64.0.1") is False  # CGNAT
    assert is_public_hostname("::ffff:127.0.0.1") is False  # IPv4-mapped loopback
    assert is_public_hostname("64:ff9b::127.0.0.1") is False  # NAT64 loopback
    assert is_public_hostname("127.0\uff0e0.1") is False  # fullwidth dot IDNA

    assert is_safe_http_url("https://user:pass@www.fragrantica.pl/perfumy/A/B-1.html") is False
    assert is_safe_http_url("https://www.fragrantica.pl:99999/perfumy/A/B-1.html") is False
    assert is_safe_http_url("https://[invalid/url") is False
    assert normalize_http_url("https://[invalid/url") == ""
    assert normalize_http_url("https://user:pass@www.parfumo.com/Perfumes/A/B") == ""
    assert bottle_image_path("https://[invalid/img.jpg", tmp_path).parent == tmp_path

    # 8-znakowy hex CSS (#RRGGBBAA) -> #rrggbb (bez mylenia z Qt #AARRGGBB)
    assert css_color_to_hex("#11223380", "#000000") == "#112233"

    # PBKDF2 twarde minimum iteracji i długości soli
    assert MIN_PBKDF2_ITERATIONS >= 100_000
    stored = hash_pin("1234")
    assert verify_pin("1234", stored) is True
    weak_hash = "pbkdf2_sha256$10$" + ("00" * 16) + "$" + ("00" * 32)
    assert verify_pin("1234", weak_hash) is False
    assert validate_avatar_icon("🧴✨") == "🧴✨"
    assert "<" not in validate_avatar_icon("<b>")


# ------------------------------------------------------------------
# 1.8 HttpClient: streaming RequestException i UTF-8 fallback
# ------------------------------------------------------------------
def test_1_8_http_client_streaming_error_and_utf8_fallback(monkeypatch):
    client = HttpClient()
    monkeypatch.setattr("src.enrichment.http_client.is_public_hostname", lambda _h: True)

    class _FakeResp:
        def __init__(self, body: bytes, headers: dict[str, str], *, fail_mid: bool = False):
            self.status_code = 200
            self.headers = headers
            self.encoding = "ISO-8859-1"  # domyślny błąd requests dla text/html bez charset
            self.url = "https://example.com/pl"
            self.raw = None
            self._body = body
            self._fail_mid = fail_mid

        def iter_content(self, **_kwargs):
            if self._fail_mid:
                yield self._body[:4]
                raise requests.exceptions.ChunkedEncodingError("connection reset")
            yield self._body

        def close(self) -> None:
            pass

    polish_html = "<html><body><h1>Męski zapach — żółć i łąka</h1></body></html>".encode()
    monkeypatch.setattr(client.limiter, "wait", lambda *_a, **_kw: True)
    monkeypatch.setattr(
        client.session,
        "get",
        lambda *_a, **_kw: _FakeResp(polish_html, {"Content-Type": "text/html"}),
    )
    res = client.get("https://example.com/pl")
    assert res.ok is True
    assert "Męski zapach — żółć i łąka" in res.text

    monkeypatch.setattr(
        client.session,
        "get",
        lambda *_a, **_kw: _FakeResp(polish_html, {"Content-Type": "text/html"}, fail_mid=True),
    )
    res_err = client.get("https://example.com/pl")
    assert res_err.ok is False
    assert "ChunkedEncodingError" in res_err.error or "reset" in res_err.error
    client.close()


# ------------------------------------------------------------------
# 1.9 & 4.5 Models bounds, Formula Injection, Cena, CSV decimal_comma, BOM
# ------------------------------------------------------------------
def test_1_9_and_4_5_models_and_exporter_security_and_polish_csv(tmp_path):
    # Bezpieczne granice int/float
    m = PerformanceMetrics.from_dict(
        {
            "fragrantica_votes": "1e30",
            "parfumo_scent_votes": float("nan"),
            "perfumehub_variants": [
                {"label": "100 ml", "volume_ml": 100, "price_pln": float("inf"), "per_100ml": 200},
                {"label": "50 ml", "volume_ml": 50, "price_pln": 150, "per_100ml": 300},
            ],
        }
    )
    assert m.fragrantica_votes == 0
    assert m.parfumo_scent_votes == 0
    assert len(m.perfumehub_variants) == 1

    # Odporność na nieprawidłowy typ accords + inferencja statusu
    p_bad = Perfume.from_export_dict({"name": "Test", "accords": 123, "notes": {"top": ["Cytryna"]}})
    assert p_bad.accords == []
    assert p_bad.enrichment_status == "done"

    # Formula injection z wiodącą spacją / NBSP / BOM + kolumna Cena + decimal_comma
    p_inj = Perfume(
        name="\u00a0=HYPERLINK(\"http://evil\")",
        brand=" +CMD|' /C calc'!A0",
        price="299 zł",
        user_rating=8.5,
        metrics=PerformanceMetrics(fragrantica_rating=4.35, parfumo_longevity=8.2),
        rank_position=4,
    )
    csv_dot = export_csv([p_inj], decimal_comma=False)
    csv_comma = export_csv([p_inj], decimal_comma=True)
    assert "Cena" in csv_dot.splitlines()[0]
    assert "299 zł" in csv_dot
    assert "8.5" in csv_dot
    assert "8,5" in csv_comma
    assert "4,35" in csv_comma
    # Neutralizacja formuł w CSV
    assert "'=HYPERLINK" in csv_dot or "'\u00a0=HYPERLINK" in csv_dot

    # XLSX: quotePrefix + czysta liczba w Trwałość (/10) + kolumna Cena na końcu (AH)
    xlsx_path = save_export([p_inj], tmp_path / "sec.xlsx", "xlsx")
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb.active
    assert ws["B2"].quotePrefix is True
    assert ws["C2"].quotePrefix is True
    assert ws["AH1"].value == "Cena"
    assert ws["AH2"].value == "299 zł"
    headers_row = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    lon_col = headers_row.index("Trwałość (/10)") + 1
    lon_val = ws.cell(row=2, column=lon_col).value
    assert isinstance(lon_val, (int, float))
    assert lon_val == pytest.approx(8.2)
    wb.close()

    # TXT / Markdown: Cena oraz ucieczka '|' w linku Markdown
    p_pipe = Perfume(
        name="Pipe Test",
        price="199 zł",
        fragrantica_url="https://www.fragrantica.pl/perfumy/A/B|C.html",
        rank_position=2,
    )
    txt_out = export_txt([p_pipe], template="ranking")
    assert "3. Pipe Test" in txt_out
    assert "199 zł" in txt_out
    md_out = export_markdown([p_pipe])
    assert "199 zł" in md_out
    assert "%7C" in md_out

    # Import JSON z UTF-8 BOM + zachowanie ceny z listy stringów
    bom_json = tmp_path / "bom.json"
    bom_json.write_bytes("\ufeff[\"Lattafa Asad 100ml - 89 zł\"]".encode())
    imported = import_from_json(bom_json)
    assert len(imported) == 1
    assert imported[0].name == "Lattafa Asad"
    assert "89" in imported[0].price


# ------------------------------------------------------------------
# 1.10 Database sanitization, atomowy backup i merge_worker_result
# ------------------------------------------------------------------
def test_1_10_database_sanitization_atomic_backup_and_merge(tmp_path):
    with PerfumeDatabase(tmp_path / "audit_db.db") as db:
        p1 = db.add_perfume(Perfume(name="Alpha", list_type="owned", user_rating=8.0, tier="A"))
        assert p1.id is not None

        # Czyszczenie i walidacja parfumo_url w update_user_fields (niebezpieczny schemat nie jest zapisywany)
        db.update_user_fields(p1.id, parfumo_url="https://www.parfumo.com/Perfumes/A/Alpha")
        assert db.get_perfume(p1.id).parfumo_url == "https://www.parfumo.com/Perfumes/A/Alpha"
        db.update_user_fields(p1.id, parfumo_url="javascript:alert(1)")
        assert db.get_perfume(p1.id).parfumo_url == "https://www.parfumo.com/Perfumes/A/Alpha"
        db.update_user_fields(p1.id, parfumo_url="")
        assert db.get_perfume(p1.id).parfumo_url == ""

        # Sanityzacja NaN ratingu i błędnego tieru w update_perfume
        p1.user_rating = float("nan")
        p1.tier = "INVALID"
        db.update_perfume(p1)
        reloaded = db.get_perfume(p1.id)
        assert reloaded.user_rating == 0.0
        assert reloaded.tier == ""

        # reorder_perfumes dla list_type='shop' wymaga shop_id
        with pytest.raises(ValueError, match="shop_id"):
            db.reorder_perfumes([p1.id], list_type="shop")

        # bulk_copy_perfumes_to_profile z target_list_type=None poprawnie mapuje sklep na profil docelowy
        shop_a = db.create_shop("dv44")
        sp = db.add_perfume(Perfume(name="Shop Item", list_type="shop"), shop_id=shop_a.id)
        prof2 = db.create_profile("Drugi")
        copied = db.bulk_copy_perfumes_to_profile([sp.id], prof2.id, target_list_type=None)
        assert len(copied) == 1
        assert copied[0].shop_id != shop_a.id
        assert copied[0].shop_name == "dv44"

        # cleanup_orphan_images respektuje min_age_seconds
        fresh_img = db.images_dir / "bottle_fresh_orphan.jpg"
        fresh_img.write_bytes(b"jpgdata")
        assert db.cleanup_orphan_images(min_age_seconds=3600) == 0
        assert fresh_img.exists()
        assert db.cleanup_orphan_images(min_age_seconds=0) == 1
        assert not fresh_img.exists()

        # Atomowy apply_backup_plan
        plan = plan_backup_import(
            [Perfume(name="Beta", list_type="owned"), Perfume(name="Gamma", list_type="wishlist")],
            db.list_perfumes("owned"),
            db.list_perfumes("wishlist"),
            existing_shop=db.list_perfumes("shop"),
            strategy="skip",
        )
        added_cnt, updated_cnt = apply_backup_plan(db, plan)
        assert added_cnt == 2
        assert updated_cnt == 0
        assert any(p.name == "Beta" for p in db.list_perfumes("owned"))

    # merge_worker_result zachowuje głosy Parfumo i scento_url
    fresh_db = Perfume(
        id=1,
        name="Test",
        scento_url="https://scento.com/fragrance/test",
        parfumo_url="https://www.parfumo.com/Perfumes/A/Test",
        enrichment_sources=["Parfumo", "Scento API"],
        metrics=PerformanceMetrics(
            parfumo_scent=8.6,
            parfumo_scent_votes=420,
            parfumo_longevity=8.1,
            parfumo_longevity_votes=310,
        ),
    )
    worker_p = Perfume(
        id=1,
        name="Test",
        brand="BrandA",
        fragrantica_url="https://www.fragrantica.pl/perfumy/BrandA/Test-1.html",
        enrichment_sources=["Fragrantica.pl"],
        enrichment_status="done",
        metrics=PerformanceMetrics(fragrantica_rating=4.4),
    )
    merged = merge_worker_result(worker_p, fresh_db, fetched_sources={"Fragrantica.pl"})
    assert merged.metrics.parfumo_scent == 8.6
    assert merged.metrics.parfumo_scent_votes == 420
    assert merged.metrics.parfumo_longevity_votes == 310
    assert merged.scento_url == "https://scento.com/fragrance/test"
    assert merged.metrics.fragrantica_rating == 4.4


# ------------------------------------------------------------------
# 1.11 Parsery, cleaner, deduplicator, filter, profile_compare
# ------------------------------------------------------------------
def test_1_11_parsers_cleaner_dedup_filter_and_compare():
    # Fragrantica: "for women" nie może dawać Unisex!
    html_w = (
        "<html><body><h1>Chanel No 5 Chanel for women</h1>"
        "<div itemprop='description'>Classic floral fragrance launched in 1921.</div>" + (" " * 1200) + "</body></html>"
    )
    pf = parse_fragrantica_html(html_w, "https://www.fragrantica.com/perfume/Chanel/No-5-608.html")
    assert pf is not None
    assert pf["gender"] == "Dla kobiet"

    # Parfumo: "85% Maskulin 15% Feminin" + "10 500 Bewertungen" + pusty JSON nie wpada w regex
    parsed_de = parse_parfumo_text("Scent 8.4 1 234 Ratings\n85% Maskulin 15% Feminin\n70% Modern 30% Klassisch")
    assert parsed_de["parfumo_scent"] == 8.4
    assert parsed_de["parfumo_scent_votes"] == 1234
    assert parsed_de["parfumo_masculine"] == 85.0
    assert parsed_de["parfumo_modern"] == 70.0

    empty_script_json = json.dumps({"moje_perfumy_parfumo": True, "parfumo_url": "https://www.parfumo.com/Perfumes/A/B"})
    parsed_empty = parse_parfumo_text(empty_script_json)
    assert parsed_empty.get("parfumo_scent") is None
    assert parsed_empty.get("parfumo_url") == "https://www.parfumo.com/Perfumes/A/B"

    html_pf = (
        "<html><body><main>"
        '<div class="rating-item" data-type="scent">Scent 8.1 1 234 Ratings</div>'
        '<div class="rating-item" data-type="durability">Longevity 10 500 Bewertungen</div>'
        '<div class="reviews"><div class="rating-item" data-type="scent">Scent 2.0 9999 Ratings</div></div>'
        "</main></body></html>"
    )
    pf_html = parse_parfumo_html(html_pf, "https://www.parfumo.com/Perfumes/A/Test")
    assert pf_html["parfumo_scent"] == 8.1
    assert pf_html["parfumo_scent_votes"] == 1234
    assert pf_html["parfumo_longevity"] == 10.0
    assert pf_html["parfumo_longevity_votes"] == 500

    # PerfumeHub: "No 5 350 zł" nie myli "5" z ceną, "Sunset" nie jest zestawem, odrzuca obcą domenę
    ph_html = (
        "<html><head><title>Chanel No 5 Sunset EDP - PerfumeHub</title></head><body>"
        "<h1>Chanel No 5 Sunset EDP</h1>"
        '<a class="variant-tile active" href="https://perfumehub.pl/chanel-no-5-sunset-100ml">'
        '<div class="variant-tile-title">100 ml</div><div>No 5 350,00 zł</div></a>'
        '<a class="variant-tile" href="https://evil.com/fake">'
        '<div class="variant-tile-title">100 ml</div><div>od 10,00 zł</div></a>'
        "</body></html>"
    )
    ph = parse_perfumehub_html(ph_html, "https://perfumehub.pl/chanel-no-5-sunset")
    assert ph is not None
    assert ph.price_pln == pytest.approx(350.0)
    assert ph.price_per_100ml == pytest.approx(350.0)

    # Scento: błędne typy JSON nie rozbijają stringa na litery + odrzucenie obcej domeny
    class _StubHttp:
        def get(self, *_a, **_kw):
            return HttpResult(
                ok=True,
                status_code=200,
                text=json.dumps(
                    {
                        "detail": {
                            "name": "Test",
                            "character_words": "woody",
                            "pyramid": {"top": "lemon", "heart": ["rose"]},
                        }
                    }
                ),
            )

    sc = fetch_scento_by_url(_StubHttp(), "https://www.scento.com/perfume/test")  # type: ignore[arg-type]
    assert sc is not None
    assert sc["character_words"] == []
    assert sc["notes"].top == []
    assert sc["notes"].middle == ["rose"]
    assert fetch_scento_by_url(_StubHttp(), "https://evil.com/perfume/test") is None  # type: ignore[arg-type]

    # Scoring: Atelier Cologne zachowane, YSL wielowyrazowa marka nie mylona z samą marką na PerfumeHub
    assert (
        _score_candidate(
            "Atelier Cologne Orange Sanguine",
            "Atelier Cologne Orange Sanguine for women and men",
            "https://www.fragrantica.com/perfume/Atelier-Cologne/Orange-Sanguine-9443.html",
        )
        > 0.8
    )
    assert (
        _score_candidate(
            "Yves Saint Laurent Y EDP",
            "Yves Saint Laurent La Nuit de L'Homme",
            "https://perfumehub.pl/yves-saint-laurent-la-nuit-de-l-homme",
        )
        < 0.5
    )

    # Name cleaner: No. 5, Europe Edition, encja &amp;
    e_no5 = clean_perfume_line("No. 5 Chanel 100ml")
    assert e_no5 is not None and "No. 5" in e_no5.clean_name
    e_eu = clean_perfume_line("Dior Homme 2024 Europe Edition 100ml")
    assert e_eu is not None and "Europe Edition" in e_eu.clean_name
    multi = parse_perfume_list("Dolce &amp; Gabbana The One; Dior Sauvage")
    assert len(multi) == 2

    # Deduplicator: cyfry (Molecule 01 vs 02), CDNIM, Le Parfum == Parfum
    assert compare_perfume_names("Escentric Molecules Molecule 01", "Escentric Molecules Molecule 02")[0] is False
    assert compare_perfume_names("CDNIM", "Armaf Club de Nuit Intense Man")[0] is True
    assert compare_perfume_names("JPG Le Male Le Parfum", "Jean Paul Gaultier Le Male Parfum")[0] is True

    # MatchIndex wybiera najlepszy (nie pierwszy) wynik
    idx = PerfumeMatchIndex([Perfume(id=1, name="Dior Sauvage"), Perfume(id=2, name="Dior Sauvage Elixir")])
    hit = idx.find_match_with_id("Dior Sauvage Elixir")
    assert hit is not None and hit[0] == 2

    # CollectionFilter: -oud nie wyklucza Cloud; płeć PL/EN; haystack zawiera opis/rok/cenę
    p_cloud = Perfume(
        id=1,
        name="Ariana Grande Cloud",
        gender="Damski",
        release_year="2018",
        price="180 zł",
        description="Słodka chmurka lawendowa",
    )
    p_oud = Perfume(id=2, name="Tom Ford Oud Wood", gender="Męski")
    assert matches_gender_filter(p_cloud, "female") is True
    assert matches_gender_filter(p_oud, "male") is True
    res_filt = filter_perfumes([p_cloud, p_oud], query="-oud")
    assert [p.id for p in res_filt] == [1]
    assert "chmurka" in build_search_haystack(p_cloud)
    assert "2018" in build_search_haystack(p_cloud)

    # Profile compare: Tier D / niska ocena ma znacznie mniejszą wagę niż Tier S / wysoka ocena
    loved = Perfume(
        id=1,
        name="Loved",
        tier="S",
        user_rating=9.5,
        accords=[Accord("waniliowy", 100.0)],
        notes=PerfumeNotes(base=["Wanilia"]),
    )
    disliked = Perfume(
        id=2,
        name="Disliked",
        tier="D",
        user_rating=2.0,
        accords=[Accord("oudowy", 100.0)],
        notes=PerfumeNotes(base=["Oud"]),
    )
    acc_vec, _ = build_accord_vector([loved, disliked], weighted_by_preference=True)
    note_vec, _ = build_note_vector([loved, disliked], weighted_by_preference=True)
    assert acc_vec.get("waniliowy", 0.0) > acc_vec.get("oudowy", 0.0) * 5
    cand_vanilla = Perfume(id=3, name="Cand", accords=[Accord("waniliowy", 90.0)], notes=PerfumeNotes(base=["Wanilia"]))
    score, _, _ = score_candidate_recommendation(cand_vanilla, acc_vec, note_vec)
    assert score > 50


# ------------------------------------------------------------------
# 1.12, 1.5, 4.1, 4.2, 4.5, 4.7 Testy GUI (DetailPanel, dialogi, taby, MainWindow)
# ------------------------------------------------------------------
def test_1_12_and_4_x_ui_fixes_and_main_window_isolation(monkeypatch, tmp_path):
    from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: PLC0415
    from PySide6.QtGui import QWheelEvent  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.enrichment.service import EnrichmentOutcome, PerfumeEnricher  # noqa: PLC0415
    from src.models import Shop  # noqa: PLC0415
    from src.ui.main_window import MainWindow  # noqa: PLC0415
    from src.ui.profile_compare_dialog import ProfileCompareDialog  # noqa: PLC0415
    from src.ui.shop_dialogs import PasteShopOfferDialog, SaveToShopTargetDialog, ShopEditorDialog  # noqa: PLC0415

    monkeypatch.setattr(
        PerfumeEnricher,
        "enrich_perfume",
        lambda _self, p, **_kw: EnrichmentOutcome(perfume=p, success=False, summary="stub"),
    )

    app = QApplication.instance() or QApplication([])

    # 4.2 chk_replace domyślnie False w obu dialogach sklepu + walidacja ShopEditorDialog
    s1 = Shop(id=1, name="dv44", item_count=10)
    save_dlg = SaveToShopTargetDialog([s1], active_shop_id=1)
    assert save_dlg.chk_replace.isChecked() is False
    save_dlg.close()

    paste_dlg = PasteShopOfferDialog([], [], existing_shop_count=10, shops=[s1], active_shop_id=1)
    assert paste_dlg._chk_replace.isChecked() is False
    # Zachowanie odznaczonych wierszy duplikatów przy przełączaniu opcji
    paste_dlg._text_edit.setPlainText("Dior Sauvage\nDior Sauvage\nLattafa Asad")
    paste_dlg._recompute_preview()
    assert paste_dlg._dups_table.rowCount() == 1
    paste_dlg._dups_table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    paste_dlg._chk_skip_wishlist.setChecked(True)
    app.processEvents()
    assert paste_dlg._dups_table.item(0, 0).checkState() == Qt.CheckState.Unchecked
    paste_dlg.close()

    ed = ShopEditorDialog(["dv44"])
    ed.name_edit.setText("")
    ed._on_accept()
    assert ed.result() == 0
    assert not ed._error_lbl.isHidden()
    ed.close()

    db = PerfumeDatabase(tmp_path / "ui_v2.db")
    p1 = db.add_perfume(
        Perfume(
            name="Lattafa Asad",
            user_rating=7.0,
            perfumehub_url="https://perfumehub.pl/asad",
            metrics=PerformanceMetrics(fragrantica_rating=4.3),
        )
    )
    w1 = db.add_perfume(Perfume(name="Hidden Wish Alpha", list_type="wishlist"))
    w2 = db.add_perfume(Perfume(name="Visible Wish Beta", list_type="wishlist"))
    p2_prof = db.create_profile("Kolega")
    db.add_perfume(
        Perfume(name="Gift With Link", list_type="wishlist", fragrantica_url="https://www.fragrantica.pl/perfumy/A/B-1.html"),
        profile_id=p2_prof.id,
    )
    db.add_perfume(Perfume(name="Gift No Link", list_type="wishlist"), profile_id=p2_prof.id)

    win = MainWindow(db=db)
    try:
        # 4.1 Kółko myszy bez fokusu nie zmienia oceny w DetailPanel
        win._collection_list.select_by_id(p1.id)
        app.processEvents()
        dp = win._detail_panel
        dp._rating_spin.clearFocus()
        before_val = dp._rating_spin.value()
        wheel_ev = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 120),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(dp._rating_spin, wheel_ev)
        assert dp._rating_spin.value() == before_val

        # 2.5 Edycja samych notatek ustawia last_save_included_metrics=False
        dp._notes_edit.setPlainText("Nowa notatka bez zmiany metryk")
        dp.flush_pending_edits()
        assert dp.last_save_included_metrics is False

        # 4.7 Podczas filtrowania _sort_combo pozostaje aktywne jako sortowanie widoku (QoL v20 #1: opcja „arena” odblokowana)
        win._collection_tab.search_edit.setText("asad")
        win._collection_tab.apply_filter()
        assert win._collection_tab._sort_combo.isEnabled() is True
        arena_idx = win._collection_tab._sort_combo.findData("arena")
        assert arena_idx >= 0
        assert win._collection_tab._sort_combo.model().item(arena_idx).isEnabled() is True
        win._collection_tab.clear_all_filters()
        assert win._collection_tab._sort_combo.isEnabled() is True
        assert win._collection_tab._sort_combo.model().item(arena_idx).isEnabled() is True

        # 1.12 WishlistTab.select_wishlist_perfume synchronicznie czyści filtr i zaznacza pozycję
        win._switch_page(2)
        win._wishlist_tab.show_wishlist_subtab()
        win._wishlist_tab._wl_search_edit.setText("Beta")
        win._wishlist_tab._apply_wishlist_filter()
        assert win._wishlist_tab.wishlist_list.count() == 1
        assert win._wishlist_tab.select_wishlist_perfume(w1.id) is True
        assert win._wishlist_tab.wishlist_list.current_perfume().id == w1.id
        assert w2.id is not None

        # 1.12 BulkImportTab zachowuje ręczne edycje przy zmianie listy docelowej
        win._switch_page(1)
        win._bulk_tab._input_edit.setPlainText("Dior Sauvage")
        win._bulk_tab.refresh_preview()
        win._bulk_tab._table.item(0, 0).setText("Dior Sauvage Custom")
        wl_idx = win._bulk_tab._target_combo.findData("wishlist")
        win._bulk_tab._target_combo.setCurrentIndex(wl_idx)
        assert win._bulk_tab._table.item(0, 0).text() == "Dior Sauvage Custom"

        # 4.5 ExportTab: domyślny przecinek dziesiętny w CSV + persystencja w ustawieniach
        win._switch_page(3)
        exp = win._export_tab
        assert exp.csv_decimal_comma() is True
        csv_idx = exp._fmt_combo.findData("csv")
        exp._fmt_combo.setCurrentIndex(csv_idx)
        app.processEvents()
        assert exp._csv_opts_card.isHidden() is False
        assert "7,0" in exp._last_full_text
        exp.set_csv_decimal_comma(False)
        app.processEvents()
        assert db.get_setting(f"export_csv_decimal_comma_p{db.active_profile_id}") == "0"
        assert "7.0" in exp._last_full_text

        # 1.12 ProfileCompareDialog nie zostawia starych cellWidget przy przerysowaniu (kol. 6: Akcje)
        cmp_dlg = ProfileCompareDialog(db, win._current_profile, [p2_prof], parent=win)
        assert cmp_dlg.gifts_table.rowCount() == 2
        assert cmp_dlg.gifts_table.cellWidget(0, 6) is not None
        assert cmp_dlg.gifts_table.cellWidget(0, 6).layout().count() == 2
        assert cmp_dlg.gifts_table.cellWidget(1, 6) is not None
        assert cmp_dlg.gifts_table.cellWidget(1, 6).layout().count() == 1
        # Ponowne wyrenderowanie z innym układem usuwa stare widgety
        cmp_dlg._render_gifts_tab(cmp_dlg.current_report)
        assert cmp_dlg.gifts_table.cellWidget(1, 6).layout().count() == 1
        cmp_dlg.close()

        # 1.5 Przełączenie profilu zatrzymuje kolejkę mostka Parfumo i resetuje _worker_busy
        win.parfumo_bridge.start_queue([ParfumoSyncItem(perfume_id=p1.id, profile_id=1, name="Asad", url="")])
        assert win.parfumo_bridge.is_sync_active is True
        win._worker_busy = True
        win._prepare_for_profile_change()
        assert win.parfumo_bridge.is_sync_active is False
        assert win._worker_busy is False

        # Idempotentne closeEvent (podwójne close() nie rzuca ProgrammingError)
        win.close()
        win.close()
        app.processEvents()
    finally:
        win.close()
        app.processEvents()


def test_1_5_worker_generation_guard_ignores_stale_finished(tmp_path):
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "gen_guard.db")
    p1 = db.add_perfume(Perfume(name="Guard Test", list_type="owned"))
    win = MainWindow(db=db)
    try:
        cur_gen = win.worker.generation
        stale_copy = Perfume(id=p1.id, name="Guard Test", brand="STALE_BRAND", enrichment_status="done")
        win._on_worker_finished(
            stale_copy,
            True,
            "OK",
            {"profile_id": 1, "generation": cur_gen - 1, "fetched_sources": {"Fragrantica.pl"}},
        )
        assert db.get_perfume(p1.id).brand == ""
    finally:
        win.close()
        app.processEvents()
        time.sleep(0.01)
        assert math.isfinite(1.0)
