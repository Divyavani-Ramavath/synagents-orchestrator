"""Phase 5 end to end: request -> pre-checks -> approval -> deploy -> verify -> rollback.

SIMULATED DATA: FakeDocker, FakePrometheus and FakeDemoApps (see fakes.py)
stand in for the real ones. "Starting" a container only flips a flag in the
fake, and "v3-broken" answers 503 like the real SIMULATED FAULT image.

At the start of every test v1 is live (running) and v2 / v3-broken exist,
stopped - exactly what `docker compose up -d` leaves behind once the backend
has stopped the versions no deployment made live (see test_deployment_reconcile.py).
"""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db import Deployment, Event, Incident, repository
from app.deployment.service import ApprovalExpired, DeploymentBlocked, NotPending
from app.orchestrator import OrchestratorService

from .conftest import make_deployment, make_remediation

V1, V2, V3 = "synagents-demo-v1", "synagents-demo-v2", "synagents-demo-v3-broken"


@pytest.fixture(autouse=True)
def demo_versions(docker, prometheus):
    docker.add_demo_versions(live="v1")
    prometheus.containers[V1] = 5.0  # v1 is scraped, at 5% of its CPU limit

    # A running container is scraped by (fake) Prometheus; a stopped one is not.
    docker.on_start = lambda name: prometheus.containers.__setitem__(name, 5.0)
    docker.on_stop = lambda name: prometheus.containers.pop(name, None)


def rows(db, model):
    return asyncio.run(db.run(lambda s: list(s.scalars(select(model).order_by(model.id)))))


def events(db):
    return " | ".join(e.message for e in rows(db, Event) if e.source == "deploy")


async def request(orchestrator, version="v2"):
    """Ask for a deployment and let its workflow reach the approval pause."""
    result = await orchestrator.request_deployment(version, "alice", "demo")
    await orchestrator.deployment.wait_idle()
    return result["deployment"]


async def deploy(orchestrator, version="v2", approver="bob"):
    """Request, approve and run a deployment to the end. Returns the final row."""
    row = await request(orchestrator, version)
    await orchestrator.deployment.approve(row["id"], approver, None)
    await orchestrator.deployment.drive(row["id"])
    return await orchestrator.deployment.load(row["id"])


# --- the happy path ------------------------------------------------------------


def test_request_passes_prechecks_and_pauses_for_approval(orchestrator, docker):
    async def scenario():
        row = await request(orchestrator)
        snapshot = await orchestrator.deployment.graph.aget_state(
            orchestrator.deployment.thread(row["id"]))
        return row, snapshot

    row, snapshot = asyncio.run(scenario())
    assert (row["status"], row["from_version"], row["to_version"]) == ("requested", "v1", "v2")
    assert all(c["passed"] for c in row["prechecks"])
    assert snapshot.interrupts  # paused by interrupt(), state saved by the checkpointer
    assert docker.mutations() == []  # nothing is started before approval


def test_the_request_goes_through_the_deploy_node(orchestrator):
    async def scenario():
        return await orchestrator.request_deployment("v2", "alice", "demo")

    result = asyncio.run(scenario())
    assert result["path"] == ["monitor", "analyze", "predict", "route", "deploy", "log"]


def test_success_starts_new_verifies_then_stops_old(orchestrator, docker, db):
    row = asyncio.run(deploy(orchestrator))

    assert row["status"] == "succeeded" and row["approver"] == "bob"
    # The new version started first; the old one was stopped only after it passed.
    assert docker.starts() == [V2] and docker.stops() == [V1]
    assert docker.containers[V2]["running"] and not docker.containers[V1]["running"]
    assert V1 in docker.containers  # stopped, NOT deleted: kept for a rollback
    steps = [(h["step"], h["passed"]) for h in row["health_results"]]
    assert steps == [("start-up", True), *[(f"health {i}/5", True) for i in range(1, 6)],
                     ("docker", True), ("prometheus", True)]
    assert row["metrics"]["new version"]["up"] == 1
    assert row["deploy_started_at"] and row["verify_started_at"] and row["finished_at"]
    for word in ("requested by alice", "Approved by bob", "Deploying", "Verifying",
                 "Succeeded (verified)"):
        assert word in events(db)


