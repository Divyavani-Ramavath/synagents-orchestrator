"""Risk scoring: turn the signals into one 0-100 number per metric, plus a reason.

Three independent signals are measured for each metric, each on the same 0-100
scale, and the worst one wins. "Worst wins" is used rather than an average so
that one genuine alarm is never diluted by two calm signals.

  proximity  how close the reading is to its critical limit.
             100 x value / limit, capped at 100. A metric with no limit
             (network, load) has no proximity score.

  urgency    how soon the trend line crosses the limit (see forecast.py).
             Already over the limit = 100, 24 hours away or more = 0, and a
             straight line in between. A trend that does not fit the readings
             well scores 0: a guess is not urgency.

  deviation  how far the reading sits from its own recent average, measured in
             standard deviations (a "z-score"). 25 points per standard
             deviation, so 4 standard deviations away = 100.

The overall score is the worst of all the per-metric scores and one more
signal, the anomaly score from the trained IsolationForest, which looks at all
five metrics together and can notice a combination that is unusual even when
no single metric is.

Everything here is a plain function of numbers that are shown on the dashboard,
so any score can be checked by hand during a review.
"""

from typing import Any

from .forecast import Trend, describe_duration

# Scores at or above these counts as a predicted problem. Two different numbers
# on purpose: a prediction has to drop well below the opening level before it
# is called over, so a score hovering around the line does not flap between
# "open" and "resolved" on every run.
OPEN_AT = 70.0
RESOLVE_BELOW = 50.0

# How many runs in a row must agree before a predicted failure is opened or
# closed. This is the same idea as Prometheus's `for:` clause.
#
# It was added after watching the real thing: a single reading can be several
# standard deviations from its recent average for a second or two, which opened
# and closed seventeen predicted failures in five minutes. One odd reading is
# not a prediction; a run of them is.
RUNS_TO_CONFIRM = 3

# A predicted problem this bad is called critical rather than a warning.
CRITICAL_AT = 85.0

# Urgency reaches 0 at this distance: a crossing a day away is not urgent.
URGENCY_HORIZON_MINUTES = 24 * 60

# A container's trend line is drawn through 5 minutes of readings, not 30, so it
# is not stretched as far ahead: its urgency reaches 0 at half an hour. With this
# horizon, a risk of 70 (OPEN_AT) means "at the limit within 9 minutes".
CONTAINER_LOOKBACK_MINUTES = 5
CONTAINER_HORIZON_MINUTES = 30

# Points of deviation score per standard deviation away from the recent mean.
POINTS_PER_SIGMA = 25.0

# The smallest standard deviation we trust per metric. A metric that has been
# perfectly steady has a tiny spread, and dividing by it would turn a harmless
# wobble into a huge z-score. The floor is the larger of this and 5% of the
# recent average.
STD_FLOOR = {"cpu": 0.5, "memory": 0.5, "disk": 0.5, "load": 0.05, "network": 1024.0}

# Metrics measured in percent, for wording the reasons.
PERCENT_METRICS = ("cpu", "memory", "disk", "container_cpu")


def risk_key(metric: str, target: str | None = None) -> str:
    """One name per scored thing: "cpu", or "container_cpu:synagents-demo-v1"."""
    return f"{metric}:{target}" if target else metric


def proximity_score(value: float | None, threshold: float | None) -> float | None:
    """How close the reading is to the limit, as 0-100."""
    if value is None or threshold is None or threshold <= 0:
        return None
    return min(100.0, max(0.0, 100.0 * value / threshold))


def urgency_score(
    trend: Trend, horizon_minutes: float = URGENCY_HORIZON_MINUTES
) -> float | None:
    """How soon the trend crosses the limit, as 0-100. 0 at `horizon_minutes` or more."""
    if trend.threshold is None:
        return None
    if trend.already_over:
        return 100.0
    if trend.minutes_to_threshold is None:
        return 0.0  # not heading for the limit, or the trend does not fit
    share_of_horizon = min(trend.minutes_to_threshold, horizon_minutes)
    return 100.0 * (1.0 - share_of_horizon / horizon_minutes)


def deviation_score(
    metric: str, value: float | None, mean: float | None, std: float | None
) -> tuple[float | None, float | None]:
    """How unusual the reading is for this metric. Returns (score, z-score)."""
    if value is None or mean is None or std is None:
        return None, None
    floor = max(STD_FLOOR.get(metric, 0.0), 0.05 * abs(mean))
    spread = max(std, floor)
    if spread <= 0:
        return None, None
    z = (value - mean) / spread
    return min(100.0, POINTS_PER_SIGMA * abs(z)), z


def anomaly_score(is_anomaly: bool, decision_value: float | None) -> float:
    """The IsolationForest's verdict on the whole reading, as 0-100.

    scikit-learn's decision_function is positive for a normal row and negative
    for an outlier. A row the model accepts scores 0, so a calm system is not
    given a permanent background risk. A rejected row starts at 50 and climbs
    with how far outside the model places it.
    """
    if not is_anomaly or decision_value is None:
        return 0.0
    return min(100.0, 50.0 + 200.0 * abs(decision_value))


