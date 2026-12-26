"""SLA tracking (Phase 9): uptime from Prometheus, fix time from the incidents table.

UPTIME
------
Only services that Prometheus really scrapes are measured (MEASURED below).
Every other service is shown as "not measured", never as 100% or 0%.

Time is cut into one-minute slots (longer for reports over more than about a
week, so Prometheus is never asked for more than 10,800 points). For each slot
Prometheus is asked two things about the service's scrape target(s):

    count_over_time(up{job="..."}[1m])   how many scrapes were MADE in that minute
    sum_over_time(up{job="..."}[1m])     how many of them SUCCEEDED (up = 1)

and three kinds of time come out of it:

    no data    no scrape was made at all: this laptop, Docker or Prometheus was
               off (or Prometheus was not keeping data yet). This is NEITHER up
               NOR down. It only lowers "measured", which is always shown.
    up         the share of scrapes that succeeded
    down       the share that failed: Prometheus ran, asked, and got no answer

Why *_over_time and not plain `up`: a plain query fills a gap with the last
value seen for up to 5 minutes, so an outage of Prometheus itself would be
counted as uptime. A range function only counts scrapes that really happened.

demo-app is ONE service with three containers. A slot counts as up when the
healthy versions (v1, v2) together answered: a normal deployment starts the
new version before it stops the old one, so the switch is not downtime.
v3-broken is left out on purpose: it is built so that its /health fails
(SIMULATED FAULT), so its /metrics answering does not mean the app works.

FIX TIME
--------
fix time = resolved_at - opened_at, compared with the service's target for the
incident's severity (fix_target_critical_minutes or _warning_minutes).
An incident that is still open is compared by its age so far.

STATUS
------
Per service: the worst of its uptime status (7 days) and its fix-time status:
    breached          uptime below target, or a fix that missed its target, or
                      an open incident already past its target
    at risk           uptime still at or above target but 80% or more of the
                      allowed downtime used, or an open incident at 80% or more
                      of its fix-time target
    met               everything measured is within target
    not enough data   nothing to judge: uptime not measured (or under 10% of the
                      period measured) and no incidents
"""

import asyncio
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .. import environments
from ..deployment.versions import VERSIONS

# Must match global.scrape_interval in monitoring/prometheus/prometheus.yml.template.
SCRAPE_INTERVAL_SECONDS = 5
BUCKET_SECONDS = 60
# Prometheus refuses a range query of more than 11,000 points. 7 days of
# 1-minute slots is 10,080, so it fits; a 31-day report uses 5-minute slots.
MAX_POINTS = 10_800

# Below this share of the period measured, uptime is "not enough data".
MIN_MEASURED_SHARE = 0.10
# "at risk" from this share of the allowed downtime, or of a fix-time target.
AT_RISK_SHARE = 0.80

STATUS_ORDER = ("met", "at risk", "breached")  # worst last
NOT_ENOUGH = "not enough data"
NOT_MEASURED = "not measured"


@dataclass(frozen=True)
class Measurement:
    job: str  # the Prometheus scrape job
    containers: tuple[str, ...] | None  # only these `container` labels; None = the whole job
    how: str  # in words, for the dashboard and the report


def measurements() -> dict[str, Measurement]:
    """The services Prometheus scrapes, and how. Everything else is not measured."""
    healthy = tuple(v.container for v in VERSIONS.values() if not v.simulated_fault)
    return {
        "node-exporter": Measurement(
            "node", None, 'Prometheus scrapes node-exporter every 5 s (job "node").'),
        "prometheus": Measurement(
            "prometheus", None, 'Prometheus scrapes itself every 5 s (job "prometheus"). While '
            "it is down nothing is recorded, so that time is no data, not downtime."),
        "demo-app": Measurement(
            "containers", healthy, 'Prometheus scrapes each demo version every 5 s (job '
            '"containers"). Up when v1 or v2 answered; v3-broken (SIMULATED FAULT) is not counted.'),
        # Phase 13: each SIMULATED cloud's app, from its own job, never mixed with demo-app.
        **{env.services[0]: Measurement(
            "cloud-sim", env.containers,
            f'Prometheus scrapes {env.name} every 5 s (job "cloud-sim"). SIMULATED cloud: '
            "a container on this computer, really measured.")
           for env in environments.all_environments() if env.simulated},
    }


# --- uptime: from Prometheus answers to numbers ----------------------------------


