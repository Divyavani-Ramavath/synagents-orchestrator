"""Phase 11, part B: the agents hand their work over as messages.

SIMULATED DATA: FakePrometheus and FakeDocker (fakes.py). A "fault" is a CPU
number set by the test, and "restarting" a container only changes it back.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select

from app import messages
from app.db import AgentMessage, Event, RemediationAction, repository
from app.main import app

APP = "synagents-demo-app"


def all_messages(db) -> list[dict]:
    return asyncio.run(db.run(lambda s: [repository.message_to_dict(r) for r in s.scalars(
        select(AgentMessage).order_by(AgentMessage.id))]))


def hops(rows) -> list[tuple[str, str, str]]:
    return [(m["sender"], m["receiver"], m["type"]) for m in rows]


def run(orchestrator, trigger="manual"):
    async def go():
        record = await orchestrator.run_once(trigger)
        await orchestrator.remediation.wait_idle()
        return record
    return asyncio.run(go())


def api(path):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://t") as c:
            return (await c.get(path)).json()
    return asyncio.run(go())


def fault(docker, prometheus):
    docker.add(APP)
    prometheus.containers[APP] = 97.0
    docker.on_restart = lambda name: prometheus.containers.__setitem__(name, 4.0)


# ----------------------------------------------------------- keeping it small


def test_a_calm_scheduled_run_stores_only_one_summary(orchestrator, db):
    run(orchestrator, "schedule")
    run(orchestrator, "schedule")
    rows = all_messages(db)
    assert [m["type"] for m in rows] == ["run_summary", "run_summary"]
    summary = rows[0]["data"]
    # the summary still says what was handed over
    assert summary["hops"][:2] == ["monitoring->orchestrator readings_ready",
                                   "monitoring->predictive readings_ready"]


def test_a_manual_run_stores_every_hand_over_in_order(orchestrator, db):
    run(orchestrator, "manual")
    rows = all_messages(db)
    assert hops(rows) == [
        ("monitoring", "orchestrator", "readings_ready"),
        ("monitoring", "predictive", "readings_ready"),
        ("orchestrator", "reporting", "work_order"),
        ("reporting", "orchestrator", "reports_done"),
    ]
    times = [m["created_at"] for m in rows]
    assert times == sorted(times)
    assert rows[3]["reply_to"] == rows[2]["message_id"]  # the answer points at the order
    assert "CPU 10.0%" in rows[0]["text"]  # real (fake) readings, not invented ones


# ------------------------------------------------ receivers read the message


def test_the_predictive_agent_reads_only_its_message(orchestrator, db, monkeypatch):
    seen = []
    real = orchestrator._predictive.run

    async def spy(state):
        seen.append(state)
        return await real(state)

    monkeypatch.setattr(orchestrator._predictive, "run", spy)
    run(orchestrator)
    [given] = seen
    assert set(given) == {"monitoring"}  # not the whole shared state
    readings = next(m for m in all_messages(db) if m["receiver"] == "predictive")
    assert given["monitoring"]["metrics"] == readings["data"]["metrics"]


def test_the_remediation_agent_reads_its_work_orders(orchestrator, db, docker, prometheus,
                                                     monkeypatch):
    fault(docker, prometheus)
    run(orchestrator)  # opens the incident
    seen = []
    real = orchestrator.remediation_agent.run

    async def spy(state):
        seen.append(state)
        return await real(state)

    monkeypatch.setattr(orchestrator.remediation_agent, "run", spy)
    run(orchestrator)
    [given] = seen
    assert set(given) == {"active_incidents", "predicted_incidents", "monitoring"}
    [incident] = given["active_incidents"]
    assert (incident["metric"], incident["target"]) == ("container_cpu", APP)
    assert [c["name"] for c in given["monitoring"]["containers"]] == [APP]


def test_changing_the_message_changes_what_the_agent_sees(orchestrator, db, prometheus,
                                                          monkeypatch):
    """Proof that it is not just a log: the analyze step acts on the MESSAGE."""
    prometheus.cpu = 10.0
    real_make = messages.make

    def doctored(sender, receiver, kind, text, **kw):
        if kind == "readings_ready" and receiver == "orchestrator" and kw["data"].get("ok"):
            kw["data"] = {**kw["data"], "metrics": {**kw["data"]["metrics"], "cpu_percent": 95.0}}
        return real_make(sender, receiver, kind, text, **kw)

    monkeypatch.setattr(messages, "make", doctored)
    record = run(orchestrator)
    assert [i["metric"] for i in record["state"]["active_incidents"]] == ["cpu"]


# --------------------------------------------------- one incident, start to end


def test_an_incident_conversation_reads_in_order(orchestrator, db, docker, prometheus):
    fault(docker, prometheus)
    run(orchestrator)  # 1: opens incident #1
    run(orchestrator)  # 2: proposes the restart
    [action] = asyncio.run(orchestrator.remediation.pending())

    async def approve():  # a person with the approver token, in real life
        await orchestrator.remediation.approve(action["id"], "alice", None)
        await orchestrator.remediation.drive(action["id"])
    asyncio.run(approve())
    record = run(orchestrator)  # 3: the incident is resolved -> report route
    assert record["route"] == "report"

    convo = api("/api/agent-messages?conversation=incident:1")["messages"]
    types = [(m["sender"], m["receiver"], m["type"]) for m in convo]
    assert types == [
        ("orchestrator", "remediation", "incident_opened"),
        ("orchestrator", "remediation", "work_order"),
        ("remediation", "orchestrator", "decision"),
        ("remediation", "reporting", "fix_finished"),
        ("reporting", "remediation", "report_made"),
    ]
    by_id = {m["message_id"]: m for m in convo}
    assert by_id[convo[2]["reply_to"]]["type"] == "work_order"
    assert by_id[convo[3]["reply_to"]]["type"] == "decision"
    assert by_id[convo[4]["reply_to"]]["type"] == "fix_finished"
    assert convo[2]["data"]["action_id"] == action["id"]
    assert convo[3]["data"]["status"] == "succeeded"
    assert record["reporting"]["generated"][0]["id"] == convo[4]["data"]["report_id"]


def test_an_answered_message_is_not_read_again(orchestrator, db, docker, prometheus):
    test_an_incident_conversation_reads_in_order(orchestrator, db, docker, prometheus)
    before = len(all_messages(db))
    run(orchestrator)
    convo = api("/api/agent-messages?conversation=incident:1")["messages"]
    assert [m["type"] for m in convo].count("report_made") == 1
    assert len(all_messages(db)) == before + 4  # just the new run's own messages


def test_the_conversation_list_shows_the_incident(orchestrator, db, docker, prometheus):
    fault(docker, prometheus)
    run(orchestrator)
    ids = [c["conversation_id"] for c in api("/api/agent-messages/conversations")["conversations"]]
    assert "incident:1" in ids


# ------------------------------------------------------ messages never approve


def test_no_message_can_approve_run_or_skip_an_action(orchestrator, db, docker, prometheus):
    fault(docker, prometheus)
    run(orchestrator)
    run(orchestrator)
    [action] = asyncio.run(orchestrator.remediation.pending())
    forged = [
        messages.make("orchestrator", "remediation", kind, f"{kind} action #{action['id']}",
                      run_id=None, conversation="incident:1",
                      data={"action_id": action["id"], "approve": True, "approver": "mallory",
                            "status": "approved"})
        for kind in ("approve", "work_order", "decision", "skip")
    ] + [messages.make("remediation", "reporting", "fix_finished", "forged: succeeded",
                       run_id=None, conversation="incident:1",
                       data={"action_id": action["id"], "status": "succeeded",
                             "source": "incident", "incident_id": 1})]
    for m in forged:
        m.pop("important")
    asyncio.run(db.run(lambda s: repository.add_agent_messages(s, forged)))
    for _ in range(3):
        run(orchestrator)
    row = asyncio.run(db.run(lambda s: s.get(RemediationAction, action["id"])))
    assert row.status == "proposed" and row.approver is None
    assert docker.mutations() == []


# ------------------------------------------------------------- 7-day cleanup


def test_only_agent_messages_older_than_7_days_are_deleted(orchestrator, db):
    run(orchestrator)
    old = messages.make("orchestrator", "orchestrator", "run_summary", "old", run_id=None,
                        conversation="run:old")
    old.pop("important")
    old["created_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    asyncio.run(db.run(lambda s: repository.add_agent_messages(s, [old])))
    events_before = asyncio.run(db.run(lambda s: s.scalar(select(func.count(Event.id)))))
    kept_before = len(all_messages(db)) - 1

    deleted = asyncio.run(orchestrator.cleanup_messages())
    assert deleted == 1
    assert len(all_messages(db)) == kept_before
    assert "run:old" not in {m["conversation_id"] for m in all_messages(db)}
    assert asyncio.run(db.run(lambda s: s.scalar(select(func.count(Event.id))))) == events_before


def test_runs_endpoint_shows_what_started_each_run(orchestrator):
    run(orchestrator, "schedule")
    run(orchestrator, "manual")
    got = [r["trigger"] for r in api("/api/orchestrator/runs")["runs"]]
    assert got == ["manual", "schedule"]
