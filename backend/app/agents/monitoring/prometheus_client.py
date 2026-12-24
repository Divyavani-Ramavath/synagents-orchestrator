"""Small client for the Prometheus HTTP API.

Docs: https://prometheus.io/docs/prometheus/latest/querying/api/
"""

import math
from typing import Any

import httpx

from .errors import MonitoringError


def parse_value(raw: str) -> float | None:
    """Prometheus sends numbers as strings, including "NaN" and "+Inf".

    Those two are not real readings (and not valid JSON), so return None.
    """
    value = float(raw)
    return value if math.isfinite(value) else None


class PrometheusClient:
    def __init__(self, http: httpx.AsyncClient):
        # The HTTP client is passed in so that tests can replace the network.
        self._http = http

    async def _get(self, path: str, params: dict[str, Any]) -> list[dict]:
        """Call Prometheus and return the result list, or raise MonitoringError."""
        url = self._http.base_url
        try:
            response = await self._http.get(path, params=params)
        except httpx.TimeoutException as exc:
            raise MonitoringError(
                "prometheus_timeout",
                f"Prometheus at {url} did not answer in time.",
                "It may still be starting. Check: docker compose logs prometheus",
            ) from exc
        except httpx.RequestError as exc:
            raise MonitoringError(
                "prometheus_unreachable",
                f"Cannot connect to Prometheus at {url}.",
                "Start it with: docker compose up -d",
            ) from exc

        try:
            body = response.json()
            if body["status"] == "success":
                return body["data"]["result"]
            reason = body.get("error", "unknown error")
        except (ValueError, KeyError, TypeError, AttributeError):
            reason = f"unexpected reply (HTTP {response.status_code})"

        raise MonitoringError(
            "prometheus_bad_response",
            f"Prometheus could not answer the query: {reason}",
            "Check that PROMETHEUS_URL points to Prometheus, then read its logs.",
        )

    async def query(self, promql: str) -> list[dict]:
        """Instant query: the value right now. One item per matching series."""
        return await self._get("/api/v1/query", {"query": promql})

    async def query_value(self, promql: str) -> float | None:
        """Instant query that gives one number, or None if there is no data."""
        result = await self.query(promql)
        # Each value is a pair: [unix_time, "number as text"]
        return parse_value(result[0]["value"][1]) if result else None

    async def query_range(
        self, promql: str, start: int, end: int, step: int
    ) -> dict[int, float | None]:
        """Range query: one value every `step` seconds, as {unix_time: value}."""
        result = await self.query_range_all(promql, start, end, step)
        return result[0][1] if result else {}

    async def query_range_all(
        self, promql: str, start: int, end: int, step: int
    ) -> list[tuple[dict[str, str], dict[int, float | None]]]:
        """The same, for EVERY matching series: [(labels, {unix_time: value})]."""
        result = await self._get(
            "/api/v1/query_range",
            {"query": promql, "start": start, "end": end, "step": step},
        )
        return [
            (series["metric"], {int(ts): parse_value(raw) for ts, raw in series["values"]})
            for series in result
        ]
