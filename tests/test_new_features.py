"""Testy nowych funkcjonalności: F4 (akcje zbiorcze), F5 (wykluczenia, Dzień/Noc, radar luk) i F7 (porównanie profili)."""

from __future__ import annotations

import pytest

from src.collection_filter import filter_perfumes, parse_search_query
from src.database import PerfumeDatabase
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes, UserProfile
from src.profile_compare import compare_profiles, format_gift_wishlist_text


def _make_perfume(
    name: str,
    *,
    brand: str = "",
    list_type: str = "owned",
    tier: str = "",
    user_rating: float = 0.0,
    user_notes: str = "",
    item_kind: str = "",
    volume: str = "",
    perfumer: str = "",
    accords: list[tuple[str, float]] | None = None,
    notes_base: list[str] | None = None,
    notes_top: list[str] | None = None,
    seasons: dict[str, float] | None = None,
    time_of_day: dict[str, float] | None = None,
    signature_materials: list[str] | None = None,
    fragrantica_url: str = "",
) -> Perfume:
    return Perfume(
        name=name,
        brand=brand,
        list_type=list_type,
        tier=tier,
        user_rating=user_rating,
        user_notes=user_notes,
        item_kind=item_kind,
        volume=volume,
        perfumer=perfumer,
        accords=[Accord(name=n, percentage=pct) for n, pct in (accords or [])],
        notes=PerfumeNotes(top=list(notes_top or []), base=list(notes_base or [])),
        metrics=PerformanceMetrics(
            seasons=dict(seasons or {}),
            time_of_day=dict(time_of_day or {}),
        ),
        signature_materials=list(signature_materials or []),
        fragrantica_url=fragrantica_url,
        enrichment_status="done" if accords or notes_base else "pending",
    )


# ------------------------------------------------------------------
# F5: Wykluczanie słów (-oud), filtr Dzień/Noc i signature_materials
# ------------------------------------------------------------------
def test_f5_parse_search_query_and_exclusions():
    inc, exc = parse_search_query("  Wanilia Zima -Oud -Róża -  ")
    assert inc == ["wanilia", "zima"]
    assert exc == ["oud", "roza"]

    p_van = _make_perfume(
        "Vanilla Dream",
        notes_base=["Wanilia", "Bursztyn"],
        seasons={"winter": 85.0},
        time_of_day={"night": 82.0, "day": 30.0},
        signature_materials=["Ambroxan"],
    )
    p_oud = _make_perfume(
        "Oud Vanilla",
        notes_base=["Wanilia", "Oud", "Róża"],
        seasons={"winter": 90.0},
        time_of_day={"night": 90.0, "day": 20.0},
    )
    p_fresh = _make_perfume(
        "Citrus Breeze",
        notes_top=["Bergamotka", "Cytryna"],
        seasons={"summer": 92.0, "spring": 70.0},
        time_of_day={"day": 90.0, "night": 25.0},
    )
    items = [p_van, p_oud, p_fresh]

    # Wyszukiwanie z wykluczeniem (-oud) i polskimi znakami (-róża / -roza)
    res_no_oud = filter_perfumes(items, query="wanilia -oud")
    assert [p.name for p in res_no_oud] == ["Vanilla Dream"]

    res_no_rose = filter_perfumes(items, query="-roza")
    assert [p.name for p in res_no_rose] == ["Vanilla Dream", "Citrus Breeze"]

    # Samo '-' bez słowa jest ignorowane (nie wyklucza wszystkiego)
    assert len(filter_perfumes(items, query="-")) == 3

    # signature_materials jest indeksowane w wyszukiwarce
    assert [p.name for p in filter_perfumes(items, query="ambroxan")] == ["Vanilla Dream"]

    # Filtr Dzień / Noc + pora roku
    assert [p.name for p in filter_perfumes(items, time_of_day_f="day")] == ["Citrus Breeze"]
    assert [p.name for p in filter_perfumes(items, time_of_day_f="night")] == ["Vanilla Dream", "Oud Vanilla"]
    assert [p.name for p in filter_perfumes(items, season_f="winter", time_of_day_f="night", query="-oud")] == [
        "Vanilla Dream"
    ]


