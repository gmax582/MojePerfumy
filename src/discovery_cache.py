"""Lekki, trwały cache SQLite dla Odkrywcy Perfum (Fragrantica 14 dni, PerfumeHub 24 h)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from src.enrichment.fragrantica import FragranticaData
from src.enrichment.perfumehub import PerfumeHubData, PerfumeHubVariant
from src.models import Accord, PerfumeNotes

FRAGRANTICA_TTL_SEC = 14 * 24 * 3600  # 14 dni (oceny i płeć zmieniają się powoli)
PERFUMEHUB_TTL_SEC = 24 * 3600  # 24 godziny (ceny i dostępność odlewek)
PERFUMEHUB_MISS_TTL_SEC = 12 * 3600  # 12 godzin dla „nie znaleziono na PerfumeHub”


def _serialize_fragrantica(data: FragranticaData) -> str:
    payload: dict[str, Any] = dict(data)
    accords = payload.get("accords") or []
    payload["accords"] = [
        a.to_dict() if isinstance(a, Accord) else {"name": str(a), "percentage": 50.0, "color": "", "text_color": ""}
        for a in accords
    ]
    notes = payload.get("notes")
    if isinstance(notes, PerfumeNotes):
        payload["notes"] = notes.to_dict()
    elif not isinstance(notes, dict):
        payload["notes"] = PerfumeNotes().to_dict()
    return json.dumps(payload, ensure_ascii=False, allow_nan=False)


def _deserialize_fragrantica(raw_json: str) -> FragranticaData:
    obj = json.loads(raw_json)
    if not isinstance(obj, dict):
        return {}
    accords_raw = obj.get("accords") or []
    obj["accords"] = [
        Accord.from_dict(a)
        for a in accords_raw
        if isinstance(a, dict) and a.get("name")
    ]
    notes_raw = obj.get("notes")
    if isinstance(notes_raw, dict):
        obj["notes"] = PerfumeNotes.from_dict(notes_raw)
    else:
        obj["notes"] = PerfumeNotes()
    return obj  # type: ignore[return-value]


def _serialize_perfumehub(ph_data: PerfumeHubData | None, variants: list[PerfumeHubVariant]) -> str:
    if ph_data is None:
        return json.dumps({"found": False}, ensure_ascii=False)
    payload = {
        "found": True,
        "url": ph_data.url,
        "product_name": ph_data.product_name,
        "brand": ph_data.brand,
        "variant_label": ph_data.variant_label,
        "price_pln": ph_data.price_pln,
        "volume_ml": ph_data.volume_ml,
        "price_per_100ml": ph_data.price_per_100ml,
        "best_per_100ml": ph_data.best_per_100ml,
        "offer_count": ph_data.offer_count,
        "variants": [
            {
                "label": v.label,
                "volume_ml": v.volume_ml,
                "price_pln": v.price_pln,
                "per_100ml": v.per_100ml,
                "kind": v.kind,
                "url": v.url,
                "is_active": v.is_active,
            }
            for v in variants
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


def _deserialize_perfumehub(raw_json: str) -> tuple[PerfumeHubData | None, list[PerfumeHubVariant]]:
    obj = json.loads(raw_json)
    if not isinstance(obj, dict) or not obj.get("found"):
        return None, []
    variants = [
        PerfumeHubVariant(
            label=str(v.get("label") or ""),
            volume_ml=float(v.get("volume_ml") or 0.0),
            price_pln=float(v.get("price_pln") or 0.0),
            per_100ml=float(v.get("per_100ml") or 0.0),
            kind=str(v.get("kind") or "flakon"),
            url=str(v.get("url") or ""),
            is_active=bool(v.get("is_active", False)),
        )
        for v in (obj.get("variants") or [])
        if isinstance(v, dict)
    ]
    ph_data = PerfumeHubData(
        url=str(obj.get("url") or ""),
        product_name=str(obj.get("product_name") or ""),
        brand=str(obj.get("brand") or ""),
        variant_label=str(obj.get("variant_label") or ""),
        price_pln=obj.get("price_pln"),
        volume_ml=obj.get("volume_ml"),
        price_per_100ml=obj.get("price_per_100ml"),
        best_per_100ml=obj.get("best_per_100ml"),
        offer_count=int(obj.get("offer_count") or 0),
        variants=variants[:12],
    )
    return ph_data, variants


class DiscoveryCache:
    """Wątkowo bezpieczny cache SQLite przechowujący przeskanowane strony Fragrantica i PerfumeHub."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        self._lock = threading.Lock()
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS fragrantica_cache (
                    url TEXT PRIMARY KEY,
                    norm_name TEXT NOT NULL DEFAULT '',
                    data_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    is_full INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS idx_frag_norm_name ON fragrantica_cache(norm_name);
                CREATE INDEX IF NOT EXISTS idx_frag_fetched_at ON fragrantica_cache(fetched_at);

                CREATE TABLE IF NOT EXISTS perfumehub_cache (
                    cache_key TEXT PRIMARY KEY,
                    found INTEGER NOT NULL DEFAULT 0,
                    data_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ph_found_fetched ON perfumehub_cache(found, fetched_at);
                """
            )
            # Bezpieczna migracja starszych plików discovery_cache.db bez kolumny is_full
            cols = {row[1] for row in self._conn.execute("PRAGMA table_info(fragrantica_cache)").fetchall()}
            if "is_full" not in cols:
                self._conn.execute("ALTER TABLE fragrantica_cache ADD COLUMN is_full INTEGER NOT NULL DEFAULT 1")
                # Oznacz wpisy bez akordów i głosów (stare stuby z Algolii) jako is_full=0
                rows = self._conn.execute("SELECT url, data_json FROM fragrantica_cache").fetchall()
                for u, raw in rows:
                    try:
                        obj = json.loads(str(raw))
                        if isinstance(obj, dict) and not obj.get("accords") and not obj.get("vote_stats"):
                            self._conn.execute("UPDATE fragrantica_cache SET is_full = 0 WHERE url = ?", (u,))
                    except (ValueError, TypeError, json.JSONDecodeError):
                        continue
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM fragrantica_cache")
            self._conn.execute("DELETE FROM perfumehub_cache")
            self._conn.commit()

    def stats(self, *, include_stubs: bool = False) -> tuple[int, int]:
        """Zwraca (liczba_aktualnych_wpisów_fragrantica, liczba_aktualnych_wpisów_perfumehub)."""
        now = time.time()
        f_cutoff = now - FRAGRANTICA_TTL_SEC
        p_cutoff = now - PERFUMEHUB_TTL_SEC
        sql_f = (
            "SELECT COUNT(*) FROM fragrantica_cache WHERE fetched_at >= ?"
            if include_stubs
            else "SELECT COUNT(*) FROM fragrantica_cache WHERE is_full = 1 AND fetched_at >= ?"
        )
        with self._lock:
            f_cnt = int(self._conn.execute(sql_f, (f_cutoff,)).fetchone()[0])
            p_cnt = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM perfumehub_cache WHERE found = 1 AND fetched_at >= ?",
                    (p_cutoff,),
                ).fetchone()[0]
            )
            return f_cnt, p_cnt

    def prune_expired(self) -> int:
        """Usuwa wygasłe wpisy z obu tabel cache."""
        now = time.time()
        with self._lock:
            c1 = self._conn.execute(
                "DELETE FROM fragrantica_cache WHERE fetched_at < ?", (now - FRAGRANTICA_TTL_SEC,)
            ).rowcount
            c2 = self._conn.execute(
                "DELETE FROM perfumehub_cache WHERE (found = 1 AND fetched_at < ?) OR (found = 0 AND fetched_at < ?)",
                (now - PERFUMEHUB_TTL_SEC, now - PERFUMEHUB_MISS_TTL_SEC),
            ).rowcount
            self._conn.commit()
            return int((c1 or 0) + (c2 or 0))

    # ------------------------------------------------------------------
    # Fragrantica
    # ------------------------------------------------------------------
    def get_fragrantica(
        self,
        url: str,
        *,
        ttl_sec: float = FRAGRANTICA_TTL_SEC,
        require_full: bool = False,
    ) -> FragranticaData | None:
        key = (url or "").strip().lower()
        if not key:
            return None
        cutoff = time.time() - ttl_sec
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json, fetched_at, is_full FROM fragrantica_cache WHERE url = ?",
                (key,),
            ).fetchone()
        if not row or float(row[1]) < cutoff:
            return None
        if require_full and not bool(row[2]):
            return None
        try:
            return _deserialize_fragrantica(str(row[0]))
        except (ValueError, TypeError, json.JSONDecodeError):
            return None

    def put_fragrantica(
        self,
        url: str,
        data: FragranticaData,
        *,
        norm_name: str = "",
        is_full: bool = True,
    ) -> None:
        key = (url or "").strip().lower()
        if not key:
            return
        raw = _serialize_fragrantica(data)
        norm = (norm_name or "").strip().lower()
        now = time.time()
        with self._lock:
            if is_full:
                self._conn.execute(
                    "INSERT OR REPLACE INTO fragrantica_cache (url, norm_name, data_json, fetched_at, is_full) "
                    "VALUES (?, ?, ?, ?, 1)",
                    (key, norm, raw, now),
                )
            else:
                # Stub z Algolii NIGDY nie nadpisuje pełnego wpisu HTML (z akordami i głosami płci)
                self._conn.execute(
                    "INSERT INTO fragrantica_cache (url, norm_name, data_json, fetched_at, is_full) "
                    "VALUES (?, ?, ?, ?, 0) "
                    "ON CONFLICT(url) DO UPDATE SET "
                    "norm_name = excluded.norm_name, data_json = excluded.data_json, fetched_at = excluded.fetched_at "
                    "WHERE fragrantica_cache.is_full = 0",
                    (key, norm, raw, now),
                )
            self._conn.commit()

    # ------------------------------------------------------------------
    # PerfumeHub
    # ------------------------------------------------------------------
    def get_perfumehub(
        self,
        cache_key: str,
        *,
        ttl_sec: float = PERFUMEHUB_TTL_SEC,
        miss_ttl_sec: float = PERFUMEHUB_MISS_TTL_SEC,
    ) -> tuple[bool, PerfumeHubData | None, list[PerfumeHubVariant]]:
        """Zwraca `(hit, ph_data, all_variants)` — `hit=True, ph_data=None` oznacza zcache'owany brak na PerfumeHub."""
        key = (cache_key or "").strip().lower()
        if not key:
            return False, None, []
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT found, data_json, fetched_at FROM perfumehub_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        if not row:
            return False, None, []
        found = bool(row[0])
        fetched_at = float(row[2])
        limit = ttl_sec if found else miss_ttl_sec
        if fetched_at < now - limit:
            return False, None, []
        if not found:
            return True, None, []
        try:
            ph_data, variants = _deserialize_perfumehub(str(row[1]))
            return True, ph_data, variants
        except (ValueError, TypeError, json.JSONDecodeError):
            return False, None, []

    def put_perfumehub(
        self,
        cache_key: str,
        ph_data: PerfumeHubData | None,
        variants: list[PerfumeHubVariant],
    ) -> None:
        key = (cache_key or "").strip().lower()
        if not key:
            return
        raw = _serialize_perfumehub(ph_data, variants)
        found = 1 if ph_data is not None else 0
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO perfumehub_cache (cache_key, found, data_json, fetched_at) VALUES (?, ?, ?, ?)",
                (key, found, raw, time.time()),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Natychmiastowe filtrowanie z lokalnego cache (0 zapytań HTTP)
    # ------------------------------------------------------------------
    def iter_cached_pairs(
        self,
        *,
        frag_ttl_sec: float = FRAGRANTICA_TTL_SEC,
        ph_ttl_sec: float = PERFUMEHUB_TTL_SEC,
        include_stubs: bool = True,
    ) -> list[tuple[FragranticaData, PerfumeHubData | None, list[PerfumeHubVariant]]]:
        """Zwraca wszystkie zcache'owane wpisy Fragrantica sparowane (po norm_name) z aktualnym cache PerfumeHub."""
        now = time.time()
        f_cutoff = now - frag_ttl_sec
        p_cutoff = now - ph_ttl_sec
        frag_sql = (
            "SELECT norm_name, data_json FROM fragrantica_cache WHERE fetched_at >= ? ORDER BY is_full DESC, fetched_at DESC"
            if include_stubs
            else "SELECT norm_name, data_json FROM fragrantica_cache WHERE is_full = 1 AND fetched_at >= ? ORDER BY fetched_at DESC"
        )
        with self._lock:
            frag_rows = self._conn.execute(frag_sql, (f_cutoff,)).fetchall()
            ph_rows = self._conn.execute(
                "SELECT cache_key, data_json FROM perfumehub_cache WHERE found = 1 AND fetched_at >= ?",
                (p_cutoff,),
            ).fetchall()

        ph_map: dict[str, tuple[PerfumeHubData | None, list[PerfumeHubVariant]]] = {}
        for k, raw in ph_rows:
            try:
                ph_map[str(k).lower()] = _deserialize_perfumehub(str(raw))
            except (ValueError, TypeError, json.JSONDecodeError):
                continue

        pairs: list[tuple[FragranticaData, PerfumeHubData | None, list[PerfumeHubVariant]]] = []
        for norm_name, raw_frag in frag_rows:
            try:
                fdata = _deserialize_fragrantica(str(raw_frag))
            except (ValueError, TypeError, json.JSONDecodeError):
                continue
            ph_entry = ph_map.get(str(norm_name).lower())
            if ph_entry is not None:
                pairs.append((fdata, ph_entry[0], ph_entry[1]))
            else:
                pairs.append((fdata, None, []))
        return pairs
