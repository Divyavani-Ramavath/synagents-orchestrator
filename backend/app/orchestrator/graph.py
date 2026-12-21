"""Builds the LangGraph: monitor -> analyze -> route -> (agent) -> log.

        START
          |
       monitor        reads real metrics (Monitoring Agent, Phase 1)
          |
       analyze        compares them with limits, plans incident changes
          |
        route         chooses the next agent, and why
          |  (conditional edge: the choice is stored in state["route"])
   +------+--------+----------+
 predict remediate deploy   report     <- stubs: "Not implemented - Phase 3/4/5/6"
   +------+--------+----------+
          |
         log          saves everything to PostgreSQL
          |
         END
"""

from typing import Any, Awaitable, Callable

from langgraph.graph import END, START, StateGraph

from ..agents.monitoring import MonitoringAgent
from ..agents.stubs import STUBS
from . import rules
from .state import OrchestratorState

# Everything a node may need from outside the graph.
LoadOpenIncidents = Callable[[], Awaitable[list[dict]]]
SaveRun = Callable[[OrchestratorState], Awaitable[dict[str, int]]]

# Branch node names. Same words as the route values returned by choose_route().
BRANCHES = ("predict", "remediate", "deploy", "report")

# Shown on the dashboard and returned by GET /api/orchestrator/graph.
NODE_INFO: dict[str, dict[str, Any]] = {
    "monitor": {"label": "Monitor", "implemented": True, "phase": 1,
                "description": "Reads real CPU, memory, disk, network and load from Prometheus."},
    "analyze": {"label": "Analyze", "implemented": True, "phase": 2,
                "description": "Compares readings with the limits; opens, updates or resolves incidents."},
    "route": {"label": "Route", "implemented": True, "phase": 2,
              "description": "Chooses which agent handles this run and records why."},
    "predict": {"label": "Predictive", "implemented": False, "phase": 3,
                "description": "Not implemented - Phase 3"},
    "remediate": {"label": "Remediation", "implemented": False, "phase": 4,
                  "description": "Not implemented - Phase 4"},
    "deploy": {"label": "Deployment", "implemented": False, "phase": 5,
               "description": "Not implemented - Phase 5"},
    "report": {"label": "Reporting", "implemented": False, "phase": 6,
               "description": "Not implemented - Phase 6"},
    "log": {"label": "Log", "implemented": True, "phase": 2,
            "description": "Saves the snapshot, incidents, agent actions and events to PostgreSQL."},
}


def build_graph(
    monitoring: MonitoringAgent, load_open_incidents: LoadOpenIncidents, save_run: SaveRun
):
    """Wire the nodes together and compile the graph."""

    async def monitor(state: OrchestratorState) -> dict[str, Any]:
        # The Phase 1 agent is the node. It returns {"monitoring": {...}} and
        # reports failures as data, so a Prometheus outage does not crash the run.
        update = await monitoring.run(state)
        result = update[monitoring.name]
        note = (
            {"level": "info", "source": "monitor", "message": "Metrics collected."}
            if result["ok"]
            else {"level": "error", "source": "monitor",
                  "message": f"Monitoring failed: {result['error']['message']}",
                  "details": result["error"]}
        )
        return {**update, "path": ["monitor"], "notes": [note]}

    async def analyze(state: OrchestratorState) -> dict[str, Any]:
        result = state["monitoring"]
        if not result["ok"]:
            # No readings: change no incidents.
            skipped = {"level": "warning", "source": "analyze",
                       "message": "Skipped: no metrics to analyse."}
            return {"path": ["analyze"], "incident_plan": {}, "active_incidents": [],
                    "notes": [skipped]}
        plan = rules.plan_incidents(result["metrics"], await load_open_incidents())
        notes = [
            {"level": "warning" if i["severity"] == "warning" else "error",
             "source": "analyze",
             "message": f"Incident opened: {i['metric']} at {i['value']:.1f}% ({i['severity']}).",
             "details": i}
            for i in plan["open"]
        ] + [
            {"level": "info", "source": "analyze",
             "message": f"Incident resolved: {i['metric']} is back to {i['value']:.1f}%."}
            for i in plan["resolve"]
        ]
        return {"path": ["analyze"], "incident_plan": plan,
                "active_incidents": plan["active"], "notes": notes}

    async def route(state: OrchestratorState) -> dict[str, Any]:
        choice, reason = rules.choose_route(
            state["monitoring"]["ok"], state["active_incidents"], state.get("intent")
        )
        pending = [
            {"agent": choice, "metric": i["metric"], "severity": i["severity"],
             "value": i["value"]}
            for i in state["active_incidents"]
        ]
        return {
            "path": ["route"],
            "route": choice,
            "route_reason": reason,
            "pending_actions": pending,
            "notes": [{"level": "info", "source": "route", "message": f"-> {choice}: {reason}"}],
        }

    async def log(state: OrchestratorState) -> dict[str, Any]:
        # Add "log" first, so the saved path includes the log step itself.
        final = {**state, "path": state["path"] + ["log"]}
        saved = await save_run(final)
        return {"path": ["log"], "saved": saved}

    graph = StateGraph(OrchestratorState)
    graph.add_node("monitor", monitor)
    graph.add_node("analyze", analyze)
    graph.add_node("route", route)
    for name in BRANCHES:
        graph.add_node(name, STUBS[name].run)
    graph.add_node("log", log)

    graph.add_edge(START, "monitor")
    graph.add_edge("monitor", "analyze")
    graph.add_edge("analyze", "route")
    # The conditional edge: after "route", read state["route"] and jump there.
    graph.add_conditional_edges("route", lambda state: state["route"], list(BRANCHES))
    for name in BRANCHES:
        graph.add_edge(name, "log")
    graph.add_edge("log", END)
    return graph.compile()
