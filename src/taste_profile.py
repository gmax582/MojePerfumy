"""Analizator prawdziwego DNA gustu, rzutowanie PCA 2D kolekcji oraz predyktor oceny (czysty Python)."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from src.models import Perfume
from src.ranking_engine import DEFAULT_BETA, DEFAULT_MU, PerfumeRatingStats
from src.scent_vectors import build_accord_vector, build_note_set
from src.text_utils import normalize_key

_TIER_TO_SCORE: dict[str, float] = {"S": 9.5, "A": 8.0, "B": 6.5, "C": 4.8, "D": 2.8}


@dataclass(frozen=True)
class FeatureAffinity:
    """Wpływ danej cechy (akord, nuta, perfumiarz, marka) na rzeczywiste oceny użytkownika."""

    kind: str  # "accord" | "note" | "perfumer" | "brand"
    key: str
    label: str
    sample_count: int
    avg_score: float
    delta_vs_baseline: float  # >0 = lubisz, <0 = unikasz


@dataclass(frozen=True)
class TasteProfileReport:
    """Pełna analiza preferencji oparta na ocenach Areny / użytkownika / tierach."""

    scored_count: int
    baseline_score: float
    loved_accords: list[FeatureAffinity] = field(default_factory=list)
    disliked_accords: list[FeatureAffinity] = field(default_factory=list)
    loved_notes: list[FeatureAffinity] = field(default_factory=list)
    disliked_notes: list[FeatureAffinity] = field(default_factory=list)
    loved_perfumers: list[FeatureAffinity] = field(default_factory=list)
    disliked_perfumers: list[FeatureAffinity] = field(default_factory=list)
    loved_brands: list[FeatureAffinity] = field(default_factory=list)
    disliked_brands: list[FeatureAffinity] = field(default_factory=list)
    all_affinities: list[FeatureAffinity] = field(default_factory=list)
    score_by_key: dict[str, float] = field(default_factory=dict)  # "accord:..." / "note:..." / "brand:..." -> delta


@dataclass(frozen=True)
class MapPoint2D:
    """Punkt na interaktywnej mapie zapachowej 2D."""

    perfume: Perfume
    x: float  # [-1.0, 1.0]
    y: float  # [-1.0, 1.0]
    group: str  # "owned" | "wishlist" | "shop"
    score: float | None = None


@dataclass(frozen=True)
class TastePrediction:
    """Przewidywanie „Czy mi się spodoba?” dla kandydata na podstawie pozytywnych i negatywnych preferencji."""

    perfume: Perfume
    predicted_score_10: float  # 0..10
    match_pct: int  # 0..100
    positive_drivers: list[str] = field(default_factory=list)
    negative_drivers: list[str] = field(default_factory=list)


def _perfume_preference_score(p: Perfume, arena_stats_by_id: dict[int, PerfumeRatingStats]) -> float | None:
    """Mapuje ocenę Areny (BT), user_rating lub tier na spójną skalę 0..10."""
    st = arena_stats_by_id.get(int(p.id)) if p.id is not None else None
    if st is not None and st.sessions_count > 0:
        # Normalizacja wyniku BT z zakresu ~[-2.5, +2.5] do [1.0, 9.8]
        z_bt = (float(st.mu) - DEFAULT_MU) / DEFAULT_BETA
        bt_scaled = max(1.0, min(9.8, 5.4 + z_bt * 1.8))
        if p.user_rating > 0:
            return round(0.65 * bt_scaled + 0.35 * float(p.user_rating), 2)
        return round(bt_scaled, 2)
    if p.user_rating > 0:
        return round(float(p.user_rating), 2)
    if p.tier in _TIER_TO_SCORE:
        return _TIER_TO_SCORE[p.tier]
    return None


def _split_perfumers(raw: str) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    for part in raw.replace(";", ",").split(","):
        s = part.strip()
        if s and s.casefold() not in ("unknown", "nieznany", "n/a", "-", "—"):
            out.append(s)
    return out


def analyze_taste_profile(
    owned_perfumes: Sequence[Perfume],
    *,
    arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
    min_samples: int = 2,
    shrinkage: float = 1.5,
) -> TasteProfileReport:
    """Wylicza pozytywne i negatywne czynniki gustu z regularyzacją bayesowską względem średniej."""
    stats_map = arena_stats_by_id or {}
    scored_items: list[tuple[Perfume, float]] = []
    for p in owned_perfumes:
        sc = _perfume_preference_score(p, stats_map)
        if sc is not None:
            scored_items.append((p, sc))

    if len(scored_items) < 2:
        return TasteProfileReport(scored_count=len(scored_items), baseline_score=5.5)

    baseline = sum(sc for _, sc in scored_items) / len(scored_items)
    buckets: dict[tuple[str, str], list[float]] = defaultdict(list)
    labels: dict[tuple[str, str], str] = {}

    for p, sc in scored_items:
        for acc in p.accords[:6]:
            k = normalize_key(acc.name)
            if k:
                buckets[("accord", k)].append(sc)
                labels.setdefault(("accord", k), acc.name.strip())
        seen_notes: set[str] = set()
        for note in p.notes.all_notes():
            k = normalize_key(note)
            if k and k not in seen_notes:
                seen_notes.add(k)
                buckets[("note", k)].append(sc)
                labels.setdefault(("note", k), note.strip())
        for pf in _split_perfumers(p.perfumer):
            k = normalize_key(pf)
            if k:
                buckets[("perfumer", k)].append(sc)
                labels.setdefault(("perfumer", k), pf)
        brand_clean = (p.brand or "").strip()
        bk = normalize_key(brand_clean)
        if bk and brand_clean.casefold() not in ("unknown", "nieznany", "n/a", "-", "—"):
            buckets[("brand", bk)].append(sc)
            labels.setdefault(("brand", bk), brand_clean)

    by_kind: dict[str, list[FeatureAffinity]] = defaultdict(list)
    score_by_key: dict[str, float] = {}
    for (kind, k), vals in buckets.items():
        n = len(vals)
        if n < max(1, int(min_samples)):
            continue
        raw_avg = sum(vals) / n
        # Regularyzacja bayesowska: małe próbki ściągane ku średniej kolekcji
        shrunk_delta = ((raw_avg - baseline) * n) / (n + shrinkage)
        aff = FeatureAffinity(
            kind=kind,
            key=k,
            label=labels[(kind, k)],
            sample_count=n,
            avg_score=round(raw_avg, 2),
            delta_vs_baseline=round(shrunk_delta, 2),
        )
        by_kind[kind].append(aff)
        score_by_key[f"{kind}:{k}"] = aff.delta_vs_baseline

    def _split_top(kind: str) -> tuple[list[FeatureAffinity], list[FeatureAffinity]]:
        arr = by_kind.get(kind, [])
        loved = sorted([x for x in arr if x.delta_vs_baseline > 0.05], key=lambda x: (-x.delta_vs_baseline, -x.sample_count))[:10]
        disliked = sorted([x for x in arr if x.delta_vs_baseline < -0.05], key=lambda x: (x.delta_vs_baseline, -x.sample_count))[:10]
        return loved, disliked

    la, da = _split_top("accord")
    ln, dn = _split_top("note")
    lp, dp = _split_top("perfumer")
    lb, db = _split_top("brand")
    all_aff = [x for arr in by_kind.values() for x in arr]
    return TasteProfileReport(
        scored_count=len(scored_items),
        baseline_score=round(baseline, 2),
        loved_accords=la,
        disliked_accords=da,
        loved_notes=ln,
        disliked_notes=dn,
        loved_perfumers=lp,
        disliked_perfumers=dp,
        loved_brands=lb,
        disliked_brands=db,
        all_affinities=all_aff,
        score_by_key=score_by_key,
    )


def predict_taste_score(perfume: Perfume, report: TasteProfileReport) -> TastePrediction:
    """Przewiduje ocenę kandydata na podstawie pozytywnych i negatywnych wag DNA użytkownika."""
    if report.scored_count < 2 or not report.score_by_key:
        return TastePrediction(perfume=perfume, predicted_score_10=5.5, match_pct=0)

    pos_hits: list[tuple[float, str]] = []
    neg_hits: list[tuple[float, str]] = []
    total_delta = 0.0
    hits_weight = 0.0
    total_features = 0
    matched_features = 0

    for acc in perfume.accords[:6]:
        k = normalize_key(acc.name)
        if not k:
            continue
        total_features += 1
        d = report.score_by_key.get(f"accord:{k}")
        if d is None:
            continue
        matched_features += 1
        w = max(0.3, min(1.0, (float(acc.percentage) if acc.percentage else 60.0) / 100.0)) * 1.3
        total_delta += d * w
        hits_weight += w
        if d > 0.08:
            pos_hits.append((d * w, f"{acc.name} ({d:+.2f})"))
        elif d < -0.08:
            neg_hits.append((d * w, f"{acc.name} ({d:+.2f})"))

    seen_n: set[str] = set()
    for note in perfume.notes.all_notes():
        k = normalize_key(note)
        if not k or k in seen_n:
            continue
        seen_n.add(k)
        total_features += 1
        d = report.score_by_key.get(f"note:{k}")
        if d is None:
            continue
        matched_features += 1
        w = 0.55
        total_delta += d * w
        hits_weight += w
        if d > 0.12:
            pos_hits.append((d * w, f"{note} ({d:+.2f})"))
        elif d < -0.12:
            neg_hits.append((d * w, f"{note} ({d:+.2f})"))

    for pf in _split_perfumers(perfume.perfumer):
        pk = normalize_key(pf)
        if not pk:
            continue
        total_features += 1
        d = report.score_by_key.get(f"perfumer:{pk}")
        if d is not None:
            matched_features += 1
            total_delta += d * 0.9
            hits_weight += 0.9
            if d > 0.08:
                pos_hits.append((d * 0.9, f"nos: {pf} ({d:+.2f})"))
            elif d < -0.08:
                neg_hits.append((d * 0.9, f"nos: {pf} ({d:+.2f})"))

    brand_clean = (perfume.brand or "").strip()
    bk = normalize_key(brand_clean)
    if bk and brand_clean.casefold() not in ("unknown", "nieznany", "n/a", "-", "—"):
        total_features += 1
        d = report.score_by_key.get(f"brand:{bk}")
        if d is not None:
            matched_features += 1
            total_delta += d * 0.65
            hits_weight += 0.65
            if d > 0.08:
                pos_hits.append((d * 0.65, f"marka: {brand_clean} ({d:+.2f})"))
            elif d < -0.08:
                neg_hits.append((d * 0.65, f"marka: {brand_clean} ({d:+.2f})"))

    adj = (total_delta / max(1.0, hits_weight)) if hits_weight > 0 else 0.0
    pred = max(0.5, min(10.0, report.baseline_score + adj))
    coverage_pct = round((matched_features / total_features) * 100.0) if total_features > 0 else 0
    match_pct = max(0, min(100, coverage_pct))
    pos_hits.sort(key=lambda x: -x[0])
    neg_hits.sort(key=lambda x: x[0])
    return TastePrediction(
        perfume=perfume,
        predicted_score_10=round(pred, 2),
        match_pct=match_pct,
        positive_drivers=[s for _, s in pos_hits[:4]],
        negative_drivers=[s for _, s in neg_hits[:4]],
    )


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


def _power_iter(cov: list[list[float]], *, seed: int = 1, iters: int = 35) -> list[float]:
    d = len(cov)
    vec = [math.sin((i + 1) * (seed + 1.37)) + 0.25 for i in range(d)]
    for _ in range(iters):
        nxt = [_dot(row, vec) for row in cov]
        norm = math.sqrt(sum(x * x for x in nxt))
        if norm <= 1e-12:
            break
        vec = [x / norm for x in nxt]
    return vec


def compute_scent_map_2d(
    owned_perfumes: Sequence[Perfume],
    *,
    overlay_perfumes: Sequence[Perfume] = (),
    arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
    max_features: int = 36,
) -> list[MapPoint2D]:
    """Rzutuje perfumy na płaszczyznę 2D metodą PCA w czystym Pythonie (akordy + kluczowe nuty)."""
    stats_map = arena_stats_by_id or {}
    all_items: list[tuple[Perfume, str]] = [(p, "owned") for p in owned_perfumes]
    all_items.extend((p, p.list_type if p.list_type in ("owned", "wishlist", "shop") else "shop") for p in overlay_perfumes)
    if not all_items:
        return []

    freq: dict[str, int] = defaultdict(int)
    raw_vecs: list[dict[str, float]] = []
    for p, _grp in all_items:
        v: dict[str, float] = {}
        for k, val in build_accord_vector(p, max_accords=6, default_pct=55.0, scale_100=True).items():
            v[f"a:{k}"] = val * 1.4
            freq[f"a:{k}"] += 1
        for nk in sorted(build_note_set(p)):
            v[f"n:{nk}"] = 0.55
            freq[f"n:{nk}"] += 1
        raw_vecs.append(v)

    top_feats = [k for k, _cnt in sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))[:max_features]]
    d = len(top_feats)
    if d < 2 or len(owned_perfumes) < 2:
        pts: list[MapPoint2D] = []
        n = max(1, len(all_items))
        for idx, (p, grp) in enumerate(all_items):
            ang = (2.0 * math.pi * idx) / n
            pts.append(MapPoint2D(perfume=p, x=math.cos(ang) * 0.65, y=math.sin(ang) * 0.65, group=grp, score=_perfume_preference_score(p, stats_map)))
        return pts

    f_idx = {k: i for i, k in enumerate(top_feats)}
    mat = [[0.0] * d for _ in range(len(all_items))]
    for r, v in enumerate(raw_vecs):
        for k, val in v.items():
            j = f_idx.get(k)
            if j is not None:
                mat[r][j] = val

    # Centruj na podstawie kolekcji własnej
    own_n = max(1, len(owned_perfumes))
    means = [sum(mat[r][j] for r in range(len(owned_perfumes))) / own_n for j in range(d)]
    centered = [[mat[r][j] - means[j] for j in range(d)] for r in range(len(all_items))]
    own_c = centered[: len(owned_perfumes)]

    cov = [[0.0] * d for _ in range(d)]
    for row in own_c:
        for i in range(d):
            ri = row[i]
            if ri == 0.0:
                continue
            for j in range(i, d):
                cov[i][j] += ri * row[j]
    for i in range(d):
        for j in range(i, d):
            cov[i][j] /= max(1, own_n - 1)
            cov[j][i] = cov[i][j]

    pc1 = _power_iter(cov, seed=1)
    lam1 = _dot(pc1, [_dot(row, pc1) for row in cov])
    cov2 = [[cov[i][j] - lam1 * pc1[i] * pc1[j] for j in range(d)] for i in range(d)]
    pc2 = _power_iter(cov2, seed=2)
    # Jawna ortogonalizacja Grama-Schmidta względem pc1
    proj = _dot(pc2, pc1)
    pc2 = [x - proj * y for x, y in zip(pc2, pc1, strict=False)]
    n2 = math.sqrt(sum(x * x for x in pc2))
    pc2 = [x / n2 for x in pc2] if n2 > 1e-12 else [0.0] * d

    xs = [_dot(row, pc1) for row in centered]
    ys = [_dot(row, pc2) for row in centered]
    max_abs_x = max(1e-6, max(abs(v) for v in xs))
    max_abs_y = max(1e-6, max(abs(v) for v in ys))

    return [
        MapPoint2D(
            perfume=p,
            x=round(xs[i] / max_abs_x, 4),
            y=round(ys[i] / max_abs_y, 4),
            group=grp,
            score=_perfume_preference_score(p, stats_map),
        )
        for i, (p, grp) in enumerate(all_items)
    ]
