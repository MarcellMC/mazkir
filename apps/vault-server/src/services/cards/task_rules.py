"""Pure rules for tasks held as cards: heads-up windows, repeat rules, staleness constants."""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta
from typing import Any, NamedTuple

HEADS_UP_DAYS: dict[int, int] = {5: 7, 4: 5, 3: 3, 2: 2, 1: 1}
DEFAULT_PRIORITY = 3
STALE_DAYS = 30
DONE_IN_INDEX_DAYS = 14
# Python weekday numbers for Sunday-Thursday: the owner's working week.
WORKING_DAYS = {6, 0, 1, 2, 3}

_DURATION = re.compile(r"^\s*(\d+)\s*([dw])\s*$", re.IGNORECASE)
_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}


def as_date(value: Any) -> date | None:
    """A frontmatter date read leniently: a date, a datetime, or text starting `YYYY-MM-DD`.

    A hand edit in Obsidian may leave any of these, or garbage, which reads as None.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def parse_duration(text: str) -> int | None:
    """`"7d"` -> 7, `"2w"` -> 14; anything else -> None."""
    m = _DURATION.match(text or "")
    if not m:
        return None
    n = int(m.group(1))
    return n * 7 if m.group(2).lower() == "w" else n


def heads_up_days(priority: int | None, override: str | None) -> int:
    """How many days before the deadline a task starts to show. An override wins;
    a missing priority is 3."""
    if override:
        days = parse_duration(override)
        if days is not None:
            return days
    return HEADS_UP_DAYS.get(priority if priority is not None else DEFAULT_PRIORITY,
                             HEADS_UP_DAYS[DEFAULT_PRIORITY])


def heads_up_from(due: date, priority: int | None, override: str | None) -> date:
    return due - timedelta(days=heads_up_days(priority, override))


class RepeatRule(NamedTuple):
    every: str  # daily | weekly | monthly | yearly
    weekday: int | None
    last_working_day: bool


def parse_repeat(text: str) -> RepeatRule:
    raw = text or ""
    parts = [p.strip().lower() for p in raw.split(",")]
    every = parts[0]
    qualifier = ", ".join(parts[1:])
    if every in ("daily", "yearly") and not qualifier:
        return RepeatRule(every, None, False)
    if every == "weekly":
        if not qualifier:
            return RepeatRule(every, None, False)
        if qualifier in _WEEKDAYS:
            return RepeatRule(every, _WEEKDAYS[qualifier], False)
    if every == "monthly":
        if not qualifier:
            return RepeatRule(every, None, False)
        if qualifier == "last working day":
            return RepeatRule(every, None, True)
    raise ValueError(
        f"unknown repeat rule {raw!r}: use daily, weekly, 'weekly, <weekday>', monthly, "
        "'monthly, last working day' or yearly"
    )


def _month_end(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def _last_working_day(year: int, month: int) -> date:
    d = date(year, month, _month_end(year, month))
    while d.weekday() not in WORKING_DAYS:
        d -= timedelta(days=1)
    return d


def _add_months(year: int, month: int, n: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + n
    return index // 12, index % 12 + 1


def _in_month(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, _month_end(year, month)))


def next_due(rule: RepeatRule, after: date, anchor: date) -> date:
    """The first occurrence strictly after `after`. `anchor` supplies the day of month
    (monthly), the month and day (yearly) and, for a bare `weekly`, the weekday."""
    if rule.every == "daily":
        return after + timedelta(days=1)
    if rule.every == "weekly":
        weekday = rule.weekday if rule.weekday is not None else anchor.weekday()
        return after + timedelta(days=(weekday - after.weekday()) % 7 or 7)
    if rule.every == "monthly":
        for step in range(0, 3):
            y, m = _add_months(after.year, after.month, step)
            candidate = _last_working_day(y, m) if rule.last_working_day else _in_month(y, m, anchor.day)
            if candidate > after:
                return candidate
    if rule.every == "yearly":
        for year in (after.year, after.year + 1):
            candidate = _in_month(year, anchor.month, anchor.day)
            if candidate > after:
                return candidate
    raise ValueError(f"cannot compute the next date for {rule!r}")
