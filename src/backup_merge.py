"""Czysta logika bezpiecznego scalania danych po wzbogacaniu w tle i imporcie kopii JSON."""

from __future__ import annotations

import copy
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume
from src.models import (
    DEFAULT_SHOP_NAME,
    PARFUMO_METRIC_ATTRS,
    PERFUMEHUB_METRIC_ATTRS,
    VALID_LIST_TYPES,
    VALID_NOTE_ENTRY_TYPES,
    Perfume,
    PerfumeNoteEntry,
)
from src.models import (
    _safe_int as _model_safe_int,
)
from src.ranking_engine import VALID_SESSION_STATUSES, RankingSession, RankingSessionItem

if TYPE_CHECKING:
    from src.database import PerfumeDatabase

_PARFUMO_VOTE_ATTRS: frozenset[str] = frozenset(
    {"parfumo_scent_votes", "parfumo_longevity_votes", "parfumo_sillage_votes"}
)
_VALID_STRATEGIES: frozenset[str] = frozenset({"skip", "overwrite", "copy"})


def is_custom_cover_path(path_str: str) -> bool:
    """Rozpoznaje własną okładkę wgraną przez użytkownika (plik bottle_custom_*)."""
    if not path_str:
        return False
    base = os.path.basename(path_str.replace("\\", "/")).lower()
    return base.startswith("bottle_custom_")