def bucket_seconds(span_seconds: float) -> int:
    """One minute, or more for a long period, so the query stays under MAX_POINTS."""
    minutes = max(1, math.ceil(span_seconds / MAX_POINTS / 60))
    return max(BUCKET_SECONDS, minutes * 60)


def combine(counts: list[tuple[dict, dict[int, float | None]]],
            sums: list[tuple[dict, dict[int, float | None]]],
            containers: tuple[str, ...] | None, step: int) -> dict[int, tuple[float, float]]:
    """Turn the two Prometheus answers into {slot end: (measured s, up s)}.

    A slot missing from the result had no scrape at all: no data. For several
    targets counted as one service (demo-app), the scrapes made is the largest
    count of any of them (they are all scraped all the time), and the scrapes
    that succeeded is the sum, capped at that count: "any version answered".
    """
    def wanted(labels: dict) -> bool:
        return containers is None or labels.get("container") in containers

    made: dict[int, float] = {}
    for labels, points in counts:
        if wanted(labels):
            for t, v in points.items():
                if v:
                    made[t] = max(made.get(t, 0.0), v)
    succeeded: dict[int, float] = {}
    for labels, points in sums:
        if wanted(labels):
            for t, v in points.items():
                if v is not None:
                    succeeded[t] = succeeded.get(t, 0.0) + v
    expected = step / SCRAPE_INTERVAL_SECONDS
    out = {}
    for t, count in made.items():
        measured = step * min(1.0, count / expected)
        out[t] = (measured, measured * min(1.0, succeeded.get(t, 0.0) / count))
    return out


def summarize(slots: dict[int, tuple[float, float]], start_ts: int, end_ts: int) -> dict:
    """Uptime over [start, end] from the slots that END inside it."""
    period = max(0, end_ts - start_ts)
    inside = [v for t, v in slots.items() if start_ts < t <= end_ts]
    measured = min(period, sum(m for m, _ in inside))
    up = min(measured, sum(u for _, u in inside))
    return {
        "period_seconds": period,
        "measured_seconds": round(measured, 1),
        "no_data_seconds": round(period - measured, 1),
        "up_seconds": round(up, 1),
        "down_seconds": round(measured - up, 1),
        "measured_percent": round(100 * measured / period, 2) if period else None,
        "uptime_percent": round(100 * up / measured, 3) if measured else None,
    }


def uptime_status(summary: dict | None, target: float) -> str:
    if summary is None:
        return NOT_MEASURED
    if not summary["period_seconds"] or \
            summary["measured_seconds"] < MIN_MEASURED_SHARE * summary["period_seconds"]:
        return NOT_ENOUGH
    uptime = summary["uptime_percent"]
    if uptime < target:
        return "breached"
    allowed_down = 100.0 - target
    if allowed_down > 0 and (100.0 - uptime) >= AT_RISK_SHARE * allowed_down:
        return "at risk"
    return "met"


async def fetch_slots(prometheus, start_ts: int, end_ts: int) -> dict[str, dict]:
    """Ask Prometheus about every measured service at once.

    Returns {service: {"slots": {...}, "step": seconds}}. Raises MonitoringError
    if Prometheus cannot answer (the caller shows that, never a number).
    """
    step = bucket_seconds(end_ts - start_ts)
    jobs = measurements()
    first = start_ts + step  # the first slot is (start, start + step]
    # Each job is asked once, even when several services share it (Phase 13:
    # aws-sim-app and azure-sim-app are both in job "cloud-sim").
    names = list(dict.fromkeys(m.job for m in jobs.values()))
    queries = []
    for job in names:
        selector = f'up{{job="{job}"}}[{step}s]'
        queries += [prometheus.query_range_all(f"count_over_time({selector})", first, end_ts, step),
                    prometheus.query_range_all(f"sum_over_time({selector})", first, end_ts, step)]
    answers = await asyncio.gather(*queries)
    by_job = {job: (answers[2 * i], answers[2 * i + 1]) for i, job in enumerate(names)}
    return {name: {"slots": combine(*by_job[m.job], m.containers, step), "step": step}
            for name, m in jobs.items()}


# --- fix time ----------------------------------------------------------------------


