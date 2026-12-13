"""Wspólne definicje opcji filtrów (pora roku, pora dnia, płeć) dla zakładek i dialogów UI."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtWidgets import QComboBox

SEASON_FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Zima", "winter"),
    ("Wiosna", "spring"),
    ("Lato", "summer"),
    ("Jesień", "autumn"),
)

TIME_OF_DAY_FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("☀ Dzień", "day"),
    ("🌙 Noc / Wieczór", "night"),
)

GENDER_FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Męski", "male"),
    ("Unisex w stronę męską", "male_unisex"),
    ("Unisex", "unisex"),
    ("Unisex w stronę damską", "female_unisex"),
    ("Damski", "female"),
)


def populate_combo_options(
    combo: QComboBox,
    options: Sequence[tuple[str, str]],
    *,
    all_label: str | None = None,
) -> QComboBox:
    """Wypełnia QComboBox parami (etykieta, data) z opcjonalnym pierwszym wierszem „wszystkie”."""
    if all_label is not None:
        combo.addItem(all_label, "")
    for label, key in options:
        combo.addItem(label, key)
    return combo
