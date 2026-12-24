"""Phase 4 end to end: incident -> proposal -> approval -> action -> verification.

SIMULATED DATA: a FakePrometheus and a FakeDocker (see fakes.py) stand in for
the real ones. The CPU numbers are chosen by each test, and "restarting" a
container only changes a number in the fake.
"""

import asyncio
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import Event, Incident, RemediationAction
from app.main import app, get_approver_token
from app.orchestrator import OrchestratorService
from app.remediation.service import ApprovalExpired, NotPending

from .conftest import APPROVER_TOKEN, make_remediation

APP = "synagents-demo-app"
client = TestClient(app)
AUTH = {"X-Approver-Token": APPROVER_TOKEN}


@pytest.fixture(autouse=True)
def demo_app(docker, prometheus):
    """One labelled container, with its CPU at 97% of its limit (a SIMULATED fault)."""
    docker.add(APP)
    prometheus.containers[APP] = 97.0

    def fault_cleared_by_restart(name):
        prometheus.containers[name] = 4.0

    docker.on_restart = fault_cleared_by_restart


def rows(db, model):
    return asyncio.run(db.run(lambda s: list(s.scalars(select(model).order_by(model.id)))))


async def cycle(orchestrator, times=1):
    """Run the orchestrator, then let the background workflows reach their pause."""
    for _ in range(times):
        record = await orchestrator.run_once("manual")
        await orchestrator.remediation.wait_idle()
    return record


async def propose(orchestrator):
    """Run 1 opens the incident; run 2 (once it has an id) proposes the fix."""
    await cycle(orchestrator, 2)
    [pending] = await orchestrator.remediation.pending()
    return pending


def test_incident_becomes_a_pending_proposal_and_the_workflow_pauses(orchestrator, db, docker):
    async def scenario():
        pending = await propose(orchestrator)
        snapshot = await orchestrator.remediation.graph.aget_state(
            orchestrator.remediation.thread(pending["id"]))
        return pending, snapshot

    pending, snapshot = asyncio.run(scenario())
    assert (pending["action"], pending["target"], pending["status"]) == (
        "restart_container", APP, "proposed")
    assert pending["risk"] == "medium" and "97.0%" in pending["reason"]
    assert 890 <= pending["seconds_left"] <= 900  # 15 minutes
    assert snapshot.interrupts  # paused by interrupt(), state saved by the checkpointer
    assert docker.mutations() == []  # nothing ran without approval
    [incident] = rows(db, Incident)
    assert (incident.metric, incident.target) == ("container_cpu", APP)


def test_a_pending_approval_does_not_block_monitoring_or_duplicate(orchestrator, db):
    async def scenario():
        await propose(orchestrator)
        return [await cycle(orchestrator) for _ in range(3)]

    records = asyncio.run(scenario())
    assert all(r["status"] == "completed" for r in records)  # every run finished
    assert len(rows(db, RemediationAction)) == 1  # and none proposed a second fix


def test_approve_runs_once_verifies_and_resolves_the_incident(orchestrator, db, docker):
    async def scenario():
        pending = await propose(orchestrator)
        await orchestrator.remediation.approve(pending["id"], "alice", "go ahead")
        await orchestrator.remediation.drive(pending["id"])
        return await orchestrator.remediation.load(pending["id"])

    action = asyncio.run(scenario())
    assert action["status"] == "succeeded" and action["approver"] == "alice"
    assert action["decision_note"] == "go ahead"
    assert action["metrics_before"]["value"] == 97.0
    assert action["metrics_after"]["value"] == 4.0  # re-read from (fake) Prometheus
    assert action["verification"]["passed"] is True
    assert docker.mutations() == [("POST", f"/containers/{APP}/restart")]
    [incident] = rows(db, Incident)
    assert incident.status == "resolved"
    # The audit trail has every step.
    messages = " | ".join(e.message for e in rows(db, Event) if e.source == "remediate")
    for word in ("Proposed", "Approved by alice", "Running", "Succeeded", "resolved by remediation"):
        assert word in messages


def test_double_approval_runs_the_action_only_once(orchestrator, docker):
    async def scenario():
        pending = await propose(orchestrator)
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        with pytest.raises(NotPending, match="already approved by alice"):
            await orchestrator.remediation.approve(pending["id"], "bob", None)
        # Both clicks may also reach the workflow: it still runs once.
        await asyncio.gather(orchestrator.remediation.drive(pending["id"]),
                             orchestrator.remediation.drive(pending["id"]))
        await orchestrator.remediation.drive(pending["id"])

    asyncio.run(scenario())
    assert docker.mutations() == [("POST", f"/containers/{APP}/restart")]


