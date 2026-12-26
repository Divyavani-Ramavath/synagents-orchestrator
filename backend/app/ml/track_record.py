"""Early-warning track record: did the stored warnings come true? (read-only)

This measures the COMPLETE warning system (limits, trend lines, the anomaly
model and the rules that open a predicted failure), not the Isolation Forest
model alone; the model's own score is on the model card. Nothing here
changes the model, a threshold or any stored row: it only reads
`predicted_incidents`, `incidents`, `remediation_actions` and `predictions`.

The matching rules
------------------
* Warnings are taken oldest first. Each is matched to the EARLIEST real
  incident on the same metric and the same target (container, or the host)
  that opened strictly AFTER it, at most `window` later, and that no earlier
  warning has already claimed. This is the rule and the 60-minute window the
  reports already use (`REPORT_PREDICTION_WINDOW_MINUTES`), made stricter in
  two ways: the incident must open after the warning (not at the same
  moment), and matching is one-to-one: one warning claims at most one
  incident and one incident is claimed by at most one warning, so repeated
  warnings before the same incident cannot make the record look better.

* Each warning is in exactly one group:
    correct         a real incident followed within the window
    acted_on_early  no incident followed, but a fix ran after the warning, within
                    the window and before ANY incident on the same metric and
                    target (claimed or not). Shown on its own and never
                    counted as correct: nobody can know what would have happened
    too_recent      no incident yet, and the window has not ended
    false_alarm     everything else: no incident followed and no fix ran. This
                    includes warnings on metrics that have no incident limit,
                    such as load and network (no incident can ever follow them),
                    and REPEAT warnings whose only incident had already been
                    claimed by an earlier warning; these are counted apart as
                    "repeat_warnings" so the reader can see them

* A real incident on a metric with a limit is "missed" when no warning
  matched it. Incidents that opened before the Predictive Agent made its first
  forecast for that metric are counted separately ("before forecasting"), not
  as missed: the warning system was not watching it yet.

* precision = correct / (correct + false alarms)
  recall    = matched incidents / (matched incidents + missed)
  With nothing to divide by the answer is None ("Not measured"), never 0 or 1.

A "fix" is a remediation action that is not read-only and really ran
(`executed_at` is set, status succeeded or failed) after the warning opened and
before its window ended, and that was either proposed for this warning or ran
on the same container. Dry runs, `not_needed`, rejected and expired actions
never ran anything, and read-only diagnostics change nothing.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import environments
from ..db.models import Incident, PredictedIncident, Prediction, RemediationAction
from ..deployment.versions import DEMO_CONTAINERS
from ..reporting.builder import PREDICTABLE

# Metrics that have an incident limit: only these can be followed by an incident.
# The same list the reports use.
JUDGEABLE = PREDICTABLE
GROUPS = ("correct", "false_alarm", "acted_on_early", "too_recent")
NOT_MEASURED = "Not measured"
FIX_STATUSES = ("succeeded", "failed")


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


@dataclass
class Rows:
    warnings: list[dict]        # id, metric, target, severity, risk, opened_at
    incidents: list[dict]       # id, metric, target, severity, opened_at
    fixes: list[dict]           # id, action, target, executed_at, status
    first_forecast: dict[str, datetime]  # metric -> first stored prediction


def load(session: Session) -> Rows:
    """Everything the judgement needs, read in one session. Nothing is written."""
    warnings = [{"id": r.id, "metric": r.metric, "target": r.target, "severity": r.severity,
                 "risk": r.risk, "opened_at": _utc(r.opened_at)}
                for r in session.scalars(select(PredictedIncident).order_by(
                    PredictedIncident.opened_at, PredictedIncident.id))]
    incidents = [{"id": r.id, "metric": r.metric, "target": r.target, "severity": r.severity,
                  "opened_at": _utc(r.opened_at)}
                 for r in session.scalars(select(Incident).order_by(
                     Incident.opened_at, Incident.id))]
    fixes = [{"id": r.id, "action": r.action, "target": r.target, "status": r.status,
              "source": r.source, "incident_id": r.incident_id,
              "executed_at": _utc(r.executed_at)}
             for r in session.scalars(select(RemediationAction).where(
                 RemediationAction.read_only.is_(False),
                 RemediationAction.executed_at.is_not(None),
                 RemediationAction.status.in_(FIX_STATUSES)))]
    first = {metric: _utc(at) for metric, at in session.execute(
        select(Prediction.metric, func.min(Prediction.created_at)).group_by(Prediction.metric))}
    return Rows(warnings, incidents, fixes, first)


def _same(a: dict, b: dict) -> bool:
    return a["metric"] == b["metric"] and a["target"] == b["target"]


def _fix_for(fix: dict, warning: dict) -> bool:
    """The fix was proposed for this warning, or ran on the same container."""
    if fix.get("source") == "predicted" and fix.get("incident_id") == warning["id"]:
        return True
    return warning["target"] is not None and fix["target"] == warning["target"]


def _ratio(top: int, bottom: int) -> float | None:
    return None if bottom == 0 else top / bottom


def _simulated_target(target: str | None) -> bool:
    return target is not None and (target in DEMO_CONTAINERS
                                   or target in environments.simulated_containers())


def judge(rows: Rows, now: datetime, window: timedelta) -> dict[str, Any]:
    """Put every warning in one group and count the missed incidents.

    Pure: the same rows always give the same answer, so it can be checked by hand.
    """
    judged: list[dict] = []
    matched_incidents: set[int] = set()
    for w in rows.warnings:
        end = w["opened_at"] + window
        incident = next((i for i in rows.incidents
                         if i["id"] not in matched_incidents and _same(i, w)
                         and w["opened_at"] < i["opened_at"] <= end), None)
        # Any incident on the same metric and target in the window, even one an
        # earlier warning already claimed: a fix only counts as "acted on early"
        # if it ran before every such incident.
        first_any = next((i for i in rows.incidents
                          if _same(i, w) and w["opened_at"] < i["opened_at"] <= end), None)
        def before_any_incident(at: datetime) -> bool:
            if first_any is not None:
                return at < first_any["opened_at"]
            return at <= min(end, now)

        fix = next((f for f in rows.fixes if _fix_for(f, w)
                    and w["opened_at"] < f["executed_at"] and before_any_incident(f["executed_at"])),
                   None)
        repeat_of = first_any["id"] if incident is None and first_any is not None else None
        if incident is not None:
            group = "correct"
            matched_incidents.add(incident["id"])
        elif now < end:
            group = "too_recent"
        elif fix is not None:
            group = "acted_on_early"
        else:
            group = "false_alarm"
        lead = ((incident["opened_at"] - w["opened_at"]).total_seconds()
                if incident is not None else None)
        judged.append({**w, "opened_at": _iso(w["opened_at"]), "window_ends": _iso(end),
                       "group": group, "incident_id": incident["id"] if incident else None,
                       "warning_seconds": lead,
                       "fix_id": fix["id"] if fix and group == "acted_on_early" else None,
                       # An incident did follow, but an earlier warning had already
                       # claimed it (one-to-one), so this repeat counts as a false alarm.
                       "repeat_of_incident": repeat_of if group == "false_alarm" else None,
                       "metric_has_limit": w["metric"] in JUDGEABLE,
                       "simulated": _simulated_target(w["target"])})

    incidents = []
    for i in rows.incidents:
        if i["metric"] not in JUDGEABLE:
            continue
        started = rows.first_forecast.get(i["metric"])
        if i["id"] in matched_incidents:
            status = "warned"
        elif started is None or i["opened_at"] < started:
            status = "before_forecasting"
        else:
            status = "missed"
        incidents.append({**i, "opened_at": _iso(i["opened_at"]), "status": status,
                          "simulated": _simulated_target(i["target"])})

    host = _summary([w for w in judged if w["target"] is None],
                    [i for i in incidents if i["target"] is None])
    containers = _summary([w for w in judged if w["target"] is not None],
                          [i for i in incidents if i["target"] is not None])
    return {
        "measures": ("The complete warning system (limits, trend lines, the anomaly model "
                     "and the rules that open a predicted failure), not the ML model alone."),
        "window_minutes": int(window.total_seconds() // 60),
        "generated_at": _iso(now),
        "first_forecast": {m: _iso(t) for m, t in sorted(rows.first_forecast.items())},
        "host": {**host, "label": "Host metrics (real machine)",
                 "simulated_note": ("Host incidents are the real load of Docker Desktop's VM. "
                                    "Some may come from SIMULATED LOAD tests "
                                    "(scripts/demo-load.ps1); which ones is not recorded.")},
        "containers": {**containers, "label": "Demo containers (SIMULATED)",
                       "simulated_note": ("SIMULATED: every container incident here comes from a "
                                          "SIMULATED FAULT button (demo app, aws-sim, azure-sim) "
                                          "used in tests.")},
        "warnings": judged[-300:][::-1],  # newest first, at most 300
        "incidents": [i for i in incidents if i["status"] != "warned"][-300:][::-1],
    }


def _summary(warnings: list[dict], incidents: list[dict]) -> dict[str, Any]:
    counts = {g: sum(1 for w in warnings if w["group"] == g) for g in GROUPS}
    warned = sum(1 for i in incidents if i["status"] == "warned")
    missed = sum(1 for i in incidents if i["status"] == "missed")
    before = sum(1 for i in incidents if i["status"] == "before_forecasting")
    leads = [w["warning_seconds"] for w in warnings if w["group"] == "correct"]
    by_metric: dict[str, dict[str, int]] = {}
    for w in warnings:
        row = by_metric.setdefault(w["metric"], {g: 0 for g in GROUPS})
        row[w["group"]] += 1
    precision = _ratio(counts["correct"], counts["correct"] + counts["false_alarm"])
    recall = _ratio(warned, warned + missed)
    return {
        "warnings": len(warnings), **counts,
        "incidents_warned": warned, "incidents_missed": missed,
        "incidents_before_forecasting": before,
        "precision": precision, "recall": recall,
        "precision_text": NOT_MEASURED if precision is None else None,
        "recall_text": NOT_MEASURED if recall is None else None,
        "median_warning_seconds": statistics.median(leads) if leads else None,
        "median_warning_text": NOT_MEASURED if not leads else None,
        "by_metric": dict(sorted(by_metric.items())),
        "repeat_warnings": sum(1 for w in warnings if w["repeat_of_incident"] is not None),
        "warnings_on_metrics_without_limit": sum(1 for w in warnings if not w["metric_has_limit"]),
        "metrics_without_limit": sorted({w["metric"] for w in warnings if not w["metric_has_limit"]}),
    }
