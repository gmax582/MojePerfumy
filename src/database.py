"""Warstwa bazy danych SQLite dla aplikacji MojePerfumy (wieloprofilowa)."""

from __future__ import annotations

import contextlib
import copy
import json
import math
import sqlite3
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from src.db_alerts_mixin import AlertsDatabaseMixin
from src.db_backup_mixin import (
    BackupDatabaseMixin,
    remove_orphan_image_files,
)
from src.db_batches_mixin import BatchesDatabaseMixin
from src.db_capsules_mixin import CapsulesDatabaseMixin
from src.db_decant_studio_mixin import DecantStudioDatabaseMixin
from src.db_gifts_mixin import GiftsDatabaseMixin
from src.db_import_mixin import ImportDatabaseMixin
from src.db_layering_mixin import LayeringDatabaseMixin
from src.db_notes_mixin import NotesDatabaseMixin
from src.db_prices_mixin import PricesDatabaseMixin
from src.db_profiles_mixin import ProfilesDatabaseMixin
from src.db_ranking_mixin import RankingDatabaseMixin
from src.db_schema import (
    PERFUME_INSERT_COLUMNS,
    PERFUME_INSERT_SQL,
    PERFUME_SELECT_SQL,
    PERFUME_UPDATE_COLUMNS,
    PERFUME_UPDATE_SQL,
    create_pre_migration_backup,
    extract_perfume_column_values,
    iter_chunks,
    migrate_connection_schema,
    sanitize_rating,
    sanitize_tier,
    utc_now_iso,
)
from src.db_shops_mixin import ShopDatabaseMixin
from src.db_tournaments_mixin import TournamentsDatabaseMixin
from src.db_transactions_mixin import TransactionsDatabaseMixin
from src.db_undo_mixin import DeletedPerfumeSnapshot, UndoDatabaseMixin
from src.db_weather_mixin import WeatherDatabaseMixin

__all__ = ["DeletedPerfumeSnapshot", "PerfumeDatabase"]
from src.logging_config import get_logger
from src.models import (
    VALID_LIST_TYPES,
    VALID_TIERS,
    Accord,
    PerformanceMetrics,
    Perfume,
    PerfumeNotes,
)
from src.profiles import (
    DEFAULT_AVATAR_COLOR,
    DEFAULT_PROFILE_NAME,
    validate_theme,
)
from src.url_utils import bottle_image_path, normalize_http_url

if TYPE_CHECKING:
    pass

_log = get_logger("database")
_PIN_BACKOFF_STEPS: tuple[float, ...] = (1.0, 2.0, 5.0, 15.0, 30.0)
_now_iso = utc_now_iso
_sanitize_rating = sanitize_rating
_sanitize_tier = sanitize_tier


def _loads_str_list(val: str) -> list[str]:
    if not val:
        return []
    try:
        parsed = json.loads(val)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(x) for x in parsed if x is not None]


