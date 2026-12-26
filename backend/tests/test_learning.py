"""Phase 12: adaptive learning for remediation decisions. ADVICE AND RANKING ONLY.

MADE-UP DATA: every past result here is invented by the test and written to
the test's own in-memory SQLite database (conftest.py), never to the real
PostgreSQL. Rankings between several rules use a separate TEST playbook (a
temporary file), never backend/playbooks.yml.
"""

import asyncio
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app import config
from app.db import Incident, LearningDecision, RemediationAction
from app.db import repository
from app.learning import knowledge as kn
from app.learning.advisor import choose
from app.learning.replay import replay
from app.learning.service import LearningService, LearningSettings
from app.main import app
from app.orchestrator import OrchestratorService
from app.remediation.playbook import load_playbook
from app.remediation.service import RemediationService, Settings

from .conftest import APPROVER_TOKEN, _no_wait

APP = "synagents-demo-app"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
KEY = ("incident", "container_cpu", "critical", "demo-app")

RULE = """
  - id: {id}
    when: {{source: incident, metric: container_cpu, min_severity: critical}}
    action: {action}
    target: {target}
    risk: {risk}
    reason: TEST rule {id}.
    expected_effect: TEST.
    verify: {{recovered_below: 70}}
"""
RESTART = dict(id="test-restart", action="restart_container", target="incident_target",
               risk="medium")
CLEAN = dict(id="test-clean", action="clean_temp_files", target="demo-temp-folder", risk="low")
STOP = dict(id="test-stop", action="stop_container", target="incident_target", risk="high")


def write_playbook(tmp_path: Path, *rules) -> Path:
    path = tmp_path / "test-playbook.yml"
    path.write_text("rules:\n" + "".join(RULE.format(**r) for r in rules), encoding="utf-8")
    return path


# ----------------------------------------------------------- made-up history


class History:
    """Builds learning_rows()-shaped data, or writes the same rows to a test DB."""

    def __init__(self):
        self.incidents, self.actions, self.predicted = [], [], []
        self.t = T0

    def tick(self, minutes=30):
        self.t += timedelta(minutes=minutes)
        return self.t

    def incident(self, severity="critical", target="synagents-demo-v1", status="resolved",
                 metric="container_cpu", lasted=60):
        opened = self.tick()
        row = {"id": len(self.incidents) + 1, "metric": metric, "target": target,
               "severity": severity, "status": status, "opened_at": opened.isoformat(),
               "resolved_at": (opened + timedelta(seconds=lasted)).isoformat()
               if status == "resolved" else None}
        self.incidents.append(row)
        return row

    def action(self, action="restart_container", status="succeeded", verified=True,
               incident=None, read_only=False, dry_run=False, playbook_id=None, ran=True,
               target="synagents-demo-v1", source="incident"):
        incident = incident or self.incident(target=target)
        at = kn.parse(incident["opened_at"]) + timedelta(seconds=20)
        ran = ran and status in ("succeeded", "failed", "dry_run")
        row = {"id": len(self.actions) + 1, "source": source, "incident_id": incident["id"],
               "metric": incident["metric"], "playbook_id": playbook_id or f"pb-{action}",
               "action": action, "target": target, "read_only": read_only, "dry_run": dry_run,
               "risk": "medium", "status": status,
               "verified": verified if status in ("succeeded", "failed") else None,
               "proposed_at": at.isoformat(),
               "decided_at": (at + timedelta(seconds=5)).isoformat(),
               "started_at": (at + timedelta(seconds=6)).isoformat() if ran else None,
               "finished_at": (at + timedelta(seconds=40)).isoformat()
               if status in ("succeeded", "failed", "dry_run") else None}
        self.actions.append(row)
        return row

    def results(self, action, successes, failures, **kw):
        for _ in range(successes):
            self.action(action, "succeeded", True, **kw)
        for _ in range(failures):
            self.action(action, "failed", False, **kw)

    def rows(self):
        return {"actions": self.actions, "incidents": self.incidents, "predicted": self.predicted}

    def save(self, db):
        """Write these MADE-UP rows to the TEST database (SQLite in memory)."""
        def write(s):
            for i in self.incidents:
                s.add(Incident(id=i["id"], severity=i["severity"], metric=i["metric"],
                               target=i["target"], value=90.0, threshold=85.0,
                               status=i["status"], opened_at=kn.parse(i["opened_at"]),
                               resolved_at=kn.parse(i["resolved_at"])))
            for a in self.actions:
                s.add(RemediationAction(
                    id=a["id"], source=a["source"], incident_id=a["incident_id"],
                    metric=a["metric"], playbook_id=a["playbook_id"], action=a["action"],
                    target=a["target"], read_only=a["read_only"], dry_run=a["dry_run"],
                    reason="MADE-UP test history", risk=a["risk"], status=a["status"],
                    verification=None if a["verified"] is None else {"passed": a["verified"]},
                    proposed_at=kn.parse(a["proposed_at"]),
                    expires_at=kn.parse(a["proposed_at"]) + timedelta(minutes=15),
                    decided_at=kn.parse(a["decided_at"]), started_at=kn.parse(a["started_at"]),
                    finished_at=kn.parse(a["finished_at"])))
        asyncio.run(db.run(write))


