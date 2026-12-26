"""Phase 10: resource advice. All usage below is MADE-UP test data (fakes.py).

Covers: the CPU calculation, memory without cache, no limit set, a stopped
container, too little data, SIMULATED FAULT samples left out, every result
type, the proxy refusing, Docker being down, and that nothing is ever changed.
"""

import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import Incident, ResourceSample, repository
from app.main import app, get_resources
from app.reporting import export
from app.resources import advice, stats
from app.resources.advice import MIB, Rules

from .conftest import make_resources
from .fakes import FakeDocker
from .test_reporting_api import pdf_text

client = TestClient(app)
NOW = datetime(2026, 6, 1, 12, 0, 30, tzinfo=timezone.utc)


def put(db, service: str, container: str, minutes: int, cpu=0.1, memory=100 * MIB,
        cpu_limit=None, memory_limit=None, end: datetime = NOW) -> None:
    """MADE-UP samples, one a minute, the newest one minute before `end`.
    `cpu` and `memory` are a number or a function of the minute index."""
    start = end - timedelta(minutes=minutes)
    rows = [{"taken_at": start + timedelta(minutes=i), "service": service,
             "container": container,
             "cpu_cores": cpu(i) if callable(cpu) else cpu,
             "memory_bytes": memory(i) if callable(memory) else memory,
             "cpu_limit_cores": cpu_limit, "memory_limit_bytes": memory_limit}
            for i in range(minutes)]
    asyncio.run(db.run(lambda s: repository.add_resource_samples(s, rows)))


@pytest.fixture
def fixed(db, docker, cmdb):
    """The resource service with a fixed clock, behind the API."""
    service = make_resources(db, docker, cmdb, clock=lambda: NOW)
    app.dependency_overrides[get_resources] = lambda: service
    return service


def rows_by_name(body: dict) -> dict:
    return {r["name"]: r for r in body["services"]}


def advice_now() -> dict:
    return rows_by_name(client.get("/api/resources").json())


# --- reading Docker's numbers -------------------------------------------------------


def test_cpu_is_worked_out_like_docker_stats():
    # 0.5 s of CPU used while the 14-CPU machine ran 14 s in total, in 1 second:
    # half a core. `docker stats` would show 50%.
    reading = {"precpu_stats": {"cpu_usage": {"total_usage": 1_000_000_000},
                                "system_cpu_usage": 100_000_000_000, "online_cpus": 14},
               "cpu_stats": {"cpu_usage": {"total_usage": 1_500_000_000},
                             "system_cpu_usage": 114_000_000_000, "online_cpus": 14}}
    assert stats.cpu_cores(reading) == pytest.approx(0.5)
    assert stats.cpu_cores(reading) * 100 == pytest.approx(50.0)


def test_cpu_without_an_earlier_reading_is_no_reading_not_zero():
    assert stats.cpu_cores({"cpu_stats": {"cpu_usage": {"total_usage": 5}},
                            "precpu_stats": {}}) is None
    assert stats.cpu_cores({}) is None


def test_memory_leaves_out_the_whole_file_cache():
    v2 = {"memory_stats": {"usage": 30 * MIB, "stats": {"file": 2 * MIB, "inactive_file": MIB}}}
    assert stats.memory_without_cache(v2) == 28 * MIB
    v1 = {"memory_stats": {"usage": 30 * MIB, "stats": {"total_cache": 5 * MIB}}}
    assert stats.memory_without_cache(v1) == 25 * MIB
    assert stats.memory_without_cache({"memory_stats": {"usage": 30 * MIB}}) == 30 * MIB


def test_shared_memory_is_not_cache_and_stays_counted():
    # Shaped like the live postgres reading: 61.00 MiB used, "file" 41.11 MiB of
    # which 29.73 MiB is shared memory (its shared buffers). Only 11.38 MiB is
    # cache the kernel can take back.
    pg = {"memory_stats": {"usage": 61.00 * MIB,
                           "stats": {"file": 41.11 * MIB, "shmem": 29.73 * MIB}}}
    assert stats.memory_without_cache(pg) == pytest.approx(49.62 * MIB)
    v1 = {"memory_stats": {"usage": 30 * MIB,
                           "stats": {"total_cache": 10 * MIB, "total_shmem": 4 * MIB}}}
    assert stats.memory_without_cache(v1) == 24 * MIB
    # A stopped container: Docker answers with empty memory_stats -> no reading.
    assert stats.memory_without_cache({"memory_stats": {}}) is None


