"""Wydzielony kontroler stosu cofania (Undo) dla MainWindow (usuwanie, przenoszenie, sortowanie i kolejność)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from src.database import DeletedPerfumeSnapshot, PerfumeDatabase
from src.models import Perfume

MAX_UNDO_STACK = 15


class UndoController:
    """Zarządza stosem cofania (Ctrl+Z) oraz przyciskiem 'Cofnij sortowanie' bez mieszania z UI layoutem."""

    def __init__(self) -> None:
        self.stack: list[dict[str, Any]] = []
        self.pre_sort_owned_order: list[int] | None = None
        self.pre_sort_wishlist_order: list[int] | None = None
        self.pre_sort_shop_order: list[int] | None = None
        self.pre_sort_shop_id: int | None = None
        self.last_deleted_snapshot: list[DeletedPerfumeSnapshot] | None = None

    def clear_all(self) -> None:
        self.stack.clear()
        self.pre_sort_owned_order = None
        self.pre_sort_wishlist_order = None
        self.pre_sort_shop_order = None
        self.pre_sort_shop_id = None
        self.last_deleted_snapshot = None

    def clear_sort_state(self, list_type: str | None = None) -> None:
        if list_type in (None, "owned"):
            self.pre_sort_owned_order = None
        if list_type in (None, "wishlist"):
            self.pre_sort_wishlist_order = None
        if list_type in (None, "shop"):
            self.pre_sort_shop_order = None
            self.pre_sort_shop_id = None

    def _sync_last_deleted_snapshot(self) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx].get("kind") == "delete":
                snaps = self.stack[idx].get("snapshots") or []
                self.last_deleted_snapshot = list(snaps) if snaps else None
                return
        self.last_deleted_snapshot = None

    def push(self, entry: dict[str, Any]) -> None:
        self.stack.append(entry)
        if len(self.stack) > MAX_UNDO_STACK:
            del self.stack[:-MAX_UNDO_STACK]
            self._sync_last_deleted_snapshot()

    def pop_matching_auto_sort(self, list_type: str | None = None, *, shop_id: int | None = None) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            item = self.stack[idx]
            if (
                item.get("kind") == "reorder"
                and item.get("is_auto_sort")
                and (list_type is None or item.get("list_type") == list_type)
                and (list_type != "shop" or shop_id is None or item.get("shop_id") == shop_id)
            ):
                self.stack.pop(idx)
                break

    def pop_last_delete_snapshots(self) -> list[DeletedPerfumeSnapshot] | None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx].get("kind") == "delete":
                entry = self.stack.pop(idx)
                self._sync_last_deleted_snapshot()
                return list(entry.get("snapshots") or [])
        snaps = self.last_deleted_snapshot
        if snaps:
            self.last_deleted_snapshot = None
            return list(snaps)
        return None

    def pop_exact_entry(self, entry: dict[str, Any]) -> bool:
        """Usuwa dokładnie wskazany wpis ze stosu cofania (np. z przycisku Cofnij na konkretnym toascie)."""
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx] is entry:
                self.stack.pop(idx)
                if entry.get("kind") == "delete":
                    self._sync_last_deleted_snapshot()
                return True
        return False

    @staticmethod
    def build_safe_order(prev_order: list[int], current_list: list[Perfume]) -> list[int]:
        """Odfiltrowuje usunięte ID i dokleja nowe pozycje na koniec, gwarantując spójny `reorder_perfumes`."""
        current_ids = [int(p.id) for p in current_list if p.id is not None]
        current_set = set(current_ids)
        safe_order = [pid for pid in prev_order if pid in current_set]
        seen = set(safe_order)
        safe_order.extend(pid for pid in current_ids if pid not in seen)
        return safe_order

    def undo_move(
        self,
        db: PerfumeDatabase,
        prev_positions: list[tuple[Any, ...]],
        target_list: str,
        reload_list_cb: Callable[[str], None],
    ) -> int:
        from src.db_schema import utc_now_iso  # noqa: PLC0415

        affected_lists: set[str] = {target_list} if target_list else set()
        restored_by_bucket: dict[tuple[str, int | None], list[tuple[int, int]]] = {}
        restored_count = 0
        pid_prof = db._resolve_profile_id()
        now = utc_now_iso()
        with db._conn:
            valid_shop_ids = {
                int(r["id"])
                for r in db._conn.execute("SELECT id FROM shops WHERE profile_id = ?", (pid_prof,)).fetchall()
            }
            old_buckets: set[tuple[str, int | None]] = set()
            for item_pos in prev_positions:
                if len(item_pos) >= 5:
                    pid, old_lt, old_sid, old_rank, old_rem_pct = item_pos[:5]
                    has_rem_pct = True
                else:
                    pid, old_lt, old_sid, old_rank = item_pos[:4]
                    old_rem_pct = None
                    has_rem_pct = False
                if old_lt not in ("owned", "wishlist", "shop"):
                    continue
                row = db._conn.execute(
                    "SELECT list_type, shop_id FROM perfumes WHERE id = ? AND profile_id = ?",
                    (int(pid), pid_prof),
                ).fetchone()
                if row is None:
                    continue
                cur_lt = str(row["list_type"])
                cur_sid = int(row["shop_id"]) if row["shop_id"] is not None else None
                bucket_sid = old_sid if old_lt == "shop" else None
                if old_lt == "shop" and (bucket_sid is None or bucket_sid not in valid_shop_ids):
                    continue
                if cur_lt != old_lt or (old_lt == "shop" and cur_sid != bucket_sid):
                    if cur_lt == "owned" and old_lt != "owned":
                        db._conn.execute(
                            "UPDATE perfumes SET list_type = ?, shop_id = ?, remaining_pct = NULL, updated_at = ? "
                            "WHERE id = ? AND profile_id = ?",
                            (old_lt, bucket_sid, now, int(pid), pid_prof),
                        )
                    elif old_lt == "owned" and has_rem_pct:
                        db._conn.execute(
                            "UPDATE perfumes SET list_type = ?, shop_id = ?, remaining_pct = ?, updated_at = ? "
                            "WHERE id = ? AND profile_id = ?",
                            (old_lt, bucket_sid, old_rem_pct, now, int(pid), pid_prof),
                        )
                    else:
                        db._conn.execute(
                            "UPDATE perfumes SET list_type = ?, shop_id = ?, updated_at = ? "
                            "WHERE id = ? AND profile_id = ?",
                            (old_lt, bucket_sid, now, int(pid), pid_prof),
                        )
                    old_buckets.add((cur_lt, cur_sid if cur_lt == "shop" else None))
                    affected_lists.add(cur_lt)
                elif old_lt == "owned" and has_rem_pct:
                    db._conn.execute(
                        "UPDATE perfumes SET remaining_pct = ?, updated_at = ? WHERE id = ? AND profile_id = ?",
                        (old_rem_pct, now, int(pid), pid_prof),
                    )
                affected_lists.add(old_lt)
                restored_by_bucket.setdefault((old_lt, bucket_sid), []).append((old_rank, int(pid)))
                restored_count += 1
            for cur_lt, cur_sid in old_buckets:
                db._reindex_in_tx(cur_lt, pid_prof, shop_id=cur_sid)
            for (old_lt, bucket_sid), items_to_place in restored_by_bucket.items():
                if old_lt == "shop" and bucket_sid is not None:
                    cur_rows = db._conn.execute(
                        "SELECT id FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ? "
                        "ORDER BY rank_position ASC, id ASC",
                        (pid_prof, bucket_sid),
                    ).fetchall()
                else:
                    cur_rows = db._conn.execute(
                        "SELECT id FROM perfumes WHERE profile_id = ? AND list_type = ? "
                        "ORDER BY rank_position ASC, id ASC",
                        (pid_prof, old_lt),
                    ).fetchall()
                moved_ids = {pid for _rank, pid in items_to_place}
                ordered_ids = [int(r["id"]) for r in cur_rows if int(r["id"]) not in moved_ids]
                for old_rank, pid in sorted(items_to_place, key=lambda pair: pair[0]):
                    pos = max(0, min(old_rank, len(ordered_ids)))
                    ordered_ids.insert(pos, pid)
                if ordered_ids:
                    db._conn.executemany(
                        "UPDATE perfumes SET rank_position = ? WHERE id = ? AND profile_id = ?",
                        [(idx, p_id, pid_prof) for idx, p_id in enumerate(ordered_ids)],
                    )
        for lt in affected_lists:
            if lt in ("owned", "wishlist", "shop"):
                reload_list_cb(lt)
        return restored_count
