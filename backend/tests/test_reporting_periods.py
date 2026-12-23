"""Phase 6: which span of time a report covers, in different time zones."""

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest

from app.db import MetricsSnapshot
from app.reporting import builder, periods

UTC = timezone.utc
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def test_a_utc_day_is_midnight_to_midnight():
    p = periods.daily(date(2026, 12, 21), "UTC", NOW)
    assert (p.start, p.end) == (datetime(2026, 12, 21, tzinfo=UTC), datetime(2026, 12, 22, tzinfo=UTC))
    assert p.partial is False and p.dedup_key.startswith("daily:2026-12-21T00:00:00+00:00")


def test_an_india_day_starts_at_18_30_utc_the_day_before():
    p = periods.daily(date(2026, 12, 21), "Asia/Kolkata", NOW)
    assert p.start == datetime(2026, 12, 20, 18, 30, tzinfo=UTC)
    assert p.end == datetime(2026, 12, 21, 18, 30, tzinfo=UTC)


@pytest.mark.parametrize("day, hours", [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25),
                                        (date(2026, 6, 1), 24)])
def test_daylight_saving_days_are_23_or_25_hours(day, hours):
    p = periods.daily(day, "Europe/London", NOW)
    assert (p.end - p.start) == timedelta(hours=hours)


def test_the_time_zone_decides_which_readings_belong_to_a_day(db):
    """23:30 in India on the 21st is 18:00 UTC: inside the India day, and also
    inside the UTC day. 00:15 India on the 22nd (18:45 UTC on the 21st) is in
    the UTC day but NOT the India day."""
    def add(s):
        s.add_all([MetricsSnapshot(timestamp=datetime(2026, 12, 21, 18, 0, tzinfo=UTC), cpu=10),
                   MetricsSnapshot(timestamp=datetime(2026, 12, 21, 18, 45, tzinfo=UTC), cpu=30)])
    asyncio.run(db.run(add))

    def cpu(tz):
        period = periods.daily(date(2026, 12, 21), tz, NOW)
        report = asyncio.run(db.run(lambda s: builder.build_period_report(s, period, NOW, 15)))
        return report["metrics"]["metrics"]["cpu"]

    assert (cpu("Asia/Kolkata")["readings"], cpu("Asia/Kolkata")["average"]) == (1, 10.0)
    assert (cpu("UTC")["readings"], cpu("UTC")["average"]) == (2, 20.0)


def test_custom_range_reads_a_time_without_zone_in_the_report_zone():
    p = periods.custom(datetime(2026, 12, 21, 9, 0), datetime(2026, 12, 21, 17, 0),
                       "Asia/Kolkata", NOW)
    assert p.start == datetime(2026, 12, 21, 3, 30, tzinfo=UTC)
    # A time WITH a zone is kept as given.
    q = periods.custom(datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
                       datetime(2026, 12, 21, 17, 0, tzinfo=UTC), "Asia/Kolkata", NOW)
    assert q.start == datetime(2026, 12, 21, 9, 0, tzinfo=UTC)


def test_a_period_still_going_on_is_partial_and_has_no_dedup_key():
    today = periods.daily(date(2026, 12, 22), "UTC", NOW)
    assert today.partial is True and today.dedup_key is None
    assert today.observed_end == NOW and today.label.endswith("so far")


@pytest.mark.parametrize("make, message", [
    (lambda: periods.custom(NOW, NOW - timedelta(hours=1), "UTC", NOW), "after its start"),
    (lambda: periods.custom(NOW - timedelta(days=40), NOW, "UTC", NOW), "at most 31 days"),
    (lambda: periods.daily(date(2026, 12, 23), "UTC", NOW), "not started yet"),
    (lambda: periods.daily(date(2026, 12, 21), "Mars/Olympus", NOW), "Unknown time zone"),
])
def test_impossible_periods_are_refused_with_a_reason(make, message):
    with pytest.raises(periods.PeriodError, match=message):
        make()


def test_the_daily_schedule_uses_local_time():
    # 18:40 UTC is 00:10 the next day in India: past 00:05 there, "yesterday" = the 21st.
    now = datetime(2026, 12, 21, 18, 40, tzinfo=UTC)
    assert periods.daily_is_due("00:05", "Asia/Kolkata", now) is True
    assert periods.yesterday("Asia/Kolkata", now) == date(2026, 12, 21)
    assert periods.daily_is_due("00:05", "Asia/Kolkata", datetime(2026, 12, 21, 18, 33,
                                                                  tzinfo=UTC)) is False


def test_report_daily_at_is_checked():
    assert periods.parse_daily_at("7:05") == "07:05"
    with pytest.raises(periods.PeriodError):
        periods.parse_daily_at("25:00")
