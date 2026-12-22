from datetime import date

import pytest

from src.services.cards.task_rules import (
    DONE_IN_INDEX_DAYS,
    HEADS_UP_DAYS,
    STALE_DAYS,
    WORKING_DAYS,
    RepeatRule,
    heads_up_days,
    heads_up_from,
    next_due,
    parse_duration,
    parse_repeat,
)
from src.services.cards.model import TASK_FIELDS


def test_constants():
    assert HEADS_UP_DAYS == {5: 7, 4: 5, 3: 3, 2: 2, 1: 1}
    assert (STALE_DAYS, DONE_IN_INDEX_DAYS) == (30, 14)
    assert WORKING_DAYS == {6, 0, 1, 2, 3}
    assert "tokens_on_completion" in TASK_FIELDS


def test_parse_duration():
    assert parse_duration("7d") == 7
    assert parse_duration("2w") == 14
    assert parse_duration("soon") is None
    assert parse_duration("") is None


def test_heads_up_by_priority_and_override():
    assert heads_up_days(5, None) == 7 and heads_up_days(None, None) == 3
    assert heads_up_days(1, "10d") == 10
    assert heads_up_days(1, "garbage") == 1
    assert heads_up_from(date(2026, 12, 31), 3, None) == date(2026, 12, 28)


def test_last_working_day_skips_friday_and_saturday():
    rule = parse_repeat("Monthly, last working day")
    # Oct 2026 ends on Saturday 31 -> Thursday 29; Jan 2027 ends on Sunday 31, a working day
    assert next_due(rule, date(2026, 10, 1), date(2026, 9, 30)) == date(2026, 10, 29)
    assert next_due(rule, date(2026, 12, 31), date(2026, 12, 31)) == date(2027, 1, 31)
    # a Friday month end (Jul 2026 ends on Friday 31) gives Thursday 30
    assert next_due(rule, date(2026, 6, 30), date(2026, 6, 30)) == date(2026, 7, 30)
    # strictly after: on the last working day itself, the next month
    assert next_due(rule, date(2026, 10, 29), date(2026, 9, 30)) == date(2026, 11, 30)


def test_monthly_clamps_and_yearly_leap():
    assert next_due(parse_repeat("monthly"), date(2027, 1, 31), date(2026, 12, 31)) == date(2027, 2, 28)
    assert next_due(parse_repeat("yearly"), date(2028, 2, 29), date(2024, 2, 29)) == date(2029, 2, 28)
    assert next_due(parse_repeat("monthly"), date(2026, 12, 15), date(2026, 12, 15)) == date(2027, 1, 15)
    assert next_due(parse_repeat("yearly"), date(2026, 3, 1), date(2024, 2, 29)) == date(2027, 2, 28)
    assert next_due(parse_repeat("daily"), date(2026, 12, 31), date(2026, 12, 1)) == date(2027, 1, 1)
    assert next_due(parse_repeat("weekly"), date(2026, 12, 20), date(2026, 12, 17)) == date(2026, 12, 24)


def test_weekly_weekday_and_bad_rules():
    assert next_due(parse_repeat("weekly, thursday"), date(2026, 12, 20), date(2026, 12, 17)) == date(2026, 12, 24)
    # strictly after: on a Thursday the next one is a week on
    assert next_due(parse_repeat("weekly, thursday"), date(2026, 12, 24), date(2026, 12, 17)) == date(2026, 12, 31)
    with pytest.raises(ValueError, match="every blue moon"):
        parse_repeat("every blue moon")


def test_parse_repeat_forms():
    assert parse_repeat("DAILY") == RepeatRule("daily", None, False)
    assert parse_repeat("Weekly, Sunday") == RepeatRule("weekly", 6, False)
    assert parse_repeat("monthly, last working day") == RepeatRule("monthly", None, True)
    for bad in ("weekly, someday", "daily, thursday", "yearly, last working day", ""):
        with pytest.raises(ValueError):
            parse_repeat(bad)
