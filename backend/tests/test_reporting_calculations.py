"""Phase 6: every figure in a report, checked against hand-worked numbers.

SIMULATED DATA: the fixed history in report_data.py. The expected values
here are copied from the hand calculations written next to those rows.
"""

import asyncio
from datetime import timedelta

import pytest

from app.reporting import builder, periods

from .report_data import DAY, NOW, at, seed


@pytest.fixture
def day_report(db):
    asyncio.run(seed(db))
    period = periods.daily(DAY.date(), "UTC", NOW)
    return asyncio.run(db.run(lambda s: builder.build_period_report(s, period, NOW, 15)))


def test_average_and_peak_of_each_metric_skip_missing_readings(day_report):
    m = day_report["metrics"]
    assert m["snapshots"] == 4  # the two OUTSIDE rows are left out
    cpu, mem, disk, net = (m["metrics"][k] for k in ("cpu", "memory", "disk", "network"))
    # cpu: 10, 20, 90 and one NULL -> 3 readings, (10+20+90)/3 = 40
    assert (cpu["readings"], cpu["average"], cpu["peak"]) == (3, 40.0, 90.0)
    assert cpu["peak_at"] == at(10, 0, 30).isoformat()
    assert (mem["readings"], mem["average"], mem["peak"]) == (3, 50.0, 60.0)
    assert mem["peak_at"] == at(10, 0, 45).isoformat()
    # A tie: every disk reading is 50, so the FIRST one is the peak's time.
    assert (disk["readings"], disk["average"], disk["peak"]) == (4, 50.0, 50.0)
    assert disk["peak_at"] == at(10).isoformat()
    assert (net["readings"], net["average"], net["peak"]) == (3, 2000.0, 3000.0)


def test_monitoring_gaps_and_coverage(day_report):
    mon = day_report["monitoring"]
    # 00:00 -> 10:00:00 = 36000 s, then 10:00:45 -> 24:00 = 50355 s. 15 s steps are no gap.
    assert [g["seconds"] for g in mon["gaps"]] == [36000.0, 50355.0]
    assert mon["gap_seconds"] == 86355.0 and mon["longest_gap_seconds"] == 50355.0
    assert mon["coverage_percent"] == round(100 * (1 - 86355 / 86400), 2)  # 0.05
    assert (mon["failed_runs"], mon["most_common_error"], mon["most_common_error_count"]) == (
        3, "Monitoring failed: A", 2)


def test_incidents_by_severity_and_mean_time_to_resolve(day_report):
    inc = day_report["incidents"]
    assert inc["total"] == 3  # #9 opened the day before, #4 the day after: both left out
    assert inc["by_severity"] == {"critical": 2, "warning": 1}
    assert (inc["resolved"], inc["still_open"]) == (2, 1)
    assert inc["mean_time_to_resolve_seconds"] == 1200.0  # (600 + 1800) / 2
    assert inc["longest_to_resolve_seconds"] == 1800.0
    assert inc["on_demo_app_simulated"] == 1
    assert [i["simulated"] for i in inc["list"]] == [False, False, True]


def test_predictions_followed_by_a_real_incident(day_report):
    pred = day_report["predictions"]
    assert (pred["opened"], pred["followed_by_incident"], pred["not_followed"]) == (3, 2, 1)
    # P3 (23:30) is matched to incident #4, which opened AFTER the day ended.
    assert {p["id"]: p["followed_by_incident"] for p in pred["list"]} == {1: 1, 2: None, 3: 4}
    # #2 memory at 12:00, and #3 container_cpu (forecast too since early warnings).
    assert pred["incidents_without_warning"] == 2
    assert pred["risk_scores"] == {"scores": 4, "average_risk": 35.0, "peak_risk": 80.0,
                                   "runs_scored": 2}


def test_remediation_outcomes(day_report):
    rem = day_report["remediation"]
    assert rem["total"] == 6
    assert (rem["approved"], rem["rejected"], rem["expired"], rem["succeeded"], rem["failed"]) \
        == (3, 1, 1, 2, 1)
    assert (rem["dry_run"], rem["auto_run_read_only"]) == (1, 1)


def test_deployments_and_rollbacks(day_report):
    dep = day_report["deployments"]
    assert (dep["total"], dep["deployments"], dep["manual_rollbacks"],
            dep["automatic_rollbacks"]) == (5, 4, 1, 1)
    assert {k: v for k, v in dep["by_status"].items() if v} == {
        "succeeded": 2, "rolled_back": 1, "failed": 1, "rejected": 1}
    assert dep["blocked_requests"] == 2  # the third BLOCKED event is the next day
    assert dep["simulated_fault_versions"] == 1


def test_simulated_data_is_labelled(day_report):
    notes = " ".join(day_report["simulated"])
    assert "SIMULATED: 1 incident(s) were on the demo app" in notes
    assert "v3-broken" in notes and "SIMULATED FAULT" in notes
    assert "DRY RUN: 1 remediation action(s)" in notes


