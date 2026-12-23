"""Phase 7: after `docker compose up -d`, only the approved version keeps running.

Found in Phase 7: since the whole project starts with ONE command
(`docker compose up -d --build`), Compose creates AND starts all three
demo-app versions. Before the fix the backend then saw three running versions,
"live" was nothing, and every deployment was blocked by the pre-check "at most
one version running" until someone stopped two containers by hand.

DeploymentService.reconcile() (run on every tick) stops the versions that no
deployment made live. SIMULATED DATA: FakeDocker stands in for Docker.
"""

import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.db import Deployment, Event, Incident

V1, V2, V3 = "synagents-demo-v1", "synagents-demo-v2", "synagents-demo-v3-broken"


@pytest.fixture(autouse=True)
def all_three_running(docker):
    """What `docker compose up -d` leaves behind: every version is running."""
    docker.add_demo_versions(live="v1")
    for name in (V2, V3):
        docker.containers[name]["running"] = True


def finished(db, status, from_version, to_version):
    """A deployment that already ended, as the history records it."""
    now = datetime.now(timezone.utc)

    def work(s):
        s.add(Deployment(app="demo-app", kind="deploy", status=status,
                         from_version=from_version, to_version=to_version,
                         requested_by="alice", reason="", prechecks=[], health_results=[],
                         requested_at=now, expires_at=now, finished_at=now))
    asyncio.run(db.run(work))


def running(docker):
    return sorted(n for n, c in docker.containers.items() if c["running"])


def deploy_events(db):
    rows = asyncio.run(db.run(lambda s: list(s.scalars(select(Event).order_by(Event.id)))))
    return [e.message for e in rows if e.source == "deploy"]


def test_fresh_install_keeps_v1_and_stops_the_others(deployment, docker, db):
    stopped = asyncio.run(deployment.reconcile())

    assert sorted(stopped) == [V2, V3]
    assert running(docker) == [V1]
    assert all(name in docker.containers for name in (V1, V2, V3))  # stopped, never deleted
    message = deploy_events(db)[-1]
    assert "No deployment is recorded yet" in message and "Nothing was deployed" in message


def test_keeps_the_version_the_last_success_made_live(deployment, docker, db):
    finished(db, "succeeded", "v1", "v2")

    asyncio.run(deployment.reconcile())
    assert running(docker) == [V2]


def test_keeps_the_old_version_after_a_rollback(deployment, docker, db):
    finished(db, "succeeded", "v1", "v2")
    finished(db, "rolled_back", "v2", "v3-broken")

    asyncio.run(deployment.reconcile())
    assert running(docker) == [V2]


def test_then_the_pre_checks_pass_again(deployment, docker, db):
    asyncio.run(deployment.reconcile())
    facts = asyncio.run(deployment.gather("deploy", None))
    from app.deployment.checks import live_version
    assert live_version(facts.containers) == "v1"


def test_does_nothing_while_a_deployment_is_in_progress(deployment, docker, db):
    finished(db, "verifying", "v1", "v2")  # in progress: v1 AND v2 run on purpose

    assert asyncio.run(deployment.reconcile()) == []
    assert docker.stops() == []


def test_does_nothing_after_a_failed_rollback(deployment, docker, db):
    finished(db, "failed", "v1", "v2")  # a human has to look at this

    assert asyncio.run(deployment.reconcile()) == []
    assert docker.stops() == []


def test_does_nothing_with_one_version_running(deployment, docker):
    for name in (V2, V3):
        docker.containers[name]["running"] = False

    assert asyncio.run(deployment.reconcile()) == []
    assert docker.mutations() == []


def test_docker_down_is_not_an_error(deployment, docker):
    docker.down = True
    assert asyncio.run(deployment.reconcile()) == []


def test_closes_incidents_of_the_stopped_versions(deployment, docker, db):
    now = datetime.now(timezone.utc)
    asyncio.run(db.run(lambda s: s.add(Incident(
        severity="critical", metric="container_cpu", target=V3, value=95.0, threshold=85.0,
        status="open", opened_at=now))))

    asyncio.run(deployment.reconcile())
    incident = asyncio.run(db.run(lambda s: s.scalars(select(Incident)).one()))
    assert incident.status == "resolved"


def test_tick_runs_it(deployment, docker):
    asyncio.run(deployment.tick())
    assert running(docker) == [V1]
