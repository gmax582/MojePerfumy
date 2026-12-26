"""Analityka księgi transakcji, kosztu za aplikację (Cost-Per-Wear) oraz prognozy zużycia flakonów."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from src.db_transactions_mixin import LedgerTransaction
from src.declutter_analyzer import estimate_perfume_value_pln
from src.models import Perfume, days_since_date, parse_bottle_ml_state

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
    gift_in_pids: set[int] = set()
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
        elif tx.tx_type == "gift_in" and tx.perfume_id is not None:
            pid = int(tx.perfume_id)
            if realized:
                gift_in_pids.add(pid)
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
        elif pid in gift_in_pids:
            basis = 0.0
        else:
            est = estimate_perfume_value_pln(p, include_remaining_pct=False)
            raw_basis = float(est) if (est is not None and est > 0) else 0.0
            basis = max(0.0, raw_basis - sell_total_by_pid.get(pid, 0.0)) if raw_basis > 0 else 0.0
        wears = int(wear_counts.get(pid, 0) or 0)
        if basis <= 0 and wears <= 0 and pid not in buy_total_by_pid:
            continue
        cpw = round(basis / wears, 2) if (basis > 0 and wears > 0) else None
        ml_state = parse_bottle_ml_state(p.volume, p.remaining_pct)
        rem_ml: float | None = round(ml_state[0], 1) if ml_state is not None else None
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


def resolve_sprays_per_wear(db: object, profile_id: int | None = None, *, default: int = 4) -> int:
    """Zwraca skonfigurowaną liczbę psików na aplikację (spójnie dla SOTD, Dziennika i Kapsuł)."""
    pid_prof = profile_id if profile_id is not None else getattr(db, "active_profile_id", None)
    getter = getattr(db, "get_setting", None)
    if not callable(getter):
        return default
    candidates: list[str] = []
    if pid_prof is not None:
        candidates.append(f"ledger_sprays_per_wear_p{int(pid_prof)}")
        candidates.append(f"sotd_sprays_p{int(pid_prof)}")
    candidates.append("ledger_sprays_per_wear")
    candidates.append("sotd_sprays")
    for key in candidates:
        raw = str(getter(key, "") or "").strip()
        if not raw:
            continue
        try:
            return max(1, min(30, round(float(raw.replace(",", ".")))))
        except ValueError:
            continue
    return max(1, min(30, int(default)))


def sync_sprays_per_wear(db: object, sprays: float, profile_id: int | None = None) -> int:
    """Zapisuje liczbę psików spójnie w obu kluczach (`ledger_sprays_per_wear` i `sotd_sprays`) dla profilu."""
    fval = max(1.0, min(30.0, float(sprays)))
    ival = max(1, min(30, round(fval)))
    pid_prof = profile_id if profile_id is not None else getattr(db, "active_profile_id", None)
    setter = getattr(db, "set_setting", None)
    if callable(setter):
        l_key = f"ledger_sprays_per_wear_p{int(pid_prof)}" if pid_prof is not None else "ledger_sprays_per_wear"
        s_key = f"sotd_sprays_p{int(pid_prof)}" if pid_prof is not None else "sotd_sprays"
        setter(l_key, f"{fval:.1f}")
        setter(s_key, str(ival))
    return ival


def _worn_acc_key(db: object, profile_id: int | None = None) -> str:
    pid_prof = profile_id if profile_id is not None else getattr(db, "active_profile_id", None)
    return f"worn_ml_acc_p{int(pid_prof)}" if pid_prof is not None else "worn_ml_acc"


def _decant_acc_key(db: object, perfume_id: int, profile_id: int | None = None) -> str:
    pid_prof = profile_id if profile_id is not None else getattr(db, "active_profile_id", None)
    return f"decant_ml_acc_p{int(pid_prof)}_{int(perfume_id)}" if pid_prof is not None else f"decant_ml_acc_{int(perfume_id)}"


def _load_worn_acc_map(db: object, acc_key: str) -> dict[str, float]:
    import json  # noqa: PLC0415

    getter = getattr(db, "get_setting", None)
    if not callable(getter):
        return {}
    try:
        raw_acc = str(getter(acc_key, "") or "")
        if raw_acc:
            parsed = json.loads(raw_acc)
            if isinstance(parsed, dict):
                return {str(k): float(v) for k, v in parsed.items() if isinstance(v, (int, float))}
    except (ValueError, TypeError):
        pass
    return {}


def snapshot_bottle_ml_accumulators(db: object, perfume_id: int, profile_id: int | None = None) -> dict[str, object]:
    """Zapisuje bieżący stan obu akumulatorów ml (`worn_ml_acc` i `decant_ml_acc`) dla danego flakonu."""
    getter = getattr(db, "get_setting", None)
    if not callable(getter):
        return {"worn": None, "decant": ""}
    acc_key = _worn_acc_key(db, profile_id)
    acc_map = _load_worn_acc_map(db, acc_key)
    dec_key = _decant_acc_key(db, perfume_id, profile_id)
    return {
        "worn": acc_map.get(str(int(perfume_id))),
        "decant": str(getter(dec_key, "") or ""),
    }


def restore_bottle_ml_accumulators(
    db: object,
    perfume_id: int,
    snapshot: dict[str, object] | None,
    profile_id: int | None = None,
) -> None:
    """Przywraca poprzedni stan akumulatorów ml flakonu po operacji Cofnij."""
    import json  # noqa: PLC0415

    setter = getattr(db, "set_setting", None)
    if not callable(setter) or not isinstance(snapshot, dict):
        return
    acc_key = _worn_acc_key(db, profile_id)
    acc_map = _load_worn_acc_map(db, acc_key)
    k = str(int(perfume_id))
    worn_val = snapshot.get("worn")
    if isinstance(worn_val, (int, float)) and float(worn_val) > 0:
        acc_map[k] = round(float(worn_val), 3)
    else:
        acc_map.pop(k, None)
    setter(acc_key, json.dumps(acc_map) if acc_map else "")
    dec_key = _decant_acc_key(db, perfume_id, profile_id)
    setter(dec_key, str(snapshot.get("decant") or ""))


def clear_bottle_ml_accumulators(db: object, perfume_id: int, profile_id: int | None = None) -> dict[str, object]:
    """Czyści oba akumulatory ml flakonu (po ręcznej zmianie `remaining_pct`) i zwraca migawkę do Undo."""
    import json  # noqa: PLC0415

    snap = snapshot_bottle_ml_accumulators(db, perfume_id, profile_id)
    setter = getattr(db, "set_setting", None)
    if callable(setter):
        acc_key = _worn_acc_key(db, profile_id)
        acc_map = _load_worn_acc_map(db, acc_key)
        k = str(int(perfume_id))
        if k in acc_map:
            acc_map.pop(k, None)
            setter(acc_key, json.dumps(acc_map) if acc_map else "")
        dec_key = _decant_acc_key(db, perfume_id, profile_id)
        if snap.get("decant"):
            setter(dec_key, "")
    return snap


def apply_spray_deduction(db: object, perfume_id: int, sprays: int) -> tuple[bool, str]:
    """Odlicza zużyte ml z akumulacją ułamków w ``app_settings``, aby 0.4 ml na 100 ml nie utknęło na 100%."""
    import json  # noqa: PLC0415
    import math  # noqa: PLC0415

    p_cur = db.get_perfume(int(perfume_id))  # type: ignore[attr-defined]
    if p_cur is None or p_cur.list_type != "owned":
        return False, ""
    ml_state = parse_bottle_ml_state(p_cur.volume, p_cur.remaining_pct)
    if ml_state is None or ml_state[1] <= 0:
        return False, ""
    cur_ml, cap_ml = ml_state
    used_ml = max(1, min(30, int(sprays))) / 10.0

    acc_key = _worn_acc_key(db)
    acc_map = _load_worn_acc_map(db, acc_key)

    k = str(int(perfume_id))
    prev_acc = max(0.0, acc_map.get(k, 0.0))
    total_acc = prev_acc + used_ml
    one_pct_ml = cap_ml / 100.0
    prev_pct_int = (
        max(0, min(100, math.floor((cur_ml / cap_ml) * 100.0 + 0.5 + 1e-9)))
        if p_cur.remaining_pct is None
        else int(p_cur.remaining_pct)
    )

    target_ml = max(0.0, cur_ml - total_acc)
    new_pct = max(0, min(100, math.floor((target_ml / cap_ml) * 100.0 + 0.5 + 1e-9)))

    if new_pct < prev_pct_int or target_ml <= 0.0:
        acc_map.pop(k, None)
        p_cur.remaining_pct = new_pct
        db.update_perfume(p_cur)  # type: ignore[attr-defined]
        db.set_setting(acc_key, json.dumps(acc_map) if acc_map else "")  # type: ignore[attr-defined]
        return True, f"−{used_ml:.1f} ml → {new_pct}%"

    acc_map[k] = round(total_acc, 3)
    db.set_setting(acc_key, json.dumps(acc_map))  # type: ignore[attr-defined]
    needed_hint = f"skumulowano {total_acc:.1f} ml" if total_acc < one_pct_ml * 2 else f"odłożono {total_acc:.1f} ml"
    return False, f"−{used_ml:.1f} ml ({needed_hint}, nadal ~{prev_pct_int}%)"
