"""Phase 11: the messages the agents hand their work over with.

LangGraph still decides the ORDER (monitor -> analyze -> predict -> route ->
agent -> log). What moves between the steps is now a message: each node posts
messages for the next agent, and the next agent builds its input FROM those
messages, not from the rest of the shared state.

    monitoring  -> predictive    readings_ready     the metrics Predictive scores
    monitoring  -> orchestrator  readings_ready     the metrics "analyze" checks
    predictive  -> remediation   failure_predicted  one per open predicted failure
    orchestrator-> remediation   work_order         one per open incident, and one
                                                    with the containers measured
    remediation -> orchestrator  decision           a reply to each of those
    orchestrator-> deployment    work_order         the deployment request
    deployment  -> orchestrator  deploy_decision    accepted or refused, and why
    orchestrator-> reporting     work_order         "make the reports that are due"
    remediation -> reporting     fix_finished       written by the remediation
                                                    service when an action ends
    reporting   -> remediation   report_made / noted  its reply to fix_finished

A message only INFORMS planning. No code reads a message to approve, run or
skip an action: approving still needs a person with the approver token. A
message that claims to be an approval is read by nobody.

Messages live in the run's state until the "log" node saves them (all of
them, or, for a calm scheduled run, one summary: see keep_full()).
"""

import uuid
from datetime import datetime, timezone
from typing import Any

# Names used as sender/receiver. The orchestrator itself is one of them.
AGENTS = ("monitoring", "predictive", "remediation", "deployment", "reporting", "orchestrator")

# A fix_finished message's reply_to points at the decision that proposed the
# action. Both ids are made from the action id, so neither side has to look
# the other up (the action may finish before its run has been saved).
_NAMESPACE = uuid.UUID("5b0f6a52-9d1e-4c39-8a43-0b7a3c1d2e11")


def decision_id(action_id: int) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"decision:{action_id}"))


def conversation_for(source: str, incident_id: int | None, run_id: str) -> str:
    """'incident:12' or 'predicted:4'; a brand-new, unsaved one belongs to its run."""
    if incident_id is None:
        return f"run:{run_id}"
    return f"{'incident' if source == 'incident' else 'predicted'}:{incident_id}"


def make(sender: str, receiver: str, kind: str, text: str, *, run_id: str | None,
         conversation: str, data: dict[str, Any] | None = None,
         reply_to: str | None = None, message_id: str | None = None,
         important: bool = False) -> dict[str, Any]:
    """One message, ready to put in state["messages"] or to save.

    `important` marks a message worth keeping even in a scheduled run (see
    keep_full()). It is not saved.
    """
    if sender not in AGENTS or receiver not in AGENTS:
        raise ValueError(f"unknown agent in message {sender} -> {receiver}")
    return {
        "message_id": message_id or str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id, "conversation_id": conversation, "sender": sender,
        "receiver": receiver, "type": kind, "text": text[:500], "data": data or {},
        "reply_to": reply_to, "important": important,
    }


def inbox(state: dict[str, Any], receiver: str, kind: str) -> list[dict[str, Any]]:
    """This run's messages to `receiver` of type `kind`, in the order they were sent."""
    return [m for m in state.get("messages", [])
            if m["receiver"] == receiver and m["type"] == kind]


def first(state: dict[str, Any], receiver: str, kind: str) -> dict[str, Any] | None:
    found = inbox(state, receiver, kind)
    return found[0] if found else None


def keep_full(state: dict[str, Any], saved: dict[str, int]) -> bool:
    """Store every message of this run, or only a summary?

    Everything is kept when something happened: a run started by a person,
    an event or a follow-up; an incident or predicted failure opened or closed;
    monitoring failed; or an agent marked a message important (a new decision,
    a deployment, a report). A calm scheduled run keeps one summary.
    """
    if state.get("trigger") != "schedule":
        return True
    if not (state.get("monitoring") or {}).get("ok"):
        return True
    changed = ("incidents_opened", "incidents_resolved", "predicted_opened", "predicted_resolved")
    if any(saved.get(k) for k in changed):
        return True
    return any(m.get("important") for m in state.get("messages", []))


def summary(state: dict[str, Any]) -> dict[str, Any]:
    """The one message a calm run stores instead of its hand-overs."""
    messages = state.get("messages", [])
    hops = [f"{m['sender']}->{m['receiver']} {m['type']}" for m in messages]
    return make("orchestrator", "orchestrator", "run_summary",
                f"Calm run: {len(messages)} message(s) passed, nothing changed. "
                f"Route: {state.get('route') or 'none'}.",
                run_id=state["run_id"], conversation=f"run:{state['run_id']}",
                data={"messages": len(messages), "hops": hops, "route": state.get("route"),
                      "path": state.get("path", [])})


def to_save(state: dict[str, Any], saved: dict[str, int]) -> list[dict[str, Any]]:
    """The rows the log node writes, without the in-memory `important` flag."""
    rows = state.get("messages", []) if keep_full(state, saved) else [summary(state)]
    return [{k: v for k, v in m.items() if k != "important"} for m in rows]
