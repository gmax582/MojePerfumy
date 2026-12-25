"""Mixin SQLite obsługujący kopie zapasowe (.db), bezpieczne przywracanie ze stagingiem/rollbackiem, rotację dzienną, VACUUM i statystyki dysku."""

from __future__ import annotations

import contextlib
import re
import sqlite3
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from src.db_schema import REQUIRED_TABLE_COLUMNS, atomic_sqlite_backup, migrate_connection_schema
from src.logging_config import get_logger

if TYPE_CHECKING:
    from src.models import UserProfile

_log = get_logger("database.backup")
_DAILY_BACKUP_RE = re.compile(r"^moje_perfumy_\d{4}-\d{2}-\d{2}\.db$")
_VIRTUAL_TABLE_RE = re.compile(r"\bVIRTUAL\s+TABLE\b", re.IGNORECASE)
_REQUIRED_PERFUME_COLS: frozenset[str] = frozenset({"name", "list_type"})
_MAX_PRE_RESTORE_BACKUPS = 5


def _validate_and_stage_restore_db(src: Path) -> sqlite3.Connection:
    """Otwiera plik źródłowy wyłącznie do odczytu, sprawdza rozmiar/schemat/integralność i migruje kopię w :memory:."""
    max_restore_bytes = 256 * 1024 * 1024
    # Ochrona przed OOM i długim skanem UI: sprawdź rozmiar .db oraz ewentualnego -wal PRZED otwarciem
    try:
        file_size = src.stat().st_size
        wal_path = src.with_name(f"{src.name}-wal")
        wal_size = wal_path.stat().st_size if wal_path.exists() else 0
    except OSError as exc:
        raise ValueError(f"Nie można odczytać rozmiaru pliku bazy: {exc}") from exc
    total_disk_bytes = file_size + wal_size
    if total_disk_bytes > max_restore_bytes:
        raise ValueError(
            f"Plik bazy SQLite jest zbyt duży ({total_disk_bytes // (1024 * 1024)} MB; "
            f"limit: {max_restore_bytes // (1024 * 1024)} MB)."
        )

    src_conn: sqlite3.Connection | None = None
    staging = sqlite3.connect(":memory:")
    staging.row_factory = sqlite3.Row
    try:
        try:
            src_conn = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
        except (sqlite3.Error, ValueError, OSError) as ro_exc:
            if wal_size > 0:
                raise ValueError(f"Nie można otworzyć pliku bazy wyłącznie do odczytu: {ro_exc}") from ro_exc
            try:
                src_conn = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
            except (sqlite3.Error, ValueError, OSError) as imm_exc:
                raise ValueError(f"Nie można otworzyć pliku bazy wyłącznie do odczytu: {imm_exc}") from imm_exc

        # Utwardzenie: wyłącz trusted_schema i wymuś tryb tylko do odczytu na obcym pliku SQLite
        with contextlib.suppress(sqlite3.Error):
            src_conn.execute("PRAGMA trusted_schema = OFF")
        with contextlib.suppress(sqlite3.Error):
            src_conn.execute("PRAGMA query_only = ON")

        # Odrzuć potencjalnie złośliwe triggery, widoki i tabele wirtualne PRZED quick_check i backupem
        schema_rows = src_conn.execute("SELECT type, name, sql FROM sqlite_master").fetchall()
        for obj_type, _obj_name, obj_sql in schema_rows:
            if obj_type in ("trigger", "view"):
                raise ValueError("Wybrany plik SQLite zawiera nieobsługiwane obiekty schematu (trigger/view/virtual table).")
            if obj_type == "table" and obj_sql and _VIRTUAL_TABLE_RE.search(str(obj_sql)):
                raise ValueError("Wybrany plik SQLite zawiera nieobsługiwane obiekty schematu (trigger/view/virtual table).")

        # Sprawdź logiczny rozmiar bazy (page_count * page_size) zanim uruchomimy quick_check / backup do :memory:
        page_count_row = src_conn.execute("PRAGMA page_count").fetchone()
        page_size_row = src_conn.execute("PRAGMA page_size").fetchone()
        logical_bytes = int(page_count_row[0] if page_count_row else 0) * int(page_size_row[0] if page_size_row else 0)
        if logical_bytes > max_restore_bytes:
            raise ValueError(
                f"Logiczny rozmiar bazy SQLite przekracza limit ({logical_bytes // (1024 * 1024)} MB; "
                f"limit: {max_restore_bytes // (1024 * 1024)} MB)."
            )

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

        chk = src_conn.execute("PRAGMA quick_check").fetchone()
        if not chk or str(chk[0]).lower() != "ok":
            raise ValueError("Wybrany plik nie jest poprawną, spójną bazą SQLite.")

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
        # Sprawdź spójność wieloprofilową (także na starszych bazach bez złożonych FK / bez FK perfumes.profile_id)
        cross_checks = (
            ("SELECT COUNT(*) FROM perfumes WHERE profile_id NOT IN (SELECT id FROM profiles)", "perfumes → profiles"),
            ("SELECT COUNT(*) FROM shops WHERE profile_id NOT IN (SELECT id FROM profiles)", "shops → profiles"),
            ("SELECT COUNT(*) FROM ranking_sessions WHERE profile_id NOT IN (SELECT id FROM profiles)", "ranking_sessions → profiles"),
            ("SELECT COUNT(*) FROM perfume_notes WHERE profile_id NOT IN (SELECT id FROM profiles)", "perfume_notes → profiles"),
            ("SELECT COUNT(*) FROM price_history WHERE profile_id NOT IN (SELECT id FROM profiles)", "price_history → profiles"),
            (
                "SELECT COUNT(*) FROM ranking_session_items rsi "
                "JOIN ranking_sessions rs ON rs.id = rsi.session_id "
                "JOIN perfumes p ON p.id = rsi.perfume_id "
                "WHERE rs.profile_id != p.profile_id",
                "ranking_session_items",
            ),
            (
                "SELECT COUNT(*) FROM perfume_notes pn "
                "JOIN perfumes p ON p.id = pn.perfume_id "
                "WHERE pn.profile_id != p.profile_id",
                "perfume_notes → perfumes",
            ),
            (
                "SELECT COUNT(*) FROM perfume_notes pn "
                "JOIN ranking_sessions rs ON rs.id = pn.session_id "
                "WHERE pn.session_id IS NOT NULL AND pn.profile_id != rs.profile_id",
                "perfume_notes → ranking_sessions",
            ),
            (
                "SELECT COUNT(*) FROM price_history ph "
                "JOIN perfumes p ON p.id = ph.perfume_id "
                "WHERE ph.profile_id != p.profile_id",
                "price_history → perfumes",
            ),
            ("SELECT COUNT(*) FROM transactions WHERE profile_id NOT IN (SELECT id FROM profiles)", "transactions → profiles"),
            (
                "SELECT COUNT(*) FROM transactions t JOIN perfumes p ON p.id = t.perfume_id "
                "WHERE t.perfume_id IS NOT NULL AND t.profile_id != p.profile_id",
                "transactions → perfumes",
            ),
            (
                "SELECT COUNT(*) FROM transactions t JOIN shops s ON s.id = t.shop_id "
                "WHERE t.shop_id IS NOT NULL AND t.profile_id != s.profile_id",
                "transactions → shops",
            ),
            ("SELECT COUNT(*) FROM price_alerts WHERE profile_id NOT IN (SELECT id FROM profiles)", "price_alerts → profiles"),
            (
                "SELECT COUNT(*) FROM price_alerts pa JOIN perfumes p ON p.id = pa.perfume_id "
                "WHERE pa.profile_id != p.profile_id",
                "price_alerts → perfumes",
            ),
            (
                "SELECT COUNT(*) FROM decant_offers doff JOIN perfumes p ON p.id = doff.perfume_id "
                "WHERE doff.profile_id != p.profile_id",
                "decant_offers → perfumes",
            ),
            (
                "SELECT COUNT(*) FROM decant_reservations dr JOIN decant_offers doff ON doff.id = dr.offer_id "
                "WHERE dr.profile_id != doff.profile_id",
                "decant_reservations → decant_offers",
            ),
            (
                "SELECT COUNT(*) FROM capsule_items ci JOIN capsules c ON c.id = ci.capsule_id JOIN perfumes p ON p.id = ci.perfume_id "
                "WHERE c.profile_id != p.profile_id",
                "capsule_items",
            ),
            (
                "SELECT COUNT(*) FROM tournament_matches tm JOIN tournaments t ON t.id = tm.tournament_id "
                "LEFT JOIN perfumes pa ON pa.id = tm.perfume_a_id "
                "LEFT JOIN perfumes pb ON pb.id = tm.perfume_b_id "
                "LEFT JOIN perfumes pw ON pw.id = tm.winner_id "
                "WHERE (pa.id IS NOT NULL AND pa.profile_id != t.profile_id) "
                "OR (pb.id IS NOT NULL AND pb.profile_id != t.profile_id) "
                "OR (pw.id IS NOT NULL AND pw.profile_id != t.profile_id)",
                "tournament_matches",
            ),
            (
                "SELECT COUNT(*) FROM wear_weather ww JOIN perfume_notes pn ON pn.id = ww.note_id "
                "WHERE ww.profile_id != pn.profile_id",
                "wear_weather → perfume_notes",
            ),
            (
                "SELECT COUNT(*) FROM batch_records br JOIN perfumes p ON p.id = br.perfume_id "
                "WHERE br.profile_id != p.profile_id",
                "batch_records → perfumes",
            ),
            (
                "SELECT COUNT(*) FROM maceration_logs ml JOIN batch_records br ON br.id = ml.batch_id "
                "WHERE ml.profile_id != br.profile_id",
                "maceration_logs → batch_records",
            ),
            (
                "SELECT COUNT(*) FROM layering_recipe_items li JOIN layering_recipes lr ON lr.id = li.recipe_id "
                "JOIN perfumes p ON p.id = li.perfume_id WHERE lr.profile_id != p.profile_id",
                "layering_recipe_items",
            ),
            ("SELECT COUNT(*) FROM gift_recipients WHERE profile_id NOT IN (SELECT id FROM profiles)", "gift_recipients → profiles"),
        )
        for sql, label in cross_checks:
            bad_cnt = int(staging.execute(sql).fetchone()[0])
            if bad_cnt > 0:
                raise ValueError(
                    f"Plik kopii zawiera niespójne powiązania między profilami ({label}: {bad_cnt})."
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

    if TYPE_CHECKING:
        _conn: sqlite3.Connection
        db_path: Path
        images_dir: Path
        _active_profile_id: int
        _pin_failures: dict[int, tuple[int, float]]

        def _migrate_schema(self) -> None: ...
        def _ensure_default_profile(self) -> None: ...
        def _load_persisted_pin_lockouts(self) -> None: ...
        def get_profile(self, profile_id: int) -> UserProfile | None: ...
        def set_active_profile(self, profile_id: int) -> UserProfile: ...
        def get_setting(self, key: str, default: str = "") -> str: ...

    def backup_database(self, dest_path: Path | str) -> Path:
        """Atomowo zapisuje pełną, spójną kopię pliku SQLite (.db) metodą sqlite3.Connection.backup()."""
        return atomic_sqlite_backup(self._conn, dest_path)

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
                stamp = datetime.now(tz=UTC).astimezone().strftime("%Y%m%d_%H%M%S_%f")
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
            if last_raw.isascii() and last_raw.isdigit():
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
        except Exception as orig_exc:
            rollback_err: sqlite3.Error | None = None
            if safety_bak is not None and safety_bak.exists():
                try:
                    if self._conn.in_transaction:
                        self._conn.rollback()
                    bak_conn = sqlite3.connect(str(safety_bak))
                    try:
                        bak_conn.backup(self._conn)
                    finally:
                        bak_conn.close()
                    self._apply_connection_pragmas()
                except sqlite3.Error as rb_exc:
                    rollback_err = rb_exc
                    _log.critical(
                        "KRYTYCZNY BŁĄD rollbacku bazy! Zachowana kopia bezpieczeństwa: %s (błąd: %s)",
                        safety_bak,
                        rb_exc,
                    )
            self._active_profile_id = prev_active_profile_id
            self._pin_failures.clear()
            self._pin_failures.update(prev_pin_failures)
            if rollback_err is not None:
                raise RuntimeError(
                    f"Przywracanie bazy nie powiodło się ({orig_exc}), a automatyczny rollback również zawiódł "
                    f"({rollback_err}). Bezpieczna kopia znajduje się w: {safety_bak}"
                ) from orig_exc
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
        _rotate_daily_backups(backup_dir, max_backups=max_backups)
        return saved

    def vacuum_database(self) -> None:
        """Kompaktuje plik SQLite (odzyskuje wolne miejsce po usunięciach) i przycina WAL."""
        self._conn.commit()
        self._conn.execute("VACUUM")
        with contextlib.suppress(sqlite3.Error):
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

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


def _rotate_daily_backups(backup_dir: Path, *, max_backups: int = 7) -> None:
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


def create_daily_backup_from_file(db_path: Path | str, *, max_backups: int = 7) -> Path | None:
    """Tworzy dzienną kopię bazy z osobnego połączenia SQLite (bezpieczne dla QThreadPool)."""
    src = Path(db_path)
    if str(db_path) == ":memory:" or not src.is_file():
        return None
    backup_dir = src.parent / "backups"
    today_str = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d")
    target = backup_dir / f"moje_perfumy_{today_str}.db"
    try:
        if target.is_file() and target.stat().st_size > 0:
            return target
    except OSError:
        pass
    conn = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True, timeout=10.0)
    try:
        saved = atomic_sqlite_backup(conn, target)
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn.close()
    _rotate_daily_backups(backup_dir, max_backups=max_backups)
    return saved


