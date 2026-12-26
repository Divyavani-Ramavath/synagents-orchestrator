"""Phase 11, part A: event-driven runs (Prometheus -> Alertmanager -> webhook -> run).

SIMULATED DATA: FakePrometheus stands in for Prometheus, and the "alerts" are
JSON written by these tests in Alertmanager's webhook format (payload v4).
The configuration files (alerts.yml, alertmanager.yml, docker-compose.yml,
nginx.conf) are the real ones.
"""

import asyncio
import re
from pathlib import Path

import httpx
import pytest
import yaml
from sqlalchemy import func, select

from app.agents.monitoring import queries
from app.db import Event, Incident, MetricsSnapshot, RemediationAction, repository
from app.limits import CONTAINER_LIMITS, LIMITS
from app.main import app, get_event_secret
from app.orchestrator import service as orchestrator_service

from .conftest import APPROVER_TOKEN, EVENT_SECRET

ROOT = Path(__file__).resolve().parents[2]
ALERTS = ROOT / "monitoring" / "prometheus" / "alerts.yml"
PROMETHEUS = ROOT / "monitoring" / "prometheus" / "prometheus.yml.template"
ALERTMANAGER = ROOT / "monitoring" / "alertmanager" / "alertmanager.yml"
COMPOSE = ROOT / "docker-compose.yml"
NGINX = ROOT / "frontend" / "nginx.conf"
URL = "/api/events/alertmanager"
AUTH = {"Authorization": f"Bearer {EVENT_SECRET}"}


def groups() -> dict[str, dict]:
    return {g["name"]: g for g in yaml.safe_load(ALERTS.read_text(encoding="utf-8"))["groups"]}


def alert(n=0, status="firing", name="EventCpuCritical", **labels):
    return {"status": status, "labels": {"alertname": name, "kind": "event", **labels},
            "annotations": {"summary": "x"}, "startsAt": "2026-12-24T10:00:00Z",
            "endsAt": "0001-01-01T00:00:00Z", "generatorURL": "http://prometheus:9090/graph",
            "fingerprint": f"{n:016x}"}


def payload(*alerts, status="firing"):
    return {"version": "4", "groupKey": "{}:{}", "truncatedAlerts": 0, "status": status,
            "receiver": "backend", "groupLabels": {}, "commonLabels": {},
            "commonAnnotations": {}, "externalURL": "http://alertmanager:9093",
            "alerts": list(alerts)}


