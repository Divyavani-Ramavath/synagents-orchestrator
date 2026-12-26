"""The ALLOWLIST: the only four things the Remediation Agent can ever do.

There is no "run this command" action and no shell anywhere in this module.
An action name that is not a key of ALLOWLIST is refused, both when the
playbook is loaded and again right before execution.

Before touching a container, check_container() requires BOTH:
  1. the label  synagents.remediable=true  on the container, and
  2. that it is not one of the PROTECTED parts of this system (PostgreSQL,
     Prometheus, the backend, the socket proxy, the monitoring stack),
     whatever its labels say.
The check reads the container's details from Docker every time, just before
acting, so a label removed a second ago is respected.
"""

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .docker_client import DockerClient

REMEDIABLE_LABEL = "synagents.remediable"

# The fixed name the playbook uses for the one folder clean_temp_files may
# empty. The real path comes from DEMO_TEMP_DIR in .env, never from a request.
TEMP_FOLDER_TARGET = "demo-temp-folder"

# A container whose name, Compose service or image contains one of these words
# is never acted on, even if someone labels it remediable. Acting on them would
# break the database, the monitoring, or the agent itself.
PROTECTED_WORDS = (
    "postgres", "prometheus", "backend", "socket-proxy", "orchestrator",
    "grafana", "node-exporter", "loki",  # Phase 13: the central logs
)

RISK_ORDER = ("none", "low", "medium", "high")


@dataclass(frozen=True)
class ActionSpec:
    name: str
    read_only: bool  # True = changes nothing, so it may run without approval
    min_risk: str  # the playbook may raise this, never lower it
    kind: str  # "container" or "folder": what the target is
    description: str


ALLOWLIST: dict[str, ActionSpec] = {
    spec.name: spec
    for spec in (
        ActionSpec("restart_container", False, "medium", "container",
                   "Restart one labelled container (Docker stop, then start)."),
        ActionSpec("stop_container", False, "high", "container",
                   "Stop one labelled container. The service is DOWN until a human starts it."),
        ActionSpec("clean_temp_files", False, "low", "folder",
                   "Delete the files in the one fixed demo folder (DEMO_TEMP_DIR)."),
        ActionSpec("collect_diagnostics", True, "none", "container",
                   "Read the container's state and last log lines. Changes nothing."),
    )
}


class ActionBlocked(Exception):
    """A safety rule refused the action. Never retried automatically."""

    code = "action_blocked"

    def __init__(self, message: str, hint: str = "See 'Safety rules' in the README."):
        super().__init__(message)
        self.message, self.hint = message, hint

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


def spec_for(action: str) -> ActionSpec:
    spec = ALLOWLIST.get(action)
    if spec is None:
        raise ActionBlocked(
            f"'{action}' is not on the allowlist. Allowed: {', '.join(ALLOWLIST)}."
        )
    return spec


def check_container(info: dict[str, Any]) -> dict[str, Any]:
    """Raise ActionBlocked unless this container may be acted on.

    `info` is Docker's answer to GET /containers/{name}/json. Returns a short
    summary of the container, saved with the action for the audit trail.
    """
    config = info.get("Config") or {}
    labels = config.get("Labels") or {}
    name = (info.get("Name") or "").lstrip("/")
    service = labels.get("com.docker.compose.service", "")
    image = config.get("Image", "")

    for word in PROTECTED_WORDS:
        if any(word in part.lower() for part in (name, service, image)):
            raise ActionBlocked(
                f"'{name}' is a protected part of this system ({word}). "
                "The agent never acts on it."
            )
    if labels.get(REMEDIABLE_LABEL) != "true":
        raise ActionBlocked(
            f"'{name}' does not have the label {REMEDIABLE_LABEL}=true, so the agent "
            "may not act on it.",
            "Add the label in docker-compose.yml only for containers that are safe to restart.",
        )
    state = info.get("State") or {}
    return {"name": name, "image": image, "service": service,
            "running": state.get("Running"), "status": state.get("Status"),
            "started_at": state.get("StartedAt"), "restart_count": info.get("RestartCount")}


class ActionExecutor:
    """Runs one allowlisted action. Every path through here checks the target first."""

    def __init__(self, docker: DockerClient, temp_dir: Path):
        self.docker = docker
        self.temp_dir = Path(temp_dir)

    async def check_target(self, action: str, target: str) -> dict[str, Any]:
        """The safety checks alone, without acting. Used when proposing too."""
        spec = spec_for(action)
        if spec.kind == "folder":
            if target != TEMP_FOLDER_TARGET:
                raise ActionBlocked(
                    f"clean_temp_files only works on '{TEMP_FOLDER_TARGET}', not '{target}'."
                )
            return {"folder": str(self.temp_dir)}
        return check_container(await self.docker.inspect(target))

    async def run(self, action: str, target: str, dry_run: bool = False) -> dict[str, Any]:
        """Do it, and return what happened (saved as the action's `result`)."""
        spec = spec_for(action)
        checked = await self.check_target(action, target)

        if dry_run and not spec.read_only:
            # DRY RUN: every check above really ran; only the change is skipped.
            return {"dry_run": True, "target": checked,
                    "message": f"DRY RUN - would {spec.description[0].lower()}"
                               f"{spec.description[1:]} Target: {target}. Nothing was changed."}

        if action == "restart_container":
            await self.docker.restart(target)
            return {"target_before": checked, "message": f"Restarted {target}."}
        if action == "stop_container":
            await self.docker.stop(target)
            return {"target_before": checked, "message": f"Stopped {target}."}
        if action == "clean_temp_files":
            return self._clean_temp_folder()
        if action == "collect_diagnostics":
            logs = await self.docker.logs(target, tail=30)
            return {"target": checked, "last_log_lines": logs[-4000:],
                    "message": f"Collected the state and last log lines of {target}."}
        raise ActionBlocked(f"'{action}' has no implementation.")  # unreachable by design

    def _clean_temp_folder(self) -> dict[str, Any]:
        """Delete plain files directly inside DEMO_TEMP_DIR. Nothing else.

        Sub-folders and links are skipped, not followed, so nothing outside
        this one folder can be reached, whatever is put inside it.
        """
        folder = self.temp_dir
        if not folder.is_dir():
            raise ActionBlocked(f"The demo temp folder {folder} does not exist.",
                                "Create it, or set DEMO_TEMP_DIR in .env.")
        deleted, freed, skipped = 0, 0, 0
        started = time.time()
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name == ".gitkeep":
                    continue  # keeps the empty folder in git
                if entry.is_file(follow_symlinks=False):
                    freed += entry.stat(follow_symlinks=False).st_size
                    os.remove(entry.path)
                    deleted += 1
                else:
                    skipped += 1
        remaining = sum(
            1 for e in os.scandir(folder)
            if e.is_file(follow_symlinks=False) and e.name != ".gitkeep"
            and e.stat(follow_symlinks=False).st_mtime < started
        )
        return {"folder": str(folder), "deleted_files": deleted, "freed_bytes": freed,
                "skipped_entries": skipped, "old_files_remaining": remaining,
                "message": f"Deleted {deleted} file(s), {freed} bytes, from {folder}."}
