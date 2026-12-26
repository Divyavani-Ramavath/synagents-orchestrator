"""Every SQL query in one place. Each function takes an open Session.

(The one exception is Phase 6's report figures, in reporting/queries.py, kept
next to the report so that each number can be traced to its query.)

Rows are returned as plain dicts, so the orchestrator and the API never touch
ORM objects (which would need an open session to read).
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from ..ml.risk import risk_key
from .models import (
    ACTIVE_STATUSES,
    DEPLOYMENT_ACTIVE_STATUSES,
    AgentAction,
    AgentMessage,
    Deployment,
    Event,
    Incident,
    IncidentLogEvidence,
    LearningDecision,
    MetricsSnapshot,
    PredictedIncident,
    Prediction,
    RemediationAction,
    Report,
    ResourceSample,
    Service,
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
    """Every incident, as the labels for evaluating the model.

    A failed deployment (metric "deployment", Phase 5) is left out: it is a
    bad release, not something the machine's metrics could have predicted.
    """
    rows = session.scalars(
        select(Incident).where(Incident.metric != "deployment").order_by(Incident.opened_at))
    return [incident_to_dict(r) for r in rows]


# --- Phase 3: predictions ----------------------------------------------------


def _prediction_to_dict(row: Prediction) -> dict:
    return {
        "id": row.id,
        "created_at": _iso(row.created_at),
        "run_id": row.run_id,
        "metric": row.metric,
        "target": row.target,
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
        "target": row.target,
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
    """Risk from the last `runs` scored runs, newest first, per risk_key().

    Used to confirm that a predicted failure has been high (or low) for
    several runs before it is opened (or closed). A key that is missing was
    not scored in any of those runs.
    """
    if runs <= 0:
        return {}
    # Each run writes one row per metric and per running container; 16 leaves
    # plenty of room for both.
    rows = session.scalars(
        select(Prediction).order_by(Prediction.id.desc()).limit(runs * 16)
    )
    seen_runs: list[str | None] = []
    out: dict[str, list[float]] = {}
    for row in rows:
        if row.run_id not in seen_runs:
            if len(seen_runs) == runs:
                break  # this row, and all older ones, belong to earlier runs
            seen_runs.append(row.run_id)
        out.setdefault(risk_key(row.metric, row.target), []).append(row.risk)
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


# --- Phase 5: deployments --------------------------------------------------------
#
# Same compare-and-set idea as the remediation actions above: every status
# change is an UPDATE ... WHERE status IN (expected), so only one caller can
# make each move, and every move writes one audit line to the events table.


def deployment_to_dict(row: Deployment) -> dict:
    return {
        "id": row.id,
        "app": row.app,
        "kind": row.kind,
        "from_version": row.from_version,
        "to_version": row.to_version,
        "status": row.status,
        "requested_by": row.requested_by,
        "reason": row.reason,
        "approver": row.approver,
        "decision_note": row.decision_note,
        "prechecks": row.prechecks,
        "health_results": row.health_results or [],
        "metrics": row.metrics,
        "rollback_reason": row.rollback_reason,
        "error": row.error,
        "incident_id": row.incident_id,
        "requested_at": _iso(row.requested_at),
        "expires_at": _iso(row.expires_at),
        "decided_at": _iso(row.decided_at),
        "deploy_started_at": _iso(row.deploy_started_at),
        "verify_started_at": _iso(row.verify_started_at),
        "rollback_started_at": _iso(row.rollback_started_at),
        "finished_at": _iso(row.finished_at),
    }


def deploy_audit(session: Session, deployment_id: int | None, level: str, message: str,
                 details: dict) -> None:
    """One line in the events table (source "deploy") for every change."""
    session.add(Event(
        created_at=datetime.now(timezone.utc), run_id=None, level=level, source="deploy",
        message=message, details={"deployment_id": deployment_id, **details},
    ))


def create_deployment(session: Session, fields: dict) -> dict:
    """Insert a request. The partial unique index refuses a second active one
    for the same app (raised as DatabaseError code "conflict")."""
    row = Deployment(status="requested", **fields)
    session.add(row)
    session.flush()  # assigns row.id, and runs the unique check now
    what = "Rollback" if row.kind == "rollback" else "Deployment"
    deploy_audit(session, row.id, "warning",
                 f"{what} #{row.id} requested by {row.requested_by}: "
                 f"{row.from_version or 'nothing'} -> {row.to_version}. Awaiting approval.",
                 {"to": "requested", "reason": row.reason})
    return deployment_to_dict(row)


def get_deployment(session: Session, deployment_id: int) -> dict | None:
    row = session.get(Deployment, deployment_id)
    return None if row is None else deployment_to_dict(row)


def list_deployments(session: Session, limit: int) -> list[dict]:
    rows = session.scalars(select(Deployment).order_by(Deployment.id.desc()).limit(limit))
    return [deployment_to_dict(r) for r in rows]


def active_deployment(session: Session, app: str) -> dict | None:
    """The one deployment of `app` that is still in progress, if any."""
    row = session.scalars(
        select(Deployment)
        .where(Deployment.app == app, Deployment.status.in_(DEPLOYMENT_ACTIVE_STATUSES))
        .order_by(Deployment.id.desc()).limit(1)
    ).first()
    return None if row is None else deployment_to_dict(row)


def last_finished_deployment(session: Session, app: str) -> dict | None:
    """The newest deployment that ended (any outcome): what happened last."""
    row = session.scalars(
        select(Deployment)
        .where(Deployment.app == app, Deployment.status.in_(("succeeded", "rolled_back", "failed")))
        .order_by(Deployment.id.desc()).limit(1)
    ).first()
    return None if row is None else deployment_to_dict(row)


def last_success_to(session: Session, app: str, version: str) -> dict | None:
    """The newest SUCCESSFUL deployment that made `version` live.

    Its from_version is what was live before, i.e. what a rollback goes back to.
    """
    row = session.scalars(
        select(Deployment)
        .where(Deployment.app == app, Deployment.status == "succeeded",
               Deployment.to_version == version)
        .order_by(Deployment.id.desc()).limit(1)
    ).first()
    return None if row is None else deployment_to_dict(row)


def deployment_transition(
    session: Session,
    deployment_id: int,
    expected: tuple[str, ...],
    new_status: str,
    *,
    not_expired_at: datetime | None = None,
    audit_message: str | None = None,
    audit_level: str = "info",
    **fields,
) -> dict | None:
    """Move a deployment to `new_status`, but ONLY if it is in `expected` now.

    Returns the updated row, or None if someone else got there first.
    """
    query = (
        update(Deployment)
        .where(Deployment.id == deployment_id, Deployment.status.in_(expected))
        .values(status=new_status, **fields)
    )
    if not_expired_at is not None:
        query = query.where(Deployment.expires_at > not_expired_at)
    if session.execute(query).rowcount != 1:
        return None
    row = session.get(Deployment, deployment_id)
    session.refresh(row)
    deploy_audit(session, deployment_id, audit_level,
                 audit_message or f"Deployment #{deployment_id} is now {new_status}.",
                 {"to": new_status, "from": list(expected),
                  **{k: v for k, v in fields.items()
                     if k in ("approver", "decision_note", "error", "rollback_reason")}})
    return deployment_to_dict(row)


def update_deployment_fields(session: Session, deployment_id: int, **fields) -> None:
    """Save details (metrics, errors) without changing the status."""
    session.execute(update(Deployment).where(Deployment.id == deployment_id).values(**fields))


def append_health_result(session: Session, deployment_id: int, result: dict) -> None:
    """Add one health check to the row as soon as it happens, so the dashboard
    timeline shows each check live rather than all at the end."""
    row = session.get(Deployment, deployment_id)
    if row is not None:
        # A new list (not .append) so SQLAlchemy notices the JSON changed.
        row.health_results = [*(row.health_results or []), result]


def overdue_deployments(session: Session, now: datetime) -> list[int]:
    rows = session.scalars(
        select(Deployment.id).where(Deployment.status == "requested", Deployment.expires_at <= now)
    )
    return list(rows)


def unfinished_deployments(session: Session) -> list[int]:
    """Approved or mid-way: work that must be carried on (e.g. after a restart)."""
    rows = session.scalars(
        select(Deployment.id)
        .where(Deployment.status.in_(("approved", "deploying", "verifying", "rolling_back")))
        .order_by(Deployment.id)
    )
    return list(rows)


def active_remediation_on(session: Session, targets: frozenset[str] | set[str]) -> list[dict]:
    """Remediation actions that are proposed, approved or running on these containers."""
    rows = session.scalars(
        select(RemediationAction).where(
            RemediationAction.status.in_(("proposed", "approved", "running")),
            RemediationAction.target.in_(list(targets)),
        )
    )
    return [remediation_action_to_dict(r) for r in rows]


def open_deployment_incident(session: Session, target: str, passed_percent: float,
                             note: str) -> int:
    """A CRITICAL incident for a rollback that failed: the app may be down.

    value = percent of the rollback's health checks that passed; threshold =
    100, since every one must pass. It is never closed by the metric rules;
    a later deployment that passes its checks closes it.
    """
    now = datetime.now(timezone.utc)
    row = Incident(severity="critical", metric="deployment", target=target,
                   value=passed_percent, threshold=100.0, status="open", opened_at=now)
    session.add(row)
    session.flush()
    session.add(Event(created_at=now, run_id=None, level="error", source="deploy",
                      message=f"Critical incident #{row.id} opened: {note}",
                      details={"incident_id": row.id, "target": target}))
    return row.id


def resolve_open_incidents(session: Session, note: str, *, target: str | None = None,
                           metric: str | None = None) -> list[int]:
    """Close open incidents for a container (and/or of one metric), with a reason."""
    query = select(Incident).where(Incident.status == "open")
    if target is not None:
        query = query.where(Incident.target == target)
    if metric is not None:
        query = query.where(Incident.metric == metric)
    now, closed = datetime.now(timezone.utc), []
    for row in session.scalars(query):
        row.status, row.resolved_at = "resolved", now
        closed.append(row.id)
        session.add(Event(created_at=now, run_id=None, level="info", source="deploy",
                          message=f"Incident #{row.id} ({row.metric} on {row.target}) resolved: "
                                  f"{note}", details={"incident_id": row.id}))
    return closed


# --- Phase 6: reports -------------------------------------------------------
# The reporting service passes `now` in, so every time on a report row comes
# from ONE clock (the service's), which the tests can set.


def report_to_dict(row: Report, with_data: bool = True) -> dict:
    out = {
        "id": row.id, "type": row.report_type, "title": row.title, "status": row.status,
        "period_start": _iso(row.period_start), "period_end": _iso(row.period_end),
        "timezone": row.timezone, "incident_id": row.incident_id, "trigger": row.trigger,
        "requested_by": row.requested_by, "summary": row.summary, "dedup_key": row.dedup_key,
        "created_at": _iso(row.created_at), "finished_at": _iso(row.finished_at),
        "error": row.error,
    }
    if with_data:
        out["data"] = row.data
    return out


def create_report(session: Session, fields: dict, now: datetime) -> dict:
    """Insert a report in status 'generating'. A duplicate dedup_key is refused
    by the unique index, which Database.run turns into DatabaseError('conflict')."""
    row = Report(status="generating", created_at=now, **fields)
    session.add(row)
    session.flush()
    return report_to_dict(row)


def get_report(session: Session, report_id: int, with_data: bool = True) -> dict | None:
    row = session.get(Report, report_id)
    return None if row is None else report_to_dict(row, with_data)


def get_report_by_key(session: Session, key: str) -> dict | None:
    row = session.scalars(select(Report).where(Report.dedup_key == key)).first()
    return None if row is None else report_to_dict(row)


def list_reports(session: Session, report_type: str | None, limit: int) -> list[dict]:
    query = select(Report).order_by(Report.id.desc()).limit(limit)
    if report_type:
        query = query.where(Report.report_type == report_type)
    return [report_to_dict(r, with_data=False) for r in session.scalars(query)]


def restart_report(session: Session, report_id: int, trigger: str,
                   requested_by: str | None, now: datetime) -> bool:
    """Claim a FAILED report for another attempt. Compare-and-set: only one wins."""
    result = session.execute(
        update(Report).where(Report.id == report_id, Report.status == "failed")
        .values(status="generating", error=None, finished_at=None, trigger=trigger,
                requested_by=requested_by, created_at=now))
    return result.rowcount == 1


def finish_report(session: Session, report_id: int, status: str, now: datetime, *,
                  title: str = "", summary: str = "", data: dict | None = None,
                  error: str | None = None) -> dict:
    row = session.get(Report, report_id)
    row.status, row.finished_at, row.error = status, now, error
    if title:
        row.title = title
    if status == "ready":
        row.summary, row.data = summary, data
    return report_to_dict(row)


def active_fixes_for_incident(session: Session, incident_id: int) -> list[dict]:
    """Phase 14: this incident's remediation actions that have not finished yet
    (proposed, approved or running), oldest first."""
    rows = session.scalars(select(RemediationAction).where(
        RemediationAction.source == "incident", RemediationAction.incident_id == incident_id,
        RemediationAction.status.in_(ACTIVE_STATUSES)).order_by(RemediationAction.id))
    return [{"id": r.id, "status": r.status} for r in rows]


def resolved_incidents_without_report(session: Session, since: datetime, until: datetime,
                                      retry_before: datetime, limit: int = 20,
                                      wait_since: datetime | None = None) -> list[int]:
    """Incidents resolved between `since` and `until` that still need a report.

    An incident is skipped if it has a report that is ready or generating, or
    one that FAILED after `retry_before` (it is retried later, not every tick).

    It is also skipped, for now, while a remediation action for it is still
    proposed, approved or running. An incident usually resolves a few seconds
    after its fix runs, while the fix is still being VERIFIED (about 30 s), and
    a report made then would say "running" for ever, with no result. (Found in
    Phase 7.) It is reported on the first tick after the action has finished.

    Phase 14: with `wait_since`, the wait applies only to incidents resolved at
    or after it; an incident resolved earlier is reported anyway, and its
    report says the fix's result is not known yet.
    """
    reported = select(Report.incident_id).where(
        Report.report_type == "incident", Report.incident_id.is_not(None),
        or_(Report.status != "failed", Report.finished_at >= retry_before))
    still_acting = select(RemediationAction.incident_id).where(
        RemediationAction.source == "incident", RemediationAction.incident_id.is_not(None),
        RemediationAction.status.in_(ACTIVE_STATUSES))
    return list(session.scalars(
        select(Incident.id).where(Incident.status == "resolved", Incident.resolved_at >= since,
                                  Incident.resolved_at <= until, Incident.id.not_in(reported),
                                  or_(Incident.id.not_in(still_acting),
                                      Incident.resolved_at < wait_since)
                                  if wait_since is not None
                                  else Incident.id.not_in(still_acting))
        .order_by(Incident.id).limit(limit)))


def fail_stale_reports(session: Session, older_than: datetime, now: datetime) -> int:
    """A report still 'generating' long after it started was cut off by a restart."""
    result = session.execute(
        update(Report).where(Report.status == "generating", Report.created_at < older_than)
        .values(status="failed", finished_at=now,
                error="The backend stopped while this report was being generated. "
                      "It is generated again on the next attempt."))
    return result.rowcount


def count_generating(session: Session) -> int:
    return session.scalar(select(func.count(Report.id)).where(Report.status == "generating")) or 0


# --- Phase 9: the CMDB (services) ----------------------------------------------

# The fields a person may edit. `name` is the key and never changes.
SERVICE_FIELDS = ("maps_to", "type", "owner", "importance", "depends_on",
                  "uptime_target_percent", "fix_target_critical_minutes",
                  "fix_target_warning_minutes", "notes")


def service_to_dict(row: Service) -> dict:
    return {
        "name": row.name, "maps_to": row.maps_to, "type": row.service_type,
        "owner": row.owner, "importance": row.importance,
        "depends_on": list(row.depends_on or []),
        "uptime_target_percent": row.uptime_target_percent,
        "fix_target_critical_minutes": row.fix_target_critical_minutes,
        "fix_target_warning_minutes": row.fix_target_warning_minutes,
        "notes": row.notes, "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at), "updated_by": row.updated_by,
    }


def _set_service_field(row: Service, field: str, value) -> None:
    setattr(row, "service_type" if field == "type" else field, value)


def list_services(session: Session) -> list[dict]:
    return [service_to_dict(r) for r in session.scalars(select(Service).order_by(Service.id))]


def get_service(session: Session, name: str) -> dict | None:
    row = session.scalars(select(Service).where(Service.name == name)).first()
    return None if row is None else service_to_dict(row)


def add_missing_services(session: Session, entries: list[dict]) -> list[str]:
    """Add the services from services.yml that are not in the table yet.

    A service that is already there is NOT touched, whatever the file says:
    that is what keeps a person's edits after a restart. Returns the names added.
    """
    existing = set(session.scalars(select(Service.name)))
    added = []
    for entry in entries:
        if entry["name"] in existing:
            continue
        row = Service(name=entry["name"], created_at=datetime.now(timezone.utc))
        for field in SERVICE_FIELDS:
            _set_service_field(row, field, entry[field])
        session.add(row)
        added.append(entry["name"])
    if added:
        session.add(Event(level="info", source="cmdb",
                          message=f"CMDB: added {len(added)} service(s) from services.yml: "
                                  f"{', '.join(added)}.", details={"added": added}))
    return added


def edit_service(session: Session, name: str, changes: dict, editor: str,
                 note: str | None, now: datetime) -> dict | None:
    """Apply `changes` to one service and record them in the events table.

    Returns {"service": row, "changed": {field: {"from", "to"}}}, or None if
    there is no such service. Fields whose new value equals the old one are not
    counted as changed; an edit that changes nothing writes no event.
    """
    row = session.scalars(select(Service).where(Service.name == name)).first()
    if row is None:
        return None
    before = service_to_dict(row)
    changed = {field: {"from": before[field], "to": value}
               for field, value in changes.items() if before[field] != value}
    if changed:
        for field, diff in changed.items():
            _set_service_field(row, field, diff["to"])
        row.updated_at, row.updated_by = now, editor
        words = "; ".join(f"{f}: {d['from']!r} -> {d['to']!r}" for f, d in changed.items())
        session.add(Event(created_at=now, level="info", source="cmdb",
                          message=f"Service {name} edited by {editor}: {words}."
                                  + (f" Note: {note}" if note else ""),
                          details={"service": name, "editor": editor, "note": note,
                                   "changed": changed}))
        session.flush()
    return {"service": service_to_dict(row), "changed": changed}


def incidents_for_sla(session: Session, since: datetime) -> list[dict]:
    """Incidents opened since `since`, plus every one still open (however old).

    An old incident that is still open is still eating into its fix-time
    target, so it must not drop out of the SLA view.
    """
    rows = session.scalars(select(Incident).where(
        or_(Incident.opened_at >= since, Incident.status == "open")).order_by(Incident.id))
    return [incident_to_dict(r) for r in rows]


def service_events(session: Session, name: str, limit: int = 20) -> list[dict]:
    """The edit history of one service, newest first (source "cmdb" events)."""
    rows = session.scalars(select(Event).where(Event.source == "cmdb")
                           .order_by(Event.id.desc()).limit(500))
    out = []
    for r in rows:
        if (r.details or {}).get("service") == name:
            out.append({"id": r.id, "created_at": _iso(r.created_at), "message": r.message,
                        "details": r.details})
            if len(out) == limit:
                break
    return out


# --- Phase 10: resource samples ---------------------------------------------------


def add_resource_samples(session: Session, rows: list[dict]) -> int:
    """Save one collection. A stopped container is simply not in `rows`."""
    for row in rows:
        session.add(ResourceSample(**row))
    return len(rows)


def delete_old_resource_samples(session: Session, cutoff: datetime) -> int:
    """Delete samples older than `cutoff`, from resource_samples ONLY."""
    result = session.execute(delete(ResourceSample).where(ResourceSample.taken_at < cutoff))
    return result.rowcount or 0


def resource_samples(session: Session, since: datetime, until: datetime | None = None,
                     ) -> list[dict]:
    """Samples since `since`, oldest first, with the time as unix seconds ("t")."""
    query = select(ResourceSample).where(ResourceSample.taken_at > since)
    if until is not None:
        query = query.where(ResourceSample.taken_at <= until)
    out = []
    for r in session.scalars(query.order_by(ResourceSample.taken_at, ResourceSample.id)):
        taken = r.taken_at if r.taken_at.tzinfo else r.taken_at.replace(tzinfo=timezone.utc)
        out.append({"t": taken.timestamp(), "service": r.service, "container": r.container,
                    "cpu": r.cpu_cores, "memory": r.memory_bytes,
                    "cpu_limit": r.cpu_limit_cores, "memory_limit": r.memory_limit_bytes})
    return out


def resource_sample_stats(session: Session) -> dict:
    """How many samples are stored, and from when to when (for the page)."""
    count, first, last = session.execute(select(
        func.count(ResourceSample.id), func.min(ResourceSample.taken_at),
        func.max(ResourceSample.taken_at))).one()
    return {"stored": count or 0, "oldest": _iso(first), "newest": _iso(last)}


def container_fault_windows(session: Session, metrics: tuple[str, ...], since: datetime,
                            now: datetime) -> list[dict]:
    """Incidents on a container (e.g. container_cpu from the SIMULATED FAULT) that
    overlap [since, now]: {incident_id, container, start, end} in unix seconds.
    An incident still open ends "now"."""
    rows = session.scalars(select(Incident).where(
        Incident.metric.in_(metrics), Incident.target.is_not(None),
        or_(Incident.resolved_at.is_(None), Incident.resolved_at >= since),
        Incident.opened_at <= now))
    out = []
    for r in rows:
        start = datetime.fromisoformat(_iso(r.opened_at))
        end = datetime.fromisoformat(_iso(r.resolved_at)) if r.resolved_at else now
        out.append({"incident_id": r.id, "container": r.target,
                    "start": start.timestamp(), "end": end.timestamp()})
    return out


# --- Phase 11: agent messages and what started each run --------------------------


def message_to_dict(row: AgentMessage) -> dict:
    return {
        "id": row.id, "message_id": row.message_id, "created_at": _iso(row.created_at),
        "run_id": row.run_id, "conversation_id": row.conversation_id, "sender": row.sender,
        "receiver": row.receiver, "type": row.type, "text": row.text, "data": row.data,
        "reply_to": row.reply_to,
    }


def add_agent_messages(session: Session, messages: list[dict]) -> int:
    """Save messages made in memory (app/messages.py), in the given order."""
    for m in messages:
        session.add(AgentMessage(
            message_id=m["message_id"],
            created_at=datetime.fromisoformat(m["created_at"]),
            run_id=m.get("run_id"), conversation_id=m["conversation_id"],
            sender=m["sender"], receiver=m["receiver"], type=m["type"],
            text=m["text"][:500], data=m.get("data") or {}, reply_to=m.get("reply_to"),
        ))
    return len(messages)


def conversation_messages(session: Session, conversation_id: str, limit: int) -> list[dict]:
    """One conversation, oldest first, plus any message from elsewhere that one of
    them replies to (so the reader sees what was answered)."""
    rows = list(session.scalars(
        select(AgentMessage).where(AgentMessage.conversation_id == conversation_id)
        .order_by(AgentMessage.created_at, AgentMessage.id).limit(limit)))
    have = {r.message_id for r in rows}
    wanted = {r.reply_to for r in rows if r.reply_to and r.reply_to not in have}
    if wanted:
        rows += list(session.scalars(
            select(AgentMessage).where(AgentMessage.message_id.in_(wanted))))
        rows.sort(key=lambda r: (_iso(r.created_at), r.id))
    return [message_to_dict(r) for r in rows]


def list_conversations(session: Session, limit: int) -> list[dict]:
    """The newest conversations, with how many messages each has."""
    rows = session.execute(
        select(AgentMessage.conversation_id, func.count(AgentMessage.id),
               func.min(AgentMessage.created_at), func.max(AgentMessage.created_at))
        .group_by(AgentMessage.conversation_id)
        .order_by(func.max(AgentMessage.created_at).desc()).limit(limit))
    return [{"conversation_id": c, "messages": n, "first_at": _iso(first), "last_at": _iso(last)}
            for c, n, first, last in rows]


def unanswered_messages(session: Session, receiver: str, kind: str, limit: int = 50) -> list[dict]:
    """Messages to `receiver` of type `kind` that nothing has replied to yet, oldest first."""
    answered = select(AgentMessage.reply_to).where(AgentMessage.reply_to.is_not(None))
    rows = session.scalars(
        select(AgentMessage)
        .where(AgentMessage.receiver == receiver, AgentMessage.type == kind,
               AgentMessage.message_id.not_in(answered))
        .order_by(AgentMessage.created_at, AgentMessage.id).limit(limit))
    return [message_to_dict(r) for r in rows]


def delete_old_agent_messages(session: Session, cutoff: datetime) -> int:
    """Delete agent_messages rows older than `cutoff`. This table ONLY."""
    result = session.execute(delete(AgentMessage).where(AgentMessage.created_at < cutoff))
    return result.rowcount or 0


def incident_status(session: Session, source: str, incident_id: int) -> str | None:
    """'open', 'resolved', or None if there is no such incident / predicted incident."""
    row = session.get(Incident if source == "incident" else PredictedIncident, incident_id)
    return None if row is None else row.status


def list_runs(session: Session, limit: int, run_event: str = "run_finished") -> list[dict]:
    """The newest saved runs, with what started each one (Phase 11)."""
    rows = session.scalars(
        select(Event).where(Event.source == "log", Event.message == run_event)
        .order_by(Event.id.desc()).limit(limit))
    out = []
    for r in rows:
        d = r.details or {}
        out.append({
            "run_id": r.run_id, "finished_at": _iso(r.created_at),
            "started_at": d.get("started_at"), "trigger": d.get("trigger"),
            "trigger_details": d.get("trigger_details"), "intent": d.get("intent"),
            "route": d.get("route"), "path": d.get("path", []),
            "monitoring_ok": d.get("monitoring_ok"),
        })
    return out


# --- Phase 12: what the learning reads (read-only, from the existing tables) -----


def learning_rows(session: Session) -> dict[str, list[dict]]:
    """The raw facts the learning computes from. Nothing is copied or stored:
    every call reads remediation_actions, incidents and predicted_incidents as
    they are now."""
    actions = [{
        "id": a.id, "source": a.source, "incident_id": a.incident_id, "metric": a.metric,
        "playbook_id": a.playbook_id, "action": a.action, "target": a.target,
        "read_only": a.read_only, "dry_run": a.dry_run, "risk": a.risk, "status": a.status,
        "verified": (a.verification or {}).get("passed") if a.verification else None,
        # Phase 13: the reading just before the action, to spot a problem that
        # had already recovered before the fix.
        "before": (a.metrics_before or {}).get("value") if a.metrics_before else None,
        "recover_below": a.recover_below,
        "proposed_at": _iso(a.proposed_at), "decided_at": _iso(a.decided_at),
        "started_at": _iso(a.started_at), "finished_at": _iso(a.finished_at),
    } for a in session.scalars(select(RemediationAction).order_by(RemediationAction.id))]
    incidents = [{
        "id": i.id, "metric": i.metric, "target": i.target, "severity": i.severity,
        "status": i.status, "opened_at": _iso(i.opened_at), "resolved_at": _iso(i.resolved_at),
    } for i in session.scalars(select(Incident).order_by(Incident.id))]
    predicted = [{
        "id": p.id, "metric": p.metric, "target": p.target, "severity": p.severity,
        "status": p.status, "opened_at": _iso(p.opened_at), "resolved_at": _iso(p.resolved_at),
    } for p in session.scalars(select(PredictedIncident).order_by(PredictedIncident.id))]
    return {"actions": actions, "incidents": incidents, "predicted": predicted}


def learning_decision_to_dict(row: LearningDecision) -> dict:
    return {"id": row.id, "created_at": _iso(row.created_at), "action_id": row.action_id,
            "situation": row.situation, "options": row.options,
            "playbook_choice": row.playbook_choice, "learned_choice": row.learned_choice,
            "changed": row.changed, "used_learning": row.used_learning,
            "watch_first": row.watch_first, "reason": row.reason,
            "min_results": row.min_results}


def add_learning_decision(session: Session, fields: dict) -> dict:
    row = LearningDecision(**fields)
    session.add(row)
    session.flush()
    return learning_decision_to_dict(row)


def learning_decisions_for(session: Session, action_ids: list[int]) -> dict[int, dict]:
    """The (newest) advice saved for each of these actions."""
    if not action_ids:
        return {}
    rows = session.scalars(select(LearningDecision)
                           .where(LearningDecision.action_id.in_(action_ids))
                           .order_by(LearningDecision.id))
    return {r.action_id: learning_decision_to_dict(r) for r in rows}


def recent_learning_decisions(session: Session, limit: int) -> list[dict]:
    rows = session.scalars(select(LearningDecision).order_by(LearningDecision.id.desc())
                           .limit(limit))
    return [learning_decision_to_dict(r) for r in rows]


def learning_decision_counts(session: Session) -> dict[str, int]:
    total = session.scalar(select(func.count(LearningDecision.id))) or 0
    changed = session.scalar(select(func.count(LearningDecision.id))
                             .where(LearningDecision.changed.is_(True))) or 0
    ranked = session.scalar(select(func.count(LearningDecision.id))
                            .where(LearningDecision.used_learning.is_(True))) or 0
    return {"total": total, "changed": changed, "ranked": ranked}


# --- Phase 13: log lines attached to incidents ----------------------------------


def log_evidence_to_dict(row: IncidentLogEvidence) -> dict:
    return {"incident_id": row.incident_id, "fetched_at": _iso(row.fetched_at),
            "window_start": _iso(row.window_start), "window_end": _iso(row.window_end),
            "environment": row.environment, "service": row.service, "query": row.query,
            "lines": row.lines or [], "counts": row.counts or {}, "total": row.total,
            "truncated": row.truncated, "error": row.error}


def add_log_evidence(session: Session, fields: dict) -> dict | None:
    """Save one incident's evidence. None if that incident already has some
    (two collectors at once): the first one is kept, never overwritten."""
    if session.scalar(select(IncidentLogEvidence.id)
                      .where(IncidentLogEvidence.incident_id == fields["incident_id"])):
        return None
    row = IncidentLogEvidence(**fields)
    session.add(row)
    session.flush()
    return log_evidence_to_dict(row)


def log_evidence_for(session: Session, incident_id: int) -> dict | None:
    row = session.scalar(select(IncidentLogEvidence)
                         .where(IncidentLogEvidence.incident_id == incident_id))
    return log_evidence_to_dict(row) if row else None


def incidents_without_log_evidence(session: Session, since: datetime) -> list[dict]:
    """Incidents opened since `since` that have no evidence row yet, oldest first."""
    have = select(IncidentLogEvidence.incident_id)
    rows = session.scalars(select(Incident).where(Incident.opened_at >= since,
                                                  Incident.id.not_in(have))
                           .order_by(Incident.id))
    return [{"id": i.id, "metric": i.metric, "target": i.target, "severity": i.severity,
             "opened_at": i.opened_at if i.opened_at.tzinfo else
             i.opened_at.replace(tzinfo=timezone.utc)} for i in rows]
