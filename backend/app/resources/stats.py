"""Turning Docker's raw answers into plain numbers (pure functions, no I/O).

Every function returns None when Docker's answer does not contain what is
needed. None means "no reading": it is never turned into 0.

  cpu_cores()            CPU in cores, from one stats answer
  memory_without_cache() memory in bytes, WITHOUT the file cache
  limits()               the limits Docker has set, from the container details
  service_of()           which CMDB service a container belongs to
"""

from typing import Any

from .. import environments
from ..deployment.versions import DEMO_CONTAINERS

DEMO_SERVICE = "demo-app"
COMPOSE_SERVICE_LABEL = "com.docker.compose.service"


def cpu_cores(stats: dict[str, Any]) -> float | None:
    """CPU used, in cores (0.5 = half of one core), the way `docker stats` works it out.

    With stream=false Docker takes two readings about a second apart:
    precpu_stats (the first) and cpu_stats (the second). Then

        cores = (container CPU time used between them)
                / (whole machine CPU time between them) * number of CPUs

    `docker stats` shows the same number times 100, as a percentage.
    """
    cpu, pre = stats.get("cpu_stats") or {}, stats.get("precpu_stats") or {}
    total = (cpu.get("cpu_usage") or {}).get("total_usage")
    pre_total = (pre.get("cpu_usage") or {}).get("total_usage")
    system, pre_system = cpu.get("system_cpu_usage"), pre.get("system_cpu_usage")
    if None in (total, pre_total, system, pre_system):
        return None  # e.g. a stopped container: no first reading to compare with
    cpu_delta, system_delta = total - pre_total, system - pre_system
    if system_delta <= 0 or cpu_delta < 0:
        return None
    online = cpu.get("online_cpus") or len((cpu.get("cpu_usage") or {}).get("percpu_usage") or [])
    if not online:
        return None
    return cpu_delta / system_delta * online


def memory_without_cache(stats: dict[str, Any]) -> float | None:
    """Memory in use, in bytes, minus the file cache.

    The kernel counts files it has read (the page cache) as the container's
    memory, but gives that memory back whenever it is needed, so it is not
    what the app needs. Subtracted here:
      cgroup v2 (Docker Desktop today): stats["file"] - stats["shmem"]
      cgroup v1 (older Linux):          stats["total_cache"] - stats["total_shmem"]
    Shared memory (shmem) is counted inside "file" by the kernel, but it can
    NOT be given back: PostgreSQL keeps its shared buffers there. So it stays
    counted as used. (Checked live: postgres had 41.1 MiB "file", of which
    29.7 MiB was shmem; leaving shmem out would have shown 30 MiB too little.)
    `docker stats` subtracts only inactive_file; this subtracts all the
    reclaimable cache, so it can be a little lower.
    """
    mem = stats.get("memory_stats") or {}
    usage = mem.get("usage")
    if usage is None:
        return None  # a stopped container answers with empty memory_stats
    detail = mem.get("stats") or {}
    if "file" in detail:
        cache = detail["file"] - detail.get("shmem", 0)
    elif "total_cache" in detail:
        cache = detail["total_cache"] - detail.get("total_shmem", 0)
    else:
        cache = detail.get("cache", 0) - detail.get("shmem", 0)
    return float(usage - cache) if 0 <= cache <= usage else float(usage)


def limits(inspect: dict[str, Any]) -> dict[str, float | None]:
    """{"cpu_cores", "memory_bytes"} that Docker enforces; None = no limit set.

    Read from the container's details (HostConfig), NOT from the stats answer:
    with no limit, stats reports the whole machine's memory as the "limit",
    which would make every container look tiny.
    """
    host = inspect.get("HostConfig") or {}
    cpu = None
    if (host.get("NanoCpus") or 0) > 0:  # compose "cpus: 0.5"
        cpu = host["NanoCpus"] / 1e9
    elif (host.get("CpuQuota") or 0) > 0 and (host.get("CpuPeriod") or 0) > 0:
        cpu = host["CpuQuota"] / host["CpuPeriod"]
    memory = host.get("Memory") or 0  # compose "mem_limit: 128m"; 0 = no limit
    return {"cpu_cores": cpu, "memory_bytes": float(memory) if memory > 0 else None}


def container_name(summary: dict[str, Any]) -> str:
    """'synagents-demo-v1' from a /containers/json entry (Docker adds a '/')."""
    names = summary.get("Names") or [""]
    return names[0].lstrip("/")


def service_of(summary: dict[str, Any], cmdb_names: set[str]) -> str | None:
    """The CMDB service a container belongs to, or None (then it is never read).

    demo-v1, demo-v2 and demo-v3-broken are the ONE service demo-app. Any other
    container belongs to the CMDB service with the same name as its Compose
    service (backend, postgres ...). A container of no CMDB service: None.
    """
    name = container_name(summary)
    if name in DEMO_CONTAINERS:
        return DEMO_SERVICE if DEMO_SERVICE in cmdb_names else None
    env = environments.for_container(name)  # Phase 13: a SIMULATED cloud's container
    if env is not None and env.simulated:
        return env.services[0] if env.services[0] in cmdb_names else None
    compose = (summary.get("Labels") or {}).get(COMPOSE_SERVICE_LABEL)
    return compose if compose in cmdb_names else None
