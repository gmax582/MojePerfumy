"""Silnik porównywania kolekcji i list życzeń dwóch profili domowników (F7)."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume
from src.models import Perfume, UserProfile, effective_perfumehub_price_per_100ml
from src.scent_vectors import cosine_similarity as _vec_cosine_similarity
from src.scent_vectors import vector_norm
from src.text_utils import normalize_key


@dataclass
class SharedPerfumeMatch:
    """Para pasujących perfum między dwoma profilami."""

    mine: Perfume
    other: Perfume
    similarity: float
    reason: str


@dataclass
class TestRecommendation:
    """Rekomendacja zapachu z kolekcji drugiego profilu do przetestowania."""

    perfume: Perfume
    match_score: int  # 0..100
    matched_accords: list[str] = field(default_factory=list)
    matched_notes: list[str] = field(default_factory=list)
    already_on_my_wishlist: bool = False


@dataclass
class GiftIdea:
    """Pozycja z Listy Życzeń drugiego profilu jako pomysł na prezent."""

    perfume: Perfume
    i_own_it: bool = False
    already_on_my_wishlist: bool = False


@dataclass
class ProfileComparisonReport:
    """Pełny wynik porównania dwóch profili domowników."""

    my_profile: UserProfile
    other_profile: UserProfile
    my_owned_count: int
    other_owned_count: int
    taste_overlap_pct: float | None  # 0..100 lub None, gdy brak danych o akordach/nutach
    taste_overlap_basis: str  # "accords" | "notes" | ""
    shared_accords: list[str] = field(default_factory=list)
    shared_notes: list[str] = field(default_factory=list)
    shared_owned: list[SharedPerfumeMatch] = field(default_factory=list)
    my_wishlist_they_own: list[SharedPerfumeMatch] = field(default_factory=list)
    recommendations_to_try: list[TestRecommendation] = field(default_factory=list)
    other_wishlist_gifts: list[GiftIdea] = field(default_factory=list)


def _norm_key(text: str) -> str:
    return normalize_key(text)


def _build_indexed_collection(perfumes: list[Perfume]) -> PerfumeMatchIndex:
    """Buduje indeks dopasowań przypisując każdemu perfumowi jego indeks w liście (działa też bez id z DB)."""
    idx = PerfumeMatchIndex()
    for pos, p in enumerate(perfumes):
        idx.add(p.display_title, candidate_names_for_perfume(p), perfume_id=pos)
    return idx


def _find_best_index_match(perfume: Perfume, index: PerfumeMatchIndex) -> tuple[int, float, str] | None:
    best: tuple[int, float, str] | None = None
    for cand in candidate_names_for_perfume(perfume):
        hit = index.find_match_with_id(cand, mode="smart")
        if hit is None:
            continue
        pos, _display, sim, reason = hit
        if pos is None:
            continue
        if best is None or sim > best[1]:
            best = (int(pos), float(sim), reason)
            if sim >= 1.0:
                break
    return best


def _perfume_preference_weight(perfume: Perfume, total_owned: int, *, rank_index: int | None = None) -> float:
    """Wzmacnia wagę ulubionych zapachów i obniża wagę nisko ocenianych (Tier D / <5/10)."""
    if perfume.tier == "D" or (0.0 < perfume.user_rating <= 3.5):
        return 0.0
    if 3.5 < perfume.user_rating < 5.0:
        return 0.25

    weight = 0.65 if perfume.tier == "C" else 1.0
    if perfume.tier == "S":
        weight += 0.50
    elif perfume.tier == "A":
        weight += 0.25
    if perfume.user_rating >= 8.5:
        weight += 0.35
    elif perfume.user_rating >= 7.0:
        weight += 0.15
    eff_rank = rank_index if rank_index is not None else perfume.rank_position
    if total_owned >= 5 and eff_rank < max(3, int(total_owned * 0.25)):
        weight += 0.20
    return weight


def build_collection_accord_vector(
    perfumes: Iterable[Perfume],
    *,
    weighted_by_preference: bool = False,
) -> tuple[dict[str, float], dict[str, str]]:
    items = list(perfumes)
    total = len(items)
    vec: dict[str, float] = {}
    labels: dict[str, str] = {}
    for pos, p in enumerate(items):
        pref = _perfume_preference_weight(p, total, rank_index=pos) if weighted_by_preference else 1.0
        if pref <= 0.0:
            continue
        for acc in p.accords:
            raw = acc.name.strip()
            key = _norm_key(raw)
            if not key:
                continue
            strength = max(float(acc.percentage or 0.0), 15.0) / 100.0
            vec[key] = vec.get(key, 0.0) + strength * pref
            labels.setdefault(key, raw)
    return vec, labels


def build_collection_note_vector(
    perfumes: Iterable[Perfume],
    *,
    weighted_by_preference: bool = False,
) -> tuple[dict[str, float], dict[str, str]]:
    items = list(perfumes)
    total = len(items)
    vec: dict[str, float] = {}
    labels: dict[str, str] = {}
    for pos, p in enumerate(items):
        pref = _perfume_preference_weight(p, total, rank_index=pos) if weighted_by_preference else 1.0
        if pref <= 0.0:
            continue
        for note in p.notes.all_notes():
            key = _norm_key(note)
            if not key:
                continue
            vec[key] = vec.get(key, 0.0) + pref
            labels.setdefault(key, note)
    return vec, labels


def _cosine_similarity(
    vec_a: dict[str, float],
    vec_b: dict[str, float],
    *,
    norm_a: float | None = None,
) -> float | None:
    if not vec_a or not vec_b:
        return None
    na = norm_a if norm_a is not None else vector_norm(vec_a)
    nb = vector_norm(vec_b)
    if na <= 0.0 or nb <= 0.0:
        return None
    return max(0.0, min(1.0, _vec_cosine_similarity(vec_a, vec_b, norm_a=na, norm_b=nb)))


def score_candidate_recommendation(
    cand: Perfume,
    my_acc_vec: dict[str, float],
    my_note_vec: dict[str, float],
    *,
    my_acc_norm: float | None = None,
    max_my_acc: float | None = None,
    max_my_note: float | None = None,
) -> tuple[int, list[str], list[str]]:
    # Wektor akordów kandydata
    cand_acc_vec: dict[str, float] = {}
    cand_acc_labels: dict[str, str] = {}
    for acc in cand.accords:
        raw = acc.name.strip()
        key = _norm_key(raw)
        if not key:
            continue
        cand_acc_vec[key] = max(cand_acc_vec.get(key, 0.0), max(float(acc.percentage or 0.0), 15.0) / 100.0)
        cand_acc_labels.setdefault(key, raw)

    # Wektor nut kandydata
    cand_note_vec: dict[str, float] = {}
    cand_note_labels: dict[str, str] = {}
    for note in cand.notes.all_notes():
        key = _norm_key(note)
        if not key:
            continue
        cand_note_vec[key] = 1.0
        cand_note_labels.setdefault(key, note)

    acc_sim: float | None = None
    matched_acc_pairs: list[tuple[float, str]] = []
    if my_acc_vec and cand_acc_vec:
        acc_sim = _cosine_similarity(my_acc_vec, cand_acc_vec, norm_a=my_acc_norm)
        acc_max = max_my_acc if max_my_acc is not None else (max(my_acc_vec.values()) or 1.0)
        for key, strength in cand_acc_vec.items():
            if key in my_acc_vec:
                matched_acc_pairs.append(((my_acc_vec[key] / acc_max) * strength, cand_acc_labels[key]))
        matched_acc_pairs.sort(key=lambda pair: -pair[0])

    note_sim: float | None = None
    matched_note_pairs: list[tuple[float, str]] = []
    if my_note_vec and cand_note_vec:
        note_max = max_my_note if max_my_note is not None else (max(my_note_vec.values()) or 1.0)
        hit_sum = 0.0
        for key in cand_note_vec:
            if key in my_note_vec:
                w = my_note_vec[key] / note_max
                hit_sum += 0.4 + 0.6 * w
                matched_note_pairs.append((w, cand_note_labels[key]))
        matched_note_pairs.sort(key=lambda pair: -pair[0])
        denom = max(3.0, min(float(len(cand_note_vec)), 10.0))
        note_sim = min(1.0, hit_sum / denom)

    # Łączny wynik dopasowania gustu (0..1)
    taste_fit: float | None = None
    if acc_sim is not None and note_sim is not None:
        taste_fit = 0.65 * acc_sim + 0.35 * note_sim
    elif acc_sim is not None:
        taste_fit = acc_sim
    elif note_sim is not None:
        taste_fit = note_sim

    # Subtelny bonus jakościowy z oceny/tieru drugiego profilu oraz społeczności (nie premiuj Tier D / bardzo niskich ocen)
    quality_bonus = 0.0
    is_disliked = cand.tier == "D" or (0.0 < cand.user_rating <= 3.5)
    if not is_disliked:
        if cand.user_rating > 0:
            quality_bonus = max(quality_bonus, min(1.0, cand.user_rating / 10.0))
        if cand.tier == "S":
            quality_bonus = max(quality_bonus, 0.95)
        elif cand.tier == "A":
            quality_bonus = max(quality_bonus, 0.80)
        if cand.metrics.fragrantica_rating is not None:
            quality_bonus = max(quality_bonus, min(1.0, cand.metrics.fragrantica_rating / 5.0) * 0.85)

    # Ściśle monotoniczna skala: dodatnia zbieżność (12..99%) > brak danych (0..10%) >= zero zbieżności (0..8%)
    if taste_fit is not None:
        if taste_fit > 0.0:
            scaled = min(1.0, math.sqrt(taste_fit) * 0.95)
            score = round(min(99.0, 12.0 + scaled * 78.0 + quality_bonus * 9.0))
        else:
            score = round(quality_bonus * 8.0)
    else:
        score = round(quality_bonus * 10.0)

    matched_accords = [lbl for _w, lbl in matched_acc_pairs[:3]]
    matched_notes = [lbl for _w, lbl in matched_note_pairs[:4]]
    return int(max(0, min(100, score))), matched_accords, matched_notes


# Aliasy zachowujące kompatybilność wsteczną
build_accord_vector = build_collection_accord_vector
build_note_vector = build_collection_note_vector
_build_accord_vector = build_collection_accord_vector
_build_note_vector = build_collection_note_vector
_score_candidate_recommendation = score_candidate_recommendation


def compare_profiles(
    my_profile: UserProfile,
    my_owned: Iterable[Perfume],
    my_wishlist: Iterable[Perfume],
    other_profile: UserProfile,
    other_owned: Iterable[Perfume],
    other_wishlist: Iterable[Perfume],
) -> ProfileComparisonReport:
    """Porównuje dwa profile domowników: wspólne zapachy, rekomendacje do testu i pomysły na prezent."""
    my_owned_list = sorted(my_owned, key=lambda p: (p.rank_position, p.id or 0))
    my_wish_list = sorted(my_wishlist, key=lambda p: (p.rank_position, p.id or 0))
    other_owned_list = sorted(other_owned, key=lambda p: (p.rank_position, p.id or 0))
    other_wish_list = sorted(other_wishlist, key=lambda p: (p.rank_position, p.id or 0))

    my_owned_idx = _build_indexed_collection(my_owned_list)
    my_wish_idx = _build_indexed_collection(my_wish_list)
    other_owned_idx = _build_indexed_collection(other_owned_list)

    # 1. Wspólne perfumy w kolekcjach (owned ∩ owned — symetrycznie w obie strony)
    shared_owned: list[SharedPerfumeMatch] = []
    matched_my_owned: set[int] = set()
    matched_other_owned: set[int] = set()
    for my_pos, my_p in enumerate(my_owned_list):
        hit = _find_best_index_match(my_p, other_owned_idx)
        if hit is None:
            continue
        other_pos, sim, reason = hit
        if other_pos in matched_other_owned:
            continue
        matched_my_owned.add(my_pos)
        matched_other_owned.add(other_pos)
        shared_owned.append(
            SharedPerfumeMatch(
                mine=my_p,
                other=other_owned_list[other_pos],
                similarity=sim,
                reason=reason,
            )
        )
    # Drugie przejście wyłapuje asymetryczne dopasowania, aby żadna pozycja nie zniknęła ze wspólnych i rekomendacji
    for other_pos, other_p in enumerate(other_owned_list):
        if other_pos in matched_other_owned:
            continue
        rev_hit = _find_best_index_match(other_p, my_owned_idx)
        if rev_hit is None:
            continue
        my_pos, sim, reason = rev_hit
        matched_other_owned.add(other_pos)
        if my_pos not in matched_my_owned:
            matched_my_owned.add(my_pos)
            shared_owned.append(
                SharedPerfumeMatch(
                    mine=my_owned_list[my_pos],
                    other=other_p,
                    similarity=sim,
                    reason=reason,
                )
            )

    # 2. Perfumy z mojej Listy Życzeń, które drugi profil już ma w kolekcji
    my_wishlist_they_own: list[SharedPerfumeMatch] = []
    for w_p in my_wish_list:
        hit = _find_best_index_match(w_p, other_owned_idx)
        if hit is None:
            continue
        other_pos, sim, reason = hit
        my_wishlist_they_own.append(
            SharedPerfumeMatch(
                mine=w_p,
                other=other_owned_list[other_pos],
                similarity=sim,
                reason=reason,
            )
        )

    # 3. Zgodność gustu ważona preferencjami (z fallbackiem na równe wagi, jeśli np. wszystkie mają Tier D)
    my_acc_pref, my_acc_labels = build_collection_accord_vector(my_owned_list, weighted_by_preference=True)
    other_acc_pref, other_acc_labels = build_collection_accord_vector(other_owned_list, weighted_by_preference=True)
    if not my_acc_pref:
        my_acc_pref, my_acc_labels = build_collection_accord_vector(my_owned_list, weighted_by_preference=False)
    if not other_acc_pref:
        other_acc_pref, other_acc_labels = build_collection_accord_vector(other_owned_list, weighted_by_preference=False)
    acc_overlap = _cosine_similarity(my_acc_pref, other_acc_pref)

    taste_overlap_pct: float | None = None
    taste_overlap_basis = ""
    shared_accords: list[str] = []
    shared_notes: list[str] = []

    my_note_ov: dict[str, float] | None = None
    if acc_overlap is not None:
        taste_overlap_pct = round(acc_overlap * 100.0, 1)
        taste_overlap_basis = "accords"
        common_acc_keys = my_acc_pref.keys() & other_acc_pref.keys()
        ranked_acc = sorted(
            common_acc_keys,
            key=lambda k: -(math.sqrt(my_acc_pref[k] * other_acc_pref[k])),
        )
        shared_accords = [my_acc_labels.get(k) or other_acc_labels.get(k, k) for k in ranked_acc[:5]]
    else:
        my_note_ov, my_note_labels = build_collection_note_vector(my_owned_list, weighted_by_preference=True)
        other_note_ov, other_note_labels = build_collection_note_vector(other_owned_list, weighted_by_preference=True)
        if not my_note_ov:
            my_note_ov, my_note_labels = build_collection_note_vector(my_owned_list, weighted_by_preference=False)
        if not other_note_ov:
            other_note_ov, other_note_labels = build_collection_note_vector(other_owned_list, weighted_by_preference=False)
        note_overlap = _cosine_similarity(my_note_ov, other_note_ov)
        if note_overlap is not None:
            taste_overlap_pct = round(note_overlap * 100.0, 1)
            taste_overlap_basis = "notes"
            common_note_keys = my_note_ov.keys() & other_note_ov.keys()
            ranked_notes = sorted(
                common_note_keys,
                key=lambda k: -(math.sqrt(my_note_ov[k] * other_note_ov[k])),
            )
            shared_notes = [my_note_labels.get(k) or other_note_labels.get(k, k) for k in ranked_notes[:5]]

    # 4. Rekomendacje „Co przetestować od [Profil B]” (używa już obliczonego my_acc_pref i my_note_ov)
    my_acc_rec = my_acc_pref
    if my_note_ov is not None:
        my_note_pref = my_note_ov
    else:
        my_note_pref, _ = build_collection_note_vector(my_owned_list, weighted_by_preference=True)
        if not my_note_pref:
            my_note_pref, _ = build_collection_note_vector(my_owned_list, weighted_by_preference=False)
    my_acc_norm = vector_norm(my_acc_rec)
    max_my_acc = (max(my_acc_rec.values()) or 1.0) if my_acc_rec else 1.0
    max_my_note = (max(my_note_pref.values()) or 1.0) if my_note_pref else 1.0
    recommendations: list[TestRecommendation] = []
    for pos, other_p in enumerate(other_owned_list):
        if pos in matched_other_owned:
            continue
        score, m_acc, m_notes = score_candidate_recommendation(
            other_p,
            my_acc_rec,
            my_note_pref,
            my_acc_norm=my_acc_norm,
            max_my_acc=max_my_acc,
            max_my_note=max_my_note,
        )
        on_wish = _find_best_index_match(other_p, my_wish_idx) is not None
        recommendations.append(
            TestRecommendation(
                perfume=other_p,
                match_score=score,
                matched_accords=m_acc,
                matched_notes=m_notes,
                already_on_my_wishlist=on_wish,
            )
        )
    recommendations.sort(
        key=lambda rec: (
            -rec.match_score,
            -(rec.perfume.user_rating or 0.0),
            rec.perfume.rank_position,
            rec.perfume.display_title.casefold(),
        )
    )

    # 5. Pomysły na prezent (Lista Życzeń drugiego profilu wg priorytetu)
    gifts: list[GiftIdea] = []
    for other_w in other_wish_list:
        i_own = _find_best_index_match(other_w, my_owned_idx) is not None
        on_my_wish = _find_best_index_match(other_w, my_wish_idx) is not None
        gifts.append(GiftIdea(perfume=other_w, i_own_it=i_own, already_on_my_wishlist=on_my_wish))

    return ProfileComparisonReport(
        my_profile=my_profile,
        other_profile=other_profile,
        my_owned_count=len(my_owned_list),
        other_owned_count=len(other_owned_list),
        taste_overlap_pct=taste_overlap_pct,
        taste_overlap_basis=taste_overlap_basis,
        shared_accords=shared_accords,
        shared_notes=shared_notes,
        shared_owned=shared_owned,
        my_wishlist_they_own=my_wishlist_they_own,
        recommendations_to_try=recommendations,
        other_wishlist_gifts=gifts,
    )


def format_gift_wishlist_text(other_profile_name: str, gifts: Iterable[GiftIdea]) -> str:
    """Formatuje listę życzeń drugiego profilu do czytelnej listy prezentowej (do schowka)."""
    gift_list = list(gifts)
    if not gift_list:
        return f"Lista Życzeń ({other_profile_name}) jest pusta."
    lines = [f"Lista Życzeń — {other_profile_name} (pomysły na prezent):"]
    for idx, idea in enumerate(gift_list, start=1):
        p = idea.perfume
        parts = [f"{idx}. {p.display_title}"]
        meta: list[str] = []
        if p.item_kind:
            meta.append(p.item_kind)
        if p.volume:
            meta.append(p.volume)
        if p.tier:
            meta.append(f"Tier {p.tier}")
        if p.price:
            price_txt = p.price.strip()
            has_currency = any(sym in price_txt.casefold() for sym in ("zł", "zl", "pln", "€", "eur", "$", "usd", "£", "gbp"))
            is_num_only = bool(price_txt.replace(",", ".").replace(" ", "").replace(".", "", 1).isdigit())
            meta.append(f"{price_txt} zł" if (is_num_only and not has_currency) else price_txt)
        elif (ph_eff := effective_perfumehub_price_per_100ml(p.metrics)) is not None:
            meta.append(f"~{ph_eff:.0f} zł/100ml")
        if p.user_rating > 0:
            meta.append(f"ocena {p.user_rating:.1f}/10")
        elif p.metrics.fragrantica_rating:
            meta.append(f"★ {p.metrics.fragrantica_rating:.2f}/5")
        if meta:
            parts.append(f"({' · '.join(meta)})")
        if idea.i_own_it:
            parts.append("[mam w kolekcji]")
        if p.primary_link:
            parts.append(f"— {p.primary_link}")
        lines.append(" ".join(parts))
    return "\n".join(lines)
