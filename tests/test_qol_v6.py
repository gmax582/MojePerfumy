"""Testy regresyjne dla 3. fali ulepszeń Quality of Life (qol_plan_v3.md)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.database import PerfumeDatabase
from src.models import Accord, Perfume
from src.ranking_engine import HeadToHeadRecord, PerfumeRatingStats
from src.ui.arena_dialogs import HeadToHeadDialog, _PickPerfumeDialog
from src.ui.declutter_dialog import DeclutterDialog
from src.ui.layering_dialog import LayeringDialog
from src.ui.link_dialog import ManageLinksDialog
from src.ui.perfume_actions import build_perfume_context_menu
from src.ui.price_history_dialog import PriceHistoryDialog
from src.ui.theme import DARK_PALETTE, LIGHT_PALETTE, build_stylesheet
from src.ui.widgets import DraggablePerfumeList
from src.ui.widgets.notes_timeline import PerfumeNotesTimelineWidget


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_declutter_in_place_tagging_and_copy_sell_list():
    p1 = Perfume(
        id=1,
        name="Zapach A",
        brand="Brand A",
        tier="D",
        item_kind="Flakon",
        volume="100ml",
        remaining_pct=70,
        price="300 zł",
    )
    p2 = Perfume(id=2, name="Zapach B", brand="Brand B", tier="D", user_tags=["Do sprzedaży"])
    toggled: list[int] = []
    state = {2: True}

    def _toggle(pid: int) -> bool:
        toggled.append(pid)
        state[pid] = not state.get(pid, False)
        return state[pid]

    dlg = DeclutterDialog([p1, p2], on_toggle_sell_tag=_toggle)
    assert dlg._btn_copy_sell.isEnabled()
    assert "(1)" in dlg._btn_copy_sell.text()

    # In-place toggle bez zamykania okna
    dlg._on_tag_sell_clicked(1)
    assert toggled == [1]
    assert dlg.result() == 0  # nie zaakceptowano / nie zamknięto
    assert "(2)" in dlg._btn_copy_sell.text()

    txt = dlg.format_sell_list_text()
    assert "Zapach A" in txt
    assert "Zapach B" in txt
    assert "70%" in txt
    assert "zł" in txt

    # Ponowne kliknięcie odznacza tag
    dlg._on_tag_sell_clicked(1)
    assert "(1)" in dlg._btn_copy_sell.text()
    dlg.close()


def test_manage_links_smart_paste_and_live_validation():
    perfume = Perfume(id=1, name="Aventus", brand="Creed")
    dlg = ManageLinksDialog(perfume)

    # Pusty na starcie — przyciski otwierania wyłączone
    assert not dlg._btn_open_frag.isEnabled()
    assert not dlg._btn_open_parf.isEnabled()
    assert not dlg._btn_open_ph.isEnabled()
    assert dlg._validation_lbl.isHidden()

    # Auto-wklejanie rozpoznaje PerfumeHub
    cb = QApplication.clipboard()
    assert cb is not None
    cb.setText("https://perfumehub.pl/creed-aventus-woda-perfumowana")
    dlg._on_smart_paste()
    assert "perfumehub.pl" in dlg._perfumehub_edit.text()
    assert dlg._btn_open_ph.isEnabled()

    # Auto-wklejanie rozpoznaje Parfumo
    cb.setText("https://www.parfumo.com/Perfumes/Creed/Aventus")
    dlg._on_smart_paste()
    assert "parfumo.com" in dlg._parfumo_edit.text()
    assert dlg._btn_open_parf.isEnabled()

    # Nieprawidłowa domena pokazuje walidację na żywo
    dlg._frag_edit.setText("https://example.com/bad-link")
    assert not dlg._validation_lbl.isHidden()
    assert "Fragrantica" in dlg._validation_lbl.text()
    assert not dlg._btn_open_frag.isEnabled()

    dlg.close()


def test_perfume_context_menu_new_actions(tmp_path: Path):
    db = PerfumeDatabase(str(tmp_path / "ctx.db"))
    try:
        p_owned = Perfume(
            id=1,
            name="Sauvage",
            brand="Dior",
            list_type="owned",
            remaining_pct=50,
            fragrantica_url="https://www.fragrantica.pl/perfumy/Dior/Sauvage-31861.html",
        )
        p_wish = Perfume(id=2, name="Oud Wood", brand="Tom Ford", list_type="wishlist")
        lst = DraggablePerfumeList()

        layering_called: list[int] = []
        cart_called: list[int] = []
        rem_called: list[tuple[int, int | None]] = []
        toasts: list[str] = []

        menu_owned = build_perfume_context_menu(
            lst,
            db=db,
            current_profile_id=1,
            perfume=p_owned,
            list_type="owned",
            target_list=lst,
            palette=DARK_PALETTE,
            on_manage_links=lambda _: None,
            on_refresh=lambda _: None,
            on_move_list=lambda _: None,
            on_delete=lambda _: None,
            show_toast=toasts.append,
            on_open_layering=lambda p: layering_called.append(int(p.id or 0)),
            on_add_to_cart=lambda p: cart_called.append(int(p.id or 0)),
            on_set_remaining_pct=lambda p, pct: rem_called.append((int(p.id or 0), pct)),
        )
        texts_owned = [a.text() for a in menu_owned.actions()]
        assert any("layeringu" in t.casefold() for t in texts_owned)
        assert any("Poziom flakonu" in t for t in texts_owned)
        assert any("Kopiuj do schowka" in t for t in texts_owned)
        assert not any("koszyka" in t.casefold() for t in texts_owned)

        # Wyzwolenie ustawienia poziomu 25%
        rem_act = next(a for a in menu_owned.actions() if "Poziom flakonu" in a.text())
        sub_acts = rem_act.menu().actions()
        assert any("✓ 50%" in a.text() for a in sub_acts)
        act_25 = next(a for a in sub_acts if "25%" in a.text())
        act_25.trigger()
        assert rem_called == [(1, 25)]

        # Wyzwolenie kopiowania linku Fragrantica
        cp_act = next(a for a in menu_owned.actions() if "Kopiuj do schowka" in a.text())
        cp_frag = next(a for a in cp_act.menu().actions() if "Fragrantica" in a.text())
        cp_frag.trigger()
        assert "fragrantica.pl" in QApplication.clipboard().text()

        # Dla Listy Życzeń widoczny Koszyk, brak Layeringu i Poziomu flakonu
        menu_wish = build_perfume_context_menu(
            lst,
            db=db,
            current_profile_id=1,
            perfume=p_wish,
            list_type="wishlist",
            target_list=lst,
            palette=DARK_PALETTE,
            on_manage_links=lambda _: None,
            on_refresh=lambda _: None,
            on_move_list=lambda _: None,
            on_delete=lambda _: None,
            show_toast=toasts.append,
            on_open_layering=lambda p: layering_called.append(int(p.id or 0)),
            on_add_to_cart=lambda p: cart_called.append(int(p.id or 0)),
            on_set_remaining_pct=lambda p, pct: rem_called.append((int(p.id or 0), pct)),
        )
        texts_wish = [a.text() for a in menu_wish.actions()]
        assert any("koszyka" in t.casefold() for t in texts_wish)
        assert not any("layeringu" in t.casefold() for t in texts_wish)
        cart_act = next(a for a in menu_wish.actions() if "koszyka" in a.text().casefold())
        cart_act.trigger()
        assert cart_called == [2]
    finally:
        db.close()


def test_notes_timeline_presets_filter_and_copy(tmp_path: Path):
    db = PerfumeDatabase(str(tmp_path / "notes.db"))
    try:
        added = db.add_perfume(Perfume(name="Testowe", list_type="owned"))
        w = PerfumeNotesTimelineWidget()
        w.set_database(db)
        w.set_context(added.id)

        # Dodaj start + szybki preset projekcji + szybki preset wygaśnięcia
        w._on_log_start_clicked()
        w._on_quick_preset_clicked("projection", "Mocna, wyraźna projekcja")
        w._on_quick_preset_clicked("fade", "Zapach wygasł / niewyczuwalny")

        assert len(w._entries) == 3
        full_txt = w.format_timeline_text()
        assert "Mocna, wyraźna projekcja" in full_txt
        assert "Zapach wygasł" in full_txt

        # Filtr na samą fazę 'projection'
        idx = w._filter_combo.findData("projection")
        assert idx >= 0
        w._filter_combo.setCurrentIndex(idx)
        filtered_txt = w.format_timeline_text()
        assert "Mocna, wyraźna projekcja" in filtered_txt
        assert "Zapach wygasł" not in filtered_txt

        w._on_copy_timeline()
        assert "Mocna, wyraźna projekcja" in QApplication.clipboard().text()
        w.close()
    finally:
        db.close()


def test_price_history_dialog_table_and_copy():
    rows = [
        {"price_pln": 420.0, "volume_ml": 100.0, "per_100ml": 420.0, "recorded_at": "2026-01-10T10:00:00"},
        {"price_pln": 380.0, "volume_ml": 100.0, "per_100ml": 380.0, "recorded_at": "2026-02-10T12:30:00"},
    ]
    dlg = PriceHistoryDialog("Dior Homme Intense", rows)
    assert dlg._table.rowCount() == 2
    # Najnowszy odczyt u góry -> spadek -40.00 zł
    assert "10.02.2026" in dlg._table.item(0, 0).text()
    assert "-40.00 zł" in dlg._table.item(0, 4).text()

    md = dlg.format_table_text()
    assert "Dior Homme Intense" in md
    assert "380.00 zł" in md
    assert "420.00 zł" in md

    dlg._on_copy()
    assert "380.00 zł" in QApplication.clipboard().text()
    dlg.close()


def test_arena_pick_filters_and_h2h_rematch():
    p1 = Perfume(id=1, name="Alpha", list_type="owned")
    p2 = Perfume(id=2, name="Beta", list_type="owned")
    p3 = Perfume(id=3, name="Gamma", list_type="owned")
    stats = {
        1: PerfumeRatingStats(perfume_id=1, mu=1.0, sigma=1.0, display_score=750, sessions_count=3),
        2: PerfumeRatingStats(perfume_id=2, mu=2.0, sigma=1.0, display_score=890, sessions_count=1),
        3: PerfumeRatingStats(perfume_id=3, mu=0.0, sigma=3.0, display_score=500, sessions_count=0),
    }

    pick = _PickPerfumeDialog([p1, p2, p3], stats)
    assert pick._list.count() == 3

    # Tylko nieprzetestowane -> tylko Gamma (id=3)
    pick._chk_untested.setChecked(True)
    assert pick._list.count() == 1
    assert "Gamma" in pick._list.item(0).text()

    # Wyłącz filtr i posortuj po najwyższym wyniku -> Beta (890) pierwsza
    pick._chk_untested.setChecked(False)
    idx_hi = pick._sort_combo.findData("highest_score")
    pick._sort_combo.setCurrentIndex(idx_hi)
    assert "Beta" in pick._list.item(0).text()
    pick.close()

    # H2H rewanż
    recs = [HeadToHeadRecord(opponent_id=2, wins=1, losses=2, ties=0)]
    h2h = HeadToHeadDialog("Alpha", recs, {1: p1, 2: p2})
    assert h2h._btn_rematch.isEnabled()
    h2h._on_rematch()
    assert h2h.rematch_opponent_id == 2
    h2h.close()


def test_layering_dialog_base_switch_and_full_bottle_filter():
    p_base = Perfume(
        id=1, name="Base EDP", item_kind="Flakon", volume="100ml", accords=[Accord(name="drzewny", percentage=80.0)]
    )
    p_full = Perfume(
        id=2,
        name="Partner Flakon",
        item_kind="Flakon",
        volume="50ml",
        accords=[Accord(name="drzewny", percentage=70.0)],
    )
    p_sample = Perfume(
        id=3,
        name="Partner Próbka",
        item_kind="Próbka",
        volume="2ml",
        accords=[Accord(name="drzewny", percentage=95.0)],
    )

    dlg = LayeringDialog(p_base, [p_base, p_full, p_sample])
    assert dlg._base_combo.count() == 3

    # Włącz filtr „Tylko pełne flakony” — próbka nie powinna trafić do wyników
    dlg._chk_full_bottles.setChecked(True)
    # W layout kart powinien zostać tylko 1 partner (Partner Flakon) + stretch
    assert dlg._cards_box.count() == 2

    # Przełącz bazę na Partner Flakon
    dlg._switch_base_to(p_full)
    assert dlg._base.id == 2
    assert "Partner Flakon" in dlg.windowTitle()
    dlg.close()


def test_theme_radiobutton_styles_in_light_and_dark():
    for pal in (DARK_PALETTE, LIGHT_PALETTE):
        qss = build_stylesheet(pal)
        assert "QRadioButton::indicator" in qss
        assert "QRadioButton::indicator:checked" in qss
        assert pal.border_strong in qss
        assert pal.accent in qss
