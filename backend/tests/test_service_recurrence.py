"""Maintenance plan date arithmetic (ADR-006, CP2). No database."""

from datetime import date, timedelta

import pytest

from service import recurrence as r


def series(first, unit, count, n):
    return [r.occurrence(first, unit, count, i) for i in range(n)]


def test_month_end_never_drifts():
    assert series(date(2027, 1, 31), "month", 1, 5) == [
        date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30), date(2027, 5, 31),
    ]  # fmt: skip


def test_leap_day_yearly():
    assert series(date(2028, 2, 29), "year", 1, 5) == [
        date(2028, 2, 29), date(2029, 2, 28), date(2030, 2, 28), date(2031, 2, 28), date(2032, 2, 29),
    ]  # fmt: skip


def test_days_weeks_and_multiples():
    assert series(date(2027, 3, 1), "day", 10, 3) == [date(2027, 3, 1), date(2027, 3, 11), date(2027, 3, 21)]
    assert series(date(2027, 12, 27), "week", 2, 3) == [date(2027, 12, 27), date(2028, 1, 10), date(2028, 1, 24)]
    assert series(date(2027, 8, 31), "month", 3, 3) == [date(2027, 8, 31), date(2027, 11, 30), date(2028, 2, 29)]


@pytest.mark.parametrize(
    "unit,count", [("day", 1), ("day", 45), ("week", 1), ("week", 6), ("month", 1), ("month", 7), ("year", 2)]
)
def test_index_lookups_agree_with_the_series(unit, count):
    first = date(2027, 1, 31)
    days = [first - timedelta(days=3) + timedelta(days=k * 11) for k in range(400)]
    for day in days:
        n = r.index_on_or_before(first, unit, count, day)
        expected = -1
        while r.occurrence(first, unit, count, expected + 1) <= day:  # the series is increasing
            expected += 1
        assert n == expected
        m = r.first_index_on_or_after(first, unit, count, day)
        assert r.occurrence(first, unit, count, m) >= day
        assert m == 0 or r.occurrence(first, unit, count, m - 1) < day


def test_catch_up_after_many_years_is_immediate():
    n = r.index_on_or_before(date(2000, 1, 1), "day", 1, date(2099, 12, 31))
    assert r.occurrence(date(2000, 1, 1), "day", 1, n) == date(2099, 12, 31)


def test_shift_is_from_the_given_day():
    assert r.shift(date(2027, 1, 31), "month", 1) == date(2027, 2, 28)
    assert r.shift(date(2027, 2, 28), "month", 1) == date(2027, 3, 28)  # completion-based: from the work's date


def test_lead_time_rules():
    assert r.lead_problem("month", 1, 14) is None
    assert r.lead_problem("week", 1, 6) is None
    assert r.lead_problem("week", 1, 7)
    assert r.lead_problem("day", 1, 1)
    assert r.lead_problem("year", 1, 91)
    assert r.lead_problem("day", 1, 0) is None
