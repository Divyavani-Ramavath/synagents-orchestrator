"""Early-warning track record: every group, the matching rules, empty data and
"Not measured". All data here is SIMULATED test data built by hand."""

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.models import Incident, PredictedIncident, Prediction, RemediationAction
from app.main import app
from app.ml import track_record as tr
from app.ml.track_record import Rows

client = TestClient(app)
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(minutes=60)
LATER = T0 + timedelta(days=1)  # every window has ended
FORECASTING = {"cpu": T0 - HOUR, "memory": T0 - HOUR, "disk": T0 - HOUR,
               "container_cpu": T0 - HOUR}
C = "synagents-demo-v1"


def warn(id, minutes=0, metric="cpu", target=None):
    return {"id": id, "metric": metric, "target": target, "severity": "warning",
            "risk": 70.0, "opened_at": T0 + timedelta(minutes=minutes)}


def inc(id, minutes, metric="cpu", target=None):
    return {"id": id, "metric": metric, "target": target, "severity": "warning",
            "opened_at": T0 + timedelta(minutes=minutes)}


def fix(id, minutes, target=C, source="incident", incident_id=99, status="succeeded"):
    return {"id": id, "action": "restart_container", "target": target, "status": status,
            "source": source, "incident_id": incident_id,
            "executed_at": T0 + timedelta(minutes=minutes)}


def judge(warnings=(), incidents=(), fixes=(), first=None, now=LATER):
    return tr.judge(Rows(list(warnings), list(incidents), list(fixes),
                         FORECASTING if first is None else first), now, HOUR)


def groups(result):
    return {w["id"]: w["group"] for w in result["warnings"]}


# --- each group ---------------------------------------------------------------


def test_a_warning_followed_by_an_incident_is_correct():
    r = judge([warn(1)], [inc(10, 25)])
    assert groups(r) == {1: "correct"}
    w = r["warnings"][0]
    assert w["incident_id"] == 10 and w["warning_seconds"] == 25 * 60
    assert r["host"]["correct"] == 1 and r["host"]["incidents_warned"] == 1


def test_a_warning_with_no_incident_and_no_fix_is_a_false_alarm():
    r = judge([warn(1)], [])
    assert groups(r) == {1: "false_alarm"}
    assert r["host"]["false_alarm"] == 1


def test_a_fix_before_any_incident_is_acted_on_early_never_correct():
    r = judge([warn(1, metric="container_cpu", target=C)], [], [fix(5, 10)])
    assert groups(r) == {1: "acted_on_early"}
    s = r["containers"]
    assert s["acted_on_early"] == 1 and s["correct"] == 0
    assert s["precision"] is None and s["precision_text"] == "Not measured"
    assert r["warnings"][0]["fix_id"] == 5


def test_a_fix_proposed_for_a_host_warning_counts_as_acted_on_early():
    f = fix(5, 10, target="/tmp", source="predicted", incident_id=1)
    assert groups(judge([warn(1, metric="disk")], [], [f])) == {1: "acted_on_early"}


def test_a_warning_whose_window_has_not_ended_is_too_recent():
    r = judge([warn(1)], [], now=T0 + timedelta(minutes=30))
    assert groups(r) == {1: "too_recent"}
    assert r["host"]["too_recent"] == 1
    assert r["host"]["precision"] is None  # too recent is not judged


def test_a_too_recent_warning_with_a_fix_stays_too_recent():
    r = judge([warn(1, metric="container_cpu", target=C)], [], [fix(5, 10)],
              now=T0 + timedelta(minutes=30))
    assert groups(r) == {1: "too_recent"}


def test_an_incident_that_followed_wins_over_a_fix():
    r = judge([warn(1, metric="container_cpu", target=C)],
              [inc(10, 20, metric="container_cpu", target=C)], [fix(5, 10)])
    assert groups(r) == {1: "correct"}


def test_an_incident_already_followed_is_correct_even_if_the_window_is_open():
    r = judge([warn(1)], [inc(10, 5)], now=T0 + timedelta(minutes=10))
    assert groups(r) == {1: "correct"}


def test_every_warning_is_in_exactly_one_group():
    ws = [warn(1), warn(2, 200), warn(3, 400, "container_cpu", C), warn(4, 2000)]
    r = judge(ws, [inc(10, 30)], [fix(5, 410)], now=T0 + timedelta(minutes=2010))
    s = {k: r["host"][k] + r["containers"][k] for k in tr.GROUPS}
    assert sum(s.values()) == len(ws) == len(r["warnings"])
    assert groups(r) == {1: "correct", 2: "false_alarm", 3: "acted_on_early", 4: "too_recent"}


