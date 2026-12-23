r"""End-to-end checks against the RUNNING stack (Phase 7).

Run it INSIDE the backend container, so nothing has to be installed on Windows:

    Get-Content scripts\e2e_check.py | docker compose exec -T backend python - all
    Get-Content scripts\e2e_check.py | docker compose exec -T backend python - incident

Steps (run in this order by "all"): health incident reject deploy predict report

*** The faults are SIMULATED. ***  "incident" and "reject" press the demo app's
SIMULATED FAULT button (real CPU load, fenced into one container with half a CPU
core). "deploy" uses the image v3-broken, which is built broken ON PURPOSE.
Everything else is real: the metrics come from Prometheus, the restart and the
start/stop of versions really happen in Docker, and the report is compared with
the database using SQL written here, independently of the backend's own queries.

What it changes: it restarts the demo app, deploys v2, v3-broken and then v1
again (so the demo starts from v1 afterwards), and writes rows (incidents,
actions, deployments, reports) like any demo would. It never touches
PostgreSQL, Prometheus or any other container.

Each check prints PASS or FAIL with the real values; the exit code is the number
of failed checks.
"""

import os
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx
import psycopg

API = "http://127.0.0.1:8000"
PREFIX = os.environ.get("COMPOSE_PROJECT_NAME", "synagents")
V1 = f"{PREFIX}-demo-v1"
DOCKER = os.environ.get("DOCKER_PROXY_URL", "http://socket-proxy:2375")
TOKEN = os.environ.get("APPROVER_TOKEN", "")
WHO = "e2e-check"

api = httpx.Client(base_url=API, timeout=60, trust_env=False)
docker = httpx.Client(base_url=DOCKER, timeout=10, trust_env=False)
results: list[dict] = []


