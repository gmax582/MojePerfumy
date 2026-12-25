"""Eksporter kalendarza rotacji zapachów, testów Areny i Dziennika do standardu iCalendar (.ics, RFC 5545)."""

from __future__ import annotations

import hashlib
import random
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from src.models import Perfume, PerfumeNoteEntry, parse_note_timestamp


def _ics_escape(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold_ics_line(line: str, limit_octets: int = 75) -> str:
    """Łamie linię zgodnie z RFC 5545 (≤ 75 oktetów UTF-8, bez dzielenia znaków wielobajtowych)."""
    if len(line.encode("utf-8")) <= limit_octets:
        return line
    chunks: list[str] = []
    cur = ""
    cur_bytes = 0
    max_b = limit_octets
    for ch in line:
        ch_b = len(ch.encode("utf-8"))
        if cur and cur_bytes + ch_b > max_b:
            chunks.append(cur)
            cur = " " + ch
            cur_bytes = 1 + ch_b
        else:
            cur += ch
            cur_bytes += ch_b
    if cur:
        chunks.append(cur)
    return "\r\n".join(chunks)


def _fmt_dt(dt: datetime, *, use_utc: bool = False) -> str:
    if use_utc:
        return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return dt.strftime("%Y%m%dT%H%M%S")


def _deterministic_uid(seed: str) -> str:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
    return f"{digest}@mojeperfumy.local"


def _build_vevent(
    summary: str,
    start_dt: datetime,
    *,
    uid_seed: str = "",
    duration_minutes: int = 30,
    description: str = "",
    alarms_minutes: Sequence[int] = (),
    use_utc: bool = False,
) -> list[str]:
    end_dt = start_dt + timedelta(minutes=max(5, int(duration_minutes)))
    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
    uid = _deterministic_uid(uid_seed or f"{summary}|{start_dt.isoformat()}")
    lines = [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{stamp}",
        f"DTSTART:{_fmt_dt(start_dt, use_utc=use_utc)}",
        f"DTEND:{_fmt_dt(end_dt, use_utc=use_utc)}",
        f"SUMMARY:{_ics_escape(summary)}",
    ]
    if description:
        lines.append(f"DESCRIPTION:{_ics_escape(description)}")
    for mins in alarms_minutes:
        lines.extend(
            [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"TRIGGER:PT{max(1, int(mins))}M",
                f"DESCRIPTION:{_ics_escape(f'Sprawdź rozwój zapachu: {summary}')}",
                "END:VALARM",
            ]
        )
    lines.append("END:VEVENT")
    return lines


def _wrap_vcalendar(events: Sequence[list[str]], cal_name: str = "MojePerfumy") -> str:
    raw_lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//MojePerfumy//Rotation Calendar//PL",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{_ics_escape(cal_name)}",
    ]
    for ev in events:
        raw_lines.extend(ev)
    raw_lines.append("END:VCALENDAR")
    return "\r\n".join(_fold_ics_line(ln) for ln in raw_lines) + "\r\n"