def vacuum_database_file(db_path: Path | str) -> None:
    """Wykonuje VACUUM na osobnym połączeniu SQLite (bezpieczne dla QThreadPool)."""
    path = Path(db_path)
    if str(db_path) == ":memory:" or not path.is_file():
        return
    conn = sqlite3.connect(str(path), timeout=30.0)
    try:
        conn.execute("VACUUM")
        with contextlib.suppress(sqlite3.Error):
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn.close()


def _normalize_image_name(raw: str) -> str:
    return str(raw).replace("\\\\", "/").replace("\\", "/").rsplit("/", 1)[-1].lower()


def find_orphan_image_files(
    images_dir: Path,
    used_names: set[str],
    *,
    min_age_seconds: float = 0.0,
    only_names: Iterable[str] | None = None,
) -> list[Path]:
    """Zwraca listę osieroconych plików bottle_* w images_dir według znormalizowanego zbioru nazw."""
    if not images_dir.is_dir():
        return []
    norm_used = {_normalize_image_name(n) for n in used_names if n}
    allowed_targets: set[str] | None = None
    if only_names is not None:
        allowed_targets = {_normalize_image_name(name) for name in only_names if name}
        if not allowed_targets:
            return []
    resolved_dir = images_dir.resolve()
    now_ts = time.time() if min_age_seconds > 0.0 else 0.0
    if allowed_targets is not None:
        candidate_files: list[Path] = []
        for name in allowed_targets:
            if not name.startswith("bottle_"):
                continue
            cand = images_dir / name
            try:
                if cand.is_file() and not cand.is_symlink() and cand.resolve().parent == resolved_dir:
                    candidate_files.append(cand)
            except OSError:
                continue
    else:
        candidate_files = list(images_dir.glob("bottle_*"))

    orphans: list[Path] = []
    for file in candidate_files:
        if file.name.lower() in norm_used:
            continue
        try:
            if not file.is_file() or file.is_symlink() or file.resolve().parent != resolved_dir:
                continue
            if min_age_seconds > 0.0 and (now_ts - file.stat().st_mtime) < min_age_seconds:
                continue
            orphans.append(file)
        except OSError:
            continue
    return orphans