def test_limits_come_from_the_container_not_from_stats():
    assert stats.limits({"HostConfig": {"NanoCpus": 500_000_000, "Memory": 134217728}}) == {
        "cpu_cores": 0.5, "memory_bytes": 134217728.0}
    assert stats.limits({"HostConfig": {"CpuQuota": 50000, "CpuPeriod": 100000}})[
        "cpu_cores"] == 0.5
    # Docker's 0 = no limit set: None, NOT the machine's memory.
    assert stats.limits({"HostConfig": {"NanoCpus": 0, "Memory": 0}}) == {
        "cpu_cores": None, "memory_bytes": None}


def test_only_containers_of_cmdb_services_belong_to_a_service():
    names = {"backend", "demo-app"}
    assert stats.service_of({"Names": ["/synagents-demo-v2"]}, names) == "demo-app"
    assert stats.service_of({"Names": ["/synagents-backend-1"],
                             "Labels": {"com.docker.compose.service": "backend"}},
                            names) == "backend"
    assert stats.service_of({"Names": ["/someone-else"],
                             "Labels": {"com.docker.compose.service": "mysql"}}, names) is None


def test_95th_percentile_is_nearest_rank():
    assert advice.percentile_95(list(range(1, 101))) == 95
    assert advice.percentile_95(list(range(1, 21))) == 19
    assert advice.percentile_95([7.0]) == 7.0


# --- the collector -----------------------------------------------------------------


def stack(docker: FakeDocker) -> None:
    """MADE-UP containers like the real project: v1 live, v2 and v3 stopped."""
    docker.add("synagents-backend-1", service="backend", remediable=False)
    docker.add("synagents-grafana-1", service="grafana", remediable=False)
    docker.add("synagents-unknown-1", service="not-in-the-cmdb", remediable=False)
    docker.add_demo_versions(live="v1")
    docker.set_usage("synagents-backend-1", 0.25, 200 * MIB, cache=50 * MIB)  # no limits
    docker.set_usage("synagents-grafana-1", 0.05, 80 * MIB, cpu_limit=1.0,
                     memory_limit=512 * MIB)
    docker.set_usage("synagents-unknown-1", 1.0, 1000 * MIB)
    docker.set_usage("synagents-demo-v1", 0.1, 30 * MIB, cache=4 * MIB, cpu_limit=0.5,
                     memory_limit=128 * MIB)


def stored(db) -> list[dict]:
    return asyncio.run(db.run(lambda s: repository.resource_samples(
        s, datetime(2000, 1, 1, tzinfo=timezone.utc))))


def test_collect_reads_running_cmdb_containers_and_saves_one_row_each(db, docker, resources):
    stack(docker)
    result = asyncio.run(resources.collect_once())
    assert result["error"] is None
    assert sorted(result["read"]) == ["synagents-backend-1", "synagents-demo-v1",
                                      "synagents-grafana-1"]
    rows = {r["container"]: r for r in stored(db)}
    assert set(rows) == set(result["read"])
    backend = rows["synagents-backend-1"]
    assert backend["service"] == "backend"
    assert backend["cpu"] == pytest.approx(0.25)
    assert backend["memory"] == 200 * MIB  # the 50 MiB of file cache is not counted
    # No limit set: None, even though the stats answer says 8 GB (the machine).
    assert backend["cpu_limit"] is None and backend["memory_limit"] is None
    demo = rows["synagents-demo-v1"]
    assert (demo["service"], demo["cpu_limit"], demo["memory_limit"]) == (
        "demo-app", 0.5, 128 * MIB)
    # The container of no CMDB service was never read at all.
    assert not [p for _, p in docker.calls if "unknown" in p]


