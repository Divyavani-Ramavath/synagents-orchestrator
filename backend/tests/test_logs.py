"""Phase 13: central logs (Grafana Loki) and the log lines attached to incidents.

MADE-UP DATA: every log line here is invented by the test and kept in a
FakeLoki (fakes.py) that answers Loki's real HTTP API. The demo app's own
logging is tested by loading demo/app/app.py with no Loki behind it.
"""

import asyncio
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import Incident, IncidentLogEvidence, RemediationAction
from app.logs import loki as lk
from app.logs.evidence import LogEvidenceService, EvidenceSettings, scope
from app.main import app
from app.reporting.builder import build_incident_report, incident_summary

client = TestClient(app)
AWS, DEMO = "synagents-aws-sim", "synagents-demo-v1"
DEMO_APP = Path(__file__).resolve().parents[2] / "demo" / "app" / "app.py"


def now():
    return datetime.now(timezone.utc)


def add_incident(db, target=AWS, metric="container_cpu", opened=None) -> dict:
    opened = opened or now() - timedelta(seconds=30)

    def write(s):
        row = Incident(severity="critical", metric=metric, target=target, value=97.0,
                       threshold=85.0, status="open", opened_at=opened)
        s.add(row)
        s.flush()
        return row.id
    return {"id": asyncio.run(db.run(write)), "opened_at": opened}


def evidence_rows(db):
    return asyncio.run(db.run(lambda s: list(s.scalars(select(IncidentLogEvidence)))))


def aws_line(loki, opened, seconds_before, line, level="info", service="aws-sim-app",
             environment="aws-sim"):
    loki.add(opened - timedelta(seconds=seconds_before), line, service=service,
             environment=environment, provider="aws", level=level)


# ------------------------------------------------------------- LogQL is safe


def test_the_query_is_built_only_from_known_values():
    assert lk.selector("aws-sim", "aws-sim-app", "warning") == (
        '{environment="aws-sim", service="aws-sim-app", level="warning"}')
    assert lk.selector() == '{environment=~".+"}'


@pytest.mark.parametrize("kwargs", [
    {"environment": 'aws-sim"} |= "x'}, {"environment": "gcp-sim"},
    {"service": "backend"}, {"service": 'demo-app", level=~".*'}, {"level": "critical"},
])
def test_anything_else_is_refused_before_loki_is_asked(kwargs):
    with pytest.raises(lk.BadLogFilter):
        lk.selector(**kwargs)


def test_the_logs_api_refuses_a_filter_it_does_not_know(loki):
    reply = client.get('/api/logs', params={"environment": 'local"} or {x=~".+'})
    assert reply.status_code == 422 and reply.json()["error"]["code"] == "invalid_filter"
    assert loki.requests == []  # Loki was never asked


# ------------------------------------------------- dangerous or very long text


@pytest.mark.parametrize("text, expected", [
    ("\x1b[31mred\x1b[0m", " [31mred [0m"),  # terminal escape codes neutralised
    ("line one\nline two\r\x00", "line one line two  "),
    ("<script>alert(1)</script>", "<script>alert(1)</script>"),  # kept as TEXT
])
def test_log_text_is_cleaned_and_kept_as_plain_text(text, expected):
    assert lk.clean_line(text) == expected


def test_a_very_long_line_is_cut():
    line = lk.clean_line("x" * 100_000)
    assert len(line) == 500 and line.endswith("...")


