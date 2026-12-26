"""DeploymentService: runs the deployment workflows and answers the API.

  request() / request_rollback()   pre-checks, then save a request and start
                                   its approval workflow (paused at interrupt)
  approve() / reject()             a human's decision (compare-and-set: counts once)
  tick()                           every few seconds: expire old requests and
                                   carry on unfinished work (restart recovery)
  deploy / verify / rollback       the work behind the workflow's nodes

Golden rules, all enforced here:
  * nothing is deployed unless its row says "approved" at that moment;
  * the previous version keeps running until the new one has PASSED;
  * "succeeded" is only written after repeated /health checks, the Docker
    state AND Prometheus all agree - never because Docker said "started";
  * any failed check, a timeout, or a restart part-way through = roll back;
  * a rollback is verified too, and if it fails a critical incident is opened.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .. import environments
from ..agents.monitoring import MonitoringError, PrometheusClient, queries
from ..db import Database, DatabaseError, repository
from ..limits import CONTAINER_LIMITS
from ..remediation.docker_client import DockerClient, DockerError, TargetNotFound
from ..remediation.service import parse_time
from . import versions
from .checks import Facts, live_version, run_prechecks, running_versions
from .health import HealthProbe
from .versions import APP, DEPLOYABLE_LABEL, VERSION_LABEL, VERSIONS, Version
from .workflow import IN_FLIGHT, build_workflow

log = logging.getLogger(__name__)

TICK_SECONDS = 10
RESTART_REASON = ("The backend stopped while this deployment was in progress, so the new "
                  "version was never fully verified. Rolling back to be safe.")
# The new version must use less than this share of its CPU limit (the
# container_cpu WARNING limit), as measured by Prometheus.
CPU_LIMIT = CONTAINER_LIMITS["container_cpu"][0]
# The version that counts as live when no deployment has ever been recorded
# (a fresh install). See reconcile().
BASELINE_VERSION = "v1"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def image_content(image: dict) -> tuple:
    """What an image really contains, from Docker's GET /images/{name}/json.

    Two builds of the same code give the same layers and settings, even when
    their ids differ. A code change gives different layers, and v1 / v2 /
    v3-broken differ in their environment (APP_VERSION) and labels.
    """
    config = image.get("Config") or {}
    return (tuple((image.get("RootFS") or {}).get("Layers") or []),
            tuple(config.get("Env") or []), tuple(config.get("Cmd") or []),
            tuple(config.get("Entrypoint") or []),
            tuple(sorted((config.get("Labels") or {}).items())))


# --- errors the API turns into clear HTTP answers ----------------------------


class DeploymentError(Exception):
    status = 400
    code = "deployment_error"

    def __init__(self, message: str, hint: str = "", deployment: dict | None = None,
                 checks: list[dict] | None = None):
        super().__init__(message)
        self.message, self.hint, self.deployment, self.checks = message, hint, deployment, checks

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message, "hint": self.hint}
        if self.deployment:
            out["deployment_status"] = self.deployment["status"]
        if self.checks is not None:
            out["checks"] = self.checks
            out["reasons"] = [c["detail"] for c in self.checks if not c["passed"]]
        return out


class DeploymentNotFound(DeploymentError):
    status, code = 404, "deployment_not_found"


class NotPending(DeploymentError):
    status, code = 409, "not_pending"


class ApprovalExpired(DeploymentError):
    status, code = 410, "approval_expired"


class DeploymentBlocked(DeploymentError):
    """A pre-check failed. Nothing was saved as a request and nothing ran."""

    status, code = 409, "deployment_blocked"


class CheckFailed(Exception):
    """One verification step failed. Internal: it always leads to a rollback."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass
class DeploySettings:
    approval_minutes: int = 15
    max_risk: float = 60
    health_checks: int = 5  # in a row, all must pass
    health_interval_seconds: float = 3
    startup_attempts: int = 10  # tries for the app to answer at all after it starts
    metrics_attempts: int = 15  # tries for Prometheus to scrape it (scrapes every 5 s)
    verify_timeout_seconds: float = 120  # the whole verification, and the whole rollback


class NotDeployable(DockerError):
    """Phase 13: a start/stop/restart the Deployment Agent may never make."""

    code = "not_deployable"


