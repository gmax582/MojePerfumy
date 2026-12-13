"""Testy silnika usuwania duplikatów ze sklepu z ochroną flankerów."""

from src.deduplicator import PerfumeMatchIndex, compare_perfume_names, deduplicate_store_list
from src.models import Perfume


def test_exact_and_reordered_matches():
    assert compare_perfume_names("Lattafa Asad", "Lattafa Asad")[0] is True
    assert compare_perfume_names("Lattafa Asad", "Asad Lattafa Perfumes")[0] is True
    assert compare_perfume_names("Dior Sauvage", "Christian Dior Sauvage")[0] is True
    assert compare_perfume_names("YSL Y", "Yves Saint Laurent Y")[0] is True
    assert compare_perfume_names("JPG Le Male", "Jean Paul Gaultier Le Male")[0] is True
    assert compare_perfume_names("Armaf CDNIM", "Armaf Club de Nuit Intense Man")[0] is True
    # Literówka
    assert compare_perfume_names("Latafa Asad", "Lattafa Asad")[0] is True


def test_flankers_are_protected_in_smart_mode():
    # Różne flankery NIE mogą być uznane za duplikaty!
    assert compare_perfume_names("Lattafa Asad", "Lattafa Asad Bourbon", mode="smart")[0] is False
    assert compare_perfume_names("Lattafa Asad", "Lattafa Asad Zanzibar", mode="smart")[0] is False
    assert compare_perfume_names("Lattafa Asad", "Lattafa Asad Elixir", mode="smart")[0] is False
    assert compare_perfume_names("Lattafa Khamrah", "Lattafa Khamrah Qahwa", mode="smart")[0] is False
    assert compare_perfume_names("Dior Sauvage", "Dior Sauvage Elixir", mode="smart")[0] is False
    assert compare_perfume_names("Dior Sauvage EDT", "Dior Sauvage EDP", mode="smart")[0] is False
    assert compare_perfume_names("Armani Stronger With You", "Armani Stronger With You Intensely", mode="smart")[0] is False
    # Regresja 1.3: Extrait musi być chroniony przed złączeniem z wersją bazową!
    assert compare_perfume_names("MFK Baccarat Rouge 540", "MFK Baccarat Rouge 540 Extrait", mode="smart")[0] is False
    assert compare_perfume_names("MFK Baccarat Rouge 540 Extrait", "Maison Francis Kurkdjian Baccarat Rouge 540 Extrait de Parfum")[0] is True
    # Ochrona nazw miast (YSL Paris, Nicolai New York)
    assert compare_perfume_names("YSL Paris", "YSL Libre", mode="smart")[0] is False
    assert compare_perfume_names("Nicolai New York Intense", "Nicolai Amber Intense", mode="smart")[0] is False


def test_match_index_incremental_add_and_id_lookup():
    idx = PerfumeMatchIndex([Perfume(id=42, name="Lattafa Asad")])
    hit = idx.find_match_with_id("Asad Lattafa Perfumes")
    assert hit is not None
    assert hit[0] == 42
    idx.add("Afnan 9pm", perfume_id=99)
    hit2 = idx.find_match_with_id("Afnan 9pm")
    assert hit2 is not None
    assert hit2[0] == 99


def test_deduplicate_store_list_removes_owned_and_internal_keeps_flankers():
    owned = [
        Perfume(id=1, name="Lattafa Asad", brand="Lattafa Perfumes", official_name="Asad"),
        Perfume(id=2, name="Dior Sauvage", brand="Dior", official_name="Sauvage"),
    ]
    wishlist = [
        Perfume(id=3, name="Parfums de Marly Layton", list_type="wishlist"),
    ]
    store_text = """
    1. Lattafa Asad (2ml) - 12 zł
    2. Asad Lattafa Perfumes 100ml flakon - 99 zł
    3. Lattafa Asad Bourbon (2ml) - 14 zł
    4. Christian Dior - Sauvage (5ml odlewka)
    5. Dior Sauvage Elixir (1ml)
    6. PDM Layton 5ml
    7. Lattafa Khamrah Qahwa (5ml) - 18 zł
    8. Lattafa Khamrah Qahwa 100ml - 129 zł
    """

    report = deduplicate_store_list(
        store_text,
        owned,
        wishlist_perfumes=wishlist,
        remove_wishlist_duplicates=True,
        remove_internal_duplicates=True,
        mode="smart",
    )

    kept_names = [e.clean_name for e in report.kept]
    assert kept_names == [
        "Lattafa Asad Bourbon",
        "Dior Sauvage Elixir",
        "Lattafa Khamrah Qahwa",
    ]
    assert report.removed_owned_count == 3  # dwa Asady + Christian Dior Sauvage
    assert report.removed_wishlist_count == 1  # PDM Layton
    assert report.removed_internal_count == 1  # drugi Khamrah Qahwa
