"""Wyszukiwarka tańszych zamienników i klonów (wykorzystuje similar_perfumes, akordy, nuty i ceny/100ml)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from src.models import Perfume
from src.scent_vectors import build_accord_vector, build_note_set, cosine_similarity, jaccard_similarity, vector_norm
from src.shopping_cart import _resolve_offer_pricing_with_source
from src.text_utils import normalize_key


@dataclass(frozen=True)
class DupeCandidate:
    """Znaleziony zamiennik lub zbliżony zapach wraz z analizą oszczędności."""

    perfume: Perfume
    similarity_pct: int  # 0..100
    target_per_100ml: float | None
    candidate_per_100ml: float | None
    savings_pct: float | None  # >0 = tańszy
    explicit_similar_hit: bool = False
    reasons: list[str] = field(default_factory=list)


def best_per_100ml(p: Perfume) -> float | None:
    """Zwraca najlepszą dostępną cenę za 100 ml (spójnie dla nagłówka i silnika porównań)."""
    from src.models import effective_perfumehub_price_per_100ml  # noqa: PLC0415

    _pr, _vol, per100, src = _resolve_offer_pricing_with_source(p)
    if src == "own" and per100 is not None and per100 > 0:
        return round(float(per100), 2)
    ph = effective_perfumehub_price_per_100ml(p.metrics)
    return round(float(ph), 2) if (ph is not None and ph > 0) else None


def _best_per_100ml(p: Perfume) -> float | None:
    return best_per_100ml(p)


def _explicit_name_match(a: str, b: str) -> bool:
    """Dopasowanie pełnej nazwy lub frazy ≥2 tokenów na granicach słów (chroni np. 'oud' vs 'oud wood')."""
    if not a or not b:
        return False
    if a == b:
        return True
    toks_a = a.split()
    toks_b = b.split()
    short, long_ = (toks_a, toks_b) if len(toks_a) <= len(toks_b) else (toks_b, toks_a)
    if len(short) < 2:
        return False
    return f" {' '.join(short)} " in f" {' '.join(long_)} "


def find_alternatives(
    target: Perfume,
    candidates: Sequence[Perfume],
    *,
    min_similarity_pct: int = 35,
    only_cheaper: bool = False,
    limit: int = 20,
) -> list[DupeCandidate]:
    """Znajduje najbliższe DNA i tańsze zamienniki dla wybranego zapachu."""
    tgt_acc = build_accord_vector(target, max_accords=8, default_pct=50.0)
    tgt_norm = vector_norm(tgt_acc)
    tgt_notes = build_note_set(target)
    tgt_sim_keys = {normalize_key(s) for s in target.similar_perfumes if normalize_key(s)}
    tgt_title_key = normalize_key(target.display_title)
    tgt_off_key = normalize_key(target.official_name)
    tgt_price = _best_per_100ml(target)

    out: list[DupeCandidate] = []
    for cand in candidates:
        if cand is target or (cand.id is not None and target.id is not None and cand.id == target.id):
            continue
        cand_title_key = normalize_key(cand.display_title)
        cand_off_key = normalize_key(cand.official_name)
        cand_sim_keys = {normalize_key(cs) for cs in cand.similar_perfumes if normalize_key(cs)}
        explicit_hit = bool(
            (cand_title_key and any(_explicit_name_match(cand_title_key, sk) for sk in tgt_sim_keys))
            or (cand_off_key and any(_explicit_name_match(cand_off_key, sk) for sk in tgt_sim_keys))
            or (tgt_title_key and any(_explicit_name_match(tgt_title_key, ck) for ck in cand_sim_keys))
            or (tgt_off_key and any(_explicit_name_match(tgt_off_key, ck) for ck in cand_sim_keys))
        )

        cand_acc = build_accord_vector(cand, max_accords=8, default_pct=50.0)
        cand_notes = build_note_set(cand)
        acc_sim = cosine_similarity(tgt_acc, cand_acc, norm_a=tgt_norm)
        note_sim = jaccard_similarity(tgt_notes, cand_notes)
        base_score = 0.65 * acc_sim + 0.35 * note_sim
        if explicit_hit:
            base_score = max(base_score, 0.72) + 0.12
        sim_pct = max(0, min(100, round(base_score * 100.0)))
        if sim_pct < max(0, int(min_similarity_pct)):
            continue

        cand_price = _best_per_100ml(cand)
        savings: float | None = None
        if tgt_price is not None and cand_price is not None and tgt_price > 0:
            savings = round(((tgt_price - cand_price) / tgt_price) * 100.0, 1)
        if only_cheaper and (savings is None or savings <= 0):
            continue

        reasons: list[str] = []
        if explicit_hit:
            reasons.append("Fragrantica: podobny")
        if acc_sim >= 0.45:
            reasons.append(f"Akordy {round(acc_sim * 100)}%")
        if note_sim >= 0.25:
            reasons.append(f"Nuty {round(note_sim * 100)}%")
        if savings is not None and savings > 0:
            reasons.append(f"-{savings:.0f}% taniej")
        out.append(
            DupeCandidate(
                perfume=cand,
                similarity_pct=sim_pct,
                target_per_100ml=tgt_price,
                candidate_per_100ml=cand_price,
                savings_pct=savings,
                explicit_similar_hit=explicit_hit,
                reasons=reasons,
            )
        )

    out.sort(key=lambda c: (not c.explicit_similar_hit, -c.similarity_pct, -(c.savings_pct or -999.0)))
    return out[: max(1, int(limit))]
