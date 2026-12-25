"""Mixin SQLite obsługujący pełne migawki i przywracanie usuniętych perfum (Undo)."""

from __future__ import annotations

import copy
import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.db_schema import iter_chunks, row_to_note, sanitize_rating, sanitize_tier, utc_now_iso
from src.models import VALID_LIST_TYPES, Perfume, PerfumeNoteEntry

_now_iso = utc_now_iso
_sanitize_rating = sanitize_rating
_sanitize_tier = sanitize_tier


@dataclass
class DeletedPerfumeSnapshot:
    """Pełny snapshot usuniętego perfuma (pozycja w rankingu, notatki, Arena, ceny oraz powiązane tabele)."""

    perfume: Perfume
    notes: list[PerfumeNoteEntry] = field(default_factory=list)
    ranking_items: list[tuple[int, int, str, int | None, str]] = field(default_factory=list)
    price_history: list[tuple[float, float, float, str]] = field(default_factory=list)
    price_alerts: list[tuple[float | None, float, int, str]] = field(default_factory=list)
    decant_offers: list[tuple[float, float, int, str, list[tuple[int, str, float, float, float, str, str, str]]]] = field(default_factory=list)
    capsule_items: list[tuple[int, str]] = field(default_factory=list)
    batch_records: list[tuple[str, str, str, str, str, str, list[tuple[str, float | None, str]]]] = field(default_factory=list)
    layering_items: list[tuple[int, int, int, str]] = field(default_factory=list)
    wear_weather: list[tuple[int, float, float | None, str, str]] = field(default_factory=list)
    tx_ids: list[int] = field(default_factory=list)
    tournament_refs: list[tuple[int, int, int, str]] = field(default_factory=list)
    tournament_champions: list[int] = field(default_factory=list)


