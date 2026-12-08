"""Working-hours slot grid: Monday-Friday, four 2-hour slots a day (local time)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

SLOT_STARTS = (time(8, 0), time(10, 0), time(14, 0), time(16, 0))
SLOT_LENGTH = timedelta(hours=2)
MAX_RANGE_DAYS = 31


def part_of_day(t: time) -> str:
    return "morning" if t < time(12, 0) else "afternoon"


def slot_grid(date_from: date, date_to: date, tz: ZoneInfo) -> Iterator[datetime]:
    day = date_from
    while day <= date_to:
        if day.weekday() < 5:
            for start in SLOT_STARTS:
                yield datetime.combine(day, start, tzinfo=tz)
        day += timedelta(days=1)


def is_grid_slot(start: datetime, tz: ZoneInfo) -> bool:
    local = start.astimezone(tz)
    return local.weekday() < 5 and local.timetz().replace(tzinfo=None) in SLOT_STARTS and local.second == 0


def free_slots(
    date_from: date,
    date_to: date,
    booked: Iterable[datetime],
    now: datetime,
    tz: ZoneInfo,
    when: str = "any",
) -> list[datetime]:
    if date_to < date_from:
        raise ValueError("date_to is before date_from")
    if (date_to - date_from).days > MAX_RANGE_DAYS:
        raise ValueError(f"range too large (max {MAX_RANGE_DAYS} days)")
    taken = {b.astimezone(tz) for b in booked}
    out = []
    for start in slot_grid(date_from, date_to, tz):
        if start <= now or start in taken:
            continue
        if when != "any" and part_of_day(start.timetz().replace(tzinfo=None)) != when:
            continue
        out.append(start)
    return out