def merge_worker_result(
    worker_copy: Perfume,
    fresh_db: Perfume,
    *,
    fetched_sources: set[str] | None = None,
    cleared_sources: set[str] | None = None,
    manual_source: str | None = None,
    initial_urls: dict[str, str] | None = None,
) -> Perfume:
    """Bezpiecznie scala wynik z wątku roboczego ze świeżym rekordem z bazy SQLite.

    Zasady:
    - Pola edytowane przez użytkownika (nazwa, notatki, ocena, tier, tagi, pojemność, forma,
      pozycja w rankingu, lista, data utworzenia) ZAWSZE wygrywają ze starą kopią workera
      (również gdy użytkownik wyczyścił pole do pustego tekstu!).
    - Ręcznie edytowane metryki Parfumo są nadpisywane TYLKO wtedy, gdy źródło 'Parfumo'
      faktycznie zwróciło świeże dane w tym uruchomieniu.
    - Jeśli w trakcie trwania kolejki użytkownik zmienił lub wyczyścił link Fragrantica / Parfumo,
      stary job nie nadpisuje świeżej zmiany użytkownika.
    """
    worker_copy.profile_id = fresh_db.profile_id
    worker_copy.name = fresh_db.name
    worker_copy.user_notes = fresh_db.user_notes
    worker_copy.user_rating = fresh_db.user_rating
    worker_copy.tier = fresh_db.tier
    worker_copy.user_tags = list(fresh_db.user_tags)
    worker_copy.rank_position = fresh_db.rank_position
    worker_copy.list_type = fresh_db.list_type
    worker_copy.shop_id = fresh_db.shop_id
    worker_copy.shop_name = fresh_db.shop_name
    worker_copy.volume = fresh_db.volume
    worker_copy.item_kind = fresh_db.item_kind
    worker_copy.price = fresh_db.price
    worker_copy.remaining_pct = fresh_db.remaining_pct
    worker_copy.created_at = fresh_db.created_at or worker_copy.created_at

    # Ochrona przed nadpisaniem linku PerfumeHub zmienionego lub wyczyszczonego w trakcie kolejki
    ph_changed_in_db = False
    if manual_source != "perfumehub":
        if initial_urls is not None:
            if fresh_db.perfumehub_url != initial_urls.get("perfumehub_url", ""):
                worker_copy.perfumehub_url = fresh_db.perfumehub_url
                ph_changed_in_db = True
        elif fresh_db.perfumehub_url and not worker_copy.perfumehub_url:
            worker_copy.perfumehub_url = fresh_db.perfumehub_url

    # Ochrona przed nadpisaniem linku Parfumo zmienionego lub wyczyszczonego w trakcie kolejki
    parfumo_changed_in_db = False
    if manual_source != "parfumo":
        if initial_urls is not None:
            if fresh_db.parfumo_url != initial_urls.get("parfumo_url", ""):
                worker_copy.parfumo_url = fresh_db.parfumo_url
                parfumo_changed_in_db = True
        elif fresh_db.parfumo_url and not worker_copy.parfumo_url:
            worker_copy.parfumo_url = fresh_db.parfumo_url

    # Ochrona przed nadpisaniem linku Scento zmienionego lub wyczyszczonego w trakcie kolejki
    scento_changed_in_db = False
    if manual_source != "scento":
        if initial_urls is not None:
            if fresh_db.scento_url != initial_urls.get("scento_url", ""):
                worker_copy.scento_url = fresh_db.scento_url
                scento_changed_in_db = True
        elif fresh_db.scento_url and not worker_copy.scento_url:
            worker_copy.scento_url = fresh_db.scento_url
    if scento_changed_in_db:
        if "Scento" in fresh_db.enrichment_sources and "Scento" not in worker_copy.enrichment_sources:
            worker_copy.enrichment_sources.append("Scento")
        elif "Scento" not in fresh_db.enrichment_sources:
            worker_copy.enrichment_sources = [s for s in worker_copy.enrichment_sources if s != "Scento"]

    # Ochrona przed nadpisaniem linków Fragrantica zmienionych lub wyczyszczonych w trakcie kolejki
    if manual_source != "fragrantica" and initial_urls is not None:
        frag_changed_in_db = (
            fresh_db.fragrantica_url != initial_urls.get("fragrantica_url", "")
            or fresh_db.fragrantica_en_url != initial_urls.get("fragrantica_en_url", "")
        )
        if frag_changed_in_db:
            worker_copy.fragrantica_url = fresh_db.fragrantica_url
            worker_copy.fragrantica_en_url = fresh_db.fragrantica_en_url
            worker_copy.brand = fresh_db.brand
            worker_copy.official_name = fresh_db.official_name
            worker_copy.release_year = fresh_db.release_year
            worker_copy.gender = fresh_db.gender
            worker_copy.concentration = fresh_db.concentration
            worker_copy.perfumer = fresh_db.perfumer
            worker_copy.family = fresh_db.family
            worker_copy.subfamily = fresh_db.subfamily
            worker_copy.description = fresh_db.description
            worker_copy.character_words = list(fresh_db.character_words)
            worker_copy.signature_materials = list(fresh_db.signature_materials)
            worker_copy.similar_perfumes = list(fresh_db.similar_perfumes)
            worker_copy.accords = list(fresh_db.accords)
            worker_copy.notes = fresh_db.notes
            worker_copy.image_url = fresh_db.image_url
            worker_copy.image_local_path = fresh_db.image_local_path
            worker_copy.metrics.fragrantica_rating = fresh_db.metrics.fragrantica_rating
            worker_copy.metrics.fragrantica_votes = fresh_db.metrics.fragrantica_votes
            worker_copy.metrics.longevity_score_5 = fresh_db.metrics.longevity_score_5
            worker_copy.metrics.sillage_score_5 = fresh_db.metrics.sillage_score_5
            worker_copy.metrics.seasons = dict(fresh_db.metrics.seasons)
            worker_copy.metrics.time_of_day = dict(fresh_db.metrics.time_of_day)
            worker_copy.metrics.gender_votes = dict(fresh_db.metrics.gender_votes)
            fresh_frag_sources = [s for s in fresh_db.enrichment_sources if s.startswith("Fragrantica")]
            worker_copy.enrichment_sources = [
                s for s in worker_copy.enrichment_sources if not s.startswith("Fragrantica")
            ]
            for fs in fresh_frag_sources:
                if fs not in worker_copy.enrichment_sources:
                    worker_copy.enrichment_sources.append(fs)

    # Własna okładka wgrana przez użytkownika (bottle_custom_*) nigdy nie może zostać nadpisana przez worker
    if is_custom_cover_path(fresh_db.image_local_path):
        worker_copy.image_local_path = fresh_db.image_local_path

    cleared = set(cleared_sources or ())
    parfumo_cleared = "Parfumo" in cleared
    parfumo_freshly_fetched = bool(fetched_sources and "Parfumo" in fetched_sources) and not parfumo_changed_in_db
    if parfumo_cleared and not parfumo_changed_in_db:
        worker_copy.enrichment_sources = [s for s in worker_copy.enrichment_sources if s != "Parfumo"]
    elif not parfumo_freshly_fetched:
        for attr in PARFUMO_METRIC_ATTRS:
            setattr(worker_copy.metrics, attr, getattr(fresh_db.metrics, attr))
        if "Parfumo" in fresh_db.enrichment_sources and "Parfumo" not in worker_copy.enrichment_sources:
            worker_copy.enrichment_sources.append("Parfumo")
        elif parfumo_changed_in_db and "Parfumo" not in fresh_db.enrichment_sources:
            worker_copy.enrichment_sources = [s for s in worker_copy.enrichment_sources if s != "Parfumo"]
    else:
        for attr in PARFUMO_METRIC_ATTRS:
            w_val = getattr(worker_copy.metrics, attr)
            f_val = getattr(fresh_db.metrics, attr)
            if attr in _PARFUMO_VOTE_ATTRS:
                if (w_val or 0) <= 0 and (f_val or 0) > 0:
                    setattr(worker_copy.metrics, attr, f_val)
            elif w_val is None and f_val is not None:
                setattr(worker_copy.metrics, attr, f_val)

    ph_cleared = "PerfumeHub" in cleared
    ph_freshly_fetched = bool(fetched_sources and "PerfumeHub" in fetched_sources) and not ph_changed_in_db
    if ph_cleared and not ph_changed_in_db:
        worker_copy.enrichment_sources = [s for s in worker_copy.enrichment_sources if s != "PerfumeHub"]
    elif not ph_freshly_fetched:
        for attr in PERFUMEHUB_METRIC_ATTRS:
            val = getattr(fresh_db.metrics, attr)
            setattr(worker_copy.metrics, attr, list(val) if isinstance(val, list) else val)
        if "PerfumeHub" in fresh_db.enrichment_sources and "PerfumeHub" not in worker_copy.enrichment_sources:
            worker_copy.enrichment_sources.append("PerfumeHub")
        elif ph_changed_in_db and "PerfumeHub" not in fresh_db.enrichment_sources:
            worker_copy.enrichment_sources = [s for s in worker_copy.enrichment_sources if s != "PerfumeHub"]

    # Uzgodnij enrichment_status po scaleniu źródeł z bazy (nie zostawiaj 'error'/'not_found' gdy mamy ważne źródła)
    if worker_copy.enrichment_status in ("error", "not_found", "pending"):
        has_any_link = bool(
            worker_copy.fragrantica_url
            or worker_copy.fragrantica_en_url
            or worker_copy.parfumo_url
            or worker_copy.scento_url
            or worker_copy.perfumehub_url
        )
        if worker_copy.enrichment_sources:
            worker_copy.enrichment_status = "done"
            worker_copy.enrichment_error = ""
        elif has_any_link and worker_copy.enrichment_status != "error":
            worker_copy.enrichment_status = "partial"

    return worker_copy