def test_reject_never_runs_and_is_left_for_a_human(orchestrator, db, docker):
    async def scenario():
        pending = await propose(orchestrator)
        await orchestrator.remediation.reject(pending["id"], "alice", "not during the demo")
        await orchestrator.remediation.drive(pending["id"])
        await cycle(orchestrator)  # the incident is still open: what does the agent do?
        return await orchestrator.remediation.load(pending["id"])

    action = asyncio.run(scenario())
    assert action["status"] == "rejected" and action["decision_note"] == "not during the demo"
    assert docker.mutations() == []
    assert len(rows(db, RemediationAction)) == 1  # not proposed again
    [left] = orchestrator.remediation_agent.left_for_human
    assert "alice rejected" in left["message"]


def test_left_for_a_human_is_cleared_once_its_incident_closes(orchestrator, db, prometheus):
    """The agent stops running when nothing is open, so its own list never changes."""
    async def scenario():
        pending = await propose(orchestrator)
        await orchestrator.remediation.reject(pending["id"], "alice", "not now")
        await orchestrator.remediation.drive(pending["id"])
        await cycle(orchestrator)  # left for a human
        before = client.get("/api/remediation/pending").json()["left_for_human"]
        prometheus.containers[APP] = 4.0  # the fault ends by itself
        for _ in range(5):
            await cycle(orchestrator)
        return before

    before = asyncio.run(scenario())
    assert "alice rejected" in before[0]["message"]  # listed while the incident is open
    assert rows(db, Incident)[0].status == "resolved"
    assert client.get("/api/remediation/pending").json()["left_for_human"] == []
    assert orchestrator.remediation_agent.left_for_human == []  # cleared, not just hidden


def test_a_prediction_below_its_rules_risk_is_waiting_not_left_for_a_human(orchestrator):
    state = {"active_incidents": [], "monitoring": {"containers": []},
             "predicted_incidents": [{"id": 7, "metric": "cpu", "target": None,
                                      "severity": "warning", "risk": 58.0}]}
    out = asyncio.run(orchestrator.remediation_agent.run(state))["remediation"]
    assert out["waiting"] == [
        "predicted cpu: risk is 58, below the 70 needed to act. Watching it."]
    assert out["left_for_human"] == [] and out["proposed"] == []


def test_an_expired_proposal_never_runs(orchestrator, docker):
    async def scenario():
        pending = await propose(orchestrator)
        later = orchestrator.remediation.now() + timedelta(minutes=16)
        orchestrator.remediation.now = lambda: later
        with pytest.raises(ApprovalExpired):
            await orchestrator.remediation.approve(pending["id"], "alice", None)
        await orchestrator.remediation.drive(pending["id"])
        return await orchestrator.remediation.load(pending["id"]), \
            await orchestrator.remediation.pending()

    action, still_pending = asyncio.run(scenario())
    assert action["status"] == "expired" and still_pending == []
    assert docker.mutations() == []


def test_the_ticker_expires_proposals_nobody_answered(orchestrator):
    async def scenario():
        pending = await propose(orchestrator)
        later = orchestrator.remediation.now() + timedelta(minutes=15, seconds=1)
        orchestrator.remediation.now = lambda: later
        await orchestrator.remediation.tick()
        return await orchestrator.remediation.load(pending["id"])

    assert asyncio.run(scenario())["status"] == "expired"


def _restarted(orchestrator, db, prometheus, docker, checkpointer, tmp_path):
    """A NEW service and orchestrator over the SAME database and checkpointer:
    what the backend looks like after it was stopped and started again."""
    fresh = make_remediation(db, prometheus, docker, checkpointer, tmp_path)
    return OrchestratorService(prometheus.agent(), db, 15, store=orchestrator._store,
                               retrain_enabled=False, remediation=fresh)


def test_a_pending_approval_survives_a_backend_restart(
        orchestrator, db, prometheus, docker, checkpointer, tmp_path):
    async def scenario():
        pending = await propose(orchestrator)
        after = _restarted(orchestrator, db, prometheus, docker, checkpointer, tmp_path)
        still = await after.remediation.pending()
        await after.remediation.approve(pending["id"], "alice", None)
        await after.remediation.drive(pending["id"])  # resumes the saved, paused workflow
        return still, await after.remediation.load(pending["id"])

    still, action = asyncio.run(scenario())
    assert [p["id"] for p in still] == [action["id"]]
    assert action["status"] == "succeeded"
    assert len(docker.mutations()) == 1


