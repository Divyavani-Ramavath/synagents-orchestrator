"""Phase 5 over HTTP: the deployment endpoints, their token and their errors.

SIMULATED DATA: the same fakes as test_deployment_flow.py.
"""

import pytest
from fastapi.testclient import TestClient

from app.main import app, get_approver_token

from .conftest import APPROVER_TOKEN

client = TestClient(app)
AUTH = {"X-Approver-Token": APPROVER_TOKEN}
V1 = "synagents-demo-v1"


@pytest.fixture(autouse=True)
def demo_versions(docker, prometheus):
    docker.add_demo_versions(live="v1")
    prometheus.containers[V1] = 5.0
    docker.on_start = lambda name: prometheus.containers.__setitem__(name, 5.0)
    docker.on_stop = lambda name: prometheus.containers.pop(name, None)


def post(url, body, headers=AUTH):
    return client.post(url, json=body, headers=headers)


def test_versions_lists_the_allowlist_and_what_is_live():
    body = client.get("/api/deployments/versions").json()
    assert [v["version"] for v in body["versions"]] == ["v1", "v2", "v3-broken"]
    assert body["live_version"] == "v1" and body["running_versions"] == ["v1"]
    broken = body["versions"][2]
    assert broken["simulated_fault"] is True and "SIMULATED FAULT" in broken["description"]
    assert all(v["image_built"] and v["container_exists"] for v in body["versions"])
    assert body["approvals_enabled"] is True and body["active"] is None


def test_versions_says_when_docker_is_unavailable(docker):
    docker.down = True
    body = client.get("/api/deployments/versions").json()
    assert body["docker_error"]["code"] == "docker_unavailable"
    assert body["live_version"] is None


def test_request_approve_and_history(orchestrator):
    requested = post("/api/deployments", {"version": "v2", "requested_by": "alice"})
    assert requested.status_code == 200, requested.json()
    deployment_id = requested.json()["deployment"]["id"]

    active = client.get("/api/deployments/versions").json()["active"]
    assert active["id"] == deployment_id and 890 <= active["seconds_left"] <= 900

    first = post(f"/api/deployments/{deployment_id}/approve", {"approver": "bob"})
    second = post(f"/api/deployments/{deployment_id}/approve", {"approver": "bob"})
    assert first.status_code == 200
    assert second.status_code == 409 and second.json()["error"]["code"] == "not_pending"

    [row] = client.get("/api/deployments").json()["deployments"]
    assert row["status"] == "succeeded" and row["to_version"] == "v2"
    assert client.get(f"/api/deployments/{deployment_id}").json()["deployment"]["id"] == deployment_id
    assert client.get("/api/deployments/versions").json()["live_version"] == "v2"


def test_blocked_request_answers_409_with_every_reason():
    response = post("/api/deployments", {"version": "v1", "requested_by": "alice"})
    error = response.json()["error"]
    assert response.status_code == 409 and error["code"] == "deployment_blocked"
    assert error["reasons"] == ["v1 is already the live version."]
    assert any(c["passed"] for c in error["checks"])  # the passed checks are shown too


def test_reject(orchestrator, docker):
    deployment_id = post("/api/deployments", {"version": "v2", "requested_by": "a"}).json()[
        "deployment"]["id"]
    response = post(f"/api/deployments/{deployment_id}/reject", {"approver": "b", "note": "no"})
    assert response.status_code == 200 and response.json()["deployment"]["status"] == "rejected"
    assert docker.starts() == []


def test_rollback_endpoint(orchestrator):
    deployment_id = post("/api/deployments", {"version": "v2", "requested_by": "a"}).json()[
        "deployment"]["id"]
    post(f"/api/deployments/{deployment_id}/approve", {"approver": "b"})

    response = post("/api/deployments/rollback", {"requested_by": "c", "reason": "slow"})
    assert response.status_code == 200
    row = response.json()["deployment"]
    assert (row["kind"], row["from_version"], row["to_version"], row["status"]) == \
        ("rollback", "v2", "v1", "requested")


def test_rollback_refused_when_there_is_nothing_to_go_back_to():
    response = post("/api/deployments/rollback", {"requested_by": "c"})
    assert response.status_code == 409
    assert "nothing to roll back to" in response.json()["error"]["reasons"][0]


def test_every_change_needs_the_approver_token(docker):
    for url, body in (("/api/deployments", {"version": "v2", "requested_by": "m"}),
                      ("/api/deployments/rollback", {"requested_by": "m"}),
                      ("/api/deployments/1/approve", {"approver": "m"}),
                      ("/api/deployments/1/reject", {"approver": "m"})):
        missing = post(url, body, headers={})
        wrong = post(url, body, headers={"X-Approver-Token": "guess"})
        assert missing.status_code == 401, url
        assert wrong.status_code == 403, url
    app.dependency_overrides[get_approver_token] = lambda: ""  # no token in .env
    off = post("/api/deployments", {"version": "v2", "requested_by": "m"})
    assert off.status_code == 503 and off.json()["error"]["code"] == "approvals_disabled"
    assert docker.mutations() == []


def test_unknown_deployment_and_bad_input():
    assert post("/api/deployments/999/approve", {"approver": "a"}).json()["error"]["code"] == \
        "deployment_not_found"
    assert client.get("/api/deployments/999").status_code == 404
    assert post("/api/deployments", {"requested_by": "a"}).status_code == 422  # no version


def test_the_graph_shows_deploy_as_implemented():
    nodes = {n["id"]: n for n in client.get("/api/orchestrator/graph").json()["nodes"]}
    assert nodes["deploy"]["implemented"] is True and nodes["deploy"]["phase"] == 5
    assert nodes["report"]["implemented"] is False  # Reporting is still the Phase 6 stub