def test_first_deployment_with_nothing_running(orchestrator, docker, prometheus):
    docker.containers[V1]["running"] = False
    prometheus.containers.clear()

    row = asyncio.run(deploy(orchestrator, "v1"))
    assert (row["from_version"], row["status"]) == (None, "succeeded")
    assert docker.stops() == []  # nothing to stop


# --- failure and rollback ---------------------------------------------------------


def test_failed_health_check_rolls_back_automatically(orchestrator, docker, db):
    row = asyncio.run(deploy(orchestrator, "v3-broken"))

    assert row["status"] == "rolled_back"
    assert "Health check 1/5 of v3-broken failed" in row["rollback_reason"]
    assert "SIMULATED FAULT" in row["rollback_reason"]
    # v1 was never stopped, v3 was stopped again, and v1's health was RE-CHECKED.
    assert V1 not in docker.stops() and docker.stops() == [V3]
    assert docker.containers[V1]["running"] and not docker.containers[V3]["running"]
    rollback_checks = [h for h in row["health_results"] if h["phase"] == "rollback"]
    assert [h["step"] for h in rollback_checks if h["step"].startswith("health")] == \
        [f"health {i}/5" for i in range(1, 6)]
    assert all(h["passed"] for h in rollback_checks)
    assert "Rolled back (verified)" in events(db)
    assert rows(db, Incident) == []  # the rollback worked: no incident


def test_failed_rollback_opens_a_critical_incident(orchestrator, docker, demo, db):
    async def scenario():
        row = await request(orchestrator, "v3-broken")
        demo.broken.add("v1")  # ... and now the OLD version is unhealthy too
        await orchestrator.deployment.approve(row["id"], "bob", None)
        await orchestrator.deployment.drive(row["id"])
        return await orchestrator.deployment.load(row["id"])

    row = asyncio.run(scenario())
    assert row["status"] == "failed" and row["error"].startswith("Rollback failed")
    [incident] = rows(db, Incident)
    assert (incident.id, incident.severity, incident.metric, incident.target, incident.status) \
        == (row["incident_id"], "critical", "deployment", V1, "open")
    assert "may be DOWN" in events(db)


def test_a_later_good_deployment_closes_the_deployment_incident(orchestrator, demo, db):
    async def scenario():
        row = await request(orchestrator, "v3-broken")
        demo.broken.add("v1")
        await orchestrator.deployment.approve(row["id"], "bob", None)
        await orchestrator.deployment.drive(row["id"])
        demo.broken.discard("v1")
        # The failed-rollback incident does NOT block deploying a working version.
        return await deploy(orchestrator, "v2")

    assert asyncio.run(scenario())["status"] == "succeeded"
    assert [i.status for i in rows(db, Incident)] == ["resolved"]


def test_verification_that_hangs_times_out_and_rolls_back(
        orchestrator, db, prometheus, docker, demo, checkpointer):
    demo.hanging.add("v2")
    fast = make_deployment(db, prometheus, docker, demo, checkpointer, verify_timeout_seconds=0.2)
    orchestrator.deployment = orchestrator.deployment_agent.service = fast

    row = asyncio.run(deploy(orchestrator, "v2"))
    assert row["status"] == "rolled_back" and "timed out" in row["rollback_reason"]
    assert docker.containers[V1]["running"]


def test_prometheus_must_really_scrape_the_new_version(orchestrator, docker):
    docker.on_start = None  # it starts and answers /health, but is never scraped

    row = asyncio.run(deploy(orchestrator, "v2"))
    assert row["status"] == "rolled_back"
    assert "Prometheus is not scraping it" in row["rollback_reason"]


