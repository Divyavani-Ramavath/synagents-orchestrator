"""Phase 12: replay the real history. Would learning have changed any decision?

For every remediation action ever proposed, oldest first, this asks the
advisor what it WOULD have chosen, using only the results known just before
that proposal (knowledge.build(as_of=...)). It reads the database and writes
nothing.

Run it in the backend container:
    docker compose exec backend python -m app.learning.replay

Two simplifications, stated in every report:
  * the playbook used is today's backend/playbooks.yml (its history is not
    stored);
  * a predicted failure's risk at the time is not stored either, so the
    replay treats it as high enough for its rule (it WAS proposed, so it was).
"""

import json
from datetime import timedelta
from typing import Any

from ..remediation.playbook import Playbook
from . import knowledge as kn
from .advisor import choose


def replay(rows: dict[str, list[dict]], playbook: Playbook, *, min_results: int = 5,
           recurrence_minutes: float = 10) -> dict[str, Any]:
    incidents = {("incident", i["id"]): i for i in rows["incidents"]}
    incidents.update({("predicted", p["id"]): p for p in rows["predicted"]})
    steps = []
    for a in sorted(rows["actions"], key=lambda x: (x["proposed_at"], x["id"])):
        at = kn.parse(a["proposed_at"])
        knowledge = kn.build(rows, min_results=min_results,
                             recurrence_minutes=recurrence_minutes,
                             as_of=at - timedelta(microseconds=1))
        inc = incidents.get((a["source"], a["incident_id"])) or {}
        candidate = {"source": a["source"], "incident_id": a["incident_id"],
                     "metric": a["metric"], "severity": inc.get("severity"),
                     "target": inc.get("target") or a["target"],
                     "risk": 100.0 if a["source"] == "predicted" else None}
        earlier = [h for h in rows["actions"] if (h["source"], h["incident_id"]) ==
                   (a["source"], a["incident_id"]) and h["id"] < a["id"]]
        advice = choose(candidate, playbook, knowledge, earlier)
        used = next((o for o in advice.options if o["action"] == a["action"]), None)
        steps.append({
            "action_id": a["id"], "proposed_at": a["proposed_at"], "action": a["action"],
            "status": a["status"], "situation": advice.situation,
            "rules_matching": len(advice.options),
            "playbook_choice": advice.playbook_choice, "learned_choice": advice.learned_choice,
            "really_used": a["playbook_id"], "changed": advice.changed,
            "blocked": advice.blocked, "ranked": advice.used_learning,
            "known_then": ({k: used[k] for k in ("successes", "failures", "tries", "score")}
                           if used else None),
            "watch_first_advised": bool(advice.watch_first and
                                        advice.watch_first.get("usually_clears")),
            "reason": advice.reason,
        })
    return {
        "proposals": len(steps),
        "changed": sum(s["changed"] for s in steps),
        "blocked": sum(bool(s["blocked"]) for s in steps),
        "ranked": sum(s["ranked"] for s in steps),
        "with_score": sum(bool(s["known_then"] and s["known_then"]["score"] is not None)
                          for s in steps),
        "watch_first_advised": sum(s["watch_first_advised"] for s in steps),
        "max_rules_matching": max((s["rules_matching"] for s in steps), default=0),
        "notes": ["Uses today's playbooks.yml; its history is not stored.",
                  "A predicted failure's risk at the time is not stored; treated as high "
                  "enough for its rule."],
        "steps": steps,
    }


def main() -> None:  # pragma: no cover - run by hand against the real database
    import asyncio

    from .. import config
    from ..db import Database, repository
    from ..remediation.playbook import load_playbook

    async def go():
        db = Database(config.DATABASE_URL)
        try:
            rows = await db.run(repository.learning_rows)
        finally:
            db.close()
        return replay(rows, load_playbook(config.PLAYBOOK_PATH),
                      min_results=config.LEARNING_MIN_RESULTS,
                      recurrence_minutes=config.LEARNING_RECURRENCE_MINUTES)

    print(json.dumps(asyncio.run(go()), indent=1))


if __name__ == "__main__":
    main()
