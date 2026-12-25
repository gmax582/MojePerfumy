"""Inteligentny Doradca Dnia (SOTD — Scent of the Day) dobierający zapachy z kolekcji."""

from __future__ import annotations

import random
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from src.models import Perfume, days_since_date
from src.ranking_engine import PerfumeRatingStats
from src.text_utils import normalize_key

SEASON_LABELS_PL: dict[str, str] = {
    "winter": "Zima",
    "spring": "Wiosna",
    "summer": "Lato",
    "autumn": "Jesień",
}

TIME_OF_DAY_LABELS_PL: dict[str, str] = {
    "day": "Dzień",
    "night": "Wieczór",
}

_TIER_BONUS: dict[str, float] = {"S": 18.0, "A": 12.0, "B": 6.0, "C": 1.0, "D": -4.0}


def detect_current_season(month: int | None = None) -> str:
    """Rozpoznaje bieżącą porę roku na podstawie miesiąca (1–12)."""
    m = month if month is not None else datetime.now(tz=UTC).astimezone().month
    if m in (12, 1, 2):
        return "winter"
    if m in (3, 4, 5):
        return "spring"
    if m in (6, 7, 8):
        return "summer"
    return "autumn"


@dataclass
class SotdRecommendation:
    """Pojedyncza rekomendacja zapachu na dziś z uzasadnieniem."""

    perfume: Perfume
    score: float
    reasons: list[str] = field(default_factory=list)
    days_since_worn: int | None = None


