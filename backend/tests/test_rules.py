"""Routing and incident rules. Pure functions: no database, no network."""

import pytest

from app.orchestrator.rules import (
    INTENT_ROUTES,
    choose_route,
    classify,
    plan_incidents,
    plan_predicted_incidents,
)

OK = {"cpu_percent": 10, "memory_percent": 20, "disk_percent": 30}


def incident(metric="cpu", severity="critical", value=90, id=1):
    return {"id": id, "metric": metric, "severity": severity, "value": value, "threshold": 85}


@pytest.mark.parametrize(
    "value, expected",
    [(None, None), (0, "ok"), (69.9, "ok"), (70, "warning"), (84.9, "warning"),
     (85, "critical"), (100, "critical")],
)
def test_classify_cpu(value, expected):
    assert classify("cpu", value) == expected


def test_memory_and_disk_use_their_own_limits():
    assert classify("memory", 85) == "warning"  # would be critical for CPU
    assert classify("disk", 90) == "critical"


# --- plan_incidents ----------------------------------------------------------


def test_healthy_metrics_change_nothing():
    plan = plan_incidents(OK, [])
    assert plan == {"open": [], "update": [], "resolve": [], "active": []}


def test_crossing_a_limit_opens_an_incident():
    plan = plan_incidents({**OK, "cpu_percent": 92}, [])
    assert [(i["metric"], i["severity"]) for i in plan["open"]] == [("cpu", "critical")]
    assert plan["open"][0]["threshold"] == 85
    assert plan["active"] == plan["open"]


def test_same_problem_does_not_open_a_second_incident():
    plan = plan_incidents({**OK, "cpu_percent": 92}, [incident(value=92)])
    assert plan["open"] == []
    assert len(plan["active"]) == 1


def test_warning_escalates_to_critical():
    plan = plan_incidents({**OK, "cpu_percent": 90}, [incident(severity="warning", value=75)])
    assert plan["update"][0]["severity"] == "critical"


def test_recovery_resolves_the_incident():
    plan = plan_incidents(OK, [incident()])
    assert [i["id"] for i in plan["resolve"]] == [1]
    assert plan["active"] == []


def test_critical_dropping_to_warning_stays_open_and_critical():
    plan = plan_incidents({**OK, "cpu_percent": 75}, [incident(value=90)])
    assert plan["resolve"] == []
    assert plan["active"][0]["severity"] == "critical"


def test_missing_reading_never_resolves_an_incident():
    plan = plan_incidents({**OK, "cpu_percent": None}, [incident()])
    assert plan["resolve"] == []
    assert len(plan["active"]) == 1


# --- choose_route ------------------------------------------------------------


def test_critical_incident_routes_to_remediation():
    route, reason = choose_route(True, [incident()], None)
    assert route == "remediate" and "cpu" in reason


def test_warning_incident_alone_routes_to_report():
    # Until Phase 3 this went to "predict". The predictive agent now runs on
    # every cycle, so there is nothing to route to it.
    route, reason = choose_route(True, [incident(severity="warning")], None)
    assert route == "report" and "Warning level" in reason


def test_healthy_routes_to_report():
    assert choose_route(True, [], None)[0] == "report"


def test_manual_intent_is_followed_when_nothing_is_critical():
    assert choose_route(True, [], "deploy")[0] == "deploy"
    assert choose_route(True, [incident(severity="warning")], "report")[0] == "report"


def test_predict_is_no_longer_a_route():
    # It runs on every cycle instead, so asking for it is meaningless.
    assert "predict" not in INTENT_ROUTES
    assert choose_route(True, [], "predict")[0] == "report"


def test_critical_incident_beats_manual_intent():
    assert choose_route(True, [incident()], "deploy")[0] == "remediate"


def test_unknown_intent_is_ignored():
    assert choose_route(True, [], "format-disk")[0] == "report"


def test_monitoring_failure_routes_to_report_even_with_old_incidents():
    route, reason = choose_route(False, [incident()], None)
    assert route == "report" and "failed" in reason
