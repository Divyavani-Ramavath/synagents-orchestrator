"""The ALLOWLIST of versions: the only things the Deployment Agent can deploy.

Each version is a Docker image built locally from demo/app/, and has its own
container, which Docker Compose creates STOPPED (profile "demo"). Deploying a
version means: start its container, check it, then stop the old one.

Why one pre-made container per version, instead of creating a new container
from the image? Creating containers would need POST=1 on the socket proxy,
and then a bug in the backend could create ANY container - for example a
privileged one with the whole disk mounted. With pre-made containers the proxy
only has to allow start / stop / restart, so the worst a bug can do is start or
stop one of these demo containers.

A request for anything not in VERSIONS is refused before any Docker call. The
name of the container and the image tag come from here, never from the request.
"""

from dataclasses import dataclass

from .. import config

APP = "demo-app"  # the one application the Deployment Agent may deploy

# Labels docker-compose.yml puts on each version container. Before starting
# one, the agent checks that its labels say what this file says.
DEPLOYABLE_LABEL = "synagents.deployable"
VERSION_LABEL = "synagents.version"

# Container names start with the Compose project name ("synagents" by default).
PREFIX = config.CONTAINER_PREFIX

# The Phase 4 container. If it still exists it holds port 8088, which v1 needs.
LEGACY_CONTAINER = f"{PREFIX}-demo-app"


@dataclass(frozen=True)
class Version:
    version: str  # what a human picks, e.g. "v2"
    image: str  # the exact local image tag
    container: str  # the pre-made container for this version
    port: int  # host port on 127.0.0.1, where /health is checked
    description: str
    simulated_fault: bool = False  # True = broken ON PURPOSE, for the rollback demo

    @property
    def health_url(self) -> str:
        if config.DEMO_HEALTH_VIA_NETWORK:
            # In Docker: the container's own port, by name, on the shared network.
            return f"http://{self.container}:8080/health"
        return f"http://127.0.0.1:{self.port}/health"

    @property
    def url(self) -> str:
        return f"http://localhost:{self.port}/"

    def to_dict(self) -> dict:
        return {"version": self.version, "image": self.image, "container": self.container,
                "port": self.port, "url": self.url, "description": self.description,
                "simulated_fault": self.simulated_fault}


VERSIONS: dict[str, Version] = {
    v.version: v
    for v in (
        Version("v1", f"{PREFIX}-demo-app:v1", f"{PREFIX}-demo-v1", config.DEMO_APP_PORT,
                "Stable release."),
        Version("v2", f"{PREFIX}-demo-app:v2", f"{PREFIX}-demo-v2", config.DEMO_V2_PORT,
                "Healthy update: a new status page and a /version endpoint."),
        Version("v3-broken", f"{PREFIX}-demo-app:v3-broken", f"{PREFIX}-demo-v3-broken",
                config.DEMO_V3_PORT,
                "SIMULATED FAULT: built broken on purpose. Its /health answers 503, "
                "so the agent must roll it back.",
                simulated_fault=True),
    )
}

# Every container the Deployment Agent may start or stop. Nothing else.
DEMO_CONTAINERS = frozenset(v.container for v in VERSIONS.values())


def get(version: str) -> Version | None:
    return VERSIONS.get(version)


def by_container(name: str) -> Version | None:
    return next((v for v in VERSIONS.values() if v.container == name), None)