# --- fixes that do not count --------------------------------------------------


def test_fixes_outside_the_window_or_on_another_container_do_not_count():
    w = warn(1, metric="container_cpu", target=C)
    for f in (fix(5, -5), fix(5, 61), fix(5, 10, target="synagents-demo-v2")):
        assert groups(judge([w], [], [f])) == {1: "false_alarm"}, f


def test_a_host_warning_is_not_acted_on_by_an_unrelated_container_restart():
    assert groups(judge([warn(1)], [], [fix(5, 10)])) == {1: "false_alarm"}


def test_only_fixes_that_really_ran_are_loaded(db):
    def work(s):
        for i, (status, ro, ran) in enumerate([("succeeded", False, True), ("failed", False, True),
                                               ("rejected", False, False), ("expired", False, False),
                                               ("not_needed", False, False),
                                               ("succeeded", True, True), ("dry_run", False, True)]):
            s.add(RemediationAction(source="incident", incident_id=100 + i, metric="container_cpu",
                                    playbook_id="p", action="restart_container", target=C,
                                    read_only=ro, reason="r", risk="low", status=status,
                                    expires_at=T0, executed_at=T0 if ran else None))
    asyncio.run(db.run(work))
    rows = asyncio.run(db.run(tr.load))
    assert sorted(f["status"] for f in rows.fixes) == ["failed", "succeeded"]


# --- matching rules -----------------------------------------------------------


def test_the_incident_must_open_after_the_warning():
    assert groups(judge([warn(1, 10)], [inc(10, 5)])) == {1: "false_alarm"}
    assert groups(judge([warn(1, 10)], [inc(10, 10)])) == {1: "false_alarm"}  # same moment


def test_the_sixty_minute_window_edge():
    assert groups(judge([warn(1)], [inc(10, 60)])) == {1: "correct"}
    assert groups(judge([warn(1)], [inc(10, 61)])) == {1: "false_alarm"}


def test_metric_and_target_must_both_match():
    assert groups(judge([warn(1)], [inc(10, 5, metric="memory")])) == {1: "false_alarm"}
    w = warn(1, metric="container_cpu", target=C)
    assert groups(judge([w], [inc(10, 5, "container_cpu", "synagents-demo-v2")])) == {1: "false_alarm"}
    assert groups(judge([w], [inc(10, 5, "container_cpu", None)])) == {1: "false_alarm"}


def test_one_incident_is_claimed_by_only_one_warning():
    r = judge([warn(1, 0), warn(2, 10)], [inc(10, 20)])
    assert groups(r) == {1: "correct", 2: "false_alarm"}
    assert r["host"]["incidents_warned"] == 1


def test_one_warning_claims_only_the_earliest_incident():
    r = judge([warn(1)], [inc(10, 10), inc(11, 20)])
    assert groups(r) == {1: "correct"} and r["warnings"][0]["incident_id"] == 10
    assert r["host"]["incidents_warned"] == 1 and r["host"]["incidents_missed"] == 1


def test_a_repeat_warning_whose_incident_was_claimed_is_a_false_alarm_not_acted_on():
    # The live case of warnings #40/#41: #40 claims the incident, then a fix runs
    # AFTER that incident. #41 is not correct (one-to-one) and not acted on early
    # (the fix did not come before every incident): a counted repeat false alarm.
    ws = [warn(1, 0, "container_cpu", C), warn(2, 7, "container_cpu", C)]
    r = judge(ws, [inc(10, 9, "container_cpu", C)], [fix(5, 16, source="predicted", incident_id=2)])
    assert groups(r) == {1: "correct", 2: "false_alarm"}
    w2 = next(w for w in r["warnings"] if w["id"] == 2)
    assert w2["repeat_of_incident"] == 10 and w2["fix_id"] is None
    assert r["containers"]["repeat_warnings"] == 1


def test_a_fix_before_the_first_incident_still_counts_as_acted_on_early():
    ws = [warn(1, 0, "container_cpu", C), warn(2, 7, "container_cpu", C)]
    r = judge(ws, [inc(10, 20, "container_cpu", C)], [fix(5, 10)])
    assert groups(r) == {1: "correct", 2: "acted_on_early"}


def test_a_second_warning_can_claim_the_next_incident():
    r = judge([warn(1, 0), warn(2, 15)], [inc(10, 10), inc(11, 20)])
    assert groups(r) == {1: "correct", 2: "correct"}
    assert {w["incident_id"] for w in r["warnings"]} == {10, 11}


# --- missed incidents ---------------------------------------------------------


