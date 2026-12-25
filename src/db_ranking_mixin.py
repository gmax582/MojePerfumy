"""Mixin SQLite obsługujący sesje testowe Areny Rankingu (ranking_sessions / ranking_session_items)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from src.db_schema import iter_chunks, utc_now_iso
from src.models import VALID_TIERS
from src.ranking_engine import VALID_SESSION_STATUSES, RankingSession, RankingSessionItem


class RankingDatabaseMixin:
    """Metody CRUD sesji Areny Testów, wykluczeń oraz zbiorczego zapisu tierów."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

        def get_setting(self, key: str, default: str = "") -> str: ...

        def set_setting(self, key: str, value: str) -> None: ...

    def _validate_and_insert_session_items_in_tx(
        self,
        pid: int,
        session_id: int,
        items: Sequence[RankingSessionItem],
        *,
        validated_pids: set[int] | None = None,
    ) -> list[RankingSessionItem]:
        """Waliduje unikalność i przynależność perfum do profilu oraz zapisuje elementy sesji w bieżącej transakcji."""
        raw_pids = [int(it.perfume_id) for it in items]
        unique_pids = sorted(set(raw_pids))
        if len(unique_pids) != len(raw_pids):
            raise ValueError("Sesja testowa nie może zawierać zduplikowanego perfuma.")
        if len(unique_pids) < 2:
            raise ValueError("Sesja testowa musi zawierać co najmniej 2 różne perfumy.")

        if validated_pids is not None:
            if not all(up in validated_pids for up in unique_pids):
                raise ValueError(f"Jeden lub więcej perfum z sesji nie należy do profilu {pid}.")
        else:
            valid_cnt = 0
            for chunk in iter_chunks(unique_pids):
                ph = ",".join("?" for _ in chunk)
                valid_cnt += int(
                    self._conn.execute(
                        f"SELECT COUNT(*) FROM perfumes WHERE profile_id = ? AND id IN ({ph})",
                        (pid, *chunk),
                    ).fetchone()[0]
                )
            if valid_cnt != len(unique_pids):
                raise ValueError(f"Jeden lub więcej perfum z sesji nie należy do profilu {pid}.")

        cleaned_items = [
            RankingSessionItem(
                perfume_id=int(it.perfume_id),
                slot_index=int(it.slot_index),
                spot_label=(it.spot_label or "").strip()[:80],
                rank_place=int(it.rank_place) if (it.rank_place is not None and int(it.rank_place) >= 1) else None,
                note=(it.note or "").strip(),
            )
            for it in items
        ]
        self._conn.executemany(
            "INSERT INTO ranking_session_items "
            "(session_id, perfume_id, slot_index, spot_label, rank_place, note) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (session_id, it.perfume_id, it.slot_index, it.spot_label, it.rank_place, it.note)
                for it in cleaned_items
            ],
        )
        return cleaned_items

    def create_ranking_session(
        self,
        session: RankingSession,
        *,
        profile_id: int | None = None,
    ) -> RankingSession:
        """Zapisuje nową sesję testową (test w toku lub zakończony) w bazie SQLite."""
        pid = self._resolve_profile_id(profile_id)
        status = session.status if session.status in VALID_SESSION_STATUSES else "active"
        if not (2 <= len(session.items) <= 4):
            raise ValueError("Sesja testowa musi zawierać od 2 do 4 perfum.")
        if status == "completed" and not any(it.rank_place is not None and int(it.rank_place) >= 1 for it in session.items):
            raise ValueError("Zakończona sesja testowa musi mieć przyznane co najmniej jedno miejsce.")
        now = utc_now_iso()
        created_at = session.created_at or now
        completed_at = (session.completed_at or now) if status == "completed" else ""
        group_size = max(2, min(4, int(session.group_size or len(session.items))))
        mode = (session.mode or "optimal").strip()[:40]
        filter_label = (session.filter_label or "").strip()[:160]
        notes = (session.notes or "").strip()

        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO ranking_sessions "
                "(profile_id, status, group_size, mode, filter_label, notes, created_at, completed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (pid, status, group_size, mode, filter_label, notes, created_at, completed_at),
            )
            new_id = int(cur.lastrowid or 0)
            cleaned_items = self._validate_and_insert_session_items_in_tx(pid, new_id, session.items)

        return RankingSession(
            id=new_id,
            profile_id=pid,
            status=status,
            group_size=group_size,
            mode=mode,
            filter_label=filter_label,
            notes=notes,
            items=cleaned_items,
            created_at=created_at,
            completed_at=completed_at,
        )

    def update_ranking_session(
        self,
        session: RankingSession,
        *,
        profile_id: int | None = None,
    ) -> RankingSession:
        """Aktualizuje istniejącą sesję testową (np. wpisuje wynik testu w toku lub poprawia historię)."""
        if session.id is None:
            raise ValueError("RankingSession.id jest wymagane do aktualizacji.")
        pid = self._resolve_profile_id(profile_id)
        sid = int(session.id)
        status = session.status if session.status in VALID_SESSION_STATUSES else "active"
        if not (2 <= len(session.items) <= 4):
            raise ValueError("Sesja testowa musi zawierać od 2 do 4 perfum.")
        if status == "completed" and not any(it.rank_place is not None and int(it.rank_place) >= 1 for it in session.items):
            raise ValueError("Zakończona sesja testowa musi mieć przyznane co najmniej jedno miejsce.")
        now = utc_now_iso()
        completed_at = (session.completed_at or now) if status == "completed" else ""
        group_size = max(2, min(4, int(session.group_size or len(session.items))))
        mode = (session.mode or "optimal").strip()[:40]
        filter_label = (session.filter_label or "").strip()[:160]
        notes = (session.notes or "").strip()

        with self._conn:
            row = self._conn.execute(
                "SELECT id, created_at FROM ranking_sessions WHERE id = ? AND profile_id = ?",
                (sid, pid),
            ).fetchone()
            if row is None:
                raise ValueError(f"Sesja testowa o ID {sid} nie istnieje w tym profilu.")
            created_at = str(row["created_at"] or session.created_at or now)
            self._conn.execute(
                "UPDATE ranking_sessions "
                "SET status = ?, group_size = ?, mode = ?, filter_label = ?, notes = ?, completed_at = ? "
                "WHERE id = ? AND profile_id = ?",
                (status, group_size, mode, filter_label, notes, completed_at, sid, pid),
            )
            self._conn.execute("DELETE FROM ranking_session_items WHERE session_id = ?", (sid,))
            cleaned_items = self._validate_and_insert_session_items_in_tx(pid, sid, session.items)

        return RankingSession(
            id=sid,
            profile_id=pid,
            status=status,
            group_size=group_size,
            mode=mode,
            filter_label=filter_label,
            notes=notes,
            items=cleaned_items,
            created_at=created_at,
            completed_at=completed_at,
        )

    def list_ranking_sessions(
        self,
        *,
        status: str | None = None,
        profile_id: int | None = None,
    ) -> list[RankingSession]:
        """Zwraca wszystkie sesje testowe wskazanego/aktywnego profilu (od najnowszych)."""
        pid = self._resolve_profile_id(profile_id)
        if status is not None:
            rows = self._conn.execute(
                "SELECT * FROM ranking_sessions WHERE profile_id = ? AND status = ? "
                "ORDER BY COALESCE(NULLIF(completed_at, ''), created_at) DESC, id DESC",
                (pid, status),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM ranking_sessions WHERE profile_id = ? "
                "ORDER BY COALESCE(NULLIF(completed_at, ''), created_at) DESC, id DESC",
                (pid,),
            ).fetchall()
        if not rows:
            return []

        sids = [int(r["id"]) for r in rows]
        items_by_sid: dict[int, list[RankingSessionItem]] = {sid: [] for sid in sids}
        for chunk in iter_chunks(sids):
            placeholders = ",".join("?" for _ in chunk)
            irows = self._conn.execute(
                f"SELECT * FROM ranking_session_items WHERE session_id IN ({placeholders}) "
                "ORDER BY session_id ASC, slot_index ASC, id ASC",
                chunk,
            ).fetchall()
            for ir in irows:
                items_by_sid[int(ir["session_id"])].append(
                    RankingSessionItem(
                        perfume_id=int(ir["perfume_id"]),
                        slot_index=int(ir["slot_index"]),
                        spot_label=str(ir["spot_label"] or ""),
                        rank_place=int(ir["rank_place"]) if ir["rank_place"] is not None else None,
                        note=str(ir["note"] or ""),
                    )
                )

        sessions = [
            RankingSession(
                id=int(r["id"]),
                profile_id=int(r["profile_id"]),
                status=str(r["status"]),
                group_size=int(r["group_size"]),
                mode=str(r["mode"] or "optimal"),
                filter_label=str(r["filter_label"] or ""),
                notes=str(r["notes"] or ""),
                items=items_by_sid.get(int(r["id"]), []),
                created_at=str(r["created_at"] or ""),
                completed_at=str(r["completed_at"] or ""),
            )
            for r in rows
        ]
        from src.ranking_engine import _session_sort_key  # noqa: PLC0415

        sessions.sort(key=_session_sort_key, reverse=True)
        return sessions

    def delete_ranking_session(self, session_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM ranking_sessions WHERE id = ? AND profile_id = ?",
                (int(session_id), pid),
            )
        return cur.rowcount > 0

    def clear_ranking_sessions(self, *, profile_id: int | None = None) -> int:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute("DELETE FROM ranking_sessions WHERE profile_id = ?", (pid,))
        return cur.rowcount

    def get_ranking_excluded_ids(self, *, profile_id: int | None = None) -> set[int]:
        pid = self._resolve_profile_id(profile_id)
        raw = self.get_setting(f"ranking_excluded_ids_{pid}", "")
        if not raw:
            return set()
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                return {int(x) for x in arr if isinstance(x, (int, str)) and str(x).isascii() and str(x).isdigit()}
        except (json.JSONDecodeError, ValueError, TypeError):
            pass
        return set()

    def set_ranking_excluded_ids(self, excluded_ids: Iterable[int], *, profile_id: int | None = None) -> None:
        pid = self._resolve_profile_id(profile_id)
        cleaned = sorted({int(x) for x in excluded_ids})
        self.set_setting(f"ranking_excluded_ids_{pid}", json.dumps(cleaned))

    def bulk_set_tiers(self, tiers_by_id: dict[int, str], *, profile_id: int | None = None) -> int:
        """Zbiorczo ustawia tiery (S..D) dla wskazanych perfum w jednej transakcji SQLite."""
        if not tiers_by_id:
            return 0
        pid = self._resolve_profile_id(profile_id)
        now = utc_now_iso()
        params: list[tuple[str, str, int, int]] = []
        for perf_id, tier_val in tiers_by_id.items():
            clean_tier = tier_val.strip().upper()
            if clean_tier in ("", *VALID_TIERS):
                params.append((clean_tier, now, int(perf_id), pid))
        if not params:
            return 0
        with self._conn:
            cur = self._conn.executemany(
                "UPDATE perfumes SET tier = ?, updated_at = ? WHERE id = ? AND profile_id = ? AND tier != ?",
                [(t, now, pid_i, prof_i, t) for t, now, pid_i, prof_i in params],
            )
        return cur.rowcount
