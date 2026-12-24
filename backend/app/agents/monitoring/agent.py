"""The Monitoring Agent: turns PromQL answers into clean metrics."""

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Literal

from . import queries
from .errors import MonitoringError
from .models import (
    CurrentMetrics,
    HealthReport,
    HistoryPoint,
    Host,
    MetricsHistory,
    ServiceStatus,
)
from .prometheus_client import PrometheusClient, parse_value

HistoryRange = Literal["15m", "1h", "6h", "24h"]

# range name -> (length in seconds, seconds between points)
# Longer ranges use bigger steps, so a chart never has more than ~120 points.
RANGES: dict[str, tuple[int, int]] = {
    "15m": (15 * 60, 15),
    "1h": (60 * 60, 30),
    "6h": (6 * 60 * 60, 180),
    "24h": (24 * 60 * 60, 720),
}

# How much recent CPU history each container reading carries, and how far apart
# its points are. The Predictive Agent fits its trend line through these.
CONTAINER_HISTORY_SECONDS = 5 * 60
CONTAINER_HISTORY_STEP = 15

EXPORTER_HINT = "Check it with: docker compose ps, then: docker compose logs node-exporter"


class MonitoringAgent:
    name = "monitoring"

    def __init__(self, prometheus: PrometheusClient):
        self._prometheus = prometheus

    @property
    def prometheus(self) -> PrometheusClient:
        """Shared with the Remediation Agent, which re-reads metrics to verify a fix."""
        return self._prometheus

    async def containers(self) -> list[dict[str, Any]]:
        """CPU use of each measured container, in percent of its own CPU limit.

        Each entry also carries "recent", the last few minutes as (unix time,
        percent) pairs, oldest first. Prometheus already has that history, so
        nothing extra is stored for it.

        Returns [] when no container exports metrics (for example, the demo-app
        is not started). That is normal, not an error.
        """
        promql = queries.container_cpu()
        end = int(time.time())
        rows, series = await asyncio.gather(
            self._prometheus.query(promql),
            self._prometheus.query_range_all(
                promql, end - CONTAINER_HISTORY_SECONDS, end, CONTAINER_HISTORY_STEP),
        )
        recent = {labels.get("container"): sorted(points.items()) for labels, points in series}
        out = []
        for row in rows:
            name = row["metric"].get("container")
            if name:  # a series without the label cannot be acted on, so skip it
                out.append({"name": name, "cpu_percent": parse_value(row["value"][1]),
                            "recent": recent.get(name, [])})
        return sorted(out, key=lambda c: c["name"])

    async def health(self) -> HealthReport:
        """Check each part of the chain. Never raises: problems are the answer."""
        exporter = ServiceStatus(
            status="unknown", message="Cannot be checked while Prometheus is down."
        )
        try:
            exporter_up = await self._prometheus.query_value(queries.EXPORTER_UP)
        except MonitoringError as err:
            prometheus = ServiceStatus(status="down", message=err.message, hint=err.hint)
        else:
            prometheus = ServiceStatus(status="up", message="Answering queries.")
            if exporter_up == 1:
                exporter = ServiceStatus(status="up", message="Being scraped by Prometheus.")
            else:
                exporter = ServiceStatus(
                    status="down",
                    message=self._exporter_problem(exporter_up),
                    hint=EXPORTER_HINT,
                )

        all_up = prometheus.status == "up" and exporter.status == "up"
        return HealthReport(
            status="ok" if all_up else "degraded",
            checked_at=datetime.now(timezone.utc),
            backend=ServiceStatus(status="up", message="Running."),
            prometheus=prometheus,
            node_exporter=exporter,
        )

    async def current(self) -> CurrentMetrics:
        """Latest reading of every metric."""
        # Check the exporter first. rate() keeps giving an answer for a few
        # seconds after the exporter stops, and that would look like live data.
        exporter_up = await self._prometheus.query_value(queries.EXPORTER_UP)
        if exporter_up != 1:
            raise MonitoringError(
                "node_exporter_down", self._exporter_problem(exporter_up), EXPORTER_HINT
            )

        # Run all queries at the same time instead of one after another.
        promql = queries.current_queries()
        host_rows, *numbers = await asyncio.gather(
            self._prometheus.query(queries.HOST_INFO),
            *(self._prometheus.query_value(q) for q in promql.values()),
        )
        values = dict(zip(promql, numbers))

        host = None
        if host_rows:
            labels = host_rows[0]["metric"]
            host = Host(
                name=labels.get("nodename", "unknown"),
                system=labels.get("sysname", "unknown"),
                kernel=labels.get("release", "unknown"),
            )

        return CurrentMetrics(
            collected_at=datetime.now(timezone.utc),
            host=host,
            missing=[name for name, value in values.items() if value is None],
            **values,
        )

    async def history(self, range_name: HistoryRange) -> MetricsHistory:
        """Evenly spaced points for the line charts."""
        length, step = RANGES[range_name]
        # Round to whole steps so points do not shift on every refresh.
        end = int(time.time()) // step * step
        start = end - length

        # The rate() window must be at least one step, or data between points
        # would be ignored.
        promql = queries.history_queries(window_seconds=max(30, step))
        results = await asyncio.gather(
            *(self._prometheus.query_range(q, start, end, step) for q in promql.values())
        )
        series = dict(zip(promql, results))

        if not any(series.values()):
            raise MonitoringError(
                "no_history",
                f"Prometheus has no system metrics for the last {range_name}.",
                "If you just started the stack, wait about 30 seconds. "
                "Otherwise check http://localhost:9090/targets",
            )

        # Times with no reading stay None, so the chart shows a gap there.
        points = [
            HistoryPoint(timestamp=ts, **{name: data.get(ts) for name, data in series.items()})
            for ts in range(start, end + 1, step)
        ]
        return MetricsHistory(range=range_name, step_seconds=step, points=points)

    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        """Entry point for the future orchestrator (not used by the API).

        A LangGraph node is a function that receives the shared state and
        returns the part it wants to update, so a later phase can write:

            graph.add_node(agent.name, agent.run)

        Errors are returned instead of raised, so that one failing agent does
        not stop the whole graph.
        """
        try:
            metrics = await self.current()
        except MonitoringError as err:
            return {self.name: {"ok": False, "metrics": None, "containers": [],
                                "error": err.to_dict()}}
        # Container metrics are extra (Phase 4). If they fail, the host metrics
        # are still good, so the run goes on and the failure is reported.
        try:
            containers, containers_error = await self.containers(), None
        except MonitoringError as err:
            containers, containers_error = [], err.to_dict()
        return {
            self.name: {"ok": True, "metrics": metrics.model_dump(mode="json"),
                        "containers": containers, "containers_error": containers_error,
                        "error": None}
        }

    @staticmethod
    def _exporter_problem(exporter_up: float | None) -> str:
        if exporter_up is None:
            return "Prometheus has not scraped Node Exporter yet."
        return "Prometheus cannot reach Node Exporter, so there are no live metrics."
