"""Early warnings for a container whose CPU climbs slowly.

Before this, the Predictive Agent read only the host's metrics, so the demo
app's fault was always noticed after the limit was crossed, never before.
"""

import asyncio

import pytest

from app.agents.monitoring.errors import MonitoringError
from app.db import repository
from app.ml.risk import OPEN_AT, risk_key
from app.orchestrator import rules, service
from app.reporting import queries as report_queries

from .test_demo_app import demo_app  # noqa: F401  (a fixture)

NAME = "synagents-demo-v1"
KEY = risk_key("container_cpu", NAME)


def climb(to: float, step: float = 2.0, count: int = 20) -> list[float]:
    """A steady climb that ends at `to`: `step` points per 15 seconds."""
    return [max(0.0, to - step * (count - 1 - i)) for i in range(count)]


@pytest.fixture
def run(orchestrator, prometheus):
    def _run(value, history=None):
        prometheus.containers[NAME] = value
        prometheus.container_history[NAME] = history or [value] * 20
        record = asyncio.run(orchestrator.run_once("manual"))
        assert record["status"] == "completed", record["error"]
        return record
    return _run


def container_result(record):
    return next(m for m in record["state"]["prediction"]["metrics"]
                if m["metric"] == "container_cpu")


def read(db, fn):
    return asyncio.run(db.run(fn))


def test_a_climbing_container_is_warned_about_before_any_incident(run, db):
    for value in (40.0, 42.0, 44.0):
        record = run(value, climb(value))

    assert record["state"]["active_incidents"] == []  # nothing has failed yet
    (predicted,) = read(db, repository.open_predicted_incidents)
    assert (predicted["metric"], predicted["target"]) == ("container_cpu", NAME)
    # 41 points to go at 8 points a minute.
    assert predicted["predicted_time_to_failure"] == pytest.approx(307.5, abs=5)
    assert NAME in predicted["reason"] and "rising" in predicted["reason"]
    assert NAME in record["route_reason"]


def test_the_warning_leads_to_a_restart_proposal_that_waits_for_a_human(run, db, docker):
    docker.add(NAME)
    for value in (40.0, 42.0, 44.0, 46.0):
        run(value, climb(value))

    (action,) = read(db, repository.pending_remediation_actions)
    assert (action["source"], action["action"], action["target"]) == (
        "predicted", "restart_container", NAME)
    assert action["status"] == "proposed" and not action["read_only"]
    # Lower than the reading at the time, so passing it proves something changed.
    assert action["recover_below"] < 46
    assert "46.0%" in action["reason"]


@pytest.mark.parametrize("value", [1.0, 65.0, 80.0])
def test_a_steady_container_is_never_predicted_to_fail(run, db, value):
    """65% of the limit scores over 70 for being close, but it is not climbing."""
    for _ in range(5):
        run(value)
    assert read(db, repository.open_predicted_incidents) == []


def test_a_container_that_already_failed_gets_no_prediction_on_top(run, db):
    for _ in range(5):
        run(99.0, [1.0] * 8 + [99.0] * 12)
    assert read(db, repository.open_predicted_incidents) == []
    assert len(read(db, repository.open_incidents)) == 1


def test_a_prediction_closes_once_its_container_is_gone(run, db, prometheus, orchestrator):
    """Otherwise a version that was replaced would block deployments for ever."""
    for value in (40.0, 42.0, 44.0):
        run(value, climb(value))
    prometheus.containers.clear()
    asyncio.run(orchestrator.run_once("manual"))
    assert len(read(db, repository.open_predicted_incidents)) == 1  # may be a restart
    asyncio.run(orchestrator.run_once("manual"))
    asyncio.run(orchestrator.run_once("manual"))
    assert read(db, repository.open_predicted_incidents) == []


def test_two_containers_are_scored_separately(run, prometheus):
    prometheus.containers["synagents-demo-v2"] = 2.0
    metrics = run(40.0, climb(40.0))["state"]["prediction"]["metrics"]
    risks = {m["target"]: m["risk"] for m in metrics if m["target"]}
    assert risks[NAME] >= OPEN_AT > risks["synagents-demo-v2"]


def test_stored_risks_are_kept_apart_by_container_and_by_run(run, db):
    run(10.0)
    run(40.0, climb(40.0))
    run(42.5, climb(42.5))
    risks = read(db, lambda s: repository.recent_risks(s, 2))
    assert len(risks[KEY]) == 2 and min(risks[KEY]) >= OPEN_AT  # the first run is not in it
    assert len(risks["cpu"]) == 2


def test_the_report_matches_a_warning_to_its_own_container_only(run, db):
    from datetime import timedelta

    from app.db.models import utcnow

    for value in (40.0, 42.0, 44.0):
        run(value, climb(value))
    later, window = utcnow() + timedelta(minutes=5), timedelta(minutes=60)

    def before(target):
        return read(db, lambda s: report_queries.predicted_before(
            s, "container_cpu", target, later, window))

    assert len(before(NAME)) == 1
    assert before("synagents-demo-v2") == []


# --- the next run comes sooner when there is something new to act on -----------


@pytest.mark.parametrize("record, expected", [
    ({"saved": {"incidents_opened": 1}, "route": "remediate"}, service.FOLLOW_UP_SECONDS),
    ({"saved": {"predicted_opened": 1}, "route": "remediate"}, service.FOLLOW_UP_SECONDS),
    ({"saved": {"incidents_opened": 1}, "route": "report"}, 15),  # only a warning
    ({"saved": {"incidents_opened": 0}, "route": "remediate"}, 15),
    ({"saved": None, "route": None}, 15),  # the run failed
    (None, 15),  # skipped: a manual run was going
])
def test_when_the_next_run_starts(orchestrator, record, expected):
    assert orchestrator._seconds_to_next_run(record) == expected


# --- the SIMULATED slow fault in the demo app -----------------------------------


def test_the_slow_fault_climbs_in_a_straight_line_to_the_limit(demo_app):  # noqa: F811
    ramp = demo_app.FAULT_RAMP_SECONDS
    assert demo_app.slow_share(0) == demo_app.SLOW_START_SHARE
    middle = (demo_app.slow_share(0) + demo_app.slow_share(ramp)) / 2
    assert demo_app.slow_share(ramp / 2) == pytest.approx(middle)
    assert demo_app.slow_share(ramp) == demo_app.slow_share(ramp * 5) == 1.0
    # It reaches the 85% limit well before the fault stops by itself.
    assert ramp < demo_app.FAULT_MAX_SECONDS
