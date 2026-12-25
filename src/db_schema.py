"""Definicje schematu SQLite, kanonicznych list kolumn oraz kopii przed migracją dla MojePerfumy."""

from __future__ import annotations

import contextlib
import json
import math
import os
import sqlite3
import tempfile
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from src.logging_config import get_logger
from src.models import VALID_TIERS, PerfumeNoteEntry

if TYPE_CHECKING:
    from src.models import Perfume

SQLITE_CHUNK_SIZE = 500

_log = get_logger("database.schema")

# Kanoniczna lista kolumn tabeli perfumes (poza id), używana wspólnie przez INSERT i UPDATE
PERFUME_INSERT_COLUMNS: tuple[str, ...] = (
    "profile_id",
    "name",
    "raw_input",
    "brand",
    "official_name",
    "list_type",
    "shop_id",
    "rank_position",
    "tier",
    "user_notes",
    "user_rating",
    "volume",
    "item_kind",
    "price",
    "remaining_pct",
    "user_tags_json",
    "fragrantica_url",
    "fragrantica_en_url",
    "parfumo_url",
    "scento_url",
    "perfumehub_url",
    "image_url",
    "image_local_path",
    "release_year",
    "gender",
    "concentration",
    "perfumer",
    "family",
    "subfamily",
    "description",
    "character_words_json",
    "signature_materials_json",
    "similar_perfumes_json",
    "accords_json",
    "notes_json",
    "metrics_json",
    "enrichment_status",
    "enrichment_sources_json",
    "enrichment_error",
    "created_at",
    "updated_at",
)

# Kolumny aktualizowane w UPDATE (bez profile_id i created_at)
PERFUME_UPDATE_COLUMNS: tuple[str, ...] = tuple(
    col for col in PERFUME_INSERT_COLUMNS if col not in ("profile_id", "created_at")
)

PERFUME_SELECT_SQL = (
    "SELECT p.*, COALESCE(s.name, '') AS shop_name "
    "FROM perfumes p "
    "LEFT JOIN shops s ON s.id = p.shop_id AND s.profile_id = p.profile_id"
)

PERFUME_INSERT_SQL = (
    f"INSERT INTO perfumes ({', '.join(PERFUME_INSERT_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in PERFUME_INSERT_COLUMNS)})"
)

PERFUME_UPDATE_SQL = (
    f"UPDATE perfumes SET {', '.join(f'{col} = ?' for col in PERFUME_UPDATE_COLUMNS)} "
    "WHERE id = ? AND profile_id = ?"
)


