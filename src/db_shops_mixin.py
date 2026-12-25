"""Mixin SQLite obsługujący zarządzanie sklepami / sprzedawcami (CRUD per profile_id)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import TYPE_CHECKING

from src.db_schema import utc_now_iso
from src.models import (
    DEFAULT_SHOP_NAME,
    Shop,
    sanitize_shop_name_fallback,
    validate_shop_name,
    validate_shop_notes,
    validate_shop_store_url,
)


class ShopDatabaseMixin:
    """Metody bazy danych odpowiedzialne za CRUD sklepów i rozwiązywanie ich w transakcjach."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...
        def _shop_exists(self, shop_id: int, profile_id: int) -> bool: ...
        def get_setting(self, key: str, default: str = "") -> str: ...
        def set_setting(self, key: str, value: str) -> None: ...
        def clear_list(self, list_type: str, *, shop_id: int | None = None, profile_id: int | None = None) -> int: ...
        def cleanup_orphan_images(
            self,
            *,
            min_age_seconds: float = 0.0,
            protected_names: tuple[str, ...] = (),
            only_names: list[str] | None = None,
        ) -> int: ...

    @staticmethod
    def _row_to_shop(row: sqlite3.Row) -> Shop:
        keys = set(row.keys())
        return Shop(
            id=int(row["id"]),
            profile_id=int(row["profile_id"]),
            name=str(row["name"]),
            notes=str(row["notes"] or ""),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            item_count=int(row["item_count"]) if "item_count" in keys else 0,
            shipping_cost_pln=float(row["shipping_cost_pln"] or 0.0) if "shipping_cost_pln" in keys else 0.0,
            free_shipping_threshold_pln=(
                float(row["free_shipping_threshold_pln"])
                if ("free_shipping_threshold_pln" in keys and row["free_shipping_threshold_pln"] is not None)
                else None
            ),
            store_url=str(row["store_url"] or "") if "store_url" in keys else "",
        )

    def _assert_unique_shop_name(
        self,
        clean_name: str,
        *,
        profile_id: int,
        exclude_id: int | None = None,
    ) -> None:
        target_cf = clean_name.casefold()
        for row in self._conn.execute(
            "SELECT id, name FROM shops WHERE profile_id = ?",
            (int(profile_id),),
        ).fetchall():
            if exclude_id is not None and int(row["id"]) == exclude_id:
                continue
            if str(row["name"]).casefold() == target_cf:
                raise ValueError(f"Sklep o nazwie „{clean_name}” już istnieje w tym profilu.")

    def list_shops(self, *, profile_id: int | None = None) -> list[Shop]:
        pid = self._resolve_profile_id(profile_id)
        cur = self._conn.execute(
            """
            SELECT
                s.*,
                COUNT(p.id) AS item_count
            FROM shops s
            LEFT JOIN perfumes p
                ON p.shop_id = s.id AND p.profile_id = s.profile_id AND p.list_type = 'shop'
            WHERE s.profile_id = ?
            GROUP BY s.id
            ORDER BY s.id ASC
            """,
            (pid,),
        )
        return [self._row_to_shop(r) for r in cur.fetchall()]

    def get_shop(self, shop_id: int, *, profile_id: int | None = None) -> Shop | None:
        pid = self._resolve_profile_id(profile_id)
        cur = self._conn.execute(
            """
            SELECT
                s.*,
                COUNT(p.id) AS item_count
            FROM shops s
            LEFT JOIN perfumes p
                ON p.shop_id = s.id AND p.profile_id = s.profile_id AND p.list_type = 'shop'
            WHERE s.id = ? AND s.profile_id = ?
            GROUP BY s.id
            """,
            (int(shop_id), pid),
        )
        row = cur.fetchone()
        return self._row_to_shop(row) if row else None

    def get_shop_by_name(self, name: str, *, profile_id: int | None = None) -> Shop | None:
        pid = self._resolve_profile_id(profile_id)
        target_cf = " ".join((name or "").strip().split()).casefold()
        if not target_cf:
            return None
        rows = self._conn.execute(
            "SELECT id, name FROM shops WHERE profile_id = ? ORDER BY id ASC",
            (pid,),
        ).fetchall()
        for row in rows:
            if str(row["name"] or "").casefold() == target_cf:
                return self.get_shop(int(row["id"]), profile_id=pid)
        return None

    def next_default_shop_name(self, *, profile_id: int | None = None) -> str:
        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute(
            "SELECT name FROM shops WHERE profile_id = ?",
            (pid,),
        ).fetchall()
        existing_cf = {str(r["name"] or "").casefold() for r in rows}
        if DEFAULT_SHOP_NAME.casefold() not in existing_cf:
            return DEFAULT_SHOP_NAME
        idx = 2
        while f"Sklep {idx}".casefold() in existing_cf:
            idx += 1
        return f"Sklep {idx}"

    def create_shop(
        self,
        name: str,
        *,
        notes: str = "",
        shipping_cost_pln: float = 0.0,
        free_shipping_threshold_pln: float | None = None,
        store_url: str = "",
        profile_id: int | None = None,
    ) -> Shop:
        pid = self._resolve_profile_id(profile_id)
        clean_name = validate_shop_name(name)
        clean_notes = validate_shop_notes(notes)
        clean_url = validate_shop_store_url(store_url)
        ship_cost = max(0.0, float(shipping_cost_pln or 0.0))
        free_thr = (
            max(0.0, float(free_shipping_threshold_pln))
            if (free_shipping_threshold_pln is not None and free_shipping_threshold_pln > 0)
            else None
        )
        now = utc_now_iso()
        with self._conn:
            self._assert_unique_shop_name(clean_name, profile_id=pid)
            cur = self._conn.execute(
                "INSERT INTO shops (profile_id, name, notes, shipping_cost_pln, free_shipping_threshold_pln, store_url, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pid,
                    clean_name,
                    clean_notes,
                    round(ship_cost, 2),
                    round(free_thr, 2) if free_thr is not None else None,
                    clean_url,
                    now,
                    now,
                ),
            )
            new_id = int(cur.lastrowid)
        created = self.get_shop(new_id, profile_id=pid)
        if created is None:
            raise RuntimeError("Nie udało się odczytać nowo utworzonego sklepu.")
        return created

    def get_or_create_shop(
        self,
        name: str,
        *,
        notes: str = "",
        profile_id: int | None = None,
    ) -> Shop:
        pid = self._resolve_profile_id(profile_id)
        clean_name = validate_shop_name(name)
        existing = self.get_shop_by_name(clean_name, profile_id=pid)
        if existing is not None:
            return existing
        return self.create_shop(clean_name, notes=notes, profile_id=pid)

    def ensure_default_shop(self, *, profile_id: int | None = None) -> Shop:
        pid = self._resolve_profile_id(profile_id)
        shops = self.list_shops(profile_id=pid)
        if shops:
            return shops[0]
        return self.create_shop(DEFAULT_SHOP_NAME, profile_id=pid)

    def update_shop(
        self,
        shop_id: int,
        *,
        name: str | None = None,
        notes: str | None = None,
        shipping_cost_pln: float | None = None,
        free_shipping_threshold_pln: float | None = None,
        update_free_threshold: bool = False,
        store_url: str | None = None,
        profile_id: int | None = None,
    ) -> Shop:
        pid = self._resolve_profile_id(profile_id)
        sid = int(shop_id)
        clean_name = validate_shop_name(name) if name is not None else None
        clean_notes = validate_shop_notes(notes) if notes is not None else None
        clean_url = validate_shop_store_url(store_url) if store_url is not None else None

        with self._conn:
            if not self._shop_exists(sid, pid):
                raise ValueError(f"Sklep o ID {shop_id} nie istnieje w tym profilu.")
            fields: list[str] = ["updated_at = ?"]
            values: list[object] = [utc_now_iso()]
            if clean_name is not None:
                self._assert_unique_shop_name(clean_name, profile_id=pid, exclude_id=sid)
                fields.append("name = ?")
                values.append(clean_name)
            if clean_notes is not None:
                fields.append("notes = ?")
                values.append(clean_notes)
            if clean_url is not None:
                fields.append("store_url = ?")
                values.append(clean_url)
            if shipping_cost_pln is not None:
                fields.append("shipping_cost_pln = ?")
                values.append(round(max(0.0, float(shipping_cost_pln)), 2))
            if update_free_threshold or free_shipping_threshold_pln is not None:
                thr_val = (
                    round(max(0.0, float(free_shipping_threshold_pln)), 2)
                    if (free_shipping_threshold_pln is not None and free_shipping_threshold_pln > 0)
                    else None
                )
                fields.append("free_shipping_threshold_pln = ?")
                values.append(thr_val)
            if len(fields) > 1:
                values.extend([sid, pid])
                self._conn.execute(
                    f"UPDATE shops SET {', '.join(fields)} WHERE id = ? AND profile_id = ?",
                    values,
                )

        updated = self.get_shop(sid, profile_id=pid)
        if updated is None:
            raise RuntimeError("Nie udało się odczytać zaktualizowanego sklepu.")
        return updated

    def rename_shop(
        self,
        shop_id: int,
        new_name: str,
        *,
        notes: str | None = None,
        profile_id: int | None = None,
    ) -> Shop:
        return self.update_shop(shop_id, name=new_name, notes=notes, profile_id=profile_id)

    def delete_shop(
        self,
        shop_id: int,
        *,
        protected_names: Iterable[str] = (),
        profile_id: int | None = None,
    ) -> int:
        """Trwale usuwa sklep wraz ze wszystkimi przypisanymi do niego pozycjami i sprząta osierocone obrazki."""
        pid = self._resolve_profile_id(profile_id)
        sid = int(shop_id)
        with self._conn:
            if not self._shop_exists(sid, pid):
                raise ValueError(f"Sklep o ID {shop_id} nie istnieje w tym profilu.")
            candidate_images = [
                str(r["image_local_path"])
                for r in self._conn.execute(
                    "SELECT image_local_path FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ? AND image_local_path != ''",
                    (pid, sid),
                ).fetchall()
                if r["image_local_path"]
            ]
            cur = self._conn.execute(
                "DELETE FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ?",
                (pid, sid),
            )
            deleted_items = cur.rowcount
            self._conn.execute("DELETE FROM shops WHERE id = ? AND profile_id = ?", (sid, pid))
            setting_key = f"last_shop_id_{pid}"
            row = self._conn.execute("SELECT value FROM app_settings WHERE key = ?", (setting_key,)).fetchone()
            if row is not None and str(row["value"]) == str(sid):
                self._conn.execute("DELETE FROM app_settings WHERE key = ?", (setting_key,))
        if candidate_images:
            self.cleanup_orphan_images(only_names=candidate_images, protected_names=protected_names)
        return deleted_items

    def clear_shop(self, shop_id: int, *, profile_id: int | None = None) -> int:
        """Usuwa wszystkie pozycje ze wskazanego sklepu, pozostawiając sam sklep."""
        return self.clear_list("shop", shop_id=shop_id, profile_id=profile_id)

    def get_last_shop_id(self, *, profile_id: int | None = None) -> int | None:
        """Zwraca ostatnio wybrany sklep profilu (ID > 0, -1 dla wszystkich sklepów lub None)."""
        pid = self._resolve_profile_id(profile_id)
        raw = self.get_setting(f"last_shop_id_{pid}", "").strip()
        if not raw:
            return None
        if raw == "-1":
            return -1
        if raw.isascii() and raw.isdigit():
            sid = int(raw)
            if self._shop_exists(sid, pid):
                return sid
        return None

    def set_last_shop_id(self, shop_id: int | None, *, profile_id: int | None = None) -> None:
        pid = self._resolve_profile_id(profile_id)
        key = f"last_shop_id_{pid}"
        if shop_id is None:
            with self._conn:
                self._conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
        else:
            self.set_setting(key, str(int(shop_id)))

    def _load_shop_cache_in_tx(self, pid: int) -> tuple[dict[int, str], dict[str, tuple[int, str]]]:
        """Ładuje sklepy profilu raz na transakcję (eliminuje zapytania N+1 przy imporcie/edycji zbiorczej)."""
        by_id: dict[int, str] = {}
        by_name: dict[str, tuple[int, str]] = {}
        for r in self._conn.execute("SELECT id, name FROM shops WHERE profile_id = ? ORDER BY id ASC", (pid,)).fetchall():
            sid = int(r["id"])
            sname = str(r["name"])
            by_id[sid] = sname
            by_name.setdefault(sname.casefold(), (sid, sname))
        return by_id, by_name

    def _resolve_shop_in_tx(
        self,
        *,
        pid: int,
        explicit_shop_id: int | None = None,
        perfume_shop_id: int | None = None,
        perfume_shop_name: str = "",
        shop_cache: tuple[dict[int, str], dict[str, tuple[int, str]]] | None = None,
    ) -> tuple[int, str]:
        """Rozwiązuje (lub tworzy) docelowy sklep dla pozycji list_type='shop' w ramach otwartej transakcji."""
        by_id, by_name = shop_cache if shop_cache is not None else self._load_shop_cache_in_tx(pid)

        cand_id = explicit_shop_id if explicit_shop_id is not None else perfume_shop_id
        if cand_id is not None:
            cid = int(cand_id)
            if cid in by_id:
                return cid, by_id[cid]
            if explicit_shop_id is not None:
                raise ValueError(f"Sklep o ID {explicit_shop_id} nie istnieje w tym profilu.")

        clean_name = sanitize_shop_name_fallback(perfume_shop_name or "")
        if clean_name:
            try:
                clean_name = validate_shop_name(clean_name)
            except ValueError:
                clean_name = ""
        if clean_name:
            target_cf = clean_name.casefold()
            if target_cf in by_name:
                return by_name[target_cf]
            now = utc_now_iso()
            cur = self._conn.execute(
                "INSERT INTO shops (profile_id, name, notes, created_at, updated_at) VALUES (?, ?, '', ?, ?)",
                (pid, clean_name, now, now),
            )
            new_sid = int(cur.lastrowid)
            by_id[new_sid] = clean_name
            by_name[target_cf] = (new_sid, clean_name)
            return new_sid, clean_name

        if by_id:
            first_sid = next(iter(by_id))
            return first_sid, by_id[first_sid]

        now = utc_now_iso()
        cur = self._conn.execute(
            "INSERT INTO shops (profile_id, name, notes, created_at, updated_at) VALUES (?, ?, '', ?, ?)",
            (pid, DEFAULT_SHOP_NAME, now, now),
        )
        new_sid = int(cur.lastrowid)
        by_id[new_sid] = DEFAULT_SHOP_NAME
        by_name[DEFAULT_SHOP_NAME.casefold()] = (new_sid, DEFAULT_SHOP_NAME)
        return new_sid, DEFAULT_SHOP_NAME
