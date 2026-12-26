"""Runs the graph: one run at a time, on a schedule or on demand, and saves it.

Since Phase 3 this class also owns the model: it retrains on a schedule, lets
the dashboard retrain on demand, and reports what the current model is.

Since Phase 4 it also starts the Remediation service's background ticker,
which expires old proposals and carries on approved work after a restart.

Since Phase 5 it does the same for the Deployment service, and turns a
deployment request from the API into an orchestrator run (request_deployment).

Since Phase 6 it also starts the Reporting service's ticker, which makes the
reports that are due even when the router is busy sending runs elsewhere.

Since Phase 11 it records what started each run (schedule, manual, follow-up
or event), owns the EventTrigger that turns Alertmanager alerts into runs,
saves the agents' messages, and deletes agent_messages rows older than 7 days
(that table only). The 15-second schedule does not depend on events at all.
"""

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from ..agents.deployment_agent import DeploymentAgent
from ..agents.monitoring import MonitoringAgent
from ..agents.predictive_agent import PredictiveAgent
from ..agents.remediation_agent import RemediationAgent
from ..agents.reporting_agent import ReportingAgent
from ..db import (
    AgentAction,
    Database,
    DatabaseError,
    Event,
    Incident,
    MetricsSnapshot,
    PredictedIncident,
    Prediction,
)
from ..db import repository
from ..ml import risk, trainer
from ..deployment.service import DeploymentBlocked, DeploymentService
from ..deployment.service import build_from_config as build_deployment
from ..learning.service import LearningService
from ..learning.service import build_from_config as build_learning
from ..ml.model_store import ModelStore
from ..remediation.service import RemediationService, build_from_config
from ..reporting.service import ReportingService
from ..reporting.service import build_from_config as build_reporting
from .. import messages
from .events import EventTrigger
from .graph import NODE_INFO, build_graph
from .state import OrchestratorState

log = logging.getLogger(__name__)

RUN_EVENT = "run_finished"  # event message that marks the end of a saved run

# How long after startup the first automatic training attempt is made. Short,
# but not instant, so the backend finishes starting first.
FIRST_RETRAIN_DELAY_SECONDS = 30


# When a run finds a NEW problem, the next automatic run comes after this many
# seconds instead of the full interval. The Remediation Agent can only propose a
# fix for a problem that is already saved, so without this every proposal would
# wait a whole interval for nothing. Prometheus scrapes every 5 seconds, so the
# extra run still sees a fresh reading.
FOLLOW_UP_SECONDS = 5

# Phase 11: how often old agent messages are deleted, and how old they must be.
MESSAGE_CLEANUP_SECONDS = 3600
MESSAGE_RETENTION_DAYS = 7


class RunInProgress(Exception):
    """A second run was requested while one is still going."""


