"""A very small Docker Engine API client.

It talks ONLY to the socket proxy (docker-compose.yml, service "socket-proxy"),
which is the one container that can see the real Docker socket. The proxy
itself refuses every API call except the few we enabled:

    CONTAINERS=1      read container details   GET  /containers/{name}/json
    ALLOW_LOGS=1      read container logs      GET  /containers/{name}/logs
    ALLOW_RESTARTS=1  restart                  POST /containers/{name}/restart
    ALLOW_STOP=1      stop                     POST /containers/{name}/stop
    ALLOW_START=1     start (Phase 5)          POST /containers/{name}/start
    IMAGES=1          read image details       GET  /images/{tag}/json
                      (Phase 5; read-only, because POST stays 0)
    CONTAINERS=1      also: list containers    GET  /containers/json
                      and read usage           GET  /containers/{name}/stats
                      (Phase 10 resource advice; both read-only, no new permission)
    POST=0            everything else that changes something: create, exec,
                      delete, pull, build ... all refused with HTTP 403

So even a bug in this backend cannot start a shell in a container or create a
new one: the proxy would refuse. The backend's own allowlists (actions.py for
remediation, deployment/versions.py for deployments) are a second,
independent wall in front of this one.

Docker API reference: https://docs.docker.com/reference/api/engine/
"""

import json
import re

import httpx

# A container name as Docker allows it. Checking it stops a "name" such as
# "../../images/create" from turning into a different API path.
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# An image reference with an explicit tag, e.g. "synagents-demo-app:v2".
IMAGE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}:[A-Za-z0-9_.-]{1,64}$")


class DockerError(Exception):
    """Same code / message / hint shape as the other errors in this project."""

    code = "docker_error"

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message, self.hint = message, hint

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


class DockerUnavailable(DockerError):
    code = "docker_unavailable"


class TargetNotFound(DockerError):
    code = "target_not_found"


class ProxyRefused(DockerError):
    code = "proxy_refused"


class DockerClient:
    def __init__(self, http: httpx.AsyncClient):
        # Passed in so the tests can replace the network with a fake Docker.
        self._http = http

    @property
    def address(self) -> str:
        return str(self._http.base_url)

    async def _call(self, method: str, path: str, name: str, *, kind: str = "container",
                    **params) -> httpx.Response:
        pattern = IMAGE_PATTERN if kind == "image" else NAME_PATTERN
        if not pattern.match(name):
            raise TargetNotFound(f"'{name}' is not a valid {kind} name.")
        try:
            response = await self._http.request(method, path.format(name=name), params=params)
        except httpx.TimeoutException as exc:
            raise DockerUnavailable(
                f"Docker did not answer in time (socket proxy at {self.address}).",
                "Check Docker Desktop is running: docker compose ps",
            ) from exc
        except httpx.RequestError as exc:
            raise DockerUnavailable(
                f"Cannot reach Docker through the socket proxy at {self.address}.",
                "Start Docker Desktop, then: docker compose up -d (and see: docker compose ps socket-proxy)",
            ) from exc
        if response.status_code == 404:
            if kind == "image":
                raise TargetNotFound(f"There is no local image called '{name}'.",
                                     "Build the demo images with: docker compose up -d --build")
            raise TargetNotFound(f"There is no container called '{name}'.",
                                 "List containers with: docker ps -a")
        if response.status_code == 403:
            raise ProxyRefused(
                f"The socket proxy refused {method} {path.format(name=name)}.",
                "That API call is not enabled in docker-compose.yml, on purpose.",
            )
        if response.status_code >= 400:
            raise DockerError(
                f"Docker answered HTTP {response.status_code}: {response.text[:200]}"
            )
        return response

    async def inspect(self, name: str) -> dict:
        """Full details of one container: state, labels, image, start time."""
        return (await self._call("GET", "/containers/{name}/json", name)).json()

    async def restart(self, name: str, grace_seconds: int = 10) -> None:
        """Ask the app to stop (SIGTERM), wait up to `grace_seconds`, then start it again."""
        await self._call("POST", "/containers/{name}/restart", name, t=grace_seconds)

    async def stop(self, name: str, grace_seconds: int = 10) -> None:
        # Docker answers 304 when it is already stopped; that is not an error.
        await self._call("POST", "/containers/{name}/stop", name, t=grace_seconds)

    async def start(self, name: str) -> None:
        """Start an existing (created or stopped) container. 304 = already running."""
        await self._call("POST", "/containers/{name}/start", name)

    async def image(self, tag: str) -> dict:
        """Details of one LOCAL image (its Id). Read-only: nothing is pulled."""
        return (await self._call("GET", "/images/{name}/json", tag, kind="image")).json()

    async def list_project(self, project: str) -> list[dict]:
        """Phase 10: every container of one Compose project, running or not.

        Read-only (GET /containers/json), filtered by Docker itself to the
        project's label, so other containers on this computer are never listed.
        """
        filters = json.dumps({"label": [f"com.docker.compose.project={project}"]})
        response = await self._call("GET", "/containers/json", project, all=1, filters=filters)
        return response.json()

    async def stats(self, name: str) -> dict:
        """Phase 10: one reading of CPU and memory use (read-only).

        stream=false: Docker takes two readings about a second apart, so the
        answer has both cpu_stats and precpu_stats and CPU use can be worked out.
        """
        return (await self._call("GET", "/containers/{name}/stats", name, stream="false")).json()

    async def logs(self, name: str, tail: int = 30) -> str:
        response = await self._call(
            "GET", "/containers/{name}/logs", name, stdout=1, stderr=1, tail=tail, timestamps=1
        )
        return decode_log_stream(response.content)


def decode_log_stream(raw: bytes) -> str:
    """Docker sends logs in frames: an 8-byte header, then the text.

    Header = [stream (1=stdout, 2=stderr), 0, 0, 0, length as 4 bytes]. A
    container started with a TTY sends plain text instead, with no headers.
    """
    if not raw or raw[0] not in (0, 1, 2) or len(raw) < 8:
        return raw.decode("utf-8", errors="replace")
    out, i = [], 0
    while i + 8 <= len(raw):
        size = int.from_bytes(raw[i + 4:i + 8], "big")
        out.append(raw[i + 8:i + 8 + size])
        i += 8 + size
    return b"".join(out).decode("utf-8", errors="replace")
