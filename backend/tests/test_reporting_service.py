"""Phase 6: making reports - duplicates, triggers, retries and failures.

SIMULATED DATA: report_data.py and the fake Prometheus.
"""

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.agents.reporting_agent import ReportingAgent
from app.db import AgentAction, DatabaseError, Incident, MetricsSnapshot, Report
from app.db import repository
from app.reporting import builder, service as service_module

from .conftest import make_reporting
from .fakes import unreachable_postgres
from .report_data import DAY, NOW, at, seed

UTC = timezone.utc


class Clock:
    """A clock the test moves by hand."""

    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def reports(db) -> list[Report]:
    return asyncio.run(db.run(lambda s: list(s.scalars(select(Report).order_by(Report.id)))))


def request(svc, *args, **kwargs):
    return asyncio.run(svc.request(*args, **kwargs))


@pytest.fixture
def seeded(db):
    asyncio.run(seed(db))
    return db


# --- duplicates -----------------------------------------------------------------


def test_the_same_finished_day_is_never_reported_twice(seeded):
    svc = make_reporting(seeded, clock=Clock(NOW))
    first = request(svc, "daily", day=DAY.date())
    second = request(svc, "daily", day=DAY.date())
    assert first["duplicate"] is False and first["report"]["status"] == "ready"
    assert second["duplicate"] is True and second["report"]["id"] == first["report"]["id"]
    assert len(reports(seeded)) == 1


def test_simultaneous_requests_make_one_report(seeded):
    svc = make_reporting(seeded, clock=Clock(NOW))

    async def both():
        return await asyncio.gather(svc.request("daily", day=DAY.date()),
                                    svc.request("daily", day=DAY.date()))

    results = asyncio.run(both())
    assert sorted(r["duplicate"] for r in results) == [False, True]
    assert len(reports(seeded)) == 1


def test_the_database_itself_refuses_a_second_row_with_the_same_key(seeded):
    """Two BACKENDS racing: the in-process lock cannot help, the unique index does."""
    fields = {"report_type": "daily", "timezone": "UTC", "trigger": "manual",
              "dedup_key": "daily:x", "title": "t"}
    asyncio.run(seeded.run(lambda s: repository.create_report(s, fields, NOW)))
    with pytest.raises(DatabaseError) as err:
        asyncio.run(seeded.run(lambda s: repository.create_report(s, fields, NOW)))
    assert err.value.code == "conflict"


def test_losing_the_race_returns_the_winners_report(seeded, monkeypatch):
    svc = make_reporting(seeded, clock=Clock(NOW))
    winner = request(svc, "daily", day=DAY.date())["report"]
    # Pretend the lookup ran just BEFORE the other backend saved its row.
    real = repository.get_report_by_key
    calls = []
    monkeypatch.setattr(repository, "get_report_by_key",
                        lambda s, key: (calls.append(key), None if len(calls) == 1
                                        else real(s, key))[1])
    again = request(svc, "daily", day=DAY.date())
    assert again["duplicate"] is True and again["report"]["id"] == winner["id"]
    assert len(reports(seeded)) == 1


def test_a_period_still_in_progress_can_be_generated_again(seeded):
    svc = make_reporting(seeded, clock=Clock(NOW))
    today = NOW.date()
    a, b = request(svc, "daily", day=today), request(svc, "daily", day=today)
    assert a["duplicate"] is b["duplicate"] is False
    assert a["report"]["dedup_key"] is None and a["report"]["data"]["period"]["partial"] is True
    assert len(reports(seeded)) == 2


# --- failures ---------------------------------------------------------------------


def test_a_report_that_fails_is_saved_as_failed_with_the_error(seeded, monkeypatch):
    svc = make_reporting(seeded, clock=Clock(NOW))
    monkeypatch.setattr(builder, "build_period_report",
                        lambda *a, **k: (_ for _ in ()).throw(ValueError("SIMULATED bug")))
    row = request(svc, "daily", day=DAY.date())["report"]
    assert row["status"] == "failed" and row["error"] == "ValueError: SIMULATED bug"
    assert row["data"] is None
    monkeypatch.undo()
    # Asking again retries THE SAME row, which then succeeds.
    retry = request(svc, "daily", day=DAY.date())
    assert retry["duplicate"] is False and retry["report"]["status"] == "ready"
    assert [r.id for r in reports(seeded)] == [row["id"]]


