"""A small, fixed history for the report tests. SIMULATED DATA, written by hand.

The day under test is 2026-12-21 (UTC). Every expected figure below was
worked out BY HAND from these rows (the sums are in the comments), not by
running the code under test, so the tests really check the calculations.

Rows just outside the day are included on purpose (marked OUTSIDE): a correct
report must leave them out. The period is [00:00, 24:00), so a row at exactly
24:00 belongs to the next day.
"""

from datetime import datetime, timedelta, timezone

from app.db import (
    Deployment,
    Event,
    Incident,
    MetricsSnapshot,
    PredictedIncident,
    Prediction,
    RemediationAction,
)

UTC = timezone.utc
DAY = datetime(2026, 12, 21, tzinfo=UTC)
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)  # the clock when reports are made


def at(hh: int, mm: int = 0, ss: int = 0, day: datetime = DAY) -> datetime:
    return day.replace(hour=hh, minute=mm, second=ss)


def _remediation(id, incident_id, status, approver=None, read_only=False, dry_run=False,
                 proposed=None, **times):
    return RemediationAction(
        id=id, source="incident", incident_id=incident_id, metric="cpu",
        playbook_id="restart-overloaded-container",
        action="collect_diagnostics" if read_only else "restart_container",
        target="synagents-demo-v1", read_only=read_only, reason="SIMULATED test reason",
        risk="none" if read_only else "medium", expected_effect="", attempt=1, dry_run=dry_run,
        status=status, approver=approver, proposed_at=proposed or at(14),
        expires_at=(proposed or at(14)) + timedelta(minutes=15), **times)


def _deployment(id, kind, frm, to, status, hh):
    return Deployment(id=id, app="demo-app", kind=kind, from_version=frm, to_version=to,
                      status=status, requested_by="tester", requested_at=at(hh),
                      expires_at=at(hh) + timedelta(minutes=15), finished_at=at(hh, 5))