def stats(h: History, action="restart_container", min_results=5, **kw):
    return kn.build(h.rows(), min_results=min_results, **kw).action(KEY, action).view(min_results)


# ------------------------------------------------------------ the calculation


def test_the_score_is_the_smoothed_rate_with_its_95_percent_range():
    s = kn.score(8, 0)
    p = 9 / 10
    assert s["score"] == 0.9
    assert s["low"] == round(p - 1.96 * math.sqrt(p * (1 - p) / 10), 4)  # 0.7141
    assert s["high"] == 1.0  # kept within 0..1
    assert kn.score(0, 0)["score"] == 0.5  # no data: no opinion either way


def test_no_data_says_not_enough_data_yet():
    view = stats(History())
    assert view["tries"] == 0 and view["score"] is None and not view["enough_data"]
    assert view["text"].startswith("Not enough data yet")


def test_too_little_data_gives_no_score():
    h = History()
    h.results("restart_container", 3, 1)
    view = stats(h)
    assert (view["successes"], view["failures"], view["tries"]) == (3, 1, 4)
    assert view["score"] is None and "4 verified result(s)" in view["text"]


def test_the_minimum_is_a_setting():
    h = History()
    h.results("restart_container", 3, 0)
    assert stats(h, min_results=3)["score"] == round(4 / 5, 4)


def test_only_successes():
    h = History()
    h.results("restart_container", 5, 0)
    view = stats(h)
    assert view["score"] == round(6 / 7, 4) and view["text"].startswith(
        "restart_container worked 5 of 5 times")


def test_only_failures():
    h = History()
    h.results("restart_container", 0, 5)
    assert stats(h)["score"] == round(1 / 7, 4)


def test_excluded_results_are_counted_but_never_scored():
    h = History()
    h.results("restart_container", 5, 0)
    h.action(status="dry_run", dry_run=True)
    h.action(status="expired", verified=None)
    h.action(status="failed", verified=None)  # an error before verification: unknown
    h.action(status="proposed", verified=None)
    h.action(status="rejected", verified=None)
    h.action(status="rejected", verified=None)
    view = stats(h)
    assert (view["successes"], view["failures"]) == (5, 0)
    assert view["rejected"] == 2  # shown separately ...
    assert view["score"] == round(6 / 7, 4)  # ... and not in the score
    assert view["excluded"] == {"dry run": 1, "expired": 1, "unknown result": 1,
                                "not finished": 1}


def test_read_only_diagnostics_are_left_out():
    h = History()
    h.results("collect_diagnostics", 6, 0, read_only=True)
    view = stats(h, "collect_diagnostics")
    assert view["tries"] == 0 and view["excluded"] == {"read-only diagnostics": 6}


def test_every_demo_app_version_is_one_service_and_severity_is_its_own_situation():
    h = History()
    h.results("restart_container", 2, 0, target="synagents-demo-v1")
    h.results("restart_container", 2, 0, target="synagents-demo-v2")
    h.results("restart_container", 1, 0, target="synagents-demo-v3-broken")
    warning = h.incident(severity="warning")
    h.action(incident=warning)
    k = kn.build(h.rows())
    assert k.action(KEY, "restart_container").successes == 5
    assert k.action(("incident", "container_cpu", "warning", "demo-app"),
                    "restart_container").successes == 1


def test_watch_first_counts_only_closed_incidents_where_no_fix_ran():
    h = History()
    for seconds in (30, 50, 70, 90, 110):
        h.incident(lasted=seconds)  # cleared with no fix at all
    h.action(status="rejected", verified=None, incident=h.incident(lasted=40))  # no fix ran
    h.results("restart_container", 2, 0)  # a fix ran: left out
    h.incident(status="open")  # still open: left out
    watch = kn.build(h.rows()).get(KEY).watch_first(5)
    assert watch["cleared_without_fix"] == 6 and watch["closed"] == 8
    assert watch["median_seconds"] == 60.0  # 30 40 50 70 90 110
    assert watch["usually_clears"] is True  # 6 of 8 > half


