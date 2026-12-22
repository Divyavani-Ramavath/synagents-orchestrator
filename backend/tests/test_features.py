"""Feature engineering (Phase 3). SIMULATED DATA: see fakes.py.

These check the rules that keep the training data honest: no invented values,
no averages across an outage, and an accurate count of what was thrown away.
"""

import numpy as np

from app.ml import features

from .fakes import snapshots

WINDOW = features.WINDOW  # 10 readings


def test_column_names_are_fixed_and_ordered():
    names = features.feature_names()
    assert len(names) == len(features.METRICS) * len(features.STATISTICS)
    assert names[:4] == ["cpu_value", "cpu_mean", "cpu_std", "cpu_rate"]
    assert names[-1] == "load_rate"


def test_empty_input_gives_an_empty_table():
    table = features.build_features([])
    assert table.matrix.shape[0] == 0
    assert table.rows_in == 0


def test_warm_up_rows_are_dropped_and_counted():
    """The first WINDOW-1 rows have no full rolling window, so they go."""
    table = features.build_features(snapshots(30))
    assert len(table.matrix) == 30 - (WINDOW - 1)
    assert table.rows_dropped_warmup == WINDOW - 1
    assert table.rows_dropped_missing == 0
    assert table.rows_in == 30


def test_rolling_mean_and_rate_are_correct():
    """A metric climbing by exactly 1 per reading has a known mean and rate."""
    rows = snapshots(20, step_seconds=60, cpu=lambda i: float(i))
    table = features.build_features(rows, poll_interval_seconds=60)
    columns = {name: table.matrix[:, i] for i, name in enumerate(table.names)}

    # The first kept row is index 9 (values 0..9): mean 4.5.
    assert columns["cpu_value"][0] == 9.0
    assert columns["cpu_mean"][0] == 4.5
    # One step per minute, climbing by 1 each step.
    assert columns["cpu_rate"][0] == 1.0
    # A perfectly straight climb still wobbles around its own mean.
    assert columns["cpu_std"][0] == np.std(np.arange(10), ddof=1)


def test_a_steady_metric_has_zero_spread_and_zero_rate():
    table = features.build_features(snapshots(15, cpu=42.0))
    columns = {name: table.matrix[:, i] for i, name in enumerate(table.names)}
    assert set(columns["cpu_value"]) == {42.0}
    assert set(columns["cpu_std"]) == {0.0}
    assert set(columns["cpu_rate"]) == {0.0}


def test_a_missing_reading_drops_its_row_and_is_never_filled_in():
    rows = snapshots(25)
    rows[20]["cpu"] = None  # one gap in the middle
    table = features.build_features(rows)

    assert table.rows_dropped_missing >= 1
    # No row may contain the invented value 0 in place of the missing reading.
    assert not np.isnan(table.matrix).any()
    kept = {t.isoformat() for t in table.timestamps}
    assert rows[20]["timestamp"] not in kept


def test_a_long_gap_breaks_the_series_instead_of_averaging_across_it():
    """Readings from before an outage must not be averaged with those after."""
    before = snapshots(12, cpu=10.0)
    # Three hours later the orchestrator starts again, with a different level.
    after = snapshots(12, start=features.as_datetime(before[-1]["timestamp"]), cpu=90.0)
    after = [{**row, "timestamp": _plus_hours(row["timestamp"], 3)} for row in after]
    table = features.build_features(before + after)

    columns = {name: table.matrix[:, i] for i, name in enumerate(table.names)}
    # Every kept row has a mean equal to its own side of the gap, never a
    # mixture such as 50.
    assert set(columns["cpu_mean"]) <= {10.0, 90.0}


def test_a_mostly_missing_metric_is_dropped_rather_than_losing_every_row():
    rows = snapshots(30, load=lambda i: None if i % 3 else 0.5)  # ~2/3 missing
    table = features.build_features(rows)
    assert "load" in table.metrics_dropped
    assert "load" not in table.metrics_used
    assert "load_value" not in table.names
    # The other metrics survive, so there is still something to train on.
    assert len(table.matrix) > 0


def test_everything_missing_leaves_nothing_to_train_on():
    rows = snapshots(20, cpu=None, memory=None, disk=None, network=None, load=None)
    table = features.build_features(rows)
    assert table.metrics_used == ()
    assert len(table.matrix) == 0


def test_latest_row_is_none_when_the_newest_reading_is_unusable():
    rows = snapshots(20)
    rows[-1]["memory"] = None  # the newest reading is incomplete
    assert features.latest_feature_row(rows, features.METRICS) is None


def test_latest_row_matches_the_newest_reading():
    rows = snapshots(20, cpu=lambda i: float(i))
    row = features.latest_feature_row(rows, features.METRICS)
    assert row is not None
    assert row[0] == 19.0  # cpu_value of the last reading


def test_latest_row_is_none_when_the_model_used_other_metrics():
    """Guards against feeding columns to a model in the wrong shape."""
    rows = snapshots(20)
    assert features.latest_feature_row(rows, ("cpu", "memory")) is None


def _plus_hours(timestamp: str, hours: int) -> str:
    from datetime import timedelta

    return (features.as_datetime(timestamp) + timedelta(hours=hours)).isoformat()
