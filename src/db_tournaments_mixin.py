"""Mixin SQLite obsługujący zapisane Turnieje Pucharowe (tournaments / tournament_matches)."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.db_schema import iter_chunks, utc_now_iso

VALID_TOURNAMENT_SIZES: tuple[int, ...] = (2, 4, 8, 16, 32)
VALID_TOURNAMENT_SEEDINGS: tuple[str, ...] = ("bt", "rating", "tier", "random")


@dataclass
class TournamentMatch:
    """Pojedynczy mecz w drzewku pucharowym."""

    round_index: int
    match_index: int
    perfume_a_id: int | None = None
    perfume_b_id: int | None = None
    winner_id: int | None = None


@dataclass
class TournamentRecord:
    """Zapisany turniej pucharowy 4/8/16/32."""

    id: int | None = None
    profile_id: int = 1
    name: str = ""
    size: int = 8
    seeding: str = "bt"
    champion_id: int | None = None
    feed_arena: bool = False
    created_at: str = ""
    matches: list[TournamentMatch] = field(default_factory=list)


class TournamentsDatabaseMixin:
    """Operacje CRUD dla tabel tournaments i tournament_matches."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    def _validate_tournament_perfumes_in_tx(
        self,
        pid: int,
        matches: Sequence[TournamentMatch],
        *,
        champion_id: int | None = None,
    ) -> None:
        ref_ids: set[int] = set()
        for m in matches:
            if m.winner_id is not None and m.winner_id not in (m.perfume_a_id, m.perfume_b_id):
                raise ValueError(f"Zwycięzca meczu ({m.winner_id}) musi być jednym z uczestników.")
            for val in (m.perfume_a_id, m.perfume_b_id, m.winner_id):
                if val is not None:
                    ref_ids.add(int(val))
        if champion_id is not None:
            ref_ids.add(int(champion_id))
        if not ref_ids:
            return
        valid_ids: set[int] = set()
        for chunk in iter_chunks(sorted(ref_ids)):
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT id FROM perfumes WHERE profile_id = ? AND id IN ({placeholders})",
                (pid, *chunk),
            ).fetchall()
            valid_ids.update(int(r["id"]) for r in rows)
        missing = sorted(ref_ids - valid_ids)
        if missing:
            raise ValueError(f"Perfum o ID {missing[0]} nie należy do profilu {pid}.")

    def create_tournament(
        self,
        name: str,
        size: int,
        seeding: str,
        matches: Sequence[TournamentMatch],
        *,
        feed_arena: bool = False,
        profile_id: int | None = None,
    ) -> TournamentRecord:
        pid = self._resolve_profile_id(profile_id)
        t_size = int(size)
        if t_size not in VALID_TOURNAMENT_SIZES:
            raise ValueError(f"Nieprawidłowy rozmiar turnieju: {size!r}")
        clean_seeding = (seeding or "bt").strip()[:24]
        if clean_seeding not in VALID_TOURNAMENT_SEEDINGS:
            raise ValueError(f"Nieprawidłowe rozstawienie turnieju: {seeding!r}")
        now = utc_now_iso()
        clean_name = (name or "Turniej").strip()[:80]
        with self._conn:
            self._validate_tournament_perfumes_in_tx(pid, matches)
            cur = self._conn.execute(
                "INSERT INTO tournaments (profile_id, name, size, seeding, champion_id, feed_arena, created_at) "
                "VALUES (?, ?, ?, ?, NULL, ?, ?)",
                (pid, clean_name, t_size, clean_seeding, 1 if feed_arena else 0, now),
            )
            tid = int(cur.lastrowid)
            self._conn.executemany(
                "INSERT INTO tournament_matches (tournament_id, round_index, match_index, perfume_a_id, perfume_b_id, winner_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(tid, m.round_index, m.match_index, m.perfume_a_id, m.perfume_b_id, m.winner_id) for m in matches],
            )
        return self.get_tournament(tid, profile_id=pid)  # type: ignore[return-value]

    def _hydrate_tournament(self, row: sqlite3.Row) -> TournamentRecord:
        tid = int(row["id"])
        m_rows = self._conn.execute(
            "SELECT round_index, match_index, perfume_a_id, perfume_b_id, winner_id "
            "FROM tournament_matches WHERE tournament_id = ? ORDER BY round_index ASC, match_index ASC",
            (tid,),
        ).fetchall()
        return TournamentRecord(
            id=tid,
            profile_id=int(row["profile_id"]),
            name=str(row["name"] or ""),
            size=int(row["size"] or 8),
            seeding=str(row["seeding"] or "bt"),
            champion_id=int(row["champion_id"]) if row["champion_id"] is not None else None,
            feed_arena=bool(row["feed_arena"]),
            created_at=str(row["created_at"] or ""),
            matches=[
                TournamentMatch(
                    round_index=int(r["round_index"]),
                    match_index=int(r["match_index"]),
                    perfume_a_id=int(r["perfume_a_id"]) if r["perfume_a_id"] is not None else None,
                    perfume_b_id=int(r["perfume_b_id"]) if r["perfume_b_id"] is not None else None,
                    winner_id=int(r["winner_id"]) if r["winner_id"] is not None else None,
                )
                for r in m_rows
            ],
        )

    def get_tournament(self, tournament_id: int, *, profile_id: int | None = None) -> TournamentRecord | None:
        pid = self._resolve_profile_id(profile_id)
        row = self._conn.execute(
            "SELECT * FROM tournaments WHERE id = ? AND profile_id = ?",
            (int(tournament_id), pid),
        ).fetchone()
        return self._hydrate_tournament(row) if row is not None else None

    def list_tournaments(self, *, profile_id: int | None = None) -> list[TournamentRecord]:
        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute(
            "SELECT * FROM tournaments WHERE profile_id = ? ORDER BY id DESC",
            (pid,),
        ).fetchall()
        return [self._hydrate_tournament(r) for r in rows]

    def save_tournament_state(
        self,
        tournament_id: int,
        matches: Sequence[TournamentMatch],
        *,
        champion_id: int | None = None,
        profile_id: int | None = None,
    ) -> None:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            owner = self._conn.execute(
                "SELECT 1 FROM tournaments WHERE id = ? AND profile_id = ?",
                (int(tournament_id), pid),
            ).fetchone()
            if owner is None:
                raise ValueError(f"Turniej o ID {tournament_id} nie należy do profilu {pid}.")
            self._validate_tournament_perfumes_in_tx(pid, matches, champion_id=champion_id)
            self._conn.execute(
                "UPDATE tournaments SET champion_id = ? WHERE id = ? AND profile_id = ?",
                (champion_id, int(tournament_id), pid),
            )
            self._conn.execute("DELETE FROM tournament_matches WHERE tournament_id = ?", (int(tournament_id),))
            self._conn.executemany(
                "INSERT INTO tournament_matches (tournament_id, round_index, match_index, perfume_a_id, perfume_b_id, winner_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(int(tournament_id), m.round_index, m.match_index, m.perfume_a_id, m.perfume_b_id, m.winner_id) for m in matches],
            )

    def rename_tournament(self, tournament_id: int, new_name: str, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        clean_name = (new_name or "").strip()[:80]
        if not clean_name:
            return False
        with self._conn:
            cur = self._conn.execute(
                "UPDATE tournaments SET name = ? WHERE id = ? AND profile_id = ?",
                (clean_name, int(tournament_id), pid),
            )
            return cur.rowcount > 0

    def delete_tournament(self, tournament_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM tournaments WHERE id = ? AND profile_id = ?",
                (int(tournament_id), pid),
            )
            return cur.rowcount > 0
