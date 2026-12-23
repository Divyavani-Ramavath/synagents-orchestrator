"""The pre-deployment checks. Pure: no Docker, no database, so easy to test.

The service first GATHERS the facts (Docker, the database, the latest risk
score) into a Facts object, then this module JUDGES them. Every check gives a
plain-English sentence, whether it passed or not, so a blocked request always
says exactly why.

  check                       deploy  rollback
  version is allowlisted        yes     yes   (rollback: a previous version exists)
  Docker is reachable           yes     yes
  image exists locally          yes     yes
  container is ready            yes     yes   (made from the current image, labels OK)
  at most one version running   yes     yes
  not already the live version  yes     yes
  Phase 4 container is gone     yes     yes   (it would hold port 8088)
  no other deployment           yes     yes
  no remediation on the app     yes     yes
  no open critical incident     yes     NO    a rollback is HOW you fix one
  predicted risk below limit    yes     NO    same reason
"""

from dataclasses import dataclass, field
from typing import Any

from .versions import DEPLOYABLE_LABEL, VERSION_LABEL, VERSIONS, Version, by_container


@dataclass
class Facts:
    kind: str  # "deploy" | "rollback"
    target: Version | None  # None = not on the allowlist (or nothing to roll back to)
    no_target_reason: str = ""  # said when target is None
    docker_error: dict | None = None  # {"message", "hint"} when Docker cannot be reached
    image_error: str | None = None  # why the image could not be found
    image_id: str | None = None
    # True when the target's container was made from an image whose CONTENT
    # differs from the image the tag points at now (see DeploymentService.gather).
    image_stale: bool = False
    # container name -> {"exists", "running", "image_id", "labels", "status"}
    containers: dict[str, dict] = field(default_factory=dict)
    legacy_running: bool = False
    open_incidents: list[dict] = field(default_factory=list)
    active_deployment: dict | None = None
    remediation: list[dict] = field(default_factory=list)
    risk: float | None = None  # overall predicted risk 0-100; None = unknown
    risk_reason: str = ""


def running_versions(containers: dict[str, dict]) -> list[str]:
    """Versions whose container is running right now, as Docker reports it."""
    out = []
    for name, info in containers.items():
        version = by_container(name)
        if version and info.get("running"):
            out.append(version.version)
    return sorted(out)


def live_version(containers: dict[str, dict]) -> str | None:
    """The version that is serving now: exactly one running container, else None."""
    running = running_versions(containers)
    return running[0] if len(running) == 1 else None


def _check(name: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"check": name, "passed": passed, "detail": detail}


def run_prechecks(facts: Facts, max_risk: float) -> list[dict[str, Any]]:
    """Every check, passed or failed, in the order of the table above."""
    checks: list[dict[str, Any]] = []
    target = facts.target
    if target is None:
        allowed = ", ".join(VERSIONS)
        return [_check("version is allowed", False,
                       facts.no_target_reason or f"That version is not allowed. Allowed: {allowed}.")]
    checks.append(_check("version is allowed", True,
                         f"{target.version} ({target.image}) is on the allowlist."))

    # --- Docker: the image and the containers ------------------------------------
    if facts.docker_error:
        checks.append(_check("Docker is reachable", False,
                             f"{facts.docker_error['message']} {facts.docker_error.get('hint', '')}"
                             .strip()))
    else:
        checks.append(_check("Docker is reachable", True, "The socket proxy answered."))
        checks.extend(_docker_checks(facts, target))

    # --- the database: other work on the same app ----------------------------------
    active = facts.active_deployment
    checks.append(_check(
        "no other deployment in progress", active is None,
        "None." if active is None else
        f"Deployment #{active['id']} ({active['from_version'] or 'nothing'} -> "
        f"{active['to_version']}) is {active['status']}. Only one deployment at a time."))

    busy = facts.remediation
    checks.append(_check(
        "no remediation on the demo app", not busy,
        "None." if not busy else
        "; ".join(f"Remediation #{r['id']} ({r['action']} on {r['target']}) is {r['status']}"
                  for r in busy) + ". Decide or finish it first, so two agents never act on "
                                   "the same container at once."))

    if facts.kind == "rollback":
        checks.append(_check("incidents and risk", True,
                             "Not checked for a rollback: going back to the previous version "
                             "is how an incident caused by a release is fixed."))
        return checks

    # --- the system's health: real incidents and the predicted risk ------------------
    # A failed deployment's own incident (metric "deployment") does not block:
    # deploying a version that works is exactly how that incident is fixed.
    critical = [i for i in facts.open_incidents
                if i["severity"] == "critical" and i["metric"] != "deployment"]
    checks.append(_check(
        "no open critical incident", not critical,
        "None." if not critical else
        "Open: " + "; ".join(
            f"#{i['id']} {i['metric']}{' (' + i['target'] + ')' if i.get('target') else ''} "
            f"at {i['value']:.1f}%" for i in critical)
        + ". Deploying now would make it harder to tell what broke."))

    if facts.risk is None:
        checks.append(_check("predicted risk below the limit", False,
                             "There is no current risk score, so the risk is unknown. "
                             + (facts.risk_reason or "Wait for the next orchestrator run.")))
    else:
        ok = facts.risk < max_risk
        checks.append(_check(
            "predicted risk below the limit", ok,
            f"Risk {facts.risk:.0f}/100 is {'below' if ok else 'at or above'} the limit "
            f"{max_risk:.0f} (DEPLOY_MAX_RISK). {facts.risk_reason}".strip()))
    return checks


def _docker_checks(facts: Facts, target: Version) -> list[dict[str, Any]]:
    checks = []
    if facts.image_error:
        checks.append(_check("image exists", False, facts.image_error))
    else:
        checks.append(_check("image exists", True, f"{target.image} is built locally."))

    info = facts.containers.get(target.container) or {}
    labels = info.get("labels") or {}
    if not info.get("exists"):
        problem = (f"Its container {target.container} does not exist. Create it with: "
                   "docker compose up -d (the backend then stops the versions that are not live)")
    elif labels.get(DEPLOYABLE_LABEL) != "true" or labels.get(VERSION_LABEL) != target.version:
        problem = (f"{target.container} is not labelled {DEPLOYABLE_LABEL}=true and "
                   f"{VERSION_LABEL}={target.version}, so it is not trusted.")
    elif facts.image_stale:
        problem = (f"{target.container} was made from an OLDER build of {target.image}. "
                   f"Recreate it: docker compose up -d --build --force-recreate "
                   f"demo-{target.version}")
    else:
        problem = None
    checks.append(_check("container is ready", problem is None,
                         problem or f"{target.container} exists, labelled, from the current image."))

    running = running_versions(facts.containers)
    checks.append(_check(
        "at most one version running", len(running) <= 1,
        f"Running now: {', '.join(running) or 'none'}." if len(running) <= 1 else
        f"{len(running)} versions are running ({', '.join(running)}), so it is unclear which is "
        "live. The backend stops the ones no deployment made live within about 10 seconds "
        "(or stop them by hand: docker stop <name>); then try again."))

    live = live_version(facts.containers)
    checks.append(_check("not already live", live != target.version,
                         f"{target.version} is already the live version." if live == target.version
                         else f"Live now: {live or 'nothing'}."))

    checks.append(_check(
        "Phase 4 demo container is gone", not facts.legacy_running,
        "The old container synagents-demo-app is still running and holds port 8088. "
        "Remove it once: docker compose up -d --remove-orphans" if facts.legacy_running
        else "Not running."))
    return checks
