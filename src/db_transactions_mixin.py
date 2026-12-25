"""Mixin SQLite obsługujący księgę transakcji (zakupy, sprzedaże, prezenty, wysyłki, paczki w drodze)."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.db_schema import utc_now_iso

VALID_TX_TYPES: tuple[str, ...] = ("buy", "sell", "gift_in", "gift_out", "shipping")
VALID_TX_STATUSES: tuple[str, ...] = ("ordered", "delivered", "completed")


@dataclass
class LedgerTransaction:
    """Pojedynczy wpis w księdze transakcji."""

    id: int | None = None
    profile_id: int = 1
    perfume_id: int | None = None
    shop_id: int | None = None
    perfume_name_snapshot: str = ""
    tx_type: str = "buy"
    status: str = "completed"
    amount_pln: float = 0.0
    volume_ml: float | None = None
    tx_date: str = ""
    batch_code: str = ""
    tracking_note: str = ""
    created_at: str = ""
    shop_name: str = ""


class TransactionsDatabaseMixin:
    """Metody CRUD dla tabeli transactions."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    @staticmethod
    def _row_to_tx(row: sqlite3.Row) -> LedgerTransaction:
        keys = set(row.keys())
        return LedgerTransaction(
            id=int(row["id"]),
            profile_id=int(row["profile_id"]),
            perfume_id=int(row["perfume_id"]) if row["perfume_id"] is not None else None,
            shop_id=int(row["shop_id"]) if row["shop_id"] is not None else None,
            perfume_name_snapshot=str(row["perfume_name_snapshot"] or ""),
            tx_type=str(row["tx_type"] or "buy"),
            status=str(row["status"] or "completed"),
            amount_pln=float(row["amount_pln"] or 0.0),
            volume_ml=float(row["volume_ml"]) if row["volume_ml"] is not None else None,
            tx_date=str(row["tx_date"] or ""),
            batch_code=str(row["batch_code"] or ""),
            tracking_note=str(row["tracking_note"] or ""),
            created_at=str(row["created_at"] or ""),
            shop_name=str(row["shop_name"] or "") if "shop_name" in keys else "",
        )

    def _validate_tx_fields(self, tx: LedgerTransaction, pid: int) -> tuple[str, str, float, float | None, str, int | None, int | None]:
        raw_type = (tx.tx_type or "").strip()
        if not raw_type:
            tx_type = "buy"
        elif raw_type in VALID_TX_TYPES:
            tx_type = raw_type
        else:
            raise ValueError(f"Nieprawidłowy typ transakcji: {tx.tx_type!r}")
        raw_status = (tx.status or "").strip()
        if not raw_status:
            status = "completed"
        elif raw_status in VALID_TX_STATUSES:
            status = raw_status
        else:
            raise ValueError(f"Nieprawidłowy status transakcji: {tx.status!r}")
        amount = float(tx.amount_pln)
        if not math.isfinite(amount) or amount < 0:
            raise ValueError("Kwota transakcji musi być nieujemną liczbą.")
        vol: float | None = None
        if tx.volume_ml is not None:
            raw_vol = float(tx.volume_ml)
            if not math.isfinite(raw_vol):
                raise ValueError("Pojemność transakcji musi być skończoną liczbą.")
            if raw_vol > 0:
                vol = round(raw_vol, 2)
        today_str = datetime.now(tz=UTC).astimezone().date().isoformat()
        raw_date = (tx.tx_date or today_str).strip()[:20]
        try:
            if len(raw_date) == 10:
                datetime.strptime(raw_date, "%Y-%m-%d").replace(tzinfo=UTC)
            else:
                datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"Nieprawidłowy format daty transakcji: {tx.tx_date!r}") from exc
        perf_id = int(tx.perfume_id) if tx.perfume_id is not None else None
        if perf_id is not None:
            owner_p = self._conn.execute(
                "SELECT 1 FROM perfumes WHERE id = ? AND profile_id = ?",
                (perf_id, pid),
            ).fetchone()
            if owner_p is None:
                raise ValueError(f"Perfum o ID {perf_id} nie należy do profilu {pid}.")
        shop_id = int(tx.shop_id) if tx.shop_id is not None else None
        if shop_id is not None:
            owner_s = self._conn.execute(
                "SELECT 1 FROM shops WHERE id = ? AND profile_id = ?",
                (shop_id, pid),
            ).fetchone()
            if owner_s is None:
                raise ValueError(f"Sklep o ID {shop_id} nie należy do profilu {pid}.")
        return tx_type, status, round(amount, 2), vol, raw_date, perf_id, shop_id

    def add_transaction(
        self,
        tx: LedgerTransaction,
        *,
        profile_id: int | None = None,
        preserve_created_at: bool = False,
    ) -> LedgerTransaction:
        pid = self._resolve_profile_id(profile_id)
        now = (tx.created_at or "").strip() if preserve_created_at else ""
        if not now:
            now = utc_now_iso()
        with self._conn:
            tx_type, status, amount, vol, tx_date, perf_id, shop_id = self._validate_tx_fields(tx, pid)
            cur = self._conn.execute(
                """
                INSERT INTO transactions (
                    profile_id, perfume_id, shop_id, perfume_name_snapshot, tx_type, status,
                    amount_pln, volume_ml, tx_date, batch_code, tracking_note, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    perf_id,
                    shop_id,
                    (tx.perfume_name_snapshot or "").strip()[:160],
                    tx_type,
                    status,
                    amount,
                    vol,
                    tx_date,
                    (tx.batch_code or "").strip()[:48],
                    (tx.tracking_note or "").strip()[:240],
                    now,
                ),
            )
            new_id = int(cur.lastrowid)
        row = self._conn.execute(
            "SELECT t.*, COALESCE(s.name, '') AS shop_name FROM transactions t "
            "LEFT JOIN shops s ON s.id = t.shop_id AND s.profile_id = t.profile_id WHERE t.id = ?",
            (new_id,),
        ).fetchone()
        return self._row_to_tx(row)

    def list_transactions(
        self,
        *,
        tx_type: str | None = None,
        status: str | None = None,
        perfume_id: int | None = None,
        profile_id: int | None = None,
    ) -> list[LedgerTransaction]:
        pid = self._resolve_profile_id(profile_id)
        where = ["t.profile_id = ?"]
        params: list[object] = [pid]
        if tx_type and tx_type in VALID_TX_TYPES:
            where.append("t.tx_type = ?")
            params.append(tx_type)
        if status and status in VALID_TX_STATUSES:
            where.append("t.status = ?")
            params.append(status)
        if perfume_id is not None:
            where.append("t.perfume_id = ?")
            params.append(int(perfume_id))
        sql = (
            "SELECT t.*, COALESCE(s.name, '') AS shop_name FROM transactions t "
            "LEFT JOIN shops s ON s.id = t.shop_id AND s.profile_id = t.profile_id "
            f"WHERE {' AND '.join(where)} ORDER BY t.tx_date DESC, t.id DESC"
        )
        return [self._row_to_tx(r) for r in self._conn.execute(sql, params).fetchall()]

    def get_transaction(self, tx_id: int, *, profile_id: int | None = None) -> LedgerTransaction | None:
        pid = self._resolve_profile_id(profile_id)
        row = self._conn.execute(
            "SELECT t.*, COALESCE(s.name, '') AS shop_name FROM transactions t "
            "LEFT JOIN shops s ON s.id = t.shop_id AND s.profile_id = t.profile_id "
            "WHERE t.id = ? AND t.profile_id = ?",
            (int(tx_id), pid),
        ).fetchone()
        return self._row_to_tx(row) if row is not None else None

    def update_transaction(
        self,
        tx_id: int,
        tx: LedgerTransaction,
        *,
        profile_id: int | None = None,
    ) -> LedgerTransaction | None:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            tx_type, status, amount, vol, tx_date, perf_id, shop_id = self._validate_tx_fields(tx, pid)
            cur = self._conn.execute(
                """
                UPDATE transactions
                SET perfume_id = ?, shop_id = ?, perfume_name_snapshot = ?, tx_type = ?,
                    status = ?, amount_pln = ?, volume_ml = ?, tx_date = ?, batch_code = ?, tracking_note = ?
                WHERE id = ? AND profile_id = ?
                """,
                (
                    perf_id,
                    shop_id,
                    (tx.perfume_name_snapshot or "").strip()[:160],
                    tx_type,
                    status,
                    amount,
                    vol,
                    tx_date,
                    (tx.batch_code or "").strip()[:48],
                    (tx.tracking_note or "").strip()[:240],
                    int(tx_id),
                    pid,
                ),
            )
            if cur.rowcount <= 0:
                return None
        return self.get_transaction(tx_id, profile_id=pid)

    def update_transaction_status(
        self,
        tx_id: int,
        status: str,
        *,
        profile_id: int | None = None,
    ) -> bool:
        pid = self._resolve_profile_id(profile_id)
        clean_status = (status or "").strip()
        if clean_status not in VALID_TX_STATUSES:
            raise ValueError(f"Nieprawidłowy status transakcji: {status!r}")
        with self._conn:
            cur = self._conn.execute(
                "UPDATE transactions SET status = ? WHERE id = ? AND profile_id = ?",
                (clean_status, int(tx_id), pid),
            )
            return cur.rowcount > 0

    def delete_transaction(self, tx_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM transactions WHERE id = ? AND profile_id = ?",
                (int(tx_id), pid),
            )
            return cur.rowcount > 0

    def find_transactions_by_note_token(
        self,
        token: str,
        *,
        tx_type: str | None = None,
        profile_id: int | None = None,
    ) -> list[LedgerTransaction]:
        """Zwraca transakcje profilu zawierające dokładny znacznik w `tracking_note` (np. `[rez#12]`)."""
        clean_tok = (token or "").strip()
        if not clean_tok:
            return []
        pid = self._resolve_profile_id(profile_id)
        where = ["t.profile_id = ?", "INSTR(t.tracking_note, ?) > 0"]
        params: list[object] = [pid, clean_tok]
        if tx_type and tx_type in VALID_TX_TYPES:
            where.append("t.tx_type = ?")
            params.append(tx_type)
        sql = (
            "SELECT t.*, COALESCE(s.name, '') AS shop_name FROM transactions t "
            "LEFT JOIN shops s ON s.id = t.shop_id AND s.profile_id = t.profile_id "
            f"WHERE {' AND '.join(where)} ORDER BY t.id DESC"
        )
        return [self._row_to_tx(r) for r in self._conn.execute(sql, params).fetchall()]

    def delete_transactions_by_note_token(
        self,
        token: str,
        *,
        tx_type: str | None = None,
        profile_id: int | None = None,
    ) -> int:
        """Usuwa transakcje profilu zawierające dokładny znacznik w `tracking_note` (np. `[rez#12]`)."""
        clean_tok = (token or "").strip()
        if not clean_tok:
            return 0
        pid = self._resolve_profile_id(profile_id)
        where = ["profile_id = ?", "INSTR(tracking_note, ?) > 0"]
        params: list[object] = [pid, clean_tok]
        if tx_type and tx_type in VALID_TX_TYPES:
            where.append("tx_type = ?")
            params.append(tx_type)
        with self._conn:
            cur = self._conn.execute(
                f"DELETE FROM transactions WHERE {' AND '.join(where)}",
                tuple(params),
            )
            return cur.rowcount