def test_coming_back_is_shown_separately_and_not_in_the_score():
    h = History()
    h.results("restart_container", 5, 0)
    fix = h.actions[-1]
    again = kn.parse(fix["finished_at"]) + timedelta(minutes=4)  # within 10 minutes
    h.incidents.append({"id": 99, "metric": "container_cpu", "target": "synagents-demo-v2",
                        "severity": "critical", "status": "open",
                        "opened_at": again.isoformat(), "resolved_at": None})
    view = stats(h)
    assert (view["came_back"], view["came_back_of"]) == (1, 5)
    assert view["score"] == round(6 / 7, 4)


def test_only_what_was_known_at_a_moment_is_used():
    h = History()
    h.results("restart_container", 5, 0)
    middle = kn.parse(h.actions[2]["finished_at"]) + timedelta(seconds=1)
    assert stats(h, as_of=middle)["successes"] == 3


# ------------------------------------------------------------------ the advisor


def candidate(**kw):
    return {"source": "incident", "incident_id": 1000, "metric": "container_cpu",
            "severity": "critical", "target": "synagents-demo-v1", "value": 97.0, "risk": None,
            **kw}


def advise(tmp_path, h, *rules, history=(), min_results=5):
    playbook = load_playbook(write_playbook(tmp_path, *rules))
    return choose(candidate(), playbook, kn.build(h.rows(), min_results=min_results),
                  list(history))


def test_with_several_rules_the_better_past_result_wins(tmp_path):
    h = History()
    h.results("restart_container", 1, 4)  # score 2/7
    h.results("clean_temp_files", 5, 0)  # score 6/7
    advice = advise(tmp_path, h, RESTART, CLEAN)
    assert advice.playbook_choice == "test-restart"
    assert advice.learned_choice == "test-clean" and advice.changed and advice.used_learning
    assert advice.rule.action == "clean_temp_files"
    assert [o["tries"] for o in advice.options] == [5, 5]


def test_without_enough_data_for_every_option_the_playbook_order_is_kept(tmp_path):
    h = History()
    h.results("restart_container", 1, 4)
    h.results("clean_temp_files", 4, 0)  # only 4
    advice = advise(tmp_path, h, RESTART, CLEAN)
    assert advice.rule.id == "test-restart" and not advice.changed and not advice.used_learning
    assert "Not enough data yet to rank: clean_temp_files (4/5)" in advice.reason


def test_a_riskier_learned_choice_is_refused(tmp_path):
    h = History()
    h.results("clean_temp_files", 1, 4)  # low risk, bad results
    h.results("restart_container", 5, 0)  # medium risk, good results
    h.results("stop_container", 5, 0)  # high risk, good results
    advice = advise(tmp_path, h, CLEAN, RESTART, STOP)
    assert advice.rule.id == "test-clean" and not advice.changed
    refused = {o["action"]: o["refused"] for o in advice.options}
    assert refused["restart_container"] == refused["stop_container"] == \
        "riskier than the playbook's first choice"


def test_a_tie_keeps_the_playbook_order(tmp_path):
    h = History()
    h.results("restart_container", 5, 0)
    h.results("clean_temp_files", 5, 0)
    assert advise(tmp_path, h, RESTART, CLEAN).rule.id == "test-restart"


def test_an_incidents_choice_is_kept_once_proposed(tmp_path):
    h = History()
    h.results("restart_container", 0, 5)
    h.results("clean_temp_files", 5, 0)
    earlier = [{"id": 7, "source": "incident", "incident_id": 1000, "read_only": False,
                "status": "failed", "action": "restart_container",
                "playbook_id": "test-restart"}]
    advice = advise(tmp_path, h, RESTART, CLEAN, history=earlier)
    assert advice.rule.id == "test-restart" and "Kept the earlier choice" in advice.reason


def test_a_rejection_is_respected_no_other_disruptive_action_is_offered(tmp_path):
    h = History()
    h.results("restart_container", 5, 0)
    h.results("clean_temp_files", 5, 0)
    earlier = [{"id": 8, "source": "incident", "incident_id": 1000, "read_only": False,
                "status": "rejected", "action": "stop_container", "playbook_id": "gone-rule"}]
    advice = advise(tmp_path, h, RESTART, CLEAN, history=earlier)
    assert advice.blocked and advice.rule is None
    assert "rejected stop_container (#8)" in advice.reason


