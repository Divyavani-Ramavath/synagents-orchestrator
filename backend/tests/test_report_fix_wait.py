"""Phase 14, part A: the automatic incident report shows the FINAL result of the fix.

Found on the running stack in Phase 13: report #125 said "Remediation: #62
running", although #62 succeeded 21 seconds later. The incident had resolved
while the restart was still being verified, and the Phase 11 message path
("incident_resolved" -> Reporting Agent) made the report at once; only the
Phase 7 ticker waited for the fix. Both paths now wait, for at most
`fix_wait_minutes` after the incident resolved, and a report made after that
says the result is not known yet.

SIMULATED DATA: the hand-made day in report_data.py (incident #1 resolved at
10:10:30, its fix is remediation action #1) and the fakes in fakes.py.
"""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import config
from app.db import RemediationAction, Report, repository
from app.reporting import service as service_module

from .conftest import make_reporting
from .report_data import at, seed

RESOLVED = at(10, 10, 30)  # incident #1


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def seeded(db):
    asyncio.run(seed(db))
    return db


def set_fix(db, status, **fields):
    def work(s):
        action = s.get(RemediationAction, 1)
        action.status = status
        for name, value in fields.items():
            setattr(action, name, value)
    asyncio.run(db.run(work))


def reports_for(db, incident_id=1) -> list[Report]:
    return asyncio.run(db.run(lambda s: list(s.scalars(
        select(Report).where(Report.incident_id == incident_id).order_by(Report.id)))))


def auto_request(svc):
    """What the Reporting Agent does when it reads an "incident_resolved" message."""
    return asyncio.run(svc.request("incident", incident_id=1, trigger="incident_resolved"))


# ----------------------------------------------------------- the bug of #125


def test_the_message_path_waits_while_the_fix_is_being_verified(seeded):
    set_fix(seeded, "running", finished_at=None)
    svc = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(seconds=4)))
    result = auto_request(svc)
    assert result["report"] is None and result["duplicate"] is False
    assert result["waiting"] == [{"id": 1, "status": "running"}]
    assert reports_for(seeded) == []  # nothing was written

    set_fix(seeded, "succeeded", finished_at=RESOLVED + timedelta(seconds=25))
    svc.clock.now = RESOLVED + timedelta(seconds=30)
    result = auto_request(svc)
    report = result["report"]
    assert result["duplicate"] is False and report["status"] == "ready"
    assert [a["status"] for a in report["data"]["remediation"]] == ["succeeded"]
    assert "#1 succeeded." in report["summary"] and "not known" not in report["summary"]


@pytest.mark.parametrize("status", ["proposed", "approved", "running"])
def test_every_unfinished_status_is_waited_for(seeded, status):
    set_fix(seeded, status, finished_at=None)
    svc = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(minutes=1)))
    assert auto_request(svc)["waiting"] == [{"id": 1, "status": status}]
    assert 1 not in [r["incident_id"] for r in asyncio.run(svc.generate_due())]


@pytest.mark.parametrize("status", ["succeeded", "failed", "not_needed", "rejected", "expired"])
def test_a_finished_fix_is_not_waited_for(seeded, status):
    set_fix(seeded, status)
    svc = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(minutes=1)))
    report = auto_request(svc)["report"]
    assert report["status"] == "ready"
    assert [a["status"] for a in report["data"]["remediation"]] == [status]


# --------------------------------------------------------------- the time limit


def test_after_the_limit_the_report_says_the_result_is_not_known_yet(seeded):
    set_fix(seeded, "running", finished_at=None)
    clock = Clock(RESOLVED + timedelta(minutes=19))
    svc = make_reporting(seeded, clock=clock, fix_wait_minutes=20)
    assert 1 not in [r["incident_id"] for r in asyncio.run(svc.generate_due())]

    clock.now = RESOLVED + timedelta(minutes=21)
    [made] = [r for r in asyncio.run(svc.generate_due()) if r["incident_id"] == 1]
    report = asyncio.run(svc.get(made["id"]))
    assert "#1 running (result not known yet)" in report["summary"]
    last = [e["text"] for e in report["data"]["timeline"] if e["stage"] == "verification"]
    assert any(t.startswith("Result not known yet: #1 restart_container") for t in last)


def test_the_message_path_uses_the_same_limit(seeded):
    set_fix(seeded, "running", finished_at=None)
    svc = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(minutes=6)),
                         fix_wait_minutes=5)
    report = auto_request(svc)["report"]
    assert "result not known yet" in report["summary"]


def test_the_limit_comes_from_the_settings():
    assert config.REPORT_FIX_WAIT_MINUTES == 20
    svc = service_module.build_from_config(db=None)
    assert svc.settings.fix_wait_minutes == config.REPORT_FIX_WAIT_MINUTES


