"""Risk scoring and the predicted-incident rules (Phase 3).

SIMULATED DATA: the readings here are made up, so that each part of the score
can be checked against a number worked out by hand.
"""

import pytest

from app.ml.forecast import Trend
from app.ml.risk import (
    CRITICAL_AT,
    OPEN_AT,
    RESOLVE_BELOW,
    anomaly_score,
    deviation_score,
    metric_risk,
    overall_risk,
    proximity_score,
    urgency_score,
)
from app.ml.risk import RUNS_TO_CONFIRM
from app.orchestrator.rules import plan_predicted_incidents


def trend(metric="cpu", threshold=85.0, slope=None, minutes=None, over=False, r2=1.0):
    """A ready-made Trend, so the risk tests do not depend on the line fitting."""
    return Trend(
        metric=metric, slope_per_minute=slope, r_squared=r2,
        fit_quality="strong" if r2 >= 0.7 else "weak", fitted_value=None,
        threshold=threshold, minutes_to_threshold=minutes, already_over=over, points_used=30,
    )


# --- the three signals -------------------------------------------------------


@pytest.mark.parametrize(
    "value, threshold, expected",
    [(0, 85, 0), (42.5, 85, 50), (85, 85, 100), (99, 85, 100), (None, 85, None), (50, None, None)],
)
def test_proximity_is_the_share_of_the_limit_used(value, threshold, expected):
    assert proximity_score(value, threshold) == expected


def test_urgency_is_highest_when_the_limit_is_already_crossed():
    assert urgency_score(trend(over=True)) == 100.0


def test_urgency_falls_off_towards_a_day_away():
    assert urgency_score(trend(minutes=0)) == 100.0
    assert urgency_score(trend(minutes=720)) == pytest.approx(50.0)  # 12 hours
    assert urgency_score(trend(minutes=1440)) == 0.0  # 24 hours
    assert urgency_score(trend(minutes=5000)) == 0.0


def test_a_metric_not_heading_for_its_limit_has_no_urgency():
    assert urgency_score(trend(minutes=None)) == 0.0


def test_a_metric_without_a_limit_has_no_urgency_score():
    assert urgency_score(trend(threshold=None)) is None


def test_deviation_counts_standard_deviations_from_the_recent_average():
    score, z = deviation_score("cpu", value=30.0, mean=10.0, std=5.0)
    assert z == pytest.approx(4.0)
    assert score == 100.0  # 25 points per standard deviation, capped at 100
    score, z = deviation_score("cpu", value=15.0, mean=10.0, std=5.0)
    assert (score, z) == (25.0, 1.0)


def test_a_dead_steady_metric_does_not_panic_over_a_tiny_wobble():
    """Without a floor on the spread, 10.1 against 10.0 would score 100."""
    score, _ = deviation_score("cpu", value=10.1, mean=10.0, std=0.000001)
    assert score < 10


def test_deviation_needs_a_reading_and_a_history():
    assert deviation_score("cpu", None, 10.0, 5.0) == (None, None)
    assert deviation_score("cpu", 10.0, None, None) == (None, None)


def test_a_normal_reading_gets_no_anomaly_risk():
    """A calm system must not carry a permanent background risk."""
    assert anomaly_score(is_anomaly=False, decision_value=0.2) == 0.0


def test_a_flagged_reading_scores_by_how_far_outside_it_is():
    assert anomaly_score(True, -0.05) == pytest.approx(60.0)
    assert anomaly_score(True, -0.5) == 100.0


# --- combining them ----------------------------------------------------------


def test_the_worst_signal_decides_the_score():
    # Low proximity (24% of the limit) but the trend arrives in 1 hour.
    result = metric_risk("cpu", 20.0, trend(minutes=60), mean=20.0, std=1.0)
    assert result["components"]["proximity"] == pytest.approx(23.5, abs=0.1)
    assert result["components"]["urgency"] == pytest.approx(95.8, abs=0.1)
    assert result["risk"] == result["components"]["urgency"]
    assert result["driver"] == "urgency"