def test_a_stopped_container_has_no_sample_never_a_zero(db, docker, resources):
    stack(docker)
    result = asyncio.run(resources.collect_once())
    assert sorted(result["stopped"]) == ["synagents-demo-v2", "synagents-demo-v3-broken"]
    assert not [r for r in stored(db) if r["container"] != "synagents-demo-v1"
                and r["service"] == "demo-app"]
    # Stopped ones are not even asked for stats.
    assert not [p for _, p in docker.calls if p.endswith("/stats") and "demo-v2" in p]


def test_a_container_that_stops_during_the_read_has_no_sample(db, docker, resources):
    stack(docker)
    docker.on_stop = None
    original = docker._stats

    def stopped_meanwhile(name, container):
        if name == "synagents-grafana-1":
            container["running"] = False
        return original(name, container)

    docker._stats = stopped_meanwhile
    result = asyncio.run(resources.collect_once())
    assert "synagents-grafana-1" in result["stopped"]
    assert "synagents-grafana-1" not in {r["container"] for r in stored(db)}


def test_containers_are_read_in_parallel(db, cmdb):
    class SlowDocker(FakeDocker):
        async def __call__(self, request):
            if request.url.path.endswith("/stats"):
                await asyncio.sleep(0.3)  # real stats?stream=false takes 1-2 s
            return super().__call__(request)

    docker = SlowDocker()
    stack(docker)
    service = make_resources(db, docker, cmdb)
    began = time.monotonic()
    result = asyncio.run(service.collect_once())
    assert len(result["read"]) == 3
    assert time.monotonic() - began < 0.8  # one after another would be 0.9 s or more


def test_the_proxy_refusing_stats_is_reported_and_saves_nothing(db, docker, resources):
    stack(docker)
    docker.refused.add("stats")
    result = asyncio.run(resources.collect_once())
    assert result["error"]["code"] == "proxy_refused"
    assert len(result["failed"]) == 3 and result["saved"] == 0
    assert stored(db) == []
    body = client.get("/api/resources").json()
    assert body["collector"]["last"]["error"]["code"] == "proxy_refused"


def test_the_proxy_refusing_the_list_is_reported(db, docker, resources):
    stack(docker)
    docker.refused.add("list")
    result = asyncio.run(resources.collect_once())
    assert result["error"]["code"] == "proxy_refused"
    assert stored(db) == []


def test_docker_down_is_reported_and_the_page_still_answers(db, docker, resources):
    stack(docker)
    docker.down = True
    result = asyncio.run(resources.collect_once())
    assert result["error"]["code"] == "docker_unavailable"
    assert stored(db) == []
    reply = client.get("/api/resources")
    assert reply.status_code == 200
    assert {r["result"] for r in reply.json()["services"]} == {"not enough data"}


def test_only_samples_older_than_7_days_are_deleted_and_nothing_else(db, docker, cmdb):
    stack(docker)
    put(db, "backend", "synagents-backend-1", 3, end=NOW - timedelta(days=8))
    put(db, "backend", "synagents-backend-1", 3, end=NOW - timedelta(days=6))

    def old_incident(session):
        session.add(Incident(severity="warning", metric="cpu", value=80, threshold=70,
                             status="resolved", opened_at=NOW - timedelta(days=30),
                             resolved_at=NOW - timedelta(days=30)))

    asyncio.run(db.run(old_incident))
    service = make_resources(db, docker, cmdb, clock=lambda: NOW)
    result = asyncio.run(service.collect_once())
    assert result["deleted"] == 3
    ages = sorted(NOW.timestamp() - r["t"] for r in stored(db))
    assert len(ages) == 3 + 3  # 3 from 6 days ago + this collection's 3
    assert max(ages) < 7 * 86400
    assert asyncio.run(db.run(lambda s: s.query(Incident).count())) == 1


def test_the_collector_never_changes_anything_in_docker(db, docker, resources):
    stack(docker)
    asyncio.run(resources.collect_once())
    assert docker.mutations() == []
    assert {m for m, _ in docker.calls} == {"GET"}
    # And the API has no way to change a limit.
    assert client.post("/api/resources").status_code == 405
    assert client.put("/api/resources").status_code == 405


