"""Placeholder agents for the phases that are not built yet.

NOT IMPLEMENTED. These do no real work. When the orchestrator routes to one,
it only records that it was called. The record is saved to the agent_actions
table with status "not_implemented", so the dashboard cannot mistake it for a
real action (for example, the reporting stub does NOT write any report).

To build a phase later: replace the matching instance below with a real agent
that has the same `run(state)` method. The graph does not change.

Phase 3 did exactly that: the "predict" stub that used to be in this file was
replaced by the real agent in predictive_agent.py. Phase 4 did it again: the
"remediate" stub became the real agent in remediation_agent.py, and Phase 5
turned the "deploy" stub into the real agent in deployment_agent.py.
"""

from typing import Any


class StubAgent:
    def __init__(self, name: str, phase: int, purpose: str):
        self.name = name
        self.phase = phase
        self.purpose = purpose

    @property
    def label(self) -> str:
        return f"Not implemented - Phase {self.phase}"

    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        """A LangGraph node: receives the shared state, returns the changes."""
        # The work the orchestrator wanted done; it is recorded, not performed.
        requested = state.get("pending_actions", [])
        return {
            "path": [self.name],
            "agent_calls": [
                {
                    "agent_name": self.name,
                    "action": "called (stub)",
                    "status": "not_implemented",
                    "details": {
                        "note": self.label,
                        "purpose": self.purpose,
                        "requested_actions": requested,
                    },
                }
            ],
            "notes": [
                {
                    "level": "info",
                    "source": self.name,
                    "message": f"{self.name} agent called. {self.label}; nothing was done.",
                }
            ],
        }


# "predict" (Phase 3), "remediate" (Phase 4) and "deploy" (Phase 5) are no
# longer here: they are real agents now, in predictive_agent.py,
# remediation_agent.py and deployment_agent.py.
reporting = StubAgent("report", 6, "Summarise activity into reports.")

STUBS = {agent.name: agent for agent in (reporting,)}
