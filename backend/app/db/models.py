"""The database tables, written as Python classes (SQLAlchemy ORM).

Tables are created automatically the first time the backend reaches the
database (see Database.ensure_schema), so there is no manual SQL step.

A column that can be NULL means "no reading". It is never filled with 0.
"""

from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, Index, Integer, String, Text, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class MetricsSnapshot(Base):
    """One real reading of the host, saved by every successful orchestrator run."""

    __tablename__ = "metrics_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    cpu: Mapped[float | None] = mapped_column(Float)  # percent
    memory: Mapped[float | None] = mapped_column(Float)  # percent
    disk: Mapped[float | None] = mapped_column(Float)  # percent, largest disk
    network: Mapped[float | None] = mapped_column(Float)  # received + sent, bytes/second
    load: Mapped[float | None] = mapped_column(Float)  # 1-minute load average


class Incident(Base):
    """A metric that crossed a limit. Stays 'open' until the metric recovers."""

    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(primary_key=True)
    severity: Mapped[str] = mapped_column(String(16))  # warning | critical
    metric: Mapped[str] = mapped_column(String(32))  # cpu | memory | disk | container_cpu
    # Phase 4: which container a container_cpu incident is about. NULL for the
    # host-wide metrics. (Database.ensure_schema adds this column to a Phase 3
    # database, because create_all() never changes an existing table.)
    target: Mapped[str | None] = mapped_column(String(64))
    value: Mapped[float] = mapped_column(Float)  # latest value (percent)
    threshold: Mapped[float] = mapped_column(Float)  # the limit that was crossed
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | resolved
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Looking up "open incident for this metric" happens on every run.
    __table_args__ = (Index("ix_incidents_status_metric", "status", "metric"),)


class AgentAction(Base):
    """Every time the orchestrator calls an agent."""

    __tablename__ = "agent_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_name: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    # completed | failed | not_implemented  (the last one only on rows saved by
    # the stub agents of Phases 2-5; no stubs are left since Phase 6)
    status: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class Prediction(Base):
    """One risk score for one metric, written on every orchestrator run (Phase 3).

    This is the raw output of the Predictive Failure Agent, kept so that the
    forecast can be compared with what actually happened afterwards.

    The table grows by (number of metrics) rows per run. At the default
    15-second interval that is about 29,000 rows a day, plus 5,800 per
    running demo container; see the README for how
    to delete old rows.
    """

    __tablename__ = "predictions"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    metric: Mapped[str] = mapped_column(String(32))  # cpu | memory | disk | network | load | container_cpu
    # Which container a container_cpu score is about. NULL for the host metrics.
    target: Mapped[str | None] = mapped_column(String(64))
    risk: Mapped[float] = mapped_column(Float)  # 0-100
    # Seconds until the trend line crosses the critical limit. NULL means the
    # metric is not heading for its limit, or the trend was too noisy to use.
    predicted_time_to_failure: Mapped[float | None] = mapped_column(Float)
    # NULL means no model was trained yet: the score came from limits and
    # trends only, without anomaly detection.
    model_version: Mapped[str | None] = mapped_column(String(16))
    # Which of the three signals produced the score, and the sentence shown.
    driver: Mapped[str | None] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text, default="")

    __table_args__ = (Index("ix_predictions_metric_created", "metric", "created_at"),)


class PredictedIncident(Base):
    """A failure the agent expects but that has NOT happened (Phase 3).

    Deliberately a separate table from `incidents`. A real incident is a limit
    that was actually crossed; a predicted incident is a forecast that may
    never come true. Mixing them in one table would make it easy to show a
    guess as a fact.
    """

    __tablename__ = "predicted_incidents"

    id: Mapped[int] = mapped_column(primary_key=True)
    metric: Mapped[str] = mapped_column(String(32))
    target: Mapped[str | None] = mapped_column(String(64))  # the container, or NULL
    severity: Mapped[str] = mapped_column(String(16))  # warning | critical
    risk: Mapped[float] = mapped_column(Float)  # latest score, 0-100
    reason: Mapped[str] = mapped_column(Text, default="")
    predicted_time_to_failure: Mapped[float | None] = mapped_column(Float)  # seconds
    model_version: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | resolved
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_predicted_status_metric", "status", "metric"),)