def test_new_version_that_never_answers_is_rolled_back(orchestrator, docker, demo):
    async def scenario():
        row = await request(orchestrator, "v2")
        orchestrator.deployment.docker.start = _pretend_start  # Docker says OK, nothing runs
        await orchestrator.deployment.approve(row["id"], "bob", None)
        await orchestrator.deployment.drive(row["id"])
        return await orchestrator.deployment.load(row["id"])

    async def _pretend_start(name):
        return None

    row = asyncio.run(scenario())
    assert row["status"] == "rolled_back" and "never answered" in row["rollback_reason"]


# --- manual rollback ---------------------------------------------------------------


def test_manual_rollback_needs_approval_and_is_verified(orchestrator, docker):
    async def scenario():
        await deploy(orchestrator, "v2")
        result = await orchestrator.deployment.request_rollback("carol", "v2 looks slow")
        await orchestrator.deployment.wait_idle()
        waiting = await orchestrator.deployment.load(result["deployment"]["id"])
        await orchestrator.deployment.approve(waiting["id"], "bob", None)
        await orchestrator.deployment.drive(waiting["id"])
        return waiting, await orchestrator.deployment.load(waiting["id"])

    waiting, row = asyncio.run(scenario())
    assert waiting["status"] == "requested"  # nothing happened before approval
    assert (row["kind"], row["from_version"], row["to_version"], row["status"]) == \
        ("rollback", "v2", "v1", "succeeded")
    assert docker.containers[V1]["running"] and not docker.containers[V2]["running"]


def test_manual_rollback_with_no_previous_version_is_refused(orchestrator):
    result = asyncio.run(orchestrator.deployment.request_rollback("carol", ""))
    assert result["accepted"] is False
    assert "nothing to roll back to" in result["reasons"][0]


# --- human decisions ----------------------------------------------------------------


def test_rejection_deploys_nothing(orchestrator, docker, db):
    async def scenario():
        row = await request(orchestrator)
        await orchestrator.deployment.reject(row["id"], "bob", "not today")
        await orchestrator.deployment.drive(row["id"])
        return await orchestrator.deployment.load(row["id"])

    row = asyncio.run(scenario())
    assert (row["status"], row["decision_note"]) == ("rejected", "not today")
    assert docker.mutations() == []
    assert "Rejected by bob" in events(db)


def test_expired_request_can_never_be_approved(orchestrator, docker):
    async def scenario():
        row = await request(orchestrator)
        later = orchestrator.deployment.now() + timedelta(minutes=16)
        orchestrator.deployment.now = lambda: later
        with pytest.raises(ApprovalExpired):
            await orchestrator.deployment.approve(row["id"], "bob", None)
        await orchestrator.deployment.drive(row["id"])
        return await orchestrator.deployment.load(row["id"])

    assert asyncio.run(scenario())["status"] == "expired"
    assert docker.mutations() == []


def test_the_ticker_expires_requests_nobody_answered(orchestrator):
    async def scenario():
        row = await request(orchestrator)
        later = orchestrator.deployment.now() + timedelta(minutes=15, seconds=1)
        orchestrator.deployment.now = lambda: later
        await orchestrator.deployment.tick()
        return await orchestrator.deployment.load(row["id"])

    assert asyncio.run(scenario())["status"] == "expired"


def test_double_approval_deploys_once(orchestrator, docker):
    async def scenario():
        row = await request(orchestrator)
        await orchestrator.deployment.approve(row["id"], "bob", None)
        with pytest.raises(NotPending, match="already approved by bob"):
            await orchestrator.deployment.approve(row["id"], "dave", None)
        # Both clicks may also reach the workflow: it still runs once.
        await asyncio.gather(orchestrator.deployment.drive(row["id"]),
                             orchestrator.deployment.drive(row["id"]))
        await orchestrator.deployment.drive(row["id"])

    asyncio.run(scenario())
    assert docker.starts() == [V2]


# --- blocked pre-checks ---------------------------------------------------------------


def blocked(orchestrator, version="v2") -> DeploymentBlocked:
    async def scenario():
        with pytest.raises(DeploymentBlocked) as caught:
            await orchestrator.request_deployment(version, "alice", "")
        return caught.value

    return asyncio.run(scenario())


