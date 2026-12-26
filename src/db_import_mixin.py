"""Mixin SQLite obsługujący bezduplikatowy import kopii zapasowych (perfumy, sklepy, Arena i Dziennik)."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.db_schema import utc_now_iso
from src.models import (
    DEFAULT_SHOP_NAME,
    Perfume,
    PerfumeNoteEntry,
    validate_shop_name,
    validate_shop_notes,
)

if TYPE_CHECKING:
    from src.backup_merge import BackupImportPlan
    from src.ranking_engine import RankingSession, RankingSessionItem

_now_iso = utc_now_iso


class ImportDatabaseMixin:
    """Transakcyjne stosowanie planów importu kopii JSON oraz metadanych sklepów/Areny/Dziennika."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...
        def _load_shop_cache_in_tx(self, pid: int) -> tuple[dict[int, str], dict[str, tuple[int, str]]]: ...
        def _insert_perfumes_in_tx(self, *args: object, **kwargs: object) -> list[tuple[Perfume, Perfume, int]]: ...
        def _update_perfumes_in_tx(self, *args: object, **kwargs: object) -> list[tuple[Perfume, Perfume]]: ...
        def _commit_staged_perfumes(self, inserted: Sequence[tuple[Perfume, Perfume, int]]) -> None: ...
        def _commit_staged_updates(self, staged: Sequence[tuple[Perfume, Perfume]]) -> None: ...
        def _validate_and_insert_session_items_in_tx(
            self,
            pid: int,
            session_id: int,
            items: Sequence[RankingSessionItem],
            *,
            validated_pids: set[int] | None = None,
        ) -> list[RankingSessionItem]: ...
        def list_ranking_sessions(
            self, *, status: str | None = None, profile_id: int | None = None
        ) -> list[RankingSession]: ...
        def list_all_perfume_notes(self, *, profile_id: int | None = None) -> list[PerfumeNoteEntry]: ...

    def apply_backup_plan(
        self,
        plan: BackupImportPlan,
        *,
        profile_id: int | None = None,
    ) -> tuple[int, int]:
        """Atomowo zapisuje cały BackupImportPlan (dodania + aktualizacje) w jednej transakcji SQLite."""
        pid = self._resolve_profile_id(profile_id)
        now = _now_iso()
        next_ranks: dict[tuple[str, int | None], int] = {}
        inserted_all: list[tuple[Perfume, Perfume, int]] = []
        staged_updates: list[tuple[Perfume, Perfume]] = []

        with self._conn:
            shop_cache = self._load_shop_cache_in_tx(pid)
            inserted_all, staged_updates = self._apply_backup_plan_in_tx(
                plan, pid=pid, now=now, shop_cache=shop_cache, next_ranks=next_ranks
            )

        self._commit_staged_perfumes(inserted_all)
        self._commit_staged_updates(staged_updates)
        return len(inserted_all), len(staged_updates)

    @staticmethod
    def _normalize_shop_key(name: str) -> str:
        return " ".join((name or DEFAULT_SHOP_NAME).strip().split()).casefold()

    def _list_perfume_refs_in_tx(self, pid: int) -> list[Perfume]:
        """Lekki odczyt kolumn referencyjnych bez deserializacji pól *_json (używany w plan_extras_import)."""
        rows = self._conn.execute(
            "SELECT id, brand, name, official_name, raw_input, list_type, concentration, volume, rank_position "
            "FROM perfumes WHERE profile_id = ?",
            (pid,),
        ).fetchall()
        return [
            Perfume(
                id=int(r["id"]),
                profile_id=pid,
                brand=str(r["brand"] or ""),
                name=str(r["name"] or ""),
                official_name=str(r["official_name"] or ""),
                raw_input=str(r["raw_input"] or ""),
                list_type=str(r["list_type"] or "owned"),
                concentration=str(r["concentration"] or ""),
                volume=str(r["volume"] or ""),
                rank_position=int(r["rank_position"] or 0),
            )
            for r in rows
        ]

    def _apply_backup_plan_in_tx(
        self,
        plan: BackupImportPlan,
        *,
        pid: int,
        now: str,
        shop_cache: tuple[dict[int, str], dict[str, tuple[int, str]]],
        next_ranks: dict[tuple[str, int | None], int],
    ) -> tuple[list[tuple[Perfume, Perfume, int]], list[tuple[Perfume, Perfume]]]:
        inserted_all: list[tuple[Perfume, Perfume, int]] = []
        staged_updates: list[tuple[Perfume, Perfume]] = []
        if plan.to_add:
            owned_add = [p for p in plan.to_add if p.list_type == "owned"]
            wish_add = [p for p in plan.to_add if p.list_type == "wishlist"]
            shop_add = [p for p in plan.to_add if p.list_type == "shop"]
            if owned_add:
                inserted_all.extend(
                    self._insert_perfumes_in_tx(
                        owned_add,
                        pid=pid,
                        now=now,
                        preserve_rank=plan.preserve_owned_rank,
                        shop_id=None,
                        shop_cache=shop_cache,
                        next_ranks=next_ranks,
                    )
                )
            if wish_add:
                inserted_all.extend(
                    self._insert_perfumes_in_tx(
                        wish_add,
                        pid=pid,
                        now=now,
                        preserve_rank=plan.preserve_wishlist_rank,
                        shop_id=None,
                        shop_cache=shop_cache,
                        next_ranks=next_ranks,
                    )
                )
            if shop_add:
                by_bucket: dict[str, list[Perfume]] = {}
                for sp in shop_add:
                    bucket = self._normalize_shop_key(sp.shop_name)
                    by_bucket.setdefault(bucket, []).append(sp)
                for bucket, items in by_bucket.items():
                    preserve_this = plan.preserve_shop_ranks.get(bucket, plan.preserve_shop_rank)
                    inserted_all.extend(
                        self._insert_perfumes_in_tx(
                            items,
                            pid=pid,
                            now=now,
                            preserve_rank=preserve_this,
                            shop_id=None,
                            shop_cache=shop_cache,
                            next_ranks=next_ranks,
                        )
                    )
        if plan.to_update:
            staged_updates = self._update_perfumes_in_tx(
                list(plan.to_update),
                pid=pid,
                now=now,
                shop_cache=shop_cache,
            )
        return inserted_all, staged_updates

    def _import_shops_meta_in_tx(self, shops_meta: Sequence[dict[str, object]], pid: int) -> None:
        if not shops_meta:
            return
        _by_id, by_name = self._load_shop_cache_in_tx(pid)
        now = _now_iso()
        for raw_shop in shops_meta:
            if not isinstance(raw_shop, dict):
                continue
            try:
                clean_name = validate_shop_name(str(raw_shop.get("name") or ""))
            except ValueError:
                continue
            clean_notes = validate_shop_notes(str(raw_shop.get("notes") or ""))
            raw_ship = raw_shop.get("shipping_cost_pln")
            ship_cost = 0.0
            if isinstance(raw_ship, (int, float)) and not isinstance(raw_ship, bool):
                val_ship = float(raw_ship)
                if math.isfinite(val_ship):
                    ship_cost = round(max(0.0, min(500.0, val_ship)), 2)
            raw_thr = raw_shop.get("free_shipping_threshold_pln")
            free_thr: float | None = None
            if isinstance(raw_thr, (int, float)) and not isinstance(raw_thr, bool):
                val_thr = float(raw_thr)
                if math.isfinite(val_thr) and val_thr >= 0.0:
                    free_thr = round(min(5000.0, val_thr), 2)
            cf = clean_name.casefold()
            if cf in by_name:
                sid = by_name[cf][0]
                if clean_notes:
                    self._conn.execute(
                        "UPDATE shops SET notes = ?, updated_at = ? WHERE id = ? AND profile_id = ? AND notes = ''",
                        (clean_notes, now, sid, pid),
                    )
                if ship_cost > 0.0:
                    self._conn.execute(
                        "UPDATE shops SET shipping_cost_pln = ?, updated_at = ? WHERE id = ? AND profile_id = ? AND shipping_cost_pln = 0.0",
                        (ship_cost, now, sid, pid),
                    )
                if free_thr is not None:
                    self._conn.execute(
                        "UPDATE shops SET free_shipping_threshold_pln = ?, updated_at = ? WHERE id = ? AND profile_id = ? AND free_shipping_threshold_pln IS NULL",
                        (free_thr, now, sid, pid),
                    )
            else:
                cur = self._conn.execute(
                    "INSERT INTO shops (profile_id, name, notes, shipping_cost_pln, free_shipping_threshold_pln, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (pid, clean_name, clean_notes, ship_cost, free_thr, now, now),
                )
                new_sid = int(cur.lastrowid)
                by_name[cf] = (new_sid, clean_name)

    def _import_extras_in_tx(
        self,
        sessions: Sequence[RankingSession],
        notes: Sequence[PerfumeNoteEntry],
        *,
        pid: int,
        note_session_indices: dict[int, int] | None = None,
    ) -> tuple[int, int]:
        from src.models import VALID_NOTE_ENTRY_TYPES  # noqa: PLC0415
        from src.ranking_engine import VALID_SESSION_STATUSES  # noqa: PLC0415

        now = _now_iso()
        local_ts = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%dT%H:%M:%S")
        imported_sessions = 0
        imported_notes = 0
        valid_pids = {
            int(r["id"])
            for r in self._conn.execute("SELECT id FROM perfumes WHERE profile_id = ?", (pid,)).fetchall()
        }
        existing_session_ids = {
            int(r["id"])
            for r in self._conn.execute("SELECT id FROM ranking_sessions WHERE profile_id = ?", (pid,)).fetchall()
        }
        new_session_id_by_idx: dict[int, int] = {}

        for s_idx, sess in enumerate(sessions):
            seen_item_pids: set[int] = set()
            valid_items = []
            for it in sess.items:
                item_pid = int(it.perfume_id)
                if item_pid in valid_pids and item_pid not in seen_item_pids:
                    seen_item_pids.add(item_pid)
                    valid_items.append(it)
            if len(valid_items) < 2:
                continue
            status = sess.status if sess.status in VALID_SESSION_STATUSES else "completed"
            created_at = sess.created_at or now
            completed_at = (sess.completed_at or now) if status == "completed" else ""
            group_size = max(2, min(4, int(sess.group_size or len(valid_items))))
            cur = self._conn.execute(
                "INSERT INTO ranking_sessions "
                "(profile_id, status, group_size, mode, filter_label, notes, created_at, completed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pid,
                    status,
                    group_size,
                    (sess.mode or "optimal").strip()[:40],
                    (sess.filter_label or "").strip()[:160],
                    (sess.notes or "").strip(),
                    created_at,
                    completed_at,
                ),
            )
            sid = int(cur.lastrowid or 0)
            self._validate_and_insert_session_items_in_tx(pid, sid, valid_items, validated_pids=valid_pids)
            new_session_id_by_idx[s_idx] = sid
            existing_session_ids.add(sid)
            imported_sessions += 1

        from src.models import parse_note_timestamp  # noqa: PLC0415

        idx_map = note_session_indices or {}
        w_map = getattr(self, "_pending_note_weather_by_index", None) or {}
        if w_map:
            for n_idx, note in enumerate(notes):
                if int(note.perfume_id) not in valid_pids:
                    continue
                etype = note.entry_type if note.entry_type in VALID_NOTE_ENTRY_TYPES else "note"
                content = (note.content or "").strip()
                raw_ts = (note.created_at or "").strip()
                parsed_ts = parse_note_timestamp(raw_ts) if raw_ts else None
                ts = parsed_ts.strftime("%Y-%m-%dT%H:%M:%S") if parsed_ts is not None else local_ts
                resolved_sid: int | None = None
                if n_idx in idx_map and idx_map[n_idx] in new_session_id_by_idx:
                    resolved_sid = new_session_id_by_idx[idx_map[n_idx]]
                elif note_session_indices is None and note.session_id is not None and int(note.session_id) in existing_session_ids:
                    resolved_sid = int(note.session_id)
                cur_n = self._conn.execute(
                    "INSERT INTO perfume_notes (profile_id, perfume_id, session_id, entry_type, content, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (pid, int(note.perfume_id), resolved_sid, etype, content, ts),
                )
                nid = int(cur_n.lastrowid or 0)
                imported_notes += 1
                w_data = w_map.get(n_idx)
                if nid > 0 and isinstance(w_data, dict):
                    self._conn.execute(
                        "INSERT OR REPLACE INTO wear_weather (profile_id, note_id, temp_c, humidity_pct, condition, location_name) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            pid,
                            nid,
                            float(w_data.get("temp_c") or 0.0),
                            w_data.get("humidity_pct"),
                            str(w_data.get("condition") or "")[:80],
                            str(w_data.get("location_name") or "")[:120],
                        ),
                    )
        else:
            note_rows: list[tuple[object, ...]] = []
            for n_idx, note in enumerate(notes):
                if int(note.perfume_id) not in valid_pids:
                    continue
                etype = note.entry_type if note.entry_type in VALID_NOTE_ENTRY_TYPES else "note"
                content = (note.content or "").strip()
                raw_ts = (note.created_at or "").strip()
                parsed_ts = parse_note_timestamp(raw_ts) if raw_ts else None
                ts = parsed_ts.strftime("%Y-%m-%dT%H:%M:%S") if parsed_ts is not None else local_ts
                resolved_sid = None
                if n_idx in idx_map and idx_map[n_idx] in new_session_id_by_idx:
                    resolved_sid = new_session_id_by_idx[idx_map[n_idx]]
                elif note_session_indices is None and note.session_id is not None and int(note.session_id) in existing_session_ids:
                    resolved_sid = int(note.session_id)
                note_rows.append((pid, int(note.perfume_id), resolved_sid, etype, content, ts))
            if note_rows:
                self._conn.executemany(
                    "INSERT INTO perfume_notes (profile_id, perfume_id, session_id, entry_type, content, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    note_rows,
                )
                imported_notes = len(note_rows)
        return imported_sessions, imported_notes

    def import_backup_extras(
        self,
        sessions: Sequence[RankingSession],
        notes: Sequence[PerfumeNoteEntry],
        *,
        note_session_indices: dict[int, int] | None = None,
        shops_meta: Sequence[dict[str, object]] = (),
        profile_id: int | None = None,
    ) -> tuple[int, int]:
        """Atomowo zapisuje zaimportowane sesje Areny, wpisy Dziennika (z session_id) i metadane sklepów."""
        if not sessions and not notes and not shops_meta:
            return 0, 0
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            self._import_shops_meta_in_tx(shops_meta, pid)
            return self._import_extras_in_tx(
                sessions,
                notes,
                pid=pid,
                note_session_indices=note_session_indices,
            )

    def apply_full_backup_import(
        self,
        plan: BackupImportPlan,
        *,
        raw_sessions: Sequence[object] = (),
        raw_notes: Sequence[object] = (),
        shops_meta: Sequence[dict[str, object]] = (),
        profile_id: int | None = None,
    ) -> tuple[int, int, int, int]:
        """Atomowo zapisuje perfumy, metadane sklepów, sesje Areny i wpisy Dziennika w JEDNEJ transakcji SQLite."""
        from src.backup_merge import plan_extras_import  # noqa: PLC0415

        pid = self._resolve_profile_id(profile_id)
        now = _now_iso()
        next_ranks: dict[tuple[str, int | None], int] = {}
        inserted_all: list[tuple[Perfume, Perfume, int]] = []
        staged_updates: list[tuple[Perfume, Perfume]] = []
        imp_sessions = 0
        imp_notes = 0
        self.last_import_unmatched: tuple[int, int] = (0, 0)

        with self._conn:
            self._import_shops_meta_in_tx(shops_meta, pid)
            shop_cache = self._load_shop_cache_in_tx(pid)
            inserted_all, staged_updates = self._apply_backup_plan_in_tx(
                plan, pid=pid, now=now, shop_cache=shop_cache, next_ranks=next_ranks
            )
            if raw_sessions or raw_notes:
                extras_plan = plan_extras_import(
                    raw_sessions,
                    raw_notes,
                    perfumes=self._list_perfume_refs_in_tx(pid),
                    existing_sessions=self.list_ranking_sessions(profile_id=pid),
                    existing_notes=self.list_all_perfume_notes(profile_id=pid),
                )
                self.last_import_unmatched = (
                    int(extras_plan.unmatched_sessions),
                    int(extras_plan.unmatched_notes),
                )
                self._pending_note_weather_by_index = extras_plan.note_weather_by_index
                try:
                    imp_sessions, imp_notes = self._import_extras_in_tx(
                        extras_plan.sessions_to_add,
                        extras_plan.notes_to_add,
                        pid=pid,
                        note_session_indices=extras_plan.note_session_indices,
                    )
                finally:
                    self._pending_note_weather_by_index = None

        self._commit_staged_perfumes(inserted_all)
        self._commit_staged_updates(staged_updates)
        return len(inserted_all), len(staged_updates), imp_sessions, imp_notes
