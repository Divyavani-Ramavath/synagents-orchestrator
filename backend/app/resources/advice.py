"""Resource advice from the stored samples (pure functions, no I/O).

ADVICE ONLY. Nothing here, or anywhere in the backend, changes a container's
limits or docker-compose.yml. The advice ends with the lines a person could
copy into docker-compose.yml themselves.

How a service is judged
-----------------------
1. Samples of a container taken while a SIMULATED FAULT incident was open on
   that container (incidents table: a container_cpu incident, from opened_at
   to resolved_at) are left out, and counted. Load the faults made without
   opening an incident cannot be told apart and stays in.
2. "Measured" = the minutes that have at least one sample. Below
   RESOURCE_MIN_HOURS (2 h) of measured time: "not enough data".
3. For CPU (cores) and memory (bytes, without file cache): average, 95th
   percentile (nearest rank: the value 95% of samples are at or below) and
   highest. The demo-app versions are one service, but their samples are
   NOT added together: each sample is one container's own use.
4. Suggested limit = 95th percentile + RESOURCE_HEADROOM_PERCENT (30%), rounded
   UP (CPU to 0.05 cores, memory to 16 MiB), never below the minimums, and for
   memory never below the highest value seen. High-importance services get
   RESOURCE_HIGH_IMPORTANCE_HEADROOM_PERCENT (50%) instead: more careful.
5. Per resource:  no limit set  - Docker has no limit for it
                  too small     - the suggestion is above the current limit
                  too big       - the suggestion is at most RESOURCE_TOO_BIG_PERCENT
                                  (50%) of the current limit
                  about right   - anything in between
   One result per service, the most urgent of its two: too small, too big,
   no limit set, about right (then not enough data).
"""

import math
from dataclasses import asdict, dataclass
from typing import Any

MIB = 1024 * 1024
CPU_STEP = 0.05  # cores
MEMORY_STEP = 16 * MIB
RESOURCES = ("cpu", "memory")
URGENCY = ("too small", "too big", "no limit set", "about right")
NOT_ENOUGH = "not enough data"
WINDOWS = {"24h": 24 * 3600, "7d": 7 * 24 * 3600}
JUDGE_WINDOW = "7d"
CHART_BUCKET_SECONDS = 300  # the small chart: highest value per 5 minutes, last 24 h
DEMO_COMPOSE_BLOCK = "x-demo-version: &demo-version   # shared by demo-v1, demo-v2, demo-v3-broken"


@dataclass(frozen=True)
class Rules:
    min_hours: float = 2.0
    headroom_percent: float = 30.0
    high_importance_headroom_percent: float = 50.0
    too_big_percent: float = 50.0
    min_cpu_cores: float = 0.1
    min_memory_mb: float = 32.0
    interval_seconds: int = 60

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --- small helpers --------------------------------------------------------------


def percentile_95(values: list[float]) -> float:
    """Nearest rank: the smallest value with at least 95% of the values at or below it."""
    ordered = sorted(values)
    return ordered[max(1, math.ceil(0.95 * len(ordered))) - 1]


