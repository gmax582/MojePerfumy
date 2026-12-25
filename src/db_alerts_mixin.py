"""Mixin SQLite obsługujący alerty cenowe (price_alerts) dla obserwowanych zapachów."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING


@dataclass
class PriceAlertRule:
    """Reguła alertu cenowego dla konkretnego perfuma."""

    id: int | None = None
    profile_id: int = 1
    perfume_id: int = 0
    target_per_100ml: float | None = None
    min_drop_pct: float = 10.0
    enabled: bool = True
    last_triggered_at: str = ""


class AlertsDatabaseMixin:
    """Metody CRUD dla tabeli price_alerts."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    @staticmethod
    def _row_to_alert(row: sqlite3.Row) -> PriceAlertRule:
        return PriceAlertRule(
            id=int(row["id"]),
            profile_id=int(row["profile_id"]),
            perfume_id=int(row["perfume_id"]),
            target_per_100ml=float(row["target_per_100ml"]) if row["target_per_100ml"] is not None else None,
            min_drop_pct=float(row["min_drop_pct"] or 10.0),
            enabled=bool(row["enabled"]),
            last_triggered_at=str(row["last_triggered_at"] or ""),
        )

    def upsert_price_alert(
        self,
        perfume_id: int,
        *,
        target_per_100ml: float | None = None,
        min_drop_pct: float = 10.0,
        enabled: bool = True,
        profile_id: int | None = None,
    ) -> PriceAlertRule:
        import math  # noqa: PLC0415

        pid = self._resolve_profile_id(profile_id)
        tgt_raw = float(target_per_100ml) if target_per_100ml is not None else None
        tgt = round(tgt_raw, 2) if (tgt_raw is not None and math.isfinite(tgt_raw) and tgt_raw > 0) else None
        drop_raw = float(min_drop_pct)
        drop_pct = max(0.0, min(95.0, drop_raw)) if math.isfinite(drop_raw) else 10.0
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO price_alerts (profile_id, perfume_id, target_per_100ml, min_drop_pct, enabled)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(profile_id, perfume_id) DO UPDATE SET
                    target_per_100ml = excluded.target_per_100ml,
                    min_drop_pct = excluded.min_drop_pct,
                    enabled = excluded.enabled
                """,
                (pid, int(perfume_id), tgt, round(drop_pct, 1), 1 if enabled else 0),
            )
        row = self._conn.execute(
            "SELECT * FROM price_alerts WHERE profile_id = ? AND perfume_id = ?",
            (pid, int(perfume_id)),
        ).fetchone()
        return self._row_to_alert(row)

    def list_price_alerts(self, *, enabled_only: bool = False, profile_id: int | None = None) -> list[PriceAlertRule]:
        pid = self._resolve_profile_id(profile_id)
        sql = "SELECT * FROM price_alerts WHERE profile_id = ?"
        params: list[object] = [pid]
        if enabled_only:
            sql += " AND enabled = 1"
        sql += " ORDER BY id ASC"
        return [self._row_to_alert(r) for r in self._conn.execute(sql, params).fetchall()]

    def delete_price_alert(self, perfume_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM price_alerts WHERE profile_id = ? AND perfume_id = ?",
                (pid, int(perfume_id)),
            )
            return cur.rowcount > 0

    def mark_price_alert_triggered(self, perfume_id: int, triggered_at: str, *, profile_id: int | None = None) -> None:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            self._conn.execute(
                "UPDATE price_alerts SET last_triggered_at = ? WHERE profile_id = ? AND perfume_id = ?",
                (str(triggered_at or ""), pid, int(perfume_id)),
            )
