"""Phase 4: the playbook, the allowlist and the decision rules.

SIMULATED DATA: see fakes.py. No real container is ever touched.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app import config
from app.agents.remediation_agent import decide
from app.db import Database
from app.remediation.actions import ActionBlocked, ActionExecutor
from app.remediation.playbook import PlaybookError, load_playbook

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def incident(metric="container_cpu", severity="critical", value=97.0, target="synagents-demo-app",
             source="incident", incident_id=1, risk=None):
    return {"source": source, "incident_id": incident_id, "metric": metric, "target": target,
            "severity": severity, "value": value, "risk": risk, "label": metric}


# --- playbook selection ------------------------------------------------------


@pytest.fixture(scope="module")
def playbook():
    return load_playbook(config.PLAYBOOK_PATH)  # the real file that ships


def test_critical_container_cpu_selects_restart(playbook):
    rule = playbook.match(incident())
    assert rule.id == "restart-overloaded-container"
    assert rule.action == "restart_container" and rule.risk == "medium"
    assert rule.recover_below == 70


def test_host_cpu_selects_read_only_diagnostics(playbook):
    assert playbook.match(incident(metric="cpu", target=None)).action == "collect_diagnostics"


def test_a_warning_or_an_unknown_problem_matches_nothing(playbook):
    assert playbook.match(incident(severity="warning")) is None
    # Memory has no rule on purpose: the agent cannot tell what to blame.
    assert playbook.match(incident(metric="memory", target=None)) is None


def test_predictions_match_on_risk(playbook):
    high = incident(source="predicted", metric="cpu", target=None, value=None, risk=80)
    low = {**high, "risk": 50}
    assert playbook.match(high).id == "diagnose-predicted-cpu"
    assert playbook.match(low) is None


def test_disabled_rules_are_not_loaded(playbook):
    assert "stop-runaway-container" not in {r.id for r in playbook.rules}


def _write(tmp_path, body):
    path = tmp_path / "playbooks.yml"
    path.write_text(body, encoding="utf-8")
    return path


RULE = """
rules:
  - id: r1
    when: {{source: incident, metric: cpu, min_severity: critical}}
    action: {action}
    target: {target}
    risk: {risk}
    reason: because
    expected_effect: it helps
