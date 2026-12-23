"""The Phase 3 endpoints. SIMULATED DATA: see fakes.py.

Covers the prediction, model and training endpoints, and the rule that a
forecast is never mixed in with the incidents that really happened.
"""

import asyncio

from fastapi.testclient import TestClient

from app.main import app, get_db
from app.ml.risk import RUNS_TO_CONFIRM

from .fakes import lifelike, recent, seed, unreachable_postgres

client = TestClient(app)


def run():
    return client.post("/api/orchestrator/run").json()


def run_until_confirmed():
    """A predicted failure opens only after RUNS_TO_CONFIRM runs agree."""
    record = None
    for _ in range(RUNS_TO_CONFIRM):
        record = run()
    return record


# --- the model, before anything is trained -----------------------------------


def test_model_info_says_plainly_that_nothing_is_trained_yet():
    body = client.get("/api/model/info").json()
    assert body["trained"] is False
    assert "No model has been trained yet" in body["message"]
    assert body["requirements"]["minimum_minutes"] == 60
    # No invented version or accuracy may appear anywhere in the answer.
    assert "version" not in body and "evaluation" not in body


def test_predictions_still_work_without_a_model_and_say_anomaly_is_off():
    """Thresholds and trends work from the first run; the model is extra."""
    record = run()
    prediction = record["state"]["prediction"]
    assert prediction["model_version"] is None
    assert prediction["anomaly"]["available"] is False
    assert "No model has been trained yet" in prediction["anomaly"]["reason"]
    # Scores are still produced, from the limits.
    assert prediction["overall"]["risk"] > 0
    assert {m["metric"] for m in prediction["metrics"]} == {
        "cpu", "memory", "disk", "network", "load"
    }


# --- training ----------------------------------------------------------------


def test_training_with_no_history_is_refused_with_the_real_numbers():
    response = client.post("/api/predict/train")
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "not_enough_training_data"
    assert error["usable_rows"] == 0
    assert error["required_minutes"] == 60
    assert error["hint"]


def test_training_on_enough_stored_history_returns_a_real_model(db):
    seed(db, lifelike(300))  # 75 minutes of made-up but varied readings
    body = client.post("/api/predict/train").json()

    assert body["trained"] is True
    assert body["version"] == "v1"
    assert body["training"]["samples_total"] == 291
    assert body["trained_at"]
    assert len(body["feature_names"]) == 20

    # And the model is now reported by the info endpoint.
    info = client.get("/api/model/info").json()
    assert info["version"] == "v1" and info["trained"] is True
    assert info["last_attempt"]["status"] == "trained"


def test_training_reports_no_accuracy_when_there_was_nothing_to_measure(db):
    seed(db, lifelike(300))
    body = client.post("/api/predict/train").json()
    assert body["evaluation"] is None
    assert "no incident began" in body["evaluation_note"].lower()


def test_a_refused_training_is_remembered_as_the_last_attempt():
    client.post("/api/predict/train")  # refused: no data
    info = client.get("/api/model/info").json()
    assert info["last_attempt"]["status"] == "refused"
    assert "no stored metric snapshots" in info["last_attempt"]["reason"]


def test_a_trained_model_is_used_by_the_next_prediction(db):
    # The history must reach up to now, or the agent cannot build a feature row
    # for the newest reading and says so instead of guessing.
    seed(db, recent(300))
    client.post("/api/predict/train")
    prediction = run()["state"]["prediction"]
    assert prediction["model_version"] == "v1"
    assert prediction["anomaly"]["available"] is True
    assert prediction["anomaly"]["is_anomaly"] in (True, False)
    assert prediction["anomaly"]["decision_value"] is not None


def test_training_twice_is_refused_while_one_is_running(orchestrator):
    asyncio.run(orchestrator._training_lock.acquire())
    response = client.post("/api/predict/train")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "training_in_progress"


# --- current predictions ------------------------------------------------------


def test_current_predictions_before_any_run_says_so():
    body = client.get("/api/predictions/current").json()
    assert body["prediction"] is None
    assert "No prediction has been made yet" in body["message"]


def test_current_predictions_after_a_run():
    run()
    body = client.get("/api/predictions/current").json()
    assert body["source"] == "last_run"
    assert body["prediction"]["overall"]["risk"] >= 0
    assert body["run_id"]


def test_current_predictions_are_recovered_from_the_database_after_a_restart(
    prometheus, db, store
):
    from app.orchestrator import OrchestratorService
    from app.main import get_orchestrator

    run()
    fresh = OrchestratorService(  # a "restarted" backend: nothing in memory
        prometheus.agent(), db, 15, store=store, retrain_enabled=False
    )
    app.dependency_overrides[get_orchestrator] = lambda: fresh

    body = client.get("/api/predictions/current").json()
    assert body["source"] == "database"
    assert len(body["prediction"]["metrics"]) == 5


# --- stored predictions --------------------------------------------------------


def test_every_run_stores_one_prediction_row_per_metric():
    run()
    body = client.get("/api/predictions/history?range=1h").json()
    assert body["count"] == 5
    assert {p["metric"] for p in body["predictions"]} == {
        "cpu", "memory", "disk", "network", "load"
    }
    first = body["predictions"][0]
    assert first["run_id"] and first["reason"]
    assert 0 <= first["risk"] <= 100


