"""Phase 11: event-driven runs. An alert from Alertmanager starts a NORMAL run.

    Prometheus (fast "event" rules, every 5 s)
        -> Alertmanager -> POST /api/events/alertmanager (backend, Docker network only)
        -> EventTrigger.receive()   checks for repeats, answers at once
        -> one orchestrator run with trigger="event", a moment later

What an event can do: make the next orchestrator run happen SOONER. Nothing
else. The run re-reads the real metrics from Prometheus and decides for
itself, exactly like a scheduled run. The values inside an alert are never
used; only its name, status and fingerprint are kept, as a record of what
started the run. An event cannot approve, run or skip an action: those need
the approver token, and no code here even looks at actions.

An alert storm cannot start a storm of runs:
  * repeats (same fingerprint, start time and status) are ignored;
  * alerts that arrive while a run is waiting to start JOIN that run;
  * event runs are at least `min_gap_seconds` apart.
So however many alerts arrive, there is at most one event run per gap.

If Alertmanager is down, nothing calls the webhook and nothing here runs. The
15-second schedule (OrchestratorService._loop) does not depend on this class
at all, so it keeps working as the backup.
"""

import asyncio
import logging
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

# How many alert names / fingerprints are kept per run as a record. A storm
# of thousands is counted, not listed.
MAX_LISTED = 20
# How many (fingerprint, start, status) keys are remembered for spotting repeats.
MAX_REMEMBERED = 5000

RunOnce = Callable[..., Awaitable[dict[str, Any]]]


class EventTrigger:
    def __init__(self, run_once: RunOnce, *, coalesce_seconds: float = 1.0,
                 min_gap_seconds: float = 5.0, remember_seconds: float = 3600.0,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep):
        self._run_once = run_once
        self.coalesce_seconds = coalesce_seconds
        self.min_gap_seconds = min_gap_seconds
        self.remember_seconds = remember_seconds
        self._clock = clock
        self._sleep = sleep
        self._seen: OrderedDict[tuple[str, str, str], float] = OrderedDict()
        self._pending: dict[str, Any] | None = None  # the alerts waiting for the next run
        self._task: asyncio.Task | None = None
        self._last_run_at: float | None = None
        self.counts = {"received": 0, "accepted": 0, "repeats": 0, "runs_started": 0,
                       "runs_failed": 0}
        self.last_event: dict[str, Any] | None = None
        self.last_run: dict[str, Any] | None = None

    # ------------------------------------------------------------- receiving

    def receive(self, alerts: list[dict[str, Any]]) -> dict[str, Any]:
        """Take a checked webhook's alerts. Quick: never waits for a run."""
        now = self._clock()
        self._forget_old(now)
        fresh = []
        for a in alerts:
            key = (a["fingerprint"], a["starts_at"], a["status"])
            self.counts["received"] += 1
            if key in self._seen:
                self.counts["repeats"] += 1
                continue
            self._seen[key] = now
            fresh.append(a)
        while len(self._seen) > MAX_REMEMBERED:
            self._seen.popitem(last=False)
        self.counts["accepted"] += len(fresh)
        if fresh:
            self._add_pending(fresh)
            self.last_event = {"at": datetime.now(timezone.utc).isoformat(), "alerts": len(fresh)}
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(self._worker(), name="event-runs")
        return {"accepted": len(fresh), "repeats": len(alerts) - len(fresh),
                "run_pending": self._pending is not None}

    def _forget_old(self, now: float) -> None:
        while self._seen:
            key, at = next(iter(self._seen.items()))
            if now - at < self.remember_seconds:
                break
            self._seen.popitem(last=False)

    def _add_pending(self, fresh: list[dict[str, Any]]) -> None:
        p = self._pending or {"alerts": 0, "firing": 0, "resolved": 0, "names": [],
                              "fingerprints": []}
        p["alerts"] += len(fresh)
        for a in fresh:
            p[a["status"]] += 1
            if a["name"] not in p["names"] and len(p["names"]) < MAX_LISTED:
                p["names"].append(a["name"])
            if len(p["fingerprints"]) < MAX_LISTED:
                p["fingerprints"].append(a["fingerprint"])
        self._pending = p

    # --------------------------------------------------------------- running

    async def _worker(self) -> None:
        """Start runs while alerts are waiting: one run per batch, gaps between."""
        while self._pending is not None:
            wait = self.coalesce_seconds
            if self._last_run_at is not None:
                wait = max(wait, self._last_run_at + self.min_gap_seconds - self._clock())
            await self._sleep(wait)
            batch, self._pending = self._pending, None
            self._last_run_at = self._clock()
            self.counts["runs_started"] += 1
            try:
                # wait=True: if a scheduled run is going, this one follows it.
                record = await self._run_once("event", trigger_details=batch, wait=True)
                self.last_run = {"run_id": record["run_id"], "status": record["status"],
                                 "alerts": batch["alerts"]}
                if record["status"] == "failed":
                    self.counts["runs_failed"] += 1
            except Exception:  # never let the worker die silently; the schedule goes on
                self.counts["runs_failed"] += 1
                log.exception("Event-driven run failed")

    async def wait_idle(self) -> None:
        """Tests: wait until every pending event run has finished."""
        while self._task is not None and not self._task.done():
            await asyncio.wait({self._task})

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def status(self, enabled: bool) -> dict[str, Any]:
        return {"enabled": enabled, "coalesce_seconds": self.coalesce_seconds,
                "min_gap_seconds": self.min_gap_seconds, "run_pending": self._pending is not None,
                **self.counts, "last_event": self.last_event, "last_run": self.last_run}
