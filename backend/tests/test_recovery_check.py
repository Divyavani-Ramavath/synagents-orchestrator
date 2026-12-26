"""Phase 13, part A: a fix is not run, and not counted, when the problem had
already recovered before it.

SIMULATED DATA: a FakePrometheus and a FakeDocker (see fakes.py) stand in for
the real ones, and every past result is MADE UP and kept in the test's own
in-memory database. Nothing here touches the real PostgreSQL.
"""

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import AgentMessage, Event
from app.learning import knowledge as kn
from app.main import app

from .conftest import APPROVER_TOKEN
from .test_learning import KEY, History
from .test_remediation_flow import APP, propose

client = TestClient(app)
AUTH = {"X-Approver-Token": APPROVER_TOKEN}


@pytest.fixture(autouse=True)
def demo_app(docker, prometheus):
    docker.add(APP)
    prometheus.containers[APP] = 97.0  # a SIMULATED fault

    def fault_cleared_by_restart(name):
        prometheus.containers[name] = 4.0

    docker.on_restart = fault_cleared_by_restart


def approve_and_run(orchestrator, before_running=None):
    """Propose at 97%, let a person approve, change the world, then run it."""
    async def scenario():
        pending = await propose(orchestrator)
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        if before_running:
            before_running()
        await orchestrator.remediation.drive(pending["id"])
        return await orchestrator.remediation.load(pending["id"])
    return asyncio.run(scenario())


def rows(db, model):
    return asyncio.run(db.run(lambda s: list(s.scalars(select(model).order_by(model.id)))))


# --------------------------------------------------- the check before running


def test_an_approved_restart_is_not_run_when_the_metric_already_recovered(
        orchestrator, prometheus, docker, db):
    def fault_stopped_by_itself():
        prometheus.containers[APP] = 30.0  # below the recovery level of 70

    action = approve_and_run(orchestrator, fault_stopped_by_itself)
    assert action["status"] == "not_needed"
    assert action["approver"] == "alice"  # the person's approval is kept
    assert docker.mutations() == []  # NOTHING was run
    assert action["started_at"] is None and action["executed_at"] is None
    assert action["metrics_before"]["value"] == 30.0
    assert action["verification"]["passed"] is None
    assert action["verification"]["not_needed"] is True
    assert "already below 70" in action["verification"]["summary"]
    audit = " | ".join(e.message for e in rows(db, Event) if e.source == "remediate")
    assert "Nothing was run" in audit
    told = [m for m in rows(db, AgentMessage) if m.type == "fix_finished"]
    assert told and told[-1].data["status"] == "not_needed"


def test_a_restart_still_runs_when_the_metric_has_not_recovered(orchestrator, prometheus,
                                                                docker):
    action = approve_and_run(orchestrator, lambda: prometheus.containers.update({APP: 80.0}))
    assert action["status"] == "succeeded"
    assert action["metrics_before"]["value"] == 80.0
    assert docker.mutations() == [("POST", f"/containers/{APP}/restart")]


def test_a_failed_reading_before_running_behaves_as_before(orchestrator, prometheus, docker):
    """No reading is not "recovered": the action runs, exactly as in Phase 4."""
    def lose_prometheus():
        prometheus.down = True

    action = approve_and_run(orchestrator, lose_prometheus)
    assert docker.mutations() == [("POST", f"/containers/{APP}/restart")]
    assert action["metrics_before"]["value"] is None
    # Prometheus is still down when verifying, so (as before) it is a failure.
    assert action["status"] == "failed" and "No reading" in action["error"]


def test_a_dry_run_is_unchanged_by_the_check(orchestrator, prometheus, docker):
    """Nothing runs in a dry run anyway, so it still ends as "dry_run"."""
    orchestrator.remediation.settings.dry_run = True
    action = approve_and_run(orchestrator, lambda: prometheus.containers.update({APP: 10.0}))
    assert action["status"] == "dry_run" and docker.mutations() == []


def test_not_needed_is_a_finished_status_in_the_api_and_reports(orchestrator, prometheus):
    from app.main import get_orchestrator
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    try:
        action = approve_and_run(orchestrator,
                                 lambda: prometheus.containers.update({APP: 10.0}))
        listed = client.get("/api/remediation/actions?status=not_needed").json()
        assert [a["id"] for a in listed["actions"]] == [action["id"]]
        assert client.get("/api/remediation/pending").json()["pending"] == []
    finally:
        app.dependency_overrides.pop(get_orchestrator, None)


def test_the_incident_report_says_it_was_not_run(orchestrator, prometheus, db):
    from datetime import datetime, timezone

    from app.reporting.builder import build_incident_report
    action = approve_and_run(orchestrator, lambda: prometheus.containers.update({APP: 10.0}))
    report = asyncio.run(db.run(lambda s: build_incident_report(
        s, action["incident_id"], datetime.now(timezone.utc), "UTC", 15)))
    text = " | ".join(t["text"] for t in report["timeline"])
    assert "Not run:" in text and "Nothing was run" in text
    assert "Action carried out" not in text


# --------------------------------------------------------------- the learning


def test_a_success_that_had_already_recovered_is_not_counted():
    h = History()
    h.results("restart_container", 5, 0)
    early = h.action("restart_container", "succeeded", True)
    early.update(before=4.7, recover_below=70.0)  # like real action #61
    stats = kn.build(h.rows()).action(KEY, "restart_container")
    assert (stats.successes, stats.failures, stats.already_recovered) == (5, 0, 1)
    view = stats.view(5)
    assert view["already_recovered"] == 1 and view["tries"] == 5
    assert view["score"] == pytest.approx(6 / 7, abs=1e-4)  # (5 + 1) / (5 + 2)


def test_a_reading_above_the_level_or_missing_still_counts():
    h = History()
    h.action("restart_container", "succeeded", True).update(before=99.9, recover_below=70.0)
    h.action("restart_container", "succeeded", True).update(before=None, recover_below=70.0)
    h.action("restart_container", "succeeded", True).update(before=70.0, recover_below=70.0)
    stats = kn.build(h.rows()).action(KEY, "restart_container")
    assert (stats.successes, stats.already_recovered) == (3, 0)


def test_not_needed_actions_are_shown_as_already_recovered_and_never_scored():
    h = History()
    h.action("restart_container", "not_needed", None, ran=False)
    stats = kn.build(h.rows()).action(KEY, "restart_container")
    assert (stats.successes, stats.failures, stats.already_recovered) == (0, 0, 1)
    assert stats.excluded == {}


def test_a_failure_with_a_low_reading_is_still_a_failure():
    """Only a SUCCESS cannot take the credit; a failed fix is still a failure."""
    h = History()
    h.action("restart_container", "failed", False).update(before=4.0, recover_below=70.0)
    stats = kn.build(h.rows()).action(KEY, "restart_container")
    assert (stats.failures, stats.already_recovered) == (1, 0)


def test_the_live_check_and_learning_agree_end_to_end(orchestrator, prometheus, db):
    from app.learning.service import LearningService, LearningSettings
    approve_and_run(orchestrator, lambda: prometheus.containers.update({APP: 12.0}))
    learning = LearningService(db, LearningSettings())
    knowledge = asyncio.run(learning.knowledge())
    situation = next(s for k, s in knowledge.situations.items() if k[1] == "container_cpu")
    stats = situation.actions["restart_container"]
    assert (stats.successes, stats.already_recovered) == (0, 1)
