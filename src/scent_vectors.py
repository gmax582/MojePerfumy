"""Wspólne narzędzia budowy wektorów akordów/nut i obliczania podobieństwa kosinusowego / Jaccarda."""

from __future__ import annotations

import math

from src.models import Perfume
from src.text_utils import canonicalize_scent_token


def build_accord_vector(
    perfume: Perfume,
    *,
    max_accords: int | None = 8,
    default_pct: float = 50.0,
    min_pct: float = 0.0,
    scale_100: bool = False,
) -> dict[str, float]:
    """Buduje znormalizowany (kanoniczny PL↔EN) wektor akordów perfuma posortowany malejąco wg wagi."""
    ordered = sorted(
        perfume.accords,
        key=lambda a: (
            -(float(a.percentage) if (a.percentage is not None and math.isfinite(float(a.percentage))) else default_pct),
        ),
    )
    accords = ordered[:max_accords] if max_accords is not None else ordered
    vec: dict[str, float] = {}
    for acc in accords:
        key = canonicalize_scent_token(acc.name)
        if not key:
            continue
        raw_val = float(acc.percentage) if acc.percentage is not None else default_pct
        if not math.isfinite(raw_val) or raw_val < 0.0:
            raw_val = default_pct
        val = max(min_pct, raw_val)
        if scale_100:
            val /= 100.0
        if val > vec.get(key, -1.0):
            vec[key] = val
    return vec


def build_note_set(perfume: Perfume) -> set[str]:
    """Zwraca zbiór kanonicznych (PL↔EN) nazw nut zapachowych perfuma."""
    out: set[str] = set()
    for note in perfume.notes.all_notes():
        key = canonicalize_scent_token(note)
        if key:
            out.add(key)
    return out


def vector_norm(vec: dict[str, float]) -> float:
    """Zwraca normę euklidesową L2 wektora słownikowego."""
    if not vec:
        return 0.0
    return math.sqrt(sum(v * v for v in vec.values()))


def cosine_similarity(
    va: dict[str, float],
    vb: dict[str, float],
    *,
    norm_a: float | None = None,
    norm_b: float | None = None,
) -> float:
    """Podobieństwo kosinusowe dwóch rzadkich wektorów z opcjonalnymi prekomputowanymi normami."""
    if not va or not vb:
        return 0.0
    smaller, larger = (va, vb) if len(va) <= len(vb) else (vb, va)
    dot = 0.0
    for k, val in smaller.items():
        other = larger.get(k)
        if other is not None:
            dot += val * other
    if dot <= 0.0:
        return 0.0
    na = norm_a if norm_a is not None else vector_norm(va)
    nb = norm_b if norm_b is not None else vector_norm(vb)
    return max(0.0, min(1.0, dot / (na * nb))) if (na > 0.0 and nb > 0.0) else 0.0


def jaccard_similarity(sa: set[str], sb: set[str]) -> float:
    """Współczynnik Jaccarda dla dwóch zbiorów nut."""
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    if inter == 0:
        return 0.0
    return inter / (len(sa) + len(sb) - inter)
