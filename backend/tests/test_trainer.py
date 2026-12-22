"""The training pipeline (Phase 3). SIMULATED DATA: see fakes.py.

The point of these tests is the honesty of the pipeline:
  * it refuses to train on too little data, and says exactly what is missing
  * it reports no accuracy at all when there is nothing to measure against,
    rather than a 0 or a 100 that would look like a real measurement
  * when it does report scores, they come from readings the model never saw
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.ml import features, trainer
from app.ml.model_store import ModelStore

from .fakes import lifelike, snapshots

START = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def incident(opened_minutes: float, resolved_minutes: float | None = None, metric="cpu"):
    """A real-incident record, timed in minutes from the start of the series."""
    return {
        "id": 1,
        "metric": metric,
        "severity": "critical",
        "value": 95.0,
        "threshold": 85.0,
        "status": "resolved" if resolved_minutes is not None else "open",
        "opened_at": (START + timedelta(minutes=opened_minutes)).isoformat(),
        "resolved_at": (
            None if resolved_minutes is None
            else (START + timedelta(minutes=resolved_minutes)).isoformat()
        ),
    }


def train(rows, incidents=None, store=None, minutes=60, min_rows=50, step=15):
    return trainer.train(
        rows, incidents or [], store, poll_interval_seconds=step,
        min_minutes=minutes, min_rows=min_rows,
    )


# --- refusing to train -------------------------------------------------------


def test_no_data_at_all_is_refused_with_a_useful_message(store):
    with pytest.raises(trainer.NotEnoughData) as caught:
        train([], store=store)
    error = caught.value.to_dict()
    assert error["code"] == "not_enough_training_data"
    assert "no stored metric snapshots" in error["message"]
    assert "orchestrator" in error["hint"]
    assert error["usable_rows"] == 0
    assert not store.exists()  # nothing was saved


def test_too_few_rows_is_refused_and_says_how_many_there_are(store):
    with pytest.raises(trainer.NotEnoughData) as caught:
        train(snapshots(30), store=store, min_rows=50)
    error = caught.value.to_dict()
    # 30 readings minus the 9 warm-up rows = 21 usable.
    assert "21 of 30 stored snapshots" in error["message"]
    assert "50 are needed" in error["message"]
    assert error["usable_rows"] == 21 and error["required_rows"] == 50
    assert "snapshots an hour" in error["hint"]


def test_too_short_a_period_is_refused_even_with_plenty_of_rows(store):
    """200 readings 1 second apart is only 3 minutes of history."""
    with pytest.raises(trainer.NotEnoughData) as caught:
        train(snapshots(200, step_seconds=1), store=store, minutes=60, step=1)
    error = caught.value.to_dict()
    assert "only cover 3 minutes" in error["message"]
    assert "at least 60 minutes" in error["message"]
    assert "57 more minutes" in error["hint"]


def test_all_readings_missing_is_refused_with_its_own_message(store):
    rows = snapshots(300, cpu=None, memory=None, disk=None, network=None, load=None)
    with pytest.raises(trainer.NotEnoughData) as caught:
        train(rows, store=store)
    assert "missing from more than half" in caught.value.message
    assert "targets" in caught.value.hint  # points at the Prometheus targets page


# --- labelling ---------------------------------------------------------------


def test_only_the_run_up_to_a_failure_is_labelled_as_predictable():
    """The lead window is what makes this a test of prediction."""
    times = [START + timedelta(minutes=i) for i in range(60)]
    labels = trainer.label_rows(times, [incident(30, 40)], lead_minutes=10)

    assert labels[19] == 0  # 11 minutes before it opened: calm
    assert labels[20] == 1  # exactly 10 minutes before: the run-up
    assert labels[29] == 1  # the minute before it opened
    # Once it has happened there is nothing left to predict, so these readings
    # count neither for nor against the model.
    assert labels[30] == trainer.EXCLUDED
    assert labels[35] == trainer.EXCLUDED
    assert labels[40] == trainer.EXCLUDED  # the minute it resolved
    assert labels[41] == 0  # afterwards: calm again


def test_an_unresolved_incident_excludes_everything_after_it():
    """An incident left open for hours must not swamp the evaluation."""
    times = [START + timedelta(minutes=i) for i in range(60)]
    labels = trainer.label_rows(times, [incident(30, None)], lead_minutes=10)
    assert labels[-1] == trainer.EXCLUDED
    assert (labels == 1).sum() == 10  # only the run-up counts


def test_a_run_up_is_kept_even_when_it_sits_inside_an_earlier_incident():
    times = [START + timedelta(minutes=i) for i in range(60)]
    # One incident open from 20-40, another opening at 45.
    labels = trainer.label_rows(
        times, [incident(20, 40), {**incident(45, 50), "id": 2}], lead_minutes=10
    )
    assert labels[38] == 1  # run-up to the second, during the first
    assert labels[30] == trainer.EXCLUDED


def test_no_incidents_means_no_positive_labels():
    times = [START + timedelta(minutes=i) for i in range(10)]
    assert trainer.label_rows(times, []).sum() == 0


# --- training that succeeds --------------------------------------------------


def test_training_on_enough_data_saves_a_model_with_real_counts(store):
    # 300 readings, 15 seconds apart = 75 minutes of history.
    model = train(lifelike(300), store=store)

    assert store.exists()
    assert model.version == "v1"
    assert model.feature_names == features.feature_names()
    assert model.metrics_used == features.METRICS

    facts = model.training
    assert facts["snapshots_read"] == 300
    assert facts["samples_total"] == 300 - (features.WINDOW - 1)
    assert facts["samples_train"] + facts["samples_test"] == facts["samples_total"]
    assert facts["span_minutes"] == pytest.approx(72.5)
    assert facts["random_state"] == trainer.RANDOM_STATE


def test_the_version_number_goes_up_on_each_retrain(store):
    rows = lifelike(300)
    assert train(rows, store=store).version == "v1"
    assert train(rows, store=store).version == "v2"
    assert ModelStore(store.path).load().version == "v2"


def test_a_saved_model_can_be_loaded_and_used(store):
    rows = lifelike(300)
    train(rows, store=store)
    loaded = ModelStore(store.path).load()
    assert loaded is not None

    row = features.latest_feature_row(rows, loaded.metrics_used)
    scaled = loaded.scaler.transform(row.reshape(1, -1))
    assert loaded.forest.predict(scaled)[0] in (-1, 1)


# --- the honest evaluation ---------------------------------------------------


def test_no_incidents_means_no_accuracy_is_reported(store):
    """This is the heart of it: nothing to measure means no numbers."""
    model = train(lifelike(300), incidents=[], store=store)

    assert model.evaluation is None
    assert "no incident began during the test period" in model.evaluation_note.lower()
    assert "misleading" in model.evaluation_note
    # And the reported info carries that explanation, not a fake score.
    info = model.info()
    assert info["evaluation"] is None
    assert info["evaluation_note"]


def test_real_scores_are_reported_when_an_incident_falls_in_the_test_period(store):
    """A CPU spike near the end, with a matching incident, is measurable."""
    # 75 minutes of readings; the last 30% (the test period) starts at ~52 min.
    rows = lifelike(300, spike_from=270)
    # The real incident opened when the spike began, at reading 270 = 67.5 min.
    model = train(rows, incidents=[incident(67.5, None)], store=store)

    evaluation = model.evaluation
    assert evaluation is not None
    for name in ("precision", "recall", "f1"):
        assert 0.0 <= evaluation[name] <= 1.0
    assert evaluation["rows_before_a_real_incident"] > 0
    assert evaluation["lead_minutes"] == trainer.LEAD_MINUTES
    # The counts must add up to what was actually flagged.
    assert (
        evaluation["true_positives"] + evaluation["false_positives"]
        == evaluation["flagged_by_model"]
    )
    assert "never saw during training" in model.evaluation_note


def test_the_model_notices_an_obvious_spike_it_was_never_trained_on(store):
    """A real check that the learning works, not just that it runs."""
    rows = lifelike(300, spike_from=280)
    model = train(rows, incidents=[incident(70, None)], store=store)
    # Recall is the share of the run-up it caught. On a spike this stark the
    # model should catch at least some of it.
    assert model.evaluation["recall"] > 0.0


def test_a_tiny_test_period_is_reported_as_not_measured(store):
    """Few enough test rows and the score would be noise, so none is given."""
    # 72 readings a minute apart: 63 usable, covering 62 minutes, of which
    # 19 are held back - just under the minimum of 20.
    rows = lifelike(72)
    rows = [{**row, "timestamp": t["timestamp"]}
            for row, t in zip(rows, snapshots(72, step_seconds=60))]
    model = train(rows, incidents=[incident(60, None)], store=store, step=60)
    assert model.evaluation is None
    assert "held back for testing" in model.evaluation_note


def test_perfectly_flat_data_is_refused_because_nothing_can_be_learned(store):
    """A model trained on unchanging data flags nothing, so it is not saved.

    This was found by testing: with a perfectly constant baseline the forest
    missed a 95% CPU spike completely, because there was no variation to split
    on. Refusing is honest; saving it would look like a working detector.
    """
    rows = snapshots(300, cpu=10.0, memory=20.0, disk=30.0, network=1000.0, load=0.5)
    with pytest.raises(trainer.NotEnoughData) as caught:
        train(rows, store=store)
    error = caught.value.to_dict()
    assert error["code"] == "no_variation_in_training_data"
    assert "no variation" in error["message"]
    assert "flag nothing" in error["message"]
    assert not store.exists()


def test_features_that_never_change_are_listed_in_the_training_facts(store):
    """Disk barely moves here, so it is reported as contributing nothing."""
    rows = lifelike(300)
    rows = [{**row, "disk": 30.0} for row in rows]  # a perfectly flat disk
    model = train(rows, store=store)
    constant = model.training["constant_features"]
    assert "disk_value" in constant and "disk_rate" in constant
    assert "cpu_value" not in constant
