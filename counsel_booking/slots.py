"""Free times for an event type. Pure functions: no database, no network, so every rule is testable.

All instants are timezone-aware UTC datetimes. Working hours are wall-clock times in the host's zone, so a 09:00 start
stays 09:00 local across daylight-saving changes (and moves in UTC).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


@dataclass
class Rules:
    duration: int = 30                      # minutes
    hours: dict = field(default_factory=lambda: {d: [["09:00", "17:00"]] for d in DAYS[:5]})
    tz: str = "Europe/Lisbon"               # the host's zone
    step: int = 0                           # minutes between possible starts; 0 = the duration (max 30)
    buffer_before: int = 0
    buffer_after: int = 0
    min_notice: int = 240                   # minutes from now
    horizon_days: int = 30
    daily_max: int = 0                      # 0 = no limit
    overrides: dict = field(default_factory=dict)   # "2026-12-25": [] (closed) or [["10:00", "12:00"]]

    @classmethod
    def from_dict(cls, d: dict) -> "Rules":
        known = {k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)


def parse_hours(text: str) -> dict:
    """'Mon-Fri 09:00-12:00, 13:00-17:00; Sat 10:00-12:00' -> {'mon': [['09:00','12:00'],['13:00','17:00']], ...}"""
    out: dict = {}
    for part in [p.strip() for p in text.replace("\n", ";").split(";") if p.strip()]:
        days, _, ranges = part.partition(" ")
        days = days.lower()
        if "-" in days:
            a, b = days.split("-")
            sel = DAYS[DAYS.index(a[:3]): DAYS.index(b[:3]) + 1]
        else:
            sel = [d[:3] for d in days.split(",")]
        spans = []
        for r in ranges.split(","):
            r = r.strip()
            if not r:
                continue
            s, e = [x.strip() for x in r.split("-")]
            time.fromisoformat(s), time.fromisoformat(e)        # validates
            if s >= e:
                raise ValueError(f"{r}: the end must be after the start")
            spans.append([s, e])
        for d in sel:
            if d not in DAYS:
                raise ValueError(f"unknown day: {d}")
            out.setdefault(d, []).extend(spans)
    return out


def format_hours(hours: dict) -> str:
    return "; ".join(f"{d.capitalize()} " + ", ".join(f"{s}-{e}" for s, e in hours[d]) for d in DAYS if hours.get(d))


def _local(day: date, hhmm: str, tz: ZoneInfo) -> datetime:
    """A wall-clock time on a day in a zone, as UTC. A time skipped by a spring-forward change moves to after it."""
    naive = datetime.combine(day, time.fromisoformat(hhmm))
    local = naive.replace(tzinfo=tz)
    # zoneinfo resolves gaps with fold=0 to the earlier offset; round-trip to land on a real instant
    return local.astimezone(UTC).astimezone(tz).astimezone(UTC)


def _overlaps(a0, a1, b0, b1) -> bool:
    return a0 < b1 and b0 < a1


def free_slots(rules: Rules, busy: list[tuple[datetime, datetime]], now: datetime,
               booked_per_day: dict[date, int] | None = None, start: date | None = None, days: int | None = None) -> list[datetime]:
    """Start times (UTC) a new booking may take.

    busy: (start, end) UTC intervals from the calendar plus the tool's own holds and bookings.
    booked_per_day: count of existing bookings per host-local date, for daily_max.
    """
    tz = ZoneInfo(rules.tz)
    step = timedelta(minutes=rules.step or min(rules.duration, 30))
    dur = timedelta(minutes=rules.duration)
    before, after = timedelta(minutes=rules.buffer_before), timedelta(minutes=rules.buffer_after)
    earliest = now + timedelta(minutes=rules.min_notice)
    today = now.astimezone(tz).date()
    first = max(start or today, today)
    last = today + timedelta(days=rules.horizon_days)
    if days is not None:
        last = min(last, first + timedelta(days=days - 1))
    booked_per_day = booked_per_day or {}
    out = []
    d = first
    while d <= last:
        key = d.isoformat()
        spans = rules.overrides[key] if key in rules.overrides else rules.hours.get(DAYS[d.weekday()], [])
        count = booked_per_day.get(d, 0)
        for s, e in spans:
            t, end = _local(d, s, tz), _local(d, e, tz)
            while t + dur <= end:
                if rules.daily_max and count >= rules.daily_max:
                    break
                if t >= earliest and not any(_overlaps(t - before, t + dur + after, b0, b1) for b0, b1 in busy):
                    out.append(t)
                t += step
        d += timedelta(days=1)
    return out


def slot_is_free(rules: Rules, start: datetime, busy, now, booked_per_day=None) -> bool:
    """The same rules for one start time: used again at the moment of booking."""
    tz = ZoneInfo(rules.tz)
    day = start.astimezone(tz).date()
    return start in free_slots(rules, busy, now, booked_per_day, start=day, days=1)
