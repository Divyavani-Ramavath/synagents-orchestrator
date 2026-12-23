"""Asks a demo-app version "are you healthy?" over HTTP: GET /health.

One check passes only if ALL of these are true:
  * it answered at all (a refused connection or a timeout is a FAIL),
  * with HTTP 200,
  * with JSON that says {"status": "ok"},
  * and says it is the version we deployed. This catches "the container
    started, but it is the wrong build".

Every check returns a plain dict, saved in the deployments table, so the
dashboard and the audit trail show exactly what was asked and what came back.
"""

from datetime import datetime, timezone
from typing import Any

import httpx

from .versions import Version


class HealthProbe:
    def __init__(self, http: httpx.AsyncClient):
        # Passed in so the tests can replace the network with a fake demo-app.
        self._http = http

    async def check(self, version: Version) -> dict[str, Any]:
        result: dict[str, Any] = {"at": datetime.now(timezone.utc).isoformat(),
                                  "version": version.version, "url": version.health_url,
                                  "passed": False}
        try:
            response = await self._http.get(version.health_url)
        except httpx.TimeoutException:
            return {**result, "detail": "No answer in time (timeout)."}
        except httpx.RequestError as exc:
            return {**result, "detail": f"No answer: {type(exc).__name__} (not listening yet?)."}

        result["http_status"] = response.status_code
        try:
            body = response.json()
        except ValueError:
            return {**result, "detail": f"HTTP {response.status_code}, but the body is not JSON."}
        if not isinstance(body, dict):
            return {**result, "detail": f"HTTP {response.status_code}, unexpected body."}

        reported = body.get("version")
        if response.status_code != 200 or body.get("status") != "ok":
            why = body.get("error") or body.get("status") or "not ok"
            return {**result, "reported_version": reported,
                    "detail": f"HTTP {response.status_code}: {why}"}
        if reported != version.version:
            return {**result, "reported_version": reported,
                    "detail": f"Healthy, but it says it is {reported!r}, not {version.version!r}."}
        return {**result, "passed": True, "reported_version": reported,
                "detail": f"HTTP 200, status ok, version {reported}."}
