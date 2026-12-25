"""Trener Nosa & generator pytań quizowych / ślepych wskazówek z kolekcji użytkownika."""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass

from src.models import Perfume
from src.text_utils import normalize_key


@dataclass(frozen=True)
class QuizQuestion:
    """Pojedyncze pytanie wielokrotnego wyboru o kolekcję."""

    category: str  # "note" | "perfumer" | "year" | "accord"
    prompt: str
    options: list[str]
    correct_index: int
    explanation: str
    perfume_id: int | None = None


@dataclass(frozen=True)
class BlindGuessCard:
    """Zagadka typu „Zgadnij z blottera” z narastającymi podpowiedziami."""

    perfume: Perfume
    clues: list[str]


def generate_quiz_question(
    owned_perfumes: Sequence[Perfume],
    *,
    category: str = "",
    rng: random.Random | None = None,
) -> QuizQuestion | None:
    """Generuje losowe pytanie o kolekcję (z bezpiecznym fallbackiem dla małych baz)."""
    if len(owned_perfumes) < 2:
        return None
    r = rng or random.Random()
    by_cat = {
        "note": _build_note_q,
        "accord": _build_accord_q,
        "perfumer": _build_perfumer_q,
        "year": _build_year_q,
    }
    if category in by_cat:
        return by_cat[category](owned_perfumes, r)
    builders = list(by_cat.values())
    r.shuffle(builders)
    for fn in builders:
        q = fn(owned_perfumes, r)
        if q is not None:
            return q
    return None


def _build_note_q(pool: Sequence[Perfume], r: random.Random) -> QuizQuestion | None:
    with_notes = [p for p in pool if p.notes.all_notes()]
    if len(with_notes) < 2:
        return None
    target = r.choice(with_notes)
    note = r.choice(target.notes.all_notes())
    nk = normalize_key(note)
    distractors = [p for p in pool if p is not target and nk not in {normalize_key(n) for n in p.notes.all_notes()}]
    if not distractors:
        return None
    chosen = [target, *r.sample(distractors, min(3, len(distractors)))]
    r.shuffle(chosen)
    return QuizQuestion(
        category="note",
        prompt=f"Który z poniższych zapachów zawiera nutę: „{note}”?",
        options=[p.display_title for p in chosen],
        correct_index=chosen.index(target),
        explanation=f"{target.display_title} zawiera w składzie nutę „{note}”.",
        perfume_id=int(target.id) if target.id is not None else None,
    )


def _build_accord_q(pool: Sequence[Perfume], r: random.Random) -> QuizQuestion | None:
    with_acc = [p for p in pool if p.accords]
    if len(with_acc) < 2:
        return None
    target = r.choice(with_acc)
    top_acc = target.accords[0].name
    ak = normalize_key(top_acc)
    distractors = [p for p in pool if p is not target and ak not in {normalize_key(a.name) for a in p.accords}]
    if not distractors:
        return None
    chosen = [target, *r.sample(distractors, min(3, len(distractors)))]
    r.shuffle(chosen)
    return QuizQuestion(
        category="accord",
        prompt=f"W którym zapachu jednym z głównych akordów jest „{top_acc}”?",
        options=[p.display_title for p in chosen],
        correct_index=chosen.index(target),
        explanation=f"Główny akord {target.display_title} to „{top_acc}”.",
        perfume_id=int(target.id) if target.id is not None else None,
    )


def _build_perfumer_q(pool: Sequence[Perfume], r: random.Random) -> QuizQuestion | None:
    with_pf = [p for p in pool if p.perfumer.strip() and p.perfumer.casefold() not in ("unknown", "nieznany")]
    names = sorted({p.perfumer.strip() for p in with_pf})
    if not with_pf or len(names) < 2:
        return None
    target = r.choice(with_pf)
    correct = target.perfumer.strip()
    others = [n for n in names if n != correct]
    opts = [correct, *r.sample(others, min(3, len(others)))]
    r.shuffle(opts)
    return QuizQuestion(
        category="perfumer",
        prompt=f"Który perfumiarz stworzył „{target.display_title}”?",
        options=opts,
        correct_index=opts.index(correct),
        explanation=f"Autorem „{target.display_title}” jest {correct}.",
        perfume_id=int(target.id) if target.id is not None else None,
    )


def _build_year_q(pool: Sequence[Perfume], r: random.Random) -> QuizQuestion | None:
    with_yr = [p for p in pool if p.release_year.strip().isdigit()]
    years = sorted({p.release_year.strip() for p in with_yr})
    if not with_yr or len(years) < 2:
        return None
    target = r.choice(with_yr)
    correct = target.release_year.strip()
    others = [y for y in years if y != correct]
    opts = [correct, *r.sample(others, min(3, len(others)))]
    r.shuffle(opts)
    return QuizQuestion(
        category="year",
        prompt=f"W którym roku miał premierę „{target.display_title}”?",
        options=opts,
        correct_index=opts.index(correct),
        explanation=f"Premiera „{target.display_title}”: {correct}.",
        perfume_id=int(target.id) if target.id is not None else None,
    )


def build_blind_guess_card(owned_perfumes: Sequence[Perfume], *, rng: random.Random | None = None) -> BlindGuessCard | None:
    if not owned_perfumes:
        return None
    p = (rng or random.Random()).choice(list(owned_perfumes))
    clues: list[str] = []
    if p.family:
        clues.append(f"Rodzina: {p.family}")
    if p.accords:
        clues.append("Akordy: " + ", ".join(a.name for a in p.accords[:4]))
    if p.notes.middle or p.notes.top:
        clues.append("Nuty otwarcia/serca: " + ", ".join((p.notes.top + p.notes.middle)[:5]))
    if p.notes.base:
        clues.append("Nuty bazy: " + ", ".join(p.notes.base[:4]))
    if p.brand:
        clues.append(f"Marka: {p.brand}")
    if p.release_year:
        clues.append(f"Rok premiery: {p.release_year}")
    if not clues:
        clues.append(f"Forma / pojemność: {p.item_kind or 'zapach'} {p.volume}".strip())
    return BlindGuessCard(perfume=p, clues=clues)