# --- the advice --------------------------------------------------------------------


def test_too_little_data_is_not_enough_data(db, fixed):
    put(db, "grafana", "synagents-grafana-1", 119, cpu_limit=1.0, memory_limit=512 * MIB)
    row = advice_now()["grafana"]
    assert row["result"] == "not enough data"
    assert row["windows"]["7d"]["measured_hours"] == pytest.approx(1.98)
    assert "at least 2 h is needed" in row["reason"]
    assert row["compose_lines"] is None


def test_two_hours_is_enough_and_the_measured_share_is_shown(db, fixed):
    put(db, "grafana", "synagents-grafana-1", 120, cpu_limit=1.0, memory_limit=512 * MIB)
    row = advice_now()["grafana"]
    assert row["result"] != "not enough data"
    w = row["windows"]
    assert w["24h"]["measured_seconds"] == 7200 and w["24h"]["measured_percent"] == 8.33
    assert w["7d"]["measured_percent"] == 1.19


def test_too_big(db, fixed):
    # Low importance: 30% headroom. CPU 0.1 -> 0.13 -> rounded up 0.15 cores,
    # at most 50% of the 1.0 limit. Memory 100 MiB -> 130 -> 144 MiB <= 256.
    put(db, "grafana", "synagents-grafana-1", 180, cpu_limit=1.0, memory_limit=512 * MIB)
    row = advice_now()["grafana"]
    assert row["result"] == "too big"
    assert row["per_resource"]["cpu"]["suggested"] == pytest.approx(0.15)
    assert row["per_resource"]["memory"]["suggested"] == 144 * MIB
    assert row["saving"]["cpu_cores"] == pytest.approx(0.85)
    assert row["saving"]["memory_bytes"] == 368 * MIB
    assert row["compose_lines"] == "  grafana:\n    cpus: 0.15\n    mem_limit: 144m"
    assert "95th percentile 0.100 cores" in row["reason"]
    assert row["risk_level"] == "medium" and row["risk"]


def test_too_small(db, fixed):
    # Memory 100 MiB + 30% = 130 -> 144 MiB, above the 128 MiB limit.
    put(db, "frontend", "synagents-frontend-1", 180, cpu=0.1, cpu_limit=0.25,
        memory_limit=128 * MIB)
    row = advice_now()["frontend"]
    assert row["per_resource"]["memory"]["verdict"] == "too small"
    assert row["per_resource"]["cpu"]["verdict"] == "about right"
    assert row["result"] == "too small"  # the more urgent of the two
    assert "mem_limit: 144m" in row["compose_lines"]
    assert "cpus" not in row["compose_lines"]  # CPU is fine: nothing to copy for it
    assert row["risk_level"] == "high"


def test_about_right(db, fixed):
    # CPU 0.2 -> 0.26 -> 0.3 (limit 0.5); memory 100 -> 144 MiB (limit 200 MiB).
    put(db, "frontend", "synagents-frontend-1", 180, cpu=0.2, cpu_limit=0.5,
        memory_limit=200 * MIB)
    row = advice_now()["frontend"]
    assert row["result"] == "about right"
    assert row["compose_lines"] is None
    assert row["saving"] == {"cpu_cores": None, "memory_bytes": None}


def test_no_limit_set(db, fixed):
    put(db, "grafana", "synagents-grafana-1", 180)
    body = client.get("/api/resources").json()
    row = rows_by_name(body)["grafana"]
    assert row["result"] == "no limit set"
    assert row["limits"] == {"cpu_cores": None, "memory_bytes": None}
    assert "no cpu limit" in row["reason"].lower()
    assert row["compose_lines"] == "  grafana:\n    cpus: 0.15\n    mem_limit: 144m"
    # Nothing to save from a limit that does not exist.
    assert "grafana" in body["could_save"]["not_counted"]
    assert body["could_save"]["cpu_cores"] is None


