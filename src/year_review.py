"""Generator rocznej/kwartalnej retrospektywy „Perfume Wrapped” oraz karty podsumowania PNG."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from src.db_transactions_mixin import LedgerTransaction
from src.models import Perfume, PerfumeNoteEntry, parse_note_timestamp
from src.ranking_engine import RankingSession
from src.ui.theme import DARK_PALETTE, ThemePalette


@dataclass(frozen=True)
class YearReviewReport:
    """Podsumowanie aktywności kolekcjonera w wybranym roku / kwartale."""

    period_label: str
    total_wears: int
    unique_days: int
    longest_streak_days: int
    unique_perfumes_worn: int
    arena_sessions_count: int
    new_additions_count: int
    top_worn: list[tuple[str, int]] = field(default_factory=list)
    top_accords: list[tuple[str, int]] = field(default_factory=list)
    top_discovery: str = ""
    top_discovery_id: int | None = None
    spent_pln: float = 0.0
    shipping_pln: float = 0.0
    recovered_pln: float = 0.0
    top_worn_ids: list[int] = field(default_factory=list)

    @property
    def net_pln(self) -> float:
        return round(self.spent_pln + self.shipping_pln - self.recovered_pln, 2)


_MONTH_NAMES_PL: tuple[str, ...] = (
    "",
    "Styczeń",
    "Luty",
    "Marzec",
    "Kwiecień",
    "Maj",
    "Czerwiec",
    "Lipiec",
    "Sierpień",
    "Wrzesień",
    "Październik",
    "Listopad",
    "Grudzień",
)


def _in_period(ts: str, year: int, quarter: int | None, *, month: int | None = None, all_time: bool = False) -> date | None:
    dt = parse_note_timestamp(ts)
    if dt is None:
        return None
    d = dt.date()
    if all_time:
        return d
    if d.year != year:
        return None
    if month is not None:
        return d if d.month == month else None
    if quarter is not None and ((d.month - 1) // 3 + 1) != quarter:
        return None
    return d


def _longest_streak(days: set[date]) -> int:
    if not days:
        return 0
    best = 1
    cur = 1
    ordered = sorted(days)
    for i in range(1, len(ordered)):
        if ordered[i] - ordered[i - 1] == timedelta(days=1):
            cur += 1
            best = max(best, cur)
        else:
            cur = 1
    return best


def build_year_review(
    owned_perfumes: Sequence[Perfume],
    notes: Sequence[PerfumeNoteEntry],
    sessions: Sequence[RankingSession],
    transactions: Sequence[LedgerTransaction] = (),
    *,
    year: int,
    quarter: int | None = None,
    month: int | None = None,
    all_time: bool = False,
    all_perfumes: Sequence[Perfume] | None = None,
) -> YearReviewReport:
    """Agreguje aktywność z Dziennika, Areny, Kolekcji i Księgi Transakcji dla okresu."""
    if all_time:
        label = "Cały czas"
    elif month is not None and 1 <= month <= 12:
        label = f"{_MONTH_NAMES_PL[month]} {year}"
    elif quarter is not None:
        label = f"Q{quarter} {year}"
    else:
        label = str(year)
    lookup_pool = list(all_perfumes) if all_perfumes is not None else list(owned_perfumes)
    by_id = {int(p.id): p for p in lookup_pool if p.id is not None}

    wear_counter: Counter[int] = Counter()
    accord_counter: Counter[str] = Counter()
    accord_labels: dict[str, str] = {}
    active_days: set[date] = set()
    for n in notes:
        if n.entry_type != "start":
            continue
        d = _in_period(n.created_at, year, quarter, month=month, all_time=all_time)
        if d is None:
            continue
        active_days.add(d)
        wear_counter[int(n.perfume_id)] += 1
        p = by_id.get(int(n.perfume_id))
        if p is not None:
            for a in p.accords[:3]:
                raw_a = a.name.strip()
                if raw_a:
                    from src.text_utils import normalize_key  # noqa: PLC0415

                    ak = normalize_key(raw_a) or raw_a.casefold()
                    accord_labels.setdefault(ak, raw_a)
                    accord_counter[ak] += 1

    arena_cnt = sum(
        1
        for s in sessions
        if s.status == "completed"
        and _in_period(s.completed_at or s.created_at, year, quarter, month=month, all_time=all_time) is not None
    )

    added: list[Perfume] = [
        p for p in owned_perfumes if _in_period(p.created_at, year, quarter, month=month, all_time=all_time) is not None
    ]
    tier_rank = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4, "": 5}
    top_disc = ""
    top_disc_id: int | None = None
    if added:
        best_p = min(added, key=lambda p: (tier_rank.get(p.tier, 5), -p.user_rating, p.rank_position))
        top_disc = best_p.display_title
        top_disc_id = int(best_p.id) if best_p.id is not None else None

    spent = 0.0
    shipping = 0.0
    recovered = 0.0
    for tx in transactions:
        if tx.status not in ("completed", "delivered"):
            continue
        if _in_period(tx.tx_date, year, quarter, month=month, all_time=all_time) is None:
            continue
        if tx.tx_type == "buy":
            spent += float(tx.amount_pln or 0.0)
        elif tx.tx_type == "shipping":
            shipping += float(tx.amount_pln or 0.0)
        elif tx.tx_type == "sell":
            recovered += float(tx.amount_pln or 0.0)

    top_pairs = wear_counter.most_common(5)
    top_worn = [(by_id[pid].display_title if pid in by_id else f"ID {pid}", cnt) for pid, cnt in top_pairs]
    top_worn_ids = [pid for pid, _cnt in top_pairs]
    return YearReviewReport(
        period_label=label,
        total_wears=sum(wear_counter.values()),
        unique_days=len(active_days),
        longest_streak_days=_longest_streak(active_days),
        unique_perfumes_worn=len(wear_counter),
        arena_sessions_count=arena_cnt,
        new_additions_count=len(added),
        top_worn=top_worn,
        top_accords=[(accord_labels.get(k, k), cnt) for k, cnt in accord_counter.most_common(5)],
        top_discovery=top_disc,
        top_discovery_id=top_disc_id,
        spent_pln=round(spent, 2),
        shipping_pln=round(shipping, 2),
        recovered_pln=round(recovered, 2),
        top_worn_ids=top_worn_ids,
    )


def format_year_review_markdown(rep: YearReviewReport) -> str:
    lines = [
        f"## Perfume Wrapped — {rep.period_label}",
        f"- Aplikacje: **{rep.total_wears}** ({rep.unique_days} dni, najdłuższa seria: **{rep.longest_streak_days}** dni)",
        f"- Unikalne noszone zapachy: **{rep.unique_perfumes_worn}**",
        f"- Rozstrzygnięte rundy Areny: **{rep.arena_sessions_count}**",
        f"- Nowe pozycje w kolekcji: **{rep.new_additions_count}**",
    ]
    if rep.top_discovery:
        lines.append(f"- Odkrycie okresu: **{rep.top_discovery}**")
    if rep.spent_pln > 0 or rep.shipping_pln > 0 or rep.recovered_pln > 0:
        ship_part = f", wysyłki **{rep.shipping_pln:.2f} zł**" if rep.shipping_pln > 0 else ""
        lines.append(
            f"- Finanse: zakupy **{rep.spent_pln:.2f} zł**{ship_part}, odzysk **{rep.recovered_pln:.2f} zł**, netto **{rep.net_pln:.2f} zł**"
        )
    if rep.top_worn:
        lines.append("\n### Top najczęściej noszone")
        lines.extend(f"{i}. **{name}** — {cnt}×" for i, (name, cnt) in enumerate(rep.top_worn, start=1))
    if rep.top_accords:
        lines.append("\n### Dominujące akordy")
        lines.extend(f"- {name}: {cnt}×" for name, cnt in rep.top_accords)
    return "\n".join(lines)


def render_year_review_card(
    rep: YearReviewReport,
    *,
    profile_name: str = "",
    palette: ThemePalette = DARK_PALETTE,
) -> QImage:
    w, h = 720, 520
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(palette.bg))
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(palette.accent), 3))
        p.drawRoundedRect(QRect(12, 12, w - 24, h - 24), 16, 16)
        p.setFont(QFont("Segoe UI", 22, QFont.Weight.Bold))
        p.setPen(QColor(palette.accent))
        prof_suf = f" · {profile_name}" if profile_name else ""
        hdr = p.fontMetrics().elidedText(f"✨ Perfume Wrapped — {rep.period_label}{prof_suf}", Qt.TextElideMode.ElideRight, w - 72)
        p.drawText(QRect(36, 28, w - 72, 42), Qt.AlignmentFlag.AlignLeft, hdr)
        p.setFont(QFont("Segoe UI", 11))
        p.setPen(QColor(palette.text))
        stats_line = (
            f"Aplikacje: {rep.total_wears} ({rep.unique_days} dni, {rep.unique_perfumes_worn} zap.)  ·  "
            f"Seria: {rep.longest_streak_days} dni  ·  Arena: {rep.arena_sessions_count}  ·  Nowe: {rep.new_additions_count}"
        )
        p.drawText(QRect(36, 82, w - 72, 26), Qt.AlignmentFlag.AlignLeft, p.fontMetrics().elidedText(stats_line, Qt.TextElideMode.ElideRight, w - 72))
        y = 118
        if rep.spent_pln > 0 or rep.shipping_pln > 0 or rep.recovered_pln > 0:
            p.setPen(QColor(palette.text_muted))
            ship_part = f" + wys. {rep.shipping_pln:.2f} zł" if rep.shipping_pln > 0 else ""
            fin_line = f"Finanse: zakupy {rep.spent_pln:.2f} zł{ship_part} · odzysk {rep.recovered_pln:.2f} zł · netto {rep.net_pln:.2f} zł"
            p.drawText(
                QRect(36, y, w - 72, 24),
                Qt.AlignmentFlag.AlignLeft,
                p.fontMetrics().elidedText(fin_line, Qt.TextElideMode.ElideRight, w - 72),
            )
            y += 30
        else:
            y += 12
        if rep.top_worn:
            p.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
            p.setPen(QColor(palette.accent))
            p.drawText(QRect(36, y, w - 72, 28), Qt.AlignmentFlag.AlignLeft, "Top najczęściej noszone:")
            y += 32
            p.setFont(QFont("Segoe UI", 12))
            p.setPen(QColor(palette.text))
            for i, (name, cnt) in enumerate(rep.top_worn[:5], start=1):
                line = p.fontMetrics().elidedText(f"{i}. {name} ({cnt}×)", Qt.TextElideMode.ElideRight, w - 88)
                p.drawText(QRect(44, y, w - 88, 28), Qt.AlignmentFlag.AlignLeft, line)
                y += 30
        if rep.top_accords:
            y += 8
            acc_txt = "Akordy: " + ", ".join(f"{name} ({cnt}×)" for name, cnt in rep.top_accords[:5])
            p.setFont(QFont("Segoe UI", 11))
            p.setPen(QColor(palette.blue))
            p.drawText(QRect(36, y, w - 72, 26), Qt.AlignmentFlag.AlignLeft, p.fontMetrics().elidedText(acc_txt, Qt.TextElideMode.ElideRight, w - 72))
            y += 30
        if rep.top_discovery:
            p.setFont(QFont("Segoe UI", 12))
            p.setPen(QColor(palette.success))
            disc = p.fontMetrics().elidedText(f"★ Odkrycie okresu: {rep.top_discovery}", Qt.TextElideMode.ElideRight, w - 72)
            p.drawText(QRect(36, min(y + 6, 428), w - 72, 28), Qt.AlignmentFlag.AlignLeft, disc)
        p.setFont(QFont("Segoe UI", 11))
        p.setPen(QColor(palette.text_muted))
        footer = f"MojePerfumy — {profile_name}" if profile_name else "MojePerfumy — Rocznik Kolekcjonera"
        p.drawText(QRect(36, 468, w - 72, 26), Qt.AlignmentFlag.AlignLeft, footer)
    finally:
        p.end()
    return img
