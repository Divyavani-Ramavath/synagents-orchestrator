"""The SQL behind every number in a report.

Each function takes an open Session and a period [start, end) in UTC, and
returns plain dicts. Averages, peaks and counts are computed BY THE DATABASE
(AVG, MAX, COUNT, GROUP BY), so a reviewer can rerun the same SQL in psql and
get the same figure. Only things SQL cannot do portably across PostgreSQL and
the tests' SQLite (subtracting two timestamps, finding gaps between
consecutive rows) are worked out in Python, from rows these queries return.

The other queries of the project live in db/repository.py. These are kept
next to the report because every figure must be traceable to one of them.
"""

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db.models import (
    Deployment,
    Event,
    Incident,
    MetricsSnapshot,
    PredictedIncident,
    Prediction,
    RemediationAction,
)

# The host metrics stored in metrics_snapshots, with how each is shown.
METRICS = {
    "cpu": ("CPU", "%"),
    "memory": ("Memory", "%"),
    "disk": ("Disk", "%"),
    "network": ("Network", "B/s"),
}

REMEDIATION_STATUSES = ("proposed", "approved", "running", "succeeded", "failed", "dry_run",
                        "rejected", "expired", "not_needed")
DEPLOYMENT_STATUSES = ("requested", "approved", "deploying", "verifying", "rolling_back",
                       "succeeded", "rolled_back", "failed", "rejected", "expired")


