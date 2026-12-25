"""Silnik Asystenta Prezentowego (Gift Concierge): dobór prezentu z twardym wykluczeniem nut i budżetem."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from src.models import Perfume
from src.shopping_cart import _resolve_offer_pricing_with_source
from src.text_utils import canonicalize_scent_token, normalize_key

_FEMALE_GENDER_RE = re.compile(r"\b(?:kobiet\w*|damsk\w*|women|woman|female|her)\b")
_MALE_GENDER_RE = re.compile(r"\b(?:mezczyzn\w*|mesk\w*|men|man|male|him)\b")
_UNISEX_GENDER_RE = re.compile(r"\b(?:unisex|uniseks)\b")


@dataclass(frozen=True)
class GiftSuggestion:
    perfume: Perfume
    score: int
    price_pln: float | None
    reasons: list[str] = field(default_factory=list)


def _split_terms(raw: str) -> list[str]:
    out: list[str] = []
    for part in (raw or "").replace(";", ",").split(","):
        k = normalize_key(part)
        if k:
            out.append(k)
    return out


def _term_in_haystack(term: str, haystack: str, canon_tokens: set[str] | None = None) -> bool:
    """Dopasowanie wyrazowe na granicach słów lub po tokenie kanonicznym PL↔EN (zapobiega oud→cloud, rose→tuberose)."""
    if not term:
        return False
    if canon_tokens:
        ct = canonicalize_scent_token(term)
        if ct and ct in canon_tokens:
            return True
    if not haystack:
        return False
    return bool(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", haystack))


def _gender_category(raw_gender: str) -> str:
    ng = normalize_key(raw_gender)
    if not ng:
        return ""
    if _UNISEX_GENDER_RE.search(ng):
        return "unisex"
    has_f = bool(_FEMALE_GENDER_RE.search(ng))
    has_m = bool(_MALE_GENDER_RE.search(ng))
    if has_f and has_m:
        return "unisex"
    if has_f:
        return "female"
    if has_m:
        return "male"
    return ""


def recommend_gifts(
    candidates: Sequence[Perfume],
    *,
    liked_keywords: str = "",
    avoided_keywords: str = "",
    gender_pref: str = "",  # "" | "kobiety" | "mężczyźni" | "unisex"
    strict_gender: bool = False,
    budget_pln: float | None = None,
    include_unpriced: bool = False,
    limit: int = 12,
) -> list[GiftSuggestion]:
    """Dobiera prezenty dla osoby spoza aplikacji (twarde wykluczenie nut, płeć, budżet)."""
    liked = _split_terms(liked_keywords)
    avoided = _split_terms(avoided_keywords)
    pref_cat = _gender_category(gender_pref)
    has_budget = budget_pln is not None and budget_pln > 0

    results: list[GiftSuggestion] = []
    for p in candidates:
        raw_tokens = [
            *(a.name for a in p.accords),
            *p.notes.all_notes(),
            *p.user_tags,
            p.family,
        ]
        canon_tokens = {ct for tok in raw_tokens if (ct := canonicalize_scent_token(tok))}
        hay = normalize_key(
            " ".join(
                [
                    p.display_title,
                    p.brand,
                    p.family,
                    " ".join(a.name for a in p.accords),
                    " ".join(p.notes.all_notes()),
                    " ".join(p.user_tags),
                ]
            )
        )
        if avoided and any(_term_in_haystack(av, hay, canon_tokens) for av in avoided):
            continue

        pr, _vol, _p100, _src = _resolve_offer_pricing_with_source(p)
        if has_budget:
            if pr is None:
                if not include_unpriced:
                    continue
            elif pr > budget_pln:  # type: ignore[operator]
                continue

        sc = 40
        reasons: list[str] = []
        if pref_cat:
            cand_cat = _gender_category(p.gender)
            if cand_cat == pref_cat or cand_cat == "unisex":
                sc += 15
                reasons.append(f"Płeć: {p.gender}")
            elif cand_cat:
                if strict_gender:
                    continue
                sc -= 20

        matched_likes = [lk for lk in liked if _term_in_haystack(lk, hay, canon_tokens)]
        if matched_likes:
            sc += min(40, len(matched_likes) * 14)
            reasons.append("Pasuje: " + ", ".join(matched_likes[:3]))

        if p.metrics.fragrantica_rating is not None and p.metrics.fragrantica_rating >= 4.0:
            sc += round((p.metrics.fragrantica_rating - 3.8) * 18.0)
            reasons.append(f"Ocena {p.metrics.fragrantica_rating:.2f}/5")

        if pr is not None:
            reasons.append(f"{pr:.0f} zł")
        elif has_budget and include_unpriced:
            reasons.append("brak ceny")

        results.append(
            GiftSuggestion(
                perfume=p,
                score=max(0, min(100, sc)),
                price_pln=round(float(pr), 2) if pr is not None else None,
                reasons=reasons,
            )
        )

    results.sort(
        key=lambda g: (
            g.price_pln is None if (has_budget and include_unpriced) else False,
            -g.score,
            g.price_pln if g.price_pln is not None else 1e9,
        )
    )
    return results[: max(1, int(limit))]
