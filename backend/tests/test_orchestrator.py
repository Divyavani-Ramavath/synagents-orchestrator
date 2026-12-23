"""The whole graph, run against a stand-in Prometheus and an in-memory database.

SIMULATED DATA: see fakes.py. These tests check that the nodes are wired
correctly and that the right rows are saved.
"""

import asyncio

import pytest
from sqlalchemy import select

from app.db import AgentAction, Event, Incident, MetricsSnapshot
from app.orchestrator import OrchestratorService
from app.orchestrator.service import RunInProgress

from .fakes import unreachable_postgres


def rows(db, model):
    return asyncio.run(db.run(lambda s: list(s.scalars(select(model)))))


def run(orchestrator, intent=None, trigger="manual"):
    return asyncio.run(orchestrator.run_once(trigger, intent))


def test_healthy_run_goes_to_report_and_saves_a_snapshot(orchestrator, db):
    record = run(orchestrator)
    assert record["status"] == "completed"
    assert record["path"] == ["monitor", "analyze", "predict", "route", "report", "log"]
    snapshot = rows(db, MetricsSnapshot)[0]
    assert (snapshot.cpu, snapshot.memory, snapshot.disk) == (10.0, 20.0, 30.0)
    assert snapshot.network == 10  # received 5 + sent 5
    assert snapshot.load == 5
    assert rows(db, Incident) == []


def test_critical_cpu_opens_an_incident_and_routes_to_remediation(orchestrator, prometheus, db):
    prometheus.cpu = 95
    record = run(orchestrator)
    assert record["path"] == ["monitor", "analyze", "predict", "route", "remediate", "log"]
    [incident] = rows(db, Incident)
    assert (incident.metric, incident.severity, incident.status) == ("cpu", "critical", "open")
    # Two agents ran: the real predictive agent, then (Phase 4) the real
    # Remediation Agent. The incident has no database id until this run's log
    # step saves it, so nothing can be proposed for it yet.
    actions = {a.agent_name: a for a in rows(db, AgentAction)}
    assert actions["predict"].status == "completed"
    assert actions["remediate"].status == "completed"
    assert actions["remediate"].details["proposed"] == []


def test_predict_runs_on_every_cycle(orchestrator, prometheus):
    """Phase 3: predict is a step, not a branch, so it is always in the path."""
    prometheus.memory = 85
    record = run(orchestrator)
    assert record["path"][2] == "predict"
    assert record["state"]["prediction"] is not None


def test_manual_intent_routes_to_deploy(orchestrator, db):
    record = run(orchestrator, intent="deploy")
    assert record["path"][4] == "deploy"
    actions = {a.agent_name: a.status for a in rows(db, AgentAction)}
    # Phase 5: deploy is a real agent. With no version requested it only says so.
    assert actions == {"predict": "completed", "deploy": "completed"}
    assert record["deployment"]["requested"] is False


def test_repeated_critical_runs_keep_one_incident_then_resolve_it(orchestrator, prometheus, db):
    prometheus.cpu = 95
    run(orchestrator)
    run(orchestrator)
    assert len(rows(db, Incident)) == 1  # not one per run

    prometheus.cpu = 10
    run(orchestrator)
    [incident] = rows(db, Incident)
    assert incident.status == "resolved" and incident.resolved_at is not None


def test_prometheus_down_is_reported_and_nothing_is_invented(orchestrator, prometheus, db):
    prometheus.down = True
    record = run(orchestrator)
    assert record["status"] == "completed"  # the orchestrator itself worked
    assert record["monitoring_ok"] is False
    assert record["monitoring_error"]["code"] == "prometheus_unreachable"
    assert record["path"][4] == "report"
    assert rows(db, MetricsSnapshot) == []  # no reading, so no snapshot
    assert any(e.level == "error" and e.source == "monitor" for e in rows(db, Event))


def test_database_down_fails_the_run_with_a_clear_error(prometheus):
    orchestrator = OrchestratorService(prometheus.agent(), unreachable_postgres(), 15)
    record = run(orchestrator)
    assert record["status"] == "failed"
    assert record["error"]["code"] == "database_unreachable"
    assert "docker compose up" in record["error"]["hint"]
    assert record["path"] == ["monitor"]  # it stopped at "analyze", which needs the database


def test_every_run_writes_events_including_a_closing_one(orchestrator, db):
    run(orchestrator)
    messages = [e.message for e in rows(db, Event)]
    assert "run_finished" in messages and "Metrics collected." in messages


def test_second_run_is_refused_while_one_is_in_progress(orchestrator):
    async def scenario():
        await orchestrator._lock.acquire()
        with pytest.raises(RunInProgress):
            await orchestrator.run_once("manual")

    asyncio.run(scenario())


def test_graph_description_comes_from_langgraph(orchestrator):
    graph = orchestrator.describe_graph()
    ids = {n["id"] for n in graph["nodes"]}
    assert {"monitor", "analyze", "route", "predict", "remediate", "deploy", "report", "log"} <= ids
    conditional = {e["target"] for e in graph["edges"] if e["conditional"]}
    assert conditional == {"remediate", "deploy", "report"}
    # Phase 4 turned the remediate stub into a real agent, Phase 5 the deploy
    # stub, and Phase 6 the last one, report.
    remediate = next(n for n in graph["nodes"] if n["id"] == "remediate")
    assert remediate["implemented"] is True and remediate["phase"] == 4
    deploy = next(n for n in graph["nodes"] if n["id"] == "deploy")
    assert deploy["implemented"] is True and deploy["phase"] == 5
    report = next(n for n in graph["nodes"] if n["id"] == "report")
    assert report["implemented"] is True and report["phase"] == 6
    assert all(n["implemented"] for n in graph["nodes"] if "implemented" in n)  # no stubs left
    # Phase 3 turned the predict stub into a real agent.
    predict = next(n for n in graph["nodes"] if n["id"] == "predict")
    assert predict["implemented"] is True and predict["phase"] == 3