def test_blocked_by_an_open_critical_incident(orchestrator, prometheus, docker):
    prometheus.cpu = 95  # a REAL (fake) critical CPU incident

    reasons = blocked(orchestrator).to_dict()["reasons"]
    assert "sent this run to the 'remediate' agent" in reasons[0]
    assert "Critical incident open on: cpu" in reasons[0]
    assert docker.mutations() == []


def test_blocked_by_an_open_critical_incident_in_the_database(orchestrator, db):
    """The router normally stops this first (test above). The agent checks the
    database as well, so it never relies on the router alone."""
    asyncio.run(db.run(lambda s: s.add(Incident(
        severity="critical", metric="container_cpu", target="other", value=97.0,
        threshold=85.0, status="open"))))
    result = asyncio.run(orchestrator.deployment.request("deploy", "v2", "alice", "", risk=5.0))
    detail = next(c for c in result["checks"] if c["check"] == "no open critical incident")
    assert result["accepted"] is False
    assert detail["passed"] is False and "container_cpu (other) at 97.0%" in detail["detail"]


def test_blocked_by_predicted_risk_above_the_limit(orchestrator):
    orchestrator.deployment.settings.max_risk = 0  # any risk is too much
    check = next(c for c in blocked(orchestrator).checks
                 if c["check"] == "predicted risk below the limit")
    assert check["passed"] is False and "at or above the limit 0 (DEPLOY_MAX_RISK)" in check["detail"]


def test_blocked_version_not_on_the_allowlist(orchestrator, docker):
    [check] = blocked(orchestrator, "latest").checks
    assert check["check"] == "version is allowed" and "Allowed: v1, v2, v3-broken" in check["detail"]
    assert docker.calls == [] or all(m == "GET" for m, _ in docker.calls)


def test_blocked_when_the_image_was_never_built(orchestrator, docker):
    del docker.images["synagents-demo-app:v2"]
    reasons = blocked(orchestrator).to_dict()["reasons"]
    assert any("no local image called 'synagents-demo-app:v2'" in r for r in reasons)


def test_blocked_when_the_container_is_from_an_older_build(orchestrator, docker):
    docker.images["synagents-demo-app:v2"] = "sha256:rebuilt"
    reasons = blocked(orchestrator).to_dict()["reasons"]
    assert any("OLDER build" in r for r in reasons)


def test_a_rebuild_with_the_same_content_is_not_an_older_build(orchestrator, docker):
    """Found in Phase 7: Docker Desktop's containerd image store gives every build
    a new id (it adds a time-stamped provenance record), so after
    `docker compose up -d --build` the tag's id differs from the container's even
    though nothing changed, and every deployment was blocked as "OLDER build"."""
    docker.images["synagents-demo-app:v2"] = "sha256:v2-rebuilt"
    docker.image_content["sha256:v2-rebuilt"] = docker.image_content["sha256:v2"] = {
        "RootFS": {"Layers": ["base", "app.py"]},
        "Config": {"Env": ["APP_VERSION=v2"], "Cmd": ["python", "-u", "app.py"]}}

    row = asyncio.run(request(orchestrator))
    assert row["status"] == "requested"
    check = next(c for c in row["prechecks"] if c["check"] == "container is ready")
    assert check["passed"]


def test_a_rebuild_with_new_code_is_still_an_older_build(orchestrator, docker):
    docker.images["synagents-demo-app:v2"] = "sha256:v2-new-code"
    docker.image_content["sha256:v2"] = {"RootFS": {"Layers": ["base", "app.py"]},
                                         "Config": {"Env": ["APP_VERSION=v2"]}}
    docker.image_content["sha256:v2-new-code"] = {"RootFS": {"Layers": ["base", "app.py v2.1"]},
                                                  "Config": {"Env": ["APP_VERSION=v2"]}}
    reasons = blocked(orchestrator).to_dict()["reasons"]
    assert any("OLDER build" in r for r in reasons)