class TrainingInProgress(Exception):
    """A second training was requested while one is still going."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def network_total(metrics: dict[str, Any]) -> float | None:
    """Received + sent. None unless BOTH are known: half a total would mislead."""
    rx = metrics.get("network_receive_bytes_per_second")
    tx = metrics.get("network_transmit_bytes_per_second")
    return None if rx is None or tx is None else rx + tx


class OrchestratorService:
    def __init__(
        self,
        monitoring: MonitoringAgent,
        db: Database,
        interval_seconds: int,
        store: ModelStore | None = None,
        predictive: PredictiveAgent | None = None,
        retrain_interval_hours: int = 6,
        retrain_enabled: bool = True,
        min_training_minutes: int = 60,
        min_training_rows: int = 50,
        remediation: RemediationService | None = None,
        deployment: DeploymentService | None = None,
        reporting: ReportingService | None = None,
        events_enabled: bool = False,
        event_coalesce_seconds: float = 1.0,
        event_min_gap_seconds: float = 5.0,
        message_retention_days: int = MESSAGE_RETENTION_DAYS,
        learning: LearningService | None = None,
    ):
        self._db = db
        self.interval_seconds = interval_seconds
        self.scheduler_enabled = False
        self.retrain_interval_hours = retrain_interval_hours
        self.retrain_enabled = retrain_enabled
        self._min_training_minutes = min_training_minutes
        self._min_training_rows = min_training_rows

        self._store = store or ModelStore("models/predictive.joblib")
        self._predictive = predictive or PredictiveAgent(
            self._store, self._load_history, interval_seconds
        )

        # Phase 4. The service runs the approval workflows; the agent is the
        # node in this graph that proposes them.
        self.remediation = remediation or build_from_config(db, monitoring.prometheus)
        # Phase 12: learning ranks matching rules and advises. Never approves.
        self.learning = learning or build_learning(db)
        self.remediation_agent = RemediationAgent(self.remediation, self.learning)
        # Phase 5. Same split: the service runs the workflows, the agent is the node.
        self.deployment = deployment or build_deployment(db, monitoring.prometheus)
        self.deployment_agent = DeploymentAgent(self.deployment)
        # Phase 6. The service makes and stores reports; the agent is the node.
        self.reporting = reporting or build_reporting(db)
        self.reporting_agent = ReportingAgent(self.reporting)

        self._lock = asyncio.Lock()
        self._training_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._retrain_task: asyncio.Task | None = None
        self._last_run: dict[str, Any] | None = None
        self._last_training: dict[str, Any] | None = None
        # Phase 11. `events_enabled` is True only when EVENT_WEBHOOK_SECRET is set.
        self.events_enabled = events_enabled
        self.events = EventTrigger(self.run_once, coalesce_seconds=event_coalesce_seconds,
                                   min_gap_seconds=event_min_gap_seconds)
        self.message_retention_days = message_retention_days
        self._cleanup_task: asyncio.Task | None = None

        self._graph = build_graph(
            monitoring,
            self._predictive,
            self.remediation_agent,
            self.deployment_agent,
            self.reporting_agent,
            self._load_open_incidents,
            self._load_open_predicted,
            self._load_recent_risks,
            self._save_run,
            self._load_report_inbox,
        )

    # ---------------------------------------------------------------- running

    async def run_once(self, trigger: str, intent: str | None = None,
                       deploy_request: dict | None = None, wait: bool = False,
                       trigger_details: dict | None = None) -> dict[str, Any]:
        """Run the whole graph once and return a summary of what happened.

        `trigger` says what started it: schedule, manual, follow-up or event.
        `trigger_details` (events only) names the alerts; the run never uses
        any value from them.

        `wait=True` waits for a run in progress to finish instead of refusing
        (used by deployment requests, which must not fail just because a
        scheduled run happened to be going at that moment, and by event runs).
        """
        if self._lock.locked() and not wait:
            raise RunInProgress("An orchestrator run is already in progress.")
        async with self._lock:
            initial: OrchestratorState = {
                "run_id": str(uuid.uuid4()),
                "trigger": trigger,
                "trigger_details": trigger_details,
                "intent": intent,
                "deploy_request": deploy_request,
                "started_at": _now().isoformat(),
                "path": [],
                "agent_calls": [],
                "notes": [],
                "messages": [],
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

    async def request_deployment(self, version: str, requested_by: str,
                                 reason: str) -> dict[str, Any]:
        """POST /api/deployments: one orchestrator run that carries the request.

        Returns the Deployment Agent's answer when it accepted the request.
        Raises DeploymentBlocked, with every reason, when it did not - including
        when the router sent the run elsewhere because something is wrong.
        """
        request = {"version": version, "requested_by": requested_by, "reason": reason}
        record = await self.run_once("manual", "deploy", deploy_request=request, wait=True)
        if record["status"] == "failed":
            raise DeploymentBlocked(
                f"The orchestrator run failed, so nothing was requested: "
                f"{record['error']['message']}", record["error"].get("hint", ""))
        if record["route"] != "deploy":
            check = {"check": "orchestrator routed to the Deployment Agent", "passed": False,
                     "detail": (f"The orchestrator sent this run to the '{record['route']}' "
                                f"agent instead: {record['route_reason']} A deployment only "
                                "starts when nothing more urgent is open.")}
            await self._db.run(lambda s: repository.deploy_audit(
                s, None, "warning", f"Deployment of {version} BLOCKED (asked by "
                                    f"{requested_by}): {check['detail']}", {"checks": [check]}))
            raise DeploymentBlocked(f"Deployment of {version} refused.", check["detail"],
                                    checks=[check])
        result = record["deployment"]
        if not result.get("accepted"):
            raise DeploymentBlocked(f"Deployment of {version} refused by the pre-checks.",
                                    "Each failed check below says what to fix.",
                                    checks=result.get("checks", []))
        return {"run_id": record["run_id"], "path": record["path"], **result}

    @staticmethod
    def _make_record(state: dict[str, Any], error: dict | None, seconds: float) -> dict[str, Any]:
        monitoring = state.get("monitoring") or {}
        return {
            "run_id": state["run_id"],
            "trigger": state["trigger"],
            "trigger_details": state.get("trigger_details"),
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
            "deployment": state.get("deployment"),
            "reporting": state.get("reporting"),
            # The shared state, as the dashboard shows it.
            "state": {
                "latest_metrics": monitoring.get("metrics"),
                "active_incidents": state.get("active_incidents", []),
                "predicted_incidents": state.get("predicted_incidents", []),
                "prediction": state.get("prediction"),
                "pending_actions": state.get("pending_actions", []),
                "remediation": state.get("remediation"),
            },
        }

    # -------------------------------------------------------------- scheduler

    def start(self, enabled: bool = True) -> None:
        """Start the background tasks (called when the API starts)."""
        self.scheduler_enabled = enabled
        if enabled and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="orchestrator-scheduler")
        # Always on: expiring proposals and recovering after a restart must
        # happen even when the automatic orchestrator runs are switched off.
        self.remediation.start()
        self.deployment.start()
        self.reporting.start()
        if self.retrain_enabled and self._retrain_task is None:
            self._retrain_task = asyncio.create_task(
                self._retrain_loop(), name="model-retrainer"
            )
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(
                self._cleanup_loop(), name="agent-message-cleanup")

    async def stop(self) -> None:
        await self.events.stop()
        for attribute in ("_task", "_retrain_task", "_cleanup_task"):
            task = getattr(self, attribute)
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                setattr(self, attribute, None)
        await self.remediation.stop()
        await self.deployment.stop()
        await self.reporting.stop()

    def _seconds_to_next_run(self, record: dict[str, Any] | None) -> float:
        """Usually the interval; sooner when this run opened something to act on."""
        saved = (record or {}).get("saved") or {}
        new = saved.get("incidents_opened", 0) + saved.get("predicted_opened", 0)
        if new and record["route"] == "remediate":
            return min(FOLLOW_UP_SECONDS, self.interval_seconds)
        return self.interval_seconds

    async def _loop(self) -> None:
        """The schedule. It never waits for, or depends on, event runs."""
        trigger = "schedule"
        while True:
            record = None
            try:
                record = await self.run_once(trigger)
                if record["status"] == "failed":
                    log.warning("Scheduled run failed: %s", record["error"]["message"])
            except RunInProgress:
                pass  # a manual or event run is going; skip this tick
            delay = self._seconds_to_next_run(record)
            # Phase 11: the quick re-run after a new problem is a "follow-up".
            trigger = "follow-up" if delay < self.interval_seconds else "schedule"
            await asyncio.sleep(delay)

    async def cleanup_messages(self) -> int:
        """Delete agent_messages rows older than the retention. Nothing else."""
        cutoff = _now() - timedelta(days=self.message_retention_days)
        return await self._db.run(lambda s: repository.delete_old_agent_messages(s, cutoff))

    async def _cleanup_loop(self) -> None:
        while True:
            try:
                deleted = await self.cleanup_messages()
                if deleted:
                    log.info("Deleted %d agent message(s) older than %d days", deleted,
                             self.message_retention_days)
            except DatabaseError as exc:
                log.warning("Skipping agent message cleanup: %s", exc.message)
            except Exception:
                log.exception("Agent message cleanup failed")
            await asyncio.sleep(MESSAGE_CLEANUP_SECONDS)

    async def _retrain_loop(self) -> None:
        """Retrain every few hours, and once shortly after startup.

        "Not enough data yet" is the normal answer on a fresh install, so it is
        logged calmly and tried again next time rather than treated as a fault.
        """
        await asyncio.sleep(FIRST_RETRAIN_DELAY_SECONDS)
        while True:
            try:
                result = await self.train("schedule")
                log.info(
                    "Retrained model %s on %d samples",
                    result["version"], result["training"]["samples_total"],
                )
            except trainer.NotEnoughData as exc:
                log.info("Skipping scheduled training: %s", exc.message)
            except DatabaseError as exc:
                log.warning("Skipping scheduled training: %s", exc.message)
            except TrainingInProgress:
                pass
            except Exception:
                log.exception("Scheduled training failed")
            await asyncio.sleep(max(1, self.retrain_interval_hours) * 3600)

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
                "retrain_enabled": self.retrain_enabled,
                "retrain_interval_hours": self.retrain_interval_hours,
                "training_in_progress": self._training_lock.locked(),
            },
            "events": self.events.status(self.events_enabled),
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
                      "predicted_incidents": d.get("predicted_incidents", []),
                      "prediction": d.get("prediction"),
                      "pending_actions": d.get("pending_actions", []),
                      "remediation": d.get("remediation")},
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

    # ------------------------------------------------------- model (Phase 3)

    def model_info(self) -> dict[str, Any]:
        """What GET /api/model/info returns, trained or not."""
        model = self._store.load()
        if model is None:
            return {
                "trained": False,
                "message": "No model has been trained yet.",
                "hint": (
                    "Press 'Retrain model', or wait for the automatic attempt. Training needs "
                    f"at least {self._min_training_minutes} minutes of stored metrics."
                ),
                "requirements": {
                    "minimum_minutes": self._min_training_minutes,
                    "minimum_rows": self._min_training_rows,
                },
                "model_path": str(self._store.path),
                "last_attempt": self._last_training,
            }
        return {
            **model.info(),
            "model_path": str(self._store.path),
            "last_attempt": self._last_training,
        }

    async def train(self, trigger: str = "manual") -> dict[str, Any]:
        """Train on everything stored, measure it, and save it.

        Raises NotEnoughData (with the real numbers) or DatabaseError. Those
        are reported to the user as they are, never swallowed.
        """
        if self._training_lock.locked():
            raise TrainingInProgress("A training run is already in progress.")
        async with self._training_lock:
            snapshots = await self._db.run(repository.all_snapshots)
            incidents = await self._db.run(repository.all_incidents_for_training)
            started = time.monotonic()
            try:
                # sklearn is CPU work: keep it off the event loop so the API
                # stays responsive while a model trains.
                model = await asyncio.to_thread(
                    trainer.train,
                    snapshots,
                    incidents,
                    self._store,
                    self.interval_seconds,
                    self._min_training_minutes,
                    self._min_training_rows,
                )
            except trainer.NotEnoughData as exc:
                self._last_training = {
                    "at": _now().isoformat(), "trigger": trigger, "status": "refused",
                    "reason": exc.message, "facts": exc.facts,
                }
                raise
            self._last_training = {
                "at": _now().isoformat(), "trigger": trigger, "status": "trained",
                "version": model.version,
                "duration_ms": round((time.monotonic() - started) * 1000),
            }
            return {**model.info(), "model_path": str(self._store.path)}

    async def current_predictions(self) -> dict[str, Any]:
        """The newest prediction: from the last run, or the database after a restart."""
        run = self._last_run
        if run and run["state"].get("prediction"):
            return {
                "source": "last_run",
                "run_id": run["run_id"],
                "created_at": run["finished_at"],
                "prediction": run["state"]["prediction"],
            }
        if run is not None:
            # A run HAS happened since the backend started, and it could not
            # score (e.g. Prometheus is down). Answering with the last STORED
            # score would show old data as current: the Predictive Agent itself
            # refuses to do that. (Found in Phase 7: with Prometheus stopped, the
            # dashboard kept showing "Risk right now 24/100".)
            why = ((run.get("monitoring_error") or {}).get("message")
                   or (run.get("error") or {}).get("message")
                   or "The Predictive Agent did not produce a score.")
            return {
                "source": None,
                "run_id": run["run_id"],
                "created_at": None,
                "prediction": None,
                "run_finished_at": run["finished_at"],
                "message": ("No current risk score: the last orchestrator run "
                            f"could not make one. {why} Older scores "
                            "are in the history; none is shown as current."),
            }
        rows = await self._db.run(repository.latest_predictions)
        if not rows:
            return {
                "source": None,
                "run_id": None,
                "created_at": None,
                "prediction": None,
                "message": (
                    "No prediction has been made yet. The predictive agent runs on every "
                    "orchestrator cycle; press 'Run orchestrator now' or wait for the next one."
                ),
            }
        return {
            "source": "database",
            "run_id": rows[0]["run_id"],
            "created_at": rows[0]["created_at"],
            # Only the saved columns survive a restart, so this is a smaller
            # object than a fresh prediction. The dashboard says which it has.
            "prediction": {
                "model_version": rows[0]["model_version"],
                "metrics": [
                    {"metric": r["metric"], "target": r["target"], "risk": r["risk"], "driver": r["driver"],
                     "reason": r["reason"],
                     "predicted_time_to_failure_seconds": r["predicted_time_to_failure"]}
                    for r in rows
                ],
                "overall": {
                    "risk": max((r["risk"] for r in rows), default=0.0),
                    "worst_metric": max(rows, key=lambda r: r["risk"])["metric"] if rows else None,
                    "reason": max(rows, key=lambda r: r["risk"])["reason"] if rows else "",
                },
            },
        }

    # ------------------------------------------------------------ persistence

    async def _load_open_incidents(self) -> list[dict]:
        return await self._db.run(repository.open_incidents)

    async def _load_open_predicted(self) -> list[dict]:
        return await self._db.run(repository.open_predicted_incidents)

    async def _load_recent_risks(self) -> dict[str, list[float]]:
        """The previous runs' risk per metric, for confirming a change."""
        return await self._db.run(
            lambda s: repository.recent_risks(s, risk.RUNS_TO_CONFIRM - 1)
        )

    async def _load_report_inbox(self) -> list[dict]:
        """Unanswered fix_finished / incident_resolved messages for the Reporting
        Agent, each with the incident's current status (Phase 11)."""
        def load(s):
            found = (repository.unanswered_messages(s, "reporting", "fix_finished")
                     + repository.unanswered_messages(s, "reporting", "incident_resolved"))
            found.sort(key=lambda m: (m["created_at"], m["id"]))
            for m in found:
                d = m["data"]
                m["incident_status"] = (repository.incident_status(
                    s, d.get("source", "incident"), d["incident_id"])
                    if d.get("incident_id") is not None else None)
            return found
        return await self._db.run(load)

    async def _load_history(self, minutes: int) -> list[dict]:
        return await self._db.run(
            lambda s: repository.list_snapshots_since_minutes(s, minutes)
        )

    async def _save_run(self, state: OrchestratorState) -> dict[str, int]:
        """The 'log' node's work: write everything from this run, in ONE transaction.

        Either all rows are saved or none are, so the tables never disagree.
        """
        return await self._db.run(lambda session: _write_run(session, state))