def test_prediction_history_can_be_filtered_by_metric():
    run()
    run()
    body = client.get("/api/predictions/history?metric=cpu").json()
    assert body["count"] == 2 and {p["metric"] for p in body["predictions"]} == {"cpu"}


def test_prediction_history_rejects_an_unknown_metric_or_range():
    assert client.get("/api/predictions/history?metric=banana").status_code == 422
    assert client.get("/api/predictions/history?range=banana").status_code == 422


def test_prediction_history_is_empty_not_invented_before_any_run():
    body = client.get("/api/predictions/history").json()
    assert body == {"range": "1h", "metric": None, "count": 0, "predictions": []}


# --- predicted incidents, kept apart from real ones ------------------------------


def test_one_high_reading_alone_opens_nothing(prometheus):
    """The confirmation delay, end to end: a single run changes nothing."""
    prometheus.disk = 88.0
    record = run()
    assert record["route"] != "remediate"
    assert client.get("/api/predicted-incidents").json()["predicted_incidents"] == []


def test_a_high_risk_opens_a_predicted_incident_and_routes_to_remediation(prometheus):
    # Disk at 88% is below its 90% critical limit, so no REAL critical incident
    # opens, but it is 98% of the way there, which is a predicted failure.
    prometheus.disk = 88.0
    record = run_until_confirmed()

    assert record["route"] == "remediate"
    assert "Predicted failure" in record["route_reason"]

    predicted = client.get("/api/predicted-incidents?status=open").json()["predicted_incidents"]
    assert [p["metric"] for p in predicted] == ["disk"]
    assert predicted[0]["severity"] == "critical"
    assert predicted[0]["risk"] > 90
    assert predicted[0]["reason"]

    # The real incidents table must show the warning, and NOT the forecast.
    real = client.get("/api/incidents").json()["incidents"]
    assert [(i["metric"], i["severity"]) for i in real] == [("disk", "warning")]


def test_a_predicted_incident_closes_once_the_risk_falls(prometheus):
    prometheus.disk = 88.0
    run_until_confirmed()
    assert client.get("/api/predicted-incidents?status=open").json()["predicted_incidents"]

    prometheus.disk = 10.0  # the problem went away
    run_until_confirmed()
    assert client.get("/api/predicted-incidents?status=open").json()["predicted_incidents"] == []
    resolved = client.get("/api/predicted-incidents?status=resolved").json()
    assert len(resolved["predicted_incidents"]) == 1
    assert resolved["predicted_incidents"][0]["resolved_at"] is not None


def test_repeated_runs_keep_one_predicted_incident(prometheus):
    prometheus.disk = 88.0
    for _ in range(RUNS_TO_CONFIRM + 3):
        run()
    assert len(client.get("/api/predicted-incidents").json()["predicted_incidents"]) == 1


def test_predicted_incidents_reject_an_unknown_status():
    assert client.get("/api/predicted-incidents?status=banana").status_code == 422


# --- failures ------------------------------------------------------------------


def test_prometheus_down_makes_no_prediction_rather_than_a_made_up_one(prometheus):
    prometheus.down = True
    record = run()
    assert record["state"]["prediction"] is None
    assert client.get("/api/predictions/history").json()["count"] == 0
    # The skipped prediction is recorded as an action, honestly labelled.
    actions = {a["agent_name"]: a for a in client.get("/api/agent-actions").json()["actions"]}
    assert actions["predict"]["status"] == "skipped"
    assert "monitoring failed" in actions["predict"]["details"]["note"]


def test_an_old_score_is_never_shown_as_current_while_prometheus_is_down(prometheus):
    """Found in Phase 7 on the running stack: after Prometheus stopped, the
    newest run could not score, and /api/predictions/current answered with the
    last STORED score (source "database"), shown as "Risk right now"."""
    run()  # a normal run: a score is made and stored
    assert client.get("/api/predictions/current").json()["source"] == "last_run"

    prometheus.down = True
    run()  # this run cannot score
    body = client.get("/api/predictions/current").json()
    assert body["prediction"] is None
    assert body["source"] is None
    assert "No current risk score" in body["message"]
    assert "Prometheus" in body["message"]  # says why

    prometheus.down = False
    run()
    assert client.get("/api/predictions/current").json()["source"] == "last_run"


def test_the_new_endpoints_report_a_database_outage_clearly():
    app.dependency_overrides[get_db] = unreachable_postgres
    for path in ["/api/predictions/history", "/api/predicted-incidents"]:
        response = client.get(path)
        assert response.status_code == 503, path
        assert response.json()["error"]["code"] == "database_unreachable"


def test_training_reports_a_database_outage_clearly(prometheus, store):
    """The orchestrator holds its own database handle, so it gets its own one."""
    from app.main import get_orchestrator
    from app.orchestrator import OrchestratorService

    broken = OrchestratorService(
        prometheus.agent(), unreachable_postgres(), 15, store=store, retrain_enabled=False
    )
    app.dependency_overrides[get_orchestrator] = lambda: broken

    response = client.post("/api/predict/train")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unreachable"
    # And the model endpoint still answers rather than failing with it.
    assert client.get("/api/model/info").json()["trained"] is False