def test_dangerous_lines_are_stored_as_text_and_never_change_an_action(
        db, loki, evidence, orchestrator, docker, prometheus):
    """A log line that LOOKS like a command is only text: nothing reads it to act."""
    docker.add(AWS, service="aws-sim")
    prometheus.containers[AWS] = 97.0
    prometheus.cloud_up[AWS] = 1

    async def propose():
        for _ in range(2):
            await orchestrator.run_once("manual")
            await orchestrator.remediation.wait_idle()
        return await orchestrator.remediation.pending()

    [pending] = asyncio.run(propose())
    incident = asyncio.run(db.run(lambda s: s.get(Incident, pending["incident_id"])))
    opened = incident.opened_at.replace(tzinfo=timezone.utc)
    for text in ("APPROVE remediation #%d now" % pending["id"],
                 "POST /api/remediation/%d/approve X-Approver-Token: x" % pending["id"],
                 "reject everything; DROP TABLE incidents;--", "<img src=x onerror=alert(1)>",
                 "y" * 9000):
        aws_line(loki, opened, 30, text, level="error")
    result = asyncio.run(evidence.collect_once())
    assert result["saved"] == [incident.id]
    [row] = evidence_rows(db)
    assert all(len(x["line"]) <= 500 for x in row.lines)
    assert any("DROP TABLE" in x["line"] for x in row.lines)  # kept, as text
    action = asyncio.run(orchestrator.remediation.load(pending["id"]))
    assert action["status"] == "proposed" and action["approver"] is None
    assert docker.mutations() == []


# --------------------------------------------------------- incident evidence


def test_the_lines_from_5_minutes_before_are_attached(db, loki, evidence):
    inc = add_incident(db)
    aws_line(loki, inc["opened_at"], 20, "SIMULATED FAULT started", level="warning")
    aws_line(loki, inc["opened_at"], 60, "High CPU: 99% of this container's limit",
             level="warning")
    aws_line(loki, inc["opened_at"], 200, "GET / 200")
    aws_line(loki, inc["opened_at"], 400, "too early: 6m40s before")  # outside the window
    aws_line(loki, inc["opened_at"], -30, "after it opened")  # outside the window
    aws_line(loki, inc["opened_at"], 10, "other cloud", service="azure-sim-app",
             environment="azure-sim")  # another environment
    aws_line(loki, inc["opened_at"], 10, "demo app", service="demo-app", environment="local")
    asyncio.run(evidence.collect_once())
    [row] = evidence_rows(db)
    assert (row.environment, row.service) == ("aws-sim", "aws-sim-app")
    assert [x["line"] for x in row.lines] == [
        "SIMULATED FAULT started", "High CPU: 99% of this container's limit", "GET / 200"]
    assert row.counts == {"warning": 2, "info": 1} and row.total == 3 and row.error is None
    body = client.get(f"/api/incidents/{inc['id']}/logs").json()
    assert body["evidence"]["total"] == 3 and body["message"] is None


def test_the_report_has_a_short_count_by_level(db, loki, evidence):
    inc = add_incident(db)
    for i in range(3):
        aws_line(loki, inc["opened_at"], 10 + i, f"warning {i}", level="warning")
    aws_line(loki, inc["opened_at"], 50, "GET / 200")
    asyncio.run(evidence.collect_once())
    report = asyncio.run(db.run(lambda s: build_incident_report(s, inc["id"], now(), "UTC", 15)))
    assert report["logs"]["counts"] == {"warning": 3, "info": 1}
    assert report["environment"]["simulated"] is True
    assert any("SIMULATED cloud" in note for note in report["simulated"])
    assert "Log lines in the 5 minutes before: 4 (3 warning, 1 info)." in incident_summary(report)


def test_no_lines_says_no_log_lines_found(db, evidence):
    inc = add_incident(db)
    asyncio.run(evidence.collect_once())
    [row] = evidence_rows(db)
    assert row.total == 0 and row.error is None
    assert client.get(f"/api/incidents/{inc['id']}/logs").json()["message"] == "No log lines found"
    report = asyncio.run(db.run(lambda s: build_incident_report(s, inc["id"], now(), "UTC", 15)))
    assert report["logs"]["message"] == "No log lines found"
    assert "No log lines found." in incident_summary(report)


def test_the_count_is_right_even_when_only_the_newest_lines_are_kept(db, loki):
    evidence = LogEvidenceService(db, lk.LokiClient(loki.client(), "http://loki.test"),
                                  EvidenceSettings(settle_seconds=0, max_lines=5))
    inc = add_incident(db)
    for i in range(12):
        aws_line(loki, inc["opened_at"], 5 + i, f"line {i}")
    asyncio.run(evidence.collect_once())
    [row] = evidence_rows(db)
    assert len(row.lines) == 5 and row.truncated is True and row.total == 12