@dataclass
class BackupImportPlan:
    to_add: list[Perfume]
    to_update: list[Perfume]
    skipped: int
    preserve_rank: bool
    preserve_owned_rank: bool = False
    preserve_wishlist_rank: bool = False
    preserve_shop_rank: bool = False
    preserve_shop_ranks: dict[str, bool] = field(default_factory=dict)


def _shop_bucket_key(shop_name: str, default_shop_name: str = DEFAULT_SHOP_NAME) -> str:
    return " ".join((shop_name or default_shop_name or DEFAULT_SHOP_NAME).strip().split()).casefold()


def _find_best_backup_match(perfume: Perfume, idx: PerfumeMatchIndex) -> tuple[int | None, str, float, str] | None:
    best: tuple[int | None, str, float, str] | None = None
    candidates = candidate_names_for_perfume(perfume) or [perfume.display_title]
    for cand in candidates:
        hit = idx.find_match_with_id(cand, mode="smart")
        if hit is None:
            continue
        if best is None or hit[2] > best[2]:
            best = hit
            if hit[2] >= 1.0:
                break
    return best


def plan_backup_import(
    incoming: list[Perfume],
    existing_owned: list[Perfume],
    existing_wishlist: list[Perfume],
    *,
    existing_shop: Sequence[Perfume] = (),
    default_shop_name: str = "",
    strategy: str = "skip",
) -> BackupImportPlan:
    """Przygotowuje bezduplikatowy plan importu JSON z dopasowaniem po ID i izolacją per sklep."""
    if strategy not in _VALID_STRATEGIES:
        raise ValueError(f"Nieprawidłowa strategia importu: {strategy!r} (dozwolone: skip, overwrite, copy)")
    shop_list = list(existing_shop)
    existing_by_id: dict[int, Perfume] = {
        int(p.id): p for p in (*existing_owned, *existing_wishlist, *shop_list) if p.id is not None
    }
    owned_idx = PerfumeMatchIndex(existing_owned)
    wishlist_idx = PerfumeMatchIndex(existing_wishlist)

    effective_default_shop = default_shop_name.strip() or DEFAULT_SHOP_NAME
    existing_by_shop_bucket: dict[str, list[Perfume]] = {}
    for sp in shop_list:
        bucket = _shop_bucket_key(sp.shop_name, effective_default_shop)
        existing_by_shop_bucket.setdefault(bucket, []).append(sp)
    shop_indexes: dict[str, PerfumeMatchIndex] = {
        bucket: PerfumeMatchIndex(items) for bucket, items in existing_by_shop_bucket.items()
    }

    preserve_owned = len(existing_owned) == 0
    preserve_wishlist = len(existing_wishlist) == 0
    preserve_shop = len(shop_list) == 0
    preserve_rank = preserve_owned and preserve_wishlist and preserve_shop
    preserve_shop_ranks: dict[str, bool] = {}

    to_add: list[Perfume] = []
    to_update: list[Perfume] = []
    updated_ids: set[int] = set()
    skipped = 0

    for raw_p in sorted(incoming, key=lambda x: x.rank_position):
        p = copy.deepcopy(raw_p)
        p.id = None
        p.shop_id = None
        lt = p.list_type if p.list_type in VALID_LIST_TYPES else "owned"
        p.list_type = lt
        if lt == "shop":
            if not p.shop_name and default_shop_name:
                p.shop_name = default_shop_name
            elif not p.shop_name and shop_list:
                # Uzgodnij kubełek z _resolve_shop_in_tx: bezimienna pozycja trafia do pierwszego istniejącego sklepu
                p.shop_name = shop_list[0].shop_name or effective_default_shop
            bucket = _shop_bucket_key(p.shop_name, effective_default_shop)
            if bucket not in preserve_shop_ranks:
                preserve_shop_ranks[bucket] = len(existing_by_shop_bucket.get(bucket, ())) == 0
            idx_for_list = shop_indexes.setdefault(bucket, PerfumeMatchIndex())
        elif lt == "wishlist":
            idx_for_list = wishlist_idx
        else:
            idx_for_list = owned_idx

        hit = _find_best_backup_match(p, idx_for_list) if strategy != "copy" else None

        if hit is not None:
            matched_id, _disp, _sim, _reason = hit
            if strategy == "skip":
                skipped += 1
                continue
            if strategy == "overwrite":
                if matched_id is not None and matched_id in existing_by_id and matched_id not in updated_ids:
                    existing_match = existing_by_id[matched_id]
                    p.id = existing_match.id
                    p.profile_id = existing_match.profile_id
                    p.shop_id = existing_match.shop_id
                    if existing_match.shop_name:
                        p.shop_name = existing_match.shop_name
                    p.rank_position = existing_match.rank_position
                    p.created_at = existing_match.created_at
                    if is_custom_cover_path(existing_match.image_local_path) or (
                        not p.image_local_path and existing_match.image_local_path and (not p.image_url or p.image_url == existing_match.image_url)
                    ):
                        p.image_local_path = existing_match.image_local_path
                    # Nie zeruj pustymi/nieobecnymi polami z okrojonego pliku JSON danych użytkownika
                    if not (p.user_notes or "").strip() and (existing_match.user_notes or "").strip():
                        p.user_notes = existing_match.user_notes
                    if (p.user_rating or 0.0) <= 0 and (existing_match.user_rating or 0.0) > 0:
                        p.user_rating = existing_match.user_rating
                    if not p.tier and existing_match.tier:
                        p.tier = existing_match.tier
                    if not p.user_tags and existing_match.user_tags:
                        p.user_tags = list(existing_match.user_tags)
                    if not p.volume and existing_match.volume:
                        p.volume = existing_match.volume
                    if not p.item_kind and existing_match.item_kind:
                        p.item_kind = existing_match.item_kind
                    if not p.price and existing_match.price:
                        p.price = existing_match.price
                    if p.remaining_pct is None and existing_match.remaining_pct is not None:
                        p.remaining_pct = existing_match.remaining_pct
                    updated_ids.add(matched_id)
                    to_update.append(p)
                else:
                    # Duplikat pozycji już zakolejkowanej do dodania lub nadpisania z tego samego pliku JSON
                    skipped += 1
                continue

        to_add.append(p)
        if strategy != "copy":
            idx_for_list.add(p.display_title, candidate_names_for_perfume(p), perfume_id=None)

    return BackupImportPlan(
        to_add=to_add,
        to_update=to_update,
        skipped=skipped,
        preserve_rank=preserve_rank,
        preserve_owned_rank=preserve_owned,
        preserve_wishlist_rank=preserve_wishlist,
        preserve_shop_rank=preserve_shop,
        preserve_shop_ranks=preserve_shop_ranks,
    )


