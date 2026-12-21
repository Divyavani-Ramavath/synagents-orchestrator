"""Runs the graph: one run at a time, on a schedule or on demand, and saves it."""

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from ..agents.monitoring import MonitoringAgent
from ..db import AgentAction, Database, DatabaseError, Event, Incident, MetricsSnapshot
from ..db import repository
from .graph import NODE_INFO, build_graph
from .state import OrchestratorState

log = logging.getLogger(__name__)

RUN_EVENT = "run_finished"  # event message that marks the end of a saved run


class RunInProgress(Exception):
    """A second run was requested while one is still going."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def network_total(metrics: dict[str, Any]) -> float | None:
    """Received + sent. None unless BOTH are known: half a total would mislead."""
    rx = metrics.get("network_receive_bytes_per_second")
    tx = metrics.get("network_transmit_bytes_per_second")
    return None if rx is None or tx is None else rx + tx


class OrchestratorService:
    def __init__(self, monitoring: MonitoringAgent, db: Database, interval_seconds: int):
        self._db = db
        self.interval_seconds = interval_seconds
        self.scheduler_enabled = False
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._last_run: dict[str, Any] | None = None
        self._graph = build_graph(monitoring, self._load_open_incidents, self._save_run)

    # ---------------------------------------------------------------- running

    async def run_once(self, trigger: str, intent: str | None = None) -> dict[str, Any]:
        """Run the whole graph once and return a summary of what happened."""
        if self._lock.locked():
            raise RunInProgress("An orchestrator run is already in progress.")
        async with self._lock:
            initial: OrchestratorState = {
                "run_id": str(uuid.uuid4()),
                "trigger": trigger,
                "intent": intent,
                "started_at": _now().isoformat(),
                "path": [],
                "agent_calls": [],
                "notes": [],
            }
            started = time.monotonic()
            last: dict[str, Any] = dict(initial)
            error = None
            try:
                # stream_mode="values" yields the full state after every node,
                # so if a node fails we still know how far the run got.
                async for last in self._graph.astream(initial, stream_mode="values"):
                    pass
            except DatabaseError as exc:
                error = exc.to_dict()
            except Exception as exc:  # a bug or an unexpected failure: show it, do not hide it
                log.exception("Orchestrator run failed")
                error = {"code": "run_failed", "message": f"{type(exc).__name__}: {exc}",
                         "hint": "See the backend terminal for the full traceback."}

            record = self._make_record(last, error, time.monotonic() - started)
            self._last_run = record
            return record

    @staticmethod
    def _make_record(state: dict[str, Any], error: dict | None, seconds: float) -> dict[str, Any]:
        monitoring = state.get("monitoring") or {}
        return {
            "run_id": state["run_id"],
            "trigger": state["trigger"],
            "intent": state.get("intent"),
            "status": "failed" if error else "completed",
            "error": error,
            "started_at": state["started_at"],
            "finished_at": _now().isoformat(),
            "duration_ms": round(seconds * 1000),
            "path": state.get("path", []),
            "route": state.get("route"),
            "route_reason": state.get("route_reason"),
            "monitoring_ok": monitoring.get("ok"),
            "monitoring_error": monitoring.get("error"),
            "saved": state.get("saved"),
            # The shared state, as the dashboard shows it.
            "state": {
                "latest_metrics": monitoring.get("metrics"),
                "active_incidents": state.get("active_incidents", []),
                "pending_actions": state.get("pending_actions", []),
            },
        }

    # -------------------------------------------------------------- scheduler

    def start(self, enabled: bool = True) -> None:
        """Start the repeating background task (called when the API starts)."""
        self.scheduler_enabled = enabled
        if enabled and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="orchestrator-scheduler")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                record = await self.run_once("schedule")
                if record["status"] == "failed":
                    log.warning("Scheduled run failed: %s", record["error"]["message"])
            except RunInProgress:
                pass  # a manual run is going; skip this tick
            await asyncio.sleep(self.interval_seconds)

    # ----------------------------------------------------------------- status

    async def status(self) -> dict[str, Any]:
        """Last run and current state. Falls back to the database after a restart."""
        last, source = self._last_run, "memory"
        if last is None:
            last, source = await self._recover_last_run(), "database"
        return {
            "scheduler": {
                "enabled": self.scheduler_enabled,
                "interval_seconds": self.interval_seconds,
                "run_in_progress": self._lock.locked(),
            },
            "last_run": last,
            "last_run_source": source if last else None,
            "state": last["state"] if last else None,
            "graph_nodes": list(NODE_INFO),
        }

    async def _recover_last_run(self) -> dict[str, Any] | None:
        try:
            event = await self._db.run(lambda s: repository.latest_event(s, "log", RUN_EVENT))
        except DatabaseError:
            return None  # the status endpoint should still answer
        if event is None:
            return None
        d = event["details"]
        return {
            **d, "status": "completed", "error": None, "finished_at": event["created_at"],
            "duration_ms": None, "saved": None,
            "state": {"latest_metrics": d.get("latest_metrics"),
                      "active_incidents": d.get("active_incidents", []),
                      "pending_actions": d.get("pending_actions", [])},
        }

    def describe_graph(self) -> dict[str, Any]:
        """Nodes and edges read from the compiled LangGraph itself."""
        drawable = self._graph.get_graph()
        nodes = [
            {"id": n, "label": NODE_INFO.get(n, {}).get("label", n.strip("_").upper()),
             **{k: v for k, v in NODE_INFO.get(n, {}).items() if k != "label"}}
            for n in drawable.nodes
        ]
        edges = [{"source": e.source, "target": e.target, "conditional": bool(e.conditional)}
                 for e in drawable.edges]
        return {"nodes": nodes, "edges": edges}

    # ------------------------------------------------------------ persistence

    async def _load_open_incidents(self) -> list[dict]:
        return await self._db.run(repository.open_incidents)

    async def _save_run(self, state: OrchestratorState) -> dict[str, int]:
        """The 'log' node's work: write everything from this run, in ONE transaction.

        Either all rows are saved or none are, so the tables never disagree.
        """
        return await self._db.run(lambda session: _write_run(session, state))


def _write_run(session: Session, state: OrchestratorState) -> dict[str, int]:
    now = _now()
    monitoring = state["monitoring"]
    plan = state.get("incident_plan") or {}
    saved = {"snapshots": 0, "incidents_opened": 0, "incidents_updated": 0,
             "incidents_resolved": 0, "agent_actions": 0, "events": 0}

    # 1. The metrics snapshot (only if monitoring really returned numbers).
    if monitoring["ok"]:
        m = monitoring["metrics"]
        session.add(MetricsSnapshot(
            timestamp=datetime.fromisoformat(m["collected_at"]),
            cpu=m["cpu_percent"], memory=m["memory_percent"], disk=m["disk_percent"],
            network=network_total(m), load=m["load_1m"],
        ))
        saved["snapshots"] = 1

    # 2. Incidents.
    for new in plan.get("open", []):
        session.add(Incident(severity=new["severity"], metric=new["metric"], value=new["value"],
                             threshold=new["threshold"], status="open", opened_at=now))
        saved["incidents_opened"] += 1
    for change in plan.get("update", []):
        row = session.get(Incident, change["id"])
        if row is not None and row.status == "open":
            row.value, row.severity, row.threshold = (
                change["value"], change["severity"], change["threshold"])
            saved["incidents_updated"] += 1
    for change in plan.get("resolve", []):
        row = session.get(Incident, change["id"])
        if row is not None and row.status == "open":
            row.value, row.status, row.resolved_at = change["value"], "resolved", now
            saved["incidents_resolved"] += 1

    # 3. Which agents were called.
    for call in state.get("agent_calls", []):
        session.add(AgentAction(created_at=now, **call))
        saved["agent_actions"] += 1

    # 4. The event log: one row per note, then one closing row for the run.
    run_id = state["run_id"]
    for note in state.get("notes", []):
        session.add(Event(created_at=now, run_id=run_id, level=note["level"],
                          source=note["source"], message=note["message"],
                          details=note.get("details", {})))
        saved["events"] += 1
    session.add(Event(
        created_at=now, run_id=run_id, level="info", source="log", message=RUN_EVENT,
        details={
            "run_id": run_id, "trigger": state["trigger"], "intent": state.get("intent"),
            "started_at": state["started_at"], "path": state["path"],
            "route": state.get("route"), "route_reason": state.get("route_reason"),
            "monitoring_ok": monitoring["ok"], "monitoring_error": monitoring["error"],
            "latest_metrics": monitoring["metrics"],
            "active_incidents": state.get("active_incidents", []),
            "pending_actions": state.get("pending_actions", []),
        },
    ))
    saved["events"] += 1
    return saved
