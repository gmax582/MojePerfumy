"""Mixin SQLite obsługujący zapisane kapsuły zapachowe, Tace Miesiąca i zestawy wyjazdowe."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.db_schema import iter_chunks, utc_now_iso

VALID_CAPSULE_KINDS: tuple[str, ...] = ("monthly_tray", "travel")


@dataclass
class CapsuleItem:
    """Pojedyncza pozycja w zapisanej kapsule / na tacy."""

    perfume_id: int
    role_label: str = ""


@dataclass
class FragranceCapsule:
    """Zapisana Taca Miesiąca lub zestaw wyjazdowy."""

    id: int | None = None
    profile_id: int = 1
    name: str = ""
    kind: str = "monthly_tray"
    season: str = ""
    days: int = 30
    max_total_ml: float | None = None
    created_at: str = ""
    items: list[CapsuleItem] = field(default_factory=list)


class CapsulesDatabaseMixin:
    """Metody CRUD dla tabel capsules i capsule_items."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    def _validate_capsule_items_in_tx(self, pid: int, items: Sequence[CapsuleItem]) -> list[tuple[int, str]]:
        seen: set[int] = set()
        deduped: list[tuple[int, str]] = []
        for it in items:
            perf_id = int(it.perfume_id)
            if perf_id in seen:
                continue
            seen.add(perf_id)
            deduped.append((perf_id, (it.role_label or "").strip()[:60]))
        if not deduped:
            return []
        valid_ids: set[int] = set()
        all_ids = [perf_id for perf_id, _ in deduped]
        for chunk in iter_chunks(all_ids):
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT id FROM perfumes WHERE profile_id = ? AND id IN ({placeholders})",
                (pid, *chunk),
            ).fetchall()
            valid_ids.update(int(r["id"]) for r in rows)
        missing = [perf_id for perf_id in all_ids if perf_id not in valid_ids]
        if missing:
            raise ValueError(f"Perfum o ID {missing[0]} nie należy do profilu {pid}.")
        return deduped

    @staticmethod
    def _clean_max_total_ml(raw: float | None) -> float | None:
        if raw is None:
            return None
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError("Limit pojemności kapsuły musi być skończoną liczbą.")
        return round(val, 1) if val > 0 else None

    def create_capsule(
        self,
        capsule: FragranceCapsule,
        *,
        profile_id: int | None = None,
    ) -> FragranceCapsule:
        pid = self._resolve_profile_id(profile_id)
        kind = capsule.kind if capsule.kind in VALID_CAPSULE_KINDS else "monthly_tray"
        name = (capsule.name or "Nowa kapsuła").strip()[:80]
        now = utc_now_iso()
        max_ml = self._clean_max_total_ml(capsule.max_total_ml)
        with self._conn:
            validated = self._validate_capsule_items_in_tx(pid, capsule.items)
            cur = self._conn.execute(
                """
                INSERT INTO capsules (profile_id, name, kind, season, days, max_total_ml, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, name, kind, (capsule.season or "").strip()[:24], max(1, int(capsule.days or 1)), max_ml, now),
            )
            cid = int(cur.lastrowid)
            if validated:
                self._conn.executemany(
                    "INSERT OR IGNORE INTO capsule_items (capsule_id, perfume_id, role_label) VALUES (?, ?, ?)",
                    [(cid, perf_id, role) for perf_id, role in validated],
                )
        return self.get_capsule(cid, profile_id=pid)  # type: ignore[return-value]

    def _hydrate_capsule(self, row: sqlite3.Row) -> FragranceCapsule:
        cid = int(row["id"])
        item_rows = self._conn.execute(
            "SELECT perfume_id, role_label FROM capsule_items WHERE capsule_id = ? ORDER BY id ASC",
            (cid,),
        ).fetchall()
        return FragranceCapsule(
            id=cid,
            profile_id=int(row["profile_id"]),
            name=str(row["name"] or ""),
            kind=str(row["kind"] or "monthly_tray"),
            season=str(row["season"] or ""),
            days=int(row["days"] or 30),
            max_total_ml=float(row["max_total_ml"]) if row["max_total_ml"] is not None else None,
            created_at=str(row["created_at"] or ""),
            items=[CapsuleItem(perfume_id=int(r["perfume_id"]), role_label=str(r["role_label"] or "")) for r in item_rows],
        )

    def get_capsule(self, capsule_id: int, *, profile_id: int | None = None) -> FragranceCapsule | None:
        pid = self._resolve_profile_id(profile_id)
        row = self._conn.execute(
            "SELECT * FROM capsules WHERE id = ? AND profile_id = ?",
            (int(capsule_id), pid),
        ).fetchone()
        return self._hydrate_capsule(row) if row is not None else None

    def list_capsules(self, *, profile_id: int | None = None) -> list[FragranceCapsule]:
        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute(
            "SELECT * FROM capsules WHERE profile_id = ? ORDER BY id DESC",
            (pid,),
        ).fetchall()
        return [self._hydrate_capsule(r) for r in rows]

    def replace_capsule_items(
        self,
        capsule_id: int,
        items: Sequence[CapsuleItem],
        *,
        profile_id: int | None = None,
    ) -> None:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            owner = self._conn.execute(
                "SELECT 1 FROM capsules WHERE id = ? AND profile_id = ?",
                (int(capsule_id), pid),
            ).fetchone()
            if owner is None:
                return
            validated = self._validate_capsule_items_in_tx(pid, items)
            self._conn.execute("DELETE FROM capsule_items WHERE capsule_id = ?", (int(capsule_id),))
            if validated:
                self._conn.executemany(
                    "INSERT OR IGNORE INTO capsule_items (capsule_id, perfume_id, role_label) VALUES (?, ?, ?)",
                    [(int(capsule_id), perf_id, role) for perf_id, role in validated],
                )

    def update_capsule(
        self,
        capsule_id: int,
        capsule: FragranceCapsule,
        *,
        profile_id: int | None = None,
    ) -> FragranceCapsule | None:
        """Aktualizuje metadane kapsuły (nazwa, typ, sezon, dni, limit ml) oraz podmienia listę jej pozycji."""
        pid = self._resolve_profile_id(profile_id)
        max_ml = self._clean_max_total_ml(capsule.max_total_ml)
        with self._conn:
            validated = self._validate_capsule_items_in_tx(pid, capsule.items)
            cur = self._conn.execute(
                """
                UPDATE capsules
                SET name = ?, kind = ?, season = ?, days = ?, max_total_ml = ?
                WHERE id = ? AND profile_id = ?
                """,
                (
                    (capsule.name or "Kapsuła").strip()[:80],
                    capsule.kind if capsule.kind in VALID_CAPSULE_KINDS else "monthly_tray",
                    (capsule.season or "").strip()[:24],
                    max(1, int(capsule.days or 1)),
                    max_ml,
                    int(capsule_id),
                    pid,
                ),
            )
            if cur.rowcount <= 0:
                return None
            self._conn.execute("DELETE FROM capsule_items WHERE capsule_id = ?", (int(capsule_id),))
            if validated:
                self._conn.executemany(
                    "INSERT OR IGNORE INTO capsule_items (capsule_id, perfume_id, role_label) VALUES (?, ?, ?)",
                    [(int(capsule_id), perf_id, role) for perf_id, role in validated],
                )
        return self.get_capsule(capsule_id, profile_id=pid)

    def delete_capsule(self, capsule_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM capsules WHERE id = ? AND profile_id = ?",
                (int(capsule_id), pid),
            )
            return cur.rowcount > 0
