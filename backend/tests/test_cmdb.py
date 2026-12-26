"""Phase 9: the CMDB. Seeding from services.yml, editing with the token, keeping edits.

The services file is the REAL backend/services.yml; the database is the usual
throw-away SQLite.
"""

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config
from app.cmdb import catalog
from app.db import Event, Incident
from app.deployment.versions import VERSIONS
from app.main import app

from .conftest import APPROVER_TOKEN, make_cmdb

client = TestClient(app)
AUTH = {"X-Approver-Token": APPROVER_TOKEN}
COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


def names(body):
    return [s["name"] for s in body["services"]]


def cmdb_events(db):
    return asyncio.run(db.run(lambda s: [
        e.message for e in s.scalars(select(Event).where(Event.source == "cmdb"))]))


# --- seeding ---------------------------------------------------------------------


def test_the_file_lists_every_compose_service_with_the_demo_versions_as_one():
    compose = set(yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"])
    demo = {name for name in compose if name.startswith("demo-")}
    assert demo == {"demo-v1", "demo-v2", "demo-v3-broken"}
    # Phase 13: each SIMULATED cloud's container is the CMDB service "<name>-app".
    clouds = {"aws-sim", "azure-sim"}
    assert clouds <= compose
    entries = catalog.load_catalog(config.SERVICES_PATH)
    assert {e["name"] for e in entries} == ((compose - demo - clouds) | {"demo-app", "docker-host"}
                                            | {f"{c}-app" for c in clouds})
    assert all(e["owner"] == "not set" for e in entries)
    demo_app = next(e for e in entries if e["name"] == "demo-app")
    assert all(name in demo_app["maps_to"] for name in demo)


def test_first_start_fills_the_table_from_the_file(db):
    body = client.get("/api/services").json()
    assert len(body["services"]) == 13 and body["seed_error"] is None  # Phase 11 added alertmanager; Phase 13 aws-sim-app, azure-sim-app, loki
    assert names(body)[0] == "docker-host"
    one = client.get("/api/services/demo-app").json()["service"]
    assert one["importance"] == "high" and one["depends_on"] == ["docker-host"]
    assert one["updated_by"] is None and one["edits"] == []
    host = client.get("/api/services/docker-host").json()["service"]
    assert "demo-app" in host["dependents"] and "backend" not in host["dependents"]
    assert any("added 13 service(s)" in m for m in cmdb_events(db))


def test_an_unknown_service_is_a_404():
    reply = client.get("/api/services/nope")
    assert reply.status_code == 404 and reply.json()["error"]["code"] == "service_not_found"


# --- editing -------------------------------------------------------------------------


def edit(name="demo-app", headers=AUTH, **fields):
    return client.patch(f"/api/services/{name}", headers=headers,
                        json={"editor": "alice", **fields})


@pytest.mark.parametrize("headers, status, code", [
    ({}, 401, "missing_approver_token"),
    ({"X-Approver-Token": "wrong"}, 403, "invalid_approver_token"),
])
def test_an_edit_without_the_right_token_is_refused_and_changes_nothing(db, headers, status,
                                                                        code):
    client.get("/api/services")  # seeded
    before = cmdb_events(db)
    reply = edit(headers=headers, owner="mallory")
    assert reply.status_code == status and reply.json()["error"]["code"] == code
    assert client.get("/api/services/demo-app").json()["service"]["owner"] == "not set"
    assert cmdb_events(db) == before  # nothing was recorded either


def test_an_edit_is_saved_and_written_to_the_events_table(db):
    reply = edit(owner="Divya", uptime_target_percent=99.5, note="agreed with the team")
    assert reply.status_code == 200, reply.json()
    assert set(reply.json()["changed"]) == {"owner", "uptime_target_percent"}
    service = client.get("/api/services/demo-app").json()["service"]
    assert (service["owner"], service["uptime_target_percent"], service["updated_by"]) == (
        "Divya", 99.5, "alice")
    [message] = [m for m in cmdb_events(db) if "edited" in m]
    assert "edited by alice" in message and "'not set' -> 'Divya'" in message
    assert "99.0 -> 99.5" in message and "agreed with the team" in message
    assert service["edits"][0]["details"]["changed"]["owner"] == {"from": "not set",
                                                                 "to": "Divya"}


def test_an_edit_that_changes_nothing_writes_no_event(db):
    assert edit(owner="not set").json()["changed"] == {}
    assert not any("edited" in m for m in cmdb_events(db))


@pytest.mark.parametrize("fields, words", [
    ({"depends_on": ["nope"]}, "unknown service"),
    ({"depends_on": ["demo-app"]}, "itself"),
    ({"uptime_target_percent": 120}, "at most 100"),
    ({"fix_target_critical_minutes": 0}, "above 0"),
    ({"type": "spaceship"}, "type must be"),
])
def test_a_bad_edit_is_refused_with_the_reason(fields, words):
    reply = edit(**fields)
    assert reply.status_code == 422 and words in reply.json()["error"]["message"]
    assert client.get("/api/services/demo-app").json()["service"]["updated_by"] is None


def test_a_dependency_loop_is_refused():
    reply = edit(name="docker-host", depends_on=["demo-app"])  # demo-app depends on docker-host
    assert reply.status_code == 422
    assert "loop" in reply.json()["error"]["message"]


def test_importance_must_be_low_medium_or_high():
    assert edit(importance="urgent").status_code == 422


# --- restarts never overwrite edits ----------------------------------------------------


def test_edits_survive_a_restart(db, prometheus):
    first = make_cmdb(db, prometheus)
    asyncio.run(first.edit("postgres", {"owner": "DBA team", "importance": "medium"},
                           "alice", None))
    restarted = make_cmdb(db, prometheus)  # a new backend process, same database
    asyncio.run(restarted.ensure_seeded())
    service = asyncio.run(restarted.get("postgres"))
    assert (service["owner"], service["importance"]) == ("DBA team", "medium")
    assert len(asyncio.run(restarted.list_services())) == 13  # nothing added twice


def test_a_service_added_to_the_file_later_is_added_and_the_rest_left_alone(db, prometheus,
                                                                             tmp_path):
    asyncio.run(make_cmdb(db, prometheus).edit("grafana", {"owner": "Bob"}, "alice", None))
    raw = yaml.safe_load(config.SERVICES_PATH.read_text(encoding="utf-8"))
    for entry in raw["services"]:
        entry["owner"] = "the file says so"  # must NOT reach existing rows
    raw["services"].append({**raw["services"][-1], "name": "new-service", "depends_on": []})
    path = tmp_path / "services.yml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    restarted = make_cmdb(db, prometheus)
    restarted.catalog_path = path
    services = {s["name"]: s for s in asyncio.run(restarted.list_services())}
    assert services["grafana"]["owner"] == "Bob"
    assert services["postgres"]["owner"] == "not set"
    assert services["new-service"]["owner"] == "the file says so"


def test_a_broken_file_is_reported_and_existing_services_keep_working(db, prometheus,
                                                                       tmp_path):
    asyncio.run(make_cmdb(db, prometheus).ensure_seeded())
    broken = tmp_path / "services.yml"
    broken.write_text("services:\n  - name: x\n    type: nonsense\n", encoding="utf-8")
    restarted = make_cmdb(db, prometheus)
    restarted.catalog_path = broken
    assert len(asyncio.run(restarted.list_services())) == 13
    assert restarted.seed_error == "Service 1: 'importance' is required."
    assert client.get("/api/services").json()["seed_error"] is None  # the API's own CMDB is fine


# --- incidents are linked to their service ------------------------------------------------


def test_incidents_show_their_service_and_its_importance(db):
    demo = next(iter(VERSIONS.values())).container
    now = datetime.now(timezone.utc)

    def add(session):
        for metric, target in (("cpu", None), ("container_cpu", demo), ("deployment", demo),
                               ("network", None)):
            session.add(Incident(severity="critical", metric=metric, target=target, value=1.0,
                                 threshold=1.0, status="open", opened_at=now))

    asyncio.run(db.run(add))
    edit(name="docker-host", importance="medium")
    rows = {i["metric"]: i for i in client.get("/api/incidents").json()["incidents"]}
    assert (rows["cpu"]["service"], rows["cpu"]["service_importance"]) == ("docker-host",
                                                                           "medium")
    assert (rows["container_cpu"]["service"], rows["container_cpu"]["service_importance"]) == (
        "demo-app", "high")
    assert rows["deployment"]["service"] == "demo-app"
    assert rows["network"]["service"] is None  # no rule: no guess
