"""RemediationService: runs the approval workflows and answers the API.

  approve() / reject()  a human's decision (compare-and-set, so it counts once)
  tick()                every few seconds: expire old proposals, carry on any
                        approved/running work (this is also the restart recovery)
  load/auto_approve/execute/verify
                        the work behind the workflow's nodes (workflow.py)

Golden rules, all enforced here:
  * nothing runs unless its database row says "approved" at that moment;
  * an action is never run twice: approved -> running is a compare-and-set;
  * success is never reported without re-reading the metric from Prometheus;
  * (Phase 13) just before a disruptive action runs, the metric is read again:
    if it is already below the action's recovery level, the action is NOT run
    and ends as "not_needed". If that reading fails, it runs as before;
  * in dry-run mode nothing is changed and the row ends as "dry_run".
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .. import messages
from ..agents.monitoring import PrometheusClient
from ..db import Database, DatabaseError, repository
from ..limits import CONTAINER_LIMITS, LIMITS
from .actions import ActionBlocked, ActionExecutor, spec_for
from .docker_client import DockerClient, DockerError
from .playbook import Playbook, PlaybookError, load_playbook
from .probes import MetricProbe
from .workflow import build_workflow

log = logging.getLogger(__name__)

ALL_LIMITS = {**LIMITS, **CONTAINER_LIMITS}
TICK_SECONDS = 10


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str | None) -> datetime | None:
    """ISO text from our database, or Docker's nanosecond time, as a datetime."""
    if not value or value.startswith("0001-"):
        return None
    value = value.replace("Z", "+00:00")
    if "." in value:  # Docker gives 9 decimals; Python reads at most 6
        head, rest = value.split(".", 1)
        digits = "".join(ch for ch in rest if ch.isdigit())
        zone = rest[len(digits):]
        value = f"{head}.{digits[:6]}{zone}"
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# --- errors the API turns into clear HTTP answers ----------------------------


class RemediationError(Exception):
    status = 400
    code = "remediation_error"

    def __init__(self, message: str, hint: str = "", action: dict | None = None):
        super().__init__(message)
        self.message, self.hint, self.action = message, hint, action

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message, "hint": self.hint}
        if self.action:
            out["action_status"] = self.action["status"]
        return out


class ActionNotFound(RemediationError):
    status, code = 404, "action_not_found"


class NotPending(RemediationError):
    status, code = 409, "not_pending"


class ApprovalExpired(RemediationError):
    status, code = 410, "approval_expired"


@dataclass
class Settings:
    dry_run: bool = False
    approval_minutes: int = 15
    verify_wait_seconds: float = 30
    action_timeout_seconds: float = 60
    cooldown_seconds: int = 120
    max_attempts: int = 2