def test_a_report_cut_off_by_a_restart_is_marked_failed(seeded):
    svc = make_reporting(seeded, clock=Clock(NOW))
    fields = {"report_type": "daily", "timezone": "UTC", "trigger": "schedule",
              "dedup_key": "daily:old", "title": "cut off"}
    row = asyncio.run(seeded.run(lambda s: repository.create_report(s, fields, NOW)))

    def backdate(s):
        s.get(Report, row["id"]).created_at = NOW - timedelta(minutes=10)
    asyncio.run(seeded.run(backdate))
    asyncio.run(svc.generate_due())
    [stale] = [r for r in reports(seeded) if r.id == row["id"]]
    assert stale.status == "failed" and "backend stopped" in stale.error


def test_database_down_is_a_clear_error_not_a_crash():
    svc = make_reporting(unreachable_postgres(), clock=Clock(NOW))
    with pytest.raises(DatabaseError) as err:
        request(svc, "daily", day=DAY.date())
    assert err.value.code == "database_unreachable"
    with pytest.raises(DatabaseError):
        asyncio.run(svc.generate_due())


def test_the_reporting_node_never_raises_even_with_the_database_down():
    agent = ReportingAgent(make_reporting(unreachable_postgres(), clock=Clock(NOW)))
    out = asyncio.run(agent.run({}))
    [call] = out["agent_calls"]
    assert call["status"] == "failed" and "Cannot use the database" in call["details"]["error"]
    assert out["notes"][0]["level"] == "warning" and "carry on" in out["notes"][0]["message"]


def test_the_ticker_keeps_going_while_the_database_is_down(monkeypatch):
    monkeypatch.setattr(service_module, "TICK_SECONDS", 0.01)
    svc = make_reporting(unreachable_postgres(), clock=Clock(NOW))

    async def run_briefly():
        svc.start()
        await asyncio.sleep(0.3)
        alive = not svc._loop_task.done()
        await svc.stop()
        return alive

    assert asyncio.run(run_briefly()) is True


# --- automatic triggers -----------------------------------------------------------


def test_a_resolved_incident_gets_its_report_once(seeded):
    clock = Clock(at(11))  # just after incident #1 resolved at 10:10:30
    svc = make_reporting(seeded, clock=clock)
    made = asyncio.run(svc.generate_due())
    # By 11:00: #1 (10:10:30) and #9 (01:00) are resolved. #2 resolves at
    # 12:30 and #4 the next day, so they are not due yet; #3 is still open.
    assert sorted(r["incident_id"] for r in made) == [1, 9]
    assert {r["trigger"] for r in made} == {"incident_resolved"}
    assert asyncio.run(svc.generate_due()) == []  # nothing new the second time
    clock.now = at(13)  # #2 has resolved by now (12:30)
    assert [r["incident_id"] for r in asyncio.run(svc.generate_due())] == [2]


def test_the_automatic_report_waits_until_the_fix_has_finished(seeded):
    """Found in Phase 7, on the running stack: the incident resolved 4 s after the
    restart, the report was made 13 s later, and the fix (still being verified)
    stayed "running" with no result in that report for ever. Now the report
    waits for the action to finish, and shows how it really ended."""
    def set_status(status, **fields):
        def work(s):
            action = s.get(repository.RemediationAction, 1)  # the fix for incident #1
            action.status = status
            for name, value in fields.items():
                setattr(action, name, value)
        asyncio.run(seeded.run(work))

    set_status("running", finished_at=None)
    clock = Clock(at(11))  # incident #1 resolved at 10:10:30
    # Phase 14 added a wait limit (20 minutes by default); this test is about
    # the wait itself, so its clock, 50 minutes later, needs a longer one.
    svc = make_reporting(seeded, clock=clock, fix_wait_minutes=120)
    made = asyncio.run(svc.generate_due())
    assert 1 not in [r["incident_id"] for r in made]  # not yet: its fix is running

    set_status("succeeded", finished_at=at(11, 0, 30))
    clock.now = at(11, 1)
    made = asyncio.run(svc.generate_due())
    assert [r["incident_id"] for r in made] == [1]
    report = asyncio.run(svc.get(made[0]["id"]))
    assert [a["status"] for a in report["data"]["remediation"]] == ["succeeded"]


