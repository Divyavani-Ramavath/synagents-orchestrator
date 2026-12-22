"""Shared fixtures. Every test gets its own empty in-memory database.

The model file is kept in a temporary folder per test, so a test can never
read or overwrite the model a real run trained.
"""

import pytest

from app.main import app, get_agent, get_db, get_orchestrator
from app.ml.model_store import ModelStore
from app.orchestrator import OrchestratorService

from .fakes import FakePrometheus, sqlite_db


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
def orchestrator(prometheus, db, store):
    return OrchestratorService(
        prometheus.agent(),
        db,
        interval_seconds=15,
        store=store,
        # The background tasks are not started in tests: each test triggers the
        # runs it wants, so nothing happens behind its back.
        retrain_enabled=False,
    )


@pytest.fixture(autouse=True)
def wire_app(db, orchestrator, prometheus):
    """Point the FastAPI app at the test database and orchestrator."""
    app.dependency_overrides[get_agent] = prometheus.agent
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    yield
    app.dependency_overrides.clear()
