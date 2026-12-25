"""Mixin SQLite obsługujący zapisanych obdarowywanych (gift_recipients) dla Asystenta Prezentowego."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.db_schema import utc_now_iso


@dataclass
class GiftRecipient:
    id: int | None = None
    profile_id: int = 1
    name: str = ""
    liked_keywords: str = ""
    avoided_keywords: str = ""
    gender_pref: str = ""
    budget_pln: float | None = None
    history_notes: str = ""
    created_at: str = ""


class GiftsDatabaseMixin:
    """Metody CRUD dla tabeli gift_recipients."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    @staticmethod
    def _row_to_gift(row: sqlite3.Row) -> GiftRecipient:
        return GiftRecipient(
            id=int(row["id"]),
            profile_id=int(row["profile_id"]),
            name=str(row["name"] or ""),
            liked_keywords=str(row["liked_keywords"] or ""),
            avoided_keywords=str(row["avoided_keywords"] or ""),
            gender_pref=str(row["gender_pref"] or ""),
            budget_pln=float(row["budget_pln"]) if row["budget_pln"] is not None else None,
            history_notes=str(row["history_notes"] or ""),
            created_at=str(row["created_at"] or ""),
        )

    @staticmethod
    def _clean_budget(raw: float | None) -> float | None:
        if raw is None:
            return None
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError("Budżet prezentowy musi być skończoną liczbą.")
        return round(val, 2) if val > 0 else None

    def add_gift_recipient(self, rec: GiftRecipient, *, profile_id: int | None = None) -> GiftRecipient:
        pid = self._resolve_profile_id(profile_id)
        now = utc_now_iso()
        bud = self._clean_budget(rec.budget_pln)
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO gift_recipients (profile_id, name, liked_keywords, avoided_keywords, gender_pref, budget_pln, history_notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    (rec.name or "Osoba").strip()[:80],
                    (rec.liked_keywords or "").strip()[:240],
                    (rec.avoided_keywords or "").strip()[:240],
                    (rec.gender_pref or "").strip()[:24],
                    bud,
                    (rec.history_notes or "").strip()[:300],
                    now,
                ),
            )
            gid = int(cur.lastrowid)
        row = self._conn.execute("SELECT * FROM gift_recipients WHERE id = ?", (gid,)).fetchone()
        return self._row_to_gift(row)

    def update_gift_recipient(
        self,
        recipient_id: int,
        rec: GiftRecipient,
        *,
        profile_id: int | None = None,
    ) -> GiftRecipient | None:
        pid = self._resolve_profile_id(profile_id)
        bud = self._clean_budget(rec.budget_pln)
        with self._conn:
            cur = self._conn.execute(
                """
                UPDATE gift_recipients
                SET name = ?, liked_keywords = ?, avoided_keywords = ?, gender_pref = ?, budget_pln = ?, history_notes = ?
                WHERE id = ? AND profile_id = ?
                """,
                (
                    (rec.name or "Osoba").strip()[:80],
                    (rec.liked_keywords or "").strip()[:240],
                    (rec.avoided_keywords or "").strip()[:240],
                    (rec.gender_pref or "").strip()[:24],
                    bud,
                    (rec.history_notes or "").strip()[:300],
                    int(recipient_id),
                    pid,
                ),
            )
            if cur.rowcount <= 0:
                return None
        row = self._conn.execute("SELECT * FROM gift_recipients WHERE id = ?", (int(recipient_id),)).fetchone()
        return self._row_to_gift(row) if row is not None else None

    def list_gift_recipients(self, *, profile_id: int | None = None) -> list[GiftRecipient]:
        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute("SELECT * FROM gift_recipients WHERE profile_id = ? ORDER BY id DESC", (pid,)).fetchall()
        return [self._row_to_gift(r) for r in rows]

    def delete_gift_recipient(self, recipient_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute("DELETE FROM gift_recipients WHERE id = ? AND profile_id = ?", (int(recipient_id), pid))
            return cur.rowcount > 0