# ------------------------------------------------------------------
# F4: Operacje zbiorcze w SQLite (izolacja profili, atomowe reindeksowanie)
# ------------------------------------------------------------------
def test_f4_database_bulk_operations_and_isolation():
    with PerfumeDatabase(":memory:") as db:
        p1 = db.add_perfume(_make_perfume("Alpha", user_notes="Prywatna 1", user_rating=9.0))
        p2 = db.add_perfume(_make_perfume("Beta", user_notes="Prywatna 2"))
        p3 = db.add_perfume(_make_perfume("Gamma"))
        assert p1.id is not None and p2.id is not None and p3.id is not None

        kasia = db.create_profile("Kasia")
        assert kasia.id is not None
        k_item = db.add_perfume(_make_perfume("Kasia Only", tier="D"), profile_id=kasia.id)
        assert k_item.id is not None

        # Zbiorcza aktualizacja pól + izolacja (ID z profilu Kasi musi zostać zignorowane!)
        updated = db.bulk_update_user_fields(
            [p1.id, p2.id, k_item.id],
            tier="S",
            item_kind="Odlewka",
            volume="5ml",
            add_tag="Zima",
        )
        assert updated == 2
        assert db.get_perfume(p1.id).tier == "S"
        assert db.get_perfume(p2.id).item_kind == "Odlewka"
        assert db.get_perfume(p2.id).volume == "5ml"
        assert db.get_perfume(p1.id).user_tags == ["Zima"]
        assert db.get_perfume(p3.id).tier == ""
        assert db.get_perfume(k_item.id, profile_id=kasia.id).tier == "D"

        # Dodanie duplikatu tagu (case-insensitive) i usunięcie tagu
        db.bulk_update_user_fields([p1.id, p2.id], add_tag="zima")
        assert db.get_perfume(p1.id).user_tags == ["Zima"]
        db.bulk_update_user_fields([p1.id, p2.id], remove_tag="ZIMA")
        assert db.get_perfume(p1.id).user_tags == []

        # Zbiorcze kopiowanie do innego profilu (czyści prywatne pola)
        clones = db.bulk_copy_perfumes_to_profile([p1.id, p2.id], kasia.id, target_list_type="wishlist")
        assert len(clones) == 2
        kasia_wl = db.list_perfumes("wishlist", profile_id=kasia.id)
        assert [p.name for p in kasia_wl] == ["Alpha", "Beta"]
        assert kasia_wl[0].user_notes == ""
        assert kasia_wl[0].user_rating == 0.0
        assert kasia_wl[0].tier == ""

        # Zbiorcze przenoszenie między listami z zachowaniem kolejności i reindeksacją
        moved = db.bulk_move_to_list([p1.id, p3.id], "wishlist")
        assert moved == 2
        owned_after = db.list_perfumes("owned")
        wl_after = db.list_perfumes("wishlist")
        assert [(p.name, p.rank_position) for p in owned_after] == [("Beta", 0)]
        assert [(p.name, p.rank_position) for p in wl_after] == [("Alpha", 0), ("Gamma", 1)]

        # Zbiorcze usuwanie z atomową reindeksacją
        deleted = db.bulk_delete_perfumes([p1.id])
        assert deleted == 1
        wl_final = db.list_perfumes("wishlist")
        assert [(p.name, p.rank_position) for p in wl_final] == [("Gamma", 0)]