def remove_orphan_image_files(
    images_dir: Path,
    used_names: set[str],
    *,
    min_age_seconds: float = 0.0,
    only_names: Iterable[str] | None = None,
) -> int:
    """Usuwa z katalogu images/ osierocone pliki bottle_* według przekazanego zbioru używanych nazw."""
    removed = 0
    for file in find_orphan_image_files(
        images_dir,
        used_names,
        min_age_seconds=min_age_seconds,
        only_names=only_names,
    ):
        try:
            file.unlink()
            removed += 1
        except OSError as exc:
            _log.warning("Nie udało się usunąć osieroconego obrazu %s: %s", file, exc)
    return removed


def cleanup_orphan_images_from_file(
    db_path: Path | str,
    images_dir: Path,
    *,
    protected_names: Iterable[str] = (),
    min_age_seconds: float = 3600.0,
) -> int:
    """Odczytuje używane ścieżki z osobnego połączenia RO i usuwa osierocone miniatury (bezpieczne dla QThreadPool)."""
    path = Path(db_path)
    if str(db_path) == ":memory:" or not path.is_file() or not images_dir.is_dir():
        return 0
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10.0)
    try:
        rows = conn.execute("SELECT image_local_path FROM perfumes WHERE image_local_path != ''").fetchall()
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn.close()
    used_names = {_normalize_image_name(name) for name in protected_names if name}
    for r in rows:
        if r and r[0]:
            used_names.add(_normalize_image_name(str(r[0])))
    return remove_orphan_image_files(images_dir, used_names, min_age_seconds=min_age_seconds)
