"""Konstruktor Layeringu: dobieranie par zapachów z kolekcji do łączenia na skórze."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from src.models import Perfume
from src.scent_vectors import build_accord_vector, build_note_set, cosine_similarity, jaccard_similarity, vector_norm
from src.text_utils import normalize_key

_FRESH_ACCORDS = frozenset(
    {"citrus", "cytrusowy", "fresh", "swiezy", "aquatic", "wodny", "ozonic", "ozonowy", "green", "zielony", "aromatic", "aromatyczny"}
)
_WARM_HEAVY_ACCORDS = frozenset(
    {"amber", "ambrowy", "vanilla", "waniliowy", "oud", "woody", "drzewny", "sweet", "slodki", "spicy", "korzenny", "leather", "skorzany", "tobacco", "tytoniowy", "smoky", "dymny", "balsamic", "balsamiczny"}
)
_BRIDGE_NOTES = frozenset(
    {"bergamot", "bergamotka", "ambroxan", "ambroksan", "cedar", "cedr", "musk", "pizmo", "sandalwood", "drzewo sandalowe", "vanilla", "wanilia", "iso e super", "vetiver", "wetyweria", "tonka", "fasolka tonka"}
)


@dataclass(frozen=True)
class LayeringSuggestion:
    """Propozycja partnera do layeringu wraz z uzasadnieniem i kolejnością aplikacji."""

    partner: Perfume
    score_pct: int  # 0..100
    mode: str  # "harmony" | "contrast" | "longevity"
    application_order: str
    reasons: list[str] = field(default_factory=list)


def _norm_note_set(notes: Sequence[str]) -> set[str]:
    return {normalize_key(n) for n in notes if n and normalize_key(n)}


def _effective_longevity(p: Perfume, measured_hours: dict[int, float] | None = None) -> float:
    if measured_hours and p.id is not None and int(p.id) in measured_hours:
        # Przelicz godziny (np. 10h) na skalę ~0..10
        return min(10.0, max(1.0, float(measured_hours[int(p.id)])))
    eff = p.metrics.effective_longevity_10()
    return float(eff) if eff is not None else 5.5


def recommend_layering_partners(
    base_perfume: Perfume,
    owned_perfumes: Sequence[Perfume],
    *,
    mode: str = "harmony",  # "harmony" | "contrast" | "longevity"
    measured_longevity_hours: dict[int, float] | None = None,
    top_k: int = 5,
) -> list[LayeringSuggestion]:
    """Dobiera Top K partnerów do layeringu z posiadanej kolekcji."""
    if not owned_perfumes:
        return []

    base_acc = build_accord_vector(base_perfume, max_accords=8, default_pct=50.0)
    base_acc_norm = vector_norm(base_acc)
    base_notes = build_note_set(base_perfume)
    base_base_notes = _norm_note_set(base_perfume.notes.base)
    base_acc_keys = set(base_acc.keys())
    base_fresh_cnt = len(base_acc_keys & _FRESH_ACCORDS)
    base_warm_cnt = len(base_acc_keys & _WARM_HEAVY_ACCORDS)
    base_is_predom_fresh = base_fresh_cnt > base_warm_cnt
    base_is_predom_warm = base_warm_cnt > base_fresh_cnt
    base_lon = _effective_longevity(base_perfume, measured_longevity_hours)

    results: list[LayeringSuggestion] = []
    for cand in owned_perfumes:
        if cand.id is not None and base_perfume.id is not None and cand.id == base_perfume.id:
            continue
        if cand.remaining_pct == 0:
            continue

        cand_acc = build_accord_vector(cand, max_accords=8, default_pct=50.0)
        cand_acc_keys = set(cand_acc.keys())
        cand_notes = build_note_set(cand)
        cand_base_notes = _norm_note_set(cand.notes.base)
        cand_lon = _effective_longevity(cand, measured_longevity_hours)

        acc_sim = cosine_similarity(base_acc, cand_acc, norm_a=base_acc_norm)
        note_sim = jaccard_similarity(base_notes, cand_notes)
        shared_base = base_base_notes & cand_base_notes
        shared_bridge = (base_notes & cand_notes) & _BRIDGE_NOTES

        reasons: list[str] = []
        if mode == "contrast":
            cand_fresh_cnt = len(cand_acc_keys & _FRESH_ACCORDS)
            cand_warm_cnt = len(cand_acc_keys & _WARM_HEAVY_ACCORDS)
            cand_is_predom_fresh = cand_fresh_cnt > cand_warm_cnt
            cand_is_predom_warm = cand_warm_cnt > cand_fresh_cnt
            complementary = (base_is_predom_fresh and cand_is_predom_warm) or (
                base_is_predom_warm and cand_is_predom_fresh
            )
            # Kontrast: najlepiej gdy akordy się nie powielają (0.0..0.35), ale nie premiuj nieuzupełnionych rekordów
            sweet_spot = 0.0 if not base_acc or not cand_acc else 1.0 - max(0.0, acc_sim - 0.25) / 0.75
            score = 0.42 * max(0.0, sweet_spot) + (0.38 if complementary else 0.05) + min(0.20, 0.08 * len(shared_bridge))
            if complementary:
                reasons.append("Komplementarny kontrast (świeży + ciepły)")
            if shared_bridge:
                reasons.append("Wspólne nuty mostkujące: " + ", ".join(sorted(shared_bridge)[:2]))
            if not reasons:
                reasons.append("Umiarkowany kontrast profili akordów")
        elif mode == "longevity":
            lon_gain = max(0.0, cand_lon - base_lon)
            # Szukamy trwałego partnera (>= 7.0), który nie gryzie się z profilem bazowym
            lon_part = min(1.0, max(0.0, (cand_lon - 5.0) / 4.5))
            compat = 0.65 * acc_sim + 0.35 * note_sim + min(0.20, 0.08 * len(shared_base | shared_bridge))
            score = 0.55 * lon_part + 0.45 * min(1.0, compat)
            if cand_lon >= 7.5:
                reasons.append(f"Wysoka trwałość partnera ({cand_lon:.1f}/10)")
            if lon_gain >= 1.5:
                reasons.append(f"+{lon_gain:.1f} pkt wzmocnienia bazy")
            if shared_base:
                reasons.append("Wspólna baza: " + ", ".join(sorted(shared_base)[:2]))
            if not reasons:
                reasons.append("Stabilna baza kompatybilna z profilem")
        else:  # "harmony"
            # Harmonia: wysoka zgodność, ale bez 100% klona (idealnie 0.45..0.85)
            clone_penalty = 0.18 if acc_sim > 0.92 else 0.0
            score = 0.52 * acc_sim + 0.25 * note_sim + min(0.23, 0.09 * len(shared_base) + 0.06 * len(shared_bridge)) - clone_penalty
            if shared_base:
                reasons.append("Wspólne nuty bazy: " + ", ".join(sorted(shared_base)[:2]))
            if acc_sim >= 0.40:
                reasons.append(f"Zgodność akordów {round(acc_sim * 100)}%")
            if shared_bridge and not shared_base:
                reasons.append("Nuty mostkujące: " + ", ".join(sorted(shared_bridge)[:2]))
            if not reasons:
                reasons.append("Zbliżony profil zapachowy")

        score_pct = max(1, min(99, round(score * 100.0)))
        if cand_lon >= base_lon + 0.8:
            order = f"1. Baza: {cand.display_title} → 2. Na wierzch: {base_perfume.display_title}"
        else:
            order = f"1. Baza: {base_perfume.display_title} → 2. Na wierzch: {cand.display_title}"

        results.append(
            LayeringSuggestion(
                partner=cand,
                score_pct=score_pct,
                mode=mode,
                application_order=order,
                reasons=reasons[:3],
            )
        )

    results.sort(key=lambda r: (-r.score_pct, r.partner.rank_position, r.partner.id or 0))
    return results[: max(1, int(top_k))]
