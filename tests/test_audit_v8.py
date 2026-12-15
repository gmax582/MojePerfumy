"""Testy regresyjne dla 3. fali audytu (audit_plan_v3.md)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from src.database import PerfumeDatabase
from src.deduplicator import deduplicate_store_list
from src.enrichment.parfumo import parse_parfumo_text
from src.enrichment.scoring import _score_candidate
from src.exporter import PUBLIC_JSON_EXPORT_FIELDS, export_json, import_from_json
from src.models import Perfume, PerfumeNoteEntry, Shop, UserProfile
from src.name_cleaner import clean_perfume_line
from src.pricing import build_price_summary
from src.ranking_engine import RankingSession, RankingSessionItem
from src.ui.diagnostics_dialog import DiagnosticsDialog
from src.ui.share_card_renderer import render_collection_share_card
from src.ui.theme import DARK_PALETTE, LIGHT_PALETTE
from src.ui.wear_log_tab import WearLogTab
from src.ui.widgets.metric_widgets import LabeledProgressBar


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_public_json_export_does_not_leak_private_notes_or_sessions():
    p = Perfume(id=1, name="Sauvage", list_type="owned", user_notes="Prywatna notatka")
    shops = [Shop(id=1, name="Sklep X", notes="Kontakt prywatny sprzedawcy")]
    notes = [PerfumeNoteEntry(id=1, perfume_id=1, entry_type="start", content="Sekretna aplikacja", created_at="2026-01-01T10:00:00")]
    sessions = [
        RankingSession(
            id=1,
            notes="Prywatna uwaga sesji",
            items=[RankingSessionItem(perfume_id=1, slot_index=0, spot_label="L", rank_place=1, note="Tajna uwaga")],
        )
    ]

    raw = export_json(
        [p],
        fields=PUBLIC_JSON_EXPORT_FIELDS,
        shops=shops,
        ranking_sessions=sessions,
        perfume_notes=notes,
    )
    data = json.loads(raw)
    assert "perfume_notes" not in data
    assert "ranking_sessions" not in data
    assert data["shops"][0]["notes"] == ""
    assert "Sekretna aplikacja" not in raw
    assert "Kontakt prywatny" not in raw


def test_deduplicator_preserves_polish_concentration_differences():
    owned = [
        Perfume(id=1, name="Dior Sauvage EDT", list_type="owned"),
        Perfume(id=2, name="MFK Baccarat Rouge 540 EDP", list_type="owned"),
    ]
    report = deduplicate_store_list(
        "Dior Sauvage Woda Perfumowana 100ml 399 zł\nMFK Baccarat Rouge 540 Ekstrakt Perfum 70ml 1200 zł",
        owned,
    )
    assert len(report.kept) == 2
    assert len(report.removed) == 0


def test_name_cleaner_preserves_numbered_names_and_leading_partial_volume():
    e1 = clean_perfume_line("Gucci Rush 2 250 zł")
    assert e1 is not None
    assert e1.clean_name == "Gucci Rush 2"
    assert e1.extracted_price == "250 zł"

    e2 = clean_perfume_line("Chanel N°5 450 zł")
    assert e2 is not None
    assert "5" in e2.clean_name
    assert e2.extracted_price == "450 zł"

    e3 = clean_perfume_line("50/100ml Dior Sauvage")
    assert e3 is not None
    assert e3.clean_name == "Dior Sauvage"
    assert "50/100" in e3.extracted_volume


def test_import_from_json_filename_starting_with_bracket(tmp_path: Path):
    f = tmp_path / "[2026] backup.json"
    f.write_text(json.dumps([{"name": "Aventus"}]), encoding="utf-8")
    loaded = import_from_json(str(f))
    assert len(loaded) == 1
    assert loaded[0].name == "Aventus"


def test_scoring_strips_perfumehub_volume_and_keeps_parfumo_numbers():
    # PerfumeHub z "100 ml" powinno dostać wysoki wynik exact-match (>= 0.85)
    sc_ph = _score_candidate(
        "Dior Sauvage EDP",
        "Dior Sauvage Woda Perfumowana 100 ml",
        "https://perfumehub.pl/dior-sauvage-woda-perfumowana-100-ml",
    )
    assert sc_ph >= 0.85

    # Parfumo slug z numerem na końcu (Chanel/No-5) nie jest odrzucany jako 0.0
    sc_pf = _score_candidate(
        "Chanel No 5",
        "No 5 by Chanel",
        "https://www.parfumo.com/Perfumes/Chanel/No-5",
    )
    assert sc_pf > 0.5


def test_parfumo_text_parser_handles_scale_and_singular_bewertung():
    txt_scale = "Scent 0 10 8.4 1,234 Ratings\nLongevity 0 10 7.9 980 Ratings"
    parsed = parse_parfumo_text(txt_scale)
    assert parsed.get("parfumo_scent") == 8.4
    assert parsed.get("parfumo_longevity") == 7.9

    txt_de = "Duft 1 Bewertung\nHaltbarkeit 8.0 120 Bewertungen"
    parsed_de = parse_parfumo_text(txt_de)
    assert "parfumo_scent" not in parsed_de
    assert parsed_de.get("parfumo_longevity") == 8.0


def test_pricing_summary_uses_price_volume_fallback():
    p = Perfume(id=1, name="Test", perfumehub_url="https://perfumehub.pl/test")
    p.metrics.perfumehub_price_pln = 250.0
    p.metrics.perfumehub_volume_ml = 50.0
    p.metrics.perfumehub_price_per_100ml = None
    view = build_price_summary(p)
    assert "500.00 zł / 100 ml" in view.main_text
    assert view.tone == "accent"


def test_share_card_renderer_handles_bad_image_path_and_long_titles():
    p = Perfume(
        id=1,
        name="Bardzo Długa Nazwa Perfum Która Musi Zostać Elegancko Skrócona Wielokropkiem Na Karcie PNG",
        image_local_path="Z:\\nieistnieje\\bad\x00path.jpg",
    )
    img = render_collection_share_card([p], title="Bardzo Długi Tytuł Kolekcji Perfum", palette=LIGHT_PALETTE)
    assert not img.isNull()
    assert img.width() == 920


def test_labeled_progress_bar_styled_bg_and_wear_log_theme_and_reset(tmp_path: Path):
    bar = LabeledProgressBar("Drzewny", "10", 50, "#946519", palette=LIGHT_PALETTE, clickable=True)
    assert bar.testAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    bar.close()

    db = PerfumeDatabase(str(tmp_path / "wl.db"))
    try:
        p = db.add_perfume(Perfume(name="Test", list_type="owned"))
        assert p.id is not None
        db.add_perfume_note(p.id, "Start 1", entry_type="start", created_at="2026-05-01T10:00:00")
        db.add_perfume_note(p.id, "Start 2", entry_type="start", created_at="2026-05-02T10:00:00")

        tab = WearLogTab(lambda: [p], lambda: db.list_all_perfume_notes(), palette=DARK_PALETTE)
        tab.set_database(db)
        tab.set_palette_theme(LIGHT_PALETTE)
        assert tab._calendar._palette is LIGHT_PALETTE

        tab.refresh()
        tab._on_calendar_date_selected("2026-05-01")
        assert not tab._day_filter_lbl.isHidden()

        tab.reset_for_profile_switch()
        assert tab._day_filter_lbl.isHidden()
        assert tab._btn_clear_day.isHidden()
        tab.close()
    finally:
        db.close()


def test_diagnostics_preserves_multiline_tracebacks(tmp_path: Path):
    log_file = tmp_path / "test.log"
    log_file.write_text(
        "2026-05-01 10:00:00 [INFO] app: Start\n"
        "2026-05-01 10:01:00 [ERROR] app: Boom\n"
        "Traceback (most recent call last):\n"
        "  File 'x.py', line 1\n"
        "ValueError: bad\n"
        "2026-05-01 10:02:00 [INFO] app: After\n",
        encoding="utf-8",
    )
    dlg = DiagnosticsDialog(
        db_path=tmp_path / "app.db",
        active_profile=UserProfile(id=1, name="Test"),
        profiles_count=1,
        owned_count=0,
        wishlist_count=0,
        circuit_blocks={},
    )
    dlg._log_path = log_file
    dlg._chk_warn_only.setChecked(True)
    dlg._reload_log_view()
    txt = dlg._viewer.toPlainText()
    assert "Boom" in txt
    assert "Traceback (most recent call last):" in txt
    assert "ValueError: bad" in txt
    assert "Start" not in txt
    assert "After" not in txt
    dlg.close()
