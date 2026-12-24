"""The training pipeline: stored history -> a saved, measured model.

The steps, in order:

  1. Read every snapshot the orchestrator has stored.
  2. Turn them into features (features.py).
  3. Refuse, with real numbers in the message, if there is too little data.
  4. Split by TIME: the older part trains, the newest part tests. A random
     split would let the model see the future, because readings a few seconds
     apart are nearly identical, and the score would look far better than the
     model really is.
  5. Fit a StandardScaler and an IsolationForest on the training part.
  6. Measure the model on the test part against the incidents that really
     happened, and report precision, recall and F1 - or report nothing at all
     and say why, when no incident falls inside the test period.
  7. Refit on all the data and save that model. The reported scores therefore
     describe the same recipe measured fairly, not the exact file that ships;
     this is stated wherever the scores are shown.

Nothing here invents a number. If something cannot be measured, the result
says so in words.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.metrics import precision_recall_fscore_support
from sklearn.preprocessing import StandardScaler

from . import features
from .model_store import ModelStore, TrainedModel

log = logging.getLogger(__name__)

# The share of rows the IsolationForest is told to treat as unusual. This is an
# assumption we make, not something measured from the data, and it is reported
# with the model so a reviewer can see it was chosen rather than learned.
CONTAMINATION = 0.05

# Number of trees. More is steadier but slower; 200 is quick on this much data.
TREES = 200

# Fixed so two training runs on the same data give exactly the same model.
RANDOM_STATE = 42

# Share of the (time-ordered) rows kept back for measuring.
TEST_SHARE = 0.3

# Below this many test rows, measuring is not worth reporting.
MIN_TEST_ROWS = 20

# A row counts as "a failure was coming" if an incident opens within this many
# minutes after it. This is what makes the evaluation about PREDICTING rather
# than just noticing: the model is asked to flag the run-up, not only the fire.
LEAD_MINUTES = 10


class NotEnoughData(Exception):
    """Refusal to train, with the real numbers so the user knows what is needed."""

    def __init__(
        self,
        message: str,
        hint: str,
        facts: dict[str, Any],
        code: str = "not_enough_training_data",
    ):
        super().__init__(message)
        self.message, self.hint, self.facts, self.code = message, hint, facts, code

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "hint": self.hint, **self.facts}


def train(
    snapshots: list[dict[str, Any]],
    incidents: list[dict[str, Any]],
    store: ModelStore,
    poll_interval_seconds: int = 15,
    min_minutes: int = 60,
    min_rows: int = 50,
) -> TrainedModel:
    """Train, measure and save a model. Raises NotEnoughData if it cannot."""
    table = features.build_features(snapshots, poll_interval_seconds)
    usable = len(table.matrix)
    span_minutes = _span_minutes(table.timestamps)

    _require_enough(table, usable, span_minutes, min_minutes, min_rows, poll_interval_seconds)

    # --- 4. Split by time -------------------------------------------------
    split_at = int(usable * (1 - TEST_SHARE))
    train_x, test_x = table.matrix[:split_at], table.matrix[split_at:]
    test_times = table.timestamps[split_at:]

    # A feature that never changes teaches the model nothing: an IsolationForest
    # isolates points by splitting on variation, so with none there is nothing
    # to split on. Measured here and reported, because a model trained on
    # perfectly flat data flags nothing at all - not even an obvious spike.
    spread = train_x.std(axis=0)
    constant = [name for name, value in zip(table.names, spread) if value == 0]
    if len(constant) == len(table.names):
        raise NotEnoughData(
            "Every feature has exactly the same value in all of the stored readings, so "
            "there is no variation for an anomaly detector to learn from. A model trained "
            "on this data would flag nothing, however extreme a later reading was.",
            "This normally means the metrics are not really being collected. Check "
            "http://localhost:9090/targets and the Live cards on the dashboard.",
            {"usable_rows": usable, "constant_features": constant},
            code="no_variation_in_training_data",
        )

    # --- 5. Fit -----------------------------------------------------------
    # Scaling matters because the features are on wildly different scales:
    # percentages next to network bytes per second.
    scaler = StandardScaler().fit(train_x)
    forest = IsolationForest(
        n_estimators=TREES,
        contamination=CONTAMINATION,
        random_state=RANDOM_STATE,
    ).fit(scaler.transform(train_x))

    # --- 6. Measure -------------------------------------------------------
    # Only incidents on metrics this model reads. It is never shown a container's
    # CPU, so a container incident is not something it could have warned about.
    # (Containers get their early warning from the trend line, see risk.py.)
    visible = [i for i in incidents if i.get("metric") in (None, *table.metrics_used)]
    evaluation, note = _evaluate(forest, scaler, test_x, test_times, visible)

    # --- 7. Refit on everything and save ----------------------------------
    final_scaler = StandardScaler().fit(table.matrix)
    final_forest = IsolationForest(
        n_estimators=TREES,
        contamination=CONTAMINATION,
        random_state=RANDOM_STATE,
    ).fit(final_scaler.transform(table.matrix))

    model = TrainedModel(
        version=store.next_version(),
        trained_at=datetime.now(timezone.utc),
        scaler=final_scaler,
        forest=final_forest,
        feature_names=table.names,
        metrics_used=table.metrics_used,
        window=features.WINDOW,
        poll_interval_seconds=poll_interval_seconds,
        contamination=CONTAMINATION,
        training={
            "samples_total": usable,
            "samples_train": int(split_at),
            "samples_test": int(usable - split_at),
            "snapshots_read": table.rows_in,
            "rows_dropped_missing_reading": table.rows_dropped_missing,
            "rows_dropped_warming_up": table.rows_dropped_warmup,
            "span_minutes": round(span_minutes, 1),
            "first_sample": table.timestamps[0].isoformat(),
            "last_sample": table.timestamps[-1].isoformat(),
            "metrics_used": list(table.metrics_used),
            "metrics_dropped_mostly_missing": list(table.metrics_dropped),
            "incidents_available": len(visible),
            "incidents_not_visible_to_model": len(incidents) - len(visible),
            "trees": TREES,
            "random_state": RANDOM_STATE,
            # Features that never changed during training. These contribute
            # nothing, and a long list is a sign of a metric not being collected.
            "constant_features": constant,
        },
        evaluation=evaluation,
        evaluation_note=note,
    )
    store.save(model)
    log.info(
        "Trained %s on %d samples covering %.0f minutes", model.version, usable, span_minutes
    )
    return model


def _require_enough(
    table: features.FeatureTable,
    usable: int,
    span_minutes: float,
    min_minutes: int,
    min_rows: int,
    poll_interval_seconds: int,
) -> None:
    """Raise NotEnoughData, explaining exactly what is missing, or return."""
    facts = {
        "snapshots_read": table.rows_in,
        "usable_rows": usable,
        "span_minutes": round(span_minutes, 1),
        "required_rows": min_rows,
        "required_minutes": min_minutes,
        "rows_dropped_missing_reading": table.rows_dropped_missing,
        "rows_dropped_warming_up": table.rows_dropped_warmup,
    }
    if table.rows_in == 0:
        raise NotEnoughData(
            "The database has no stored metric snapshots yet, so there is nothing to learn from.",
            "Start the backend and leave it running: the orchestrator stores one snapshot per run.",
            facts,
        )
    if not table.metrics_used:
        raise NotEnoughData(
            "Every metric is missing from more than half of the stored snapshots.",
            "Check http://localhost:9090/targets: Prometheus may not be collecting all metrics.",
            facts,
        )
    if usable < min_rows:
        per_hour = round(3600 / max(poll_interval_seconds, 1))
        raise NotEnoughData(
            f"Only {usable} of {table.rows_in} stored snapshots can be used, but "
            f"{min_rows} are needed. "
            f"({table.rows_dropped_warmup} were dropped while the rolling averages warmed up "
            f"and {table.rows_dropped_missing} had a missing reading.)",
            f"Leave the orchestrator running: at the current poll interval it stores about "
            f"{per_hour} snapshots an hour.",
            facts,
        )
    if span_minutes < min_minutes:
        short_by = min_minutes - span_minutes
        raise NotEnoughData(
            f"The usable snapshots only cover {span_minutes:.0f} minutes, but at least "
            f"{min_minutes} minutes are needed to learn what normal looks like.",
            f"Leave the orchestrator running for about {short_by:.0f} more minutes, then train "
            f"again.",
            facts,
        )


# A reading taken while an incident is already open is left OUT of the
# evaluation entirely, counting neither for nor against the model.
EXCLUDED = -1


def label_rows(
    timestamps: list[datetime], incidents: list[dict[str, Any]], lead_minutes: int = LEAD_MINUTES
) -> np.ndarray:
    """Label each reading 1 (failure coming), 0 (calm) or EXCLUDED.

      1         taken within `lead_minutes` BEFORE a real incident opened.
                This is what the agent is supposed to catch.
      EXCLUDED  taken while an incident was already open. By then the failure
                has happened, so there is nothing left to predict; counting
                these either way would measure the wrong thing.
      0         everything else: the machine was fine and stayed fine.

    The exclusion matters on real data. One incident here stayed open for eight
    hours because the laptop slept and there were no readings to resolve it
    with. Counting all eight hours as "should have been flagged" put recall at
    0.046 and told us nothing about whether the agent warns in advance.
    """
    labels = np.zeros(len(timestamps), dtype=int)
    lead = timedelta(minutes=lead_minutes)

    for incident in incidents:
        opened = _parse(incident.get("opened_at"))
        if opened is None:
            continue
        resolved = _parse(incident.get("resolved_at"))
        for i, moment in enumerate(timestamps):
            if opened - lead <= moment < opened:
                labels[i] = 1  # the run-up: this is the prediction we want
            elif moment >= opened and (resolved is None or moment <= resolved):
                labels[i] = EXCLUDED  # already failed; not a prediction any more

    # A run-up label wins over an exclusion, so that back-to-back incidents do
    # not hide the warning window of the second one.
    for incident in incidents:
        opened = _parse(incident.get("opened_at"))
        if opened is None:
            continue
        for i, moment in enumerate(timestamps):
            if opened - lead <= moment < opened:
                labels[i] = 1
    return labels


def _evaluate(
    forest: IsolationForest,
    scaler: StandardScaler,
    test_x: np.ndarray,
    test_times: list[datetime],
    incidents: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str]:
    """Precision, recall and F1 on the held-back rows - or None and a reason."""
    if len(test_x) < MIN_TEST_ROWS:
        return None, (
            f"Not measured: only {len(test_x)} readings were held back for testing, and at "
            f"least {MIN_TEST_ROWS} are needed for a score that means anything."
        )

    all_labels = label_rows(test_times, incidents)

    # IsolationForest returns -1 for an outlier: that is its "failure coming" vote.
    all_predicted = (forest.predict(scaler.transform(test_x)) == -1).astype(int)

    # Drop the readings taken after a failure had already started.
    keep = all_labels != EXCLUDED
    labels, predicted = all_labels[keep], all_predicted[keep]
    excluded = int((~keep).sum())

    positives = int(labels.sum())
    if positives == 0:
        return None, (
            "Not measured: no incident began during the test period, so there was no run-up "
            "to a failure for the model to catch. Precision and recall are undefined here, "
            "and reporting them as 0 or 100 would be misleading."
            + (
                f" ({excluded} readings were taken while an incident was already open; those "
                f"are left out, because by then there is nothing left to predict.)"
                if excluded
                else ""
            )
        )

    precision, recall, f1, _ = precision_recall_fscore_support(
        labels, predicted, average="binary", zero_division=0
    )
    true_positive = int(((predicted == 1) & (labels == 1)).sum())
    false_positive = int(((predicted == 1) & (labels == 0)).sum())
    false_negative = int(((predicted == 0) & (labels == 1)).sum())

    # Reported separately, and never mixed into precision or recall: how often
    # the model flagged a reading taken while a failure was already happening.
    # That is DETECTION, not prediction. It is shown because a low number here
    # has a clear cause worth seeing - it means the model has been trained on
    # enough of this behaviour to think it is normal for this machine.
    during = all_labels == EXCLUDED
    detected_during = int(all_predicted[during].sum()) if during.any() else 0

    return {
        "readings_excluded_already_failed": excluded,
        "flagged_while_already_failing": detected_during,
        "precision": round(float(precision), 3),
        "recall": round(float(recall), 3),
        "f1": round(float(f1), 3),
        "test_rows": int(len(labels)),
        "rows_before_a_real_incident": positives,
        "flagged_by_model": int(predicted.sum()),
        "true_positives": true_positive,
        "false_positives": false_positive,
        "false_negatives": false_negative,
        "lead_minutes": LEAD_MINUTES,
    }, (
        f"Measured on the newest {len(test_x)} readings, which the model never saw during "
        f"training. A reading counts as 'a failure was coming' when a real incident opened "
        f"within the next {LEAD_MINUTES} minutes. "
        + (
            f"{excluded} readings taken while an incident was already open are left out, "
            f"because by then the failure has happened and there is nothing to predict. "
            if excluded
            else ""
        )
        + "The saved model was then refitted on every usable reading, so these scores "
        "describe the method, measured fairly, rather than the exact saved file."
    )


def _span_minutes(timestamps: list[datetime]) -> float:
    if len(timestamps) < 2:
        return 0.0
    return (timestamps[-1] - timestamps[0]).total_seconds() / 60


def _parse(value: Any) -> datetime | None:
    if value is None:
        return None
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
