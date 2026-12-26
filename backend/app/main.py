"""FastAPI application: a thin web layer over the agents, orchestrator and database."""

import hmac
from contextlib import asynccontextmanager
from datetime import timedelta
import datetime as dt
from typing import Annotated, Literal

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import a2a_server, config, environment_status, environments
from .cmdb.service import CmdbError, CmdbService
from .cmdb.service import build_from_config as build_cmdb
from .db import Database, DatabaseError
from .db import repository
from .deployment.service import (
    DeploymentBlocked,
    DeploymentError,
    DeploymentNotFound,
    DeploymentService,
)
from .deployment.service import build_from_config as build_deployment
from .agents.monitoring import MonitoringAgent, MonitoringError, PrometheusClient
from .agents.monitoring.agent import HistoryRange
from .agents.monitoring.models import (
    CurrentMetrics,
    HealthReport,
    MetricsHistory,
    ServiceStatus,
)
from .ml import track_record
from .ml.model_store import ModelStore
from .ml.trainer import NotEnoughData
from .orchestrator import OrchestratorService
from .orchestrator.service import RunInProgress, TrainingInProgress
from .remediation.checkpointer import make_checkpointer
from .remediation.service import RemediationError, RemediationService, build_from_config
from .reporting import export
from .reporting.service import ReportError, ReportingService
from .reporting.service import build_from_config as build_reporting
from .resources.service import ResourceService
from .resources.service import build_from_config as build_resources
from .logs.evidence import LogEvidenceService
from .logs.evidence import build_from_config as build_evidence
from .logs.loki import LEVELS as LOG_LEVELS
from .logs.loki import BadLogFilter, LokiError, selector as log_selector


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create the shared objects at startup and clean them up at shutdown."""
    async with httpx.AsyncClient(
        base_url=config.PROMETHEUS_URL,
        timeout=config.PROMETHEUS_TIMEOUT_SECONDS,
        # Ignore proxy settings (common on college networks): Prometheus is local.
        trust_env=False,
    ) as http:
        app.state.agent = MonitoringAgent(PrometheusClient(http))
        app.state.db = Database(config.DATABASE_URL)
        app.state.store = ModelStore(config.MODEL_PATH)
        # Phase 4: paused approvals are stored by LangGraph in PostgreSQL.
        app.state.remediation = build_from_config(
            app.state.db, app.state.agent.prometheus,
            checkpointer=make_checkpointer(config.DATABASE_URL),
        )
        # Phase 5: paused deployment approvals are stored the same way.
        app.state.deployment = build_deployment(
            app.state.db, app.state.agent.prometheus,
            checkpointer=make_checkpointer(config.DATABASE_URL),
        )
        # Phase 9: the CMDB (seeded from services.yml) and SLA tracking.
        app.state.cmdb = build_cmdb(app.state.db, app.state.agent.prometheus)
        # Phase 6: reports are made from the same database (Phase 9: plus the
        # SLA section, whose uptime comes from Prometheus through the CMDB).
        # Phase 10: the resource collector (advice only). Its own background
        # task, so the orchestrator never waits for it.
        app.state.resources = build_resources(app.state.db, app.state.cmdb)
        app.state.reporting = build_reporting(app.state.db, cmdb=app.state.cmdb,
                                              resource_rules=app.state.resources.rules)
        app.state.orchestrator = OrchestratorService(
            app.state.agent,
            app.state.db,
            config.POLL_INTERVAL_SECONDS,
            store=app.state.store,
            retrain_interval_hours=config.RETRAIN_INTERVAL_HOURS,
            retrain_enabled=config.RETRAIN_ENABLED,
            min_training_minutes=config.MIN_TRAINING_MINUTES,
            min_training_rows=config.MIN_TRAINING_ROWS,
            remediation=app.state.remediation,
            deployment=app.state.deployment,
            reporting=app.state.reporting,
            # Phase 11: alerts start runs only when the webhook has its secret.
            events_enabled=bool(config.EVENT_WEBHOOK_SECRET),
            event_coalesce_seconds=config.EVENT_COALESCE_SECONDS,
            event_min_gap_seconds=config.EVENT_MIN_GAP_SECONDS,
            message_retention_days=config.AGENT_MESSAGE_RETENTION_DAYS,
        )
        # The backend starts even if PostgreSQL is down. The orchestrator then
        # reports the failure on every run, and recovers once the database is up.
        app.state.orchestrator.start(enabled=config.SCHEDULER_ENABLED)
        app.state.resources.start()  # Phase 10: its own task, every minute
        # Phase 13: log lines for incidents, read from Loki in their OWN task,
        # so a slow or stopped Loki never delays a run or an approval.
        async with httpx.AsyncClient(trust_env=False) as loki_http:
            app.state.evidence = build_evidence(app.state.db, loki_http)
            app.state.evidence.start()
            yield
            await app.state.evidence.stop()
        await app.state.resources.stop()
        await app.state.orchestrator.stop()
        app.state.db.close()


app = FastAPI(title="SynAgents Orchestrator API", version="0.6.0", lifespan=lifespan)


def get_agent(request: Request) -> MonitoringAgent:
    return request.app.state.agent


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_orchestrator(request: Request) -> OrchestratorService:
    return request.app.state.orchestrator


def get_approver_token() -> str:
    """Read at request time (and overridable), so tests can set their own."""
    return config.APPROVER_TOKEN


def get_event_secret() -> str:
    """Phase 11: the webhook's own secret. Overridable, like the approver token."""
    return config.EVENT_WEBHOOK_SECRET


