"""Trend forecasting: "memory is climbing and will hit 90% in about 3 hours".

The method is ordinary least squares - the straight line that comes closest to
the recent readings. It is the same calculation as scikit-learn's
LinearRegression, done with numpy so the maths stays visible.

For each metric we fit:

    value = slope x minutes + intercept

and then read two things off the line:

  slope      how fast the metric changes, per minute. Positive = getting worse.
  R squared  how well a straight line actually describes the readings, from 0
             (the line explains nothing) to 1 (the readings sit on the line).

The time to failure is where the line crosses the critical threshold. A
forecast is only offered when the line fits reasonably well: a metric that
jumps around at random has no trend to extend, and pretending otherwise would
be the kind of made-up number this project avoids.
"""

from datetime import datetime
from typing import Any, NamedTuple

import numpy as np

# Readings older than this are ignored: an hour-old climb says little about now.
LOOKBACK_MINUTES = 30

# Fewer readings than this cannot show a trend.
MIN_POINTS = 5

# R squared below this means the readings are too scattered for the line to
# mean anything, so no time-to-failure is reported.
MIN_FIT = 0.3

# A crossing further away than this is reported as "not in the foreseeable
# future" instead of a number: a straight line does not hold for a whole week.
MAX_HORIZON_MINUTES = 7 * 24 * 60

# Until there are readings for the whole lookback window, a line is not extended
# further than this many times the period it was drawn through. Right after a
# start, one minute of rising memory would otherwise "predict" a full memory in
# two hours, and that false alarm blocked deployments.
MAX_STRETCH = 12


class Trend(NamedTuple):
    """What the straight line says about one metric."""

    metric: str
    slope_per_minute: float | None  # None when there was not enough data to fit
    r_squared: float | None
    fit_quality: str  # strong | moderate | weak | not_enough_data
    # Where the line is right now (less jumpy than the single last reading).
    fitted_value: float | None
    threshold: float | None  # the critical limit, or None if the metric has none
    # Minutes until the line crosses the threshold. None = not heading there.
    minutes_to_threshold: float | None
    already_over: bool
    points_used: int

    @property
    def is_rising(self) -> bool:
        return self.slope_per_minute is not None and self.slope_per_minute > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "slope_per_minute": _round(self.slope_per_minute),
            "r_squared": _round(self.r_squared, 3),
            "fit_quality": self.fit_quality,
            "fitted_value": _round(self.fitted_value),
            "threshold": self.threshold,
            "minutes_to_threshold": _round(self.minutes_to_threshold, 1),
            "already_over": self.already_over,
            "points_used": self.points_used,
        }


def fit_trend(
    timestamps: list[datetime],
    values: list[float | None],
    metric: str,
    threshold: float | None,
    lookback_minutes: int = LOOKBACK_MINUTES,
) -> Trend:
    """Fit a straight line to the recent readings of one metric."""
    points = _recent_points(timestamps, values, lookback_minutes)
    if len(points) < MIN_POINTS:
        return Trend(metric, None, None, "not_enough_data", None, threshold, None, False,
                     len(points))

    x = np.array([minutes for minutes, _ in points])
    y = np.array([value for _, value in points])

    # polyfit(..., 1) returns the slope and intercept of the best-fit line.
    slope, intercept = np.polyfit(x, y, 1)
    fitted_now = float(slope * x[-1] + intercept)

    # R squared: how much of the up-and-down the line accounts for.
    residual = float(((y - (slope * x + intercept)) ** 2).sum())
    total = float(((y - y.mean()) ** 2).sum())
    # total == 0 means every reading is identical: a flat line fits perfectly.
    r_squared = 1.0 if total == 0 else max(0.0, 1.0 - residual / total)
    quality = "strong" if r_squared >= 0.7 else "moderate" if r_squared >= MIN_FIT else "weak"

    slope = float(slope)
    # bool(): numpy comparisons return numpy booleans, which cannot be written
    # to JSON or to the database.
    already_over = bool(threshold is not None and y[-1] >= threshold)
    minutes = _minutes_to_cross(fitted_now, slope, threshold, r_squared, already_over)
    span = float(x[-1] - x[0])
    window_is_full = span >= 0.9 * lookback_minutes
    if minutes is not None and not window_is_full and minutes > MAX_STRETCH * span:
        minutes = None

    return Trend(metric, slope, r_squared, quality, fitted_now, threshold, minutes,
                 already_over, len(points))


def _minutes_to_cross(
    fitted_now: float, slope: float, threshold: float | None, r_squared: float, over: bool
) -> float | None:
    """When the line reaches the threshold, or None if that is not meaningful."""
    if threshold is None or over:
        return None  # nothing to forecast: no limit, or already past it
    if slope <= 0:
        return None  # steady or falling, so it is not heading for the limit
    if r_squared < MIN_FIT:
        return None  # too scattered to extend honestly
    minutes = (threshold - fitted_now) / slope
    if minutes < 0 or minutes > MAX_HORIZON_MINUTES:
        return None
    return float(minutes)


def project(trend: Trend, start_minutes: float, step_minutes: float, count: int) -> list[float]:
    """Points along the fitted line, for drawing the dotted forecast on a chart."""
    if trend.slope_per_minute is None or trend.fitted_value is None:
        return []
    return [
        trend.fitted_value + trend.slope_per_minute * (start_minutes + step_minutes * i)
        for i in range(count)
    ]


def describe_duration(minutes: float) -> str:
    """Minutes as words: "about 25 minutes", "about 3 hours", "about 2 days"."""
    if minutes < 1:
        return "less than a minute"
    if minutes < 90:
        return f"about {round(minutes)} minutes"
    hours = minutes / 60
    if hours < 36:
        return f"about {round(hours)} hours"
    return f"about {round(hours / 24)} days"


def _recent_points(
    timestamps: list[datetime], values: list[float | None], lookback_minutes: int
) -> list[tuple[float, float]]:
    """(minutes, value) pairs inside the lookback window, skipping missing readings."""
    if not timestamps:
        return []
    newest = timestamps[-1]
    points = []
    for timestamp, value in zip(timestamps, values):
        if value is None:
            continue  # a missing reading is skipped, never filled in
        minutes = (timestamp - newest).total_seconds() / 60  # 0 = now, negative = past
        if minutes >= -lookback_minutes:
            points.append((minutes, float(value)))
    return points


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)