@dataclass
class ExtrasImportPlan:
    """Plan bezduplikatowego importu sesji Areny i notatek Dziennika z kopii JSON."""

    sessions_to_add: list[RankingSession] = field(default_factory=list)
    notes_to_add: list[PerfumeNoteEntry] = field(default_factory=list)
    # Mapa: indeks w notes_to_add -> indeks nowo dodawanej sesji w sessions_to_add (odtwarza session_id)
    note_session_indices: dict[int, int] = field(default_factory=dict)
    # Mapa: indeks w notes_to_add -> słownik pogody (opcjonalne pole weather z kopii JSON)
    note_weather_by_index: dict[int, dict[str, object]] = field(default_factory=dict)
    unmatched_sessions: int = 0
    unmatched_notes: int = 0


def _safe_int(val: object, default: int) -> int:
    return _model_safe_int(val, default)


def _session_signature(
    status: str,
    created_at: str,
    completed_at: str,
    items_seq: Sequence[RankingSessionItem],
) -> tuple[str, str, str, tuple[tuple[int, int | None, str], ...]]:
    item_sig = tuple(
        sorted(
            ((int(it.perfume_id), it.rank_place, (it.spot_label or "").strip()[:80]) for it in items_seq),
            key=lambda row: (row[0], row[1] if row[1] is not None else 999, row[2]),
        )
    )
    return (status.strip(), created_at.strip(), completed_at.strip(), item_sig)


