"""Warstwa bazy danych SQLite dla aplikacji MojePerfumy (wieloprofilowa)."""

from __future__ import annotations

import contextlib
import copy
import json
import math
import sqlite3
import tempfile
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from src.db_backup_mixin import BackupDatabaseMixin
from src.db_notes_mixin import NotesDatabaseMixin
from src.db_ranking_mixin import RankingDatabaseMixin
from src.db_schema import (
    PERFUME_INSERT_COLUMNS,
    PERFUME_INSERT_SQL,
    PERFUME_SELECT_SQL,
    PERFUME_UPDATE_COLUMNS,
    PERFUME_UPDATE_SQL,
    SCHEMA_DDL,
    create_pre_migration_backup,
    extract_perfume_column_values,
    iter_chunks,
    migrate_connection_schema,
    row_to_note,
    sanitize_rating,
    sanitize_tier,
    utc_now_iso,
)
from src.db_shops_mixin import ShopDatabaseMixin
from src.logging_config import get_logger
from src.models import (
    DEFAULT_SHOP_NAME,
    VALID_LIST_TYPES,
    VALID_TIERS,
    Accord,
    PerformanceMetrics,
    Perfume,
    PerfumeNoteEntry,
    PerfumeNotes,
    UserProfile,
    validate_shop_name,
    validate_shop_notes,
)
from src.profiles import (
    DEFAULT_AVATAR_COLOR,
    DEFAULT_PROFILE_NAME,
    hash_pin,
    validate_avatar_color,
    validate_avatar_icon,
    validate_pin_hint,
    validate_profile_name,
    validate_theme,
    verify_pin,
)
from src.url_utils import bottle_image_path, normalize_http_url

if TYPE_CHECKING:
    from src.backup_merge import BackupImportPlan
    from src.ranking_engine import RankingSession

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


@dataclass
class DeletedPerfumeSnapshot:
    """Pełny snapshot usuniętego perfuma (pozycja w rankingu, notatki z session_id, wpisy Areny i historia cen)."""

    perfume: Perfume
    notes: list[PerfumeNoteEntry] = field(default_factory=list)
    ranking_items: list[tuple[int, int, str, int | None, str]] = field(default_factory=list)
    price_history: list[tuple[float, float, float, str]] = field(default_factory=list)


