"""Mixin SQLite obsługujący ustawienia aplikacji (app_settings) oraz historię i spadki cen PerfumeHub."""

from __future__ import annotations

import math
import sqlite3
from typing import TYPE_CHECKING

from src.db_schema import utc_now_iso

_now_iso = utc_now_iso


class PricesDatabaseMixin:
    """Operacje na tabelach app_settings oraz price_history."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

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
        from datetime import UTC  # noqa: PLC0415

        from src.models import parse_note_timestamp  # noqa: PLC0415

        pid = self._resolve_profile_id(profile_id)
        safe_vol = round(max(0.0, volume_ml), 2) if math.isfinite(volume_ml) else 0.0
        raw_ts = (recorded_at or "").strip()
        if raw_ts:
            dt_in = parse_note_timestamp(raw_ts)
            ts = dt_in.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00") if dt_in is not None else raw_ts
        else:
            ts = _now_iso()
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
            "SELECT id, price_pln, volume_ml, per_100ml, recorded_at FROM price_history "
            "WHERE profile_id = ? AND perfume_id = ? ORDER BY recorded_at DESC, id DESC LIMIT ?",
            (pid, int(perfume_id), max(1, int(limit))),
        ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "price_pln": float(r["price_pln"]),
                "volume_ml": float(r["volume_ml"]),
                "per_100ml": float(r["per_100ml"]),
                "recorded_at": str(r["recorded_at"] or ""),
            }
            for r in rows
        ]

    def delete_price_history_entry(self, entry_id: int, *, profile_id: int | None = None) -> bool:
        """Usuwa pojedynczy (np. odstający) odczyt z historii cen PerfumeHub."""
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM price_history WHERE id = ? AND profile_id = ?",
                (int(entry_id), pid),
            )
            return cur.rowcount > 0

    def restore_price_history_entry(
        self,
        perfume_id: int,
        entry: dict[str, object],
        *,
        profile_id: int | None = None,
    ) -> int | None:
        """Przywraca usunięty odczyt historii cen (bez 24h deduplikacji)."""
        from datetime import UTC  # noqa: PLC0415

        from src.models import parse_note_timestamp  # noqa: PLC0415

        price_pln = float(entry.get("price_pln") or 0.0)  # type: ignore[arg-type]
        per_100ml = float(entry.get("per_100ml") or 0.0)  # type: ignore[arg-type]
        volume_ml = float(entry.get("volume_ml") or 0.0)  # type: ignore[arg-type]
        safe_vol = round(max(0.0, volume_ml), 2) if math.isfinite(volume_ml) else 0.0
        raw_ts = str(entry.get("recorded_at") or "").strip()
        if raw_ts:
            dt_in = parse_note_timestamp(raw_ts)
            recorded_at = dt_in.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00") if dt_in is not None else raw_ts
        else:
            recorded_at = _now_iso()
        if not (math.isfinite(price_pln) and math.isfinite(per_100ml) and price_pln > 0 and per_100ml > 0):
            return None
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            owner = self._conn.execute(
                "SELECT 1 FROM perfumes WHERE id = ? AND profile_id = ?",
                (int(perfume_id), pid),
            ).fetchone()
            if owner is None:
                return None
            cur = self._conn.execute(
                "INSERT INTO price_history (profile_id, perfume_id, price_pln, volume_ml, per_100ml, recorded_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (pid, int(perfume_id), round(price_pln, 2), safe_vol, round(per_100ml, 2), recorded_at),
            )
            return int(cur.lastrowid) if cur.lastrowid else None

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
