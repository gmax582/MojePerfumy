"""Analityka księgi transakcji, kosztu za aplikację (Cost-Per-Wear) oraz prognozy zużycia flakonów."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from src.db_transactions_mixin import LedgerTransaction
from src.declutter_analyzer import estimate_perfume_value_pln
from src.models import Perfume, days_since_date, parse_volume_ml

DEFAULT_SPRAYS_PER_ML = 10.0
DEFAULT_SPRAYS_PER_WEAR = 4.0


@dataclass(frozen=True)
class CostPerWearRow:
    """Wyliczony koszt jednego noszenia oraz prognoza zużycia dla pojedynczego perfuma."""

    perfume: Perfume
    basis_price_pln: float
    wear_count: int
    cost_per_wear_pln: float | None
    remaining_ml: float | None
    est_months_left: float | None
    batch_code: str = ""
    acquired_date: str = ""


@dataclass(frozen=True)
class LedgerSummary:
    """Bilans finansowy kolekcji oraz aktywne zamówienia."""

    total_spent_pln: float = 0.0
    total_shipping_pln: float = 0.0
    total_recovered_pln: float = 0.0
    net_spend_pln: float = 0.0
    spent_ytd_pln: float = 0.0
    ordered_in_transit_count: int = 0
    ordered_in_transit_pln: float = 0.0
    avg_cost_per_wear_pln: float | None = None
    cpw_rows: list[CostPerWearRow] = field(default_factory=list)


def compute_ledger_summary(
    transactions: Sequence[LedgerTransaction],
    owned_perfumes: Sequence[Perfume],
    wear_counts: dict[int, int],
    *,
    first_worn_dates: dict[int, str] | None = None,
    year: int | None = None,
    sprays_per_wear: float = DEFAULT_SPRAYS_PER_WEAR,
) -> LedgerSummary:
    """Oblicza łączny bilans transakcji, paczek w drodze, Cost-Per-Wear i szacowany czas do końca flakonu."""
    cur_year = year if year is not None else datetime.now(tz=UTC).astimezone().year
    year_prefix = f"{cur_year}-"

    spent = 0.0
    shipping = 0.0
    recovered = 0.0
    spent_ytd = 0.0
    transit_cnt = 0
    transit_pln = 0.0

    # Zrealizowane zakupy netto (po odliczeniu sprzedaży tego samego perfume_id) oraz daty/batch code
    buy_total_by_pid: dict[int, float] = {}
    sell_total_by_pid: dict[int, float] = {}
    batch_by_pid: dict[int, tuple[str, str]] = {}
    acq_by_pid: dict[int, str] = {}

    for tx in transactions:
        amt = float(tx.amount_pln or 0.0)
        if tx.status == "ordered" and tx.tx_type in ("buy", "shipping"):
            transit_cnt += 1
            transit_pln += amt
        realized = tx.status in ("completed", "delivered")
        if tx.tx_type == "buy":
            if realized:
                spent += amt
                if tx.tx_date.startswith(year_prefix):
                    spent_ytd += amt
                if tx.perfume_id is not None:
                    pid = int(tx.perfume_id)
                    buy_total_by_pid[pid] = buy_total_by_pid.get(pid, 0.0) + amt
            if tx.perfume_id is not None:
                pid = int(tx.perfume_id)
                if tx.batch_code:
                    prev_b = batch_by_pid.get(pid)
                    if prev_b is None or (tx.tx_date or "") >= prev_b[0]:
                        batch_by_pid[pid] = (tx.tx_date or "", tx.batch_code)
                if tx.tx_date and (pid not in acq_by_pid or tx.tx_date < acq_by_pid[pid]):
                    acq_by_pid[pid] = tx.tx_date
        elif tx.tx_type == "shipping":
            if realized:
                shipping += amt
                if tx.tx_date.startswith(year_prefix):
                    spent_ytd += amt
        elif tx.tx_type == "sell" and realized:
            recovered += amt
            if tx.perfume_id is not None:
                pid = int(tx.perfume_id)
                sell_total_by_pid[pid] = sell_total_by_pid.get(pid, 0.0) + amt

    now_dt = datetime.now(tz=UTC).astimezone().replace(tzinfo=None)
    ml_per_wear = max(0.05, float(sprays_per_wear) / DEFAULT_SPRAYS_PER_ML)
    first_map = first_worn_dates or {}
    cpw_rows: list[CostPerWearRow] = []

    for p in owned_perfumes:
        if p.id is None:
            continue
        pid = int(p.id)
        if pid in buy_total_by_pid:
            basis = max(0.0, buy_total_by_pid[pid] - sell_total_by_pid.get(pid, 0.0))
        else:
            est = estimate_perfume_value_pln(p, include_remaining_pct=False)
            basis = float(est) if (est is not None and est > 0) else 0.0
        wears = int(wear_counts.get(pid, 0) or 0)
        if basis <= 0 and wears <= 0 and pid not in buy_total_by_pid:
            continue
        cpw = round(basis / wears, 2) if (basis > 0 and wears > 0) else None
        vol_ml = parse_volume_ml(p.volume)
        rem_ml: float | None = None
        if vol_ml is not None and vol_ml > 0:
            pct = 100 if p.remaining_pct is None else max(0, min(100, int(p.remaining_pct)))
            rem_ml = round(vol_ml * (pct / 100.0), 1)
        est_months: float | None = None
        if rem_ml is not None and rem_ml > 0 and wears >= 2:
            ref_date = first_map.get(pid) or acq_by_pid.get(pid) or ""
            days_span = days_since_date(ref_date, now_dt) if ref_date else None
            if days_span is not None and days_span >= 7:
                wears_per_month = wears / (days_span / 30.44)
                ml_per_month = wears_per_month * ml_per_wear
                if ml_per_month > 0.05:
                    est_months = round(rem_ml / ml_per_month, 1)
        cpw_rows.append(
            CostPerWearRow(
                perfume=p,
                basis_price_pln=round(basis, 2),
                wear_count=wears,
                cost_per_wear_pln=cpw,
                remaining_ml=rem_ml,
                est_months_left=est_months,
                batch_code=batch_by_pid[pid][1] if pid in batch_by_pid else "",
                acquired_date=acq_by_pid.get(pid, ""),
            )
        )

    cpw_rows.sort(key=lambda r: (r.cost_per_wear_pln is None, r.cost_per_wear_pln or 1e9, -r.basis_price_pln))
    valid_cpw = [r.cost_per_wear_pln for r in cpw_rows if r.cost_per_wear_pln is not None]
    avg_cpw = round(sum(valid_cpw) / len(valid_cpw), 2) if valid_cpw else None

    return LedgerSummary(
        total_spent_pln=round(spent, 2),
        total_shipping_pln=round(shipping, 2),
        total_recovered_pln=round(recovered, 2),
        net_spend_pln=round(spent + shipping - recovered, 2),
        spent_ytd_pln=round(spent_ytd, 2),
        ordered_in_transit_count=transit_cnt,
        ordered_in_transit_pln=round(transit_pln, 2),
        avg_cost_per_wear_pln=avg_cpw,
        cpw_rows=cpw_rows,
    )
