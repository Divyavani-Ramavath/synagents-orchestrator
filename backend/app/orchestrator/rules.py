"""The decision rules, as plain functions with no database and no LangGraph.

Keeping the rules separate makes them easy to test and easy to explain:
  classify()                   one number  -> "ok" / "warning" / "critical"
  plan_incidents()             readings + open incidents -> open / update / resolve
  plan_container_incidents()   the same, for each measured container (Phase 4)
  plan_predicted_incidents()   risk scores + open predictions -> the same, for
                               problems that have not happened yet (Phase 3)
  choose_route()               what is wrong -> which agent runs next
"""

from typing import Any, Literal

from ..limits import CONTAINER_LIMITS, LIMITS, METRIC_FIELDS
from ..ml.risk import CRITICAL_AT, OPEN_AT, RESOLVE_BELOW, RUNS_TO_CONFIRM, risk_key

Level = Literal["ok", "warning", "critical"]

# Re-exported so that `from . import rules; rules.LIMITS` keeps working.
__all__ = [
    "LIMITS", "METRIC_FIELDS", "OPEN_AT", "RESOLVE_BELOW", "CRITICAL_AT",
    "CONTAINER_LIMITS", "classify", "plan_incidents", "plan_container_incidents",
    "merge_plans", "plan_predicted_incidents", "choose_route",
]

# What a manual run may ask for. "predict" is not in the list: since Phase 3
# the predictive agent runs on every cycle, so asking for it has no meaning.
# Critical incidents and predicted failures always take priority.
INTENT_ROUTES = ("deploy", "report")

SEVERITY_RANK = {"warning": 1, "critical": 2}


# Every metric that can open an incident: host-wide ones and per-container ones.
ALL_LIMITS = {**LIMITS, **CONTAINER_LIMITS}


def classify(metric: str, value: float | None) -> Level | None:
    """Return the level of a reading, or None when there is no reading."""
    if value is None:
        return None  # cannot judge a missing reading, so never call it "ok"
    warning, critical = ALL_LIMITS[metric]
    if value >= critical:
        return "critical"
    if value >= warning:
        return "warning"
    return "ok"


def _empty_plan() -> dict[str, list]:
    return {"open": [], "update": [], "resolve": [], "active": []}


def _plan_one(plan: dict[str, list], metric: str, value: float | None,
              existing: dict | None, target: str | None = None) -> None:
    """Add the decision for ONE metric (of the host, or of one container) to `plan`."""
    level = classify(metric, value)
    if level is None:
        # No reading: leave any open incident alone. It is not proof of recovery.
        if existing:
            plan["active"].append(existing)
    elif level == "ok":
        if existing:
            plan["resolve"].append({**existing, "value": value})
    else:
        limits = ALL_LIMITS[metric]
        limit = limits[0 if level == "warning" else 1]
        if existing is None:
            new = {"severity": level, "metric": metric, "target": target,
                   "value": value, "threshold": limit}
            plan["open"].append(new)
            plan["active"].append(new)
        else:
            # Keep the stored value current; raise severity if it got worse.
            # (A critical incident that drops to warning keeps its severity
            # until the metric fully recovers.)
            severity = max(existing["severity"], level, key=SEVERITY_RANK.get)
            if severity != existing["severity"] or value != existing["value"]:
                limit = limits[0 if severity == "warning" else 1]
                updated = {**existing, "severity": severity, "value": value, "threshold": limit}
                plan["update"].append(updated)
                plan["active"].append(updated)
            else:
                plan["active"].append(existing)


def plan_incidents(metrics: dict[str, Any], open_incidents: list[dict]) -> dict[str, list]:
    """Compare the HOST readings with the host incidents that are already open.

    Returns {"open": [...], "update": [...], "resolve": [...], "active": [...]}
    where "active" is every incident that is open after these changes.
    Container incidents (those with a target) are left to plan_container_incidents().
    """
    by_metric = {i["metric"]: i for i in open_incidents if not i.get("target")}
    plan = _empty_plan()
    for metric, field in METRIC_FIELDS.items():
        _plan_one(plan, metric, metrics.get(field), by_metric.get(metric))
    return plan


def plan_container_incidents(containers: list[dict], open_incidents: list[dict]) -> dict[str, list]:
    """The same rules, per measured container (Phase 4).

    `containers` is the Monitoring Agent's list: [{"name", "cpu_percent"}].
    A container that is missing from the list (stopped, or restarting) gives no
    reading, so its open incident stays open - exactly like a host metric.
    """
    by_target = {i["target"]: i for i in open_incidents
                 if i.get("target") and i["metric"] == "container_cpu"}
    plan = _empty_plan()
    for container in containers:
        name = container["name"]
        _plan_one(plan, "container_cpu", container["cpu_percent"], by_target.pop(name, None), name)
    plan["active"].extend(by_target.values())  # no reading this run
    return plan


def merge_plans(*plans: dict[str, list]) -> dict[str, list]:
    merged = _empty_plan()
    for plan in plans:
        for key in merged:
            merged[key].extend(plan[key])
    return merged