def metric_risk(
    metric: str,
    value: float | None,
    trend: Trend,
    mean: float | None = None,
    std: float | None = None,
    target: str | None = None,
    horizon_minutes: float = URGENCY_HORIZON_MINUTES,
) -> dict[str, Any]:
    """The 0-100 risk for one metric, with every part shown and a plain reason.

    `target` is the container a container_cpu score is about, None for the host.
    """
    proximity = proximity_score(value, trend.threshold)
    urgency = urgency_score(trend, horizon_minutes)
    deviation, z = deviation_score(metric, value, mean, std)

    # Ordered by how much the signal explains, because max() returns the first
    # of equal values: when a metric is over its limit, proximity and urgency
    # are both 100, and "it is heading past the limit" is the better sentence.
    parts = {"urgency": urgency, "deviation": deviation, "proximity": proximity}
    measured = {name: score for name, score in parts.items() if score is not None}
    risk = max(measured.values()) if measured else 0.0
    driver = max(measured, key=measured.get) if measured else None

    return {
        "metric": metric,
        "target": target,
        "value": _round(value),
        "risk": round(risk, 1),
        "level": "critical" if risk >= CRITICAL_AT else "warning" if risk >= OPEN_AT else "normal",
        # False when no signal could be measured at all. The risk is then 0
        # because nothing is known, which is not the same as "it is fine", so
        # the dashboard shows these as "not scored" rather than as a 0.
        "scored": driver is not None,
        "driver": driver,
        "components": {name: _round(score, 1) for name, score in parts.items()},
        "z_score": _round(z),
        "trend": trend.to_dict(),
        "reason": _reason(metric, value, risk, driver, trend, z, mean, target),
        "predicted_time_to_failure_seconds": (
            None if trend.minutes_to_threshold is None else round(trend.minutes_to_threshold * 60)
        ),
    }


def overall_risk(
    metric_risks: list[dict[str, Any]], anomaly: float, anomaly_available: bool
) -> dict[str, Any]:
    """The worst per-metric risk, together with the whole-system anomaly score."""
    scores = [r["risk"] for r in metric_risks]
    if anomaly_available:
        scores.append(anomaly)
    risk = max(scores, default=0.0)
    worst = max(
        (r for r in metric_risks), key=lambda r: r["risk"], default=None
    )

    if anomaly_available and anomaly >= risk and anomaly > 0:
        reason = (
            "The combination of all five readings is unusual compared with what the "
            "model learned from this machine's history."
        )
    elif worst is not None and worst["risk"] > 0:
        reason = worst["reason"]
    else:
        reason = "All metrics are in their normal range and none is trending towards a limit."

    return {
        "risk": round(risk, 1),
        "level": "critical" if risk >= CRITICAL_AT else "warning" if risk >= OPEN_AT else "normal",
        "worst_metric": None if worst is None else worst["metric"],
        "worst_target": None if worst is None else worst.get("target"),
        "anomaly_score": round(anomaly, 1) if anomaly_available else None,
        "reason": reason,
    }


def _reason(
    metric: str,
    value: float | None,
    risk: float,
    driver: str | None,
    trend: Trend,
    z: float | None,
    mean: float | None,
    target: str | None = None,
) -> str:
    """One sentence explaining the score, in words rather than numbers alone."""
    name = f"Container {target} CPU" if target else metric.capitalize()
    unit = "%" if metric in PERCENT_METRICS else ""
    now = "no reading" if value is None else f"{value:.1f}{unit}"

    if driver is None:
        # Two different reasons, and saying the wrong one would be misleading:
        # a metric with no reading, or one with a reading that cannot yet be
        # judged (no fixed limit, and too little history for an average).
        if value is None:
            return f"{name} has no reading, so it cannot be scored."
        return (
            f"{name} is at {now}, but it has no fixed limit and there is not yet enough "
            f"stored history to tell whether that is unusual."
        )

    share = None if not trend.threshold else 100.0 * (value or 0) / trend.threshold
    of_limit = "" if share is None else f" ({share:.0f}% of its {trend.threshold:g}{unit} limit)"

    # Being over the limit is the most useful thing to say, whichever signal won.
    if trend.already_over and trend.threshold is not None:
        return f"{name} is at {now}, already past its {trend.threshold:g}{unit} limit."

    if risk < OPEN_AT:
        return f"{name} is at {now} and looks normal{of_limit}."

    if driver == "urgency" and trend.minutes_to_threshold is not None:
        when = describe_duration(trend.minutes_to_threshold)
        speed = (
            ""
            if trend.slope_per_minute is None
            else f" by {trend.slope_per_minute:+.2f}{unit} per minute"
        )
        return (
            f"{name} is at {now} and rising{speed}, which reaches its "
            f"{trend.threshold:g}{unit} limit in {when}."
        )
    if driver == "deviation" and z is not None and mean is not None:
        direction = "above" if z > 0 else "below"
        return (
            f"{name} is at {now}, {abs(z):.1f} standard deviations {direction} its recent "
            f"average of {mean:.1f}{unit}."
        )
    # proximity: close to the limit, without a usable trend to explain it.
    if share is None:
        return f"{name} is at {now}."
    return f"{name} is at {now}, which is {share:.0f}% of its {trend.threshold:g}{unit} limit."


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)