class DeployOnlyDocker:
    """The Docker client as the Deployment Agent sees it (Phase 13).

    It may start, stop or restart ONLY a container of an allowlisted version
    (versions.py), and never one of a SIMULATED cloud (environments.yml). The
    check is made here, in one place, before any call reaches Docker; reading
    (inspect, image) is passed through unchanged.
    """

    def __init__(self, docker: DockerClient):
        self._docker = docker

    def __getattr__(self, name):  # inspect, image, list_project ...: read-only
        return getattr(self._docker, name)

    @staticmethod
    def check(container: str) -> None:
        if container in environments.simulated_containers():
            raise NotDeployable(
                f"{container} belongs to a SIMULATED cloud environment. The Deployment "
                "Agent never starts, stops or replaces it.",
                "Only the Remediation Agent may restart it, after a person approves.")
        if container not in {v.container for v in VERSIONS.values()}:
            raise NotDeployable(f"{container} is not a deployable version container.",
                                "See app/deployment/versions.py.")

    async def start(self, name: str, *args, **kwargs):
        self.check(name)
        return await self._docker.start(name, *args, **kwargs)

    async def stop(self, name: str, *args, **kwargs):
        self.check(name)
        return await self._docker.stop(name, *args, **kwargs)

    async def restart(self, name: str, *args, **kwargs):
        self.check(name)
        return await self._docker.restart(name, *args, **kwargs)