# ------------------------------------------------------------------
# F7: Silnik porównywania dwóch profili domowników
# ------------------------------------------------------------------
def test_f7_compare_profiles_engine():
    prof_a = UserProfile(id=1, name="Kuba")
    prof_b = UserProfile(id=2, name="Kasia")

    my_owned = [
        _make_perfume(
            "Dior Sauvage EDP",
            brand="Dior",
            tier="A",
            user_rating=8.5,
            accords=[("świeży korzenny", 100), ("ambrowy", 80), ("cytrusowy", 65)],
            notes_base=["Ambroksan", "Wanilia"],
        ),
        _make_perfume(
            "Lattafa Asad",
            brand="Lattafa",
            tier="S",
            user_rating=9.2,
            accords=[("ciepły korzenny", 100), ("ambrowy", 95), ("waniliowy", 85)],
            notes_base=["Wanilia", "Bursztyn", "Benzoes"],
        ),
    ]
    my_wishlist = [
        _make_perfume("Parfums de Marly Layton", list_type="wishlist"),
    ]
    other_owned = [
        _make_perfume(
            "Christian Dior Sauvage Eau de Parfum",
            brand="Christian Dior",
            tier="S",
            user_rating=9.0,
            accords=[("świeży korzenny", 100), ("ambrowy", 80)],
            notes_base=["Ambroksan"],
        ),
        _make_perfume(
            "PDM Layton",
            brand="Parfums de Marly",
            tier="A",
            user_rating=8.8,
            accords=[("waniliowy", 90), ("ciepły korzenny", 85), ("ambrowy", 70)],
            notes_base=["Wanilia", "Kardamon"],
        ),
        _make_perfume(
            "MFK Grand Soir",
            brand="Maison Francis Kurkdjian",
            tier="S",
            user_rating=9.5,
            accords=[("ambrowy", 100), ("waniliowy", 95), ("ciepły korzenny", 60)],
            notes_base=["Wanilia", "Bursztyn", "Benzoes"],
        ),
        _make_perfume(
            "Davidoff Cool Water",
            brand="Davidoff",
            accords=[("wodny", 100), ("ozonowy", 85)],
            notes_top=["Mięta", "Woda morska"],
        ),
    ]
    other_wishlist = [
        _make_perfume(
            "YSL Libre",
            list_type="wishlist",
            item_kind="Flakon",
            volume="50ml",
            tier="S",
            fragrantica_url="https://www.fragrantica.pl/perfumy/Yves-Saint-Laurent/Libre-56077.html",
        ),
        _make_perfume("Lattafa Asad", list_type="wishlist"),
    ]

    report = compare_profiles(prof_a, my_owned, my_wishlist, prof_b, other_owned, other_wishlist)

    # Wspólne perfumy (wykrycie aliasu Christian Dior + EDP == Eau de Parfum)
    assert len(report.shared_owned) == 1
    assert report.shared_owned[0].mine.name == "Dior Sauvage EDP"
    assert report.shared_owned[0].other.name == "Christian Dior Sauvage Eau de Parfum"

    # Moja Lista Życzeń u drugiego profilu (alias PDM == Parfums de Marly)
    assert len(report.my_wishlist_they_own) == 1
    assert report.my_wishlist_they_own[0].other.name == "PDM Layton"

    # Zgodność gustu oparta na akordach
    assert report.taste_overlap_pct is not None
    assert 0.0 < report.taste_overlap_pct <= 100.0
    assert report.taste_overlap_basis == "accords"
    assert len(report.shared_accords) >= 2

    # Rekomendacje: Grand Soir i Layton wyżej niż Cool Water; brak wspólnego Sauvage
    rec_names = [r.perfume.name for r in report.recommendations_to_try]
    assert "Christian Dior Sauvage Eau de Parfum" not in rec_names
    assert rec_names.index("MFK Grand Soir") < rec_names.index("Davidoff Cool Water")
    layton_rec = next(r for r in report.recommendations_to_try if r.perfume.name == "PDM Layton")
    assert layton_rec.already_on_my_wishlist is True
    grand_rec = next(r for r in report.recommendations_to_try if r.perfume.name == "MFK Grand Soir")
    assert grand_rec.already_on_my_wishlist is False
    assert grand_rec.matched_accords
    assert grand_rec.matched_notes

    # Pomysły na prezent (Lista Życzeń Kasi)
    assert len(report.other_wishlist_gifts) == 2
    assert report.other_wishlist_gifts[0].perfume.name == "YSL Libre"
    assert report.other_wishlist_gifts[0].i_own_it is False
    assert report.other_wishlist_gifts[1].perfume.name == "Lattafa Asad"
    assert report.other_wishlist_gifts[1].i_own_it is True

    gift_txt = format_gift_wishlist_text("Kasia", report.other_wishlist_gifts)
    assert "1. YSL Libre" in gift_txt
    assert "Flakon · 50ml · Tier S" in gift_txt
    assert "[mam w kolekcji]" in gift_txt


