"""Mixin SQLite przechowujący migawki pogody powiązane z wpisami w Dzienniku noszenia (wear_weather)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING


@dataclass(frozen=True)
class WearWeatherSnapshot:
    """Zapisana pogoda dla pojedynczego wpisu noszenia."""

    note_id: int
    temp_c: float
    humidity_pct: float | None = None
    condition: str = ""
    location_name: str = ""


class WeatherDatabaseMixin:
    """Metody zapisu i odczytu pogody w tabeli wear_weather."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    def record_wear_weather(
        self,
        note_id: int,
        temp_c: float,
        *,
        humidity_pct: float | None = None,
        condition: str = "",
        location_name: str = "",
        profile_id: int | None = None,
    ) -> None:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            owner = self._conn.execute(
                "SELECT 1 FROM perfume_notes WHERE id = ? AND profile_id = ?",
                (int(note_id), pid),
            ).fetchone()
            if owner is None:
                raise ValueError(f"Wpis dziennika o ID {note_id} nie istnieje w tym profilu.")
            self._conn.execute(
                """
                INSERT INTO wear_weather (profile_id, note_id, temp_c, humidity_pct, condition, location_name)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(note_id) DO UPDATE SET
                    temp_c = excluded.temp_c,
                    humidity_pct = excluded.humidity_pct,
                    condition = excluded.condition,
                    location_name = excluded.location_name
                WHERE wear_weather.profile_id = excluded.profile_id
                """,
                (
                    pid,
                    int(note_id),
                    round(float(temp_c), 1),
                    round(float(humidity_pct), 1) if humidity_pct is not None else None,
                    (condition or "").strip()[:48],
                    (location_name or "").strip()[:80],
                ),
            )

    def get_wear_weather_map(self, *, profile_id: int | None = None) -> dict[int, WearWeatherSnapshot]:
        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute(
            "SELECT note_id, temp_c, humidity_pct, condition, location_name FROM wear_weather WHERE profile_id = ?",
            (pid,),
        ).fetchall()
        return {
            int(r["note_id"]): WearWeatherSnapshot(
                note_id=int(r["note_id"]),
                temp_c=float(r["temp_c"]),
                humidity_pct=float(r["humidity_pct"]) if r["humidity_pct"] is not None else None,
                condition=str(r["condition"] or ""),
                location_name=str(r["location_name"] or ""),
            )
            for r in rows
        }