def utc_now_iso() -> str:
    """Zwraca bieżący znacznik czasu UTC w formacie ISO-8601 (z dokładnością do sekundy)."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def iter_chunks[T](items: Sequence[T], chunk_size: int = SQLITE_CHUNK_SIZE) -> Iterator[Sequence[T]]:
    """Dzieli sekwencję na paczki o stałym rozmiarze (ochrona przed limitem parametrów SQLite)."""
    step = max(1, int(chunk_size))
    for i in range(0, len(items), step):
        yield items[i : i + step]


def row_to_note(row: sqlite3.Row) -> PerfumeNoteEntry:
    """Wspólny mapper wiersza tabeli perfume_notes na obiekt PerfumeNoteEntry."""
    return PerfumeNoteEntry(
        id=int(row["id"]),
        profile_id=int(row["profile_id"]),
        perfume_id=int(row["perfume_id"]),
        session_id=int(row["session_id"]) if row["session_id"] is not None else None,
        entry_type=str(row["entry_type"] or "note"),
        content=str(row["content"] or ""),
        created_at=str(row["created_at"] or ""),
    )


def sanitize_rating(value: float) -> float:
    try:
        rv = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(rv):
        return 0.0
    return max(0.0, min(10.0, rv))


def sanitize_tier(tier: str) -> str:
    clean = (tier or "").strip().upper()
    return clean if clean in VALID_TIERS else ""


_sanitize_schema_rating = sanitize_rating
_sanitize_schema_tier = sanitize_tier


# Jedno źródło prawdy mapujące nazwę kolumny tabeli perfumes na wartość z obiektu Perfume (dla INSERT i UPDATE)
PERFUME_COLUMN_GETTERS: dict[str, Callable[[Perfume], object]] = {
    "profile_id": lambda p: p.profile_id,
    "name": lambda p: p.name,
    "raw_input": lambda p: p.raw_input,
    "brand": lambda p: p.brand,
    "official_name": lambda p: p.official_name,
    "list_type": lambda p: p.list_type,
    "shop_id": lambda p: p.shop_id if p.list_type == "shop" else None,
    "rank_position": lambda p: p.rank_position,
    "tier": lambda p: _sanitize_schema_tier(p.tier),
    "user_notes": lambda p: p.user_notes,
    "user_rating": lambda p: _sanitize_schema_rating(p.user_rating),
    "volume": lambda p: p.volume,
    "item_kind": lambda p: p.item_kind,
    "price": lambda p: p.price,
    "remaining_pct": lambda p: max(0, min(100, int(p.remaining_pct))) if p.remaining_pct is not None else None,
    "user_tags_json": lambda p: json.dumps(p.user_tags, ensure_ascii=False),
    "fragrantica_url": lambda p: p.fragrantica_url,
    "fragrantica_en_url": lambda p: p.fragrantica_en_url,
    "parfumo_url": lambda p: p.parfumo_url,
    "scento_url": lambda p: p.scento_url,
    "perfumehub_url": lambda p: p.perfumehub_url,
    "image_url": lambda p: p.image_url,
    "image_local_path": lambda p: p.image_local_path,
    "release_year": lambda p: p.release_year,
    "gender": lambda p: p.gender,
    "concentration": lambda p: p.concentration,
    "perfumer": lambda p: p.perfumer,
    "family": lambda p: p.family,
    "subfamily": lambda p: p.subfamily,
    "description": lambda p: p.description,
    "character_words_json": lambda p: json.dumps(p.character_words, ensure_ascii=False),
    "signature_materials_json": lambda p: json.dumps(p.signature_materials, ensure_ascii=False),
    "similar_perfumes_json": lambda p: json.dumps(p.similar_perfumes, ensure_ascii=False),
    "accords_json": lambda p: json.dumps([a.to_dict() for a in p.accords], ensure_ascii=False),
    "notes_json": lambda p: json.dumps(p.notes.to_dict(), ensure_ascii=False),
    "metrics_json": lambda p: json.dumps(p.metrics.to_dict(), ensure_ascii=False),
    "enrichment_status": lambda p: p.enrichment_status,
    "enrichment_sources_json": lambda p: json.dumps(p.enrichment_sources, ensure_ascii=False),
    "enrichment_error": lambda p: p.enrichment_error,
    "created_at": lambda p: p.created_at,
    "updated_at": lambda p: p.updated_at,
}


def extract_perfume_column_values(perfume: Perfume, columns: Sequence[str]) -> tuple[object, ...]:
    """Ekstraktuje wartości kolumn obiektu Perfume w dokładnej kolejności podanej listy kolumn."""
    return tuple(PERFUME_COLUMN_GETTERS[col](perfume) for col in columns)

SCHEMA_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL COLLATE NOCASE UNIQUE,
        avatar_icon TEXT NOT NULL DEFAULT '',
        avatar_color TEXT NOT NULL DEFAULT '#E5B55C',
        theme TEXT NOT NULL DEFAULT 'dark',
        pin_hash TEXT NOT NULL DEFAULT '',
        pin_hint TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT '',
        last_used_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shops (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        notes TEXT NOT NULL DEFAULT '',
        shipping_cost_pln REAL NOT NULL DEFAULT 0.0,
        free_shipping_threshold_pln REAL DEFAULT NULL,
        store_url TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS perfumes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        raw_input TEXT NOT NULL DEFAULT '',
        brand TEXT NOT NULL DEFAULT '',
        official_name TEXT NOT NULL DEFAULT '',
        list_type TEXT NOT NULL DEFAULT 'owned',
        shop_id INTEGER DEFAULT NULL REFERENCES shops(id) ON DELETE CASCADE,
        rank_position INTEGER NOT NULL DEFAULT 0,
        tier TEXT NOT NULL DEFAULT '',

        user_notes TEXT NOT NULL DEFAULT '',
        user_rating REAL NOT NULL DEFAULT 0.0,
        volume TEXT NOT NULL DEFAULT '',
        item_kind TEXT NOT NULL DEFAULT '',
        price TEXT NOT NULL DEFAULT '',
        remaining_pct INTEGER DEFAULT NULL,
        user_tags_json TEXT NOT NULL DEFAULT '[]',

        fragrantica_url TEXT NOT NULL DEFAULT '',
        fragrantica_en_url TEXT NOT NULL DEFAULT '',
        parfumo_url TEXT NOT NULL DEFAULT '',
        scento_url TEXT NOT NULL DEFAULT '',
        perfumehub_url TEXT NOT NULL DEFAULT '',
        image_url TEXT NOT NULL DEFAULT '',
        image_local_path TEXT NOT NULL DEFAULT '',

        release_year TEXT NOT NULL DEFAULT '',
        gender TEXT NOT NULL DEFAULT '',
        concentration TEXT NOT NULL DEFAULT '',
        perfumer TEXT NOT NULL DEFAULT '',
        family TEXT NOT NULL DEFAULT '',
        subfamily TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        character_words_json TEXT NOT NULL DEFAULT '[]',
        signature_materials_json TEXT NOT NULL DEFAULT '[]',
        similar_perfumes_json TEXT NOT NULL DEFAULT '[]',

        accords_json TEXT NOT NULL DEFAULT '[]',
        notes_json TEXT NOT NULL DEFAULT '{}',
        metrics_json TEXT NOT NULL DEFAULT '{}',

        enrichment_status TEXT NOT NULL DEFAULT 'pending',
        enrichment_sources_json TEXT NOT NULL DEFAULT '[]',
        enrichment_error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ranking_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'active',
        group_size INTEGER NOT NULL DEFAULT 4,
        mode TEXT NOT NULL DEFAULT 'optimal',
        filter_label TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT '',
        completed_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ranking_session_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id INTEGER NOT NULL REFERENCES ranking_sessions(id) ON DELETE CASCADE,
        perfume_id INTEGER NOT NULL REFERENCES perfumes(id) ON DELETE CASCADE,
        slot_index INTEGER NOT NULL DEFAULT 0,
        spot_label TEXT NOT NULL DEFAULT '',
        rank_place INTEGER DEFAULT NULL,
        note TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS perfume_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        perfume_id INTEGER NOT NULL REFERENCES perfumes(id) ON DELETE CASCADE,
        session_id INTEGER DEFAULT NULL REFERENCES ranking_sessions(id) ON DELETE SET NULL,
        entry_type TEXT NOT NULL DEFAULT 'note',
        content TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS price_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        perfume_id INTEGER NOT NULL REFERENCES perfumes(id) ON DELETE CASCADE,
        price_pln REAL NOT NULL,
        volume_ml REAL NOT NULL DEFAULT 0.0,
        per_100ml REAL NOT NULL,
        recorded_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        perfume_id INTEGER DEFAULT NULL REFERENCES perfumes(id) ON DELETE SET NULL,
        shop_id INTEGER DEFAULT NULL REFERENCES shops(id) ON DELETE SET NULL,
        perfume_name_snapshot TEXT NOT NULL DEFAULT '',
        tx_type TEXT NOT NULL DEFAULT 'buy',
        status TEXT NOT NULL DEFAULT 'completed',
        amount_pln REAL NOT NULL DEFAULT 0.0,
        volume_ml REAL DEFAULT NULL,
        tx_date TEXT NOT NULL DEFAULT '',
        batch_code TEXT NOT NULL DEFAULT '',
        tracking_note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS price_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        perfume_id INTEGER NOT NULL REFERENCES perfumes(id) ON DELETE CASCADE,
        target_per_100ml REAL DEFAULT NULL,
        min_drop_pct REAL NOT NULL DEFAULT 10.0,
        enabled INTEGER NOT NULL DEFAULT 1,
        last_triggered_at TEXT NOT NULL DEFAULT '',
        UNIQUE(profile_id, perfume_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS decant_offers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        perfume_id INTEGER NOT NULL REFERENCES perfumes(id) ON DELETE CASCADE,
        price_per_ml REAL NOT NULL DEFAULT 0.0,
        keep_ml REAL NOT NULL DEFAULT 0.0,
        active INTEGER NOT NULL DEFAULT 1,
        note TEXT NOT NULL DEFAULT '',
        UNIQUE(profile_id, perfume_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS decant_reservations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        offer_id INTEGER NOT NULL REFERENCES decant_offers(id) ON DELETE CASCADE,
        buyer_name TEXT NOT NULL DEFAULT '',
        volume_ml REAL NOT NULL DEFAULT 0.0,
        glass_cost_pln REAL NOT NULL DEFAULT 0.0,
        total_pln REAL NOT NULL DEFAULT 0.0,
        status TEXT NOT NULL DEFAULT 'reserved',
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS capsules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        name TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'monthly_tray',
        season TEXT NOT NULL DEFAULT '',
        days INTEGER NOT NULL DEFAULT 30,
        max_total_ml REAL DEFAULT NULL,
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS capsule_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        capsule_id INTEGER NOT NULL REFERENCES capsules(id) ON DELETE CASCADE,
        perfume_id INTEGER NOT NULL REFERENCES perfumes(id) ON DELETE CASCADE,
        role_label TEXT NOT NULL DEFAULT '',
        UNIQUE(capsule_id, perfume_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tournaments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        name TEXT NOT NULL DEFAULT '',
        size INTEGER NOT NULL DEFAULT 8,
        seeding TEXT NOT NULL DEFAULT 'bt',
        champion_id INTEGER DEFAULT NULL REFERENCES perfumes(id) ON DELETE SET NULL,
        feed_arena INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tournament_matches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
        round_index INTEGER NOT NULL DEFAULT 0,
        match_index INTEGER NOT NULL DEFAULT 0,
        perfume_a_id INTEGER DEFAULT NULL REFERENCES perfumes(id) ON DELETE SET NULL,
        perfume_b_id INTEGER DEFAULT NULL REFERENCES perfumes(id) ON DELETE SET NULL,
        winner_id INTEGER DEFAULT NULL REFERENCES perfumes(id) ON DELETE SET NULL,
        UNIQUE(tournament_id, round_index, match_index)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wear_weather (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        note_id INTEGER NOT NULL REFERENCES perfume_notes(id) ON DELETE CASCADE,
        temp_c REAL NOT NULL DEFAULT 0.0,
        humidity_pct REAL DEFAULT NULL,
        condition TEXT NOT NULL DEFAULT '',
        location_name TEXT NOT NULL DEFAULT '',
        UNIQUE(note_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS batch_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        perfume_id INTEGER NOT NULL REFERENCES perfumes(id) ON DELETE CASCADE,
        batch_code TEXT NOT NULL DEFAULT '',
        produced_date TEXT NOT NULL DEFAULT '',
        opened_date TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'resting',
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS maceration_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        batch_id INTEGER NOT NULL REFERENCES batch_records(id) ON DELETE CASCADE,
        logged_at TEXT NOT NULL DEFAULT '',
        longevity_hours REAL DEFAULT NULL,
        scent_note TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS layering_recipes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        name TEXT NOT NULL DEFAULT '',
        rating REAL NOT NULL DEFAULT 0.0,
        measured_hours REAL DEFAULT NULL,
        occasion_tag TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS layering_recipe_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        recipe_id INTEGER NOT NULL REFERENCES layering_recipes(id) ON DELETE CASCADE,
        perfume_id INTEGER NOT NULL REFERENCES perfumes(id) ON DELETE CASCADE,
        layer_order INTEGER NOT NULL DEFAULT 0,
        sprays INTEGER NOT NULL DEFAULT 2,
        zone_label TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS gift_recipients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id) ON DELETE CASCADE,
        name TEXT NOT NULL DEFAULT '',
        liked_keywords TEXT NOT NULL DEFAULT '',
        avoided_keywords TEXT NOT NULL DEFAULT '',
        gender_pref TEXT NOT NULL DEFAULT '',
        budget_pln REAL DEFAULT NULL,
        history_notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
)

INDEX_DDL: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_shops_profile ON shops(profile_id, id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_shops_profile_name ON shops(profile_id, name COLLATE NOCASE)",
    "CREATE INDEX IF NOT EXISTS idx_perfumes_profile_list_rank ON perfumes(profile_id, list_type, rank_position)",
    "CREATE INDEX IF NOT EXISTS idx_perfumes_profile_shop_rank ON perfumes(profile_id, list_type, shop_id, rank_position)",
    "CREATE INDEX IF NOT EXISTS idx_perfumes_shop_id ON perfumes(shop_id) WHERE shop_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_perfumes_fetching ON perfumes(profile_id, id) WHERE enrichment_status = 'fetching'",
    "CREATE INDEX IF NOT EXISTS idx_perfumes_image_path ON perfumes(image_local_path) WHERE image_local_path != ''",
    "CREATE INDEX IF NOT EXISTS idx_ranking_sessions_profile_status ON ranking_sessions(profile_id, status, completed_at, id)",
    "CREATE INDEX IF NOT EXISTS idx_ranking_items_session ON ranking_session_items(session_id, slot_index)",
    "CREATE INDEX IF NOT EXISTS idx_ranking_items_perfume ON ranking_session_items(perfume_id)",
    "CREATE INDEX IF NOT EXISTS idx_perfume_notes_perfume ON perfume_notes(perfume_id)",
    "CREATE INDEX IF NOT EXISTS idx_perfume_notes_profile_perfume ON perfume_notes(profile_id, perfume_id, created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_perfume_notes_profile_created ON perfume_notes(profile_id, created_at ASC, id ASC)",
    "CREATE INDEX IF NOT EXISTS idx_perfume_notes_session ON perfume_notes(session_id) WHERE session_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_price_history_perfume ON price_history(perfume_id)",
    "CREATE INDEX IF NOT EXISTS idx_price_history_perfume_ts ON price_history(profile_id, perfume_id, recorded_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_transactions_profile_date ON transactions(profile_id, tx_date DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_transactions_perfume ON transactions(perfume_id) WHERE perfume_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_price_alerts_profile ON price_alerts(profile_id, enabled)",
    "CREATE INDEX IF NOT EXISTS idx_decant_offers_profile ON decant_offers(profile_id, active)",
    "CREATE INDEX IF NOT EXISTS idx_decant_res_offer ON decant_reservations(offer_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_decant_res_profile ON decant_reservations(profile_id, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_capsules_profile ON capsules(profile_id, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_capsule_items_perfume ON capsule_items(perfume_id)",
    "CREATE INDEX IF NOT EXISTS idx_tournaments_profile ON tournaments(profile_id, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_tournament_matches_tid ON tournament_matches(tournament_id, round_index, match_index)",
    "CREATE INDEX IF NOT EXISTS idx_wear_weather_profile ON wear_weather(profile_id, note_id)",
    "CREATE INDEX IF NOT EXISTS idx_batch_records_profile ON batch_records(profile_id, perfume_id)",
    "CREATE INDEX IF NOT EXISTS idx_maceration_logs_batch ON maceration_logs(batch_id, logged_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_layering_recipes_profile ON layering_recipes(profile_id, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_layering_items_recipe ON layering_recipe_items(recipe_id, layer_order, id)",
    "CREATE INDEX IF NOT EXISTS idx_layering_items_perfume ON layering_recipe_items(perfume_id)",
    "CREATE INDEX IF NOT EXISTS idx_gift_recipients_profile ON gift_recipients(profile_id, id DESC)",
)

REQUIRED_TABLE_COLUMNS: dict[str, frozenset[str]] = {
    "perfumes": frozenset(PERFUME_INSERT_COLUMNS) | {"id"},
    "profiles": frozenset({"id", "name", "avatar_icon", "avatar_color", "theme", "pin_hash", "pin_hint", "created_at", "last_used_at"}),
    "shops": frozenset(
        {"id", "profile_id", "name", "notes", "shipping_cost_pln", "free_shipping_threshold_pln", "created_at", "updated_at"}
    ),
    "ranking_sessions": frozenset(
        {"id", "profile_id", "status", "group_size", "mode", "filter_label", "notes", "created_at", "completed_at"}
    ),
    "ranking_session_items": frozenset({"id", "session_id", "perfume_id", "slot_index", "spot_label", "rank_place", "note"}),
    "perfume_notes": frozenset({"id", "profile_id", "perfume_id", "session_id", "entry_type", "content", "created_at"}),
    "price_history": frozenset({"id", "profile_id", "perfume_id", "price_pln", "volume_ml", "per_100ml", "recorded_at"}),
    "transactions": frozenset(
        {
            "id",
            "profile_id",
            "perfume_id",
            "shop_id",
            "perfume_name_snapshot",
            "tx_type",
            "status",
            "amount_pln",
            "volume_ml",
            "tx_date",
            "batch_code",
            "tracking_note",
            "created_at",
        }
    ),
    "price_alerts": frozenset(
        {"id", "profile_id", "perfume_id", "target_per_100ml", "min_drop_pct", "enabled", "last_triggered_at"}
    ),
    "decant_offers": frozenset({"id", "profile_id", "perfume_id", "price_per_ml", "keep_ml", "active", "note"}),
    "decant_reservations": frozenset(
        {"id", "profile_id", "offer_id", "buyer_name", "volume_ml", "glass_cost_pln", "total_pln", "status", "note", "created_at"}
    ),
    "capsules": frozenset({"id", "profile_id", "name", "kind", "season", "days", "max_total_ml", "created_at"}),
    "capsule_items": frozenset({"id", "capsule_id", "perfume_id", "role_label"}),
    "tournaments": frozenset({"id", "profile_id", "name", "size", "seeding", "champion_id", "feed_arena", "created_at"}),
    "tournament_matches": frozenset(
        {"id", "tournament_id", "round_index", "match_index", "perfume_a_id", "perfume_b_id", "winner_id"}
    ),
    "wear_weather": frozenset({"id", "profile_id", "note_id", "temp_c", "humidity_pct", "condition", "location_name"}),
    "batch_records": frozenset(
        {"id", "profile_id", "perfume_id", "batch_code", "produced_date", "opened_date", "status", "notes", "created_at"}
    ),
    "maceration_logs": frozenset({"id", "profile_id", "batch_id", "logged_at", "longevity_hours", "scent_note"}),
    "layering_recipes": frozenset(
        {"id", "profile_id", "name", "rating", "measured_hours", "occasion_tag", "notes", "created_at"}
    ),
    "layering_recipe_items": frozenset({"id", "recipe_id", "perfume_id", "layer_order", "sprays", "zone_label"}),
    "gift_recipients": frozenset(
        {"id", "profile_id", "name", "liked_keywords", "avoided_keywords", "gender_pref", "budget_pln", "history_notes", "created_at"}
    ),
    "app_settings": frozenset({"key", "value"}),
}


def migrate_connection_schema(
    conn: sqlite3.Connection,
    *,
    create_backup_cb: object | None = None,
    ensure_default_profile_cb: object | None = None,
    strict_profiles: bool = False,
) -> list[tuple[int, int]]:
    """Wspólna, jednoźródłowa migracja schematu SQLite dla PerfumeDatabase i stagingu restore_database().

    Zwraca listę par (profile_id, shop_id) dla których przypisano osierocone pozycje sklepowe.
    """
    from src.models import DEFAULT_SHOP_NAME  # noqa: PLC0415
    from src.profiles import DEFAULT_AVATAR_COLOR, DEFAULT_PROFILE_NAME, validate_theme  # noqa: PLC0415

    with conn:
        for ddl in SCHEMA_DDL:
            conn.execute(ddl)

    # Upewnij się, że istnieje przynajmniej jeden profil przed migracjami kolumn / sklepów
    if ensure_default_profile_cb is not None and callable(ensure_default_profile_cb):
        ensure_default_profile_cb()
    elif conn.execute("SELECT 1 FROM profiles LIMIT 1").fetchone() is None:
        now = utc_now_iso()
        theme_row = conn.execute("SELECT value FROM app_settings WHERE key = 'theme'").fetchone()
        inherited_theme = validate_theme(str(theme_row["value"]) if theme_row else "dark")
        with conn:
            conn.execute(
                "INSERT INTO profiles (id, name, avatar_icon, avatar_color, theme, pin_hash, pin_hint, created_at, last_used_at) "
                "VALUES (1, ?, '', ?, ?, '', '', ?, ?)",
                (DEFAULT_PROFILE_NAME, DEFAULT_AVATAR_COLOR, inherited_theme, now, now),
            )

    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(perfumes)").fetchall()}

    if "profile_id" not in cols:
        if callable(create_backup_cb):
            create_backup_cb("pre_profiles")
        with conn:
            conn.execute("ALTER TABLE perfumes ADD COLUMN profile_id INTEGER NOT NULL DEFAULT 1")
            conn.execute("DROP INDEX IF EXISTS idx_perfumes_list_rank")
        _log.info("Zmigrowano tabelę perfumes do modelu wieloprofilowego (profile_id=1).")

    if "price" not in cols:
        with conn:
            conn.execute("ALTER TABLE perfumes ADD COLUMN price TEXT NOT NULL DEFAULT ''")
        _log.info("Dodano kolumnę price do tabeli perfumes.")

    if "perfumehub_url" not in cols:
        with conn:
            conn.execute("ALTER TABLE perfumes ADD COLUMN perfumehub_url TEXT NOT NULL DEFAULT ''")
        _log.info("Dodano kolumnę perfumehub_url do tabeli perfumes.")

    if "shop_id" not in cols:
        if callable(create_backup_cb):
            create_backup_cb("pre_multishop")
        with conn:
            conn.execute(
                "ALTER TABLE perfumes ADD COLUMN shop_id INTEGER DEFAULT NULL REFERENCES shops(id) ON DELETE CASCADE"
            )
        _log.info("Dodano kolumnę shop_id do tabeli perfumes (wsparcie dla wielu sklepów).")

    if "remaining_pct" not in cols:
        with conn:
            conn.execute("ALTER TABLE perfumes ADD COLUMN remaining_pct INTEGER DEFAULT NULL")
        _log.info("Dodano kolumnę remaining_pct do tabeli perfumes (poziom zużycia flakonu).")

    shop_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(shops)").fetchall()}
    if "shipping_cost_pln" not in shop_cols:
        with conn:
            conn.execute("ALTER TABLE shops ADD COLUMN shipping_cost_pln REAL NOT NULL DEFAULT 0.0")
        _log.info("Dodano kolumnę shipping_cost_pln do tabeli shops.")
    if "free_shipping_threshold_pln" not in shop_cols:
        with conn:
            conn.execute("ALTER TABLE shops ADD COLUMN free_shipping_threshold_pln REAL DEFAULT NULL")
        _log.info("Dodano kolumnę free_shipping_threshold_pln do tabeli shops.")
    if "store_url" not in shop_cols:
        with conn:
            conn.execute("ALTER TABLE shops ADD COLUMN store_url TEXT NOT NULL DEFAULT ''")
        _log.info("Dodano kolumnę store_url do tabeli shops.")

    # Przypisz osierocone pozycje sklepowe przed założeniem indeksów / sprawdzeniem FK
    migrated_shops: list[tuple[int, int]] = []
    with conn:
        conn.execute("UPDATE perfumes SET shop_id = NULL WHERE list_type != 'shop' AND shop_id IS NOT NULL")
        if strict_profiles:
            cross_shop_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM perfumes p "
                    "JOIN shops s ON s.id = p.shop_id "
                    "WHERE p.list_type = 'shop' AND p.shop_id IS NOT NULL AND p.profile_id != s.profile_id"
                ).fetchone()[0]
            )
            if cross_shop_cnt > 0:
                raise ValueError(
                    f"Plik kopii zawiera pozycje sklepowe przypisane do sklepu innego profilu ({cross_shop_cnt})."
                )
        orphan_profiles = conn.execute(
            """
            SELECT DISTINCT p.profile_id
            FROM perfumes p
            LEFT JOIN shops s ON s.id = p.shop_id AND s.profile_id = p.profile_id
            WHERE p.list_type = 'shop' AND s.id IS NULL
            """
        ).fetchall()
        for row in orphan_profiles:
            pid = int(row["profile_id"])
            if strict_profiles and conn.execute("SELECT 1 FROM profiles WHERE id = ?", (pid,)).fetchone() is None:
                raise ValueError(f"Plik kopii zawiera pozycje przypisane do nieistniejącego profilu ID={pid}.")
            existing_shop = conn.execute(
                "SELECT id FROM shops WHERE profile_id = ? ORDER BY id ASC LIMIT 1",
                (pid,),
            ).fetchone()
            if existing_shop is not None:
                sid = int(existing_shop["id"])
            else:
                now = utc_now_iso()
                cur = conn.execute(
                    "INSERT INTO shops (profile_id, name, notes, created_at, updated_at) VALUES (?, ?, '', ?, ?)",
                    (pid, DEFAULT_SHOP_NAME, now, now),
                )
                sid = int(cur.lastrowid)
            conn.execute(
                """
                UPDATE perfumes
                SET shop_id = ?
                WHERE profile_id = ? AND list_type = 'shop'
                  AND (shop_id IS NULL OR shop_id NOT IN (SELECT id FROM shops WHERE profile_id = ?))
                """,
                (sid, pid, pid),
            )
            migrated_shops.append((pid, sid))

        for ddl in INDEX_DDL:
            try:
                conn.execute(ddl)
            except sqlite3.IntegrityError as exc:
                if "UNIQUE INDEX" in ddl:
                    _log.warning("Pominięto unikalny indeks na zmigrowanej bazie: %s", exc)
                else:
                    raise

    return migrated_shops


def atomic_sqlite_backup(
    src_conn: sqlite3.Connection,
    dest_path: Path | str,
    *,
    prefix_prefix: str = ".",
    suffix: str = ".tmp",
) -> Path:
    """Atomowo zapisuje spójną kopię bazy SQLite metodą backup() przez plik tymczasowy i os.replace()."""
    out = Path(dest_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{prefix_prefix}{out.name}.", suffix=suffix, dir=str(out.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    dst_conn: sqlite3.Connection | None = None
    try:
        dst_conn = sqlite3.connect(str(tmp_path))
        src_conn.backup(dst_conn)
        dst_conn.close()
        dst_conn = None
        os.replace(tmp_path, out)
        return out
    except Exception:
        if dst_conn is not None:
            with contextlib.suppress(sqlite3.Error):
                dst_conn.close()
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        raise


def create_pre_migration_backup(conn: sqlite3.Connection, db_path: Path, tag: str = "pre_profiles") -> Path | None:
    """Atomowo tworzy kopię zapasową bazy dyskowej przed migracją (bez zostawiania 0-bajtowego .bak przy błędzie)."""
    if str(db_path) == ":memory:" or not db_path.exists():
        return None
    backup_path = db_path.with_name(f"{db_path.name}.{tag}.bak")
    if backup_path.exists() and backup_path.stat().st_size > 0:
        return backup_path
    try:
        saved = atomic_sqlite_backup(conn, backup_path, suffix=".bak.tmp")
        _log.info("Utworzono kopię zapasową bazy przed migracją: %s", saved)
        return saved
    except (sqlite3.Error, OSError) as exc:
        _log.warning("Nie udało się utworzyć kopii zapasowej %s: %s", backup_path, exc)
        return None
