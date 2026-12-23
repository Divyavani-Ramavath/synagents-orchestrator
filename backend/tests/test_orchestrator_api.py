"""Endpoints added in Phase 2. SIMULATED DATA: see fakes.py."""

from fastapi.testclient import TestClient

from app.main import app, get_db, get_orchestrator

from .fakes import unreachable_postgres

client = TestClient(app)


def test_run_endpoint_runs_the_graph_and_saves_rows(prometheus):
    prometheus.cpu = 95
    response = client.post("/api/orchestrator/run")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed" and body["trigger"] == "manual"
    assert body["route"] == "remediate"

    [incident] = client.get("/api/incidents").json()["incidents"]
    assert incident["metric"] == "cpu" and incident["status"] == "open"
    actions = {a["agent_name"]: a["status"] for a in client.get("/api/agent-actions").json()["actions"]}
    assert actions == {"predict": "completed", "remediate": "completed"}  # real since Phase 4


def test_run_accepts_an_intent_and_rejects_unknown_ones():
    assert client.post("/api/orchestrator/run", json={"intent": "deploy"}).json()["route"] == "deploy"
    bad = client.post("/api/orchestrator/run", json={"intent": "format-disk"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_request"


def test_run_is_refused_with_409_while_another_is_running(orchestrator):
    async def hold():
        await orchestrator._lock.acquire()

    import asyncio
    asyncio.run(hold())
    response = client.post("/api/orchestrator/run")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "run_in_progress"


def test_status_before_any_run_says_so():
    body = client.get("/api/orchestrator/status").json()
    assert body["last_run"] is None and body["state"] is None
    assert body["scheduler"]["interval_seconds"] == 15
    assert "route" in body["graph_nodes"]


def test_status_after_a_run_shows_the_state():
    client.post("/api/orchestrator/run")
    body = client.get("/api/orchestrator/status").json()
    assert body["last_run_source"] == "memory"
    assert body["last_run"]["path"][0] == "monitor"
    assert body["state"]["latest_metrics"]["cpu_percent"] == 10.0


def test_status_recovers_the_last_run_from_the_database_after_a_restart(prometheus, db):
    from app.orchestrator import OrchestratorService

    client.post("/api/orchestrator/run")
    fresh = OrchestratorService(prometheus.agent(), db, 15)  # "restarted" backend
    app.dependency_overrides[get_orchestrator] = lambda: fresh
    body = client.get("/api/orchestrator/status").json()
    assert body["last_run_source"] == "database"
    assert body["last_run"]["path"][-1] == "log"


def test_graph_endpoint_lists_nodes_and_edges():
    body = client.get("/api/orchestrator/graph").json()
    assert len(body["nodes"]) == 10  # 8 real nodes + START + END
    assert {"source": "monitor", "target": "analyze", "conditional": False} in body["edges"]


def test_incidents_can_be_filtered_by_status(prometheus):
    prometheus.cpu = 95
    client.post("/api/orchestrator/run")
    prometheus.cpu = 10
    client.post("/api/orchestrator/run")
    assert client.get("/api/incidents?status=open").json()["incidents"] == []
    [resolved] = client.get("/api/incidents?status=resolved").json()["incidents"]
    assert resolved["resolved_at"] is not None
    assert len(client.get("/api/incidents").json()["incidents"]) == 1
    assert client.get("/api/incidents?status=banana").status_code == 422


def test_stored_metrics_returns_saved_snapshots():
    client.post("/api/orchestrator/run")
    body = client.get("/api/metrics/stored?range=1h").json()
    assert body["count"] == 1 and body["points"][0]["cpu"] == 10.0
    assert client.get("/api/metrics/stored?range=banana").status_code == 422


def test_stored_metrics_empty_is_an_empty_list_not_zeros():
    body = client.get("/api/metrics/stored").json()
    assert body == {"range": "1h", "count": 0, "points": []}


def test_database_down_gives_a_clear_503_everywhere():
    app.dependency_overrides[get_db] = unreachable_postgres
    for path in ["/api/incidents", "/api/agent-actions", "/api/metrics/stored"]:
        response = client.get(path)
        assert response.status_code == 503, path
        error = response.json()["error"]
        assert error["code"] == "database_unreachable" and "docker compose" in error["hint"]


def test_health_reports_the_database_status():
    assert client.get("/api/health").json()["database"]["status"] == "up"
    app.dependency_overrides[get_db] = unreachable_postgres
    body = client.get("/api/health").json()
    assert body["status"] == "degraded" and body["database"]["status"] == "down"
