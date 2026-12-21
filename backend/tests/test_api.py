"""Backend endpoint tests.

SIMULATED DATA: these tests replace Prometheus with a stand-in that returns
made-up numbers, so they run without Docker. The stand-in exists only in this
file. The application itself has no simulated data.
"""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.monitoring import MonitoringAgent, PrometheusClient
from app.main import app, get_agent


def success(result):
    return httpx.Response(200, json={"status": "success", "data": {"result": result}})


def fake_prometheus(request: httpx.Request) -> httpx.Response:
    """Healthy Prometheus: exporter is up and every number is 42.5."""
    params = request.url.params
    if request.url.path.endswith("query_range"):
        start, step = int(params["start"]), int(params["step"])
        # Only the first two points have data. The rest must become null.
        return success([{"metric": {}, "values": [[start, "42.5"], [start + step, "NaN"]]}])
    if params["query"].startswith("node_uname_info"):
        labels = {"nodename": "test-host", "sysname": "Linux", "release": "6.0"}
        return success([{"metric": labels, "value": [0, "1"]}])
    value = "1" if params["query"].startswith("max(up") else "42.5"
    return success([{"metric": {}, "value": [0, value]}])


def make_agent(handler) -> MonitoringAgent:
    http = httpx.AsyncClient(
        base_url="http://prometheus.test", transport=httpx.MockTransport(handler)
    )
    return MonitoringAgent(PrometheusClient(http))


@pytest.fixture
def api():
    """Returns a function that builds a test client using the given stand-in."""

    def build(handler) -> TestClient:
        app.dependency_overrides[get_agent] = lambda: make_agent(handler)
        return TestClient(app)

    yield build
    app.dependency_overrides.clear()


def refuse_connection(request):
    raise httpx.ConnectError("connection refused")


def time_out(request):
    raise httpx.ReadTimeout("too slow")


def exporter_down(request):
    return success([{"metric": {}, "value": [0, "0"]}])


def empty(request):
    return success([])


# --- /api/health -----------------------------------------------------------


def test_health_ok(api):
    response = api(fake_prometheus).get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["prometheus"]["status"] == "up"
    assert body["node_exporter"]["status"] == "up"


def test_health_still_answers_when_prometheus_is_down(api):
    response = api(refuse_connection).get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["backend"]["status"] == "up"
    assert body["prometheus"]["status"] == "down"
    assert body["node_exporter"]["status"] == "unknown"


def test_health_reports_node_exporter_down(api):
    body = api(exporter_down).get("/api/health").json()
    assert body["status"] == "degraded"
    assert body["prometheus"]["status"] == "up"
    assert body["node_exporter"]["status"] == "down"


# --- /api/metrics/current --------------------------------------------------


def test_current_returns_values_from_prometheus(api):
    response = api(fake_prometheus).get("/api/metrics/current")
    assert response.status_code == 200
    body = response.json()
    assert body["cpu_percent"] == 42.5
    assert body["uptime_seconds"] == 42.5
    assert body["host"]["name"] == "test-host"
    assert body["missing"] == []


def test_missing_metric_is_null_and_not_zero(api):
    def no_cpu(request):
        if "node_cpu" in request.url.params["query"]:
            return success([])
        return fake_prometheus(request)

    body = api(no_cpu).get("/api/metrics/current").json()
    assert body["cpu_percent"] is None
    assert body["missing"] == ["cpu_percent"]


@pytest.mark.parametrize(
    "handler, status, code",
    [
        (refuse_connection, 503, "prometheus_unreachable"),
        (time_out, 504, "prometheus_timeout"),
        (lambda r: httpx.Response(200, text="<html>"), 502, "prometheus_bad_response"),
        (exporter_down, 503, "node_exporter_down"),
        (empty, 503, "node_exporter_down"),
    ],
)
def test_current_failures_are_clear(api, handler, status, code):
    response = api(handler).get("/api/metrics/current")
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code
    assert error["message"] and error["hint"]


# --- /api/metrics/history --------------------------------------------------


def test_history_defaults_to_one_hour(api):
    response = api(fake_prometheus).get("/api/metrics/history")
    assert response.status_code == 200
    body = response.json()
    assert body["range"] == "1h"
    points = body["points"]
    assert points[-1]["timestamp"] - points[0]["timestamp"] == 3600
    assert points[0]["cpu_percent"] == 42.5
    assert points[1]["cpu_percent"] is None  # NaN is not a reading
    assert points[2]["cpu_percent"] is None  # gap in the data stays a gap


def test_history_rejects_unknown_range(api):
    response = api(fake_prometheus).get("/api/metrics/history?range=banana")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    "handler, code", [(refuse_connection, "prometheus_unreachable"), (empty, "no_history")]
)
def test_history_failures_are_clear(api, handler, code):
    response = api(handler).get("/api/metrics/history?range=1h")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == code


# --- Orchestrator entry point ----------------------------------------------


def test_run_returns_a_state_update():
    update = asyncio.run(make_agent(fake_prometheus).run({}))
    assert update["monitoring"]["ok"] is True
    assert update["monitoring"]["metrics"]["cpu_percent"] == 42.5


def test_run_returns_the_error_instead_of_raising():
    update = asyncio.run(make_agent(refuse_connection).run({}))
    assert update["monitoring"]["ok"] is False
    assert update["monitoring"]["error"]["code"] == "prometheus_unreachable"
