"""The pre-deployment checks and the health probe, on their own.

run_prechecks() is a pure function, so these tests build its input by hand:
no Docker, no database. SIMULATED DATA throughout.
"""

import asyncio

import httpx

from app.deployment.checks import Facts, live_version, run_prechecks
from app.deployment.health import HealthProbe
from app.deployment.versions import VERSIONS

V1, V2 = VERSIONS["v1"], VERSIONS["v2"]


def container(version: str, running: bool, image_id: str | None = None) -> dict:
    return {"exists": True, "running": running, "image_id": image_id or f"sha256:{version}",
            "labels": {"synagents.deployable": "true", "synagents.version": version}}


def facts(**overrides) -> Facts:
    base = dict(kind="deploy", target=V2, image_id="sha256:v2", risk=10.0,
                containers={V1.container: container("v1", True),
                            V2.container: container("v2", False)})
    return Facts(**{**base, **overrides})


def failed(checks: list[dict]) -> dict[str, str]:
    return {c["check"]: c["detail"] for c in checks if not c["passed"]}


def test_all_checks_pass_for_a_normal_deployment():
    checks = run_prechecks(facts(), max_risk=60)
    assert failed(checks) == {}
    assert len(checks) == 11  # every check is listed, passed ones included


def test_a_container_from_an_older_build_is_not_ready():
    """The service decides whether the CONTENT differs (Phase 7); the check judges it."""
    problems = failed(run_prechecks(facts(image_stale=True), 60))
    assert "OLDER build" in problems["container is ready"]
    assert "--force-recreate demo-v2" in problems["container is ready"]


def test_a_different_image_id_alone_is_not_an_older_build():
    """Ids differ after every rebuild on Docker Desktop; only content counts."""
    checks = run_prechecks(facts(image_id="sha256:rebuilt", image_stale=False), 60)
    assert failed(checks) == {}


def test_risk_exactly_at_the_limit_is_blocked():
    assert "at or above the limit 60" in failed(run_prechecks(facts(risk=60.0), 60))[
        "predicted risk below the limit"]


def test_unknown_risk_is_blocked_not_assumed_safe():
    assert "risk is unknown" in failed(run_prechecks(facts(risk=None), 60))[
        "predicted risk below the limit"]


def test_two_running_versions_block_and_say_what_to_do():
    two = {V1.container: container("v1", True), V2.container: container("v2", True)}
    problems = failed(run_prechecks(facts(containers=two), 60))
    assert "2 versions are running (v1, v2)" in problems["at most one version running"]
    assert "docker stop" in problems["at most one version running"]


def test_a_container_with_wrong_labels_is_not_trusted():
    bad = container("v2", False)
    bad["labels"]["synagents.version"] = "v9"
    problems = failed(run_prechecks(facts(containers={V2.container: bad}), 60))
    assert "not trusted" in problems["container is ready"]


def test_a_failed_deployment_incident_does_not_block_a_fix():
    incident = {"id": 1, "severity": "critical", "metric": "deployment", "value": 0.0,
                "target": V1.container}
    assert failed(run_prechecks(facts(open_incidents=[incident]), 60)) == {}


def test_rollback_skips_incident_and_risk_checks():
    incident = {"id": 1, "severity": "critical", "metric": "cpu", "value": 99.0, "target": None}
    checks = run_prechecks(facts(kind="rollback", risk=None, open_incidents=[incident]), 60)
    assert failed(checks) == {}
    assert any("Not checked for a rollback" in c["detail"] for c in checks)


def test_docker_down_still_reports_the_other_reasons():
    busy = {"id": 4, "from_version": "v1", "to_version": "v2", "status": "verifying"}
    problems = failed(run_prechecks(
        facts(docker_error={"message": "Cannot reach Docker.", "hint": "Start it."},
              active_deployment=busy), 60))
    assert problems["Docker is reachable"] == "Cannot reach Docker. Start it."
    assert "Deployment #4 (v1 -> v2) is verifying" in problems["no other deployment in progress"]


def test_live_version_needs_exactly_one_running():
    assert live_version({V1.container: container("v1", True)}) == "v1"
    assert live_version({V1.container: container("v1", False)}) is None
    assert live_version({V1.container: container("v1", True),
                         V2.container: container("v2", True)}) is None


# --- the health probe ----------------------------------------------------------


def probe(handler) -> HealthProbe:
    return HealthProbe(httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def check(handler, version=V2) -> dict:
    return asyncio.run(probe(handler).check(version))


def test_health_passes_only_for_200_ok_and_the_right_version():
    good = check(lambda r: httpx.Response(200, json={"status": "ok", "version": "v2"}))
    assert good["passed"] is True and good["url"] == "http://127.0.0.1:8089/health"


def test_health_fails_on_an_error_status():
    result = check(lambda r: httpx.Response(503, json={"status": "failing", "version": "v2",
                                                       "error": "SIMULATED FAULT"}))
    assert result["passed"] is False and result["detail"] == "HTTP 503: SIMULATED FAULT"


def test_health_fails_when_it_is_the_wrong_version():
    result = check(lambda r: httpx.Response(200, json={"status": "ok", "version": "v1"}))
    assert result["passed"] is False and "not 'v2'" in result["detail"]


def test_health_fails_when_nothing_answers():
    def refuse(request):
        raise httpx.ConnectError("refused")

    result = check(refuse)
    assert result["passed"] is False and "http_status" not in result


def test_health_fails_on_a_body_that_is_not_json():
    result = check(lambda r: httpx.Response(200, text="<html>ok</html>"))
    assert result["passed"] is False and "not JSON" in result["detail"]
