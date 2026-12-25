"""Modele danych aplikacji MojePerfumy."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from src.url_utils import css_color_to_hex, is_safe_http_url

VALID_TIERS: tuple[str, ...] = ("S", "A", "B", "C", "D")
VALID_LIST_TYPES: tuple[str, ...] = ("owned", "wishlist", "shop")
ITEM_KINDS: tuple[str, ...] = ("", "Flakon", "Odlewka", "Próbka", "Tester", "Miniatura", "Zestaw")
SAMPLE_KIND_KEYS: frozenset[str] = frozenset(
    {"odlewka", "probka", "próbka", "miniatura", "miniaturka", "dekant", "decant", "fiolka", "sample"}
)
REMAINING_PCT_PRESETS: tuple[tuple[int, str], ...] = (
    (100, "100% — Pełny"),
    (75, "75%"),
    (50, "50% — Połowa"),
    (25, "25%"),
    (10, "10% — Końcówka"),
    (0, "0% — Pusty"),
)
QUICK_TAGS: tuple[str, ...] = (
    "Na co dzień",
    "Wieczór",
    "Randka",
    "Biuro",
    "Zima",
    "Lato",
    "Signature",
    "Komplementy",
    "Do dokupienia",
)
DEFAULT_SHOP_NAME = "Sklep główny"
MAX_SHOP_NAME_LEN = 48
MAX_SHOP_NOTES_LEN = 240
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
LIST_TYPE_LABELS: dict[str, str] = {
    "owned": "Kolekcja",
    "wishlist": "Lista życzeń",
    "shop": "Oferta sklepu",
}


def validate_shop_name(name: str) -> str:
    """Waliduje i normalizuje nazwę sklepu / sprzedawcy (1–48 znaków, bez znaków kontrolnych)."""
    if not isinstance(name, str):
        raise ValueError("Nazwa sklepu musi być tekstem.")
    if any(ord(ch) < 32 and ch not in (" ", "\t") for ch in name) or "\x7f" in name:
        raise ValueError("Nazwa sklepu zawiera niedozwolone znaki kontrolne.")
    cleaned = " ".join(name.strip().split())
    if not cleaned:
        raise ValueError("Nazwa sklepu nie może być pusta.")
    if len(cleaned) > MAX_SHOP_NAME_LEN:
        raise ValueError(f"Nazwa sklepu może mieć maksymalnie {MAX_SHOP_NAME_LEN} znaków.")
    return cleaned


def sanitize_shop_name_fallback(raw: str) -> str:
    """Czyści nazwę sklepu ze znaków sterujących i przycina do MAX_SHOP_NAME_LEN (bez rzucania wyjątku)."""
    if not isinstance(raw, str):
        return ""
    no_ctrl = _CONTROL_CHARS_RE.sub(" ", raw)
    return " ".join(no_ctrl.split())[:MAX_SHOP_NAME_LEN]


def validate_shop_notes(notes: str | None) -> str:
    """Czyści i przycina opcjonalną notatkę sklepu (np. kontakt, koszty wysyłki, szkło)."""
    if not isinstance(notes, str):
        return ""
    cleaned = " ".join(notes.strip().split())
    return cleaned[:MAX_SHOP_NOTES_LEN]


def validate_shop_store_url(url: str | None) -> str:
    """Waliduje opcjonalny adres WWW sklepu/ogłoszenia (akceptuje wyłącznie http/https lub pusty tekst)."""
    if not isinstance(url, str):
        return ""
    cleaned = url.strip()
    if not cleaned:
        return ""
    if any(ord(ch) < 32 for ch in cleaned) or "\x7f" in cleaned:
        raise ValueError("Adres URL sklepu zawiera niedozwolone znaki kontrolne.")
    low = cleaned.lower()
    if not low.startswith(("http://", "https://")):
        raise ValueError("Adres sklepu musi zaczynać się od http:// lub https://.")
    return cleaned[:500]

PERFUMEHUB_METRIC_ATTRS: tuple[str, ...] = (
    "perfumehub_price_pln",
    "perfumehub_volume_ml",
    "perfumehub_price_per_100ml",
    "perfumehub_best_per_100ml",
    "perfumehub_offer_count",
    "perfumehub_variant_label",
    "perfumehub_variants",
)

PARFUMO_MANUAL_METRIC_ATTRS: tuple[str, ...] = (
    "parfumo_scent",
    "parfumo_longevity",
    "parfumo_sillage",
    "parfumo_bottle",
    "parfumo_value",
    "parfumo_masculine",
    "parfumo_modern",
)

PARFUMO_METRIC_ATTRS: tuple[str, ...] = (
    "parfumo_scent",
    "parfumo_scent_votes",
    "parfumo_longevity",
    "parfumo_longevity_votes",
    "parfumo_sillage",
    "parfumo_sillage_votes",
    "parfumo_bottle",
    "parfumo_value",
    "parfumo_masculine",
    "parfumo_modern",
)


def _safe_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return num if math.isfinite(num) else default


_MAX_SAFE_INT = 2**62
_MIN_SAFE_INT = -(2**62)


def _safe_int(value: Any, default: int = 0, *, lo: int = _MIN_SAFE_INT, hi: int = _MAX_SAFE_INT) -> int:
    if value is None or value == "" or isinstance(value, bool):
        return default
    try:
        if isinstance(value, int):
            if value < lo or value > hi:
                return default
            return value
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(num) or num < lo or num > hi:
        return default
    return int(num)


def _clamp_opt(value: float | None, lo: float, hi: float) -> float | None:
    if value is None:
        return None
    return max(lo, min(hi, value))


def _safe_http_url_str(value: Any) -> str:
    if not value or not isinstance(value, str):
        return ""
    cleaned = value.strip()
    return cleaned if is_safe_http_url(cleaned) else ""


def _safe_color_str(value: Any, default: str) -> str:
    if not value or not isinstance(value, str):
        return default
    return css_color_to_hex(value, default)


def _safe_str_list(value: Any, *, dedup_ci: bool = False, max_items: int = 200, max_item_len: int = 240) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for x in value:
        if x is None or isinstance(x, (dict, list, tuple, set)):
            continue
        s = str(x).strip()[:max_item_len]
        if not s:
            continue
        if dedup_ci:
            k = s.lower()
            if k in seen:
                continue
            seen.add(k)
        out.append(s)
        if len(out) >= max_items:
            break
    return out


def _safe_float_dict(value: Any, *, lo: float = 0.0, hi: float = 100.0, max_items: int = 16) -> dict[str, float]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, float] = {}
    for k, v in value.items():
        if len(out) >= max_items:
            break
        fv = _safe_float(v)
        if fv is not None:
            out[str(k)[:64]] = max(lo, min(hi, fv))
    return out


def _safe_perfumehub_variants(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value[:12]:
        if not isinstance(item, dict):
            continue
        vol = _safe_float(item.get("volume_ml"))
        pr = _safe_float(item.get("price_pln"))
        per100 = _safe_float(item.get("per_100ml"))
        if vol is None or vol <= 0 or vol > 100_000.0 or pr is None or pr <= 0 or pr > 1_000_000.0:
            continue
        if per100 is None or per100 <= 0 or per100 > 1_000_000.0:
            computed = (pr / vol) * 100.0
            if not math.isfinite(computed) or computed <= 0 or computed > 1_000_000.0:
                continue
            per100 = round(computed, 2)
        out.append(
            {
                "label": str(item.get("label", "") or f"{vol:g} ml").strip(),
                "volume_ml": round(vol, 2),
                "price_pln": round(pr, 2),
                "per_100ml": round(per100, 2),
                "kind": str(item.get("kind", "flakon") or "flakon").strip(),
                "url": _safe_http_url_str(item.get("url", "")),
            }
        )
    return out


@dataclass
class Accord:
    """Pojedynczy akord zapachowy (np. ambrowy 100%)."""

    name: str
    percentage: float = 0.0
    color: str = "#c89b3c"
    text_color: str = "#ffffff"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "percentage": round(self.percentage, 1),
            "color": self.color,
            "text_color": self.text_color,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Accord:
        pct = _safe_float(data.get("percentage"), 0.0)
        return cls(
            name=str(data.get("name", "") or "").strip(),
            percentage=max(0.0, min(100.0, pct if pct is not None else 0.0)),
            color=_safe_color_str(data.get("color"), "#c89b3c"),
            text_color=_safe_color_str(data.get("text_color"), "#ffffff"),
        )


@dataclass
class PerfumeNotes:
    """Piramida nut zapachowych."""

    top: list[str] = field(default_factory=list)
    middle: list[str] = field(default_factory=list)
    base: list[str] = field(default_factory=list)
    general: list[str] = field(default_factory=list)

    def has_any(self) -> bool:
        return bool(self.top or self.middle or self.base or self.general)

    def all_notes(self) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for group in (self.top, self.middle, self.base, self.general):
            for note in group:
                key = note.strip().lower()
                if key and key not in seen:
                    seen.add(key)
                    result.append(note.strip())
        return result

    def to_dict(self) -> dict[str, list[str]]:
        return {
            "top": list(self.top),
            "middle": list(self.middle),
            "base": list(self.base),
            "general": list(self.general),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> PerfumeNotes:
        if not isinstance(data, dict):
            return cls()
        return cls(
            top=_safe_str_list(data.get("top")),
            middle=_safe_str_list(data.get("middle")),
            base=_safe_str_list(data.get("base")),
            general=_safe_str_list(data.get("general")),
        )


@dataclass
class PerformanceMetrics:
    """Parametry i oceny społeczności (Fragrantica, Parfumo, Scento)."""

    fragrantica_rating: float | None = None  # skala 0-5
    fragrantica_votes: int = 0
    parfumo_scent: float | None = None  # skala 0-10
    parfumo_scent_votes: int = 0
    parfumo_longevity: float | None = None  # skala 0-10
    parfumo_longevity_votes: int = 0
    parfumo_sillage: float | None = None  # skala 0-10
    parfumo_sillage_votes: int = 0
    parfumo_bottle: float | None = None  # skala 0-10
    parfumo_value: float | None = None  # skala 0-10
    parfumo_masculine: float | None = None  # % Masculine (Audience & Style), 0..100
    parfumo_modern: float | None = None  # % Modern (Audience & Style), 0..100
    longevity_score_5: float | None = None  # skala 1-5 z recenzji Fragrantica
    sillage_score_5: float | None = None  # skala 1-5 z recenzji Fragrantica
    seasons: dict[str, float] = field(default_factory=dict)  # winter, spring, summer, autumn -> 0..100
    time_of_day: dict[str, float] = field(default_factory=dict)  # day, night -> 0..100
    gender_votes: dict[str, float] = field(default_factory=dict)  # male, male_unisex, unisex, female_unisex, female -> %
    perfumehub_price_pln: float | None = None
    perfumehub_volume_ml: float | None = None
    perfumehub_price_per_100ml: float | None = None
    perfumehub_best_per_100ml: float | None = None
    perfumehub_offer_count: int = 0
    perfumehub_variant_label: str = ""
    perfumehub_variants: list[dict[str, Any]] = field(default_factory=list)

    def effective_longevity_10(self) -> float | None:
        """Zwraca trwałość znormalizowaną do skali 0-10 (Parfumo lub fallback z Fragrantica)."""
        if self.parfumo_longevity is not None:
            return self.parfumo_longevity
        if self.longevity_score_5 is not None:
            return round(self.longevity_score_5 * 2.0, 2)
        return None

    def effective_sillage_10(self) -> float | None:
        """Zwraca projekcję znormalizowaną do skali 0-10 (Parfumo lub fallback z Fragrantica)."""
        if self.parfumo_sillage is not None:
            return self.parfumo_sillage
        if self.sillage_score_5 is not None:
            return round(self.sillage_score_5 * 2.0, 2)
        return None

    def smart_community_score(self) -> float | None:
        """Złożona ocena społeczności w skali 0-10: 45% Fragrantica + 45% Parfumo + 10% trwałość.

        Stosuje wygładzanie bayesowskie po liczbie głosów (m=25, prior=7.5), aby pojedyncze
        skrajne głosy nie wyprzedzały dobrze ocenianych klasyków z setkami głosów.
        """
        prior = 7.5
        smooth_m = 25.0

        def _smooth(score_10: float, votes: int) -> float:
            if votes <= 0:
                return score_10
            return (votes * score_10 + smooth_m * prior) / (votes + smooth_m)

        components: list[tuple[float, float]] = []
        if self.fragrantica_rating is not None and self.fragrantica_rating > 0:
            components.append((0.45, _smooth(self.fragrantica_rating * 2.0, self.fragrantica_votes)))
        if self.parfumo_scent is not None and self.parfumo_scent > 0:
            components.append((0.45, _smooth(self.parfumo_scent, self.parfumo_scent_votes)))
        if not components:
            return None

        longevity = self.effective_longevity_10()
        if longevity is not None and longevity > 0:
            components.append((0.10, longevity))

        total_w = sum(w for w, _ in components)
        return sum(w * s for w, s in components) / total_w

    def has_manual_parfumo_data(self) -> bool:
        return any(getattr(self, attr) is not None for attr in PARFUMO_MANUAL_METRIC_ATTRS)

    def has_parfumo_metrics(self) -> bool:
        """True gdy zapisano jakiekolwiek oceny lub głosy z Parfumo."""
        return self.has_manual_parfumo_data() or any(
            getattr(self, attr, 0) > 0
            for attr in ("parfumo_scent_votes", "parfumo_longevity_votes", "parfumo_sillage_votes")
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "fragrantica_rating": self.fragrantica_rating,
            "fragrantica_votes": self.fragrantica_votes,
            "parfumo_scent": self.parfumo_scent,
            "parfumo_scent_votes": self.parfumo_scent_votes,
            "parfumo_longevity": self.parfumo_longevity,
            "parfumo_longevity_votes": self.parfumo_longevity_votes,
            "parfumo_sillage": self.parfumo_sillage,
            "parfumo_sillage_votes": self.parfumo_sillage_votes,
            "parfumo_bottle": self.parfumo_bottle,
            "parfumo_value": self.parfumo_value,
            "parfumo_masculine": self.parfumo_masculine,
            "parfumo_modern": self.parfumo_modern,
            "longevity_score_5": self.longevity_score_5,
            "sillage_score_5": self.sillage_score_5,
            "seasons": dict(self.seasons),
            "time_of_day": dict(self.time_of_day),
            "gender_votes": dict(self.gender_votes),
            "perfumehub_price_pln": self.perfumehub_price_pln,
            "perfumehub_volume_ml": self.perfumehub_volume_ml,
            "perfumehub_price_per_100ml": self.perfumehub_price_per_100ml,
            "perfumehub_best_per_100ml": self.perfumehub_best_per_100ml,
            "perfumehub_offer_count": self.perfumehub_offer_count,
            "perfumehub_variant_label": self.perfumehub_variant_label,
            "perfumehub_variants": list(self.perfumehub_variants),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> PerformanceMetrics:
        if not isinstance(data, dict):
            return cls()
        return cls(
            fragrantica_rating=_clamp_opt(_safe_float(data.get("fragrantica_rating")), 0.0, 5.0),
            fragrantica_votes=max(0, _safe_int(data.get("fragrantica_votes"), 0)),
            parfumo_scent=_clamp_opt(_safe_float(data.get("parfumo_scent")), 0.0, 10.0),
            parfumo_scent_votes=max(0, _safe_int(data.get("parfumo_scent_votes"), 0)),
            parfumo_longevity=_clamp_opt(_safe_float(data.get("parfumo_longevity")), 0.0, 10.0),
            parfumo_longevity_votes=max(0, _safe_int(data.get("parfumo_longevity_votes"), 0)),
            parfumo_sillage=_clamp_opt(_safe_float(data.get("parfumo_sillage")), 0.0, 10.0),
            parfumo_sillage_votes=max(0, _safe_int(data.get("parfumo_sillage_votes"), 0)),
            parfumo_bottle=_clamp_opt(_safe_float(data.get("parfumo_bottle")), 0.0, 10.0),
            parfumo_value=_clamp_opt(_safe_float(data.get("parfumo_value")), 0.0, 10.0),
            parfumo_masculine=_clamp_opt(_safe_float(data.get("parfumo_masculine")), 0.0, 100.0),
            parfumo_modern=_clamp_opt(_safe_float(data.get("parfumo_modern")), 0.0, 100.0),
            longevity_score_5=_clamp_opt(_safe_float(data.get("longevity_score_5")), 0.0, 5.0),
            sillage_score_5=_clamp_opt(_safe_float(data.get("sillage_score_5")), 0.0, 5.0),
            seasons=_safe_float_dict(data.get("seasons")),
            time_of_day=_safe_float_dict(data.get("time_of_day")),
            gender_votes=_safe_float_dict(data.get("gender_votes")),
            perfumehub_price_pln=_clamp_opt(_safe_float(data.get("perfumehub_price_pln")), 0.0, 100_000.0),
            perfumehub_volume_ml=_clamp_opt(_safe_float(data.get("perfumehub_volume_ml")), 0.0, 10_000.0),
            perfumehub_price_per_100ml=_clamp_opt(_safe_float(data.get("perfumehub_price_per_100ml")), 0.0, 200_000.0),
            perfumehub_best_per_100ml=_clamp_opt(_safe_float(data.get("perfumehub_best_per_100ml")), 0.0, 200_000.0),
            perfumehub_offer_count=max(0, _safe_int(data.get("perfumehub_offer_count"), 0)),
            perfumehub_variant_label=str(data.get("perfumehub_variant_label", "") or "").strip(),
            perfumehub_variants=_safe_perfumehub_variants(data.get("perfumehub_variants")),
        )


@dataclass
class UserProfile:
    """Profil domownika z własną kolekcją, listą życzeń, motywem i opcjonalnym PIN-em."""

    id: int | None = None
    name: str = ""
    avatar_icon: str = ""  # emoji np. "🌸" lub "" (wtedy wyświetlane są inicjały)
    avatar_color: str = "#E5B55C"
    theme: str = "dark"  # "dark" | "light"
    has_pin: bool = False
    pin_hint: str = ""
    created_at: str = ""
    last_used_at: str = ""
    owned_count: int = 0
    wishlist_count: int = 0
    shop_count: int = 0
    shops_count: int = 0

    @property
    def initials(self) -> str:
        parts = [w for w in self.name.strip().split() if w]
        if not parts:
            return "?"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[1][0]).upper()


@dataclass
class Shop:
    """Sklep, sprzedawca lub stragan (np. 'dv44') przypisany do profilu użytkownika."""

    id: int | None = None
    profile_id: int = 1
    name: str = ""
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    item_count: int = 0
    shipping_cost_pln: float = 0.0
    free_shipping_threshold_pln: float | None = None
    store_url: str = ""


@dataclass
class Perfume:
    """Główny model perfum w kolekcji, na liście życzeń lub w ofercie sklepu."""

    id: int | None = None
    profile_id: int = 1
    name: str = ""
    raw_input: str = ""
    brand: str = ""
    official_name: str = ""
    list_type: str = "owned"  # 'owned', 'wishlist' lub 'shop'
    shop_id: int | None = None  # ID sklepu w tabeli shops (tylko dla list_type == 'shop')
    shop_name: str = ""  # Nazwa sklepu/sprzedawcy (np. 'dv44'), dołączana z tabeli shops
    rank_position: int = 0
    tier: str = ""  # opcjonalny tier: S, A, B, C, D

    # Dane użytkownika
    user_notes: str = ""
    user_rating: float = 0.0  # skala 0-10
    volume: str = ""  # np. "1ml", "100ml"
    item_kind: str = ""  # np. "Flakon", "Odlewka", "Próbka", "Tester"
    price: str = ""  # np. "189 zł", "12 zł" (z oferty sklepu lub ręcznie)
    remaining_pct: int | None = None  # pozostały poziom płynu 0..100% (None = nieśledzony)
    user_tags: list[str] = field(default_factory=list)

    # Dane ze źródeł zewnętrznych
    fragrantica_url: str = ""
    fragrantica_en_url: str = ""
    parfumo_url: str = ""
    scento_url: str = ""
    perfumehub_url: str = ""
    image_url: str = ""
    image_local_path: str = ""

    release_year: str = ""
    gender: str = ""
    concentration: str = ""
    perfumer: str = ""
    family: str = ""
    subfamily: str = ""
    description: str = ""
    character_words: list[str] = field(default_factory=list)
    signature_materials: list[str] = field(default_factory=list)
    similar_perfumes: list[str] = field(default_factory=list)

    accords: list[Accord] = field(default_factory=list)
    notes: PerfumeNotes = field(default_factory=PerfumeNotes)
    metrics: PerformanceMetrics = field(default_factory=PerformanceMetrics)

    enrichment_status: str = "pending"  # pending | fetching | done | partial | not_found | error
    enrichment_sources: list[str] = field(default_factory=list)
    enrichment_error: str = ""
    created_at: str = ""
    updated_at: str = ""

    @property
    def display_title(self) -> str:
        return self.name.strip() or self.official_name.strip() or self.raw_input.strip()

    @property
    def primary_link(self) -> str:
        return (
            self.fragrantica_url
            or self.fragrantica_en_url
            or self.parfumo_url
            or self.scento_url
            or self.perfumehub_url
        )

    def clear_perfumehub_fields(self) -> None:
        """Czyści dane cenowe PerfumeHub przy usunięciu linku."""
        self.perfumehub_url = ""
        self.metrics.perfumehub_price_pln = None
        self.metrics.perfumehub_volume_ml = None
        self.metrics.perfumehub_price_per_100ml = None
        self.metrics.perfumehub_best_per_100ml = None
        self.metrics.perfumehub_offer_count = 0
        self.metrics.perfumehub_variant_label = ""
        self.metrics.perfumehub_variants = []

    def clear_parfumo_fields(self) -> None:
        """Czyści dane i metryki Parfumo przy zmianie zapachu lub usunięciu linku."""
        self.parfumo_url = ""
        self.metrics.parfumo_scent = None
        self.metrics.parfumo_scent_votes = 0
        self.metrics.parfumo_longevity = None
        self.metrics.parfumo_longevity_votes = 0
        self.metrics.parfumo_sillage = None
        self.metrics.parfumo_sillage_votes = 0
        self.metrics.parfumo_bottle = None
        self.metrics.parfumo_value = None
        self.metrics.parfumo_masculine = None
        self.metrics.parfumo_modern = None

    def clear_fragrantica_fields(self) -> None:
        """Czyści zewnętrzne pola specyfikacji przed zmianą linku Fragrantica na inny zapach."""
        self.brand = ""
        self.official_name = ""
        self.fragrantica_url = ""
        self.fragrantica_en_url = ""
        self.scento_url = ""
        self.image_url = ""
        self.image_local_path = ""
        self.release_year = ""
        self.gender = ""
        self.perfumer = ""
        self.family = ""
        self.subfamily = ""
        self.description = ""
        self.character_words = []
        self.signature_materials = []
        self.similar_perfumes = []
        self.accords = []
        self.notes = PerfumeNotes()
        self.metrics.fragrantica_rating = None
        self.metrics.fragrantica_votes = 0
        self.metrics.longevity_score_5 = None
        self.metrics.sillage_score_5 = None
        self.metrics.seasons = {}
        self.metrics.time_of_day = {}
        self.metrics.gender_votes = {}

    def to_export_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank_position + 1,
            "name": self.name,
            "official_name": self.official_name,
            "brand": self.brand,
            "raw_input": self.raw_input,
            "list_type": self.list_type,
            "shop_name": self.shop_name if self.list_type == "shop" else "",
            "tier": self.tier,
            "volume": self.volume,
            "item_kind": self.item_kind,
            "price": self.price,
            "remaining_pct": self.remaining_pct,
            "user_rating": self.user_rating,
            "user_notes": self.user_notes,
            "user_tags": list(self.user_tags),
            "links": {
                "fragrantica_pl": self.fragrantica_url,
                "fragrantica_com": self.fragrantica_en_url,
                "parfumo": self.parfumo_url,
                "scento": self.scento_url,
                "perfumehub": self.perfumehub_url,
            },
            "specs": {
                "release_year": self.release_year,
                "gender": self.gender,
                "concentration": self.concentration,
                "perfumer": self.perfumer,
                "family": self.family,
                "subfamily": self.subfamily,
                "description": self.description,
                "character_words": list(self.character_words),
                "signature_materials": list(self.signature_materials),
                "similar_perfumes": list(self.similar_perfumes),
            },
            "accords": [a.to_dict() for a in self.accords],
            "notes": self.notes.to_dict(),
            "metrics": self.metrics.to_dict(),
            "image_url": self.image_url,
            "enrichment_status": self.enrichment_status,
            "enrichment_sources": list(self.enrichment_sources),
            "created_at": self.created_at,
        }

    @classmethod
    def from_export_dict(cls, data: dict[str, Any]) -> Perfume:
        links = data.get("links") if isinstance(data.get("links"), dict) else {}
        specs = data.get("specs") if isinstance(data.get("specs"), dict) else {}
        raw_list_type = str(data.get("list_type", "owned") or "owned").strip().lower()
        list_type = raw_list_type if raw_list_type in VALID_LIST_TYPES else "owned"
        user_rating = _safe_float(data.get("user_rating"), 0.0)
        rank_val = max(0, _safe_int(data.get("rank"), 1, lo=1, hi=1_000_000) - 1)
        raw_tier = str(data.get("tier", "") or "").strip().upper()
        tier = raw_tier if raw_tier in VALID_TIERS else ""

        frag_pl = _safe_http_url_str(links.get("fragrantica_pl", data.get("fragrantica_url", "")))
        frag_en = _safe_http_url_str(links.get("fragrantica_com", data.get("fragrantica_en_url", "")))
        parfumo = _safe_http_url_str(links.get("parfumo", data.get("parfumo_url", "")))
        scento = _safe_http_url_str(links.get("scento", data.get("scento_url", "")))
        perfumehub = _safe_http_url_str(links.get("perfumehub", data.get("perfumehub_url", "")))
        img_url = _safe_http_url_str(data.get("image_url", ""))
        sources = _safe_str_list(data.get("enrichment_sources"))

        raw_accords = data.get("accords")
        parsed_accords = (
            [Accord.from_dict(a) for a in raw_accords[:100] if isinstance(a, dict)]
            if isinstance(raw_accords, list)
            else []
        )
        parsed_notes = PerfumeNotes.from_dict(data.get("notes"))
        parsed_metrics = PerformanceMetrics.from_dict(data.get("metrics"))

        raw_status = str(data.get("enrichment_status", "") or "").strip().lower()
        if raw_status not in ("pending", "done", "partial", "not_found", "error"):
            has_any_link = bool(frag_pl or frag_en or parfumo or scento or perfumehub)
            # Gdy w kompaktowym JSON-ie brak pola enrichment_status, rozpoznaj już wzbogacone dane
            inferred_enriched = not raw_status and bool(
                parsed_accords
                or parsed_notes.has_any()
                or parsed_metrics.fragrantica_rating is not None
                or parsed_metrics.parfumo_scent is not None
                or parsed_metrics.perfumehub_price_pln is not None
            )
            raw_status = "done" if (sources or inferred_enriched) else ("partial" if has_any_link else "pending")

        raw_shop_name = str(data.get("shop_name", "") or "").strip() if list_type == "shop" else ""
        if raw_shop_name:
            try:
                raw_shop_name = validate_shop_name(raw_shop_name)
            except ValueError:
                raw_shop_name = sanitize_shop_name_fallback(raw_shop_name)

        raw_rem = _safe_float(data.get("remaining_pct"))
        rem_pct: int | None = max(0, min(100, round(raw_rem))) if raw_rem is not None else None

        return cls(
            name=str(data.get("name", "") or "").strip(),
            official_name=str(data.get("official_name", "") or "").strip(),
            brand=str(data.get("brand", "") or "").strip(),
            raw_input=str(data.get("raw_input", data.get("name", "")) or "").strip(),
            list_type=list_type,
            shop_name=raw_shop_name,
            rank_position=rank_val,
            tier=tier,
            volume=str(data.get("volume", "") or "").strip(),
            item_kind=str(data.get("item_kind", "") or "").strip(),
            price=str(data.get("price", "") or "").strip(),
            remaining_pct=rem_pct,
            user_rating=max(0.0, min(10.0, user_rating if user_rating is not None else 0.0)),
            user_notes=str(data.get("user_notes", "") or ""),
            user_tags=_safe_str_list(data.get("user_tags"), dedup_ci=True),
            fragrantica_url=frag_pl,
            fragrantica_en_url=frag_en,
            parfumo_url=parfumo,
            scento_url=scento,
            perfumehub_url=perfumehub,
            image_url=img_url,
            release_year=str(specs.get("release_year", data.get("release_year", "")) or ""),
            gender=str(specs.get("gender", data.get("gender", "")) or ""),
            concentration=str(specs.get("concentration", data.get("concentration", "")) or ""),
            perfumer=str(specs.get("perfumer", data.get("perfumer", "")) or ""),
            family=str(specs.get("family", data.get("family", "")) or ""),
            subfamily=str(specs.get("subfamily", data.get("subfamily", "")) or ""),
            description=str(specs.get("description", data.get("description", "")) or ""),
            character_words=_safe_str_list(specs.get("character_words")),
            signature_materials=_safe_str_list(specs.get("signature_materials")),
            similar_perfumes=_safe_str_list(specs.get("similar_perfumes")),
            accords=parsed_accords,
            notes=parsed_notes,
            metrics=parsed_metrics,
            enrichment_status=raw_status,
            enrichment_sources=sources,
            created_at=str(data.get("created_at", "") or "").strip(),
        )


@dataclass
class CleanedPerfumeEntry:
    """Wynik czyszczenia pojedynczego wiersza wklejonego przez użytkownika."""

    raw_line: str
    clean_name: str
    search_query: str
    extracted_volume: str = ""
    extracted_kind: str = ""
    extracted_concentration: str = ""
    extracted_price: str = ""
    extracted_fragrantica_url: str = ""
    extracted_fragrantica_en_url: str = ""
    extracted_parfumo_url: str = ""
    extracted_perfumehub_url: str = ""
    extracted_scento_url: str = ""
    source_line_no: int = 0  # 1-based numer linii z wklejonego tekstu (0 jeśli nieznany)


@dataclass
class DuplicateMatch:
    """Informacja o wykrytym duplikacie podczas filtrowania listy sklepowej/życzeń."""

    entry: CleanedPerfumeEntry
    matched_against: str
    match_source: str  # "collection" | "wishlist" | "internal"
    similarity: float
    reason: str
    matched_line_no: int = 0  # 1-based numer linii poprzedniego wystąpienia (dla duplikatów wewnętrznych)


NOTE_ENTRY_TYPES: tuple[tuple[str, str], ...] = (
    ("start", "🧴 Start aplikacji"),
    ("opening", "🌬️ Otwarcie"),
    ("heart", "💛 Serce"),
    ("drydown", "🪵 Baza / Drydown"),
    ("projection", "📡 Projekcja"),
    ("fade", "💨 Zanik / Koniec"),
    ("note", "📝 Notatka"),
)
NOTE_ENTRY_TYPE_LABELS: dict[str, str] = dict(NOTE_ENTRY_TYPES)
VALID_NOTE_ENTRY_TYPES: tuple[str, ...] = tuple(k for k, _ in NOTE_ENTRY_TYPES)


@dataclass
class PerfumeNoteEntry:
    """Pojedynczy wpis w dzienniku notatek i osi czasu projekcji perfuma."""

    id: int | None = None
    profile_id: int = 1
    perfume_id: int = 0
    session_id: int | None = None
    entry_type: str = "note"
    content: str = ""
    created_at: str = ""  # lokalny ISO: YYYY-MM-DDTHH:MM:SS


def parse_note_timestamp(iso_str: str) -> datetime | None:
    """Parsuje znacznik czasu notatki (lokalny ISO, UTC lub z offsetem +/-HH:MM) do spójnego lokalnego naive datetime."""
    raw = (iso_str or "").strip()
    if not raw:
        return None
    cleaned = raw.replace(" ", "T")
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
    except (ValueError, OSError, OverflowError):
        return None
    return dt


def days_since_date(iso_ts: str, now_dt: datetime) -> int | None:
    """Zwraca liczbę dni kalendarzowych od timestampu ISO-8601 do now_dt (minimum 0 lub None)."""
    dt = parse_note_timestamp(iso_ts)
    if dt is None:
        return None
    now_local = now_dt.astimezone().replace(tzinfo=None) if now_dt.tzinfo is not None else now_dt
    return max(0, (now_local.date() - dt.date()).days)


def format_elapsed_duration(start_iso: str, end_iso: str) -> str:
    """Zwraca czytelny czas od aplikacji (np. '+0h 00m', '+2h 15m'); pusty napis dla różnicy < 0 lub > 24h."""
    dt_start = parse_note_timestamp(start_iso)
    dt_end = parse_note_timestamp(end_iso)
    if dt_start is None or dt_end is None:
        return ""
    diff_sec = int((dt_end - dt_start).total_seconds())
    if diff_sec < 0 or diff_sec > 24 * 3600:
        return ""
    total_min = diff_sec // 60
    hours, minutes = divmod(total_min, 60)
    return f"+{hours}h {minutes:02d}m"


def compute_note_timelines(entries: Sequence[PerfumeNoteEntry]) -> list[tuple[PerfumeNoteEntry, str]]:
    """Paruje każdy wpis z czasem od ostatniego punktu startowego ('start' lub 1. wpisu z tego dnia w oknie 24h).

    Zwraca listę w tej samej kolejności co wejście `entries`.
    """
    if not entries:
        return []

    indexed = [(idx, entry, parse_note_timestamp(entry.created_at)) for idx, entry in enumerate(entries)]
    # Sortuj chronologicznie rosnąco wg sparsowanego datetime (odporne na mieszane formaty Z / offset / spacja)
    indexed.sort(
        key=lambda triple: (
            (0, triple[2], triple[1].id or 0, triple[0])
            if triple[2] is not None
            else (1, triple[1].id or 0, triple[0])
        )
    )

    elapsed_by_idx: dict[int, str] = {}
    anchor_dt: datetime | None = None
    anchor_iso: str = ""
    anchor_day: str = ""

    for orig_idx, entry, dt in indexed:
        if dt is None:
            elapsed_by_idx[orig_idx] = ""
            continue
        day_str = dt.strftime("%Y-%m-%d")

        if entry.entry_type == "start":
            anchor_dt = dt
            anchor_iso = entry.created_at
            anchor_day = day_str
            elapsed_by_idx[orig_idx] = "+0h 00m"
            continue

        # Jeśli brak kotwicy lub upłynęło > 24h (lub inny dzień bez aktywnego startu < 24h) -> nowa kotwica dzienna
        if anchor_dt is None or (dt - anchor_dt).total_seconds() > 24 * 3600 or (dt - anchor_dt).total_seconds() < 0:
            anchor_dt = dt
            anchor_iso = entry.created_at
            anchor_day = day_str
            elapsed_by_idx[orig_idx] = ""
            continue

        if day_str != anchor_day and (dt - anchor_dt).total_seconds() > 18 * 3600:
            anchor_dt = dt
            anchor_iso = entry.created_at
            anchor_day = day_str
            elapsed_by_idx[orig_idx] = ""
            continue

        elapsed_by_idx[orig_idx] = format_elapsed_duration(anchor_iso, entry.created_at)

    return [(entry, elapsed_by_idx.get(idx, "")) for idx, entry in enumerate(entries)]


_VOL_MULT_ML_RE = re.compile(r"(?<![a-zA-Z0-9])(\d{1,2})\s*[x×]\s*(\d+(?:[.,]\d{1,2})?)\s*ml\b", re.IGNORECASE)
_VOL_FRAC_ML_RE = re.compile(r"(?<![\d/])(1)\s*/\s*(2|4)\s*ml\b", re.IGNORECASE)
_VOL_PARTIAL_ML_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*/\s*\d+(?:[.,]\d{1,2})?\s*ml\b", re.IGNORECASE)
_VOL_ML_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*ml\b", re.IGNORECASE)
_VOL_FL_OZ_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*(?:fl\.?\s*oz\.?|oz\b)", re.IGNORECASE)
_FOREIGN_CURRENCY_RE = re.compile(r"(?:€|\$|£|\b(?:eur|usd|gbp|chf|czk|nok|sek|dkk)\b)", re.IGNORECASE)
_PRICE_NUM_BODY = (
    r"(?<![\d.,-])("
    r"[1-9]\d{0,2}(?:\.\d{3})+(?:,\d{1,2})?"
    r"|[1-9]\d{0,2}(?:,\d{3})+(?:\.\d{1,2})?"
    r"|[1-9]\d{0,2}(?:[\s\xa0]\d{3})+(?:[.,]\d{1,2})?"
    r"|\d+(?:[.,]\d{1,3})?"
    r")(?![\d]|[.,]\d)"
)
_PRICE_THOUSANDS_RE = re.compile(_PRICE_NUM_BODY)
_PRICE_PLN_ADJACENT_RE = re.compile(rf"{_PRICE_NUM_BODY}\s*(?:zł|zl|pln)\b(?!\s*/\s*(?:\d+\s*)?ml\b)", re.IGNORECASE)
_DOT_THOUSANDS_RE = re.compile(r"^[1-9]\d{0,2}(?:\.\d{3})+(?:,\d{1,2})?$")
_COMMA_THOUSANDS_RE = re.compile(r"^[1-9]\d{0,2}(?:,\d{3})+(?:\.\d{1,2})?$")


def parse_volume_ml(volume_text: str) -> float | None:
    """Parsuje pojemność w mililitrach z tekstu (np. '100ml', '2x50ml', '50/100ml', '1/2 ml', '3.4 fl. oz.')."""
    raw = (volume_text or "").strip()
    if not raw:
        return None
    m_mult = _VOL_MULT_ML_RE.search(raw)
    if m_mult:
        try:
            val = float(int(m_mult.group(1))) * float(m_mult.group(2).replace(",", "."))
            return round(val, 2) if 0.1 <= val <= 2000.0 else None
        except ValueError:
            return None
    m_frac = _VOL_FRAC_ML_RE.search(raw)
    if m_frac:
        return round(float(m_frac.group(1)) / float(m_frac.group(2)), 2)
    # Pojemność ubytkowa (np. '50/100ml' -> pozostałe 50 ml płynu)
    m_partial = _VOL_PARTIAL_ML_RE.search(raw)
    if m_partial:
        try:
            val = float(m_partial.group(1).replace(",", "."))
            return val if 0.1 <= val <= 2000.0 else None
        except ValueError:
            return None
    m = _VOL_ML_RE.search(raw)
    if m:
        try:
            val = float(m.group(1).replace(",", "."))
            return val if 0.1 <= val <= 2000.0 else None
        except ValueError:
            return None
    m_oz = _VOL_FL_OZ_RE.search(raw)
    if m_oz:
        try:
            val = round(float(m_oz.group(1).replace(",", ".")) * 29.5735, 1)
            return val if 0.1 <= val <= 2000.0 else None
        except ValueError:
            return None
    return None


def parse_price_pln(price_text: str) -> float | None:
    """Parsuje cenę w PLN z tekstu oferty (np. '95 zł', '89,90 PLN', '1.200 zł'). Odrzuca obce waluty (EUR/USD/GBP) i zł/ml."""
    raw = (price_text or "").strip()
    if not raw:
        return None
    # Jeśli podano sumę po znaku '=', preferuj kwotę końcową
    candidates = [raw.rsplit("=", 1)[1].strip(), raw] if "=" in raw else [raw]
    m = None
    for cand in candidates:
        cleaned = _VOL_MULT_ML_RE.sub(" ", cand)
        cleaned = _VOL_PARTIAL_ML_RE.sub(" ", cleaned)
        cleaned = _VOL_ML_RE.sub(" ", cleaned)
        cleaned = _VOL_FL_OZ_RE.sub(" ", cleaned)
        m = _PRICE_PLN_ADJACENT_RE.search(cleaned)
        if m:
            break
        if _FOREIGN_CURRENCY_RE.search(cleaned):
            return None
        # Odrzuć samodzielną stawkę jednostkową zł/ml
        if re.search(r"(?:zł|zl|pln)\s*/\s*(?:\d+\s*)?ml\b", cleaned, re.IGNORECASE):
            return None
        # Fallback bez waluty (pomijaj czterocyfrowe lata na początku typu "2024 350")
        m_fb = _PRICE_THOUSANDS_RE.search(re.sub(r"\b(?:19|20)\d{2}\b", " ", cleaned))
        if m_fb:
            m = m_fb
            break
    if not m:
        return None
    token = m.group(1).replace(" ", "").replace("\xa0", "")
    if _DOT_THOUSANDS_RE.fullmatch(token):
        token = token.replace(".", "").replace(",", ".")
    elif _COMMA_THOUSANDS_RE.fullmatch(token):
        token = token.replace(",", "")
    else:
        token = token.replace(",", ".")
    try:
        val = float(token)
        return val if math.isfinite(val) and val > 0.0 else None
    except ValueError:
        return None


def parse_bottle_ml_state(volume_text: str, remaining_pct: int | None) -> tuple[float, float] | None:
    """Zwraca (remaining_ml, capacity_ml), spójnie obsługując zapis ułamkowy typu '30/100ml'."""
    raw = (volume_text or "").strip()
    if not raw:
        return None
    m_partial = _VOL_PARTIAL_ML_RE.search(raw)
    if m_partial and "/" in raw:
        try:
            left_ml = float(m_partial.group(1).replace(",", "."))
            cap_ml = parse_volume_ml(raw.split("/", 1)[1]) or left_ml
        except ValueError:
            return None
        if cap_ml <= 0.0:
            cap_ml = left_ml
        if left_ml <= 0.0 or cap_ml <= 0.0:
            return None
        if remaining_pct is None or int(remaining_pct) >= 100:
            return round(left_ml, 2), round(cap_ml, 2)
        pct = max(0, min(100, int(remaining_pct)))
        if pct == 0:
            return 0.0, round(cap_ml, 2)
        return round(cap_ml * (pct / 100.0), 2), round(cap_ml, 2)
    vol_ml = parse_volume_ml(raw)
    if vol_ml is None or vol_ml <= 0.0:
        return None
    pct = 100 if remaining_pct is None else max(0, min(100, int(remaining_pct)))
    return round(float(vol_ml) * (pct / 100.0), 2), round(float(vol_ml), 2)


def effective_pln_price(perfume: Perfume) -> float | None:
    """Zwraca cenę w PLN z własnego pola `price` (priorytet) lub fallback z PerfumeHub.pl."""
    own = parse_price_pln(perfume.price)
    if own is not None:
        return own
    ph = perfume.metrics.perfumehub_price_pln
    return float(ph) if ph is not None and ph > 0.0 else None


def effective_perfumehub_price_per_100ml(metrics: PerformanceMetrics) -> float | None:
    """Wspólny przelicznik ceny za 100 ml z danych PerfumeHub.pl (best / bezpośrednio / fallback price / volume * 100)."""
    if metrics.perfumehub_best_per_100ml is not None and metrics.perfumehub_best_per_100ml > 0.0:
        return float(metrics.perfumehub_best_per_100ml)
    if metrics.perfumehub_price_per_100ml is not None and metrics.perfumehub_price_per_100ml > 0.0:
        return float(metrics.perfumehub_price_per_100ml)
    ph_price = metrics.perfumehub_price_pln
    ph_vol = metrics.perfumehub_volume_ml
    if ph_price is not None and ph_vol is not None and ph_price > 0.0 and ph_vol > 0.0:
        return round((float(ph_price) / float(ph_vol)) * 100.0, 2)
    return None


def effective_offer_price_per_100ml(perfume: Perfume) -> float | None:
    """Zwraca cenę za 100 ml z własnej oferty (price + volume) lub fallback z PerfumeHub.pl."""
    vol = parse_volume_ml(perfume.volume)
    price = parse_price_pln(perfume.price)
    if vol and price:
        return round((price / vol) * 100.0, 2)
    return effective_perfumehub_price_per_100ml(perfume.metrics)


def effective_offer_price_per_ml(perfume: Perfume) -> float | None:
    """Zwraca cenę za 1 ml z własnej oferty (price + volume) lub fallback z PerfumeHub.pl."""
    per100 = effective_offer_price_per_100ml(perfume)
    return round(per100 / 100.0, 2) if per100 is not None else None
