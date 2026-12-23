"""Plain-English advice, from fixed rules. No AI model writes these.

Each rule looks at numbers the report already holds (all from database
queries) and, if its condition is met, returns one recommendation:

    {"rule": "monitoring-gaps", "level": "warning",
     "text": "Monitoring was missing for 42 minutes ...",
     "evidence": {"coverage_percent": 97.1, "gap_minutes": 42.0, ...}}

`evidence` is exactly the data the rule looked at, so every sentence can be
checked against the figures shown elsewhere in the same report. The rules and
their limits are listed in the README ("Recommendation rules").
"""

from typing import Any

from ..limits import LIMITS

# Below this share of the period with readings, the gaps are worth fixing.
MIN_COVERAGE_PERCENT = 95.0
# Incidents taking longer than this on average to resolve deserve a look.
SLOW_RESOLVE_MINUTES = 30.0
# This many incidents on the same metric within 24 hours = a recurring problem.
RECURRING_COUNT = 3


def _rec(rule: str, level: str, text: str, **evidence: Any) -> dict[str, Any]:
    return {"rule": rule, "level": level, "text": text, "evidence": evidence}


def _minutes(seconds: float | None) -> str:
    if seconds is None:
        return "an unknown time"
    if seconds < 90:
        return f"{seconds:.0f} seconds"
    if seconds < 5400:
        return f"{seconds / 60:.0f} minutes"
    return f"{seconds / 3600:.1f} hours"