def test_old_incidents_are_not_reported_automatically(seeded):
    svc = make_reporting(seeded, clock=Clock(NOW + timedelta(days=5)))
    assert asyncio.run(svc.generate_due()) == []
    # ...but can still be asked for.
    assert request(svc, "incident", incident_id=1)["report"]["status"] == "ready"


def test_the_daily_summary_is_made_once_after_the_daily_time(seeded):
    clock = Clock(datetime(2026, 12, 22, 0, 1, tzinfo=UTC))
    svc = make_reporting(seeded, clock=clock, daily_enabled=True, daily_at="00:05",
                         incident_auto=False)
    assert asyncio.run(svc.generate_due()) == []  # 00:01: not yet
    clock.now = datetime(2026, 12, 22, 0, 6, tzinfo=UTC)
    [daily] = asyncio.run(svc.generate_due())
    assert daily["type"] == "daily" and daily["trigger"] == "schedule"
    assert daily["period_start"] == DAY.isoformat()
    assert asyncio.run(svc.generate_due()) == []  # never twice


def test_a_failed_automatic_report_waits_before_it_is_retried(seeded, monkeypatch):
    clock = Clock(datetime(2026, 12, 22, 0, 6, tzinfo=UTC))
    svc = make_reporting(seeded, clock=clock, daily_enabled=True, incident_auto=False)
    monkeypatch.setattr(builder, "build_period_report",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("SIMULATED")))
    [failed] = asyncio.run(svc.generate_due())
    assert failed["status"] == "failed"
    monkeypatch.undo()
    clock.now += timedelta(minutes=1)
    assert asyncio.run(svc.generate_due()) == []  # too soon to retry
    clock.now += timedelta(minutes=10)
    [retried] = asyncio.run(svc.generate_due())
    assert retried["id"] == failed["id"] and retried["status"] == "ready"


# --- inside the orchestrator --------------------------------------------------------


def run(orchestrator):
    return asyncio.run(orchestrator.run_once("manual"))


def test_the_report_node_reports_an_incident_after_it_is_resolved(orchestrator, prometheus, db):
    prometheus.memory = 85  # a WARNING: the route stays "report"
    assert run(orchestrator)["path"][4] == "report"
    prometheus.memory = 20
    run(orchestrator)  # resolves it; saved by "log", after the report node
    record = run(orchestrator)  # the next run's report node finds it
    assert record["status"] == "completed" and record["path"][4] == "report"
    [made] = record["reporting"]["generated"]
    assert made["type"] == "incident" and made["status"] == "ready"
    assert run(orchestrator)["reporting"]["generated"] == []  # not again


def test_a_failing_report_never_stops_monitoring(orchestrator, db, monkeypatch):
    async def broken():
        raise RuntimeError("SIMULATED reporting bug")
    monkeypatch.setattr(orchestrator.reporting, "generate_due", broken)
    record = run(orchestrator)
    assert record["status"] == "completed"
    assert record["path"] == ["monitor", "analyze", "predict", "route", "report", "log"]
    snapshots = asyncio.run(db.run(lambda s: list(s.scalars(select(MetricsSnapshot)))))
    assert len(snapshots) == 1  # the reading was still saved
    calls = asyncio.run(db.run(lambda s: [(a.agent_name, a.status) for a in
                                          s.scalars(select(AgentAction))]))
    assert ("report", "failed") in calls and ("predict", "completed") in calls


def test_intent_report_runs_the_reporting_agent(orchestrator):
    record = asyncio.run(orchestrator.run_once("manual", "report"))
    assert record["route"] == "report" and "report" in record["path"]
