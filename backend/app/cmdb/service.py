"""The CMDB and SLA service the API (and the Reporting Agent) use.

  ensure_seeded()   add the services from services.yml that are not in the
                    database yet. Never changes one that is there.
  list_services()   read every service
  get()             one service, with its dependents and edit history
  edit()            change a service; the API checks the approver token first,
                    and every change is written to the events table
  overview()        the SLA table for the last 24 hours and 7 days
  uptime_between()  uptime over any period, for a report

Uptime comes from Prometheus, everything else from PostgreSQL. If Prometheus
cannot answer, uptime is shown as unavailable (with the reason), never as a
number.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import environments
from ..agents.monitoring.errors import MonitoringError
from ..db import Database, repository
from . import catalog, sla

log = logging.getLogger(__name__)

# The SLA table asks Prometheus for 7 days of data; a dashboard polling it
# should not repeat that every few seconds. An edit clears the cache.
CACHE_SECONDS = 30
WINDOWS = {"24h": timedelta(hours=24), "7d": timedelta(days=7)}
JUDGE_WINDOW = "7d"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CmdbError(Exception):
    status = 400
    code = "cmdb_error"

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message, self.hint = message, hint

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


class ServiceNotFound(CmdbError):
    status, code = 404, "service_not_found"


class InvalidServiceEdit(CmdbError):
    status, code = 422, "invalid_service_edit"


class CmdbService:
    def __init__(self, db: Database, prometheus, catalog_path: Path, clock=utcnow):
        self.db = db
        self.prometheus = prometheus
        self.catalog_path = Path(catalog_path)
        self.clock = clock
        self.seed_error: str | None = None
        self._seeded = False
        self._seed_lock = asyncio.Lock()
        self._cache: tuple[datetime, dict] | None = None

    # ---------------------------------------------------------------- seeding

    async def ensure_seeded(self) -> None:
        """Add missing services from the file, once per backend start.

        A broken file is reported (seed_error, shown by the API) and the
        services already in the database keep working.
        """
        if self._seeded:
            return
        async with self._seed_lock:
            if self._seeded:
                return
            try:
                entries = catalog.load_catalog(self.catalog_path)
            except catalog.CatalogError as exc:
                self.seed_error = exc.message
                log.error("CMDB file refused: %s", exc.message)
                self._seeded = True  # the file will not fix itself until a restart
                return
            added = await self.db.run(lambda s: repository.add_missing_services(s, entries))
            if added:
                log.info("CMDB: added %s from %s", ", ".join(added), self.catalog_path.name)
            self.seed_error = None
            self._seeded = True

    # ---------------------------------------------------------------- reading

    async def list_services(self) -> list[dict]:
        await self.ensure_seeded()
        return await self.db.run(repository.list_services)

    async def by_name(self) -> dict[str, dict]:
        return {s["name"]: s for s in await self.list_services()}

    async def get(self, name: str) -> dict:
        services = await self.list_services()
        found = next((s for s in services if s["name"] == name), None)
        if found is None:
            raise ServiceNotFound(f"There is no service '{name}'.",
                                  "See GET /api/services for the list.")
        history = await self.db.run(lambda s: repository.service_events(s, name))
        return {**found, "dependents": catalog.dependents(services, name), "edits": history}

    async def link_incidents(self, incidents: list[dict]) -> list[dict]:
        """Add the service and its importance to each incident (Part A.4)."""
        services = await self.by_name()
        out = []
        for inc in incidents:
            name = catalog.service_for_incident(inc["metric"], inc.get("target"))
            known = services.get(name)
            env = environments.by_name(environments.environment_for(inc["metric"],
                                                                     inc.get("target")))
            out.append({**inc, "service": name if known else None,
                        "service_importance": known["importance"] if known else None,
                        # Phase 13: which environment, and whether it is SIMULATED.
                        "environment": env.name, "environment_simulated": env.simulated})
        return out

    # ---------------------------------------------------------------- editing

    async def edit(self, name: str, changes: dict[str, Any], editor: str,
                   note: str | None) -> dict:
        """Check the whole service as it would be after the edit, then save it."""
        services = await self.by_name()
        current = services.get(name)
        if current is None:
            raise ServiceNotFound(f"There is no service '{name}'.",
                                  "See GET /api/services for the list.")
        unknown = set(changes) - set(repository.SERVICE_FIELDS)
        if unknown:
            raise InvalidServiceEdit(f"These fields cannot be edited: {', '.join(sorted(unknown))}.",
                                     f"Editable: {', '.join(repository.SERVICE_FIELDS)}.")
        if not changes:
            raise InvalidServiceEdit("Nothing to change.", "Send at least one field.")
        try:
            after = catalog.check_service({**current, **changes}, f"Service '{name}'")
            catalog.check_dependencies({**services, name: after})
        except catalog.CatalogError as exc:
            raise InvalidServiceEdit(exc.message, "Fix the value and send it again.") from exc
        clean = {field: after[field] for field in changes}
        result = await self.db.run(lambda s: repository.edit_service(
            s, name, clean, editor, note, self.clock()))
        self._cache = None  # targets may have changed
        return result

    # ---------------------------------------------------------------- SLA

    async def uptime_between(self, start: datetime, end: datetime) -> dict[str, Any]:
        """{"uptime": {service: summary}, "error": None or text, "step_seconds": n}."""
        start_ts, end_ts = int(start.timestamp()), int(end.timestamp())
        if self.prometheus is None:
            return {"uptime": {}, "error": "Prometheus is not connected to this service.",
                    "step_seconds": None}
        try:
            fetched = await sla.fetch_slots(self.prometheus, start_ts, end_ts)
        except MonitoringError as exc:
            return {"uptime": {}, "error": exc.message, "step_seconds": None}
        return {"uptime": {name: sla.summarize(f["slots"], start_ts, end_ts)
                           for name, f in fetched.items()},
                "error": None,
                "step_seconds": next(iter(fetched.values()))["step"] if fetched else None}

    async def overview(self) -> dict[str, Any]:
        """The SLA table, for the last 24 hours and the last 7 days."""
        now = self.clock()
        if self._cache and (now - self._cache[0]).total_seconds() < CACHE_SECONDS:
            return self._cache[1]
        services = await self.list_services()
        # Slots end on whole minutes, so 24h and 7d come from ONE 7-day answer.
        end_ts = int(now.timestamp()) // sla.BUCKET_SECONDS * sla.BUCKET_SECONDS
        end = datetime.fromtimestamp(end_ts, timezone.utc)
        longest = max(WINDOWS.values())
        fetched, error = {}, None
        if self.prometheus is None:
            error = "Prometheus is not connected to this service."
        else:
            try:
                fetched = await sla.fetch_slots(self.prometheus,
                                                end_ts - int(longest.total_seconds()), end_ts)
            except MonitoringError as exc:
                error = exc.message
        uptime = {w: {name: sla.summarize(f["slots"], end_ts - int(span.total_seconds()), end_ts)
                      for name, f in fetched.items()}
                  for w, span in WINDOWS.items()}
        incidents = await self.db.run(
            lambda s: repository.incidents_for_sla(s, now - WINDOWS[JUDGE_WINDOW]))
        rows = sla.service_rows(services, incidents, uptime, now, list(WINDOWS), JUDGE_WINDOW,
                                uptime_error=error)
        result = {
            "generated_at": now.isoformat(),
            "windows": {w: {"start": (end - span).isoformat(), "end": end.isoformat()}
                        for w, span in WINDOWS.items()},
            "judged_on": JUDGE_WINDOW,
            "prometheus_error": error,
            "seed_error": self.seed_error,
            "rules": {"slot_seconds": sla.BUCKET_SECONDS,
                      "scrape_interval_seconds": sla.SCRAPE_INTERVAL_SECONDS,
                      "min_measured_percent": round(100 * sla.MIN_MEASURED_SHARE),
                      "at_risk_percent": round(100 * sla.AT_RISK_SHARE),
                      "fix_times_from": (now - WINDOWS[JUDGE_WINDOW]).isoformat()},
            "services": rows,
        }
        self._cache = (now, result)
        return result


def build_from_config(db: Database, prometheus) -> CmdbService:
    from .. import config

    return CmdbService(db, prometheus, config.SERVICES_PATH)