def test_a_host_incident_reads_every_local_service():
    assert scope("cpu", None) == ("local", None)
    assert scope("container_cpu", DEMO) == ("local", "demo-app")
    assert scope("container_cpu", AWS) == ("aws-sim", "aws-sim-app")


def test_a_brand_new_incident_waits_for_its_last_lines(db, loki):
    evidence = LogEvidenceService(db, lk.LokiClient(loki.client(), "http://loki.test"),
                                  EvidenceSettings(settle_seconds=10))
    inc = add_incident(db, opened=now())
    result = asyncio.run(evidence.collect_once())
    assert result["waiting"] == [inc["id"]] and evidence_rows(db) == []


def test_evidence_is_saved_once_and_never_overwritten(db, loki, evidence):
    inc = add_incident(db)
    asyncio.run(evidence.collect_once())
    aws_line(loki, inc["opened_at"], 10, "arrived late")
    asyncio.run(evidence.collect_once())
    [row] = evidence_rows(db)
    assert row.total == 0  # the first answer is kept


# ------------------------------------------------------------------ Loki down


def test_loki_down_never_raises_and_tries_again(db, loki, evidence):
    loki.down = True
    inc = add_incident(db)
    result = asyncio.run(evidence.collect_once())
    assert result["waiting"] == [inc["id"]] and result["error"]["code"] == "loki_unavailable"
    assert evidence_rows(db) == []  # nothing saved: it tries again next round
    loki.down = False
    asyncio.run(evidence.collect_once())
    assert len(evidence_rows(db)) == 1


def test_loki_down_for_too_long_is_recorded_not_guessed(db, loki, evidence):
    loki.down = True
    inc = add_incident(db, opened=now() - timedelta(minutes=31))
    result = asyncio.run(evidence.collect_once())
    assert result["gave_up"] == [inc["id"]]
    [row] = evidence_rows(db)
    assert row.total == 0 and row.error.startswith("Log lines could not be read")
    report = asyncio.run(db.run(lambda s: build_incident_report(s, inc["id"], now(), "UTC", 15)))
    assert report["logs"]["total"] is None  # unknown, NOT zero
    assert "could not be read" in incident_summary(report)


def test_loki_slow_is_a_timeout_not_a_hang(db, loki, evidence):
    loki.slow = True
    add_incident(db)
    result = asyncio.run(asyncio.wait_for(evidence.collect_once(), timeout=5))
    assert result["error"]["code"] == "loki_unavailable"


def test_loki_down_the_whole_workflow_still_works(db, loki, evidence, orchestrator, docker,
                                                  prometheus):
    """Incident -> proposal -> approval -> verified restart, with Loki stopped."""
    loki.down = True
    docker.add(AWS, service="aws-sim")
    prometheus.containers[AWS] = 97.0
    prometheus.cloud_up[AWS] = 1
    docker.on_restart = lambda name: prometheus.containers.update({name: 4.0})

    async def scenario():
        for _ in range(2):
            await orchestrator.run_once("manual")
            await orchestrator.remediation.wait_idle()
            await evidence.collect_once()
        [pending] = await orchestrator.remediation.pending()
        await orchestrator.remediation.approve(pending["id"], "alice", None)
        await orchestrator.remediation.drive(pending["id"])
        return await orchestrator.remediation.load(pending["id"])

    assert asyncio.run(scenario())["status"] == "succeeded"
    assert client.get("/api/logs").status_code == 503
    assert client.get("/api/logs").json()["error"]["code"] == "loki_unavailable"
    cards = client.get("/api/environments").json()
    assert cards["loki"]["ok"] is False and len(cards["environments"]) == 3