def test_high_importance_gets_more_headroom_and_says_so(db, fixed):
    # backend is "high": 50%. CPU 0.1 -> 0.15; memory 100 MiB -> 150 -> 160 MiB.
    put(db, "backend", "synagents-backend-1", 180)
    row = advice_now()["backend"]
    assert row["headroom_percent"] == 50 and row["careful"] is True
    assert row["per_resource"]["memory"]["suggested"] == 160 * MIB
    assert "high-importance service" in row["risk"]
    assert row["risk_level"] == "high"


def test_memory_suggestion_is_never_below_the_highest_seen(db, fixed):
    # 190 minutes at 50 MiB and 10 at 200 MiB: p95 = 50 MiB (-> 80 MiB), but
    # 200 MiB was really used, so the suggestion is 208 MiB.
    put(db, "grafana", "synagents-grafana-1", 200,
        memory=lambda i: 200 * MIB if i >= 190 else 50 * MIB, memory_limit=1024 * MIB)
    row = advice_now()["grafana"]
    assert row["windows"]["7d"]["memory"]["p95"] == 50 * MIB
    assert row["per_resource"]["memory"]["suggested"] == 208 * MIB


def test_demo_versions_are_one_service_but_never_added_together(db, fixed):
    put(db, "demo-app", "synagents-demo-v1", 180, memory=100 * MIB, memory_limit=128 * MIB,
        cpu_limit=0.5)
    put(db, "demo-app", "synagents-demo-v2", 30, memory=100 * MIB, memory_limit=128 * MIB,
        cpu_limit=0.5)  # both running at once for 30 minutes, as during a deployment
    row = advice_now()["demo-app"]
    assert row["containers"] == ["synagents-demo-v1", "synagents-demo-v2"]
    assert row["windows"]["7d"]["memory"]["highest"] == 100 * MIB  # not 200
    assert row["windows"]["7d"]["measured_seconds"] == 180 * 60  # minutes, not samples
    assert row["compose_lines"].startswith("x-demo-version: &demo-version")


def test_simulated_fault_samples_are_left_out_and_counted(db, fixed):
    # 180 minutes of demo-v1 at 0.05 cores, except minutes 60-89: the SIMULATED
    # FAULT at 0.5 cores, with a container_cpu incident open exactly then.
    put(db, "demo-app", "synagents-demo-v1", 180,
        cpu=lambda i: 0.5 if 60 <= i < 90 else 0.05, cpu_limit=0.5, memory_limit=128 * MIB)
    start = NOW - timedelta(minutes=180)

    def incident(session):
        session.add(Incident(severity="critical", metric="container_cpu",
                             target="synagents-demo-v1", value=99, threshold=85,
                             status="resolved", opened_at=start + timedelta(minutes=60),
                             resolved_at=start + timedelta(minutes=89)))

    asyncio.run(db.run(incident))
    body = client.get("/api/resources").json()
    row = rows_by_name(body)["demo-app"]
    assert row["left_out"] == {"samples": 30, "incidents": [1]}
    assert row["windows"]["7d"]["samples"] == 150
    assert row["windows"]["7d"]["cpu"]["highest"] == pytest.approx(0.05)
    assert "30 sample(s) taken during SIMULATED FAULT" in row["reason"]
    assert body["left_out_samples"] == 30


def test_a_host_service_says_why_it_has_no_data(fixed):
    row = advice_now()["docker-host"]
    assert row["result"] == "not enough data"
    assert "the machine itself" in row["reason"]


def test_the_page_says_advice_only_and_totals_the_savings(db, fixed):
    put(db, "grafana", "synagents-grafana-1", 180, cpu_limit=1.0, memory_limit=512 * MIB)
    put(db, "frontend", "synagents-frontend-1", 180, cpu=0.1, cpu_limit=1.0,
        memory_limit=1024 * MIB)
    body = client.get("/api/resources").json()
    assert body["advice_only"] == "Advice only. Nothing is changed automatically."
    assert len(body["services"]) == 13  # Phase 13: + aws-sim-app, azure-sim-app, loki
    # grafana 1.0 -> 0.15 and frontend 1.0 -> 0.15: 0.85 + 0.85 cores.
    assert body["could_save"]["cpu_cores"] == pytest.approx(1.7)
    # grafana 512 -> 144 MiB, frontend 1024 -> 144 MiB.
    assert body["could_save"]["memory_bytes"] == (368 + 880) * MIB
    assert body["counts"]["too big"] == 2
    assert body["rules"]["headroom_percent"] == 30


