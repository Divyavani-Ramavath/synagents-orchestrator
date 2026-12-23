"""Reads ONE metric from Prometheus, for the before/after record of an action.

Verification never trusts the Docker answer alone ("restart: OK" only means
Docker restarted it). It re-reads the real metric that opened the incident.
"""

from datetime import datetime, timezone
from typing import Any

from ..agents.monitoring import MonitoringError, PrometheusClient
from ..agents.monitoring import queries

# Host metrics: the same PromQL the live dashboard cards use.
_HOST_FIELDS = {"cpu": "cpu_percent", "memory": "memory_percent",
                "disk": "disk_percent", "load": "load_1m"}


class MetricProbe:
    def __init__(self, prometheus: PrometheusClient):
        self._prometheus = prometheus

    async def read(self, metric: str, target: str | None = None) -> dict[str, Any]:
        """{"metric", "target", "value", "at"} with "error" when it could not be read.

        A failed read is returned as value None plus the reason - never as 0,
        which would look like a perfect recovery.
        """
        reading: dict[str, Any] = {"metric": metric, "target": target, "value": None,
                                   "at": datetime.now(timezone.utc).isoformat()}
        if metric == "container_cpu":
            promql = queries.container_cpu(target)
        elif metric in _HOST_FIELDS:
            promql = queries.current_queries()[_HOST_FIELDS[metric]]
        else:
            return {**reading, "error": f"No single PromQL reading is defined for '{metric}'."}
        try:
            reading["value"] = await self._prometheus.query_value(promql)
        except MonitoringError as err:
            return {**reading, "error": err.message}
        if reading["value"] is None:
            reading["error"] = "Prometheus has no reading (target down or not scraped yet)."
        return reading
