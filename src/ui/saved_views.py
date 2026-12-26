"""Wspólne narzędzia pomocnicze dla zapisanych widoków (smart_views) i kluczy preferencji per profil."""

from __future__ import annotations

from collections.abc import Mapping, Sequence


def profile_pref_key(base_key: str, profile_id: int | None) -> str:
    """Buduje klucz `app_settings` przypisany do aktywnego profilu użytkownika."""
    return f"{base_key}_p{int(profile_id)}" if profile_id is not None else base_key


_MISSING = object()


def read_profile_pref(
    get_setting_cb,
    base_key: str,
    profile_id: int | None,
    default: str = "",
) -> str:
    """Odczytuje ustawienie per profil z fallbackiem do starego klucza globalnego tylko przy braku klucza profilu."""
    if get_setting_cb is None:
        return default
    pkey = profile_pref_key(base_key, profile_id)
    val = get_setting_cb(pkey, _MISSING)
    if val is not _MISSING:
        return str(val or "")
    legacy = get_setting_cb(base_key, _MISSING)
    if legacy is not _MISSING:
        return str(legacy or "")
    return default


_VALUE_LABELS: dict[str, dict[str, str]] = {
    "season": {
        "winter": "Zima",
        "spring": "Wiosna",
        "summer": "Lato",
        "autumn": "Jesień",
    },
    "time_of_day": {
        "day": "Dzień",
        "night": "Noc / Wieczór",
    },
    "gender": {
        "male": "Męski",
        "male_unisex": "Unisex w stronę męską",
        "unisex": "Unisex",
        "female_unisex": "Unisex w stronę damską",
        "female": "Damski",
    },
    "status": {
        "missing": "Brak linku / niepobrane",
        "missing_parfumo": "Brak Parfumo",
        "missing_fragrantica": "Brak Fragrantica",
        "with_notes": "Z moimi notatkami",
        "low_level": "Kończy się (≤20%)",
        "empty_bottle": "Puste flakony (0%)",
        "unrated": "Bez oceny",
        "rated": "Ocenione",
        "has_price100": "Z ceną za 100 ml",
        "no_price": "Bez ceny",
        "no_image": "Brak zdjęcia",
        "samples_decants": "Odlewki i próbki",
        "in_arena": "Przetestowane w Arenie",
        "not_in_arena": "Nieprzetestowane w Arenie",
        "unworn_30d": "Nienoszone > 30 dni",
        "deals_ph": "Okazje < PH",
        "not_owned": "Nie mam w kolekcji",
    },
    "sort_key": {
        "smart": "Inteligentnie",
        "arena": "Ranking Areny",
        "user_rating": "Moja ocena (malejąco)",
        "user_rating_asc": "Moja ocena (rosnąco)",
        "tier": "Tier (S→D)",
        "fragrantica": "Fragrantica",
        "fragrantica_votes": "Liczba głosów Fragrantica",
        "parfumo": "Parfumo",
        "parfumo_value": "Cena/jakość Parfumo",
        "longevity": "Trwałość (malejąco)",
        "longevity_asc": "Trwałość (rosnąco)",
        "sillage": "Projekcja (malejąco)",
        "price_asc": "Cena całkowita (rosnąco)",
        "price_desc": "Cena całkowita (malejąco)",
        "price_100_asc": "zł/100ml (rosnąco)",
        "price_100_desc": "zł/100ml (malejąco)",
        "remaining_asc": "Poziom płynu (najmniej)",
        "remaining_desc": "Poziom płynu (najwięcej)",
        "release_year": "Rok wydania",
        "created_at": "Ostatnio dodane",
        "taste_match": "Dopasowanie do gustu",
        "alpha": "Alfabetycznie A→Z",
    },
}


def format_saved_view_tooltip(
    cfg: Mapping[str, object],
    *,
    shop_names_by_id: Mapping[int, str] | None = None,
) -> str:
    """Buduje czytelny polski opis tooltipu podsumowujący aktywne kryteria i sortowanie zapisanego widoku."""
    labels: list[tuple[tuple[str, ...], str, str]] = [
        (("query", "q"), "Szukaj", ""),
        (("tier",), "Tier", ""),
        (("season",), "Sezon", "season"),
        (("time_of_day", "time"), "Pora dnia", "time_of_day"),
        (("season_thr",), "Próg sezonu %", ""),
        (("gender",), "Płeć", "gender"),
        (("kind",), "Forma", ""),
        (("status",), "Status", "status"),
        (("tag",), "Tag", ""),
        (("max_p100",), "≤ zł/100ml", ""),
        (("max_price",), "≤ zł", ""),
        (("sort_key",), "Sortowanie", "sort_key"),
    ]
    parts: list[str] = []
    raw_sid = str(cfg.get("shop_id") or "").strip()
    if raw_sid == "-1":
        parts.append("Sklep: Wszystkie sklepy")
    elif raw_sid and shop_names_by_id is not None and raw_sid.lstrip("-").isdigit():
        sname = shop_names_by_id.get(int(raw_sid))
        if sname:
            parts.append(f"Sklep: {sname}")
    for keys, lbl, map_key in labels:
        raw = next((str(cfg.get(k) or "").strip() for k in keys if str(cfg.get(k) or "").strip()), "")
        if raw and raw not in ("0", "0.0"):
            if raw == "__none__":
                disp = "Bez Tieru"
            elif map_key:
                disp = _VALUE_LABELS[map_key].get(raw, raw)
            else:
                disp = raw
            parts.append(f"{lbl}: {disp}")
    if not parts:
        return "Brak kryteriów — kliknij PPM, aby nadpisać lub usunąć."
    return " · ".join(parts) + "\n(PPM: zmień nazwę, nadpisz, przesuń lub usuń)"


def move_saved_view(views: Sequence[dict[str, str]], index: int, delta: int) -> list[dict[str, str]]:
    """Przesuwa zapisany widok o `delta` pozycji (-1 w lewo, +1 w prawo) bez utraty danych."""
    items = list(views)
    target = index + delta
    if not (0 <= index < len(items)) or not (0 <= target < len(items)):
        return items
    items[index], items[target] = items[target], items[index]
    return items
