"""Phase 12: advice for one problem, from the playbook and what past fixes did.

Pure: no database, no Docker. The Remediation Agent calls choose() instead of
playbook.match(); if anything here fails, the agent uses playbook.match()
exactly as before (see agents/remediation_agent.py).

What learning MAY do:
  * RANK the enabled playbook rules that already match this problem, and
  * ADVISE the approver (past results, "consider watching first").
What it can NEVER do: approve, run, skip or hide an action; lower an action's
risk; change a limit; edit playbooks.yml; enable a disabled rule (disabled
rules are not even loaded); or add an action to the allowlist. It only ever
picks one of the rules the playbook itself offers, and every disruptive
action still waits for a person with the approver token.

The ranking is used only when ALL of these hold:
  1. no action was proposed for this incident before (once proposed, the
     choice is kept; after a rejection no other disruptive action is offered);
  2. the playbook's first choice is disruptive, and at least two disruptive
     rules match (disruptive is only ever compared with disruptive);
  3. a compared rule is never riskier than the playbook's first choice;
  4. every compared rule has at least `min_results` verified results.
Otherwise the playbook order is kept, and the reason says which rule stopped it.
"""

from dataclasses import dataclass, field
from typing import Any

from ..remediation.actions import ALLOWLIST, RISK_ORDER
from ..remediation.playbook import Playbook, Rule
from .knowledge import Knowledge, key_text, situation_key


@dataclass
class Advice:
    rule: Rule | None  # the rule to use (None = no rule matches)
    playbook_choice: str | None
    learned_choice: str | None
    changed: bool
    reason: str
    situation: str
    options: list[dict[str, Any]] = field(default_factory=list)
    watch_first: dict[str, Any] | None = None
    blocked: str | None = None  # set = propose nothing new (a person rejected it)
    used_learning: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"playbook_choice": self.playbook_choice, "learned_choice": self.learned_choice,
                "changed": self.changed, "reason": self.reason, "situation": self.situation,
                "options": self.options, "watch_first": self.watch_first,
                "blocked": self.blocked, "used_learning": self.used_learning}

    def summary(self) -> str:
        """One short sentence for the agent's message (information only)."""
        chosen = next((o for o in self.options if o["rule_id"] == self.learned_choice), None)
        text = chosen["text"] if chosen else self.reason
        if self.watch_first and self.watch_first.get("usually_clears"):
            text += " Past incidents like this usually cleared without a fix."
        return text


def _disruptive(rule: Rule) -> bool:
    return not ALLOWLIST[rule.action].read_only


def _risk(rule: Rule) -> int:
    return RISK_ORDER.index(rule.risk)


def choose(candidate: dict[str, Any], playbook: Playbook, knowledge: Knowledge,
           history: list[dict]) -> Advice:
    """Which rule to use for this problem, and why. `history` = this incident's
    earlier remediation actions (oldest first)."""
    key = situation_key(candidate["source"], candidate["metric"], candidate.get("severity"),
                        candidate.get("target"))
    matches = [r for r in playbook.rules if r.matches(candidate)]
    if not matches:
        return Advice(None, None, None, False, "No playbook rule matches.", key_text(key))
    first = matches[0]
    n = knowledge.min_results
    situation = knowledge.get(key)
    watch = situation.watch_first(n) if situation else {
        "cleared_without_fix": 0, "closed": 0, "enough_data": False, "median_seconds": None,
        "share": None, "usually_clears": False}
    riskier = {r.id for r in matches if _disruptive(r) and _risk(r) > _risk(first)}
    options = [{
        "rule_id": r.id, "action": r.action, "risk": r.risk, "disruptive": _disruptive(r),
        "playbook_position": i + 1,
        "refused": ("riskier than the playbook's first choice" if r.id in riskier else None),
        **knowledge.action(key, r.action).view(n),
    } for i, r in enumerate(matches)]

    def advice(rule: Rule, reason: str, used: bool = False, blocked: str | None = None):
        if watch["usually_clears"]:
            reason += (f" Consider watching first: {watch['cleared_without_fix']} of "
                       f"{watch['closed']} past incidents like this cleared with no fix "
                       f"(median {watch['median_seconds']:.0f} s). A stopped SIMULATED FAULT "
                       "also looks like this. The proposal is still made.")
        return Advice(rule, first.id, rule.id if rule else None,
                      bool(rule and rule.id != first.id), reason, key_text(key), options,
                      watch, blocked, used)

    # 1. Once proposed, the choice is kept.
    earlier = [h for h in history if not h["read_only"]]
    if earlier:
        last = earlier[-1]
        kept = next((r for r in matches if r.id == last["playbook_id"]), None)
        rejected = [h for h in earlier if h["status"] == "rejected"]
        if kept is not None:
            return advice(kept, f"Kept the earlier choice ({kept.action}, action "
                                f"#{last['id']}): learning never switches an incident's action.")
        if rejected and _disruptive(first) and first.action != rejected[-1]["action"]:
            return advice(None, (f"A person rejected {rejected[-1]['action']} "
                                 f"(#{rejected[-1]['id']}) for this incident, so no other "
                                 "disruptive action is offered."),
                          blocked=f"{rejected[-1]['action']} was rejected for this incident")
        return advice(first, "The earlier rule no longer matches; the playbook's first choice "
                             "is used.")

    # 2-4. Rank, or say why not.
    if not _disruptive(first):
        return advice(first, "The playbook's choice is read-only diagnostics, which are not "
                             "ranked.")
    compared = [r for r in matches if _disruptive(r) and r.id not in riskier]
    if len(compared) < 2:
        own = options[0]["text"]
        extra = (" A riskier matching rule was not considered." if riskier else "")
        return advice(first, f"Only one disruptive rule can be chosen, so the playbook order is "
                             f"kept.{extra} {own}")
    stats = {r.id: knowledge.action(key, r.action).view(n) for r in compared}
    short = [r for r in compared if not stats[r.id]["enough_data"]]
    if short:
        names = ", ".join(f"{r.action} ({stats[r.id]['tries']}/{n})" for r in short)
        return advice(first, f"Not enough data yet to rank: {names}. Playbook order kept.")
    best = max(compared, key=lambda r: (stats[r.id]["score"], -matches.index(r)))
    if best is first:
        return advice(first, f"Ranked by past results: {first.action} has the best score "
                             f"({stats[first.id]['score']:.2f}), the same as the playbook's "
                             "choice.", used=True)
    return advice(best, (f"Ranked by past results: {best.action} (score "
                         f"{stats[best.id]['score']:.2f}) beats the playbook's first choice "
                         f"{first.action} (score {stats[first.id]['score']:.2f}). Its risk "
                         f"({best.risk}) is not higher than {first.risk}."), used=True)
