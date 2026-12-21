"""Date arithmetic for maintenance plans (v0.6.0 CP2, ADR-006). Pure functions: no database, no clock.

Fixed calendar: occurrence n (n = 0, 1, 2, …) is `first + n × interval`, always counted from the first date. A month
that has no such day uses its last day, and the next occurrence starts from the first date again, so dates never drift:
31 Jan 2027 monthly gives 28 Feb, 31 Mar, 30 Apr. Yearly from 29 Feb 2028 gives 28 Feb 2029 and 29 Feb 2032.

Completion-based: the next date is the accepted work's date + one interval (`shift`).
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta

UNITS = ("day", "week", "month", "year")
MAX_COUNT = 120
MAX_LEAD_DAYS = 90
# The shortest possible length of one interval, in days: the lead time must be shorter, so that at most one
# occurrence that has not yet come is ever inside the lead window.
MIN_DAYS = {"day": 1, "week": 7, "month": 28, "year": 365}


def _months(unit: str, count: int) -> int | None:
    return count if unit == "month" else 12 * count if unit == "year" else None


def _days(unit: str, count: int) -> int:
    return count if unit == "day" else 7 * count


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def shift(d: date, unit: str, count: int, times: int = 1) -> date:
    """d moved forward by `times` intervals, in one step from d (never interval by interval)."""
    months = _months(unit, count)
    if months is not None:
        return add_months(d, months * times)
    return d + timedelta(days=_days(unit, count) * times)


def occurrence(first: date, unit: str, count: int, n: int) -> date:
    return shift(first, unit, count, n)


def index_on_or_before(first: date, unit: str, count: int, day: date) -> int:
    """The highest n with occurrence(n) <= day, or -1 if the first date is later. Constant time, also after years."""
    if day < first:
        return -1
    months = _months(unit, count)
    if months is None:
        n = (day - first).days // _days(unit, count)
    else:
        n = ((day.year - first.year) * 12 + day.month - first.month) // months
        while n > 0 and occurrence(first, unit, count, n) > day:  # at most one step: the month may be too short
            n -= 1
    return n


def first_index_on_or_after(first: date, unit: str, count: int, day: date) -> int:
    """The lowest n with occurrence(n) >= day."""
    n = index_on_or_before(first, unit, count, day)
    if n >= 0 and occurrence(first, unit, count, n) == day:
        return n
    return n + 1


def lead_problem(unit: str, count: int, lead_days: int) -> str | None:
    if not 0 <= lead_days <= MAX_LEAD_DAYS:
        return f"The lead time is 0 to {MAX_LEAD_DAYS} days."
    if lead_days >= MIN_DAYS[unit] * count:
        return "The lead time must be shorter than one interval, so that one order is created per occurrence."
    return None