def _loads_json_dict(val: str) -> dict:
    if not val:
        return {}
    try:
        parsed = json.loads(val)
    except (json.JSONDecodeError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _path_basename_lower(path_str: str) -> str:
    """Wyciąga nazwę pliku z dowolnej ścieżki Windows lub POSIX (np. C:\\a\\b.jpg lub /a/b.jpg)."""
    return path_str.replace("\\", "/").rsplit("/", 1)[-1].lower()


class PerfumeDatabase(
    BackupDatabaseMixin,
    ShopDatabaseMixin,
    RankingDatabaseMixin,
    NotesDatabaseMixin,
    ProfilesDatabaseMixin,
    ImportDatabaseMixin,
    UndoDatabaseMixin,
    PricesDatabaseMixin,
    TransactionsDatabaseMixin,
    AlertsDatabaseMixin,
    DecantStudioDatabaseMixin,
    CapsulesDatabaseMixin,
    TournamentsDatabaseMixin,
    WeatherDatabaseMixin,
    BatchesDatabaseMixin,
    LayeringDatabaseMixin,
    GiftsDatabaseMixin,
):
    """Zarządza lokalną bazą SQLite profili domowników, kolekcji, listy życzeń, Areny Testów i Dziennika notatek."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        active_profile_id: int | None = None,
    ) -> None:
        self._temp_images_dir: tempfile.TemporaryDirectory[str] | None = None
        if db_path is None:
            project_root = Path(__file__).resolve().parent.parent
            data_dir = project_root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            self.db_path = data_dir / "moje_perfumy.db"
        else:
            self.db_path = Path(db_path)
            if str(self.db_path) != ":memory:":
                self.db_path.parent.mkdir(parents=True, exist_ok=True)

        if str(self.db_path) == ":memory:":
            # Izolowany katalog tymczasowy — :memory: NIGDY nie dotyka produkcyjnego data/images/!
            self._temp_images_dir = tempfile.TemporaryDirectory(prefix="moje_perfumy_mem_")
            self.images_dir = Path(self._temp_images_dir.name)
        else:
            self.images_dir = self.db_path.parent / "images"
        self.images_dir.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=True)
        try:
            self._conn.row_factory = sqlite3.Row
            if str(self.db_path) != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
                self._conn.execute("PRAGMA cache_size=-16000")
            self._conn.execute("PRAGMA busy_timeout=10000")
            self._conn.execute("PRAGMA foreign_keys=ON")

            self._migrate_schema()
            self._active_profile_id = self._resolve_initial_profile_id(active_profile_id)
            self._pin_failures: dict[int, tuple[int, float]] = {}
            self._load_persisted_pin_lockouts()
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                self._conn.close()
            if self._temp_images_dir is not None:
                with contextlib.suppress(OSError):
                    self._temp_images_dir.cleanup()
                self._temp_images_dir = None
            raise

    def _create_pre_migration_backup(self, tag: str = "pre_profiles") -> Path | None:
        """Tworzy spójną, atomową kopię zapasową bazy dyskowej przed migracją (obsługuje tryb WAL)."""
        return create_pre_migration_backup(self._conn, self.db_path, tag=tag)

    def _migrate_schema(self) -> None:
        migrated_shops = migrate_connection_schema(
            self._conn,
            create_backup_cb=self._create_pre_migration_backup,
            ensure_default_profile_cb=self._ensure_default_profile,
            strict_profiles=False,
        )
        if migrated_shops:
            with self._conn:
                for pid, sid in migrated_shops:
                    self._reindex_in_tx("shop", pid, shop_id=sid)

    def _ensure_default_profile(self) -> None:
        row = self._conn.execute("SELECT id FROM profiles ORDER BY id ASC LIMIT 1").fetchone()
        if row is not None:
            return
        now = _now_iso()
        inherited_theme = validate_theme(self.get_setting("theme", "dark"))
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO profiles (
                    id, name, avatar_icon, avatar_color, theme, pin_hash, pin_hint, created_at, last_used_at
                ) VALUES (1, ?, '', ?, ?, '', '', ?, ?)
                """,
                (DEFAULT_PROFILE_NAME, DEFAULT_AVATAR_COLOR, inherited_theme, now, now),
            )

    def _profile_exists(self, profile_id: int) -> bool:
        row = self._conn.execute("SELECT 1 FROM profiles WHERE id = ?", (int(profile_id),)).fetchone()
        return row is not None

    def profile_exists(self, profile_id: int) -> bool:
        """Lekkie sprawdzenie istnienia profilu bez kosztownego LEFT JOIN z tabelą perfumes."""
        return self._profile_exists(profile_id)

    def _shop_exists(self, shop_id: int, profile_id: int) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM shops WHERE id = ? AND profile_id = ?",
            (int(shop_id), int(profile_id)),
        ).fetchone()
        return row is not None

    def _resolve_initial_profile_id(self, requested_id: int | None) -> int:
        if requested_id is not None and self._profile_exists(requested_id):
            return int(requested_id)
        last_raw = self.get_setting("last_profile_id", "")
        if last_raw.isascii() and last_raw.isdigit():
            last_id = int(last_raw)
            if self._profile_exists(last_id):
                return last_id
        row = self._conn.execute("SELECT id FROM profiles ORDER BY id ASC LIMIT 1").fetchone()
        if row is None:
            raise RuntimeError("Brak profilu startowego w bazie danych.")
        return int(row["id"])

    def _resolve_profile_id(self, profile_id: int | None = None) -> int:
        return self._active_profile_id if profile_id is None else int(profile_id)

    def __enter__(self) -> PerfumeDatabase:
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._conn.close()
        finally:
            if self._temp_images_dir is not None:
                with contextlib.suppress(OSError):
                    self._temp_images_dir.cleanup()
                self._temp_images_dir = None

    # ------------------------------------------------------------------
    # Zarządzanie profilami użytkowników (CRUD + PIN)
    # ------------------------------------------------------------------
    @property
    def active_profile_id(self) -> int:
        return self._active_profile_id

    # ------------------------------------------------------------------
    # Operacje na perfumach (w pełni izolowane per profile_id)
    # ------------------------------------------------------------------
    _PERFUME_SELECT = PERFUME_SELECT_SQL

    def _row_to_perfume(self, row: sqlite3.Row) -> Perfume:
        accords_json = row["accords_json"]
        if accords_json:
            try:
                accords_raw = json.loads(accords_json)
            except (json.JSONDecodeError, TypeError):
                accords_raw = []
            accords = [Accord.from_dict(a) for a in accords_raw if isinstance(a, dict)] if isinstance(accords_raw, list) else []
        else:
            accords = []

        raw_shop_id = row["shop_id"]
        shop_id = int(raw_shop_id) if raw_shop_id is not None else None
        shop_name = str(row["shop_name"] or "")
        raw_rem = row["remaining_pct"]
        remaining_pct = max(0, min(100, int(raw_rem))) if raw_rem is not None else None
        list_type = row["list_type"]

        return Perfume(
            id=int(row["id"]),
            profile_id=int(row["profile_id"]),
            name=row["name"],
            raw_input=row["raw_input"],
            brand=row["brand"],
            official_name=row["official_name"],
            list_type=list_type,
            shop_id=shop_id if list_type == "shop" else None,
            shop_name=shop_name if list_type == "shop" else "",
            rank_position=int(row["rank_position"]),
            tier=row["tier"],
            user_notes=row["user_notes"],
            user_rating=_sanitize_rating(row["user_rating"] or 0.0),
            volume=row["volume"],
            item_kind=row["item_kind"],
            price=row["price"],
            remaining_pct=remaining_pct,
            user_tags=_loads_str_list(row["user_tags_json"]),
            fragrantica_url=row["fragrantica_url"],
            fragrantica_en_url=row["fragrantica_en_url"],
            parfumo_url=row["parfumo_url"],
            scento_url=row["scento_url"],
            perfumehub_url=row["perfumehub_url"],
            image_url=row["image_url"],
            image_local_path=row["image_local_path"],
            release_year=row["release_year"],
            gender=row["gender"],
            concentration=row["concentration"],
            perfumer=row["perfumer"],
            family=row["family"],
            subfamily=row["subfamily"],
            description=row["description"],
            character_words=_loads_str_list(row["character_words_json"]),
            signature_materials=_loads_str_list(row["signature_materials_json"]),
            similar_perfumes=_loads_str_list(row["similar_perfumes_json"]),
            accords=accords,
            notes=PerfumeNotes.from_dict(_loads_json_dict(row["notes_json"])),
            metrics=PerformanceMetrics.from_dict(_loads_json_dict(row["metrics_json"])),
            enrichment_status=row["enrichment_status"],
            enrichment_sources=_loads_str_list(row["enrichment_sources_json"]),
            enrichment_error=row["enrichment_error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _next_rank(
        self,
        list_type: str,
        *,
        shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> int:
        pid = self._resolve_profile_id(profile_id)
        if list_type == "shop" and shop_id is not None:
            cur = self._conn.execute(
                "SELECT COALESCE(MAX(rank_position), -1) + 1 FROM perfumes "
                "WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ?",
                (pid, int(shop_id)),
            )
        else:
            cur = self._conn.execute(
                "SELECT COALESCE(MAX(rank_position), -1) + 1 FROM perfumes WHERE profile_id = ? AND list_type = ?",
                (pid, list_type),
            )
        return int(cur.fetchone()[0])

    def cached_image_path_for_url(self, image_url: str) -> str:
        """Zwraca lokalną ścieżkę zdjęcia flakonu, jeśli plik istnieje w cache (pojedynczy syscall stat)."""
        dest = bottle_image_path(image_url, self.images_dir)
        if dest is not None:
            try:
                if dest.stat().st_size > 500:
                    return str(dest)
            except OSError:
                return ""
        return ""

    def list_perfumes(
        self,
        list_type: str | None = "owned",
        *,
        shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> list[Perfume]:
        pid = self._resolve_profile_id(profile_id)
        if list_type is None:
            cur = self._conn.execute(
                f"""
                {self._PERFUME_SELECT}
                WHERE p.profile_id = ?
                ORDER BY
                    CASE p.list_type WHEN 'owned' THEN 0 WHEN 'wishlist' THEN 1 WHEN 'shop' THEN 2 ELSE 3 END ASC,
                    COALESCE(p.shop_id, 0) ASC,
                    p.rank_position ASC,
                    p.id ASC
                """,
                (pid,),
            )
        elif list_type == "shop" and shop_id is not None:
            cur = self._conn.execute(
                f"""
                {self._PERFUME_SELECT}
                WHERE p.profile_id = ? AND p.list_type = 'shop' AND p.shop_id = ?
                ORDER BY p.rank_position ASC, p.id ASC
                """,
                (pid, int(shop_id)),
            )
        elif list_type == "shop":
            cur = self._conn.execute(
                f"""
                {self._PERFUME_SELECT}
                WHERE p.profile_id = ? AND p.list_type = 'shop'
                ORDER BY p.shop_id ASC, p.rank_position ASC, p.id ASC
                """,
                (pid,),
            )
        else:
            cur = self._conn.execute(
                f"""
                {self._PERFUME_SELECT}
                WHERE p.profile_id = ? AND p.list_type = ?
                ORDER BY p.rank_position ASC, p.id ASC
                """,
                (pid, list_type),
            )
        return [self._row_to_perfume(r) for r in cur.fetchall()]

    def get_perfume(
        self,
        perfume_id: int,
        *,
        profile_id: int | None = None,
    ) -> Perfume | None:
        pid = self._resolve_profile_id(profile_id)
        cur = self._conn.execute(
            f"{self._PERFUME_SELECT} WHERE p.id = ? AND p.profile_id = ?",
            (int(perfume_id), pid),
        )
        row = cur.fetchone()
        return self._row_to_perfume(row) if row else None

    @staticmethod
    def _insert_params(perfume: Perfume) -> tuple[object, ...]:
        return extract_perfume_column_values(perfume, PERFUME_INSERT_COLUMNS)

    _INSERT_SQL = PERFUME_INSERT_SQL

    def add_perfume(
        self,
        perfume: Perfume,
        *,
        preserve_rank: bool = False,
        shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> Perfume:
        return self.add_perfumes_bulk(
            [perfume],
            preserve_rank=preserve_rank,
            shop_id=shop_id,
            profile_id=profile_id,
        )[0]

    def _insert_perfumes_in_tx(
        self,
        items: list[Perfume],
        *,
        pid: int,
        now: str,
        preserve_rank: bool,
        shop_id: int | None,
        shop_cache: tuple[dict[int, str], dict[str, tuple[int, str]]],
        next_ranks: dict[tuple[str, int | None], int],
        cached_image_paths: dict[str, str] | None = None,
    ) -> list[tuple[Perfume, Perfume, int]]:
        inserted: list[tuple[Perfume, Perfume, int]] = []
        used_preserved_ranks: dict[tuple[str, int | None], set[int]] = {}
        preserved_buckets: set[tuple[str, int | None]] = set()
        for perfume in items:
            work = copy.copy(perfume)
            work.profile_id = pid
            if not work.created_at:
                work.created_at = now
            work.updated_at = now
            work.tier = _sanitize_tier(work.tier)
            work.user_rating = _sanitize_rating(work.user_rating)
            if work.list_type not in VALID_LIST_TYPES:
                work.list_type = "owned"
            if work.list_type == "shop":
                resolved_sid, resolved_sname = self._resolve_shop_in_tx(
                    pid=pid,
                    explicit_shop_id=shop_id,
                    perfume_shop_id=work.shop_id,
                    perfume_shop_name=work.shop_name,
                    shop_cache=shop_cache,
                )
                work.shop_id = resolved_sid
                work.shop_name = resolved_sname
            else:
                work.shop_id = None
                work.shop_name = ""

            rank_key = (work.list_type, work.shop_id if work.list_type == "shop" else None)
            if not preserve_rank:
                if rank_key not in next_ranks:
                    next_ranks[rank_key] = self._next_rank(
                        work.list_type,
                        shop_id=work.shop_id,
                        profile_id=pid,
                    )
                work.rank_position = next_ranks[rank_key]
                next_ranks[rank_key] += 1
            else:
                if rank_key not in used_preserved_ranks:
                    if work.list_type == "shop" and work.shop_id is not None:
                        ex_rows = self._conn.execute(
                            "SELECT rank_position FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ?",
                            (pid, work.shop_id),
                        ).fetchall()
                    else:
                        ex_rows = self._conn.execute(
                            "SELECT rank_position FROM perfumes WHERE profile_id = ? AND list_type = ?",
                            (pid, work.list_type),
                        ).fetchall()
                    used_preserved_ranks[rank_key] = {int(r["rank_position"]) for r in ex_rows}
                seen = used_preserved_ranks[rank_key]
                if work.rank_position in seen or work.rank_position < 0:
                    work.rank_position = (max(seen) + 1) if seen else 0
                seen.add(work.rank_position)
                preserved_buckets.add(rank_key)
            if not work.image_local_path and work.image_url:
                if cached_image_paths is not None:
                    work.image_local_path = cached_image_paths.get(work.image_url, "")
                else:
                    work.image_local_path = self.cached_image_path_for_url(work.image_url)
            cur = self._conn.execute(self._INSERT_SQL, self._insert_params(work))
            inserted.append((perfume, work, int(cur.lastrowid)))
        if preserved_buckets:
            for lt, sid in preserved_buckets:
                self._reindex_in_tx(lt, pid, shop_id=sid)
            # Zsynchronizuj rank_position w obiektach zwracanych w pamięci z wartościami po reindeksacji w SQLite
            new_ids = [new_id for _, _, new_id in inserted]
            rank_by_id: dict[int, int] = {}
            for chunk in iter_chunks(new_ids):
                ph = ",".join("?" for _ in chunk)
                for row in self._conn.execute(
                    f"SELECT id, rank_position FROM perfumes WHERE id IN ({ph})",
                    chunk,
                ).fetchall():
                    rank_by_id[int(row["id"])] = int(row["rank_position"])
            for _orig, work, new_id in inserted:
                if new_id in rank_by_id:
                    work.rank_position = rank_by_id[new_id]
        return inserted

    @staticmethod
    def _commit_staged_perfumes(inserted: Sequence[tuple[Perfume, Perfume, int]]) -> None:
        for orig, work, new_id in inserted:
            orig.id = new_id
            orig.profile_id = work.profile_id
            orig.created_at = work.created_at
            orig.updated_at = work.updated_at
            orig.tier = work.tier
            orig.user_rating = work.user_rating
            orig.list_type = work.list_type
            orig.shop_id = work.shop_id
            orig.shop_name = work.shop_name
            orig.rank_position = work.rank_position
            orig.image_local_path = work.image_local_path

    def add_perfumes_bulk(
        self,
        perfumes: Iterable[Perfume],
        *,
        preserve_rank: bool = False,
        shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> list[Perfume]:
        """Dodaje wiele perfum do wskazanego (lub aktywnego) profilu w jednej transakcji SQLite."""
        items = list(perfumes)
        if not items:
            return []
        pid = self._resolve_profile_id(profile_id)
        now = _now_iso()
        next_ranks: dict[tuple[str, int | None], int] = {}
        cached_image_paths = {
            p.image_url: self.cached_image_path_for_url(p.image_url)
            for p in items
            if not p.image_local_path and p.image_url
        }
        with self._conn:
            shop_cache = self._load_shop_cache_in_tx(pid)
            inserted = self._insert_perfumes_in_tx(
                items,
                pid=pid,
                now=now,
                preserve_rank=preserve_rank,
                shop_id=shop_id,
                shop_cache=shop_cache,
                next_ranks=next_ranks,
                cached_image_paths=cached_image_paths,
            )
        # Mutuj obiekty wywołującego dopiero po udanym commicie transakcji
        self._commit_staged_perfumes(inserted)
        return items

    _UPDATE_SQL = PERFUME_UPDATE_SQL

    @staticmethod
    def _update_params(perfume: Perfume, profile_id: int) -> tuple[object, ...]:
        return (
            *extract_perfume_column_values(perfume, PERFUME_UPDATE_COLUMNS),
            perfume.id,
            profile_id,
        )

    def _update_perfumes_in_tx(
        self,
        items: list[Perfume],
        *,
        pid: int,
        now: str,
        shop_cache: tuple[dict[int, str], dict[str, tuple[int, str]]],
        resolve_cached_image: bool = True,
        cached_image_paths: dict[str, str] | None = None,
    ) -> list[tuple[Perfume, Perfume]]:
        # Pobierz istniejące ID paczkami, aby nie tworzyć fantomowych sklepów dla nieistniejących rekordów
        target_ids: list[int] = []
        for p in items:
            if p.id is None:
                raise ValueError("Wymagane jest ID perfumu (Perfume.id) do aktualizacji.")
            if p.list_type not in VALID_LIST_TYPES:
                raise ValueError(f"Nieprawidłowa lista: {p.list_type}")
            target_ids.append(int(p.id))

        existing_ids: set[int] = set()
        for chunk in iter_chunks(target_ids):
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT id FROM perfumes WHERE profile_id = ? AND id IN ({placeholders})",
                [pid, *chunk],
            ).fetchall()
            existing_ids.update(int(r["id"]) for r in rows)

        update_rows: list[tuple[object, ...]] = []
        staged: list[tuple[Perfume, Perfume]] = []
        for p in items:
            if p.id is None or int(p.id) not in existing_ids:
                continue
            work = copy.copy(p)
            work.updated_at = now
            work.tier = _sanitize_tier(work.tier)
            work.user_rating = _sanitize_rating(work.user_rating)
            if work.list_type == "shop":
                resolved_sid, resolved_sname = self._resolve_shop_in_tx(
                    pid=pid,
                    perfume_shop_id=work.shop_id,
                    perfume_shop_name=work.shop_name,
                    shop_cache=shop_cache,
                )
                work.shop_id = resolved_sid
                work.shop_name = resolved_sname
            else:
                work.shop_id = None
                work.shop_name = ""
            if resolve_cached_image and not work.image_local_path and work.image_url:
                if cached_image_paths is not None:
                    work.image_local_path = cached_image_paths.get(work.image_url, "")
                else:
                    work.image_local_path = self.cached_image_path_for_url(work.image_url)
            update_rows.append(self._update_params(work, pid))
            staged.append((p, work))

        if update_rows:
            self._conn.executemany(self._UPDATE_SQL, update_rows)
        return staged

    @staticmethod
    def _commit_staged_updates(staged: Sequence[tuple[Perfume, Perfume]]) -> None:
        for orig, work in staged:
            orig.updated_at = work.updated_at
            orig.tier = work.tier
            orig.user_rating = work.user_rating
            orig.shop_id = work.shop_id
            orig.shop_name = work.shop_name
            orig.image_local_path = work.image_local_path

    def update_perfume(
        self,
        perfume: Perfume,
        *,
        profile_id: int | None = None,
        resolve_cached_image: bool = True,
    ) -> None:
        self.update_perfumes_bulk([perfume], profile_id=profile_id, resolve_cached_image=resolve_cached_image)

    def update_perfumes_bulk(
        self,
        perfumes: Iterable[Perfume],
        *,
        profile_id: int | None = None,
        resolve_cached_image: bool = True,
    ) -> None:
        """Aktualizuje wiele rekordów w ramach wskazanego/aktywnego profilu w jednej transakcji SQLite."""
        items = list(perfumes)
        if not items:
            return
        pid = self._resolve_profile_id(profile_id)
        now = _now_iso()
        cached_image_paths = (
            {
                p.image_url: self.cached_image_path_for_url(p.image_url)
                for p in items
                if not p.image_local_path and p.image_url
            }
            if resolve_cached_image
            else {}
        )
        with self._conn:
            shop_cache = self._load_shop_cache_in_tx(pid)
            staged = self._update_perfumes_in_tx(
                items,
                pid=pid,
                now=now,
                shop_cache=shop_cache,
                resolve_cached_image=resolve_cached_image,
                cached_image_paths=cached_image_paths,
            )
        self._commit_staged_updates(staged)

    def set_enrichment_status_bulk(
        self,
        perfume_ids: Iterable[int],
        status: str,
        *,
        profile_id: int | None = None,
    ) -> None:
        """Zbiorczo ustawia status wzbogacania (np. 'fetching') w jednej transakcji SQLite."""
        ids = [int(pid) for pid in perfume_ids]
        if not ids:
            return
        prof_id = self._resolve_profile_id(profile_id)
        now = _now_iso()
        with self._conn:
            self._conn.executemany(
                "UPDATE perfumes SET enrichment_status = ?, updated_at = ? WHERE id = ? AND profile_id = ?",
                [(status, now, item_id, prof_id) for item_id in ids],
            )

    def update_user_fields(
        self,
        perfume_id: int,
        *,
        name: str | None = None,
        user_notes: str | None = None,
        user_rating: float | None = None,
        volume: str | None = None,
        item_kind: str | None = None,
        price: str | None = None,
        remaining_pct: int | None = None,
        update_remaining_pct: bool = False,
        tier: str | None = None,
        user_tags: list[str] | None = None,
        metrics: PerformanceMetrics | None = None,
        parfumo_url: str | None = None,
        perfumehub_url: str | None = None,
        enrichment_sources: list[str] | None = None,
        enrichment_status: str | None = None,
        enrichment_error: str | None = None,
        brand: str | None = None,
        release_year: str | None = None,
        gender: str | None = None,
        concentration: str | None = None,
        perfumer: str | None = None,
        family: str | None = None,
        subfamily: str | None = None,
        description: str | None = None,
        accords: list[Accord] | None = None,
        notes: PerfumeNotes | None = None,
        profile_id: int | None = None,
    ) -> None:
        """Atomowo zapisuje pola użytkownika oraz (opcjonalnie) ręczne metryki/specyfikację w jednej transakcji."""
        prof_id = self._resolve_profile_id(profile_id)
        fields: list[str] = ["updated_at = ?"]
        values: list[object] = [_now_iso()]

        if name is not None:
            clean_name = name.strip()
            if clean_name:
                fields.append("name = ?")
                values.append(clean_name)
        if user_notes is not None:
            fields.append("user_notes = ?")
            values.append(user_notes)
        if user_rating is not None:
            rv = float(user_rating)
            if math.isfinite(rv):
                fields.append("user_rating = ?")
                values.append(max(0.0, min(10.0, rv)))
        if volume is not None:
            fields.append("volume = ?")
            values.append(volume.strip())
        if item_kind is not None:
            fields.append("item_kind = ?")
            values.append(item_kind.strip())
        if price is not None:
            fields.append("price = ?")
            values.append(price.strip())
        if update_remaining_pct:
            fields.append("remaining_pct = ?")
            values.append(max(0, min(100, int(remaining_pct))) if remaining_pct is not None else None)
        if tier is not None:
            clean_tier = tier.strip().upper()
            if clean_tier in ("", *VALID_TIERS):
                fields.append("tier = ?")
                values.append(clean_tier)
        if user_tags is not None:
            fields.append("user_tags_json = ?")
            values.append(json.dumps(user_tags, ensure_ascii=False))
        if metrics is not None:
            fields.append("metrics_json = ?")
            values.append(json.dumps(metrics.to_dict(), ensure_ascii=False))
        if parfumo_url is not None:
            raw_url = parfumo_url.strip()
            if not raw_url:
                fields.append("parfumo_url = ?")
                values.append("")
            else:
                safe_url = normalize_http_url(raw_url)
                if safe_url:
                    fields.append("parfumo_url = ?")
                    values.append(safe_url)
        if perfumehub_url is not None:
            raw_ph = perfumehub_url.strip()
            if not raw_ph:
                fields.append("perfumehub_url = ?")
                values.append("")
            else:
                safe_ph = normalize_http_url(raw_ph)
                if safe_ph:
                    fields.append("perfumehub_url = ?")
                    values.append(safe_ph)
        if enrichment_sources is not None:
            fields.append("enrichment_sources_json = ?")
            values.append(json.dumps(enrichment_sources, ensure_ascii=False))
        if enrichment_status is not None and enrichment_status in ("pending", "fetching", "done", "partial", "not_found", "error"):
            fields.append("enrichment_status = ?")
            values.append(enrichment_status)
        if enrichment_error is not None:
            fields.append("enrichment_error = ?")
            values.append(enrichment_error)
        for col_name, raw_val in (
            ("brand", brand),
            ("release_year", release_year),
            ("gender", gender),
            ("concentration", concentration),
            ("perfumer", perfumer),
            ("family", family),
            ("subfamily", subfamily),
            ("description", description),
        ):
            if raw_val is not None:
                fields.append(f"{col_name} = ?")
                values.append(raw_val.strip())
        if accords is not None:
            fields.append("accords_json = ?")
            values.append(json.dumps([a.to_dict() for a in accords], ensure_ascii=False))
        if notes is not None:
            fields.append("notes_json = ?")
            values.append(json.dumps(notes.to_dict(), ensure_ascii=False))

        if len(fields) <= 1:
            return

        values.extend([int(perfume_id), prof_id])
        with self._conn:
            self._conn.execute(
                f"UPDATE perfumes SET {', '.join(fields)} WHERE id = ? AND profile_id = ?",
                values,
            )

    def reset_stuck_fetching(
        self,
        perfume_ids: Iterable[int] | None = None,
        *,
        profile_id: int | None = None,
        all_profiles: bool = False,
    ) -> int:
        """Resetuje zawieszone statusy 'fetching' na 'done' (gdy ma źródła) albo 'pending' w jednej transakcji."""
        now = _now_iso()
        ids = [int(x) for x in perfume_ids] if perfume_ids is not None else None
        if ids is not None and not ids:
            return 0

        base_clauses = ["enrichment_status = 'fetching'"]
        base_params: list[object] = []
        if not all_profiles:
            base_clauses.append("profile_id = ?")
            base_params.append(self._resolve_profile_id(profile_id))

        with self._conn:
            rows: list[sqlite3.Row] = []
            if ids is None:
                cur = self._conn.execute(
                    "SELECT id, enrichment_sources_json, fragrantica_url, fragrantica_en_url, parfumo_url, scento_url, perfumehub_url "
                    f"FROM perfumes WHERE {' AND '.join(base_clauses)}",
                    base_params,
                )
                rows = cur.fetchall()
            else:
                for chunk in iter_chunks(ids):
                    placeholders = ",".join("?" for _ in chunk)
                    where_sql = " AND ".join([*base_clauses, f"id IN ({placeholders})"])
                    cur = self._conn.execute(
                        "SELECT id, enrichment_sources_json, fragrantica_url, fragrantica_en_url, parfumo_url, scento_url, perfumehub_url "
                        f"FROM perfumes WHERE {where_sql}",
                        [*base_params, *chunk],
                    )
                    rows.extend(cur.fetchall())

            if not rows:
                return 0

            updates: list[tuple[str, str, int]] = []
            for row in rows:
                sources = _loads_str_list(row["enrichment_sources_json"])
                has_link = any(
                    row[col]
                    for col in ("fragrantica_url", "fragrantica_en_url", "parfumo_url", "scento_url", "perfumehub_url")
                )
                new_status = "done" if sources else ("partial" if has_link else "pending")
                updates.append((new_status, now, int(row["id"])))
            self._conn.executemany(
                "UPDATE perfumes SET enrichment_status = ?, updated_at = ? WHERE id = ?",
                updates,
            )
        return len(updates)

    def reorder_perfumes(
        self,
        ordered_ids: Iterable[int],
        list_type: str = "owned",
        *,
        shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> None:
        """Zapisuje nową kolejność rankingu (po przeciągnięciu klocków) z deduplikacją ID i gwarancją ciągłości rang."""
        if list_type not in VALID_LIST_TYPES:
            raise ValueError(f"Nieprawidłowa lista: {list_type}")
        ids = list(dict.fromkeys(int(pid) for pid in ordered_ids))
        if not ids:
            return
        if list_type == "shop" and shop_id is None:
            raise ValueError("shop_id jest wymagane przy zmianie kolejności w ofercie sklepu.")
        prof_id = self._resolve_profile_id(profile_id)
        now = _now_iso()
        with self._conn:
            if list_type == "shop" and shop_id is not None:
                sid = int(shop_id)
                cur_rows = self._conn.execute(
                    "SELECT id, rank_position FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ? "
                    "ORDER BY rank_position ASC, id ASC",
                    (prof_id, sid),
                ).fetchall()
                existing_order = [int(r["id"]) for r in cur_rows]
                old_rank_map = {int(r["id"]): int(r["rank_position"]) for r in cur_rows}
                existing_set = set(existing_order)
                merged = [pid for pid in ids if pid in existing_set]
                merged_set = set(merged)
                merged.extend(pid for pid in existing_order if pid not in merged_set)
                params = [
                    (pos, now, pid, sid, prof_id)
                    for pos, pid in enumerate(merged)
                    if old_rank_map.get(pid) != pos
                ]
                if params:
                    self._conn.executemany(
                        "UPDATE perfumes SET rank_position = ?, updated_at = ? "
                        "WHERE id = ? AND list_type = 'shop' AND shop_id = ? AND profile_id = ?",
                        params,
                    )
            else:
                cur_rows = self._conn.execute(
                    "SELECT id, rank_position FROM perfumes WHERE profile_id = ? AND list_type = ? "
                    "ORDER BY rank_position ASC, id ASC",
                    (prof_id, list_type),
                ).fetchall()
                existing_order = [int(r["id"]) for r in cur_rows]
                old_rank_map = {int(r["id"]): int(r["rank_position"]) for r in cur_rows}
                existing_set = set(existing_order)
                merged = [pid for pid in ids if pid in existing_set]
                merged_set = set(merged)
                merged.extend(pid for pid in existing_order if pid not in merged_set)
                params = [
                    (pos, now, pid, list_type, prof_id)
                    for pos, pid in enumerate(merged)
                    if old_rank_map.get(pid) != pos
                ]
                if params:
                    self._conn.executemany(
                        "UPDATE perfumes SET rank_position = ?, updated_at = ? "
                        "WHERE id = ? AND list_type = ? AND profile_id = ?",
                        params,
                    )

    def move_to_list(
        self,
        perfume_id: int,
        target_list_type: str,
        *,
        target_shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> None:
        """Przenosi perfum między listami (lub między sklepami) w ramach profilu i atomowo porządkuje ranking."""
        if target_list_type not in VALID_LIST_TYPES:
            raise ValueError(f"Nieprawidłowa lista docelowa: {target_list_type}")
        prof_id = self._resolve_profile_id(profile_id)
        with self._conn:
            row = self._conn.execute(
                "SELECT list_type, shop_id FROM perfumes WHERE id = ? AND profile_id = ?",
                (int(perfume_id), prof_id),
            ).fetchone()
            if row is None:
                return
            old_type = str(row["list_type"])
            old_shop_id = int(row["shop_id"]) if row["shop_id"] is not None else None
            resolved_shop_id: int | None = None
            if target_list_type == "shop":
                resolved_shop_id, _ = self._resolve_shop_in_tx(
                    pid=prof_id,
                    explicit_shop_id=target_shop_id,
                )
            if old_type == target_list_type and (target_list_type != "shop" or old_shop_id == resolved_shop_id):
                return
            new_rank = self._next_rank(target_list_type, shop_id=resolved_shop_id, profile_id=prof_id)
            if old_type == "owned" and target_list_type != "owned":
                self._conn.execute(
                    "UPDATE perfumes SET list_type = ?, shop_id = ?, rank_position = ?, remaining_pct = NULL, updated_at = ? "
                    "WHERE id = ? AND profile_id = ?",
                    (target_list_type, resolved_shop_id, new_rank, _now_iso(), int(perfume_id), prof_id),
                )
            else:
                self._conn.execute(
                    "UPDATE perfumes SET list_type = ?, shop_id = ?, rank_position = ?, updated_at = ? "
                    "WHERE id = ? AND profile_id = ?",
                    (target_list_type, resolved_shop_id, new_rank, _now_iso(), int(perfume_id), prof_id),
                )
            self._reindex_in_tx(old_type, prof_id, shop_id=old_shop_id if old_type == "shop" else None)

    @staticmethod
    def _clone_perfume_within_profile(
        src: Perfume,
        *,
        target_list_type: str,
        profile_id: int,
    ) -> Perfume:
        clone = copy.deepcopy(src)
        clone.id = None
        clone.profile_id = int(profile_id)
        clone.list_type = target_list_type
        clone.shop_id = None
        clone.shop_name = ""
        clone.rank_position = 0
        if src.list_type == "owned" and target_list_type != "owned":
            clone.remaining_pct = None
        clone.created_at = ""
        clone.updated_at = ""
        clone.enrichment_error = ""
        if clone.enrichment_status == "fetching":
            clone.enrichment_status = "done" if clone.enrichment_sources else "pending"
        return clone

    def copy_perfume_to_list(
        self,
        perfume_id: int,
        target_list_type: str,
        *,
        target_shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> Perfume | None:
        """Atomowo kopiuje perfum do innej listy lub sklepu w ramach tego samego profilu (oryginał pozostaje nietknięty)."""
        copied = self.bulk_copy_to_list(
            [int(perfume_id)],
            target_list_type,
            target_shop_id=target_shop_id,
            profile_id=profile_id,
        )
        return copied[0] if copied else None

    def bulk_copy_to_list(
        self,
        perfume_ids: Iterable[int],
        target_list_type: str,
        *,
        target_shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> list[Perfume]:
        """Atomowo kopiuje wiele perfum do wskazanej listy lub sklepu w jednej transakcji SQLite."""
        if target_list_type not in VALID_LIST_TYPES:
            raise ValueError(f"Nieprawidłowa lista docelowa: {target_list_type}")
        ids = list(dict.fromkeys(int(pid) for pid in perfume_ids))
        if not ids:
            return []
        prof_id = self._resolve_profile_id(profile_id)
        now = _now_iso()
        next_ranks: dict[tuple[str, int | None], int] = {}
        inserted: list[tuple[Perfume, Perfume, int]] = []

        with self._conn:
            if target_list_type == "shop" and target_shop_id is not None and not self._shop_exists(target_shop_id, prof_id):
                raise ValueError(f"Docelowy sklep o ID {target_shop_id} nie istnieje.")
            by_id = self._get_perfumes_by_ids(ids, profile_id=prof_id)
            if not by_id:
                return []

            shop_cache = self._load_shop_cache_in_tx(prof_id)
            resolved_shop_id: int | None = None
            if target_list_type == "shop":
                if target_shop_id is not None:
                    resolved_shop_id = int(target_shop_id)
                elif shop_cache[0]:
                    resolved_shop_id = next(iter(shop_cache[0]))

            clones: list[Perfume] = []
            for item_id in ids:
                src = by_id.get(item_id)
                if src is None:
                    continue
                if src.list_type == target_list_type and (target_list_type != "shop" or src.shop_id == resolved_shop_id):
                    continue
                clones.append(
                    self._clone_perfume_within_profile(src, target_list_type=target_list_type, profile_id=prof_id)
                )
            if not clones:
                return []
            if target_list_type == "shop" and resolved_shop_id is None:
                resolved_shop_id, _ = self._resolve_shop_in_tx(pid=prof_id, shop_cache=shop_cache)

            inserted = self._insert_perfumes_in_tx(
                clones,
                pid=prof_id,
                now=now,
                preserve_rank=False,
                shop_id=resolved_shop_id if target_list_type == "shop" else None,
                shop_cache=shop_cache,
                next_ranks=next_ranks,
            )

        self._commit_staged_perfumes(inserted)
        return [orig for orig, _work, _nid in inserted]

    def delete_perfume(self, perfume_id: int, *, profile_id: int | None = None) -> None:
        prof_id = self._resolve_profile_id(profile_id)
        with self._conn:
            row = self._conn.execute(
                "SELECT list_type, shop_id FROM perfumes WHERE id = ? AND profile_id = ?",
                (int(perfume_id), prof_id),
            ).fetchone()
            if row is None:
                return
            list_type = str(row["list_type"])
            shop_id = int(row["shop_id"]) if row["shop_id"] is not None else None
            self._conn.execute(
                "DELETE FROM perfumes WHERE id = ? AND profile_id = ?",
                (int(perfume_id), prof_id),
            )
            self._reindex_in_tx(list_type, prof_id, shop_id=shop_id if list_type == "shop" else None)
            self._prune_ranking_excluded_ids_in_tx(prof_id, {int(perfume_id)})

    def bulk_update_user_fields(
        self,
        perfume_ids: Iterable[int],
        *,
        tier: str | None = None,
        user_rating: float | None = None,
        item_kind: str | None = None,
        volume: str | None = None,
        price: str | None = None,
        remaining_pct: int | None = None,
        update_remaining_pct: bool = False,
        add_tag: str | None = None,
        remove_tag: str | None = None,
        profile_id: int | None = None,
    ) -> int:
        """Atomowo aktualizuje pola użytkownika (tier, forma, pojemność, cena, poziom flakonu, tagi) dla wielu perfum naraz."""
        ids = list(dict.fromkeys(int(pid) for pid in perfume_ids))
        if not ids:
            return 0
        prof_id = self._resolve_profile_id(profile_id)
        now = _now_iso()

        clean_tier: str | None = None
        if tier is not None:
            cand_tier = tier.strip().upper()
            if cand_tier not in ("", *VALID_TIERS):
                raise ValueError(f"Nieprawidłowy tier: {tier}")
            clean_tier = cand_tier

        clean_add_tag = add_tag.strip() if add_tag else ""
        clean_remove_tag = remove_tag.strip().lower() if remove_tag else ""

        static_fields: list[str] = []
        static_values: list[object] = []
        if clean_tier is not None:
            static_fields.append("tier = ?")
            static_values.append(clean_tier)
        if user_rating is not None:
            static_fields.append("user_rating = ?")
            static_values.append(max(0.0, min(10.0, round(float(user_rating), 1))))
        if item_kind is not None:
            static_fields.append("item_kind = ?")
            static_values.append(item_kind.strip())
        if volume is not None:
            static_fields.append("volume = ?")
            static_values.append(volume.strip())
        if price is not None:
            static_fields.append("price = ?")
            static_values.append(price.strip())
        if update_remaining_pct:
            clamped_pct = max(0, min(100, int(remaining_pct))) if remaining_pct is not None else None
            static_fields.append("remaining_pct = ?")
            static_values.append(clamped_pct)

        needs_tags = bool(clean_add_tag or clean_remove_tag)
        if not static_fields and not needs_tags:
            return 0

        updated = 0
        with self._conn:
            if not needs_tags:
                set_clause = ", ".join(["updated_at = ?", *static_fields])
                for chunk in iter_chunks(ids):
                    placeholders = ",".join("?" for _ in chunk)
                    cur = self._conn.execute(
                        f"UPDATE perfumes SET {set_clause} WHERE profile_id = ? AND id IN ({placeholders})",
                        [now, *static_values, prof_id, *chunk],
                    )
                    updated += cur.rowcount
            else:
                set_clause = ", ".join(["updated_at = ?", *static_fields, "user_tags_json = ?"])
                update_params: list[tuple[object, ...]] = []
                for chunk in iter_chunks(ids):
                    placeholders = ",".join("?" for _ in chunk)
                    rows = self._conn.execute(
                        f"SELECT id, user_tags_json FROM perfumes WHERE profile_id = ? AND id IN ({placeholders})",
                        [prof_id, *chunk],
                    ).fetchall()
                    for row in rows:
                        tags = [t.strip() for t in _loads_str_list(row["user_tags_json"]) if t.strip()]
                        if clean_remove_tag:
                            tags = [t for t in tags if t.lower() != clean_remove_tag]
                        if clean_add_tag and not any(t.lower() == clean_add_tag.lower() for t in tags):
                            tags.append(clean_add_tag)
                        update_params.append(
                            (now, *static_values, json.dumps(tags, ensure_ascii=False), int(row["id"]), prof_id)
                        )
                if update_params:
                    self._conn.executemany(
                        f"UPDATE perfumes SET {set_clause} WHERE id = ? AND profile_id = ?",
                        update_params,
                    )
                    updated = len(update_params)
        return updated

    def bulk_move_to_list(
        self,
        perfume_ids: Iterable[int],
        target_list_type: str,
        *,
        target_shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> int:
        """Atomowo przenosi wiele perfum na wskazaną listę lub do innego sklepu i porządkuje rankingi."""
        if target_list_type not in VALID_LIST_TYPES:
            raise ValueError(f"Nieprawidłowa lista docelowa: {target_list_type}")
        ids = list(dict.fromkeys(int(pid) for pid in perfume_ids))
        if not ids:
            return 0
        prof_id = self._resolve_profile_id(profile_id)
        now = _now_iso()
        affected_old_buckets: set[tuple[str, int | None]] = set()

        with self._conn:
            if target_list_type == "shop" and target_shop_id is not None and not self._shop_exists(target_shop_id, prof_id):
                raise ValueError(f"Sklep o ID {target_shop_id} nie istnieje w tym profilu.")

            # Pobierz wszystkie wskazane pozycje paczkami PRZED ewentualnym tworzeniem domyślnego sklepu
            row_map: dict[int, tuple[str, int | None]] = {}
            for chunk in iter_chunks(ids):
                placeholders = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    f"SELECT id, list_type, shop_id FROM perfumes WHERE profile_id = ? AND id IN ({placeholders})",
                    [prof_id, *chunk],
                ).fetchall()
                for row in rows:
                    row_map[int(row["id"])] = (
                        str(row["list_type"]),
                        int(row["shop_id"]) if row["shop_id"] is not None else None,
                    )
            if not row_map:
                return 0

            resolved_shop_id: int | None = None
            if target_list_type == "shop":
                if target_shop_id is not None:
                    resolved_shop_id = int(target_shop_id)
                else:
                    first_shop = self._conn.execute(
                        "SELECT id FROM shops WHERE profile_id = ? ORDER BY id ASC LIMIT 1",
                        (prof_id,),
                    ).fetchone()
                    if first_shop is not None:
                        resolved_shop_id = int(first_shop["id"])

            to_move: list[tuple[int, str, int | None]] = []
            for item_id in ids:
                meta = row_map.get(item_id)
                if meta is None:
                    continue
                old_lt, old_sid = meta
                if old_lt == target_list_type and (target_list_type != "shop" or old_sid == resolved_shop_id):
                    continue
                to_move.append((item_id, old_lt, old_sid))

            if not to_move:
                return 0

            if target_list_type == "shop" and resolved_shop_id is None:
                resolved_shop_id, _ = self._resolve_shop_in_tx(pid=prof_id, explicit_shop_id=None)

            next_rank = self._next_rank(target_list_type, shop_id=resolved_shop_id, profile_id=prof_id)
            update_params_keep: list[tuple[object, ...]] = []
            update_params_clear: list[tuple[object, ...]] = []
            for item_id, old_lt, old_sid in to_move:
                affected_old_buckets.add((old_lt, old_sid if old_lt == "shop" else None))
                row_p = (target_list_type, resolved_shop_id, next_rank, now, item_id, prof_id)
                if old_lt == "owned" and target_list_type != "owned":
                    update_params_clear.append(row_p)
                else:
                    update_params_keep.append(row_p)
                next_rank += 1

            if update_params_keep:
                self._conn.executemany(
                    "UPDATE perfumes SET list_type = ?, shop_id = ?, rank_position = ?, updated_at = ? "
                    "WHERE id = ? AND profile_id = ?",
                    update_params_keep,
                )
            if update_params_clear:
                self._conn.executemany(
                    "UPDATE perfumes SET list_type = ?, shop_id = ?, rank_position = ?, remaining_pct = NULL, updated_at = ? "
                    "WHERE id = ? AND profile_id = ?",
                    update_params_clear,
                )
            for old_lt, old_sid in affected_old_buckets:
                self._reindex_in_tx(old_lt, prof_id, shop_id=old_sid)
        return len(update_params_keep) + len(update_params_clear)

    def bulk_delete_perfumes(
        self,
        perfume_ids: Iterable[int],
        *,
        profile_id: int | None = None,
    ) -> int:
        """Atomowo usuwa wiele perfum z profilu i porządkuje pozycje w rankingu."""
        ids = list(dict.fromkeys(int(pid) for pid in perfume_ids))
        if not ids:
            return 0
        prof_id = self._resolve_profile_id(profile_id)
        deleted = 0
        affected_buckets: set[tuple[str, int | None]] = set()

        with self._conn:
            for chunk in iter_chunks(ids):
                placeholders = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    f"SELECT DISTINCT list_type, shop_id FROM perfumes WHERE profile_id = ? AND id IN ({placeholders})",
                    [prof_id, *chunk],
                ).fetchall()
                for r in rows:
                    lt = str(r["list_type"])
                    sid = int(r["shop_id"]) if r["shop_id"] is not None else None
                    affected_buckets.add((lt, sid if lt == "shop" else None))
                cur = self._conn.execute(
                    f"DELETE FROM perfumes WHERE profile_id = ? AND id IN ({placeholders})",
                    [prof_id, *chunk],
                )
                deleted += cur.rowcount
            for lt, sid in affected_buckets:
                self._reindex_in_tx(lt, prof_id, shop_id=sid)
            if deleted > 0:
                self._prune_ranking_excluded_ids_in_tx(prof_id, set(ids))
        return deleted

    def _prune_ranking_excluded_ids_in_tx(self, profile_id: int, removed_ids: set[int]) -> None:
        if not removed_ids:
            return
        key = f"ranking_excluded_ids_{int(profile_id)}"
        row = self._conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        if row is None or not row["value"]:
            return
        try:
            arr = json.loads(str(row["value"]))
            if not isinstance(arr, list):
                return
            cleaned = [int(x) for x in arr if str(x).isdigit() and int(x) not in removed_ids]
            if len(cleaned) != len(arr):
                self._conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(cleaned)),
                )
        except (ValueError, TypeError):
            return

    def clear_list(
        self,
        list_type: str,
        *,
        shop_id: int | None = None,
        profile_id: int | None = None,
    ) -> int:
        """Atomowo usuwa pozycje z danej listy profilu (lub konkretnego sklepu, gdy podano shop_id)."""
        if list_type not in VALID_LIST_TYPES:
            raise ValueError(f"Nieprawidłowa lista: {list_type}")
        prof_id = self._resolve_profile_id(profile_id)
        with self._conn:
            if list_type == "shop" and shop_id is not None:
                cur = self._conn.execute(
                    "DELETE FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ?",
                    (prof_id, int(shop_id)),
                )
            else:
                cur = self._conn.execute(
                    "DELETE FROM perfumes WHERE profile_id = ? AND list_type = ?",
                    (prof_id, list_type),
                )
            return cur.rowcount

    def cleanup_orphan_images(
        self,
        *,
        protected_names: Iterable[str] = (),
        min_age_seconds: float = 0.0,
        only_names: Iterable[str] | None = None,
    ) -> int:
        """Usuwa z katalogu images/ pliki miniaturek niepowiązane z żadnym perfumem (we wszystkich profilach)."""
        if not self.images_dir.exists():
            return 0
        targets = list(only_names) if only_names is not None else None
        if targets is not None and not any(targets):
            return 0
        cur = self._conn.execute("SELECT image_local_path FROM perfumes WHERE image_local_path != ''")
        used_names: set[str] = {_path_basename_lower(str(name)) for name in protected_names if name}
        for row in cur.fetchall():
            path_str = row["image_local_path"]
            if path_str:
                used_names.add(_path_basename_lower(str(path_str)))
        return remove_orphan_image_files(
            self.images_dir,
            used_names,
            min_age_seconds=min_age_seconds,
            only_names=targets,
        )

    def _reindex_in_tx(self, list_type: str, prof_id: int, *, shop_id: int | None = None) -> None:
        if list_type == "shop" and shop_id is None:
            shop_rows = self._conn.execute(
                "SELECT DISTINCT shop_id FROM perfumes WHERE profile_id = ? AND list_type = 'shop'",
                (prof_id,),
            ).fetchall()
            for r in shop_rows:
                sid = int(r["shop_id"]) if r["shop_id"] is not None else None
                if sid is not None:
                    self._reindex_in_tx("shop", prof_id, shop_id=sid)
            return

        if list_type == "shop" and shop_id is not None:
            cur = self._conn.execute(
                "SELECT id, rank_position FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ? "
                "ORDER BY rank_position ASC, id ASC",
                (prof_id, int(shop_id)),
            )
        else:
            cur = self._conn.execute(
                "SELECT id, rank_position FROM perfumes WHERE profile_id = ? AND list_type = ? "
                "ORDER BY rank_position ASC, id ASC",
                (prof_id, list_type),
            )
        updates = [
            (pos, int(r["id"]), prof_id)
            for pos, r in enumerate(cur.fetchall())
            if int(r["rank_position"]) != pos
        ]
        if not updates:
            return
        self._conn.executemany(
            "UPDATE perfumes SET rank_position = ? WHERE id = ? AND profile_id = ?",
            updates,
        )

    def _reindex(self, list_type: str, *, shop_id: int | None = None, profile_id: int | None = None) -> None:
        prof_id = self._resolve_profile_id(profile_id)
        with self._conn:
            self._reindex_in_tx(list_type, prof_id, shop_id=shop_id)