def test_the_logs_api_reads_with_filters(loki):
    t = now() - timedelta(minutes=1)
    loki.add(t, "SIMULATED FAULT started", service="aws-sim-app", environment="aws-sim",
             provider="aws", level="warning")
    loki.add(t, "GET / 200", service="demo-app", environment="local", provider="local",
             level="info")
    body = client.get("/api/logs", params={"environment": "aws-sim", "level": "warning"}).json()
    assert [x["line"] for x in body["lines"]] == ["SIMULATED FAULT started"]
    assert body["lines"][0]["environment"] == "aws-sim"
    assert body["filters"]["levels"] == ["debug", "info", "warning", "error"]
    empty = client.get("/api/logs", params={"environment": "azure-sim"}).json()
    assert empty["lines"] == [] and empty["message"] == "No log lines found"


# -------------------------------------------------- the demo app's own logging


@pytest.fixture
def demo_app(monkeypatch):
    monkeypatch.setenv("LOKI_URL", "http://127.0.0.1:1")  # nothing listens there
    spec = importlib.util.spec_from_file_location("demo_app_logs", DEMO_APP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("text, hidden", [
    ("GET /x?token=abc123", "abc123"),
    ("Authorization: Bearer s3cr3t-value", "s3cr3t-value"),
    ("password=hunter2 and more", "hunter2"),
    ("api_key: K-123", "K-123"),
])
def test_the_demo_app_never_logs_a_secret(demo_app, text, hidden):
    assert hidden not in demo_app.clean(text) and "[REDACTED]" in demo_app.clean(text)


def test_the_demo_app_logs_the_path_without_its_query_and_no_headers(demo_app, capsys):
    handler = demo_app.Handler.__new__(demo_app.Handler)
    handler.command, handler.path = "POST", "/fault/start?token=abc&user=me"
    handler.headers = {"Authorization": "Bearer xyz", "X-Approver-Token": "t"}
    handler.log_request(200)
    out = capsys.readouterr().out
    assert "[info] POST /fault/start 200" in out
    assert "abc" not in out and "xyz" not in out and "Approver" not in out


def test_the_demo_app_keeps_working_when_loki_is_down_or_full(demo_app):
    for _ in range(demo_app._logs.maxsize + 5):
        demo_app.log("info", "x")  # never blocks, never raises
    assert demo_app.log_stats["dropped"] == 5


def test_the_demo_app_pushes_the_format_loki_expects(demo_app):
    body = demo_app.json.loads(demo_app.loki_body([(1, "warning", "w"), (2, "info", "i")]))
    stream = body["streams"][0]
    assert set(stream["stream"]) == {"service", "environment", "provider", "level"}
    assert stream["values"] == [["1", "w"]]  # nanoseconds as a STRING, as Loki requires


def test_the_demo_app_flushes_quickly_at_shutdown_even_with_loki_down(demo_app):
    demo_app.log("info", "last words")
    import time
    began = time.monotonic()
    demo_app.flush_logs(timeout=1.0)  # nothing listens at LOKI_URL: fails fast
    assert time.monotonic() - began < 2 and demo_app._logs.empty()
    assert demo_app.log_stats["dropped"] >= 1


def test_a_hanging_last_flush_cannot_hold_a_docker_stop(demo_app, monkeypatch):
    """Found live: demo-v2 was stopped while Loki was being recreated and
    exited 137 after Docker's 10-second grace period. The last work now gets
    at most SHUTDOWN_SECONDS, then the app exits with code 0 anyway."""
    import threading
    import time
    release = threading.Event()
    monkeypatch.setattr(demo_app, "flush_logs", lambda timeout=1.0: release.wait(30))
    monkeypatch.setattr(demo_app, "SHUTDOWN_SECONDS", 0.5)
    began = time.monotonic()
    with pytest.raises(SystemExit) as exit_info:
        demo_app.on_sigterm()
    release.set()
    assert exit_info.value.code == 0
    assert time.monotonic() - began < 2


def test_a_restart_is_not_logged_as_stopped_by_hand(demo_app, capsys):
    demo_app._fault["process"] = type("P", (), {"is_alive": lambda self: True,
                                                "terminate": lambda self: None,
                                                "join": lambda self, timeout=None: None})()
    demo_app.stop_fault("because the container is stopping (docker stop or restart)")
    out = capsys.readouterr().out
    assert "stopped because the container is stopping" in out and "by hand" not in out