def test_a_quiet_metric_scores_low_and_says_it_is_normal():
    result = metric_risk("cpu", 10.0, trend(minutes=None), mean=10.0, std=1.0)
    assert result["risk"] < OPEN_AT
    assert result["level"] == "normal"
    assert "normal" in result["reason"]


def test_a_metric_over_its_limit_is_critical_and_says_so_plainly():
    result = metric_risk("disk", 95.0, trend("disk", 90.0, over=True))
    assert result["risk"] == 100.0
    assert result["level"] == "critical"
    assert "already past" in result["reason"]


def test_the_reason_for_a_rising_metric_names_the_time_and_speed():
    result = metric_risk("memory", 80.0, trend("memory", 90.0, slope=0.5, minutes=20))
    assert "about 20 minutes" in result["reason"]
    assert "+0.50" in result["reason"]
    assert result["predicted_time_to_failure_seconds"] == 1200


def test_a_metric_with_no_reading_is_not_scored_as_safe():
    result = metric_risk("cpu", None, trend(threshold=None))
    assert result["driver"] is None and result["scored"] is False
    assert "has no reading" in result["reason"]


def test_a_reading_that_cannot_be_judged_yet_says_so_not_that_it_is_missing():
    """Network and load have no limit, so they need history to be scored."""
    result = metric_risk("network", 1500.0, trend("network", threshold=None))
    assert result["scored"] is False
    assert result["risk"] == 0.0
    assert "not yet enough stored history" in result["reason"]
    assert "no reading" not in result["reason"]


def test_a_scored_metric_is_marked_as_scored():
    assert metric_risk("cpu", 10.0, trend(minutes=None))["scored"] is True


def test_overall_takes_the_worst_metric():
    metrics = [
        metric_risk("cpu", 10.0, trend(minutes=None)),
        metric_risk("disk", 95.0, trend("disk", 90.0, over=True)),
    ]
    overall = overall_risk(metrics, anomaly=0.0, anomaly_available=True)
    assert overall["risk"] == 100.0
    assert overall["worst_metric"] == "disk"


def test_overall_reports_an_unusual_combination_even_when_each_metric_is_calm():
    metrics = [metric_risk("cpu", 10.0, trend(minutes=None))]
    overall = overall_risk(metrics, anomaly=75.0, anomaly_available=True)
    assert overall["risk"] == 75.0
    assert "combination" in overall["reason"]


def test_overall_ignores_the_anomaly_score_when_no_model_is_loaded():
    metrics = [metric_risk("cpu", 10.0, trend(minutes=None))]
    overall = overall_risk(metrics, anomaly=90.0, anomaly_available=False)
    assert overall["anomaly_score"] is None
    assert overall["risk"] < OPEN_AT


# --- predicted incidents: opening, updating and closing ----------------------


def prediction(risks: dict[str, float], version="v1"):
    """A prediction object with the given risk per metric."""
    return {
        "model_version": version,
        "metrics": [
            {"metric": metric, "risk": risk, "reason": f"{metric} reason",
             "predicted_time_to_failure_seconds": 600, "driver": "urgency"}
            for metric, risk in risks.items()
        ],
    }


def confirming(risk: float, metric="cpu"):
    """Previous runs that all agree, so a change is allowed to happen."""
    return {metric: [risk] * (RUNS_TO_CONFIRM - 1)}


def test_a_high_risk_opens_a_predicted_incident():
    plan = plan_predicted_incidents(prediction({"cpu": 90.0}), [], confirming(90.0))
    assert [p["metric"] for p in plan["open"]] == ["cpu"]
    assert plan["open"][0]["severity"] == "critical"  # 90 >= CRITICAL_AT
    assert plan["active"] == plan["open"]