def test_the_chart_is_the_highest_per_5_minutes_per_container(db, fixed):
    put(db, "grafana", "synagents-grafana-1", 10, cpu=lambda i: i / 100)
    points = advice_now()["grafana"]["chart"]
    assert all(p["container"] == "synagents-grafana-1" for p in points)
    assert max(p["cpu"] for p in points) == pytest.approx(0.09)


def test_the_rules_can_be_changed(db, docker, cmdb):
    put(db, "grafana", "synagents-grafana-1", 60, cpu_limit=1.0, memory_limit=512 * MIB)
    service = make_resources(db, docker, cmdb, clock=lambda: NOW, min_hours=0.5,
                             headroom_percent=100)
    app.dependency_overrides[get_resources] = lambda: service
    row = advice_now()["grafana"]
    assert row["result"] == "too big"
    assert row["per_resource"]["cpu"]["suggested"] == pytest.approx(0.2)  # 0.1 + 100%


# --- the daily report ---------------------------------------------------------------


def test_the_daily_report_has_a_resource_section_and_pdf(db, fixed):
    day_end = datetime(2026, 5, 31, 13, 0, tzinfo=timezone.utc)
    put(db, "grafana", "synagents-grafana-1", 180, cpu_limit=1.0, memory_limit=512 * MIB,
        end=day_end)
    reply = client.post("/api/reports", json={"type": "daily", "date": "2026-05-31"})
    row = reply.json()["report"]
    assert row["status"] == "ready"
    section = row["data"]["resources"]
    assert section["advice_only"] == "Advice only. Nothing is changed automatically."
    grafana = {s["name"]: s for s in section["services"]}["grafana"]
    assert grafana["result"] == "too big"
    assert grafana["windows"]["period"]["measured_hours"] == 3
    assert "chart" not in grafana
    text = pdf_text(row)
    assert "Resources (advice only)" in text
    assert "Advice only. Nothing is changed automatically." in text
    assert "grafana (low)" in text
    csv = export.to_csv(row).decode("utf-8-sig")
    assert "resources,grafana,too big,low" in csv


def test_a_report_shows_the_limit_even_without_enough_data(db, fixed):
    put(db, "demo-app", "synagents-demo-v1", 30, cpu_limit=0.5, memory_limit=128 * MIB,
        end=datetime(2026, 5, 31, 13, 0, tzinfo=timezone.utc))
    row = client.post("/api/reports", json={"type": "daily", "date": "2026-05-31"}).json()[
        "report"]
    demo = {s["name"]: s for s in row["data"]["resources"]["services"]}["demo-app"]
    assert demo["result"] == "not enough data"
    # ReportLab writes "0.50 -> none" as two runs on one line, "(0.50 -) Tj (> none)",
    # because of the escaped ">"; join the runs before searching.
    text = pdf_text(row).replace(") Tj (", "")
    assert "0.50 -> none" in text and "128 MiB -> none" in text


def test_a_report_with_no_samples_says_no_data(db, fixed):
    row = client.post("/api/reports", json={"type": "daily", "date": "2026-05-30"}).json()[
        "report"]
    assert row["data"]["resources"]["no_data"] == "No data for this period"
    assert "Resources (advice only)" in pdf_text(row)


def test_an_older_report_without_the_section_still_exports(db, fixed):
    row = client.post("/api/reports", json={"type": "daily", "date": "2026-05-30"}).json()[
        "report"]
    del row["data"]["resources"]  # as stored by Phase 9 and earlier
    assert "Resources (advice only)" not in pdf_text(row)
    assert export.to_csv(row)


def test_samples_table_is_only_this_phase(db):
    """The table is new; it never replaces or alters an older one."""
    assert ResourceSample.__tablename__ == "resource_samples"