def test_an_approval_made_just_before_a_crash_is_carried_out_after_restart(
        orchestrator, db, prometheus, docker, checkpointer, tmp_path):
    async def scenario():
        pending = await propose(orchestrator)
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        # ... the backend dies here, before the workflow was resumed ...
        after = _restarted(orchestrator, db, prometheus, docker, checkpointer, tmp_path)
        await after.remediation.tick()  # what the restarted backend does every 10 s
        return await after.remediation.load(pending["id"])

    assert asyncio.run(scenario())["status"] == "succeeded"
    assert len(docker.mutations()) == 1


def test_an_action_interrupted_mid_run_is_failed_not_repeated(
        orchestrator, db, prometheus, docker, checkpointer, tmp_path):
    from app.db import repository

    async def scenario():
        pending = await propose(orchestrator)
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        # Simulate dying after "running" was saved but before Docker answered.
        await db.run(lambda s: repository.transition(s, pending["id"], ("approved",), "running"))
        after = _restarted(orchestrator, db, prometheus, docker, checkpointer, tmp_path)
        await after.remediation.tick()
        return await after.remediation.load(pending["id"])

    action = asyncio.run(scenario())
    assert action["status"] == "failed" and "not known whether it happened" in action["error"]
    assert docker.mutations() == []  # NOT run a second time


def test_failed_verification_keeps_the_incident_open_then_escalates(orchestrator, db, docker):
    docker.on_restart = None  # the restart "works", but the CPU stays at 97%

    async def attempt():
        await cycle(orchestrator)
        [pending] = await orchestrator.remediation.pending()
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        await orchestrator.remediation.drive(pending["id"])
        action = await orchestrator.remediation.load(pending["id"])
        # Jump past the cooldown before the next try.
        later = orchestrator.remediation.now() + timedelta(minutes=3)
        orchestrator.remediation.now = lambda: later
        return action

    async def scenario():
        await cycle(orchestrator)  # opens the incident
        first, second = await attempt(), await attempt()
        await cycle(orchestrator)  # a third run: the agent must give up
        return first, second

    first, second = asyncio.run(scenario())
    assert first["status"] == "failed" and "Verification failed" in first["error"]
    assert "FAIL container_cpu below 70" in first["verification"]["summary"]
    assert (first["attempt"], second["attempt"]) == (1, 2)
    [incident] = rows(db, Incident)
    assert incident.status == "open"  # never resolved without a real recovery
    assert len(rows(db, RemediationAction)) == 2  # no third attempt
    assert any("ESCALATED" in e.message for e in rows(db, Event))
    assert "Escalated" in orchestrator.remediation_agent.left_for_human[0]["message"]


def test_docker_unavailable_when_proposing(orchestrator, db, docker):
    docker.down = True

    async def scenario():
        return await cycle(orchestrator, 2)

    asyncio.run(scenario())
    assert rows(db, RemediationAction) == []
    assert any("Docker is unavailable" in e.message for e in rows(db, Event))


def test_docker_unavailable_when_executing(orchestrator, db, docker):
    async def scenario():
        pending = await propose(orchestrator)
        docker.down = True  # the proxy stops between the proposal and the click
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        await orchestrator.remediation.drive(pending["id"])
        return await orchestrator.remediation.load(pending["id"])

    action = asyncio.run(scenario())
    assert action["status"] == "failed" and "Cannot reach Docker" in action["error"]
    assert rows(db, Incident)[0].status == "open"


def test_prometheus_down_during_verification_is_a_failure(orchestrator, prometheus, docker):
    def restart_then_lose_prometheus(name):
        prometheus.down = True

    docker.on_restart = restart_then_lose_prometheus

    async def scenario():
        pending = await propose(orchestrator)
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        await orchestrator.remediation.drive(pending["id"])
        return await orchestrator.remediation.load(pending["id"])

    action = asyncio.run(scenario())
    assert action["status"] == "failed" and "No reading" in action["error"]


def test_an_action_that_hangs_times_out(orchestrator):
    async def hang(*args, **kwargs):
        await asyncio.sleep(10)

    async def scenario():
        orchestrator.remediation.settings.action_timeout_seconds = 0.05
        orchestrator.remediation.executor.run = hang
        pending = await propose(orchestrator)
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        await orchestrator.remediation.drive(pending["id"])
        return await orchestrator.remediation.load(pending["id"])

    action = asyncio.run(scenario())
    assert action["status"] == "failed" and "Timed out" in action["error"]