def get_a2a_token() -> str:
    """Phase 11: the A2A token. Overridable, like the approver token."""
    return config.A2A_TOKEN


Agent = Annotated[MonitoringAgent, Depends(get_agent)]
Db = Annotated[Database, Depends(get_db)]
Orchestrator = Annotated[OrchestratorService, Depends(get_orchestrator)]


def get_remediation(orchestrator: Orchestrator) -> RemediationService:
    return orchestrator.remediation


Remediation = Annotated[RemediationService, Depends(get_remediation)]


def get_deployment(orchestrator: Orchestrator) -> DeploymentService:
    return orchestrator.deployment


Deployments = Annotated[DeploymentService, Depends(get_deployment)]


def get_reporting(orchestrator: Orchestrator) -> ReportingService:
    return orchestrator.reporting


Reports = Annotated[ReportingService, Depends(get_reporting)]


def get_cmdb(request: Request) -> CmdbService:
    return request.app.state.cmdb


Cmdb = Annotated[CmdbService, Depends(get_cmdb)]


def get_resources(request: Request) -> ResourceService:
    return request.app.state.resources


def get_evidence(request: Request) -> LogEvidenceService:
    return request.app.state.evidence


Evidence = Annotated[LogEvidenceService, Depends(get_evidence)]


Resources = Annotated[ResourceService, Depends(get_resources)]

# HTTP status for each error code. Anything not listed is 503 (unavailable).
ERROR_STATUS = {"prometheus_bad_response": 502, "prometheus_timeout": 504}


@app.exception_handler(MonitoringError)
async def monitoring_error(_: Request, err: MonitoringError) -> JSONResponse:
    """Send every monitoring failure in the same, readable format."""
    return JSONResponse(
        status_code=ERROR_STATUS.get(err.code, 503), content={"error": err.to_dict()}
    )


@app.exception_handler(DatabaseError)
async def database_error(_: Request, err: DatabaseError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"error": err.to_dict()})


@app.exception_handler(RunInProgress)
async def run_in_progress(_: Request, err: RunInProgress) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"error": {"code": "run_in_progress", "message": str(err),
                           "hint": "Wait a few seconds and try again."}},
    )


@app.exception_handler(TrainingInProgress)
async def training_in_progress(_: Request, err: TrainingInProgress) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"error": {"code": "training_in_progress", "message": str(err),
                           "hint": "Wait for it to finish, then try again."}},
    )


@app.exception_handler(NotEnoughData)
async def not_enough_data(_: Request, err: NotEnoughData) -> JSONResponse:
    """Refusing to train is a normal answer, not a crash. It returns the facts."""
    return JSONResponse(status_code=422, content={"error": err.to_dict()})


@app.exception_handler(RemediationError)
async def remediation_error(_: Request, err: RemediationError) -> JSONResponse:
    return JSONResponse(status_code=err.status, content={"error": err.to_dict()})


@app.exception_handler(DeploymentError)
async def deployment_error(_: Request, err: DeploymentError) -> JSONResponse:
    return JSONResponse(status_code=err.status, content={"error": err.to_dict()})


@app.exception_handler(ReportError)
async def report_error(_: Request, err: ReportError) -> JSONResponse:
    return JSONResponse(status_code=err.status, content={"error": err.to_dict()})


@app.exception_handler(CmdbError)
async def cmdb_error(_: Request, err: CmdbError) -> JSONResponse:
    return JSONResponse(status_code=err.status, content={"error": err.to_dict()})


@app.exception_handler(LokiError)
async def loki_error(_: Request, err: LokiError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"error": err.to_dict()})


@app.exception_handler(BadLogFilter)
async def bad_log_filter(_: Request, err: BadLogFilter) -> JSONResponse:
    return JSONResponse(status_code=422, content={"error": {
        "code": "invalid_filter", "message": str(err),
        "hint": "See GET /api/environments for the environments and services."}})


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, err: RequestValidationError) -> JSONResponse:
    """Same format for bad input, such as ?range=banana."""
    first = err.errors()[0]
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "invalid_request",
                "message": f"Invalid '{first['loc'][-1]}': {first['msg']}",
                "hint": f"See http://localhost:{config.BACKEND_PORT}/docs for the accepted values.",
            }
        },
    )


