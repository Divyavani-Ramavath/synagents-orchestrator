"""Phase 6 over HTTP: generate, list, view and download reports, and the exports.

SIMULATED DATA: report_data.py.
"""

import asyncio
import csv
import io

import pytest
from fastapi.testclient import TestClient

from app.main import app, get_db, get_orchestrator
from app.orchestrator import OrchestratorService
from app.reporting import export

from .conftest import make_reporting
from .fakes import unreachable_postgres
from .report_data import NOW, seed

client = TestClient(app)


@pytest.fixture(autouse=True)
def history(db, orchestrator):
    """The seeded day, and a reporting service whose clock says NOW."""
    asyncio.run(seed(db))
    orchestrator.reporting = make_reporting(db, clock=lambda: NOW)


def generate(body):
    return client.post("/api/reports", json=body)


def test_generate_then_again_gives_the_same_report():
    first = generate({"type": "daily", "date": "2026-12-21", "requested_by": "tester"})
    assert first.status_code == 201
    report = first.json()["report"]
    assert report["status"] == "ready" and report["requested_by"] == "tester"
    assert report["data"]["incidents"]["total"] == 3
    again = generate({"type": "daily", "date": "2026-12-21"})
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert again.json()["report"]["id"] == report["id"]
    assert "already exists" in again.json()["message"]


def test_list_and_view():
    rid = generate({"type": "incident", "incident_id": 1}).json()["report"]["id"]
    body = client.get("/api/reports").json()
    assert [r["id"] for r in body["reports"]] == [rid]
    assert "data" not in body["reports"][0]  # the list stays small
    assert body["settings"]["timezone"] == "UTC" and body["generating"] == 0
    full = client.get(f"/api/reports/{rid}").json()["report"]
    assert full["data"]["timeline"][0]["stage"] == "prediction"
    assert client.get("/api/reports?type=daily").json()["reports"] == []


@pytest.mark.parametrize("body, code, status", [
    ({"type": "custom", "start": "2026-12-21T10:00"}, "invalid_report_request", 422),
    ({"type": "custom", "start": "2026-12-21T10:00", "end": "2026-12-21T09:00"},
     "invalid_report_request", 422),
    ({"type": "daily", "date": "2027-01-05"}, "invalid_report_request", 422),
    ({"type": "incident"}, "invalid_report_request", 422),
    ({"type": "incident", "incident_id": 999}, "incident_not_found", 404),
    ({"type": "weekly"}, "invalid_request", 422),
    ({"type": "daily", "date": "yesterday"}, "invalid_request", 422),
])
def test_bad_requests_get_clear_errors(body, code, status):
    response = generate(body)
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code and error["message"]


def test_unknown_report_is_404():
    for path in ("/api/reports/999", "/api/reports/999/download"):
        response = client.get(path)
        assert response.status_code == 404 and response.json()["error"]["code"] == \
            "report_not_found"


def test_a_failed_report_cannot_be_downloaded(monkeypatch):
    from app.reporting import builder
    monkeypatch.setattr(builder, "build_period_report",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("SIMULATED")))
    created = generate({"type": "daily", "date": "2026-12-21"})
    assert created.status_code == 201 and created.json()["report"]["status"] == "failed"
    response = client.get(f"/api/reports/{created.json()['report']['id']}/download")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "report_not_ready"


def test_download_pdf_and_csv():
    rid = generate({"type": "daily", "date": "2026-12-21"}).json()["report"]["id"]
    pdf = client.get(f"/api/reports/{rid}/download?format=pdf")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-")
    assert f"synagents-report-{rid}-daily.pdf" in pdf.headers["content-disposition"]
    csv_reply = client.get(f"/api/reports/{rid}/download?format=csv")
    assert csv_reply.headers["content-type"].startswith("text/csv")
    assert client.get(f"/api/reports/{rid}/download?format=xls").status_code == 422


def test_database_down_gives_503_on_every_report_endpoint(prometheus):
    down = unreachable_postgres()
    orch = OrchestratorService(prometheus.agent(), down, 15, retrain_enabled=False,
                               reporting=make_reporting(down))
    app.dependency_overrides[get_db] = lambda: down
    app.dependency_overrides[get_orchestrator] = lambda: orch
    for method, path in (("get", "/api/reports"), ("get", "/api/reports/1"),
                         ("get", "/api/reports/1/download"), ("post", "/api/reports")):
        kwargs = {"json": {"type": "daily", "date": "2026-12-21"}} if method == "post" else {}
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 503, path
        assert response.json()["error"]["code"] == "database_unreachable"