def log(text: str) -> None:
    print(f"  {datetime.now().strftime('%H:%M:%S')}  {text}", flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append({"check": name, "passed": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  --  {detail}" if detail else ""),
          flush=True)
    return bool(ok)


def wait_for(what: str, probe, timeout: float, every: float = 3):
    """Call probe() until it returns something truthy, or give up (None)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = probe()
        if value:
            return value
        time.sleep(every)
    log(f"gave up waiting for: {what} ({timeout:.0f} s)")
    return None


def headers() -> dict:
    return {"X-Approver-Token": TOKEN}


def db():
    return psycopg.connect(host=os.environ.get("POSTGRES_HOST", "postgres"),
                           port=int(os.environ.get("POSTGRES_PORT", "5432")),
                           user=os.environ.get("POSTGRES_USER", "synagents"),
                           password=os.environ.get("POSTGRES_PASSWORD", "synagents_dev_password"),
                           dbname=os.environ.get("POSTGRES_DB", "synagents"))


def sql(query: str, *args):
    with db() as conn:
        return conn.execute(query, args).fetchall()


def container(name: str) -> dict:
    info = docker.get(f"/containers/{name}/json").json()
    state = info.get("State") or {}
    return {"running": state.get("Running"), "started_at": state.get("StartedAt"),
            "restarts": info.get("RestartCount")}


def demo(path: str, method: str = "GET", name: str = V1):
    return httpx.request(method, f"http://{name}:8080{path}", timeout=5, trust_env=False)


def open_incident_on(target: str):
    rows = api.get("/api/incidents", params={"status": "open"}).json()["incidents"]
    return next((i for i in rows if i["metric"] == "container_cpu" and i["target"] == target),
                None)


def pending_for(incident_id: int):
    rows = api.get("/api/remediation/pending").json()["pending"]
    return next((r for r in rows if r["incident_id"] == incident_id), None)


def action(action_id: int) -> dict:
    rows = api.get("/api/remediation/actions", params={"limit": 50}).json()["actions"]
    return next(r for r in rows if r["id"] == action_id)


def incident(incident_id: int) -> dict:
    rows = api.get("/api/incidents", params={"limit": 200}).json()["incidents"]
    return next(i for i in rows if i["id"] == incident_id)


def wait_cooldown() -> None:
    """The agent waits REMEDIATION_COOLDOWN_SECONDS after an action on the same container."""
    cooldown = int(os.environ.get("REMEDIATION_COOLDOWN_SECONDS", "120"))
    last = sql("SELECT max(finished_at) FROM remediation_actions WHERE target = %s", V1)[0][0]
    if last is None:
        return
    left = cooldown - (datetime.now(timezone.utc) - last).total_seconds() + 5
    if left > 0:
        log(f"waiting {left:.0f} s for the remediation cooldown on {V1}")
        time.sleep(left)


# --- steps ----------------------------------------------------------------------


def step_health() -> None:
    h = api.get("/api/health").json()
    for part in ("backend", "prometheus", "node_exporter", "database"):
        check(f"health: {part} up", h[part]["status"] == "up", h[part]["message"])
    graph = api.get("/api/orchestrator/graph").json()
    nodes = {n["id"]: n for n in graph["nodes"]}
    for agent in ("monitor", "predict", "remediate", "deploy", "report"):
        check(f"graph: {agent} is a real agent", nodes.get(agent, {}).get("implemented") is True)
    status = api.get("/api/orchestrator/status").json()
    last = status["last_run"] or {}
    check("orchestrator: last run completed", last.get("status") == "completed",
          f"path {' > '.join(last.get('path') or [])}, route {last.get('route')}")
    check("approvals are switched on (APPROVER_TOKEN set)", bool(TOKEN),
          "" if TOKEN else "set APPROVER_TOKEN in .env, then: docker compose up -d backend")
    v = api.get("/api/deployments/versions").json()
    check("exactly one demo version running", len(v["running_versions"]) == 1,
          f"running: {v['running_versions']}, live: {v['live_version']}")


def step_incident() -> None:
    """SIMULATED fault -> incident -> proposal -> approval -> real restart -> verified -> report."""
    wait_cooldown()
    before = container(V1)
    started = datetime.now(timezone.utc)
    r = demo("/fault/start", "POST")
    check("SIMULATED FAULT started on the demo app", r.status_code == 200, r.text[:80])

    inc = wait_for("a container_cpu incident", lambda: open_incident_on(V1), 120)
    if not check("incident opened from real Prometheus readings", inc is not None,
                 inc and f"#{inc['id']} {inc['severity']} at {inc['value']:.1f}%"):
        demo("/fault/stop", "POST")
        return
    proposal = wait_for("a restart proposal", lambda: pending_for(inc["id"]), 90)
    if not check("Remediation Agent proposed a fix and waits for a human", proposal is not None,
                 proposal and f"#{proposal['id']} {proposal['action']} on {proposal['target']}, "
                              f"risk {proposal['risk']}"):
        demo("/fault/stop", "POST")
        return
    check("nothing restarted before approval", container(V1)["started_at"] == before["started_at"])

    r = api.post(f"/api/remediation/{proposal['id']}/approve", headers=headers(),
                 json={"approver": WHO, "note": "Phase 7 end-to-end check"})
    check("approve answered 200", r.status_code == 200, r.json().get("message", r.text[:120]))
    r2 = api.post(f"/api/remediation/{proposal['id']}/approve", headers=headers(),
                  json={"approver": WHO})
    check("a second approval is refused (runs once)", r2.status_code == 409,
          r2.json()["error"]["code"])

    done = wait_for("the action to finish",
                    lambda: (a := action(proposal["id"]))["status"] not in
                    ("approved", "running") and a, 150)
    after = container(V1)
    check("the container was REALLY restarted", after["started_at"] != before["started_at"],
          f"StartedAt {before['started_at']} -> {after['started_at']}")
    if not done:
        check("action finished", False)
        return
    before_v = (done.get("metrics_before") or {}).get("value")
    after_v = (done.get("metrics_after") or {}).get("value")
    check("recovery verified from Prometheus metrics", done["status"] == "succeeded",
          f"status {done['status']}, CPU before {before_v}, after {after_v}, "
          f"must be below {done['recover_below']}")
    resolved = wait_for("the incident to resolve",
                        lambda: incident(inc["id"])["status"] == "resolved", 90)
    check("incident resolved", bool(resolved))
    report = wait_for("the automatic incident report", lambda: next(
        (r for r in api.get("/api/reports", params={"type": "incident"}).json()["reports"]
         if r.get("incident_id") == inc["id"] and r["status"] == "ready"), None), 120, 5)
    if check("incident report made automatically", report is not None,
             report and f"report #{report['id']}, trigger {report['trigger']}"):
        data = api.get(f"/api/reports/{report['id']}").json()["report"]["data"]
        row = sql("SELECT opened_at, resolved_at, severity, threshold FROM incidents "
                  "WHERE id = %s", inc["id"])[0]
        check("report: incident times and limit match the database",
              data["incident"]["opened_at"] == row[0].isoformat()
              and data["incident"]["resolved_at"] == row[1].isoformat()
              and data["incident"]["threshold"] == row[3],
              f"opened {row[0].isoformat()}, resolved {row[1].isoformat()}")
        rem = sql("SELECT id, status, metrics_before->>'value', metrics_after->>'value' "
                  "FROM remediation_actions WHERE incident_id = %s AND source = 'incident' "
                  "ORDER BY id", inc["id"])
        in_report = [(a["id"], a["status"], a["before"], a["after"]) for a in data["remediation"]]
        # Reports store numbers rounded to 3 decimals (builder.round_floats).
        in_db = [(i, s, round(float(b), 3) if b else None, round(float(a), 3) if a else None)
                 for i, s, b, a in rem]
        check("report: remediation rows and before/after values match the database",
              in_report == in_db, f"{in_db}")
    log(f"incident flow took {(datetime.now(timezone.utc) - started).total_seconds():.0f} s")


def step_reject() -> None:
    """A rejected fix runs nothing."""
    wait_cooldown()
    before = container(V1)
    demo("/fault/start", "POST")
    inc = wait_for("a container_cpu incident", lambda: open_incident_on(V1), 120)
    proposal = inc and wait_for("a proposal", lambda: pending_for(inc["id"]), 90)
    if not check("proposal made for the rejection test", bool(proposal)):
        demo("/fault/stop", "POST")
        return
    r = api.post(f"/api/remediation/{proposal['id']}/reject", headers=headers(),
                 json={"approver": WHO, "note": "Phase 7: reject must run nothing"})
    check("reject answered 200", r.status_code == 200, r.json().get("message", ""))
    time.sleep(40)  # longer than VERIFY_WAIT_SECONDS: anything that would run, has
    a = action(proposal["id"])
    after = container(V1)
    check("rejected action never ran", a["status"] == "rejected" and a["started_at"] is None
          and a["executed_at"] is None, f"status {a['status']}, started_at {a['started_at']}")
    check("the container was NOT restarted", after["started_at"] == before["started_at"]
          and after["restarts"] == before["restarts"], f"StartedAt {after['started_at']}")
    left = api.get("/api/remediation/pending").json()["left_for_human"]
    check("the incident is left for a human",
          any(x["source"] == "incident" and x["incident_id"] == inc["id"] for x in left),
          "; ".join(x["message"] for x in left))
    r = demo("/fault/stop", "POST")
    log(f"stopped the SIMULATED FAULT by hand: {r.status_code}")
    check("incident resolves once the fault is stopped by hand",
          bool(wait_for("resolution", lambda: incident(inc["id"])["status"] == "resolved", 120)))


def deploy(version: str, expect: str) -> dict | None:
    r = api.post("/api/deployments", headers=headers(),
                 json={"version": version, "requested_by": WHO, "reason": "Phase 7 check"})
    body = r.json()
    if not check(f"deploy {version}: pre-checks passed", r.status_code == 200,
                 body.get("message") or "; ".join(body.get("error", {}).get("reasons", []))):
        return None
    dep = body["deployment"]
    r = api.post(f"/api/deployments/{dep['id']}/approve", headers=headers(),
                 json={"approver": WHO})
    check(f"deploy {version}: approved", r.status_code == 200)

    def finished():
        row = api.get(f"/api/deployments/{dep['id']}").json()["deployment"]
        return row if row["status"] in ("succeeded", "rolled_back", "failed") else None
    row = wait_for(f"deployment #{dep['id']}", finished, 240, 3)
    if row is None:
        return check(f"deploy {version}: finished", False) and None
    checks = [h for h in row["health_results"] if str(h.get("step", "")).startswith("health")]
    summary = ", ".join(f"{h['phase']}:{h['step']}={'PASS' if h['passed'] else 'FAIL'}"
                        for h in checks)
    check(f"deploy {version}: ended {expect}", row["status"] == expect,
          f"status {row['status']}; {summary}; {row.get('rollback_reason') or ''}")
    return row


def step_deploy() -> None:
    """v2 succeeds; v3-broken (SIMULATED FAULT image) is rolled back by itself; back to v1."""
    live = api.get("/api/deployments/versions").json()["live_version"]
    log(f"live before: {live}")
    if live == "v2":
        deploy("v1", "succeeded")
    row = deploy("v2", "succeeded")
    if row:
        v = api.get("/api/deployments/versions").json()
        check("v2 is live, v1 stopped (kept for rollback)",
              v["live_version"] == "v2" and v["running_versions"] == ["v2"],
              f"running {v['running_versions']}")
    row = deploy("v3-broken", "rolled_back")
    if row:
        v = api.get("/api/deployments/versions").json()
        check("after the automatic rollback v2 serves again, v3-broken is stopped",
              v["live_version"] == "v2" and v["running_versions"] == ["v2"],
              f"running {v['running_versions']}")
        r = demo("/health", name=f"{PREFIX}-demo-v2")
        check("v2 /health answers 200", r.status_code == 200, r.text[:80])
    deploy("v1", "succeeded")  # leave the demo where it starts: v1 live


def step_predict() -> None:
    p = api.get("/api/predictions/current").json()
    model = api.get("/api/model/info").json()
    if model.get("trained"):
        log(f"model {model.get('version')} trained on {model.get('training', {}).get('samples_total')} samples")
    else:
        log(f"model not trained: {model.get('message')} {model.get('hint')}")
    if p.get("prediction") is None:
        check("prediction: honest 'not yet' message instead of a number",
              bool(p.get("message")), p.get("message", ""))
        return
    metrics = p["prediction"]["metrics"]
    for m in metrics:
        log(f"risk {m['metric']:<8} {m['risk']:5.1f}/100  {m['reason']}")
    check("every risk score has a reason", all(m.get("reason") for m in metrics),
          f"{len(metrics)} metrics, overall {p['prediction']['overall']['risk']:.1f}")
    check("risk scores are within 0-100", all(0 <= m["risk"] <= 100 for m in metrics))


def step_report() -> None:
    """Every number in a custom report equals an independent SQL query."""
    end = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=30)
    start = end - timedelta(hours=6)
    r = api.post("/api/reports", json={"type": "custom", "start": start.isoformat(),
                                       "end": end.isoformat(), "requested_by": WHO})
    body = r.json()
    if not check("custom report generated", r.status_code in (200, 201)
                 and body["report"]["status"] == "ready", body.get("message", "")):
        return
    rep = api.get(f"/api/reports/{body['report']['id']}").json()["report"]
    d = rep["data"]
    s, e = rep["period_start"], rep["period_end"]
    log(f"report #{rep['id']}: {s} -> {e}")

    n, *stats = sql("SELECT count(*), avg(cpu), max(cpu), avg(memory), max(memory), "
                    "avg(disk), max(disk) FROM metrics_snapshots "
                    "WHERE timestamp >= %s AND timestamp < %s", s, e)[0]
    m = d["metrics"]
    check("report: number of readings", m["snapshots"] == n, f"report {m['snapshots']}, SQL {n}")
    for i, name in enumerate(("cpu", "memory", "disk")):
        avg, peak = stats[2 * i], stats[2 * i + 1]
        mine = m["metrics"][name]
        same = (avg is None and mine["average"] is None) or (
            abs(mine["average"] - float(avg)) < 0.01 and abs(mine["peak"] - float(peak)) < 0.01)
        check(f"report: {name} average and peak", same,
              f"report {mine['average']}/{mine['peak']}, SQL {avg and round(float(avg), 3)}"
              f"/{peak and round(float(peak), 3)}")

    rows = dict(sql("SELECT severity, count(*) FROM incidents WHERE opened_at >= %s "
                    "AND opened_at < %s GROUP BY severity", s, e))
    inc = d["incidents"]
    check("report: incidents by severity",
          inc["total"] == sum(rows.values()) and inc["by_severity"]["critical"] ==
          rows.get("critical", 0) and inc["by_severity"]["warning"] == rows.get("warning", 0),
          f"report {inc['total']} {inc['by_severity']}, SQL {rows}")
    rows = dict(sql("SELECT status, count(*) FROM remediation_actions WHERE proposed_at >= %s "
                    "AND proposed_at < %s GROUP BY status", s, e))
    rem = d["remediation"]
    check("report: remediation actions by status",
          rem["total"] == sum(rows.values())
          and all(rem["by_status"].get(k, 0) == v for k, v in rows.items()),
          f"report total {rem['total']}, SQL {rows}")
    rows = dict(sql("SELECT status, count(*) FROM deployments WHERE requested_at >= %s "
                    "AND requested_at < %s GROUP BY status", s, e))
    dep = d["deployments"]
    check("report: deployments by status",
          dep["total"] == sum(rows.values())
          and all(dep["by_status"].get(k, 0) == v for k, v in rows.items()),
          f"report total {dep['total']}, SQL {rows}")
    blocked = sql("SELECT count(*) FROM events WHERE created_at >= %s AND created_at < %s "
                  "AND source = 'deploy' AND message LIKE '%%BLOCKED%%'", s, e)[0][0]
    check("report: blocked deployment requests", dep["blocked_requests"] == blocked,
          f"report {dep['blocked_requests']}, SQL {blocked}")
    n, avg, peak = sql("SELECT count(*), avg(risk), max(risk) FROM predictions "
                       "WHERE created_at >= %s AND created_at < %s", s, e)[0]
    rs = d["predictions"]["risk_scores"]
    check("report: risk scores count, average and peak",
          rs["scores"] == n and (avg is None or abs(rs["average_risk"] - float(avg)) < 0.01)
          and (peak is None or abs(rs["peak_risk"] - float(peak)) < 0.01),
          f"report {rs['scores']}/{rs['average_risk']}/{rs['peak_risk']}, SQL {n}/{avg}/{peak}")
    for fmt in ("pdf", "csv"):
        r = api.get(f"/api/reports/{rep['id']}/download", params={"format": fmt})
        check(f"report downloads as {fmt.upper()}", r.status_code == 200 and len(r.content) > 200,
              f"{len(r.content)} bytes, {r.headers.get('content-type')}")


STEPS = {"health": step_health, "incident": step_incident, "reject": step_reject,
         "deploy": step_deploy, "predict": step_predict, "report": step_report}

if __name__ == "__main__":
    chosen = sys.argv[1:] or ["all"]
    names = list(STEPS) if chosen == ["all"] else chosen
    for name in names:
        print(f"\n=== {name} ===", flush=True)
        try:
            STEPS[name]()
        except Exception as exc:  # report it as a failed check, keep the others going
            check(f"{name}: ran without an error", False, f"{type(exc).__name__}: {exc}")
    failed = [r for r in results if not r["passed"]]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed", flush=True)
    sys.exit(len(failed))
