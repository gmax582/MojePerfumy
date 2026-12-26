"""Mixin SQLite obsługujący oferty rozlewek (decant_offers) i rezerwacje kupujących (decant_reservations)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.db_schema import utc_now_iso

VALID_RESERVATION_STATUSES: tuple[str, ...] = ("reserved", "paid", "shipped", "cancelled")


@dataclass
class DecantOffer:
    """Pozycja w osobistym straganie / rozlewce użytkownika."""

    id: int | None = None
    profile_id: int = 1
    perfume_id: int = 0
    price_per_ml: float = 0.0
    keep_ml: float = 0.0
    active: bool = True
    note: str = ""


@dataclass
class DecantReservation:
    """Pojedyncza rezerwacja dekantu złożona przez kupującego."""

    id: int | None = None
    profile_id: int = 1
    offer_id: int = 0
    buyer_name: str = ""
    volume_ml: float = 0.0
    glass_cost_pln: float = 0.0
    total_pln: float = 0.0
    status: str = "reserved"
    note: str = ""
    created_at: str = ""


class DecantStudioDatabaseMixin:
    """Metody CRUD dla tabel decant_offers i decant_reservations."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    @staticmethod
    def _row_to_offer(row: sqlite3.Row) -> DecantOffer:
        return DecantOffer(
            id=int(row["id"]),
            profile_id=int(row["profile_id"]),
            perfume_id=int(row["perfume_id"]),
            price_per_ml=float(row["price_per_ml"] or 0.0),
            keep_ml=float(row["keep_ml"] or 0.0),
            active=bool(row["active"]),
            note=str(row["note"] or ""),
        )

    @staticmethod
    def _row_to_reservation(row: sqlite3.Row) -> DecantReservation:
        return DecantReservation(
            id=int(row["id"]),
            profile_id=int(row["profile_id"]),
            offer_id=int(row["offer_id"]),
            buyer_name=str(row["buyer_name"] or ""),
            volume_ml=float(row["volume_ml"] or 0.0),
            glass_cost_pln=float(row["glass_cost_pln"] or 0.0),
            total_pln=float(row["total_pln"] or 0.0),
            status=str(row["status"] or "reserved"),
            note=str(row["note"] or ""),
            created_at=str(row["created_at"] or ""),
        )

    def upsert_decant_offer(
        self,
        perfume_id: int,
        *,
        price_per_ml: float,
        keep_ml: float = 0.0,
        active: bool = True,
        note: str = "",
        profile_id: int | None = None,
    ) -> DecantOffer:
        pid = self._resolve_profile_id(profile_id)
        ppm = max(0.0, round(float(price_per_ml), 2))
        keep = max(0.0, round(float(keep_ml), 2))
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO decant_offers (profile_id, perfume_id, price_per_ml, keep_ml, active, note)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id, perfume_id) DO UPDATE SET
                    price_per_ml = excluded.price_per_ml,
                    keep_ml = excluded.keep_ml,
                    active = excluded.active,
                    note = excluded.note
                """,
                (pid, int(perfume_id), ppm, keep, 1 if active else 0, (note or "").strip()[:200]),
            )
        row = self._conn.execute(
            "SELECT * FROM decant_offers WHERE profile_id = ? AND perfume_id = ?",
            (pid, int(perfume_id)),
        ).fetchone()
        return self._row_to_offer(row)

    def list_decant_offers(self, *, active_only: bool = False, profile_id: int | None = None) -> list[DecantOffer]:
        pid = self._resolve_profile_id(profile_id)
        sql = "SELECT * FROM decant_offers WHERE profile_id = ?"
        if active_only:
            sql += " AND active = 1"
        sql += " ORDER BY id ASC"
        return [self._row_to_offer(r) for r in self._conn.execute(sql, (pid,)).fetchall()]

    def delete_decant_offer(self, offer_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM decant_offers WHERE id = ? AND profile_id = ?",
                (int(offer_id), pid),
            )
            return cur.rowcount > 0

    def add_decant_reservation(
        self,
        offer_id: int,
        buyer_name: str,
        volume_ml: float,
        *,
        glass_cost_pln: float = 0.0,
        total_pln: float | None = None,
        status: str = "reserved",
        note: str = "",
        created_at: str | None = None,
        profile_id: int | None = None,
    ) -> DecantReservation:
        pid = self._resolve_profile_id(profile_id)
        clean_status = status if status in VALID_RESERVATION_STATUSES else "reserved"
        vol = max(0.5, round(float(volume_ml), 2))
        glass = max(0.0, round(float(glass_cost_pln), 2))
        offer_row = self._conn.execute(
            "SELECT price_per_ml FROM decant_offers WHERE id = ? AND profile_id = ?",
            (int(offer_id), pid),
        ).fetchone()
        if offer_row is None:
            raise ValueError(f"Oferta rozlewki o ID {offer_id} nie istnieje w tym profilu.")
        calc_total = round(float(offer_row["price_per_ml"]) * vol + glass, 2) if total_pln is None else round(max(0.0, float(total_pln)), 2)
        now = (created_at or "").strip() or utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO decant_reservations (
                    profile_id, offer_id, buyer_name, volume_ml, glass_cost_pln, total_pln, status, note, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, int(offer_id), (buyer_name or "").strip()[:80], vol, glass, calc_total, clean_status, (note or "").strip()[:200], now),
            )
            new_id = int(cur.lastrowid)
        row = self._conn.execute("SELECT * FROM decant_reservations WHERE id = ?", (new_id,)).fetchone()
        return self._row_to_reservation(row)

    def list_decant_reservations(
        self,
        *,
        offer_id: int | None = None,
        profile_id: int | None = None,
    ) -> list[DecantReservation]:
        pid = self._resolve_profile_id(profile_id)
        if offer_id is not None:
            rows = self._conn.execute(
                "SELECT * FROM decant_reservations WHERE profile_id = ? AND offer_id = ? ORDER BY id DESC",
                (pid, int(offer_id)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM decant_reservations WHERE profile_id = ? ORDER BY id DESC",
                (pid,),
            ).fetchall()
        return [self._row_to_reservation(r) for r in rows]

    def update_decant_reservation(
        self,
        reservation_id: int,
        *,
        offer_id: int | None = None,
        buyer_name: str,
        volume_ml: float,
        glass_cost_pln: float = 0.0,
        total_pln: float | None = None,
        status: str | None = None,
        note: str | None = None,
        profile_id: int | None = None,
    ) -> DecantReservation | None:
        pid = self._resolve_profile_id(profile_id)
        existing = self._conn.execute(
            "SELECT * FROM decant_reservations WHERE id = ? AND profile_id = ?",
            (int(reservation_id), pid),
        ).fetchone()
        if existing is None:
            return None
        target_offer_id = int(existing["offer_id"]) if offer_id is None else int(offer_id)
        vol = max(0.5, round(float(volume_ml), 2))
        glass = max(0.0, round(float(glass_cost_pln), 2))
        offer_row = self._conn.execute(
            "SELECT price_per_ml FROM decant_offers WHERE id = ? AND profile_id = ?",
            (target_offer_id, pid),
        ).fetchone()
        if offer_row is None:
            raise ValueError(f"Oferta rozlewki o ID {target_offer_id} nie istnieje w tym profilu.")
        ppm = float(offer_row["price_per_ml"])
        calc_total = round(ppm * vol + glass, 2) if total_pln is None else round(max(0.0, float(total_pln)), 2)
        clean_status = status if (status and status in VALID_RESERVATION_STATUSES) else str(existing["status"])
        clean_note = str(existing["note"] or "") if note is None else note.strip()[:200]
        with self._conn:
            self._conn.execute(
                """
                UPDATE decant_reservations
                SET offer_id = ?, buyer_name = ?, volume_ml = ?, glass_cost_pln = ?, total_pln = ?, status = ?, note = ?
                WHERE id = ? AND profile_id = ?
                """,
                (target_offer_id, (buyer_name or "").strip()[:80], vol, glass, calc_total, clean_status, clean_note, int(reservation_id), pid),
            )
        row = self._conn.execute(
            "SELECT * FROM decant_reservations WHERE id = ? AND profile_id = ?",
            (int(reservation_id), pid),
        ).fetchone()
        return self._row_to_reservation(row) if row is not None else None

    def update_decant_reservation_status(
        self,
        reservation_id: int,
        status: str,
        *,
        profile_id: int | None = None,
    ) -> DecantReservation | None:
        pid = self._resolve_profile_id(profile_id)
        clean_status = status if status in VALID_RESERVATION_STATUSES else "reserved"
        with self._conn:
            self._conn.execute(
                "UPDATE decant_reservations SET status = ? WHERE id = ? AND profile_id = ?",
                (clean_status, int(reservation_id), pid),
            )
        row = self._conn.execute(
            "SELECT * FROM decant_reservations WHERE id = ? AND profile_id = ?",
            (int(reservation_id), pid),
        ).fetchone()
        return self._row_to_reservation(row) if row is not None else None

    def delete_decant_reservation(self, reservation_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM decant_reservations WHERE id = ? AND profile_id = ?",
                (int(reservation_id), pid),
            )
            return cur.rowcount > 0
