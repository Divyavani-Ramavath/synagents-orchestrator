"""Every SQL query in one place. Each function takes an open Session.

Rows are returned as plain dicts, so the orchestrator and the API never touch
ORM objects (which would need an open session to read).
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .models import (
    AgentAction,
    Event,
    Incident,
    MetricsSnapshot,
    PredictedIncident,
    Prediction,
    RemediationAction,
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
        "target": row.target,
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


# --- Phase 4: remediation actions ----------------------------------------------
#
# Every status change goes through transition(). It is a "compare and set": the
# UPDATE only matches if the row is STILL in one of the expected statuses. Two
# clicks on Approve both send the UPDATE, but only the first one matches; the
# second finds the row already "approved" and changes nothing. That is what
# makes a double click run the action once, even across two backend processes.


def remediation_action_to_dict(row: RemediationAction) -> dict:
    return {
        "id": row.id,
        "source": row.source,
        "incident_id": row.incident_id,
        "metric": row.metric,
        "playbook_id": row.playbook_id,
        "action": row.action,
        "target": row.target,
        "read_only": row.read_only,
        "reason": row.reason,
        "risk": row.risk,
        "expected_effect": row.expected_effect,
        "attempt": row.attempt,
        "recover_below": row.recover_below,
        "dry_run": row.dry_run,
        "status": row.status,
        "approver": row.approver,
        "decision_note": row.decision_note,
        "proposed_at": _iso(row.proposed_at),
        "expires_at": _iso(row.expires_at),
        "decided_at": _iso(row.decided_at),
        "started_at": _iso(row.started_at),
        "executed_at": _iso(row.executed_at),
        "finished_at": _iso(row.finished_at),
        "metrics_before": row.metrics_before,
        "metrics_after": row.metrics_after,
        "result": row.result,
        "verification": row.verification,
        "error": row.error,
    }


def audit(session: Session, action_id: int, level: str, message: str, details: dict) -> None:
    """One line in the events table for every change to an action."""
    session.add(Event(
        created_at=datetime.now(timezone.utc), run_id=None, level=level, source="remediate",
        message=message, details={"action_id": action_id, **details},
    ))


def create_remediation_action(session: Session, fields: dict) -> dict:
    """Insert a proposal. The partial unique index refuses a second active one
    for the same incident (raised as DatabaseError code "conflict")."""
    row = RemediationAction(status="proposed", **fields)
    session.add(row)
    session.flush()  # assigns row.id, and runs the unique check now
    audit(session, row.id, "warning" if not row.read_only else "info",
          f"Proposed {row.action} on {row.target} (#{row.id}, risk {row.risk}).",
          {"to": "proposed", "reason": row.reason, "dry_run": row.dry_run})
    return remediation_action_to_dict(row)


def get_remediation_action(session: Session, action_id: int) -> dict | None:
    row = session.get(RemediationAction, action_id)
    return None if row is None else remediation_action_to_dict(row)


def list_remediation_actions(session: Session, status: str | None, limit: int) -> list[dict]:
    query = select(RemediationAction).order_by(RemediationAction.id.desc()).limit(limit)
    if status:
        query = query.where(RemediationAction.status == status)
    return [remediation_action_to_dict(r) for r in session.scalars(query)]


def pending_remediation_actions(session: Session) -> list[dict]:
    """Proposals waiting for a human, oldest first (the first to expire)."""
    rows = session.scalars(
        select(RemediationAction)
        .where(RemediationAction.status == "proposed", RemediationAction.read_only.is_(False))
        .order_by(RemediationAction.expires_at)
    )
    return [remediation_action_to_dict(r) for r in rows]


def remediation_history(session: Session, keys: list[tuple[str, int]]) -> list[dict]:
    """Every action ever made for these (source, incident_id) pairs."""
    if not keys:
        return []
    ids = {incident_id for _, incident_id in keys}
    rows = session.scalars(
        select(RemediationAction)
        .where(RemediationAction.incident_id.in_(ids))
        .order_by(RemediationAction.id)
    )
    wanted = set(keys)
    return [remediation_action_to_dict(r) for r in rows if (r.source, r.incident_id) in wanted]


def last_action_end_by_target(session: Session) -> dict[str, str]:
    """For the cooldown: when the newest finished action on each target ended."""
    rows = session.execute(
        select(RemediationAction.target, func.max(RemediationAction.finished_at))
        .where(RemediationAction.finished_at.is_not(None))
        .group_by(RemediationAction.target)
    )
    return {target: _iso(ended) for target, ended in rows}


def active_target_actions(session: Session) -> dict[str, int]:
    """Targets that already have an active disruptive action: target -> action id."""
    rows = session.execute(
        select(RemediationAction.target, RemediationAction.id).where(
            RemediationAction.status.in_(("proposed", "approved", "running")),
            RemediationAction.read_only.is_(False),
        )
    )
    return {target: action_id for target, action_id in rows}


def transition(
    session: Session,
    action_id: int,
    expected: tuple[str, ...],
    new_status: str,
    *,
    not_expired_at: datetime | None = None,
    audit_message: str | None = None,
    audit_level: str = "info",
    **fields,
) -> dict | None:
    """Move an action to `new_status`, but ONLY if it is in `expected` now.

    Returns the updated row, or None when the row was not in an expected status
    (someone else got there first). `not_expired_at` adds "and it has not
    expired yet", so an approval can never land on an expired proposal.
    """
    query = (
        update(RemediationAction)
        .where(RemediationAction.id == action_id, RemediationAction.status.in_(expected))
        .values(status=new_status, **fields)
    )
    if not_expired_at is not None:
        query = query.where(RemediationAction.expires_at > not_expired_at)
    if session.execute(query).rowcount != 1:
        return None
    row = session.get(RemediationAction, action_id)
    session.refresh(row)
    audit(session, action_id, audit_level,
          audit_message or f"Action #{action_id} ({row.action} on {row.target}) is now {new_status}.",
          {"to": new_status, "from": list(expected),
           **{k: v for k, v in fields.items() if k in ("approver", "decision_note", "error")}})
    return remediation_action_to_dict(row)


def update_remediation_fields(session: Session, action_id: int, **fields) -> None:
    """Save extra details (metrics, results) without changing the status."""
    session.execute(
        update(RemediationAction).where(RemediationAction.id == action_id).values(**fields)
    )


def overdue_proposals(session: Session, now: datetime) -> list[int]:
    rows = session.scalars(
        select(RemediationAction.id).where(
            RemediationAction.status == "proposed", RemediationAction.expires_at <= now
        )
    )
    return list(rows)


def unfinished_actions(session: Session) -> list[int]:
    """Approved or running: work that must be carried on (e.g. after a restart)."""
    rows = session.scalars(
        select(RemediationAction.id)
        .where(RemediationAction.status.in_(("approved", "running")))
        .order_by(RemediationAction.id)
    )
    return list(rows)


def resolve_incident(session: Session, incident_id: int, value: float, note: str) -> bool:
    """Close an incident because a VERIFIED fix brought its metric back."""
    row = session.get(Incident, incident_id)
    if row is None or row.status != "open":
        return False
    row.value, row.status, row.resolved_at = value, "resolved", datetime.now(timezone.utc)
    session.add(Event(
        created_at=row.resolved_at, run_id=None, level="info", source="remediate",
        message=note, details={"incident_id": incident_id, "value": value},
    ))
    return True
