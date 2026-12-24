"""Trend forecasting (Phase 3). SIMULATED DATA: made-up readings, labelled here.

The important behaviour is what the forecast REFUSES to say: no time-to-failure
for a metric that is steady, falling, or just jumping about at random.
"""

import random
from datetime import datetime, timedelta, timezone

import pytest

from app.ml.forecast import MIN_FIT, describe_duration, fit_trend, project

START = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def series(values, step_seconds=60):
    """Timestamps for a list of readings, oldest first, ending 'now'."""
    times = [START + timedelta(seconds=step_seconds * i) for i in range(len(values))]
    return times, list(values)


def test_a_steady_climb_gives_the_right_slope_and_arrival_time():
    # 50% climbing by 1 point a minute for 30 minutes, limit 90%.
    times, values = series([50 + i for i in range(31)])
    trend = fit_trend(times, values, "memory", threshold=90.0)

    assert trend.slope_per_minute == pytest.approx(1.0)
    assert trend.r_squared == pytest.approx(1.0)
    assert trend.fit_quality == "strong"
    assert trend.fitted_value == pytest.approx(80.0)
    # From 80% at 1 point a minute, 90% is 10 minutes away.
    assert trend.minutes_to_threshold == pytest.approx(10.0)
    assert trend.already_over is False


def test_a_steady_metric_is_not_heading_anywhere():
    times, values = series([40.0] * 20)
    trend = fit_trend(times, values, "cpu", threshold=85.0)
    assert trend.slope_per_minute == pytest.approx(0.0)
    assert trend.minutes_to_threshold is None
    assert trend.is_rising is False


def test_a_falling_metric_gets_no_forecast():
    times, values = series([90 - i for i in range(20)])
    trend = fit_trend(times, values, "cpu", threshold=85.0)
    assert trend.slope_per_minute < 0
    assert trend.minutes_to_threshold is None


def test_a_metric_already_over_the_limit_says_so_instead_of_forecasting():
    times, values = series([80 + i for i in range(15)])  # ends at 94
    trend = fit_trend(times, values, "disk", threshold=90.0)
    assert trend.already_over is True
    assert trend.minutes_to_threshold is None


def test_random_noise_is_too_scattered_to_forecast():
    """A weak fit must not produce a confident time-to-failure."""
    random.seed(7)
    times, values = series([random.uniform(20, 80) for _ in range(40)])
    trend = fit_trend(times, values, "cpu", threshold=85.0)
    assert trend.r_squared < MIN_FIT
    assert trend.fit_quality == "weak"
    assert trend.minutes_to_threshold is None


def test_too_few_readings_is_reported_not_guessed():
    times, values = series([10, 20, 30])
    trend = fit_trend(times, values, "cpu", threshold=85.0)
    assert trend.fit_quality == "not_enough_data"
    assert trend.slope_per_minute is None
    assert trend.minutes_to_threshold is None


def test_a_metric_with_no_limit_gets_a_trend_but_no_arrival_time():
    times, values = series([float(100 * i) for i in range(20)])
    trend = fit_trend(times, values, "network", threshold=None)
    assert trend.slope_per_minute > 0
    assert trend.threshold is None
    assert trend.minutes_to_threshold is None


def test_missing_readings_are_skipped_not_filled_in():
    times, values = series([50 + i for i in range(31)])
    values[5] = values[6] = None
    trend = fit_trend(times, values, "memory", threshold=90.0)
    assert trend.points_used == 29
    assert trend.slope_per_minute == pytest.approx(1.0)


def test_readings_older_than_the_lookback_are_ignored():
    # Two hours of flat readings, then 10 minutes of a steep climb.
    times, values = series([40.0] * 120 + [40 + 2 * i for i in range(10)])
    trend = fit_trend(times, values, "cpu", threshold=85.0, lookback_minutes=10)
    # Only the climb is inside the window, so the slope reflects it.
    assert trend.slope_per_minute > 1.0


def test_a_crossing_beyond_the_horizon_is_not_reported_as_a_number():
    # Creeping up by 0.001 a minute: the limit is years away.
    times, values = series([10 + 0.001 * i for i in range(60)])
    trend = fit_trend(times, values, "disk", threshold=90.0)
    assert trend.is_rising
    assert trend.minutes_to_threshold is None


def test_projection_follows_the_fitted_line():
    times, values = series([50 + i for i in range(31)])
    trend = fit_trend(times, values, "memory", threshold=90.0)
    points = project(trend, start_minutes=1, step_minutes=1, count=3)
    assert points == pytest.approx([81.0, 82.0, 83.0])


@pytest.mark.parametrize(
    "minutes, expected",
    [(0.5, "less than a minute"), (25, "about 25 minutes"), (89, "about 89 minutes"),
     (120, "about 2 hours"), (3000, "about 2 days")],
)
def test_durations_are_written_in_words(minutes, expected):
    assert describe_duration(minutes) == expected


def test_a_minute_of_readings_does_not_forecast_hours_ahead():
    """Seen on the running stack: memory at 5.6%, rising for one minute after a
    start, was announced as full "in about 2 hours"."""
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def forecast(readings, per_minute):
        times = [start + timedelta(seconds=15 * i) for i in range(readings)]
        values = [5.0 + per_minute * i / 4 for i in range(readings)]
        return fit_trend(times, values, "memory", 90.0).minutes_to_threshold

    assert forecast(7, 0.6) is None  # 1.5 minutes of data, over 2 hours ahead
    assert forecast(7, 10.0) is not None  # a steep climb is still caught at once
    assert forecast(121, 0.6) is not None  # the full 30 minutes of data
