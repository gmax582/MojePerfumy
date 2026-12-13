"""Wykrywanie podobnych zapachów w posiadanej Kolekcji (ochrona przed dublowaniem zakupów)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume, compare_perfume_names
from src.models import Perfume
from src.scent_vectors import build_accord_vector, build_note_set, cosine_similarity, jaccard_similarity, vector_norm
from src.text_utils import normalize_key


@dataclass
class CollectionSimilarityHit:
    """Pojedyncze trafienie podobieństwa między kandydatem a perfumem z Kolekcji."""

    owned_perfume: Perfume
    score_pct: int  # 0..100
    is_fragrantica_similar: bool = False
    shared_accords: list[str] | None = None
    reason: str = ""


@dataclass(frozen=True)
class _IndexedOwnedPerfume:
    perfume: Perfume
    accord_vec: dict[str, float]
    accord_norm: float
    note_set: set[str]


class CollectionSimilarityIndex:
    """Prekomputowany indeks podobieństwa Kolekcji — skraca zapytania panelu detali z O(N*S*K) do <1–2 ms."""

    def __init__(self, owned_perfumes: Sequence[Perfume]) -> None:
        self._items: list[_IndexedOwnedPerfume] = []
        self._own_name_index = PerfumeMatchIndex()
        self._reverse_similar_index = PerfumeMatchIndex()
        for idx, own in enumerate(owned_perfumes):
            acc = build_accord_vector(own, max_accords=8, default_pct=50.0)
            self._items.append(
                _IndexedOwnedPerfume(
                    perfume=own,
                    accord_vec=acc,
                    accord_norm=vector_norm(acc),
                    note_set=build_note_set(own),
                )
            )
            own_names = candidate_names_for_perfume(own)
            if own_names:
                self._own_name_index.add(own.display_title, own_names, perfume_id=idx)
            sim_names = [s.strip() for s in own.similar_perfumes if s and len(s.strip()) >= 3]
            if sim_names:
                self._reverse_similar_index.add(own.display_title, sim_names, perfume_id=idx)

    def find_similar(
        self,
        candidate: Perfume,
        *,
        min_score_pct: int = 58,
        top_k: int = 3,
    ) -> list[CollectionSimilarityHit]:
        """Zwraca Top K najbardziej zbliżonych zapachów z zindeksowanej Kolekcji."""
        if not self._items:
            return []

        cand_acc = build_accord_vector(candidate, max_accords=8, default_pct=50.0)
        cand_acc_norm = vector_norm(cand_acc)
        cand_notes = build_note_set(candidate)
        cand_sim_names = [s.strip() for s in candidate.similar_perfumes if s and len(s.strip()) >= 3]
        cand_own_names = candidate_names_for_perfume(candidate)

        # Szybkie wyszukiwanie bezpośrednich wskazań Fragrantica w obie strony przez PerfumeMatchIndex
        direct_indices: set[int] = set()
        for sim_name in cand_sim_names:
            direct_indices.update(self._own_name_index.find_all_matching_ids(sim_name, mode="smart"))
        for own_name in cand_own_names:
            direct_indices.update(self._reverse_similar_index.find_all_matching_ids(own_name, mode="smart"))

        hits: list[CollectionSimilarityHit] = []
        for idx, item in enumerate(self._items):
            own = item.perfume
            if candidate.id is not None and own.id is not None and candidate.id == own.id:
                continue

            direct_similar = idx in direct_indices
            own_acc = item.accord_vec
            acc_sim = cosine_similarity(cand_acc, own_acc, norm_a=cand_acc_norm, norm_b=item.accord_norm)
            own_notes = item.note_set
            note_sim = jaccard_similarity(cand_notes, own_notes)

            if cand_acc and own_acc and cand_notes and own_notes:
                combined = 0.72 * acc_sim + 0.28 * note_sim
            elif cand_acc and own_acc:
                combined = acc_sim
            elif cand_notes and own_notes:
                combined = note_sim
            else:
                combined = 0.0

            score_pct = round(combined * 100.0)
            if direct_similar:
                score_pct = min(99, max(score_pct + 8, 90))

            if score_pct < min_score_pct:
                continue

            shared_acc: list[str] = []
            seen_acc: set[str] = set()
            for a in candidate.accords[:8]:
                k = normalize_key(a.name)
                if k and k in own_acc and k not in seen_acc:
                    seen_acc.add(k)
                    shared_acc.append(a.name)
                    if len(shared_acc) >= 3:
                        break

            parts: list[str] = []
            if direct_similar:
                parts.append("wskazany jako podobny")
            if acc_sim >= 0.45:
                parts.append(f"{round(acc_sim * 100)}% akordów")
            if note_sim >= 0.25:
                parts.append(f"{round(note_sim * 100)}% nut")
            if not parts:
                parts.append(f"{score_pct}% zgodności profilu")

            hits.append(
                CollectionSimilarityHit(
                    owned_perfume=own,
                    score_pct=score_pct,
                    is_fragrantica_similar=direct_similar,
                    shared_accords=shared_acc,
                    reason=", ".join(parts),
                )
            )

        hits.sort(
            key=lambda h: (
                0 if h.is_fragrantica_similar else 1,
                -h.score_pct,
                h.owned_perfume.rank_position,
                h.owned_perfume.id or 0,
            )
        )
        return hits[: max(1, int(top_k))]


def _matches_any_similar(perfume_names: Sequence[str], similar_names: Sequence[str]) -> bool:
    """Sprawdza semantyczne dopasowanie nazw między perfumem a listą 'similar_perfumes' (bez fałszywych podciągów)."""
    if not perfume_names or not similar_names:
        return False
    for sim_name in similar_names:
        if len(sim_name) < 3:
            continue
        for p_name in perfume_names:
            is_dup, _sim, _reason = compare_perfume_names(p_name, sim_name, mode="smart")
            if is_dup:
                return True
    return False


def find_similar_in_collection(
    candidate: Perfume,
    owned_perfumes: Sequence[Perfume],
    *,
    min_score_pct: int = 58,
    top_k: int = 3,
    similarity_index: CollectionSimilarityIndex | None = None,
) -> list[CollectionSimilarityHit]:
    """Zwraca Top K najbardziej zbliżonych zapachów z Kolekcji (Fragrantica similar + akordy + nuty)."""
    if similarity_index is not None:
        return similarity_index.find_similar(candidate, min_score_pct=min_score_pct, top_k=top_k)
    if not owned_perfumes:
        return []
    return CollectionSimilarityIndex(owned_perfumes).find_similar(
        candidate,
        min_score_pct=min_score_pct,
        top_k=top_k,
    )
