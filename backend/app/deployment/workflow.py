"""The deployment workflow: ONE small LangGraph per deployment request.

          START
            |
      await_approval    interrupt(): the workflow PAUSES here, and its state
            |           is saved in PostgreSQL until a human approves, rejects,
            |           or the request expires
            |  approved?
         deploy         start the new version's container (the old one keeps
            |           running and serving)
            |  started?           \\ could not start
         verify         /health several times in a row, Docker state, real
            |           Prometheus metrics - all within a time limit
            |  passed?            \\ any check failed, or timed out
           END            rollback   start/keep the previous version, stop the new
         (succeeded)        |        one, and check the previous one's health too
                           END       (rolled_back, or failed + a critical incident)

This is the same pattern as the Phase 4 remediation workflow (approval is a
separate graph, so the main orchestrator graph never waits for a human), with
one extra branch: rollback.

How it stays safe after a backend restart
-----------------------------------------
Every node starts by reading the deployment's row and, where it moves the
status forward, does so with a compare-and-set. So each node can tell whether
it is running for the first time or being RE-RUN after the backend died in the
middle of it:

  deploy  finds "deploying" (not "approved")  -> it died while starting: roll back
  verify  finds "verifying" (not "deploying") -> it died while checking: roll back
  rollback finds "rolling_back"               -> it died while rolling back: finish it

A new version that was never fully verified is therefore never left live.
Rolling back is safe to repeat: starting a running container, or stopping a
stopped one, changes nothing.
"""

from typing import Any, Protocol, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

# Statuses that mean "deployment work had started". Seeing one at the
# approval step means the saved workflow state was lost (or never existed),
# so the only safe move is to roll back.
IN_FLIGHT = ("deploying", "verifying", "rolling_back")


class WorkflowState(TypedDict, total=False):
    deployment_id: int
    decision: str  # the row's status after the approval step
    outcome: str  # deploy: started | failed | skipped; verify: passed | failed | skipped
    rollback_reason: str  # why the rollback node runs, in plain words


class Runtime(Protocol):
    """What the nodes need. DeploymentService provides it."""

    async def load(self, deployment_id: int) -> dict | None: ...
    async def deploy(self, deployment_id: int) -> tuple[str, str]: ...
    async def verify(self, deployment_id: int) -> tuple[str, str]: ...
    async def rollback(self, deployment_id: int, reason: str | None) -> None: ...


def build_workflow(rt: Runtime, checkpointer: BaseCheckpointSaver):
    async def await_approval(state: WorkflowState) -> dict[str, Any]:
        deployment_id = state["deployment_id"]
        row = await rt.load(deployment_id)
        if row is None:
            return {"decision": "missing"}
        if row["status"] == "requested":
            # PAUSE. The API resumes this thread after a human decides.
            interrupt({"deployment_id": deployment_id, "kind": row["kind"],
                       "from_version": row["from_version"], "to_version": row["to_version"],
                       "expires_at": row["expires_at"]})
            row = await rt.load(deployment_id)  # resumed: the decision is in the DB
        return {"decision": row["status"]}

    async def deploy(state: WorkflowState) -> dict[str, Any]:
        outcome, reason = await rt.deploy(state["deployment_id"])
        return {"outcome": outcome, "rollback_reason": reason}

    async def verify(state: WorkflowState) -> dict[str, Any]:
        outcome, reason = await rt.verify(state["deployment_id"])
        return {"outcome": outcome, "rollback_reason": reason}

    async def rollback(state: WorkflowState) -> dict[str, Any]:
        await rt.rollback(state["deployment_id"], state.get("rollback_reason"))
        return {}

    def after_approval(state: WorkflowState) -> str:
        if state["decision"] == "approved":
            return "deploy"
        if state["decision"] in IN_FLIGHT:
            return "rollback"  # see "How it stays safe after a backend restart"
        return END  # rejected, expired, finished or missing: never deploy

    graph = StateGraph(WorkflowState)
    graph.add_node("await_approval", await_approval)
    graph.add_node("deploy", deploy)
    graph.add_node("verify", verify)
    graph.add_node("rollback", rollback)
    graph.add_edge(START, "await_approval")
    graph.add_conditional_edges("await_approval", after_approval, ["deploy", "rollback", END])
    graph.add_conditional_edges(
        "deploy",
        lambda s: {"started": "verify", "failed": "rollback"}.get(s["outcome"], END),
        ["verify", "rollback", END],
    )
    graph.add_conditional_edges(
        "verify",
        lambda s: "rollback" if s["outcome"] == "failed" else END,
        ["rollback", END],
    )
    graph.add_edge("rollback", END)
    return graph.compile(checkpointer=checkpointer)
