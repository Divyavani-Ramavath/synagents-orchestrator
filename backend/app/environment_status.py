"""Phase 13: one status card per environment (the Environments page).

Every number is read from Prometheus or PostgreSQL when asked. Each reading
is asked separately, so one environment that stops answering shows "No data"
(None, never 0) and every other environment is still shown.

  status      up       Prometheus's last scrape of it worked
              down     Prometheus tried and could not reach it
              no data  Prometheus has nothing about it (or cannot be asked)
  cpu         local: the host's CPU (job "node"); a SIMULATED cloud: its
              container's CPU in percent of its limit (job "cloud-sim")
  uptime      local: since the host booted; a SIMULATED cloud: since its app
              process started (its own synagents_demo_app_start_time_seconds)
"""

import asyncio
from typing import Any

from . import environments
from .agents.monitoring import MonitoringError, queries
from .db import DatabaseError, repository

STATUS_UP, STATUS_DOWN, STATUS_NO_DATA = "up", "down", "no data"


async def _vector(prometheus, promql: str) -> tuple[dict[str, float], dict | None]:
    """{container: value}, or ({}, error). Never raises for Prometheus problems."""
    try:
        rows = await prometheus.query(promql)
    except MonitoringError as exc:
        return {}, exc.to_dict()
    out = {}
    for row in rows:
        try:
            out[row["metric"].get("container", "")] = float(row["value"][1])
        except (KeyError, ValueError, TypeError, IndexError):
            continue
    return out, None


async def _value(prometheus, promql: str) -> tuple[float | None, dict | None]:
    try:
        return await prometheus.query_value(promql), None
    except MonitoringError as exc:
        return None, exc.to_dict()


def _status(up: float | None) -> str:
    if up is None:
        return STATUS_NO_DATA
    return STATUS_UP if up >= 1 else STATUS_DOWN


async def overview(prometheus, db, cmdb=None) -> dict[str, Any]:
    cpu_q = queries.history_queries(window_seconds=30)["cpu_percent"]
    (sim_up, e1), (demo_up, e2), (cpu, e3), (started, e4), (host_up, e5), \
        (host_cpu, e6), (host_uptime, e7) = await asyncio.gather(
            _vector(prometheus, 'up{job="cloud-sim"}'),
            _vector(prometheus, 'up{job="containers"}'),
            _vector(prometheus, queries.container_cpu()),
            _vector(prometheus, "time() - synagents_demo_app_start_time_seconds"),
            _value(prometheus, queries.EXPORTER_UP),
            _value(prometheus, cpu_q),
            _value(prometheus, queries.current_queries()["uptime_seconds"]))
    errors = [e for e in (e1, e2, e3, e4, e5, e6, e7) if e]
    try:
        open_incidents = await db.run(lambda s: repository.list_incidents(s, "open", 500))
        incidents_error = None
    except DatabaseError as exc:
        open_incidents, incidents_error = None, exc.to_dict()
    try:
        cmdb_names = {s["name"] for s in await cmdb.list_services()} if cmdb else None
    except DatabaseError:
        cmdb_names = None

    cards = []
    for env in environments.all_environments():
        containers = []
        for name in env.containers:
            up = (sim_up if env.simulated else demo_up).get(name)
            containers.append({"container": name, "status": _status(up),
                               "cpu_percent": cpu.get(name), "uptime_seconds": started.get(name)})
        if env.host:
            status, cpu_percent, uptime = _status(host_up), host_cpu, host_uptime
            cpu_of = "the host (node-exporter)"
        else:
            first = containers[0] if containers else {}
            status = first.get("status", STATUS_NO_DATA)
            cpu_percent = first.get("cpu_percent") if status == STATUS_UP else None
            uptime = first.get("uptime_seconds") if status == STATUS_UP else None
            cpu_of = "its container, in percent of its CPU limit"
        mine = None
        if open_incidents is not None:
            mine = [i for i in open_incidents
                    if environments.environment_for(i["metric"], i.get("target")) == env.name]
        cards.append({
            **env.to_dict(),
            "status": status,
            "cpu_percent": cpu_percent, "cpu_of": cpu_of,
            "uptime_seconds": uptime,
            "open_incidents": len(mine) if mine is not None else None,
            "open_incident_ids": [i["id"] for i in mine] if mine is not None else None,
            "containers": containers,
            "services_in_cmdb": ([s for s in env.services if s in cmdb_names]
                                 if cmdb_names is not None else None),
        })
    return {"environments": cards, "errors": errors, "incidents_error": incidents_error,
            "file_error": environments.LOAD_ERROR,
            "note": ("aws-sim and azure-sim are SIMULATED clouds: containers on this "
                     "computer, made from the demo-app image. Their CPU is really measured; "
                     "only the cloud is simulated. No cloud account is used.")}
