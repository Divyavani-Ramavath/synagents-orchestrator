"""SIMULATED DATA for tests only.

These stand-ins replace Prometheus and PostgreSQL so the tests run without
Docker. Nothing here is used by the application itself.
  - FakePrometheus: answers queries with numbers the test chooses.
  - sqlite_db(): a throw-away in-memory database (the app uses PostgreSQL).
"""

import httpx

from app.agents.monitoring import MonitoringAgent, PrometheusClient
from app.db import Database


def _success(result):
    return httpx.Response(200, json={"status": "success", "data": {"result": result}})


class FakePrometheus:
    """A pretend Prometheus. Change `.cpu` etc. between runs to simulate load."""

    def __init__(self, cpu=10.0, memory=20.0, disk=30.0):
        self.cpu, self.memory, self.disk = cpu, memory, disk
        self.down = False  # True = connection refused

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused")
        query = request.url.params["query"]
        if query.startswith("node_uname_info"):
            labels = {"nodename": "test-host", "sysname": "Linux", "release": "6.0"}
            return _success([{"metric": labels, "value": [0, "1"]}])
        if query.startswith("max(up"):
            value = 1
        elif "node_cpu" in query:
            value = self.cpu
        elif "node_filesystem" in query:
            value = self.disk
        elif "node_memory" in query:
            value = self.memory
        else:
            value = 5
        return _success([{"metric": {}, "value": [0, str(value)]}])

    def agent(self) -> MonitoringAgent:
        http = httpx.AsyncClient(base_url="http://prometheus.test", transport=httpx.MockTransport(self))
        return MonitoringAgent(PrometheusClient(http))


def sqlite_db() -> Database:
    return Database("sqlite://")


def unreachable_postgres() -> Database:
    """A REAL connection attempt to a port where nothing listens."""
    return Database("postgresql+psycopg://nobody:nopass@127.0.0.1:1/none")
