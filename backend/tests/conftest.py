"""Shared fixtures. Every test gets its own empty in-memory database.

The model file is kept in a temporary folder per test, so a test can never
read or overwrite the model a real run trained.
"""

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app import config
from app.cmdb.service import CmdbService
from app.logs.evidence import EvidenceSettings, LogEvidenceService
from app.logs.loki import LokiClient
from app.main import (app, get_a2a_token, get_agent, get_approver_token, get_cmdb, get_db,
                      get_event_secret, get_evidence, get_orchestrator, get_resources)
from app.deployment.service import DeploymentService, DeploySettings
from app.ml.model_store import ModelStore
from app.orchestrator import OrchestratorService
from app.remediation.service import RemediationService, Settings
from app.reporting.service import ReportingService, ReportSettings
from app.resources.advice import Rules
from app.resources.service import ResourceService

from .fakes import FakeDemoApps, FakeDocker, FakeLoki, FakePrometheus, sqlite_db

APPROVER_TOKEN = "test-approver-token"
# Phase 11: each has its OWN value, different from the approver token.
EVENT_SECRET = "test-event-webhook-secret"
A2A_TOKEN = "test-a2a-token"


@pytest.fixture
def prometheus():
    return FakePrometheus()


@pytest.fixture
def db():
    database = sqlite_db()
    yield database
    database.close()


@pytest.fixture
def store(tmp_path):
    """An empty model store in this test's own temporary folder."""
    return ModelStore(tmp_path / "predictive.joblib")


@pytest.fixture
def docker():
    return FakeDocker()


@pytest.fixture
def checkpointer():
    """Stands in for the PostgreSQL checkpointer. Like PostgreSQL, it outlives
    a RemediationService object, which is how the tests simulate a restart."""
    return InMemorySaver()


async def _no_wait(_seconds: float) -> None:
    """Verification waits 30s in real life; the tests do not."""


def make_remediation(db, prometheus, docker, checkpointer, tmp_path, **settings):
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    return RemediationService(
        db, prometheus.agent().prometheus, docker.client(),
        playbook_path=config.PLAYBOOK_PATH,  # the real playbooks.yml
        temp_dir=scratch,
        settings=Settings(**{"verify_wait_seconds": 0, **settings}),
        checkpointer=checkpointer,
        sleep=_no_wait,
    )


@pytest.fixture
def remediation(db, prometheus, docker, checkpointer, tmp_path):
    return make_remediation(db, prometheus, docker, checkpointer, tmp_path)


@pytest.fixture
def demo(docker):
    """SIMULATED demo-app versions answering /health (Phase 5)."""
    return FakeDemoApps(docker)


def make_deployment(db, prometheus, docker, demo, checkpointer, **settings):
    """A DeploymentService over the fakes. No waiting between checks in tests."""
    return DeploymentService(
        db, prometheus.agent().prometheus, docker.client(), demo.probe(),
        settings=DeploySettings(**{"health_interval_seconds": 0, "startup_attempts": 3,
                                   "metrics_attempts": 3, "verify_timeout_seconds": 5,
                                   **settings}),
        checkpointer=checkpointer,
        sleep=_no_wait,
    )


@pytest.fixture
def deployment(db, prometheus, docker, demo, checkpointer):
    return make_deployment(db, prometheus, docker, demo, checkpointer)


def make_cmdb(db, prometheus, clock=None):
    """Phase 9: the CMDB, seeded from the real backend/services.yml."""
    kwargs = {"clock": clock} if clock else {}
    return CmdbService(db, prometheus.agent().prometheus, config.SERVICES_PATH, **kwargs)


@pytest.fixture
def cmdb(db, prometheus):
    return make_cmdb(db, prometheus)


def make_reporting(db, clock=None, cmdb=None, **settings):
    """Phase 6. The daily schedule is OFF unless a test turns it on, so the
    earlier tests do not get a surprise daily report on their first run."""
    settings = {"daily_enabled": False, **settings}
    kwargs = {"clock": clock} if clock else {}
    return ReportingService(db, ReportSettings(**settings), cmdb=cmdb, **kwargs)


@pytest.fixture
def reporting(db, cmdb):
    return make_reporting(db, cmdb=cmdb)


def make_resources(db, docker, cmdb, clock=None, **rules):
    """Phase 10: the resource collector over the fake Docker. Never started in
    the background in tests: each test calls collect_once() itself."""
    kwargs = {"clock": clock} if clock else {}
    return ResourceService(db, docker.client(), "synagents", cmdb, rules=Rules(**rules),
                           **kwargs)


@pytest.fixture
def resources(db, docker, cmdb):
    return make_resources(db, docker, cmdb)


@pytest.fixture
def orchestrator(prometheus, db, store, remediation, deployment, reporting):
    return OrchestratorService(
        prometheus.agent(),
        db,
        interval_seconds=15,
        store=store,
        # The background tasks are not started in tests: each test triggers the
        # runs it wants, so nothing happens behind its back.
        retrain_enabled=False,
        remediation=remediation,
        deployment=deployment,
        reporting=reporting,
    )


@pytest.fixture
def loki():
    """Phase 13: a pretend Loki. The lines in it are MADE UP by each test."""
    return FakeLoki()


@pytest.fixture
def evidence(db, loki):
    return LogEvidenceService(db, LokiClient(loki.client(), "http://loki.test", timeout=1),
                              EvidenceSettings(settle_seconds=0))


@pytest.fixture(autouse=True)
def wire_app(db, orchestrator, prometheus, cmdb, resources, evidence):
    """Point the FastAPI app at the test database and orchestrator."""
    app.dependency_overrides[get_agent] = prometheus.agent
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    app.dependency_overrides[get_cmdb] = lambda: cmdb
    app.dependency_overrides[get_resources] = lambda: resources
    app.dependency_overrides[get_evidence] = lambda: evidence
    app.dependency_overrides[get_approver_token] = lambda: APPROVER_TOKEN
    app.dependency_overrides[get_event_secret] = lambda: EVENT_SECRET
    app.dependency_overrides[get_a2a_token] = lambda: A2A_TOKEN
    yield
    app.dependency_overrides.clear()