def test_a_risk_below_the_opening_level_does_nothing():
    plan = plan_predicted_incidents(
        prediction({"cpu": OPEN_AT - 1}), [], confirming(OPEN_AT - 1)
    )
    assert plan["open"] == [] and plan["active"] == []


def test_a_risk_between_the_two_levels_keeps_an_open_prediction_open():
    """The gap between opening and closing stops it flapping every run."""
    existing = [{"id": 1, "metric": "cpu", "risk": 90.0, "severity": "critical"}]
    between = (OPEN_AT + RESOLVE_BELOW) / 2
    plan = plan_predicted_incidents(prediction({"cpu": between}), existing, confirming(between))
    assert plan["resolve"] == []
    assert [p["id"] for p in plan["update"]] == [1]
    assert plan["update"][0]["severity"] == "warning"  # it improved


def test_a_risk_below_the_closing_level_resolves_it():
    existing = [{"id": 1, "metric": "cpu", "risk": 90.0, "severity": "critical"}]
    plan = plan_predicted_incidents(
        prediction({"cpu": RESOLVE_BELOW - 1}), existing, confirming(RESOLVE_BELOW - 1)
    )
    assert [p["id"] for p in plan["resolve"]] == [1]
    assert plan["active"] == []


def test_no_prediction_leaves_open_predictions_alone():
    """A missing score is not evidence that the risk has gone away."""
    existing = [{"id": 1, "metric": "cpu", "risk": 90.0, "severity": "critical"}]
    plan = plan_predicted_incidents(None, existing)
    assert plan["resolve"] == [] and plan["open"] == []
    assert plan["active"] == existing


def test_severity_follows_the_risk():
    critical = plan_predicted_incidents(
        prediction({"cpu": CRITICAL_AT}), [], confirming(CRITICAL_AT)
    )
    assert critical["open"][0]["severity"] == "critical"
    warning = plan_predicted_incidents(prediction({"cpu": OPEN_AT}), [], confirming(OPEN_AT))
    assert warning["open"][0]["severity"] == "warning"


# --- the confirmation delay --------------------------------------------------


def test_a_single_high_reading_does_not_open_anything():
    """One spike is not a prediction. This is what stopped the real flapping."""
    plan = plan_predicted_incidents(prediction({"cpu": 95.0}), [], {"cpu": [5.0, 5.0]})
    assert plan["open"] == [] and plan["active"] == []


def test_opening_needs_every_confirming_run_to_agree():
    # One of the previous runs was calm, so it is still not confirmed.
    previous = [95.0] * (RUNS_TO_CONFIRM - 1)
    previous[-1] = 10.0
    assert plan_predicted_incidents(prediction({"cpu": 95.0}), [], {"cpu": previous})["open"] == []


def test_nothing_opens_before_there_is_any_history():
    """On a fresh database there is nothing to confirm against."""
    plan = plan_predicted_incidents(prediction({"cpu": 95.0}), [], {})
    assert plan["open"] == []


def test_a_single_quiet_reading_does_not_close_anything():
    existing = [{"id": 1, "metric": "cpu", "risk": 95.0, "severity": "critical"}]
    plan = plan_predicted_incidents(
        prediction({"cpu": 10.0}), existing, {"cpu": [95.0, 95.0]}
    )
    assert plan["resolve"] == []
    assert [p["id"] for p in plan["update"]] == [1]  # stays open


def test_a_resolved_prediction_carries_its_new_severity_and_reason():
    """A closed row must not keep the wording from when it was at its worst."""
    existing = [{"id": 1, "metric": "cpu", "risk": 95.0, "severity": "critical",
                 "reason": "old scary reason"}]
    plan = plan_predicted_incidents(
        prediction({"cpu": 10.0}), existing, confirming(10.0)
    )
    resolved = plan["resolve"][0]
    assert resolved["severity"] == "warning" and resolved["risk"] == 10.0
    assert resolved["reason"] == "cpu reason"
