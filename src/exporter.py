"""Eksporter i importer kolekcji perfum do formatów .txt, .json, .csv, .md oraz .xlsx.

Zawiera ochronę przed CSV/Excel Formula Injection, bezpieczne escapowanie Markdown
oraz eksport wszystkich metryk (w tym Masculine/Modern oraz fallbacku trwałości z Fragrantica).
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import re
import tempfile
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from src import __version__
from src.models import LIST_TYPE_LABELS, Perfume, Shop
from src.name_cleaner import clean_perfume_line
from src.text_utils import is_formula_injection_risk as _is_formula_injection_risk
from src.text_utils import sanitize_csv_cell as _sanitize_csv_cell
from src.url_utils import is_safe_http_url

_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_XLSX_MAX_CELL_LEN = 32_767
MAX_JSON_IMPORT_BYTES = 25 * 1024 * 1024  # 25 MB limit bezpieczeństwa przy imporcie kopii JSON
MAX_JSON_IMPORT_ITEMS = 25_000  # Limit liczby rekordów chroniący przed DoS na złośliwym JSON-ie

# Sekcje pól konfigurowalnego eksportu JSON (klucz, etykieta UI, opis pól)
JSON_EXPORT_FIELD_SPECS: tuple[tuple[str, str, str], ...] = (
    ("rank_and_list", "Ranking, lista i sklep", "rank, list_type, shop_name"),
    ("brand_official", "Marka i oficjalna nazwa", "brand, official_name"),
    ("raw_input", "Surowy tekst (raw_input)", "raw_input"),
    ("bottle_info", "Pojemność, forma, cena, poziom", "volume, item_kind, price, remaining_pct"),
    ("user_rating_tier", "Moja ocena, Tier i tagi", "user_rating, tier, user_tags"),
    ("user_notes", "Moje notatki", "user_notes"),
    ("links", "Linki portali", "links: Fragrantica PL/EN, Parfumo, Scento, PerfumeHub"),
    (
        "specs",
        "Specyfikacja (rok, płeć, nos)",
        "release_year, gender, concentration, perfumer, family, subfamily, character_words, signature_materials",
    ),
    ("description", "Opis zapachu", "specs.description"),
    ("similar", "Podobne zapachy", "specs.similar_perfumes"),
    ("accords", "Akordy", "accords (nazwy, %, kolory)"),
    ("notes", "Piramida nut", "notes (głowy, serca, bazy, ogólne)"),
    (
        "fragrantica_metrics",
        "Oceny Fragrantica + sezony",
        "fragrantica_rating, votes, longevity/sillage_5, seasons, time_of_day, gender_votes",
    ),
    (
        "parfumo_metrics",
        "Oceny Parfumo + Masc/Mod %",
        "parfumo_scent, longevity, sillage, bottle, value, głosy, masculine %, modern %",
    ),
    (
        "perfumehub_prices",
        "Ceny PerfumeHub i warianty",
        "perfumehub_price_pln, volume_ml, price_per_100ml, best_per_100ml, offer_count, variants",
    ),
    ("image_url", "Link do zdjęcia", "image_url"),
    ("enrichment_meta", "Status i źródła pobierania", "enrichment_status, enrichment_sources"),
    (
        "metadata_wrapper",
        "Nagłówek pliku (app/count)",
        "Opakowanie {app, version, exported_at, profile, count, perfumes: [...]}; wyłączone = czysta lista [...] (pomija sklepy, sesje Areny i Dziennik)",
    ),
)

ALL_JSON_EXPORT_FIELDS: frozenset[str] = frozenset(key for key, _, _ in JSON_EXPORT_FIELD_SPECS)
DEFAULT_JSON_EXPORT_FIELDS: frozenset[str] = ALL_JSON_EXPORT_FIELDS
UI_DEFAULT_JSON_EXPORT_FIELDS: frozenset[str] = frozenset(
    {
        "brand_official",
        "specs",
        "description",
        "similar",
        "accords",
        "notes",
        "fragrantica_metrics",
        "parfumo_metrics",
    }
)
COMPACT_JSON_EXPORT_FIELDS: frozenset[str] = frozenset(
    {
        "brand_official",
        "specs",
        "accords",
        "notes",
        "fragrantica_metrics",
        "parfumo_metrics",
        "perfumehub_prices",
        "links",
    }
)
PUBLIC_JSON_EXPORT_FIELDS: frozenset[str] = DEFAULT_JSON_EXPORT_FIELDS - {
    "user_rating_tier",
    "user_notes",
    "raw_input",
    "bottle_info",
}


def _sanitize_xlsx_str(value: str) -> str:
    """Usuwa znaki kontrolne ASCII niedozwolone w XML oraz ucina tekst do limitu komórki Excela (32 767 znaków)."""
    cleaned = _ILLEGAL_XML_CHARS_RE.sub("", value)
    if len(cleaned) > _XLSX_MAX_CELL_LEN:
        return cleaned[: _XLSX_MAX_CELL_LEN - 1] + "…"
    return cleaned


def _is_safe_hyperlink(url: str) -> bool:
    return is_safe_http_url(url)


def _escape_md_url(url: str) -> str:
    return (
        url.strip()
        .replace("\\", "%5C")
        .replace(" ", "%20")
        .replace("(", "%28")
        .replace(")", "%29")
        .replace("|", "%7C")
        .replace('"', "%22")
        .replace("<", "%3C")
        .replace(">", "%3E")
    )


def _fmt_csv_float(val: float | None, decimals: int, *, decimal_comma: bool = True) -> str:
    """Formatuje liczbę zmiennoprzecinkową w CSV (z przecinkiem dla polskiego Excela, aby nie zamieniał ocen w daty)."""
    if val is None:
        return ""
    formatted = f"{val:.{decimals}f}"
    return formatted.replace(".", ",") if decimal_comma else formatted


def _effective_export_ranks(items: list[Perfume]) -> list[int]:
    """Zwraca prawdziwy ranking (rank_position + 1) dla jednorodnej listy, lub numerację 1..N dla eksportu mieszanego."""
    if not items:
        return []
    buckets = {(p.list_type, p.shop_id if p.list_type == "shop" else None) for p in items}
    ranks = [p.rank_position + 1 for p in items]
    if len(buckets) == 1 and all(r >= 1 for r in ranks) and len(set(ranks)) == len(ranks):
        return ranks
    return list(range(1, len(items) + 1))


def _atomic_write_text(out_path: Path, content: str, *, encoding: str = "utf-8", newline: str | None = None) -> Path:
    """Atomowo zapisuje plik tekstowy przez plik tymczasowy i os.replace (bez ryzyka uciętego pliku)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".tmp", dir=str(out_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as fh:
            fh.write(content)
        os.replace(tmp_path, out_path)
        return out_path
    except Exception:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()
        raise


def _escape_md_cell(text: str) -> str:
    return (
        text.replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .strip()
    )


def _escape_md_link_label(text: str) -> str:
    return _escape_md_cell(text)


def _format_longevity(p: Perfume) -> str:
    if p.metrics.parfumo_longevity is not None:
        return f"{p.metrics.parfumo_longevity:.1f}/10"
    if p.metrics.longevity_score_5 is not None:
        return f"{p.metrics.longevity_score_5:.2f}/5 (Fragr.)"
    return ""


def _format_sillage(p: Perfume) -> str:
    if p.metrics.parfumo_sillage is not None:
        return f"{p.metrics.parfumo_sillage:.1f}/10"
    if p.metrics.sillage_score_5 is not None:
        return f"{p.metrics.sillage_score_5:.2f}/5 (Fragr.)"
    return ""


def _effective_price_per_100ml(p: Perfume) -> float | None:
    """Zwraca cenę za 100 ml wyłącznie z danych PerfumeHub.pl (nie miesza z własnym polem `price`)."""
    from src.models import effective_perfumehub_price_per_100ml  # noqa: PLC0415

    return effective_perfumehub_price_per_100ml(p.metrics)


def _format_detailed_entry(idx: int, p: Perfume) -> list[str]:
    lines: list[str] = [f"{'=' * 64}", f"#{idx}. {p.display_title}"]
    if p.list_type == "shop" and p.shop_name:
        lines.append(f"Sklep: {p.shop_name}")
    meta = [x for x in (p.brand, p.release_year, p.gender, p.concentration, p.volume, p.item_kind, p.price) if x]
    if p.remaining_pct is not None:
        meta.append(f"Pozostało: {p.remaining_pct}%")
    if meta:
        lines.append(f"Specyfikacja: {' | '.join(meta)}")
    if p.perfumer:
        lines.append(f"Perfumiarz: {p.perfumer}")
    if p.family:
        fam = f"{p.family} / {p.subfamily}" if p.subfamily else p.family
        lines.append(f"Rodzina zapachowa: {fam}")
    if p.accords:
        acc_str = ", ".join(f"{a.name} ({a.percentage:.0f}%)" for a in p.accords[:8])
        lines.append(f"Główne akordy: {acc_str}")
    for lbl, note_list in (
        ("Nuty głowy", p.notes.top),
        ("Nuty serca", p.notes.middle),
        ("Nuty bazy", p.notes.base),
        ("Nuty", p.notes.general),
    ):
        if note_list:
            lines.append(f"{lbl}: {', '.join(note_list)}")

    scores = _format_detailed_scores(p)
    if scores:
        lines.append("Parametry: " + " | ".join(scores))

    for lbl, link in (
        ("Fragrantica PL", p.fragrantica_url),
        ("Fragrantica EN", p.fragrantica_en_url),
        ("Parfumo", p.parfumo_url),
        ("PerfumeHub", p.perfumehub_url),
        ("Scento", p.scento_url),
    ):
        if link:
            lines.append(f"{lbl}: {link}")
    per100 = _effective_price_per_100ml(p)
    price_parts: list[str] = []
    if p.metrics.perfumehub_price_pln is not None and p.metrics.perfumehub_volume_ml:
        price_parts.append(
            f"PerfumeHub: {p.metrics.perfumehub_price_pln:.2f} zł / {p.metrics.perfumehub_volume_ml:g} ml"
        )
    if per100 is not None:
        price_parts.append(f"{per100:.2f} zł / 100 ml")
    if price_parts:
        lines.append(f"Cena (PerfumeHub): {' | '.join(price_parts)}")
    if p.user_rating > 0 or p.tier:
        rating_parts: list[str] = []
        if p.user_rating > 0:
            rating_parts.append(f"Moja ocena: {p.user_rating:.1f}/10")
        if p.tier:
            rating_parts.append(f"Tier {p.tier}")
        lines.append(" | ".join(rating_parts))
    if p.user_tags:
        lines.append(f"Tagi: {', '.join(p.user_tags)}")
    if p.user_notes.strip():
        lines.append(f"Moje notatki: {p.user_notes.strip()}")
    lines.append("")
    return lines


def _format_detailed_scores(p: Perfume) -> list[str]:
    scores: list[str] = []
    if p.metrics.fragrantica_rating is not None:
        scores.append(f"Fragrantica: {p.metrics.fragrantica_rating:.2f}/5 ({p.metrics.fragrantica_votes} głosów)")
    if p.metrics.parfumo_scent is not None:
        scores.append(f"Parfumo Zapach: {p.metrics.parfumo_scent:.1f}/10")
    if lon_str := _format_longevity(p):
        scores.append(f"Trwałość: {lon_str}")
    if sil_str := _format_sillage(p):
        scores.append(f"Projekcja: {sil_str}")
    if p.metrics.parfumo_value is not None:
        scores.append(f"Cena/Jakość: {p.metrics.parfumo_value:.1f}/10")
    if p.metrics.parfumo_masculine is not None:
        m_pct = round(p.metrics.parfumo_masculine)
        scores.append(f"Masculine/Feminine: {m_pct}% / {100 - m_pct}%")
    if p.metrics.parfumo_modern is not None:
        mod_pct = round(p.metrics.parfumo_modern)
        scores.append(f"Modern/Classic: {mod_pct}% / {100 - mod_pct}%")
    return scores


def export_txt(perfumes: Iterable[Perfume], template: str = "ranking") -> str:
    """Eksportuje listę perfum do tekstu (.txt)."""
    items = list(perfumes)

    if template == "names":
        return "\n".join(p.display_title for p in items)

    if template == "ranking":
        lines: list[str] = []
        ranks = _effective_export_ranks(items)
        for idx, p in zip(ranks, items, strict=True):
            extra: list[str] = []
            if p.list_type == "shop" and p.shop_name:
                extra.append(f"Sklep: {p.shop_name}")
            if p.tier:
                extra.append(f"Tier {p.tier}")
            if p.user_rating > 0:
                extra.append(f"Moja ocena: {p.user_rating:.1f}/10")
            if p.volume:
                extra.append(p.volume)
            if p.price:
                extra.append(p.price)
            if (per100 := _effective_price_per_100ml(p)) is not None:
                extra.append(f"{per100:.0f} zł/100ml")
            suffix = f" ({', '.join(extra)})" if extra else ""
            lines.append(f"{idx}. {p.display_title}{suffix}")
        return "\n".join(lines)

    if template == "links":
        ranks = _effective_export_ranks(items)
        return "\n".join(
            f"{idx}. {p.display_title} — {p.primary_link or '(brak linku)'}"
            for idx, p in zip(ranks, items, strict=True)
        )

    # template == "detailed"
    detailed_lines: list[str] = []
    ranks = _effective_export_ranks(items)
    for idx, p in zip(ranks, items, strict=True):
        detailed_lines.extend(_format_detailed_entry(idx, p))
    return "\n".join(detailed_lines).rstrip()


def _strip_empty_json_values(obj: object, *, keep_keys: frozenset[str] = frozenset()) -> object:
    """Usuwa puste wartości (None, '', [], {}) z obiektu JSON, zachowując liczby 0/0.0 oraz wskazane klucze."""
    if isinstance(obj, dict):
        cleaned: dict[str, object] = {}
        for k, v in obj.items():
            if k in keep_keys:
                cleaned[k] = v
                continue
            v_clean = _strip_empty_json_values(v)
            if v_clean is None or v_clean == "" or v_clean == [] or v_clean == {}:
                continue
            cleaned[k] = v_clean
        return cleaned
    if isinstance(obj, list):
        return [
            item
            for raw_item in obj
            if (item := _strip_empty_json_values(raw_item)) not in (None, "", [], {})
        ]
    return obj


def _build_perfume_json_entry(p: Perfume, fields: set[str], *, omit_empty: bool = False) -> dict[str, object]:
    """Jedno źródło prawdy serializacji rekordu JSON — buduje pełny dict i opcjonalnie filtruje sekcje."""
    full = p.to_export_dict()
    if not omit_empty and (fields >= (ALL_JSON_EXPORT_FIELDS - {"metadata_wrapper"})):
        return full

    entry: dict[str, object] = {}
    if "rank_and_list" in fields:
        entry["rank"] = full["rank"]
    entry["name"] = p.name.strip() or p.display_title
    if "brand_official" in fields:
        entry["official_name"] = full["official_name"]
        entry["brand"] = full["brand"]
    if "raw_input" in fields:
        entry["raw_input"] = full["raw_input"]
    if "rank_and_list" in fields:
        entry["list_type"] = full["list_type"]
        entry["shop_name"] = full["shop_name"]
    if "user_rating_tier" in fields:
        entry["tier"] = full["tier"]
    if "bottle_info" in fields:
        entry["volume"] = full["volume"]
        entry["item_kind"] = full["item_kind"]
        entry["price"] = full["price"]
        entry["remaining_pct"] = full["remaining_pct"]
    if "user_rating_tier" in fields:
        entry["user_rating"] = full["user_rating"]
    if "user_notes" in fields:
        entry["user_notes"] = full["user_notes"]
    if "user_rating_tier" in fields:
        entry["user_tags"] = full["user_tags"]
    if "links" in fields:
        entry["links"] = full["links"]

    full_specs = full["specs"]
    specs: dict[str, object] = {}
    if "specs" in fields:
        for k in ("release_year", "gender", "concentration", "perfumer", "family", "subfamily"):
            specs[k] = full_specs[k]
    if "description" in fields:
        specs["description"] = full_specs["description"]
    if "specs" in fields:
        specs["character_words"] = full_specs["character_words"]
        specs["signature_materials"] = full_specs["signature_materials"]
    if "similar" in fields:
        specs["similar_perfumes"] = full_specs["similar_perfumes"]
    if specs:
        entry["specs"] = specs

    if "accords" in fields:
        entry["accords"] = full["accords"]
    if "notes" in fields:
        entry["notes"] = full["notes"]

    full_metrics = full["metrics"]
    metrics: dict[str, object] = {}
    if "fragrantica_metrics" in fields:
        metrics["fragrantica_rating"] = full_metrics["fragrantica_rating"]
        metrics["fragrantica_votes"] = full_metrics["fragrantica_votes"]
    if "parfumo_metrics" in fields:
        for k in (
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
        ):
            metrics[k] = full_metrics[k]
    if "fragrantica_metrics" in fields:
        for k in ("longevity_score_5", "sillage_score_5", "seasons", "time_of_day", "gender_votes"):
            metrics[k] = full_metrics[k]
    if "perfumehub_prices" in fields:
        for k in (
            "perfumehub_price_pln",
            "perfumehub_volume_ml",
            "perfumehub_price_per_100ml",
            "perfumehub_best_per_100ml",
            "perfumehub_offer_count",
            "perfumehub_variant_label",
            "perfumehub_variants",
        ):
            metrics[k] = full_metrics[k]
    if metrics:
        entry["metrics"] = metrics

    if "image_url" in fields:
        entry["image_url"] = full["image_url"]
    if "enrichment_meta" in fields:
        entry["enrichment_status"] = full["enrichment_status"]
        entry["enrichment_sources"] = full["enrichment_sources"]
        entry["created_at"] = full["created_at"]

    if omit_empty:
        cleaned = _strip_empty_json_values(entry, keep_keys=frozenset({"name"}))
        return cleaned if isinstance(cleaned, dict) else {"name": p.name.strip() or p.display_title}
    return entry


def _perfume_ref_fields(p: Perfume) -> dict[str, object]:
    ref: dict[str, object] = {
        "perfume_name": p.name.strip() or p.display_title,
        "list_type": p.list_type,
    }
    if p.concentration:
        ref["concentration"] = p.concentration
    if p.volume:
        ref["volume"] = p.volume
    return ref


def _serialize_ranking_sessions(
    sessions: Iterable[object],
    perfume_by_id: dict[int, Perfume],
) -> tuple[list[dict[str, object]], dict[int, int]]:
    out: list[dict[str, object]] = []
    export_id_by_sid: dict[int, int] = {}
    next_export_id = 1
    for s in sessions:
        items_raw: list[dict[str, object]] = []
        for it in getattr(s, "items", ()):
            pid = int(getattr(it, "perfume_id", 0))
            perf = perfume_by_id.get(pid)
            if perf is None:
                continue
            item_dict: dict[str, object] = {
                **_perfume_ref_fields(perf),
                "slot_index": int(getattr(it, "slot_index", 0)),
                "spot_label": str(getattr(it, "spot_label", "") or ""),
                "rank_place": getattr(it, "rank_place", None),
                "note": str(getattr(it, "note", "") or ""),
            }
            items_raw.append(item_dict)
        if len(items_raw) >= 2:
            exp_id = next_export_id
            next_export_id += 1
            raw_sid = getattr(s, "id", None)
            if raw_sid is not None:
                export_id_by_sid[int(raw_sid)] = exp_id
            out.append(
                {
                    "export_id": exp_id,
                    "status": str(getattr(s, "status", "completed") or "completed"),
                    "group_size": int(getattr(s, "group_size", len(items_raw))),
                    "mode": str(getattr(s, "mode", "optimal") or "optimal"),
                    "filter_label": str(getattr(s, "filter_label", "") or ""),
                    "notes": str(getattr(s, "notes", "") or ""),
                    "created_at": str(getattr(s, "created_at", "") or ""),
                    "completed_at": str(getattr(s, "completed_at", "") or ""),
                    "items": items_raw,
                }
            )
    return out, export_id_by_sid


def _serialize_perfume_notes(
    notes: Iterable[object],
    perfume_by_id: dict[int, Perfume],
    export_id_by_sid: dict[int, int] | None = None,
    wear_weather_by_note_id: dict[int, object] | None = None,
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    sid_map = export_id_by_sid or {}
    w_map = wear_weather_by_note_id or {}
    for n in notes:
        pid = int(getattr(n, "perfume_id", 0))
        perf = perfume_by_id.get(pid)
        if perf is None:
            continue
        entry: dict[str, object] = {
            **_perfume_ref_fields(perf),
            "entry_type": str(getattr(n, "entry_type", "note") or "note"),
            "content": str(getattr(n, "content", "") or ""),
            "created_at": str(getattr(n, "created_at", "") or ""),
        }
        raw_sid = getattr(n, "session_id", None)
        if raw_sid is not None and int(raw_sid) in sid_map:
            entry["session_export_id"] = sid_map[int(raw_sid)]
        raw_nid = getattr(n, "id", None)
        w_snap = w_map.get(int(raw_nid)) if raw_nid is not None else None
        if w_snap is not None:
            entry["weather"] = {
                "temp_c": float(getattr(w_snap, "temp_c", 0.0)),
                "humidity_pct": (
                    float(w_snap.humidity_pct)
                    if getattr(w_snap, "humidity_pct", None) is not None
                    else None
                ),
                "condition": str(getattr(w_snap, "condition", "") or ""),
                "location_name": str(getattr(w_snap, "location_name", "") or ""),
            }
        out.append(entry)
    return out


def export_json(
    perfumes: Iterable[Perfume],
    template: str = "full",
    *,
    profile_name: str = "",
    fields: Iterable[str] | None = None,
    omit_empty: bool = False,
    ranking_sessions: Iterable[object] | None = None,
    perfume_notes: Iterable[object] | None = None,
    wear_weather_by_note_id: dict[int, object] | None = None,
    shops: Sequence[Shop] | None = None,
) -> str:
    """Eksportuje listę perfum do JSON (.json), opcjonalnie z historią Areny Testów, Dziennikiem i metadanymi sklepów."""
    items = list(perfumes)

    if template == "names":
        payload = [p.display_title for p in items]
        return json.dumps(payload, indent=2, ensure_ascii=False)

    if template == "names_links":
        ranks = _effective_export_ranks(items)
        payload = [
            {
                "rank": idx,
                "name": p.display_title,
                "brand": p.brand,
                "list_type": p.list_type,
                "shop_name": p.shop_name if p.list_type == "shop" else "",
                "volume": p.volume,
                "price": p.price,
                "perfumehub_price_pln": p.metrics.perfumehub_price_pln,
                "price_per_100ml": _effective_price_per_100ml(p),
                "user_rating": p.user_rating,
                "tier": p.tier,
                "fragrantica_url": p.fragrantica_url or p.fragrantica_en_url,
                "parfumo_url": p.parfumo_url,
                "perfumehub_url": p.perfumehub_url,
                "scento_url": p.scento_url,
                "user_notes": p.user_notes,
            }
            for idx, p in zip(ranks, items, strict=True)
        ]
        return json.dumps(payload, indent=2, ensure_ascii=False)

    active_fields = set(DEFAULT_JSON_EXPORT_FIELDS) if fields is None else (set(fields) & set(DEFAULT_JSON_EXPORT_FIELDS))
    entries = [_build_perfume_json_entry(p, active_fields, omit_empty=omit_empty) for p in items]

    if "metadata_wrapper" not in active_fields:
        return json.dumps(entries, indent=2, ensure_ascii=False)

    payload: dict[str, object] = {
        "app": "MojePerfumy",
        "version": __version__,
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    if profile_name.strip():
        payload["profile"] = profile_name.strip()
    payload["count"] = len(items)
    payload["perfumes"] = entries
    include_notes = "user_notes" in active_fields
    include_ratings = "user_rating_tier" in active_fields
    if shops:
        ser_shops = []
        for s in shops:
            if not s.name.strip():
                continue
            entry_s: dict[str, object] = {
                "name": s.name,
                "notes": s.notes if include_notes else "",
                "shipping_cost_pln": round(max(0.0, float(s.shipping_cost_pln or 0.0)), 2),
                "free_shipping_threshold_pln": (
                    round(float(s.free_shipping_threshold_pln), 2)
                    if s.free_shipping_threshold_pln is not None
                    else None
                ),
                "store_url": s.store_url or "",
            }
            ser_shops.append(entry_s)
        if ser_shops:
            payload["shops"] = ser_shops
    perfume_by_id = {int(p.id): p for p in items if p.id is not None}
    export_id_by_sid: dict[int, int] = {}
    if ranking_sessions is not None and include_ratings:
        ser_sessions, export_id_by_sid = _serialize_ranking_sessions(ranking_sessions, perfume_by_id)
        if not include_notes:
            for sess in ser_sessions:
                sess["notes"] = ""
                for it in sess.get("items") or []:
                    if isinstance(it, dict):
                        it["note"] = ""
        if ser_sessions:
            payload["ranking_sessions"] = ser_sessions
    if perfume_notes is not None and include_notes:
        ser_notes = _serialize_perfume_notes(
            perfume_notes,
            perfume_by_id,
            export_id_by_sid,
            wear_weather_by_note_id=wear_weather_by_note_id,
        )
        if ser_notes:
            payload["perfume_notes"] = ser_notes
    return json.dumps(payload, indent=2, ensure_ascii=False)


def export_csv(perfumes: Iterable[Perfume], *, decimal_comma: bool = False) -> str:
    """Eksportuje pełną tabelę perfum do formatu CSV (z opcją przecinka dziesiętnego dla Excel PL i ochroną Formula Injection)."""
    items = list(perfumes)
    ranks = _effective_export_ranks(items)
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(
        [
            "Ranking",
            "Nazwa",
            "Marka",
            "Lista",
            "Tier",
            "Pojemność",
            "Typ",
            "Moja ocena (0-10)",
            "Moje notatki",
            "Tagi",
            "Rok",
            "Płeć",
            "Koncentracja",
            "Perfumiarz",
            "Rodzina",
            "Główne akordy",
            "Nuty głowy",
            "Nuty serca",
            "Nuty bazy",
            "Nuty ogólne",
            "Fragrantica (0-5)",
            "Parfumo Zapach (0-10)",
            "Trwałość",
            "Projekcja",
            "Cena/Jakość (0-10)",
            "Masculine %",
            "Modern %",
            "Fragrantica URL",
            "Parfumo URL",
            "Cena PerfumeHub (zł)",
            "Cena / 100 ml (zł)",
            "PerfumeHub URL",
            "Sklep",
            "Cena",
            "Pozostało (%)",
            "Scento URL",
        ]
    )
    for idx, p in zip(ranks, items, strict=True):
        per100 = _effective_price_per_100ml(p)
        raw_row = [
            idx,
            p.display_title,
            p.brand,
            LIST_TYPE_LABELS.get(p.list_type, "Kolekcja"),
            p.tier,
            p.volume,
            p.item_kind,
            _fmt_csv_float(p.user_rating, 1, decimal_comma=decimal_comma) if p.user_rating > 0 else "",
            p.user_notes.replace("\r\n", "\n"),
            ", ".join(p.user_tags),
            p.release_year,
            p.gender,
            p.concentration,
            p.perfumer,
            p.family,
            ", ".join(a.name for a in p.accords[:6]),
            ", ".join(p.notes.top),
            ", ".join(p.notes.middle),
            ", ".join(p.notes.base),
            ", ".join(p.notes.general),
            _fmt_csv_float(p.metrics.fragrantica_rating, 2, decimal_comma=decimal_comma)
            if p.metrics.fragrantica_rating is not None
            else "",
            _fmt_csv_float(p.metrics.parfumo_scent, 1, decimal_comma=decimal_comma),
            _format_longevity(p),
            _format_sillage(p),
            _fmt_csv_float(p.metrics.parfumo_value, 1, decimal_comma=decimal_comma),
            f"{round(p.metrics.parfumo_masculine)}%" if p.metrics.parfumo_masculine is not None else "",
            f"{round(p.metrics.parfumo_modern)}%" if p.metrics.parfumo_modern is not None else "",
            p.fragrantica_url or p.fragrantica_en_url,
            p.parfumo_url,
            _fmt_csv_float(p.metrics.perfumehub_price_pln, 2, decimal_comma=decimal_comma),
            _fmt_csv_float(per100, 2, decimal_comma=decimal_comma),
            p.perfumehub_url,
            p.shop_name if p.list_type == "shop" else "",
            p.price,
            f"{p.remaining_pct}%" if p.remaining_pct is not None else "",
            p.scento_url,
        ]
        writer.writerow([_sanitize_csv_cell(v) for v in raw_row])
    return buf.getvalue()


def export_markdown(perfumes: Iterable[Perfume], *, profile_name: str = "") -> str:
    """Eksportuje ranking perfum jako czytelny dokument Markdown (.md) z poprawnym escapowaniem."""
    items = list(perfumes)
    ranks = _effective_export_ranks(items)
    clean_prof = _escape_md_cell(profile_name) if profile_name.strip() else ""
    heading = f"# Moje Perfumy — Ranking i Kolekcja ({clean_prof})" if clean_prof else "# Moje Perfumy — Ranking i Kolekcja"
    has_any_list = any(p.list_type != "owned" or (p.list_type == "shop" and p.shop_name.strip()) for p in items)
    has_any_tier = any(bool(p.tier.strip()) for p in items)
    has_any_vol = any(bool(p.volume.strip()) for p in items)
    has_any_price = any(bool(p.price.strip()) for p in items)
    has_any_ph100 = any(_effective_price_per_100ml(p) is not None for p in items)

    headers: list[str] = ["#", "Nazwa", "Marka"]
    aligns: list[str] = ["---:", "---", "---"]
    if has_any_list:
        headers.append("Lista")
        aligns.append("---")
    if has_any_tier:
        headers.append("Tier")
        aligns.append("---")
    if has_any_vol:
        headers.append("Pojemność")
        aligns.append("---")
    headers.append("Płeć")
    aligns.append("---")
    if has_any_price:
        headers.append("Cena")
        aligns.append("---")
    if has_any_ph100:
        headers.append("PH / 100 ml")
        aligns.append("---:")
    headers.extend(["Ocena", "Fragrantica", "Główne akordy", "Notatki"])
    aligns.extend(["---:", "---", "---", "---"])
    header_row = "| " + " | ".join(headers) + " |"
    sep_row = "|" + "|".join(aligns) + "|"
    lines = [
        heading,
        "",
        f"Wygenerowano: {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')} | Liczba zapachów: **{len(items)}**",
        "",
        header_row,
        sep_row,
    ]
    for idx, p in zip(ranks, items, strict=True):
        link = _escape_md_url(p.primary_link) if _is_safe_hyperlink(p.primary_link) else ""
        title_cell = (
            f"[{_escape_md_link_label(p.display_title)}]({link})" if link else _escape_md_cell(p.display_title)
        )
        brand_cell = _escape_md_cell(p.brand) or "—"
        gender_cell = _escape_md_cell(p.gender) or "—"
        price_cell = _escape_md_cell(p.price) or "—"
        rating_cell = f"{p.user_rating:.1f}/10" if p.user_rating > 0 else "—"
        frag_cell = f"★ {p.metrics.fragrantica_rating:.2f}" if p.metrics.fragrantica_rating is not None else "—"
        acc_cell = _escape_md_cell(", ".join(a.name for a in p.accords[:4])) or "—"
        raw_note = " ".join((p.user_notes or "").replace("\r\n", " ").replace("\r", " ").replace("\n", " ").split())
        if len(raw_note) > 80:
            raw_note = raw_note[:77] + "..."
        note_cell = _escape_md_cell(raw_note)
        row_cells: list[str] = [str(idx), title_cell, brand_cell]
        if has_any_list:
            if p.list_type == "shop" and p.shop_name.strip():
                list_lbl = f"Sklep: {p.shop_name.strip()}"
            else:
                list_lbl = LIST_TYPE_LABELS.get(p.list_type, "Kolekcja")
            row_cells.append(_escape_md_cell(list_lbl))
        if has_any_tier:
            row_cells.append(_escape_md_cell(p.tier) or "—")
        if has_any_vol:
            row_cells.append(_escape_md_cell(p.volume) or "—")
        row_cells.append(gender_cell)
        if has_any_price:
            row_cells.append(price_cell)
        if has_any_ph100:
            per100 = _effective_price_per_100ml(p)
            row_cells.append(f"{per100:.0f} zł" if per100 is not None else "—")
        row_cells.extend([rating_cell, frag_cell, acc_cell, note_cell or "—"])
        lines.append("| " + " | ".join(row_cells) + " |")
    return "\n".join(lines)


XLSX_COLUMNS: tuple[tuple[str, int], ...] = (
    ("Ranking", 9),
    ("Nazwa", 28),
    ("Marka", 18),
    ("Lista", 15),
    ("Tier", 7),
    ("Pojemność", 11),
    ("Typ", 11),
    ("Moja ocena", 12),
    ("Fragrantica (/5)", 14),
    ("Trwałość (/10)", 15),
    ("Projekcja (/10)", 15),
    ("Cena/Jakość (/10)", 15),
    ("Masculine %", 12),
    ("Modern %", 11),
    ("Rok", 8),
    ("Płeć", 18),
    ("Główne akordy", 30),
    ("Nuty głowy", 26),
    ("Nuty serca", 26),
    ("Nuty bazy", 26),
    ("Moje notatki", 36),
    ("Link Fragrantica", 36),
    ("Link Parfumo", 32),
    ("Nuty ogólne", 26),
    ("Koncentracja", 16),
    ("Perfumiarz", 22),
    ("Rodzina", 18),
    ("Tagi", 22),
    ("Parfumo Zapach (/10)", 18),
    ("Cena PerfumeHub (zł)", 21),
    ("Cena / 100 ml (zł)", 18),
    ("Link PerfumeHub", 36),
    ("Sklep", 18),
    ("Cena", 14),
    ("Pozostało (%)", 13),
    ("Link Scento", 36),
)


def export_xlsx(perfumes: Iterable[Perfume], filepath: str | Path) -> Path:
    """Atomowo eksportuje kolekcję do arkusza Excel (.xlsx) z ochroną przed Formula Injection i jednolitymi typami."""
    items = list(perfumes)
    ranks = _effective_export_ranks(items)
    wb = Workbook()
    ws = wb.active
    ws.title = "Moje Perfumy"

    xlsx_columns = XLSX_COLUMNS
    headers = [h for h, _w in xlsx_columns]
    ws.append(headers)

    header_fill = PatternFill(start_color="1F2430", end_color="1F2430", fill_type="solid")
    header_font = Font(name="Segoe UI", size=11, bold=True, color="F5C86B")
    link_font = Font(color="2563EB", underline="single")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    frag_col = headers.index("Link Fragrantica") + 1
    parf_col = headers.index("Link Parfumo") + 1
    ph_col = headers.index("Link PerfumeHub") + 1
    scento_col = headers.index("Link Scento") + 1
    wrap_cols = {
        headers.index(h) + 1
        for h in ("Główne akordy", "Nuty głowy", "Nuty serca", "Nuty bazy", "Moje notatki", "Nuty ogólne", "Tagi")
    }
    wrap_align = Alignment(wrap_text=True, vertical="top")
    num_formats = {
        **{headers.index(h) + 1: "0.0" for h in ("Moja ocena", "Trwałość (/10)", "Projekcja (/10)", "Cena/Jakość (/10)", "Parfumo Zapach (/10)")},
        headers.index("Fragrantica (/5)") + 1: "0.00",
        headers.index("Cena PerfumeHub (zł)") + 1: '#,##0.00 "zł"',
        headers.index("Cena / 100 ml (zł)") + 1: '#,##0.00 "zł"',
        headers.index("Pozostało (%)") + 1: '0"%"',
        headers.index("Masculine %") + 1: '0"%"',
        headers.index("Modern %") + 1: '0"%"',
    }

    for row_offset, (rank_num, p) in enumerate(zip(ranks, items, strict=True), 1):
        frag_link = p.fragrantica_url or p.fragrantica_en_url
        per100 = _effective_price_per_100ml(p)
        eff_lon = p.metrics.effective_longevity_10()
        lon_val = round(eff_lon, 1) if eff_lon is not None else None
        if p.metrics.parfumo_sillage is not None:
            sil_val: float | None = round(p.metrics.parfumo_sillage, 1)
        elif p.metrics.sillage_score_5 is not None:
            sil_val = round(p.metrics.sillage_score_5 * 2.0, 1)
        else:
            sil_val = None
        row = [
            rank_num,
            p.display_title,
            p.brand,
            LIST_TYPE_LABELS.get(p.list_type, "Kolekcja"),
            p.tier,
            p.volume,
            p.item_kind,
            round(p.user_rating, 1) if p.user_rating > 0 else None,
            round(p.metrics.fragrantica_rating, 2) if p.metrics.fragrantica_rating is not None else None,
            lon_val,
            sil_val,
            round(p.metrics.parfumo_value, 1) if p.metrics.parfumo_value is not None else None,
            round(p.metrics.parfumo_masculine) if p.metrics.parfumo_masculine is not None else None,
            round(p.metrics.parfumo_modern) if p.metrics.parfumo_modern is not None else None,
            p.release_year,
            p.gender,
            ", ".join(a.name for a in p.accords[:6]),
            ", ".join(p.notes.top),
            ", ".join(p.notes.middle),
            ", ".join(p.notes.base),
            p.user_notes,
            frag_link,
            p.parfumo_url,
            ", ".join(p.notes.general),
            p.concentration,
            p.perfumer,
            p.family,
            ", ".join(p.user_tags),
            round(p.metrics.parfumo_scent, 1) if p.metrics.parfumo_scent is not None else None,
            round(p.metrics.perfumehub_price_pln, 2) if p.metrics.perfumehub_price_pln is not None else None,
            round(per100, 2) if per100 is not None else None,
            p.perfumehub_url,
            p.shop_name if p.list_type == "shop" else "",
            p.price,
            p.remaining_pct,
            p.scento_url,
        ]
        row_num = row_offset + 1
        for col_idx, val in enumerate(row, 1):
            cell = ws.cell(row=row_num, column=col_idx)
            if isinstance(val, str):
                clean_val = _sanitize_xlsx_str(val)
                cell.value = clean_val
                if _is_formula_injection_risk(clean_val):
                    cell.data_type = "s"
                    cell.quotePrefix = True
            else:
                cell.value = val
            if col_idx in wrap_cols:
                cell.alignment = wrap_align
            elif col_idx in num_formats and isinstance(val, (int, float)):
                cell.number_format = num_formats[col_idx]

        if _is_safe_hyperlink(frag_link):
            c = ws.cell(row=row_num, column=frag_col)
            c.hyperlink = _sanitize_xlsx_str(frag_link)
            c.font = link_font
        if _is_safe_hyperlink(p.parfumo_url):
            c2 = ws.cell(row=row_num, column=parf_col)
            c2.hyperlink = _sanitize_xlsx_str(p.parfumo_url)
            c2.font = link_font
        if _is_safe_hyperlink(p.perfumehub_url):
            c3 = ws.cell(row=row_num, column=ph_col)
            c3.hyperlink = _sanitize_xlsx_str(p.perfumehub_url)
            c3.font = link_font
        if _is_safe_hyperlink(p.scento_url):
            c4 = ws.cell(row=row_num, column=scento_col)
            c4.hyperlink = _sanitize_xlsx_str(p.scento_url)
            c4.font = link_font

    ws.freeze_panes = "A2"
    if items:
        last_col = ws.cell(row=1, column=len(xlsx_columns)).column_letter
        ws.auto_filter.ref = f"A1:{last_col}{len(items) + 1}"
    for col_idx, (_h, w) in enumerate(xlsx_columns, 1):
        col_letter = ws.cell(row=1, column=col_idx).column_letter
        ws.column_dimensions[col_letter].width = w

    out_path = Path(filepath)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".xlsx.tmp", dir=str(out_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        wb.save(str(tmp_path))
        os.replace(tmp_path, out_path)
        return out_path
    except Exception:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()
        raise


def save_export(
    perfumes: Iterable[Perfume],
    filepath: str | Path,
    fmt: str,
    template: str = "full",
    *,
    profile_name: str = "",
    json_fields: Iterable[str] | None = None,
    omit_empty: bool = False,
    csv_decimal_comma: bool = False,
    ranking_sessions: Iterable[object] | None = None,
    perfume_notes: Iterable[object] | None = None,
    wear_weather_by_note_id: dict[int, object] | None = None,
    shops: Sequence[Shop] | None = None,
) -> Path:
    """Atomowo zapisuje wyeksportowane dane do wskazanego pliku."""
    out_path = Path(filepath)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fmt_l = fmt.lower().lstrip(".")

    if fmt_l == "xlsx":
        return export_xlsx(perfumes, out_path)
    if fmt_l == "json":
        content = export_json(
            perfumes,
            template=template,
            profile_name=profile_name,
            fields=json_fields,
            omit_empty=omit_empty,
            ranking_sessions=ranking_sessions,
            perfume_notes=perfume_notes,
            wear_weather_by_note_id=wear_weather_by_note_id,
            shops=shops,
        )
        return _atomic_write_text(out_path, content, encoding="utf-8")
    if fmt_l == "txt":
        content = export_txt(perfumes, template=template)
        return _atomic_write_text(out_path, content, encoding="utf-8")
    if fmt_l == "csv":
        content = export_csv(perfumes, decimal_comma=csv_decimal_comma)
        # newline="" zapobiega zamianie \r\n na \r\r\n na Windows!
        return _atomic_write_text(out_path, content, encoding="utf-8-sig", newline="")
    if fmt_l == "md":
        content = export_markdown(perfumes, profile_name=profile_name)
        return _atomic_write_text(out_path, content, encoding="utf-8")
    raise ValueError(f"Nieobsługiwany format eksportu: {fmt}")


def _read_bounded_file(path: Path) -> str:
    """Czyta plik binarnie z twardym limitem rozmiaru (bez wyścigu TOCTOU na stat().st_size)."""
    with path.open("rb") as fh:
        raw = fh.read(MAX_JSON_IMPORT_BYTES + 1)
    if len(raw) > MAX_JSON_IMPORT_BYTES:
        raise ValueError(
            f"Plik JSON przekracza maksymalny dozwolony rozmiar ({MAX_JSON_IMPORT_BYTES // (1024 * 1024)} MB)."
        )
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Plik JSON ma nieobsługiwane kodowanie znaków — wymagane jest kodowanie UTF-8.") from exc


def _read_json_source(source: str | Path) -> str:
    if isinstance(source, Path):
        return _read_bounded_file(source)
    if isinstance(source, str):
        cleaned = source.lstrip("\ufeff")
        looks_like_path = (
            len(source) <= 512
            and "\x00" not in source
            and "\r" not in source
            and "\n" not in source
            and not source.startswith(("\\\\", "//"))
        )
        if looks_like_path:
            try:
                candidate_path = Path(source)
                if candidate_path.is_file():
                    return _read_bounded_file(candidate_path)
            except (OSError, ValueError):
                pass
        if not cleaned.lstrip().startswith(("{", "[")):
            raise ValueError("Nieprawidłowy plik lub składnia JSON.")
        if len(cleaned) > MAX_JSON_IMPORT_BYTES or (
            len(cleaned) * 4 > MAX_JSON_IMPORT_BYTES and len(cleaned.encode("utf-8")) > MAX_JSON_IMPORT_BYTES
        ):
            raise ValueError(f"Dane JSON przekraczają maksymalny rozmiar ({MAX_JSON_IMPORT_BYTES // (1024 * 1024)} MB).")
        return cleaned
    raise ValueError("Nieprawidłowe źródło danych JSON.")


def import_from_json_archive(
    source: str | Path,
) -> tuple[list[Perfume], str, list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    """Importuje pełny backup JSON: (perfumy, nazwa_profilu, raw_ranking_sessions, raw_perfume_notes, raw_shops)."""
    raw_text = _read_json_source(source)
    try:
        data = json.loads(raw_text)
    except RecursionError as exc:
        raise ValueError("Plik JSON ma zbyt głębokie zagnieżdżenie.") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"Nieprawidłowa składnia pliku JSON (linia {exc.lineno}, kolumna {exc.colno}).") from exc
    perfumes: list[Perfume] = []

    if isinstance(data, dict) and isinstance(data.get("perfumes"), list):
        raw_list = data["perfumes"]
        if len(raw_list) > MAX_JSON_IMPORT_ITEMS:
            raise ValueError(f"Plik JSON zawiera zbyt wiele pozycji (limit: {MAX_JSON_IMPORT_ITEMS}).")
        source_profile = str(data.get("profile") or "").strip()
        for item in raw_list:
            if isinstance(item, dict):
                p = Perfume.from_export_dict(item)
                if p.name or p.official_name or p.raw_input:
                    perfumes.append(p)
        raw_sessions_val = data.get("ranking_sessions")
        if isinstance(raw_sessions_val, list):
            if len(raw_sessions_val) > MAX_JSON_IMPORT_ITEMS:
                raise ValueError(f"Plik JSON zawiera zbyt wiele sesji rankingu (limit: {MAX_JSON_IMPORT_ITEMS}).")
            raw_sessions = [x for x in raw_sessions_val if isinstance(x, dict)]
        else:
            raw_sessions = []

        raw_notes_val = data.get("perfume_notes")
        if isinstance(raw_notes_val, list):
            if len(raw_notes_val) > MAX_JSON_IMPORT_ITEMS * 2:
                raise ValueError(f"Plik JSON zawiera zbyt wiele notatek (limit: {MAX_JSON_IMPORT_ITEMS * 2}).")
            raw_notes = [x for x in raw_notes_val if isinstance(x, dict)]
        else:
            raw_notes = []

        raw_shops_val = data.get("shops")
        if isinstance(raw_shops_val, list):
            if len(raw_shops_val) > 2_000:
                raise ValueError("Plik JSON zawiera zbyt wiele sklepów (limit: 2000).")
            raw_shops = [x for x in raw_shops_val if isinstance(x, dict)]
        else:
            raw_shops = []
        return perfumes, source_profile, raw_sessions, raw_notes, raw_shops

    perfumes, source_profile = _parse_json_list_payload(data)
    return perfumes, source_profile, [], [], []


def import_from_json_full(
    source: str | Path,
) -> tuple[list[Perfume], str, list[dict[str, object]], list[dict[str, object]]]:
    """Importuje pełny backup JSON: (perfumy, nazwa_profilu, raw_ranking_sessions, raw_perfume_notes)."""
    perfumes, source_profile, raw_sessions, raw_notes, _raw_shops = import_from_json_archive(source)
    return perfumes, source_profile, raw_sessions, raw_notes


def _parse_json_list_payload(data: object) -> tuple[list[Perfume], str]:
    perfumes: list[Perfume] = []
    if isinstance(data, list):
        if len(data) > MAX_JSON_IMPORT_ITEMS:
            raise ValueError(f"Plik JSON zawiera zbyt wiele pozycji (limit: {MAX_JSON_IMPORT_ITEMS}).")
        for item in data:
            if isinstance(item, str):
                cleaned = clean_perfume_line(item)
                if cleaned:
                    has_url = bool(
                        cleaned.extracted_fragrantica_url
                        or cleaned.extracted_fragrantica_en_url
                        or cleaned.extracted_parfumo_url
                        or cleaned.extracted_perfumehub_url
                        or cleaned.extracted_scento_url
                    )
                    perfumes.append(
                        Perfume(
                            name=cleaned.clean_name,
                            raw_input=cleaned.raw_line,
                            volume=cleaned.extracted_volume,
                            item_kind=cleaned.extracted_kind,
                            concentration=cleaned.extracted_concentration,
                            price=cleaned.extracted_price,
                            fragrantica_url=cleaned.extracted_fragrantica_url,
                            fragrantica_en_url=cleaned.extracted_fragrantica_en_url,
                            parfumo_url=cleaned.extracted_parfumo_url,
                            perfumehub_url=cleaned.extracted_perfumehub_url,
                            scento_url=cleaned.extracted_scento_url,
                            enrichment_status="partial" if has_url else "pending",
                        )
                    )
            elif isinstance(item, dict):
                p = Perfume.from_export_dict(item)
                if p.name or p.official_name or p.raw_input:
                    perfumes.append(p)
        return perfumes, ""

    raise ValueError("Nierozpoznana struktura pliku JSON.")


def import_from_json_with_meta(source: str | Path) -> tuple[list[Perfume], str]:
    """Importuje perfumy z JSON i zwraca (lista_perfum, opcjonalna_nazwa_profilu_źródłowego)."""
    perfumes, source_profile, _sessions, _notes = import_from_json_full(source)
    return perfumes, source_profile


def import_from_json(source: str | Path) -> list[Perfume]:
    """Importuje perfumy z pliku JSON lub ciągu JSON (obsługuje pełny eksport oraz prostą listę nazw)."""
    perfumes, _source_profile = import_from_json_with_meta(source)
    return perfumes