# ------------------------------------------------------------------
# GUI testy: F4 (multi-select + BatchActionBar), F5 (radar + nuty + nosy), F7 (dialog + PIN)
# ------------------------------------------------------------------
def test_gui_f4_multiselect_batch_bar_and_f5_radar_filters():
    PySide6 = pytest.importorskip("PySide6")
    assert PySide6 is not None
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(":memory:")
    p1 = db.add_perfume(
        _make_perfume(
            "Winter Night King",
            brand="Maison A",
            perfumer="Olivier Polge, Dominique Ropion",
            notes_base=["Wanilia", "Ambra"],
            seasons={"winter": 90.0, "autumn": 75.0},
            time_of_day={"night": 88.0, "day": 30.0},
            user_notes="Notatka prywatna",
        )
    )
    p2 = db.add_perfume(
        _make_perfume(
            "Summer Day Fresh",
            brand="Maison B",
            perfumer="Dominique Ropion",
            notes_top=["Bergamotka", "Cytryna"],
            seasons={"summer": 95.0, "spring": 70.0},
            time_of_day={"day": 92.0, "night": 20.0},
        )
    )
    p3 = db.add_perfume(
        _make_perfume(
            "Winter Oud Bomb",
            brand="Maison C",
            notes_base=["Wanilia", "Oud"],
            seasons={"winter": 92.0},
            time_of_day={"night": 90.0, "day": 15.0},
        )
    )
    kasia = db.create_profile("Kasia")
    assert p1.id is not None and p2.id is not None and p3.id is not None and kasia.id is not None

    win = MainWindow(db=db)
    try:
        app.processEvents()

        # --- F5: Radar luk (4x2), klik kafelka i wykluczenia w search_edit ---
        win._switch_page(4)
        app.processEvents()
        assert len(win._stats_tab._radar_buttons) == 8
        assert "2 szt." in win._stats_tab._radar_buttons[("winter", "night")].text()
        assert "⚠ Luka" in win._stats_tab._radar_buttons[("summer", "night")].text()
        assert "1 szt." in win._stats_tab._radar_buttons[("summer", "day")].text()

        # Kliknięcie kafelka (winter, night) przenosi na Kolekcję i ustawia oba filtry
        win._stats_tab._radar_buttons[("winter", "night")].click()
        app.processEvents()
        assert win._pages.currentIndex() == 0
        assert win._season_filter.currentData() == "winter"
        assert win._time_filter.currentData() == "night"
        assert win._collection_list.count() == 2

        # Dołożenie wykluczenia '-oud' zostawia tylko Winter Night King
        win._search_edit.setText("-oud")
        win._apply_collection_filter()
        assert win._collection_list.count() == 1
        assert win._collection_list.item(0).data(256 + 10).name == "Winter Night King"

        # Kliknięcie perfumiarza z Statystyk filtruje po nosie
        win._stats_tab.filterRequested.emit("query", "Dominique Ropion")
        app.processEvents()
        assert win._collection_list.count() == 2

        win._clear_all_filters()
        assert win._time_filter.currentIndex() == 0
        assert win._collection_list.count() == 3

        # --- F4: Multi-select + kontekstowy BatchActionBar ---
        bar = win._collection_tab.batch_bar
        assert bar.isHidden() is True

        # Zaznaczamy 2 pozycje
        win._collection_list.item(0).setSelected(True)
        win._collection_list.item(1).setSelected(True)
        app.processEvents()
        assert win._collection_list.selected_count() == 2
        assert bar.isHidden() is False
        assert "2" in bar._count_lbl.text()

        # Zbiorcze ustawienie Tieru A i tagu "Wieczór"
        bar.setTierRequested.emit("A")
        app.processEvents()
        assert db.get_perfume(p1.id).tier == "A"
        assert db.get_perfume(p2.id).tier == "A"
        assert db.get_perfume(p3.id).tier == ""
        assert bar.isHidden() is False  # po edycji zbiorczej wielokrotne zaznaczenie pozostaje aktywne
        assert win._collection_list.selected_count() == 2

        # Zbiorcze kopiowanie do profilu Kasi (bez prywatnych notatek)
        win._collection_list.clearSelection()
        win._collection_list.item(0).setSelected(True)
        win._collection_list.item(2).setSelected(True)
        app.processEvents()
        bar.copyToProfileRequested.emit(kasia.id, "owned")
        app.processEvents()
        kasia_owned = db.list_perfumes("owned", profile_id=kasia.id)
        assert [p.name for p in kasia_owned] == ["Winter Night King", "Winter Oud Bomb"]
        assert kasia_owned[0].user_notes == ""

        # Zwijanie wielokrotnego zaznaczenia z powrotem do 1 pozycji ukrywa pasek
        win._collection_list.clear_multi_selection()
        app.processEvents()
        assert win._collection_list.selected_count() == 1
        assert bar.isHidden() is True

        # Zbiorcze przeniesienie 2 pozycji na Listę Życzeń
        win._collection_list.clearSelection()
        win._collection_list.item(0).setSelected(True)
        win._collection_list.item(1).setSelected(True)
        app.processEvents()
        assert win._collection_list.selected_count() == 2
        bar.moveListRequested.emit()
        app.processEvents()
        assert win._collection_list.count() == 1
        assert win._wishlist_tab.wishlist_list.count() == 2

        # Pojedyncza zmiana kolejności (move_selected_to) nadal działa przy ExtendedSelection
        wl_list = win._wishlist_tab.wishlist_list
        wl_list.clearSelection()
        wl_list.setCurrentRow(1)
        assert wl_list.move_selected_to(0) is True
        assert wl_list.current_perfume().name == "Summer Day Fresh"

        # Zbiorcze usuwanie z Listy Życzeń
        wl_list.item(0).setSelected(True)
        wl_list.item(1).setSelected(True)
        app.processEvents()
        assert win._wishlist_tab.batch_bar.isHidden() is False
        win._on_batch_delete("wishlist", confirm=False)
        app.processEvents()
        assert win._wishlist_tab.wishlist_list.count() == 0
        assert win._wishlist_tab.batch_bar.isHidden() is True
    finally:
        win.close()
        app.processEvents()


