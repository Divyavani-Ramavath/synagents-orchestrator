"""The rule-based playbook: which fix (if any) for which problem.

The rules live in backend/playbooks.yml so they can be read and changed
without touching code. This module loads that file, CHECKS every rule, and
answers one question: "which rule matches this incident?" (first match wins).

What the playbook can NOT do, on purpose:
  * name an action that is not on the allowlist (the file is refused);
  * make a disruptive action run without approval (that is decided in
    actions.py from the action itself, not from the file);
  * give an action a lower risk than its built-in minimum (refused).

If the file is broken, the agent proposes nothing and says why. A broken
playbook must never mean "do something by default".
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..limits import CONTAINER_LIMITS, LIMITS
from .actions import ALLOWLIST, RISK_ORDER, TEMP_FOLDER_TARGET

SEVERITY_RANK = {"warning": 1, "critical": 2}
SOURCES = ("incident", "predicted")
# How a rule names its target:
#   incident_target       the container the incident is about (container incidents)
#   busiest_container     the measured container using the most CPU right now
#   demo-temp-folder      the one fixed folder clean_temp_files may empty
TARGETS = ("incident_target", "busiest_container", TEMP_FOLDER_TARGET)
KNOWN_METRICS = set(LIMITS) | set(CONTAINER_LIMITS) | {"network", "load"}


class PlaybookError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"code": "playbook_invalid", "message": self.message,
                "hint": "Fix backend/playbooks.yml; it is re-read on the next run."}


@dataclass(frozen=True)
class Rule:
    id: str
    description: str
    source: str
    metrics: tuple[str, ...]
    min_severity: str | None  # incidents: at least this severity
    min_risk: float | None  # predictions: at least this risk score
    action: str
    target: str
    risk: str
    reason: str
    expected_effect: str
    recover_below: float | None

    def matches(self, candidate: dict[str, Any], check_risk: bool = True) -> bool:
        if candidate["source"] != self.source or candidate["metric"] not in self.metrics:
            return False
        if self.min_severity and SEVERITY_RANK.get(candidate.get("severity"), 0) < \
                SEVERITY_RANK[self.min_severity]:
            return False
        if check_risk and self.min_risk is not None and \
                (candidate.get("risk") or 0) < self.min_risk:
            return False
        return True

    def render(self, text: str, values: dict[str, Any]) -> str:
        """Fill in {target}, {value} ... Unknown names are left visible, not crashed on."""
        return text.format_map(_Keep(values))


class _Keep(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


@dataclass(frozen=True)
class Playbook:
    rules: tuple[Rule, ...]
    path: str

    def match(self, candidate: dict[str, Any]) -> Rule | None:
        return next((r for r in self.rules if r.matches(candidate)), None)

    def below_min_risk(self, candidate: dict[str, Any]) -> Rule | None:
        """A rule that would match if only the risk were higher, or None.

        A predicted failure stays open until its risk falls below RESOLVE_BELOW
        (50), but its rule may need more (70) to act. In between there IS a rule;
        the risk is just not high enough yet. Of several, the lowest bar is shown.
        """
        close = [r for r in self.rules
                 if r.min_risk is not None and r.matches(candidate, check_risk=False)]
        return min(close, key=lambda r: r.min_risk, default=None)


def load_playbook(path: Path) -> Playbook:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))  # safe_load: data only
    except FileNotFoundError as exc:
        raise PlaybookError(f"The playbook file {path} does not exist.") from exc
    except yaml.YAMLError as exc:
        raise PlaybookError(f"The playbook file {path} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), list):
        raise PlaybookError("The playbook must have a top-level 'rules:' list.")
    rules = tuple(
        _parse_rule(item, index)
        for index, item in enumerate(raw["rules"], start=1)
        if not (isinstance(item, dict) and item.get("enabled") is False)
    )
    ids = [r.id for r in rules]
    if len(ids) != len(set(ids)):
        raise PlaybookError("Two rules have the same id.")
    return Playbook(rules=rules, path=str(path))


def _parse_rule(item: Any, index: int) -> Rule:
    where = f"Rule {index}"
    if not isinstance(item, dict):
        raise PlaybookError(f"{where} is not a mapping.")
    where = f"Rule '{item.get('id', index)}'"
    when = item.get("when") or {}

    action = item.get("action")
    if action not in ALLOWLIST:
        raise PlaybookError(
            f"{where} uses action '{action}', which is not on the allowlist "
            f"({', '.join(ALLOWLIST)}). Free-form commands are never allowed."
        )
    spec = ALLOWLIST[action]

    source = when.get("source")
    if source not in SOURCES:
        raise PlaybookError(f"{where}: when.source must be one of {SOURCES}.")
    metrics = when.get("metric")
    metrics = tuple(metrics if isinstance(metrics, list) else [metrics])
    unknown = [m for m in metrics if m not in KNOWN_METRICS]
    if unknown or not metrics:
        raise PlaybookError(f"{where}: unknown metric(s) {unknown or metrics}.")
    min_severity = when.get("min_severity")
    if min_severity is not None and min_severity not in SEVERITY_RANK:
        raise PlaybookError(f"{where}: min_severity must be warning or critical.")

    target = item.get("target")
    if target not in TARGETS:
        raise PlaybookError(f"{where}: target must be one of {TARGETS}.")
    if (spec.kind == "folder") != (target == TEMP_FOLDER_TARGET):
        raise PlaybookError(f"{where}: {action} cannot be aimed at '{target}'.")

    risk = item.get("risk", spec.min_risk)
    if risk not in RISK_ORDER:
        raise PlaybookError(f"{where}: risk must be one of {RISK_ORDER}.")
    if RISK_ORDER.index(risk) < RISK_ORDER.index(spec.min_risk):
        raise PlaybookError(
            f"{where}: risk '{risk}' is lower than the minimum for {action} ('{spec.min_risk}')."
        )

    verify = item.get("verify") or {}
    recover_below = verify.get("recovered_below")
    if spec.read_only:
        recover_below = None  # nothing was changed, so there is nothing to verify

    for field in ("id", "reason", "expected_effect"):
        if not str(item.get(field) or "").strip():
            raise PlaybookError(f"{where}: '{field}' is required, in plain English.")

    return Rule(
        id=str(item["id"]), description=str(item.get("description", "")), source=source,
        metrics=metrics, min_severity=min_severity,
        min_risk=float(when["min_risk"]) if when.get("min_risk") is not None else None,
        action=action, target=target, risk=risk, reason=str(item["reason"]).strip(),
        expected_effect=str(item["expected_effect"]).strip(),
        recover_below=float(recover_below) if recover_below is not None else None,
    )