class PerfumeDatabase(BackupDatabaseMixin, ShopDatabaseMixin, RankingDatabaseMixin, NotesDatabaseMixin):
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

    def _init_schema(self) -> None:
        with self._conn:
            for ddl in SCHEMA_DDL:
                self._conn.execute(ddl)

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

    def _migrate_orphan_shop_perfumes(self) -> None:
        """Przypisuje dotychczasowe pozycje list_type='shop' bez shop_id do domyślnego sklepu danego profilu."""
        migrated_shops = migrate_connection_schema(
            self._conn,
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
        if last_raw.isdigit():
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
        self._conn.close()
        if self._temp_images_dir is not None:
            self._temp_images_dir.cleanup()
            self._temp_images_dir = None

    # ------------------------------------------------------------------
    # Zarządzanie profilami użytkowników (CRUD + PIN)
    # ------------------------------------------------------------------
    @property
    def active_profile_id(self) -> int:
        return self._active_profile_id

    @staticmethod
    def _row_to_profile(row: sqlite3.Row) -> UserProfile:
        keys = set(row.keys())
        return UserProfile(
            id=int(row["id"]),
            name=str(row["name"]),
            avatar_icon=str(row["avatar_icon"] or ""),
            avatar_color=validate_avatar_color(row["avatar_color"]),
            theme=validate_theme(row["theme"]),
            has_pin=bool(row["pin_hash"]),
            pin_hint=str(row["pin_hint"] or ""),
            created_at=str(row["created_at"] or ""),
            last_used_at=str(row["last_used_at"] or ""),
            owned_count=int(row["owned_count"]) if "owned_count" in keys else 0,
            wishlist_count=int(row["wishlist_count"]) if "wishlist_count" in keys else 0,
            shop_count=int(row["shop_count"]) if "shop_count" in keys else 0,
            shops_count=int(row["shops_count"]) if "shops_count" in keys else 0,
        )

    def _assert_unique_profile_name(self, clean_name: str, *, exclude_id: int | None = None) -> None:
        target_cf = clean_name.casefold()
        for row in self._conn.execute("SELECT id, name FROM profiles").fetchall():
            if exclude_id is not None and int(row["id"]) == exclude_id:
                continue
            if str(row["name"]).casefold() == target_cf:
                raise ValueError(f"Profil o nazwie „{clean_name}” już istnieje.")

    def list_profiles(self) -> list[UserProfile]:
        cur = self._conn.execute(
            """
            SELECT
                pr.*,
                COALESCE(SUM(CASE WHEN p.list_type = 'owned' THEN 1 ELSE 0 END), 0) AS owned_count,
                COALESCE(SUM(CASE WHEN p.list_type = 'wishlist' THEN 1 ELSE 0 END), 0) AS wishlist_count,
                COALESCE(SUM(CASE WHEN p.list_type = 'shop' THEN 1 ELSE 0 END), 0) AS shop_count,
                (SELECT COUNT(*) FROM shops s WHERE s.profile_id = pr.id) AS shops_count
            FROM profiles pr
            LEFT JOIN perfumes p ON p.profile_id = pr.id
            GROUP BY pr.id
            ORDER BY pr.id ASC
            """
        )
        return [self._row_to_profile(r) for r in cur.fetchall()]

    def get_profile(self, profile_id: int) -> UserProfile | None:
        cur = self._conn.execute(
            """
            SELECT
                pr.*,
                COALESCE(SUM(CASE WHEN p.list_type = 'owned' THEN 1 ELSE 0 END), 0) AS owned_count,
                COALESCE(SUM(CASE WHEN p.list_type = 'wishlist' THEN 1 ELSE 0 END), 0) AS wishlist_count,
                COALESCE(SUM(CASE WHEN p.list_type = 'shop' THEN 1 ELSE 0 END), 0) AS shop_count,
                (SELECT COUNT(*) FROM shops s WHERE s.profile_id = pr.id) AS shops_count
            FROM profiles pr
            LEFT JOIN perfumes p ON p.profile_id = pr.id
            WHERE pr.id = ?
            GROUP BY pr.id
            """,
            (int(profile_id),),
        )
        row = cur.fetchone()
        return self._row_to_profile(row) if row else None

    def get_active_profile(self) -> UserProfile:
        profile = self.get_profile(self._active_profile_id)
        if profile is None:
            self._ensure_default_profile()
            self._active_profile_id = self._resolve_initial_profile_id(None)
            profile = self.get_profile(self._active_profile_id)
        if profile is None:
            raise RuntimeError("Nie można załadować aktywnego profilu.")
        return profile

    def get_last_or_default_profile(self) -> UserProfile:
        last_raw = self.get_setting("last_profile_id", "")
        if last_raw.isdigit():
            found = self.get_profile(int(last_raw))
            if found is not None:
                return found
        return self.get_active_profile()

    def set_active_profile(self, profile_id: int) -> UserProfile:
        profile = self.get_profile(profile_id)
        if profile is None:
            raise ValueError(f"Profil o ID {profile_id} nie istnieje.")
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                "UPDATE profiles SET last_used_at = ? WHERE id = ?",
                (now, int(profile_id)),
            )
            self._conn.execute(
                "INSERT INTO app_settings (key, value) VALUES ('last_profile_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(int(profile_id)),),
            )
        self._active_profile_id = int(profile_id)
        profile.last_used_at = now
        return profile

    def create_profile(
        self,
        name: str,
        *,
        avatar_icon: str = "",
        avatar_color: str = DEFAULT_AVATAR_COLOR,
        theme: str = "dark",
        pin: str = "",
        pin_hint: str = "",
    ) -> UserProfile:
        clean_name = validate_profile_name(name)
        clean_icon = validate_avatar_icon(avatar_icon)
        clean_color = validate_avatar_color(avatar_color)
        clean_theme = validate_theme(theme)
        hashed = hash_pin(pin)
        clean_hint = validate_pin_hint(pin_hint) if hashed else ""
        now = _now_iso()
        with self._conn:
            self._assert_unique_profile_name(clean_name)
            cur = self._conn.execute(
                """
                INSERT INTO profiles (
                    name, avatar_icon, avatar_color, theme, pin_hash, pin_hint, created_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (clean_name, clean_icon, clean_color, clean_theme, hashed, clean_hint, now, now),
            )
            new_id = int(cur.lastrowid)
        created = self.get_profile(new_id)
        if created is None:
            raise RuntimeError("Nie udało się odczytać nowo utworzonego profilu.")
        return created

    def update_profile(
        self,
        profile_id: int,
        *,
        name: str | None = None,
        avatar_icon: str | None = None,
        avatar_color: str | None = None,
        theme: str | None = None,
        new_pin: str | None = None,
        clear_pin: bool = False,
        pin_hint: str | None = None,
    ) -> UserProfile:
        pid = int(profile_id)
        pin_modified = False
        with self._conn:
            row = self._conn.execute("SELECT pin_hash FROM profiles WHERE id = ?", (pid,)).fetchone()
            if row is None:
                raise ValueError(f"Profil o ID {profile_id} nie istnieje.")
            has_pin_now = bool(row["pin_hash"])

            fields: list[str] = []
            values: list[object] = []

            if name is not None:
                clean_name = validate_profile_name(name)
                self._assert_unique_profile_name(clean_name, exclude_id=pid)
                fields.append("name = ?")
                values.append(clean_name)
            if avatar_icon is not None:
                fields.append("avatar_icon = ?")
                values.append(validate_avatar_icon(avatar_icon))
            if avatar_color is not None:
                fields.append("avatar_color = ?")
                values.append(validate_avatar_color(avatar_color))
            if theme is not None:
                fields.append("theme = ?")
                values.append(validate_theme(theme))

            if clear_pin:
                fields.append("pin_hash = ?")
                values.append("")
                fields.append("pin_hint = ?")
                values.append("")
                pin_modified = True
            elif new_pin is not None and new_pin != "":
                fields.append("pin_hash = ?")
                values.append(hash_pin(new_pin))
                if pin_hint is not None:
                    fields.append("pin_hint = ?")
                    values.append(validate_pin_hint(pin_hint))
                pin_modified = True
            elif pin_hint is not None:
                # Podpowiedź zapisujemy tylko jeśli profil ma aktywny PIN
                fields.append("pin_hint = ?")
                values.append(validate_pin_hint(pin_hint) if has_pin_now else "")

            if fields:
                values.append(pid)
                self._conn.execute(f"UPDATE profiles SET {', '.join(fields)} WHERE id = ?", values)
            if pin_modified:
                self._conn.execute("DELETE FROM app_settings WHERE key = ?", (f"pin_lockout_{pid}",))

        if pin_modified:
            self._pin_failures.pop(pid, None)

        updated = self.get_profile(pid)
        if updated is None:
            raise RuntimeError("Nie udało się odczytać zaktualizowanego profilu.")
        return updated

    def _load_persisted_pin_lockouts(self) -> None:
        """Odtwarza stan blokad PIN z app_settings (ochrona przed resetem licznika przez restart aplikacji)."""
        now_wall = time.time()
        now_mono = time.monotonic()
        rows = self._conn.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE 'pin_lockout_%'"
        ).fetchall()
        for r in rows:
            key = str(r["key"] or "")
            suffix = key.removeprefix("pin_lockout_")
            if not suffix.isdigit():
                continue
            pid = int(suffix)
            try:
                data = json.loads(str(r["value"] or "{}"))
                fails = int(data.get("fails", 0))
                locked_until_wall = float(data.get("locked_until_utc", 0.0))
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
            if fails <= 0:
                continue
            rem = min(max(0.0, locked_until_wall - now_wall), _PIN_BACKOFF_STEPS[-1])
            self._pin_failures[pid] = (fails, now_mono + rem if rem > 0.0 else 0.0)

    def _save_pin_lockout(self, pid: int, fails: int, delay_sec: float) -> None:
        key = f"pin_lockout_{pid}"
        with self._conn:
            if fails <= 0:
                self._conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
            else:
                payload = json.dumps({"fails": fails, "locked_until_utc": time.time() + max(0.0, delay_sec)})
                self._conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, payload),
                )

    def pin_lockout_remaining(self, profile_id: int) -> float:
        """Zwraca liczbę sekund pozostałej blokady PIN-u po wielokrotnych błędnych próbach (0.0 = brak blokady)."""
        info = self._pin_failures.get(int(profile_id))
        if not info:
            return 0.0
        _fails, locked_until = info
        return max(0.0, locked_until - time.monotonic())

    def verify_profile_pin(self, profile_id: int, pin: str) -> bool:
        pid = int(profile_id)
        if self.pin_lockout_remaining(pid) > 0.0:
            return False
        row = self._conn.execute(
            "SELECT pin_hash FROM profiles WHERE id = ?",
            (pid,),
        ).fetchone()
        if row is None:
            return False
        stored_hash = str(row["pin_hash"] or "")
        if not stored_hash:
            self._pin_failures.pop(pid, None)
            self._save_pin_lockout(pid, 0, 0.0)
            return True
        ok = verify_pin(pin, stored_hash)
        if ok:
            self._pin_failures.pop(pid, None)
            self._save_pin_lockout(pid, 0, 0.0)
            return True
        prev_fails = self._pin_failures.get(pid, (0, 0.0))[0]
        new_fails = prev_fails + 1
        delay = _PIN_BACKOFF_STEPS[min(new_fails - 3, len(_PIN_BACKOFF_STEPS) - 1)] if new_fails >= 3 else 0.0
        self._pin_failures[pid] = (new_fails, time.monotonic() + delay)
        self._save_pin_lockout(pid, new_fails, delay)
        return False

    def delete_profile(self, profile_id: int) -> None:
        pid = int(profile_id)
        next_active_id = self._active_profile_id
        with self._conn:
            if not self._profile_exists(pid):
                raise ValueError(f"Profil o ID {pid} nie istnieje.")
            total = int(self._conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0])
            if total <= 1:
                raise ValueError("Nie można usunąć jedynego profilu w aplikacji.")
            candidate_images = [
                str(r["image_local_path"])
                for r in self._conn.execute(
                    "SELECT image_local_path FROM perfumes WHERE profile_id = ? AND image_local_path != ''",
                    (pid,),
                ).fetchall()
                if r["image_local_path"]
            ]
            self._conn.execute("DELETE FROM perfume_notes WHERE profile_id = ?", (pid,))
            self._conn.execute("DELETE FROM ranking_sessions WHERE profile_id = ?", (pid,))
            self._conn.execute("DELETE FROM perfumes WHERE profile_id = ?", (pid,))
            self._conn.execute("DELETE FROM shops WHERE profile_id = ?", (pid,))
            self._conn.execute("DELETE FROM app_settings WHERE key = ?", (f"last_shop_id_{pid}",))
            self._conn.execute("DELETE FROM app_settings WHERE key = ?", (f"ranking_excluded_ids_{pid}",))
            self._conn.execute("DELETE FROM app_settings WHERE key = ?", (f"pin_lockout_{pid}",))
            self._conn.execute("DELETE FROM profiles WHERE id = ?", (pid,))
            if next_active_id == pid:
                next_row = self._conn.execute(
                    "SELECT id FROM profiles ORDER BY last_used_at DESC, id ASC LIMIT 1"
                ).fetchone()
                if next_row is None:
                    raise RuntimeError("Brak pozostałego profilu po usunięciu.")
                next_active_id = int(next_row["id"])
            last_row = self._conn.execute(
                "SELECT value FROM app_settings WHERE key = 'last_profile_id'"
            ).fetchone()
            if last_row is not None and str(last_row["value"]) == str(pid):
                self._conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES ('last_profile_id', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(next_active_id),),
                )
                self._conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES ('auto_login', '0') "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
                )
        # Mutacja stanu w pamięci dopiero PO udanym commicie transakcji
        self._active_profile_id = next_active_id
        self._pin_failures.pop(pid, None)
        if candidate_images:
            self.cleanup_orphan_images(only_names=candidate_images)

    @staticmethod
    def _clone_perfume_for_profile(
        src: Perfume,
        target_profile_id: int,
        *,
        target_list_type: str | None = None,
        target_shop_name: str | None = None,
    ) -> Perfume:
        clone = copy.deepcopy(src)
        clone.id = None
        clone.profile_id = int(target_profile_id)
        clone.list_type = target_list_type if target_list_type in VALID_LIST_TYPES else src.list_type
        clone.shop_id = None
        if clone.list_type == "shop":
            if target_shop_name is not None:
                clone.shop_name = target_shop_name.strip()
            elif src.list_type != "shop":
                clone.shop_name = ""
        else:
            clone.shop_name = ""
        clone.rank_position = 0
        clone.tier = ""
        clone.user_notes = ""
        clone.user_rating = 0.0
        clone.volume = ""
        clone.item_kind = ""
        clone.price = ""
        clone.remaining_pct = None
        clone.user_tags = []
        clone.raw_input = src.name or src.display_title
        clone.created_at = ""
        clone.updated_at = ""
        if clone.enrichment_status == "fetching":
            clone.enrichment_status = "done" if clone.enrichment_sources else "pending"
        return clone

    def copy_perfume_to_profile(
        self,
        perfume_id: int,
        target_profile_id: int,
        *,
        target_list_type: str | None = None,
        target_shop_id: int | None = None,
        target_shop_name: str | None = None,
        source_profile_id: int | None = None,
    ) -> Perfume:
        """Kopiuje specyfikację perfuma (bez prywatnych notatek, oceny, tieru i tagów) do innego profilu."""
        src = self.get_perfume(perfume_id, profile_id=source_profile_id)
        if src is None:
            raise ValueError(f"Perfum o ID {perfume_id} nie istnieje w bieżącym profilu.")
        if not self._profile_exists(target_profile_id):
            raise ValueError(f"Docelowy profil o ID {target_profile_id} nie istnieje.")

        clone = self._clone_perfume_for_profile(
            src,
            int(target_profile_id),
            target_list_type=target_list_type,
            target_shop_name=target_shop_name,
        )
        return self.add_perfume(
            clone,
            profile_id=int(target_profile_id),
            shop_id=target_shop_id if clone.list_type == "shop" else None,
        )

    def _get_perfumes_by_ids(self, perfume_ids: list[int], *, profile_id: int) -> dict[int, Perfume]:
        """Pobiera wiele perfum paczkami IN (...) zamiast zapytań N+1."""
        found: dict[int, Perfume] = {}
        for chunk in iter_chunks(perfume_ids):
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"{self._PERFUME_SELECT} WHERE p.profile_id = ? AND p.id IN ({placeholders})",
                [profile_id, *chunk],
            ).fetchall()
            for r in rows:
                p = self._row_to_perfume(r)
                if p.id is not None:
                    found[p.id] = p
        return found

    def bulk_copy_perfumes_to_profile(
        self,
        perfume_ids: Iterable[int],
        target_profile_id: int,
        *,
        target_list_type: str | None = None,
        target_shop_id: int | None = None,
        target_shop_name: str | None = None,
        source_profile_id: int | None = None,
    ) -> list[Perfume]:
        """Kopiuje specyfikację wielu perfum (bez prywatnych pól) do innego profilu w jednej transakcji."""
        ids = list(dict.fromkeys(int(pid) for pid in perfume_ids))
        if not ids:
            return []
        if not self._profile_exists(target_profile_id):
            raise ValueError(f"Docelowy profil o ID {target_profile_id} nie istnieje.")
        src_pid = self._resolve_profile_id(source_profile_id)
        by_id = self._get_perfumes_by_ids(ids, profile_id=src_pid)
        clones: list[Perfume] = []
        for item_id in ids:
            src = by_id.get(item_id)
            if src is None:
                continue
            clone = self._clone_perfume_for_profile(
                src,
                int(target_profile_id),
                target_list_type=target_list_type,
                target_shop_name=target_shop_name,
            )
            if clone.list_type == "shop" and target_shop_id is not None:
                clone.shop_id = int(target_shop_id)
            clones.append(clone)
        if not clones:
            return []
        has_shop_clones = any(c.list_type == "shop" for c in clones)
        return self.add_perfumes_bulk(
            clones,
            profile_id=int(target_profile_id),
            shop_id=target_shop_id if (target_shop_id is not None and has_shop_clones) else None,
        )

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
    ) -> list[tuple[Perfume, Perfume]]:
        # Pobierz istniejące ID paczkami, aby nie tworzyć fantomowych sklepów dla nieistniejących rekordów
        target_ids: list[int] = []
        for p in items:
            if p.id is None:
                raise ValueError("Perfume.id is required for update")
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
        with self._conn:
            shop_cache = self._load_shop_cache_in_tx(pid)
            staged = self._update_perfumes_in_tx(
                items,
                pid=pid,
                now=now,
                shop_cache=shop_cache,
                resolve_cached_image=resolve_cached_image,
            )
        self._commit_staged_updates(staged)

    def apply_backup_plan(
        self,
        plan: BackupImportPlan,
        *,
        profile_id: int | None = None,
    ) -> tuple[int, int]:
        """Atomowo zapisuje cały BackupImportPlan (dodania + aktualizacje) w jednej transakcji SQLite."""
        pid = self._resolve_profile_id(profile_id)
        now = _now_iso()
        next_ranks: dict[tuple[str, int | None], int] = {}
        inserted_all: list[tuple[Perfume, Perfume, int]] = []
        staged_updates: list[tuple[Perfume, Perfume]] = []

        with self._conn:
            shop_cache = self._load_shop_cache_in_tx(pid)
            inserted_all, staged_updates = self._apply_backup_plan_in_tx(
                plan, pid=pid, now=now, shop_cache=shop_cache, next_ranks=next_ranks
            )

        self._commit_staged_perfumes(inserted_all)
        self._commit_staged_updates(staged_updates)
        return len(inserted_all), len(staged_updates)

    @staticmethod
    def _normalize_shop_key(name: str) -> str:
        return " ".join((name or DEFAULT_SHOP_NAME).strip().split()).casefold()

    def _list_perfume_refs_in_tx(self, pid: int) -> list[Perfume]:
        """Lekki odczyt 8 kolumn bez deserializacji pól *_json (używany w plan_extras_import)."""
        rows = self._conn.execute(
            "SELECT id, name, official_name, raw_input, list_type, concentration, volume, rank_position "
            "FROM perfumes WHERE profile_id = ?",
            (pid,),
        ).fetchall()
        return [
            Perfume(
                id=int(r["id"]),
                profile_id=pid,
                name=str(r["name"] or ""),
                official_name=str(r["official_name"] or ""),
                raw_input=str(r["raw_input"] or ""),
                list_type=str(r["list_type"] or "owned"),
                concentration=str(r["concentration"] or ""),
                volume=str(r["volume"] or ""),
                rank_position=int(r["rank_position"] or 0),
            )
            for r in rows
        ]

    def _apply_backup_plan_in_tx(
        self,
        plan: BackupImportPlan,
        *,
        pid: int,
        now: str,
        shop_cache: tuple[dict[int, str], dict[str, tuple[int, str]]],
        next_ranks: dict[tuple[str, int | None], int],
    ) -> tuple[list[tuple[Perfume, Perfume, int]], list[tuple[Perfume, Perfume]]]:
        inserted_all: list[tuple[Perfume, Perfume, int]] = []
        staged_updates: list[tuple[Perfume, Perfume]] = []
        if plan.to_add:
            owned_add = [p for p in plan.to_add if p.list_type == "owned"]
            wish_add = [p for p in plan.to_add if p.list_type == "wishlist"]
            shop_add = [p for p in plan.to_add if p.list_type == "shop"]
            if owned_add:
                inserted_all.extend(
                    self._insert_perfumes_in_tx(
                        owned_add,
                        pid=pid,
                        now=now,
                        preserve_rank=plan.preserve_owned_rank,
                        shop_id=None,
                        shop_cache=shop_cache,
                        next_ranks=next_ranks,
                    )
                )
            if wish_add:
                inserted_all.extend(
                    self._insert_perfumes_in_tx(
                        wish_add,
                        pid=pid,
                        now=now,
                        preserve_rank=plan.preserve_wishlist_rank,
                        shop_id=None,
                        shop_cache=shop_cache,
                        next_ranks=next_ranks,
                    )
                )
            if shop_add:
                by_bucket: dict[str, list[Perfume]] = {}
                for sp in shop_add:
                    bucket = self._normalize_shop_key(sp.shop_name)
                    by_bucket.setdefault(bucket, []).append(sp)
                for bucket, items in by_bucket.items():
                    preserve_this = plan.preserve_shop_ranks.get(bucket, plan.preserve_shop_rank)
                    inserted_all.extend(
                        self._insert_perfumes_in_tx(
                            items,
                            pid=pid,
                            now=now,
                            preserve_rank=preserve_this,
                            shop_id=None,
                            shop_cache=shop_cache,
                            next_ranks=next_ranks,
                        )
                    )
        if plan.to_update:
            staged_updates = self._update_perfumes_in_tx(
                list(plan.to_update),
                pid=pid,
                now=now,
                shop_cache=shop_cache,
            )
        return inserted_all, staged_updates

    def _import_shops_meta_in_tx(self, shops_meta: Sequence[dict[str, object]], pid: int) -> None:
        if not shops_meta:
            return
        _by_id, by_name = self._load_shop_cache_in_tx(pid)
        now = _now_iso()
        for raw_shop in shops_meta:
            if not isinstance(raw_shop, dict):
                continue
            try:
                clean_name = validate_shop_name(str(raw_shop.get("name") or ""))
            except ValueError:
                continue
            clean_notes = validate_shop_notes(str(raw_shop.get("notes") or ""))
            cf = clean_name.casefold()
            if cf in by_name:
                sid = by_name[cf][0]
                if clean_notes:
                    self._conn.execute(
                        "UPDATE shops SET notes = ?, updated_at = ? WHERE id = ? AND profile_id = ? AND notes = ''",
                        (clean_notes, now, sid, pid),
                    )
            else:
                cur = self._conn.execute(
                    "INSERT INTO shops (profile_id, name, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (pid, clean_name, clean_notes, now, now),
                )
                new_sid = int(cur.lastrowid)
                by_name[cf] = (new_sid, clean_name)

    def _import_extras_in_tx(
        self,
        sessions: Sequence[RankingSession],
        notes: Sequence[PerfumeNoteEntry],
        *,
        pid: int,
        note_session_indices: dict[int, int] | None = None,
    ) -> tuple[int, int]:
        from src.models import VALID_NOTE_ENTRY_TYPES  # noqa: PLC0415
        from src.ranking_engine import VALID_SESSION_STATUSES  # noqa: PLC0415

        now = _now_iso()
        local_ts = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%dT%H:%M:%S")
        imported_sessions = 0
        imported_notes = 0
        valid_pids = {
            int(r["id"])
            for r in self._conn.execute("SELECT id FROM perfumes WHERE profile_id = ?", (pid,)).fetchall()
        }
        existing_session_ids = {
            int(r["id"])
            for r in self._conn.execute("SELECT id FROM ranking_sessions WHERE profile_id = ?", (pid,)).fetchall()
        }
        new_session_id_by_idx: dict[int, int] = {}

        for s_idx, sess in enumerate(sessions):
            seen_item_pids: set[int] = set()
            valid_items = []
            for it in sess.items:
                item_pid = int(it.perfume_id)
                if item_pid in valid_pids and item_pid not in seen_item_pids:
                    seen_item_pids.add(item_pid)
                    valid_items.append(it)
            if len(valid_items) < 2:
                continue
            status = sess.status if sess.status in VALID_SESSION_STATUSES else "completed"
            created_at = sess.created_at or now
            completed_at = (sess.completed_at or now) if status == "completed" else ""
            group_size = max(2, min(4, int(sess.group_size or len(valid_items))))
            cur = self._conn.execute(
                "INSERT INTO ranking_sessions "
                "(profile_id, status, group_size, mode, filter_label, notes, created_at, completed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pid,
                    status,
                    group_size,
                    (sess.mode or "optimal").strip()[:40],
                    (sess.filter_label or "").strip()[:160],
                    (sess.notes or "").strip(),
                    created_at,
                    completed_at,
                ),
            )
            sid = int(cur.lastrowid or 0)
            self._validate_and_insert_session_items_in_tx(pid, sid, valid_items, validated_pids=valid_pids)
            new_session_id_by_idx[s_idx] = sid
            existing_session_ids.add(sid)
            imported_sessions += 1

        from src.models import parse_note_timestamp  # noqa: PLC0415

        idx_map = note_session_indices or {}
        note_rows: list[tuple[object, ...]] = []
        for n_idx, note in enumerate(notes):
            if int(note.perfume_id) not in valid_pids:
                continue
            etype = note.entry_type if note.entry_type in VALID_NOTE_ENTRY_TYPES else "note"
            content = (note.content or "").strip()
            raw_ts = (note.created_at or "").strip()
            parsed_ts = parse_note_timestamp(raw_ts) if raw_ts else None
            ts = parsed_ts.strftime("%Y-%m-%dT%H:%M:%S") if parsed_ts is not None else local_ts
            resolved_sid: int | None = None
            if n_idx in idx_map and idx_map[n_idx] in new_session_id_by_idx:
                resolved_sid = new_session_id_by_idx[idx_map[n_idx]]
            elif note.session_id is not None and int(note.session_id) in existing_session_ids:
                resolved_sid = int(note.session_id)
            note_rows.append((pid, int(note.perfume_id), resolved_sid, etype, content, ts))
        if note_rows:
            self._conn.executemany(
                "INSERT INTO perfume_notes (profile_id, perfume_id, session_id, entry_type, content, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                note_rows,
            )
            imported_notes = len(note_rows)
        return imported_sessions, imported_notes

    def import_backup_extras(
        self,
        sessions: Sequence[RankingSession],
        notes: Sequence[PerfumeNoteEntry],
        *,
        note_session_indices: dict[int, int] | None = None,
        shops_meta: Sequence[dict[str, object]] = (),
        profile_id: int | None = None,
    ) -> tuple[int, int]:
        """Atomowo zapisuje zaimportowane sesje Areny, wpisy Dziennika (z session_id) i metadane sklepów."""
        if not sessions and not notes and not shops_meta:
            return 0, 0
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            self._import_shops_meta_in_tx(shops_meta, pid)
            return self._import_extras_in_tx(
                sessions,
                notes,
                pid=pid,
                note_session_indices=note_session_indices,
            )

    def apply_full_backup_import(
        self,
        plan: BackupImportPlan,
        *,
        raw_sessions: Sequence[object] = (),
        raw_notes: Sequence[object] = (),
        shops_meta: Sequence[dict[str, object]] = (),
        profile_id: int | None = None,
    ) -> tuple[int, int, int, int]:
        """Atomowo zapisuje perfumy, metadane sklepów, sesje Areny i wpisy Dziennika w JEDNEJ transakcji SQLite."""
        from src.backup_merge import plan_extras_import  # noqa: PLC0415

        pid = self._resolve_profile_id(profile_id)
        now = _now_iso()
        next_ranks: dict[tuple[str, int | None], int] = {}
        inserted_all: list[tuple[Perfume, Perfume, int]] = []
        staged_updates: list[tuple[Perfume, Perfume]] = []
        imp_sessions = 0
        imp_notes = 0

        with self._conn:
            self._import_shops_meta_in_tx(shops_meta, pid)
            shop_cache = self._load_shop_cache_in_tx(pid)
            inserted_all, staged_updates = self._apply_backup_plan_in_tx(
                plan, pid=pid, now=now, shop_cache=shop_cache, next_ranks=next_ranks
            )
            if raw_sessions or raw_notes:
                extras_plan = plan_extras_import(
                    raw_sessions,
                    raw_notes,
                    perfumes=self._list_perfume_refs_in_tx(pid),
                    existing_sessions=self.list_ranking_sessions(profile_id=pid),
                    existing_notes=self.list_all_perfume_notes(profile_id=pid),
                )
                imp_sessions, imp_notes = self._import_extras_in_tx(
                    extras_plan.sessions_to_add,
                    extras_plan.notes_to_add,
                    pid=pid,
                    note_session_indices=extras_plan.note_session_indices,
                )

        self._commit_staged_perfumes(inserted_all)
        self._commit_staged_updates(staged_updates)
        return len(inserted_all), len(staged_updates), imp_sessions, imp_notes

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
        profile_id: int | None = None,
    ) -> None:
        """Atomowo zapisuje pola użytkownika oraz (opcjonalnie) ręczne metryki w jednej transakcji."""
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
                    "SELECT id FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ? "
                    "ORDER BY rank_position ASC, id ASC",
                    (prof_id, sid),
                ).fetchall()
                existing_order = [int(r["id"]) for r in cur_rows]
                existing_set = set(existing_order)
                merged = [pid for pid in ids if pid in existing_set]
                merged_set = set(merged)
                merged.extend(pid for pid in existing_order if pid not in merged_set)
                self._conn.executemany(
                    "UPDATE perfumes SET rank_position = ?, updated_at = ? "
                    "WHERE id = ? AND list_type = 'shop' AND shop_id = ? AND profile_id = ?",
                    [(pos, now, pid, sid, prof_id) for pos, pid in enumerate(merged)],
                )
            else:
                cur_rows = self._conn.execute(
                    "SELECT id FROM perfumes WHERE profile_id = ? AND list_type = ? "
                    "ORDER BY rank_position ASC, id ASC",
                    (prof_id, list_type),
                ).fetchall()
                existing_order = [int(r["id"]) for r in cur_rows]
                existing_set = set(existing_order)
                merged = [pid for pid in ids if pid in existing_set]
                merged_set = set(merged)
                merged.extend(pid for pid in existing_order if pid not in merged_set)
                self._conn.executemany(
                    "UPDATE perfumes SET rank_position = ?, updated_at = ? "
                    "WHERE id = ? AND list_type = ? AND profile_id = ?",
                    [(pos, now, pid, list_type, prof_id) for pos, pid in enumerate(merged)],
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
        clone.created_at = ""
        clone.updated_at = ""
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

    def snapshot_perfumes_for_undo(
        self,
        perfume_ids: Iterable[int],
        *,
        profile_id: int | None = None,
    ) -> list[DeletedPerfumeSnapshot]:
        """Tworzy pełny snapshot perfum wraz z ich notatkami (z session_id) i wpisami Areny przed usunięciem."""
        ids = list(dict.fromkeys(int(pid) for pid in perfume_ids))
        if not ids:
            return []
        prof_id = self._resolve_profile_id(profile_id)
        by_id = self._get_perfumes_by_ids(ids, profile_id=prof_id)
        if not by_id:
            return []

        valid_ids = [pid for pid in ids if pid in by_id]
        notes_by_pid: dict[int, list[PerfumeNoteEntry]] = {pid: [] for pid in valid_ids}
        arena_by_pid: dict[int, list[tuple[int, int, str, int | None, str]]] = {pid: [] for pid in valid_ids}
        price_hist_by_pid: dict[int, list[tuple[float, float, float, str]]] = {pid: [] for pid in valid_ids}

        for chunk in iter_chunks(valid_ids):
            ph = ",".join("?" for _ in chunk)
            note_rows = self._conn.execute(
                f"SELECT id, profile_id, perfume_id, session_id, entry_type, content, created_at "
                f"FROM perfume_notes WHERE profile_id = ? AND perfume_id IN ({ph}) "
                f"ORDER BY created_at ASC, id ASC",
                [prof_id, *chunk],
            ).fetchall()
            for r in note_rows:
                notes_by_pid[int(r["perfume_id"])].append(row_to_note(r))

            item_rows = self._conn.execute(
                f"SELECT ri.session_id, ri.perfume_id, ri.slot_index, ri.spot_label, ri.rank_place, ri.note "
                f"FROM ranking_session_items ri "
                f"JOIN ranking_sessions rs ON rs.id = ri.session_id "
                f"WHERE rs.profile_id = ? AND ri.perfume_id IN ({ph}) "
                f"ORDER BY ri.session_id ASC, ri.slot_index ASC, ri.id ASC",
                [prof_id, *chunk],
            ).fetchall()
            for ir in item_rows:
                arena_by_pid[int(ir["perfume_id"])].append(
                    (
                        int(ir["session_id"]),
                        int(ir["slot_index"]),
                        str(ir["spot_label"] or ""),
                        int(ir["rank_place"]) if ir["rank_place"] is not None else None,
                        str(ir["note"] or ""),
                    )
                )

            ph_rows = self._conn.execute(
                f"SELECT perfume_id, price_pln, volume_ml, per_100ml, recorded_at "
                f"FROM price_history WHERE profile_id = ? AND perfume_id IN ({ph}) "
                f"ORDER BY recorded_at ASC, id ASC",
                [prof_id, *chunk],
            ).fetchall()
            for phr in ph_rows:
                price_hist_by_pid[int(phr["perfume_id"])].append(
                    (
                        float(phr["price_pln"]),
                        float(phr["volume_ml"]),
                        float(phr["per_100ml"]),
                        str(phr["recorded_at"] or ""),
                    )
                )

        snapshots = [
            DeletedPerfumeSnapshot(
                perfume=copy.deepcopy(by_id[pid]),
                notes=notes_by_pid[pid],
                ranking_items=arena_by_pid[pid],
                price_history=price_hist_by_pid[pid],
            )
            for pid in valid_ids
        ]
        snapshots.sort(key=lambda s: (s.perfume.list_type, s.perfume.shop_id or 0, s.perfume.rank_position))
        return snapshots

    def restore_deleted_snapshots(
        self,
        snapshots: Sequence[DeletedPerfumeSnapshot],
        *,
        profile_id: int | None = None,
    ) -> list[Perfume]:
        """Atomowo przywraca usunięte perfumy na pierwotne pozycje w O(N+K), odtwarza notatki, Arenę i wykluczenia."""
        if not snapshots:
            return []
        prof_id = self._resolve_profile_id(profile_id)
        now = _now_iso()
        ordered = sorted(
            snapshots,
            key=lambda s: (s.perfume.list_type, s.perfume.shop_id or 0, s.perfume.rank_position),
        )
        # Rozwiąż ścieżki cache przed otwarciem transakcji zapisu (brak dyskowego stat() w trakcie locka SQLite)
        pre_cached_paths: dict[int, str] = {}
        for idx, snap in enumerate(ordered):
            if not snap.perfume.image_local_path and snap.perfume.image_url:
                pre_cached_paths[idx] = self.cached_image_path_for_url(snap.perfume.image_url)

        restored_pairs: list[tuple[Perfume, int]] = []
        id_remap: dict[int, int] = {}

        with self._conn:
            shop_cache = self._load_shop_cache_in_tx(prof_id)
            existing_session_ids = {
                int(r["id"])
                for r in self._conn.execute(
                    "SELECT id FROM ranking_sessions WHERE profile_id = ?",
                    (prof_id,),
                ).fetchall()
            }

            bucket_snaps: dict[tuple[str, int | None], list[tuple[DeletedPerfumeSnapshot, Perfume]]] = {}
            for idx, snap in enumerate(ordered):
                p = copy.deepcopy(snap.perfume)
                p.id = None
                p.profile_id = prof_id
                if not p.created_at:
                    p.created_at = now
                p.updated_at = now
                p.tier = _sanitize_tier(p.tier)
                p.user_rating = _sanitize_rating(p.user_rating)
                if p.list_type not in VALID_LIST_TYPES:
                    p.list_type = "owned"
                if p.list_type == "shop":
                    resolved_sid, resolved_sname = self._resolve_shop_in_tx(
                        pid=prof_id,
                        explicit_shop_id=p.shop_id if (p.shop_id is not None and p.shop_id in shop_cache[0]) else None,
                        perfume_shop_id=p.shop_id,
                        perfume_shop_name=p.shop_name,
                        shop_cache=shop_cache,
                    )
                    p.shop_id = resolved_sid
                    p.shop_name = resolved_sname
                else:
                    p.shop_id = None
                    p.shop_name = ""
                if not p.image_local_path and idx in pre_cached_paths:
                    p.image_local_path = pre_cached_paths[idx]
                bucket_key = (p.list_type, p.shop_id if p.list_type == "shop" else None)
                bucket_snaps.setdefault(bucket_key, []).append((snap, p))

            for (lt, bucket_shop), entries in bucket_snaps.items():
                if lt == "shop" and bucket_shop is not None:
                    ex_rows = self._conn.execute(
                        "SELECT id, rank_position FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ? "
                        "ORDER BY rank_position ASC, id ASC",
                        (prof_id, bucket_shop),
                    ).fetchall()
                else:
                    ex_rows = self._conn.execute(
                        "SELECT id, rank_position FROM perfumes WHERE profile_id = ? AND list_type = ? "
                        "ORDER BY rank_position ASC, id ASC",
                        (prof_id, lt),
                    ).fetchall()

                merged_slots: list[tuple[str, int, int]] = [
                    ("existing", int(r["id"]), int(r["rank_position"])) for r in ex_rows
                ]
                for local_idx, (snap, _p) in enumerate(entries):
                    pos = max(0, min(int(snap.perfume.rank_position), len(merged_slots)))
                    merged_slots.insert(pos, ("new", local_idx, pos))

                new_pos_by_local: dict[int, int] = {}
                existing_rank_updates: list[tuple[int, int, int]] = []
                for final_pos, (kind, ref_id, old_rank) in enumerate(merged_slots):
                    if kind == "new":
                        new_pos_by_local[ref_id] = final_pos
                    elif old_rank != final_pos:
                        existing_rank_updates.append((final_pos, ref_id, prof_id))

                if existing_rank_updates:
                    self._conn.executemany(
                        "UPDATE perfumes SET rank_position = ? WHERE id = ? AND profile_id = ?",
                        existing_rank_updates,
                    )

                for local_idx, (snap, p) in enumerate(entries):
                    p.rank_position = new_pos_by_local[local_idx]
                    cur = self._conn.execute(self._INSERT_SQL, self._insert_params(p))
                    new_pid = int(cur.lastrowid or 0)
                    restored_pairs.append((p, new_pid))
                    if snap.perfume.id is not None:
                        id_remap[int(snap.perfume.id)] = new_pid

                    if snap.notes:
                        self._conn.executemany(
                            "INSERT INTO perfume_notes (profile_id, perfume_id, session_id, entry_type, content, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            [
                                (
                                    prof_id,
                                    new_pid,
                                    n.session_id if (n.session_id is not None and n.session_id in existing_session_ids) else None,
                                    n.entry_type,
                                    n.content,
                                    n.created_at,
                                )
                                for n in snap.notes
                            ],
                        )

                    valid_arena = [
                        (sid, new_pid, slot_idx, spot_lbl, rank_pl, note_txt)
                        for sid, slot_idx, spot_lbl, rank_pl, note_txt in snap.ranking_items
                        if sid in existing_session_ids
                    ]
                    if valid_arena:
                        self._conn.executemany(
                            "INSERT INTO ranking_session_items "
                            "(session_id, perfume_id, slot_index, spot_label, rank_place, note) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            valid_arena,
                        )

                    if snap.price_history:
                        self._conn.executemany(
                            "INSERT INTO price_history "
                            "(profile_id, perfume_id, price_pln, volume_ml, per_100ml, recorded_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            [
                                (prof_id, new_pid, pr_pln, vol_ml, per100, rec_at)
                                for pr_pln, vol_ml, per100, rec_at in snap.price_history
                            ],
                        )

            # Przemapuj wykluczenia Areny (ranking_excluded_ids_{prof_id}) ze starego ID na nowe ID
            if id_remap:
                ex_key = f"ranking_excluded_ids_{prof_id}"
                ex_row = self._conn.execute("SELECT value FROM app_settings WHERE key = ?", (ex_key,)).fetchone()
                if ex_row and ex_row["value"]:
                    try:
                        ex_arr = json.loads(str(ex_row["value"]))
                    except (json.JSONDecodeError, TypeError):
                        ex_arr = []
                    if isinstance(ex_arr, list):
                        old_ids = {int(x) for x in ex_arr if isinstance(x, (int, str)) and str(x).isdigit()}
                        if old_ids & id_remap.keys():
                            updated_ids = sorted({id_remap.get(x, x) for x in old_ids})
                            self._conn.execute(
                                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                                (ex_key, json.dumps(updated_ids)),
                            )

        restored: list[Perfume] = []
        for p, new_pid in restored_pairs:
            p.id = new_pid
            restored.append(p)
        return restored

    def bulk_update_user_fields(
        self,
        perfume_ids: Iterable[int],
        *,
        tier: str | None = None,
        item_kind: str | None = None,
        volume: str | None = None,
        remaining_pct: int | None = None,
        update_remaining_pct: bool = False,
        add_tag: str | None = None,
        remove_tag: str | None = None,
        profile_id: int | None = None,
    ) -> int:
        """Atomowo aktualizuje pola użytkownika (tier, forma, pojemność, poziom flakonu, tagi) dla wielu perfum naraz."""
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
        if item_kind is not None:
            static_fields.append("item_kind = ?")
            static_values.append(item_kind.strip())
        if volume is not None:
            static_fields.append("volume = ?")
            static_values.append(volume.strip())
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
            update_params: list[tuple[object, ...]] = []
            for item_id, old_lt, old_sid in to_move:
                affected_old_buckets.add((old_lt, old_sid if old_lt == "shop" else None))
                update_params.append((target_list_type, resolved_shop_id, next_rank, now, item_id, prof_id))
                next_rank += 1

            self._conn.executemany(
                "UPDATE perfumes SET list_type = ?, shop_id = ?, rank_position = ?, updated_at = ? "
                "WHERE id = ? AND profile_id = ?",
                update_params,
            )
            for old_lt, old_sid in affected_old_buckets:
                self._reindex_in_tx(old_lt, prof_id, shop_id=old_sid)
        return len(update_params)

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
        return deleted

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
        allowed_targets: set[str] | None = None
        if only_names is not None:
            allowed_targets = {_path_basename_lower(str(name)) for name in only_names if name}
            if not allowed_targets:
                return 0
        cur = self._conn.execute("SELECT image_local_path FROM perfumes WHERE image_local_path != ''")
        used_names: set[str] = {_path_basename_lower(str(name)) for name in protected_names if name}
        for row in cur.fetchall():
            path_str = row["image_local_path"]
            if path_str:
                used_names.add(_path_basename_lower(str(path_str)))

        now_ts = time.time() if min_age_seconds > 0.0 else 0.0
        removed = 0
        if allowed_targets is not None:
            candidate_files = [
                f
                for f in self.images_dir.glob("bottle_*")
                if f.name.lower() in allowed_targets
            ]
        else:
            candidate_files = list(self.images_dir.glob("bottle_*"))

        for file in candidate_files:
            fname_low = file.name.lower()
            if fname_low in used_names:
                continue
            if file.is_file():
                try:
                    if min_age_seconds > 0.0 and (now_ts - file.stat().st_mtime) < min_age_seconds:
                        continue
                    file.unlink()
                    removed += 1
                except OSError as exc:
                    _log.warning("Nie udało się usunąć osieroconego obrazu %s: %s", file, exc)
        return removed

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

    def get_setting(self, key: str, default: str = "") -> str:
        cur = self._conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,))
        row = cur.fetchone()
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def record_price_snapshot(
        self,
        perfume_id: int,
        price_pln: float,
        volume_ml: float,
        per_100ml: float,
        *,
        profile_id: int | None = None,
        recorded_at: str | None = None,
    ) -> bool:
        """Zapisuje punkt historii cen PerfumeHub (pomija duplikat tej samej ceny w ciągu 24h)."""
        if not (math.isfinite(price_pln) and math.isfinite(per_100ml) and price_pln > 0 and per_100ml > 0):
            return False
        from src.models import parse_note_timestamp  # noqa: PLC0415

        pid = self._resolve_profile_id(profile_id)
        safe_vol = round(max(0.0, volume_ml), 2) if math.isfinite(volume_ml) else 0.0
        ts = recorded_at or _now_iso()
        with self._conn:
            owner = self._conn.execute(
                "SELECT 1 FROM perfumes WHERE id = ? AND profile_id = ?",
                (int(perfume_id), pid),
            ).fetchone()
            if owner is None:
                return False
            latest = self._conn.execute(
                "SELECT per_100ml, recorded_at FROM price_history "
                "WHERE profile_id = ? AND perfume_id = ? ORDER BY recorded_at DESC, id DESC LIMIT 1",
                (pid, int(perfume_id)),
            ).fetchone()
            if latest is not None:
                prev_per100 = float(latest["per_100ml"])
                if abs(prev_per100 - per_100ml) < 0.05:
                    prev_dt = parse_note_timestamp(str(latest["recorded_at"] or ""))
                    cur_dt = parse_note_timestamp(ts)
                    if prev_dt is not None and cur_dt is not None and abs((cur_dt - prev_dt).total_seconds()) < 24 * 3600:
                        return False
            self._conn.execute(
                "INSERT INTO price_history (profile_id, perfume_id, price_pln, volume_ml, per_100ml, recorded_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (pid, int(perfume_id), round(price_pln, 2), safe_vol, round(per_100ml, 2), ts),
            )
        return True

    def list_price_history(
        self,
        perfume_id: int,
        *,
        limit: int = 60,
        profile_id: int | None = None,
    ) -> list[dict[str, object]]:
        """Zwraca historię cen PerfumeHub (od najnowszej) dla wskazanego perfuma."""
        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute(
            "SELECT price_pln, volume_ml, per_100ml, recorded_at FROM price_history "
            "WHERE profile_id = ? AND perfume_id = ? ORDER BY recorded_at DESC, id DESC LIMIT ?",
            (pid, int(perfume_id), max(1, int(limit))),
        ).fetchall()
        return [
            {
                "price_pln": float(r["price_pln"]),
                "volume_ml": float(r["volume_ml"]),
                "per_100ml": float(r["per_100ml"]),
                "recorded_at": str(r["recorded_at"] or ""),
            }
            for r in rows
        ]

    def list_price_drops(
        self,
        *,
        min_drop_pct: float = 5.0,
        profile_id: int | None = None,
    ) -> dict[int, float]:
        """Zwraca mapę {perfume_id: spadek_pct_vs_avg} dla perfum ze spadkiem ceny >= min_drop_pct."""
        from src.pricing import PriceHistoryPoint, compute_price_trend  # noqa: PLC0415

        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute(
            "SELECT perfume_id, price_pln, volume_ml, per_100ml, recorded_at FROM price_history "
            "WHERE profile_id = ? ORDER BY perfume_id ASC, recorded_at DESC, id DESC",
            (pid,),
        ).fetchall()
        by_perf: dict[int, list[PriceHistoryPoint]] = {}
        for r in rows:
            by_perf.setdefault(int(r["perfume_id"]), []).append(
                PriceHistoryPoint(
                    price_pln=float(r["price_pln"]),
                    volume_ml=float(r["volume_ml"]),
                    per_100ml=float(r["per_100ml"]),
                    recorded_at=str(r["recorded_at"] or ""),
                )
            )
        drops: dict[int, float] = {}
        for perf_id, pts in by_perf.items():
            trend = compute_price_trend(pts)
            if trend is not None and trend.diff_vs_avg_pct <= -abs(min_drop_pct):
                drops[perf_id] = trend.diff_vs_avg_pct
        return drops