def test_an_incident_with_no_warning_is_missed():
    r = judge([], [inc(10, 5)])
    assert r["host"]["incidents_missed"] == 1
    assert r["host"]["recall"] == 0.0  # a real 0%: one incident, none warned
    assert r["incidents"][0]["status"] == "missed"


def test_incidents_before_forecasting_began_are_not_missed():
    first = {"cpu": T0 + HOUR}
    r = judge([], [inc(10, 5), inc(11, 90)], first=first)
    assert r["host"]["incidents_before_forecasting"] == 1
    assert r["host"]["incidents_missed"] == 1


def test_an_incident_on_a_metric_with_no_forecast_at_all_is_before_forecasting():
    r = judge([], [inc(10, 5)], first={})
    assert r["host"]["incidents_before_forecasting"] == 1 and r["host"]["recall"] is None


def test_warnings_on_metrics_without_a_limit_are_false_alarms_and_counted_as_such():
    r = judge([warn(1, metric="load"), warn(2, metric="network")], [])
    assert groups(r) == {1: "false_alarm", 2: "false_alarm"}
    assert r["host"]["warnings_on_metrics_without_limit"] == 2
    assert r["host"]["by_metric"]["load"]["false_alarm"] == 1


# --- numbers ------------------------------------------------------------------


def test_precision_recall_and_median():
    ws = [warn(1, 0), warn(2, 100), warn(3, 200), warn(4, 300)]
    incs = [inc(10, 10), inc(11, 130), inc(12, 500)]
    s = judge(ws, incs)["host"]
    assert (s["correct"], s["false_alarm"], s["incidents_missed"]) == (2, 2, 1)
    assert s["precision"] == 0.5
    assert s["recall"] == 2 / 3
    assert s["median_warning_seconds"] == (10 * 60 + 30 * 60) / 2
    assert s["precision_text"] is None and s["recall_text"] is None


def test_empty_data_is_not_measured_never_zero_or_hundred():
    r = judge()
    for part in ("host", "containers"):
        s = r[part]
        assert s["warnings"] == 0 and s["incidents_missed"] == 0
        assert s["precision"] is None and s["recall"] is None
        assert s["median_warning_seconds"] is None
        assert s["precision_text"] == s["recall_text"] == s["median_warning_text"] == "Not measured"
    assert r["warnings"] == [] and r["incidents"] == []


def test_only_false_alarms_give_a_real_zero_precision():
    s = judge([warn(1)], [])["host"]
    assert s["precision"] == 0.0 and s["precision_text"] is None
    assert s["recall"] is None and s["recall_text"] == "Not measured"


def test_host_and_containers_are_separate_and_containers_are_simulated():
    r = judge([warn(1), warn(2, metric="container_cpu", target=C)],
              [inc(10, 5), inc(11, 5, "container_cpu", C)])
    assert r["host"]["correct"] == 1 and r["containers"]["correct"] == 1
    assert "SIMULATED" in r["containers"]["label"]
    assert {w["id"]: w["simulated"] for w in r["warnings"]} == {1: False, 2: True}
    assert "not the ML model alone" in r["measures"]


# --- the API: read-only -------------------------------------------------------


def _count(db):
    def work(s):
        return [s.scalar(select(func.count()).select_from(m))
                for m in (Incident, PredictedIncident, RemediationAction, Prediction)]
    return asyncio.run(db.run(work))


def test_the_endpoint_on_an_empty_database_says_not_measured():
    body = client.get("/api/predictions/track-record").json()
    assert body["window_minutes"] == 60
    assert body["host"]["precision"] is None and body["host"]["precision_text"] == "Not measured"


def test_the_endpoint_reads_stored_rows_and_changes_nothing(db):
    def work(s):
        s.add(Prediction(metric="cpu", target=None, risk=10.0, created_at=T0 - HOUR, reason=""))
        s.add(PredictedIncident(metric="cpu", target=None, severity="warning", risk=80.0,
                                reason="r", status="resolved", opened_at=T0))
        s.add(Incident(severity="warning", metric="cpu", target=None, value=95.0,
                       threshold=90.0, status="resolved", opened_at=T0 + timedelta(minutes=5)))
    asyncio.run(db.run(work))
    before = _count(db)
    body = client.get("/api/predictions/track-record").json()
    assert _count(db) == before
    assert body["host"]["correct"] == 1 and body["host"]["median_warning_seconds"] == 300
    assert body["host"]["precision"] == 1.0 and body["host"]["recall"] == 1.0
    assert client.post("/api/predictions/track-record").status_code == 405