def test_gui_f7_profile_compare_dialog_and_pin_guard():
    PySide6 = pytest.importorskip("PySide6")
    assert PySide6 is not None
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415
    from src.ui.profile_compare_dialog import ProfileCompareDialog  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(":memory:")
    db.add_perfume(
        _make_perfume(
            "Dior Sauvage EDP",
            accords=[("ambrowy", 90), ("świeży korzenny", 85)],
            notes_base=["Ambroksan"],
        )
    )
    ania = db.create_profile("Ania", avatar_icon="🌸")
    sekret = db.create_profile("Sekret", pin="7777", pin_hint="Siódemki")
    assert ania.id is not None and sekret.id is not None

    db.add_perfume(
        _make_perfume(
            "Christian Dior Sauvage Eau de Parfum",
            accords=[("ambrowy", 90)],
        ),
        profile_id=ania.id,
    )
    rec_perf = db.add_perfume(
        _make_perfume(
            "MFK Grand Soir",
            accords=[("ambrowy", 100)],
            notes_base=["Ambroksan", "Wanilia"],
            user_notes="Prywatna notatka Ani",
            user_rating=9.5,
        ),
        profile_id=ania.id,
    )
    db.add_perfume(_make_perfume("YSL Libre", list_type="wishlist"), profile_id=ania.id)
    db.add_perfume(_make_perfume("Tajny Zapach"), profile_id=sekret.id)

    win = MainWindow(db=db)
    try:
        # 1. Porównanie z niechronionym profilem Ani
        dlg = ProfileCompareDialog(
            db,
            win._current_profile,
            [ania, sekret],
            initial_other_id=ania.id,
            palette=win._palette,
            parent=win,
        )
        dlg.addToMyWishlistRequested.connect(win._on_compare_add_to_wishlist)
        assert dlg.is_locked_view_active() is False
        assert dlg.current_report is not None
        assert dlg.shared_table.rowCount() == 1
        assert dlg.recommendations_table.rowCount() == 1
        assert dlg.gifts_table.rowCount() == 1

        # Dodanie rekomendacji do mojej Listy Życzeń kopiuje zapach bez prywatnych pól Ani
        dlg.addToMyWishlistRequested.emit(rec_perf)
        app.processEvents()
        my_wl = db.list_perfumes("wishlist", profile_id=win._current_profile.id)
        assert len(my_wl) == 1
        assert my_wl[0].name == "MFK Grand Soir"
        assert my_wl[0].user_notes == ""
        assert my_wl[0].user_rating == 0.0
        dlg.close()

        # 2. Profil chroniony PIN-em NIE ujawnia danych bez odblokowania
        locked_dlg = ProfileCompareDialog(
            db,
            win._current_profile,
            [sekret],
            initial_other_id=sekret.id,
            palette=win._palette,
            parent=win,
        )
        assert locked_dlg.is_locked_view_active() is True
        assert locked_dlg.current_report is None
        locked_dlg.close()

        # 3. Po przekazaniu odblokowanego ID raport wczytuje się poprawnie
        unlocked_dlg = ProfileCompareDialog(
            db,
            win._current_profile,
            [sekret],
            initial_other_id=sekret.id,
            unlocked_profile_ids={sekret.id},
            palette=win._palette,
            parent=win,
        )
        assert unlocked_dlg.is_locked_view_active() is False
        assert unlocked_dlg.current_report is not None
        assert unlocked_dlg.recommendations_table.rowCount() == 1
        unlocked_dlg.close()
    finally:
        win.close()
        app.processEvents()
