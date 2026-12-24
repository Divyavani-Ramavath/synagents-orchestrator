"""Builds the LangGraph: monitor -> analyze -> predict -> route -> agent -> log.

        START
          |
       monitor        reads real metrics (Monitoring Agent, Phase 1)
          |
       analyze        compares them with limits, plans incident changes
          |
       predict        scores the risk of a FUTURE failure (Phase 3), and plans
          |           predicted-incident changes. Runs on every cycle.
        route         chooses the next agent, and why
          |  (conditional edge: the choice is stored in state["route"])
   +------+--------+----------+
 remediate        deploy    report     remediate is real (Phase 4): it PROPOSES fixes;
   |                                    approval and execution run in a separate
   |                                    workflow (app/remediation/workflow.py).
   |                                    deploy is real (Phase 5): it pre-checks a
   |                                    deployment request and starts ITS approval
   |                                    workflow (app/deployment/workflow.py).
   |                                    report is real (Phase 6): it makes the
   |                                    reports that are due (incident resolved,
   |                                    daily summary), from PostgreSQL data only.
   +------+--------+----------+
          |
         log          saves everything to PostgreSQL
          |
         END

Until Phase 3, "predict" was one of the branches after `route`. It is now a
step of its own that always runs, because a forecast is only useful if it is
made every time, not just when something is already wrong.

Phase 4 replaced the remediate stub with the Remediation Agent. It does not
wait for a human inside this graph: it records a proposal and returns, so this
graph still finishes every run in moments while approvals are pending.

Phase 5 replaced the deploy stub with the Deployment Agent, in the same way.

Phase 6 replaced the last stub, report, with the Reporting Agent. No stubs
are left: every node in this graph is a real agent.
"""

from typing import Any, Awaitable, Callable

from langgraph.graph import END, START, StateGraph

from ..agents.deployment_agent import DeploymentAgent
from ..agents.monitoring import MonitoringAgent
from ..agents.predictive_agent import PredictiveAgent
from ..agents.remediation_agent import RemediationAgent
from ..agents.reporting_agent import ReportingAgent
from . import rules
from .state import OrchestratorState

# Everything a node may need from outside the graph.
LoadOpenIncidents = Callable[[], Awaitable[list[dict]]]
LoadRecentRisks = Callable[[], Awaitable[dict[str, list[float]]]]
SaveRun = Callable[[OrchestratorState], Awaitable[dict[str, int]]]

# Branch node names. Same words as the route values returned by choose_route().
BRANCHES = ("remediate", "deploy", "report")

# Shown on the dashboard and returned by GET /api/orchestrator/graph.
NODE_INFO: dict[str, dict[str, Any]] = {
    "monitor": {"label": "Monitor", "implemented": True, "phase": 1,
                "description": "Reads real CPU, memory, disk, network and load from Prometheus."},
    "analyze": {"label": "Analyze", "implemented": True, "phase": 2,
                "description": "Compares readings with the limits; opens, updates or resolves incidents."},
    "predict": {"label": "Predictive", "implemented": True, "phase": 3,
                "description": "Scores the risk of a future failure using an IsolationForest and a trend line."},
    "route": {"label": "Route", "implemented": True, "phase": 2,
              "description": "Chooses which agent handles this run and records why."},
    "remediate": {"label": "Remediation", "implemented": True, "phase": 4,
                  "description": ("Proposes a playbook fix; a human approves it; it runs and "
                                  "is verified against Prometheus.")},
    "deploy": {"label": "Deployment", "implemented": True, "phase": 5,
               "description": ("Pre-checks a requested version; a human approves it; it is "
                               "started, health-checked and rolled back if it fails.")},
    "report": {"label": "Reporting", "implemented": True, "phase": 6,
               "description": ("Makes incident reports and daily summaries from the data in "
                               "PostgreSQL; downloadable as PDF and CSV.")},
    "log": {"label": "Log", "implemented": True, "phase": 2,
            "description": "Saves the snapshot, incidents, predictions and events to PostgreSQL."},
}


