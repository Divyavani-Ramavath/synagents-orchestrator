"""The CMDB's rules: what a valid service looks like, and which service an incident is on.

The services live in the `services` table. backend/services.yml only seeds
it: a service is read from the file once, the first time its name is seen,
and never again (see repository.add_missing_services).
"""

from pathlib import Path
from typing import Any

import yaml

from .. import environments
from ..deployment.versions import DEMO_CONTAINERS
from ..limits import CONTAINER_LIMITS, LIMITS

IMPORTANCE = ("low", "medium", "high")
TYPES = ("host", "application", "monitoring", "database", "security", "dashboard")

# The two services incidents are linked to (Part A.4).
HOST_SERVICE = "docker-host"
DEMO_SERVICE = "demo-app"


class CatalogError(Exception):
    """A service (from the file, or an edit) is not valid. The message says why."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def service_for_incident(metric: str, target: str | None) -> str | None:
    """The service an incident is on, by plain rules.

      cpu, memory, disk        -> docker-host (the whole machine)
      a SIMULATED cloud's      -> that cloud's own service (Phase 13: aws-sim-app,
      container                   azure-sim-app), so it never mixes with demo-app
      container_cpu            -> demo-app (the other containers that export it)
      deployment (a failed     -> demo-app, when it is on a demo-app container
      rollback, Phase 5)
    Anything else -> None ("no service"), never a guess.
    """
    if metric in LIMITS:
        return HOST_SERVICE
    env = environments.for_container(target)
    if env is not None and env.simulated:
        return env.services[0]
    if metric in CONTAINER_LIMITS or target in DEMO_CONTAINERS:
        return DEMO_SERVICE
    return None


def check_service(entry: dict[str, Any], where: str) -> dict[str, Any]:
    """Return a clean copy of one service, or raise CatalogError saying what is wrong."""
    out = dict(entry)
    for field in ("name", "type", "importance"):
        if not str(out.get(field) or "").strip():
            raise CatalogError(f"{where}: '{field}' is required.")
    out["name"] = str(out["name"]).strip()
    if len(out["name"]) > 64:
        raise CatalogError(f"{where}: the name is longer than 64 characters.")
    if out["type"] not in TYPES:
        raise CatalogError(f"{where}: type must be one of {', '.join(TYPES)}.")
    if out["importance"] not in IMPORTANCE:
        raise CatalogError(f"{where}: importance must be low, medium or high.")
    out["owner"] = str(out.get("owner") or "not set").strip() or "not set"
    if len(out["owner"]) > 64:
        raise CatalogError(f"{where}: the owner is longer than 64 characters.")
    out["maps_to"] = str(out.get("maps_to") or "")
    out["notes"] = str(out.get("notes") or "")
    depends = out.get("depends_on") or []
    if not isinstance(depends, list) or not all(isinstance(d, str) for d in depends):
        raise CatalogError(f"{where}: depends_on must be a list of service names.")
    out["depends_on"] = list(dict.fromkeys(d.strip() for d in depends if d.strip()))
    if out["name"] in out["depends_on"]:
        raise CatalogError(f"{where}: a service cannot depend on itself.")
    try:
        target = float(out.get("uptime_target_percent"))
    except (TypeError, ValueError):
        raise CatalogError(f"{where}: uptime_target_percent must be a number.") from None
    if not 0 < target <= 100:
        raise CatalogError(f"{where}: uptime_target_percent must be above 0 and at most 100.")
    out["uptime_target_percent"] = target
    for field in ("fix_target_critical_minutes", "fix_target_warning_minutes"):
        value = out.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise CatalogError(f"{where}: {field} must be a whole number of minutes above 0.")
    return out


def check_dependencies(services: dict[str, dict]) -> None:
    """Every depends_on names a known service, and there is no loop (A -> B -> A)."""
    for name, s in services.items():
        unknown = [d for d in s["depends_on"] if d not in services]
        if unknown:
            raise CatalogError(f"Service '{name}' depends on unknown service(s): "
                               f"{', '.join(unknown)}.")

    def visit(name: str, path: list[str]) -> None:
        if name in path:
            loop = " -> ".join(path[path.index(name):] + [name])
            raise CatalogError(f"Dependencies go round in a loop: {loop}.")
        for dep in services[name]["depends_on"]:
            visit(dep, path + [name])

    for name in services:
        visit(name, [])


def load_catalog(path: Path) -> list[dict[str, Any]]:
    """Read and check services.yml. A broken file raises CatalogError, never half-loads."""
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))  # data only
    except FileNotFoundError as exc:
        raise CatalogError(f"The CMDB file {path} does not exist.") from exc
    except yaml.YAMLError as exc:
        raise CatalogError(f"The CMDB file {path} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("services"), list):
        raise CatalogError("The CMDB file must have a top-level 'services:' list.")
    entries = [check_service(item if isinstance(item, dict) else {}, f"Service {i}")
               for i, item in enumerate(raw["services"], start=1)]
    names = [e["name"] for e in entries]
    if len(names) != len(set(names)):
        raise CatalogError("Two services in the CMDB file have the same name.")
    check_dependencies({e["name"]: e for e in entries})
    return entries


def dependents(services: list[dict], name: str) -> list[str]:
    """The services that depend on `name` (the other direction of depends_on)."""
    return [s["name"] for s in services if name in s["depends_on"]]
