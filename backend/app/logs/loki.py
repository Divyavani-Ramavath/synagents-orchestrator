"""Reading Grafana Loki: GET /ready and GET /loki/api/v1/query_range.

LogQL basics needed to read this file:
  {environment="aws-sim", level="warning"}   the log streams with these labels

The query is built ONLY from values on a fixed list (the environments and
services in environments.yml, and four levels). Anything else is refused
before Loki is asked, so a request can never write its own LogQL.
"""

import re
from datetime import datetime, timezone
from typing import Any

import httpx

from .. import config, environments

LEVELS = ("debug", "info", "warning", "error")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class LokiError(Exception):
    """Loki could not answer. Same code / message / hint shape as elsewhere."""

    code = "loki_unavailable"

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message, self.hint = message, hint

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


class BadLogFilter(ValueError):
    """A filter that is not on the allowed list."""


def known_services() -> set[str]:
    return {e.loki_service for e in environments.all_environments()}


def selector(environment: str | None = None, service: str | None = None,
             level: str | None = None) -> str:
    """The LogQL stream selector, from allowed values only."""
    parts = []
    if environment is not None:
        if environments.by_name(environment) is None:
            raise BadLogFilter(f"Unknown environment '{environment}'.")
        parts.append(f'environment="{environment}"')
    if service is not None:
        if service not in known_services():
            raise BadLogFilter(f"Unknown service '{service}'.")
        parts.append(f'service="{service}"')
    if level is not None:
        if level not in LEVELS:
            raise BadLogFilter(f"Unknown level '{level}'. Use one of: {', '.join(LEVELS)}.")
        parts.append(f'level="{level}"')
    if not parts:
        parts.append('environment=~".+"')  # every stream (Loki needs one matcher)
    return "{" + ", ".join(parts) + "}"


def clean_line(text: Any, max_chars: int | None = None) -> str:
    """Untrusted text made safe to keep and show: no control characters, cut short."""
    limit = max_chars or config.LOG_LINE_MAX_CHARS
    text = _CONTROL.sub(" ", str(text)).replace("\n", " ").replace("\t", " ")
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _label(labels: dict, key: str, allowed: set[str] | tuple | None = None) -> str | None:
    value = labels.get(key)
    if not isinstance(value, str):
        return None
    value = clean_line(value, 64)
    return value if allowed is None or value in allowed else None


def ns(at: datetime) -> str:
    return str(int(at.timestamp() * 1_000_000_000))


class LokiClient:
    def __init__(self, http: httpx.AsyncClient | None, base_url: str = "",
                 timeout: float = 3.0):
        self.http, self.base_url, self.timeout = http, base_url.rstrip("/"), timeout

    @property
    def configured(self) -> bool:
        return bool(self.http is not None and self.base_url)

    async def _get(self, path: str, params: dict | None = None) -> httpx.Response:
        if not self.configured:
            raise LokiError("Loki is not configured (LOKI_URL is empty).",
                            "Set LOKI_URL, or start the loki service.")
        try:
            response = await self.http.get(f"{self.base_url}{path}", params=params,
                                           timeout=self.timeout)
        except httpx.TimeoutException as exc:
            raise LokiError(f"Loki did not answer within {self.timeout:g} s.",
                            "Check: docker compose ps loki") from exc
        except httpx.HTTPError as exc:
            raise LokiError(f"Cannot reach Loki: {type(exc).__name__}.",
                            "Check: docker compose ps loki") from exc
        return response

    async def ready(self) -> dict[str, Any]:
        try:
            response = await self._get("/ready")
        except LokiError as exc:
            return {"ok": False, **exc.to_dict()}
        text = clean_line(response.text, 120).strip()
        return {"ok": response.status_code == 200, "status_code": response.status_code,
                "message": text or None}

    async def lines(self, logql: str, start: datetime, end: datetime,
                    limit: int = 100) -> tuple[list[dict], bool]:
        """Log lines between start and end, newest first.

        Returns (lines, truncated). Each line: {at, level, service, environment, line}.
        """
        response = await self._get("/loki/api/v1/query_range", {
            "query": logql, "start": ns(start), "end": ns(end),
            "limit": limit + 1, "direction": "backward"})
        if response.status_code != 200:
            raise LokiError(f"Loki answered HTTP {response.status_code}.",
                            clean_line(response.text, 200))
        try:
            data = response.json()["data"]["result"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LokiError("Loki's answer could not be read.") from exc
        envs = {e.name for e in environments.all_environments()}
        out = []
        for stream in data:
            labels = stream.get("stream") or {}
            for pair in stream.get("values") or []:
                try:
                    at = datetime.fromtimestamp(int(pair[0]) / 1e9, tz=timezone.utc)
                except (ValueError, TypeError, IndexError):
                    continue
                out.append({"at": at.isoformat(),
                            "level": _label(labels, "level", LEVELS) or "unknown",
                            "service": _label(labels, "service", known_services()),
                            "environment": _label(labels, "environment", envs),
                            "line": clean_line(pair[1] if len(pair) > 1 else "")})
        out.sort(key=lambda r: r["at"], reverse=True)
        return out[:limit], len(out) > limit


    async def count_by_level(self, stream_selector: str, start: datetime,
                             end: datetime) -> dict[str, int]:
        """How many lines of each level in (start, end]: Loki counts them all,
        so the numbers are right even when only `limit` lines are kept."""
        seconds = max(1, int((end - start).total_seconds()))
        response = await self._get("/loki/api/v1/query", {
            "query": f"sum by (level) (count_over_time({stream_selector}[{seconds}s]))",
            "time": ns(end)})
        if response.status_code != 200:
            raise LokiError(f"Loki answered HTTP {response.status_code}.",
                            clean_line(response.text, 200))
        try:
            result = response.json()["data"]["result"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LokiError("Loki's answer could not be read.") from exc
        out: dict[str, int] = {}
        for row in result:
            level = _label(row.get("metric") or {}, "level", LEVELS) or "unknown"
            try:
                out[level] = out.get(level, 0) + int(float(row["value"][1]))
            except (KeyError, ValueError, TypeError, IndexError):
                continue
        return out


def counts_by_level(lines: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in lines:
        out[row["level"]] = out.get(row["level"], 0) + 1
    return out
