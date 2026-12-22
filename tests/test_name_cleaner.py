"""Testy czyszczenia dziwnie sformatowanych nazw perfum."""

import pytest

from src.name_cleaner import clean_perfume_line, parse_perfume_list


@pytest.mark.parametrize(
    "raw,expected_name,expected_vol,expected_kind",
    [
        ("Lattafa Asad (1ml)", "Lattafa Asad", "1ml", ""),
        ("1. Lattafa Asad", "Lattafa Asad", "", ""),
        ("01) Lattafa Asad (2 ml) - odlewka 12 zł", "Lattafa Asad", "2ml", "Odlewka"),
        ("• Dior Sauvage EDP 100ml [tester] - 389,00 zł", "Dior Sauvage EDP", "100ml", "Tester"),
        ("#12 Lattafa Khamrah woda perfumowana dla mężczyzn 100 ml", "Lattafa Khamrah", "100ml", ""),
        ("🔥 3. Afnan 9pm (próbka 1,5ml) - 9zł", "Afnan 9pm", "1.5ml", "Próbka"),
        ("[x] Jean Paul Gaultier - Le Male Le Parfum 125ml flakon", "Jean Paul Gaultier Le Male Le Parfum", "125ml", "Flakon"),
        ("LATTAFA ASAD 100ML", "Lattafa Asad", "100ml", ""),
        ("Chanel No 5 (50/100ml ubytek)", "Chanel No 5", "50/100ml", ""),
        ("Maison Francis Kurkdjian Baccarat Rouge 540 Extrait (2ml decant) $15", "Maison Francis Kurkdjian Baccarat Rouge 540 Extrait", "2ml", "Odlewka"),
        ("2/15 Versace Pour Homme 100 ml bez korka", "Versace Pour Homme", "100ml", ""),
        ("Nr 4: Parfums de Marly Layton 3.4 fl. oz. BNIB", "Parfums de Marly Layton", "3.4fl.oz", ""),
        # Ochrona prawdziwych nazw ze słowami "Original" / "Now", cen z tysiącami oraz liczb-nazw (212, No 5)
        ("5. Creed Original Vetiver (2ml) - 100% oryginał", "Creed Original Vetiver", "2ml", ""),
        ("Creed Original Santal 100ml", "Creed Original Santal", "100ml", ""),
        ("Rave Now 100ml", "Rave Now", "100ml", ""),
        ("Dior Sauvage | (EDT) (100ml)", "Dior Sauvage EDT", "100ml", ""),
        ("45. Nina Ricci Luna Blossom (2017 premierowy) - 3zł/ml", "Nina Ricci Luna Blossom", "", ""),
        ("46. Nina Ricci Rouge (2019 - premierowy) - 2,50zł/ml", "Nina Ricci Rouge", "", ""),
        ("Creed Aventus (stary batch unikat) [bez pudełka] - 10zł/ml", "Creed Aventus", "", ""),
        ("Creed Aventus 100ml - 1 250 zł", "Creed Aventus", "100ml", ""),
        ("Chanel No 5 120 zł", "Chanel No 5", "", ""),
        ("212 - Carolina Herrera 100ml", "212 Carolina Herrera", "100ml", ""),
    ],
)
def test_clean_perfume_line_variants(raw, expected_name, expected_vol, expected_kind):
    entry = clean_perfume_line(raw)
    assert entry is not None
    assert entry.clean_name == expected_name
    assert entry.extracted_volume == expected_vol
    assert entry.extracted_kind == expected_kind


def test_parse_perfume_list_ignores_headers_and_blanks():
    raw = """
    Moja kolekcja:

    1. Lattafa Asad (1ml)
    2. Dior Sauvage
    ---
    Odlewki:
    • Lattafa Khamrah (5ml)
    """
    entries = parse_perfume_list(raw)
    assert [e.clean_name for e in entries] == ["Lattafa Asad", "Dior Sauvage", "Lattafa Khamrah"]


def test_parse_semicolon_single_line():
    raw = "Lattafa Asad (1ml); Dior Sauvage 100ml; Afnan 9pm (2ml)"
    entries = parse_perfume_list(raw)
    assert [e.clean_name for e in entries] == ["Lattafa Asad", "Dior Sauvage", "Afnan 9pm"]

    two = parse_perfume_list("Lattafa Asad; Dior Sauvage")
    assert [e.clean_name for e in two] == ["Lattafa Asad", "Dior Sauvage"]
