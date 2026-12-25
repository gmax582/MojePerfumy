"""Atlas Nut, Materiałów i Perfumiarzy — indeks współwystępowania i średnich ocen kolekcji."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from src.models import Perfume
from src.ranking_engine import PerfumeRatingStats
from src.text_utils import normalize_key

_TIER_NUM = {"S": 9.5, "A": 8.0, "B": 6.5, "C": 4.8, "D": 2.8}


@dataclass(frozen=True)
class AtlasTermDossier:
    """Pełne dossier nuty, materiału, słowa charakteru lub perfumiarza."""

    kind: str  # "note" | "material" | "character" | "perfumer"
    label: str
    perfumes: list[Perfume] = field(default_factory=list)
    companions: list[tuple[str, int]] = field(default_factory=list)
    companion_refs: list[tuple[str, str, int]] = field(default_factory=list)
    avg_score: float | None = None


def _terms_for_perfume(p: Perfume) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for n in p.notes.all_notes():
        k = normalize_key(n)
        if k and ("note", k) not in seen:
            seen.add(("note", k))
            out.append(("note", n.strip()))
    for m in p.signature_materials:
        k = normalize_key(m)
        if k and ("material", k) not in seen:
            seen.add(("material", k))
            out.append(("material", m.strip()))
    for cw in p.character_words:
        k = normalize_key(cw)
        if k and ("character", k) not in seen:
            seen.add(("character", k))
            out.append(("character", cw.strip()))
    for raw in p.perfumer.replace(";", ",").split(","):
        pf = raw.strip()
        k = normalize_key(pf)
        if k and pf.casefold() not in ("unknown", "nieznany", "n/a", "-", "—") and ("perfumer", k) not in seen:
            seen.add(("perfumer", k))
            out.append(("perfumer", pf))
    return out


class ScentAtlasIndex:
    """Indeks przekrojowy łączący nuty, materiały, słowa charakteru i perfumiarzy."""

    def __init__(
        self,
        perfumes: Sequence[Perfume],
        *,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
    ) -> None:
        self._by_term: dict[tuple[str, str], list[Perfume]] = defaultdict(list)
        self._labels: dict[tuple[str, str], str] = {}
        self._companions: dict[tuple[str, str], Counter[tuple[str, str]]] = defaultdict(Counter)
        self._stats = arena_stats_by_id or {}

        for p in perfumes:
            terms = _terms_for_perfume(p)
            term_keys = [(kind, normalize_key(lbl), lbl) for kind, lbl in terms]
            for kind, k, lbl in term_keys:
                self._by_term[(kind, k)].append(p)
                self._labels.setdefault((kind, k), lbl)
                for ok, ok_key, ok_lbl in term_keys:
                    if ok_key != k:
                        self._labels.setdefault((ok, ok_key), ok_lbl)
                        self._companions[(kind, k)][(ok, ok_key)] += 1

    def list_terms(self, *, kind: str = "", query: str = "", limit: int | None = 80) -> list[tuple[str, str, int]]:
        q = normalize_key(query)
        rows: list[tuple[str, str, int]] = []
        for (tk, k), items in self._by_term.items():
            if kind and tk != kind:
                continue
            lbl = self._labels[(tk, k)]
            if q and q not in k:
                continue
            rows.append((tk, lbl, len(items)))
        rows.sort(key=lambda r: (-r[2], r[1].casefold()))
        if limit is None:
            return rows
        return rows[: max(1, int(limit))]

    def count_terms(self, *, kind: str = "", query: str = "") -> int:
        q = normalize_key(query)
        cnt = 0
        for tk, k in self._by_term:
            if kind and tk != kind:
                continue
            if q and q not in k:
                continue
            cnt += 1
        return cnt

    def get_dossier(self, kind: str, label: str) -> AtlasTermDossier | None:
        from src.taste_profile import _perfume_preference_score  # noqa: PLC0415

        k = normalize_key(label)
        items = self._by_term.get((kind, k))
        if not items:
            return None
        scores: list[float] = []
        for p in items:
            sc = _perfume_preference_score(p, self._stats)
            if sc is not None:
                scores.append(float(sc))
        avg_sc = round(sum(scores) / len(scores), 2) if scores else None
        top_comps = self._companions[(kind, k)].most_common(12)
        companions = [(self._labels.get(ck, ck[1]), cnt) for ck, cnt in top_comps]
        companion_refs = [(ck[0], self._labels.get(ck, ck[1]), cnt) for ck, cnt in top_comps]
        return AtlasTermDossier(
            kind=kind,
            label=self._labels[(kind, k)],
            perfumes=list(items),
            companions=companions,
            companion_refs=companion_refs,
            avg_score=avg_sc,
        )
