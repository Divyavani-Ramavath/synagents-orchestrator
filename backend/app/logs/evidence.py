"""Phase 13: attach log lines to each incident, as evidence.

For every new incident: the lines from LOG_EVIDENCE_MINUTES (5) before it
opened, from the environment and service it is on, are read from Loki and
saved in incident_log_evidence. It runs in its OWN background task (every
10 s), so a slow or stopped Loki never delays a monitoring run, a proposal or
an approval. If Loki cannot be read, it tries again on the next round; once
the incident is older than GIVE_UP_MINUTES, the reason is saved instead, so
the report can say so. Log text is shown as plain text and never decides
anything.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .. import config, environments
from ..cmdb.catalog import service_for_incident
from ..db import Database, DatabaseError, repository
from .loki import LokiClient, LokiError, selector

log = logging.getLogger(__name__)

NO_LINES = "No log lines found"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class EvidenceSettings:
    minutes_before: int = 5
    max_lines: int = 100
    interval_seconds: float = 10
    settle_seconds: float = 10  # the apps send in 1 s batches: wait a little for the last
    give_up_minutes: float = 30
    enabled: bool = True


def scope(metric: str, target: str | None) -> tuple[str, str | None]:
    """(environment, Loki service) whose lines belong to this incident.

    A container's incident: that container's environment and service. A host
    incident (cpu, memory, disk): every service of the host's environment.
    """
    env_name = environments.environment_for(metric, target)
    env = environments.by_name(env_name)
    if target and environments.for_container(target) is not None:
        return env.name, env.loki_service
    if service_for_incident(metric, target) == env.loki_service:
        return env.name, env.loki_service
    return env.name, None


class LogEvidenceService:
    def __init__(self, db: Database, loki: LokiClient,
                 settings: EvidenceSettings | None = None,
                 clock: Callable[[], datetime] = utcnow):
        self.db, self.loki = db, loki
        self.settings = settings or EvidenceSettings()
        self.clock = clock
        self._loop_task: asyncio.Task | None = None
        self.last: dict[str, Any] | None = None  # the last round, for the API

    async def gather(self, incident: dict) -> dict:
        """Read one incident's lines from Loki. Raises LokiError."""
        env, service = scope(incident["metric"], incident.get("target"))
        end = incident["opened_at"]
        start = end - timedelta(minutes=self.settings.minutes_before)
        stream = selector(environment=env, service=service)
        lines, truncated = await self.loki.lines(stream, start, end, self.settings.max_lines)
        counts = await self.loki.count_by_level(stream, start, end)
        return {"incident_id": incident["id"], "fetched_at": self.clock(),
                "window_start": start, "window_end": end, "environment": env,
                "service": service, "query": stream, "lines": lines, "counts": counts,
                "total": sum(counts.values()), "truncated": truncated, "error": None}

    async def collect_once(self) -> dict[str, Any]:
        """One round. Never raises: a problem is recorded in the result."""
        now = self.clock()
        result: dict[str, Any] = {"at": now.isoformat(), "saved": [], "waiting": [],
                                  "gave_up": [], "error": None}
        since = now - timedelta(minutes=self.settings.give_up_minutes + 5)
        try:
            pending = await self.db.run(
                lambda s: repository.incidents_without_log_evidence(s, since))
        except DatabaseError as exc:
            result["error"] = exc.to_dict()
            self.last = result
            return result
        for incident in pending:
            age = (now - incident["opened_at"]).total_seconds()
            if age < self.settings.settle_seconds:
                result["waiting"].append(incident["id"])
                continue
            try:
                fields = await self.gather(incident)
            except LokiError as exc:
                if age < self.settings.give_up_minutes * 60:
                    result["waiting"].append(incident["id"])
                    result["error"] = exc.to_dict()
                    continue  # try again next round
                env, service = scope(incident["metric"], incident.get("target"))
                end = incident["opened_at"]
                fields = {"incident_id": incident["id"], "fetched_at": now,
                          "window_start": end - timedelta(minutes=self.settings.minutes_before),
                          "window_end": end, "environment": env, "service": service,
                          "query": selector(environment=env, service=service), "lines": [],
                          "counts": {}, "total": 0, "truncated": False,
                          "error": f"Log lines could not be read: {exc.message}"}
                result["gave_up"].append(incident["id"])
            try:
                saved = await self.db.run(lambda s, f=fields: repository.add_log_evidence(s, f))
            except DatabaseError as exc:
                result["error"] = exc.to_dict()
                break
            if saved:
                result["saved"].append(incident["id"])
        self.last = result
        return result

    async def for_incident(self, incident_id: int) -> dict | None:
        return await self.db.run(lambda s: repository.log_evidence_for(s, incident_id))

    def start(self) -> None:
        if self.settings.enabled and self._loop_task is None:
            self._loop_task = asyncio.create_task(self._loop(), name="log-evidence")

    async def stop(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
            await asyncio.gather(self._loop_task, return_exceptions=True)
            self._loop_task = None

    async def _loop(self) -> None:
        while True:
            began = time.monotonic()
            try:
                result = await self.collect_once()
                if result["error"]:
                    log.warning("Log evidence: %s", result["error"]["message"])
            except Exception:
                log.exception("Log evidence round failed")
            await asyncio.sleep(max(1.0, self.settings.interval_seconds
                                    - (time.monotonic() - began)))


def build_from_config(db: Database, http) -> LogEvidenceService:
    loki = LokiClient(http, config.LOKI_URL, config.LOKI_TIMEOUT_SECONDS)
    return LogEvidenceService(db, loki, EvidenceSettings(
        minutes_before=config.LOG_EVIDENCE_MINUTES, max_lines=config.LOG_EVIDENCE_MAX_LINES,
        enabled=bool(config.LOKI_URL)))