def rows() -> list:
    out: list = []
    # --- metrics_snapshots ------------------------------------------------------
    # cpu    10, 20, 90, NULL   -> 3 readings, avg 40,   peak 90   at 10:00:30
    # memory 40, 50, NULL, 60   -> 3 readings, avg 50,   peak 60   at 10:00:45
    # disk   50, 50, 50, 50     -> 4 readings, avg 50,   peak 50   at 10:00:00 (first)
    # net    1000, 3000, NULL, 2000 -> 3 readings, avg 2000, peak 3000 at 10:00:15
    for ss, cpu, mem, net in ((0, 10, 40, 1000), (15, 20, 50, 3000), (30, 90, None, None),
                              (45, None, 60, 2000)):
        out.append(MetricsSnapshot(timestamp=at(10, 0, ss), cpu=cpu, memory=mem, disk=50.0,
                                   network=net, load=1.0))
    out.append(MetricsSnapshot(timestamp=DAY - timedelta(seconds=1), cpu=99, memory=99,
                               disk=99, network=99))  # OUTSIDE (day before)
    out.append(MetricsSnapshot(timestamp=DAY + timedelta(days=1), cpu=99, memory=99,
                               disk=99, network=99))  # OUTSIDE (exactly 24:00)

    # --- events: failed monitoring runs, blocked deployments, the detection -----
    for hh, msg in ((3, "Monitoring failed: A"), (4, "Monitoring failed: A"),
                    (5, "Monitoring failed: B")):
        out.append(Event(created_at=at(hh), level="error", source="monitor", message=msg,
                         details={}))
    out.append(Event(created_at=DAY - timedelta(hours=1), level="error", source="monitor",
                     message="Monitoring failed: A", details={}))  # OUTSIDE
    for hh in (16, 17):
        out.append(Event(created_at=at(hh), level="warning", source="deploy",
                         message="Deployment of v2 BLOCKED (asked by t): risk", details={}))
    out.append(Event(created_at=DAY + timedelta(days=1, hours=1), level="warning",
                     source="deploy", message="Deployment of v2 BLOCKED", details={}))  # OUTSIDE
    out.append(Event(created_at=at(10, 0, 30), level="error", source="analyze",
                     message="Incident opened: cpu at 92.0% (critical).",
                     details={"metric": "cpu", "severity": "critical", "value": 92.0,
                              "threshold": 85.0}))

    # --- incidents (opened in the day) -----------------------------------------
    # #1 cpu critical      10:00:30 -> 10:10:30   600 s
    # #2 memory warning    12:00    -> 12:30     1800 s
    # #3 container_cpu critical on the demo app, 13:00, still open
    # critical 2, warning 1; resolved 2; still open 1; MTTR (600+1800)/2 = 1200 s
    out += [
        Incident(id=1, severity="critical", metric="cpu", value=12.0, threshold=85.0,
                 status="resolved", opened_at=at(10, 0, 30), resolved_at=at(10, 10, 30)),
        Incident(id=2, severity="warning", metric="memory", value=50.0, threshold=80.0,
                 status="resolved", opened_at=at(12), resolved_at=at(12, 30)),
        Incident(id=3, severity="critical", metric="container_cpu", target="synagents-demo-v1",
                 value=99.0, threshold=85.0, status="open", opened_at=at(13)),
        # OUTSIDE: opened the day before (resolved inside the day: still not counted)
        Incident(id=9, severity="critical", metric="disk", value=10.0, threshold=90.0,
                 status="resolved", opened_at=DAY - timedelta(hours=1), resolved_at=at(1)),
        # OUTSIDE: opened 10 minutes after the day; it confirms prediction P3 below
        Incident(id=4, severity="warning", metric="memory", value=81.0, threshold=80.0,
                 status="resolved", opened_at=DAY + timedelta(days=1, minutes=10),
                 resolved_at=DAY + timedelta(days=1, minutes=20)),
    ]

    # --- predicted failures --------------------------------------------------
    # P1 cpu    10:00  -> incident #1 at 10:00:30 (within 60 min): followed
    # P2 disk   15:00  -> no disk incident afterwards:            not followed
    # P3 memory 23:30  -> incident #4 at 00:10 next day (40 min):  followed
    # opened 3, followed 2, not followed 1.
    # Host incidents with no prediction in the 60 min before: #2 (memory 12:00) = 1.
    for id, metric, opened in ((1, "cpu", at(10)), (2, "disk", at(15)), (3, "memory", at(23, 30))):
        out.append(PredictedIncident(id=id, metric=metric, severity="warning", risk=75.0,
                                     reason="SIMULATED test reason", opened_at=opened,
                                     status="resolved", resolved_at=opened + timedelta(minutes=5)))

    # --- risk scores: 10, 20, 30, 80 over 2 runs -> 4 scores, avg 35, peak 80 ------
    for hh, run, risk in ((8, "r1", 10.0), (8, "r1", 20.0), (9, "r2", 30.0), (9, "r2", 80.0)):
        out.append(Prediction(created_at=at(hh), run_id=run, metric="cpu", risk=risk,
                              reason=""))
    out.append(Prediction(created_at=DAY - timedelta(minutes=1), run_id="r0", metric="cpu",
                          risk=99.0, reason=""))  # OUTSIDE

    # --- remediation actions proposed in the day -----------------------------
    # succeeded 2 (A1, A6), rejected 1, expired 1, failed 1, dry_run 1  -> total 6
    # approved = has an approver, not rejected/expired, not read-only = A1, A4, A5 = 3
    # read-only auto-run = A6 = 1; dry run = A5 = 1
    out += [
        _remediation(1, 1, "succeeded", "alice", proposed=at(10, 1), decided_at=at(10, 2),
                     started_at=at(10, 2, 5), executed_at=at(10, 2, 10),
                     finished_at=at(10, 2, 50),
                     metrics_before={"value": 95.0}, metrics_after={"value": 12.0},
                     verification={"summary": "PASS cpu below 70 (Now 12.0.)"}),
        _remediation(2, 2, "rejected", "bob", decided_at=at(14, 1), decision_note="not now"),
        _remediation(3, 3, "expired", decided_at=at(14, 15)),
        _remediation(4, 100, "failed", "alice", decided_at=at(14, 2), finished_at=at(14, 5)),
        _remediation(5, 101, "dry_run", "alice", dry_run=True, decided_at=at(14, 2)),
        _remediation(6, 102, "succeeded", read_only=True, started_at=at(14)),
        _remediation(7, 103, "succeeded", "alice", proposed=DAY - timedelta(hours=2)),  # OUTSIDE
    ]

    # --- deployments requested in the day -------------------------------------
    # 5 rows: 4 deploys + 1 manual rollback; succeeded 2 (D1, D3); automatic
    # rollback 1 (D2, to v3-broken = SIMULATED FAULT); failed 1; rejected 1.
    out += [
        _deployment(1, "deploy", "v1", "v2", "succeeded", 18),
        _deployment(2, "deploy", "v2", "v3-broken", "rolled_back", 19),
        _deployment(3, "rollback", "v2", "v1", "succeeded", 20),
        _deployment(4, "deploy", "v1", "v2", "failed", 21),
        _deployment(5, "deploy", "v1", "v2", "rejected", 22),
    ]
    return out


async def seed(db) -> None:
    def add(session):
        session.add_all(rows())
    await db.run(add)
