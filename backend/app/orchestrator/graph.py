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

Phase 11: the agents hand their work over as MESSAGES (app/messages.py).
LangGraph still decides the order above; each node posts messages for the
next one, and the next agent builds its input from those messages:

    monitor  --readings_ready-->     analyze (orchestrator) and predict
    predict  --failure_predicted-->  remediate
    route    --work_order-->         remediate | deploy | report
    remediate --decision-->          orchestrator (one reply per incident)
    deploy   --deploy_decision-->    orchestrator
    report   reads fix_finished / incident_resolved messages saved in
             PostgreSQL by earlier runs and the remediation service, and
             replies report_made or noted

A message informs planning only. Nothing here approves, runs or skips an
action because of a message.
"""

from typing import Any, Awaitable, Callable

from langgraph.graph import END, START, StateGraph

from ..agents.deployment_agent import DeploymentAgent
from ..agents.monitoring import MonitoringAgent
from ..agents.predictive_agent import PredictiveAgent
from ..agents.remediation_agent import RemediationAgent
from ..agents.reporting_agent import ReportingAgent
from ..db import DatabaseError
from .. import messages
from . import rules
from .state import OrchestratorState

# Everything a node may need from outside the graph.
LoadOpenIncidents = Callable[[], Awaitable[list[dict]]]
LoadRecentRisks = Callable[[], Awaitable[dict[str, list[float]]]]
SaveRun = Callable[[OrchestratorState], Awaitable[dict[str, int]]]
# Phase 11: unanswered messages for the Reporting Agent, each with the current
# status of the incident it is about ("incident_status").
LoadReportInbox = Callable[[], Awaitable[list[dict]]]


async def _no_inbox() -> list[dict]:
    return []


def _readings_text(result: dict[str, Any]) -> str:
    """'Readings ready: CPU 12.3%, memory 40.1%, disk 30.0%.' from real values only."""
    if not result.get("ok"):
        return f"No readings: {(result.get('error') or {}).get('message', 'monitoring failed')}"
    m = result.get("metrics") or {}
    parts = []
    for label, key in (("CPU", "cpu_percent"), ("memory", "memory_percent"),
                       ("disk", "disk_percent")):
        value = m.get(key)
        parts.append(f"{label} {value:.1f}%" if isinstance(value, (int, float))
                     else f"{label} not measured")
    containers = [c for c in (result.get("containers") or [])
                  if c.get("cpu_percent") is not None]
    extra = f", {len(containers)} container(s) measured" if containers else ""
    return "Readings ready: " + ", ".join(parts) + extra + "."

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
    load_report_inbox: LoadReportInbox = _no_inbox,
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
        # Phase 11: hand the readings over. "analyze" (the orchestrator) and the
        # Predictive Agent each get their own copy and read ONLY that.
        rid, text = state["run_id"], _readings_text(result)
        posts = [messages.make("monitoring", receiver, "readings_ready", text, run_id=rid,
                               conversation=f"run:{rid}", data=result,
                               important=not result["ok"])
                 for receiver in ("orchestrator", "predictive")]
        return {**update, "path": ["monitor"], "notes": [note], "messages": posts}

    async def analyze(state: OrchestratorState) -> dict[str, Any]:
        result = messages.first(state, "orchestrator", "readings_ready")["data"]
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
        # The agent's input is its "readings ready" message, nothing else.
        readings = messages.first(state, "predictive", "readings_ready")
        update = await predictive.run({"monitoring": readings["data"]})
        plan = rules.plan_predicted_incidents(
            update["prediction"], await load_open_predicted(), await load_recent_risks(),
            state.get("active_incidents"),
        )
        rid = state["run_id"]
        # One "failure predicted" message per open predicted failure, for the
        # Remediation Agent (it reads them if the router sends the run there).
        posts = [
            messages.make(
                "predictive", "remediation", "failure_predicted",
                (f"Failure predicted: {rules.incident_label(p)}, risk {p['risk']:.0f}/100 "
                 f"({p['severity']}). {p.get('reason') or ''}").strip(),
                run_id=rid, conversation=messages.conversation_for("predicted", p.get("id"), rid),
                data={"predicted": p}, reply_to=readings["message_id"],
                important=p.get("id") is None)
            for p in plan["active"]
        ]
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
            "messages": posts,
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
            "messages": _work_orders(state, choice, reason),
        }

    def _work_orders(state: OrchestratorState, choice: str, reason: str) -> list[dict]:
        """The orchestrator's "work order" messages to the agent it chose."""
        rid = state["run_id"]
        run_conv = f"run:{rid}"
        if choice == "remediate":
            readings = messages.first(state, "orchestrator", "readings_ready")
            orders = [messages.make(
                "orchestrator", "remediation", "work_order",
                f"Handle incident: {rules.incident_label(i)} at {i['value']:.1f}% ({i['severity']}).",
                run_id=rid, conversation=messages.conversation_for("incident", i.get("id"), rid),
                data={"incident": i}) for i in state["active_incidents"]]
            orders.append(messages.make(
                "orchestrator", "remediation", "work_order",
                f"Containers measured this run, for choosing a target. {reason}",
                run_id=rid, conversation=run_conv,
                data={"containers": readings["data"].get("containers") or []},
                reply_to=readings["message_id"]))
            return orders
        if choice == "deploy":
            request = state.get("deploy_request")
            what = f"Deploy {request['version']}" if request else "No version was chosen"
            return [messages.make("orchestrator", "deployment", "work_order",
                                  f"{what}. {reason}", run_id=rid,
                                  conversation=f"deploy:{rid}", important=True,
                                  data={"request": request,
                                        "prediction": state.get("prediction")})]
        return [messages.make("orchestrator", "reporting", "work_order",
                              f"Make the reports that are due. {reason}", run_id=rid,
                              conversation=run_conv, data={"reason": reason})]

    async def remediate(state: OrchestratorState) -> dict[str, Any]:
        """The Remediation Agent, reading its work orders and predicted failures."""
        orders = messages.inbox(state, "remediation", "work_order")
        predicted = messages.inbox(state, "remediation", "failure_predicted")
        containers = next((m["data"]["containers"] for m in orders
                           if "containers" in m["data"]), [])
        update = await remediation.run({
            "active_incidents": [m["data"]["incident"] for m in orders if "incident" in m["data"]],
            "predicted_incidents": [m["data"]["predicted"] for m in predicted],
            "monitoring": {"containers": containers},
        })
        # Reply to each message with what was decided about it.
        asked = {("incident", m["data"]["incident"].get("id")): m
                 for m in orders if "incident" in m["data"]}
        asked.update({("predicted", m["data"]["predicted"].get("id")): m for m in predicted})
        rid, replies = state["run_id"], []
        for d in update.pop("remediation_decisions", []):
            question = asked.get((d["source"], d["incident_id"]))
            advice = d.get("advice")  # Phase 12: information only
            text = d["message"] + (f" Past results: {advice['summary']}" if advice else "")
            replies.append(messages.make(
                "remediation", "orchestrator", "decision", text, run_id=rid,
                conversation=messages.conversation_for(d["source"], d["incident_id"], rid),
                data={"kind": d["kind"], "source": d["source"], "incident_id": d["incident_id"],
                      "action_id": d["action_id"],
                      "learning": ({k: advice[k] for k in ("summary", "playbook_choice",
                                                          "learned_choice", "changed", "reason")}
                                   if advice else None)},
                reply_to=question["message_id"] if question else None,
                message_id=messages.decision_id(d["action_id"]) if d["action_id"] else None,
                important=d["changed"]))
        return {**update, "messages": replies}

    async def deploy(state: OrchestratorState) -> dict[str, Any]:
        """The Deployment Agent, reading its work order."""
        order = messages.first(state, "deployment", "work_order")
        update = await deployment.run({"deploy_request": order["data"]["request"],
                                       "prediction": order["data"]["prediction"]})
        result = update.get("deployment") or {}
        text = (f"Accepted: deployment #{result['deployment']['id']} awaits approval."
                if result.get("accepted") else
                " ".join(result.get("reasons") or [result.get("message") or "Refused."]))
        reply = messages.make(
            "deployment", "orchestrator", "deploy_decision", text, run_id=state["run_id"],
            conversation=order["conversation_id"], reply_to=order["message_id"], important=True,
            data={"accepted": bool(result.get("accepted")),
                  "deployment_id": (result.get("deployment") or {}).get("id"),
                  "reasons": result.get("reasons", [])})
        return {**update, "messages": [reply]}

    async def report(state: OrchestratorState) -> dict[str, Any]:
        """The Reporting Agent: its work order, then the "fix finished" and
        "incident resolved" messages nobody has answered yet."""
        order = messages.first(state, "reporting", "work_order")
        rid, replies = state["run_id"], []
        try:
            inbox = await load_report_inbox()
        except Exception as exc:  # the database is down: the agent still runs below
            inbox = []
            replies_error = f"{type(exc).__name__}: {exc}"
        else:
            replies_error = None
        from_messages: list[dict] = []  # reports made because of a message
        for m in inbox:
            reply, row = await _answer(m, rid)
            if reply is not None:
                replies.append(reply)
            if row is not None:
                from_messages.append({"id": row["id"], "type": row["type"],
                                      "title": row["title"], "status": row["status"],
                                      "trigger": row["trigger"]})
        update = await reporting.run({"work_order": order["data"]})
        if from_messages:
            update["reporting"] = {"generated": from_messages + (
                update.get("reporting") or {}).get("generated", [])}
            update["notes"] = [
                {"level": "info" if r["status"] == "ready" else "warning", "source": "report",
                 "message": f"Report #{r['id']} {r['status']}: {r['title']}",
                 "details": {"report_id": r["id"], "trigger": r["trigger"]}}
                for r in from_messages] + update.get("notes", [])
            for call in update.get("agent_calls", []):
                if call["status"] == "completed":
                    call["details"] = {**call["details"], "note": "",
                                       "generated": update["reporting"]["generated"]}
        made = (update.get("reporting") or {}).get("generated", [])
        replies.append(messages.make(
            "reporting", "orchestrator", "reports_done",
            (f"{len(made)} report(s) made." if made else "Nothing was due.")
            + (f" Inbox not read: {replies_error}" if replies_error else ""),
            run_id=rid, conversation=order["conversation_id"], reply_to=order["message_id"],
            data={"generated": [r["id"] for r in made]}, important=bool(made)))
        return {**update, "messages": replies}

    async def _answer(m: dict, rid: str) -> tuple[dict | None, dict | None]:
        """Reply to one fix_finished / incident_resolved message, and the report
        it made (None if it made none)."""
        d = m["data"]
        source, incident_id = d.get("source", "incident"), d.get("incident_id")
        status = m.get("incident_status")
        if source == "incident" and status == "resolved":
            try:
                result = await reporting.service.request(
                    "incident", incident_id=incident_id, trigger="incident_resolved")
            except Exception as exc:
                if isinstance(exc, DatabaseError):
                    return None, None  # left unanswered: read again next time
                return messages.make("reporting", m["sender"], "noted",
                                     f"Could not make the report for incident #{incident_id}: "
                                     f"{getattr(exc, 'message', exc)}", run_id=rid,
                                     conversation=m["conversation_id"],
                                     reply_to=m["message_id"], important=True), None
            if result.get("waiting"):
                # Phase 14: its fix has not finished. The report is made when the
                # fix_finished message arrives, or by the ticker, after the fix.
                ids = ", ".join(f"#{a['id']} {a['status']}" for a in result["waiting"])
                return messages.make(
                    "reporting", m["sender"], "noted",
                    f"Noted: the report for incident #{incident_id} waits for its fix "
                    f"({ids}) to finish, so it can show the final result.", run_id=rid,
                    conversation=m["conversation_id"], reply_to=m["message_id"],
                    important=True, data={"waiting_for": [a["id"] for a in result["waiting"]]}
                ), None
            row = result["report"]
            word = "already existed" if result["duplicate"] else row["status"]
            reply = messages.make("reporting", m["sender"], "report_made",
                                  f"Incident report #{row['id']} {word}: {row['title']}",
                                  run_id=rid, conversation=m["conversation_id"],
                                  reply_to=m["message_id"], important=True,
                                  data={"report_id": row["id"], "duplicate": result["duplicate"]})
            return reply, (None if result["duplicate"] else row)
        why = ("a predicted failure gets no incident report" if source == "predicted"
               else f"the incident is {status or 'not found'}, so no incident report yet "
                    "(it is made when the incident is resolved)")
        return messages.make("reporting", m["sender"], "noted", f"Noted: {why}.", run_id=rid,
                             conversation=m["conversation_id"], reply_to=m["message_id"],
                             important=True, data={"incident_status": status}), None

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
    graph.add_node("remediate", remediate)
    graph.add_node("deploy", deploy)
    graph.add_node("report", report)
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
