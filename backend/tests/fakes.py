"""SIMULATED DATA for tests only.

These stand-ins replace Prometheus and PostgreSQL so the tests run without
Docker. Nothing here is used by the application itself.
  - FakePrometheus: answers queries with numbers the test chooses.
  - sqlite_db(): a throw-away in-memory database (the app uses PostgreSQL).
  - snapshots()/seed(): made-up metric history for the Phase 3 model tests.
  - FakeDocker: a pretend Docker API (Phase 4). Nothing is ever restarted.
  - FakeDemoApps: pretend demo-app versions answering /health (Phase 5).
    "v3-broken" answers 503, like the real SIMULATED FAULT image.
"""

import asyncio
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from app.agents.monitoring import MonitoringAgent, PrometheusClient
from app.db import Database, Incident, MetricsSnapshot
from app.remediation.docker_client import DockerClient


def _success(result):
    return httpx.Response(200, json={"status": "success", "data": {"result": result}})


class FakePrometheus:
    """A pretend Prometheus. Change `.cpu` etc. between runs to simulate load."""

    def __init__(self, cpu=10.0, memory=20.0, disk=30.0):
        self.cpu, self.memory, self.disk = cpu, memory, disk
        self.down = False  # True = connection refused
        # Phase 4: per-container CPU, in percent of the container's own limit.
        # A name missing from the dict = that container is not being scraped.
        self.containers: dict[str, float] = {}
        # The last few minutes per container, oldest first, 15 seconds apart. A
        # container that is not listed was flat at its current value.
        self.container_history: dict[str, list[float]] = {}
        # Phase 9: MADE-UP scrape results for the SLA uptime queries, per scrape
        # target: {(job, container or None): {slot end (unix s): (scrapes made,
        # scrapes that succeeded)}}. A slot that is not listed had no scrape at
        # all, exactly like a minute when the real Prometheus was off.
        self.up_slots: dict[tuple[str, str | None], dict[int, tuple[float, float]]] = {}
        self.range_queries: list[str] = []
        # Phase 13: MADE-UP scrape results of the SIMULATED clouds (job "cloud-sim"):
        # {container: 1 (scraped) or 0 (Prometheus could not reach it)}. Not
        # listed = Prometheus knows nothing about it. Their CPU is in .containers.
        self.cloud_up: dict[str, float] = {}
        # Phase 13: seconds since each container's app started (not listed = no data).
        self.app_uptime: dict[str, float] = {}
        self.queries: list[str] = []  # every instant query, in order

    def _up_over_time(self, request: httpx.Request, query: str) -> httpx.Response:
        """Answers count_over_time(up{job=...}[Ns]) and sum_over_time(...) like Prometheus."""
        job = re.search(r'job="([^"]+)"', query).group(1)
        which = 0 if query.startswith("count_over_time") else 1
        start, end, step = (int(float(request.url.params[k])) for k in ("start", "end", "step"))
        result = []
        for (target_job, container), slots in self.up_slots.items():
            if target_job != job:
                continue
            values = [[t, str(v[which])] for t, v in sorted(slots.items())
                      if start <= t <= end and (t - start) % step == 0]
            if values:
                labels = {"job": target_job, **({"container": container} if container else {})}
                result.append({"metric": labels, "values": values})
        return _success(result)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused")
        query = request.url.params["query"]
        self.queries.append(query)
        if query.startswith('up{job="cloud-sim"}'):
            return _success([{"metric": {"job": "cloud-sim", "container": name},
                              "value": [0, str(v)]} for name, v in self.cloud_up.items()])
        if query == 'up{job="containers"}':
            return _success([{"metric": {"job": "containers", "container": name},
                              "value": [0, "1"]} for name in self.containers
                             if name not in self.cloud_up])
        if "synagents_demo_app_start_time_seconds" in query:
            return _success([{"metric": {"container": name}, "value": [0, str(v)]}
                             for name, v in self.app_uptime.items()])
        if "_over_time(up{" in query:
            self.range_queries.append(query)
            return self._up_over_time(request, query)
        if query.startswith("up{"):
            # Phase 5: "is this container being scraped?" = it is in .containers.
            wanted = re.search(r'container="([^"]+)"', query).group(1)
            return _success([{"metric": {"container": wanted}, "value": [0, "1"]}]
                            if wanted in self.containers else [])
        if request.url.path.endswith("query_range"):
            end = int(request.url.params["end"])
            series = {n: self.container_history.get(n, [v] * 20)
                      for n, v in self.containers.items()}
            return _success([
                {"metric": {"container": name},
                 "values": [[end - 15 * (len(values) - 1 - i), str(v)]
                            for i, v in enumerate(values)]}
                for name, values in series.items()
            ])
        if "synagents_container_cpu" in query:
            wanted = re.search(r'container="([^"]+)"', query)
            return _success([
                {"metric": {"container": name}, "value": [0, str(value)]}
                for name, value in self.containers.items()
                if wanted is None or wanted.group(1) == name
            ])
        if query.startswith("node_uname_info"):
            labels = {"nodename": "test-host", "sysname": "Linux", "release": "6.0"}
            return _success([{"metric": labels, "value": [0, "1"]}])
        if query.startswith("max(up"):
            value = 1
        elif "node_cpu" in query:
            value = self.cpu
        elif "node_filesystem" in query:
            value = self.disk
        elif "node_memory" in query:
            value = self.memory
        else:
            value = 5
        return _success([{"metric": {}, "value": [0, str(value)]}])

    def agent(self) -> MonitoringAgent:
        http = httpx.AsyncClient(base_url="http://prometheus.test", transport=httpx.MockTransport(self))
        return MonitoringAgent(PrometheusClient(http))


