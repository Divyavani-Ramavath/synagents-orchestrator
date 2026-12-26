"""Puts query results together into one report: a JSON-ready dict plus a summary.

Two kinds:
  build_period_report    daily summary or custom range
  build_incident_report  one incident, from detection to recovery

Both run inside ONE database session (one transaction), so every section of
a report sees the database at the same moment and the sections agree.

What is computed here rather than in SQL, and why:
  * mean time to resolve: a difference of two timestamps, which PostgreSQL and
    the tests' SQLite write differently in SQL;
  * monitoring gaps: comparing each reading with the one before it;
  * chart buckets: averages over 15-minute (or longer) slots, for the PDF.
Each of these starts from rows returned by queries.py, nothing else.
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from .. import environments
from ..cmdb import catalog, sla
from ..db import repository
from ..deployment.versions import DEMO_CONTAINERS, VERSIONS
from ..limits import CONTAINER_LIMITS, LIMITS
from ..resources import advice
from . import queries as q
from . import recommendations
from .periods import Period, zone

NO_DATA = "No data for this period"

# How long after a predicted failure a real incident on the same metric still
# counts as "followed by a real incident". Also the window before an incident
# in which a prediction counts as a warning for it.
DEFAULT_PREDICTION_WINDOW_MINUTES = 60
# Metrics the Predictive Agent forecasts AND that have incident limits.
PREDICTABLE = (*LIMITS, *CONTAINER_LIMITS)
# Nice chart slot sizes, in minutes; the smallest that gives <= 120 points wins.
BUCKETS = (1, 5, 15, 30, 60, 120, 240, 360, 720, 1440)
MAX_POINTS = 120
# Versions that are broken on purpose (Phase 5's SIMULATED FAULT).
SIMULATED_VERSIONS = {v.version for v in VERSIONS.values() if v.simulated_fault}


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _seconds(a: datetime | None, b: datetime | None) -> float | None:
    return None if a is None or b is None else (b - a).total_seconds()


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


# --- the pieces ---------------------------------------------------------------


def find_gaps(times: list[datetime], start: datetime, end: datetime,
              gap_seconds: float) -> dict[str, Any]:
    """Stretches with no reading for longer than `gap_seconds`.

    The edges count too: from the start of the period to the first reading,
    and from the last reading to the end (or to "now" for a partial period).
    """
    span = (end - start).total_seconds()
    if span <= 0:
        return {"coverage_percent": None, "gap_seconds": 0.0, "longest_gap_seconds": 0.0,
                "gaps": []}
    marks = [start, *times, end]
    gaps = []
    for before, after in zip(marks, marks[1:]):
        length = (after - before).total_seconds()
        if length > gap_seconds:
            gaps.append({"from": _iso(before), "to": _iso(after), "seconds": round(length, 1)})
    total = sum(g["seconds"] for g in gaps)
    return {
        "coverage_percent": round(max(0.0, 100.0 * (1 - total / span)), 2),
        "gap_seconds": round(total, 1),
        "longest_gap_seconds": max((g["seconds"] for g in gaps), default=0.0),
        "gaps": gaps[:50],  # the 50 earliest; the totals above count all of them
        "gaps_total": len(gaps),
    }


def bucket_series(rows: list[dict], start: datetime, end: datetime) -> dict[str, Any]:
    """Average each metric over equal time slots, for the charts."""
    minutes = (end - start).total_seconds() / 60
    size = next((b for b in BUCKETS if minutes / b <= MAX_POINTS), BUCKETS[-1])
    slots: dict[int, dict[str, list[float]]] = {}
    for row in rows:
        index = int((row["t"] - start).total_seconds() // (size * 60))
        slot = slots.setdefault(index, {name: [] for name in q.METRICS})
        for name in q.METRICS:
            if row[name] is not None:
                slot[name].append(row[name])
    points = [
        {"t": _iso(start + timedelta(minutes=size * i)),
         **{name: (None if not values[name] else round(_mean(values[name]), 3))
            for name in q.METRICS}}
        for i, values in sorted(slots.items())
    ]
    return {"bucket_minutes": size, "points": points}


def _incidents_section(rows: list[dict], counts: dict[str, dict]) -> dict[str, Any]:
    resolved = [r for r in rows if r["resolved_at"] is not None]
    durations = [_seconds(r["opened_at"], r["resolved_at"]) for r in resolved]
    on_demo = [r for r in rows if r["target"] in DEMO_CONTAINERS]
    return {
        "total": len(rows),
        "by_severity": {"critical": counts["by_severity"].get("critical", 0),
                        "warning": counts["by_severity"].get("warning", 0)},
        "by_metric": counts["by_metric"],
        "resolved": len(resolved),
        "still_open": counts["by_status"].get("open", 0),
        "mean_time_to_resolve_seconds": None if not durations else round(_mean(durations), 1),
        "longest_to_resolve_seconds": None if not durations else round(max(durations), 1),
        "on_demo_app_simulated": len(on_demo),
        "list": [
            {**{k: v for k, v in r.items() if k not in ("opened_at", "resolved_at")},
             "opened_at": _iso(r["opened_at"]), "resolved_at": _iso(r["resolved_at"]),
             "seconds_to_resolve": _seconds(r["opened_at"], r["resolved_at"]),
             "simulated": r["target"] in DEMO_CONTAINERS}
            for r in rows[:100]
        ],
        "no_data": NO_DATA if not rows else None,
    }


def _predictions_section(predicted: list[dict], incidents: list[dict], later: list[dict],
                         scores: dict[str, Any], window: timedelta) -> dict[str, Any]:
    """Which forecasts came true, and which incidents came with no forecast."""
    # `later` = incidents from the period start up to one window after its end,
    # so a prediction made late in the period can still be matched.
    followed = []
    for p in predicted:
        match = next((i for i in later
                      if i["metric"] == p["metric"] and i["target"] == p["target"]
                      and p["opened_at"] <= i["opened_at"] <= p["opened_at"] + window), None)
        followed.append({"id": p["id"], "metric": p["metric"], "target": p["target"],
                         "severity": p["severity"],
                         "risk": p["risk"], "opened_at": _iso(p["opened_at"]),
                         "followed_by_incident": None if match is None else match["id"]})
    forecastable = [i for i in incidents if i["metric"] in PREDICTABLE]
    unwarned = [i for i in forecastable
                if not any(p["metric"] == i["metric"] and p["target"] == i["target"]
                           and i["opened_at"] - window <= p["opened_at"] <= i["opened_at"]
                           for p in predicted)]
    return {
        "opened": len(predicted),
        "followed_by_incident": sum(1 for f in followed if f["followed_by_incident"]),
        "not_followed": sum(1 for f in followed if not f["followed_by_incident"]),
        "incidents_without_warning": len(unwarned),
        "window_minutes": int(window.total_seconds() // 60),
        "risk_scores": scores,
        "list": followed[:100],
        "no_data": NO_DATA if not predicted and not scores["scores"] else None,
    }


def _remediation_section(counts: dict[str, Any]) -> dict[str, Any]:
    by_status = {s: counts["by_status"].get(s, 0) for s in q.REMEDIATION_STATUSES}
    total = sum(counts["by_status"].values())
    return {
        "total": total, "by_status": by_status, "approved": counts["approved"],
        "rejected": by_status["rejected"], "expired": by_status["expired"],
        "succeeded": by_status["succeeded"], "failed": by_status["failed"],
        "not_needed": by_status["not_needed"],
        "dry_run": counts["dry_run"], "auto_run_read_only": counts["auto_run_read_only"],
        "by_target": counts["by_target"],
        "no_data": NO_DATA if not total else None,
    }


def _deployments_section(rows: list[dict], counts: dict[str, Any]) -> dict[str, Any]:
    deploys = [r for r in rows if r["kind"] == "deploy"]
    simulated = [r for r in rows if r["to_version"] in SIMULATED_VERSIONS]
    return {
        "total": len(rows),
        "deployments": len(deploys),
        "manual_rollbacks": counts["by_kind"].get("rollback", 0),
        "automatic_rollbacks": sum(1 for r in deploys if r["status"] == "rolled_back"),
        "by_status": {s: counts["by_status"].get(s, 0) for s in q.DEPLOYMENT_STATUSES},
        "by_version": counts["by_version"],
        "blocked_requests": counts["blocked_requests"],
        "simulated_fault_versions": len(simulated),
        "list": [{**r, "requested_at": _iso(r["requested_at"]),
                  "finished_at": _iso(r["finished_at"]),
                  "simulated": r["to_version"] in SIMULATED_VERSIONS} for r in rows[:100]],
        "no_data": NO_DATA if not rows and not counts["blocked_requests"] else None,
    }


def _iso_incident(row: dict) -> dict:
    return {**row, "opened_at": _iso(row["opened_at"]), "resolved_at": _iso(row["resolved_at"])}


def _sla_section(session: Session, incidents: list[dict], now: datetime,
                 sla_input: dict | None) -> dict[str, Any]:
    """Phase 9: uptime over the period (from Prometheus, fetched before this
    session opened) and fix times of the incidents that opened in it."""
    services = repository.list_services(session)
    sla_input = sla_input or {"uptime": {}, "error": "Uptime was not fetched for this report.",
                              "step_seconds": None}
    if not services:
        return {"no_data": "No services in the CMDB yet", "services": [],
                "uptime_error": sla_input["error"], "slot_seconds": sla_input["step_seconds"]}
    rows = sla.service_rows(services, [_iso_incident(i) for i in incidents],
                            {"period": sla_input["uptime"]}, now, ["period"], "period",
                            uptime_error=sla_input["error"])
    return {"no_data": None, "services": rows, "uptime_error": sla_input["error"],
            "slot_seconds": sla_input["step_seconds"],
            "min_measured_percent": round(100 * sla.MIN_MEASURED_SHARE),
            "at_risk_percent": round(100 * sla.AT_RISK_SHARE)}


def _incident_sla(session: Session, inc: dict, now: datetime) -> dict[str, Any]:
    """Phase 9: the incident's service, and its fix time against that service's target."""
    name = catalog.service_for_incident(inc["metric"], inc["target"])
    service = repository.get_service(session, name) if name else None
    if service is None:
        return {"service": name, "no_data": "No service in the CMDB matches this incident"}
    return {"service": name, "importance": service["importance"], "owner": service["owner"],
            "no_data": None, **sla.fix_time(_iso_incident(inc), service, now)}


def _resources_section(session: Session, start: datetime, end: datetime,
                       rules: advice.Rules | None) -> dict[str, Any]:
    """Phase 10: CPU and memory per service over the period, from resource_samples.

    ADVICE ONLY, like the Resources page. Samples are kept 7 days, so an older
    period has no data. No chart series is stored, to keep the report small.
    """
    rules = rules or advice.Rules()
    services = repository.list_services(session)
    samples = repository.resource_samples(session, start, end)
    faults = repository.container_fault_windows(session, tuple(CONTAINER_LIMITS), start, end)
    if not services or not samples:
        return {"no_data": NO_DATA if services else "No services in the CMDB yet",
                "advice_only": "Advice only. Nothing is changed automatically.",
                "services": [], "rules": rules.to_dict()}
    table = advice.advise(services, samples, faults, end.timestamp(), rules,
                          {"period": (start.timestamp(), end.timestamp())}, "period")
    for row in table["services"]:
        row.pop("chart", None)
    return {"no_data": None, "advice_only": "Advice only. Nothing is changed automatically.",
            "rules": rules.to_dict(), **table}


def _simulated_notes(report: dict[str, Any]) -> list[str]:
    """Everything in the report that came from a simulation, said plainly."""
    notes = []
    if report["incidents"]["on_demo_app_simulated"]:
        notes.append(f"SIMULATED: {report['incidents']['on_demo_app_simulated']} incident(s) "
                     "were on the demo app, whose load comes from its SIMULATED FAULT button.")
    if report["deployments"]["simulated_fault_versions"]:
        notes.append(f"SIMULATED: {report['deployments']['simulated_fault_versions']} "
                     "deployment(s) were of v3-broken, a version built broken on purpose "
                     "(SIMULATED FAULT) to show the automatic rollback.")
    if report["remediation"]["dry_run"]:
        notes.append(f"DRY RUN: {report['remediation']['dry_run']} remediation action(s) "
                     "were dry runs; nothing was changed.")
    if report["incidents"]["by_metric"].get("cpu"):
        notes.append("Host CPU load started with scripts/demo-load.ps1 is SIMULATED work; the "
                     "stored readings cannot tell it apart from real work, so host incidents are "
                     "not labelled either way.")
    return notes


# --- period report ------------------------------------------------------------


def build_period_report(session: Session, period: Period, now: datetime,
                        poll_interval_seconds: int,
                        window_minutes: int = DEFAULT_PREDICTION_WINDOW_MINUTES,
                        sla_input: dict | None = None,
                        resource_rules: advice.Rules | None = None) -> dict[str, Any]:
    start, end, seen_to = period.start, period.end, period.observed_end
    window = timedelta(minutes=window_minutes)

    metrics = q.metric_stats(session, start, end)
    for m in metrics["metrics"].values():
        m["no_data"] = NO_DATA if not m["readings"] else None
    # A gap is three missed readings in a row: one late run is not a gap.
    gaps = find_gaps(q.reading_times(session, start, seen_to), start, seen_to,
                     3 * poll_interval_seconds)
    monitoring = {**gaps, **q.monitoring_failures(session, start, end),
                  "snapshots": metrics["snapshots"],
                  "expected_interval_seconds": poll_interval_seconds}

    incident_rows = q.incidents_opened(session, start, end)
    report: dict[str, Any] = {
        "type": period.kind,
        "period": period.to_dict(),
        "generated_at": now.isoformat(),
        "metrics": metrics,
        "monitoring": monitoring,
        "incidents": _incidents_section(incident_rows, q.incident_counts(session, start, end)),
        "predictions": _predictions_section(
            q.predicted_opened(session, start, end), incident_rows,
            q.incidents_opened(session, start, end + window),
            q.risk_scores(session, start, end), window),
        "remediation": _remediation_section(q.remediation_counts(session, start, end)),
        "deployments": _deployments_section(q.deployment_rows(session, start, end),
                                            q.deployment_counts(session, start, end)),
        "series": bucket_series(q.series(session, start, end), start, end),
        "sla": _sla_section(session, incident_rows, now, sla_input),
        "resources": _resources_section(session, start, seen_to, resource_rules),
    }
    report["no_data"] = not any((metrics["snapshots"], report["incidents"]["total"],
                                 report["predictions"]["opened"], report["remediation"]["total"],
                                 report["deployments"]["total"]))
    report["simulated"] = _simulated_notes(report)
    report["recommendations"] = recommendations.for_period(report)
    return report


def _fmt_seconds(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


def period_summary(report: dict[str, Any]) -> str:
    """A few sentences for the list and the top of the report. Numbers only from `report`."""
    if report["no_data"]:
        return f"{report['period']['label']}: {NO_DATA}."
    tz = zone(report["period"]["timezone"])
    local = lambda iso: datetime.fromisoformat(iso).astimezone(tz).strftime("%H:%M")  # noqa: E731
    mon, inc = report["monitoring"], report["incidents"]
    parts = [f"{report['period']['label']}."]
    parts.append(f"Monitoring covered {mon['coverage_percent']:.1f}% of the period "
                 f"({mon['snapshots']:,} readings)." if mon["snapshots"]
                 else f"Metrics: {NO_DATA}.")
    cpu = report["metrics"]["metrics"]["cpu"]
    if cpu["readings"]:
        parts.append(f"CPU averaged {cpu['average']:.1f}% (peak {cpu['peak']:.1f}% at "
                     f"{local(cpu['peak_at'])}).")
    if inc["total"]:
        parts.append(f"{inc['total']} incident(s) ({inc['by_severity']['critical']} critical, "
                     f"{inc['by_severity']['warning']} warning)"
                     + (f", mean time to resolve {_fmt_seconds(inc['mean_time_to_resolve_seconds'])}."
                        if inc["resolved"] else ", none resolved yet."))
    else:
        parts.append("No incidents opened.")
    pred = report["predictions"]
    if pred["opened"]:
        parts.append(f"{pred['opened']} predicted failure(s), {pred['followed_by_incident']} "
                     "followed by a real incident.")
    rem = report["remediation"]
    if rem["total"]:
        parts.append(f"Remediation: {rem['total']} proposed, {rem['approved']} approved, "
                     f"{rem['rejected']} rejected, {rem['expired']} expired; "
                     f"{rem['succeeded']} succeeded, {rem['failed']} failed"
                     + (f", {rem['not_needed']} not needed (already recovered)"
                        if rem["not_needed"] else "") + ".")
    dep = report["deployments"]
    if dep["total"]:
        parts.append(f"Deployments: {dep['deployments']} deployment(s) and "
                     f"{dep['manual_rollbacks']} manual rollback(s); "
                     f"{dep['by_status']['succeeded']} succeeded, "
                     f"{dep['automatic_rollbacks']} rolled back automatically.")
    warnings = sum(1 for r in report["recommendations"] if r["level"] == "warning")
    parts.append(f"{len(report['recommendations'])} recommendation(s), {warnings} warning(s).")
    return " ".join(parts)


# --- incident report ----------------------------------------------------------


NO_LOG_LINES = "No log lines found"
LOG_LINES_IN_REPORT = 20


def _incident_logs(session: Session, incident_id: int) -> dict[str, Any]:
    """Phase 13: the log lines attached to this incident, as evidence.

    A short count by level, and at most LOG_LINES_IN_REPORT lines. The text
    was cleaned and cut when it was saved; it is shown only as plain text.
    """
    ev = repository.log_evidence_for(session, incident_id)
    if ev is None:
        return {"collected": False, "counts": {}, "total": None, "lines": [],
                "message": "Log lines not collected (Loki was not configured, or the "
                           "incident is older than Phase 13)."}
    message = ev["error"] or (NO_LOG_LINES if ev["total"] == 0 else None)
    return {"collected": ev["error"] is None, "window_start": ev["window_start"],
            "window_end": ev["window_end"], "environment": ev["environment"],
            "service": ev["service"], "query": ev["query"], "counts": ev["counts"],
            "total": ev["total"] if ev["error"] is None else None,
            "truncated": ev["truncated"], "lines": ev["lines"][:LOG_LINES_IN_REPORT],
            "message": message}


def logs_summary(logs: dict[str, Any]) -> str:
    if logs["message"] and not logs["total"]:
        return logs["message"] + "."
    order = ("error", "warning", "info", "debug", "unknown")
    counts = ", ".join(f"{logs['counts'][k]} {k}" for k in order if logs["counts"].get(k))
    return f"Log lines in the 5 minutes before: {logs['total']} ({counts})."


# Phase 14: a fix in one of these states has no result yet.
UNFINISHED = ("proposed", "approved", "running")


def build_incident_report(session: Session, incident_id: int, now: datetime,
                          tz_name: str, poll_interval_seconds: int,
                          window_minutes: int = DEFAULT_PREDICTION_WINDOW_MINUTES) -> dict | None:
    inc = q.incident(session, incident_id)
    if inc is None:
        return None
    window = timedelta(minutes=window_minutes)
    opened, resolved = inc["opened_at"], inc["resolved_at"]
    until = resolved or now
    label = inc["metric"] + (f" ({inc['target']})" if inc["target"] else "")
    limits = LIMITS.get(inc["metric"]) or CONTAINER_LIMITS.get(inc["metric"])
    timeline: list[dict[str, Any]] = []

    def add(at: datetime | None, stage: str, text: str, **extra: Any) -> None:
        if at is not None:
            timeline.append({"at": at, "stage": stage, "text": text, **extra})

    # Prediction: the host metrics and each container's CPU are forecast.
    applicable = inc["metric"] in PREDICTABLE
    predicted = (q.predicted_before(session, inc["metric"], inc["target"], opened, window)
                 if applicable else [])
    for p in predicted:
        add(p["opened_at"], "prediction",
            f"Predicted failure for {label} at risk {p['risk']:.0f}/100 "
            f"({p['severity']}). {p['reason']}")

    # Detection: the value at the moment it opened is in that run's event; the
    # incident row itself holds the LATEST value (the recovered one, once closed).
    detected = next((e for e in q.analyze_events_near(session, opened)
                     if e["message"].startswith("Incident opened")
                     and (e["details"] or {}).get("metric") == inc["metric"]
                     and (e["details"] or {}).get("target") == inc["target"]), None)
    first_value = (detected or {}).get("details", {}).get("value")
    add(opened, "detection",
        f"Detected: {label} at "
        + (f"{first_value:.1f}%" if first_value is not None else "an unrecorded value")
        + f", over its {inc['threshold']:g}% limit ({inc['severity']} as last recorded).",
        value=first_value)

    actions = q.remediation_for(session, incident_id)
    for a in actions:
        what = f"#{a['id']} {a['action']} on {a['target']}" + (" (DRY RUN)" if a["dry_run"] else "")
        add(a["proposed_at"], "proposal", f"Fix proposed: {what}, risk {a['risk']}. {a['reason']}")
        if a["status"] == "rejected":
            add(a["decided_at"], "approval", f"Rejected by {a['approver']}: {what}. "
                + (a["decision_note"] or "No note."))
        elif a["status"] == "expired":
            add(a["decided_at"] or a["expires_at"], "approval",
                f"Expired: nobody answered {what} in time. It never ran.")
        elif a["approver"]:
            add(a["decided_at"], "approval", f"Approved by {a['approver']}: {what}.")
            if a["status"] == "not_needed":
                add(a["finished_at"], "action", f"Not run: {what}. "
                    + (a.get("verification") or "It had already recovered."))
        elif a["read_only"]:
            add(a["started_at"], "approval", f"Ran without approval (read-only): {what}.")
        add(a["executed_at"], "action", f"Action carried out: {what}.")
        if a["status"] in ("succeeded", "failed", "dry_run"):
            before = "unknown" if a["before"] is None else f"{a['before']:.1f}%"
            after = "unknown" if a["after"] is None else f"{a['after']:.1f}%"
            add(a["finished_at"], "verification",
                f"Verification {a['status'].upper()}: {before} before, {after} after. "
                + (a["verification"] or a["error"] or ""))
        if a["status"] in UNFINISHED:
            # Phase 14: the report waited for it, and the limit passed.
            add(now, "verification", f"Result not known yet: {what} was still "
                                     f"{a['status']} when this report was made.")
    for d in q.deployments_for(session, incident_id):
        add(d["finished_at"] or d["requested_at"], "deployment",
            f"Deployment #{d['id']} ({d['from_version']} -> {d['to_version']}) {d['status']}. "
            + (d["error"] or ""))
    if resolved:
        add(resolved, "recovery", f"Recovered: {label} back to {inc['value']:.1f}%. "
                                  "Incident resolved.")
    else:
        add(now, "open", f"Still open at {now.isoformat(timespec='seconds')}: latest value "
                         f"{inc['value']:.1f}%.")
    timeline.sort(key=lambda e: e["at"])

    # The host metric during the incident, if it is one that is stored.
    host_metric = inc["metric"] in q.METRICS
    during = q.metric_stats(session, opened, until + timedelta(seconds=1)) if host_metric else None
    series = (bucket_series(q.series(session, opened - timedelta(minutes=5),
                                     until + timedelta(minutes=5)),
                            opened - timedelta(minutes=5), until + timedelta(minutes=5))
              if host_metric else {"bucket_minutes": None, "points": []})

    decided = next((a["decided_at"] for a in actions if a["decided_at"]), None)
    report: dict[str, Any] = {
        "type": "incident",
        "period": {"kind": "incident", "start": opened.isoformat(), "end": until.isoformat(),
                   "timezone": tz_name, "partial": resolved is None,
                   "observed_end": until.isoformat(),
                   "label": f"Incident #{inc['id']}: {label}"},
        "generated_at": now.isoformat(),
        "incident": {**{k: v for k, v in inc.items() if k not in ("opened_at", "resolved_at")},
                     "opened_at": _iso(opened), "resolved_at": _iso(resolved),
                     "first_value": first_value, "warning_limit": limits[0] if limits else None,
                     "critical_limit": limits[1] if limits else None,
                     "simulated": (inc["target"] in DEMO_CONTAINERS
                                   or inc["target"] in environments.simulated_containers())},
        "timeline": [{**e, "at": _iso(e["at"])} for e in timeline],
        "durations": {
            "time_to_resolve_seconds": _seconds(opened, resolved),
            "time_to_first_proposal_seconds": _seconds(opened, actions[0]["proposed_at"])
            if actions else None,
            "time_to_decision_seconds": _seconds(opened, decided),
        },
        "prediction": {"applicable": applicable, "window_minutes": window_minutes,
                       "predicted": [{**p, "opened_at": _iso(p["opened_at"]),
                                      "resolved_at": _iso(p["resolved_at"])} for p in predicted],
                       "lead_time_seconds": _seconds(predicted[0]["opened_at"], opened)
                       if predicted else None},
        "remediation": [{**a, **{k: _iso(a[k]) for k in a if k.endswith("_at")}}
                        for a in actions],
        "metric_during_incident": (
            {"metric": inc["metric"], **during["metrics"][inc["metric"]],
             "readings_in_window": during["snapshots"]}
            if host_metric else
            {"metric": inc["metric"], "no_data": NO_DATA,
             "note": "Container CPU is checked on every run but not stored per reading; only "
                     "the incident's own values are known."}),
        "series": series,
        "recurring_in_24h": q.same_metric_incidents(session, inc["metric"], inc["target"],
                                                    opened - timedelta(hours=24),
                                                    opened + timedelta(seconds=1)),
        "sla": _incident_sla(session, inc, now),
        # Phase 13: which environment, and its own log lines as evidence.
        "environment": _incident_environment(inc),
        "logs": _incident_logs(session, inc["id"]),
    }
    if host_metric and not report["metric_during_incident"]["readings"]:
        report["metric_during_incident"]["no_data"] = NO_DATA
    report["simulated"] = ([f"SIMULATED: this incident was on the demo app "
                            f"({inc['target']}), whose load comes from its SIMULATED FAULT "
                            "button."] if inc["target"] in DEMO_CONTAINERS else [])
    if report["environment"]["simulated"]:
        report["simulated"].append(
            f"SIMULATED cloud: environment {report['environment']['name']} "
            f"({report['environment']['style']}) is a container on this computer. Its CPU "
            "was really measured; only the cloud is simulated. Its load comes from its "
            "SIMULATED FAULT button.")
    report["recommendations"] = recommendations.for_incident(report)
    return report


def incident_summary(report: dict[str, Any]) -> str:
    inc, d = report["incident"], report["durations"]
    label = inc["metric"] + (f" ({inc['target']})" if inc["target"] else "")
    parts = [f"Incident #{inc['id']}: {label}, {inc['severity']}."]
    if inc["status"] == "resolved":
        parts.append(f"Resolved after {_fmt_seconds(d['time_to_resolve_seconds'])}.")
    else:
        parts.append("Still open.")
    pred = report["prediction"]
    if pred["applicable"]:
        parts.append(f"Predicted {_fmt_seconds(pred['lead_time_seconds'])} in advance."
                     if pred["predicted"] else "Not predicted in advance.")
    if report["remediation"]:
        statuses = ", ".join(f"#{a['id']} {a['status']}"
                             + (" (result not known yet)" if a["status"] in UNFINISHED else "")
                             for a in report["remediation"])
        parts.append(f"Remediation: {statuses}.")
    else:
        parts.append("No fix was proposed.")
    if inc["simulated"]:
        parts.append("SIMULATED FAULT target.")
    env = report.get("environment")
    if env and env["simulated"]:
        parts.append(f"Environment {env['name']} (SIMULATED cloud).")
    if report.get("logs"):
        parts.append(logs_summary(report["logs"]))
    return " ".join(parts)


def _incident_environment(inc: dict) -> dict[str, Any]:
    env = environments.by_name(environments.environment_for(inc["metric"], inc["target"]))
    return {"name": env.name, "simulated": env.simulated, "label": env.label,
            "provider": env.provider, "style": env.style}


def round_floats(value: Any, digits: int = 3) -> Any:
    """Rounds every float in a report, so the stored JSON stays readable."""
    if isinstance(value, float):
        return round(value, digits)
    if isinstance(value, dict):
        return {k: round_floats(v, digits) for k, v in value.items()}
    if isinstance(value, list):
        return [round_floats(v, digits) for v in value]
    return value

