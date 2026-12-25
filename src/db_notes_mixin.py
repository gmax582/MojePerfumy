"""Mixin SQLite obsługujący Dziennik notatek z datą, godziną i osią czasu projekcji (perfume_notes)."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.db_schema import iter_chunks, row_to_note
from src.models import VALID_NOTE_ENTRY_TYPES, PerfumeNoteEntry, parse_note_timestamp


def _canonical_note_timestamp(raw: str) -> str:
    """Waliduje i normalizuje znacznik czasu notatki do spójnego lokalnego ISO (YYYY-MM-DDTHH:MM:SS)."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%dT%H:%M:%S")
    dt = parse_note_timestamp(cleaned)
    if dt is None:
        raise ValueError(f"Nieprawidłowy format daty/czasu notatki: {raw!r}")
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


@dataclass
class WearAnalyticsSummary:
    """Zagregowane statystyki realnego noszenia i zmierzonej trwałości z tabeli perfume_notes."""

    wear_counts: dict[int, int] = field(default_factory=dict)  # perfume_id -> liczba aplikacji ('start')
    last_worn_at: dict[int, str] = field(default_factory=dict)  # perfume_id -> ostatni ISO timestamp noszenia ('start')
    last_note_at: dict[int, str] = field(default_factory=dict)  # perfume_id -> ostatni ISO timestamp dowolnej notatki
    avg_longevity_hours: dict[int, float] = field(default_factory=dict)  # perfume_id -> średnia zmierzona trwałość (h)
    total_notes: int = 0
    total_wears: int = 0


