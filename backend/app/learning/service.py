"""Phase 12: the learning, wired to the database. ADVICE AND RANKING ONLY.

The knowledge is computed fresh from remediation_actions, incidents and
predicted_incidents every time it is needed (each remediation run, each
dashboard refresh). So a verified result is used by the very next proposal,
and no copy of the history can ever disagree with the real tables.

Nothing in this file can approve, run, skip or hide an action. It reads three
tables, and writes only to its own table, learning_decisions.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..db import Database, repository
from . import knowledge as kn
from .advisor import Advice

log = logging.getLogger(__name__)

CAVEAT = ("Much of this history comes from tests with the SIMULATED FAULT on the demo "
          "app. When the fault button is stopped by hand, the incident also \"clears by "
          "itself\", so \"watch first\" figures are about tests, not real outages.")


@dataclass
class LearningSettings:
    enabled: bool = True
    min_results: int = 5  # verified results needed before a score is given
    recurrence_minutes: float = 10


class LearningService:
    def __init__(self, db: Database, settings: LearningSettings | None = None):
        self.db = db
        self.settings = settings or LearningSettings()

    async def knowledge(self, as_of: datetime | None = None) -> kn.Knowledge:
        rows = await self.db.run(repository.learning_rows)
        return kn.build(rows, min_results=self.settings.min_results,
                        recurrence_minutes=self.settings.recurrence_minutes, as_of=as_of)

    async def record(self, action_id: int, advice: Advice) -> None:
        """Freeze what was known when this action was proposed. Never raises."""
        fields = {"action_id": action_id, "situation": advice.situation,
                  "options": advice.options, "playbook_choice": advice.playbook_choice,
                  "learned_choice": advice.learned_choice, "changed": advice.changed,
                  "used_learning": advice.used_learning, "watch_first": advice.watch_first,
                  "reason": advice.reason, "min_results": self.settings.min_results}
        try:
            await self.db.run(lambda s: repository.add_learning_decision(s, fields))
        except Exception:
            log.exception("Could not save the learning advice for action #%s", action_id)

    async def record_unavailable(self, action_id: int, why: str) -> None:
        """Learning failed for this proposal: say so; the playbook's rule was used."""
        try:
            await self.db.run(lambda s: repository.add_learning_decision(s, {
                "action_id": action_id, "situation": "unknown", "options": [],
                "playbook_choice": None, "learned_choice": None, "changed": False,
                "used_learning": False, "watch_first": None,
                "reason": f"Learning was unavailable ({why}); the playbook's choice was used.",
                "min_results": self.settings.min_results}))
        except Exception:
            log.exception("Could not save the learning note for action #%s", action_id)

    async def overview(self) -> dict[str, Any]:
        """Everything the Learning section of the Remediation page shows."""
        k = await self.knowledge()
        situations = kn.overview(k)
        charts = [
            {"key": s.key, "action": a.action, "points": a.results}
            for s in k.situations.values() for a in s.actions.values() if a.results
        ]
        decisions, counts = await self.db.run(lambda s: (
            repository.recent_learning_decisions(s, 20), repository.learning_decision_counts(s)))
        return {"enabled": self.settings.enabled, "min_results": self.settings.min_results,
                "recurrence_minutes": self.settings.recurrence_minutes,
                "method": "(successes + 1) / (tries + 2), 95% range = score +/- 1.96 * "
                          "sqrt(score * (1 - score) / (tries + 2))",
                "caveat": CAVEAT, "situations": situations,
                "charts": [{**c, "key": kn.key_text(c["key"])} for c in charts],
                "decisions": decisions, "decision_counts": counts,
                "advice_only": "Learning only advises and ranks. It never approves, runs, "
                               "skips or hides an action."}

    async def for_actions(self, action_ids: list[int]) -> dict[int, dict]:
        return await self.db.run(lambda s: repository.learning_decisions_for(s, action_ids))


def build_from_config(db: Database) -> LearningService:
    from .. import config
    return LearningService(db, LearningSettings(
        enabled=config.LEARNING_ENABLED, min_results=config.LEARNING_MIN_RESULTS,
        recurrence_minutes=config.LEARNING_RECURRENCE_MINUTES))