class FullHealthReport(HealthReport):
    """Phase 1 health report plus the database."""

    database: ServiceStatus


@app.get("/api/health")
async def health(agent: Agent, db: Db) -> FullHealthReport:
    """Always 200 while the backend runs. The body says what is up or down."""
    report = await agent.health()
    try:
        await db.ping()
        database = ServiceStatus(status="up", message="Accepting queries.")
    except DatabaseError as err:
        database = ServiceStatus(status="down", message=err.message, hint=err.hint)
    status = "ok" if report.status == "ok" and database.status == "up" else "degraded"
    return FullHealthReport(**{**report.model_dump(), "status": status, "database": database})


@app.get("/api/metrics/current")
async def current_metrics(agent: Agent) -> CurrentMetrics:
    return await agent.current()


@app.get("/api/metrics/history")
async def metrics_history(agent: Agent, range: HistoryRange = "1h") -> MetricsHistory:
    return await agent.history(range)


# --- Stored data (PostgreSQL) -------------------------------------------------

STORED_RANGES = {"15m": timedelta(minutes=15), "1h": timedelta(hours=1),
                 "6h": timedelta(hours=6), "24h": timedelta(hours=24),
                 "7d": timedelta(days=7)}


@app.get("/api/metrics/stored")
async def stored_metrics(db: Db, range: Literal["15m", "1h", "6h", "24h", "7d"] = "1h") -> dict:
    """Snapshots the orchestrator saved. Gaps mean it was not running."""
    points = await db.run(lambda s: repository.list_snapshots(s, STORED_RANGES[range]))
    return {"range": range, "count": len(points), "points": points}


@app.get("/api/incidents")
async def incidents(
    db: Db,
    cmdb: Cmdb,
    status: Literal["open", "resolved"] | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    environment: Annotated[str | None, Query(max_length=32)] = None,
) -> dict:
    """Newest first. Leave out `status` to get both open and resolved.

    Phase 9: each incident also says which service it is on ("service", or
    null when no service matches) and that service's importance.
    Phase 13: and its environment ("environment", "environment_simulated").
    `environment` keeps only that one (looked for among the newest 500).
    """
    if environment is not None and environments.by_name(environment) is None:
        raise BadLogFilter(f"Unknown environment '{environment}'.")
    fetch = 500 if environment else limit
    rows = await db.run(lambda s: repository.list_incidents(s, status, fetch))
    linked = await cmdb.link_incidents(rows)
    if environment:
        linked = [i for i in linked if i["environment"] == environment][:limit]
    return {"incidents": linked}


@app.get("/api/incidents/{incident_id}/logs")
async def incident_logs(incident_id: int, evidence: Evidence) -> dict:
    """Phase 13: the log lines attached to this incident (from 5 minutes
    before it opened). Plain text, cut to a fixed length; never acted on."""
    found = await evidence.for_incident(incident_id)
    if found is None:
        return {"incident_id": incident_id, "evidence": None,
                "message": ("Not collected yet: the lines are read from Loki about "
                            "10 seconds after the incident opens."
                            if evidence.settings.enabled else
                            "Loki is not configured (LOKI_URL is empty).")}
    message = (found["error"] or ("No log lines found" if found["total"] == 0 else None))
    return {"incident_id": incident_id, "evidence": found, "message": message}


@app.get("/api/environments")
async def environments_overview(agent: Agent, db: Db, cmdb: Cmdb, evidence: Evidence) -> dict:
    """Phase 13: one card per environment: REAL or SIMULATED, its status,
    services, CPU, open incidents and uptime. A missing reading is null
    ("No data"), never 0."""
    out = await environment_status.overview(agent.prometheus, db, cmdb)
    out["loki"] = await evidence.loki.ready()
    out["log_evidence"] = evidence.last
    return out


@app.get("/api/logs")
async def logs(
    evidence: Evidence,
    environment: Annotated[str | None, Query(max_length=32)] = None,
    service: Annotated[str | None, Query(max_length=64)] = None,
    level: Literal["debug", "info", "warning", "error"] | None = None,
    minutes: Annotated[int, Query(ge=1, le=7 * 24 * 60)] = 15,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    end: dt.datetime | None = None,
) -> dict:
    """Phase 13: log lines from Loki, newest first. READ-ONLY.

    Filters must be on the known lists (environments.yml, and four levels);
    the LogQL is built from them, never from free text. Each line is plain
    text with control characters removed, cut to LOG_LINE_MAX_CHARS.
    """
    stream = log_selector(environment, service, level)
    until = (end or dt.datetime.now(dt.timezone.utc))
    if until.tzinfo is None:
        until = until.replace(tzinfo=dt.timezone.utc)
    since = until - timedelta(minutes=minutes)
    lines, truncated = await evidence.loki.lines(stream, since, until, limit)
    return {"query": stream, "start": since.isoformat(), "end": until.isoformat(),
            "lines": lines, "truncated": truncated,
            "message": None if lines else "No log lines found",
            "filters": {"environments": [e.name for e in environments.all_environments()],
                        "services": sorted({e.loki_service
                                            for e in environments.all_environments()}),
                        "levels": list(LOG_LEVELS)}}


