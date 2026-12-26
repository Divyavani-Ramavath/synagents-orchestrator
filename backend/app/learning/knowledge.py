"""Phase 12: what past fixes really did, computed from the existing tables.

Pure functions: no database, no Docker. The input is learning_rows() (the
current contents of remediation_actions, incidents and predicted_incidents);
nothing is copied or stored. `as_of` lets the same code answer "what was known
at that moment?", which is how the history is replayed.

A SITUATION is (source, metric, severity, service):
    source    incident (a limit was crossed) or predicted (a forecast)
    metric    cpu, memory, disk, container_cpu ...
    severity  the incident's severity (warning / critical)
    service   the CMDB name (app/cmdb/catalog.py); every demo-app version is
              "demo-app", so v1, v2 and v3 results count together

For each action in a situation:
    success   status "succeeded" AND verification passed (re-read in Prometheus)
    failure   status "failed" AND verification ran and did not pass
    rejected  a person said no: shown separately, NEVER scored
    excluded  dry runs, expired, still pending/running, read-only diagnostics,
              and "failed" with no verification (an error before checking:
              the result is unknown). Counted, so nothing disappears silently.

The score is a smoothed success rate, (successes + 1) / (tries + 2), where
tries = successes + failures. It starts at 0.5 with no data and moves towards
the real rate as results come in. The 95% range is
    score +/- 1.96 * sqrt(score * (1 - score) / (tries + 2)),  kept within 0..1
No score is given below `min_results` tries: "Not enough data yet".

"Watch first": closed incidents of the situation where NO fix ran (no
disruptive action was executed; dry runs and diagnostics change nothing).
Open incidents, and incidents where a fix ran, are left out. CAUTION: when a
SIMULATED FAULT is stopped by hand, the incident also "clears by itself".

"Came back": after a verified successful fix, did the same problem (same
source, metric and service) open again within `recurrence_minutes`? Shown
separately; it is NOT part of the score.
"""

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from ..cmdb.catalog import service_for_incident

Z95 = 1.96


def parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def score(successes: int, failures: int) -> dict[str, float]:
    """The smoothed rate and its 95% range. Explained in the module comment."""
    tries = successes + failures
    p = (successes + 1) / (tries + 2)
    half = Z95 * math.sqrt(p * (1 - p) / (tries + 2))
    return {"score": round(p, 4), "low": round(max(0.0, p - half), 4),
            "high": round(min(1.0, p + half), 4)}


def situation_key(source: str, metric: str, severity: str | None, target: str | None) -> tuple:
    return (source, metric, severity or "unknown",
            service_for_incident(metric, target) or "no service")


def key_text(key: tuple) -> str:
    source, metric, severity, service = key
    return f"{source} / {metric} / {severity} / {service}"


@dataclass
class ActionStats:
    action: str
    successes: int = 0
    failures: int = 0
    rejected: int = 0
    excluded: dict[str, int] = field(default_factory=dict)
    results: list[dict] = field(default_factory=list)  # scored results, oldest first
    came_back: int = 0  # successes followed by the same problem within the window
    # Phase 13: verified "successes" whose metric was already below the recovery
    # level before the action began, and approved actions not run for that
    # reason ("not_needed"). Shown on their own, never scored.
    already_recovered: int = 0

    @property
    def tries(self) -> int:
        return self.successes + self.failures

    def view(self, min_results: int) -> dict[str, Any]:
        enough = self.tries >= min_results
        out = {"action": self.action, "successes": self.successes, "failures": self.failures,
               "tries": self.tries, "rejected": self.rejected, "excluded": dict(self.excluded),
               "enough_data": enough, "min_results": min_results,
               "came_back": self.came_back, "came_back_of": self.successes,
               "already_recovered": self.already_recovered}
        if enough:
            out.update(score(self.successes, self.failures))
            out["text"] = (f"{self.action} worked {self.successes} of {self.tries} times in this "
                           f"situation (score {out['score']:.2f}, 95% range "
                           f"{out['low']:.2f}-{out['high']:.2f}).")
        else:
            out.update({"score": None, "low": None, "high": None})
            out["text"] = (f"Not enough data yet: {self.action} has {self.tries} verified "
                           f"result(s) in this situation; {min_results} are needed.")
        return out


@dataclass
class Situation:
    key: tuple
    actions: dict[str, ActionStats] = field(default_factory=dict)
    closed: int = 0  # closed incidents of this kind (with or without a fix)
    cleared_alone_seconds: list[float] = field(default_factory=list)

    def watch_first(self, min_results: int) -> dict[str, Any]:
        n = len(self.cleared_alone_seconds)
        out = {"cleared_without_fix": n, "closed": self.closed, "enough_data": n >= min_results,
               "median_seconds": round(median(self.cleared_alone_seconds), 1) if n else None,
               "share": round(n / self.closed, 4) if self.closed else None}
        out["usually_clears"] = bool(out["enough_data"] and out["share"] is not None
                                     and out["share"] > 0.5)
        return out

    def view(self, min_results: int) -> dict[str, Any]:
        return {"situation": dict(zip(("source", "metric", "severity", "service"), self.key)),
                "key": key_text(self.key),
                "actions": [s.view(min_results) for s in self.actions.values()],
                "watch_first": self.watch_first(min_results)}


