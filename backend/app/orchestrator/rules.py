"""The decision rules, as plain functions with no database and no LangGraph.

Keeping the rules separate makes them easy to test and easy to explain:
  classify()         one number  -> "ok" / "warning" / "critical"
  plan_incidents()   readings + open incidents -> what to open / update / resolve
  choose_route()     active incidents -> which agent runs next
"""

from typing import Any, Literal

Level = Literal["ok", "warning", "critical"]

# metric -> (warning limit, critical limit), in percent.
# The critical limits equal the Prometheus alert rules (monitoring/prometheus/
# alerts.yml). Prometheus waits 2-5 minutes before alerting; the orchestrator
# reacts on the first reading, because it re-checks every few seconds.
LIMITS: dict[str, tuple[float, float]] = {
    "cpu": (70.0, 85.0),
    "memory": (80.0, 90.0),
    "disk": (80.0, 90.0),
}

# Names used by the Monitoring Agent for the same metrics.
METRIC_FIELDS = {"cpu": "cpu_percent", "memory": "memory_percent", "disk": "disk_percent"}

# What a manual run may ask for. Critical incidents always take priority.
INTENT_ROUTES = ("predict", "deploy", "report")

SEVERITY_RANK = {"warning": 1, "critical": 2}


def classify(metric: str, value: float | None) -> Level | None:
    """Return the level of a reading, or None when there is no reading."""
    if value is None:
        return None  # cannot judge a missing reading, so never call it "ok"
    warning, critical = LIMITS[metric]
    if value >= critical:
        return "critical"
    if value >= warning:
        return "warning"
    return "ok"


def plan_incidents(metrics: dict[str, Any], open_incidents: list[dict]) -> dict[str, list]:
    """Compare readings with the incidents that are already open.

    Returns {"open": [...], "update": [...], "resolve": [...], "active": [...]}
    where "active" is every incident that is open after these changes.
    """
    by_metric = {i["metric"]: i for i in open_incidents}
    plan: dict[str, list] = {"open": [], "update": [], "resolve": [], "active": []}

    for metric, field in METRIC_FIELDS.items():
        value = metrics.get(field)
        level = classify(metric, value)
        existing = by_metric.get(metric)

        if level is None:
            # No reading: leave any open incident alone. It is not proof of recovery.
            if existing:
                plan["active"].append(existing)
        elif level == "ok":
            if existing:
                plan["resolve"].append({**existing, "value": value})
        else:
            limit = LIMITS[metric][0 if level == "warning" else 1]
            if existing is None:
                new = {"severity": level, "metric": metric, "value": value, "threshold": limit}
                plan["open"].append(new)
                plan["active"].append(new)
            else:
                # Keep the stored value current; raise severity if it got worse.
                # (A critical incident that drops to warning keeps its severity
                # until the metric fully recovers.)
                severity = max(existing["severity"], level, key=SEVERITY_RANK.get)
                if severity != existing["severity"] or value != existing["value"]:
                    limit = LIMITS[metric][0 if severity == "warning" else 1]
                    updated = {**existing, "severity": severity, "value": value, "threshold": limit}
                    plan["update"].append(updated)
                    plan["active"].append(updated)
                else:
                    plan["active"].append(existing)
    return plan


def choose_route(
    monitoring_ok: bool, active_incidents: list[dict], intent: str | None
) -> tuple[str, str]:
    """Pick the next agent. Returns (route, reason). First matching rule wins."""
    if not monitoring_ok:
        # Without readings we do not know the real state, so we do not act on
        # old incidents. Report the outage instead.
        return "report", "Monitoring failed, so the state is unknown. Reporting the outage."
    critical = [i for i in active_incidents if i["severity"] == "critical"]
    if critical:
        names = ", ".join(i["metric"] for i in critical)
        return "remediate", f"Critical incident open on: {names}."
    if intent in INTENT_ROUTES:
        return intent, f"Manual request for '{intent}'."
    if active_incidents:
        names = ", ".join(i["metric"] for i in active_incidents)
        return "predict", f"Warning level on: {names}. Checking whether it is getting worse."
    return "report", "All metrics are normal. Routine report."