def for_period(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The rules for a daily or custom report."""
    recs: list[dict[str, Any]] = []
    mon, metrics = report["monitoring"], report["metrics"]["metrics"]
    inc, pred = report["incidents"], report["predictions"]
    rem, dep = report["remediation"], report["deployments"]

    # 1. Gaps in monitoring: everything else in the report is only as complete
    # as the readings it was built from.
    if mon["coverage_percent"] is not None and mon["coverage_percent"] < MIN_COVERAGE_PERCENT:
        why = (f" The most common error was: \"{mon['most_common_error']}\""
               if mon["most_common_error"] else "")
        recs.append(_rec(
            "monitoring-gaps", "warning",
            f"Monitoring was missing for {_minutes(mon['gap_seconds'])} "
            f"({100 - mon['coverage_percent']:.1f}% of the period).{why} Keep Prometheus, "
            "PostgreSQL and the backend running, or these figures stay incomplete.",
            coverage_percent=mon["coverage_percent"], gap_minutes=round(mon["gap_seconds"] / 60, 1),
            longest_gap_minutes=round(mon["longest_gap_seconds"] / 60, 1),
            gaps=len(mon["gaps"]), failed_runs=mon["failed_runs"]))

    # 2. A host metric that reached its critical limit.
    for name, (_warning, critical) in LIMITS.items():
        m = metrics.get(name) or {}
        if m.get("peak") is not None and m["peak"] >= critical:
            count = inc["by_metric"].get(name, 0)
            recs.append(_rec(
                f"{name}-peak", "warning",
                f"{m['label']} reached {m['peak']:.1f}%, above its critical limit of "
                f"{critical:g}%, and {count} {name} incident(s) opened. If this was not "
                "planned load, find out what used it.",
                peak=round(m["peak"], 1), peak_at=m["peak_at"], critical_limit=critical,
                average=None if m["average"] is None else round(m["average"], 1),
                incidents=count))

    # 3. Slow recovery, and incidents still open at the end.
    if inc["mean_time_to_resolve_seconds"] is not None and \
            inc["mean_time_to_resolve_seconds"] > SLOW_RESOLVE_MINUTES * 60:
        recs.append(_rec(
            "slow-resolution", "warning",
            f"Incidents took {_minutes(inc['mean_time_to_resolve_seconds'])} on average to "
            f"resolve (more than {SLOW_RESOLVE_MINUTES:.0f} minutes). Check that approvers "
            "answer quickly and that the playbook covers these metrics.",
            mean_time_to_resolve_minutes=round(inc["mean_time_to_resolve_seconds"] / 60, 1),
            resolved=inc["resolved"]))
    if inc["still_open"]:
        recs.append(_rec(
            "still-open", "warning",
            f"{inc['still_open']} incident(s) that opened in this period are still open.",
            still_open=inc["still_open"], total=inc["total"]))

    # 4. Remediation: proposals nobody answered, refused, or fixes that failed.
    status = rem["by_status"]
    if status.get("expired"):
        recs.append(_rec(
            "approvals-expired", "warning",
            f"{status['expired']} fix proposal(s) expired because nobody answered in time. "
            "Make sure someone with the approver token is watching the Remediation tab.",
            expired=status["expired"], proposed_total=rem["total"]))
    if status.get("rejected", 0) >= 2:
        recs.append(_rec(
            "fixes-rejected", "info",
            f"People rejected {status['rejected']} proposed fixes. If they keep being "
            "rejected, change the playbook so it proposes something people accept.",
            rejected=status["rejected"], approved=rem["approved"]))
    if status.get("failed"):
        recs.append(_rec(
            "fixes-failed", "warning",
            f"{status['failed']} approved fix(es) did not pass verification "
            f"({status.get('succeeded', 0)} did). The restart did not bring the metric down: "
            "look for a cause a restart cannot fix.",
            failed=status["failed"], succeeded=status.get("succeeded", 0)))

    # 5. Deployments that had to be undone.
    undone = dep["automatic_rollbacks"] + dep["by_status"].get("failed", 0)
    if undone:
        recs.append(_rec(
            "deployments-undone", "warning",
            f"{dep['automatic_rollbacks']} deployment(s) were rolled back automatically and "
            f"{dep['by_status'].get('failed', 0)} failed even to roll back. Test a version "
            "before deploying it.",
            automatic_rollbacks=dep["automatic_rollbacks"],
            failed=dep["by_status"].get("failed", 0), versions=dep["by_version"]))
    if dep["blocked_requests"] >= 3:
        recs.append(_rec(
            "deployments-blocked", "info",
            f"{dep['blocked_requests']} deployment requests were blocked by the pre-checks. "
            "The reasons are in the event log (source: deploy).",
            blocked_requests=dep["blocked_requests"]))

    # 6. How well the forecasts matched reality.
    if pred["opened"] >= 3 and pred["followed_by_incident"] == 0:
        recs.append(_rec(
            "predictions-unconfirmed", "info",
            f"None of the {pred['opened']} predicted failures was followed by a real incident "
            f"within {pred['window_minutes']} minutes. The forecasts may be too sensitive for "
            "this machine; retraining on more history may help.",
            predicted=pred["opened"], followed=0, window_minutes=pred["window_minutes"]))
    if pred["incidents_without_warning"]:
        recs.append(_rec(
            "incidents-unpredicted", "info",
            f"{pred['incidents_without_warning']} host incident(s) opened with no prediction "
            f"in the {pred['window_minutes']} minutes before. Sudden spikes cannot be "
            "forecast from a trend; this is expected for short bursts.",
            incidents_without_warning=pred["incidents_without_warning"],
            window_minutes=pred["window_minutes"]))

    if not recs:
        recs.append(_rec(
            "all-clear", "info",
            "No action needed: no rule found a problem in this period.",
            coverage_percent=mon["coverage_percent"], incidents=inc["total"],
            remediation_actions=rem["total"], deployments=dep["total"]))
    return recs


def for_incident(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The rules for an incident report."""
    recs: list[dict[str, Any]] = []
    inc, actions = report["incident"], report["remediation"]
    durations, pred = report["durations"], report["prediction"]

    if inc["status"] == "open":
        recs.append(_rec("still-open", "warning",
                         "This incident is still open, so the timeline is not complete yet.",
                         status=inc["status"]))
    statuses = [a["status"] for a in actions]
    if not actions:
        recs.append(_rec(
            "no-fix-proposed", "info",
            "No fix was proposed for this incident. "
            + ("It recovered by itself." if inc["status"] == "resolved"
               else "No playbook matches it, so it is left for a human."),
            metric=inc["metric"], target=inc["target"],
            time_to_resolve_seconds=durations["time_to_resolve_seconds"]))
    if "expired" in statuses:
        recs.append(_rec(
            "approval-expired", "warning",
            "A proposed fix expired because nobody answered in time.",
            expired=statuses.count("expired"), proposals=len(actions)))
    if "rejected" in statuses:
        recs.append(_rec(
            "fix-rejected", "info",
            "A person rejected the proposed fix; the incident was handled another way.",
            rejected=statuses.count("rejected"), proposals=len(actions)))
    if "failed" in statuses:
        recs.append(_rec(
            "fix-failed", "warning",
            "An approved fix ran but did not pass verification. A restart did not cure it: "
            "look for the underlying cause.",
            failed=statuses.count("failed"), succeeded=statuses.count("succeeded")))
    if report["recurring_in_24h"] >= RECURRING_COUNT:
        recs.append(_rec(
            "recurring", "warning",
            f"This is incident number {report['recurring_in_24h']} on the same metric in 24 "
            "hours. A restart only clears it for a while: find a permanent fix.",
            same_metric_incidents_24h=report["recurring_in_24h"]))
    if pred["applicable"]:
        if pred["predicted"]:
            recs.append(_rec(
                "predicted-in-advance", "info",
                f"The Predictive Agent warned about this {_minutes(pred['lead_time_seconds'])} "
                "before it happened.",
                lead_time_seconds=pred["lead_time_seconds"], risk=pred["predicted"][0]["risk"]))
        else:
            recs.append(_rec(
                "not-predicted", "info",
                f"No predicted failure came before this incident (window: "
                f"{pred['window_minutes']} minutes). Sudden spikes cannot be forecast.",
                window_minutes=pred["window_minutes"]))
    if not recs:
        recs.append(_rec("all-clear", "info", "Handled as designed: nothing to change.",
                         status=inc["status"]))
    return recs