@app.get("/api/agent-actions")
async def agent_actions(db: Db, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict:
    return {"actions": await db.run(lambda s: repository.list_agent_actions(s, limit))}


@app.get("/api/events")
async def events(db: Db, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict:
    return {"events": await db.run(lambda s: repository.list_events(s, limit))}


# --- Orchestrator ---------------------------------------------------------------


class RunRequest(BaseModel):
    """Optional body for a manual run."""

    # Ask the router for a specific agent. A critical incident or a predicted
    # failure still wins, so this cannot be used to ignore a real problem.
    # "predict" is not offered: since Phase 3 it runs on every cycle anyway.
    intent: Literal["deploy", "report"] | None = None


@app.post("/api/orchestrator/run")
async def run_orchestrator(orchestrator: Orchestrator, body: RunRequest | None = None) -> dict:
    """Trigger one run now and wait for it. A failed run is returned, not raised."""
    return await orchestrator.run_once("manual", body.intent if body else None)


@app.get("/api/orchestrator/status")
async def orchestrator_status(orchestrator: Orchestrator) -> dict:
    return await orchestrator.status()


@app.get("/api/orchestrator/graph")
async def orchestrator_graph(orchestrator: Orchestrator) -> dict:
    return orchestrator.describe_graph()


@app.get("/api/orchestrator/runs")
async def orchestrator_runs(db: Db, limit: Annotated[int, Query(ge=1, le=200)] = 30) -> dict:
    """Phase 11: the newest saved runs, and what started each one
    (schedule, manual, follow-up or event)."""
    return {"runs": await db.run(lambda s: repository.list_runs(s, limit))}


@app.get("/api/orchestrator/events")
async def orchestrator_events(orchestrator: Orchestrator) -> dict:
    """Phase 11: whether alerts start runs, and how many did."""
    return orchestrator.events.status(orchestrator.events_enabled)


# --- Agent messages (Phase 11) -----------------------------------------------------


@app.get("/api/agent-messages/conversations")
async def agent_conversations(db: Db, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> dict:
    """The newest conversations ("incident:12", "predicted:4", "run:..."), with counts."""
    return {"conversations": await db.run(lambda s: repository.list_conversations(s, limit))}


@app.get("/api/agent-messages")
async def agent_messages(db: Db, conversation: Annotated[str, Query(min_length=1, max_length=80)],
                         limit: Annotated[int, Query(ge=1, le=500)] = 200) -> dict:
    """One conversation, oldest first, plus any message it replies to."""
    rows = await db.run(lambda s: repository.conversation_messages(s, conversation, limit))
    return {"conversation_id": conversation, "messages": rows}


# --- Alertmanager webhook (Phase 11) ------------------------------------------------
#
# Only Alertmanager, inside the Docker network, calls this. The dashboard's nginx
# does not forward /api/events/ (frontend/nginx.conf), and a call that came
# through a proxy (it carries X-Forwarded-For) is refused here as well.
#
# An alert only makes the next orchestrator run happen sooner. Its values are
# never used: the run re-reads Prometheus and decides for itself.

MAX_WEBHOOK_BYTES = 1_000_000


class AlertIn(BaseModel):
    """One alert, as Alertmanager's webhook (payload version 4) sends it."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["firing", "resolved"]
    labels: dict[str, str] = Field(max_length=64)
    annotations: dict[str, str] = Field(default_factory=dict, max_length=64)
    startsAt: dt.datetime
    endsAt: dt.datetime | None = None
    fingerprint: str = Field(pattern=r"^[0-9a-f]{1,32}$")

    @field_validator("labels")
    @classmethod
    def needs_alertname(cls, labels: dict[str, str]) -> dict[str, str]:
        name = labels.get("alertname", "")
        if not name or len(name) > 128:
            raise ValueError("every alert needs an alertname label (at most 128 characters)")
        return labels


class AlertmanagerWebhook(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: Literal["4"]
    status: Literal["firing", "resolved"]
    receiver: str = Field(max_length=200)
    alerts: list[AlertIn] = Field(min_length=1, max_length=1000)


class _EventAuthError(RemediationError):
    def __init__(self, code: str, status: int, message: str, hint: str):
        super().__init__(message, hint)
        self.code, self.status = code, status


def require_event_secret(
    request: Request,
    expected: Annotated[str, Depends(get_event_secret)],
    approver_token: Annotated[str, Depends(get_approver_token)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """The webhook's own secret, as 'Authorization: Bearer <EVENT_WEBHOOK_SECRET>'."""
    if request.headers.get("x-forwarded-for") is not None:
        raise _EventAuthError("not_found", 404, "Not available through a proxy.",
                              "Only Alertmanager, inside the Docker network, calls this.")
    if not expected:
        raise _EventAuthError("events_disabled", 503,
                              "Events are switched off: EVENT_WEBHOOK_SECRET is not set in .env.",
                              "Set it to a long random string and restart. The 15-second "
                              "schedule keeps working without it.")
    if expected == approver_token:
        raise _EventAuthError("events_disabled", 503,
                              "Events are switched off: EVENT_WEBHOOK_SECRET must not be the "
                              "approver token.", "Give the webhook its own secret in .env.")
    if not authorization or not authorization.lower().startswith("bearer ") \
            or not authorization[7:].strip():
        raise _EventAuthError("missing_event_secret", 401, "The webhook needs its secret.",
                              "Send 'Authorization: Bearer <EVENT_WEBHOOK_SECRET>'.")
    if not hmac.compare_digest(authorization[7:].strip().encode(), expected.encode()):
        raise _EventAuthError("invalid_event_secret", 403, "The webhook secret is wrong.",
                              "Use the EVENT_WEBHOOK_SECRET value from .env.")


@app.post("/api/events/alertmanager", status_code=202,
          dependencies=[Depends(require_event_secret)])
async def alertmanager_webhook(request: Request, orchestrator: Orchestrator) -> dict:
    """Checked BEFORE the body is read, then answered at once (202). The run
    itself starts a moment later, in the background, joined with any other
    alerts that arrive meanwhile."""
    size = request.headers.get("content-length")
    if size is not None and (not size.isdigit() or int(size) > MAX_WEBHOOK_BYTES):
        raise _EventAuthError("payload_too_large", 413, "The webhook body is too large.",
                              f"At most {MAX_WEBHOOK_BYTES} bytes.")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise _EventAuthError("payload_too_large", 413, "The webhook body is too large.",
                              f"At most {MAX_WEBHOOK_BYTES} bytes.")
    try:
        payload = AlertmanagerWebhook.model_validate_json(body)
    except ValidationError as err:
        first = err.errors()[0]
        where = ".".join(str(x) for x in first["loc"]) or "body"
        return JSONResponse(status_code=422, content={"error": {
            "code": "invalid_webhook", "message": f"Invalid '{where}': {first['msg']}",
            "hint": "Expected an Alertmanager webhook (payload version 4)."}})
    # Only the name, status, start and fingerprint are kept. Values in the
    # alert (annotations, labels such as a reading) are NOT passed on.
    alerts = [{"name": a.labels["alertname"], "status": a.status,
               "starts_at": a.startsAt.isoformat(), "fingerprint": a.fingerprint}
              for a in payload.alerts]
    return orchestrator.events.receive(alerts)


# --- Predictive Failure Agent (Phase 3) ---------------------------------------


@app.get("/api/predictions/current")
async def current_predictions(orchestrator: Orchestrator) -> dict:
    """Risk scores from the newest run. `prediction` is null if there is none."""
    return await orchestrator.current_predictions()


@app.get("/api/predictions/history")
async def predictions_history(
    db: Db,
    range: Literal["15m", "1h", "6h", "24h", "7d"] = "1h",
    metric: Literal["cpu", "memory", "disk", "network", "load", "container_cpu"] | None = None,
) -> dict:
    """Stored risk scores, oldest first. Leave out `metric` to get them all."""
    rows = await db.run(lambda s: repository.list_predictions(s, STORED_RANGES[range], metric))
    return {"range": range, "metric": metric, "count": len(rows), "predictions": rows}


@app.get("/api/predicted-incidents")
async def predicted_incidents(
    db: Db,
    status: Literal["open", "resolved"] | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict:
    """Forecast failures. These are PREDICTIONS, not incidents that happened."""
    rows = await db.run(lambda s: repository.list_predicted_incidents(s, status, limit))
    return {"predicted_incidents": rows}


@app.get("/api/predictions/track-record")
async def prediction_track_record(db: Db) -> dict:
    """Did the stored warnings come true? Read-only; changes nothing.

    Measures the complete warning system, not the ML model alone. Ratios with
    nothing to divide by are null with "Not measured", never 0 or 100%.
    """
    window = timedelta(minutes=config.REPORT_PREDICTION_WINDOW_MINUTES)
    now = dt.datetime.now(dt.timezone.utc)
    return await db.run(lambda s: track_record.judge(track_record.load(s), now, window))


@app.get("/api/model/info")
async def model_info(orchestrator: Orchestrator) -> dict:
    """Version, training time, sample count and the measured scores.

    Returns `{"trained": false, ...}` when nothing has been trained yet, rather
    than inventing a version or an accuracy.
    """
    return orchestrator.model_info()


@app.post("/api/predict/train")
async def train_model(orchestrator: Orchestrator) -> dict:
    """Train on the stored history now and return the real evaluation.

    Answers 422 with `not_enough_training_data`, including how much data there
    is and how much is needed, when there is too little to learn from.
    """
    return await orchestrator.train("manual")


# --- Remediation Agent (Phase 4) ------------------------------------------------


@app.get("/api/remediation/actions")
async def remediation_actions(
    db: Db,
    status: Literal["proposed", "approved", "rejected", "expired", "running",
                    "succeeded", "failed", "dry_run", "not_needed"] | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict:
    """Every proposed action, newest first, with before/after metrics. The audit trail."""
    rows = await db.run(lambda s: repository.list_remediation_actions(s, status, limit))
    for row in rows:  # Phase 13: which environment the action's target is in
        row["environment"] = environments.environment_for(row["metric"], row["target"])
    return {"actions": rows}


@app.get("/api/remediation/pending")
async def remediation_pending(orchestrator: Orchestrator, approver_token: Annotated[
        str, Depends(get_approver_token)]) -> dict:
    """Proposals waiting for a human, plus incidents the agent left for a human.

    Phase 12: each proposal carries "learning", the advice saved when it was
    proposed ("What past results say"), or null. Information only.
    """
    service = orchestrator.remediation
    pending = await service.pending()
    try:
        advice = await orchestrator.learning.for_actions([p["id"] for p in pending])
    except DatabaseError:
        advice = {}
    for p in pending:
        p["learning"] = advice.get(p["id"])
        env = environments.by_name(environments.environment_for(p["metric"], p["target"]))
        p["environment"], p["environment_simulated"] = env.name, env.simulated
    return {
        "pending": pending,
        "left_for_human": await orchestrator.remediation_agent.still_left_for_human(),
        "settings": {
            "dry_run": service.settings.dry_run,
            "approval_minutes": service.settings.approval_minutes,
            "verify_wait_seconds": service.settings.verify_wait_seconds,
            "max_attempts": service.settings.max_attempts,
            "cooldown_seconds": service.settings.cooldown_seconds,
            # The dashboard shows why Approve cannot work, instead of failing later.
            "approvals_enabled": bool(approver_token),
        },
    }


class Decision(BaseModel):
    """Body of approve / reject. The name is saved in the audit trail."""

    approver: str = Field(min_length=1, max_length=64)
    note: str | None = Field(default=None, max_length=500)


class _AuthError(RemediationError):
    def __init__(self, code: str, status: int, message: str, hint: str):
        super().__init__(message, hint)
        self.code, self.status = code, status


def require_approver(
    expected: Annotated[str, Depends(get_approver_token)],
    x_approver_token: Annotated[str | None, Header()] = None,
) -> None:
    """Only someone who knows APPROVER_TOKEN (from .env) may approve or reject."""
    if not expected:
        raise _AuthError("approvals_disabled", 503,
                         "Approvals are switched off: APPROVER_TOKEN is not set in .env.",
                         "Set APPROVER_TOKEN to a long random string in .env and restart the "
                         "backend. Until then no disruptive action can run.")
    if not x_approver_token:
        raise _AuthError("missing_approver_token", 401,
                         "Approving or rejecting needs the approver token.",
                         "Send it in the X-Approver-Token header (the dashboard asks for it).")
    # compare_digest takes the same time for any wrong token, so the token
    # cannot be guessed one character at a time by timing the answers.
    if not hmac.compare_digest(x_approver_token.encode(), expected.encode()):
        raise _AuthError("invalid_approver_token", 403, "The approver token is wrong.",
                         "Use the APPROVER_TOKEN value from the project's .env file.")


@app.get("/api/learning")
async def learning_overview(orchestrator: Orchestrator) -> dict:
    """Phase 12: what past fixes did, per situation; the success rate over time;
    and the advice saved for recent proposals. ADVICE ONLY: there is no
    endpoint that lets learning approve, run or change anything."""
    return await orchestrator.learning.overview()


@app.post("/api/remediation/{action_id}/approve", dependencies=[Depends(require_approver)])
async def approve_action(action_id: int, body: Decision, remediation: Remediation,
                         background: BackgroundTasks) -> dict:
    """Approve once. A second click answers 409 and runs nothing.

    The action runs AFTER this reply is sent (it takes about 30 seconds with
    verification); watch its status in GET /api/remediation/actions.
    """
    row = await remediation.approve(action_id, body.approver, body.note)
    background.add_task(remediation.drive, action_id)
    return {"action": row, "message": f"Approved. #{action_id} will run now and then be verified."}


@app.post("/api/remediation/{action_id}/reject", dependencies=[Depends(require_approver)])
async def reject_action(action_id: int, body: Decision, remediation: Remediation,
                        background: BackgroundTasks) -> dict:
    row = await remediation.reject(action_id, body.approver, body.note)
    background.add_task(remediation.drive, action_id)  # lets the paused workflow end cleanly
    return {"action": row, "message": f"Rejected. #{action_id} will not run."}


# --- Deployment Agent (Phase 5) -------------------------------------------------
#
# Every endpoint that CHANGES something needs the approver token, like Phase 4.
# The flow: POST /api/deployments (pre-checks, request saved) -> a human
# approves -> the new version is started, verified, and rolled back if it fails.


@app.get("/api/deployments/versions")
async def deployment_versions(deployments: Deployments, approver_token: Annotated[
        str, Depends(get_approver_token)]) -> dict:
    """The allowlisted versions, which one is live, and the deployment in progress."""
    return {**await deployments.overview(), "approvals_enabled": bool(approver_token)}


@app.get("/api/deployments")
async def list_deployments(db: Db, limit: Annotated[int, Query(ge=1, le=500)] = 50) -> dict:
    """Every deployment and rollback, newest first. The deployment audit trail."""
    return {"deployments": await db.run(lambda s: repository.list_deployments(s, limit))}


@app.get("/api/deployments/{deployment_id}")
async def get_deployment_row(deployment_id: int, deployments: Deployments) -> dict:
    row = await deployments.load(deployment_id)
    if row is None:
        raise DeploymentNotFound(f"There is no deployment #{deployment_id}.",
                                 "See GET /api/deployments for the list.")
    return {"deployment": row}


class DeployRequest(BaseModel):
    """Body of POST /api/deployments. Only the version is chosen by the caller;
    the image and container come from the allowlist."""

    version: str = Field(min_length=1, max_length=32)
    requested_by: str = Field(min_length=1, max_length=64)
    reason: str = Field(default="", max_length=500)


class RollbackRequest(BaseModel):
    requested_by: str = Field(min_length=1, max_length=64)
    reason: str = Field(default="", max_length=500)


@app.post("/api/deployments", dependencies=[Depends(require_approver)])
async def request_deployment(body: DeployRequest, orchestrator: Orchestrator) -> dict:
    """Run the orchestrator with this request. 409 `deployment_blocked` lists every
    failed pre-check in plain English; otherwise the request awaits approval."""
    result = await orchestrator.request_deployment(body.version, body.requested_by, body.reason)
    row = result["deployment"]
    return {**result, "message": f"Deployment #{row['id']} ({row['from_version'] or 'nothing'} "
                                 f"-> {row['to_version']}) passed the pre-checks and awaits "
                                 "approval."}


@app.post("/api/deployments/rollback", dependencies=[Depends(require_approver)])
async def request_rollback(body: RollbackRequest, deployments: Deployments) -> dict:
    """The manual Rollback button. It creates a rollback REQUEST, which needs approval
    like any deployment, then is verified (and itself rolled back if it fails)."""
    result = await deployments.request_rollback(body.requested_by, body.reason)
    if not result["accepted"]:
        raise DeploymentBlocked("Rollback refused by the pre-checks.",
                                "Each failed check below says what to fix.",
                                checks=result["checks"])
    row = result["deployment"]
    return {**result, "message": f"Rollback #{row['id']} ({row['from_version']} -> "
                                 f"{row['to_version']}) awaits approval."}


@app.post("/api/deployments/{deployment_id}/approve", dependencies=[Depends(require_approver)])
async def approve_deployment(deployment_id: int, body: Decision, deployments: Deployments,
                             background: BackgroundTasks) -> dict:
    """Approve once. A second click answers 409 and deploys nothing.

    The deployment runs AFTER this reply (start-up, 5 health checks and
    Prometheus take about 30 seconds); watch it in GET /api/deployments/versions.
    """
    row = await deployments.approve(deployment_id, body.approver, body.note)
    background.add_task(deployments.drive, deployment_id)
    return {"deployment": row,
            "message": f"Approved. #{deployment_id} is being deployed and verified now."}


@app.post("/api/deployments/{deployment_id}/reject", dependencies=[Depends(require_approver)])
async def reject_deployment(deployment_id: int, body: Decision, deployments: Deployments,
                            background: BackgroundTasks) -> dict:
    row = await deployments.reject(deployment_id, body.approver, body.note)
    background.add_task(deployments.drive, deployment_id)  # lets the paused workflow end
    return {"deployment": row, "message": f"Rejected. #{deployment_id} will not be deployed."}


# --- Reporting Agent (Phase 6) ---------------------------------------------------


class ReportRequest(BaseModel):
    """What POST /api/reports accepts. Which fields are needed depends on `type`.

    daily:    `date` (YYYY-MM-DD, a local day in REPORT_TIMEZONE); default yesterday
    custom:   `start` and `end`; a time without a zone is read in REPORT_TIMEZONE
    incident: `incident_id`
    """

    type: Literal["incident", "daily", "custom"]
    date: dt.date | None = None
    start: dt.datetime | None = None
    end: dt.datetime | None = None
    incident_id: int | None = Field(default=None, ge=1)
    requested_by: str | None = Field(default=None, max_length=64)


@app.get("/api/reports")
async def list_reports(
    reports: Reports,
    type: Literal["incident", "daily", "custom"] | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> dict:
    """Reports, newest first, without their data; plus the schedule settings."""
    return await reports.overview(type, limit)


@app.post("/api/reports")
async def generate_report(body: ReportRequest, reports: Reports) -> JSONResponse:
    """Generate a report now and return it. 201 = new; 200 = it already existed.

    Reports only READ the system, so no approver token is needed.
    """
    result = await reports.request(body.type, day=body.date, start=body.start, end=body.end,
                                   incident_id=body.incident_id, trigger="manual",
                                   requested_by=body.requested_by)
    row = result["report"]
    if result["duplicate"]:
        message = f"Report #{row['id']} for this period already exists, so it was not made again."
    elif row["status"] == "failed":
        message = f"Report #{row['id']} failed: {row['error']}"
    else:
        message = f"Report #{row['id']} is ready."
    return JSONResponse(status_code=200 if result["duplicate"] else 201,
                        content={**result, "message": message})


@app.get("/api/reports/{report_id}")
async def get_report(report_id: int, reports: Reports) -> dict:
    return {"report": await reports.get(report_id)}


@app.get("/api/reports/{report_id}/download")
async def download_report(report_id: int, reports: Reports,
                          format: Literal["pdf", "csv"] = "pdf") -> Response:
    """The stored report as a file. Drawn from its saved data: no new queries."""
    row = await reports.ready(report_id)
    name = f"synagents-report-{report_id}-{row['type']}.{format}"
    if format == "pdf":
        body, media = export.to_pdf(row), "application/pdf"
    else:
        body, media = export.to_csv(row), "text/csv; charset=utf-8"
    return Response(body, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# --- CMDB and SLA (Phase 9) ---------------------------------------------------------
#
# Reading needs nothing. Editing a service needs the approver token, exactly
# like approving a fix, and every edit is written to the events table.


@app.get("/api/services")
async def list_services(cmdb: Cmdb) -> dict:
    """Every service in the CMDB, in the order they were added."""
    return {"services": await cmdb.list_services(), "seed_error": cmdb.seed_error}


@app.get("/api/services/{name}")
async def get_service(name: str, cmdb: Cmdb) -> dict:
    """One service, the services that depend on it, and its edit history."""
    return {"service": await cmdb.get(name)}


class ServiceEdit(BaseModel):
    """Body of PATCH /api/services/{name}: who edits, and only the fields to change."""

    editor: str = Field(min_length=1, max_length=64)
    note: str | None = Field(default=None, max_length=500)
    maps_to: str | None = Field(default=None, max_length=500)
    type: str | None = Field(default=None, max_length=32)
    owner: str | None = Field(default=None, max_length=64)
    importance: Literal["low", "medium", "high"] | None = None
    depends_on: list[str] | None = None
    uptime_target_percent: float | None = None
    fix_target_critical_minutes: int | None = None
    fix_target_warning_minutes: int | None = None
    notes: str | None = Field(default=None, max_length=2000)


@app.patch("/api/services/{name}", dependencies=[Depends(require_approver)])
async def edit_service(name: str, body: ServiceEdit, cmdb: Cmdb) -> dict:
    """Change a service. 422 says which value is wrong; nothing is half-saved."""
    changes = body.model_dump(exclude_unset=True, exclude={"editor", "note"})
    changes = {k: v for k, v in changes.items() if v is not None}
    result = await cmdb.edit(name, changes, body.editor, body.note)
    changed = ", ".join(result["changed"]) or "nothing (the values were the same)"
    return {**result, "message": f"Service {name} saved. Changed: {changed}."}


@app.get("/api/sla")
async def sla_overview(cmdb: Cmdb) -> dict:
    """Uptime (24 h and 7 days, from Prometheus), fix times and status per service."""
    return await cmdb.overview()


# --- Resource advice (Phase 10) ------------------------------------------------------
#
# ADVICE ONLY. There is no endpoint that changes a limit, on purpose.


@app.get("/api/resources")
async def resource_advice(resources: Resources) -> dict:
    """CPU and memory per CMDB service (24 h and 7 days), and the suggested limits."""
    return await resources.overview()


# --- A2A, read-only (Phase 11) ----------------------------------------------------------
#
# The Monitoring and Reporting agents as A2A servers (spec v1.0, a2a-sdk 1.4.1).
# See app/a2a_server.py: one read-only skill each, and every call needs A2A_TOKEN.


def _current(dependency, default):
    """What a dependency gives right now: the test override if there is one."""
    override = app.dependency_overrides.get(dependency)
    return override() if override else default()


_a2a = a2a_server.build(
    config.A2A_PUBLIC_URL,
    get_monitoring=lambda: _current(get_agent, lambda: app.state.agent),
    get_db=lambda: _current(get_db, lambda: app.state.db),
    get_token=lambda: _current(get_a2a_token, get_a2a_token),
    get_approver_token=lambda: _current(get_approver_token, get_approver_token),
)
app.mount("/a2a/monitoring", _a2a["monitoring"])
app.mount("/a2a/reporting", _a2a["reporting"])