def test_read_only_diagnostics_are_never_ranked_against_disruptive_actions(tmp_path):
    diag = dict(id="test-diag", action="collect_diagnostics", target="busiest_container",
                risk="none")
    h = History()
    h.results("restart_container", 5, 0)
    advice = advise(tmp_path, h, diag, RESTART)
    assert advice.rule.id == "test-diag" and not advice.used_learning


def test_the_real_playbook_offers_one_rule_per_problem_so_nothing_is_ranked():
    h = History()
    h.results("restart_container", 8, 0)
    advice = choose(candidate(), load_playbook(config.PLAYBOOK_PATH), kn.build(h.rows()), [])
    # stop-runaway-container also matches, but it is disabled, so it is not loaded
    assert [o["rule_id"] for o in advice.options] == ["restart-overloaded-container"]
    assert advice.rule.id == "restart-overloaded-container" and not advice.changed
    assert "restart_container worked 8 of 8 times" in advice.reason


def test_watch_first_is_advised_but_the_proposal_is_still_made(tmp_path):
    h = History()
    for _ in range(6):
        h.incident()
    advice = advise(tmp_path, h, RESTART)
    assert advice.rule.id == "test-restart"
    assert "Consider watching first: 6 of 6" in advice.reason
    assert "SIMULATED FAULT" in advice.reason


def test_replay_reports_honestly_what_would_have_changed(tmp_path):
    h = History()
    h.results("restart_container", 1, 4)
    h.results("clean_temp_files", 5, 0)
    h.action("restart_container", "succeeded", True, playbook_id="test-restart")
    result = replay(h.rows(), load_playbook(write_playbook(tmp_path, RESTART, CLEAN)))
    assert result["proposals"] == 11
    last = result["steps"][-1]
    assert last["changed"] and last["learned_choice"] == "test-clean"
    assert result["steps"][0]["known_then"]["tries"] == 0  # nothing known at the start
    assert result["changed"] == 1


# -------------------------------------------- inside the real agent (test DB only)


@pytest.fixture
def ranked(db, prometheus, docker, checkpointer, tmp_path, deployment, reporting):
    """An orchestrator whose playbook is the TEST playbook: restart first, clean second."""
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    remediation = RemediationService(
        db, prometheus.agent().prometheus, docker.client(),
        playbook_path=write_playbook(tmp_path, RESTART, CLEAN), temp_dir=scratch,
        settings=Settings(verify_wait_seconds=0), checkpointer=checkpointer, sleep=_no_wait)
    docker.add(APP)
    prometheus.containers[APP] = 97.0
    orchestrator = OrchestratorService(
        prometheus.agent(), db, interval_seconds=15, retrain_enabled=False,
        remediation=remediation, deployment=deployment, reporting=reporting,
        learning=LearningService(db, LearningSettings(min_results=5)))
    from app.main import get_orchestrator
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    return orchestrator


def cycle(orchestrator, times=2):
    async def go():
        for _ in range(times):
            await orchestrator.run_once("manual")
            await orchestrator.remediation.wait_idle()
    asyncio.run(go())


def actions(db):
    return asyncio.run(db.run(lambda s: list(s.scalars(
        select(RemediationAction).order_by(RemediationAction.id)))))


def decisions(db):
    return asyncio.run(db.run(lambda s: [repository.learning_decision_to_dict(r) for r in
                                         s.scalars(select(LearningDecision))]))


def pending_api():
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://t") as c:
            return (await c.get("/api/remediation/pending")).json()
    return asyncio.run(go())


def test_the_agent_proposes_the_learned_choice_and_saves_what_it_knew(ranked, db, docker):
    h = History()
    h.results("restart_container", 1, 4)
    h.results("clean_temp_files", 5, 0)
    h.save(db)
    cycle(ranked)
    new = actions(db)[-1]
    assert new.action == "clean_temp_files" and new.status == "proposed"
    [saved] = decisions(db)
    assert saved["action_id"] == new.id and saved["changed"]
    assert (saved["playbook_choice"], saved["learned_choice"]) == ("test-restart", "test-clean")
    counts = {o["action"]: (o["successes"], o["tries"], o["score"]) for o in saved["options"]}
    assert counts == {"restart_container": (1, 5, round(2 / 7, 4)),
                      "clean_temp_files": (5, 5, round(6 / 7, 4))}
    # the approver sees it
    [box] = pending_api()["pending"]
    assert box["learning"]["learned_choice"] == "test-clean"
    assert docker.mutations() == []  # nothing ran


