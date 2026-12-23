"""The Reporting Agent (Phase 6): the graph's "report" node.

The router sends a run here when nothing urgent is happening (all normal, a
warning only, or monitoring failed), and when someone asks for intent=report.
The node makes every report that is DUE: an incident report for each incident
that has just been resolved, and yesterday's daily summary once
REPORT_DAILY_AT has passed. On-demand reports from the Reports page do not need
a run: POST /api/reports calls the same service directly.

An incident resolved in this run is saved by the "log" node, which comes AFTER
this one, so its report is made on the next run (15 s later) or by the
service's own ticker, whichever comes first.

This node NEVER raises. A failed report is recorded as a failed agent call
and a warning note; the run carries on and is saved as usual, so a reporting
problem cannot stop monitoring or any other agent.
"""

from typing import Any

from ..reporting.service import ReportingService


class ReportingAgent:
    name = "report"
    phase = 6

    def __init__(self, service: ReportingService):
        self.service = service

    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        try:
            made = await self.service.generate_due()
        except Exception as exc:  # including the database being down
            message = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
            return {
                "path": [self.name],
                "agent_calls": [{"agent_name": self.name, "action": "generate due reports",
                                 "status": "failed", "details": {"error": message}}],
                "notes": [{"level": "warning", "source": self.name,
                           "message": f"Reporting failed: {message} Monitoring and the other "
                                      "agents carry on; it is tried again on the next run."}],
            }
        summary = [{"id": r["id"], "type": r["type"], "title": r["title"],
                    "status": r["status"], "trigger": r["trigger"]} for r in made]
        notes = [{"level": "info" if r["status"] == "ready" else "warning", "source": self.name,
                  "message": f"Report #{r['id']} {r['status']}: {r['title']}",
                  "details": {"report_id": r["id"], "trigger": r["trigger"]}} for r in made]
        return {
            "path": [self.name],
            "agent_calls": [{"agent_name": self.name, "action": "generate due reports",
                             "status": "completed",
                             "details": {"generated": summary,
                                         "note": "Nothing was due." if not made else ""}}],
            "notes": notes,
            "reporting": {"generated": summary},
        }