def plan_predicted_incidents(
    prediction: dict[str, Any] | None,
    open_predicted: list[dict],
    recent_risks: dict[str, list[float]] | None = None,
    active_incidents: list[dict] | None = None,
) -> dict[str, list]:
    """Decide which predicted failures to open, update or close.

    A predicted incident is a warning about something that has NOT happened
    yet. Two things stop it from flapping:

      * a gap between the levels: it opens at OPEN_AT but only closes below
        RESOLVE_BELOW, which is a good deal lower;
      * a confirmation delay: RUNS_TO_CONFIRM runs in a row must agree before
        it opens or closes, so one odd reading changes nothing.

    `recent_risks` holds the risk for each metric (or container, see
    risk_key) from the previous runs, newest first. Without it, nothing opens: an unconfirmed spike is not a
    prediction.

    A prediction about a container leads to a proposed RESTART, so opening one
    needs more: the trend must be heading for the limit (_container_is_climbing),
    and the container must not already have an open incident. By then the
    failure has happened, and a second proposal could go around a human's "no".

    Returns the same shape as plan_incidents().
    """
    plan: dict[str, list] = {"open": [], "update": [], "resolve": [], "active": []}
    if prediction is None:
        # No prediction this run (monitoring failed, or the agent was skipped).
        # A missing score is not evidence that the risk has gone away.
        plan["active"] = list(open_predicted)
        return plan

    recent_risks = recent_risks or {}
    happening = {risk_key(i["metric"], i.get("target")) for i in active_incidents or []}
    by_key = {risk_key(p["metric"], p.get("target")): p for p in open_predicted}
    scored = {risk_key(r["metric"], r.get("target")): r for r in prediction["metrics"]}

    for key, result in scored.items():
        risk_now = result["risk"]
        existing = by_key.get(key)
        row = {
            "metric": result["metric"],
            "target": result.get("target"),
            "value": result.get("value"),
            "risk": risk_now,
            "severity": "critical" if risk_now >= CRITICAL_AT else "warning",
            "reason": result["reason"],
            "predicted_time_to_failure_seconds": result["predicted_time_to_failure_seconds"],
            "model_version": prediction["model_version"],
        }
        previous = recent_risks.get(key, [])

        if existing is None:
            allowed = not result.get("target") or (
                key not in happening and _container_is_climbing(result))
            if allowed and risk_now >= OPEN_AT and _confirmed(previous, lambda r: r >= OPEN_AT):
                plan["open"].append(row)
                plan["active"].append(row)
        elif risk_now < RESOLVE_BELOW and _confirmed(previous, lambda r: r < RESOLVE_BELOW):
            plan["resolve"].append({**existing, **row})
        else:
            updated = {**existing, **row}
            plan["update"].append(updated)
            plan["active"].append(updated)

    # An open prediction for a metric the model no longer scores stays open:
    # we have no reading, so we have no reason to close it. The exception is a
    # container that has not been measured for several runs. It was stopped (for
    # example, another version was deployed), so there is nothing left to fail,
    # and an open prediction would hold up every later deployment.
    for key, existing in by_key.items():
        if key in scored:
            continue
        if existing.get("target") and recent_risks and not recent_risks.get(key):
            plan["resolve"].append({**existing, "reason": (
                f"Container {existing['target']} is no longer running, so this forecast "
                "was closed. It did not come true and was not proven wrong.")})
        else:
            plan["active"].append(existing)
    return plan


def _container_is_climbing(result: dict[str, Any]) -> bool:
    """True when the trend line itself says this container is about to hit its limit.

    A container that sits steadily at 65% is close to its limit, but it is not
    heading there, and restarting it would be an interruption for nothing.
    """
    return (result["components"]["urgency"] or 0) >= OPEN_AT


def _confirmed(previous_risks: list[float], agrees) -> bool:
    """True when the previous runs agree, so the change is not one odd reading.

    Needs RUNS_TO_CONFIRM - 1 earlier runs that all agree with this one. Too
    few runs to judge counts as "not confirmed", which is the cautious answer
    both ways: nothing opens on a single spike, and nothing closes on a single
    quiet reading.
    """
    needed = RUNS_TO_CONFIRM - 1
    if needed <= 0:
        return True
    return len(previous_risks) >= needed and all(agrees(r) for r in previous_risks[:needed])


def incident_label(incident: dict) -> str:
    """'cpu', or 'container_cpu (synagents-demo-app)' for a container incident.
    (The Remediation Agent has the same helper, to avoid a circular import.)"""
    target = incident.get("target")
    return f"{incident['metric']} ({target})" if target else incident["metric"]


def choose_route(
    monitoring_ok: bool,
    active_incidents: list[dict],
    intent: str | None,
    predicted_incidents: list[dict] | None = None,
) -> tuple[str, str]:
    """Pick the next agent. Returns (route, reason). First matching rule wins.

    The order is deliberate: a problem that is happening now beats a problem
    that is only forecast, and both beat whatever a human asked for, because
    neither should be left unattended while something else is done.
    """
    predicted_incidents = predicted_incidents or []

    if not monitoring_ok:
        # Without readings we do not know the real state, so we do not act on
        # old incidents. Report the outage instead.
        return "report", "Monitoring failed, so the state is unknown. Reporting the outage."
    critical = [i for i in active_incidents if i["severity"] == "critical"]
    if critical:
        names = ", ".join(incident_label(i) for i in critical)
        return "remediate", f"Critical incident open on: {names}."
    if predicted_incidents:
        worst = max(predicted_incidents, key=lambda p: p["risk"])
        names = ", ".join(incident_label(p) for p in predicted_incidents)
        return "remediate", (
            f"Predicted failure on: {names} (risk {worst['risk']:.0f}/100). "
            f"Acting before it happens."
        )
    if intent in INTENT_ROUTES:
        return intent, f"Manual request for '{intent}'."
    if active_incidents:
        names = ", ".join(incident_label(i) for i in active_incidents)
        return "report", (
            f"Warning level on: {names}, with no critical incident and no predicted failure."
        )
    return "report", "All metrics are normal. Routine report."