class NotesDatabaseMixin:
    """Metody CRUD oraz analityka noszenia i trwałości dla tabeli perfume_notes."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    def add_perfume_note(
        self,
        perfume_id: int,
        content: str,
        *,
        entry_type: str = "note",
        created_at: str = "",
        session_id: int | None = None,
        profile_id: int | None = None,
    ) -> PerfumeNoteEntry:
        """Dodaje wpis z datą i godziną do dziennika notatek wskazanego perfuma."""
        pid = self._resolve_profile_id(profile_id)
        clean_type = entry_type if entry_type in VALID_NOTE_ENTRY_TYPES else "note"
        clean_content = (content or "").strip()
        ts = _canonical_note_timestamp(created_at)
        sid_val = int(session_id) if session_id is not None else None
        with self._conn:
            owner_row = self._conn.execute(
                "SELECT 1 FROM perfumes WHERE id = ? AND profile_id = ?",
                (int(perfume_id), pid),
            ).fetchone()
            if owner_row is None:
                raise ValueError(f"Perfum o ID {perfume_id} nie należy do profilu {pid}.")
            if sid_val is not None:
                sess_row = self._conn.execute(
                    "SELECT 1 FROM ranking_sessions WHERE id = ? AND profile_id = ?",
                    (sid_val, pid),
                ).fetchone()
                if sess_row is None:
                    raise ValueError(f"Sesja testowa o ID {sid_val} nie należy do profilu {pid}.")
            cur = self._conn.execute(
                """
                INSERT INTO perfume_notes (profile_id, perfume_id, session_id, entry_type, content, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (pid, int(perfume_id), sid_val, clean_type, clean_content, ts),
            )
            note_id = int(cur.lastrowid) if cur.lastrowid is not None else 0
        return PerfumeNoteEntry(
            id=note_id,
            profile_id=pid,
            perfume_id=int(perfume_id),
            session_id=sid_val,
            entry_type=clean_type,
            content=clean_content,
            created_at=ts,
        )

    def list_perfume_notes(
        self,
        perfume_id: int,
        *,
        session_id: int | None = None,
        profile_id: int | None = None,
    ) -> list[PerfumeNoteEntry]:
        """Zwraca wpisy dziennika notatek dla perfuma (najnowsze na górze)."""
        pid = self._resolve_profile_id(profile_id)
        if session_id is not None:
            rows = self._conn.execute(
                """
                SELECT id, profile_id, perfume_id, session_id, entry_type, content, created_at
                FROM perfume_notes
                WHERE profile_id = ? AND perfume_id = ? AND session_id = ?
                ORDER BY created_at DESC, id DESC
                """,
                (pid, int(perfume_id), int(session_id)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT id, profile_id, perfume_id, session_id, entry_type, content, created_at
                FROM perfume_notes
                WHERE profile_id = ? AND perfume_id = ?
                ORDER BY created_at DESC, id DESC
                """,
                (pid, int(perfume_id)),
            ).fetchall()
        return [row_to_note(r) for r in rows]

    def list_all_perfume_notes(self, *, profile_id: int | None = None) -> list[PerfumeNoteEntry]:
        """Zwraca wszystkie wpisy dziennika notatek w aktywnym/wskazanym profilu (do eksportu i statystyk)."""
        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute(
            """
            SELECT id, profile_id, perfume_id, session_id, entry_type, content, created_at
            FROM perfume_notes
            WHERE profile_id = ?
            ORDER BY created_at ASC, id ASC
            """,
            (pid,),
        ).fetchall()
        return [row_to_note(r) for r in rows]

    def update_perfume_note(
        self,
        note_id: int,
        content: str,
        *,
        entry_type: str | None = None,
        created_at: str | None = None,
        perfume_id: int | None = None,
        clear_session_link: bool = False,
        profile_id: int | None = None,
    ) -> bool:
        """Aktualizuje treść, typ, znacznik czasu lub przypisany perfum istniejącej notatki."""
        pid = self._resolve_profile_id(profile_id)
        fields = ["content = ?"]
        params: list[object] = [(content or "").strip()]
        if entry_type is not None:
            if entry_type not in VALID_NOTE_ENTRY_TYPES:
                raise ValueError(f"Nieprawidłowy typ wpisu notatki: {entry_type!r}")
            fields.append("entry_type = ?")
            params.append(entry_type)
        if created_at is not None:
            if not created_at.strip():
                raise ValueError("Data/czas notatki nie może być pusta.")
            fields.append("created_at = ?")
            params.append(_canonical_note_timestamp(created_at))
        target_perfume_id = int(perfume_id) if perfume_id is not None else None
        params.extend([int(note_id), pid])
        with self._conn:
            if target_perfume_id is not None:
                owner_row = self._conn.execute(
                    "SELECT 1 FROM perfumes WHERE id = ? AND profile_id = ?",
                    (target_perfume_id, pid),
                ).fetchone()
                if owner_row is None:
                    raise ValueError(f"Perfum o ID {target_perfume_id} nie należy do profilu {pid}.")
                fields.append("perfume_id = ?")
                params.insert(len(params) - 2, target_perfume_id)
            if clear_session_link:
                fields.append("session_id = NULL")
            cur = self._conn.execute(
                f"UPDATE perfume_notes SET {', '.join(fields)} WHERE id = ? AND profile_id = ?",
                tuple(params),
            )
        return cur.rowcount > 0

    def delete_perfume_note(self, note_id: int, *, profile_id: int | None = None) -> bool:
        """Usuwa pojedynczy wpis z dziennika notatek."""
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM perfume_notes WHERE id = ? AND profile_id = ?",
                (int(note_id), pid),
            )
        return cur.rowcount > 0

    def count_perfume_notes_by_ids(
        self,
        perfume_ids: Iterable[int],
        *,
        since_iso: str = "",
        profile_id: int | None = None,
    ) -> dict[int, int]:
        """Zlicza wpisy dziennika dla zestawu ID perfum (z dzieleniem na paczki po 500 dla limitu SQLite)."""
        clean_ids = sorted({int(x) for x in perfume_ids})
        if not clean_ids:
            return {}
        pid = self._resolve_profile_id(profile_id)
        since_clean = since_iso.strip()
        since_dt = parse_note_timestamp(since_clean) if since_clean else None
        if since_clean and since_dt is None:
            raise ValueError(f"Nieprawidłowy format daty since_iso: {since_iso!r}")
        since_canon = (
            since_dt is not None
            and since_dt.tzinfo is None
            and len(since_clean) in (10, 19)
            and ("T" in since_clean[:11] or len(since_clean) == 10)
        )
        use_sql_since = False
        if since_dt is not None and since_canon:
            non_canon = self._conn.execute(
                "SELECT 1 FROM perfume_notes WHERE profile_id = ? "
                "AND (length(created_at) != 19 OR substr(created_at, 11, 1) != 'T') "
                "LIMIT 1",
                (pid,),
            ).fetchone()
            use_sql_since = non_canon is None
        sql_since_key = since_dt.strftime("%Y-%m-%dT%H:%M:%S") if (use_sql_since and since_dt is not None) else ""
        counts: dict[int, int] = {}
        for chunk in iter_chunks(clean_ids):
            placeholders = ",".join("?" for _ in chunk)
            if since_dt is not None and use_sql_since:
                rows = self._conn.execute(
                    f"SELECT perfume_id, COUNT(*) AS cnt FROM perfume_notes "
                    f"WHERE profile_id = ? AND perfume_id IN ({placeholders}) AND created_at >= ? "
                    f"GROUP BY perfume_id",
                    (pid, *chunk, sql_since_key),
                ).fetchall()
                for r in rows:
                    counts[int(r["perfume_id"])] = int(r["cnt"])
            elif since_dt is not None:
                rows = self._conn.execute(
                    f"SELECT perfume_id, created_at FROM perfume_notes "
                    f"WHERE profile_id = ? AND perfume_id IN ({placeholders})",
                    (pid, *chunk),
                ).fetchall()
                for r in rows:
                    row_dt = parse_note_timestamp(str(r["created_at"] or ""))
                    if row_dt is not None and row_dt >= since_dt:
                        p_key = int(r["perfume_id"])
                        counts[p_key] = counts.get(p_key, 0) + 1
            else:
                rows = self._conn.execute(
                    f"SELECT perfume_id, COUNT(*) AS cnt FROM perfume_notes "
                    f"WHERE profile_id = ? AND perfume_id IN ({placeholders}) "
                    f"GROUP BY perfume_id",
                    (pid, *chunk),
                ).fetchall()
                for r in rows:
                    counts[int(r["perfume_id"])] = int(r["cnt"])
        return counts

    def get_wear_analytics(self, *, profile_id: int | None = None) -> WearAnalyticsSummary:
        """Wylicza statystyki noszenia (liczba aplikacji, ostatnia data, zmierzona trwałość w godzinach)."""
        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute(
            """
            SELECT id, perfume_id, entry_type, created_at
            FROM perfume_notes
            WHERE profile_id = ?
            """,
            (pid,),
        ).fetchall()
        if not rows:
            return WearAnalyticsSummary()

        by_perfume: dict[int, list[tuple[datetime, int, str, str]]] = {}
        for r in rows:
            ts_raw = str(r["created_at"] or "")
            dt = parse_note_timestamp(ts_raw)
            if dt is None:
                continue
            by_perfume.setdefault(int(r["perfume_id"]), []).append(
                (dt, int(r["id"]), str(r["entry_type"] or "note"), ts_raw)
            )

        wear_counts: Counter[int] = Counter()
        last_worn_at: dict[int, str] = {}
        last_note_at: dict[int, str] = {}
        avg_longevity: dict[int, float] = {}

        for perf_id, items in by_perfume.items():
            # Sortuj chronologicznie wg sparsowanego datetime (odporne na mieszane formaty Z / offset / spacja)
            items.sort(key=lambda item: (item[0], item[1]))
            durations_h: list[float] = []
            cur_start_dt: datetime | None = None
            cur_max_span_sec: float = 0.0

            def _flush_span(span_sec: float, target: list[float] = durations_h) -> None:
                if span_sec >= 900.0:  # min. 15 minut, żeby nie zliczać pojedynczego kliknięcia bez obserwacji
                    target.append(span_sec / 3600.0)

            for dt, _nid, etype, ts_raw in items:
                if etype == "start":
                    if cur_start_dt is not None:
                        _flush_span(cur_max_span_sec)
                    cur_start_dt = dt
                    cur_max_span_sec = 0.0
                    wear_counts[perf_id] += 1
                    last_worn_at[perf_id] = ts_raw
                elif cur_start_dt is not None:
                    diff = (dt - cur_start_dt).total_seconds()
                    if 0.0 <= diff <= 24.0 * 3600.0:
                        if diff > cur_max_span_sec:
                            cur_max_span_sec = diff
                        if etype == "fade":
                            _flush_span(cur_max_span_sec)
                            cur_start_dt = None
                            cur_max_span_sec = 0.0
                    elif diff > 24.0 * 3600.0:
                        _flush_span(cur_max_span_sec)
                        cur_start_dt = None
                        cur_max_span_sec = 0.0
                last_note_at[perf_id] = ts_raw

            if cur_start_dt is not None:
                _flush_span(cur_max_span_sec)
            if durations_h:
                avg_longevity[perf_id] = round(sum(durations_h) / len(durations_h), 1)

        return WearAnalyticsSummary(
            wear_counts=dict(wear_counts),
            last_worn_at=last_worn_at,
            last_note_at=last_note_at,
            avg_longevity_hours=avg_longevity,
            total_notes=len(rows),
            total_wears=sum(wear_counts.values()),
        )