def build_graph(
    monitoring: MonitoringAgent,
    predictive: PredictiveAgent,
    remediation: RemediationAgent,
    deployment: DeploymentAgent,
    reporting: ReportingAgent,
    load_open_incidents: LoadOpenIncidents,
    load_open_predicted: LoadOpenIncidents,
    load_recent_risks: LoadRecentRisks,
    save_run: SaveRun,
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
        open_incidents = await load_open_incidents()
        # Host metrics (Phase 2) and, since Phase 4, each measured container.
        plan = rules.merge_plans(
            rules.plan_incidents(result["metrics"], open_incidents),
            rules.plan_container_incidents(result.get("containers") or [], open_incidents),
        )
        notes = [
            {"level": "warning" if i["severity"] == "warning" else "error",
             "source": "analyze",
             "message": (f"Incident opened: {rules.incident_label(i)} at {i['value']:.1f}% "
                         f"({i['severity']})."),
             "details": i}
            for i in plan["open"]
        ] + [
            {"level": "info", "source": "analyze",
             "message": (f"Incident resolved: {rules.incident_label(i)} is back to "
                         f"{i['value']:.1f}%.")}
            for i in plan["resolve"]
        ]
        return {"path": ["analyze"], "incident_plan": plan,
                "active_incidents": plan["active"], "notes": notes}

    async def predict(state: OrchestratorState) -> dict[str, Any]:
        """The real Predictive Failure Agent, plus the predicted-incident plan."""
        update = await predictive.run(state)
        plan = rules.plan_predicted_incidents(
            update["prediction"], await load_open_predicted(), await load_recent_risks(),
            state.get("active_incidents"),
        )
        notes = [
            {"level": "warning" if p["severity"] == "warning" else "error",
             "source": "predict",
             "message": (
                 f"Predicted failure opened: {rules.incident_label(p)} at risk {p['risk']:.0f}/100 "
                 f"({p['severity']}). {p['reason']}"
             ),
             "details": p}
            for p in plan["open"]
        ] + [
            {"level": "info", "source": "predict",
             "message": (
                 f"Predicted failure closed: {rules.incident_label(p)}, risk {p['risk']:.0f}/100."
             )}
            for p in plan["resolve"]
        ]
        return {
            **update,
            "predicted_plan": plan,
            "predicted_incidents": plan["active"],
            # The agent's own notes come first, then what the plan changed.
            "notes": update["notes"] + notes,
        }

    async def route(state: OrchestratorState) -> dict[str, Any]:
        choice, reason = rules.choose_route(
            state["monitoring"]["ok"],
            state["active_incidents"],
            state.get("intent"),
            state.get("predicted_incidents", []),
        )
        # What the chosen agent is being asked to deal with: real incidents
        # first, then the predicted ones, each marked with where it came from.
        pending = [
            {"agent": choice, "kind": "incident", "metric": i["metric"], "target": i.get("target"),
             "severity": i["severity"], "value": i["value"]}
            for i in state["active_incidents"]
        ] + [
            {"agent": choice, "kind": "predicted", "metric": p["metric"], "target": p.get("target"),
             "severity": p["severity"], "risk": p["risk"],
             "predicted_time_to_failure_seconds": p.get("predicted_time_to_failure_seconds")}
            for p in state.get("predicted_incidents", [])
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
    graph.add_node("predict", predict)
    graph.add_node("route", route)
    graph.add_node("remediate", remediation.run)
    graph.add_node("deploy", deployment.run)
    graph.add_node("report", reporting.run)
    graph.add_node("log", log)

    graph.add_edge(START, "monitor")
    graph.add_edge("monitor", "analyze")
    graph.add_edge("analyze", "predict")
    graph.add_edge("predict", "route")
    # The conditional edge: after "route", read state["route"] and jump there.
    graph.add_conditional_edges("route", lambda state: state["route"], list(BRANCHES))
    for name in BRANCHES:
        graph.add_edge(name, "log")
    graph.add_edge("log", END)
    return graph.compile()