def test_the_graph_shows_report_as_implemented():
    nodes = {n["id"]: n for n in client.get("/api/orchestrator/graph").json()["nodes"]}
    assert nodes["report"]["implemented"] is True and nodes["report"]["phase"] == 6


# --- the files themselves ---------------------------------------------------------


def stored(kind_body):
    return generate(kind_body).json()["report"]


def csv_rows(row):
    text = export.to_csv(row).decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def test_csv_holds_the_same_numbers_as_the_report():
    row = stored({"type": "daily", "date": "2026-12-21"})
    lines = {(r[0], r[1]): r for r in csv_rows(row)}
    assert lines[("metrics", "CPU average")][2:4] == ["40.000", "%"]
    assert lines[("metrics", "CPU peak")][4] == "at 2026-12-21T10:00:30+00:00"
    assert lines[("incidents", "critical")][2] == "2"
    assert lines[("incidents", "mean time to resolve")][2] == "20.00"
    assert lines[("remediation", "expired")][2] == "1"
    assert lines[("predictions", "followed by a real incident")][2] == "2"
    assert any(r[0] == "simulated" and "SIMULATED" in r[2] for r in csv_rows(row))
    recs = [r for r in csv_rows(row) if r[0] == "recommendation"]
    assert ("cpu-peak" in [r[1] for r in recs]) and "peak=90.0" in \
        next(r for r in recs if r[1] == "cpu-peak")[4]


def test_csv_times_are_in_the_report_time_zone(db, orchestrator):
    orchestrator.reporting = make_reporting(db, clock=lambda: NOW, timezone="Asia/Kolkata")
    row = stored({"type": "custom", "start": "2026-12-21T15:00", "end": "2026-12-21T16:00"})
    lines = {(r[0], r[1]): r for r in csv_rows(row)}
    # 15:00 in India is 09:30 UTC: written in local time WITH its offset.
    assert lines[("report", "period start")][2] == "2026-12-21T15:00:00+05:30"
    assert row["period_start"] == "2026-12-21T09:30:00+00:00"


def test_csv_of_an_empty_period_says_no_data():
    row = stored({"type": "daily", "date": "2026-11-01"})
    rows = csv_rows(row)
    assert ["metrics", "CPU", "No data for this period", "%", ""] in rows
    assert any(r[0] == "incidents" and r[4] == "No data for this period" for r in rows)


def pdf_text(row) -> str:
    """The PDF without compression, so its text can be searched. PDF writes a
    bracket inside text as \\( or \\), so those are turned back first."""
    raw = export.to_pdf(row, compress=False).decode("latin-1")
    return raw.replace("\\(", "(").replace("\\)", ")")


def test_pdf_has_the_sections_numbers_and_charts():
    row = stored({"type": "daily", "date": "2026-12-21"})
    text = pdf_text(row)
    for needle in ("Metrics", "Monitoring gaps", "Incidents", "Predictions", "Recommendations",
                   "40.0 %", "90.0 %", "SIMULATED",
                   # chart titles, drawn into the page by reportlab's charts:
                   "CPU and memory (average per 15 min)",
                   "Remediation actions (proposed in this period)",
                   "Deployments and rollbacks (requested in this period)"):
        assert needle in text, needle
    assert text.count("/Type /Page\n") + text.count("/Type /Page ") >= 1


def test_pdf_of_an_incident_has_its_timeline_and_chart():
    row = stored({"type": "incident", "incident_id": 1})
    text = pdf_text(row)
    for needle in ("Timeline", "prediction", "verification", "recovery", "Approved by alice",
                   "cpu from 5 minutes before to 5 minutes after", "limit 85%"):
        assert needle in text, needle


def test_pdf_of_an_empty_period_says_no_data_instead_of_drawing_zeros():
    row = stored({"type": "daily", "date": "2026-11-01"})
    text = pdf_text(row)
    assert "Chart: No data for this period." in text
    assert "No data for this period: no metrics were collected at all." in text
