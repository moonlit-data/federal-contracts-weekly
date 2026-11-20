"""ISO week boundaries and 'latest' selection."""
from datetime import date

from fedreport.week import (
    most_recent_complete_week, week_end_for, week_label, week_start_for,
)


def test_week_end_snaps_any_day_to_sunday():
    assert week_end_for(date(2026, 11, 9)) == date(2026, 11, 15)   # Monday -> Sunday
    assert week_end_for(date(2026, 11, 15)) == date(2026, 11, 15)  # Sunday -> itself
    assert week_end_for(date(2026, 11, 11)) == date(2026, 11, 15)


def test_week_start_is_monday():
    assert week_start_for(date(2026, 11, 15)) == date(2026, 11, 9)


def test_week_label_iso_year_edge():
    # Monday 2025-12-29 opens ISO week 2026-W01; its week-ending Sunday is 2026-01-04
    assert week_label(week_end_for(date(2025, 12, 29))) == "2026-W01"
    assert week_label(week_end_for(date(2025, 12, 30))) == "2026-W01"
    assert week_label(date(2026, 11, 15)) == "2026-W46"


def test_latest_picks_last_sunday_strictly_before_today():
    assert most_recent_complete_week(date(2026, 11, 16)) == date(2026, 11, 15)  # Monday
    assert most_recent_complete_week(date(2026, 11, 20)) == date(2026, 11, 15)  # Friday
    # on Sunday the current week is not complete yet -> previous Sunday
    assert most_recent_complete_week(date(2026, 11, 15)) == date(2026, 11, 8)
