"""Shared fixtures. Every test gets its own empty in-memory database."""

import pytest

from app.main import app, get_agent, get_db, get_orchestrator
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
def orchestrator(prometheus, db):
    return OrchestratorService(prometheus.agent(), db, interval_seconds=15)


@pytest.fixture(autouse=True)
def wire_app(db, orchestrator, prometheus):
    """Point the FastAPI app at the test database and orchestrator."""
    app.dependency_overrides[get_agent] = prometheus.agent
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    yield
    app.dependency_overrides.clear()