"""


def test_playbook_with_a_non_allowlisted_action_is_refused(tmp_path):
    path = _write(tmp_path, RULE.format(action="run_shell", target="busiest_container", risk="low"))
    with pytest.raises(PlaybookError, match="not on the allowlist"):
        load_playbook(path)


def test_playbook_cannot_lower_an_actions_risk(tmp_path):
    path = _write(tmp_path, RULE.format(action="restart_container", target="busiest_container",
                                        risk="low"))
    with pytest.raises(PlaybookError, match="lower than the minimum"):
        load_playbook(path)


def test_playbook_cannot_aim_clean_temp_files_at_a_container(tmp_path):
    path = _write(tmp_path, RULE.format(action="clean_temp_files", target="busiest_container",
                                        risk="low"))
    with pytest.raises(PlaybookError, match="cannot be aimed"):
        load_playbook(path)


# --- the allowlist, enforced at execution time ---------------------------------


def run(coro):
    return asyncio.run(coro)


def test_an_action_off_the_allowlist_is_blocked(docker, tmp_path):
    executor = ActionExecutor(docker.client(), tmp_path)
    with pytest.raises(ActionBlocked, match="not on the allowlist"):
        run(executor.run("rm -rf /", "synagents-demo-app"))
    assert docker.calls == []  # Docker was never even asked


def test_a_container_without_the_label_is_blocked(docker, tmp_path):
    docker.add("some-app", remediable=False)
    with pytest.raises(ActionBlocked, match="synagents.remediable=true"):
        run(ActionExecutor(docker.client(), tmp_path).run("restart_container", "some-app"))
    assert docker.mutations() == []


@pytest.mark.parametrize("name,service,image", [
    ("synagents-postgres-1", "postgres", "postgres:17-alpine"),
    ("synagents-prometheus-1", "prometheus", "prom/prometheus"),
    ("synagents-socket-proxy", "socket-proxy", "lscr.io/linuxserver/socket-proxy"),
    ("my-backend", "api", "python:3.13"),
])
def test_protected_containers_are_blocked_even_when_labelled(docker, tmp_path, name, service, image):
    docker.add(name, remediable=True, service=service, image=image)
    with pytest.raises(ActionBlocked, match="protected"):
        run(ActionExecutor(docker.client(), tmp_path).run("restart_container", name))
    assert docker.mutations() == []


def test_a_name_that_is_really_an_api_path_is_refused(docker, tmp_path):
    with pytest.raises(Exception, match="not a valid container name"):
        run(ActionExecutor(docker.client(), tmp_path).run("restart_container", "../images/create"))
    assert docker.calls == []


def test_clean_temp_files_only_works_on_the_fixed_folder(docker, tmp_path):
    with pytest.raises(ActionBlocked, match="only works on"):
        run(ActionExecutor(docker.client(), tmp_path).run("clean_temp_files", "C:/Windows"))


def test_clean_temp_files_deletes_files_but_not_sub_folders(docker, tmp_path):
    tmp_path = tmp_path / "demo-temp"
    tmp_path.mkdir()
    (tmp_path / "junk1.tmp").write_bytes(b"x" * 100)
    (tmp_path / "junk2.tmp").write_bytes(b"y" * 50)
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "inner.txt").write_text("not touched")
    result = run(ActionExecutor(docker.client(), tmp_path).run("clean_temp_files", "demo-temp-folder"))
    assert result["deleted_files"] == 2 and result["freed_bytes"] == 150
    assert result["skipped_entries"] == 1 and (tmp_path / "keep" / "inner.txt").exists()


def test_dry_run_checks_everything_but_changes_nothing(docker, tmp_path):
    docker.add("synagents-demo-app")
    result = run(ActionExecutor(docker.client(), tmp_path).run(
        "restart_container", "synagents-demo-app", dry_run=True))
    assert result["dry_run"] is True and result["message"].startswith("DRY RUN")
    assert docker.mutations() == []
    assert ("GET", "/containers/synagents-demo-app/json") in docker.calls  # the check did run


# --- decide(): the order of the rules ----------------------------------------------


def _decide(history=(), last_end=None, active_by_target=None, rule="playbook", **overrides):
    playbook = load_playbook(config.PLAYBOOK_PATH)
    candidate = {**incident(), **overrides}
    return decide(
        candidate, playbook.match(candidate) if rule == "playbook" else rule, list(history),
        [{"name": "synagents-demo-app", "cpu_percent": 97.0}], last_end or {},
        active_by_target or {}, NOW, read_only=False, cooldown_seconds=120, max_attempts=2,
        approval_minutes=15, verify_wait_seconds=30, dry_run=False,
    )


def _past(status, action="restart_container", **extra):
    return {"id": 9, "source": "incident", "incident_id": 1, "action": action, "status": status,
            "read_only": False, "approver": "alice", **extra}


def test_a_matching_rule_gives_a_complete_proposal():
    d = _decide()
    assert d.kind == "propose"
    p = d.proposal
    assert (p["action"], p["target"], p["risk"], p["attempt"]) == (
        "restart_container", "synagents-demo-app", "medium", 1)
    assert "97.0%" in p["reason"] and "70%" in p["expected_effect"]
    assert p["expires_at"] - p["proposed_at"] == timedelta(minutes=15)


def test_no_rule_leaves_it_for_a_human():
    d = _decide(rule=None)
    assert d.kind == "human" and "No playbook rule matches" in d.message


def _decide_predicted(metric, risk):
    playbook = load_playbook(config.PLAYBOOK_PATH)
    candidate = {**incident(source="predicted", metric=metric, target=None, value=None,
                            severity="warning", risk=risk), "label": f"predicted {metric}"}
    rule = playbook.match(candidate)
    return decide(
        candidate, rule, [], [], {}, {}, NOW, read_only=False, cooldown_seconds=120,
        max_attempts=2, approval_minutes=15, verify_wait_seconds=30, dry_run=False,
        below_min_risk=None if rule else playbook.below_min_risk(candidate),
    )


@pytest.mark.parametrize("risk, shown", [(62.0, "62"), (50.0, "50"), (69.6, "69.6")])
def test_a_prediction_below_its_rules_risk_is_watched_not_left_for_a_human(risk, shown):
    """Open from 50, acted on from 70: in between there IS a rule, just not yet."""
    d = _decide_predicted("cpu", risk)
    assert d.kind == "wait" and d.proposal is None
    assert d.message == (f"predicted cpu: risk is {shown}, below the 70 needed to act. "
                         "Watching it.")


def test_a_prediction_with_no_rule_for_its_metric_is_still_left_for_a_human():
    d = _decide_predicted("memory", 62.0)  # memory has no rule on purpose
    assert d.kind == "human"
    assert d.message == "No playbook rule matches predicted memory. Left for a human."


def test_below_min_risk_ignores_rules_for_other_sources_or_metrics(playbook):
    assert playbook.below_min_risk(incident(severity="warning")) is None  # an incident
    assert playbook.below_min_risk(
        incident(source="predicted", metric="disk", target=None, risk=60)) is None
    rule = playbook.below_min_risk(incident(source="predicted", metric="container_cpu", risk=60))
    assert rule.id == "restart-container-before-overload" and rule.min_risk == 70


def test_no_duplicate_proposal_while_one_is_active():
    assert _decide(history=[_past("proposed")]).kind == "wait"
    assert _decide(history=[_past("running")]).kind == "wait"


def test_a_rejected_fix_is_not_proposed_again():
    d = _decide(history=[_past("rejected")])
    assert d.kind == "human" and "alice rejected" in d.message


def test_two_failed_attempts_escalate_to_a_human():
    one = _decide(history=[_past("failed")])
    assert one.kind == "propose" and one.proposal["attempt"] == 2
    two = _decide(history=[_past("failed"), _past("failed")])
    assert two.kind == "human" and "Escalated" in two.message


def test_cooldown_after_an_action_on_the_same_target():
    just_now = {"synagents-demo-app": (NOW - timedelta(seconds=30)).isoformat()}
    long_ago = {"synagents-demo-app": (NOW - timedelta(seconds=300)).isoformat()}
    assert "cooling down" in _decide(last_end=just_now).message
    assert _decide(last_end=long_ago).kind == "propose"


def test_one_disruptive_action_per_target_at_a_time():
    d = _decide(active_by_target={"synagents-demo-app": 4})
    assert d.kind == "wait" and "#4" in d.message


# --- database: a Phase 3 database is upgraded -------------------------------------


def test_a_phase_3_database_gets_the_new_target_column(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    url = f"sqlite:///{tmp_path / 'phase3.db'}"
    old = create_engine(url)
    with old.begin() as conn:  # the incidents table exactly as Phase 3 made it
        conn.execute(text(
            "CREATE TABLE incidents (id INTEGER PRIMARY KEY, severity VARCHAR(16), "
            "metric VARCHAR(32), value FLOAT, threshold FLOAT, status VARCHAR(16), "
            "opened_at DATETIME, resolved_at DATETIME)"))
    old.dispose()
    db = Database(url)
    db.ensure_schema()
    assert "target" in {c["name"] for c in inspect(db.engine).get_columns("incidents")}
    assert "remediation_actions" in inspect(db.engine).get_table_names()
    db.close()


# --- the PostgreSQL checkpointer wrapper ---------------------------------------------


def test_make_checkpointer_picks_postgres_without_connecting():
    from app.remediation.checkpointer import ThreadedPostgresSaver, make_checkpointer

    saver = make_checkpointer("postgresql+psycopg://u:p@127.0.0.1:1/none")  # nothing listens
    assert isinstance(saver, ThreadedPostgresSaver)  # created lazily: no error yet
    saver.close()


def test_the_threaded_saver_carries_a_real_interrupt_and_resume():
    """Every async call LangGraph makes must go through the wrapper's threads.

    PostgreSQL is not available in the tests, so the SYNC storage methods are
    pointed at an in-memory saver. Everything else - the async methods the
    graph calls, the worker threads, the first-use setup - is the real code.
    """
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command, interrupt
    from psycopg_pool import ConnectionPool
    from typing_extensions import TypedDict

    from app.remediation.checkpointer import ThreadedPostgresSaver

    memory = InMemorySaver()

    class Backed(ThreadedPostgresSaver):
        setups = 0

        def setup(self):
            Backed.setups += 1

        def get_tuple(self, config):
            return memory.get_tuple(config)

        def list(self, config, **kw):
            return memory.list(config, **kw)

        def put(self, *args):
            return memory.put(*args)

        def put_writes(self, *args):
            return memory.put_writes(*args)

    class S(TypedDict, total=False):
        answer: str

    def ask(state):
        return {"answer": interrupt("approve?")}

    graph = StateGraph(S)
    graph.add_node("ask", ask)
    graph.add_edge(START, "ask")
    graph.add_edge("ask", END)
    saver = Backed(ConnectionPool("host=127.0.0.1 port=1", open=False))
    saver._pool.open = lambda wait=False: None  # no real PostgreSQL here
    compiled = graph.compile(checkpointer=saver)
    config = {"configurable": {"thread_id": "t"}}

    async def scenario():
        await compiled.ainvoke({}, config)
        paused = await compiled.aget_state(config)
        done = await compiled.ainvoke(Command(resume="yes"), config)
        return paused, done

    paused, done = asyncio.run(scenario())
    assert paused.interrupts and done["answer"] == "yes"
    assert Backed.setups == 1  # tables created once, on first use
