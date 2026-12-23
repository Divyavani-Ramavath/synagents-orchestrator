"""Which span of time a report covers.

Everything in the database is stored in UTC. People think in local days, so a
daily report covers one calendar day in REPORT_TIMEZONE, converted to UTC for
the queries. A day is not always 24 hours: on a daylight-saving change it is
23 or 25, and zoneinfo gets that right (tested in test_reporting_periods.py).

A period is FINISHED when its end is in the past. Only a finished period gets a
`dedup_key`, the value the database keeps unique, so the same finished day can
never be reported twice. A period that is still going on (today, or a range
ending in the future) is marked `partial`: its numbers will still change, so it
may be generated again and is never treated as a duplicate.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Longest custom range. A month of readings every 15 s is about 180,000 rows,
# which one report can still read in a few seconds.
MAX_CUSTOM_DAYS = 31


class PeriodError(ValueError):
    """The request does not describe a period that can be reported on."""


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise PeriodError(
            f"Unknown time zone '{name}'. Use a name like UTC or Asia/Kolkata.") from exc


@dataclass(frozen=True)
class Period:
    kind: str  # "daily" or "custom"
    start: datetime  # UTC, inclusive
    end: datetime  # UTC, exclusive
    timezone: str  # how times are shown in the report
    label: str  # e.g. "Daily summary for 2026-12-21 (Asia/Kolkata)"
    partial: bool  # True = the period has not ended yet
    observed_end: datetime  # end, or "now" for a partial period

    @property
    def dedup_key(self) -> str | None:
        """Unique per finished period; None while the period is still going on."""
        if self.partial:
            return None
        return f"{self.kind}:{self.start.isoformat()}/{self.end.isoformat()}"

    def to_dict(self) -> dict:
        return {
            "kind": self.kind, "start": self.start.isoformat(), "end": self.end.isoformat(),
            "timezone": self.timezone, "label": self.label, "partial": self.partial,
            "observed_end": self.observed_end.isoformat(),
            "hours": round((self.end - self.start).total_seconds() / 3600, 2),
        }


def _finish(kind: str, start: datetime, end: datetime, tz_name: str, label: str,
            now: datetime) -> Period:
    if start >= now:
        raise PeriodError("That period has not started yet, so there is nothing to report.")
    partial = end > now
    return Period(kind, start, end, tz_name, label + (" - so far" if partial else ""),
                  partial, min(end, now))


def daily(day: date, tz_name: str, now: datetime) -> Period:
    """One local calendar day, midnight to midnight in `tz_name`."""
    tz = zone(tz_name)
    start = datetime.combine(day, time(0), tz).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), time(0), tz).astimezone(timezone.utc)
    return _finish("daily", start, end, tz_name, f"Daily summary for {day.isoformat()} ({tz_name})",
                   now)


def custom(start: datetime, end: datetime, tz_name: str, now: datetime) -> Period:
    """Any range. A time without a zone is read in `tz_name`."""
    tz = zone(tz_name)
    start = (start if start.tzinfo else start.replace(tzinfo=tz)).astimezone(timezone.utc)
    end = (end if end.tzinfo else end.replace(tzinfo=tz)).astimezone(timezone.utc)
    if end <= start:
        raise PeriodError("The end of the range must be after its start.")
    if end - start > timedelta(days=MAX_CUSTOM_DAYS):
        raise PeriodError(f"A custom range may be at most {MAX_CUSTOM_DAYS} days long.")
    local = lambda t: t.astimezone(tz).strftime("%Y-%m-%d %H:%M")  # noqa: E731
    return _finish("custom", start, end, tz_name,
                   f"Report for {local(start)} to {local(end)} ({tz_name})", now)


def yesterday(tz_name: str, now: datetime) -> date:
    """The local date before `now`'s local date: what the daily schedule reports on."""
    return now.astimezone(zone(tz_name)).date() - timedelta(days=1)


def daily_is_due(daily_at: str, tz_name: str, now: datetime) -> bool:
    """True once the local clock has passed REPORT_DAILY_AT today."""
    hours, minutes = (int(part) for part in daily_at.split(":"))
    local_now = now.astimezone(zone(tz_name))
    return local_now.time() >= time(hours, minutes)


def parse_daily_at(value: str) -> str:
    """Check REPORT_DAILY_AT is HH:MM, so a typo fails at startup, not at midnight."""
    try:
        hours, minutes = (int(part) for part in value.strip().split(":"))
        time(hours, minutes)
    except ValueError as exc:
        raise PeriodError(f"REPORT_DAILY_AT must look like 00:05, not '{value}'.") from exc
    return f"{hours:02d}:{minutes:02d}"