def build_rotation_ics(
    perfumes: Sequence[Perfume],
    *,
    start_date: date | None = None,
    days: int = 14,
    morning_time: time = time(8, 0),
    duration_minutes: int = 30,
    arena_alarms: bool = False,
    alarm_offsets_minutes: Sequence[int] | None = None,
    weekdays_only: bool = False,
    skip_empty: bool = False,
    shuffle_order: bool = False,
    use_utc: bool = False,
    rng_seed: int | None = None,
    role_labels_by_id: Mapping[int, str] | None = None,
    cal_name: str = "MojePerfumy — Rotacja",
) -> str:
    """Tworzy harmonogram rotacji wybranych zapachów w formacie RFC 5545."""
    pool = [p for p in perfumes if not (skip_empty and p.remaining_pct == 0)]
    if not pool:
        return _wrap_vcalendar([], cal_name)
    if shuffle_order and len(pool) > 1:
        pool = list(pool)
        random.Random(rng_seed).shuffle(pool)
    start = start_date or datetime.now(tz=UTC).astimezone().date()
    if alarm_offsets_minutes is not None:
        alarms = tuple(int(m) for m in alarm_offsets_minutes if int(m) > 0)
    else:
        alarms = (180, 480) if arena_alarms else ()
    events: list[list[str]] = []
    cur_date = start
    created_cnt = 0
    target_days = max(1, int(days))
    while created_cnt < target_days:
        if weekdays_only and cur_date.weekday() >= 5:
            cur_date += timedelta(days=1)
            continue
        p = pool[created_cnt % len(pool)]
        dt = datetime.combine(cur_date, morning_time)
        role_lbl = (role_labels_by_id or {}).get(int(p.id), "") if p.id is not None else ""
        desc = f"Forma: {p.item_kind or '—'} | Poj.: {p.volume or '—'}"
        if role_lbl:
            desc = f"Rola: {role_lbl} | {desc}"
        if p.accords:
            desc += " | Akordy: " + ", ".join(a.name for a in p.accords[:4])
        uid_seed = f"rot|{cur_date.isoformat()}|{p.id if p.id is not None else p.display_title}"
        sum_txt = f"🧴 {p.display_title} ({role_lbl})" if role_lbl else f"🧴 {p.display_title}"
        events.append(
            _build_vevent(
                sum_txt,
                dt,
                uid_seed=uid_seed,
                duration_minutes=duration_minutes,
                description=desc,
                alarms_minutes=alarms,
                use_utc=use_utc,
            )
        )
        created_cnt += 1
        cur_date += timedelta(days=1)
    return _wrap_vcalendar(events, cal_name)


def build_wear_history_ics(
    notes: Sequence[PerfumeNoteEntry],
    perfumes_by_id: dict[int, Perfume],
    *,
    weather_map: Mapping[int, object] | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    entry_types: Sequence[str] = ("start",),
    perfume_id_filter: int | None = None,
    use_utc: bool = False,
    cal_name: str = "MojePerfumy — Dziennik noszenia",
) -> str:
    """Eksportuje przeszłe wpisy z Dziennika noszenia (opcjonalnie z pogodą) do pliku .ics."""
    if not entry_types:
        return _wrap_vcalendar([], cal_name)
    events: list[list[str]] = []
    w_map = weather_map or {}
    allowed_types = {str(t) for t in entry_types}
    phase_labels = {
        "start": "Start",
        "opening": "Otwarcie",
        "heart": "Serce",
        "drydown": "Baza",
        "projection": "Projekcja",
        "fade": "Zanik",
        "note": "Notatka",
    }
    for n in notes:
        if n.entry_type not in allowed_types:
            continue
        if perfume_id_filter is not None and int(n.perfume_id) != int(perfume_id_filter):
            continue
        dt = parse_note_timestamp(n.created_at)
        if dt is None:
            continue
        if date_from is not None and dt.date() < date_from:
            continue
        if date_to is not None and dt.date() > date_to:
            continue
        p = perfumes_by_id.get(int(n.perfume_id))
        title = p.display_title if p is not None else f"Perfum #{n.perfume_id}"
        ph_lbl = phase_labels.get(n.entry_type, n.entry_type)
        desc = (n.content or "").strip()
        if ph_lbl:
            desc = f"[{ph_lbl}] {desc}".strip()
        w_snap = w_map.get(int(n.id)) if n.id is not None else None
        if w_snap is not None:
            cond = f" {w_snap.condition}" if getattr(w_snap, "condition", "") else ""  # type: ignore[attr-defined]
            loc = f" ({w_snap.location_name})" if getattr(w_snap, "location_name", "") else ""  # type: ignore[attr-defined]
            w_txt = f"Pogoda: {w_snap.temp_c:.1f}°C{cond}{loc}"  # type: ignore[attr-defined]
            desc = f"{desc} | {w_txt}".strip(" |")
        uid_seed = f"wear|{n.id if n.id is not None else n.created_at}|{n.perfume_id}"
        events.append(
            _build_vevent(
                f"🧴 [{ph_lbl}] {title}" if ph_lbl else f"🧴 {title}",
                dt,
                uid_seed=uid_seed,
                duration_minutes=20,
                description=desc,
                use_utc=use_utc,
            )
        )
    return _wrap_vcalendar(events, cal_name)


def save_ics_file(content: str, filepath: str | Path) -> Path:
    out = Path(filepath)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8", newline="")
    return out
