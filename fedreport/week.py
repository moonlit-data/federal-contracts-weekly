"""ISO-week helpers.

A report week is always Monday-Sunday. The "week ending" is the Sunday that
closes the week. All dates are plain ``datetime.date`` values - no timezone is
involved anywhere, which keeps week boundaries unambiguous.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta


def week_end_for(d: date) -> date:
    """Sunday ending the ISO week that contains ``d``."""
    return d + timedelta(days=(6 - d.weekday()))


def week_start_for(week_end: date) -> date:
    """Monday that opens the week ending on ``week_end``."""
    return week_end - timedelta(days=6)


def week_label(week_end: date) -> str:
    """'YYYY-Www' label, e.g. 2026-W46 for week ending 2026-11-15."""
    iso = week_end.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def week_label_for_date(d: date) -> str:
    return week_label(week_end_for(d))


def most_recent_complete_week(today: date) -> date:
    """Sunday ending the most recent complete Mon-Sun week.

    The completed week must have ended strictly before ``today``: run on Monday
    and you get yesterday's Sunday; run on Sunday and you get the Sunday a week
    ago (the current week is not complete until it ends).
    """
    return today - timedelta(days=today.weekday() + 1)


def previous_week_end(week_end: date, n: int) -> date:
    return week_end - timedelta(weeks=n)


def add_months(d: date, months: int) -> date:
    """``d`` plus ``months`` calendar months, clamped to the month's last day."""
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)