def _seconds(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds()


def fix_time(incident: dict, service: dict, now: datetime) -> dict:
    """One incident against its service's fix-time target."""
    severity = incident["severity"]
    target_min = (service["fix_target_critical_minutes"] if severity == "critical"
                  else service["fix_target_warning_minutes"])
    target_s = target_min * 60
    opened = datetime.fromisoformat(incident["opened_at"])
    resolved = (datetime.fromisoformat(incident["resolved_at"])
                if incident.get("resolved_at") else None)
    if resolved is not None:
        seconds = _seconds(opened, resolved)
        result = "met" if seconds <= target_s else "missed"
    else:
        seconds = _seconds(opened, now)
        result = ("past target" if seconds > target_s
                  else "close to target" if seconds >= AT_RISK_SHARE * target_s
                  else "open, within target")
    return {"id": incident["id"], "metric": incident["metric"], "target": incident.get("target"),
            "severity": severity, "status": incident["status"],
            "opened_at": incident["opened_at"], "resolved_at": incident.get("resolved_at"),
            "fix_seconds": round(seconds, 1) if resolved else None,
            "open_seconds": round(seconds, 1) if resolved is None else None,
            "target_minutes": target_min, "result": result}


def fix_status(rows: list[dict]) -> str | None:
    """None when there is nothing to judge (no incidents)."""
    if not rows:
        return None
    results = {r["result"] for r in rows}
    if results & {"missed", "past target"}:
        return "breached"
    if "close to target" in results:
        return "at risk"
    return "met"


def overall(uptime: str, fixes: str | None) -> tuple[str, str]:
    """The service's status, and what it is based on (in words)."""
    parts = []
    if uptime in STATUS_ORDER:
        parts.append(("uptime", uptime))
    if fixes in STATUS_ORDER:
        parts.append(("fix times", fixes))
    if not parts:
        reason = ("uptime not measured" if uptime == NOT_MEASURED
                  else "too little of the period measured" if uptime == NOT_ENOUGH
                  else "uptime unavailable")
        return NOT_ENOUGH, f"{reason}, and no incidents to judge fix times"
    worst = max(parts, key=lambda p: STATUS_ORDER.index(p[1]))[1]
    basis = " and ".join(name for name, _ in parts)
    if uptime == NOT_MEASURED:
        basis += " only (uptime not measured)"
    elif uptime == NOT_ENOUGH:
        basis += " only (too little of the period measured)"
    elif uptime not in STATUS_ORDER:
        basis += " only (uptime unavailable: Prometheus did not answer)"
    elif fixes is None:
        basis += " only (no incidents)"
    return worst, basis


# --- one table for the dashboard and the reports -------------------------------------


def service_rows(services: list[dict], incidents: list[dict], uptime: dict[str, Any],
                 now: datetime, windows: list[str], judge_window: str,
                 uptime_error: str | None = None) -> list[dict]:
    """The SLA table: one row per service.

    `uptime` = {window: {service: summary}} for each window in `windows`; a
    service missing from it is not measured. `judge_window` is the window whose
    uptime decides the status. `incidents` are the ones to judge fix times on.
    """
    from .catalog import service_for_incident

    how = measurements()
    by_service: dict[str, list[dict]] = {}
    for inc in incidents:
        name = service_for_incident(inc["metric"], inc.get("target"))
        if name:
            by_service.setdefault(name, []).append(inc)
    rows = []
    for s in services:
        measured = s["name"] in how
        per_window = {}
        for w in windows:
            summary = (uptime.get(w) or {}).get(s["name"]) if measured and not uptime_error else None
            status = uptime_status(summary, s["uptime_target_percent"]) if summary else (
                NOT_MEASURED if not measured else "unavailable")
            per_window[w] = {**(summary or {}), "status": status}
        fixes = [fix_time(i, s, now) for i in by_service.get(s["name"], [])]
        f_status = fix_status(fixes)
        u_status = per_window[judge_window]["status"]
        status, basis = overall(u_status, f_status)
        counts = {k: sum(1 for f in fixes if f["result"] == k)
                  for k in ("met", "missed", "open, within target", "close to target",
                            "past target")}
        rows.append({
            "name": s["name"], "type": s["type"], "importance": s["importance"],
            "owner": s["owner"], "depends_on": s["depends_on"],
            "uptime_target_percent": s["uptime_target_percent"],
            "fix_target_critical_minutes": s["fix_target_critical_minutes"],
            "fix_target_warning_minutes": s["fix_target_warning_minutes"],
            "measured_by": how[s["name"]].how if measured else None,
            "uptime": per_window,
            "fix_times": {"status": f_status, "counts": counts, "total": len(fixes),
                          "incidents": sorted(fixes, key=lambda f: f["id"], reverse=True)[:50]},
            "status": status, "status_basis": basis,
        })
    return rows