def _to_naive_local(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def _format_worn_ago_pl(days_ago: int) -> str:
    if days_ago <= 0:
        return "noszony dzisiaj"
    if days_ago == 1:
        return "noszony wczoraj"
    return f"noszony {days_ago} dni temu"


def recommend_sotd(
    perfumes: Sequence[Perfume],
    *,
    season: str = "",
    time_of_day: str = "",
    tag: str = "",
    skip_recent_days: int = 5,
    last_worn_at: dict[int, str] | None = None,
    arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
    top_k: int = 3,
    now_dt: datetime | None = None,
    rng: random.Random | None = None,
    excluded_ids: Iterable[int] | None = None,
    weather: object | None = None,
) -> list[SotdRecommendation]:
    """Zwraca Top K najlepiej dopasowanych perfum z kolekcji na dzisiejszy dzień."""
    if not perfumes:
        return []
    excl_set = {int(x) for x in excluded_ids} if excluded_ids else set()
    base_list = [p for p in perfumes if not (p.id is not None and int(p.id) in excl_set)] if excl_set else list(perfumes)
    if not base_list:
        return []
    # Pomiń puste flakony (remaining_pct == 0), chyba że cała kolekcja jest pusta
    non_empty = [p for p in base_list if p.remaining_pct != 0]
    pool = non_empty if non_empty else base_list
    only_empty_fallback = not non_empty

    rng_obj = rng or random.Random()
    now_ref = _to_naive_local(now_dt) if now_dt is not None else datetime.now(tz=UTC).astimezone().replace(tzinfo=None)
    worn_map = last_worn_at or {}
    arena_map = arena_stats_by_id or {}
    from src.collection_filter import parse_search_query  # noqa: PLC0415

    tag_inc_tokens, tag_exc_tokens = parse_search_query(tag)
    tag_inc_pats = [re.compile(rf"(?<![a-z0-9]){re.escape(t)}") for t in tag_inc_tokens]
    tag_exc_pats = [re.compile(rf"(?<![a-z0-9]){re.escape(t)}") for t in tag_exc_tokens]
    tag_pat = tag_inc_pats[0] if len(tag_inc_pats) == 1 else None
    skip_days = max(0, int(skip_recent_days))

    scored: list[tuple[bool, SotdRecommendation]] = []
    for p in pool:
        pid = int(p.id) if p.id is not None else -1
        days_ago = days_since_date(worn_map[pid], now_ref) if pid in worn_map else None
        priority_reasons: list[str] = []
        reasons: list[str] = []
        score = 50.0

        if only_empty_fallback:
            priority_reasons.append("pusty flakon (0%)")

        # 1. Dopasowanie do pory roku — ciągła, monotoniczna krzywa + rozróżnienie braku danych od jawnego 0%
        if season in SEASON_LABELS_PL:
            if not p.metrics.seasons:
                score += 6.0  # brak jakichkolwiek danych sezonowych — neutralny
            else:
                s_val = max(0.0, min(100.0, float(p.metrics.seasons.get(season, 0.0) or 0.0)))
                score += (s_val / 100.0) * 32.0
                if s_val < 15.0:
                    score -= (15.0 - s_val) * 0.25
                if s_val >= 55.0:
                    reasons.append(f"{SEASON_LABELS_PL[season]} ({round(s_val)}%)")

        # 2. Dopasowanie do pory dnia
        if time_of_day in TIME_OF_DAY_LABELS_PL:
            if p.metrics.time_of_day:
                t_val = max(0.0, min(100.0, float(p.metrics.time_of_day.get(time_of_day, 0.0) or 0.0)))
                score += (t_val / 100.0) * 20.0
                if t_val >= 55.0:
                    reasons.append(TIME_OF_DAY_LABELS_PL[time_of_day])
            else:
                score += 4.0

        # 3. Dopasowanie tagów / okazji / akordów / nut (AND dla fraz + wykluczanie '-słowo')
        tag_matched = False
        if tag_inc_pats or tag_exc_pats:
            user_tags_norm = [normalize_key(t) for t in p.user_tags]
            accords_norm = [normalize_key(a.name) for a in p.accords[:8]]
            notes_norm = [normalize_key(n) for n in p.notes.all_notes()]
            all_searchable = [*user_tags_norm, *accords_norm, *notes_norm, normalize_key(p.display_title)]
            excluded_hit = any(any(ep.search(x) for x in all_searchable) for ep in tag_exc_pats)
            if excluded_hit:
                continue
            if not tag_inc_pats:
                tag_matched = True
            else:
                hits_all = True
                hit_kind = ""
                for pat in tag_inc_pats:
                    if any(pat.search(t) for t in user_tags_norm):
                        hit_kind = hit_kind or "Tag"
                    elif any(pat.search(a) for a in accords_norm):
                        hit_kind = hit_kind or "Akord"
                    elif any(pat.search(n) for n in notes_norm):
                        hit_kind = hit_kind or "Nuta"
                    else:
                        hits_all = False
                        break
                if hits_all:
                    score += 28.0 if hit_kind == "Tag" else (18.0 if hit_kind == "Akord" else 14.0)
                    tag_matched = True
                    reasons.append(f"{hit_kind}: {tag.strip()}")
                else:
                    score -= 14.0
        _ = tag_pat

        # 4. Jakość zapachu: Arena Bradley-Terry > własna ocena > Fragrantica (fallback)
        st = arena_map.get(pid)
        if st is not None and st.sessions_count > 0:
            score += max(-15.0, min(28.0, (st.display_score - 1500) / 14.0))
            if 1 <= st.rank_index <= 10:
                reasons.append(f"#{st.rank_index} w Arenie ({st.display_score} pkt)")
        elif p.user_rating > 0:
            score += (p.user_rating - 5.0) * 3.5
            if p.user_rating >= 8.0:
                reasons.append(f"Ocena {p.user_rating:.1f}/10")
        elif p.metrics.fragrantica_rating is not None and p.metrics.fragrantica_rating > 0:
            score += (p.metrics.fragrantica_rating - 3.5) * 8.0
            if p.metrics.fragrantica_rating >= 4.2:
                reasons.append(f"Fragrantica {p.metrics.fragrantica_rating:.2f}/5")

        if p.tier in _TIER_BONUS:
            score += _TIER_BONUS[p.tier]
            if p.tier in ("S", "A") and not any("Arenie" in r for r in reasons):
                reasons.append(f"Tier {p.tier}")

        # 5. Świeżość rotacji (ostrzeżenie o niedawnym noszeniu ma priorytet przed ucięciem [:3])
        if days_ago is not None:
            if skip_days > 0 and days_ago < skip_days:
                score -= 65.0 + (skip_days - days_ago) * 8.0
                priority_reasons.append(_format_worn_ago_pl(days_ago))
            elif days_ago >= 14:
                score += min(14.0, days_ago * 0.4)
                priority_reasons.append(f"nienoszony od {days_ago} dni")
        else:
            score += 5.0
            reasons.append("jeszcze nielogowany")

        # 6. Miękkie uwzględnienie wilgotności / deszczu / wiatru (spójne z CurrentWeather.advisory_text)
        if weather is not None:
            temp_c = getattr(weather, "temp_c", None)
            hum = getattr(weather, "humidity_pct", None)
            precip = float(getattr(weather, "precipitation_mm", 0.0) or 0.0)
            wind = float(getattr(weather, "wind_kmh", 0.0) or 0.0)
            sil = p.metrics.effective_sillage_10()
            lon = p.metrics.effective_longevity_10()
            warm_hum = hum is not None and float(hum) >= 75.0 and (temp_c is None or float(temp_c) >= 18.0)
            if warm_hum and sil is not None:
                if sil <= 6.5:
                    score += 4.0
                    reasons.append("komfortowy przy ciepłej wilgoci")
                elif sil >= 8.5:
                    score -= 3.5
            if wind >= 25.0 and ((lon is not None and lon >= 7.0) or (sil is not None and sil >= 7.0)):
                score += 3.5
                reasons.append("trzyma bazę na wietrze")
            if precip >= 0.2 or str(getattr(weather, "condition", "")).casefold() in ("deszcz", "burza"):
                acc_low = {a.name.strip().casefold() for a in p.accords[:5]}
                if acc_low & {"woody", "drzewny", "amber", "ambrowy", "warm spicy", "ciepły korzenny", "vanilla", "waniliowy"}:
                    score += 3.0
                    reasons.append("ciepły / drzewny na deszcz")
                elif acc_low & {"citrus", "cytrusowy"} and len(acc_low & {"woody", "drzewny", "amber", "ambrowy"}) == 0:
                    score -= 2.0

        score += rng_obj.uniform(0.0, 4.5)
        final_reasons = [*priority_reasons, *reasons][:3]
        rec = SotdRecommendation(perfume=p, score=round(score, 2), reasons=final_reasons, days_since_worn=days_ago)
        scored.append((tag_matched, rec))

    if tag_inc_pats:
        matching_only = [rec for matched, rec in scored if matched]
        matching_only.sort(key=lambda r: (-r.score, r.perfume.rank_position, r.perfume.id or 0))
        return matching_only[: max(1, int(top_k))]

    all_recs = [rec for _, rec in scored]
    all_recs.sort(key=lambda r: (-r.score, r.perfume.rank_position, r.perfume.id or 0))
    return all_recs[: max(1, int(top_k))]