def sqlite_db() -> Database:
    return Database("sqlite://")


def unreachable_postgres() -> Database:
    """A REAL connection attempt to a port where nothing listens."""
    return Database("postgresql+psycopg://nobody:nopass@127.0.0.1:1/none")


# --- SIMULATED metric history, for the Phase 3 model tests -------------------

START = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def snapshots(
    count: int,
    step_seconds: int = 15,
    start: datetime = START,
    cpu: Callable[[int], float | None] | float = 10.0,
    memory: Callable[[int], float | None] | float = 20.0,
    disk: Callable[[int], float | None] | float = 30.0,
    network: Callable[[int], float | None] | float = 1000.0,
    load: Callable[[int], float | None] | float = 0.5,
) -> list[dict[str, Any]]:
    """MADE-UP snapshots, oldest first, as the repository returns them.

    Each metric is either a fixed number or a function of the row index, so a
    test can write `cpu=lambda i: 50 + i` for a steady climb.
    """
    def value(spec, i):
        return spec(i) if callable(spec) else spec

    return [
        {
            "timestamp": (start + timedelta(seconds=step_seconds * i)).isoformat(),
            "cpu": value(cpu, i),
            "memory": value(memory, i),
            "disk": value(disk, i),
            "network": value(network, i),
            "load": value(load, i),
        }
        for i in range(count)
    ]


def seed(db: Database, rows: list[dict[str, Any]], incidents: list[dict] | None = None) -> None:
    """Write MADE-UP snapshots and incidents into a test database."""

    def write(session):
        for row in rows:
            session.add(MetricsSnapshot(
                timestamp=datetime.fromisoformat(row["timestamp"]),
                cpu=row["cpu"], memory=row["memory"], disk=row["disk"],
                network=row["network"], load=row["load"],
            ))
        for incident in incidents or []:
            session.add(Incident(**incident))

    asyncio.run(db.run(write))


def recent(count: int, step_seconds: int = 15, **kwargs) -> list[dict[str, Any]]:
    """Life-like readings that END a moment ago, not in 2026-01-01.

    The predictive agent only reads the last HISTORY_MINUTES of stored data, so
    history dated in the past is invisible to it - exactly as it would be on a
    real machine that was switched off for a week.
    """
    rows = lifelike(count, step_seconds=step_seconds, **kwargs)
    # Shift the whole series so the newest reading is one step before now.
    newest = datetime.fromisoformat(rows[-1]["timestamp"])
    shift = (datetime.now(timezone.utc) - timedelta(seconds=step_seconds)) - newest
    return [
        {**row, "timestamp": (datetime.fromisoformat(row["timestamp"]) + shift).isoformat()}
        for row in rows
    ]


