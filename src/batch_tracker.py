"""Analiza wieku partii, alertów PAO i przyrostu trwałości po maceracji."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

from src.db_batches_mixin import BatchRecord
from src.models import Perfume, parse_note_timestamp

_FRESH_ACCORDS = frozenset({"citrus", "cytrusowy", "aquatic", "wodny", "green", "zielony", "ozonic", "ozonowy"})


@dataclass(frozen=True)
class BatchHealthSummary:
    batch: BatchRecord
    months_since_open: int | None
    months_since_prod: int | None
    longevity_delta_h: float | None
    age_warning: str = ""


def _months_between(start_str: str, today: date) -> int | None:
    dt = parse_note_timestamp(start_str)
    if dt is None:
        return None
    d = dt.date()
    if d > today:
        return 0
    diff = (today.year - d.year) * 12 + (today.month - d.month)
    if today.day < d.day:
        diff -= 1
    return max(0, diff)


def evaluate_batch_health(
    batch: BatchRecord,
    perfume: Perfume | None = None,
    *,
    today: date | None = None,
) -> BatchHealthSummary:
    """Oblicza wiek partii, przyrost trwałości z maceracji i ostrzeżenie PAO."""
    ref = today or datetime.now(tz=UTC).astimezone().date()
    m_open = _months_between(batch.opened_date, ref) if batch.opened_date else None
    m_prod = _months_between(batch.produced_date, ref) if batch.produced_date else None

    lon_vals = [float(lg.longevity_hours) for lg in reversed(batch.logs) if lg.longevity_hours is not None]
    delta_h = round(lon_vals[-1] - lon_vals[0], 1) if len(lon_vals) >= 2 else None

    is_fresh = False
    if perfume is not None:
        is_fresh = any(a.name.strip().casefold() in _FRESH_ACCORDS for a in perfume.accords[:3])
    pao_limit = 36 if is_fresh else 60
    warning = ""
    if m_open is not None and m_open >= pao_limit:
        warning = f"Otwarty od {m_open} mies. (sugerowane PAO ~{pao_limit} mies.) — sprawdź nuty otwarcia"
    elif batch.status == "resting" and m_open is not None and m_open >= 2:
        warning = f"Odpoczywa już {m_open} mies. — gotowy do ponownego testu!"

    return BatchHealthSummary(
        batch=batch,
        months_since_open=m_open,
        months_since_prod=m_prod,
        longevity_delta_h=delta_h,
        age_warning=warning,
    )
