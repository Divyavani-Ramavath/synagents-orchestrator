"""FastAPI application: a thin web layer over the agents, orchestrator and database."""

from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Annotated, Literal

import httpx
from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import config
from .db import Database, DatabaseError
from .db import repository
from .agents.monitoring import MonitoringAgent, MonitoringError, PrometheusClient
from .agents.monitoring.agent import HistoryRange
from .agents.monitoring.models import (
    CurrentMetrics,
    HealthReport,
    MetricsHistory,
    ServiceStatus,
)
from .ml.model_store import ModelStore
from .ml.trainer import NotEnoughData
from .orchestrator import OrchestratorService
from .orchestrator.service import RunInProgress, TrainingInProgress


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
        app.state.orchestrator = OrchestratorService(
            app.state.agent,
            app.state.db,
            config.POLL_INTERVAL_SECONDS,
            store=app.state.store,
            retrain_interval_hours=config.RETRAIN_INTERVAL_HOURS,
            retrain_enabled=config.RETRAIN_ENABLED,
            min_training_minutes=config.MIN_TRAINING_MINUTES,
            min_training_rows=config.MIN_TRAINING_ROWS,
        )
        # The backend starts even if PostgreSQL is down. The orchestrator then
        # reports the failure on every run, and recovers once the database is up.
        app.state.orchestrator.start(enabled=config.SCHEDULER_ENABLED)
        yield
        await app.state.orchestrator.stop()
        app.state.db.close()


app = FastAPI(title="SynAgents Orchestrator API", version="0.3.0", lifespan=lifespan)


def get_agent(request: Request) -> MonitoringAgent:
    return request.app.state.agent


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_orchestrator(request: Request) -> OrchestratorService:
    return request.app.state.orchestrator


Agent = Annotated[MonitoringAgent, Depends(get_agent)]
Db = Annotated[Database, Depends(get_db)]
Orchestrator = Annotated[OrchestratorService, Depends(get_orchestrator)]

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
    status: Literal["open", "resolved"] | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict:
    """Newest first. Leave out `status` to get both open and resolved."""
    return {"incidents": await db.run(lambda s: repository.list_incidents(s, status, limit))}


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


# --- Predictive Failure Agent (Phase 3) ---------------------------------------


@app.get("/api/predictions/current")
async def current_predictions(orchestrator: Orchestrator) -> dict:
    """Risk scores from the newest run. `prediction` is null if there is none."""
    return await orchestrator.current_predictions()


@app.get("/api/predictions/history")
async def predictions_history(
    db: Db,
    range: Literal["15m", "1h", "6h", "24h", "7d"] = "1h",
    metric: Literal["cpu", "memory", "disk", "network", "load"] | None = None,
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