def test_learning_never_approves_or_runs_anything(ranked, db, docker):
    h = History()
    h.results("restart_container", 0, 5)
    h.results("clean_temp_files", 5, 0)
    h.save(db)
    cycle(ranked, times=4)
    new = actions(db)[-1]
    assert new.status == "proposed" and new.approver is None and new.decided_at is None
    assert docker.mutations() == []
    # even a learned choice needs the approver token
    async def try_without_token():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://t") as c:
            return await c.post(f"/api/remediation/{new.id}/approve",
                                json={"approver": "learning"})
    assert asyncio.run(try_without_token()).status_code == 401
    assert actions(db)[-1].status == "proposed"


def test_the_learning_code_has_no_way_to_approve_or_run():
    """The learning modules never call anything that changes an action."""
    folder = Path(__file__).resolve().parents[1] / "app" / "learning"
    source = "".join(p.read_text(encoding="utf-8") for p in folder.glob("*.py"))
    for forbidden in (".approve(", ".reject(", ".transition(", ".drive(", ".launch(",
                      ".execute(", "create_remediation_action", "playbooks.yml\", \"w",
                      "write_text(", "docker_client", "DockerClient", "socket-proxy"):
        assert forbidden not in source, forbidden


def test_a_database_error_in_learning_leaves_the_playbook_working(ranked, db, monkeypatch):
    h = History()
    h.results("restart_container", 0, 5)
    h.results("clean_temp_files", 5, 0)
    h.save(db)

    async def broken(*args, **kwargs):
        from app.db import DatabaseError
        raise DatabaseError("database is down (TEST)", "")

    monkeypatch.setattr(ranked.learning, "knowledge", broken)
    cycle(ranked)
    new = actions(db)[-1]
    assert new.action == "restart_container" and new.status == "proposed"  # playbook order
    [saved] = decisions(db)
    assert "Learning was unavailable" in saved["reason"]


def test_a_bug_in_the_advisor_leaves_the_playbook_working(ranked, db, monkeypatch):
    import app.agents.remediation_agent as agent_module

    def bug(*args, **kwargs):
        raise ZeroDivisionError("TEST bug")

    monkeypatch.setattr(agent_module, "learned_choice", bug)
    cycle(ranked)
    assert actions(db)[-1].action == "restart_container"


def test_learning_switched_off_means_the_playbook_alone(ranked, db):
    ranked.learning.settings.enabled = False
    h = History()
    h.results("restart_container", 0, 5)
    h.results("clean_temp_files", 5, 0)
    h.save(db)
    cycle(ranked)
    assert actions(db)[-1].action == "restart_container" and decisions(db) == []


def test_a_new_verified_result_is_used_by_the_next_proposal(orchestrator, db, docker,
                                                            prometheus):
    """Real playbook: after one approved, verified restart the count goes up."""
    docker.add(APP)
    prometheus.containers[APP] = 97.0
    docker.on_restart = lambda name: prometheus.containers.__setitem__(name, 4.0)
    cycle(orchestrator)
    [first] = asyncio.run(orchestrator.remediation.pending())
    before = asyncio.run(orchestrator.learning.knowledge()).action(KEY, "restart_container")

    async def approve():
        await orchestrator.remediation.approve(first["id"], "alice", None)
        await orchestrator.remediation.drive(first["id"])
    asyncio.run(approve())
    after = asyncio.run(orchestrator.learning.knowledge()).action(KEY, "restart_container")
    assert (before.successes, after.successes) == (0, 1)


def test_the_agent_message_carries_the_advice_for_information(ranked, db):
    h = History()
    h.results("restart_container", 1, 4)
    h.results("clean_temp_files", 5, 0)
    h.save(db)
    cycle(ranked)
    conversation = f"incident:{actions(db)[-1].incident_id}"
    rows = asyncio.run(db.run(lambda s: repository.conversation_messages(s, conversation, 100)))
    [decision] = [m for m in rows if m["type"] == "decision" and m["data"]["action_id"]]
    assert decision["data"]["learning"]["learned_choice"] == "test-clean"
    assert "Past results:" in decision["text"]


def test_the_learning_endpoint(ranked, db):
    h = History()
    h.results("restart_container", 5, 1)
    h.save(db)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://t") as c:
            return (await c.get("/api/learning")).json()
    body = asyncio.run(go())
    [row] = [s for s in body["situations"] if s["key"] == kn.key_text(KEY)]
    [restart] = row["actions"]
    assert (restart["successes"], restart["failures"], restart["score"]) == (5, 1, 0.75)
    assert "SIMULATED FAULT" in body["caveat"] and body["advice_only"]
    [chart] = body["charts"]
    assert [p["tries"] for p in chart["points"]] == [1, 2, 3, 4, 5, 6]
