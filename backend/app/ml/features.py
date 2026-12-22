"""Feature engineering: snapshots -> a table of numbers the model can learn from.

A single reading ("CPU is at 80%") says little on its own. What matters is how
it compares with the recent past. So for every metric we compute four features:

  value       the reading itself
  mean        average of the last WINDOW readings  (is this normal for now?)
  std         how much the last WINDOW readings wobbled (is it steady or jumpy?)
  rate        change per minute                     (is it climbing or falling?)

With 5 metrics that gives 5 x 4 = 20 features per row.

Two rules keep the numbers honest:

  * A missing reading (None) stays missing. It is never replaced by 0 or by the
    previous value, because that would invent data the machine never reported.
  * The orchestrator is not always running, so two stored rows can be hours
    apart. A "rate of change" across such a gap would be meaningless, so rows
    that follow a gap longer than MAX_GAP_FACTOR x the poll interval get no
    rate and are dropped.

Rows that still contain a missing number after this are dropped, and the count
is reported, so nobody has to guess how much data was really used.
"""

from datetime import datetime
from typing import Any, NamedTuple

import numpy as np

# The metrics we model, in a fixed order. The order is saved with the model, so
# a later version cannot silently feed the columns in the wrong order.
METRICS = ("cpu", "memory", "disk", "network", "load")

# The four features above, in a fixed order, for the same reason.
STATISTICS = ("value", "mean", "std", "rate")

# How many readings go into the rolling mean and standard deviation. At the
# default 15-second poll interval, 10 readings cover about 2.5 minutes.
WINDOW = 10

# A gap longer than this many poll intervals breaks the series: the rate of
# change across it is not a real measurement.
MAX_GAP_FACTOR = 4

# A metric missing from more than this share of rows is dropped from the model
# instead of throwing away every row that lacks it.
MAX_MISSING_SHARE = 0.5


def feature_names(metrics: tuple[str, ...] = METRICS) -> list[str]:
    """Column names, e.g. ["cpu_value", "cpu_mean", ...]. Saved with the model."""
    return [f"{metric}_{statistic}" for metric in metrics for statistic in STATISTICS]


class FeatureTable(NamedTuple):
    """The result of build_features()."""

    # One row per usable snapshot, one column per name in `names`.
    matrix: np.ndarray
    names: list[str]
    # The timestamp of each row, so rows can be matched to incidents later.
    timestamps: list[datetime]
    # Which metrics were used, and which were left out for being mostly missing.
    metrics_used: tuple[str, ...]
    metrics_dropped: tuple[str, ...]
    # How many input rows there were, and why rows were lost.
    rows_in: int
    rows_dropped_missing: int
    rows_dropped_warmup: int