class RemediationService:
    def __init__(
        self,
        db: Database,
        prometheus: PrometheusClient,
        docker: DockerClient,
        *,
        playbook_path: Path,
        temp_dir: Path,
        settings: Settings | None = None,
        checkpointer: BaseCheckpointSaver | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ):
        self.db = db
        self.settings = settings or Settings()
        self.executor = ActionExecutor(docker, temp_dir)
        self.probe = MetricProbe(prometheus)
        self.playbook_path = Path(playbook_path)
        self.checkpointer = checkpointer or InMemorySaver()
        self.graph = build_workflow(self, self.checkpointer)
        self.now: Callable[[], datetime] = utcnow  # replaced in tests to move time on
        self._sleep = sleep
        self._driving: set[int] = set()  # actions whose workflow is running in this process
        self._tasks: set[asyncio.Task] = set()
        self._loop_task: asyncio.Task | None = None
        self._playbook_cache: tuple[float, Playbook] | None = None

    # ------------------------------------------------------------ playbook

    def playbook(self) -> Playbook:
        """Re-read playbooks.yml when it changes. Raises PlaybookError if it is broken."""
        try:
            mtime = self.playbook_path.stat().st_mtime
        except FileNotFoundError as exc:
            raise PlaybookError(f"The playbook file {self.playbook_path} does not exist.") from exc
        if self._playbook_cache is None or self._playbook_cache[0] != mtime:
            self._playbook_cache = (mtime, load_playbook(self.playbook_path))
        return self._playbook_cache[1]

    # ---------------------------------------------------- driving workflows

    @staticmethod
    def thread(action_id: int) -> dict:
        return {"configurable": {"thread_id": f"remediation-{action_id}"}}

    def launch(self, action_id: int) -> asyncio.Task:
        """Drive the workflow in the background, so the caller never waits for it."""
        task = asyncio.create_task(self.drive(action_id), name=f"remediation-{action_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def drive(self, action_id: int) -> None:
        """Start, resume or continue this action's workflow until it pauses or ends."""
        if action_id in self._driving:
            return  # already being driven in this process
        self._driving.add(action_id)
        try:
            config = self.thread(action_id)
            snapshot = await self.graph.aget_state(config)
            if not snapshot.values:
                await self.graph.ainvoke({"action_id": action_id}, config)  # first start
            elif snapshot.interrupts:
                # Paused for approval. The value is only informative: the node
                # re-reads the row and acts on the status stored there.
                action = await self.load(action_id)
                await self.graph.ainvoke(Command(resume=action and action["status"]), config)
            elif snapshot.next:
                await self.graph.ainvoke(None, config)  # stopped half-way (restart)
        except Exception:
            # E.g. PostgreSQL down. The row is unchanged, so tick() tries again.
            log.exception("Remediation workflow %s could not continue", action_id)
        finally:
            self._driving.discard(action_id)

    async def wait_idle(self) -> None:
        """Wait for every background workflow started here (used by the tests)."""
        # Check done() rather than the set itself: a finished task is removed
        # by a callback that only runs once the event loop gets a turn.
        while pending := [t for t in self._tasks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    # ---------------------------------------------------- human decisions

    async def approve(self, action_id: int, approver: str, note: str | None) -> dict:
        now = self.now()
        row = await self.db.run(lambda s: repository.transition(
            s, action_id, ("proposed",), "approved", not_expired_at=now,
            approver=approver, decision_note=note, decided_at=now,
            audit_message=f"Approved by {approver}: #{action_id}."
                          + (f" Note: {note}" if note else ""),
        ))
        if row is None:
            await self._explain_refusal(action_id, "approve")
        return row

    async def reject(self, action_id: int, approver: str, note: str | None) -> dict:
        now = self.now()
        row = await self.db.run(lambda s: repository.transition(
            s, action_id, ("proposed",), "rejected", not_expired_at=now,
            approver=approver, decision_note=note, decided_at=now, finished_at=now,
            audit_message=f"Rejected by {approver}: #{action_id}. It will not run."
                          + (f" Note: {note}" if note else ""),
        ))
        if row is None:
            await self._explain_refusal(action_id, "reject")
        return row

    async def _explain_refusal(self, action_id: int, verb: str) -> None:
        """The compare-and-set did not match. Find out why and raise a clear error."""
        action = await self.load(action_id)
        if action is None:
            raise ActionNotFound(f"There is no remediation action #{action_id}.",
                                 "See GET /api/remediation/actions for the list.")
        if action["status"] == "proposed":  # still proposed, so it failed the expiry test
            await self._expire(action_id)
            raise ApprovalExpired(
                f"Action #{action_id} expired at {action['expires_at']} and can no longer "
                f"be {verb}d. It did not run.",
                "The agent proposes it again on a later run if the problem is still there.",
                await self.load(action_id),
            )
        who = f" by {action['approver']}" if action["approver"] else ""
        raise NotPending(
            f"Action #{action_id} is already {action['status']}{who}, so it cannot be {verb}d.",
            "Nothing was changed. (A second click on Approve is ignored on purpose.)",
            action,
        )

    async def _expire(self, action_id: int) -> bool:
        now = self.now()
        row = await self.db.run(lambda s: repository.transition(
            s, action_id, ("proposed",), "expired", decided_at=now, finished_at=now,
            decision_note=f"No decision within {self.settings.approval_minutes} minutes.",
            audit_level="warning",
            audit_message=f"Expired: #{action_id} got no decision in time. It will not run.",
        ))
        if row:
            await self.drive(action_id)  # let the paused workflow see it and end
        return row is not None

    async def expire_overdue(self) -> list[int]:
        now = self.now()
        ids = await self.db.run(lambda s: repository.overdue_proposals(s, now))
        return [i for i in ids if await self._expire(i)]

    async def pending(self) -> list[dict]:
        """Proposals waiting for a human, with the seconds left to decide."""
        await self.expire_overdue()
        now = self.now()
        rows = await self.db.run(repository.pending_remediation_actions)
        for row in rows:
            row["seconds_left"] = max(0, round((parse_time(row["expires_at"]) - now).total_seconds()))
        return rows

    # ------------------------------------------------- background + restart

    async def tick(self) -> None:
        """Expire old proposals, then carry on any approved or running work.

        Right after a restart this is the recovery: an action approved just
        before the backend stopped is resumed from its PostgreSQL checkpoint.
        """
        await self.expire_overdue()
        for action_id in await self.db.run(repository.unfinished_actions):
            if action_id not in self._driving:
                await self.drive(action_id)

    def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._loop(), name="remediation-ticker")

    async def stop(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
            await asyncio.gather(self._loop_task, return_exceptions=True)
            self._loop_task = None
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        close = getattr(self.checkpointer, "close", None)
        if close:
            close()

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except DatabaseError as exc:
                log.warning("Remediation tick skipped: %s", exc.message)
            except Exception:
                log.exception("Remediation tick failed")
            await asyncio.sleep(TICK_SECONDS)

    # ------------------------------------------ the workflow nodes' work

    async def load(self, action_id: int) -> dict | None:
        return await self.db.run(lambda s: repository.get_remediation_action(s, action_id))

    async def auto_approve(self, action_id: int) -> str:
        now = self.now()
        row = await self.db.run(lambda s: repository.transition(
            s, action_id, ("proposed",), "approved", approver="auto (read-only)",
            decided_at=now, decision_note="Read-only action: runs without approval.",
            audit_message=f"Auto-approved #{action_id}: read-only, changes nothing.",
        ))
        if row:
            return "approved"
        action = await self.load(action_id)
        return action["status"] if action else "missing"

    async def execute(self, action_id: int) -> str:
        """Run the action once. Returns executed | dry_run | failed | skipped | not_needed."""
        action = await self.load(action_id)
        if action is None:
            return "skipped"

        if action["status"] == "running":
            # We only get here after a restart, part-way through.
            if action["executed_at"]:
                return "executed"  # the action finished before the restart: verify it
            await self._finish(action, "failed", error=(
                "The backend stopped while this action was running, so it is not known "
                "whether it happened. It will NOT be run again automatically: check "
                f"{action['target']} by hand."))
            return "failed"
        if action["status"] != "approved":
            return "skipped"  # rejected, expired, or already finished: never run

        before = await self._read_metric(action)
        if self._already_recovered(action, before):
            return await self._not_needed(action, before)
        now = self.now()
        running = await self.db.run(lambda s: repository.transition(
            s, action_id, ("approved",), "running", started_at=now, metrics_before=before,
            audit_message=(f"Running #{action_id}: {action['action']} on {action['target']}"
                           + (" (DRY RUN)." if action["dry_run"] else ".")),
        ))
        if running is None:
            return "skipped"  # someone else started it first: do not run it twice

        try:
            result = await asyncio.wait_for(
                self.executor.run(action["action"], action["target"], dry_run=action["dry_run"]),
                timeout=self.settings.action_timeout_seconds,
            )
        except asyncio.TimeoutError:
            await self._finish(running, "failed", error=(
                f"Timed out after {self.settings.action_timeout_seconds:.0f} seconds. "
                f"The outcome is unknown: check {action['target']} by hand."))
            return "failed"
        except (ActionBlocked, DockerError) as exc:
            await self._finish(running, "failed", error=f"{exc.message} {exc.hint}".strip())
            return "failed"
        except Exception as exc:  # a bug: record it, do not hide it
            log.exception("Remediation action %s crashed", action_id)
            await self._finish(running, "failed", error=f"{type(exc).__name__}: {exc}")
            return "failed"

        if result.get("dry_run"):
            await self._finish(running, "dry_run", result=result,
                               verification={"passed": None, "summary": (
                                   "DRY RUN: nothing was changed, so there is nothing to "
                                   "verify. This is NOT a success.")})
            return "dry_run"

        executed = self.now()
        await self.db.run(lambda s: repository.update_remediation_fields(
            s, action_id, executed_at=executed, result=result))
        return "executed"

    @staticmethod
    def _already_recovered(action: dict, before: dict) -> bool:
        """Phase 13: is a disruptive action no longer needed? Only with a real
        reading below the recovery level; no reading means "run it as before"."""
        value = before.get("value")
        return (not action["read_only"] and not action["dry_run"]
                and action["recover_below"] is not None
                and value is not None and value < action["recover_below"])

    async def _not_needed(self, action: dict, before: dict) -> str:
        """Record that an approved action was not run, because the problem had
        already gone. approved -> not_needed is a compare-and-set, like running."""
        action_id, now = action["id"], self.now()
        summary = (f"Not needed: {action['metric']} on {action['target']} was "
                   f"{before['value']:.1f}, already below {action['recover_below']:g}, "
                   "just before the action. Nothing was run.")
        row = await self.db.run(lambda s: repository.transition(
            s, action_id, ("approved",), "not_needed", finished_at=now, metrics_before=before,
            verification={"passed": None, "not_needed": True, "checks": [], "summary": summary},
            audit_message=f"#{action_id} {action['action']} on {action['target']}: {summary}"))
        if row is None:
            return "skipped"  # someone else moved it on first
        await self._tell_reporting(row, "not_needed", before)
        return "not_needed"

    async def verify(self, action_id: int) -> None:
        """Decide succeeded / failed from fresh readings, never from Docker's 'OK' alone."""
        action = await self.load(action_id)
        if action is None or action["status"] != "running":
            return
        if action["read_only"]:
            await self._finish(action, "succeeded", metrics_after=await self._read_metric(action),
                               verification={"passed": True, "checks": [], "summary": (
                                   "Read-only: the information was collected. Nothing was "
                                   "changed, so no incident is resolved by this.")})
            return

        # Give the fix time to show in the metric (and the 15s rate() window
        # time to contain only readings from after the action).
        await self._sleep(self.settings.verify_wait_seconds)
        after = await self._read_metric(action)
        checks = await self._effect_checks(action)
        if action["recover_below"] is not None:
            value = after.get("value")
            checks.append({
                "check": f"{action['metric']} below {action['recover_below']:g}",
                "passed": value is not None and value < action["recover_below"],
                "detail": (f"Now {value:.1f}." if value is not None
                           else f"No reading: {after.get('error')}"),
            })
        passed = all(c["passed"] for c in checks) and bool(checks)
        summary = "; ".join(f"{'PASS' if c['passed'] else 'FAIL'} {c['check']} ({c['detail']})"
                            for c in checks)
        status = "succeeded" if passed else "failed"
        await self._finish(action, status, tell=False,
                           metrics_after=after,
                           verification={"passed": passed, "checks": checks, "summary": summary},
                           error=None if passed else f"Verification failed: {summary}")
        if passed:
            await self._maybe_resolve(action, after)
        # Told AFTER the incident may have been resolved, so the Reporting Agent
        # sees the incident's real status when it reads the message.
        await self._tell_reporting(action, status, after)

    async def _effect_checks(self, action: dict) -> list[dict]:
        """Did the action itself take effect? Asked of Docker or the folder, again."""
        name, target = action["action"], action["target"]
        if name == "clean_temp_files":
            left = (action.get("result") or {}).get("old_files_remaining")
            return [{"check": "old files gone from the demo temp folder",
                     "passed": left == 0, "detail": f"{left} left."}]
        try:
            info = await self.executor.docker.inspect(target)
        except DockerError as exc:
            return [{"check": f"{target} state readable", "passed": False, "detail": exc.message}]
        state = info.get("State") or {}
        if name == "restart_container":
            started = parse_time(state.get("StartedAt"))
            began = parse_time(action["started_at"])
            restarted = bool(started and began and started >= began - timedelta(seconds=2))
            return [{"check": f"{target} is running", "passed": bool(state.get("Running")),
                     "detail": f"Docker status: {state.get('Status')}."},
                    {"check": f"{target} started again after the action", "passed": restarted,
                     "detail": f"StartedAt {state.get('StartedAt')}."}]
        if name == "stop_container":
            return [{"check": f"{target} is stopped", "passed": not state.get("Running"),
                     "detail": f"Docker status: {state.get('Status')}."}]
        return []

    async def _maybe_resolve(self, action: dict, after: dict) -> None:
        """Close the incident only if the metric is really back under its warning limit."""
        if action["source"] != "incident" or after.get("value") is None:
            return
        warning = ALL_LIMITS.get(action["metric"], (None,))[0]
        if warning is None or after["value"] >= warning:
            return
        await self.db.run(lambda s: repository.resolve_incident(
            s, action["incident_id"], after["value"],
            f"Incident #{action['incident_id']} resolved by remediation #{action['id']}: "
            f"{action['metric']} is back to {after['value']:.1f} (verified in Prometheus)."))

    async def _read_metric(self, action: dict) -> dict:
        target = action["target"] if action["metric"] == "container_cpu" else None
        return await self.probe.read(action["metric"], target)

    async def _tell_reporting(self, action: dict, status: str, after: dict | None) -> None:
        """Phase 11: the "fix finished" message to the Reporting Agent.

        Information only: it can never change the action, which is already
        finished. A failure to write it is logged and does not touch the action.
        """
        value = (after or {}).get("value")
        text = (f"Fix finished: #{action['id']} {action['action']} on {action['target']} "
                f"{status}" + (f"; {action['metric']} now {value:.1f}." if value is not None
                               else "."))
        msg = messages.make(
            "remediation", "reporting", "fix_finished", text, run_id=None,
            conversation=messages.conversation_for(action["source"], action["incident_id"], ""),
            reply_to=messages.decision_id(action["id"]),
            data={"action_id": action["id"], "status": status, "source": action["source"],
                  "incident_id": action["incident_id"], "metric": action["metric"],
                  "target": action["target"], "value_after": value})
        msg.pop("important")
        try:
            await self.db.run(lambda s: repository.add_agent_messages(s, [msg]))
        except Exception:
            log.exception("Could not save the fix_finished message for #%s", action["id"])

    async def _finish(self, action: dict, status: str, tell: bool = True, **fields) -> None:
        now = self.now()
        action_id = action["id"]
        message = {
            "succeeded": f"Succeeded (verified): #{action_id} {action['action']} on {action['target']}.",
            "failed": f"FAILED: #{action_id} {action['action']} on {action['target']}. "
                      f"{fields.get('error') or ''}",
            "dry_run": f"DRY RUN finished: #{action_id} {action['action']} on "
                       f"{action['target']}. Nothing was changed.",
        }[status]
        await self.db.run(lambda s: repository.transition(
            s, action_id, ("running",), status, finished_at=now,
            audit_level="error" if status == "failed" else "info",
            audit_message=message.strip(), **fields))
        if status == "failed" and not action["read_only"] \
                and action["attempt"] >= self.settings.max_attempts:
            await self.db.run(lambda s: repository.audit(
                s, action_id, "error",
                f"ESCALATED to a human: {action['attempt']} attempt(s) did not fix "
                f"{action['source']} #{action['incident_id']} ({action['metric']}). "
                "The agent will not try again.",
                {"incident_id": action["incident_id"], "source": action["source"]}))
        if tell:
            await self._tell_reporting(action, status, fields.get("metrics_after"))

    # ------------------------------------------------- used by the agent

    async def check_target(self, action: str, target: str) -> dict:
        return await self.executor.check_target(action, target)

    @staticmethod
    def is_read_only(action: str) -> bool:
        return spec_for(action).read_only


def build_from_config(db: Database, prometheus: PrometheusClient,
                      checkpointer: BaseCheckpointSaver | None = None) -> RemediationService:
    """The service with the settings from .env (see config.py)."""
    import httpx

    from .. import config

    docker_http = httpx.AsyncClient(
        base_url=config.DOCKER_PROXY_URL,
        # A restart waits up to 10s for the app to stop, then starts it again.
        timeout=httpx.Timeout(5, read=30),
        trust_env=False,  # the proxy is local: ignore any HTTP proxy settings
    )
    return RemediationService(
        db, prometheus, DockerClient(docker_http),
        playbook_path=config.PLAYBOOK_PATH,
        temp_dir=config.DEMO_TEMP_DIR,
        checkpointer=checkpointer,
        settings=Settings(
            dry_run=config.REMEDIATION_DRY_RUN,
            approval_minutes=config.APPROVAL_TIMEOUT_MINUTES,
            verify_wait_seconds=config.VERIFY_WAIT_SECONDS,
            action_timeout_seconds=config.ACTION_TIMEOUT_SECONDS,
            cooldown_seconds=config.REMEDIATION_COOLDOWN_SECONDS,
            max_attempts=config.REMEDIATION_MAX_ATTEMPTS,
        ),
    )