def test_blocked_when_the_containers_old_image_is_gone(orchestrator, docker):
    docker.images["synagents-demo-app:v2"] = "sha256:v2-rebuilt"
    docker.deleted_images.add("sha256:v2")  # cannot be compared: recreate it
    reasons = blocked(orchestrator).to_dict()["reasons"]
    assert any("OLDER build" in r for r in reasons)


def test_blocked_when_already_live(orchestrator):
    reasons = blocked(orchestrator, "v1").to_dict()["reasons"]
    assert reasons == ["v1 is already the live version."]


def test_blocked_requests_are_in_the_audit_trail(orchestrator, db):
    blocked(orchestrator, "v1")
    assert "Deployment of v1 BLOCKED (asked by alice)" in events(db)
    assert rows(db, Deployment) == []  # a refused request is not saved as a deployment


def test_blocked_while_a_remediation_is_pending_on_the_demo_app(orchestrator, db):
    now = orchestrator.deployment.now()
    asyncio.run(db.run(lambda s: repository.create_remediation_action(s, {
        "source": "incident", "incident_id": 1, "metric": "container_cpu",
        "playbook_id": "x", "action": "restart_container", "target": V1, "read_only": False,
        "reason": "r", "risk": "medium", "expires_at": now + timedelta(minutes=5)})))
    reasons = blocked(orchestrator).to_dict()["reasons"]
    assert any("restart_container on synagents-demo-v1" in r for r in reasons)


# --- simultaneous deployments ------------------------------------------------------------


def test_simultaneous_requests_only_one_wins(orchestrator, db):
    async def scenario():
        results = await asyncio.gather(
            orchestrator.request_deployment("v2", "alice", ""),
            orchestrator.request_deployment("v3-broken", "bob", ""),
            return_exceptions=True)
        await orchestrator.deployment.wait_idle()
        return results

    first, second = asyncio.run(scenario())
    assert first["accepted"] is True
    assert isinstance(second, DeploymentBlocked)
    assert any("is requested. Only one deployment at a time" in r
               for r in second.to_dict()["reasons"])
    assert len(rows(db, Deployment)) == 1


def test_the_database_refuses_a_second_active_deployment(orchestrator, db):
    """Even if two backends raced past the pre-checks, the unique index stops one."""
    from app.db import DatabaseError

    now = orchestrator.deployment.now()
    fields = {"app": "demo-app", "kind": "deploy", "to_version": "v2", "requested_by": "x",
              "expires_at": now + timedelta(minutes=5)}
    asyncio.run(db.run(lambda s: repository.create_deployment(s, dict(fields))))
    with pytest.raises(DatabaseError) as caught:
        asyncio.run(db.run(lambda s: repository.create_deployment(s, dict(fields))))
    assert caught.value.code == "conflict"


def test_remediation_waits_while_a_deployment_is_active(orchestrator, prometheus, db):
    from app.db import RemediationAction

    async def scenario():
        await request(orchestrator, "v2")
        prometheus.containers[V1] = 97.0  # now the live version hits its CPU limit
        await orchestrator.run_once("manual")  # opens the incident
        await orchestrator.run_once("manual")  # would propose a restart of v1
        await orchestrator.remediation.wait_idle()

    asyncio.run(scenario())
    assert rows(db, RemediationAction) == []
    assert any("waits until it has finished" in e.message for e in rows(db, Event))


# --- Docker unavailable ----------------------------------------------------------------


def test_docker_unavailable_blocks_the_request(orchestrator, docker):
    docker.down = True
    check = next(c for c in blocked(orchestrator).checks if c["check"] == "Docker is reachable")
    assert check["passed"] is False and "Cannot reach Docker" in check["detail"]


def test_docker_lost_mid_deployment_fails_loudly(orchestrator, docker, db):
    async def scenario():
        row = await request(orchestrator, "v2")
        docker.down = True  # the proxy stops between the approval and the start
        await orchestrator.deployment.approve(row["id"], "bob", None)
        await orchestrator.deployment.drive(row["id"])
        return await orchestrator.deployment.load(row["id"])

    row = asyncio.run(scenario())
    assert row["status"] == "failed" and "Cannot reach Docker" in row["error"]
    assert "Could not start" in row["rollback_reason"]
    [incident] = rows(db, Incident)
    assert (incident.metric, incident.severity) == ("deployment", "critical")


