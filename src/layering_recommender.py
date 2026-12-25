"""Konstruktor Layeringu: dobieranie par zapachów z kolekcji do łączenia na skórze."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from src.models import Perfume
from src.scent_vectors import build_accord_vector, build_note_set, cosine_similarity, jaccard_similarity, vector_norm
from src.text_utils import canonicalize_scent_token

_FRESH_ACCORDS = frozenset(
    {
        "citrus", "cytrusowy", "fresh", "swiezy", "fresh spicy", "swiezy korzenny",
        "aquatic", "wodny", "marine", "morski", "ozonic", "ozonowy",
        "green", "zielony", "aromatic", "aromatyczny",
    }
)
_WARM_HEAVY_ACCORDS = frozenset(
    {
        "amber", "ambrowy", "bursztynowy", "vanilla", "waniliowy", "oud", "agarowy",
        "woody", "drzewny", "sweet", "slodki", "gourmand", "spicy", "korzenny",
        "warm spicy", "cieply korzenny", "leather", "skorzany", "tobacco", "tytoniowy",
        "smoky", "dymny", "balsamic", "balsamiczny",
    }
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


def _norm_note_map(notes: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in notes:
        if not n:
            continue
        k = canonicalize_scent_token(n)
        if k and k not in out:
            out[k] = n.strip()
    return out


def _effective_longevity(p: Perfume, measured_hours: dict[int, float] | None = None) -> tuple[float | None, bool]:
    """Zwraca (wartość lub None gdy brak danych, czy_z_dziennika_w_godzinach)."""
    if measured_hours and p.id is not None and int(p.id) in measured_hours:
        return max(0.5, float(measured_hours[int(p.id)])), True
    eff = p.metrics.effective_longevity_10()
    return (float(eff), False) if eff is not None else (None, False)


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
    base_base_map = _norm_note_map(base_perfume.notes.base)
    base_all_map = _norm_note_map(base_perfume.notes.all_notes())
    base_base_notes = set(base_base_map)
    base_acc_keys = set(base_acc.keys())
    base_fresh_w = sum(base_acc[k] for k in (base_acc_keys & _FRESH_ACCORDS))
    base_warm_w = sum(base_acc[k] for k in (base_acc_keys & _WARM_HEAVY_ACCORDS))
    base_is_predom_fresh = base_fresh_w > base_warm_w
    base_is_predom_warm = base_warm_w > base_fresh_w
    base_lon, _base_lon_is_h = _effective_longevity(base_perfume, measured_longevity_hours)

    results: list[LayeringSuggestion] = []
    for cand in owned_perfumes:
        if cand is base_perfume or (cand.id is not None and base_perfume.id is not None and cand.id == base_perfume.id):
            continue
        if cand.remaining_pct == 0:
            continue

        cand_acc = build_accord_vector(cand, max_accords=8, default_pct=50.0)
        cand_acc_keys = set(cand_acc.keys())
        cand_notes = build_note_set(cand)
        cand_base_notes = set(_norm_note_map(cand.notes.base))
        cand_lon, cand_lon_is_h = _effective_longevity(cand, measured_longevity_hours)

        acc_sim = cosine_similarity(base_acc, cand_acc, norm_a=base_acc_norm)
        note_sim = jaccard_similarity(base_notes, cand_notes)
        shared_base = base_base_notes & cand_base_notes
        shared_bridge = (base_notes & cand_notes) & _BRIDGE_NOTES
        shared_base_labels = [base_base_map[k] for k in sorted(shared_base)[:2]]
        shared_bridge_labels = [base_all_map.get(k, k) for k in sorted(shared_bridge)[:2]]
        has_any_profile = bool((base_acc or base_notes) and (cand_acc or cand_notes))

        reasons: list[str] = []
        if mode == "contrast":
            cand_fresh_w = sum(cand_acc[k] for k in (cand_acc_keys & _FRESH_ACCORDS))
            cand_warm_w = sum(cand_acc[k] for k in (cand_acc_keys & _WARM_HEAVY_ACCORDS))
            cand_is_predom_fresh = cand_fresh_w > cand_warm_w
            cand_is_predom_warm = cand_warm_w > cand_fresh_w
            complementary = (base_is_predom_fresh and cand_is_predom_warm) or (
                base_is_predom_warm and cand_is_predom_fresh
            )
            # Kontrast: najlepiej gdy akordy się nie powielają (0.0..0.35), ale nie premiuj nieuzupełnionych rekordów
            sweet_spot = 0.0 if not base_acc or not cand_acc else 1.0 - max(0.0, acc_sim - 0.25) / 0.75
            score = 0.42 * max(0.0, sweet_spot) + (0.38 if complementary else 0.05) + min(0.20, 0.08 * len(shared_bridge))
            if complementary:
                reasons.append("Komplementarny kontrast (świeży + ciepły)")
            if shared_bridge_labels:
                reasons.append("Wspólne nuty mostkujące: " + ", ".join(shared_bridge_labels))
            if not reasons:
                reasons.append("Umiarkowany kontrast profili akordów" if has_any_profile else "Brak danych o akordach/nutach")
        elif mode == "longevity":
            # Nie mieszamy godzin (h) ze skalą 0–10 i nie podstawiamy sztucznego 5.5 przy braku danych
            cand_comm = cand.metrics.effective_longevity_10()
            base_comm = base_perfume.metrics.effective_longevity_10()
            if cand_lon is None:
                lon_part = 0.20
                gain_val: float | None = None
                gain_unit = ""
            elif cand_lon_is_h == _base_lon_is_h and base_lon is not None:
                norm_lon = min(10.0, cand_lon) if cand_lon_is_h else cand_lon
                lon_part = min(1.0, max(0.0, (norm_lon - 4.5) / 5.0))
                gain_val = cand_lon - base_lon
                gain_unit = "h" if cand_lon_is_h else "pkt"
            elif cand_comm is not None and base_comm is not None:
                lon_part = min(1.0, max(0.0, (float(cand_comm) - 4.5) / 5.0))
                gain_val = float(cand_comm) - float(base_comm)
                gain_unit = "pkt"
            else:
                norm_lon = min(10.0, cand_lon) if cand_lon_is_h else cand_lon
                lon_part = min(1.0, max(0.0, (norm_lon - 4.5) / 5.0))
                gain_val = None
                gain_unit = ""
            compat = 0.65 * acc_sim + 0.35 * note_sim + min(0.20, 0.08 * len(shared_base | shared_bridge))
            score = 0.55 * lon_part + 0.45 * min(1.0, compat)
            if cand_lon is not None and cand_lon >= 7.5:
                unit_lbl = f"{cand_lon:.1f} h" if cand_lon_is_h else f"{cand_lon:.1f}/10"
                reasons.append(f"Wysoka trwałość partnera ({unit_lbl})")
            if gain_val is not None and gain_val >= 1.5:
                reasons.append(f"+{gain_val:.1f} {gain_unit} wzmocnienia bazy")
            if shared_base_labels:
                reasons.append("Wspólna baza: " + ", ".join(shared_base_labels))
            if not reasons:
                if cand_lon is None:
                    reasons.append("Brak danych o trwałości partnera")
                else:
                    reasons.append("Stabilna baza kompatybilna z profilem" if has_any_profile else "Brak danych o akordach/nutach")
        else:  # "harmony"
            # Harmonia: wysoka zgodność, ale z mocniejszą karą dla niemal identycznych klonów
            clone_penalty = 0.30 if acc_sim > 0.92 else 0.0
            score = 0.52 * acc_sim + 0.25 * note_sim + min(0.23, 0.09 * len(shared_base) + 0.06 * len(shared_bridge)) - clone_penalty
            if shared_base_labels:
                reasons.append("Wspólne nuty bazy: " + ", ".join(shared_base_labels))
            if acc_sim > 0.92:
                reasons.append("Bardzo zbliżony profil (ryzyko dublowania)")
            elif acc_sim >= 0.40:
                reasons.append(f"Zgodność akordów {round(acc_sim * 100)}%")
            if shared_bridge_labels and not shared_base_labels:
                reasons.append("Nuty mostkujące: " + ", ".join(shared_bridge_labels))
            if not reasons:
                reasons.append("Zbliżony profil zapachowy" if has_any_profile else "Brak danych o akordach/nutach")

        if cand.tier == "D" or (0 < cand.user_rating <= 3.5):
            score -= 0.22
            reasons.append("Niska ocena / Tier D")

        score_pct = 0 if not has_any_profile else max(1, min(99, round(score * 100.0)))
        if cand_lon is not None and base_lon is not None and cand_lon_is_h == _base_lon_is_h:
            if cand_lon >= base_lon + 0.8:
                order = f"1. Baza: {cand.display_title} → 2. Na wierzch: {base_perfume.display_title}"
            else:
                order = f"1. Baza: {base_perfume.display_title} → 2. Na wierzch: {cand.display_title}"
        elif cand.metrics.effective_longevity_10() is not None and base_perfume.metrics.effective_longevity_10() is not None:
            c_l = float(cand.metrics.effective_longevity_10())  # type: ignore[arg-type]
            b_l = float(base_perfume.metrics.effective_longevity_10())  # type: ignore[arg-type]
            if c_l >= b_l + 0.8:
                order = f"1. Baza: {cand.display_title} → 2. Na wierzch: {base_perfume.display_title}"
            else:
                order = f"1. Baza: {base_perfume.display_title} → 2. Na wierzch: {cand.display_title}"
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
