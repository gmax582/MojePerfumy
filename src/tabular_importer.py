"""Importer tabelaryczny .csv / .tsv / .xlsx z automatycznym wykrywaniem kodowania, separatora i mapowaniem kolumn."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

from src.db_schema import sanitize_tier
from src.db_transactions_mixin import LedgerTransaction
from src.models import Perfume, parse_price_pln, parse_volume_ml

TARGET_FIELDS: tuple[tuple[str, str], ...] = (
    ("", "— pomiń —"),
    ("name", "Nazwa (wymagane)"),
    ("brand", "Marka"),
    ("volume", "Pojemność"),
    ("item_kind", "Forma"),
    ("price", "Cena"),
    ("user_rating", "Ocena (0–10)"),
    ("tier", "Tier (S–D)"),
    ("remaining_pct", "Pozostało %"),
    ("user_notes", "Notatki"),
    ("user_tags", "Tagi (po przecinku)"),
    ("fragrantica_url", "Link Fragrantica"),
    ("purchase_date", "Data zakupu (transakcja)"),
)

_HEADER_HINTS: dict[str, tuple[str, ...]] = {
    "name": ("nazwa", "name", "fragrance", "perfume", "perfum", "title", "zapach"),
    "brand": ("marka", "brand", "house", "dom"),
    "volume": ("pojemn", "volume", "size", "ml"),
    "item_kind": ("forma", "kind", "type", "typ"),
    "price": ("cena", "price", "koszt", "cost", "pln"),
    "user_rating": ("ocena", "rating", "score"),
    "tier": ("tier", "klasa"),
    "remaining_pct": ("pozosta", "remaining", "procent", "pct"),
    "user_notes": ("notat", "note", "uwagi", "comment"),
    "user_tags": ("tag", "okazj"),
    "fragrantica_url": ("fragrantica", "url", "link"),
    "purchase_date": ("data", "date", "purchased", "kupiono"),
}


@dataclass(frozen=True)
class TabularSheetData:
    headers: list[str]
    rows: list[list[str]]
    sheet_names: list[str] = field(default_factory=list)
    active_sheet: str = ""


def load_tabular_file(
    filepath: str | Path,
    *,
    sheet_name: str | None = None,
    encoding: str | None = None,
) -> TabularSheetData:
    """Wczytuje .csv/.tsv (auto utf-8-sig / cp1250 / latin-1 lub wybrane kodowanie) lub .xlsx."""
    path = Path(filepath)
    if path.suffix.lower() == ".xlsx":
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet_names = list(wb.sheetnames)
            if sheet_name and sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                chosen_name = sheet_name
            else:
                ws = wb.active
                chosen_name = ws.title if ws is not None else ""
            raw_rows = (
                [[("" if c is None else str(c).strip()) for c in row] for row in ws.iter_rows(values_only=True)]
                if ws is not None
                else []
            )
        finally:
            wb.close()
        raw_rows = [r for r in raw_rows if any(r)]
        if not raw_rows:
            return TabularSheetData(headers=[], rows=[], sheet_names=sheet_names, active_sheet=chosen_name)
        return TabularSheetData(headers=raw_rows[0], rows=raw_rows[1:], sheet_names=sheet_names, active_sheet=chosen_name)

    raw_bytes = path.read_bytes()
    text = ""
    encodings = (encoding,) if encoding else ("utf-8-sig", "utf-8", "cp1250", "latin-1")
    for enc in encodings:
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw_bytes.decode(encoding or "latin-1", errors="replace")
    first_line = text.splitlines()[0] if text.splitlines() else text[:2048]
    if path.suffix.lower() == ".tsv":
        delim = "\t"
    else:
        counts = {d: first_line.count(d) for d in ("\t", ";", "|", ",")}
        best_d = max(counts, key=lambda k: counts[k])
        delim = best_d if counts[best_d] > 0 else ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    raw_rows = [[c.strip() for c in row] for row in reader if any(c.strip() for c in row)]
    if not raw_rows:
        return TabularSheetData(headers=[], rows=[])
    return TabularSheetData(headers=raw_rows[0], rows=raw_rows[1:])


def _hint_matches_header(hint: str, header_cf: str) -> bool:
    if hint in ("data", "date", "ml", "typ", "type", "dom", "url", "tag"):
        return bool(re.search(rf"(?<!\w){re.escape(hint)}(?!\w)", header_cf))
    return hint in header_cf


def guess_column_mapping(headers: Sequence[str]) -> dict[int, str]:
    """Zgaduje mapowanie kolumn na podstawie nazw nagłówków (PL/EN)."""
    mapping: dict[int, str] = {}
    used: set[str] = set()
    for idx, hdr in enumerate(headers):
        h = hdr.strip().casefold()
        for field_key, hints in _HEADER_HINTS.items():
            if field_key in used:
                continue
            if any(_hint_matches_header(hint, h) for hint in hints):
                mapping[idx] = field_key
                used.add(field_key)
                break
    return mapping


def _normalize_date_iso(raw: str) -> str:
    txt = (raw or "").strip()
    if not txt:
        return ""
    m_iso = re.match(r"^(\d{4})[./-](\d{1,2})[./-](\d{1,2})", txt)
    if m_iso:
        return f"{int(m_iso.group(1)):04d}-{int(m_iso.group(2)):02d}-{int(m_iso.group(3)):02d}"
    m_pl = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})", txt)
    if m_pl:
        return f"{int(m_pl.group(3)):04d}-{int(m_pl.group(2)):02d}-{int(m_pl.group(1)):02d}"
    return txt[:20]


def build_perfumes_from_rows(
    rows: Sequence[Sequence[str]],
    col_map: Mapping[int, str],
    *,
    list_type: str = "owned",
    shop_id: int | None = None,
) -> list[tuple[Perfume, LedgerTransaction | None]]:
    """Buduje listę (Perfume, opcjonalny LedgerTransaction) na podstawie mapowania kolumn."""
    out: list[tuple[Perfume, LedgerTransaction | None]] = []
    for row in rows:
        vals: dict[str, str] = {}
        for col_idx, field_key in col_map.items():
            if field_key and 0 <= col_idx < len(row):
                vals[field_key] = row[col_idx].strip()
        name = vals.get("name", "")
        brand = vals.get("brand", "")
        if not name:
            continue
        display_name = f"{brand} {name}".strip() if (brand and brand.casefold() not in name.casefold()) else name
        raw_rating = vals.get("user_rating", "").replace(",", ".")
        rating = 0.0
        try:
            if raw_rating:
                rating = max(0.0, min(10.0, float(raw_rating)))
        except ValueError:
            rating = 0.0
        rem_pct: int | None = None
        raw_rem = vals.get("remaining_pct", "").replace("%", "").replace(",", ".").strip()
        if raw_rem:
            try:
                rem_val = float(raw_rem)
                if 0.0 <= rem_val <= 100.0:
                    rem_pct = round(rem_val)
            except ValueError:
                rem_pct = None
        tags = [t.strip() for t in vals.get("user_tags", "").replace(";", ",").split(",") if t.strip()]
        raw_kind = vals.get("item_kind", "").strip()
        norm_kind = raw_kind
        if raw_kind:
            from src.name_cleaner import _KIND_PATTERNS  # noqa: PLC0415

            for pat, label in _KIND_PATTERNS:
                if pat.search(raw_kind):
                    norm_kind = label
                    break
        raw_url = vals.get("fragrantica_url", "").strip()
        frag_pl = frag_en = parf_url = ph_url = scento_url = ""
        if raw_url:
            from src.enrichment import classify_supported_url  # noqa: PLC0415

            src_k, norm_u = classify_supported_url(raw_url)
            if src_k == "fragrantica_pl":
                frag_pl = norm_u
            elif src_k == "fragrantica_com":
                frag_en = norm_u
            elif src_k == "fragrantica":
                if "fragrantica.com" in norm_u.casefold():
                    frag_en = norm_u
                else:
                    frag_pl = norm_u
            elif src_k == "parfumo":
                parf_url = norm_u
            elif src_k == "perfumehub":
                ph_url = norm_u
            elif src_k == "scento":
                scento_url = norm_u
        p = Perfume(
            name=display_name,
            brand=brand,
            list_type=list_type,
            shop_id=shop_id if list_type == "shop" else None,
            volume=vals.get("volume", ""),
            item_kind=norm_kind,
            price=vals.get("price", ""),
            user_rating=rating,
            tier=sanitize_tier(vals.get("tier", "")),
            remaining_pct=rem_pct,
            user_notes=vals.get("user_notes", ""),
            user_tags=tags,
            fragrantica_url=frag_pl,
            fragrantica_en_url=frag_en,
            parfumo_url=parf_url,
            perfumehub_url=ph_url,
            scento_url=scento_url,
        )
        tx: LedgerTransaction | None = None
        p_val = parse_price_pln(p.price)
        p_date = _normalize_date_iso(vals.get("purchase_date", ""))
        if p_val is not None and p_val > 0 and p_date:
            tx = LedgerTransaction(
                perfume_name_snapshot=p.display_title,
                tx_type="buy",
                status="completed",
                amount_pln=float(p_val),
                volume_ml=parse_volume_ml(p.volume),
                tx_date=p_date,
            )
        out.append((p, tx))
    return out