# --- restarts of the backend ----------------------------------------------------------


def _restarted(orchestrator, db, prometheus, docker, demo, checkpointer, tmp_path):
    """A NEW backend over the SAME database and checkpointer (= after a restart)."""
    return OrchestratorService(
        prometheus.agent(), db, 15, store=orchestrator._store, retrain_enabled=False,
        remediation=make_remediation(db, prometheus, docker, checkpointer, tmp_path),
        deployment=make_deployment(db, prometheus, docker, demo, checkpointer))


def test_a_pending_request_survives_a_restart(
        orchestrator, db, prometheus, docker, demo, checkpointer, tmp_path):
    async def scenario():
        row = await request(orchestrator)
        after = _restarted(orchestrator, db, prometheus, docker, demo, checkpointer, tmp_path)
        await after.deployment.approve(row["id"], "bob", None)
        await after.deployment.drive(row["id"])  # resumes the saved, paused workflow
        return await after.deployment.load(row["id"])

    assert asyncio.run(scenario())["status"] == "succeeded"
    assert docker.starts() == [V2]


def test_an_approval_just_before_a_crash_is_carried_out(
        orchestrator, db, prometheus, docker, demo, checkpointer, tmp_path):
    async def scenario():
        row = await request(orchestrator)
        await orchestrator.deployment.approve(row["id"], "bob", None)
        # ... the backend dies here, before the workflow was resumed ...
        after = _restarted(orchestrator, db, prometheus, docker, demo, checkpointer, tmp_path)
        await after.deployment.tick()  # what the restarted backend does every 10 s
        return await after.deployment.load(row["id"])

    assert asyncio.run(scenario())["status"] == "succeeded"


@pytest.mark.parametrize("died_in", ["deploying", "verifying"])
@pytest.mark.parametrize("lost_checkpoint", [False, True])
def test_a_deployment_cut_off_by_a_restart_is_rolled_back(
        orchestrator, db, prometheus, docker, demo, checkpointer, tmp_path, died_in,
        lost_checkpoint):
    from langgraph.checkpoint.memory import InMemorySaver

    async def scenario():
        row = await request(orchestrator)
        await orchestrator.deployment.approve(row["id"], "bob", None)
        # Simulate dying part-way: v2 was started, the row says deploying/verifying.
        path = ["deploying", "verifying"][: ["deploying", "verifying"].index(died_in) + 1]
        previous = "approved"
        for status in path:
            await db.run(lambda s, a=previous, b=status: repository.deployment_transition(
                s, row["id"], (a,), b))
            previous = status
        await docker.client().start(V2)
        saver = InMemorySaver() if lost_checkpoint else checkpointer
        after = _restarted(orchestrator, db, prometheus, docker, demo, saver, tmp_path)
        await after.deployment.tick()
        return await after.deployment.load(row["id"])

    row = asyncio.run(scenario())
    assert row["status"] == "rolled_back"
    assert "backend stopped while this deployment was in progress" in row["rollback_reason"]
    assert docker.containers[V1]["running"] and not docker.containers[V2]["running"]


def test_a_rollback_cut_off_by_a_restart_is_finished(
        orchestrator, db, prometheus, docker, demo, checkpointer, tmp_path):
    async def scenario():
        row = await request(orchestrator, "v3-broken")
        await orchestrator.deployment.approve(row["id"], "bob", None)
        for a, b in (("approved", "deploying"), ("deploying", "verifying"),
                     ("verifying", "rolling_back")):
            await db.run(lambda s, a=a, b=b: repository.deployment_transition(s, row["id"], (a,), b))
        await docker.client().start(V3)
        after = _restarted(orchestrator, db, prometheus, docker, demo, checkpointer, tmp_path)
        await after.deployment.tick()
        return await after.deployment.load(row["id"])

    assert asyncio.run(scenario())["status"] == "rolled_back"
    assert not docker.containers[V3]["running"]
