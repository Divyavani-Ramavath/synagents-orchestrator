"""The shared state: one dict that every node reads and adds to.

LangGraph passes this dict from node to node. A node returns only the keys it
changes. Keys marked with `add` are lists that GROW: LangGraph appends what a
node returns instead of replacing the list. That is how each node adds itself
to `path` without erasing the earlier nodes.
"""

import operator
from typing import Annotated, Any, TypedDict


class OrchestratorState(TypedDict, total=False):
    # --- set when the run starts ---
    run_id: str
    # What started the run (Phase 11 adds the last two):
    #   schedule   the 15-second timer      manual     a person (button / API)
    #   follow-up  the quick re-run after a new problem was found
    #   event      an alert from Prometheus, through Alertmanager
    trigger: str
    # Phase 11: for an event run, which alerts started it (names and counts
    # only). The run NEVER uses the values inside an alert: it re-reads the
    # real metrics like every other run.
    trigger_details: dict[str, Any] | None
    intent: str | None  # what a manual run asked for: deploy / report
    # Phase 5: {"version", "requested_by", "reason"} when POST /api/deployments
    # started this run. Only the "deploy" node acts on it.
    deploy_request: dict[str, Any] | None
    started_at: str  # ISO time the run began

    # --- filled in by the nodes ---
    monitoring: dict[str, Any]  # from the Monitoring Agent: {ok, metrics, error}
    incident_plan: dict[str, list]  # analyze: open / update / resolve / active
    active_incidents: list[dict]  # incidents that are open after this run's changes
    # Phase 3. `prediction` is None when no score could be made this run.
    prediction: dict[str, Any] | None  # risk scores and forecasts, per metric
    predicted_plan: dict[str, list]  # predict: open / update / resolve / active
    predicted_incidents: list[dict]  # predicted failures open after this run
    route: str  # which agent the router chose
    route_reason: str  # why, in plain words
    pending_actions: list[dict]  # work the chosen agent is being asked to do
    # Phase 4: what the Remediation Agent decided (proposed ids, waiting,
    # left for a human). Only set when the route was "remediate".
    remediation: dict[str, Any]
    # Phase 5: what the Deployment Agent decided: accepted (with the new
    # deployment) or refused (with the pre-check reasons).
    deployment: dict[str, Any]
    # Phase 6: the reports the Reporting Agent made in this run (if any).
    reporting: dict[str, Any]
    # Phase 11: one entry per incident the Remediation Agent decided about
    # (source, incident_id, kind, message, action_id, changed). The graph turns
    # each into a "decision" message replying to the message it answers.
    remediation_decisions: list[dict]

    # --- lists that grow (see the module comment) ---
    path: Annotated[list[str], operator.add]  # nodes visited, in order
    agent_calls: Annotated[list[dict], operator.add]  # to save in agent_actions
    notes: Annotated[list[dict], operator.add]  # to save in events
    # Phase 11: the hand-overs between agents (app/messages.py).
    messages: Annotated[list[dict], operator.add]

    # --- set by the log node ---
    saved: dict[str, int]  # how many rows were written