class DeploymentService:
    def __init__(
        self,
        db: Database,
        prometheus: PrometheusClient,
        docker: DockerClient,
        health: HealthProbe,
        *,
        settings: DeploySettings | None = None,
        checkpointer: BaseCheckpointSaver | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ):
        self.db = db
        self.prometheus = prometheus
        self.docker = DeployOnlyDocker(docker)  # Phase 13: guarded start/stop/restart
        self.health = health
        self.settings = settings or DeploySettings()
        self.checkpointer = checkpointer or InMemorySaver()
        self.graph = build_workflow(self, self.checkpointer)
        self.now: Callable[[], datetime] = utcnow  # replaced in tests to move time on
        self._sleep = sleep
        self._driving: set[int] = set()  # deployments whose workflow runs in this process
        self._tasks: set[asyncio.Task] = set()
        self._loop_task: asyncio.Task | None = None

    # ------------------------------------------------------------ the facts

    async def containers(self) -> dict[str, dict]:
        """What Docker says about every version container. Raises DockerError."""
        out = {}
        for version in VERSIONS.values():
            try:
                info = await self.docker.inspect(version.container)
            except TargetNotFound:
                out[version.container] = {"exists": False, "running": False}
                continue
            state = info.get("State") or {}
            out[version.container] = {
                "exists": True, "running": bool(state.get("Running")),
                "status": state.get("Status"), "image_id": info.get("Image"),
                "labels": (info.get("Config") or {}).get("Labels") or {},
                "health": (state.get("Health") or {}).get("Status"),
            }
        return out

    async def _legacy_running(self) -> bool:
        try:
            info = await self.docker.inspect(versions.LEGACY_CONTAINER)
        except TargetNotFound:
            return False
        return bool((info.get("State") or {}).get("Running"))

    async def _same_content(self, old_image_id: str, current: dict) -> bool:
        """Was the container made from the same CONTENT as the image the tag has now?

        Comparing image ids is not enough (found in Phase 7): with Docker
        Desktop's containerd image store, every build adds a provenance record
        with a time stamp, so `docker compose up -d --build` gives the tag a new
        id even when nothing changed. Compose rightly keeps the container (its
        content is the same), and the id check then called every version "an
        OLDER build" and blocked every deployment. What matters is what the
        container runs: its layers, environment, command and labels.
        """
        try:
            old = await self.docker.image(old_image_id)
        except TargetNotFound:
            return False  # the old image is gone, so it cannot be compared: rebuild
        return image_content(old) == image_content(current)

    async def gather(self, kind: str, target: Version | None, *, no_target_reason: str = "",
                     risk: float | None = None, risk_reason: str = "") -> Facts:
        """Everything the pre-checks judge, read fresh from Docker and the database."""
        facts = Facts(kind=kind, target=target, no_target_reason=no_target_reason,
                      risk=risk, risk_reason=risk_reason)
        try:
            facts.containers = await self.containers()
            facts.legacy_running = await self._legacy_running()
            if target is not None:
                try:
                    image = await self.docker.image(target.image)
                    facts.image_id = image.get("Id")
                    made_from = (facts.containers.get(target.container) or {}).get("image_id")
                    if made_from and made_from != facts.image_id:
                        facts.image_stale = not await self._same_content(made_from, image)
                except TargetNotFound as exc:
                    facts.image_error = f"{exc.message} {exc.hint}".strip()
        except DockerError as exc:
            facts.docker_error = {"message": exc.message, "hint": exc.hint}
        facts.open_incidents, facts.active_deployment, facts.remediation = await self.db.run(
            lambda s: (repository.open_incidents(s), repository.active_deployment(s, APP),
                       repository.active_remediation_on(s, versions.DEMO_CONTAINERS)))
        return facts

    # ------------------------------------------------------------ requests

    async def request(self, kind: str, version_name: str | None, requested_by: str,
                      reason: str, *, risk: float | None = None, risk_reason: str = "",
                      no_target_reason: str = "") -> dict:
        """Pre-check, then save a request and start its approval workflow.

        Returns {"accepted": True, "deployment", "checks"} or
                {"accepted": False, "checks", "reasons"}. Never raises for a
        failed check: a refusal is a normal, explained answer.
        """
        target = versions.get(version_name) if version_name else None
        facts = await self.gather(kind, target, no_target_reason=no_target_reason,
                                  risk=risk, risk_reason=risk_reason)
        checks = run_prechecks(facts, self.settings.max_risk)
        what = "Rollback" if kind == "rollback" else "Deployment"
        if not all(c["passed"] for c in checks):
            return await self._blocked(what, version_name, requested_by, checks)

        now = self.now()
        fields = {
            "app": APP, "kind": kind, "from_version": live_version(facts.containers),
            "to_version": target.version, "requested_by": requested_by, "reason": reason,
            "prechecks": checks, "health_results": [], "requested_at": now,
            "expires_at": now + timedelta(minutes=self.settings.approval_minutes),
        }
        try:
            row = await self.db.run(lambda s: repository.create_deployment(s, fields))
        except DatabaseError as exc:
            if exc.code != "conflict":
                raise
            # Two requests passed the checks at the same moment; the database's
            # unique index let exactly one of them in.
            checks.append({"check": "no other deployment in progress", "passed": False,
                           "detail": "Another deployment was requested at the same moment, "
                                     "and was saved first."})
            return await self._blocked(what, version_name, requested_by, checks)
        self.launch(row["id"])  # in the background: pauses at interrupt() for approval
        return {"accepted": True, "deployment": row, "checks": checks}

    async def _blocked(self, what: str, version_name: str | None, requested_by: str,
                       checks: list[dict]) -> dict:
        reasons = [c["detail"] for c in checks if not c["passed"]]
        await self.db.run(lambda s: repository.deploy_audit(
            s, None, "warning",
            f"{what} of {version_name or '?'} BLOCKED (asked by {requested_by}): "
            + " ".join(reasons), {"checks": checks}))
        return {"accepted": False, "checks": checks, "reasons": reasons}

    async def request_rollback(self, requested_by: str, reason: str) -> dict:
        """The manual Rollback button: deploy the version that was live before this one."""
        try:
            live = live_version(await self.containers())
        except DockerError as exc:
            live, docker_problem = None, f"{exc.message} {exc.hint}".strip()
        else:
            docker_problem = ""
        previous, why_not = None, docker_problem
        if live is None and not why_not:
            why_not = ("Exactly one version must be running to roll back from it, and "
                       "none (or more than one) is.")
        elif live is not None:
            made_live = await self.db.run(lambda s: repository.last_success_to(s, APP, live))
            previous = made_live and made_live["from_version"]
            if not previous:
                why_not = (f"{live} is live, but no successful deployment records what was "
                           "live before it, so there is nothing to roll back to.")
        return await self.request("rollback", previous, requested_by, reason,
                                  no_target_reason=why_not)

    # ---------------------------------------------------- human decisions

    async def approve(self, deployment_id: int, approver: str, note: str | None) -> dict:
        now = self.now()
        row = await self.db.run(lambda s: repository.deployment_transition(
            s, deployment_id, ("requested",), "approved", not_expired_at=now,
            approver=approver, decision_note=note, decided_at=now,
            audit_message=f"Approved by {approver}: deployment #{deployment_id}."
                          + (f" Note: {note}" if note else ""),
        ))
        if row is None:
            await self._explain_refusal(deployment_id, "approve")
        return row

    async def reject(self, deployment_id: int, approver: str, note: str | None) -> dict:
        now = self.now()
        row = await self.db.run(lambda s: repository.deployment_transition(
            s, deployment_id, ("requested",), "rejected", not_expired_at=now,
            approver=approver, decision_note=note, decided_at=now, finished_at=now,
            audit_message=f"Rejected by {approver}: deployment #{deployment_id}. Nothing was "
                          "deployed." + (f" Note: {note}" if note else ""),
        ))
        if row is None:
            await self._explain_refusal(deployment_id, "reject")
        return row

    async def _explain_refusal(self, deployment_id: int, verb: str) -> None:
        """The compare-and-set did not match. Find out why and raise a clear error."""
        row = await self.load(deployment_id)
        if row is None:
            raise DeploymentNotFound(f"There is no deployment #{deployment_id}.",
                                     "See GET /api/deployments for the list.")
        if row["status"] == "requested":  # still requested, so it failed the expiry test
            await self._expire(deployment_id)
            raise ApprovalExpired(
                f"Deployment #{deployment_id} expired at {row['expires_at']} and can no longer "
                f"be {verb}d. Nothing was deployed.",
                "Request it again if it is still wanted.", await self.load(deployment_id))
        who = f" by {row['approver']}" if row["approver"] else ""
        raise NotPending(
            f"Deployment #{deployment_id} is already {row['status']}{who}, so it cannot be "
            f"{verb}d.", "Nothing was changed. (A second click is ignored on purpose.)", row)

    async def _expire(self, deployment_id: int) -> bool:
        now = self.now()
        row = await self.db.run(lambda s: repository.deployment_transition(
            s, deployment_id, ("requested",), "expired", decided_at=now, finished_at=now,
            decision_note=f"No decision within {self.settings.approval_minutes} minutes.",
            audit_level="warning",
            audit_message=f"Expired: deployment #{deployment_id} got no decision in time. "
                          "Nothing was deployed.",
        ))
        if row:
            await self.drive(deployment_id)  # let the paused workflow see it and end
        return row is not None

    async def expire_overdue(self) -> list[int]:
        now = self.now()
        ids = await self.db.run(lambda s: repository.overdue_deployments(s, now))
        return [i for i in ids if await self._expire(i)]

    # ---------------------------------------------------- driving workflows

    @staticmethod
    def thread(deployment_id: int) -> dict:
        return {"configurable": {"thread_id": f"deployment-{deployment_id}"}}

    def launch(self, deployment_id: int) -> asyncio.Task:
        """Drive the workflow in the background, so the caller never waits for it."""
        task = asyncio.create_task(self.drive(deployment_id), name=f"deployment-{deployment_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def drive(self, deployment_id: int) -> None:
        """Start, resume or continue this deployment's workflow until it pauses or ends."""
        if deployment_id in self._driving:
            return  # already being driven in this process
        self._driving.add(deployment_id)
        try:
            config = self.thread(deployment_id)
            snapshot = await self.graph.aget_state(config)
            if not snapshot.values:
                await self.graph.ainvoke({"deployment_id": deployment_id}, config)  # first start
            elif snapshot.interrupts:
                # Paused for approval. The value is only informative: the node
                # re-reads the row and acts on the status stored there.
                row = await self.load(deployment_id)
                await self.graph.ainvoke(Command(resume=row and row["status"]), config)
            elif snapshot.next:
                await self.graph.ainvoke(None, config)  # stopped half-way (a restart)
        except Exception:
            # E.g. PostgreSQL down. The row is unchanged, so tick() tries again.
            log.exception("Deployment workflow %s could not continue", deployment_id)
        finally:
            self._driving.discard(deployment_id)

    async def wait_idle(self) -> None:
        """Wait for every background workflow started here (used by the tests)."""
        while pending := [t for t in self._tasks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    async def tick(self) -> None:
        """Expire old requests, then carry on any approved or half-done deployment.

        Right after a restart this IS the recovery: see workflow.py for how a
        half-done deployment is detected and rolled back.
        """
        await self.expire_overdue()
        for deployment_id in await self.db.run(repository.unfinished_deployments):
            if deployment_id not in self._driving:
                await self.drive(deployment_id)
        await self.reconcile()

    async def reconcile(self) -> list[str]:
        """Stop demo versions that Docker Compose started but no deployment made live.

        `docker compose up -d` starts EVERY demo container it has created, so
        right after it v1, v2 and v3-broken all run, and nothing is clearly
        live. This puts back the state the deployment history records:
          * the last finished deployment SUCCEEDED -> its new version is live;
          * it was ROLLED BACK                     -> its old version is live;
          * nothing was ever deployed              -> the baseline, v1, is live.
        Every other running version is stopped (never deleted). It changes
        nothing while a deployment is in progress (two versions run then, on
        purpose), after a FAILED rollback (a human must look), or when the
        version to keep is not running. Returns the containers it stopped.
        """
        # Docker first, then the database: a deployment cannot start while two
        # versions run (pre-check "at most one version running"), so if none is
        # in progress after this read, the running ones are not part of one.
        try:
            containers = await self.containers()
        except DockerError:
            return []  # the Deployments page already says Docker is unavailable
        running = running_versions(containers)
        if len(running) <= 1:
            return []
        active, last = await self.db.run(lambda s: (
            repository.active_deployment(s, APP), repository.last_finished_deployment(s, APP)))
        if active is not None:
            return []
        if last is None:
            keep = BASELINE_VERSION
            why = f"No deployment is recorded yet, so the baseline {keep} stays live."
        elif last["status"] == "succeeded":
            keep = last["to_version"]
            why = f"Deployment #{last['id']} made {keep} live."
        elif last["status"] == "rolled_back":
            keep = last["from_version"]
            why = f"Deployment #{last['id']} was rolled back to {keep or 'nothing'}."
        else:
            return []  # the last rollback FAILED: leave it to a human
        if keep is not None and keep not in running:
            return []
        stopped = []
        for name in running:
            if name == keep:
                continue
            version = VERSIONS[name]
            try:
                await self.docker.stop(version.container)
            except DockerError as exc:
                log.warning("Could not stop %s: %s", version.container, exc.message)
                continue
            stopped.append(version.container)
        if stopped:
            def work(s):
                for container in stopped:
                    repository.resolve_open_incidents(
                        s, f"{container} was stopped: no deployment made it live.",
                        target=container)
                repository.deploy_audit(
                    s, None, "warning",
                    f"Stopped {', '.join(stopped)}: running, but no deployment made "
                    f"{'them' if len(stopped) > 1 else 'it'} live (docker compose up starts "
                    f"every demo container). {why} Nothing was deployed.",
                    {"stopped": stopped, "kept": keep, "running_before": running})
            await self.db.run(work)
        return stopped

    def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._loop(), name="deployment-ticker")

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
                log.warning("Deployment tick skipped: %s", exc.message)
            except Exception:
                log.exception("Deployment tick failed")
            await asyncio.sleep(TICK_SECONDS)

    # ------------------------------------------ the workflow nodes' work

    async def load(self, deployment_id: int) -> dict | None:
        return await self.db.run(lambda s: repository.get_deployment(s, deployment_id))

    async def deploy(self, deployment_id: int) -> tuple[str, str]:
        """Start the new version. Returns (started | failed | skipped, reason)."""
        row = await self.load(deployment_id)
        if row is None:
            return "skipped", ""
        if row["status"] in IN_FLIGHT:
            return "failed", RESTART_REASON  # re-run after a restart (workflow.py)
        if row["status"] != "approved":
            return "skipped", ""  # rejected, expired, finished: never deploy

        new = VERSIONS[row["to_version"]]
        moved = await self.db.run(lambda s: repository.deployment_transition(
            s, deployment_id, ("approved",), "deploying", deploy_started_at=self.now(),
            audit_message=f"Deploying #{deployment_id}: starting {new.container} "
                          f"({new.image}). {row['from_version'] or 'Nothing'} keeps running "
                          "until it passes."))
        if moved is None:
            return "skipped", ""  # someone else started it first: never twice
        try:
            # The safety check again, at the moment of acting: labels can change.
            info = await self.docker.inspect(new.container)
            labels = (info.get("Config") or {}).get("Labels") or {}
            if labels.get(DEPLOYABLE_LABEL) != "true" or labels.get(VERSION_LABEL) != new.version:
                return "failed", f"{new.container} is no longer labelled as {new.version}."
            if (info.get("State") or {}).get("Running"):
                await self.docker.restart(new.container)  # already up: give it a clean start
            else:
                await self.docker.start(new.container)
        except DockerError as exc:
            return "failed", f"Could not start {new.container}: {exc.message} {exc.hint}".strip()
        await self._note(deployment_id, "info", f"Started {new.container}. Verifying it now.")
        return "started", ""

    async def verify(self, deployment_id: int) -> tuple[str, str]:
        """Check the new version, then promote it. Returns (passed | failed | skipped, reason)."""
        row = await self.load(deployment_id)
        if row is None:
            return "skipped", ""
        if row["status"] in ("verifying", "rolling_back"):
            return "failed", RESTART_REASON  # re-run after a restart (workflow.py)
        if row["status"] != "deploying":
            return "skipped", ""
        moved = await self.db.run(lambda s: repository.deployment_transition(
            s, deployment_id, ("deploying",), "verifying", verify_started_at=self.now(),
            audit_message=f"Verifying #{deployment_id}: {self.settings.health_checks} health "
                          "checks in a row, the Docker state, and Prometheus."))
        if moved is None:
            return "skipped", ""

        new = VERSIONS[row["to_version"]]
        timeout = self.settings.verify_timeout_seconds
        try:
            await asyncio.wait_for(self._verify_version(deployment_id, new, "new version",
                                                        need_cpu=True), timeout)
        except asyncio.TimeoutError:
            return "failed", f"Verification of {new.version} timed out after {timeout:.0f} s."
        except CheckFailed as exc:
            return "failed", exc.message
        except DockerError as exc:
            return "failed", f"Docker could not be asked about {new.container}: {exc.message}"
        await self._promote(row, new)
        return "passed", ""

    async def _promote(self, row: dict, new: Version) -> None:
        """The new version PASSED: only now stop the old one (kept, for a rollback)."""
        deployment_id, previous = row["id"], versions.get(row["from_version"] or "")
        warning = None
        if previous and previous.container != new.container:
            try:
                await self.docker.stop(previous.container)
            except DockerError as exc:
                warning = (f"{new.version} passed, but {previous.container} could not be "
                           f"stopped: {exc.message} Stop it by hand.")
        stopped = (f" {previous.version} was stopped and kept for a rollback."
                   if previous and not warning else "")
        await self.db.run(lambda s: repository.deployment_transition(
            s, deployment_id, ("verifying",), "succeeded", finished_at=self.now(), error=warning,
            audit_message=f"Succeeded (verified): #{deployment_id} "
                          f"{row['from_version'] or 'nothing'} -> {new.version}. "
                          f"{self.settings.health_checks}/{self.settings.health_checks} health "
                          f"checks passed and Prometheus scrapes it.{stopped}"))
        await self._resolve_after_success(deployment_id, new, previous if not warning else None)

    async def _resolve_after_success(self, deployment_id: int, healthy: Version,
                                     stopped: Version | None) -> None:
        """A verified healthy version is live: close incidents that no longer apply."""
        def work(s):
            if stopped:
                # A stopped container sends no metrics, so its incidents would stay
                # open for ever (no reading is not proof of recovery). Close them, saying why.
                repository.resolve_open_incidents(
                    s, f"{stopped.container} was stopped by deployment #{deployment_id}; it no "
                       "longer serves.", target=stopped.container)
            repository.resolve_open_incidents(
                s, f"deployment #{deployment_id} verified that {healthy.version} is healthy.",
                metric="deployment")
        await self.db.run(work)

    async def rollback(self, deployment_id: int, reason: str | None) -> None:
        """Bring the previous version back, stop the new one, and VERIFY the result."""
        row = await self.load(deployment_id)
        if row is None:
            return
        if row["status"] in ("deploying", "verifying"):
            why = reason or RESTART_REASON
            row = await self.db.run(lambda s: repository.deployment_transition(
                s, deployment_id, ("deploying", "verifying"), "rolling_back",
                rollback_started_at=self.now(), rollback_reason=why, audit_level="warning",
                audit_message=f"Rolling back #{deployment_id} to "
                              f"{row['from_version'] or 'nothing'}: {why}"))
            if row is None:
                return
        elif row["status"] != "rolling_back":
            return  # finished already (or never started): nothing to roll back

        previous = versions.get(row["from_version"] or "")
        new = VERSIONS[row["to_version"]]
        timeout = self.settings.verify_timeout_seconds
        try:
            summary = await asyncio.wait_for(self._rollback_work(deployment_id, previous, new),
                                             timeout)
        except asyncio.TimeoutError:
            await self._rollback_failed(row, previous, new, f"timed out after {timeout:.0f} s")
            return
        except CheckFailed as exc:
            await self._rollback_failed(row, previous, new, exc.message)
            return
        except DockerError as exc:
            await self._rollback_failed(row, previous, new,
                                        f"{exc.message} {exc.hint}".strip())
            return

        await self.db.run(lambda s: repository.deployment_transition(
            s, deployment_id, ("rolling_back",), "rolled_back", finished_at=self.now(),
            audit_level="warning",
            audit_message=f"Rolled back (verified): #{deployment_id}. {summary}"))
        if previous:
            await self._resolve_after_success(deployment_id, previous, new)
        else:
            await self.db.run(lambda s: repository.resolve_open_incidents(
                s, f"{new.container} was stopped by the rollback of #{deployment_id}.",
                target=new.container))

    async def _rollback_work(self, deployment_id: int, previous: Version | None,
                             new: Version) -> str:
        if previous:
            await self.docker.start(previous.container)  # still running? then nothing happens
        if previous is None or previous.container != new.container:
            await self.docker.stop(new.container)
        await self._record(deployment_id, {
            "phase": "rollback", "step": "stop new version", "passed": True,
            "detail": f"{new.container} stopped."
                      + (f" {previous.container} running." if previous else "")})
        if previous is None:
            # The very first deployment failed: there is no older version to bring
            # back, so "rolled back" means "the broken one is stopped". Check that.
            info = await self.docker.inspect(new.container)
            if (info.get("State") or {}).get("Running"):
                raise CheckFailed(f"{new.container} is still running after the stop.")
            return (f"There was no previous version. {new.version} was stopped, so the demo "
                    "app is not running now; deploy a working version.")
        await self._verify_version(deployment_id, previous, "rollback", need_cpu=False)
        return (f"{previous.version} is live again and passed "
                f"{self.settings.health_checks}/{self.settings.health_checks} health checks; "
                f"{new.version} was stopped.")

    async def _rollback_failed(self, row: dict, previous: Version | None, new: Version,
                               message: str) -> None:
        """The rollback did not work. The app may be down: tell a human, loudly."""
        deployment_id = row["id"]
        fresh = await self.load(deployment_id)
        checks = [h for h in (fresh or {}).get("health_results", [])
                  if h.get("phase") == "rollback" and str(h.get("step", "")).startswith("health")]
        passed = 100.0 * sum(h["passed"] for h in checks) / len(checks) if checks else 0.0
        target = (previous or new).container
        incident_id = await self.db.run(lambda s: repository.open_deployment_incident(
            s, target, passed,
            f"the rollback of deployment #{deployment_id} FAILED ({message}). The demo app may "
            "be DOWN. Check it by hand: docker ps -a"))
        await self.db.run(lambda s: repository.deployment_transition(
            s, deployment_id, ("rolling_back",), "failed", finished_at=self.now(),
            error=f"Rollback failed: {message}", incident_id=incident_id, audit_level="error",
            audit_message=f"FAILED: rollback of #{deployment_id} did not work: {message} "
                          f"Critical incident #{incident_id} opened."))

    # ------------------------------------------------- verification steps

    async def _verify_version(self, deployment_id: int, version: Version, phase: str,
                              *, need_cpu: bool) -> None:
        """Raise CheckFailed unless this version is really healthy. Records every step."""
        s = self.settings
        # 1. Wait until it answers at all. A broken app usually DOES answer
        #    (with an error), so this is quick; only a slow start-up waits.
        last = None
        for attempt in range(1, s.startup_attempts + 1):
            last = await self.health.check(version)
            if "http_status" in last:
                break
            await self._sleep(s.health_interval_seconds)
        answered = last is not None and "http_status" in last
        await self._record(deployment_id, {
            "phase": phase, "step": "start-up", "passed": answered, "at": self.now().isoformat(),
            "detail": f"Answering after {attempt} attempt(s)." if answered else
                      f"No answer after {s.startup_attempts} attempts: {last['detail']}"})
        if not answered:
            raise CheckFailed(f"{version.version} never answered on {version.health_url}: "
                              f"{last['detail']}")

        # 2. N health checks IN A ROW. One failure is enough to fail.
        for i in range(1, s.health_checks + 1):
            if i > 1:
                await self._sleep(s.health_interval_seconds)
            result = await self.health.check(version)
            await self._record(deployment_id, {**result, "phase": phase,
                                               "step": f"health {i}/{s.health_checks}"})
            if not result["passed"]:
                raise CheckFailed(f"Health check {i}/{s.health_checks} of {version.version} "
                                  f"failed: {result['detail']}")

        # 3. Docker: still running (it did not crash between the checks).
        state = (await self.docker.inspect(version.container)).get("State") or {}
        running = bool(state.get("Running"))
        await self._record(deployment_id, {
            "phase": phase, "step": "docker", "passed": running, "at": self.now().isoformat(),
            "detail": f"Docker status: {state.get('Status')}."})
        if not running:
            raise CheckFailed(f"{version.container} is not running (Docker: {state.get('Status')}).")

        # 4. Prometheus: its real metrics are being collected (and its CPU is sane).
        await self._metrics_check(deployment_id, version, phase, need_cpu)

    async def _metrics_check(self, deployment_id: int, version: Version, phase: str,
                             need_cpu: bool) -> None:
        s = self.settings
        reading: dict[str, Any] = {}
        for attempt in range(1, s.metrics_attempts + 1):
            reading = {"at": self.now().isoformat(), "attempt": attempt,
                       "container": version.container, "up": None, "cpu_percent": None}
            try:
                reading["up"] = await self.prometheus.query_value(
                    queries.container_up(version.container))
                reading["cpu_percent"] = await self.prometheus.query_value(
                    queries.container_cpu(version.container))
            except MonitoringError as err:
                reading["error"] = err.message
            scraped = reading["up"] == 1
            cpu = reading["cpu_percent"]
            if scraped and (not need_cpu or (cpu is not None and cpu < CPU_LIMIT)):
                break
            await self._sleep(s.health_interval_seconds)
        else:
            reading["failed"] = True

        ok = not reading.get("failed")
        if reading.get("error"):
            detail = f"Prometheus could not be read: {reading['error']}"
        elif reading["up"] != 1:
            detail = "Prometheus is not scraping it (up is not 1)."
        elif need_cpu and reading["cpu_percent"] is None:
            detail = "Scraped, but there is no CPU reading yet."
        elif need_cpu:
            detail = (f"Scraped; CPU {reading['cpu_percent']:.1f}% of its limit "
                      f"(must be below {CPU_LIMIT:g}%).")
        else:
            detail = "Scraped by Prometheus (up = 1)."
        if ok and need_cpu is False and reading["cpu_percent"] is not None:
            detail += f" CPU {reading['cpu_percent']:.1f}%."

        def save(sess):
            current = repository.get_deployment(sess, deployment_id) or {}
            metrics = {**(current.get("metrics") or {}), phase: reading}
            repository.update_deployment_fields(sess, deployment_id, metrics=metrics)
        await self.db.run(save)
        await self._record(deployment_id, {"phase": phase, "step": "prometheus", "passed": ok,
                                           "at": self.now().isoformat(), "detail": detail})
        if not ok:
            raise CheckFailed(f"{version.version}: {detail}")

    async def _record(self, deployment_id: int, result: dict) -> None:
        result.setdefault("at", self.now().isoformat())
        await self.db.run(lambda s: repository.append_health_result(s, deployment_id, result))

    async def _note(self, deployment_id: int, level: str, message: str) -> None:
        await self.db.run(lambda s: repository.deploy_audit(s, deployment_id, level, message, {}))

    # ------------------------------------------------- the dashboard's view

    async def overview(self) -> dict[str, Any]:
        """Versions, what is live, the deployment in progress, and the settings."""
        await self.expire_overdue()
        docker_error, containers, images = None, {}, {}
        try:
            containers = await self.containers()
            for version in VERSIONS.values():
                try:
                    images[version.version] = (await self.docker.image(version.image)).get("Id")
                except TargetNotFound:
                    images[version.version] = None
        except DockerError as exc:
            docker_error = exc.to_dict()

        live = live_version(containers) if not docker_error else None
        active, last, made_live = await self.db.run(lambda s: (
            repository.active_deployment(s, APP), repository.last_finished_deployment(s, APP),
            repository.last_success_to(s, APP, live) if live else None))
        if active and active["status"] == "requested":
            left = (parse_time(active["expires_at"]) - self.now()).total_seconds()
            active["seconds_left"] = max(0, round(left))

        rows = []
        for version in VERSIONS.values():
            info = containers.get(version.container) or {}
            rows.append({
                **version.to_dict(),
                "image_built": None if docker_error else images.get(version.version) is not None,
                "container_exists": info.get("exists"),
                "running": info.get("running"),
                "docker_status": info.get("status"),
                "docker_health": info.get("health"),
                "live": version.version == live,
            })
        running = [r["version"] for r in rows if r["running"]]
        return {
            "app": APP,
            "live_version": live,
            "running_versions": running,
            "previous_version": made_live["from_version"] if made_live else None,
            "active": active,
            "last": last,
            "versions": rows,
            "docker_error": docker_error,
            "settings": {
                "approval_minutes": self.settings.approval_minutes,
                "max_risk": self.settings.max_risk,
                "health_checks": self.settings.health_checks,
                "health_interval_seconds": self.settings.health_interval_seconds,
                "verify_timeout_seconds": self.settings.verify_timeout_seconds,
            },
        }


def build_from_config(db: Database, prometheus: PrometheusClient,
                      checkpointer: BaseCheckpointSaver | None = None) -> DeploymentService:
    """The service with the settings from .env (see config.py)."""
    import httpx

    from .. import config

    docker_http = httpx.AsyncClient(base_url=config.DOCKER_PROXY_URL,
                                    timeout=httpx.Timeout(5, read=30), trust_env=False)
    # A health check must answer quickly; a slow answer counts as a failure.
    health_http = httpx.AsyncClient(timeout=2, trust_env=False)
    return DeploymentService(
        db, prometheus, DockerClient(docker_http), HealthProbe(health_http),
        checkpointer=checkpointer,
        settings=DeploySettings(
            approval_minutes=config.APPROVAL_TIMEOUT_MINUTES,
            max_risk=config.DEPLOY_MAX_RISK,
            health_checks=config.DEPLOY_HEALTH_CHECKS,
            health_interval_seconds=config.DEPLOY_HEALTH_INTERVAL_SECONDS,
            verify_timeout_seconds=config.DEPLOY_VERIFY_TIMEOUT_SECONDS,
        ),
    )
