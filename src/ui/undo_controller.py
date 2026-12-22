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
        self.last_deleted_snapshot: list[DeletedPerfumeSnapshot] | None = None

    def clear_all(self) -> None:
        self.stack.clear()
        self.pre_sort_owned_order = None
        self.pre_sort_wishlist_order = None
        self.last_deleted_snapshot = None

    def clear_sort_state(self, list_type: str | None = None) -> None:
        if list_type in (None, "owned"):
            self.pre_sort_owned_order = None
        if list_type in (None, "wishlist"):
            self.pre_sort_wishlist_order = None

    def push(self, entry: dict[str, Any]) -> None:
        self.stack.append(entry)
        if len(self.stack) > MAX_UNDO_STACK:
            del self.stack[:-MAX_UNDO_STACK]

    def pop_matching_auto_sort(self, list_type: str | None = None) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            item = self.stack[idx]
            if (
                item.get("kind") == "reorder"
                and item.get("is_auto_sort")
                and (list_type is None or item.get("list_type") == list_type)
            ):
                self.stack.pop(idx)
                break

    def pop_last_delete_snapshots(self) -> list[DeletedPerfumeSnapshot] | None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx].get("kind") == "delete":
                entry = self.stack.pop(idx)
                self.last_deleted_snapshot = None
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
                    self.last_deleted_snapshot = None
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
        prev_positions: list[tuple[int, str, int | None, int]],
        target_list: str,
        reload_list_cb: Callable[[str], None],
    ) -> int:
        affected_lists: set[str] = {target_list} if target_list else set()
        restored_by_bucket: dict[tuple[str, int | None], list[tuple[int, int]]] = {}
        restored_count = 0
        valid_shop_ids = {int(s.id) for s in db.list_shops() if s.id is not None}
        for pid, old_lt, old_sid, old_rank in prev_positions:
            if db.get_perfume(pid) is None:
                continue
            bucket_sid = old_sid if old_lt == "shop" else None
            if old_lt == "shop" and (bucket_sid is None or bucket_sid not in valid_shop_ids):
                continue
            db.move_to_list(pid, old_lt, target_shop_id=bucket_sid)
            affected_lists.add(old_lt)
            restored_by_bucket.setdefault((old_lt, bucket_sid), []).append((old_rank, pid))
            restored_count += 1
        for (old_lt, bucket_sid), items_to_place in restored_by_bucket.items():
            current_items = db.list_perfumes(old_lt, shop_id=bucket_sid)
            moved_ids = {pid for _rank, pid in items_to_place}
            ordered_ids = [int(p.id) for p in current_items if p.id is not None and int(p.id) not in moved_ids]
            for old_rank, pid in sorted(items_to_place, key=lambda pair: pair[0]):
                pos = max(0, min(old_rank, len(ordered_ids)))
                ordered_ids.insert(pos, pid)
            if ordered_ids:
                if old_lt == "shop" and bucket_sid is not None:
                    db.reorder_perfumes(ordered_ids, list_type="shop", shop_id=bucket_sid)
                elif old_lt != "shop":
                    db.reorder_perfumes(ordered_ids, list_type=old_lt)
        for lt in affected_lists:
            if lt in ("owned", "wishlist", "shop"):
                reload_list_cb(lt)
        return restored_count