def test_dry_run_is_labelled_and_changes_nothing(orchestrator, db, docker):
    orchestrator.remediation.settings.dry_run = True

    async def scenario():
        pending = await propose(orchestrator)
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        await orchestrator.remediation.drive(pending["id"])
        return await orchestrator.remediation.load(pending["id"])

    action = asyncio.run(scenario())
    assert action["dry_run"] is True and action["reason"].startswith("DRY RUN")
    assert action["status"] == "dry_run"  # not "succeeded": nothing was done
    assert "NOT a success" in action["verification"]["summary"]
    assert docker.mutations() == []
    assert rows(db, Incident)[0].status == "open"


def test_read_only_diagnostics_run_without_approval(orchestrator, prometheus, db, docker):
    prometheus.containers[APP] = 30.0  # the container is fine ...
    prometheus.cpu = 95  # ... but the whole host is not

    asyncio.run(cycle(orchestrator, 2))
    [action] = rows(db, RemediationAction)
    assert (action.action, action.read_only, action.status) == (
        "collect_diagnostics", True, "succeeded")
    assert action.approver == "auto (read-only)"
    assert "SIMULATED log line" in action.result["last_log_lines"]
    assert docker.mutations() == []  # read-only: only GET requests
    assert rows(db, Incident)[0].status == "open"  # looking is not fixing


# --- the HTTP API ----------------------------------------------------------------


def _proposed(orchestrator):
    return asyncio.run(propose(orchestrator))["id"]


def test_api_lists_pending_and_actions(orchestrator):
    action_id = _proposed(orchestrator)
    body = client.get("/api/remediation/pending").json()
    assert [p["id"] for p in body["pending"]] == [action_id]
    assert body["settings"]["approvals_enabled"] is True
    assert body["settings"]["approval_minutes"] == 15
    actions = client.get("/api/remediation/actions").json()["actions"]
    assert actions[0]["id"] == action_id and actions[0]["status"] == "proposed"


def test_api_approve_twice_runs_once(orchestrator, docker):
    action_id = _proposed(orchestrator)
    first = client.post(f"/api/remediation/{action_id}/approve", json={"approver": "alice"},
                        headers=AUTH)
    second = client.post(f"/api/remediation/{action_id}/approve", json={"approver": "alice"},
                         headers=AUTH)
    assert first.status_code == 200
    assert second.status_code == 409 and second.json()["error"]["code"] == "not_pending"
    assert docker.mutations() == [("POST", f"/containers/{APP}/restart")]
    [action] = client.get("/api/remediation/actions").json()["actions"]
    assert action["status"] == "succeeded"


def test_api_reject(orchestrator, docker):
    action_id = _proposed(orchestrator)
    response = client.post(f"/api/remediation/{action_id}/reject",
                           json={"approver": "alice", "note": "no"}, headers=AUTH)
    assert response.status_code == 200 and response.json()["action"]["status"] == "rejected"
    assert docker.mutations() == []


def test_api_refuses_without_the_right_token(orchestrator, docker):
    action_id = _proposed(orchestrator)
    url, body = f"/api/remediation/{action_id}/approve", {"approver": "mallory"}
    missing = client.post(url, json=body)
    wrong = client.post(url, json=body, headers={"X-Approver-Token": "guess"})
    assert missing.status_code == 401 and missing.json()["error"]["code"] == "missing_approver_token"
    assert wrong.status_code == 403 and wrong.json()["error"]["code"] == "invalid_approver_token"
    app.dependency_overrides[get_approver_token] = lambda: ""  # no token set in .env
    off = client.post(url, json=body, headers=AUTH)
    assert off.status_code == 503 and off.json()["error"]["code"] == "approvals_disabled"
    assert docker.mutations() == []


def test_api_clear_errors_for_unknown_expired_and_bad_input(orchestrator):
    action_id = _proposed(orchestrator)
    unknown = client.post("/api/remediation/999/approve", json={"approver": "a"}, headers=AUTH)
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "action_not_found"
    no_name = client.post(f"/api/remediation/{action_id}/approve", json={}, headers=AUTH)
    assert no_name.status_code == 422
    later = orchestrator.remediation.now() + timedelta(minutes=20)
    orchestrator.remediation.now = lambda: later
    expired = client.post(f"/api/remediation/{action_id}/approve", json={"approver": "a"},
                          headers=AUTH)
    assert expired.status_code == 410 and expired.json()["error"]["code"] == "approval_expired"


def test_the_graph_shows_remediate_as_implemented():
    nodes = {n["id"]: n for n in client.get("/api/orchestrator/graph").json()["nodes"]}
    assert nodes["remediate"]["implemented"] is True and nodes["remediate"]["phase"] == 4
    # Phase 5 made deploy real too, and Phase 6 report.
    assert nodes["deploy"]["implemented"] is True and nodes["report"]["implemented"] is True
