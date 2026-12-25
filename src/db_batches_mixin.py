"""Mixin SQLite obsługujący dziennik partii (batch_records) i checkpointów maceracji (maceration_logs)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.db_schema import utc_now_iso

VALID_BATCH_STATUSES: tuple[str, ...] = ("resting", "ready", "aged")


@dataclass
class MacerationLog:
    id: int | None = None
    batch_id: int = 0
    logged_at: str = ""
    longevity_hours: float | None = None
    scent_note: str = ""


@dataclass
class BatchRecord:
    id: int | None = None
    profile_id: int = 1
    perfume_id: int = 0
    batch_code: str = ""
    produced_date: str = ""
    opened_date: str = ""
    status: str = "resting"
    notes: str = ""
    created_at: str = ""
    logs: list[MacerationLog] = field(default_factory=list)


class BatchesDatabaseMixin:
    """Metody CRUD dla tabel batch_records i maceration_logs."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    def add_batch_record(self, rec: BatchRecord, *, profile_id: int | None = None) -> BatchRecord:
        pid = self._resolve_profile_id(profile_id)
        st = rec.status if rec.status in VALID_BATCH_STATUSES else "resting"
        now = utc_now_iso()
        with self._conn:
            owner = self._conn.execute(
                "SELECT 1 FROM perfumes WHERE id = ? AND profile_id = ?",
                (int(rec.perfume_id), pid),
            ).fetchone()
            if owner is None:
                raise ValueError(f"Perfum o ID {rec.perfume_id} nie istnieje w tym profilu.")
            cur = self._conn.execute(
                """
                INSERT INTO batch_records (profile_id, perfume_id, batch_code, produced_date, opened_date, status, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    int(rec.perfume_id),
                    (rec.batch_code or "").strip()[:48],
                    (rec.produced_date or "").strip()[:20],
                    (rec.opened_date or "").strip()[:20],
                    st,
                    (rec.notes or "").strip()[:300],
                    now,
                ),
            )
            bid = int(cur.lastrowid)
        return self.get_batch_record(bid, profile_id=pid)  # type: ignore[return-value]

    def _hydrate_batch(self, row: sqlite3.Row) -> BatchRecord:
        bid = int(row["id"])
        pid = int(row["profile_id"])
        logs = [
            MacerationLog(
                id=int(lr["id"]),
                batch_id=bid,
                logged_at=str(lr["logged_at"] or ""),
                longevity_hours=float(lr["longevity_hours"]) if lr["longevity_hours"] is not None else None,
                scent_note=str(lr["scent_note"] or ""),
            )
            for lr in self._conn.execute(
                "SELECT * FROM maceration_logs WHERE batch_id = ? AND profile_id = ? ORDER BY logged_at DESC, id DESC",
                (bid, pid),
            ).fetchall()
        ]
        return BatchRecord(
            id=bid,
            profile_id=int(row["profile_id"]),
            perfume_id=int(row["perfume_id"]),
            batch_code=str(row["batch_code"] or ""),
            produced_date=str(row["produced_date"] or ""),
            opened_date=str(row["opened_date"] or ""),
            status=str(row["status"] or "resting"),
            notes=str(row["notes"] or ""),
            created_at=str(row["created_at"] or ""),
            logs=logs,
        )

    def get_batch_record(self, batch_id: int, *, profile_id: int | None = None) -> BatchRecord | None:
        pid = self._resolve_profile_id(profile_id)
        row = self._conn.execute("SELECT * FROM batch_records WHERE id = ? AND profile_id = ?", (int(batch_id), pid)).fetchone()
        return self._hydrate_batch(row) if row is not None else None

    def list_batch_records(self, *, perfume_id: int | None = None, profile_id: int | None = None) -> list[BatchRecord]:
        pid = self._resolve_profile_id(profile_id)
        if perfume_id is not None:
            rows = self._conn.execute(
                "SELECT * FROM batch_records WHERE profile_id = ? AND perfume_id = ? ORDER BY id DESC",
                (pid, int(perfume_id)),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM batch_records WHERE profile_id = ? ORDER BY id DESC", (pid,)).fetchall()
        return [self._hydrate_batch(r) for r in rows]

    def update_batch_record(
        self,
        batch_id: int,
        rec: BatchRecord,
        *,
        profile_id: int | None = None,
    ) -> BatchRecord | None:
        pid = self._resolve_profile_id(profile_id)
        st = rec.status if rec.status in VALID_BATCH_STATUSES else "resting"
        with self._conn:
            cur = self._conn.execute(
                """
                UPDATE batch_records
                SET perfume_id = ?, batch_code = ?, produced_date = ?, opened_date = ?, status = ?, notes = ?
                WHERE id = ? AND profile_id = ?
                """,
                (
                    int(rec.perfume_id),
                    (rec.batch_code or "").strip()[:48],
                    (rec.produced_date or "").strip()[:20],
                    (rec.opened_date or "").strip()[:20],
                    st,
                    (rec.notes or "").strip()[:300],
                    int(batch_id),
                    pid,
                ),
            )
            if cur.rowcount <= 0:
                return None
        return self.get_batch_record(batch_id, profile_id=pid)

    def update_batch_status(self, batch_id: int, status: str, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        st = status if status in VALID_BATCH_STATUSES else "resting"
        with self._conn:
            cur = self._conn.execute("UPDATE batch_records SET status = ? WHERE id = ? AND profile_id = ?", (st, int(batch_id), pid))
            return cur.rowcount > 0

    def delete_batch_record(self, batch_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute("DELETE FROM batch_records WHERE id = ? AND profile_id = ?", (int(batch_id), pid))
            return cur.rowcount > 0

    def add_maceration_log(
        self,
        batch_id: int,
        scent_note: str,
        *,
        longevity_hours: float | None = None,
        logged_at: str = "",
        profile_id: int | None = None,
    ) -> MacerationLog:
        pid = self._resolve_profile_id(profile_id)
        import math  # noqa: PLC0415

        ts = (logged_at or datetime.now(tz=UTC).astimezone().date().isoformat()).strip()[:24]
        lon_raw = float(longevity_hours) if longevity_hours is not None else None
        lon = round(max(0.0, lon_raw), 1) if (lon_raw is not None and math.isfinite(lon_raw) and lon_raw > 0) else None
        with self._conn:
            b_owner = self._conn.execute(
                "SELECT 1 FROM batch_records WHERE id = ? AND profile_id = ?",
                (int(batch_id), pid),
            ).fetchone()
            if b_owner is None:
                raise ValueError(f"Partia o ID {batch_id} nie istnieje w tym profilu.")
            cur = self._conn.execute(
                "INSERT INTO maceration_logs (profile_id, batch_id, logged_at, longevity_hours, scent_note) VALUES (?, ?, ?, ?, ?)",
                (pid, int(batch_id), ts, lon, (scent_note or "").strip()[:300]),
            )
            lid = int(cur.lastrowid)
        return MacerationLog(id=lid, batch_id=int(batch_id), logged_at=ts, longevity_hours=lon, scent_note=(scent_note or "").strip()[:300])

    def update_maceration_log(
        self,
        log_id: int,
        scent_note: str,
        *,
        longevity_hours: float | None = None,
        logged_at: str | None = None,
        profile_id: int | None = None,
    ) -> bool:
        """Aktualizuje treść, trwałość i opcjonalnie datę istniejącego checkpointu maceracji."""
        pid = self._resolve_profile_id(profile_id)
        lon = round(max(0.0, float(longevity_hours)), 1) if (longevity_hours is not None and longevity_hours > 0) else None
        note = (scent_note or "").strip()[:300]
        with self._conn:
            if logged_at is not None and logged_at.strip():
                ts = logged_at.strip()[:24]
                cur = self._conn.execute(
                    "UPDATE maceration_logs SET logged_at = ?, longevity_hours = ?, scent_note = ? "
                    "WHERE id = ? AND profile_id = ?",
                    (ts, lon, note, int(log_id), pid),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE maceration_logs SET longevity_hours = ?, scent_note = ? "
                    "WHERE id = ? AND profile_id = ?",
                    (lon, note, int(log_id), pid),
                )
            return cur.rowcount > 0

    def delete_maceration_log(self, log_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute("DELETE FROM maceration_logs WHERE id = ? AND profile_id = ?", (int(log_id), pid))
            return cur.rowcount > 0