def _rolling(values: np.ndarray, breaks: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Rolling mean and standard deviation over the last WINDOW readings.

    `breaks[i]` is True when row i starts a new series (first row, or a row
    after a long gap). A window never reaches across a break, so readings from
    before an outage are not averaged with readings from after it.

    Rows whose window is not yet full get NaN, which drops them later. This is
    the "warm-up" cost: the first few readings after every start or gap.
    """
    count = len(values)
    mean = np.full(count, np.nan)
    std = np.full(count, np.nan)
    # Start of the current unbroken series.
    series_start = 0
    for i in range(count):
        if breaks[i]:
            series_start = i
        window_start = max(series_start, i - WINDOW + 1)
        window = values[window_start : i + 1]
        # Only a full window gives a trustworthy mean and spread.
        if len(window) == WINDOW and not np.isnan(window).any():
            mean[i] = window.mean()
            # ddof=1: the sample standard deviation, the usual choice when the
            # readings are a sample of a larger stream.
            std[i] = window.std(ddof=1)
    return mean, std


def _rate_per_minute(values: np.ndarray, minutes: np.ndarray, breaks: np.ndarray) -> np.ndarray:
    """Change per minute from the previous reading. NaN across a break."""
    rate = np.full(len(values), np.nan)
    for i in range(1, len(values)):
        if breaks[i]:
            continue  # the previous reading belongs to another series
        elapsed = minutes[i] - minutes[i - 1]
        if elapsed > 0 and not np.isnan(values[i]) and not np.isnan(values[i - 1]):
            rate[i] = (values[i] - values[i - 1]) / elapsed
    return rate


def build_features(
    snapshots: list[dict[str, Any]], poll_interval_seconds: int = 15
) -> FeatureTable:
    """Build the feature table from snapshots ordered oldest first.

    Each snapshot is a dict with "timestamp" and the metric names in METRICS,
    exactly as repository.list_snapshots() returns them.
    """
    rows_in = len(snapshots)
    if rows_in == 0:
        return FeatureTable(
            np.empty((0, len(feature_names()))), feature_names(), [], METRICS, (),
            0, 0, 0,
        )

    timestamps = [as_datetime(s["timestamp"]) for s in snapshots]
    # Minutes since the first reading: the x-axis for rates.
    first = timestamps[0]
    minutes = np.array([(t - first).total_seconds() / 60 for t in timestamps])

    # A break starts a new series: the first row, or a row after a long gap.
    max_gap_minutes = MAX_GAP_FACTOR * poll_interval_seconds / 60
    breaks = np.zeros(rows_in, dtype=bool)
    breaks[0] = True
    breaks[1:] = np.diff(minutes) > max_gap_minutes

    # Leave out metrics that are missing too often, rather than losing every row.
    columns = {
        metric: np.array([_as_float(s.get(metric)) for s in snapshots], dtype=float)
        for metric in METRICS
    }
    used = tuple(
        metric for metric in METRICS
        if np.isnan(columns[metric]).mean() <= MAX_MISSING_SHARE
    )
    dropped = tuple(metric for metric in METRICS if metric not in used)

    if not used:
        return FeatureTable(
            np.empty((0, 0)), [], [], (), dropped, rows_in, rows_in, 0,
        )

    # Build the columns, metric by metric, in the fixed order.
    built: list[np.ndarray] = []
    for metric in used:
        values = columns[metric]
        mean, std = _rolling(values, breaks)
        rate = _rate_per_minute(values, minutes, breaks)
        built.extend([values, mean, std, rate])
    matrix = np.column_stack(built)

    # A row is usable only if every feature in it is a real number.
    complete = ~np.isnan(matrix).any(axis=1)

    # Separate the two reasons a row can be unusable, so the message can say
    # "waiting for more readings" rather than "your data is broken".
    raw = np.column_stack([columns[metric] for metric in used])
    missing_reading = np.isnan(raw).any(axis=1)
    dropped_missing = int((missing_reading & ~complete).sum())
    dropped_warmup = int((~missing_reading & ~complete).sum())

    return FeatureTable(
        matrix=matrix[complete],
        names=feature_names(used),
        timestamps=[t for t, keep in zip(timestamps, complete) if keep],
        metrics_used=used,
        metrics_dropped=dropped,
        rows_in=rows_in,
        rows_dropped_missing=dropped_missing,
        rows_dropped_warmup=dropped_warmup,
    )


def latest_feature_row(
    snapshots: list[dict[str, Any]], metrics_used: tuple[str, ...], poll_interval_seconds: int = 15
) -> np.ndarray | None:
    """Features for the newest snapshot only, for scoring one live reading.

    `metrics_used` must be the list saved with the model, so the columns line
    up with what the model was trained on. Returns None when the newest reading
    cannot be turned into a complete row (missing value, or not enough history
    yet) - the caller must then say so instead of guessing.
    """
    if not snapshots:
        return None
    table = build_features(snapshots, poll_interval_seconds)
    if len(table.matrix) == 0 or table.metrics_used != metrics_used:
        return None
    # build_features drops unusable rows, so the last row it kept is only the
    # newest reading if nothing was dropped off the end.
    if table.timestamps[-1] != as_datetime(snapshots[-1]["timestamp"]):
        return None
    return table.matrix[-1]


def as_datetime(value: Any) -> datetime:
    """Accept both a datetime and the ISO text the repository returns."""
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def _as_float(value: Any) -> float:
    """None (no reading) becomes NaN, which later drops the row."""
    return float("nan") if value is None else float(value)
