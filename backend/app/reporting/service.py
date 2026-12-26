"""Generate reports without duplicates, on demand and on a schedule.

Three triggers, one code path (`request`):

  manual             POST /api/reports, from the Reports page
  incident_resolved  an incident has closed: its incident report is made
  schedule           REPORT_DAILY_AT has passed: yesterday's daily summary

The automatic two are found by `generate_due()`, which both the graph's
"report" node (every orchestrator run that routes to it) and a background
ticker (every minute, whatever the orchestrator is doing) call. Calling it
twice is harmless: that is the point of the duplicate protection.

How duplicates are prevented
----------------------------
A finished period, or a resolved incident, has a `dedup_key`. The column is
UNIQUE, so the database itself refuses a second row with the same key, even
from two requests at the same instant. Asking again simply returns the report
that already exists (`duplicate: true`). A FAILED report may be claimed for a
retry with a compare-and-set, so only one retry runs.

Waiting for the fix (Phase 14)
------------------------------
An incident usually resolves a few seconds after its fix runs, while the fix
is still being verified. An AUTOMATIC incident report (trigger
"incident_resolved", from the ticker or from an agent message) therefore
waits while a fix for the incident is proposed, approved or running, for at
most `fix_wait_minutes` after the incident resolved. Nothing is kept in
memory: the decision is made again from the database each time, so a backend
restart during the wait changes nothing. After the limit the report is made
and says the result is not known yet. A report that already exists is never
changed, and a manual request is never held back.

Why a failed report can never stop monitoring
---------------------------------------------
Generating only READS the other tables and writes its own `reports` row. Any
error is caught, saved on the report row (status "failed", with the message),
and logged. The graph node and the ticker catch everything as well. Monitoring,
remediation and deployments never wait for a report.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from ..db import Database, DatabaseError
from ..db import repository
from . import builder, periods
from . import queries as q

log = logging.getLogger(__name__)

TICK_SECONDS = 60
# A report still "generating" after this long was cut off by a restart.
STALE_AFTER = timedelta(minutes=5)
# An automatic report that failed is tried again only after this long, so a
# report that keeps failing does not fill the log every 15 seconds.
RETRY_AFTER = timedelta(minutes=10)
# Incidents resolved longer ago than this are not reported automatically
# (so turning Phase 6 on does not suddenly produce a report for every old
# incident). They can still be reported on demand.
AUTO_LOOKBACK = timedelta(hours=24)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --- errors the API turns into clear HTTP answers ----------------------------


class ReportError(Exception):
    status = 400
    code = "report_error"

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message, self.hint = message, hint

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


class InvalidReportRequest(ReportError):
    status, code = 422, "invalid_report_request"


class ReportNotFound(ReportError):
    status, code = 404, "report_not_found"


class IncidentNotFound(ReportError):
    status, code = 404, "incident_not_found"


class ReportNotReady(ReportError):
    """Download asked for a report that is still generating, or that failed."""

    status, code = 409, "report_not_ready"


@dataclass
class ReportSettings:
    timezone: str = "UTC"
    daily_enabled: bool = True
    daily_at: str = "00:05"
    incident_auto: bool = True
    window_minutes: int = builder.DEFAULT_PREDICTION_WINDOW_MINUTES
    poll_interval_seconds: int = 15
    fix_wait_minutes: int = 20  # Phase 14: see "Waiting for the fix" above

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


class ReportingService:
    def __init__(self, db: Database, settings: ReportSettings | None = None, clock=utcnow,
                 cmdb=None, resource_rules=None):
        self.db = db
        # Phase 9: the CMDB, for the SLA section (uptime from Prometheus). Without
        # it the section says uptime was not fetched; nothing else changes.
        self.cmdb = cmdb
        # Phase 10: the advice rules (headroom, minimum hours ...) for the resource section.
        self.resource_rules = resource_rules
        self.settings = settings or ReportSettings()
        periods.zone(self.settings.timezone)  # fail at startup on a typo, not at midnight
        self.settings.daily_at = periods.parse_daily_at(self.settings.daily_at)
        self.clock = clock
        # One report at a time in this process. The unique index covers the rest.
        self._lock = asyncio.Lock()
        self._loop_task: asyncio.Task | None = None

    # ------------------------------------------------------------ generating

    async def request(self, report_type: str, *, day: date | None = None,
                      start: datetime | None = None, end: datetime | None = None,
                      incident_id: int | None = None, trigger: str = "manual",
                      requested_by: str | None = None) -> dict[str, Any]:
        """Make one report, or return the one that already exists.

        Returns {"report": row, "duplicate": bool}; an automatic incident report
        whose fix has not finished returns {"report": None, "duplicate": False,
        "waiting": [the unfinished actions]} instead. Raises InvalidReportRequest
        or IncidentNotFound for bad input, DatabaseError if PostgreSQL is down.
        A report whose BUILDING fails is returned with status "failed".
        """
        now = self.clock()
        tz = self.settings.timezone
        try:
            if report_type == "daily":
                period = periods.daily(day or periods.yesterday(tz, now), tz, now)
            elif report_type == "custom":
                if start is None or end is None:
                    raise InvalidReportRequest("A custom report needs a start and an end.",
                                               "Send both, e.g. 2026-12-21T09:00.")
                period = periods.custom(start, end, tz, now)
            elif report_type == "incident":
                period = None
            else:
                raise InvalidReportRequest(f"Unknown report type '{report_type}'.",
                                           "Use incident, daily or custom.")
        except periods.PeriodError as exc:
            raise InvalidReportRequest(str(exc), "Check the dates and try again.") from exc

        if period is not None:
            fields = {"report_type": report_type, "period_start": period.start,
                      "period_end": period.end, "timezone": tz, "title": period.label,
                      "dedup_key": period.dedup_key}
        else:
            if incident_id is None:
                raise InvalidReportRequest("An incident report needs an incident_id.",
                                           "Pick an incident from the list.")
            inc = await self.db.run(lambda s: q.incident(s, incident_id))
            if inc is None:
                raise IncidentNotFound(f"There is no incident #{incident_id}.",
                                       "See GET /api/incidents for the list.")
            resolved = inc["resolved_at"] is not None
            label = inc["metric"] + (f" ({inc['target']})" if inc["target"] else "")
            fields = {"report_type": "incident", "period_start": inc["opened_at"],
                      "period_end": inc["resolved_at"], "timezone": tz,
                      "incident_id": incident_id,
                      "title": f"Incident report #{incident_id}: {label}"
                               + ("" if resolved else " - still open"),
                      # An open incident is still changing, so it gets no key.
                      "dedup_key": f"incident:{incident_id}" if resolved else None}
        fields.update(trigger=trigger, requested_by=requested_by)

        if period is None and trigger == "incident_resolved" and fields["dedup_key"]:
            waiting = await self._fixes_to_wait_for(incident_id, inc["resolved_at"], now)
            if waiting:
                return {"report": None, "duplicate": False, "waiting": waiting}

        async with self._lock:
            row, duplicate = await self._claim(fields)
            if duplicate:
                return {"report": row, "duplicate": True}
            return {"report": await self._fill(row, period), "duplicate": False}

    async def _fixes_to_wait_for(self, incident_id: int, resolved_at: datetime,
                                 now: datetime) -> list[dict]:
        """The incident's unfinished fixes, if the report should wait for them.

        Empty when a report already exists (asking again returns it unchanged),
        when every fix has finished, or when the wait limit has passed."""
        if resolved_at < now - timedelta(minutes=self.settings.fix_wait_minutes):
            return []
        key = f"incident:{incident_id}"

        def check(s):
            if repository.get_report_by_key(s, key) is not None:
                return []
            return repository.active_fixes_for_incident(s, incident_id)
        return await self.db.run(check)

    async def _claim(self, fields: dict) -> tuple[dict, bool]:
        """Create the row, or find the existing one. Returns (row, is_duplicate)."""
        key = fields["dedup_key"]
        if key:
            existing = await self.db.run(lambda s: repository.get_report_by_key(s, key))
            if existing:
                if existing["status"] != "failed":
                    return existing, True  # ready, or being generated right now
                retried = await self.db.run(lambda s: repository.restart_report(
                    s, existing["id"], fields["trigger"], fields["requested_by"], self.clock()))
                if not retried:  # someone else claimed the retry first
                    return await self.db.run(
                        lambda s: repository.get_report(s, existing["id"])), True
                return {**existing, "status": "generating"}, False
        try:
            return await self.db.run(
                lambda s: repository.create_report(s, fields, self.clock())), False
        except DatabaseError as exc:
            if exc.code != "conflict" or not key:
                raise
            # Another process saved the same key a moment ago: that one wins.
            return await self.db.run(lambda s: repository.get_report_by_key(s, key)), True

    async def _fill(self, row: dict, period: periods.Period | None) -> dict:
        """Run the queries and save the result. Never leaves a row 'generating'."""
        report_id, now, tz = row["id"], self.clock(), self.settings.timezone
        settings = self.settings

        def build(session):
            if period is None:
                data = builder.build_incident_report(
                    session, row["incident_id"], now, tz, settings.poll_interval_seconds,
                    settings.window_minutes)
                return data, builder.incident_summary(data)
            data = builder.build_period_report(session, period, now,
                                               settings.poll_interval_seconds,
                                               settings.window_minutes, sla_input=sla_input,
                                               resource_rules=self.resource_rules)
            return data, builder.period_summary(data)

        try:
            sla_input = await self._sla_input(period)
            data, summary = await self.db.run(build)
            data = builder.round_floats(data)
            return await self.db.run(lambda s: repository.finish_report(
                s, report_id, "ready", self.clock(), summary=summary, data=data))
        except DatabaseError:
            # PostgreSQL went away mid-way. Try to mark the row; if even that is
            # impossible, STALE_AFTER marks it failed once the database is back.
            await self._mark_failed(report_id, "The database could not be read while this "
                                               "report was being generated.")
            raise
        except Exception as exc:  # a bug: record it on the row, never hide it
            log.exception("Report #%s failed", report_id)
            return await self._mark_failed(report_id, f"{type(exc).__name__}: {exc}")

    async def _sla_input(self, period: periods.Period | None) -> dict | None:
        """Phase 9: uptime for the period, read from Prometheus BEFORE the database
        session opens. A Prometheus problem becomes a note in the report, never a
        failed report; the CMDB is seeded first so the section has its services."""
        if self.cmdb is None:
            return None
        await self.cmdb.ensure_seeded()
        if period is None:
            return None  # an incident report needs no uptime
        try:
            return await self.cmdb.uptime_between(period.start, period.observed_end)
        except Exception as exc:  # never let the SLA part fail the report
            log.exception("SLA uptime for a report failed")
            return {"uptime": {}, "error": f"{type(exc).__name__}: {exc}", "step_seconds": None}

    async def _mark_failed(self, report_id: int, error: str) -> dict | None:
        try:
            return await self.db.run(lambda s: repository.finish_report(
                s, report_id, "failed", self.clock(), error=error))
        except DatabaseError:
            return None

    # ------------------------------------------------- automatic triggers

    async def generate_due(self) -> list[dict]:
        """Make every report that is due now. Safe to call as often as you like.

        Returns the reports made by THIS call (not the ones that already existed).
        """
        now = self.clock()
        await self.db.run(lambda s: repository.fail_stale_reports(s, now - STALE_AFTER, now))
        made: list[dict] = []
        if self.settings.incident_auto:
            wait_since = now - timedelta(minutes=self.settings.fix_wait_minutes)
            due = await self.db.run(lambda s: repository.resolved_incidents_without_report(
                s, now - AUTO_LOOKBACK, now, now - RETRY_AFTER, wait_since=wait_since))
            for incident_id in due:
                made += await self._auto("incident", incident_id=incident_id,
                                         trigger="incident_resolved")
        if self.settings.daily_enabled and periods.daily_is_due(
                self.settings.daily_at, self.settings.timezone, now):
            day = periods.yesterday(self.settings.timezone, now)
            key = periods.daily(day, self.settings.timezone, now).dedup_key
            existing = await self.db.run(lambda s: repository.get_report_by_key(s, key))
            if existing is None or (existing["status"] == "failed" and
                                    _older_than(existing["finished_at"], now - RETRY_AFTER)):
                made += await self._auto("daily", day=day, trigger="schedule")
        return made

    async def _auto(self, report_type: str, **kwargs) -> list[dict]:
        """One automatic report. Its failure is logged and never stops the others."""
        try:
            result = await self.request(report_type, **kwargs)
        except DatabaseError:
            raise  # nothing else can work either; the caller logs it once
        except Exception:
            log.exception("Automatic %s report failed", report_type)
            return []
        if result.get("waiting"):
            return []  # its fix has not finished: asked again on the next tick
        return [] if result["duplicate"] else [result["report"]]

    # ---------------------------------------------------------- the ticker

    def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._loop(), name="report-ticker")

    async def stop(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
            await asyncio.gather(self._loop_task, return_exceptions=True)
            self._loop_task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.generate_due()
            except DatabaseError as exc:
                log.warning("Report tick skipped: %s", exc.message)
            except Exception:
                log.exception("Report tick failed")
            await asyncio.sleep(TICK_SECONDS)

    # -------------------------------------------------------------- reading

    async def get(self, report_id: int) -> dict:
        row = await self.db.run(lambda s: repository.get_report(s, report_id))
        if row is None:
            raise ReportNotFound(f"There is no report #{report_id}.",
                                 "See GET /api/reports for the list.")
        return row

    async def ready(self, report_id: int) -> dict:
        """The report, if it can be downloaded."""
        row = await self.get(report_id)
        if row["status"] == "generating":
            raise ReportNotReady(f"Report #{report_id} is still being generated.",
                                 "Wait a few seconds and try again.")
        if row["status"] == "failed":
            raise ReportNotReady(f"Report #{report_id} failed: {row['error']}",
                                 "Generate it again from the Reports page.")
        return row

    async def overview(self, report_type: str | None, limit: int) -> dict[str, Any]:
        rows = await self.db.run(lambda s: repository.list_reports(s, report_type, limit))
        generating = await self.db.run(repository.count_generating)
        now = self.clock()
        day = periods.yesterday(self.settings.timezone, now)
        return {"reports": rows, "generating": generating, "settings": self.settings.to_dict(),
                "next_daily_report": {"day": (day + timedelta(days=1)).isoformat(),
                                      "after": self.settings.daily_at,
                                      "timezone": self.settings.timezone}
                if self.settings.daily_enabled else None}


def _older_than(iso: str | None, cutoff: datetime) -> bool:
    return iso is None or datetime.fromisoformat(iso) < cutoff


def build_from_config(db: Database, cmdb=None, resource_rules=None) -> ReportingService:
    from .. import config

    return ReportingService(db, ReportSettings(
        timezone=config.REPORT_TIMEZONE, daily_enabled=config.REPORT_DAILY_ENABLED,
        daily_at=config.REPORT_DAILY_AT, incident_auto=config.REPORT_INCIDENT_AUTO,
        window_minutes=config.REPORT_PREDICTION_WINDOW_MINUTES,
        poll_interval_seconds=config.POLL_INTERVAL_SECONDS,
        fix_wait_minutes=config.REPORT_FIX_WAIT_MINUTES), cmdb=cmdb,
        resource_rules=resource_rules)
