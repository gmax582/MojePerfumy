"""Wspólny helper walidacji i wyboru docelowego sklepu (istniejącego lub nowego) dla dialogów i zakładek."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtWidgets import QComboBox

from src.models import Shop, validate_shop_name


def populate_shop_target_combo(
    combo: QComboBox,
    shops: Sequence[Shop],
    *,
    active_shop_id: int | None = None,
    new_shop_sentinel: int = -2,
    all_shops_id: int = -1,
    prefix: str = "",
    prefer_new_when_all: bool = False,
) -> None:
    """Wypełnia QComboBox istniejącymi sklepami + 'Utwórz nowy sklep...' i bezpiecznie preselekcjonuje `findData`."""
    combo.clear()
    valid_shops = [s for s in shops if s.id is not None]
    for s in valid_shops:
        assert s.id is not None
        label = f"{prefix}{s.name} ({s.item_count} poz.)"
        combo.addItem(label, int(s.id))
    combo.addItem("＋ Utwórz nowy sklep...", new_shop_sentinel)

    if active_shop_id is not None and active_shop_id != all_shops_id:
        idx = combo.findData(int(active_shop_id))
        if idx >= 0:
            combo.setCurrentIndex(idx)
            return
    if valid_shops and not (prefer_new_when_all and active_shop_id == all_shops_id):
        combo.setCurrentIndex(0)
    else:
        combo.setCurrentIndex(combo.count() - 1)


def validate_new_shop_name(
    raw_name: str,
    existing_shops: Sequence[Shop],
    *,
    allow_empty: bool = False,
) -> tuple[str, str]:
    """Waliduje nazwę nowego sklepu. Zwraca (oczyszczona_nazwa, komunikat_błędu_lub_pusty)."""
    stripped = (raw_name or "").strip()
    if not stripped:
        if allow_empty:
            return "", ""
        return "", "Podaj nazwę nowego sklepu lub wybierz istniejący sklep z listy powyżej."
    try:
        clean_name = validate_shop_name(stripped)
    except ValueError as exc:
        return "", str(exc)
    existing_cf = {" ".join(s.name.strip().split()).casefold() for s in existing_shops}
    if clean_name.casefold() in existing_cf:
        return "", f"Sklep „{clean_name}” już istnieje — wybierz go z listy powyżej lub podaj inną nazwę."
    return clean_name, ""
