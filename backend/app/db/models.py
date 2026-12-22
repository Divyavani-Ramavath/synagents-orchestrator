"""The database tables, written as Python classes (SQLAlchemy ORM).

Tables are created automatically the first time the backend reaches the
database (see Database.ensure_schema), so there is no manual SQL step.

A column that can be NULL means "no reading". It is never filled with 0.
"""

from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Float, Index, String, Text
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
    metric: Mapped[str] = mapped_column(String(32))  # cpu | memory | disk
    value: Mapped[float] = mapped_column(Float)  # latest value (percent)
    threshold: Mapped[float] = mapped_column(Float)  # the limit that was crossed
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | resolved
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Looking up "open incident for this metric" happens on every run.
    __table_args__ = (Index("ix_incidents_status_metric", "status", "metric"),)


class AgentAction(Base):
    """Every time the orchestrator calls an agent, including the stubs."""

    __tablename__ = "agent_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_name: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    # completed | failed | not_implemented  (stubs are always not_implemented)
    status: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class Prediction(Base):
    """One risk score for one metric, written on every orchestrator run (Phase 3).

    This is the raw output of the Predictive Failure Agent, kept so that the
    forecast can be compared with what actually happened afterwards.

    The table grows by (number of metrics) rows per run. At the default
    15-second interval that is about 29,000 rows a day; see the README for how
    to delete old rows.
    """

    __tablename__ = "predictions"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    metric: Mapped[str] = mapped_column(String(32))  # cpu | memory | disk | network | load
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