def lifelike(count: int, spike_from: int | None = None, seed: int = 1, step_seconds: int = 15):
    """MADE-UP readings that wobble like real ones, optionally with a spike.

    Real metrics are never perfectly flat, and the wobble matters: an
    IsolationForest isolates points by splitting on variation, so a completely
    flat series gives it nothing to learn (see the no-variation test below).
    """
    random.seed(seed)
    cpu = [random.uniform(8, 12) for _ in range(count)]
    memory = [random.uniform(19, 21) for _ in range(count)]
    disk = [30 + i * 0.001 for i in range(count)]
    network = [random.uniform(800, 1200) for _ in range(count)]
    load = [random.uniform(0.4, 0.6) for _ in range(count)]
    if spike_from is not None:
        for i in range(spike_from, count):
            cpu[i] = random.uniform(93, 99)
            load[i] = random.uniform(7, 9)
    return snapshots(
        count,
        step_seconds=step_seconds,
        cpu=lambda i: cpu[i], memory=lambda i: memory[i], disk=lambda i: disk[i],
        network=lambda i: network[i], load=lambda i: load[i],
    )


# --- SIMULATED Docker, for the Phase 4 remediation tests ----------------------


class FakeDocker:
    """A pretend Docker Engine API behind the real DockerClient.

    It answers the same paths the socket proxy forwards, and records every
    call, so a test can prove that a blocked action never reached Docker.
    """

    def __init__(self):
        self.containers: dict[str, dict] = {}
        self.down = False  # True = the socket proxy is not running
        self.calls: list[tuple[str, str]] = []
        self.on_restart: Callable[[str], None] | None = None  # e.g. "the fault is gone"
        # Phase 5
        self.images: dict[str, str] = {}  # local image tag -> image id
        # Phase 7: image id -> what it contains (layers, env ...). An id not
        # listed here contains something unique to that id, so two different
        # ids differ unless a test says they hold the same content.
        self.image_content: dict[str, dict] = {}
        self.deleted_images: set[str] = set()
        self.on_start: Callable[[str], None] | None = None
        self.on_stop: Callable[[str], None] | None = None
        # Phase 10: MADE-UP usage per container: (CPU in cores, memory in use
        # without cache, file cache), all bytes. Its limits are in "limits".
        self.usage: dict[str, tuple[float, float, float]] = {}
        self.refused: set[str] = set()  # operations the (fake) proxy answers 403, e.g. "stats"

    def set_usage(self, name: str, cores: float, memory: float, cache: float = 0.0,
                  cpu_limit: float | None = None, memory_limit: float | None = None) -> None:
        """MADE-UP usage and limits. A limit of None = no limit set (Docker's 0)."""
        self.usage[name] = (cores, memory, cache)
        self.containers[name]["limits"] = {
            "NanoCpus": int(cpu_limit * 1e9) if cpu_limit else 0,
            "Memory": int(memory_limit) if memory_limit else 0}

    def _stats(self, name: str, container: dict) -> httpx.Response:
        """Shaped like Docker's stats?stream=false answer (cgroup v2)."""
        if not container["running"]:
            # Real Docker answers 200 for a stopped container, with nothing in it.
            return httpx.Response(200, json={"name": f"/{name}", "memory_stats": {},
                                             "cpu_stats": {"cpu_usage": {"total_usage": 0}},
                                             "precpu_stats": {"cpu_usage": {"total_usage": 0}}})
        cores, memory, cache = self.usage.get(name, (0.0, 0.0, 0.0))
        online, system_delta = 4, 4_000_000_000  # 4 CPUs, 1 second apart
        return httpx.Response(200, json={
            "name": f"/{name}",
            "precpu_stats": {"cpu_usage": {"total_usage": 1_000_000_000},
                             "system_cpu_usage": 100_000_000_000, "online_cpus": online},
            "cpu_stats": {"cpu_usage": {"total_usage": 1_000_000_000
                                        + int(cores * system_delta / online)},
                          "system_cpu_usage": 100_000_000_000 + system_delta,
                          "online_cpus": online},
            # With no limit set, real Docker reports the whole machine's memory here.
            "memory_stats": {"usage": int(memory + cache), "limit": 8_059_691_008,
                             "stats": {"file": int(cache), "inactive_file": int(cache / 2),
                                       "anon": int(memory)}},
        })

    def add(self, name: str, remediable: bool = True, service: str = "demo-app",
            image: str = "synagents-demo-app:latest", labels: dict | None = None,
            running: bool = True, image_id: str | None = None) -> None:
        all_labels = {"com.docker.compose.service": service, **(labels or {})}
        if remediable:
            all_labels["synagents.remediable"] = "true"
        self.containers[name] = {"labels": all_labels, "image": image, "running": running,
                                 "image_id": image_id or f"sha256:{image}",
                                 "started_at": "2026-01-01T00:00:00.123456789Z"}

    def add_demo_versions(self, live: str | None = "v1") -> None:
        """The three Phase 5 version containers, as docker-compose.yml creates them."""
        for version in ("v1", "v2", "v3-broken"):
            tag = f"synagents-demo-app:{version}"
            self.images[tag] = f"sha256:{version}"
            self.add(f"synagents-demo-{version}", service=f"demo-{version}", image=tag,
                     running=version == live, image_id=f"sha256:{version}",
                     labels={"synagents.deployable": "true", "synagents.version": version})

    def starts(self) -> list[str]:
        return [path.split("/")[2] for method, path in self.calls
                if method == "POST" and path.endswith("/start")]

    def stops(self) -> list[str]:
        return [path.split("/")[2] for method, path in self.calls
                if method == "POST" and path.endswith("/stop")]

    def mutations(self) -> list[tuple[str, str]]:
        return [c for c in self.calls if c[0] == "POST"]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused")
        self.calls.append((request.method, request.url.path))
        if request.url.path == "/containers/json":  # Phase 10: the list (all=1)
            if "list" in self.refused:
                return httpx.Response(403, text="Forbidden by the (fake) socket proxy")
            return httpx.Response(200, json=[
                {"Names": [f"/{n}"], "State": "running" if c["running"] else "exited",
                 "Labels": {"com.docker.compose.project": "synagents", **c["labels"]}}
                for n, c in self.containers.items()])
        kind, name, operation = request.url.path.strip("/").split("/", 2)
        if kind == "images":
            # Looked up by tag (synagents-demo-app:v2) or by id (sha256:...).
            image_id = self.images.get(name, name if name.startswith("sha256:") else None)
            if request.method == "GET" and image_id and image_id not in self.deleted_images:
                content = self.image_content.get(image_id) or {
                    "RootFS": {"Layers": [f"layer-of-{image_id}"]}, "Config": {}}
                tags = [t for t, i in self.images.items() if i == image_id]
                return httpx.Response(200, json={"Id": image_id, "RepoTags": tags, **content})
            return httpx.Response(404, json={"message": f"No such image: {name}"})
        container = self.containers.get(name)
        if container is None:
            return httpx.Response(404, json={"message": f"No such container: {name}"})
        if request.method == "GET" and operation == "json":
            return httpx.Response(200, json={
                "Name": f"/{name}", "RestartCount": 0, "Image": container["image_id"],
                "Config": {"Labels": container["labels"], "Image": container["image"]},
                "State": {"Running": container["running"],
                          "Status": "running" if container["running"] else "exited",
                          "StartedAt": container["started_at"]},
                "HostConfig": container.get("limits", {"NanoCpus": 0, "Memory": 0}),
            })
        if request.method == "GET" and operation == "stats":
            if "stats" in self.refused:
                return httpx.Response(403, text="Forbidden by the (fake) socket proxy")
            return self._stats(name, container)
        if request.method == "GET" and operation == "logs":
            text = b"SIMULATED log line\n"
            return httpx.Response(200, content=bytes([1, 0, 0, 0]) + len(text).to_bytes(4, "big") + text)
        if request.method == "POST" and operation == "restart":
            container["running"] = True
            container["started_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            if self.on_restart:
                self.on_restart(name)
            return httpx.Response(204)
        if request.method == "POST" and operation == "stop":
            if not container["running"]:
                return httpx.Response(304)  # real Docker: "already stopped"
            container["running"] = False
            if self.on_stop:
                self.on_stop(name)
            return httpx.Response(204)
        if request.method == "POST" and operation == "start":
            if container["running"]:
                return httpx.Response(304)  # real Docker: "already started"
            container["running"] = True
            container["started_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            if self.on_start:
                self.on_start(name)
            return httpx.Response(204)
        return httpx.Response(403, text="Forbidden by the (fake) socket proxy")

    def client(self) -> DockerClient:
        http = httpx.AsyncClient(base_url="http://docker.test", transport=httpx.MockTransport(self))
        return DockerClient(http)


# --- SIMULATED demo-app versions, for the Phase 5 deployment tests -------------


class FakeDemoApps:
    """Pretend demo-app versions answering GET http://127.0.0.1:<port>/health.

    A version answers only while its (fake) container is running, exactly like
    the real one. Its answer depends on the sets below, which a test changes:
      broken     answers 503 (default: v3-broken, like the real SIMULATED FAULT)
      hanging    never answers (to test the verification time limit)
    """

    def __init__(self, docker: FakeDocker):
        from app.deployment.versions import VERSIONS

        self.docker = docker
        self.by_port = {v.port: v for v in VERSIONS.values()}
        self.broken: set[str] = {"v3-broken"}
        self.hanging: set[str] = set()
        self.requests: list[str] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        version = self.by_port.get(request.url.port)
        if version is None:
            raise httpx.ConnectError("nothing listens on that port")
        self.requests.append(version.version)
        container = self.docker.containers.get(version.container) or {}
        if not container.get("running"):
            raise httpx.ConnectError("connection refused (container not running)")
        if version.version in self.hanging:
            await asyncio.sleep(30)
        if version.version in self.broken:
            return httpx.Response(503, json={"status": "failing", "version": version.version,
                                             "error": "SIMULATED FAULT (test)"})
        return httpx.Response(200, json={"status": "ok", "version": version.version})

    def probe(self):
        from app.deployment.health import HealthProbe

        return HealthProbe(httpx.AsyncClient(transport=httpx.MockTransport(self)))

# --- Phase 13: a pretend Grafana Loki ------------------------------------------------


class FakeLoki:
    """A pretend Loki behind httpx.MockTransport. It answers the same HTTP API
    as the real one (GET /ready, /loki/api/v1/query_range, /loki/api/v1/query
    with count_over_time), so the backend's real LokiClient is what is tested.
    Every line in it is MADE UP by a test."""

    def __init__(self):
        self.lines: list[tuple[dict, int, str]] = []  # (labels, ns, line)
        self.down = False  # True = connection refused
        self.slow = False  # True = it never answers in time
        self.requests: list[str] = []

    def add(self, at: datetime, line: str, **labels) -> None:
        self.lines.append((labels, int(at.timestamp() * 1e9), line))

    @staticmethod
    def _matches(selector: str, labels: dict) -> bool:
        for key, op, value in re.findall(r'(\w+)(=~|=)"([^"]*)"', selector):
            have = labels.get(key)
            if op == "=" and have != value:
                return False
            if op == "=~" and (have is None or not re.fullmatch(value, have)):
                return False
        return True

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        if self.down:
            raise httpx.ConnectError("connection refused")
        if self.slow:
            raise httpx.ReadTimeout("timed out")
        path = request.url.path
        if path == "/ready":
            return httpx.Response(200, text="ready\n")
        params = request.url.params
        if path == "/loki/api/v1/query_range":
            start, end = int(params["start"]), int(params["end"])
            limit = int(params.get("limit", 100))
            found = [(l, t, x) for l, t, x in self.lines
                     if self._matches(params["query"], l) and start <= t <= end]
            found.sort(key=lambda r: r[1], reverse=True)
            streams: dict[tuple, list] = {}
            for labels, t, line in found[:limit]:
                streams.setdefault(tuple(sorted(labels.items())), []).append([str(t), line])
            return httpx.Response(200, json={"status": "success", "data": {
                "resultType": "streams",
                "result": [{"stream": dict(k), "values": v} for k, v in streams.items()]}})
        if path == "/loki/api/v1/query":
            query = params["query"]
            inner = re.search(r"count_over_time\((\{.*\})\[(\d+)s\]\)", query)
            selector, seconds = inner.group(1), int(inner.group(2))
            end = int(params["time"])
            start = end - seconds * 1_000_000_000
            counts: dict[str, int] = {}
            for labels, t, _ in self.lines:
                if self._matches(selector, labels) and start < t <= end:
                    counts[labels.get("level")] = counts.get(labels.get("level"), 0) + 1
            return httpx.Response(200, json={"status": "success", "data": {
                "resultType": "vector",
                "result": [{"metric": {"level": k}, "value": [end / 1e9, str(v)]}
                           for k, v in counts.items()]}})
        return httpx.Response(404, text="not found")

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))
