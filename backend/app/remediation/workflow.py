"""The approval workflow: ONE small LangGraph per proposed action.

        START
          |
    await_approval    read-only action -> approved automatically
          |           disruptive action -> interrupt(): the workflow PAUSES here
          |           and its state is saved in PostgreSQL until a human decides
          |  (approved?)
       execute        compare-and-set approved -> running, then run the action
          |           with a timeout
          |  (it ran?)
        verify        wait, re-read the metric from Prometheus, and only then
          |           decide succeeded / failed (and resolve the incident)
         END

Why a separate graph and not a node of the main orchestrator graph: the main
graph runs every 15 seconds and must never wait for a human. Each action gets
its own workflow "thread" (thread_id = "remediation-<id>"), so any number of
approvals can be paused while monitoring carries on.

The database row, not the resume value, decides what happens. On resume,
LangGraph runs await_approval again from the top; it re-reads the row and
only goes on if the row says "approved". A rejected or expired action can
therefore never run, whatever value the workflow is resumed with.
"""

from typing import Any, Protocol, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt


class WorkflowState(TypedDict, total=False):
    action_id: int
    decision: str  # the row's status after the approval step
    outcome: str  # executed | dry_run | failed | skipped


class Runtime(Protocol):
    """What the nodes need. RemediationService provides it."""

    async def load(self, action_id: int) -> dict | None: ...
    async def auto_approve(self, action_id: int) -> str: ...
    async def execute(self, action_id: int) -> str: ...
    async def verify(self, action_id: int) -> None: ...


def build_workflow(rt: Runtime, checkpointer: BaseCheckpointSaver):
    async def await_approval(state: WorkflowState) -> dict[str, Any]:
        action_id = state["action_id"]
        action = await rt.load(action_id)
        if action is None:
            return {"decision": "missing"}
        if action["status"] == "proposed" and action["read_only"]:
            # Read-only: nothing can break, so no human is needed (recorded as such).
            return {"decision": await rt.auto_approve(action_id)}
        if action["status"] == "proposed":
            # PAUSE. Everything up to here is saved by the checkpointer; the
            # API resumes this thread after a human approves or rejects.
            interrupt({"action_id": action_id, "action": action["action"],
                       "target": action["target"], "risk": action["risk"],
                       "expires_at": action["expires_at"]})
            action = await rt.load(action_id)  # resumed: read the decision from the DB
        return {"decision": action["status"]}

    async def execute(state: WorkflowState) -> dict[str, Any]:
        return {"outcome": await rt.execute(state["action_id"])}

    async def verify(state: WorkflowState) -> dict[str, Any]:
        await rt.verify(state["action_id"])
        return {}

    graph = StateGraph(WorkflowState)
    graph.add_node("await_approval", await_approval)
    graph.add_node("execute", execute)
    graph.add_node("verify", verify)
    graph.add_edge(START, "await_approval")
    # "running" only happens when resuming after a backend restart; execute()
    # then decides safely whether to carry on or to fail the action.
    graph.add_conditional_edges(
        "await_approval",
        lambda s: "execute" if s["decision"] in ("approved", "running") else END,
        ["execute", END],
    )
    graph.add_conditional_edges(
        "execute", lambda s: "verify" if s["outcome"] == "executed" else END, ["verify", END]
    )
    graph.add_edge("verify", END)
    return graph.compile(checkpointer=checkpointer)