# ------------------------------------------------- a backend restart in the wait


def test_a_backend_restart_during_the_wait_changes_nothing(seeded):
    """Nothing about the wait is kept in memory: a NEW service (a restarted
    backend) on the same database decides from the rows alone."""
    set_fix(seeded, "running", finished_at=None)
    before = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(seconds=10)))
    assert 1 not in [r["incident_id"] for r in asyncio.run(before.generate_due())]
    assert auto_request(before)["waiting"]
    del before  # the backend stops here

    after = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(minutes=2)))
    assert 1 not in [r["incident_id"] for r in asyncio.run(after.generate_due())]
    # the restarted remediation service finishes the verification
    set_fix(seeded, "succeeded", finished_at=RESOLVED + timedelta(minutes=2, seconds=30))
    after.clock.now = RESOLVED + timedelta(minutes=3)
    made = [r for r in asyncio.run(after.generate_due()) if r["incident_id"] == 1]
    assert len(made) == 1
    report = asyncio.run(after.get(made[0]["id"]))
    assert [a["status"] for a in report["data"]["remediation"]] == ["succeeded"]
    assert len(reports_for(seeded)) == 1


def test_a_restart_long_after_the_limit_reports_at_once(seeded):
    set_fix(seeded, "running", finished_at=None)
    svc = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(hours=2)))
    made = [r for r in asyncio.run(svc.generate_due()) if r["incident_id"] == 1]
    assert len(made) == 1 and "not known yet" in made[0]["summary"]


# ------------------------------------------- no duplicates, old reports unchanged


def test_an_existing_report_is_never_changed_or_doubled(seeded):
    """A report made before this fix (here: asked for by hand while the fix
    ran) keeps exactly what it said; asking again returns it unchanged."""
    set_fix(seeded, "running", finished_at=None)
    svc = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(seconds=5)))
    old = asyncio.run(svc.request("incident", incident_id=1, trigger="manual"))["report"]
    assert old["status"] == "ready" and "#1 running" in old["summary"]

    set_fix(seeded, "succeeded", finished_at=RESOLVED + timedelta(seconds=30))
    svc.clock.now = RESOLVED + timedelta(minutes=1)
    again = auto_request(svc)
    assert again["duplicate"] is True and again["report"]["id"] == old["id"]
    assert 1 not in [r["incident_id"] for r in asyncio.run(svc.generate_due())]
    [row] = reports_for(seeded)
    assert row.summary == old["summary"] and row.data == old["data"]


def test_a_manual_request_is_never_held_back(seeded):
    set_fix(seeded, "running", finished_at=None)
    svc = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(seconds=5)))
    report = asyncio.run(svc.request("incident", incident_id=1, trigger="manual"))["report"]
    assert report["status"] == "ready" and "result not known yet" in report["summary"]


def test_waiting_and_ticking_together_make_one_report(seeded):
    set_fix(seeded, "succeeded")
    svc = make_reporting(seeded, clock=Clock(RESOLVED + timedelta(seconds=40)))

    async def both():
        return await asyncio.gather(
            svc.request("incident", incident_id=1, trigger="incident_resolved"),
            svc.generate_due())
    asyncio.run(both())
    assert len(reports_for(seeded)) == 1


# ------------------------------------------------- through the orchestrator


APP = "synagents-demo-app"


def test_the_reporting_agent_waits_and_says_so(orchestrator, db, docker, prometheus):
    """The real graph: the incident resolves while its approved restart has not
    finished. The Reporting Agent answers "noted: waits" and makes no report;
    once the fix has finished, the report shows how it ended."""
    docker.add(APP)
    prometheus.containers[APP] = 97.0

    def run():
        async def go():
            record = await orchestrator.run_once("schedule")
            await orchestrator.remediation.wait_idle()
            return record
        return asyncio.run(go())

    run()  # opens incident #1
    run()  # proposes the restart
    [action] = asyncio.run(orchestrator.remediation.pending())
    # A person approved it and it is being verified (set by hand here).
    set_fix(db, "running", approver="alice", finished_at=None)
    prometheus.containers[APP] = 4.0
    run()  # the incident resolves; the "incident_resolved" message is saved
    run()  # the Reporting Agent reads it
    assert reports_for(db) == []
    convo = asyncio.run(db.run(lambda s: repository.conversation_messages(s, "incident:1", 200)))
    [noted] = [m for m in convo if m["type"] == "noted" and m["sender"] == "reporting"]
    assert f"waits for its fix (#{action['id']} running)" in noted["text"]

    set_fix(db, "succeeded", finished_at=RESOLVED)  # the verification passed
    run()
    [report] = reports_for(db)
    assert [a["status"] for a in report.data["remediation"]] == ["succeeded"]
