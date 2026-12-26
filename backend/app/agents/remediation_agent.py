"""The Remediation Agent (Phase 4): proposes a fix and hands it to a human.

This replaces the Phase 2 "remediate" stub. It is the node the orchestrator
graph routes to when a critical incident or a predicted failure is open.

On every run it looks at:
  * the open incidents (real limits crossed), and
  * the open predicted incidents (forecasts from the Phase 3 agent),
and for each one it decides, by plain rules, between:

  propose   a playbook rule matches and nothing stops it: a row is written
            to remediation_actions with status "proposed", and its approval
            workflow starts in the background (app/remediation/workflow.py)
  wait      something is already happening (a proposal is pending, the
            target is cooling down, ...). Nothing new is done.
  human     the agent will NOT act: no rule matches, a human rejected it,
            two attempts already failed, or a safety rule refused the target.
            The incident is "left for a human" and listed as such.

The agent never runs an action itself and never waits for one. It only
proposes; approval, execution and verification happen in the workflow, so the
orchestrator run finishes in milliseconds even while approvals are pending.

Phase 12: when several enabled playbook rules match one problem, the learning
(app/learning/advisor.py) may RANK them by what past fixes really did, and it
writes advice for the approver. It only ever picks one of the matching rules,
never a riskier one, and never approves, runs, skips or hides anything. If the
learning fails for any reason, playbook.match() is used exactly as before.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ..db import DatabaseError, repository
from ..db.models import ACTIVE_STATUSES
from ..deployment import versions
from ..learning.advisor import Advice
from ..learning.advisor import choose as learned_choice
from ..learning.service import LearningService
from ..remediation.actions import ActionBlocked
from ..remediation.docker_client import DockerError
from ..remediation.playbook import Playbook, PlaybookError, Rule
from ..remediation.service import RemediationService, parse_time

log = logging.getLogger(__name__)


def incident_label(incident: dict) -> str:
    """'cpu', or 'container_cpu (synagents-demo-app)' for a container incident."""
    target = incident.get("target")
    return f"{incident['metric']} ({target})" if target else incident["metric"]


@dataclass
class Decision:
    kind: str  # propose | wait | human
    message: str
    proposal: dict[str, Any] | None = field(default=None)


def candidates_from(state: dict[str, Any]) -> tuple[list[dict], int]:
    """Incidents and predictions to consider, plus how many are not saved yet.

    A brand-new incident has no database id until the log node saves it at
    the end of this run. The audit trail needs that id, so a new incident is
    handled on the NEXT run (15 seconds later).
    """
    out, unsaved = [], 0
    for i in state.get("active_incidents", []):
        if i.get("id") is None:
            unsaved += 1
            continue
        out.append({"source": "incident", "incident_id": i["id"], "metric": i["metric"],
                    "target": i.get("target"), "severity": i["severity"],
                    "value": i["value"], "risk": None, "label": incident_label(i)})
    for p in state.get("predicted_incidents", []):
        if p.get("id") is None:
            unsaved += 1
            continue
        out.append({"source": "predicted", "incident_id": p["id"], "metric": p["metric"],
                    "target": p.get("target"), "severity": p["severity"],
                    "value": p.get("value"),
                    "risk": p["risk"], "label": f"predicted {incident_label(p)}"})
    # Critical first, then the rest: if two compete for one target, the worse wins.
    out.sort(key=lambda c: (c["severity"] != "critical", c["source"] != "incident"))
    return out, unsaved


def resolve_target(rule: Rule, candidate: dict, containers: list[dict]) -> str | None:
    if rule.target == "incident_target":
        return candidate.get("target")
    if rule.target == "busiest_container":
        measured = [c for c in containers if c.get("cpu_percent") is not None]
        return max(measured, key=lambda c: c["cpu_percent"])["name"] if measured else None
    return rule.target  # the fixed demo temp folder


def decide(
    candidate: dict,
    rule: Rule | None,
    history: list[dict],
    containers: list[dict],
    last_end_by_target: dict[str, str],
    active_by_target: dict[str, int],
    now: datetime,
    *,
    read_only: bool,
    cooldown_seconds: int,
    max_attempts: int,
    approval_minutes: int,
    verify_wait_seconds: float,
    dry_run: bool,
    below_min_risk: Rule | None = None,
) -> Decision:
    """The rules, in order. Pure: no database, no Docker, so it is easy to test.

    `below_min_risk` is the rule that would match if the risk were higher
    (Playbook.below_min_risk); only looked at when `rule` is None.
    """
    label = candidate["label"]
    if rule is None:
        if below_min_risk is not None:
            # Still open (risk 50 or more) but under the rule's bar: not a human's
            # job yet. It is proposed by itself if the risk climbs back.
            risk = round(candidate.get("risk") or 0, 1)
            return Decision("wait", f"{label}: risk is {risk:g}, below the "
                                    f"{below_min_risk.min_risk:g} needed to act. Watching it.")
        return Decision("human", f"No playbook rule matches {label}. Left for a human.")

    mine = [h for h in history
            if (h["source"], h["incident_id"]) == (candidate["source"], candidate["incident_id"])]

    # 1. One active action per incident (the database enforces this too).
    active = [h for h in mine if h["status"] in ACTIVE_STATUSES]
    if active:
        a = active[-1]
        return Decision("wait", f"{label}: action #{a['id']} ({a['action']}) is {a['status']}.")

    # 2. A human said no: respect it for this incident.
    rejected = [h for h in mine if h["status"] == "rejected" and h["action"] == rule.action]
    if rejected:
        r = rejected[-1]
        return Decision("human", f"{label}: {r['approver']} rejected #{r['id']} ({r['action']}). "
                                 "Not proposing it again. Left for a human.")

    # 3. At most `max_attempts` tries, then escalate.
    same = [h for h in mine if h["action"] == rule.action]
    if read_only and any(h["status"] == "succeeded" for h in same):
        done = next(h for h in same if h["status"] == "succeeded")
        return Decision("wait", f"{label}: diagnostics already collected (#{done['id']}).")
    tried = [h for h in mine if h["status"] in ("succeeded", "failed") and h["read_only"] == read_only]
    if len(tried) >= max_attempts:
        return Decision("human", f"{label}: {len(tried)} attempt(s) did not fix it. "
                                 "Escalated to a human; the agent will not try again.")

    # 4. Something to act on.
    target = resolve_target(rule, candidate, containers)
    if target is None:
        return Decision("human", f"{label}: rule '{rule.id}' found no labelled container "
                                 "to act on. Left for a human.")

    # 5. One disruptive action per target at a time, and a pause between them.
    if not read_only:
        if target in active_by_target:
            return Decision("wait", f"{label}: action #{active_by_target[target]} on "
                                    f"{target} is still in progress.")
        ended = parse_time(last_end_by_target.get(target))
        if ended and now - ended < timedelta(seconds=cooldown_seconds):
            left = cooldown_seconds - (now - ended).total_seconds()
            return Decision("wait", f"{label}: cooling down - the last action on {target} "
                                    f"ended {(now - ended).total_seconds():.0f}s ago "
                                    f"({left:.0f}s to go).")

    values = {
        "target": target, "metric": candidate["metric"], "severity": candidate["severity"],
        "value": f"{candidate['value']:.1f}" if candidate["value"] is not None else "?",
        "risk": f"{candidate['risk']:.0f}" if candidate["risk"] is not None else "?",
        "recover_below": f"{rule.recover_below:g}" if rule.recover_below is not None else "?",
        "verify_wait": f"{verify_wait_seconds:g}",
    }
    reason = rule.render(rule.reason, values)
    proposal = {
        "source": candidate["source"], "incident_id": candidate["incident_id"],
        "metric": candidate["metric"], "playbook_id": rule.id, "action": rule.action,
        "target": target, "read_only": read_only, "risk": rule.risk,
        "reason": ("DRY RUN - " if dry_run and not read_only else "") + reason,
        "expected_effect": rule.render(rule.expected_effect, values),
        "attempt": len(tried) + 1, "recover_below": rule.recover_below,
        "dry_run": dry_run and not read_only,
        "proposed_at": now, "expires_at": now + timedelta(minutes=approval_minutes),
    }
    return Decision("propose", f"{label}: proposing {rule.action} on {target}.", proposal)


class RemediationAgent:
    name = "remediate"
    phase = 4

    def __init__(self, service: RemediationService, learning: LearningService | None = None):
        self.service = service
        # Phase 12: advice and ranking only. None or disabled = the playbook alone.
        self.learning = learning
        # The last message per incident, so the event log gets a line when
        # something CHANGES, not the same sentence every 15 seconds.
        self._said: dict[tuple[str, int], str] = {}
        self.left_for_human: list[dict] = []

    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        """A LangGraph node. Never raises: a failure becomes a note in the run."""
        try:
            return await self._run(state)
        except Exception as exc:
            log.exception("Remediation agent failed")
            message = getattr(exc, "message", f"{type(exc).__name__}: {exc}")
            return {
                "path": [self.name],
                "remediation": {"error": message},
                "agent_calls": [{"agent_name": self.name, "action": "plan remediation",
                                 "status": "failed", "details": {"error": message}}],
                "notes": [{"level": "error", "source": self.name,
                           "message": f"Remediation agent failed: {message}"}],
            }

    async def _run(self, state: dict[str, Any]) -> dict[str, Any]:
        svc, settings = self.service, self.service.settings
        notes: list[dict] = []
        try:
            playbook: Playbook | None = svc.playbook()
        except PlaybookError as exc:
            playbook = None
            notes.append({"level": "error", "source": self.name,
                          "message": f"Playbook refused, so nothing is proposed: {exc.message}"})

        candidates, unsaved = candidates_from(state)
        keys = [(c["source"], c["incident_id"]) for c in candidates]
        history, last_end, active_by_target = await svc.db.run(lambda s: (
            repository.remediation_history(s, keys),
            repository.last_action_end_by_target(s),
            repository.active_target_actions(s),
        ))
        containers = (state.get("monitoring") or {}).get("containers") or []
        now = svc.now()
        knowledge, learning_error = await self._knowledge() if candidates else (None, None)

        decisions: list[tuple[dict, Decision]] = []
        advices: dict[tuple[str, int], Advice] = {}
        for candidate in candidates:
            rule, advice = self._choose(playbook, candidate, history, knowledge)
            if advice is not None:
                advices[(candidate["source"], candidate["incident_id"])] = advice
            if playbook is None:
                decision = Decision("wait", f"{candidate['label']}: no valid playbook.")
            elif advice is not None and advice.blocked:
                decision = Decision("human", f"{candidate['label']}: {advice.reason} "
                                             "Left for a human.")
            else:
                decision = decide(
                    candidate, rule, history, containers, last_end, active_by_target, now,
                    read_only=svc.is_read_only(rule.action) if rule else False,
                    cooldown_seconds=settings.cooldown_seconds,
                    max_attempts=settings.max_attempts,
                    approval_minutes=settings.approval_minutes,
                    verify_wait_seconds=settings.verify_wait_seconds,
                    dry_run=settings.dry_run,
                    below_min_risk=None if rule else playbook.below_min_risk(candidate),
                )
            if decision.kind == "propose":
                decision = await self._propose(decision)
                if decision.kind == "propose" and self.learning is not None \
                        and self.learning.settings.enabled:
                    if advice is not None:
                        await self.learning.record(decision.proposal["id"], advice)
                    elif learning_error:
                        await self.learning.record_unavailable(decision.proposal["id"],
                                                               learning_error)
                if decision.kind == "propose" and not decision.proposal["read_only"]:
                    # Reserve the target, so a second incident in this same run
                    # cannot also propose something disruptive on it.
                    active_by_target[decision.proposal["target"]] = decision.proposal["id"]
            decisions.append((candidate, decision))

        # Notes: only what is new since the last run.
        replies: list[dict] = []  # Phase 11: one per candidate, for the messages
        for candidate, decision in decisions:
            key = (candidate["source"], candidate["incident_id"])
            changed = decision.kind == "propose" or self._said.get(key) != decision.message
            advice = advices.get(key)
            replies.append({
                "source": candidate["source"], "incident_id": candidate["incident_id"],
                "kind": decision.kind, "message": decision.message, "changed": changed,
                # Phase 12: for information only (the message never decides anything).
                "advice": advice.to_dict() | {"summary": advice.summary()} if advice else None,
                "action_id": (decision.proposal or {}).get("id") if decision.kind == "propose"
                else None,
            })
            if changed:
                level = {"propose": "warning", "wait": "info", "human": "warning"}[decision.kind]
                if decision.message.startswith("Docker"):
                    level = "error"
                note = {"level": level, "source": self.name, "message": decision.message}
                if decision.kind == "propose":
                    note["details"] = {"action_id": decision.proposal["id"]}
                notes.append(note)
            self._said[key] = decision.message
        if unsaved:
            notes.append({"level": "info", "source": self.name, "message": (
                f"{unsaved} new incident(s) will be considered on the next run, once saved.")})
        if not notes:
            notes.append({"level": "info", "source": self.name,
                          "message": "Remediation: nothing new to do."})

        self.left_for_human = [
            {"source": c["source"], "incident_id": c["incident_id"], "label": c["label"],
             "message": d.message}
            for c, d in decisions if d.kind == "human"
        ]
        summary = {
            "dry_run": settings.dry_run,
            "proposed": [d.proposal["id"] for _, d in decisions if d.kind == "propose"],
            "waiting": [d.message for _, d in decisions if d.kind == "wait"],
            "left_for_human": self.left_for_human,
        }
        return {
            "path": [self.name],
            "remediation": summary,
            "remediation_decisions": replies,
            "agent_calls": [{"agent_name": self.name, "action": "plan remediation",
                             "status": "completed", "details": summary}],
            "notes": notes,
        }

    async def _knowledge(self):
        """(knowledge, None), or (None, why) when learning is off or failed."""
        if self.learning is None or not self.learning.settings.enabled:
            return None, None
        try:
            return await self.learning.knowledge(), None
        except Exception as exc:  # the playbook must work exactly as before
            log.warning("Learning unavailable, using the playbook alone: %s", exc)
            return None, getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"

    @staticmethod
    def _choose(playbook: Playbook | None, candidate: dict, history: list[dict],
                knowledge) -> tuple[Rule | None, Advice | None]:
        """The rule to use: the learning's advice, or playbook.match() as before."""
        if playbook is None:
            return None, None
        if knowledge is None:
            return playbook.match(candidate), None
        try:
            mine = [h for h in history if (h["source"], h["incident_id"]) ==
                    (candidate["source"], candidate["incident_id"])]
            advice = learned_choice(candidate, playbook, knowledge, mine)
            return advice.rule, advice
        except Exception:
            log.exception("Learning failed for %s; using the playbook alone", candidate["label"])
            return playbook.match(candidate), None

    async def still_left_for_human(self) -> list[dict]:
        """The "left for a human" notes whose incident or prediction is still open.

        The list is rebuilt only when this agent runs, and it stops running once
        nothing critical or predicted is open. So a closed incident would stay
        listed for ever; here it is dropped, from the list as well.
        """
        current = self.left_for_human
        if not current:
            return []
        still_open = await self.service.db.run(lambda s: {
            "incident": {i["id"] for i in repository.open_incidents(s)},
            "predicted": {p["id"] for p in repository.open_predicted_incidents(s)},
        })
        kept = [h for h in current if h["incident_id"] in still_open[h["source"]]]
        if self.left_for_human is current:  # a run may have replaced it meanwhile
            self.left_for_human = kept
        return kept

    async def _propose(self, decision: Decision) -> Decision:
        """Check the target, save the proposal, start its workflow."""
        p = decision.proposal
        if not p["read_only"] and p["target"] in versions.DEMO_CONTAINERS:
            # Phase 5: never restart or stop a demo-app version while the
            # Deployment Agent is starting, checking or rolling it back. (The
            # deployment pre-checks do the same the other way round.)
            active = await self.service.db.run(
                lambda s: repository.active_deployment(s, versions.APP))
            if active:
                return Decision("wait", f"Deployment #{active['id']} of the demo app is "
                                        f"{active['status']}; {p['action']} on {p['target']} "
                                        "waits until it has finished.")
        try:
            await self.service.check_target(p["action"], p["target"])
        except ActionBlocked as exc:
            return Decision("human", f"Blocked by a safety rule: {exc.message} Left for a human.")
        except DockerError as exc:
            return Decision("wait", f"Docker is unavailable, so {p['target']} cannot be checked "
                                    f"and nothing is proposed: {exc.message} {exc.hint}")
        try:
            row = await self.service.db.run(
                lambda s: repository.create_remediation_action(s, dict(p)))
        except DatabaseError as exc:
            if exc.code == "conflict":
                return Decision("wait", "Another run proposed an action for this incident first.")
            raise
        self.service.launch(row["id"])  # in the background: never blocks this run
        kind = "runs automatically (read-only)" if row["read_only"] else "awaits approval"
        return Decision("propose", f"Proposed #{row['id']}: {row['action']} on {row['target']} "
                                   f"(risk {row['risk']}) - {kind}. {row['reason']}",
                        {**p, "id": row["id"]})
