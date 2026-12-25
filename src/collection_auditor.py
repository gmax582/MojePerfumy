"""Audytor jakości i higieny danych kolekcji (Health Score 0–100% + bezpieczne sugestie napraw)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from src.db_decant_studio_mixin import DecantOffer
from src.models import SAMPLE_KIND_KEYS, Perfume
from src.name_cleaner import extract_supported_urls_from_text
from src.text_utils import normalize_key


@dataclass(frozen=True)
class AuditIssue:
    category: str  # "image" | "links" | "duplicate" | "missing_meta" | "empty_offer" | "seasons"
    severity: str  # "high" | "medium" | "low"
    perfume_id: int | None
    message: str
    autofix_kind: str = ""  # "clear_broken_image" | "extract_raw_links" | "deactivate_empty_offer" | ""
    related_perfume_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class HealthAuditReport:
    score_pct: int  # 0..100
    checked_count: int
    issues: list[AuditIssue] = field(default_factory=list)


def run_collection_health_audit(
    perfumes: Sequence[Perfume],
    *,
    decant_offers: Sequence[DecantOffer] = (),
) -> HealthAuditReport:
    """Wykrywa ciche anomalie w bazie (martwe miniatury, duplikaty, linki w raw_input, brakujące pola)."""
    issues: list[AuditIssue] = []
    by_id = {int(p.id): p for p in perfumes if p.id is not None}

    # 1. Duplikaty w ramach tej samej listy oraz między Kolekcją a Listą Życzeń
    seen_groups: dict[tuple[str, str], list[Perfume]] = defaultdict(list)
    by_norm_key: dict[str, dict[str, list[Perfume]]] = defaultdict(lambda: defaultdict(list))
    for p in perfumes:
        k = normalize_key(p.display_title)
        if k:
            seen_groups[(p.list_type, k)].append(p)
            if p.list_type in ("owned", "wishlist"):
                by_norm_key[k][p.list_type].append(p)
    def _meta_tag(item: Perfume) -> str:
        bits = [b for b in (item.item_kind, item.volume) if b]
        return f" ({', '.join(bits)})" if bits else ""

    _sample_kinds = SAMPLE_KIND_KEYS

    for (lt, _k), grp in seen_groups.items():
        if len(grp) > 1 and lt != "shop":
            names = ", ".join(f"{x.display_title}{_meta_tag(x)}" for x in grp[:3])
            rel_ids = tuple(int(x.id) for x in grp if x.id is not None)
            sample_flags = {(x.item_kind or "").strip().casefold() in _sample_kinds for x in grp}
            is_bottle_and_sample = len(sample_flags) == 2
            sev = "low" if is_bottle_and_sample else "high"
            msg = (
                f"Flakon oraz odlewka/próbka na liście {lt}: {names}"
                if is_bottle_and_sample
                else f"Potencjalny duplikat na liście {lt}: {names}"
            )
            issues.append(AuditIssue("duplicate", sev, grp[0].id, msg, related_perfume_ids=rel_ids))
    for buckets in by_norm_key.values():
        owned_items = buckets.get("owned") or []
        wishlist_items = buckets.get("wishlist") or []
        if owned_items and wishlist_items:
            o_p = next(
                (x for x in owned_items if (x.item_kind or "").strip().casefold() not in _sample_kinds),
                owned_items[0],
            )
            o_is_sample = (o_p.item_kind or "").strip().casefold() in _sample_kinds
            for w_p in wishlist_items:
                w_is_sample = (w_p.item_kind or "").strip().casefold() in _sample_kinds
                rel_ids = tuple(int(x.id) for x in (w_p, o_p) if x.id is not None)
                if o_is_sample and not w_is_sample:
                    issues.append(
                        AuditIssue(
                            "duplicate",
                            "low",
                            w_p.id,
                            f"Na Życzeniach masz flakon{ _meta_tag(w_p) }, a w Kolekcji próbkę/odlewkę{_meta_tag(o_p)}: {w_p.display_title}",
                            autofix_kind="",
                            related_perfume_ids=rel_ids,
                        )
                    )
                else:
                    issues.append(
                        AuditIssue(
                            "duplicate",
                            "medium",
                            w_p.id,
                            f"Pozycja z Listy Życzeń{_meta_tag(w_p)} jest już w Kolekcji{_meta_tag(o_p)}: {w_p.display_title}",
                            autofix_kind="remove_wishlist_owned_dup",
                            related_perfume_ids=rel_ids,
                        )
                    )

    for p in perfumes:
        # 2. Uszkodzona ścieżka miniatury (wymagany realny plik, nie katalog)
        if p.image_local_path and not Path(p.image_local_path).is_file():
            issues.append(
                AuditIssue(
                    "image",
                    "medium",
                    p.id,
                    f"Brak pliku miniatury na dysku: {p.display_title}",
                    autofix_kind="clear_broken_image",
                )
            )
        # 3. Link ukryty w raw_input lub brak jakichkolwiek linków w Kolekcji
        if p.raw_input and not p.primary_link:
            found = extract_supported_urls_from_text(p.raw_input)
            if found:
                issues.append(
                    AuditIssue(
                        "links",
                        "medium",
                        p.id,
                        f"Link ukryty w raw_input do odzyskania: {p.display_title}",
                        autofix_kind="extract_raw_links",
                    )
                )
        if p.list_type == "owned" and not p.primary_link:
            raw_has_links = bool(p.raw_input and extract_supported_urls_from_text(p.raw_input))
            if not raw_has_links:
                issues.append(
                    AuditIssue(
                        "links",
                        "low",
                        p.id,
                        f"{p.display_title} — brak przypisanego linku źródłowego",
                    )
                )
        # 4. Braki podstawowych metadanych dla posiadanej kolekcji
        if p.list_type == "owned":
            missing: list[str] = []
            if not p.volume:
                missing.append("pojemność")
            if not p.item_kind:
                missing.append("forma")
            if not p.tier:
                missing.append("tier")
            if missing:
                issues.append(AuditIssue("missing_meta", "low", p.id, f"{p.display_title} — brak: {', '.join(missing)}"))
            if not p.metrics.seasons:
                issues.append(AuditIssue("seasons", "low", p.id, f"{p.display_title} — brak danych sezonowych"))

    # 5. Aktywne oferty rozlewek dla pustych flakonów (0%)
    issues.extend(
        AuditIssue(
            "empty_offer",
            "high",
            off.perfume_id,
            f"Aktywna oferta rozlewki dla pustego flakonu (0%): {by_id[off.perfume_id].display_title}",
            autofix_kind="deactivate_empty_offer",
        )
        for off in decant_offers
        if off.active and off.perfume_id in by_id and by_id[off.perfume_id].remaining_pct == 0
    )

    weights = {"high": 6, "medium": 3, "low": 1}
    penalty = sum(weights.get(i.severity, 1) for i in issues)
    denom = max(10, len(perfumes) * 2)
    score = max(0, min(100, round(100.0 - (penalty / denom) * 40.0)))
    return HealthAuditReport(score_pct=score, checked_count=len(perfumes), issues=issues)
