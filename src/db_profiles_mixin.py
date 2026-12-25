"""Mixin SQLite obsługujący profile domowników, weryfikację PIN-u oraz kopiowanie perfum między profilami."""

from __future__ import annotations

import copy
import json
import sqlite3
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING

from src.backup_merge import is_custom_cover_path
from src.db_schema import iter_chunks, utc_now_iso
from src.models import VALID_LIST_TYPES, Perfume, Shop, UserProfile
from src.profiles import (
    DEFAULT_AVATAR_COLOR,
    hash_pin,
    validate_avatar_color,
    validate_avatar_icon,
    validate_pin_hint,
    validate_profile_name,
    validate_theme,
    verify_pin,
)

if TYPE_CHECKING:
    from pathlib import Path

_PIN_BACKOFF_STEPS: tuple[float, ...] = (1.0, 2.0, 5.0, 15.0, 30.0)
_now_iso = utc_now_iso


class ProfilesDatabaseMixin:
    """Zarządza tabelą profiles, blokadami błędnych PIN-ów i klonowaniem pozycji między profilami."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection
        _active_profile_id: int
        _pin_failures: dict[int, tuple[int, float]]
        _PERFUME_SELECT: str
        images_dir: Path

        def _ensure_default_profile(self) -> None: ...
        def _profile_exists(self, profile_id: int) -> bool: ...
        def _resolve_initial_profile_id(self, requested_id: int | None) -> int: ...
        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...
        def _row_to_perfume(self, row: sqlite3.Row) -> Perfume: ...
        def add_perfume(self, perfume: Perfume, *, profile_id: int | None = None) -> Perfume: ...
        def add_perfumes_bulk(
            self,
            perfumes: Iterable[Perfume],
            *,
            preserve_rank: bool = False,
            shop_id: int | None = None,
            profile_id: int | None = None,
        ) -> list[Perfume]: ...
        def get_perfume(self, perfume_id: int, *, profile_id: int | None = None) -> Perfume | None: ...
        def list_perfumes(
            self,
            list_type: str,
            *,
            shop_id: int | None = None,
            profile_id: int | None = None,
        ) -> list[Perfume]: ...
        def clear_list(self, list_type: str, *, shop_id: int | None = None, profile_id: int | None = None) -> int: ...
        def get_shop(self, shop_id: int, *, profile_id: int | None = None) -> Shop | None: ...
        def create_shop(
            self,
            name: str,
            *,
            notes: str = "",
            shipping_cost_pln: float = 0.0,
            free_shipping_threshold_pln: float | None = None,
            profile_id: int | None = None,
        ) -> Shop: ...
        def get_setting(self, key: str, default: str = "") -> str: ...
        def cleanup_orphan_images(
            self,
            *,
            protected_names: Iterable[str] = (),
            min_age_seconds: float = 0.0,
            only_names: Iterable[str] | None = None,
        ) -> int: ...

    @staticmethod
    def _row_to_profile(row: sqlite3.Row) -> UserProfile:
        keys = set(row.keys())
        return UserProfile(
            id=int(row["id"]),
            name=str(row["name"]),
            avatar_icon=str(row["avatar_icon"] or ""),
            avatar_color=validate_avatar_color(row["avatar_color"]),
            theme=validate_theme(row["theme"]),
            has_pin=bool(row["pin_hash"]),
            pin_hint=str(row["pin_hint"] or ""),
            created_at=str(row["created_at"] or ""),
            last_used_at=str(row["last_used_at"] or ""),
            owned_count=int(row["owned_count"]) if "owned_count" in keys else 0,
            wishlist_count=int(row["wishlist_count"]) if "wishlist_count" in keys else 0,
            shop_count=int(row["shop_count"]) if "shop_count" in keys else 0,
            shops_count=int(row["shops_count"]) if "shops_count" in keys else 0,
        )

    def _assert_unique_profile_name(self, clean_name: str, *, exclude_id: int | None = None) -> None:
        target_cf = clean_name.casefold()
        for row in self._conn.execute("SELECT id, name FROM profiles").fetchall():
            if exclude_id is not None and int(row["id"]) == exclude_id:
                continue
            if str(row["name"]).casefold() == target_cf:
                raise ValueError(f"Profil o nazwie „{clean_name}” już istnieje.")

    def list_profiles(self) -> list[UserProfile]:
        cur = self._conn.execute(
            """
            SELECT
                pr.*,
                COALESCE(SUM(CASE WHEN p.list_type = 'owned' THEN 1 ELSE 0 END), 0) AS owned_count,
                COALESCE(SUM(CASE WHEN p.list_type = 'wishlist' THEN 1 ELSE 0 END), 0) AS wishlist_count,
                COALESCE(SUM(CASE WHEN p.list_type = 'shop' THEN 1 ELSE 0 END), 0) AS shop_count,
                (SELECT COUNT(*) FROM shops s WHERE s.profile_id = pr.id) AS shops_count
            FROM profiles pr
            LEFT JOIN perfumes p ON p.profile_id = pr.id
            GROUP BY pr.id
            ORDER BY pr.id ASC
            """
        )
        return [self._row_to_profile(r) for r in cur.fetchall()]

    def get_profile(self, profile_id: int) -> UserProfile | None:
        cur = self._conn.execute(
            """
            SELECT
                pr.*,
                COALESCE(SUM(CASE WHEN p.list_type = 'owned' THEN 1 ELSE 0 END), 0) AS owned_count,
                COALESCE(SUM(CASE WHEN p.list_type = 'wishlist' THEN 1 ELSE 0 END), 0) AS wishlist_count,
                COALESCE(SUM(CASE WHEN p.list_type = 'shop' THEN 1 ELSE 0 END), 0) AS shop_count,
                (SELECT COUNT(*) FROM shops s WHERE s.profile_id = pr.id) AS shops_count
            FROM profiles pr
            LEFT JOIN perfumes p ON p.profile_id = pr.id
            WHERE pr.id = ?
            GROUP BY pr.id
            """,
            (int(profile_id),),
        )
        row = cur.fetchone()
        return self._row_to_profile(row) if row else None

    def get_active_profile(self) -> UserProfile:
        profile = self.get_profile(self._active_profile_id)
        if profile is None:
            self._ensure_default_profile()
            self._active_profile_id = self._resolve_initial_profile_id(None)
            profile = self.get_profile(self._active_profile_id)
        if profile is None:
            raise RuntimeError("Nie można załadować aktywnego profilu.")
        return profile

    def get_last_or_default_profile(self) -> UserProfile:
        last_raw = self.get_setting("last_profile_id", "")
        if last_raw.isascii() and last_raw.isdigit():
            found = self.get_profile(int(last_raw))
            if found is not None:
                return found
        return self.get_active_profile()

    def set_active_profile(self, profile_id: int) -> UserProfile:
        profile = self.get_profile(profile_id)
        if profile is None:
            raise ValueError(f"Profil o ID {profile_id} nie istnieje.")
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                "UPDATE profiles SET last_used_at = ? WHERE id = ?",
                (now, int(profile_id)),
            )
            self._conn.execute(
                "INSERT INTO app_settings (key, value) VALUES ('last_profile_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(int(profile_id)),),
            )
        self._active_profile_id = int(profile_id)
        profile.last_used_at = now
        return profile

    def create_profile(
        self,
        name: str,
        *,
        avatar_icon: str = "",
        avatar_color: str = DEFAULT_AVATAR_COLOR,
        theme: str = "dark",
        pin: str = "",
        pin_hint: str = "",
    ) -> UserProfile:
        clean_name = validate_profile_name(name)
        clean_icon = validate_avatar_icon(avatar_icon)
        clean_color = validate_avatar_color(avatar_color)
        clean_theme = validate_theme(theme)
        hashed = hash_pin(pin)
        clean_hint = validate_pin_hint(pin_hint) if hashed else ""
        now = _now_iso()
        with self._conn:
            self._assert_unique_profile_name(clean_name)
            cur = self._conn.execute(
                """
                INSERT INTO profiles (
                    name, avatar_icon, avatar_color, theme, pin_hash, pin_hint, created_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (clean_name, clean_icon, clean_color, clean_theme, hashed, clean_hint, now, now),
            )
            new_id = int(cur.lastrowid)
        created = self.get_profile(new_id)
        if created is None:
            raise RuntimeError("Nie udało się odczytać nowo utworzonego profilu.")
        return created

    def update_profile(
        self,
        profile_id: int,
        *,
        name: str | None = None,
        avatar_icon: str | None = None,
        avatar_color: str | None = None,
        theme: str | None = None,
        new_pin: str | None = None,
        clear_pin: bool = False,
        pin_hint: str | None = None,
    ) -> UserProfile:
        pid = int(profile_id)
        pin_modified = False
        with self._conn:
            row = self._conn.execute("SELECT pin_hash FROM profiles WHERE id = ?", (pid,)).fetchone()
            if row is None:
                raise ValueError(f"Profil o ID {profile_id} nie istnieje.")
            has_pin_now = bool(row["pin_hash"])

            fields: list[str] = []
            values: list[object] = []

            if name is not None:
                clean_name = validate_profile_name(name)
                self._assert_unique_profile_name(clean_name, exclude_id=pid)
                fields.append("name = ?")
                values.append(clean_name)
            if avatar_icon is not None:
                fields.append("avatar_icon = ?")
                values.append(validate_avatar_icon(avatar_icon))
            if avatar_color is not None:
                fields.append("avatar_color = ?")
                values.append(validate_avatar_color(avatar_color))
            if theme is not None:
                fields.append("theme = ?")
                values.append(validate_theme(theme))

            if clear_pin:
                fields.append("pin_hash = ?")
                values.append("")
                fields.append("pin_hint = ?")
                values.append("")
                pin_modified = True
            elif new_pin is not None and new_pin != "":
                fields.append("pin_hash = ?")
                values.append(hash_pin(new_pin))
                fields.append("pin_hint = ?")
                values.append(validate_pin_hint(pin_hint) if pin_hint is not None else "")
                pin_modified = True
            elif pin_hint is not None:
                # Podpowiedź zapisujemy tylko jeśli profil ma aktywny PIN
                fields.append("pin_hint = ?")
                values.append(validate_pin_hint(pin_hint) if has_pin_now else "")

            if fields:
                values.append(pid)
                self._conn.execute(f"UPDATE profiles SET {', '.join(fields)} WHERE id = ?", values)
            if pin_modified:
                self._conn.execute("DELETE FROM app_settings WHERE key = ?", (f"pin_lockout_{pid}",))

        if pin_modified:
            self._pin_failures.pop(pid, None)

        updated = self.get_profile(pid)
        if updated is None:
            raise RuntimeError("Nie udało się odczytać zaktualizowanego profilu.")
        return updated

    def _load_persisted_pin_lockouts(self) -> None:
        """Odtwarza stan blokad PIN z app_settings (ochrona przed resetem licznika przez restart aplikacji)."""
        now_wall = time.time()
        now_mono = time.monotonic()
        rows = self._conn.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE 'pin_lockout_%'"
        ).fetchall()
        for r in rows:
            key = str(r["key"] or "")
            suffix = key.removeprefix("pin_lockout_")
            if not suffix.isascii() or not suffix.isdigit():
                continue
            pid = int(suffix)
            try:
                data = json.loads(str(r["value"] or "{}"))
                fails = int(data.get("fails", 0))
                locked_until_wall = float(data.get("locked_until_utc", 0.0))
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
            if fails <= 0:
                continue
            rem = min(max(0.0, locked_until_wall - now_wall), _PIN_BACKOFF_STEPS[-1])
            self._pin_failures[pid] = (fails, now_mono + rem if rem > 0.0 else 0.0)

    def _save_pin_lockout(self, pid: int, fails: int, delay_sec: float) -> None:
        key = f"pin_lockout_{pid}"
        with self._conn:
            if fails <= 0:
                self._conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
            else:
                payload = json.dumps({"fails": fails, "locked_until_utc": time.time() + max(0.0, delay_sec)})
                self._conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, payload),
                )

    def pin_lockout_remaining(self, profile_id: int) -> float:
        """Zwraca liczbę sekund pozostałej blokady PIN-u po wielokrotnych błędnych próbach (0.0 = brak blokady)."""
        info = self._pin_failures.get(int(profile_id))
        if not info:
            return 0.0
        _fails, locked_until = info
        return max(0.0, locked_until - time.monotonic())

    def verify_profile_pin(self, profile_id: int, pin: str) -> bool:
        pid = int(profile_id)
        if self.pin_lockout_remaining(pid) > 0.0:
            return False
        row = self._conn.execute(
            "SELECT pin_hash FROM profiles WHERE id = ?",
            (pid,),
        ).fetchone()
        if row is None:
            return False
        stored_hash = str(row["pin_hash"] or "")
        if not stored_hash:
            self._pin_failures.pop(pid, None)
            self._save_pin_lockout(pid, 0, 0.0)
            return True
        ok = verify_pin(pin, stored_hash)
        if ok:
            self._pin_failures.pop(pid, None)
            self._save_pin_lockout(pid, 0, 0.0)
            return True
        prev_fails = self._pin_failures.get(pid, (0, 0.0))[0]
        new_fails = prev_fails + 1
        delay = _PIN_BACKOFF_STEPS[min(new_fails - 3, len(_PIN_BACKOFF_STEPS) - 1)] if new_fails >= 3 else 0.0
        self._pin_failures[pid] = (new_fails, time.monotonic() + delay)
        self._save_pin_lockout(pid, new_fails, delay)
        return False

    def delete_profile(self, profile_id: int) -> None:
        pid = int(profile_id)
        next_active_id = self._active_profile_id
        with self._conn:
            if not self._profile_exists(pid):
                raise ValueError(f"Profil o ID {pid} nie istnieje.")
            total = int(self._conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0])
            if total <= 1:
                raise ValueError("Nie można usunąć jedynego profilu w aplikacji.")
            candidate_images = [
                str(r["image_local_path"])
                for r in self._conn.execute(
                    "SELECT image_local_path FROM perfumes WHERE profile_id = ? AND image_local_path != ''",
                    (pid,),
                ).fetchall()
                if r["image_local_path"]
            ]
            self._conn.execute("DELETE FROM perfume_notes WHERE profile_id = ?", (pid,))
            self._conn.execute("DELETE FROM ranking_sessions WHERE profile_id = ?", (pid,))
            self._conn.execute("DELETE FROM perfumes WHERE profile_id = ?", (pid,))
            self._conn.execute("DELETE FROM shops WHERE profile_id = ?", (pid,))
            self._conn.execute("DELETE FROM app_settings WHERE key = ?", (f"last_shop_id_{pid}",))
            self._conn.execute("DELETE FROM app_settings WHERE key = ?", (f"ranking_excluded_ids_{pid}",))
            self._conn.execute("DELETE FROM app_settings WHERE key = ?", (f"pin_lockout_{pid}",))
            self._conn.execute("DELETE FROM app_settings WHERE key GLOB ?", (f"*_p{pid}",))
            self._conn.execute("DELETE FROM profiles WHERE id = ?", (pid,))
            if next_active_id == pid:
                next_row = self._conn.execute(
                    "SELECT id FROM profiles ORDER BY last_used_at DESC, id ASC LIMIT 1"
                ).fetchone()
                if next_row is None:
                    raise RuntimeError("Brak pozostałego profilu po usunięciu.")
                next_active_id = int(next_row["id"])
            last_row = self._conn.execute(
                "SELECT value FROM app_settings WHERE key = 'last_profile_id'"
            ).fetchone()
            if last_row is not None and str(last_row["value"]) == str(pid):
                self._conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES ('last_profile_id', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(next_active_id),),
                )
                self._conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES ('auto_login', '0') "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
                )
        # Mutacja stanu w pamięci dopiero PO udanym commicie transakcji
        self._active_profile_id = next_active_id
        self._pin_failures.pop(pid, None)
        if candidate_images:
            self.cleanup_orphan_images(only_names=candidate_images)

    @staticmethod
    def _clone_perfume_for_profile(
        src: Perfume,
        target_profile_id: int,
        *,
        target_list_type: str | None = None,
        target_shop_name: str | None = None,
    ) -> Perfume:
        clone = copy.deepcopy(src)
        clone.id = None
        clone.profile_id = int(target_profile_id)
        clone.list_type = target_list_type if target_list_type in VALID_LIST_TYPES else src.list_type
        clone.shop_id = None
        if clone.list_type == "shop":
            if target_shop_name is not None:
                clone.shop_name = target_shop_name.strip()
            elif src.list_type != "shop":
                clone.shop_name = ""
        else:
            clone.shop_name = ""
        clone.rank_position = 0
        clone.tier = ""
        clone.user_notes = ""
        clone.user_rating = 0.0
        clone.volume = ""
        clone.item_kind = ""
        clone.price = ""
        clone.remaining_pct = None
        clone.user_tags = []
        clone.raw_input = src.name or src.display_title
        clone.created_at = ""
        clone.updated_at = ""
        clone.enrichment_error = ""
        if is_custom_cover_path(clone.image_local_path):
            clone.image_local_path = ""
        if clone.enrichment_status == "fetching":
            clone.enrichment_status = "done" if clone.enrichment_sources else "pending"
        return clone

    def copy_perfume_to_profile(
        self,
        perfume_id: int,
        target_profile_id: int,
        *,
        target_list_type: str | None = None,
        target_shop_id: int | None = None,
        target_shop_name: str | None = None,
        source_profile_id: int | None = None,
    ) -> Perfume:
        """Kopiuje specyfikację perfuma (bez prywatnych notatek, oceny, tieru i tagów) do innego profilu."""
        src = self.get_perfume(perfume_id, profile_id=source_profile_id)
        if src is None:
            raise ValueError(f"Perfum o ID {perfume_id} nie istnieje w bieżącym profilu.")
        if not self._profile_exists(target_profile_id):
            raise ValueError(f"Docelowy profil o ID {target_profile_id} nie istnieje.")

        clone = self._clone_perfume_for_profile(
            src,
            int(target_profile_id),
            target_list_type=target_list_type,
            target_shop_name=target_shop_name,
        )
        return self.add_perfume(
            clone,
            profile_id=int(target_profile_id),
            shop_id=target_shop_id if clone.list_type == "shop" else None,
        )

    def _get_perfumes_by_ids(self, perfume_ids: list[int], *, profile_id: int) -> dict[int, Perfume]:
        """Pobiera wiele perfum paczkami IN (...) zamiast zapytań N+1."""
        found: dict[int, Perfume] = {}
        for chunk in iter_chunks(perfume_ids):
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"{self._PERFUME_SELECT} WHERE p.profile_id = ? AND p.id IN ({placeholders})",
                [profile_id, *chunk],
            ).fetchall()
            for r in rows:
                p = self._row_to_perfume(r)
                if p.id is not None:
                    found[p.id] = p
        return found

    def bulk_copy_perfumes_to_profile(
        self,
        perfume_ids: Iterable[int],
        target_profile_id: int,
        *,
        target_list_type: str | None = None,
        target_shop_id: int | None = None,
        target_shop_name: str | None = None,
        source_profile_id: int | None = None,
    ) -> list[Perfume]:
        """Kopiuje specyfikację wielu perfum (bez prywatnych pól) do innego profilu w jednej transakcji."""
        ids = list(dict.fromkeys(int(pid) for pid in perfume_ids))
        if not ids:
            return []
        if not self._profile_exists(target_profile_id):
            raise ValueError(f"Docelowy profil o ID {target_profile_id} nie istnieje.")
        src_pid = self._resolve_profile_id(source_profile_id)
        by_id = self._get_perfumes_by_ids(ids, profile_id=src_pid)
        clones: list[Perfume] = []
        for item_id in ids:
            src = by_id.get(item_id)
            if src is None:
                continue
            clone = self._clone_perfume_for_profile(
                src,
                int(target_profile_id),
                target_list_type=target_list_type,
                target_shop_name=target_shop_name,
            )
            if clone.list_type == "shop" and target_shop_id is not None:
                clone.shop_id = int(target_shop_id)
            clones.append(clone)
        if not clones:
            return []
        has_shop_clones = any(c.list_type == "shop" for c in clones)
        return self.add_perfumes_bulk(
            clones,
            profile_id=int(target_profile_id),
            shop_id=target_shop_id if (target_shop_id is not None and has_shop_clones) else None,
        )

    def copy_shop_to_profile(
        self,
        shop_id: int,
        target_profile_id: int,
        *,
        source_profile_id: int | None = None,
        target_shop_id: int | None = None,
        new_shop_name: str | None = None,
        mode: str = "merge_skip_dups",
        preserve_offer_fields: bool = True,
        preserve_shop_meta: bool = True,
    ) -> tuple[Shop, list[Perfume], int]:
        """Kopiuje cały sklep wraz z pozycjami (i opcjonalnie cenami/pojemnościami/wysyłką) do innego profilu.

        Zwraca `(target_shop, skopiowane_pozycje, liczba_pominiętych_duplikatów)`.
        """
        if mode not in ("merge_skip_dups", "merge_all", "replace"):
            raise ValueError(f"Nieznany tryb kopiowania sklepu: {mode}")
        src_pid = self._resolve_profile_id(source_profile_id)
        tgt_pid = int(target_profile_id)
        if not self._profile_exists(tgt_pid):
            raise ValueError(f"Docelowy profil o ID {tgt_pid} nie istnieje.")
        src_shop = self.get_shop(int(shop_id), profile_id=src_pid)
        if src_shop is None:
            raise ValueError(f"Sklep o ID {shop_id} nie istnieje w bieżącym profilu.")

        src_items = self.list_perfumes("shop", shop_id=int(shop_id), profile_id=src_pid)
        is_existing_target = target_shop_id is not None
        if target_shop_id is not None:
            if src_pid == tgt_pid and int(target_shop_id) == int(shop_id):
                raise ValueError("Nie można zastąpić sklepu samym sobą.")
            target_shop = self.get_shop(int(target_shop_id), profile_id=tgt_pid)
            if target_shop is None:
                raise ValueError(f"Sklep docelowy o ID {target_shop_id} nie istnieje w profilu docelowym.")
        else:
            desired_name = (new_shop_name if new_shop_name is not None else src_shop.name).strip() or src_shop.name
            target_shop = self.create_shop(
                desired_name,
                notes=src_shop.notes if preserve_shop_meta else "",
                shipping_cost_pln=src_shop.shipping_cost_pln if preserve_shop_meta else 0.0,
                free_shipping_threshold_pln=src_shop.free_shipping_threshold_pln if preserve_shop_meta else None,
                profile_id=tgt_pid,
            )

        if target_shop.id is None:
            raise RuntimeError("Docelowy sklep nie ma poprawnego ID.")

        kept_items = src_items
        skipped_dups = 0
        if is_existing_target and mode == "merge_skip_dups":
            from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume  # noqa: PLC0415

            existing_tgt = self.list_perfumes("shop", shop_id=int(target_shop.id), profile_id=tgt_pid)
            match_idx = PerfumeMatchIndex(existing_tgt) if existing_tgt else None
            if match_idx is not None:
                kept_items = []
                for p in src_items:
                    cands = [*candidate_names_for_perfume(p), p.display_title]
                    if any(match_idx.find_match(nm, mode="smart") is not None for nm in cands if nm):
                        skipped_dups += 1
                        continue
                    kept_items.append(p)

        clones: list[Perfume] = []
        for src in kept_items:
            clone = self._clone_perfume_for_profile(
                src,
                tgt_pid,
                target_list_type="shop",
                target_shop_name=target_shop.name,
            )
            if preserve_offer_fields:
                clone.volume = src.volume
                clone.item_kind = src.item_kind
                clone.price = src.price
                clone.raw_input = src.raw_input or src.display_title
            clone.shop_id = int(target_shop.id)
            clones.append(clone)

        if is_existing_target and mode == "replace":
            # Atomowe wyczyszczenie i wstawienie przez _insert_perfumes_in_tx (uzupełnia daty i cache miniaturek)
            now = _now_iso()
            cached_paths: dict[str, str] = {}
            for clone in clones:
                if clone.image_url and not clone.image_local_path:
                    cpath = self.cached_image_path_for_url(clone.image_url)
                    if cpath:
                        cached_paths[clone.image_url] = cpath
            with self._conn:
                self._conn.execute(
                    "DELETE FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ?",
                    (tgt_pid, int(target_shop.id)),
                )
                shop_cache = self._load_shop_cache_in_tx(tgt_pid)
                next_ranks = {("shop", int(target_shop.id)): 0}
                inserted = self._insert_perfumes_in_tx(
                    clones,
                    pid=tgt_pid,
                    now=now,
                    preserve_rank=False,
                    shop_id=int(target_shop.id),
                    shop_cache=shop_cache,
                    next_ranks=next_ranks,
                    cached_image_paths=cached_paths,
                )
            copied = [work for _orig, work, _rk in inserted]
        else:
            copied = (
                self.add_perfumes_bulk(
                    clones,
                    preserve_rank=False,
                    shop_id=int(target_shop.id),
                    profile_id=tgt_pid,
                )
                if clones
                else []
            )
        refreshed = self.get_shop(int(target_shop.id), profile_id=tgt_pid) or target_shop
        return refreshed, copied, skipped_dups