class Event(Base):
    """The orchestrator's own log: what happened in each run, and why."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    level: Mapped[str] = mapped_column(String(16))  # info | warning | error
    source: Mapped[str] = mapped_column(String(32))  # node name, e.g. "analyze"
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSON, default=dict)


# Statuses in which an action still "owns" its incident. At most ONE action per
# incident may be in one of these at a time; a partial unique index (below)
# makes the database itself refuse a duplicate, even if two runs raced.
ACTIVE_STATUSES = ("proposed", "approved", "running")
# Phase 13: "not_needed" = approved, but the metric had already recovered just
# before it would have run, so nothing was run. A finished status, like expired.


class RemediationAction(Base):
    """One proposed fix, from proposal to verified outcome (Phase 4).

    Status flow (the only allowed moves, enforced in repository.py):

        proposed -> approved -> running -> succeeded | failed | dry_run
                 -> rejected                  (a human said no; never runs)
                 -> expired                   (nobody answered in time; never runs)

    `dry_run` is the end state when REMEDIATION_DRY_RUN=true: the action was
    approved and shown, but nothing was changed, so it is NOT called a success.

    Every column below is kept for good: rows are never deleted, so this table
    is the audit trail. Each status change also writes an Event row.
    """

    __tablename__ = "remediation_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    # What the action is for. source = "incident" (incidents table) or
    # "predicted" (predicted_incidents table); incident_id is that row's id.
    source: Mapped[str] = mapped_column(String(16))
    incident_id: Mapped[int] = mapped_column(Integer, index=True)
    metric: Mapped[str] = mapped_column(String(32))
    playbook_id: Mapped[str] = mapped_column(String(64))

    action: Mapped[str] = mapped_column(String(32))  # one of actions.ALLOWLIST
    target: Mapped[str] = mapped_column(String(128))  # container name or folder
    read_only: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(Text)
    risk: Mapped[str] = mapped_column(String(16))  # none | low | medium | high
    expected_effect: Mapped[str] = mapped_column(Text, default="")
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    # Verification passes only if the metric is below this afterwards. NULL =
    # the action has no metric to check (read-only, or stop_container).
    recover_below: Mapped[float | None] = mapped_column(Float)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)

    status: Mapped[str] = mapped_column(String(16), default="proposed", index=True)
    approver: Mapped[str | None] = mapped_column(String(64))  # who decided
    decision_note: Mapped[str | None] = mapped_column(Text)

    proposed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set the moment the Docker call (or file deletion) returned. If the backend
    # dies while status is "running", this tells recovery whether it happened.
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # {"metric", "value", "at"} read from Prometheus before and after.
    metrics_before: Mapped[dict | None] = mapped_column(JSON)
    metrics_after: Mapped[dict | None] = mapped_column(JSON)
    # What the action reported (diagnostics, files deleted, dry-run text).
    result: Mapped[dict | None] = mapped_column(JSON)
    # What verification checked and found, in words and numbers.
    verification: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index(
            "uq_remediation_one_active_per_incident",
            "source", "incident_id",
            unique=True,
            postgresql_where=text("status IN ('proposed', 'approved', 'running')"),
            sqlite_where=text("status IN ('proposed', 'approved', 'running')"),
        ),
    )


# Statuses in which a deployment is still "in progress". At most ONE
# deployment per app may be in one of these at a time (partial unique index
# below), so two clicks, two browser tabs or two backends can never deploy at
# the same time: the database itself refuses the second one.
DEPLOYMENT_ACTIVE_STATUSES = ("requested", "approved", "deploying", "verifying", "rolling_back")


class Deployment(Base):
    """One request to deploy (or roll back) the demo app (Phase 5).

    Status flow (the only allowed moves, enforced in repository.py):

        requested -> approved -> deploying -> verifying -> succeeded
                  -> rejected                    |  any check fails or times out
                  -> expired                     v
                                            rolling_back -> rolled_back  (previous version verified)
                                                         -> failed       (rollback did not work:
                                                                          a critical incident is opened)

    `rolling_back` is a short in-between step. It is stored so that, if the
    backend stops in the middle of a rollback, it knows to finish it.

    kind = "deploy" (a human picked a version) or "rollback" (the manual
    Rollback button: a deployment of the PREVIOUS version, with the same
    approval, checks and automatic rollback).

    Rows are never deleted: this table is the deployment audit trail. Each
    status change also writes an Event row (source "deploy").
    """

    __tablename__ = "deployments"

    id: Mapped[int] = mapped_column(primary_key=True)
    app: Mapped[str] = mapped_column(String(32), default="demo-app")
    kind: Mapped[str] = mapped_column(String(16), default="deploy")  # deploy | rollback
    # NULL = nothing was running before (the very first deployment).
    from_version: Mapped[str | None] = mapped_column(String(32))
    to_version: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="requested", index=True)

    requested_by: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text, default="")  # why it was requested
    approver: Mapped[str | None] = mapped_column(String(64))  # who approved / rejected
    decision_note: Mapped[str | None] = mapped_column(Text)

    # The pre-deployment checks, each {"check", "passed", "detail"}.
    prechecks: Mapped[list | None] = mapped_column(JSON)
    # Every /health check of the new version, and of the old one after a
    # rollback, as it happened: {"phase", "at", "passed", "detail", ...}.
    health_results: Mapped[list | None] = mapped_column(JSON)
    # What Prometheus said about the new container (scraped? CPU?).
    metrics: Mapped[dict | None] = mapped_column(JSON)
    rollback_reason: Mapped[str | None] = mapped_column(Text)  # why it was rolled back
    error: Mapped[str | None] = mapped_column(Text)
    # The critical incident opened when a rollback failed.
    incident_id: Mapped[int | None] = mapped_column(Integer)

    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deploy_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verify_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rollback_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index(
            "uq_deployment_one_active_per_app",
            "app",
            unique=True,
            postgresql_where=text(
                "status IN ('requested', 'approved', 'deploying', 'verifying', 'rolling_back')"),
            sqlite_where=text(
                "status IN ('requested', 'approved', 'deploying', 'verifying', 'rolling_back')"),
        ),
    )


class Service(Base):
    """One service in the CMDB (Phase 9): what it is, who owns it, what it promises.

    Filled once from backend/services.yml: a name that is already here is never
    read from the file again, so an edit made later is kept. Rows are only
    added and edited, never deleted; every edit also writes an Event row
    (source "cmdb") saying who changed what, from what, to what.
    """

    __tablename__ = "services"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    maps_to: Mapped[str] = mapped_column(Text, default="")  # compose service(s) or the host
    service_type: Mapped[str] = mapped_column("type", String(32))
    owner: Mapped[str] = mapped_column(String(64), default="not set")
    importance: Mapped[str] = mapped_column(String(8))  # low | medium | high
    depends_on: Mapped[list] = mapped_column(JSON, default=list)  # names of other services
    uptime_target_percent: Mapped[float] = mapped_column(Float)
    fix_target_critical_minutes: Mapped[int] = mapped_column(Integer)
    fix_target_warning_minutes: Mapped[int] = mapped_column(Integer)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # NULL = never edited since it was read from services.yml.
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str | None] = mapped_column(String(64))


class ResourceSample(Base):
    """One reading of one container's CPU and memory, about once a minute (Phase 10).

    Only containers of services in the CMDB are read. A container that is not
    running has NO row for that minute: a stopped container is never saved as
    0% CPU. Rows older than RESOURCE_RETENTION_DAYS (7) are deleted, from this
    table only.

    The limits are what Docker has set for the container. NULL = no limit set
    (Docker would report the whole machine's memory, which is not a limit).
    """

    __tablename__ = "resource_samples"

    id: Mapped[int] = mapped_column(primary_key=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    service: Mapped[str] = mapped_column(String(64))  # CMDB name, e.g. demo-app
    container: Mapped[str] = mapped_column(String(128))  # e.g. synagents-demo-v1
    # CPU in cores (1.0 = one whole core), over the ~1 second Docker measured.
    # NULL = Docker gave no earlier reading to compare with, so no CPU figure.
    cpu_cores: Mapped[float | None] = mapped_column(Float)
    # Memory in use WITHOUT the file cache (like "docker stats" shows), bytes.
    memory_bytes: Mapped[float | None] = mapped_column(Float)
    cpu_limit_cores: Mapped[float | None] = mapped_column(Float)
    memory_limit_bytes: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (Index("ix_resource_samples_service_taken", "service", "taken_at"),)


class Report(Base):
    """One generated report (Phase 6). Its numbers are frozen in `data`.

    Status flow:  generating -> ready | failed

    `data` holds every figure the report shows, as read from the database at
    `created_at`. The PDF and CSV downloads are drawn from `data`, never from
    new queries, so a download always matches the preview it came from.

    `dedup_key` stops duplicates: it is unique, and it is set only for a period
    that has ENDED ("daily:<start>/<end>", "incident:<id>"). A period still in
    progress has no key, because its numbers are still changing.
    """

    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    # "type" in the database: incident | daily | custom
    report_type: Mapped[str] = mapped_column("type", String(16), index=True)
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    incident_id: Mapped[int | None] = mapped_column(Integer, index=True)
    # incident_resolved | schedule | manual
    trigger: Mapped[str] = mapped_column(String(24))
    requested_by: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="generating", index=True)
    title: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(Text, default="")  # a few plain-English sentences
    data: Mapped[dict | None] = mapped_column(JSON)
    dedup_key: Mapped[str | None] = mapped_column(String(160), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow,
                                                 index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class AgentMessage(Base):
    """Phase 11: one hand-over between two agents (or an agent and the orchestrator).

    The agents pass their work along as these messages: Monitoring tells
    Predictive "readings ready", Predictive tells Remediation "failure
    predicted", the orchestrator gives the chosen agent a "work order",
    Remediation tells Reporting "fix finished", and so on. The receiving node
    really reads its input from the message (app/messages.py).

    A message only ever INFORMS an agent's planning. Nothing reads a message to
    approve, run or skip an action: approvals still need the approver token.

    To keep the table small, a calm scheduled run stores one "run summary"
    message instead of every hand-over, and rows older than 7 days are
    deleted (this table only).
    """

    __tablename__ = "agent_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(String(36), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow,
                                                 index=True)
    run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    # "incident:12", "predicted:4", "run:<run id>" ... what the message is about.
    conversation_id: Mapped[str] = mapped_column(String(80), index=True)
    sender: Mapped[str] = mapped_column(String(24))  # monitoring | predictive | ... | orchestrator
    receiver: Mapped[str] = mapped_column(String(24))
    # readings_ready | failure_predicted | work_order | decision | fix_finished ...
    type: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(String(500))  # a short sentence for people
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # what the receiver reads
    reply_to: Mapped[str | None] = mapped_column(String(36), index=True)

    __table_args__ = (Index("ix_agent_messages_receiver_type", "receiver", "type"),)


class LearningDecision(Base):
    """Phase 12: what the learning knew and advised when an action was proposed.

    One row per proposal. It freezes the options (with their counts and scores
    AT THAT MOMENT), the playbook's choice, the learned choice and the reason,
    so it can be shown later exactly what the system knew. Advice only: this
    row never approves, runs or blocks anything. Rows are never deleted.
    """

    __tablename__ = "learning_decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow,
                                                 index=True)
    action_id: Mapped[int] = mapped_column(Integer, index=True)  # remediation_actions.id
    situation: Mapped[str] = mapped_column(String(160))  # "incident / container_cpu / ..."
    options: Mapped[list] = mapped_column(JSON, default=list)
    playbook_choice: Mapped[str | None] = mapped_column(String(64))  # rule id
    learned_choice: Mapped[str | None] = mapped_column(String(64))  # rule id actually used
    changed: Mapped[bool] = mapped_column(Boolean, default=False)
    used_learning: Mapped[bool] = mapped_column(Boolean, default=False)
    watch_first: Mapped[dict | None] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(Text, default="")
    min_results: Mapped[int] = mapped_column(Integer, default=5)


class IncidentLogEvidence(Base):
    """Phase 13: the log lines from Loki attached to one incident as evidence.

    The lines from LOG_EVIDENCE_MINUTES (5) before the incident opened, of the
    environment and service it is on. Log text is UNTRUSTED: each line is
    stripped of control characters and cut to LOG_LINE_MAX_CHARS, it is only
    ever shown as plain text, and nothing reads it to decide anything. One row
    per incident; rows are never deleted (Loki itself keeps lines for 7 days).
    """

    __tablename__ = "incident_log_evidence"

    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    environment: Mapped[str] = mapped_column(String(32))
    service: Mapped[str | None] = mapped_column(String(64))  # None = every service there
    query: Mapped[str] = mapped_column(String(300))  # the LogQL that was asked
    lines: Mapped[list] = mapped_column(JSON, default=list)  # [{at, level, service, line}]
    counts: Mapped[dict] = mapped_column(JSON, default=dict)  # {level: n}
    total: Mapped[int] = mapped_column(Integer, default=0)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)  # more than the limit
    error: Mapped[str | None] = mapped_column(Text)  # Loki could not be read: why
