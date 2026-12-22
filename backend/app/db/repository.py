"""Every SQL query in one place. Each function takes an open Session.

Rows are returned as plain dicts, so the orchestrator and the API never touch
ORM objects (which would need an open session to read).
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import (
    AgentAction,
    Event,
    Incident,
    MetricsSnapshot,
    PredictedIncident,
    Prediction,
)


def _iso(value: datetime | None) -> str | None:
    """Datetimes leave the database as UTC ISO text (SQLite drops the zone)."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def incident_to_dict(row: Incident) -> dict:
    return {
        "id": row.id,
        "severity": row.severity,
        "metric": row.metric,
        "value": row.value,
        "threshold": row.threshold,
        "status": row.status,
        "opened_at": _iso(row.opened_at),
        "resolved_at": _iso(row.resolved_at),
    }


def open_incidents(session: Session) -> list[dict]:
    rows = session.scalars(select(Incident).where(Incident.status == "open").order_by(Incident.id))
    return [incident_to_dict(r) for r in rows]


def list_incidents(session: Session, status: str | None, limit: int) -> list[dict]:
    query = select(Incident).order_by(Incident.id.desc()).limit(limit)
    if status:
        query = query.where(Incident.status == status)
    return [incident_to_dict(r) for r in session.scalars(query)]


def list_agent_actions(session: Session, limit: int) -> list[dict]:
    rows = session.scalars(select(AgentAction).order_by(AgentAction.id.desc()).limit(limit))
    return [
        {
            "id": r.id,
            "agent_name": r.agent_name,
            "action": r.action,
            "details": r.details,
            "status": r.status,
            "created_at": _iso(r.created_at),
        }
        for r in rows
    ]


def list_events(session: Session, limit: int) -> list[dict]:
    rows = session.scalars(select(Event).order_by(Event.id.desc()).limit(limit))
    return [
        {
            "id": r.id,
            "created_at": _iso(r.created_at),
            "run_id": r.run_id,
            "level": r.level,
            "source": r.source,
            "message": r.message,
            "details": r.details,
        }
        for r in rows
    ]


def list_snapshots(session: Session, since: timedelta) -> list[dict]:
    """Stored readings from the last `since`, oldest first (ready for a chart)."""
    cutoff = datetime.now(timezone.utc) - since
    rows = session.scalars(
        select(MetricsSnapshot)
        .where(MetricsSnapshot.timestamp >= cutoff)
        .order_by(MetricsSnapshot.timestamp)
    )
    return [
        {
            "timestamp": _iso(r.timestamp),
            "cpu": r.cpu,
            "memory": r.memory,
            "disk": r.disk,
            "network": r.network,
            "load": r.load,
        }
        for r in rows
    ]


def list_snapshots_since_minutes(session: Session, minutes: int) -> list[dict]:
    """Stored readings from the last `minutes`, oldest first (used by the agent)."""
    return list_snapshots(session, timedelta(minutes=minutes))


def count_snapshots(session: Session) -> int:
    return int(session.scalar(select(func.count()).select_from(MetricsSnapshot)) or 0)


def all_snapshots(session: Session, limit: int = 50_000) -> list[dict]:
    """Every stored reading, oldest first. The training set.

    `limit` is a safety net so a long-running install cannot load millions of
    rows into memory; the newest rows are the ones kept.
    """
    newest_first = session.scalars(
        select(MetricsSnapshot).order_by(MetricsSnapshot.timestamp.desc()).limit(limit)
    )
    rows = list(newest_first)[::-1]  # back to oldest first
    return [
        {
            "timestamp": _iso(r.timestamp),
            "cpu": r.cpu,
            "memory": r.memory,
            "disk": r.disk,
            "network": r.network,
            "load": r.load,
        }
        for r in rows
    ]


def all_incidents_for_training(session: Session) -> list[dict]:
    """Every incident, as the labels for evaluating the model."""
    rows = session.scalars(select(Incident).order_by(Incident.opened_at))
    return [incident_to_dict(r) for r in rows]


# --- Phase 3: predictions ----------------------------------------------------


def _prediction_to_dict(row: Prediction) -> dict:
    return {
        "id": row.id,
        "created_at": _iso(row.created_at),
        "run_id": row.run_id,
        "metric": row.metric,
        "risk": row.risk,
        "predicted_time_to_failure": row.predicted_time_to_failure,
        "model_version": row.model_version,
        "driver": row.driver,
        "reason": row.reason,
    }


def predicted_incident_to_dict(row: PredictedIncident) -> dict:
    return {
        "id": row.id,
        "metric": row.metric,
        "severity": row.severity,
        "risk": row.risk,
        "reason": row.reason,
        "predicted_time_to_failure": row.predicted_time_to_failure,
        "model_version": row.model_version,
        "status": row.status,
        "opened_at": _iso(row.opened_at),
        "resolved_at": _iso(row.resolved_at),
    }


def open_predicted_incidents(session: Session) -> list[dict]:
    rows = session.scalars(
        select(PredictedIncident)
        .where(PredictedIncident.status == "open")
        .order_by(PredictedIncident.id)
    )
    return [predicted_incident_to_dict(r) for r in rows]


def list_predicted_incidents(session: Session, status: str | None, limit: int) -> list[dict]:
    query = select(PredictedIncident).order_by(PredictedIncident.id.desc()).limit(limit)
    if status:
        query = query.where(PredictedIncident.status == status)
    return [predicted_incident_to_dict(r) for r in session.scalars(query)]


def list_predictions(session: Session, since: timedelta, metric: str | None = None) -> list[dict]:
    """Prediction rows from the last `since`, oldest first (ready for a chart)."""
    cutoff = datetime.now(timezone.utc) - since
    query = (
        select(Prediction)
        .where(Prediction.created_at >= cutoff)
        .order_by(Prediction.created_at)
    )
    if metric:
        query = query.where(Prediction.metric == metric)
    return [_prediction_to_dict(r) for r in session.scalars(query)]


def recent_risks(session: Session, runs: int) -> dict[str, list[float]]:
    """Risk per metric from the last `runs` saved runs, newest first.

    Used to confirm that a predicted failure has been high (or low) for
    several runs before it is opened (or closed).
    """
    if runs <= 0:
        return {}
    # Eight metrics' worth of headroom, so adding a metric does not silently
    # shorten the history each one gets.
    rows = session.scalars(
        select(Prediction).order_by(Prediction.id.desc()).limit(runs * 8)
    )
    out: dict[str, list[float]] = {}
    for row in rows:
        risks = out.setdefault(row.metric, [])
        if len(risks) < runs:
            risks.append(row.risk)
    return out


def latest_predictions(session: Session) -> list[dict]:
    """The newest prediction for each metric, from the most recent run."""
    newest_run = session.scalar(
        select(Prediction.run_id).order_by(Prediction.id.desc()).limit(1)
    )
    if newest_run is None:
        return []
    rows = session.scalars(
        select(Prediction).where(Prediction.run_id == newest_run).order_by(Prediction.id)
    )
    return [_prediction_to_dict(r) for r in rows]


def latest_event(session: Session, source: str, message: str) -> dict | None:
    """Newest event with this source and message (used to recover the last run)."""
    row = session.scalars(
        select(Event)
        .where(Event.source == source, Event.message == message)
        .order_by(Event.id.desc())
        .limit(1)
    ).first()
    return None if row is None else {"created_at": _iso(row.created_at), "details": row.details}
