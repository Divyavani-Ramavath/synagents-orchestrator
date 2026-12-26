"""Phase 13: the environments the agents watch, from backend/environments.yml.

ONE is real ("local", this computer). The others are SIMULATED clouds: each
one is a small container on this computer, made from the demo-app image. Their
CPU readings are real measurements of those containers; only the cloud is
simulated, and everything that shows them says "SIMULATED".

What this module answers, with plain rules:
  environment_for(metric, target)  which environment an incident is in
  for_container(name)              the environment a container belongs to
  simulated_containers()           every container of a SIMULATED cloud

If environments.yml cannot be read, the built-in copy below (the same three
environments) is used and the error is kept in LOAD_ERROR, so a broken file
can never make a simulated cloud's incidents count as the demo-app's.
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import config

log = logging.getLogger(__name__)

FIELDS = ("name", "simulated", "provider", "style", "host", "containers", "services",
          "loki_service")


class EnvironmentsError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Environment:
    name: str
    simulated: bool
    provider: str
    style: str
    host: bool  # the host metrics (job "node") belong here
    containers: tuple[str, ...]  # full container names (project prefix included)
    services: tuple[str, ...]  # CMDB names
    loki_service: str
    port: int | None = None

    @property
    def label(self) -> str:
        return "SIMULATED" if self.simulated else "REAL"

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "simulated": self.simulated, "label": self.label,
                "provider": self.provider, "style": self.style, "host": self.host,
                "containers": list(self.containers), "services": list(self.services),
                "loki_service": self.loki_service, "port": self.port}


BUILT_IN = [
    {"name": "local", "simulated": False, "provider": "local",
     "style": "This computer (Docker Desktop's Linux VM)", "host": True,
     "containers": ["demo-v1", "demo-v2", "demo-v3-broken"],
     "services": ["docker-host", "demo-app"], "loki_service": "demo-app", "port": 8088},
    {"name": "aws-sim", "simulated": True, "provider": "aws",
     "style": "SIMULATED AWS-style cloud", "host": False, "containers": ["aws-sim"],
     "services": ["aws-sim-app"], "loki_service": "aws-sim-app", "port": 8091},
    {"name": "azure-sim", "simulated": True, "provider": "azure",
     "style": "SIMULATED Azure-style cloud", "host": False, "containers": ["azure-sim"],
     "services": ["azure-sim-app"], "loki_service": "azure-sim-app", "port": 8092},
]


def parse(entries: Any, prefix: str) -> tuple[Environment, ...]:
    """Check every entry; raise EnvironmentsError saying what is wrong."""
    if not isinstance(entries, list) or not entries:
        raise EnvironmentsError("'environments' must be a non-empty list.")
    out, names, containers = [], set(), set()
    for i, e in enumerate(entries, 1):
        where = f"environment {i}"
        if not isinstance(e, dict):
            raise EnvironmentsError(f"{where}: must be a mapping.")
        missing = [f for f in FIELDS if f not in e]
        if missing:
            raise EnvironmentsError(f"{where}: missing {', '.join(missing)}.")
        name = str(e["name"]).strip()
        if not name or name in names:
            raise EnvironmentsError(f"{where}: the name is empty or used twice.")
        if not isinstance(e["simulated"], bool) or not isinstance(e["host"], bool):
            raise EnvironmentsError(f"{name}: 'simulated' and 'host' must be true or false.")
        if not isinstance(e["containers"], list) or not isinstance(e["services"], list) \
                or not e["services"]:
            raise EnvironmentsError(f"{name}: 'containers' and 'services' must be lists "
                                    "(at least one service).")
        if e["simulated"] and e["host"]:
            raise EnvironmentsError(f"{name}: a SIMULATED environment cannot own the host "
                                    "metrics, which are real.")
        full = tuple(f"{prefix}-{c}" for c in e["containers"])
        if containers & set(full):
            raise EnvironmentsError(f"{name}: a container is listed in two environments.")
        names.add(name)
        containers |= set(full)
        port = e.get("port")
        out.append(Environment(name, e["simulated"], str(e["provider"]), str(e["style"]),
                               e["host"], full, tuple(str(s) for s in e["services"]),
                               str(e["loki_service"]),
                               int(port) if isinstance(port, int) else None))
    if sum(1 for e in out if e.host) != 1:
        raise EnvironmentsError("Exactly one environment must have host: true.")
    return tuple(out)


def load(path: Path, prefix: str) -> tuple[Environment, ...]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise EnvironmentsError(f"Cannot read {path.name}: {exc.strerror or exc}.") from exc
    except yaml.YAMLError as exc:
        raise EnvironmentsError(f"{path.name} is not valid YAML: {exc}") from exc
    return parse((data or {}).get("environments"), prefix)


def _load_or_built_in() -> tuple[tuple[Environment, ...], str | None]:
    try:
        return load(config.ENVIRONMENTS_PATH, config.CONTAINER_PREFIX), None
    except EnvironmentsError as exc:
        log.error("environments.yml: %s Using the built-in environments.", exc.message)
        return parse(BUILT_IN, config.CONTAINER_PREFIX), exc.message


ENVIRONMENTS, LOAD_ERROR = _load_or_built_in()


def all_environments() -> tuple[Environment, ...]:
    return ENVIRONMENTS


def by_name(name: str) -> Environment | None:
    return next((e for e in ENVIRONMENTS if e.name == name), None)


def host_environment() -> Environment:
    return next(e for e in ENVIRONMENTS if e.host)


def for_container(name: str | None) -> Environment | None:
    if not name:
        return None
    return next((e for e in ENVIRONMENTS if name in e.containers), None)


def simulated_containers() -> set[str]:
    return {c for e in ENVIRONMENTS if e.simulated for c in e.containers}


def environment_for(metric: str, target: str | None) -> str:
    """The environment of an incident: its container's, else the host's ("local")."""
    env = for_container(target)
    return env.name if env else host_environment().name