def utc(value: datetime | None) -> datetime | None:
    """SQLite hands datetimes back without a zone; they are UTC. PostgreSQL keeps it."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def iso(value: datetime | None) -> str | None:
    value = utc(value)
    return None if value is None else value.isoformat()


# --- metrics ------------------------------------------------------------------


def metric_stats(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    """AVG and MAX of each metric, and how many readings each one had.

    A reading stored as NULL ("no reading") is skipped by AVG and MAX and not
    counted, as SQL does, so a missing value never pulls an average down.
    """
    ts = MetricsSnapshot.timestamp
    in_period = (ts >= start, ts < end)
    columns = {name: getattr(MetricsSnapshot, name) for name in METRICS}
    row = session.execute(
        select(
            func.count(MetricsSnapshot.id), func.min(ts), func.max(ts),
            *[part for col in columns.values()
              for part in (func.avg(col), func.max(col), func.count(col))],
        ).where(*in_period)
    ).one()
    snapshots, first, last = row[0], row[1], row[2]
    out: dict[str, Any] = {"snapshots": snapshots, "first_reading": iso(first),
                           "last_reading": iso(last), "metrics": {}}
    for i, (name, col) in enumerate(columns.items()):
        average, peak, readings = row[3 + 3 * i], row[4 + 3 * i], row[5 + 3 * i]
        peak_at = None
        if peak is not None:
            # When the peak happened: the first reading that reached it.
            peak_at = session.scalar(
                select(ts).where(*in_period, col == peak).order_by(ts).limit(1))
        label, unit = METRICS[name]
        out["metrics"][name] = {
            "label": label, "unit": unit, "readings": readings,
            "average": None if average is None else float(average),
            "peak": None if peak is None else float(peak),
            "peak_at": iso(peak_at),
        }
    return out


def reading_times(session: Session, start: datetime, end: datetime) -> list[datetime]:
    """When each reading was taken, oldest first: the input for finding gaps."""
    rows = session.scalars(select(MetricsSnapshot.timestamp)
                           .where(MetricsSnapshot.timestamp >= start,
                                  MetricsSnapshot.timestamp < end)
                           .order_by(MetricsSnapshot.timestamp))
    return [utc(t) for t in rows]


def series(session: Session, start: datetime, end: datetime) -> list[dict]:
    """Every reading in the period, for the charts. Bucketed later in Python."""
    rows = session.execute(
        select(MetricsSnapshot.timestamp, MetricsSnapshot.cpu, MetricsSnapshot.memory,
               MetricsSnapshot.disk, MetricsSnapshot.network)
        .where(MetricsSnapshot.timestamp >= start, MetricsSnapshot.timestamp < end)
        .order_by(MetricsSnapshot.timestamp))
    return [{"t": utc(t), "cpu": c, "memory": m, "disk": d, "network": n}
            for t, c, m, d, n in rows]


def monitoring_failures(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    """Orchestrator runs whose monitoring step failed, and the most common reason."""
    where = (Event.created_at >= start, Event.created_at < end,
             Event.source == "monitor", Event.level == "error")
    total = session.scalar(select(func.count(Event.id)).where(*where)) or 0
    top = session.execute(
        select(Event.message, func.count(Event.id).label("n")).where(*where)
        .group_by(Event.message).order_by(func.count(Event.id).desc()).limit(1)
    ).first()
    return {"failed_runs": total, "most_common_error": top[0] if top else None,
            "most_common_error_count": top[1] if top else 0}


# --- incidents ----------------------------------------------------------------


def incidents_opened(session: Session, start: datetime, end: datetime) -> list[dict]:
    """Incidents that OPENED in the period, with their resolution if any."""
    rows = session.scalars(select(Incident)
                           .where(Incident.opened_at >= start, Incident.opened_at < end)
                           .order_by(Incident.opened_at))
    return [{"id": r.id, "severity": r.severity, "metric": r.metric, "target": r.target,
             "value": r.value, "threshold": r.threshold, "status": r.status,
             "opened_at": utc(r.opened_at), "resolved_at": utc(r.resolved_at)} for r in rows]


def incident_counts(session: Session, start: datetime, end: datetime) -> dict[str, dict]:
    """COUNT(*) GROUP BY severity, and GROUP BY status."""
    where = (Incident.opened_at >= start, Incident.opened_at < end)
    by = lambda col: dict(session.execute(  # noqa: E731
        select(col, func.count(Incident.id)).where(*where).group_by(col)).all())
    return {"by_severity": by(Incident.severity), "by_status": by(Incident.status),
            "by_metric": by(Incident.metric)}


# --- predictions --------------------------------------------------------------


def predicted_opened(session: Session, start: datetime, end: datetime) -> list[dict]:
    """Predicted failures (forecasts) that opened in the period."""
    rows = session.scalars(select(PredictedIncident)
                           .where(PredictedIncident.opened_at >= start,
                                  PredictedIncident.opened_at < end)
                           .order_by(PredictedIncident.opened_at))
    return [{"id": r.id, "metric": r.metric, "target": r.target, "severity": r.severity,
             "risk": r.risk,
             "reason": r.reason, "opened_at": utc(r.opened_at),
             "resolved_at": utc(r.resolved_at)} for r in rows]


def risk_scores(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    """How many risk scores the Predictive Agent wrote, and their average and peak."""
    row = session.execute(
        select(func.count(Prediction.id), func.avg(Prediction.risk), func.max(Prediction.risk),
               func.count(func.distinct(Prediction.run_id)))
        .where(Prediction.created_at >= start, Prediction.created_at < end)).one()
    return {"scores": row[0], "average_risk": None if row[1] is None else float(row[1]),
            "peak_risk": None if row[2] is None else float(row[2]), "runs_scored": row[3]}


# --- remediation and deployments ----------------------------------------------


def remediation_counts(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    """Remediation actions PROPOSED in the period, COUNT(*) GROUP BY status."""
    where = (RemediationAction.proposed_at >= start, RemediationAction.proposed_at < end)
    by_status = dict(session.execute(
        select(RemediationAction.status, func.count(RemediationAction.id))
        .where(*where).group_by(RemediationAction.status)).all())
    # "Approved" means a human said yes: it has an approver and was not
    # rejected. Read-only actions run without approval and are counted apart.
    approved = session.scalar(select(func.count(RemediationAction.id)).where(
        *where, RemediationAction.approver.is_not(None),
        RemediationAction.status.not_in(("rejected", "expired")),
        RemediationAction.read_only.is_(False))) or 0
    auto_run = session.scalar(select(func.count(RemediationAction.id)).where(
        *where, RemediationAction.read_only.is_(True))) or 0
    dry_run = session.scalar(select(func.count(RemediationAction.id)).where(
        *where, RemediationAction.dry_run.is_(True))) or 0
    on_targets = dict(session.execute(
        select(RemediationAction.target, func.count(RemediationAction.id))
        .where(*where).group_by(RemediationAction.target)).all())
    return {"by_status": by_status, "approved": approved, "auto_run_read_only": auto_run,
            "dry_run": dry_run, "by_target": on_targets}


def deployment_rows(session: Session, start: datetime, end: datetime) -> list[dict]:
    """Deployments and rollbacks REQUESTED in the period."""
    rows = session.scalars(select(Deployment)
                           .where(Deployment.requested_at >= start, Deployment.requested_at < end)
                           .order_by(Deployment.requested_at))
    return [{"id": r.id, "kind": r.kind, "from_version": r.from_version,
             "to_version": r.to_version, "status": r.status, "requested_at": utc(r.requested_at),
             "finished_at": utc(r.finished_at), "rollback_reason": r.rollback_reason}
            for r in rows]


def deployment_counts(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    where = (Deployment.requested_at >= start, Deployment.requested_at < end)
    by = lambda col: dict(session.execute(  # noqa: E731
        select(col, func.count(Deployment.id)).where(*where).group_by(col)).all())
    # Blocked requests never become rows (nothing was saved); they leave an
    # audit event instead, so they are counted from the events table.
    blocked = session.scalar(select(func.count(Event.id)).where(
        Event.created_at >= start, Event.created_at < end, Event.source == "deploy",
        Event.message.like("%BLOCKED%"))) or 0
    return {"by_status": by(Deployment.status), "by_kind": by(Deployment.kind),
            "by_version": by(Deployment.to_version), "blocked_requests": blocked}


# --- one incident (the incident report) ---------------------------------------


def incident(session: Session, incident_id: int) -> dict | None:
    row = session.get(Incident, incident_id)
    if row is None:
        return None
    return {"id": row.id, "severity": row.severity, "metric": row.metric, "target": row.target,
            "value": row.value, "threshold": row.threshold, "status": row.status,
            "opened_at": utc(row.opened_at), "resolved_at": utc(row.resolved_at)}


def analyze_events_near(session: Session, at: datetime, seconds: int = 5) -> list[dict]:
    """The 'Incident opened' / 'resolved' events written in the same run as `at`."""
    rows = session.scalars(select(Event).where(
        Event.source == "analyze",
        Event.created_at >= at - timedelta(seconds=seconds),
        Event.created_at <= at + timedelta(seconds=seconds)).order_by(Event.id))
    return [{"at": utc(r.created_at), "message": r.message, "details": r.details or {}}
            for r in rows]


def predicted_before(session: Session, metric: str, target: str | None, at: datetime,
                     window: timedelta) -> list[dict]:
    """Predicted failures for `metric` (of that container, if any) opened in the `window` before `at`."""
    rows = session.scalars(select(PredictedIncident).where(
        PredictedIncident.metric == metric, PredictedIncident.target == target,
        PredictedIncident.opened_at >= at - window,
        PredictedIncident.opened_at <= at).order_by(PredictedIncident.opened_at))
    return [{"id": r.id, "severity": r.severity, "risk": r.risk, "reason": r.reason,
             "opened_at": utc(r.opened_at), "resolved_at": utc(r.resolved_at)} for r in rows]


def remediation_for(session: Session, incident_id: int) -> list[dict]:
    rows = session.scalars(select(RemediationAction).where(
        RemediationAction.source == "incident", RemediationAction.incident_id == incident_id)
        .order_by(RemediationAction.id))
    return [{"id": r.id, "action": r.action, "target": r.target, "status": r.status,
             "reason": r.reason, "risk": r.risk, "read_only": r.read_only, "dry_run": r.dry_run,
             "approver": r.approver, "decision_note": r.decision_note,
             "proposed_at": utc(r.proposed_at), "expires_at": utc(r.expires_at),
             "decided_at": utc(r.decided_at), "started_at": utc(r.started_at),
             "executed_at": utc(r.executed_at), "finished_at": utc(r.finished_at),
             "before": (r.metrics_before or {}).get("value"),
             "after": (r.metrics_after or {}).get("value"),
             "verification": (r.verification or {}).get("summary"), "error": r.error}
            for r in rows]


def deployments_for(session: Session, incident_id: int) -> list[dict]:
    """Deployments linked to an incident (a failed rollback opens one)."""
    rows = session.scalars(select(Deployment).where(Deployment.incident_id == incident_id)
                           .order_by(Deployment.id))
    return [{"id": r.id, "kind": r.kind, "from_version": r.from_version,
             "to_version": r.to_version, "status": r.status, "error": r.error,
             "requested_at": utc(r.requested_at), "finished_at": utc(r.finished_at)}
            for r in rows]


def same_metric_incidents(session: Session, metric: str, target: str | None,
                          start: datetime, end: datetime) -> int:
    """How many incidents on the same metric (and container) opened in a window."""
    query = select(func.count(Incident.id)).where(
        Incident.metric == metric, Incident.opened_at >= start, Incident.opened_at < end)
    if target is not None:
        query = query.where(Incident.target == target)
    return session.scalar(query) or 0