def plan_extras_import(
    raw_sessions: Sequence[object],
    raw_notes: Sequence[object],
    perfumes: Sequence[Perfume],
    existing_sessions: Sequence[RankingSession],
    existing_notes: Sequence[PerfumeNoteEntry],
) -> ExtrasImportPlan:
    """Dopasowuje sesje Areny i wpisy Dziennika z JSON po (list_type, nazwa, koncentracja/pojemność) z priorytetem Kolekcji."""
    list_priority = {"owned": 0, "wishlist": 1, "shop": 2}
    ordered_perfumes = sorted(
        (p for p in perfumes if p.id is not None),
        key=lambda p: (list_priority.get(p.list_type, 3), p.rank_position, int(p.id or 0)),
    )

    id_by_detailed: dict[tuple[str, str, str, str], int] = {}
    id_by_list_and_name: dict[tuple[str, str], int] = {}
    id_by_name: dict[str, int] = {}
    fuzzy_index = PerfumeMatchIndex()
    for p in ordered_perfumes:
        pid = int(p.id or 0)
        lt = (p.list_type or "owned").strip().casefold()
        conc = (p.concentration or "").strip().casefold()
        vol = (p.volume or "").strip().casefold()
        for cand in (p.name, p.official_name, p.display_title):
            key = (cand or "").strip().casefold()
            if not key:
                continue
            if conc or vol:
                id_by_detailed.setdefault((lt, key, conc, vol), pid)
                id_by_detailed.setdefault(("", key, conc, vol), pid)
            id_by_list_and_name.setdefault((lt, key), pid)
            id_by_name.setdefault(key, pid)
        fuzzy_index.add(p.display_title, candidate_names_for_perfume(p), perfume_id=pid)

    def _resolve_pid(raw_item: dict[str, object]) -> int | None:
        raw_name = str(raw_item.get("perfume_name") or "").strip()
        pname = raw_name.casefold()
        if not pname:
            return None
        lt = str(raw_item.get("list_type") or "").strip().casefold()
        conc = str(raw_item.get("concentration") or "").strip().casefold()
        vol = str(raw_item.get("volume") or "").strip().casefold()
        if conc or vol:
            if lt and (lt, pname, conc, vol) in id_by_detailed:
                return id_by_detailed[(lt, pname, conc, vol)]
            if ("", pname, conc, vol) in id_by_detailed:
                return id_by_detailed[("", pname, conc, vol)]
        if lt and (lt, pname) in id_by_list_and_name:
            return id_by_list_and_name[(lt, pname)]
        exact = id_by_name.get(pname)
        if exact is not None:
            return exact
        # Fallback fuzzy (np. perfum dopasowany przez deduplikator pod nieco inną nazwą)
        fuzzy_hit = fuzzy_index.find_match_with_id(raw_name, mode="smart")
        if fuzzy_hit is not None and fuzzy_hit[0] is not None:
            return int(fuzzy_hit[0])
        return None

    existing_session_sigs: dict[tuple[str, str, str, tuple[tuple[int, int | None, str], ...]], int | None] = {
        _session_signature(s.status, s.created_at, s.completed_at, s.items): s.id for s in existing_sessions
    }
    existing_session_content_sigs: dict[tuple[str, tuple[tuple[int, int | None, str], ...]], int | None] = {
        (s.status.strip(), _session_signature(s.status, "", "", s.items)[3]): s.id for s in existing_sessions
    }
    existing_session_created_sigs: dict[tuple[str, str, tuple[tuple[int, int | None, str], ...]], int | None] = {
        (s.status.strip(), s.created_at.strip(), _session_signature(s.status, "", "", s.items)[3]): s.id
        for s in existing_sessions
        if s.created_at.strip()
    }
    export_id_to_session: dict[int, tuple[str, int]] = {}  # export_id -> ("existing", db_sid) | ("new", idx)

    sessions_to_add: list[RankingSession] = []
    unmatched_sessions = 0
    for rs in raw_sessions:
        if not isinstance(rs, dict):
            continue
        raw_items = rs.get("items")
        if not isinstance(raw_items, list):
            continue
        items: list[RankingSessionItem] = []
        seen_pids: set[int] = set()
        for idx, rit in enumerate(raw_items[:16]):
            if not isinstance(rit, dict):
                continue
            pid = _resolve_pid(rit)
            if pid is None or pid in seen_pids:
                continue
            seen_pids.add(pid)
            rp_raw = rit.get("rank_place")
            rp_val = _safe_int(rp_raw, 0) if rp_raw is not None else 0
            items.append(
                RankingSessionItem(
                    perfume_id=pid,
                    slot_index=max(0, _safe_int(rit.get("slot_index"), idx)),
                    spot_label=str(rit.get("spot_label") or ""),
                    rank_place=rp_val if rp_val >= 1 else None,
                    note=str(rit.get("note") or ""),
                )
            )
        if len(items) < 2:
            unmatched_sessions += 1
            continue
        raw_status_val = str(rs.get("status") or "completed").strip().lower()
        status_val = raw_status_val if raw_status_val in VALID_SESSION_STATUSES else "completed"
        created_val = str(rs.get("created_at") or "").strip()
        completed_val = str(rs.get("completed_at") or "").strip()
        export_sid = _safe_int(rs.get("export_id"), 0)
        sig = _session_signature(status_val, created_val, completed_val, items)
        content_sig = (status_val.strip(), sig[3])
        created_sig = (status_val.strip(), created_val, sig[3])
        if sig in existing_session_sigs:
            ex_id = existing_session_sigs[sig]
            if export_sid > 0 and ex_id is not None:
                export_id_to_session[export_sid] = ("existing", int(ex_id))
            continue
        if status_val == "completed" and created_val and not completed_val and created_sig in existing_session_created_sigs:
            ex_id = existing_session_created_sigs[created_sig]
            if export_sid > 0 and ex_id is not None:
                export_id_to_session[export_sid] = ("existing", int(ex_id))
            continue
        if not created_val and not completed_val and content_sig in existing_session_content_sigs:
            ex_id = existing_session_content_sigs[content_sig]
            if export_sid > 0 and ex_id is not None:
                export_id_to_session[export_sid] = ("existing", int(ex_id))
            continue
        group_sz = max(2, min(4, _safe_int(rs.get("group_size"), len(items))))
        new_idx = len(sessions_to_add)
        sessions_to_add.append(
            RankingSession(
                status=status_val,
                group_size=group_sz,
                mode=str(rs.get("mode") or "optimal"),
                filter_label=str(rs.get("filter_label") or ""),
                notes=str(rs.get("notes") or ""),
                created_at=created_val,
                completed_at=completed_val,
                items=items,
            )
        )
        if export_sid > 0:
            export_id_to_session[export_sid] = ("new", new_idx)
        existing_session_sigs[sig] = None
        existing_session_content_sigs[content_sig] = None
        if created_val:
            existing_session_created_sigs[created_sig] = None

    from src.models import parse_note_timestamp  # noqa: PLC0415

    existing_note_sigs: set[tuple[int, str, str, str]] = set()
    for n in existing_notes:
        existing_note_sigs.add((n.perfume_id, n.entry_type, n.created_at, n.content))
        n_dt = parse_note_timestamp(n.created_at) if n.created_at else None
        if n_dt is not None:
            existing_note_sigs.add((n.perfume_id, n.entry_type, n_dt.strftime("%Y-%m-%dT%H:%M:%S"), n.content))
    existing_note_content_sigs = {(n.perfume_id, n.entry_type, n.content) for n in existing_notes}
    notes_to_add: list[PerfumeNoteEntry] = []
    note_session_indices: dict[int, int] = {}
    note_weather_by_index: dict[int, dict[str, object]] = {}
    unmatched_notes = 0
    for rn in raw_notes:
        if not isinstance(rn, dict):
            continue
        pid = _resolve_pid(rn)
        if pid is None:
            unmatched_notes += 1
            continue
        raw_etype = str(rn.get("entry_type") or "note").strip().lower()
        etype = raw_etype if raw_etype in VALID_NOTE_ENTRY_TYPES else "note"
        content = str(rn.get("content") or "").strip()
        raw_created = str(rn.get("created_at") or "").strip()
        parsed_dt = parse_note_timestamp(raw_created) if raw_created else None
        created_at = parsed_dt.strftime("%Y-%m-%dT%H:%M:%S") if parsed_dt is not None else ""
        sig = (pid, etype, created_at, content)
        if sig in existing_note_sigs or (raw_created and (pid, etype, raw_created, content) in existing_note_sigs):
            continue
        if not created_at and (pid, etype, content) in existing_note_content_sigs:
            continue
        resolved_session_id: int | None = None
        sess_ref = _safe_int(rn.get("session_export_id"), 0)
        if sess_ref > 0 and sess_ref in export_id_to_session:
            kind, target_val = export_id_to_session[sess_ref]
            if kind == "existing":
                resolved_session_id = target_val
            else:
                note_session_indices[len(notes_to_add)] = target_val
        raw_weather = rn.get("weather")
        if isinstance(raw_weather, dict) and raw_weather.get("temp_c") is not None:
            try:
                hum_raw = raw_weather.get("humidity_pct")
                note_weather_by_index[len(notes_to_add)] = {
                    "temp_c": float(raw_weather["temp_c"]),
                    "humidity_pct": float(hum_raw) if hum_raw is not None else None,
                    "condition": str(raw_weather.get("condition") or "")[:80],
                    "location_name": str(raw_weather.get("location_name") or "")[:120],
                }
            except (TypeError, ValueError):
                pass
        notes_to_add.append(
            PerfumeNoteEntry(
                perfume_id=pid,
                session_id=resolved_session_id,
                entry_type=etype,
                content=content,
                created_at=created_at,
            )
        )
        existing_note_sigs.add(sig)
        existing_note_content_sigs.add((pid, etype, content))

    return ExtrasImportPlan(
        sessions_to_add=sessions_to_add,
        notes_to_add=notes_to_add,
        note_session_indices=note_session_indices,
        note_weather_by_index=note_weather_by_index,
        unmatched_sessions=unmatched_sessions,
        unmatched_notes=unmatched_notes,
    )


def apply_backup_plan(
    db: PerfumeDatabase,
    plan: BackupImportPlan,
    *,
    profile_id: int | None = None,
) -> tuple[int, int]:
    """Atomowo zapisuje wynik planu importu backupu w jednej transakcji SQLite.

    Zwraca krotkę ``(dodano, zaktualizowano)``.
    """
    return db.apply_backup_plan(plan, profile_id=profile_id)


__all__ = [
    "PARFUMO_METRIC_ATTRS",
    "BackupImportPlan",
    "ExtrasImportPlan",
    "apply_backup_plan",
    "merge_worker_result",
    "plan_backup_import",
    "plan_extras_import",
]