def test_recommendations_fire_from_the_data_and_show_it(day_report):
    recs = {r["rule"]: r for r in day_report["recommendations"]}
    assert set(recs) == {"monitoring-gaps", "cpu-peak", "still-open", "approvals-expired",
                         "fixes-failed", "deployments-undone", "incidents-unpredicted"}
    # Each one carries the numbers it was based on, matching the sections above.
    assert recs["cpu-peak"]["evidence"] == {"peak": 90.0, "peak_at": at(10, 0, 30).isoformat(),
                                            "critical_limit": 85.0, "average": 40.0,
                                            "incidents": 1}
    assert recs["monitoring-gaps"]["evidence"]["coverage_percent"] == 0.05
    assert recs["approvals-expired"]["evidence"] == {"expired": 1, "proposed_total": 6}
    assert recs["deployments-undone"]["evidence"]["automatic_rollbacks"] == 1
    # MTTR is 20 minutes, under the 30-minute rule; rejections need 2 or more.
    assert "slow-resolution" not in recs and "fixes-rejected" not in recs


def test_summary_sentences_use_the_same_numbers(day_report):
    text = builder.period_summary(day_report)
    assert "CPU averaged 40.0% (peak 90.0% at 10:00)" in text
    assert "3 incident(s) (2 critical, 1 warning), mean time to resolve 20 min 0 s." in text
    assert "3 predicted failure(s), 2 followed by a real incident." in text
    assert "Remediation: 6 proposed, 3 approved, 1 rejected, 1 expired; 2 succeeded, 1 failed." \
        in text


def test_an_empty_period_says_no_data(db):
    asyncio.run(seed(db))
    period = periods.daily(DAY.date() - timedelta(days=30), "UTC", NOW)
    report = asyncio.run(db.run(lambda s: builder.build_period_report(s, period, NOW, 15)))
    assert report["no_data"] is True
    assert builder.period_summary(report).endswith("No data for this period.")
    assert all(m["no_data"] == "No data for this period" and m["average"] is None
               for m in report["metrics"]["metrics"].values())  # None, never 0
    assert report["incidents"]["mean_time_to_resolve_seconds"] is None
    assert report["monitoring"]["coverage_percent"] == 0.0
    assert [r["rule"] for r in report["recommendations"]] == ["monitoring-gaps"]
    assert report["series"]["points"] == []


def test_the_chart_series_is_bucketed_averages(day_report):
    series = day_report["series"]
    assert series["bucket_minutes"] == 15  # 1440 min / 15 = 96 points <= 120
    [point] = series["points"]  # all four readings fall in the 10:00-10:15 slot
    assert point["t"] == at(10).isoformat()
    assert (point["cpu"], point["memory"], point["network"]) == (40.0, 50.0, 2000.0)


# --- the incident report --------------------------------------------------------


def incident_report(db, incident_id):
    asyncio.run(seed(db))
    return asyncio.run(db.run(lambda s: builder.build_incident_report(
        s, incident_id, NOW, "UTC", 15)))


def test_incident_timeline_from_prediction_to_recovery(db):
    report = incident_report(db, 1)
    assert [e["stage"] for e in report["timeline"]] == [
        "prediction", "detection", "proposal", "approval", "action", "verification", "recovery"]
    detection = report["timeline"][1]
    # The value at detection comes from that run's event (92.0), not the row's
    # current value (12.0, the recovered one).
    assert detection["value"] == 92.0 and report["incident"]["first_value"] == 92.0
    assert "Approved by alice" in report["timeline"][3]["text"]
    assert "SUCCEEDED: 95.0% before, 12.0% after" in report["timeline"][5]["text"]


def test_incident_durations_and_prediction_lead_time(db):
    report = incident_report(db, 1)
    assert report["durations"] == {"time_to_resolve_seconds": 600.0,
                                   "time_to_first_proposal_seconds": 30.0,  # 10:00:30 -> 10:01
                                   "time_to_decision_seconds": 90.0}  # -> 10:02
    assert report["prediction"]["lead_time_seconds"] == 30.0  # P1 10:00:00 -> 10:00:30
    m = report["metric_during_incident"]
    # Readings from 10:00:30 to the recovery: 90 and one NULL.
    assert (m["readings"], m["average"], m["peak"], m["readings_in_window"]) == (1, 90.0, 90.0, 2)
    assert {r["rule"] for r in report["recommendations"]} == {"predicted-in-advance"}


def test_open_container_incident_report_is_labelled_and_says_no_data(db):
    report = incident_report(db, 3)
    assert report["incident"]["simulated"] is True and "SIMULATED" in report["simulated"][0]
    assert report["metric_during_incident"]["no_data"] == "No data for this period"
    assert report["prediction"]["applicable"] is True  # container CPU is forecast too
    assert report["prediction"]["predicted"] == []
    assert report["timeline"][-1]["stage"] == "open" and report["period"]["partial"] is True
    assert [e["stage"] for e in report["timeline"]] == ["detection", "proposal", "approval",
                                                        "open"]
    assert "Expired: nobody answered" in report["timeline"][2]["text"]
    assert {r["rule"] for r in report["recommendations"]} == {
        "still-open", "approval-expired", "not-predicted"}


def test_unknown_incident_gives_none(db):
    assert incident_report(db, 999) is None