class UndoDatabaseMixin:
    """Tworzy pełne migawki (wraz z notatkami, wpisami Areny i historią cen) i przywraca je transakcyjnie."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection
        _INSERT_SQL: str

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...
        def _get_perfumes_by_ids(self, perfume_ids: list[int], *, profile_id: int) -> dict[int, Perfume]: ...
        def _load_shop_cache_in_tx(self, pid: int) -> tuple[dict[int, str], dict[str, tuple[int, str]]]: ...
        def _resolve_shop_in_tx(self, **kwargs: object) -> tuple[int, str]: ...
        def cached_image_path_for_url(self, image_url: str) -> str: ...
        @staticmethod
        def _insert_params(perfume: Perfume) -> tuple[object, ...]: ...

    def snapshot_perfumes_for_undo(
        self,
        perfume_ids: Iterable[int],
        *,
        profile_id: int | None = None,
    ) -> list[DeletedPerfumeSnapshot]:
        """Tworzy pełny snapshot perfum wraz z ich notatkami (z session_id) i wpisami Areny przed usunięciem."""
        ids = list(dict.fromkeys(int(pid) for pid in perfume_ids))
        if not ids:
            return []
        prof_id = self._resolve_profile_id(profile_id)
        by_id = self._get_perfumes_by_ids(ids, profile_id=prof_id)
        if not by_id:
            return []

        valid_ids = [pid for pid in ids if pid in by_id]
        notes_by_pid: dict[int, list[PerfumeNoteEntry]] = {pid: [] for pid in valid_ids}
        arena_by_pid: dict[int, list[tuple[int, int, str, int | None, str]]] = {pid: [] for pid in valid_ids}
        price_hist_by_pid: dict[int, list[tuple[float, float, float, str]]] = {pid: [] for pid in valid_ids}
        alerts_by_pid: dict[int, list[tuple[float | None, float, int, str]]] = {pid: [] for pid in valid_ids}
        decant_by_pid: dict[int, list[tuple[float, float, int, str, list[tuple[int, str, float, float, float, str, str, str]]]]] = {pid: [] for pid in valid_ids}
        capsule_by_pid: dict[int, list[tuple[int, str]]] = {pid: [] for pid in valid_ids}
        batches_by_pid: dict[int, list[tuple[str, str, str, str, str, str, list[tuple[str, float | None, str]]]]] = {pid: [] for pid in valid_ids}
        layering_by_pid: dict[int, list[tuple[int, int, int, str]]] = {pid: [] for pid in valid_ids}
        weather_by_pid: dict[int, list[tuple[int, float, float | None, str, str]]] = {pid: [] for pid in valid_ids}
        tx_by_pid: dict[int, list[int]] = {pid: [] for pid in valid_ids}
        tourn_by_pid: dict[int, list[tuple[int, int, int, str]]] = {pid: [] for pid in valid_ids}
        tourn_champs_by_pid: dict[int, list[int]] = {pid: [] for pid in valid_ids}

        for chunk in iter_chunks(valid_ids):
            ph = ",".join("?" for _ in chunk)
            note_rows = self._conn.execute(
                f"SELECT id, profile_id, perfume_id, session_id, entry_type, content, created_at "
                f"FROM perfume_notes WHERE profile_id = ? AND perfume_id IN ({ph}) "
                f"ORDER BY created_at ASC, id ASC",
                [prof_id, *chunk],
            ).fetchall()
            note_idx_map: dict[int, tuple[int, int]] = {}
            for r in note_rows:
                npid = int(r["perfume_id"])
                entry = row_to_note(r)
                if entry.id is not None:
                    note_idx_map[int(entry.id)] = (npid, len(notes_by_pid[npid]))
                notes_by_pid[npid].append(entry)

            if note_idx_map:
                n_ids = list(note_idx_map.keys())
                for n_chunk in iter_chunks(n_ids):
                    nph = ",".join("?" for _ in n_chunk)
                    w_rows = self._conn.execute(
                        f"SELECT note_id, temp_c, humidity_pct, condition, location_name "
                        f"FROM wear_weather WHERE profile_id = ? AND note_id IN ({nph})",
                        [prof_id, *n_chunk],
                    ).fetchall()
                    for wr in w_rows:
                        nid = int(wr["note_id"])
                        npid, local_idx = note_idx_map[nid]
                        weather_by_pid[npid].append(
                            (
                                local_idx,
                                float(wr["temp_c"]),
                                float(wr["humidity_pct"]) if wr["humidity_pct"] is not None else None,
                                str(wr["condition"] or ""),
                                str(wr["location_name"] or ""),
                            )
                        )

            item_rows = self._conn.execute(
                f"SELECT ri.session_id, ri.perfume_id, ri.slot_index, ri.spot_label, ri.rank_place, ri.note "
                f"FROM ranking_session_items ri "
                f"JOIN ranking_sessions rs ON rs.id = ri.session_id "
                f"WHERE rs.profile_id = ? AND ri.perfume_id IN ({ph}) "
                f"ORDER BY ri.session_id ASC, ri.slot_index ASC, ri.id ASC",
                [prof_id, *chunk],
            ).fetchall()
            for ir in item_rows:
                arena_by_pid[int(ir["perfume_id"])].append(
                    (
                        int(ir["session_id"]),
                        int(ir["slot_index"]),
                        str(ir["spot_label"] or ""),
                        int(ir["rank_place"]) if ir["rank_place"] is not None else None,
                        str(ir["note"] or ""),
                    )
                )

            ph_rows = self._conn.execute(
                f"SELECT perfume_id, price_pln, volume_ml, per_100ml, recorded_at "
                f"FROM price_history WHERE profile_id = ? AND perfume_id IN ({ph}) "
                f"ORDER BY recorded_at ASC, id ASC",
                [prof_id, *chunk],
            ).fetchall()
            for phr in ph_rows:
                price_hist_by_pid[int(phr["perfume_id"])].append(
                    (
                        float(phr["price_pln"]),
                        float(phr["volume_ml"]),
                        float(phr["per_100ml"]),
                        str(phr["recorded_at"] or ""),
                    )
                )

            al_rows = self._conn.execute(
                f"SELECT perfume_id, target_per_100ml, min_drop_pct, enabled, last_triggered_at "
                f"FROM price_alerts WHERE profile_id = ? AND perfume_id IN ({ph})",
                [prof_id, *chunk],
            ).fetchall()
            for ar in al_rows:
                alerts_by_pid[int(ar["perfume_id"])].append(
                    (
                        float(ar["target_per_100ml"]) if ar["target_per_100ml"] is not None else None,
                        float(ar["min_drop_pct"]),
                        int(ar["enabled"]),
                        str(ar["last_triggered_at"] or ""),
                    )
                )

            off_rows = self._conn.execute(
                f"SELECT id, perfume_id, price_per_ml, keep_ml, active, note "
                f"FROM decant_offers WHERE profile_id = ? AND perfume_id IN ({ph})",
                [prof_id, *chunk],
            ).fetchall()
            for off in off_rows:
                res_rows = self._conn.execute(
                    "SELECT id, buyer_name, volume_ml, glass_cost_pln, total_pln, status, note, created_at "
                    "FROM decant_reservations WHERE profile_id = ? AND offer_id = ? ORDER BY id ASC",
                    (prof_id, int(off["id"])),
                ).fetchall()
                res_list = [
                    (
                        int(rr["id"]),
                        str(rr["buyer_name"] or ""),
                        float(rr["volume_ml"]),
                        float(rr["glass_cost_pln"]),
                        float(rr["total_pln"]),
                        str(rr["status"] or "reserved"),
                        str(rr["note"] or ""),
                        str(rr["created_at"] or ""),
                    )
                    for rr in res_rows
                ]
                decant_by_pid[int(off["perfume_id"])].append(
                    (float(off["price_per_ml"]), float(off["keep_ml"]), int(off["active"]), str(off["note"] or ""), res_list)
                )

            cap_rows = self._conn.execute(
                f"SELECT ci.capsule_id, ci.perfume_id, ci.role_label "
                f"FROM capsule_items ci JOIN capsules c ON c.id = ci.capsule_id "
                f"WHERE c.profile_id = ? AND ci.perfume_id IN ({ph})",
                [prof_id, *chunk],
            ).fetchall()
            for cr in cap_rows:
                capsule_by_pid[int(cr["perfume_id"])].append((int(cr["capsule_id"]), str(cr["role_label"] or "")))

            b_rows = self._conn.execute(
                f"SELECT id, perfume_id, batch_code, produced_date, opened_date, status, notes, created_at "
                f"FROM batch_records WHERE profile_id = ? AND perfume_id IN ({ph}) ORDER BY id ASC",
                [prof_id, *chunk],
            ).fetchall()
            for br in b_rows:
                ml_rows = self._conn.execute(
                    "SELECT logged_at, longevity_hours, scent_note FROM maceration_logs "
                    "WHERE profile_id = ? AND batch_id = ? ORDER BY id ASC",
                    (prof_id, int(br["id"])),
                ).fetchall()
                ml_list = [
                    (
                        str(mr["logged_at"] or ""),
                        float(mr["longevity_hours"]) if mr["longevity_hours"] is not None else None,
                        str(mr["scent_note"] or ""),
                    )
                    for mr in ml_rows
                ]
                batches_by_pid[int(br["perfume_id"])].append(
                    (
                        str(br["batch_code"] or ""),
                        str(br["produced_date"] or ""),
                        str(br["opened_date"] or ""),
                        str(br["status"] or "resting"),
                        str(br["notes"] or ""),
                        str(br["created_at"] or ""),
                        ml_list,
                    )
                )

            lay_rows = self._conn.execute(
                f"SELECT li.recipe_id, li.perfume_id, li.layer_order, li.sprays, li.zone_label "
                f"FROM layering_recipe_items li JOIN layering_recipes lr ON lr.id = li.recipe_id "
                f"WHERE lr.profile_id = ? AND li.perfume_id IN ({ph})",
                [prof_id, *chunk],
            ).fetchall()
            for lr in lay_rows:
                layering_by_pid[int(lr["perfume_id"])].append(
                    (int(lr["recipe_id"]), int(lr["layer_order"]), int(lr["sprays"]), str(lr["zone_label"] or ""))
                )

            tx_rows = self._conn.execute(
                f"SELECT id, perfume_id FROM transactions WHERE profile_id = ? AND perfume_id IN ({ph})",
                [prof_id, *chunk],
            ).fetchall()
            for tr in tx_rows:
                tx_by_pid[int(tr["perfume_id"])].append(int(tr["id"]))

            for col_name in ("perfume_a_id", "perfume_b_id", "winner_id"):
                tm_rows = self._conn.execute(
                    f"SELECT tm.tournament_id, tm.round_index, tm.match_index, tm.{col_name} AS ref_pid "
                    f"FROM tournament_matches tm "
                    f"JOIN tournaments t ON t.id = tm.tournament_id "
                    f"WHERE t.profile_id = ? AND tm.{col_name} IN ({ph})",
                    [prof_id, *chunk],
                ).fetchall()
                for tmr in tm_rows:
                    tourn_by_pid[int(tmr["ref_pid"])].append(
                        (int(tmr["tournament_id"]), int(tmr["round_index"]), int(tmr["match_index"]), col_name)
                    )

            tc_rows = self._conn.execute(
                f"SELECT id, champion_id FROM tournaments WHERE profile_id = ? AND champion_id IN ({ph})",
                [prof_id, *chunk],
            ).fetchall()
            for tcr in tc_rows:
                tourn_champs_by_pid[int(tcr["champion_id"])].append(int(tcr["id"]))

        snapshots = [
            DeletedPerfumeSnapshot(
                perfume=copy.deepcopy(by_id[pid]),
                notes=notes_by_pid[pid],
                ranking_items=arena_by_pid[pid],
                price_history=price_hist_by_pid[pid],
                price_alerts=alerts_by_pid[pid],
                decant_offers=decant_by_pid[pid],
                capsule_items=capsule_by_pid[pid],
                batch_records=batches_by_pid[pid],
                layering_items=layering_by_pid[pid],
                wear_weather=weather_by_pid[pid],
                tx_ids=tx_by_pid[pid],
                tournament_refs=tourn_by_pid[pid],
                tournament_champions=tourn_champs_by_pid[pid],
            )
            for pid in valid_ids
        ]
        snapshots.sort(key=lambda s: (s.perfume.list_type, s.perfume.shop_id or 0, s.perfume.rank_position))
        return snapshots

    def restore_deleted_snapshots(
        self,
        snapshots: Sequence[DeletedPerfumeSnapshot],
        *,
        profile_id: int | None = None,
    ) -> list[Perfume]:
        """Atomowo przywraca usunięte perfumy na pierwotne pozycje w O(N+K), odtwarza notatki, Arenę i wykluczenia."""
        if not snapshots:
            return []
        prof_id = self._resolve_profile_id(profile_id)
        now = _now_iso()
        ordered = sorted(
            snapshots,
            key=lambda s: (s.perfume.list_type, s.perfume.shop_id or 0, s.perfume.rank_position),
        )
        # Rozwiąż ścieżki cache przed otwarciem transakcji zapisu (brak dyskowego stat() w trakcie locka SQLite)
        pre_cached_paths: dict[int, str] = {}
        for idx, snap in enumerate(ordered):
            if not snap.perfume.image_local_path and snap.perfume.image_url:
                pre_cached_paths[idx] = self.cached_image_path_for_url(snap.perfume.image_url)

        restored_pairs: list[tuple[Perfume, int]] = []
        id_remap: dict[int, int] = {}

        with self._conn:
            shop_cache = self._load_shop_cache_in_tx(prof_id)
            existing_session_ids = {
                int(r["id"])
                for r in self._conn.execute(
                    "SELECT id FROM ranking_sessions WHERE profile_id = ?",
                    (prof_id,),
                ).fetchall()
            }
            existing_capsule_ids = {
                int(r["id"])
                for r in self._conn.execute("SELECT id FROM capsules WHERE profile_id = ?", (prof_id,)).fetchall()
            }
            existing_recipe_ids = {
                int(r["id"])
                for r in self._conn.execute("SELECT id FROM layering_recipes WHERE profile_id = ?", (prof_id,)).fetchall()
            }

            bucket_snaps: dict[tuple[str, int | None], list[tuple[DeletedPerfumeSnapshot, Perfume]]] = {}
            for idx, snap in enumerate(ordered):
                p = copy.deepcopy(snap.perfume)
                p.id = None
                p.profile_id = prof_id
                if not p.created_at:
                    p.created_at = now
                p.updated_at = now
                p.tier = _sanitize_tier(p.tier)
                p.user_rating = _sanitize_rating(p.user_rating)
                if p.list_type not in VALID_LIST_TYPES:
                    p.list_type = "owned"
                if p.list_type == "shop":
                    resolved_sid, resolved_sname = self._resolve_shop_in_tx(
                        pid=prof_id,
                        explicit_shop_id=p.shop_id if (p.shop_id is not None and p.shop_id in shop_cache[0]) else None,
                        perfume_shop_id=p.shop_id,
                        perfume_shop_name=p.shop_name,
                        shop_cache=shop_cache,
                    )
                    p.shop_id = resolved_sid
                    p.shop_name = resolved_sname
                else:
                    p.shop_id = None
                    p.shop_name = ""
                if not p.image_local_path and idx in pre_cached_paths:
                    p.image_local_path = pre_cached_paths[idx]
                bucket_key = (p.list_type, p.shop_id if p.list_type == "shop" else None)
                bucket_snaps.setdefault(bucket_key, []).append((snap, p))

            for (lt, bucket_shop), entries in bucket_snaps.items():
                if lt == "shop" and bucket_shop is not None:
                    ex_rows = self._conn.execute(
                        "SELECT id, rank_position FROM perfumes WHERE profile_id = ? AND list_type = 'shop' AND shop_id = ? "
                        "ORDER BY rank_position ASC, id ASC",
                        (prof_id, bucket_shop),
                    ).fetchall()
                else:
                    ex_rows = self._conn.execute(
                        "SELECT id, rank_position FROM perfumes WHERE profile_id = ? AND list_type = ? "
                        "ORDER BY rank_position ASC, id ASC",
                        (prof_id, lt),
                    ).fetchall()

                merged_slots: list[tuple[str, int, int]] = [
                    ("existing", int(r["id"]), int(r["rank_position"])) for r in ex_rows
                ]
                for local_idx, (snap, _p) in enumerate(entries):
                    pos = max(0, min(int(snap.perfume.rank_position), len(merged_slots)))
                    merged_slots.insert(pos, ("new", local_idx, pos))

                new_pos_by_local: dict[int, int] = {}
                existing_rank_updates: list[tuple[int, int, int]] = []
                for final_pos, (kind, ref_id, old_rank) in enumerate(merged_slots):
                    if kind == "new":
                        new_pos_by_local[ref_id] = final_pos
                    elif old_rank != final_pos:
                        existing_rank_updates.append((final_pos, ref_id, prof_id))

                if existing_rank_updates:
                    self._conn.executemany(
                        "UPDATE perfumes SET rank_position = ? WHERE id = ? AND profile_id = ?",
                        existing_rank_updates,
                    )

                for local_idx, (snap, p) in enumerate(entries):
                    p.rank_position = new_pos_by_local[local_idx]
                    cur = self._conn.execute(self._INSERT_SQL, self._insert_params(p))
                    new_pid = int(cur.lastrowid or 0)
                    restored_pairs.append((p, new_pid))
                    if snap.perfume.id is not None:
                        id_remap[int(snap.perfume.id)] = new_pid

                    if snap.notes:
                        if snap.wear_weather:
                            new_note_ids: list[int] = []
                            for n in snap.notes:
                                ncur = self._conn.execute(
                                    "INSERT INTO perfume_notes (profile_id, perfume_id, session_id, entry_type, content, created_at) "
                                    "VALUES (?, ?, ?, ?, ?, ?)",
                                    (
                                        prof_id,
                                        new_pid,
                                        n.session_id if (n.session_id is not None and n.session_id in existing_session_ids) else None,
                                        n.entry_type,
                                        n.content,
                                        n.created_at,
                                    ),
                                )
                                new_note_ids.append(int(ncur.lastrowid or 0))
                            w_to_insert = [
                                (prof_id, new_note_ids[lidx], temp_c, hum, cond, loc)
                                for lidx, temp_c, hum, cond, loc in snap.wear_weather
                                if 0 <= lidx < len(new_note_ids) and new_note_ids[lidx] > 0
                            ]
                            if w_to_insert:
                                self._conn.executemany(
                                    "INSERT OR IGNORE INTO wear_weather (profile_id, note_id, temp_c, humidity_pct, condition, location_name) "
                                    "VALUES (?, ?, ?, ?, ?, ?)",
                                    w_to_insert,
                                )
                        else:
                            self._conn.executemany(
                                "INSERT INTO perfume_notes (profile_id, perfume_id, session_id, entry_type, content, created_at) "
                                "VALUES (?, ?, ?, ?, ?, ?)",
                                [
                                    (
                                        prof_id,
                                        new_pid,
                                        n.session_id if (n.session_id is not None and n.session_id in existing_session_ids) else None,
                                        n.entry_type,
                                        n.content,
                                        n.created_at,
                                    )
                                    for n in snap.notes
                                ],
                            )

                    valid_arena = [
                        (sid, new_pid, slot_idx, spot_lbl, rank_pl, note_txt)
                        for sid, slot_idx, spot_lbl, rank_pl, note_txt in snap.ranking_items
                        if sid in existing_session_ids
                    ]
                    if valid_arena:
                        self._conn.executemany(
                            "INSERT INTO ranking_session_items "
                            "(session_id, perfume_id, slot_index, spot_label, rank_place, note) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            valid_arena,
                        )

                    if snap.price_history:
                        self._conn.executemany(
                            "INSERT INTO price_history "
                            "(profile_id, perfume_id, price_pln, volume_ml, per_100ml, recorded_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            [
                                (prof_id, new_pid, pr_pln, vol_ml, per100, rec_at)
                                for pr_pln, vol_ml, per100, rec_at in snap.price_history
                            ],
                        )

                    if snap.price_alerts:
                        self._conn.executemany(
                            "INSERT OR IGNORE INTO price_alerts "
                            "(profile_id, perfume_id, target_per_100ml, min_drop_pct, enabled, last_triggered_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            [
                                (prof_id, new_pid, tgt, drop_pct, en, last_t)
                                for tgt, drop_pct, en, last_t in snap.price_alerts
                            ],
                        )

                    for ppm, keep_ml, active, note_txt, res_list in snap.decant_offers:
                        ocur = self._conn.execute(
                            "INSERT OR IGNORE INTO decant_offers (profile_id, perfume_id, price_per_ml, keep_ml, active, note) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (prof_id, new_pid, ppm, keep_ml, active, note_txt),
                        )
                        new_oid = int(ocur.lastrowid or 0)
                        if new_oid > 0 and res_list:
                            for old_rid, buyer, vol, glass, total, st, rnote, cat in res_list:
                                rcur = self._conn.execute(
                                    "INSERT INTO decant_reservations "
                                    "(profile_id, offer_id, buyer_name, volume_ml, glass_cost_pln, total_pln, status, note, created_at) "
                                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                    (prof_id, new_oid, buyer, vol, glass, total, st, rnote, cat),
                                )
                                new_rid = int(rcur.lastrowid or 0)
                                if old_rid > 0 and new_rid > 0 and old_rid != new_rid:
                                    old_tok = f"[rez#{old_rid}]"
                                    new_tok = f"[rez#{new_rid}]"
                                    self._conn.execute(
                                        "UPDATE transactions SET tracking_note = REPLACE(tracking_note, ?, ?) "
                                        "WHERE profile_id = ? AND tx_type = 'sell' AND INSTR(tracking_note, ?) > 0",
                                        (old_tok, new_tok, prof_id, old_tok),
                                    )

                    valid_caps = [
                        (cid, new_pid, role) for cid, role in snap.capsule_items if cid in existing_capsule_ids
                    ]
                    if valid_caps:
                        self._conn.executemany(
                            "INSERT OR IGNORE INTO capsule_items (capsule_id, perfume_id, role_label) VALUES (?, ?, ?)",
                            valid_caps,
                        )

                    for bcode, pdate, odate, bstatus, bnotes, bcat, ml_list in snap.batch_records:
                        bcur = self._conn.execute(
                            "INSERT INTO batch_records "
                            "(profile_id, perfume_id, batch_code, produced_date, opened_date, status, notes, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (prof_id, new_pid, bcode, pdate, odate, bstatus, bnotes, bcat),
                        )
                        new_bid = int(bcur.lastrowid or 0)
                        if new_bid > 0 and ml_list:
                            self._conn.executemany(
                                "INSERT INTO maceration_logs (profile_id, batch_id, logged_at, longevity_hours, scent_note) "
                                "VALUES (?, ?, ?, ?, ?)",
                                [(prof_id, new_bid, ldt, lon_h, snote) for ldt, lon_h, snote in ml_list],
                            )

                    valid_lay = [
                        (rid, new_pid, lord, spr, zlbl)
                        for rid, lord, spr, zlbl in snap.layering_items
                        if rid in existing_recipe_ids
                    ]
                    if valid_lay:
                        self._conn.executemany(
                            "INSERT INTO layering_recipe_items (recipe_id, perfume_id, layer_order, sprays, zone_label) "
                            "VALUES (?, ?, ?, ?, ?)",
                            valid_lay,
                        )

                    if snap.tx_ids:
                        self._conn.executemany(
                            "UPDATE transactions SET perfume_id = ? WHERE id = ? AND profile_id = ? AND perfume_id IS NULL",
                            [(new_pid, tx_id, prof_id) for tx_id in snap.tx_ids],
                        )

                    for tid, r_idx, m_idx, col_name in snap.tournament_refs:
                        if col_name in ("perfume_a_id", "perfume_b_id", "winner_id"):
                            self._conn.execute(
                                f"UPDATE tournament_matches SET {col_name} = ? "
                                f"WHERE tournament_id = ? AND round_index = ? AND match_index = ? AND {col_name} IS NULL",
                                (new_pid, tid, r_idx, m_idx),
                            )

                    for champ_tid in snap.tournament_champions:
                        self._conn.execute(
                            "UPDATE tournaments SET champion_id = ? WHERE id = ? AND profile_id = ? AND champion_id IS NULL",
                            (new_pid, champ_tid, prof_id),
                        )

            # Przemapuj wykluczenia Areny (ranking_excluded_ids_{prof_id}) ze starego ID na nowe ID
            if id_remap:
                ex_key = f"ranking_excluded_ids_{prof_id}"
                ex_row = self._conn.execute("SELECT value FROM app_settings WHERE key = ?", (ex_key,)).fetchone()
                if ex_row and ex_row["value"]:
                    try:
                        ex_arr = json.loads(str(ex_row["value"]))
                    except (json.JSONDecodeError, TypeError):
                        ex_arr = []
                    if isinstance(ex_arr, list):
                        old_ids = {
                            int(x) for x in ex_arr if isinstance(x, (int, str)) and str(x).isascii() and str(x).isdigit()
                        }
                        if old_ids & id_remap.keys():
                            updated_ids = sorted({id_remap.get(x, x) for x in old_ids})
                            self._conn.execute(
                                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                                (ex_key, json.dumps(updated_ids)),
                            )

        restored: list[Perfume] = []
        for p, new_pid in restored_pairs:
            p.id = new_pid
            restored.append(p)
        return restored
