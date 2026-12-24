"""The resource collector (background) and the advice the API shows.

  collect_once()  list this project's containers, keep those of CMDB services,
                  read the RUNNING ones in parallel (details + one stats call
                  each), save one row per container, delete rows > 7 days old
  start()/stop()  the background loop, once a minute. It is its own task: the
                  15-second orchestrator run never waits for it, and a slow or
                  failed collection never delays monitoring.
  overview()      the advice table (cached for one collection interval)

ADVICE ONLY. The Docker calls used are GET /containers/json,
GET /containers/{name}/json and GET /containers/{name}/stats?stream=false, all
read-only, all already allowed by the socket proxy's CONTAINERS=1. Nothing here
starts, stops, updates or changes the limits of any container.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from ..db import Database, DatabaseError, repository
from ..limits import CONTAINER_LIMITS
from ..remediation.docker_client import DockerClient, DockerError
from . import advice, stats

log = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ResourceService:
    def __init__(self, db: Database, docker: DockerClient, project: str, cmdb,
                 rules: advice.Rules | None = None, retention_days: int = 7,
                 enabled: bool = True, clock=utcnow):
        self.db = db
        self.docker = docker
        self.project = project
        self.cmdb = cmdb  # to make sure the services are seeded before the first read
        self.rules = rules or advice.Rules()
        self.retention = timedelta(days=retention_days)
        self.enabled = enabled
        self.clock = clock
        self._loop_task: asyncio.Task | None = None
        self._cache: tuple[datetime, dict] | None = None
        # What the last collection did, shown on the page. None = not run yet.
        self.last: dict[str, Any] | None = None

    # ------------------------------------------------------------ collecting

    async def collect_once(self) -> dict[str, Any]:
        """One collection. Never raises for Docker problems: they are recorded in
        `self.last` (and shown), and no row is written for what was not read."""
        started, cpu_started = self.clock(), time.process_time()
        result: dict[str, Any] = {"at": started.isoformat(), "error": None, "read": [],
                                  "stopped": [], "failed": [], "saved": 0, "deleted": 0}
        try:
            await self.cmdb.ensure_seeded()
            names = {s["name"] for s in await self.cmdb.list_services()}
            listed = await self.docker.list_project(self.project)
        except DockerError as exc:
            result["error"] = exc.to_dict()
            return self._finish(result, started, cpu_started)
        except DatabaseError as exc:
            result["error"] = exc.to_dict()
            return self._finish(result, started, cpu_started)

        targets = []
        for summary in listed:
            service = stats.service_of(summary, names)
            if service is None:
                continue  # not a CMDB service: never read
            name = stats.container_name(summary)
            if summary.get("State") != "running":
                result["stopped"].append(name)  # no sample, never a 0
                continue
            targets.append((name, service))

        readings = await asyncio.gather(*(self._read(n, s, started) for n, s in targets),
                                        return_exceptions=True)
        rows = []
        for (name, _), reading in zip(targets, readings):
            if isinstance(reading, DockerError):
                result["failed"].append({"container": name, **reading.to_dict()})
            elif isinstance(reading, Exception):
                result["failed"].append({"container": name, "code": type(reading).__name__,
                                         "message": str(reading), "hint": ""})
            elif reading is None:
                result["stopped"].append(name)  # it stopped between the list and the read
            else:
                rows.append(reading)
                result["read"].append(name)
        if result["failed"] and not rows and all(
                f.get("code") == "proxy_refused" for f in result["failed"]):
            result["error"] = {**result["failed"][0], "code": "proxy_refused"}
        try:
            result["saved"] = await self.db.run(lambda s: repository.add_resource_samples(s, rows))
            cutoff = started - self.retention
            result["deleted"] = await self.db.run(
                lambda s: repository.delete_old_resource_samples(s, cutoff))
        except DatabaseError as exc:
            result["error"] = exc.to_dict()
        self._cache = None
        return self._finish(result, started, cpu_started)

    def _finish(self, result: dict, started: datetime, cpu_started: float) -> dict:
        result["seconds"] = round((self.clock() - started).total_seconds(), 3)
        # CPU time of the WHOLE backend process during this collection. Other
        # work running at the same moment is included, so this is an upper bound.
        result["process_cpu_seconds"] = round(time.process_time() - cpu_started, 4)
        self.last = result
        return result

    async def _read(self, name: str, service: str, at: datetime) -> dict | None:
        """One running container: its limits and one usage reading, in parallel."""
        details, usage = await asyncio.gather(self.docker.inspect(name), self.docker.stats(name))
        if not (details.get("State") or {}).get("Running"):
            return None
        memory = stats.memory_without_cache(usage)
        cpu = stats.cpu_cores(usage)
        if memory is None and cpu is None:
            return None  # Docker had nothing for it: no row, never a 0
        lim = stats.limits(details)
        return {"taken_at": at, "service": service, "container": name, "cpu_cores": cpu,
                "memory_bytes": memory, "cpu_limit_cores": lim["cpu_cores"],
                "memory_limit_bytes": lim["memory_bytes"]}

    def start(self) -> None:
        if self.enabled and self._loop_task is None:
            self._loop_task = asyncio.create_task(self._loop(), name="resource-collector")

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
                    log.warning("Resource collection: %s", result["error"]["message"])
            except Exception:
                log.exception("Resource collection failed")
            elapsed = time.monotonic() - began
            await asyncio.sleep(max(1.0, self.rules.interval_seconds - elapsed))

    # -------------------------------------------------------------- advice

    async def overview(self) -> dict[str, Any]:
        now = self.clock()
        if self._cache and (now - self._cache[0]).total_seconds() < self.rules.interval_seconds:
            return self._cache[1]
        services = await self.cmdb.list_services()
        since = now - timedelta(seconds=max(advice.WINDOWS.values()))

        def read(session):
            return (repository.resource_samples(session, since, now),
                    repository.container_fault_windows(session, tuple(CONTAINER_LIMITS),
                                                       since, now),
                    repository.resource_sample_stats(session))

        samples, faults, stored = await self.db.run(read)
        table = advice.advise(services, samples, faults, now.timestamp(), self.rules)
        result = {
            "generated_at": now.isoformat(),
            "advice_only": "Advice only. Nothing is changed automatically.",
            "collector": {"enabled": self.enabled, "interval_seconds": self.rules.interval_seconds,
                          "retention_days": self.retention.days, "last": self.last, **stored},
            "rules": self.rules.to_dict(),
            "windows": {w: {"start": (now - timedelta(seconds=s)).isoformat(),
                            "end": now.isoformat()} for w, s in advice.WINDOWS.items()},
            **table,
        }
        self._cache = (now, result)
        return result


def rules_from_config() -> advice.Rules:
    from .. import config

    return advice.Rules(
        min_hours=config.RESOURCE_MIN_HOURS,
        headroom_percent=config.RESOURCE_HEADROOM_PERCENT,
        high_importance_headroom_percent=config.RESOURCE_HIGH_IMPORTANCE_HEADROOM_PERCENT,
        too_big_percent=config.RESOURCE_TOO_BIG_PERCENT,
        min_cpu_cores=config.RESOURCE_MIN_CPU_CORES,
        min_memory_mb=config.RESOURCE_MIN_MEMORY_MB,
        interval_seconds=config.RESOURCE_INTERVAL_SECONDS,
    )


def build_from_config(db: Database, cmdb) -> ResourceService:
    import httpx

    from .. import config

    docker_http = httpx.AsyncClient(
        base_url=config.DOCKER_PROXY_URL,
        # stats?stream=false takes about 1-2 seconds: Docker reads twice.
        timeout=httpx.Timeout(5, read=15),
        trust_env=False,
    )
    return ResourceService(db, DockerClient(docker_http), config.CONTAINER_PREFIX, cmdb,
                           rules=rules_from_config(),
                           retention_days=config.RESOURCE_RETENTION_DAYS,
                           enabled=config.RESOURCE_COLLECTOR_ENABLED)
