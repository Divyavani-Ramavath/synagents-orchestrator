"""The Deployment Agent (Phase 5): the "deploy" node of the orchestrator graph.

This replaces the Phase 2 "deploy" stub. It only ever deploys the demo app,
and only the versions on the allowlist (app/deployment/versions.py). It can
never touch PostgreSQL, Prometheus, the backend or itself: their containers
are not on that list, and the Docker proxy refuses to create new ones.

How a deployment request reaches this node
------------------------------------------
POST /api/deployments does not deploy anything directly. It starts an
orchestrator run with intent="deploy" and the request in the state. So the
request goes through the same steps as every run:

    monitor -> analyze -> predict -> route -> deploy -> log
    (fresh metrics) (incidents) (risk score)   (this node)

  * If a critical incident or a predicted failure is open, the router sends
    the run to the Remediation Agent instead, and the request is refused with
    the router's reason: a problem that is happening beats a new release.
  * Otherwise this node runs the pre-deployment checks against the state the
    orchestrator has JUST measured (including this run's risk score), and
    either refuses in plain English or saves a request and starts its
    approval workflow (app/deployment/workflow.py).

Like the Remediation Agent, it never waits for a human: the workflow pauses on
its own, so this run still finishes in moments.

The manual Rollback button does NOT come through here: a rollback is the fix
for a bad release, so it must work even while that release has opened a
critical incident (which would route the run away from this node).
"""

import logging
from typing import Any

from ..deployment.service import DeploymentService

log = logging.getLogger(__name__)


def risk_from(prediction: dict | None) -> tuple[float | None, str]:
    """This run's overall risk score, and a short sentence about it."""
    if not prediction:
        return None, "Monitoring gave no readings this run, so nothing could be scored."
    overall = prediction.get("overall") or {}
    if overall.get("risk") is None:
        return None, "The Predictive Agent produced no overall score this run."
    worst = overall.get("worst_metric")
    return float(overall["risk"]), (f"Highest: {worst}." if worst else "")


class DeploymentAgent:
    name = "deploy"
    phase = 5

    def __init__(self, service: DeploymentService):
        self.service = service

    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        """A LangGraph node. Never raises: a failure becomes a note in the run."""
        try:
            return await self._run(state)
        except Exception as exc:
            log.exception("Deployment agent failed")
            message = getattr(exc, "message", f"{type(exc).__name__}: {exc}")
            result = {"requested": True, "accepted": False, "error": message,
                      "reasons": [f"The Deployment Agent failed: {message}"], "checks": []}
            return {
                "path": [self.name],
                "deployment": result,
                "agent_calls": [{"agent_name": self.name, "action": "request deployment",
                                 "status": "failed", "details": {"error": message}}],
                "notes": [{"level": "error", "source": self.name,
                           "message": f"Deployment agent failed: {message}"}],
            }

    async def _run(self, state: dict[str, Any]) -> dict[str, Any]:
        request = state.get("deploy_request")
        if not request:
            # A manual run with intent "deploy" but no version chosen.
            message = ("Deployment agent called with no version to deploy. Pick one on the "
                       "Deployments page.")
            return {
                "path": [self.name],
                "deployment": {"requested": False, "message": message},
                "agent_calls": [{"agent_name": self.name, "action": "check for requests",
                                 "status": "completed", "details": {"requested": False}}],
                "notes": [{"level": "info", "source": self.name, "message": message}],
            }

        risk, risk_reason = risk_from(state.get("prediction"))
        result = await self.service.request(
            "deploy", request["version"], request["requested_by"], request.get("reason", ""),
            risk=risk, risk_reason=risk_reason)
        result = {"requested": True, **result}

        if result["accepted"]:
            row = result["deployment"]
            message = (f"Deployment #{row['id']} requested: {row['from_version'] or 'nothing'} -> "
                       f"{row['to_version']}. All {len(result['checks'])} pre-checks passed; "
                       "awaiting approval.")
            note = {"level": "warning", "source": self.name, "message": message,
                    "details": {"deployment_id": row["id"]}}
        else:
            message = (f"Deployment of {request['version']} refused: "
                       + " ".join(result["reasons"]))
            note = {"level": "warning", "source": self.name, "message": message}
        details = {k: v for k, v in result.items() if k != "deployment"}
        if result["accepted"]:
            details["deployment_id"] = result["deployment"]["id"]
        return {
            "path": [self.name],
            "deployment": result,
            "agent_calls": [{"agent_name": self.name, "action": "request deployment",
                             "status": "completed", "details": details}],
            "notes": [note],
        }