def rules_label(row: Incident) -> str:
    """'cpu', or 'container_cpu (synagents-demo-v1)'."""
    return f"{row.metric} ({row.target})" if row.target else row.metric


def _write_run(session: Session, state: OrchestratorState) -> dict[str, int]:
    now = _now()
    monitoring = state["monitoring"]
    plan = state.get("incident_plan") or {}
    predicted_plan = state.get("predicted_plan") or {}
    prediction = state.get("prediction")
    run_id = state["run_id"]
    saved = {"snapshots": 0, "incidents_opened": 0, "incidents_updated": 0,
             "incidents_resolved": 0, "predictions": 0, "predicted_opened": 0,
             "predicted_updated": 0, "predicted_resolved": 0,
             "agent_actions": 0, "events": 0}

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
    opened: list[Incident] = []
    for new in plan.get("open", []):
        row = Incident(severity=new["severity"], metric=new["metric"],
                       target=new.get("target"), value=new["value"],
                       threshold=new["threshold"], status="open", opened_at=now)
        session.add(row)
        opened.append(row)
        saved["incidents_opened"] += 1
    for change in plan.get("update", []):
        row = session.get(Incident, change["id"])
        if row is not None and row.status == "open":
            row.value, row.severity, row.threshold = (
                change["value"], change["severity"], change["threshold"])
            saved["incidents_updated"] += 1
    resolved: list[Incident] = []
    for change in plan.get("resolve", []):
        row = session.get(Incident, change["id"])
        if row is not None and row.status == "open":
            row.value, row.status, row.resolved_at = change["value"], "resolved", now
            resolved.append(row)
            saved["incidents_resolved"] += 1

    # 3. Every risk score from this run (Phase 3), one row per metric.
    if prediction is not None:
        for result in prediction["metrics"]:
            session.add(Prediction(
                created_at=now, run_id=run_id, metric=result["metric"],
                target=result["target"], risk=result["risk"],
                predicted_time_to_failure=result["predicted_time_to_failure_seconds"],
                model_version=prediction["model_version"], driver=result["driver"],
                reason=result["reason"],
            ))
            saved["predictions"] += 1

    # 4. Predicted incidents: forecasts, kept apart from real incidents.
    for new in predicted_plan.get("open", []):
        session.add(PredictedIncident(
            metric=new["metric"], target=new["target"], severity=new["severity"],
            risk=new["risk"],
            reason=new["reason"],
            predicted_time_to_failure=new["predicted_time_to_failure_seconds"],
            model_version=new["model_version"], status="open", opened_at=now,
        ))
        saved["predicted_opened"] += 1
    for change in predicted_plan.get("update", []):
        row = session.get(PredictedIncident, change["id"])
        if row is not None and row.status == "open":
            row.risk, row.severity, row.reason = (
                change["risk"], change["severity"], change["reason"])
            row.predicted_time_to_failure = change["predicted_time_to_failure_seconds"]
            row.model_version = change["model_version"]
            saved["predicted_updated"] += 1
    for change in predicted_plan.get("resolve", []):
        row = session.get(PredictedIncident, change["id"])
        if row is not None and row.status == "open":
            # Severity and reason are updated too, or a closed row would keep
            # the wording from when it was at its worst next to its new, low
            # risk - which reads as a contradiction.
            row.risk, row.severity, row.reason = (
                change["risk"], change["severity"], change["reason"])
            row.status, row.resolved_at = "resolved", now
            saved["predicted_resolved"] += 1

    # 5. Which agents were called.
    for call in state.get("agent_calls", []):
        session.add(AgentAction(created_at=now, **call))
        saved["agent_actions"] += 1

    # 6. The event log: one row per note, then one closing row for the run.
    for note in state.get("notes", []):
        session.add(Event(created_at=now, run_id=run_id, level=note["level"],
                          source=note["source"], message=note["message"],
                          details=note.get("details", {})))
        saved["events"] += 1
    # 7. Phase 11: the agents' messages (all of them, or a calm run's summary).
    session.flush()  # gives the new incidents their ids
    extra = [messages.make(
        "orchestrator", "remediation", "incident_opened",
        f"Incident #{row.id} opened: {rules_label(row)} at {row.value:.1f}% ({row.severity}).",
        run_id=run_id, conversation=f"incident:{row.id}",
        data={"incident_id": row.id, "metric": row.metric, "target": row.target,
              "severity": row.severity, "value": row.value, "threshold": row.threshold})
        for row in opened]
    extra += [messages.make(
        "orchestrator", "reporting", "incident_resolved",
        f"Incident #{row.id} resolved: {rules_label(row)} is back to {row.value:.1f}%.",
        run_id=run_id, conversation=f"incident:{row.id}",
        data={"source": "incident", "incident_id": row.id, "value": row.value})
        for row in resolved]
    rows = messages.to_save({**state, "messages": state.get("messages", []) + extra}, saved)
    saved["messages"] = repository.add_agent_messages(session, rows)

    session.add(Event(
        created_at=now, run_id=run_id, level="info", source="log", message=RUN_EVENT,
        details={
            "run_id": run_id, "trigger": state["trigger"],
            "trigger_details": state.get("trigger_details"), "intent": state.get("intent"),
            "started_at": state["started_at"], "path": state["path"],
            "route": state.get("route"), "route_reason": state.get("route_reason"),
            "monitoring_ok": monitoring["ok"], "monitoring_error": monitoring["error"],
            "latest_metrics": monitoring["metrics"],
            "active_incidents": state.get("active_incidents", []),
            "predicted_incidents": state.get("predicted_incidents", []),
            "prediction": prediction,
            "pending_actions": state.get("pending_actions", []),
            "remediation": state.get("remediation"),
            "deployment": state.get("deployment"),
            "reporting": state.get("reporting"),
        },
    ))
    saved["events"] += 1
    return saved
