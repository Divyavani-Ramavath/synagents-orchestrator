"""Phase 9: SLA tracking. Uptime from (fake) Prometheus scrapes, fix time from incidents.

SIMULATED DATA: every scrape result below is MADE UP by the test, in the shape
the real Prometheus returns for count_over_time(up[1m]) and sum_over_time(up[1m]).
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.cmdb import sla
from app.db import Incident
from app.deployment.versions import VERSIONS
from app.main import app, get_cmdb
from app.reporting import export

from .conftest import make_cmdb
from .test_reporting_api import pdf_text

client = TestClient(app)
NOW = datetime(2026, 6, 1, 12, 0, 30, tzinfo=timezone.utc)
END = int(NOW.timestamp()) // 60 * 60  # the SLA table's slots end on whole minutes
UP, DOWN = (12, 12), (12, 0)  # one minute of 5-second scrapes: all answered / none
V1, V2, V3 = (VERSIONS[v].container for v in ("v1", "v2", "v3-broken"))


def series(slots: dict[int, tuple[float, float]], container: str | None = None):
    """The two Prometheus answers for one target, as query_range_all returns them."""
    labels = {"container": container} if container else {}
    return ([(labels, {t: c for t, (c, _) in slots.items()})],
            [(labels, {t: s for t, (_, s) in slots.items()})])


def minutes(start: int, count: int, value) -> dict[int, tuple[float, float]]:
    return {start + 60 * (i + 1): value for i in range(count)}


# --- uptime: the arithmetic ------------------------------------------------------------


def test_uptime_with_gaps_counts_only_the_measured_time():
    """1 hour: 30 min up, 10 min down, 20 min with no scrape at all (Prometheus off)."""
    slots = {**minutes(0, 30, UP), **minutes(1800, 10, DOWN)}  # 2400-3600 s missing
    counts, sums = series(slots)
    s = sla.summarize(sla.combine(counts, sums, None, 60), 0, 3600)
    assert (s["measured_seconds"], s["up_seconds"], s["down_seconds"], s["no_data_seconds"]) == (
        2400, 1800, 600, 1200)
    assert s["uptime_percent"] == 75.0  # 1800 / 2400: the gap is neither up nor down
    assert s["measured_percent"] == 66.67


def test_no_data_at_all_is_not_zero_uptime():
    s = sla.summarize(sla.combine([], [], None, 60), 0, 86400)
    assert s["uptime_percent"] is None and s["measured_seconds"] == 0
    assert s["no_data_seconds"] == 86400
    assert sla.uptime_status(s, 99.0) == "not enough data"


def test_a_minute_with_only_some_scrapes_counts_as_part_of_a_minute():
    """Prometheus came back half-way through a minute: 6 of 12 scrapes, all answered."""
    counts, sums = series({60: (6, 6)})
    s = sla.summarize(sla.combine(counts, sums, None, 60), 0, 60)
    assert (s["measured_seconds"], s["up_seconds"]) == (30, 30)


def test_a_deployment_switch_is_not_downtime():
    """v1 serves, v2 starts next to it, then v1 is stopped: someone always answers."""
    v1 = {**minutes(0, 10, UP), 660: (12, 6), **minutes(660, 9, DOWN)}  # stopped at 10.5 min
    v2 = {**minutes(0, 10, DOWN), 660: (12, 12), **minutes(660, 9, UP)}  # started at 10 min
    counts, sums = (a + b for a, b in zip(series(v1, V1), series(v2, V2)))
    demo = sla.measurements()["demo-app"].containers
    s = sla.summarize(sla.combine(counts, sums, demo, 60), 0, 1200)
    assert s["uptime_percent"] == 100.0 and s["down_seconds"] == 0


def test_the_broken_version_answering_does_not_count_as_up():
    """v3-broken (SIMULATED FAULT) answers /metrics but its /health fails."""
    counts, sums = (a + b + c for a, b, c in zip(
        series(minutes(0, 10, DOWN), V1), series(minutes(0, 10, DOWN), V2),
        series(minutes(0, 10, UP), V3)))
    demo = sla.measurements()["demo-app"].containers
    assert V3 not in demo
    s = sla.summarize(sla.combine(counts, sums, demo, 60), 0, 600)
    assert s["uptime_percent"] == 0.0 and s["down_seconds"] == 600


def test_two_versions_up_at_once_still_count_one_minute():
    counts, sums = (a + b for a, b in zip(series(minutes(0, 5, UP), V1),
                                          series(minutes(0, 5, UP), V2)))
    s = sla.summarize(sla.combine(counts, sums, sla.measurements()["demo-app"].containers, 60),
                      0, 300)
    assert (s["measured_seconds"], s["up_seconds"]) == (300, 300)


@pytest.mark.parametrize("uptime, measured, status", [
    (99.5, 100, "met"),
    (99.1, 100, "at risk"),  # 0.9% down of the 1.0% allowed is 90% of it
    (98.9, 100, "breached"),
    (100.0, 9, "not enough data"),  # under 10% of the period measured
])
def test_uptime_status(uptime, measured, status):
    summary = {"period_seconds": 1000, "measured_seconds": measured * 10,
               "uptime_percent": uptime}
    assert sla.uptime_status(summary, 99.0) == status


def test_long_report_periods_use_longer_slots():
    assert sla.bucket_seconds(7 * 86400) == 60
    assert sla.bucket_seconds(31 * 86400) == 300  # 31 days in 1-minute slots is too many


# --- fix time ------------------------------------------------------------------------------

SERVICE = {"fix_target_critical_minutes": 15, "fix_target_warning_minutes": 60}


def incident(severity="critical", opened_min_ago=30, fixed_after_min=None, **extra):
    opened = NOW - timedelta(minutes=opened_min_ago)
    resolved = None if fixed_after_min is None else opened + timedelta(minutes=fixed_after_min)
    return {"id": 1, "metric": "cpu", "target": None, "severity": severity,
            "status": "open" if resolved is None else "resolved",
            "opened_at": opened.isoformat(),
            "resolved_at": resolved.isoformat() if resolved else None, **extra}


@pytest.mark.parametrize("case, result", [
    (dict(fixed_after_min=10), "met"),
    (dict(fixed_after_min=15), "met"),  # exactly on target
    (dict(fixed_after_min=20), "missed"),
    (dict(severity="warning", fixed_after_min=45), "met"),  # warnings get 60 minutes
    (dict(opened_min_ago=5), "open, within target"),
    (dict(opened_min_ago=13), "close to target"),  # 13 of 15 minutes = 87%
    (dict(opened_min_ago=30), "past target"),
])
def test_fix_time_against_the_target(case, result):
    row = sla.fix_time(incident(**case), SERVICE, NOW)
    assert row["result"] == result
    if "fixed_after_min" in case:
        assert row["fix_seconds"] == case["fixed_after_min"] * 60
    else:
        assert row["open_seconds"] == case["opened_min_ago"] * 60


def test_fix_status_and_the_overall_status():
    assert sla.fix_status([]) is None
    assert sla.fix_status([{"result": "met"}, {"result": "open, within target"}]) == "met"
    assert sla.fix_status([{"result": "met"}, {"result": "close to target"}]) == "at risk"
    assert sla.fix_status([{"result": "missed"}]) == "breached"
    assert sla.overall("met", "breached")[0] == "breached"
    assert sla.overall("not measured", None) == (
        "not enough data", "uptime not measured, and no incidents to judge fix times")
    assert sla.overall("not measured", "met") == ("met",
                                                  "fix times only (uptime not measured)")


# --- the API -------------------------------------------------------------------------------


@pytest.fixture
def fixed(db, prometheus):
    """The CMDB with its clock stopped at NOW, behind the API."""
    cmdb = make_cmdb(db, prometheus, clock=lambda: NOW)
    app.dependency_overrides[get_cmdb] = lambda: cmdb
    return cmdb


def add_incidents(db, *rows):
    def write(session):
        for row in rows:
            session.add(Incident(threshold=85.0, value=90.0, **row))
    asyncio.run(db.run(write))


def by_name(body):
    return {s["name"]: s for s in body["services"]}


def test_sla_table_uses_only_what_prometheus_measured(fixed, prometheus):
    # node-exporter, last 24 h: 1190 min up, 10 min down, 240 min no data (laptop off).
    prometheus.up_slots[("node", None)] = {
        **minutes(END - 86400, 1190, UP), **minutes(END - 86400 + 1190 * 60, 10, DOWN)}
    body = client.get("/api/sla").json()
    assert body["prometheus_error"] is None
    rows = by_name(body)
    node = rows["node-exporter"]["uptime"]
    assert node["24h"]["measured_seconds"] == 72000  # 1200 minutes
    assert node["24h"]["no_data_seconds"] == 14400  # 240 minutes, NOT downtime
    assert node["24h"]["uptime_percent"] == pytest.approx(99.167, abs=0.001)  # 1190 / 1200
    assert node["24h"]["status"] == "at risk"  # 0.83% down of the 1% allowed
    assert node["7d"]["measured_percent"] == pytest.approx(11.90, abs=0.01)  # 72000 / 604800
    assert rows["prometheus"]["uptime"]["7d"]["status"] == "not enough data"  # no scrape at all
    for name in ("grafana", "postgres", "backend", "frontend", "socket-proxy", "docker-host"):
        assert rows[name]["uptime"]["7d"] == {"status": "not measured"}
        assert rows[name]["measured_by"] is None
    assert rows["grafana"]["status"] == "not enough data"
    # Exactly two queries per measured job, all over 7 days of 1-minute slots.
    assert len(prometheus.range_queries) == 8  # 4 jobs x 2 (Phase 13: + "cloud-sim", asked once)
    assert all("[60s]" in q for q in prometheus.range_queries)


def test_fix_times_and_open_incidents_decide_the_status(fixed, db):
    demo = VERSIONS["v1"].container
    add_incidents(
        db,
        # docker-host (critical target 15 min): one fixed in 10 min, one in 40 min.
        dict(severity="critical", metric="cpu", status="resolved",
             opened_at=NOW - timedelta(hours=3), resolved_at=NOW - timedelta(hours=3, minutes=-10)),
        dict(severity="critical", metric="memory", status="resolved",
             opened_at=NOW - timedelta(hours=2), resolved_at=NOW - timedelta(hours=2, minutes=-40)),
        # demo-app: an open warning, 50 of its 60 minutes used.
        dict(severity="warning", metric="container_cpu", target=demo, status="open",
             opened_at=NOW - timedelta(minutes=50)),
        # Opened 10 days ago and still open: still counted, and long past target.
        dict(severity="warning", metric="disk", status="open",
             opened_at=NOW - timedelta(days=10)),
    )
    rows = by_name(client.get("/api/sla").json())
    host = rows["docker-host"]
    assert host["fix_times"]["counts"] == {"met": 1, "missed": 1, "open, within target": 0,
                                           "close to target": 0, "past target": 1}
    assert host["status"] == "breached"
    assert host["status_basis"] == "fix times only (uptime not measured)"
    demo_row = rows["demo-app"]
    assert demo_row["fix_times"]["incidents"][0]["result"] == "close to target"
    assert demo_row["fix_times"]["incidents"][0]["open_seconds"] == 3000
    assert demo_row["status"] == "at risk"


def test_prometheus_down_gives_unavailable_never_a_number(fixed, prometheus):
    prometheus.down = True
    body = client.get("/api/sla").json()
    assert "Cannot connect to Prometheus" in body["prometheus_error"]
    demo = by_name(body)["demo-app"]
    assert demo["uptime"]["7d"] == {"status": "unavailable"}
    assert demo["status"] == "not enough data"


def test_an_edited_target_is_used_at_once(fixed, prometheus):
    prometheus.up_slots[("node", None)] = {**minutes(END - 60000, 995, UP),
                                           **minutes(END - 300, 5, DOWN)}  # 99.5% up
    assert by_name(client.get("/api/sla").json())["node-exporter"]["uptime"]["24h"][
        "status"] == "met"
    asyncio.run(fixed.edit("node-exporter", {"uptime_target_percent": 99.9}, "alice", None))
    assert by_name(client.get("/api/sla").json())["node-exporter"]["uptime"]["24h"][
        "status"] == "breached"


# --- reports -------------------------------------------------------------------------------


def test_reports_have_an_sla_section_in_the_data_and_the_pdf(db, prometheus):
    now = datetime.now(timezone.utc)
    add_incidents(db, dict(severity="critical", metric="cpu", status="resolved",
                           opened_at=now - timedelta(minutes=30),
                           resolved_at=now - timedelta(minutes=20)))
    reply = client.post("/api/reports", json={
        "type": "custom", "start": (now - timedelta(hours=1)).isoformat(),
        "end": now.isoformat()})
    assert reply.status_code == 201, reply.json()
    row = reply.json()["report"]
    section = row["data"]["sla"]
    rows = {s["name"]: s for s in section["services"]}
    assert len(rows) == 13 and section["uptime_error"] is None  # Phase 13: + 3 services
    assert rows["grafana"]["uptime"]["period"]["status"] == "not measured"
    assert rows["node-exporter"]["uptime"]["period"]["status"] == "not enough data"  # no scrapes
    assert rows["docker-host"]["fix_times"]["counts"]["met"] == 1  # 10 min, target 15
    pdf = pdf_text(row)
    assert "Service levels (SLA)" in pdf and "docker-host" in pdf and "not measured" in pdf
    assert "sla fix times" in export.to_csv(row).decode("utf-8-sig")


def test_an_incident_report_gives_its_fix_time_against_the_target(db):
    now = datetime.now(timezone.utc)
    add_incidents(db, dict(severity="critical", metric="cpu", status="resolved",
                           opened_at=now - timedelta(minutes=40),
                           resolved_at=now - timedelta(minutes=15)))
    row = client.post("/api/reports", json={"type": "incident", "incident_id": 1}).json()["report"]
    s = row["data"]["sla"]
    assert (s["service"], s["importance"], s["target_minutes"], s["result"]) == (
        "docker-host", "high", 15, "missed")
    assert s["fix_seconds"] == 1500
    pdf = pdf_text(row)
    assert "Service level (SLA)" in pdf and "15-minute target" in pdf and "missed" in pdf
