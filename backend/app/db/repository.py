"""Every SQL query in one place. Each function takes an open Session.

Rows are returned as plain dicts, so the orchestrator and the API never touch
ORM objects (which would need an open session to read).
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AgentAction, Event, Incident, MetricsSnapshot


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


def latest_event(session: Session, source: str, message: str) -> dict | None:
    """Newest event with this source and message (used to recover the last run)."""
    row = session.scalars(
        select(Event)
        .where(Event.source == source, Event.message == message)
        .order_by(Event.id.desc())
        .limit(1)
    ).first()
    return None if row is None else {"created_at": _iso(row.created_at), "details": row.details}