@dataclass
class Knowledge:
    situations: dict[tuple, Situation]
    min_results: int
    as_of: datetime | None

    def get(self, key: tuple) -> Situation | None:
        return self.situations.get(key)

    def action(self, key: tuple, action: str) -> ActionStats:
        situation = self.situations.get(key)
        return (situation.actions.get(action) if situation else None) or ActionStats(action)


def classify(a: dict) -> tuple[str, str | None]:
    """('success' | 'failure' | 'rejected' | 'already_recovered' | 'excluded', why excluded)."""
    if a["read_only"]:
        return "excluded", "read-only diagnostics"
    if a["dry_run"] or a["status"] == "dry_run":
        return "excluded", "dry run"
    if a["status"] == "rejected":
        return "rejected", None
    if a["status"] == "expired":
        return "excluded", "expired"
    if a["status"] == "not_needed":
        return "already_recovered", None
    before, level = a.get("before"), a.get("recover_below")
    if a["status"] == "succeeded" and a["verified"] is True and before is not None \
            and level is not None and before < level:
        return "already_recovered", None  # the fix cannot take the credit
    if a["status"] == "succeeded":
        return ("success", None) if a["verified"] is True else ("excluded", "unknown result")
    if a["status"] == "failed":
        return ("failure", None) if a["verified"] is False else ("excluded", "unknown result")
    return "excluded", "not finished"


def _known_at(a: dict, kind: str) -> datetime | None:
    """When a result became known (for "what was known at that moment")."""
    if kind == "rejected":
        return parse(a["decided_at"])
    return parse(a["finished_at"]) or parse(a["decided_at"]) or parse(a["proposed_at"])


def build(rows: dict[str, list[dict]], *, min_results: int = 5,
          recurrence_minutes: float = 10, as_of: datetime | None = None) -> Knowledge:
    """All situations, from the raw rows, using only what was known at `as_of`."""
    incidents = {("incident", i["id"]): i for i in rows["incidents"]}
    incidents.update({("predicted", p["id"]): p for p in rows["predicted"]})
    situations: dict[tuple, Situation] = {}

    def situation(key):
        return situations.setdefault(key, Situation(key))

    # 1. Each action's result.
    fixed: set[tuple] = set()  # incidents where a disruptive action was executed
    for a in rows["actions"]:
        if not a["read_only"] and not a["dry_run"] and a["started_at"] and \
                (as_of is None or parse(a["started_at"]) <= as_of):
            fixed.add((a["source"], a["incident_id"]))
        inc = incidents.get((a["source"], a["incident_id"]))
        # The service comes from the INCIDENT (metric and target), like the CMDB
        # and the advisor do; the action's own target is used only when the
        # incident row itself is missing.
        key = situation_key(a["source"], a["metric"], inc["severity"] if inc else None,
                            inc["target"] if inc else a["target"])
        kind, why = classify(a)
        known = _known_at(a, kind)
        if as_of is not None and (known is None or known > as_of):
            continue
        stats = situation(key).actions.setdefault(a["action"], ActionStats(a["action"]))
        if kind == "success":
            stats.successes += 1
        elif kind == "failure":
            stats.failures += 1
        elif kind == "rejected":
            stats.rejected += 1
        elif kind == "already_recovered":
            stats.already_recovered += 1
        else:
            stats.excluded[why] = stats.excluded.get(why, 0) + 1
        if kind in ("success", "failure"):
            stats.results.append({"at": known.isoformat(), "action_id": a["id"],
                                  "result": kind, "successes": stats.successes,
                                  "tries": stats.tries,
                                  **(score(stats.successes, stats.failures))})
            if kind == "success":
                stats.results[-1]["_came_back_window"] = (
                    a["source"], a["metric"], key[3], known,
                    known + timedelta(minutes=recurrence_minutes))

    # 2. Watch first: closed incidents of the kind, and those that cleared alone.
    for (source, _id), inc in incidents.items():
        resolved = parse(inc["resolved_at"])
        if inc["status"] != "resolved" or resolved is None or \
                (as_of is not None and resolved > as_of):
            continue
        s = situation(situation_key(source, inc["metric"], inc["severity"], inc["target"]))
        s.closed += 1
        if (source, _id) not in fixed:
            s.cleared_alone_seconds.append((resolved - parse(inc["opened_at"])).total_seconds())

    # 3. Came back within the window after a verified success (not in the score).
    opened = [(src, i["metric"], service_for_incident(i["metric"], i["target"]) or "no service",
               parse(i["opened_at"])) for (src, _), i in incidents.items()]
    for s in situations.values():
        for stats in s.actions.values():
            for r in stats.results:
                window = r.pop("_came_back_window", None)
                if window is None:
                    continue
                src, metric, service, start, end = window
                if as_of is not None and end > as_of and not any(
                        o[:3] == (src, metric, service) and start < o[3] <= as_of
                        for o in opened):
                    continue  # the window is still open at as_of: not known yet
                if any(o[:3] == (src, metric, service) and start < o[3] <= end for o in opened):
                    stats.came_back += 1
    return Knowledge(situations, min_results, as_of)


def overview(knowledge: Knowledge) -> list[dict[str, Any]]:
    """Every situation that has anything to show, most results first."""
    rows = [s.view(knowledge.min_results) for s in knowledge.situations.values()
            if s.actions or s.closed]
    rows.sort(key=lambda r: (-sum(a["tries"] for a in r["actions"]), r["key"]))
    return rows