def describe(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {"average": sum(values) / len(values), "p95": percentile_95(values),
            "highest": max(values), "samples": len(values)}


def round_up(value: float, step: float) -> float:
    # round() first, so 0.30000000000000004 / 0.05 does not become 7 steps.
    return math.ceil(round(value / step, 6)) * step


def mib(value: float | None) -> str:
    return "no limit set" if value is None else f"{value / MIB:.1f} MiB"


def cores(value: float | None) -> str:
    return "no limit set" if value is None else f"{value:.3f} cores"


def left_out(samples: list[dict], faults: list[dict]) -> tuple[list[dict], list[dict]]:
    """(kept, left out). A sample is left out if its container had an open
    container incident (a SIMULATED FAULT) at the time it was taken."""
    if not faults:
        return samples, []
    kept, out = [], []
    for s in samples:
        hit = any(f["container"] == s["container"] and f["start"] <= s["t"] <= f["end"]
                  for f in faults)
        (out if hit else kept).append(s)
    return kept, out


def window_stats(samples: list[dict], start: float, end: float, rules: Rules) -> dict[str, Any]:
    """What was measured between start and end, and the figures."""
    inside = [s for s in samples if start < s["t"] <= end]
    slots = {int(s["t"] // rules.interval_seconds) for s in inside}
    period = end - start
    measured = min(period, len(slots) * rules.interval_seconds)
    return {
        "samples": len(inside),
        "period_seconds": period,
        "measured_seconds": measured,
        "measured_hours": round(measured / 3600, 2),
        "measured_percent": round(100 * measured / period, 2) if period else 0.0,
        "enough": measured >= rules.min_hours * 3600,
        "cpu": describe([s["cpu"] for s in inside if s["cpu"] is not None]),
        "memory": describe([s["memory"] for s in inside if s["memory"] is not None]),
    }


# --- the judgement ---------------------------------------------------------------


def suggest(resource: str, figures: dict | None, headroom: float, rules: Rules) -> float | None:
    if figures is None:
        return None
    raw = figures["p95"] * (1 + headroom / 100)
    if resource == "cpu":
        return max(round_up(raw, CPU_STEP), round_up(rules.min_cpu_cores, CPU_STEP))
    raw = max(raw, figures["highest"])  # memory: never below the highest seen
    return max(round_up(raw, MEMORY_STEP), round_up(rules.min_memory_mb * MIB, MEMORY_STEP))


def verdict(limit: float | None, suggested: float | None, rules: Rules) -> str:
    if suggested is None:
        return NOT_ENOUGH
    if limit is None:
        return "no limit set"
    if suggested > limit:
        return "too small"
    if suggested <= limit * rules.too_big_percent / 100:
        return "too big"
    return "about right"


def overall(verdicts: list[str]) -> str:
    for result in URGENCY:
        if result in verdicts:
            return result
    return NOT_ENOUGH


def compose_lines(service: str, changes: dict[str, float]) -> str | None:
    """The docker-compose.yml lines a person could copy. None = nothing to change."""
    if not changes:
        return None
    body = []
    if "cpu" in changes:
        body.append(f"cpus: {changes['cpu']:g}")
    if "memory" in changes:
        body.append(f"mem_limit: {int(round(changes['memory'] / MIB))}m")
    if service == "demo-app":
        return "\n".join([DEMO_COMPOSE_BLOCK] + [f"  {line}" for line in body])
    return "\n".join([f"  {service}:"] + [f"    {line}" for line in body])


def _fmt(resource: str, value: float | None) -> str:
    return cores(value) if resource == "cpu" else mib(value)


def _texts(resource: str, v: str, figures: dict | None, limit: float | None,
           suggested: float | None, headroom: float, rules: Rules,
           high: bool) -> tuple[str, str, str]:
    """(reason, risk, risk level) for one resource, in plain words with the numbers."""
    word = "CPU" if resource == "cpu" else "Memory"
    if v == NOT_ENOUGH:
        return f"{word}: no readings.", "", "none"
    base = (f"{word}: 95th percentile {_fmt(resource, figures['p95'])}, highest "
            f"{_fmt(resource, figures['highest'])}, average {_fmt(resource, figures['average'])}; "
            f"+{headroom:g}% headroom gives {_fmt(resource, suggested)}")
    hit = ("Docker slows the container down (CPU throttling)" if resource == "cpu"
           else "Docker stops the container (out of memory) and it restarts")
    careful = " This is a high-importance service: change it in small steps and watch it." \
        if high else ""
    if v == "no limit set":
        return (f"{base}. Docker has no {word.lower()} limit for it, so it could take the whole "
                "machine.",
                f"Leaving it: one busy container can slow every other one. Adding a limit: if "
                f"it is set too low, {hit}." + careful, "high" if high else "medium")
    if v == "too small":
        return (f"{base}, which is above the current limit of {_fmt(resource, limit)}.",
                f"Leaving it: at busy times {hit}. Raising it uses more of the machine, which "
                "is low risk." + careful, "high")
    if v == "too big":
        return (f"{base}, at most {rules.too_big_percent:g}% of the current limit of "
                f"{_fmt(resource, limit)}.",
                f"Lowering it: a busier time than the measured one would hit the new limit, "
                f"and then {hit}." + careful, "high" if high else "medium")
    return (f"{base}, within the current limit of {_fmt(resource, limit)}.",
            "None: keep it as it is.", "low")


def judge(service: dict, samples: list[dict], faults: list[dict], now_t: float,
          rules: Rules, periods: dict[str, tuple[float, float]] | None = None,
          judge_window: str = JUDGE_WINDOW) -> dict[str, Any]:
    """The advice for ONE service, from its own samples (any of its containers).

    `periods` = {name: (start, end)} in unix seconds; by default the last 24 h
    and 7 days before `now_t`. The result is judged on `judge_window`.
    """
    periods = periods or {w: (now_t - span, now_t) for w, span in WINDOWS.items()}
    kept, out = left_out(samples, faults)
    windows = {w: window_stats(kept, a, b, rules) for w, (a, b) in periods.items()}
    judged = windows[judge_window]
    newest = max(samples, key=lambda s: s["t"]) if samples else None
    limit = {"cpu": newest["cpu_limit"] if newest else None,
             "memory": newest["memory_limit"] if newest else None}
    high = service["importance"] == "high"
    headroom = rules.high_importance_headroom_percent if high else rules.headroom_percent
    row: dict[str, Any] = {
        "name": service["name"], "type": service["type"], "importance": service["importance"],
        "containers": sorted({s["container"] for s in samples}),
        "judged_on": judge_window, "windows": windows,
        "limits": {"cpu_cores": limit["cpu"], "memory_bytes": limit["memory"]},
        "headroom_percent": headroom, "careful": high,
        "left_out": {"samples": len(out),
                     "incidents": sorted({f["incident_id"] for f in faults
                                          if any(s["container"] == f["container"]
                                                 and f["start"] <= s["t"] <= f["end"]
                                                 for s in out)})},
        "chart": chart(kept, now_t),
    }
    if not judged["enough"]:
        why = ("It is the machine itself, not a container, so Docker has no container "
               "readings for it." if service["type"] == "host" and not samples else
               "No container of this service has been read yet." if not samples else
               f"Only {judged['measured_hours']:g} h measured "
               + ("in the last 7 days" if judge_window == JUDGE_WINDOW else "in this period")
               + f"; at least {rules.min_hours:g} h is needed.")
        return {**row, "result": NOT_ENOUGH, "per_resource": {}, "reason": why,
                "risk": "", "risk_level": "none", "compose_lines": None,
                "saving": {"cpu_cores": None, "memory_bytes": None}}
    per, reasons, risks, levels, changes = {}, [], [], [], {}
    saving: dict[str, float | None] = {"cpu_cores": None, "memory_bytes": None}
    for resource in RESOURCES:
        figures = judged[resource]
        suggested = suggest(resource, figures, headroom, rules)
        v = verdict(limit[resource], suggested, rules)
        reason, risk, level = _texts(resource, v, figures, limit[resource], suggested,
                                     headroom, rules, high)
        per[resource] = {"verdict": v, "limit": limit[resource], "suggested": suggested,
                         **({k: figures[k] for k in ("average", "p95", "highest")}
                            if figures else {})}
        reasons.append(reason)
        if risk:
            risks.append(risk)
        levels.append(level)
        if v in ("too small", "too big", "no limit set"):
            changes[resource] = suggested
        if v == "too big":
            saving["cpu_cores" if resource == "cpu" else "memory_bytes"] = \
                limit[resource] - suggested
    if out:
        reasons.append(f"{len(out)} sample(s) taken during SIMULATED FAULT incident(s) were "
                       "left out.")
    order = ("none", "low", "medium", "high")
    return {**row, "result": overall([p["verdict"] for p in per.values()]),
            "per_resource": per, "reason": " ".join(reasons), "risk": " ".join(risks),
            "risk_level": max(levels, key=order.index),
            "compose_lines": compose_lines(service["name"], changes), "saving": saving}


def chart(samples: list[dict], now_t: float) -> list[dict]:
    """Last 24 h, highest CPU and memory per 5 minutes, per container (never summed)."""
    buckets: dict[tuple[str, int], dict] = {}
    for s in samples:
        if s["t"] <= now_t - WINDOWS["24h"]:
            continue
        key = (s["container"], int(s["t"] // CHART_BUCKET_SECONDS) * CHART_BUCKET_SECONDS)
        b = buckets.setdefault(key, {"container": key[0], "t": key[1], "cpu": None,
                                     "memory": None})
        for r in RESOURCES:
            if s[r] is not None and (b[r] is None or s[r] > b[r]):
                b[r] = s[r]
    return sorted(buckets.values(), key=lambda b: (b["t"], b["container"]))


def advise(services: list[dict], samples: list[dict], faults: list[dict], now_t: float,
           rules: Rules, periods: dict[str, tuple[float, float]] | None = None,
           judge_window: str = JUDGE_WINDOW) -> dict[str, Any]:
    """The whole table: one row per CMDB service, plus the totals that could be saved."""
    by_service: dict[str, list[dict]] = {}
    for s in samples:
        by_service.setdefault(s["service"], []).append(s)
    rows = [judge(svc, by_service.get(svc["name"], []), faults, now_t, rules, periods,
                  judge_window) for svc in services]
    cpu = [r["saving"]["cpu_cores"] for r in rows if r["saving"]["cpu_cores"] is not None]
    mem = [r["saving"]["memory_bytes"] for r in rows if r["saving"]["memory_bytes"] is not None]
    no_limit = [r["name"] for r in rows if r["result"] != NOT_ENOUGH and any(
        p["verdict"] == "no limit set" for p in r["per_resource"].values())]
    return {
        "services": rows,
        "counts": {result: sum(1 for r in rows if r["result"] == result)
                   for result in (*URGENCY, NOT_ENOUGH)},
        "could_save": {
            "cpu_cores": sum(cpu) if cpu else None,
            "memory_bytes": sum(mem) if mem else None,
            "from_services": [r["name"] for r in rows
                              if any(v is not None for v in r["saving"].values())],
            "not_counted": no_limit,
            "note": "Only limits judged too big are counted. A service with no limit set has "
                    "nothing to save from, so it is not counted.",
        },
        "left_out_samples": sum(r["left_out"]["samples"] for r in rows),
    }
