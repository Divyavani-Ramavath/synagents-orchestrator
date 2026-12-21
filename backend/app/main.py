"""FastAPI application: a thin web layer over the Monitoring Agent."""

from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import config
from .agents.monitoring import MonitoringAgent, MonitoringError, PrometheusClient
from .agents.monitoring.agent import HistoryRange
from .agents.monitoring.models import CurrentMetrics, HealthReport, MetricsHistory


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create one shared HTTP client at startup and close it at shutdown."""
    async with httpx.AsyncClient(
        base_url=config.PROMETHEUS_URL,
        timeout=config.PROMETHEUS_TIMEOUT_SECONDS,
        # Ignore proxy settings (common on college networks): Prometheus is local.
        trust_env=False,
    ) as http:
        app.state.agent = MonitoringAgent(PrometheusClient(http))
        yield


app = FastAPI(title="SynAgents Orchestrator API", version="0.1.0", lifespan=lifespan)


def get_agent(request: Request) -> MonitoringAgent:
    return request.app.state.agent


Agent = Annotated[MonitoringAgent, Depends(get_agent)]

# HTTP status for each error code. Anything not listed is 503 (unavailable).
ERROR_STATUS = {"prometheus_bad_response": 502, "prometheus_timeout": 504}


@app.exception_handler(MonitoringError)
async def monitoring_error(_: Request, err: MonitoringError) -> JSONResponse:
    """Send every monitoring failure in the same, readable format."""
    return JSONResponse(
        status_code=ERROR_STATUS.get(err.code, 503), content={"error": err.to_dict()}
    )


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
                "hint": "See http://localhost:8000/docs for the accepted values.",
            }
        },
    )


@app.get("/api/health")
async def health(agent: Agent) -> HealthReport:
    """Always 200 while the backend runs. The body says what is up or down."""
    return await agent.health()


@app.get("/api/metrics/current")
async def current_metrics(agent: Agent) -> CurrentMetrics:
    return await agent.current()


@app.get("/api/metrics/history")
async def metrics_history(agent: Agent, range: HistoryRange = "1h") -> MetricsHistory:
    return await agent.history(range)
