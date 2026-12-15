"""Mixin SQLite obsługujący kopie zapasowe (.db), bezpieczne przywracanie ze stagingiem/rollbackiem, rotację dzienną, VACUUM i statystyki dysku."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from src.db_schema import REQUIRED_TABLE_COLUMNS, migrate_connection_schema
from src.logging_config import get_logger

if TYPE_CHECKING:
    from src.models import UserProfile

_log = get_logger("database.backup")
_DAILY_BACKUP_RE = re.compile(r"^moje_perfumy_\d{4}-\d{2}-\d{2}\.db$")
_VIRTUAL_TABLE_RE = re.compile(r"\bVIRTUAL\s+TABLE\b", re.IGNORECASE)
_REQUIRED_PERFUME_COLS: frozenset[str] = frozenset({"name", "list_type"})
_MAX_PRE_RESTORE_BACKUPS = 5


def _validate_and_stage_restore_db(src: Path) -> sqlite3.Connection:
    """Otwiera plik źródłowy, weryfikuje integralność/bezpieczeństwo schematu i migruje kopię w bazie staging :memory:."""
    src_conn: sqlite3.Connection | None = None
    staging = sqlite3.connect(":memory:")
    staging.row_factory = sqlite3.Row
    try:
        try:
            src_conn = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
        except (sqlite3.Error, ValueError, OSError):
            src_conn = sqlite3.connect(str(src))
        # Utwardzenie: wyłącz trusted_schema i wymuś tryb tylko do odczytu na obcym pliku SQLite
        with contextlib.suppress(sqlite3.Error):
            src_conn.execute("PRAGMA trusted_schema = OFF")
        with contextlib.suppress(sqlite3.Error):
            src_conn.execute("PRAGMA query_only = ON")

        chk = src_conn.execute("PRAGMA quick_check").fetchone()
        if not chk or str(chk[0]).lower() != "ok":
            raise ValueError("Wybrany plik nie jest poprawną, spójną bazą SQLite.")

        # Odrzuć potencjalnie złośliwe triggery, widoki i tabele wirtualne (SQLite schema injection)
        schema_rows = src_conn.execute("SELECT type, name, sql FROM sqlite_master").fetchall()
        for obj_type, _obj_name, obj_sql in schema_rows:
            if obj_type in ("trigger", "view"):
                raise ValueError("Wybrany plik SQLite zawiera nieobsługiwane obiekty schematu (trigger/view/virtual table).")
            if obj_type == "table" and obj_sql and _VIRTUAL_TABLE_RE.search(str(obj_sql)):
                raise ValueError("Wybrany plik SQLite zawiera nieobsługiwane obiekty schematu (trigger/view/virtual table).")

        tbl = src_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'perfumes'"
        ).fetchone()
        if tbl is None:
            raise ValueError("Wybrany plik SQLite nie zawiera tabeli 'perfumes' (nie jest kopią MojePerfumy).")

        perf_cols = {str(r[1]) for r in src_conn.execute("PRAGMA table_info(perfumes)").fetchall()}
        missing = _REQUIRED_PERFUME_COLS - perf_cols
        if missing:
            raise ValueError(
                f"Tabela 'perfumes' w wybranym pliku nie zawiera wymaganych kolumn: {', '.join(sorted(missing))}."
            )

        # Ochrona przed OOM przy kopiowaniu do :memory: (limit 256 MB)
        max_restore_bytes = 256 * 1024 * 1024
        try:
            file_size = src.stat().st_size
        except OSError as exc:
            raise ValueError(f"Nie można odczytać rozmiaru pliku bazy: {exc}") from exc
        if file_size > max_restore_bytes:
            raise ValueError(
                f"Plik bazy SQLite jest zbyt duży ({file_size // (1024 * 1024)} MB; limit: {max_restore_bytes // (1024 * 1024)} MB)."
            )

        # Kopiuj do bazy staging :memory: i uruchom pełną migrację + PRAGMA foreign_key_check zanim dotkniemy żywej bazy!
        src_conn.backup(staging)
    except sqlite3.DatabaseError as exc:
        staging.close()
        raise ValueError(f"Nieprawidłowy lub uszkodzony plik bazy SQLite: {exc}") from exc
    finally:
        if src_conn is not None:
            with contextlib.suppress(sqlite3.Error):
                src_conn.close()

    try:
        with contextlib.suppress(sqlite3.Error):
            staging.execute("PRAGMA trusted_schema = OFF")
        staging.execute("PRAGMA foreign_keys=ON")
        migrate_connection_schema(staging, strict_profiles=True)

        # Po migracji zweryfikuj pełny schemat wszystkich wymaganych tabel i kolumn
        for table_name, req_cols in REQUIRED_TABLE_COLUMNS.items():
            actual_cols = {str(r["name"]) for r in staging.execute(f"PRAGMA table_info({table_name})").fetchall()}
            missing_cols = req_cols - actual_cols
            if missing_cols:
                raise ValueError(
                    f"Tabela '{table_name}' w pliku kopii nie zawiera wymaganych kolumn: {', '.join(sorted(missing_cols))}."
                )

        fk_errors = staging.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise ValueError(
                f"Plik kopii zawiera niespójne powiązania między rekordami ({len(fk_errors)} błędów integralności)."
            )
        return staging
    except (sqlite3.Error, ValueError) as exc:
        with contextlib.suppress(sqlite3.Error):
            staging.close()
        if isinstance(exc, ValueError):
            raise
        raise ValueError(f"Nieprawidłowa struktura bazy w kopii: {exc}") from exc


class BackupDatabaseMixin:
    """Metody backup/restore/VACUUM i diagnostyki rozmiaru plików dla PerfumeDatabase."""

    _conn: sqlite3.Connection
    db_path: Path
    images_dir: Path
    _active_profile_id: int
    _pin_failures: dict[int, tuple[int, float]]

    def _init_schema(self) -> None: ...
    def _migrate_schema(self) -> None: ...
    def _ensure_default_profile(self) -> None: ...
    def _migrate_orphan_shop_perfumes(self) -> None: ...
    def _load_persisted_pin_lockouts(self) -> None: ...
    def get_profile(self, profile_id: int) -> UserProfile | None: ...
    def set_active_profile(self, profile_id: int) -> UserProfile: ...
    def get_setting(self, key: str, default: str = "") -> str: ...

    def backup_database(self, dest_path: Path | str) -> Path:
        """Atomowo zapisuje pełną, spójną kopię pliku SQLite (.db) metodą sqlite3.Connection.backup()."""
        out = Path(dest_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=str(out.parent))
        os.close(fd)
        tmp = Path(tmp_name)
        dst_conn: sqlite3.Connection | None = None
        try:
            dst_conn = sqlite3.connect(str(tmp))
            self._conn.backup(dst_conn)
            dst_conn.close()
            dst_conn = None
            os.replace(tmp, out)
            return out
        except Exception:
            if dst_conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    dst_conn.close()
            with contextlib.suppress(OSError):
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
            raise

    def _apply_connection_pragmas(self) -> None:
        if str(self.db_path) != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA cache_size=-16000")
            self._conn.execute("PRAGMA busy_timeout=10000")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def restore_database(self, src_path: Path | str) -> Path | None:
        """Waliduje plik SQLite (.db/.bak) na kopii staging, zapisuje kopię bezpieczeństwa, przywraca dane z rollbackiem."""
        src = Path(src_path)
        if not src.exists() or not src.is_file():
            raise ValueError(f"Wybrany plik bazy nie istnieje: {src}")
        if str(self.db_path) != ":memory:":
            with contextlib.suppress(OSError):
                if src.resolve() == self.db_path.resolve():
                    raise ValueError("Nie można przywrócić aktualnie otwartego pliku bazy na samego siebie.")

        staging = _validate_and_stage_restore_db(src)
        prev_active_profile_id = self._active_profile_id
        prev_pin_failures = dict(self._pin_failures)
        safety_bak: Path | None = None
        try:
            if self._conn.in_transaction:
                self._conn.rollback()
            if str(self.db_path) != ":memory:" and self.db_path.exists():
                stamp = datetime.now(tz=UTC).astimezone().strftime("%Y%m%d_%H%M%S")
                bak_path = self.db_path.with_name(f"{self.db_path.name}.pre_restore_{stamp}.bak")
                safety_bak = self.backup_database(bak_path)

            try:
                staging.backup(self._conn)
            except sqlite3.DatabaseError as exc:
                raise ValueError(f"Nieprawidłowy lub uszkodzony plik bazy SQLite: {exc}") from exc

            self._apply_connection_pragmas()
            self._ensure_default_profile()

            self._pin_failures.clear()
            self._load_persisted_pin_lockouts()

            # Wyznacz profil startowy wyłącznie na podstawie przywróconej bazy (bez wycieku starego _active_profile_id)
            target_profile: UserProfile | None = None
            last_raw = self.get_setting("last_profile_id", "").strip()
            if last_raw.isdigit():
                target_profile = self.get_profile(int(last_raw))
            if target_profile is None:
                first_row = self._conn.execute("SELECT id FROM profiles ORDER BY id ASC LIMIT 1").fetchone()
                if first_row is not None:
                    target_profile = self.get_profile(int(first_row["id"]))

            if target_profile is not None and target_profile.id is not None:
                if target_profile.has_pin:
                    # Nigdy nie aktywuj automatycznie profilu z PIN-em — UI wymusi ponowne uwierzytelnienie!
                    self._active_profile_id = int(target_profile.id)
                else:
                    self.set_active_profile(int(target_profile.id))

            # Rotuj stare kopie .pre_restore_*.bak dopiero po udanym przywróceniu
            if safety_bak is not None and str(self.db_path) != ":memory:":
                pre_baks = sorted(
                    self.db_path.parent.glob(f"{self.db_path.name}.pre_restore_*.bak"),
                    key=lambda p: p.name,
                    reverse=True,
                )
                for old_bak in pre_baks[_MAX_PRE_RESTORE_BACKUPS:]:
                    with contextlib.suppress(OSError):
                        old_bak.unlink(missing_ok=True)
            return safety_bak
        except Exception:
            if safety_bak is not None and safety_bak.exists():
                with contextlib.suppress(sqlite3.Error):
                    if self._conn.in_transaction:
                        self._conn.rollback()
                    bak_conn = sqlite3.connect(str(safety_bak))
                    try:
                        bak_conn.backup(self._conn)
                    finally:
                        bak_conn.close()
                    self._apply_connection_pragmas()
            self._active_profile_id = prev_active_profile_id
            self._pin_failures.clear()
            self._pin_failures.update(prev_pin_failures)
            raise
        finally:
            with contextlib.suppress(sqlite3.Error):
                staging.close()

    def ensure_daily_backup(self, *, max_backups: int = 7) -> Path | None:
        """Tworzy codzienną kopię zapasową w `data/backups/` z bezpieczną rotacją wyłącznie dziennych kopii YYYY-MM-DD."""
        if str(self.db_path) == ":memory:" or not self.db_path.exists():
            return None
        backup_dir = self.db_path.parent / "backups"
        today_str = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d")
        target = backup_dir / f"moje_perfumy_{today_str}.db"
        if target.exists() and target.stat().st_size > 0:
            return target
        saved = self.backup_database(target)
        keep = max(1, int(max_backups))
        existing = sorted(
            (p for p in backup_dir.glob("moje_perfumy_*.db") if _DAILY_BACKUP_RE.match(p.name)),
            key=lambda p: p.name,
            reverse=True,
        )
        for old_file in existing[keep:]:
            try:
                old_file.unlink(missing_ok=True)
            except OSError as exc:
                _log.warning("Nie udało się usunąć starej kopii dziennej %s: %s", old_file, exc)
        return saved

    def vacuum_database(self) -> None:
        """Kompaktuje plik SQLite (odzyskuje wolne miejsce po usunięciach)."""
        self._conn.commit()
        self._conn.execute("VACUUM")

    def storage_stats(self) -> tuple[int, int, int]:
        """Zwraca (rozmiar_bazy_B_z_WAL_SHM, liczba_miniaturek, rozmiar_miniaturek_B)."""
        db_bytes = 0
        if str(self.db_path) != ":memory:" and self.db_path.exists():
            for suffix in ("", "-wal", "-shm"):
                p = Path(f"{self.db_path}{suffix}") if suffix else self.db_path
                if p.exists():
                    with contextlib.suppress(OSError):
                        db_bytes += p.stat().st_size
        img_count = 0
        img_bytes = 0
        if self.images_dir.exists():
            for f in self.images_dir.glob("bottle_*"):
                if f.is_file():
                    img_count += 1
                    with contextlib.suppress(OSError):
                        img_bytes += f.stat().st_size
        return db_bytes, img_count, img_bytes
