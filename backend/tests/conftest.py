"""Shared fixtures. Every test gets its own empty in-memory database.

The model file is kept in a temporary folder per test, so a test can never
read or overwrite the model a real run trained.
"""

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app import config
from app.main import app, get_agent, get_approver_token, get_db, get_orchestrator
from app.deployment.service import DeploymentService, DeploySettings
from app.ml.model_store import ModelStore
from app.orchestrator import OrchestratorService
from app.remediation.service import RemediationService, Settings

from .fakes import FakeDemoApps, FakeDocker, FakePrometheus, sqlite_db

APPROVER_TOKEN = "test-approver-token"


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


@pytest.fixture
def orchestrator(prometheus, db, store, remediation, deployment):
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
    )


@pytest.fixture(autouse=True)
def wire_app(db, orchestrator, prometheus):
    """Point the FastAPI app at the test database and orchestrator."""
    app.dependency_overrides[get_agent] = prometheus.agent
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    app.dependency_overrides[get_approver_token] = lambda: APPROVER_TOKEN
    yield
    app.dependency_overrides.clear()