async def post(body=None, headers=AUTH, content=None):
    """Call the webhook in THIS event loop, so the background run lives in it too."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://backend:8000") as client:
        if content is not None:
            return await client.post(URL, content=content, headers=headers)
        return await client.post(URL, json=body, headers=headers)


def count(db, model, *where):
    return asyncio.run(db.run(lambda s: s.scalar(select(func.count()).select_from(model)
                                                 .where(*where))))


def runs(db):
    return asyncio.run(db.run(lambda s: repository.list_runs(s, 100)))


@pytest.fixture
def quick(orchestrator):
    """No real waiting between the alert and its run in tests."""
    orchestrator.events.coalesce_seconds = 0.05
    orchestrator.events.min_gap_seconds = 0
    return orchestrator


# ------------------------------------------------------------- the rule files


EXPECTED = {
    "cpu": queries.history_queries(30)["cpu_percent"],
    "memory": queries.history_queries(30)["memory_percent"],
    "disk": queries.history_queries(30)["disk_percent"],
    "container_cpu": queries.container_cpu(),
}


def test_event_rules_use_exactly_the_backend_limits_and_queries():
    """Fails if alerts.yml and backend/app/limits.py ever disagree."""
    group = groups()["event-thresholds"]
    assert group["interval"] == "5s"
    found = {}
    for rule in group["rules"]:
        assert "for" not in rule, f"{rule['alert']} must not wait"
        labels = rule["labels"]
        assert labels["kind"] == "event"
        query, limit = re.fullmatch(r"(.*) > ([0-9.]+)", rule["expr"]).groups()
        assert query == EXPECTED[labels["metric"]], rule["alert"]
        found[(labels["metric"], labels["level"])] = float(limit)
    limits = {**LIMITS, **CONTAINER_LIMITS}
    assert found == {(m, level): value for m, (w, c) in limits.items()
                     for level, value in (("warning", w), ("critical", c))}


def test_the_older_slow_alerts_are_kept_with_the_same_critical_limits():
    g = groups()
    slow = {r["alert"]: r for r in g["system-thresholds"]["rules"]
            + g["container-thresholds"]["rules"]}
    assert {"HighCpuUsage", "HighMemoryUsage", "HighDiskUsage", "NodeExporterDown",
            "ContainerCpuAtLimit"} <= set(slow)
    for name, metric in (("HighCpuUsage", "cpu"), ("HighMemoryUsage", "memory"),
                         ("HighDiskUsage", "disk")):
        assert slow[name]["for"] in ("2m", "5m")
        assert slow[name]["expr"].strip().endswith(f"> {LIMITS[metric][1]:g}")
    assert slow["ContainerCpuAtLimit"]["expr"].endswith(
        f"> {CONTAINER_LIMITS['container_cpu'][1]:g}")


def test_prometheus_and_alertmanager_are_wired_to_the_backend_inside_docker():
    prom = yaml.safe_load(PROMETHEUS.read_text(encoding="utf-8"))
    assert prom["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"] == [
        "alertmanager:9093"]
    am = yaml.safe_load(ALERTMANAGER.read_text(encoding="utf-8"))
    [route] = am["route"]["routes"]
    assert route["matchers"] == ['kind="event"'] and route["receiver"] == "backend"
    [hook] = next(r for r in am["receivers"] if r["name"] == "backend")["webhook_configs"]
    assert hook["url"] == "http://backend:8000/api/events/alertmanager"
    auth = hook["http_config"]["authorization"]
    assert auth == {"type": "Bearer", "credentials_file": "/tmp/webhook-secret"}
    assert "credentials" not in auth  # the secret is never written in the file


def test_alertmanager_is_pinned_and_only_on_this_computer():
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    am = services["alertmanager"]
    assert re.fullmatch(r"prom/alertmanager:v\d+\.\d+\.\d+", am["image"])
    assert all(p.startswith("127.0.0.1:") for p in am["ports"])
    assert am["networks"] == ["monitoring"]
    assert "EVENT_WEBHOOK_SECRET" in am["environment"]
    # the backend gets its own copy, not the approver token
    assert services["backend"]["environment"]["EVENT_WEBHOOK_SECRET"] == "${EVENT_WEBHOOK_SECRET:-}"


def test_the_dashboard_nginx_does_not_forward_the_webhook():
    text = NGINX.read_text(encoding="utf-8")
    block = re.search(r"location \^~ /api/events/ \{(.*?)\}", text, re.S)
    assert block and "return 404" in block.group(1) and "proxy_pass" not in block.group(1)
    # it comes BEFORE the general /api/ block (and ^~ wins over it anyway)
    assert text.index("location ^~ /api/events/") < text.index("location /api/ {")


# ------------------------------------------------------------- the webhook


@pytest.mark.parametrize("headers, status, code", [
    ({}, 401, "missing_event_secret"),
    ({"Authorization": "Bearer "}, 401, "missing_event_secret"),
    ({"Authorization": f"Basic {EVENT_SECRET}"}, 401, "missing_event_secret"),
    ({"Authorization": "Bearer wrong-secret"}, 403, "invalid_event_secret"),
    # the approver token is NOT the webhook secret
    ({"Authorization": f"Bearer {APPROVER_TOKEN}"}, 403, "invalid_event_secret"),
])
def test_a_wrong_or_missing_secret_is_refused_and_starts_nothing(quick, db, headers, status, code):
    response = asyncio.run(post(payload(alert()), headers=headers))
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert quick.events.counts["received"] == 0 and runs(db) == []


def test_without_a_secret_in_env_events_are_off(quick, db):
    app.dependency_overrides[get_event_secret] = lambda: ""
    response = asyncio.run(post(payload(alert())))
    assert response.status_code == 503 and response.json()["error"]["code"] == "events_disabled"
    assert runs(db) == []


def test_the_secret_may_not_be_the_approver_token(quick, db):
    app.dependency_overrides[get_event_secret] = lambda: APPROVER_TOKEN
    response = asyncio.run(post(payload(alert()),
                                headers={"Authorization": f"Bearer {APPROVER_TOKEN}"}))
    assert response.status_code == 503 and "approver token" in response.json()["error"]["message"]
    assert runs(db) == []


def test_a_call_that_came_through_a_proxy_is_refused(quick, db):
    response = asyncio.run(post(payload(alert()), headers={**AUTH, "X-Forwarded-For": "1.2.3.4"}))
    assert response.status_code == 404 and runs(db) == []


@pytest.mark.parametrize("body", [
    b"not json",
    b"{}",
    b'{"version": "3", "status": "firing", "receiver": "x", "alerts": []}',
])
def test_bad_data_is_refused_with_422(quick, db, body):
    response = asyncio.run(post(content=body, headers={**AUTH, "Content-Type": "application/json"}))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_webhook"
    assert runs(db) == []


@pytest.mark.parametrize("change", [
    lambda a: a["labels"].pop("alertname"),
    lambda a: a.update(fingerprint="NOT-HEX!"),
    lambda a: a.update(status="exploded"),
    lambda a: a.update(startsAt="yesterday"),
])
def test_a_malformed_alert_is_refused(quick, db, change):
    bad = alert()
    change(bad)
    response = asyncio.run(post(payload(bad)))
    assert response.status_code == 422 and runs(db) == []


def test_a_huge_body_is_refused(quick, db):
    response = asyncio.run(post(content=b"x" * 1_000_001,
                                headers={**AUTH, "Content-Type": "application/json"}))
    assert response.status_code == 413 and runs(db) == []


def test_a_good_alert_is_answered_at_once_and_starts_one_normal_run(quick, db, prometheus):
    async def scenario():
        response = await post(payload(alert()))
        answered_before_run = await asyncio.to_thread(runs, db)
        await quick.events.wait_idle()
        return response, answered_before_run

    response, before = asyncio.run(scenario())
    assert response.status_code == 202
    assert response.json() == {"accepted": 1, "repeats": 0, "run_pending": True}
    assert before == []  # the reply did not wait for the run
    [run] = runs(db)
    assert run["trigger"] == "event"
    assert run["trigger_details"]["names"] == ["EventCpuCritical"]
    assert run["path"][0] == "monitor"  # a full, normal run
    assert count(db, MetricsSnapshot) == 1


def test_the_values_inside_an_alert_are_never_used(quick, db, prometheus):
    """The alert says CPU is 99%; the real (fake) Prometheus says 10%. No incident."""
    prometheus.cpu = 10.0
    lying = alert(value="99", cpu_percent="99")
    lying["annotations"] = {"value": "99", "description": "CPU is at 99%"}

    async def scenario():
        await post(payload(lying))
        await quick.events.wait_idle()

    asyncio.run(scenario())
    [run] = runs(db)
    assert run["trigger"] == "event" and count(db, Incident) == 0
    stored = asyncio.run(db.run(lambda s: s.scalars(select(Event).where(
        Event.message == orchestrator_service.RUN_EVENT)).one().details))
    assert "99" not in str(stored["trigger_details"])


def test_a_repeated_alert_is_ignored(quick, db):
    async def scenario():
        first = await post(payload(alert(7)))
        await quick.events.wait_idle()
        again = await post(payload(alert(7)))  # Alertmanager re-sends the same alert
        await quick.events.wait_idle()
        return first.json(), again.json()

    first, again = asyncio.run(scenario())
    assert first["accepted"] == 1
    assert again == {"accepted": 0, "repeats": 1, "run_pending": False}
    assert len(runs(db)) == 1


def test_the_same_alert_resolving_is_new_and_starts_a_run(quick, db):
    async def scenario():
        await post(payload(alert(7)))
        await quick.events.wait_idle()
        await post(payload(alert(7, status="resolved"), status="resolved"))
        await quick.events.wait_idle()

    asyncio.run(scenario())
    assert [r["trigger"] for r in runs(db)] == ["event", "event"]


def test_an_alert_storm_starts_only_one_run(quick, db):
    """1000 different alerts in 40 calls at once -> ONE orchestrator run."""
    quick.events.coalesce_seconds = 0.5

    async def scenario():
        calls = [post(payload(*[alert(i * 25 + j, name=f"Storm{j}") for j in range(25)]))
                 for i in range(40)]
        answers = await asyncio.gather(*calls)
        await quick.events.wait_idle()
        return answers

    answers = asyncio.run(scenario())
    assert all(a.status_code == 202 for a in answers)
    assert sum(a.json()["accepted"] for a in answers) == 1000
    [run] = runs(db)
    details = run["trigger_details"]
    assert details["alerts"] == 1000 and len(details["fingerprints"]) == 20  # counted, not listed
    assert quick.events.counts["runs_started"] == 1


def test_alerts_during_a_run_join_one_later_run_and_runs_keep_a_gap(orchestrator, db):
    """Three bursts close together -> at most two runs, and they are apart."""
    events = orchestrator.events
    events.coalesce_seconds, events.min_gap_seconds = 0.05, 0.4

    async def scenario():
        await post(payload(alert(1)))
        await asyncio.sleep(0.1)  # the first run has started
        await post(payload(alert(2)))
        await post(payload(alert(3)))
        await events.wait_idle()

    asyncio.run(scenario())
    found = runs(db)
    assert len(found) == 2 and {r["trigger"] for r in found} == {"event"}
    starts = sorted(r["started_at"] for r in found)
    from datetime import datetime
    gap = (datetime.fromisoformat(starts[1]) - datetime.fromisoformat(starts[0])).total_seconds()
    assert gap >= 0.35


# ------------------------------------------------- the schedule is the backup


def test_with_alertmanager_down_the_schedule_still_runs(orchestrator, db):
    """No webhook call ever arrives (Alertmanager is down): runs still happen."""
    orchestrator.interval_seconds = 0.2

    async def scenario():
        orchestrator.start(enabled=True)
        await asyncio.sleep(1.5)
        await orchestrator.stop()

    asyncio.run(scenario())
    triggers = [r["trigger"] for r in runs(db)]
    assert len(triggers) >= 2 and set(triggers) == {"schedule"}
    assert orchestrator.events.counts["received"] == 0


def test_a_failing_event_run_does_not_stop_the_schedule(orchestrator, db):
    orchestrator.interval_seconds = 0.2
    orchestrator.events.coalesce_seconds = 0

    async def broken(*args, **kwargs):
        raise RuntimeError("event run broke")

    orchestrator.events._run_once = broken

    async def scenario():
        orchestrator.start(enabled=True)
        orchestrator.events.receive([{"name": "X", "status": "firing", "starts_at": "t",
                                      "fingerprint": "1"}])
        await asyncio.sleep(1.5)
        await orchestrator.stop()

    asyncio.run(scenario())
    assert orchestrator.events.counts["runs_failed"] == 1
    assert len([r for r in runs(db) if r["trigger"] == "schedule"]) >= 2


def test_a_quick_re_run_after_a_new_problem_is_recorded_as_follow_up(orchestrator, db,
                                                                     prometheus, monkeypatch):
    monkeypatch.setattr(orchestrator_service, "FOLLOW_UP_SECONDS", 0.2)
    orchestrator.interval_seconds = 30
    prometheus.cpu = 95.0  # critical: the first run opens it and routes to remediate

    async def scenario():
        orchestrator.start(enabled=True)
        await asyncio.sleep(0.8)
        await orchestrator.stop()

    asyncio.run(scenario())
    assert [r["trigger"] for r in reversed(runs(db))] == ["schedule", "follow-up"]


# ------------------------------------------------- events can never approve


def test_no_event_can_approve_or_run_an_action(quick, db, docker, prometheus):
    app_name = "synagents-demo-app"
    docker.add(app_name)
    prometheus.containers[app_name] = 97.0

    async def scenario():
        await quick.run_once("manual")
        await quick.run_once("manual")  # proposes the restart; waits for a human
        await quick.remediation.wait_idle()
        for i, words in enumerate(["approve", "run", "skip", "execute"]):
            await post(payload(alert(100 + i, name="Approve", action=words,
                                     action_id="1", approver="alertmanager")))
            await quick.events.wait_idle()
            await quick.remediation.wait_idle()

    asyncio.run(scenario())
    [action] = asyncio.run(db.run(lambda s: list(s.scalars(select(RemediationAction)))))
    assert action.status == "proposed" and action.approver is None
    assert docker.mutations() == []
    assert [r["trigger"] for r in runs(db)].count("event") == 4


def test_status_endpoint_counts_events(quick):
    async def scenario():
        await post(payload(alert(1), alert(1)))  # the same alert twice in one call
        await quick.events.wait_idle()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://t") as c:
            return (await c.get("/api/orchestrator/events")).json()

    status = asyncio.run(scenario())
    assert (status["received"], status["accepted"], status["repeats"],
            status["runs_started"]) == (2, 1, 1, 1)
