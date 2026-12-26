# SynAgents Orchestrator

A multi-agent system for IT operations, built as a college mini project.
Five agents, joined by a LangGraph orchestrator, watch a machine, predict
trouble, propose fixes, deploy new versions and write reports. **A human
approves every action that changes something.**

| Agent | What it does |
|---|---|
| Monitoring | Reads real CPU, memory, disk and network from Prometheus every 15 s |
| Predictive Failure | Scores the risk (0-100) of a failure that has *not happened yet*, with the reasons |
| Remediation | Proposes a fix from a playbook, waits for approval, runs it, checks the metric recovered |
| Deployment | Deploys a new version of a demo app after approval, health-checks it, rolls back by itself if it fails |
| Reporting | Writes incident, daily and custom reports from the database, as PDF and CSV |

Phase 9 adds a small **CMDB** (the list of services, who owns them and what
they depend on) and **SLA tracking**: uptime measured from Prometheus, and the
time each incident took to fix, against each service's targets. See
[Services and SLA](#services-and-sla-phase-9).

Phase 10 adds **resource advice**: the real CPU and memory each service's
containers use, and a suggested limit for each. It is **advice only**: nothing
is ever changed automatically. See [Resource advice](#resource-advice-phase-10).

Phase 11 adds **event-driven runs** (an alert from Prometheus, through
Alertmanager, starts a run at once; the 15-second schedule stays as the
backup), **agent messages** (the agents hand their work over as stored
messages you can read per incident), and a small, **read-only A2A** server for
the Monitoring and Reporting agents. See
[Events, agent messages and A2A](#events-agent-messages-and-a2a-phase-11).

Phase 12 adds **adaptive learning**: the system counts what past fixes really
did and shows it to the approver ("restart_container worked 9 of 9 times in
this situation"). It can only **advise and rank**; it never approves, runs,
skips or hides anything. See [Adaptive learning](#adaptive-learning-phase-12).

After Phase 14, the Predictions page also shows an honest **early-warning
track record**: did the stored warnings come true? See
[Early-warning track record](#early-warning-track-record).

Phase 14 adds no feature: the incident report now waits for the fix's final
result, and everything was tested again; see [TEST_REPORT.md](TEST_REPORT.md)
and [docs/FINAL_SUMMARY.md](docs/FINAL_SUMMARY.md). Which point of the use case
is done where: [Use case](#use-case-where-each-point-is-done).

Phase 13 adds **three environments** (`local`, which is REAL, and two
**SIMULATED** clouds, `aws-sim` and `azure-sim`, which are small containers on
this computer: no cloud account is used) and **central logs** with Grafana
Loki: each incident keeps the log lines from the 5 minutes before it opened.
See [Environments and central logs](#environments-and-central-logs-phase-13).

![The dashboard](docs/screenshots/01-monitor.png)

## Quick start (Windows, Docker Desktop)

Start Docker Desktop, then in PowerShell, in the project folder:

```powershell
copy .env.example .env
docker compose up -d --build
```

The first build takes a few minutes. Open the dashboard at
<http://localhost:5173>.

To **approve** fixes and deployments, put a token in `.env` once:

```powershell
$b = New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b)
# paste the output after APPROVER_TOKEN= in .env, then:
docker compose up -d backend
```

Before a demo, check every service:
`powershell -ExecutionPolicy Bypass -File scripts\demo-check.ps1`.
See [Setup](#setup) for the ports,
[Troubleshooting](#troubleshooting-windows--docker-desktop) when something
fails, [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) for a 10-minute
demonstration, and [TEST_REPORT.md](TEST_REPORT.md) for what was tested and
the results.

## How it was built

- **Phase 1** collects real system metrics.
- **Phase 2** adds the **orchestrator**: a LangGraph program that reads those
  metrics every 15 seconds, opens and closes incidents, decides which agent
  should handle the situation, and stores everything in PostgreSQL.
- **Phase 3** adds the **Predictive Failure Agent**: a real
  machine-learning agent that scores the risk of a failure *before* it happens,
  trained with scikit-learn on the history stored in PostgreSQL.
- **Phase 4** adds the **Remediation Agent with human approval**:
  it proposes a fix from a rule-based playbook, waits for a person to approve
  it, runs it through a locked-down Docker proxy, then re-reads the real metric
  in Prometheus to check that the fix worked. Jump to
  [Remediation](#remediation-agent-phase-4) or the
  [Phase 4 demo](#phase-4-demo-incident---approval---restart---recovery).
- **Phase 5** adds the **Deployment Agent**: it deploys a new
  version of the demo app after a human approves it, starts it *next to* the
  old one, checks its `/health` five times in a row and its real metrics in
  Prometheus, and **rolls back by itself** if anything fails. Jump to
  [Deployment](#deployment-agent-phase-5), the
  [Phase 5 demo](#phase-5-demo-deploy---verify---automatic-rollback) or the
  [review questions](#phase-5-review-questions).
- **Phase 6** adds the **Reporting Agent**: it turns the data
  in PostgreSQL into incident reports, daily summaries and custom-range
  reports, with plain-English recommendations, downloadable as **PDF (with
  charts) and CSV**. Every number comes from a database query. With it, **no
  agent stubs are left**. Jump to [Reporting](#reporting-agent-phase-6), the
  [Phase 6 demo](#phase-6-demo-incident---report---pdf) or the
  [review questions](#phase-6-review-questions).
- **Phase 7** adds no new agent. It packages the backend and
  dashboard as containers so **the whole stack starts with one command**,
  fixes the bugs found by end-to-end and failure tests on the running stack,
  and adds the demo scripts and the documentation. See
  [What changed in Phase 7](#what-changed-in-phase-7).
- **Phase 8** adds the early warning for containers (a trend line) and the
  SIMULATED SLOW FAULT.
- **Phase 9** adds the CMDB and SLA tracking; **Phase 10** resource advice;
  **Phase 11** event-driven runs, agent messages and read-only A2A;
  **Phase 12** adaptive learning (advice only); **Phase 13** the SIMULATED
  clouds and central logs with Loki.
- **Phase 14** (this version) adds no feature. The incident report now waits
  for the fix's final result, and the whole system was tested again (clean
  install, live tests, outages, safety checks). See
  [TEST_REPORT.md](TEST_REPORT.md) and [docs/FINAL_SUMMARY.md](docs/FINAL_SUMMARY.md).

Phase 3 reports its own accuracy honestly, including when that accuracy is
poor, and refuses to train at all when there is too little data. See
[Limitations](#limitations-read-this-before-quoting-the-accuracy) for what the
model measured on a real machine, and why.

## What is real and what is not

| Part | Status |
|---|---|
| Metrics (CPU, memory, disk, network, load, uptime) | **Real**, read from the Linux kernel through Node Exporter and Prometheus |
| Monitoring Agent | **Real** (Phase 1). It is the `monitor` node of the graph |
| Orchestrator graph, incident rules, routing | **Real** (Phase 2) |
| PostgreSQL storage | **Real**. Every row on the dashboard comes from the database |
| Predictive agent: anomaly detection, trend forecasting, risk scores | **Real** (Phase 3). Trained on this machine's own stored history |
| Model accuracy figures | **Real and measured**, on readings the model never saw. Shown as "not measured" when they cannot be worked out |
| Remediation agent: playbook, approval, execution, verification | **Real** (Phase 4). Acts only on containers labelled `synagents.remediable=true` |
| Before/after metrics of an action | **Real**, re-read from Prometheus. "Succeeded" is only ever shown after that check |
| Dry-run mode (`REMEDIATION_DRY_RUN=true`) | Every check is real, nothing is changed. Rows are labelled **DRY RUN** and end as `dry_run`, never `succeeded` |
| Deployment agent: pre-checks, approval, deploy, verification, rollback | **Real** (Phase 5). Deploys only the allowlisted demo-app versions |
| Health checks and metrics of a deployment | **Real**: HTTP calls to the new version's `/health`, and Prometheus. "Succeeded" is only ever shown after them |
| `v3-broken` demo version | **SIMULATED FAULT**: built broken on purpose. Its `/health` really answers 503, so the failure and the rollback are real |
| Reporting agent: incident, daily and custom reports, PDF and CSV | **Real** (Phase 6). Every number is a database query; an empty period says "No data for this period" |
| Recommendations in reports | **Real but rule-based**: fixed rules in plain English, each showing the data it looked at. Not machine learning |
| CMDB, SLA, resource advice (Phases 9-10) | **Real** data from Prometheus, Docker and PostgreSQL. Resource advice is advice only |
| Event-driven runs, agent messages, A2A (Phase 11) | **Real**. A2A covers only the Monitoring and Reporting agents, read-only |
| Adaptive learning (Phase 12) | **Real counts** of verified results; mostly from SIMULATED FAULT tests |
| aws-sim and azure-sim (Phase 13) | **SIMULATED clouds**: containers on this computer. Their CPU readings are real |
| Central logs (Phase 13) | **Real** log lines of the demo app and the SIMULATED clouds, kept by a local Loki |

Since Phase 6 **every node of the graph is real**: there are no stubs left.
(Until then a stub only recorded "I was called", with the status
`not_implemented`.)

Reports **label simulated data** wherever it appears: incidents on the demo
app (its SIMULATED FAULT button), deployments of `v3-broken` (SIMULATED
FAULT), and dry-run remediation actions (DRY RUN).

The application contains no simulated data. Simulated things exist in exactly
three places, all labelled:

- [backend/tests/fakes.py](backend/tests/fakes.py) - stand-ins (Prometheus,
  Docker, the database) so the tests run without Docker.
- [demo/app/](demo/app/app.py) - the demo-app's **SIMULATED FAULT** button. The
  fault is artificial; the CPU load it causes, the metrics, the restart and the
  recovery are all real. Also the **`v3-broken`** version (Phase 5), built with
  a deliberate bug so that a deployment has something real to roll back.
- [scripts/demo-load.ps1](scripts/demo-load.ps1) - **SIMULATED LOAD**. It makes
  the machine genuinely busy so a prediction has something to predict. The
  *work* is artificial; every measurement taken of it is real.

The Phase 7 end-to-end tests ([scripts/e2e_check.py](scripts/e2e_check.py))
press the same SIMULATED FAULT button and deploy `v3-broken`; the rows they
leave are labelled the same way, and
[scripts/demo-reset.ps1](scripts/demo-reset.ps1) removes them.

## Use case: where each point is done

Status words: **Done** = built and tested on the running stack; **Partly** =
works, with a limit written next to it; **Simulated** = the idea is shown with
containers on this computer, not with a real cloud.

| Point of the use case | Status | Where it is done | What to know |
|---|---|---|---|
| Multi-agent workflow | **Done** | [orchestrator/graph.py](backend/app/orchestrator/graph.py): a LangGraph graph (monitor -> analyze -> predict -> route -> remediate / deploy / report -> log), five agents in [agents/](backend/app/agents) | The agents hand work over as stored messages ([messages.py](backend/app/messages.py)) |
| Monitoring | **Done** | [agents/monitoring/](backend/app/agents/monitoring), Prometheus and Node Exporter | On Windows the "host" is Docker Desktop's Linux VM |
| Prediction | **Done** | [agents/predictive_agent.py](backend/app/agents/predictive_agent.py), [ml/](backend/app/ml) (scikit-learn, trend line, anomaly score) | Its measured accuracy is low; the trend line gives the useful early warnings |
| Remediation | **Done** | [remediation/](backend/app/remediation), [playbooks.yml](backend/playbooks.yml) | Every disruptive action needs a person with the approver token; only allowlisted actions on labelled containers |
| Deployment | **Done** | [deployment/](backend/app/deployment) | Only the three demo-app versions; automatic rollback when a health check fails |
| Reporting | **Done** | [reporting/](backend/app/reporting) | Incident, daily and custom reports, PDF and CSV; since Phase 14 the incident report waits for the fix's final result |
| A2A | **Partly** | [a2a_server.py](backend/app/a2a_server.py) | The real A2A protocol (a2a-sdk 1.4.1) covers **only the Monitoring and Reporting agents**, read-only. The other agents talk through stored agent messages, not A2A |
| Event-driven | **Done** | [orchestrator/events.py](backend/app/orchestrator/events.py), Alertmanager | An alert starts a run at once; the 15-second schedule stays as the backup. The dashboard does not show when Alertmanager itself is down |
| Adaptive learning | **Partly** | [learning/](backend/app/learning) | Advice and ranking only, never approves or runs anything; most of its data comes from SIMULATED FAULT tests |
| CMDB | **Done** | [cmdb/](backend/app/cmdb), [services.yml](backend/services.yml) | 13 services; edits need the approver token and are never overwritten |
| SLA | **Partly** | [cmdb/sla.py](backend/app/cmdb/sla.py) | Uptime is measured for 5 of the 13 services (the ones Prometheus scrapes); fix times for all |
| Resource optimization | **Partly** | [resources/](backend/app/resources) | Advice only: suggested CPU and memory limits, never applied automatically |
| Multi-cloud | **Simulated** | [environments.yml](backend/environments.yml), the `aws-sim` and `azure-sim` containers | No cloud account is used. They are containers on this computer; their CPU is real, the cloud is SIMULATED. Adding a real cloud VM is described but [not tested](#adding-a-real-cloud-vm-later-not-tested) |
| Cloud logs | **Simulated** | [logs/](backend/app/logs), Grafana Loki | Loki is real and runs on this computer; the logs come from the demo app and the SIMULATED clouds, not from a cloud provider's log service |

## Architecture

```mermaid
flowchart LR
    user(["Operator<br/>browser"])
    subgraph compose["docker compose up -d --build (one Compose project)"]
        direction LR
        fe["frontend<br/>React dashboard<br/>(nginx) :5173"]
        subgraph be["backend: FastAPI :8000"]
            direction TB
            orch{{"LangGraph orchestrator<br/>every 15 s"}}
            mon["Monitoring Agent"]
            pred["Predictive Failure Agent<br/>scikit-learn model"]
            rem["Remediation Agent<br/>approval workflow"]
            dep["Deployment Agent<br/>approval, verify, rollback"]
            rep["Reporting Agent<br/>PDF / CSV"]
            orch --> mon --> pred
            orch --> rem
            orch --> dep
            orch --> rep
        end
        pg[("PostgreSQL :5432<br/>metrics, incidents, actions,<br/>deployments, reports,<br/>LangGraph checkpoints")]
        prom["Prometheus :9090"]
        ne["Node Exporter<br/>(host network)"]
        graf["Grafana :3000"]
        proxy["socket-proxy<br/>allowlist: read, start,<br/>stop, restart. Not published"]
        demo["demo-v1 / demo-v2 /<br/>demo-v3-broken<br/>(SIMULATED FAULT)"]
    end
    docker[("Docker Engine")]

    user -->|HTTP| fe
    fe -->|/api/ proxy| be
    be -->|PromQL| prom
    be -->|SQL| pg
    be -->|Docker API, allowlisted| proxy
    be -->|GET /health| demo
    proxy -->|docker.sock| docker
    docker -.->|start / stop / restart| demo
    prom -->|scrape| ne
    prom -->|scrape /metrics| demo
    graf -->|PromQL| prom
```

Arrows point from the part that asks to the part that answers. Every box
inside the Compose project is a container; the ports are the defaults in
`.env` and are bound to `127.0.0.1` only.

- **The orchestrator is not a separate service**: it is a background task
  inside the FastAPI process. Each run goes monitor → analyze → predict →
  route → one of remediate / deploy / report → log (see the next section).
- **The backend never sees the Docker socket.** It talks to `socket-proxy`
  over a private network, and the proxy refuses everything except reading
  containers and images and starting, stopping and restarting a container
  (`POST=0`, so for example *create a container* answers 403). The backend
  also checks its own allowlist and the container's labels before every
  action.
- **Paused approvals live in PostgreSQL** (LangGraph's checkpointer), so a
  proposal or deployment request survives a backend restart.
- **Prometheus reads its targets from a template**
  ([monitoring/prometheus/prometheus.yml.template](monitoring/prometheus/prometheus.yml.template)),
  filled in at start-up with the Compose project name and the Node Exporter
  port, so a second copy of the project can run next to the first.
- The trained model is a file, `backend/models/predictive.joblib`, mounted
  into the backend container so it survives a rebuild.

## How the LangGraph flow works

LangGraph runs a **graph**: boxes (nodes) that are plain Python functions, and
arrows (edges) that say which node runs next. All nodes share one **state**
dictionary. Each node receives it and returns only the keys it changes.

```text
START
  |
monitor      Monitoring Agent asks Prometheus for the current metrics.
  |          If Prometheus is down, the failure is stored in the state (not raised).
analyze      Compares each metric with its limits and plans incident changes:
  |          open a new incident, update an open one, or resolve it.
predict      The Predictive Failure Agent scores the risk of a failure that has
  |          NOT happened yet, and plans predicted-incident changes.
  |          Runs on EVERY cycle, not only when something is wrong.
route        Chooses the next agent and writes down the reason.
  |
  +--- critical incident open ----> remediate  (REAL, Phase 4: proposes a fix)
  +--- predicted failure open ----> remediate  (REAL, Phase 4)
  +--- manual request         ----> deploy (REAL, Phase 5: pre-checks a deployment)
  |                                   or report (REAL, Phase 6)
  +--- warning, all normal, or monitoring failed ---> report (REAL, Phase 6:
  |                                   makes every report that is due)
  |
log          Saves the snapshot, incident changes, risk scores, predicted
  |          incidents, agent actions and events to PostgreSQL in ONE
  |          transaction (all rows are saved or none).
END
```

Until Phase 3, `predict` was one of the branches after `route`. It is now a step
of its own, because a forecast is only useful if it is made every time.

**The routing rules** (in [backend/app/orchestrator/rules.py](backend/app/orchestrator/rules.py),
first match wins):

1. Monitoring failed, so the state is unknown: route to `report`. Old incidents
   are not acted on, and no incident is closed because of missing data.
2. Any active incident is **critical**: route to `remediate`.
3. Any **predicted failure** is open: route to `remediate`, to act before it
   happens.
4. A manual run asked for `deploy` or `report`: go there. (Since Phase 5,
   every deployment request is such a run: see
   [The flow](#the-flow-1) of the Deployment Agent.)
5. Any active incident is a **warning**: route to `report`.
6. Otherwise everything is normal: route to `report`.

A problem happening now beats a forecast, and both beat a manual request: a
deploy is not allowed to go ahead while something is on fire or about to be.

**Limits** (percent):

| Metric | Warning | Critical |
|---|---|---|
| CPU | 70 | 85 |
| Memory | 80 | 90 |
| Disk | 80 | 90 |
| Container CPU (Phase 4), in percent of **the container's own** CPU limit | 70 | 85 |

The critical limits equal the Prometheus alert rules. Prometheus waits 2-5
minutes before alerting, while the orchestrator reacts on the first reading.

**Incident life cycle.** A metric over a limit opens one incident (never a new
one on every run). If it gets worse the incident's severity rises. When the
metric drops below the warning limit, the incident becomes `resolved`. A
missing reading never resolves an incident.

**Where LangGraph shows in the code**

| Concept | File |
|---|---|
| Shared state, and lists that grow (`path`, `agent_calls`, `notes`) | [state.py](backend/app/orchestrator/state.py) |
| Nodes, edges and the conditional edge after `route` | [graph.py](backend/app/orchestrator/graph.py) |
| Decision rules (plain functions, easy to test) | [rules.py](backend/app/orchestrator/rules.py) |
| Running the graph on a schedule or on demand, saving results | [service.py](backend/app/orchestrator/service.py) |
| The real Predictive Failure Agent (Phase 3) | [agents/predictive_agent.py](backend/app/agents/predictive_agent.py) |
| The machine learning behind it | [app/ml/](backend/app/ml/) |
| The real Remediation Agent (Phase 4) | [agents/remediation_agent.py](backend/app/agents/remediation_agent.py) |
| The approval workflow: `interrupt()` and the PostgreSQL checkpointer | [remediation/workflow.py](backend/app/remediation/workflow.py), [remediation/checkpointer.py](backend/app/remediation/checkpointer.py) |
| The real Deployment Agent (Phase 5) | [agents/deployment_agent.py](backend/app/agents/deployment_agent.py) |
| Its workflow: approval, deploy, verify, rollback | [deployment/workflow.py](backend/app/deployment/workflow.py), [deployment/service.py](backend/app/deployment/service.py) |
| The real Reporting Agent (Phase 6) | [agents/reporting_agent.py](backend/app/agents/reporting_agent.py) |
| Its machinery: periods, SQL, recommendations, PDF/CSV, scheduling | [app/reporting/](backend/app/reporting/) |

The Phase 1 Monitoring Agent is used as it was: `MonitoringAgent.run(state)`
already returned a state update, so `monitor` only wraps it.

Runs never overlap. If you press the button while a scheduled run is going, the
API answers `409 run_in_progress`. If PostgreSQL is down, the run **fails
visibly** (status `failed`, the node it stopped after, and a fix hint). It is
not silently skipped.

## Remediation Agent (Phase 4)

The Remediation Agent proposes a fix, waits for a person, runs the fix, then
checks the real metric to see if it worked. It never runs a free-form
command, never acts on anything but a labelled container or one fixed folder,
and never says "succeeded" without re-reading Prometheus.

### The flow

```text
  orchestrator run (every 15 s)                      one approval workflow per action
  ------------------------------                     (its own LangGraph, its own thread)
  monitor -> analyze -> predict -> route
                                     |
                               remediate node
                                 |  for each open incident / predicted incident:
                                 |    playbooks.yml rule?  no  -> "left for a human"
                                 |    already active, rejected, cooling down,
                                 |    or 2 attempts failed?  -> wait / escalate
                                 |    target allowed? (label + protected list)
                                 v
                    INSERT remediation_actions (status = proposed)  --------+
                                 |                                          |
                               log -> END   (the run is finished;           v
                                             it never waits for a human)  await_approval
                                                                            |  read-only? -> approved automatically
                                                                            |  disruptive? -> interrupt()
                                                                            |    PAUSED. State saved in PostgreSQL.
   Dashboard: Approve / Reject  ---- POST /api/remediation/{id}/approve --->|    (survives a backend restart)
   (token from .env, confirmation)    compare-and-set proposed -> approved  |
                                      then resume the workflow              v
                                                                          execute
                                                                            |  compare-and-set approved -> running
                                                                            |  metrics_before <- Prometheus
                                                                            |  socket-proxy -> Docker (timeout 60 s)
                                                                            v
                                                                          verify
                                                                            |  wait 30 s, metrics_after <- Prometheus
                                                                            |  Docker: running again? started after the action?
                                                                            |  metric below the playbook's limit?
                                                                            v
                                                          succeeded (incident resolved) | failed (incident stays open;
                                                                                          after 2 attempts: ESCALATED)
```

Every 10 seconds a ticker also expires proposals older than 15 minutes and
carries on any work that was approved or running when the backend stopped.

### The status of an action

```text
proposed --> approved --> running --> succeeded   (verified in Prometheus)
   |            |            |    --> failed      (error, timeout, or verification failed)
   |            |            +-----> dry_run      (DRY RUN: nothing changed; NOT a success)
   |            +--> not_needed  the metric had already recovered just before it   -- never ran
   +--> rejected   a human said no            -- never runs
   +--> expired    no answer in 15 minutes    -- never runs
```

`not_needed` was added in Phase 13: an approved disruptive action re-reads its
metric just before it runs, and is not run if the metric is already below its
recovery level (if the reading fails, it runs as before).

Each move is a **compare-and-set** in SQL: `UPDATE ... SET status='approved'
WHERE id=? AND status='proposed' AND expires_at > now()`. If two clicks arrive,
both send it, the first one changes one row and the second changes none, so
the second gets `409 not_pending` and nothing runs twice. Every move also
writes a line to `events`, so the full history of an action can be read back.

### Safety rules

1. **Allowlist only.** Four actions exist: `restart_container`,
   `stop_container`, `clean_temp_files`, `collect_diagnostics`
   ([actions.py](backend/app/remediation/actions.py)). There is no shell and no
   "run this command" action anywhere. A playbook naming anything else is
   refused as a whole, and the name is checked again just before execution.
2. **Only labelled containers.** A container must carry
   `synagents.remediable=true`. In this project only the demo-app versions
   do. The label is read from Docker every time, just before acting.
3. **Protected parts are never touched**, labelled or not: anything whose
   name, Compose service or image contains `postgres`, `prometheus`, `backend`,
   `socket-proxy`, `orchestrator`, `grafana` or `node-exporter`.
4. **No Docker socket in the backend.** The backend talks to a
   [socket proxy](https://github.com/linuxserver/docker-socket-proxy) at
   `socket-proxy:2375`, on a private Docker network (since Phase 7 the port
   is not published on the computer at all). The proxy is the only container that sees the socket, and
   it forwards only: read container details, read logs, restart, stop (and,
   since Phase 5, start, and read image details).
   Create, exec, delete, pull and the rest are refused with HTTP 403 by the
   proxy itself. It sits on its own Docker network, so no container (not even
   the demo-app) can reach it.
5. **Approval for everything disruptive.** Only `collect_diagnostics` (it only
   reads) runs by itself. Whether an action needs approval is decided in code
   from the action, never from the playbook.
6. **Approver token.** Approve and Reject need the `X-Approver-Token` header
   to match `APPROVER_TOKEN` in `.env` (compared in constant time). While the
   token is empty, approvals are switched off and say so.
7. **Expiry.** A proposal expires after 15 minutes. An expired or rejected
   action can never run: the workflow re-reads the row after it resumes and
   only goes on if the row says `approved`.
8. **One at a time.** At most one active action per incident (a partial
   unique index in the database enforces it even if two runs raced) and one
   disruptive action per container at a time.
9. **Limits on trying.** A 60 s timeout per action, a 120 s cooldown between
   actions on the same container, and at most 2 attempts per incident. After
   that the agent stops, logs `ESCALATED to a human`, and lists the incident
   under "Left for a human".
10. **A restart in the middle is never repeated.** If the backend dies while an
    action is `running` and the Docker call had not returned, the action is
    marked `failed` ("not known whether it happened, check by hand"), not run
    again.
11. **Dry run.** `REMEDIATION_DRY_RUN=true` runs every check but changes
    nothing; such rows are labelled DRY RUN everywhere.
12. **`clean_temp_files`** deletes plain files directly inside one fixed folder
    (`DEMO_TEMP_DIR`, default `demo/scratch`). Sub-folders and links are
    skipped, never followed.

### The playbook

[backend/playbooks.yml](backend/playbooks.yml) is read again on every run.
First matching rule wins:

| Problem | Action | Approval | Verified by |
|---|---|---|---|
| Container CPU critical (>= 85% of its own limit) | `restart_container` on that container, risk medium | Yes | Running again, started after the action, and CPU < 70% after 30 s |
| Host CPU critical | `collect_diagnostics` on the busiest labelled container | No (read-only) | - (nothing changed, nothing resolved) |
| CPU or load **predicted** at risk >= 70 | `collect_diagnostics` | No | - |
| Disk critical | `clean_temp_files`, risk low | Yes | Old files gone, and disk < 80% (likely to FAIL: the folder is small, which is the honest result) |
| Memory critical | **none on purpose**: "No playbook rule matches... Left for a human" | - | - |
| `stop-runaway-container` | `stop_container`, risk high, **shipped disabled** | Yes | Container stopped. The incident stays open: a stop contains a problem, it does not fix it |

### Verification

After a disruptive action the workflow waits `VERIFY_WAIT_SECONDS` (30), then
re-reads the **same metric that opened the incident** from Prometheus and asks
Docker for the container's state again. It is `succeeded` only if every check
passes; the checks and their numbers are saved in `verification`. A missing
reading (Prometheus down, container not scraped) is a **failure**, never a
recovery. The incident is resolved only by a verified success with the metric
back under its warning limit, and the resolution is logged as
"resolved by remediation #N (verified in Prometheus)".

### Why the approval is a separate graph

The main graph runs every 15 seconds and must not stop for a human. So the
`remediate` node only writes a proposal and returns. Each proposal gets its own
small LangGraph ([workflow.py](backend/app/remediation/workflow.py)) with
thread id `remediation-<id>`, compiled with the **PostgreSQL checkpointer**.
`interrupt()` pauses that thread and LangGraph saves it in the `checkpoints`
tables; Approve resumes it with `Command(resume=...)`. Ten approvals can be
pending while monitoring carries on.

The checkpointer is LangGraph's `PostgresSaver` run in a worker thread
([checkpointer.py](backend/app/remediation/checkpointer.py)), because the
async version needs psycopg's async mode, which does not work with the event
loop uvicorn uses on Windows.

## Deployment Agent (Phase 5)

The Deployment Agent deploys a new version of the **demo app**, and nothing
else. It never touches PostgreSQL, Prometheus, Grafana, the socket proxy, the
backend or itself: the only things it can start or stop are the three
containers in the allowlist in
[deployment/versions.py](backend/app/deployment/versions.py).

| Version | Image | Container | Port | What it is |
|---|---|---|---|---|
| `v1` | `synagents-demo-app:v1` | `synagents-demo-v1` | 8088 | The stable version (the same app as Phase 4) |
| `v2` | `synagents-demo-app:v2` | `synagents-demo-v2` | 8089 | A healthy update: a version banner and a `/version` endpoint |
| `v3-broken` | `synagents-demo-app:v3-broken` | `synagents-demo-v3-broken` | 8090 | **SIMULATED FAULT**: built broken on purpose. Its `/health` really answers 503, so the agent's failure detection and rollback are tested for real |

All three are built from the same [demo/app/](demo/app/Dockerfile) with a
different `APP_VERSION` (and, for v3, `SIMULATED_FAULT=broken-health`) build
argument. Anything not in the table is refused with "not on the allowlist".

### The flow

```text
 Deployments tab: pick a version, "Request deployment"   (needs the approver token)
        |
        v
 orchestrator run (intent = deploy):  monitor -> analyze -> predict -> route
        |                                                               |
        |   route picks REMEDIATE instead (critical incident / predicted failure)
        |   -> BLOCKED: "the orchestrator routed to the Deployment Agent" fails
        v
 Deployment Agent: 11 PRE-CHECKS (image exists, no critical incident, risk < limit, ...)
        |                                        |
        | all pass                               | any fails
        v                                        v
 status REQUESTED  -- deployment workflow      BLOCKED: 409 with every failed
 pauses in interrupt() (15-minute expiry)      check in plain English, nothing runs
        |
        +-- Reject ----------------> REJECTED   (nothing deployed)
        +-- 15 minutes pass -------> EXPIRED    (nothing deployed)
        +-- Approve (once only) ---> APPROVED
                                        |
                                        v
                                    DEPLOYING:  start the new container NEXT TO the old one
                                        |       (old version keeps serving)
                                        v
                                    VERIFYING:  1. wait until /health answers at all
                                        |       2. /health passes 5 times in a row
                                        |       3. Docker says the container is running
                                        |       4. Prometheus: up == 1, CPU below 70 %
                       all passed  /         \  any check fails, or 120 s timeout
                                  v           v
                    SUCCEEDED              ROLLING_BACK:  start the previous version,
               (old version is stopped,         |         stop the new one, then
                kept for a rollback;            |         VERIFY the previous version too
                matching incidents closed)      |
                                      passed /     \ failed
                                            v       v
                                    ROLLED_BACK    FAILED + a CRITICAL incident
                                                   "deployment" is opened for a human
```

**"Succeeded" is only ever written after all four verification steps pass.**
Docker's "started" means nothing to the agent on its own.

### The status of a deployment

| Status | Meaning |
|---|---|
| `requested` | Passed the pre-checks, waiting for a human. Expires after `APPROVAL_TIMEOUT_MINUTES` (15) |
| `approved` / `rejected` / `expired` | The human's decision, or no decision in time. Rejected and expired deploy nothing |
| `deploying` | Starting the new version's container |
| `verifying` | Health checks and metrics on the new version |
| `succeeded` | Every check passed; the old version was stopped (not deleted) |
| `rolling_back` | A check failed: going back to the previous version (one extra status, so the dashboard and a restarted backend can see that a rollback is under way) |
| `rolled_back` | The previous version is back and passed its own health checks |
| `failed` | Even the rollback did not pass. A **critical incident** is opened |

The manual **Rollback** button creates a deployment of `kind = rollback` (from
the live version to the previous one). It goes through the same approval,
deploy and verification, and if *it* fails, it is rolled back in turn.

### Pre-checks

Every request is checked before anyone is asked to approve it, and the reply
says in plain English why it was refused
([deployment/checks.py](backend/app/deployment/checks.py), a pure function).

| Check | Blocks when |
|---|---|
| version is allowed | The version is not `v1`, `v2` or `v3-broken` |
| Docker is reachable | The socket proxy does not answer |
| image exists | The image was never built (`docker compose up -d --build`) |
| container is ready | The container is missing, not labelled `synagents.deployable=true` + its version, or made from an older build |
| at most one version running | Two versions run at once, so "live" is unclear |
| not already live | That version is already the live one |
| Phase 4 demo container is gone | The old `synagents-demo-app` still holds port 8088 |
| no other deployment in progress | Another deployment is requested, approved, deploying, verifying or rolling back |
| no remediation on the demo app | A remediation is proposed, approved or running on a demo container |
| no open critical incident | A critical incident is open (except a failed-deployment incident, which a good deployment fixes) |
| predicted risk below the limit | This run's overall risk score is at or above `DEPLOY_MAX_RISK` (60), **or there is no score at all**: an unknown risk is not a low risk |

A manual rollback skips the last two: rolling back is how an incident caused
by a release is fixed. The approval itself re-checks that the container is
still labelled just before it is started.

### Safety rules

1. **Least privilege.** The socket proxy still has `POST=0`, so the backend
   **cannot create containers** or pull images. Each version's container is
   created by `docker compose up -d` (since Phase 7, which also starts them;
   the backend then stops the ones no deployment made live).
   Deploying is only *start* the new one and *stop* the old one. Phase 5 added
   two permissions to the proxy: `ALLOW_START` and `IMAGES` (read-only, because
   `POST=0`).
2. **Allowlist + labels.** Only the three containers above, and only if Docker
   says they carry `synagents.deployable=true` and the matching
   `synagents.version`.
3. **Keep the previous version until the new one passes.** Old and new run
   side by side during verification (different ports). The old one is stopped
   only after the new one passed, and is never deleted, so a rollback is just
   "start it again".
4. **One deployment at a time**, enforced twice: the pre-check, and a partial
   unique index in the database (`uq_deployment_one_active_per_app`), so two
   simultaneous requests can never both be accepted.
5. **Approve once.** As in Phase 4: `UPDATE ... WHERE status = 'requested'`.
   Only the first click changes the row; the second answers 409 and deploys
   nothing.
6. **Remediation and deployment do not fight.** While a deployment is active,
   the Remediation Agent proposes nothing disruptive on the demo containers
   ("waits until it has finished"); while a remediation is active, deployments
   are blocked.
7. **Every status change is in the audit trail** (`events`, `source = deploy`),
   including blocked requests and who asked for them.

### How it stays safe after a backend restart

The paused approval is a LangGraph checkpoint in PostgreSQL, so a pending
request survives a restart and can still be approved. Every step first checks
the status in the database with a compare-and-set, and a ticker (every 10 s)
finds unfinished deployments:

| The backend stopped while the deployment was | After the restart |
|---|---|
| `requested` | Still pending, same countdown |
| `approved` (not started yet) | Carried on: deployed and verified normally |
| `deploying` or `verifying` | **Rolled back**: "The backend stopped while this deployment was in progress, so the new version was never fully verified. Rolling back to be safe." |
| `rolling_back` | The rollback is finished and verified |

A half-done deployment is never reported as succeeded and never silently
repeated.

## Reporting Agent (Phase 6)

The Reporting Agent turns the data already in PostgreSQL into reports a person
can read, print or open in Excel. It **only reads** the other tables and writes
its own `reports` table, so it can never change what it reports on.

**The rule behind every report:** a number comes from a database query, or it
is not shown. A section with nothing in it says **"No data for this period"**
instead of 0, and anything that came from a simulation is labelled
**SIMULATED**.

### The flow

```text
                   TRIGGERS                                  ONE CODE PATH
  incident resolved ---------+
  (REPORT_INCIDENT_AUTO)      |                      ReportingService.request()
                              |                         |
  daily, after REPORT_DAILY_AT+--> generate_due() ----->|  1. work out the period
  (REPORT_DAILY_ENABLED)      |    called by the graph's |     (time zone aware)
                              |    "report" node AND a   |  2. CLAIM it: insert a row with
                              |    60-second ticker      |     a UNIQUE dedup_key
  on demand: Reports page ----+----------------------->  |     (already there? return it:
  POST /api/reports                                      |      duplicate = true)
                                                         |  3. run the SQL queries
                                                         |     (reporting/queries.py)
                                                         |  4. build sections, find gaps,
                                                         |     match predictions to incidents
                                                         |  5. rule-based recommendations
                                                         |  6. save: status ready + data JSON
                                                         |     (or failed + the error)
                                                         v
                                              reports table (PostgreSQL)
                                                         |
                       GET /api/reports/{id}/download?format=pdf|csv
                                                         v
                              PDF with charts (reportlab)   CSV (opens in Excel)
```

The PDF and the CSV are drawn from the **saved** data, so a download months
later shows exactly the numbers the report was made with.

### The three report types

| Type | Period | Contents |
|---|---|---|
| **Incident report** | From detection to recovery of one incident | Timeline: prediction (if one came first) -> detection (with the value at that moment) -> fix proposed -> approved / rejected / expired -> action carried out -> verification -> recovery. Durations, the prediction's lead time, the metric during the incident with a chart, and whether the same problem happened 3+ times in 24 h |
| **Daily summary** | One calendar day in `REPORT_TIMEZONE` (23 or 25 hours on a daylight-saving day) | Everything below |
| **Custom range** | Any range up to 31 days | Everything below |

A daily or custom report contains:

- **Metrics:** average and peak CPU, memory, disk and network, with the time
  of each peak and the number of readings (SQL `AVG`, `MAX`, `COUNT`; a missing
  reading is `NULL` and is skipped, never counted as 0).
- **Monitoring gaps:** every stretch with no reading for longer than 3 poll
  intervals (45 s by default), including the start and end of the period, and
  the coverage in percent. Failed monitoring runs and their most common error.
- **Incidents** by severity, resolved / still open, **mean time to resolve**
  (average of resolved_at - opened_at).
- **Predictions** made, and how many were **followed by a real incident** on the
  same metric within `REPORT_PREDICTION_WINDOW_MINUTES` (60); incidents that
  came with no warning; average and peak risk.
- **Remediation actions:** approved, rejected, expired, succeeded, failed, dry runs.
- **Deployments and rollbacks:** deployments, automatic rollbacks (a deployment
  ending `rolled_back`), manual rollbacks, blocked requests.
- **Recommendations** (below), and a chart of CPU and memory over the period.

A period that is not over yet (e.g. "today") is marked **PARTIAL** and is never
treated as a duplicate, so asking again later gives fresh numbers.

### Recommendations: fixed rules, each with its evidence

Every recommendation is one rule in
[reporting/recommendations.py](backend/app/reporting/recommendations.py). It
carries an `evidence` object with exactly the numbers the rule looked at, shown
under "Data behind this" on the page and in the PDF.

| Rule | Fires when | Says (shortened) |
|---|---|---|
| `monitoring-gaps` | Coverage below 95% | Readings are missing for X min; check the backend and Prometheus were running |
| `cpu-peak`, `memory-peak`, `disk-peak` | Peak at or above the critical limit | The metric reached X%, over its critical limit |
| `slow-resolution` | Mean time to resolve over 30 min | Incidents took X on average to resolve |
| `still-open` | Incidents still open at the end | X incident(s) are still open |
| `approvals-expired` | Any proposal expired | Nobody answered X proposal(s) in time |
| `fixes-rejected` | 2 or more rejected | Review the playbook for those cases |
| `fixes-failed` | Any action failed verification | X fix(es) did not work |
| `deployments-undone` | Any rollback | X deployment(s) were rolled back |
| `deployments-blocked` | 3 or more blocked requests | Deployments were repeatedly refused by pre-checks |
| `predictions-unconfirmed` | 3+ predictions, none followed by an incident | The forecasts may be too sensitive |
| `incidents-unpredicted` | Host incidents with no warning | Sudden spikes cannot be forecast from a trend |
| `all-clear` | None of the above | Nothing needed attention |

Incident reports add: `no-fix-proposed`, `approval-expired`, `fix-rejected`,
`fix-failed`, `recurring` (3+ in 24 h), and `predicted-in-advance` /
`not-predicted`.

### Duplicates

A finished period has a key such as `daily:2026-12-21T00:00:00+00:00/...`, and
a resolved incident `incident:8`. The `reports.dedup_key` column is
**UNIQUE**, so PostgreSQL itself refuses a second row, even from two requests
in the same millisecond. Asking again returns the existing report with
`duplicate: true` (HTTP 200 instead of 201). A **failed** report may be retried:
a compare-and-set update (`failed -> generating`) lets exactly one retry run.

### A failed report never stops anything else

- Reporting only reads; it holds no lock the other agents need.
- The graph's `report` node catches **every** error: the run is saved as usual,
  with a failed agent call and a warning note.
- An error while building is saved on the report row (`status = failed`,
  `error = ...`). A report stuck in `generating` (the backend died mid-way) is
  marked failed after 5 minutes. The ticker retries the daily report 10 minutes
  after a failure.
- If PostgreSQL is down, the API answers `503 database_unreachable`; monitoring
  carries on exactly as in Phase 2.

### The incident report waits for the fix (Phase 14)

An incident usually resolves a few seconds after its fix runs, while the fix
is still being verified (about 30 s). In Phase 13 report #125 was written at
that moment and said "Remediation: #62 running", although #62 succeeded 21 s
later. The Phase 11 agent-message path ("incident resolved" -> Reporting
Agent) asked for the report at once; only the once-a-minute ticker waited.

Now both paths use one rule: an **automatic** incident report waits while a
fix for the incident is proposed, approved or running, for at most
`REPORT_FIX_WAIT_MINUTES` (20) after the incident resolved. The Reporting
Agent answers "Noted: the report for incident #N waits for its fix (#M
running) to finish". The report is then made when the fix finishes (its
"fix finished" message) or by the ticker. After the limit the report is made
anyway and says "**result not known yet**". Nothing is kept in memory, so a
backend restart during the wait changes nothing. A report that already exists
is never changed, duplicates are still refused, and a report asked for by hand
is never held back.

Checked live (2026-12-26): incident #149 resolved at 08:49:31 while restart #65
was being verified; report #127 was made at 08:50:05, after the verification,
and says "Remediation: #65 succeeded".

### Reports API

| Endpoint | Returns |
|---|---|
| `GET /api/reports?type=daily&limit=50` | Reports newest first (without data), how many are generating, the settings and when the next daily report is due |
| `POST /api/reports` | Generates one. Body: `{"type": "daily", "date": "2026-12-21"}`, `{"type": "custom", "start": "2026-12-22T08:00", "end": "2026-12-22T12:00"}` or `{"type": "incident", "incident_id": 8}`; optional `requested_by`. **201** new, **200** duplicate. No token: a report only reads |
| `GET /api/reports/{id}` | One report with all its data |
| `GET /api/reports/{id}/download?format=pdf` | The PDF (or `format=csv`) |

A time without a zone (`2026-12-22T08:00`) is read in `REPORT_TIMEZONE`; one
with a zone (`...Z`, `+05:30`) is used as given.

### The Reports page

**Generate a report** (type, day or range, incident), the **saved reports**
list with status badges and PDF/CSV buttons, a **preview** of the selected
report (summary, SIMULATED notes, every section, the incident timeline, a
chart, and the recommendations with their evidence), and the agent graph,
where the **Reporting** box pulses while a report is being generated.

## Services and SLA (Phase 9)

### The CMDB

The `services` table lists the 9 services of this project: the 8 services
of [docker-compose.yml](docker-compose.yml), with **demo-v1, demo-v2 and
demo-v3-broken counted as ONE service, `demo-app`**, plus `docker-host` (the
machine itself, which host incidents belong to). For each: what it maps to,
type, owner, importance (low/medium/high), depends_on, uptime target, and
fix-time targets in minutes for critical and for warning incidents.

- **Filled from [backend/services.yml](backend/services.yml) on first start.**
  A service whose name is already in the table is never read from the file
  again, so **an edit made later survives every restart and rebuild**. A
  service added to the file later is added; a broken file is refused with the
  reason (`seed_error`) and the services already stored keep working.
- **Owner is "not set"** for every service until someone sets it. The targets
  in the file are starting values for a laptop demo, not measurements.
- **Editing needs the approver token** (the same `require_approver` check as
  approving a fix), and every edit writes an `events` row (source `cmdb`) with
  who changed which field, from what, to what. A bad value (unknown
  dependency, a dependency loop, an uptime target over 100 ...) is refused
  with HTTP 422 and nothing is saved.
- **Incidents are linked to a service** by fixed rules: `cpu`, `memory` and
  `disk` -> `docker-host`; `container_cpu` -> `demo-app`; a failed rollback
  (metric `deployment`, on a demo container) -> `demo-app`. Anything else has
  no service; nothing is guessed. The link is worked out when an incident is
  read, so the `incidents` table did not change.

### What is measured, and what is counted as down

**Uptime is measured only for the services Prometheus really scrapes:**
`node-exporter` (job `node`), `prometheus` (job `prometheus`) and `demo-app`
(job `containers`). The other six are shown as **not measured**, never as
100% or 0%.

For every minute, the backend asks Prometheus two questions about the
service's scrape target(s): how many scrapes were made
(`count_over_time(up[1m])`) and how many succeeded (`sum_over_time(up[1m])`).
Prometheus scrapes every 5 seconds, so a full minute has 12.

| Kind of time | When | Counted as |
|---|---|---|
| **up** | Prometheus scraped the target and it answered | uptime |
| **down** | Prometheus was running and scraped the target, but it did **not** answer | downtime |
| **no data** | no scrape at all: this computer, Docker Desktop or Prometheus was off, or Prometheus had not kept data that far back (it keeps 7 days) | **neither**. It only lowers the *measured* share, which is always shown next to the uptime |

uptime % = up seconds / measured seconds. A plain `up` query was not used: it
fills a gap with the last value for up to 5 minutes, which would count a
Prometheus outage as uptime.

**demo-app is up in a minute when a healthy version (v1 or v2) answered.** A
normal deployment starts the new version *before* it stops the old one, so a
switch is not downtime; two versions answering at once still count as one
minute. **v3-broken is not counted as up**: it is built with a failing
`/health` (SIMULATED FAULT), so its `/metrics` answering does not mean the app
works. Down for demo-app therefore means: Prometheus was running, and neither
v1 nor v2 answered (for example, the live version was stopped or restarting).

`prometheus` measures itself, so it can only ever see itself up: while it is
down nothing is recorded, which is **no data**, not downtime.

### Fix time and status

**Fix time = resolved_at - opened_at**, compared with the service's target for
the incident's severity. An incident that is still open is judged by how long
it has been open: *open, within target*, *close to target* (80% or more of the
target used) or *past target*. The SLA page judges incidents opened in the last
7 days plus every incident still open, however old.

| Status | When |
|---|---|
| **breached** | 7-day uptime below its target, or a fix that missed its target, or an open incident past its target |
| **at risk** | uptime still on target but 80% or more of the allowed downtime used (target 99% allows 1% down; at risk from 0.8%), or an open incident at 80% or more of its target |
| **met** | everything that was measured is within target |
| **not enough data** | nothing to judge: uptime not measured (or less than 10% of the 7 days measured) and no incidents |

The page says what each status is based on, for example "fix times only
(uptime not measured)".

### Checked by hand (on the running stack, 2026-12-24)

| What | From the SLA API | By hand |
|---|---|---|
| node-exporter uptime, 7 days to 12:56 UTC | 52,560 s measured, 52,555 s up, 5 s down; 8.69% measured; 99.99% | One instant query over the whole window: `count_over_time(up{job="node"}[604800s])` = 10,512 scrapes and `sum_over_time(...)` = 10,511. 10,512 x 5 s = 52,560 s; 10,511 x 5 s = 52,555 s; 52,560 / 604,800 = 8.69%; 10,511 / 10,512 = 99.990% |
| Fix time of incident #3 (cpu, critical, docker-host) | 29,135.8 s, target 15 min, **missed** | `EXTRACT(EPOCH FROM resolved_at - opened_at)` in PostgreSQL = 29,135.819 s (17:29:44.782 on 21 Dec to 01:35:20.601 on 22 Dec = 8 h 5 min 35.8 s) |

### The Services & SLA page and the reports

The **Services & SLA** tab shows the SLA table (status, uptime for 24 hours
and 7 days with the measured share, fix times), the dependencies, and the
details of one service: what it depends on and what needs it, how its uptime
is measured, its incidents with their fix times, its edit history, and an
**Edit** form that saves through the usual approver form (name, token, note).
The incidents table on the Orchestrator page shows each incident's service
and its importance.

Daily and custom **reports** have a "Service levels (SLA)" section (also in
the PDF and CSV): uptime over the report's period and the fix times of the
incidents that opened in it. An incident report says the incident's service
and its fix time against the target. Report periods longer than about a week
use 5-minute slots, so Prometheus is never asked for more than 10,800 points.

## Resource advice (Phase 10)

**Advice only. Nothing is changed automatically.** The backend never changes a
container's limits and never edits `docker-compose.yml`. There is no API call
that could: `GET /api/resources` is the only endpoint. Each suggestion ends
with the `docker-compose.yml` lines a person could copy in by hand.

### How usage is collected

Once a minute, a background task in the backend
([backend/app/resources/service.py](backend/app/resources/service.py)) does this:

1. It lists this project's containers (`GET /containers/json`, filtered by
   Docker to the Compose project's label).
2. It keeps only the containers of **services in the CMDB**. demo-v1, demo-v2
   and demo-v3-broken are the one service `demo-app`, and each other container
   belongs to the CMDB service with its Compose name. Any other container is
   never read.
3. For every **running** one, it reads its details (`GET /containers/{name}/json`,
   for the limits) and one usage reading (`GET /containers/{name}/stats?stream=false`).
   All the containers are read **in parallel**. One collection of 8 containers
   took 2.3-2.5 s on this laptop.
4. It saves one row per container in the new `resource_samples` table, then
   deletes rows older than 7 days from **that table only**.

All three Docker calls are read-only. They pass through the existing socket
proxy under its `CONTAINERS: 1` setting, so **socket-proxy got no new
permission** (tested first, on 2026-12-24: both answered HTTP 200). The
collector is its own task, so the 15-second orchestrator run never waits for
it.

| Question | Answer |
|---|---|
| CPU | In cores (0.5 = half a core), worked out like `docker stats`: container CPU time / machine CPU time between Docker's two readings x number of CPUs |
| Memory | In use **minus the file cache**: cgroup `usage - (file - shmem)`. Shared memory (shmem) stays counted: the kernel lists it under "file", but cannot give it back (PostgreSQL keeps its shared buffers there) |
| No limit | Read from the container's details (`HostConfig`). 0 means **"no limit set"**. The stats answer's own "limit" is not used, because with no limit it is the whole machine's memory |
| Stopped container | No row at all, never a 0. demo-v2 and demo-v3-broken are normally stopped, so demo-app's figures come from the live version |
| Docker down, or the proxy refuses | Nothing is saved. The page shows the error (`docker_unavailable`, `proxy_refused`) and keeps the older samples |

### How each service is judged

The rules are in [backend/app/resources/advice.py](backend/app/resources/advice.py),
and the numbers are in `.env.example` (`RESOURCE_*`):

1. **SIMULATED FAULT samples are left out.** A sample of a container is left
   out if a `container_cpu` incident was open on that container when it was
   taken (`opened_at` to `resolved_at`). The page says how many were left out.
   Load from a fault that never opened an incident (for example a slow fault
   fixed early) cannot be told apart, so it stays in.
2. **At least 2 hours** (`RESOURCE_MIN_HOURS`) of measured time in the last
   7 days. Measured time is the number of minutes with at least one sample.
   Below that the result is **"not enough data"**, with no suggestion. Both
   windows (24 h and 7 days) show how much was measured.
3. **Average, 95th percentile and highest**, for CPU and memory. The
   percentile is nearest rank: the value that 95% of the samples are at or
   below. demo-app is one service, but its versions' samples are **never
   added together**. Each sample is one container's own use, so two versions
   running at once during a deployment do not look like double the memory.
4. **Suggested limit = 95th percentile + 30%** (`RESOURCE_HEADROOM_PERCENT`),
   rounded **up** (CPU to 0.05 cores, memory to 16 MiB). It is never below
   `RESOURCE_MIN_CPU_CORES` (0.1) or `RESOURCE_MIN_MEMORY_MB` (32), and the
   memory suggestion is **never below the highest memory seen**. Services of
   **high importance** get 50% (`RESOURCE_HIGH_IMPORTANCE_HEADROOM_PERCENT`),
   and their risk text says to change them in small steps.
5. **One result per service**, the most urgent of its CPU and memory results:

| Result | Meaning |
|---|---|
| too small | The suggestion is above the current limit: at busy times the container is slowed (CPU) or stopped out of memory |
| too big | The suggestion is at most 50% (`RESOURCE_TOO_BIG_PERCENT`) of the current limit |
| no limit set | Docker has no limit for it, so it could take the whole machine. A limit is suggested |
| about right | Anything in between: keep it |
| not enough data | Under 2 hours measured, or no container (`docker-host` is the machine itself) |

Every row has a plain **reason** with the numbers, the **risk** of changing it
(none / low / medium / high), and the **lines to copy** (`cpus:` and
`mem_limit:`, under the service, or under `x-demo-version` for demo-app). **Could
be saved** adds up current limit minus suggestion over the limits judged too
big. A service with no limit has nothing to save from, so it is listed but not
counted.

### Checked on the running stack (2026-12-24)

| Check | Result |
|---|---|
| Ours against `docker stats --no-stream`, demo-v1 | CPU 0.03% against 0.02%; memory 31.48 MiB against 31.62 MiB (read about 2 s apart) |
| Same, postgres | Memory 48.25 against 49.27 MiB (the difference is the active file cache, which docker counts and we do not). CPU 0.00% against 13.31%: each tool measured a different 1-second window, and postgres works in short bursts |
| Collector's own CPU | 113.0 and 115.7 ms of CPU per collection (2 runs of 10 collections, 8 containers each, in a separate process), so about **0.19% of one core** at one collection a minute. Docker's own work answering the stats calls (in Docker Desktop's VM) was not measured |

### The Resources page and the reports

The **Resources** tab shows the "Advice only" notice, the last collection
(time, containers read, stopped, how long it took, or the error), **could be
saved** in total, and a table: measured time (24 h and 7 days), CPU and memory
used (average / 95th percentile / highest), current limit, suggested limit and
result. Clicking a service shows its reason, risk and the lines to copy. A small
chart per service shows the last 24 hours: the highest value per 5 minutes, one
line per container, with the limit as a dashed line.

**Daily and custom reports** have a "Resources (advice only)" section, also in
the PDF and CSV. It shows the same figures over the report's own period. Samples
are kept for 7 days, so an older period has no data.

## Events, agent messages and A2A (Phase 11)

### Event-driven runs

```
Prometheus  --fast "event" rules, checked every 5 s, no waiting-->  Alertmanager
Alertmanager --POST /api/events/alertmanager (inside Docker, own secret)-->  backend
backend     --answers 202 at once, then ONE normal orchestrator run (trigger "event")
```

- **The old alerts are kept.** `alerts.yml` still has the slow alerts (they
  wait 1 to 5 minutes). A new group, `event-thresholds`, has 8 rules (warning
  and critical for cpu, memory, disk and container_cpu) that use **exactly**
  the backend's own queries and the limits in `backend/app/limits.py`.
  `test_events.py` fails if the two ever differ.
- **An event only makes the next run happen sooner.** The run re-reads
  Prometheus and decides for itself. The values inside an alert are never
  used; only its name, status and fingerprint are kept, as a record of what
  started the run. An event can **never** approve, run or skip an action.
- **The webhook is locked down.** It needs `EVENT_WEBHOOK_SECRET` from `.env`
  (its own secret; the approver token is refused), checks the data (422 for
  anything that is not an Alertmanager v4 payload), ignores repeats (same
  fingerprint, start time and status) and answers at once. The dashboard's
  nginx answers 404 for `/api/events/`, and the backend refuses any call that
  came through a proxy.
- **An alert storm starts one run.** Alerts that arrive within
  `EVENT_COALESCE_SECONDS` (1 s) join one run, and event runs are at least
  `EVENT_MIN_GAP_SECONDS` (5 s) apart. Tested: 1000 alerts in 40 calls ->
  1 run.
- **The schedule is the backup.** It does not depend on events at all. With
  Alertmanager stopped, every incident was still found by the schedule.
- **What started each run** is saved and shown on the Orchestrator page:
  `schedule`, `manual`, `follow-up` (the quick re-run after a new problem) or
  `event`.

Alertmanager is pinned to `prom/alertmanager:v0.35.1` and published on
`127.0.0.1:9093` only. Its config is `monitoring/alertmanager/alertmanager.yml`;
the secret is written into the container at start, never into a file in the
project.

To switch events on, add these two lines to `.env` (each with its own long
random value) and run `docker compose up -d`:

```
EVENT_WEBHOOK_SECRET=<a long random string>
A2A_TOKEN=<another long random string>
```

Without them, events and A2A are off and everything else works as before.

### How much faster? (measured, 2026-12-26)

Time from the container's CPU crossing the 70% limit to the incident opening
in PostgreSQL, with the real SIMULATED FAULT on demo-v1. "Crossing" = the
first second at which the backend's own query, evaluated by Prometheus, is
over the limit.

| | Trial 1 | 2 | 3 | 4 | 5 | Average | Slowest |
|---|---|---|---|---|---|---|---|
| Events on (random start) | 1.20 s | 1.26 s | 1.19 s | 1.23 s | 3.14 s | 1.60 s | 3.14 s |
| Events on (first set, fixed start) | 0.94 s | 1.29 s | 1.34 s | 0.25 s* | 0.56 s | 0.88 s | 1.34 s |
| Schedule only (Alertmanager stopped, random start) | 0.43 s | 5.09 s | 0.59 s | 11.19 s | 0.96 s | 3.65 s | 11.19 s |

\* opened by a scheduled run that happened to come first.

What this shows, honestly: with events the incident opened within 3.14 s every
time; with the schedule only it took up to 11.19 s. But the schedule was
**faster** than events in 3 of its 5 trials (0.43, 0.59, 0.96 s), so with only
5 trials the averages are not a strong result. Why: a run reads Prometheus,
which only gets a new reading every 5 s; the schedule (15 s) is 3 of those
steps, so a run comes about 0.5, 5.5 or 10.5 s after a crossing, depending on
luck. An event run waits about 1 s on purpose (`EVENT_COALESCE_SECONDS`, to
join alerts that arrive together), which is why events were never under
about 1.2 s with a random start.

### Agent messages

The agents hand their work over through the new `agent_messages` table.
LangGraph still decides the order; each node posts messages, and the next
agent builds its input **from those messages** (tested by changing a message
and seeing the agent act on the change):

| From -> to | Type | What the receiver does with it |
|---|---|---|
| Monitoring -> Orchestrator | readings_ready | "analyze" checks these readings against the limits |
| Monitoring -> Predictive | readings_ready | the Predictive Agent scores these readings |
| Predictive -> Remediation | failure_predicted | one per open predicted failure; Remediation considers it |
| Orchestrator -> Remediation / Deployment / Reporting | work_order | the incident, deployment request or "make the due reports" |
| Remediation -> Orchestrator | decision | the reply to each work order: propose, wait or left for a human |
| Deployment -> Orchestrator | deploy_decision | accepted or refused, with the reasons |
| Remediation -> Reporting | fix_finished | written when an action ends |
| Orchestrator -> Reporting | incident_resolved | written when a run resolves an incident |
| Reporting -> sender | report_made / noted | the incident report it made, or why none yet |

A message only **informs** an agent. Nothing reads a message to approve, run or
skip an action: that still needs a person with the approver token (tested
with forged "approve" messages: nothing changed).

To keep the table small, a calm scheduled run stores **one** `run_summary`
message instead of its hand-overs, and rows older than 7 days are deleted
(from `agent_messages` only, once an hour). On the Orchestrator page, **Agent
conversation** shows one incident's messages in order.

### A2A, read-only

Protocol: **A2A specification v1.0.0**, with the official Python SDK
**a2a-sdk 1.4.1** (JSON-RPC, no streaming). Two agents publish an Agent Card,
each with one read-only skill:

| Agent | Card | Skill |
|---|---|---|
| Monitoring | `http://127.0.0.1:8000/a2a/monitoring/.well-known/agent-card.json` | `current-health`: Prometheus and node-exporter status, live CPU, memory, disk |
| Reporting | `http://127.0.0.1:8000/a2a/reporting/.well-known/agent-card.json` | `latest-incident-report`: title and summary of the newest incident report |

Every call (not the card) needs `Authorization: Bearer <A2A_TOKEN>`. It is on
the backend port, which is bound to 127.0.0.1, and nginx does not forward
`/a2a/`. There is no remediation, deployment or approval skill: a message
like "restart the demo app" gets a read-only answer and changes nothing.

Ask it from Python (with the backend's virtual environment):

```python
import asyncio, httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_message_text, new_text_message
from a2a.types import Role, SendMessageRequest

async def ask(agent, question, token):
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
        card = await A2ACardResolver(httpx_client=http,
            base_url=f"http://127.0.0.1:8000/a2a/{agent}").get_agent_card()
        client = await create_client(agent=card,
            client_config=ClientConfig(streaming=False, httpx_client=http))
        async for chunk in client.send_message(SendMessageRequest(
                message=new_text_message(question, role=Role.ROLE_USER))):
            print(get_message_text(chunk.message))

asyncio.run(ask("monitoring", "current health", "<your A2A_TOKEN>"))
```

## Adaptive learning (Phase 12)

The system learns from the **real, verified results** of past fixes and uses
them to **advise the approver**. It can only advise and rank. It can never
approve, run, skip or hide an action, lower a risk level, change a limit, edit
`playbooks.yml`, enable a disabled rule or add an action to the allowlist.
Every disruptive action still needs a person with the approver token.

> **Read this first: much of this history comes from tests with the
> SIMULATED FAULT on the demo app**, not from real problems. A SIMULATED FAULT
> that is stopped (by the button, or by itself after `FAULT_MAX_SECONDS`, 10
> minutes) also looks like a problem that "cleared by itself".

### What it learns from

Nothing is copied: every number is computed when asked, from the existing
`remediation_actions`, `incidents` and `predicted_incidents` tables.

- **Situation** = source (incident or predicted) / metric / severity /
  service. The service is the CMDB name, so demo-v1, demo-v2 and
  demo-v3-broken all count as `demo-app`.
- **Counted:** a `succeeded` action whose verification passed (a success)
  and a `failed` action whose verification failed (a failure).
- **Never counted:** dry runs, expired actions, results that are not known
  (for example "succeeded" with no passing verification) and read-only
  diagnostics. **Rejections are shown separately and never scored.**
- **"Came back"**: how often the same problem (source, metric, service)
  opened again within `LEARNING_RECURRENCE_MINUTES` (10) of a successful fix.
  Shown on its own and **not** mixed into the score.
- **"Watch first"**: of the closed incidents of this kind where no fix ran,
  how many there were and the median time they took to clear. Open incidents
  and incidents where a fix ran are left out.

### The method

```
score     = (successes + 1) / (tries + 2)          (a smoothed success rate)
95% range = score +/- 1.96 * sqrt(score * (1 - score) / (tries + 2)),  kept inside 0..1
```

No neural network. With fewer than `LEARNING_MIN_RESULTS` (5) verified
results there is no score: the dashboard says **"Not enough data yet"**. The
numbers are recalculated from the database each time a proposal is made, so a
new verified result is used by the very next proposal.

### How it changes decisions

1. Only when **several enabled** playbook rules match one problem. Then only
   disruptive actions are compared with disruptive actions, and the ranking
   is used only if **every** compared action has enough data. Otherwise the
   playbook order stays.
2. An action **riskier than the playbook's first choice** is never chosen.
3. Once an action has been proposed for an incident that choice is kept. If a
   person **rejected** it, no other disruptive action is proposed for the same
   incident (it is left for a human).
4. If incidents of this kind usually (more than half, with enough data)
   cleared without a fix, the proposal is **still made**, with the advice
   "Consider watching first".
5. Each piece of advice is stored in the new table **`learning_decisions`**
   (time, action id, the options with their counts and scores, the playbook's
   choice, the learned choice and the reason), so you can see later what the
   system knew at that moment.
6. The advice is added to the Remediation agent's messages, for information.

**If learning fails** (a database error, a bug), the playbook works exactly as
before and the advice says "Learning was unavailable". `LEARNING_ENABLED=false`
switches it off.

**In today's playbook, ranking never applies:** every problem has only one
enabled rule (`stop-runaway-container` is disabled). So learning only adds the
"What past results say" box and the watch-first advice.

### On the dashboard

- Each **pending approval** has a "What past results say" box: "restart_container
  worked X of Y times in this situation", the number of samples and the range
  (or "Not enough data yet"), rejections, "came back" and the watch-first advice.
- The **Remediation** tab has a **Learning** section: a table per situation, a
  chart of the score over time for each action (the shaded band is the 95%
  range), and whether learning changed any choice.
- `GET /api/learning` returns the same data.

### Real results (2026-12-26)

Checked by hand for **incident / container_cpu / critical / demo-app**,
action `restart_container`:

| | Successes | Failures | Rejected (not scored) | Expired (not counted) | Score | 95% range | Came back in 10 min |
|---|---|---|---|---|---|---|---|
| Before the Phase 12 live test | 8 | 0 | 4 | 3 | (8+1)/(8+2) = **0.9000** | 0.9 - 1.96 x sqrt(0.9 x 0.1 / 10) = **0.7141** to 1.0 | 3 of 8 |
| After it (action #61, approved by a person) | 9 | 0 | 4 | 3 | (9+1)/(9+2) = **0.9091** | **0.7392** to 1.0 | 3 of 9 |

The API gave exactly these numbers. Watch first for the same situation: 19 of
27 closed incidents cleared with no fix (median 10 s) before, 19 of 28 after.

**Replay of the real history** (`docker compose exec backend python -m
app.learning.replay`, read-only): every one of the **28** past proposals was
replayed in time order, using only what was known at that moment. Learning
would have changed **0** decisions (ranked 0, blocked 0); 6 proposals had
enough data for a score, and 6 would have carried the watch-first advice
(all on read-only diagnostics). The most rules that ever matched one problem
was 1, so the answer is honestly "no change".

**Be careful with these successes.** 3 of the 10 verified restarts (#52, #58
and #61) started when the CPU was already below the recovery level. In the
live test the SIMULATED FAULT stopped by itself after 10 minutes, about 5
minutes before the restart was approved; the restart was still "verified"
because the CPU was low afterwards. The verification checks the result, not
whether the fix caused it.

## Environments and central logs (Phase 13)

Phase 13 watches **three environments** and collects the apps' **own log
lines** in one place (Grafana Loki).

> **There is no cloud account and no cloud is used.** "aws-sim" and
> "azure-sim" are two small containers **on this computer**. Their CPU
> readings are real measurements of those containers; **only the cloud is
> simulated**. Everywhere they appear (dashboard, reports, logs, the app's own
> page) they are marked **SIMULATED**.

### The three environments

They are listed in [backend/environments.yml](backend/environments.yml):

| Environment | Label | What it really is | Containers | CMDB service | Port |
|---|---|---|---|---|---|
| `local` | **REAL** | This computer (Node Exporter) and the demo app | demo-v1, demo-v2, demo-v3-broken | docker-host, demo-app | 8088 |
| `aws-sim` | **SIMULATED** AWS-style cloud | A container on this computer | aws-sim | aws-sim-app | 8091 |
| `azure-sim` | **SIMULATED** Azure-style cloud | A container on this computer | azure-sim | azure-sim-app | 8092 |

If the file is missing or wrong, the built-in copy of the same three is used
and the error is shown on the Environments page.

**The two simulated clouds** reuse the demo app image (v1) with **the same
limits** as the demo app: `cpus: 0.5`, `mem_limit: 128m`, `pids_limit: 64`.
Each has its own port (bound to `127.0.0.1`) and its own SIMULATED FAULT
button: <http://localhost:8091> and <http://localhost:8092>. Their image is
built locally (`pull_policy: never`), so no new image is downloaded for them.

**Prometheus** scrapes them in their **own job, `cloud-sim`**, with the labels
`environment`, `provider` and `simulated="true"`. They are **not** in the job
`node`: the host numbers take an average or a maximum over that job, and
adding another machine there would mix the machines. A test checks that every
host query still reads only `job="node"` and that the host numbers are
exactly the same as before.

### They go through the same workflow

A problem on aws-sim goes through the same steps as one on the demo app:
monitoring -> prediction -> incident -> proposed restart -> **your approval**
(the approver token, unchanged) -> verification -> report. Every approval rule
is exactly as it was.

- **Restart: yes, after approval.** The containers carry the label
  `synagents.remediable=true`, like the demo app.
- **Deploy: never.** They are not deployable versions. The Deployment Agent
  wraps its Docker client so that start, stop and restart **refuse** any
  container that is simulated or not one of the demo versions (error
  `not_deployable`), even if the rest of the code asked for it.
- **Their own CMDB services** (`aws-sim-app`, `azure-sim-app`, and `loki`)
  were added at the end of `services.yml`. As before, a service is added only
  if its name is new, so your edits are never overwritten.
- **Separate numbers.** SLA uptime has its own measurement per environment;
  learning keys each situation by CMDB service, so a restart of aws-sim never
  counts for the demo app and the other way round.
- **One environment cannot block another.** Each environment's numbers come
  from separate queries; a cooldown or an open incident is per target. If an
  environment stops answering, its card shows **"No data"**, never 0.

### Central logs (Grafana Loki)

- **Loki `grafana/loki:3.7.11`**, one container, port `127.0.0.1:3100`, its data
  in the volume `loki-data`. Configuration: [monitoring/loki/loki.yml](monitoring/loki/loki.yml).
  **Retention: 7 days** (`retention_period: 168h`, the compactor deletes older
  lines). Usage reporting to Grafana Labs is switched off.
- **Who sends lines:** the demo app and the two simulated clouds send their
  **own** log lines (start, requests, fault started and stopped, high CPU,
  shutdown) with the labels `service`, `environment` and `level`.
- **If Loki is down**, the apps keep working: lines wait in a small queue
  (1,000 lines) and are dropped when it is full; the sender waits at most 2 s.
  At shutdown the app waits at most 3 s for its last work, then exits anyway.
  The backend's own workflow does not need Loki at all.
- **Never logged:** tokens, passwords and request headers. The app logs only the
  method, the path **without** its query string and the status code; text
  that looks like a password, token or `Authorization` value is replaced by
  `[REDACTED]`.
- **Log text is untrusted.** Control characters are removed and each line is cut
  to 500 characters. The dashboard shows it as plain text (never as HTML).
  Log lines are only evidence: nothing reads them to start, approve or
  change an action.
- **Evidence for each incident:** about 10 s after an incident opens, the backend
  saves the lines of that environment and service from the **5 minutes before
  it opened** (at most 100, in the new table `incident_log_evidence`), with a
  count by level. If Loki is down it tries again for 30 minutes, then stores
  the error. The saved evidence is never overwritten. The incident report
  shows the count ("Log lines in the 5 minutes before: 4 (1 warning, 3 info)")
  or **"No log lines found"**.
- **Grafana** has Loki as a data source (`Loki`), so you can also explore the
  lines there.

### On the dashboard

- **Environments** tab: one card per environment with a **REAL** or
  **SIMULATED** label, its status (up, down or no data), services, CPU, open
  incidents and uptime, a link to its fault button, and whether Loki is ready.
- The incident list and the Remediation lists have an **Environment** column
  and filter.
- **Logs** tab: filters for environment, service, level and time; each incident
  has a **Logs** link that opens the lines saved for it.

### Adding a real cloud VM later (NOT TESTED)

**This was not built or tested.** It is a description of how it could be
done. Never open port 9100 to the internet: Node Exporter has no login, and
anyone who can reach it can read details of the machine.

1. On the VM, run Node Exporter so that it listens **only on a private
   address**, for example `--web.listen-address=10.8.0.2:9100`, the VPN's
   address. The cloud firewall (security group / network security group)
   keeps 9100 **closed** to the internet.
2. Connect this computer to the VM over a **private connection**: a VPN such
   as WireGuard, or an SSH tunnel
   (`ssh -N -L 127.0.0.1:19100:127.0.0.1:9100 user@vm`).
3. Add a **separate Prometheus job** (never the job `node`) with the labels
   `environment` and `provider`, for example:

   ```yaml
   - job_name: cloud-vm
     static_configs:
       - targets: ["10.8.0.2:9100"]
         labels: {environment: "aws-vm", provider: "aws"}
   ```
4. Add the environment to `environments.yml` with `simulated: false`, and a
   CMDB service for it. The dashboard code would also need the host queries
   for that job; this is the part that has not been written.

### Part A: a fix that was not needed is not counted

Found in Phase 12: some restarts were counted as successes although the CPU
was **already below its recovery level before the restart**.

- **Just before an approved disruptive action runs**, the metric is read again.
  If it has already recovered, the action is **not run** and gets the new
  status **`not_needed`** ("Not needed: container_cpu on ... was 4.6, already
  below 70, just before the action. Nothing was run."). If the reading fails,
  it runs exactly as before. A new status was needed: none of the old ones
  means "approved, but nothing was run" (`succeeded` would count as a fix,
  `failed` as a failure, `rejected` as a person's decision).
- **In the learning score**, these and the older restarts that started below the
  recovery level are shown separately as **"already recovered before the fix"**
  and not counted. Stored history was not changed: this is worked out when
  the numbers are read.

Real numbers (incident / container_cpu / critical / demo-app, restart_container):

| | Counted | Successes | Score | 95% range | Already recovered before the fix |
|---|---|---|---|---|---|
| Before Part A | 9 | 9 | 0.9091 | 0.7392 to 1.0 | (not shown) |
| After Part A | 7 | 7 | (7+1)/(7+2) = **0.8889** | **0.6836** to 1.0 | **2** (#52, #61) |

(#58 was a predicted container_cpu warning: 1 of 1 became 0 of 0, with 1
already recovered.)

### Real results (2026-12-26)

The live test on aws-sim, with the fault **still running** when you approved:

| Time (UTC) | What happened |
|---|---|
| 06:34:12 | SIMULATED FAULT started on aws-sim |
| 06:34:21 | Incident **#147** opened: container_cpu, critical, synagents-aws-sim, environment aws-sim, service aws-sim-app |
| 06:34:26 | Restart **#62** proposed |
| 06:37:50 | Approved by a person. CPU just before: **100.0%** (the fault was still running, so it was run) |
| 06:37:51 | Restarted |
| 06:38:21 | **Verified**: running, started again, container_cpu **4.6** (below 70) |

- **local and azure-sim were not affected**: no incident or action on them; their
  containers were not restarted (restart count 0, the same start time); CPU
  during the fault: local 5.4%, azure-sim 4.9%.
- **Evidence for #147**: 4 lines (3 info, 1 warning) from 06:29:21 to 06:34:21,
  including `SIMULATED FAULT started: CPU load for up to 600s` and
  `POST /fault/start 200`.
- **Memory** (`docker stats --no-stream`, the whole stack): 690.90 MiB before,
  791.20 MiB after (+100.30 MiB: Loki +60.37, aws-sim +19.14, azure-sim +30.84).

See [TEST_REPORT.md](TEST_REPORT.md) for every result.

## Database tables

Created automatically by the backend the first time it connects (SQLAlchemy
`create_all`), so there is no SQL to run. The data lives in the Docker volume
`postgres-data` and survives restarts. Alembic migrations were not used: new
tables are created automatically. Phase 4 added one column to an existing
table (`incidents.target`); `Database.ensure_schema` adds it with one
`ALTER TABLE` when it finds a Phase 3 database, so nothing has to be reset.

| Table | Columns |
|---|---|
| `metrics_snapshots` | timestamp, cpu, memory, disk (percent), network (bytes/s received + sent), load (1-minute average) |
| `incidents` | id, severity (`warning`/`critical`), metric, **target** (container name for `container_cpu`, else NULL; Phase 4), value, threshold, status (`open`/`resolved`), opened_at, resolved_at |
| `predictions` | id, created_at, run_id, metric, risk (0-100), predicted_time_to_failure (seconds), model_version, driver, reason. **One row per metric per run** |
| `predicted_incidents` | id, metric, severity, risk, reason, predicted_time_to_failure, model_version, status (`open`/`resolved`), opened_at, resolved_at |
| `agent_actions` | id, agent_name, action, details (JSON), status (`completed`/`failed`; `not_implemented` was used by stubs until Phase 6), created_at |
| `events` | id, created_at, run_id, level, source, message, details (JSON). Since Phase 4 also one row per remediation status change (`source = remediate`), and since Phase 5 per deployment status change or blocked request (`source = deploy`) |
| `deployments` (Phase 5) | id, app, kind (`deploy`/`rollback`), from_version, to_version, status, requested_by, reason, approver, decision_note, prechecks (JSON), health_results (JSON, one entry per health check), metrics (JSON), rollback_reason, error, incident_id, requested_at, expires_at, decided_at, deploy_started_at, verify_started_at, rollback_started_at, finished_at. A partial unique index allows **one active deployment per app**. Rows are never deleted |
| `remediation_actions` (Phase 4) | id, source (`incident`/`predicted`), incident_id, metric, playbook_id, action, target, read_only, reason, risk, expected_effect, attempt, recover_below, dry_run, status, approver, decision_note, proposed_at, expires_at, decided_at, started_at, executed_at, finished_at, metrics_before, metrics_after (JSON), result (JSON), verification (JSON), error. **Rows are never deleted: this is the audit trail** |
| `reports` (Phase 6) | id, **type** (`incident`/`daily`/`custom`), period_start, period_end, timezone, incident_id, trigger (`incident_resolved`/`schedule`/`manual`), requested_by, **status** (`generating`/`ready`/`failed`), title, **summary**, **data** (JSON: every section, the series for the charts, the recommendations), dedup_key (**UNIQUE**: prevents duplicates), **created_at**, finished_at, **error** |
| `services` (Phase 9) | id, name (**UNIQUE**), maps_to, **type**, owner, importance, depends_on (JSON list of names), uptime_target_percent, fix_target_critical_minutes, fix_target_warning_minutes, notes, created_at, updated_at, updated_by. Added from `services.yml` only when the name is new; rows are edited, never deleted. A new table: no existing table was changed |
| `resource_samples` (Phase 10) | id, taken_at, service (CMDB name), container, cpu_cores, memory_bytes (without file cache), cpu_limit_cores, memory_limit_bytes (NULL = no limit set). One row per running container per minute; a stopped container has no row. Rows older than 7 days are deleted from **this table only**. A new table: no existing table was changed |
| `agent_messages` (Phase 11) | id, message_id (**UNIQUE**), created_at, run_id, conversation_id (`incident:12`, `predicted:4`, `run:<id>` ...), sender, receiver, type, text (short), data (JSON: what the receiver reads), reply_to (the message_id it answers). A calm scheduled run stores one `run_summary`. Rows older than 7 days are deleted from **this table only**. A new table: no existing table was changed |
| `learning_decisions` (Phase 12) | id, created_at, action_id, situation, options (JSON: each rule with its counts, score and range), playbook_choice, learned_choice, changed, used_learning, watch_first (JSON), reason (plain English), min_results. One row per proposal: what the system knew at that moment. Never deleted. A new table: no existing table was changed |
| `incident_log_evidence` (Phase 13) | id, incident_id (**UNIQUE**), fetched_at, window_start, window_end (the 5 minutes before the incident opened), environment, service, query (the LogQL used), lines (JSON, at most 100, each cut to 500 characters), counts (JSON, per level), total, truncated, error. Saved once per incident and never overwritten. A new table: no existing table was changed. `remediation_actions.status` can now also be `not_needed` (Part A) |
| `checkpoints`, `checkpoint_writes`, `checkpoint_blobs`, `checkpoint_migrations` | Created by LangGraph's PostgreSQL checkpointer: the saved state of each paused approval workflow (remediation and deployment) |

A missing reading is stored as `NULL`, never as 0. No snapshot is written when
monitoring failed, and no prediction row either.

**`incidents` and `predicted_incidents` are deliberately separate tables.** An
incident is a limit that really was crossed. A predicted incident is a forecast
that may never come true. Keeping them in one table would make it easy to show
a guess as a fact; the dashboard shows them on different pages.

**`predictions` grows quickly**: five rows per run, which at the default
15-second interval is about 29,000 rows a day (plus 5,800 per running demo version). Nothing breaks, but to trim it:

```powershell
docker compose exec postgres psql -U synagents -d synagents -c "DELETE FROM predictions WHERE created_at < now() - interval '7 days';"
```

## Setup

You need **Docker Desktop** (Windows 10/11, with the WSL 2 option), started
and showing "Engine running". Nothing else: Python and Node.js run inside the
containers. (They are only needed to run the unit tests, see [Tests](#tests).)

The commands are for Windows PowerShell, run in the project folder.

**1. Settings**

```powershell
copy .env.example .env
```

Every port, password and interval is in this one file. The defaults work;
change a port only if it is taken (see [Ports](#ports)). Set `APPROVER_TOKEN`
as shown in the [Quick start](#quick-start-windows-docker-desktop): without
it, proposals and deployment requests can be seen but not approved.

**2. Start everything**

```powershell
docker compose up -d --build
docker compose ps
```

This builds the backend, the dashboard and the three demo-app versions, and
starts all of them. After 1-2 minutes every service should be `running`, and
`postgres`, `prometheus`, `backend` and `frontend` `healthy`.

`up` starts **all three** demo-app versions, but only one may be live. Within
about 10 seconds the backend stops the ones no deployment made live (on a new
install it keeps **v1**) and writes why in the event log.

**3. Check**

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo-check.ps1
```

It checks Docker, every container, every address, the orchestrator, the demo
app, anything that would block a deployment, and the safety rules. It ends
with `READY FOR THE DEMO` (exit code 0) or the list of what failed, each with
the command that fixes it.

**4. Open**

| Page | Address (default ports) |
|---|---|
| Dashboard | <http://localhost:5173> |
| demo-app v1 (SIMULATED FAULT button) | <http://localhost:8088> |
| demo-app v2 / v3-broken, while deployed | <http://localhost:8089> / <http://localhost:8090> |
| API documentation | <http://localhost:8000/docs> |
| Prometheus (targets) | <http://localhost:9090/targets> |
| Grafana | <http://localhost:3000>, login `admin` / `admin`, folder **SynAgents** |

**5. Train the predictive model** (after about an hour of running)

The model needs history, so there is nothing to train on at first: the
Predictions page says so, and the thresholds and trend line work meanwhile.
After an hour, press **Retrain model** on the Predictions page. See
[Training the model](#training-the-model).

**Changed a setting in `.env`?** `docker compose up -d` applies it (it
re-creates only the containers whose settings changed).

**Stop:** `docker compose down`. This keeps all stored data (the volumes).
**Start again:** `docker compose up -d`.

### Ports

All ports are set in `.env` and bound to `127.0.0.1`, so other computers
cannot reach them.

| Setting | Default | Service |
|---|---|---|
| `FRONTEND_PORT` | 5173 | Dashboard (nginx in the `frontend` container; it also forwards `/api/` to the backend) |
| `BACKEND_PORT` | 8000 | FastAPI backend and orchestrator |
| `PROMETHEUS_PORT` | 9090 | Prometheus |
| `GRAFANA_PORT` | 3000 | Grafana |
| `POSTGRES_PORT` | 5432 | PostgreSQL |
| `NODE_EXPORTER_PORT` | 9100 | Node Exporter (host network, so it is a port of the Docker VM) |
| `DEMO_APP_PORT` | 8088 | demo-app v1 |
| `DEMO_V2_PORT` / `DEMO_V3_PORT` | 8089 / 8090 | demo-app v2 and v3-broken |
| `AWS_SIM_PORT` / `AZURE_SIM_PORT` | 8091 / 8092 | The SIMULATED clouds aws-sim and azure-sim (Phase 13) |
| `LOKI_PORT` | 3100 | Grafana Loki (Phase 13) |
| *(none)* | 2375 | socket-proxy: **not published**; only the backend reaches it, on a private network |

### Running a second copy

To run another copy next to the first (for example a clean test), clone it
into another folder, `copy .env.example .env` there, and change in that
`.env`: `COMPOSE_PROJECT_NAME` (e.g. `synagentstest`), **every** port above,
and `MONITORING_SUBNET` / `MONITORING_GATEWAY` (e.g. `172.29.0.0/24` /
`172.29.0.1`). The project name becomes the prefix of every container, image
and volume, so the two copies share nothing. Set it in `.env`, not with
`docker compose -p`, because the backend reads it from `.env` too. It must
not contain the words postgres, prometheus, grafana, backend, orchestrator,
socket-proxy or node-exporter, which the remediation safety rules protect.

### Reset

**Clear the demo data only** (before a demo, or after a rehearsal):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo-reset.ps1 -Preview   # shows what would go, deletes nothing
powershell -ExecutionPolicy Bypass -File scripts\demo-reset.ps1            # asks you to type RESET first
```

It deletes only the rows the demo creates: incidents on the demo-app
containers (and deployment incidents), their remediation actions,
deployments, the events and reports about them, and their paused LangGraph
workflows. It also stops v2 and v3-broken, starts v1, and empties
`demo/scratch`. It **keeps** the measured metrics, host incidents, risk
scores, the trained model, and the Prometheus and Grafana data. It stops the
backend during the delete and always starts it again.

**Delete everything** (rarely needed): `docker compose down --volumes`
deletes **all** stored data, including Prometheus and Grafana. The tables are
re-created on the next start. Only do this if you changed `POSTGRES_USER`,
`POSTGRES_PASSWORD` or `POSTGRES_DB` after the first start, because Postgres
reads them only when it creates a new volume.

The trained model lives outside the database, in `backend/models/`. Deleting
that file means there is no model until the next training run; nothing else
breaks.

## Phase 4 demo: incident -> approval -> restart -> recovery

For Windows 10/11 with Docker Desktop, in PowerShell from the project folder.
Allow about 5 minutes.

**1. Set an approver token** (once), as in the
[Quick start](#quick-start-windows-docker-desktop).

**2. Start everything**, as in [Setup](#setup). v1 is the live version after
the start (or deploy it from the **Deployments** tab). Open
<http://localhost:9090/targets>: `node`, `prometheus` and the
`synagents-demo-v1` entry of `containers` should be **UP**.

**3. Cause the SIMULATED FAULT.** Open <http://localhost:8088> and press
**SIMULATED FAULT: start CPU load**. (Or: `Invoke-RestMethod -Method Post http://localhost:8088/fault/start`.)
The load is real but fenced in: the container may use half a CPU core.

**4. Watch it happen** on the dashboard, **Remediation** tab:

| After | What you see |
|---|---|
| ~15-30 s | Orchestrator tab: an incident `container_cpu (synagents-demo-v1)`, critical |
| one run later | Remediation tab: **Pending approvals** shows `restart_container on synagents-demo-v1`, the reason, risk *medium*, the expected effect and a 15-minute countdown. The agent graph shows "1 awaiting approval" under Remediation |
| | Nothing has been restarted. Monitoring runs carry on every 15 s |

**5. Approve.** Press **Approve**, enter your name and the token, confirm.
The status goes `approved -> running`; the demo-app restarts (its page reloads
with "normal"), and about 30 s later the row becomes **succeeded** with
*Before ~100%* and *After a few %*, and the incident is **resolved**.

**Variations worth showing:**

- **Reject** instead: the row becomes `rejected`, nothing restarts, and the
  incident appears under "Left for a human". Stop the fault by hand on the
  demo-app page.
- **Failed verification**: start the fault, approve, then press the fault
  button again straight after the restart. Verification sees the CPU still
  high: `failed`, incident open. After the cooldown a second attempt is
  proposed; if that fails too it is **ESCALATED** and the agent stops.
- **Survives a restart**: with a proposal pending, run
  `docker compose restart backend`. The proposal is still there, and Approve resumes the
  same paused workflow from PostgreSQL.
- **Dry run**: set `REMEDIATION_DRY_RUN=true`, run `docker compose up -d backend`. Proposals
  and rows say DRY RUN, Approve shows what would happen, nothing restarts,
  and the row ends as `dry_run`.
- **Docker unavailable**: `docker compose stop socket-proxy`. The agent says
  "Docker is unavailable ... nothing is proposed"; an approved action fails
  with "Cannot reach Docker".
- **Check the proxy for yourself**: section 8 of
  [scripts/demo-check.ps1](scripts/demo-check.ps1) asks the proxy, from
  inside the backend container, to create a container: it answers **403**,
  because the proxy refuses anything that is not on its list.

The fault also stops by itself after 10 minutes.

## Phase 5 demo: deploy -> verify -> automatic rollback

For Windows 10/11 with Docker Desktop, in PowerShell from the project folder.
Allow about 10 minutes. Needs `APPROVER_TOKEN` in `.env` (step 1 of the
[Phase 4 demo](#phase-4-demo-incident---approval---restart---recovery)).

**1. Start everything** as in [Setup](#setup) (since Phase 7 this also
builds the three versions and creates their containers), and open the
**Deployments** tab. Enter your name and the token once; the tab remembers
them until it is closed. Upgrading from Phase 6? Run
`docker compose up -d --build --remove-orphans` once, which also removes
Phase 4's `synagents-demo-app` container.

**2. The live version: v1.** On a new install v1 is live after the start.
(To show a first deployment, deploy v1 after a
[demo reset](#reset) has stopped it, or go straight to step 3.) Pick **v1**, press
**Request deployment**. The pre-checks pass, the timeline shows *Requested*
and a countdown. Press **Approve**. Within about 30 s the timeline goes
*Deploying -> Verifying* (five health checks appear as PASS) -> **Succeeded**.
<http://localhost:8088> shows the demo app, version v1.

**3. A healthy update: v2.** Pick **v2**, request, approve. While it verifies,
both <http://localhost:8088> (v1) and <http://localhost:8089> (v2) answer:
the old version keeps running until the new one passes. Then v1 is stopped,
"Current version" says **v2**, and "Previous version" says v1.

**4. A broken update: v3-broken (SIMULATED FAULT).** Pick **v3-broken**
(badge "SIMULATED FAULT"), request, approve. The timeline shows *Verifying*,
the first health check **FAIL** (`HTTP 503 ... SIMULATED FAULT`), then
*Rolling back*, v2's own health checks **PASS**, and the end status
**rolled_back**. v2 never stopped serving. History shows
"v3-broken: failed check 1 · v2 after rollback: 5/5 passed".

**5. Manual rollback.** Press **Roll back to v1** under "Current version",
then approve it. It is verified like any deployment.

**Variations worth showing:**

- **Blocked pre-checks**: request the live version again ("already the live
  version"), or run [scripts/demo-load.ps1](scripts/demo-load.ps1) first so the
  risk score rises above 60 or a critical incident opens: the request is refused
  and every reason is listed. Nothing is saved as a request.
- **Reject** and **expiry**: reject a request, or leave one for 15 minutes:
  `rejected` / `expired`, nothing started.
- **Double click**: approve the same request twice (e.g. from two browser
  tabs): the second answers `not_pending`, it deploys once.
- **Backend restart during verification**: approve v2, and while the timeline
  says *Verifying*, run `docker compose restart backend`. Within 10 s
  it rolls back, with the reason "The backend stopped while this deployment
  was in progress ...".
- **Failed rollback** is hard to cause by hand on purpose (the previous
  version would have to break during the few seconds of the rollback), so it
  is shown by the test `test_failed_rollback_opens_a_critical_incident`: the
  deployment ends as `failed` and a critical incident `deployment` opens.
- **Docker unavailable**: `docker compose stop socket-proxy`, then request a
  deployment: refused with "Cannot reach Docker through the socket proxy". `docker compose start socket-proxy` to fix.
- **Check it for yourself**:
  `docker ps --filter label=synagents.deployable=true` shows exactly one
  version running, and
  `curl.exe http://localhost:8090/health` (while v3 runs) answers 503.

## Phase 6 demo: incident -> report -> PDF

For Windows 10/11 with Docker Desktop, in PowerShell from the project folder.
Allow about 10 minutes.

**1. (Nothing to install:** `reportlab` and `tzdata` are in the backend
image.)

**2. Choose the time zone** (optional) in `.env`, e.g. `REPORT_TIMEZONE=Asia/Kolkata`.
Leave the other `REPORT_*` settings as they are.

**3. Start everything** as usual: `docker compose up -d`. Open
http://localhost:5173 and the **Reports** tab.
On the first start the agent already makes an incident report for each
incident resolved in the last 24 hours, and yesterday's daily summary.

**4. Make an incident happen**, as in the earlier demos:

```powershell
.\scripts\demo-load.ps1 -Seconds 120      # SIMULATED LOAD; the readings are real
```

About a minute after the load ends the incident resolves, and within a minute
an **incident report** appears in the list by itself (trigger "Incident
resolved"). Click **View**: the timeline shows detection with the real value,
any prediction before it, and recovery.

**5. Generate a daily summary** for today with the form: it is marked
**PARTIAL**, because the day is not over. Then a **custom range** of the last
hour.

**6. Show duplicate prevention:** generate yesterday's daily summary twice. The
second time says "already exists, so it was not made again", and no new row
appears.

**7. Download** the PDF (tables, CPU/memory chart, remediation and deployment
bar charts, recommendations with their evidence) and the CSV (opens in Excel).

**8. Show that numbers are real:** compare the CSV with SQL, e.g. for 21 December:

```powershell
docker compose exec postgres psql -U synagents -d synagents -c "SELECT count(*), round(avg(cpu)::numeric,2), max(cpu) FROM metrics_snapshots WHERE timestamp >= '2026-12-21' AND timestamp < '2026-12-22';"
```

(Use the period's UTC start and end if `REPORT_TIMEZONE` is not UTC: the
report's `period_start` and `period_end` are in the list.) Measured on the
development machine: 393 readings, average 28.41%, peak 99.77%, the same as the
report.

**9. Show that a failure stops nothing:** `docker compose stop postgres`. The
Reports page shows "database unreachable" (503) and makes nothing up; the
monitor page keeps showing live metrics. `docker compose start postgres` and it
recovers. Do **not** use `docker compose down -v`, which deletes the data.

## How the prediction works, in simple words

The agent answers three questions on every cycle. Each one produces a score
from 0 to 100, and **the worst score wins** - one real alarm is never diluted
by two calm signals.

### 1. "How close is it to the limit?" (proximity)

Plain arithmetic: `100 x value / critical limit`, capped at 100. Disk at 45%
against a 90% limit scores 50. Network and load have no fixed limit, so they
get no proximity score.

### 2. "Where is it heading?" (trend)

The agent draws the **straight line that fits the recent readings best** - the
same calculation as scikit-learn's `LinearRegression`, done with numpy so the
maths stays visible ([forecast.py](backend/app/ml/forecast.py)). From that line
it reads two things:

- the **slope**: how fast the metric changes, per minute;
- **R squared**: how well a straight line actually describes the readings, from
  0 (useless) to 1 (perfect).

Where the line crosses the limit is the predicted time to failure - "disk full
in about 3 hours". The closer that crossing, the higher the urgency score: 100
if the limit is already crossed, sliding down to 0 at 24 hours away.

**A forecast is refused when it would be a guess.** If R squared is below 0.3
the readings are too scattered for the line to mean anything, so no arrival
time is reported at all. The same applies to a metric that is flat or falling,
and to a crossing more than a week away.

**Containers get the same trend check, tuned for speed.** For every running demo
version the agent also fits a line to the last **5 minutes** of the container's
own CPU (Prometheus already has that history, so nothing extra is stored). A
line through 5 minutes should not be stretched over a day, so here the urgency
reaches 0 at **30 minutes** away instead of 24 hours. A risk of 70 therefore
means "at the limit within about 9 minutes". A predicted failure on a container
opens only when the trend itself is heading for the limit: a container that
sits steadily at 65% is not restarted for nothing.

### 3. "Is this unusual for this machine?" (anomaly detection)

This is the machine-learning part: a scikit-learn **IsolationForest**, trained
on this machine's own stored history.

An IsolationForest works by repeatedly splitting the data at random. A point
that is easy to cut off from the rest - that needs only a few splits to isolate
- is unusual. A point buried in the crowd is normal. No labels are needed,
which suits a machine that is mostly healthy.

It reads **20 numbers** per reading. For each of the five metrics (CPU, memory,
disk, network, load):

| Feature | What it answers |
|---|---|
| value | What is it now? |
| rolling mean | What is normal for the last 10 readings? |
| rolling standard deviation | Is it steady, or jumping about? |
| rate of change per minute | Is it climbing or falling? |

A single reading says little; the same reading next to its recent behaviour
says a lot. This is also why the forest can notice a *combination* that is
unusual even when no single metric is over its limit.

Two rules keep these numbers honest ([features.py](backend/app/ml/features.py)):

- **A missing reading stays missing.** It is never replaced by 0 or by the
  previous value, which would invent data. Rows with a missing number are
  dropped and counted.
- **No average reaches across a gap.** The orchestrator is not always running,
  so two stored rows can be hours apart. A "rate of change" across an eight-hour
  gap is meaningless, so a gap starts a fresh series. This costs 9 warm-up rows
  each time, which is reported.

A metric missing from more than half the rows is dropped from the model
entirely rather than throwing away every row that lacks it.

### Putting it together

Each metric's risk is the worst of its three scores. The overall risk is the
worst metric, considered alongside the anomaly score for the whole system.
Every score comes with a sentence in plain English saying which signal caused
it, and all of it is on the Predictions page.

A metric that cannot be scored at all - no limit to compare against and not
enough history for an average - shows **"not scored"**, never a 0. A 0 would
read as "no risk", when the truth is "we do not know yet".

### When a predicted failure is opened

A risk of **70** opens a predicted incident; it closes only when the risk falls
below **50**. Two different numbers stop a score hovering near the line from
flapping.

On top of that, **three runs in a row must agree** before one opens or closes -
the same idea as Prometheus's `for:` clause. This was added after watching the
real thing: a single reading can sit several standard deviations from its
recent average for a second or two, and without the delay that opened and
closed **seventeen** predicted failures in five minutes. One odd reading is not
a prediction; a run of them is.

## Training the model

```powershell
# From the dashboard: the "Retrain model" button on the Predictions page.
# Or directly:
curl.exe -X POST http://localhost:8000/api/predict/train
```

The model also retrains **automatically every 6 hours**, and once about 30
seconds after the backend starts.

What happens, in order ([trainer.py](backend/app/ml/trainer.py)):

1. Read every stored snapshot.
2. Turn them into the 20 features above.
3. **Refuse if there is too little data** (see below).
4. **Split by time**, not at random: the older 70% trains, the newest 30% is
   kept back to measure. A random split would let the model see the future,
   because readings a few seconds apart are nearly identical, and the score
   would look far better than the model really is.
5. Fit a `StandardScaler` (the features range from percentages to network bytes
   per second) and the `IsolationForest`.
6. Measure it against the incidents that really happened.
7. Refit on all the data and save it with joblib, together with its version,
   timestamp, sample counts and scores, so a model can never be shown with
   someone else's accuracy figures.

### When it refuses

Training is refused unless there are **at least 50 usable readings covering at
least 60 minutes** (both configurable). The refusal is an ordinary answer, not
a crash: HTTP 422, with the real numbers.

```json
{
  "error": {
    "code": "not_enough_training_data",
    "message": "The usable snapshots only cover 5 minutes, but at least 60 minutes are needed to learn what normal looks like.",
    "hint": "Leave the orchestrator running for about 55 more minutes, then train again.",
    "usable_rows": 22,
    "span_minutes": 4.9,
    "required_rows": 50,
    "required_minutes": 60
  }
}
```

It also refuses, with `no_variation_in_training_data`, when every feature is
identical in every reading. That was found by testing: with a perfectly flat
baseline the forest missed a 95% CPU spike completely, because there was no
variation to split on. Saving such a model would look like a working detector,
so it is not saved at all.

### How accuracy is measured

Precision, recall and F1 come from the held-back newest 30%, compared with the
incidents that really happened. Each held-back reading is labelled:

| Label | Meaning |
|---|---|
| **failure coming** | taken within 10 minutes *before* a real incident opened - this is what the agent is supposed to catch |
| **left out** | taken while an incident was *already open*. The failure has happened; there is nothing left to predict, so these count neither for nor against |
| **calm** | everything else |

Leaving out the already-failed readings matters on real data. One incident here
stayed open for eight hours, because the laptop slept and there were no
readings to resolve it with. Counting all eight hours as "should have been
flagged" dragged recall to 0.046 and measured the wrong thing entirely.

**When nothing can be measured, nothing is reported.** If no incident began
during the test period, the result is `"evaluation": null` with an explanation,
not a 0 and not a 100:

> Not measured: no incident began during the test period, so there was no
> run-up to a failure for the model to catch. Precision and recall are
> undefined here, and reporting them as 0 or 100 would be misleading.

## Limitations: read this before quoting the accuracy

These are measured results from this project running on a real laptop, not
estimates. They are here because a project review should see them.

**On 10 hours of real history from one machine, with three real CPU incidents,
the anomaly detector scored precision 0.50 and recall 0.03.** That is poor, and
the reasons are worth understanding:

1. **The failures had almost no run-up.** The incidents were created by the
   demo load script, which switches a load on instantly. In the 10 minutes
   before each one, CPU averaged 13.6% against 4.2% when calm - a weak hint,
   but nothing like a gradual slide. **A model cannot predict an event that has
   no precursor in the data.** Real failures - a disk slowly filling, a memory
   leak - do have one, and that is what the trend line catches.
2. **The model learned that high CPU is normal here.** The load tests make up
   about 10% of the stored history, and `contamination` is set to 0.05, so the
   forest can only call the most unusual 5% of readings unusual. Something that
   happens 10% of the time is, to this model, simply what this machine does. It
   flagged only 4% of readings taken *during* a 97% CPU failure. The cure is a
   longer baseline of ordinary behaviour, which is the same "needs more data"
   story as everywhere else here.
3. **The thresholds and trends did the real work.** Every real incident in
   testing was caught - by proximity and the trend line, not by the forest. The
   anomaly score adds the ability to spot odd *combinations*; it is not the part
   that catches a metric marching towards its limit.

Other limits to be aware of:

- **`contamination = 0.05` is an assumption, not a measurement.** It is the
  share of readings the forest is told to treat as unusual. It is reported with
  the model so that it is visible as a choice.
- **The scores describe the method, not the exact saved file.** They are
  measured on a held-out split; the shipped model is then refitted on all the
  data. This is standard practice, and it is stated wherever the scores appear.
- **One machine, short history.** Everything here is learned from a single
  Docker VM over hours, not from a fleet over months.
- **A 10-minute lead window** is what "predicted" means in the evaluation.
  Nothing claims to see further than the trend line allows.
- **The trend is a straight line.** Real metrics bend; a straight line is a fair
  approximation over 30 minutes and an increasingly poor one beyond that, which
  is why crossings over a week away are not reported.
- **Not a security or root-cause tool.** It says something looks unusual or is
  heading for a limit. It does not say why.

## Early-warning track record

The model card scores the **Isolation Forest alone** on held-back readings
(now headed "Anomaly model accuracy (Isolation Forest)"). The track record asks
a different question: **did the warnings the system really stored come true?**
It judges the **complete warning system** (limits, trend lines, the anomaly
model and the rules that open a predicted failure), not the ML model alone.
It is read-only (`GET /api/predictions/track-record`,
[ml/track_record.py](backend/app/ml/track_record.py)) and changes no model,
threshold, window or approval rule.

**Matching.** The reports' rule and 60-minute window
(`REPORT_PREDICTION_WINDOW_MINUTES`), made stricter. Warnings are taken oldest
first. Each one claims the earliest incident on the **same metric and target**
that opened **after** it (not at the same moment) and at most 60 minutes later,
and that no earlier warning has claimed. One warning claims at most one
incident, and one incident is claimed by at most one warning.

**Each warning is in exactly one group:**

| Group | Meaning | In precision? |
|---|---|---|
| correct | a real incident followed (claimed as above) | yes, on top |
| false alarm | no incident followed and no fix ran before one. Includes warnings on **load** and **network**, which have no incident limit, and **repeat warnings** whose incident an earlier warning already claimed (counted apart) | yes, below |
| acted on early | a real fix (not read-only, really ran) ran after the warning and before **any** incident on that metric and target. Shown apart and **never counted as correct**: nobody can know what would have happened | no |
| too recent to judge | no incident yet and the 60 minutes have not ended | no |

An incident on a metric with a limit and no matched warning is **missed**.
Incidents that opened before the Predictive Agent stored its first forecast
for that metric are shown as "before forecasting began" and not judged.
Precision = correct / (correct + false alarms); recall = incidents warned /
(warned + missed); median warning time over the correct warnings. With nothing
to divide by the card says **Not measured**, never 0% or 100%. Host metrics
and demo containers are shown separately; every container result is from a
**SIMULATED FAULT** test and is labelled SIMULATED.

**Real result, 2026-12-26 15:30 UTC** (56 stored warnings, 55 incidents):

| | Host metrics | Demo containers (SIMULATED) |
|---|---|---|
| Warnings | 51 (cpu 16, load 19, memory 7, network 9) | 5 (container_cpu) |
| Correct | 5 (all cpu) | 4 |
| False alarm | 46 (28 on load/network, 4 repeats) | 1 (a repeat) |
| Acted on early / too recent | 0 / 0 | 0 / 0 |
| Incidents warned / missed / before forecasting | 5 / 12 / 1 | 4 / 19 / 15 |
| **Precision** | **10% (5 of 51)** | **80% (4 of 5)** |
| **Recall** | **29% (5 of 17)** | **17% (4 of 23)** |
| Median warning time | 13 min 42 s | 3 min 48 s |

What this does **not** prove: the container numbers come from 5 warnings in
SIMULATED faults, far too few to generalise; one of the 4 "correct" (warning
#55) was followed by incident #149 from a *different* fault test started 5
minutes later on the same container, which the rule cannot tell apart; most
container incidents are fast faults that give no run-up, so the low recall is
expected; host incidents may include SIMULATED LOAD runs that are not
recorded as such; and none of this measures the Isolation Forest, whose own
score is still **0% precision, 0% recall** (model v45: 25 flagged, 0 correct,
25 false alarms, 7 missed, 1,510 held-back readings).

![Early-warning track record](docs/screenshots/23-early-warning-track-record.png)

## Using the Predictions page

- **Risk right now**: the overall score, then one gauge per metric. Each gauge
  shows the number, a word (Normal / Elevated / High) and the sentence
  explaining it - never colour alone. Metrics that cannot be scored yet say
  "not scored".
- **Where each metric is heading**: measured history as a solid line, the fitted
  trend projected forward as a **dotted** line, the critical limit as a red
  dashed line, and a vertical marker at "now" so the projection cannot be
  mistaken for data. The caption gives the slope, R squared and the predicted
  arrival time. A checkbox swaps every chart for a table of the same numbers.
- **Predicted failures**: forecasts only, in their own table, with the model
  version that produced each one.
- **The model and the warning record**: on the left the model card: version,
  when it was trained, how many readings it learned from, its score under
  **Anomaly model accuracy (Isolation Forest)** (or the reason there is none),
  and the **Retrain model** button. A refused attempt is shown in full. On the
  right the **Early-warning track record**, which judges the complete warning
  system, not the model alone (see
  [Early-warning track record](#early-warning-track-record)).

## Running the demo

[scripts/demo-load.ps1](scripts/demo-load.ps1) makes the machine genuinely busy
so there is something to predict during a review.

```powershell
# Three minutes of CPU load:
.\scripts\demo-load.ps1

# CPU and memory, printing risk scores as they change:
.\scripts\demo-load.ps1 -Seconds 300 -MemoryMb 1500 -Watch
```

**This is SIMULATED LOAD.** The *work* is artificial - nothing on the machine
needs it done. Every measurement taken of it is real: Node Exporter reads the
real kernel, and the agent scores the real numbers.

It runs `stress-ng` in a container, falling back to busybox if that image
cannot be pulled, and stops cleanly, including on Ctrl+C. Watch it on the
Predictions page. What to expect, measured on a 14-core Docker VM:

| After | What happens |
|---|---|
| ~30s | CPU climbs (the reading is a 30-second average, so it lags) |
| ~40s | the risk score rises and a predicted failure opens, once three runs agree |
| ~60s | CPU passes 85% and a **real** incident opens as well |
| | the orchestrator routes to remediation; host CPU is critical, so the playbook collects read-only diagnostics (no restart: the load is not in a labelled container) |
| ~1 min after it ends | both close again |

If a load container is ever left behind, find it with `docker ps` and stop it
with `docker stop <id>`.

### Seeing an early warning: the SIMULATED SLOW FAULT

`demo-load.ps1` and the demo app's first button switch the load on at once, so
there is nothing to predict. The second button on the demo app page,
**SIMULATED SLOW FAULT: start climbing load**, climbs to the container's CPU
limit in a straight line over 8 minutes (`FAULT_RAMP_SECONDS`). The load is
artificial; the CPU use, the trend and the prediction are real.

What happens: a *predicted* failure opens on `container_cpu`, the Remediation
Agent proposes a restart, and it waits for approval as always. Approve it and
the limit is never reached. Leave it, and a real incident opens later, which
shows how much warning there was. Measured on a 4-core Linux
test machine: the warning opened 2 min 21 s after the button was pressed, and the
critical limit was crossed 4 min 42 s after that. In a second run the restart was
approved at once, and no incident opened at all.

After pulling this change, rebuild the demo app once:
`docker compose up -d --build --force-recreate`.

## Using the Orchestrator page

- **Agent graph**: the real graph, read from LangGraph. The boxes and arrows
  of the **last run** are highlighted (thick blue, with a tick on visited
  nodes) and the path is also written as text underneath. Every box is a
  real agent (no stubs since Phase 6). The Deploy box pulses while a deployment
  is running, and the Reporting box while a report is being generated. Dashed arrows are the conditional choices made by `route`.
- **Run orchestrator now**: runs the graph once and refreshes the tables.
- **Last run**: the route chosen and why, the metrics seen, and the number of
  active incidents and pending actions. After a backend restart this is
  restored from the database and says so.
- **Incidents**: open and resolved, newest first.
- **Agent activity log**: each agent call from the `agent_actions` table.

**To see a critical incident on a healthy machine**, run
[scripts/demo-load.ps1](scripts/demo-load.ps1) (see
[Running the demo](#running-the-demo)) and watch the Incidents table. The CPU
reading is averaged over 30 seconds, so it rises gradually; after about 30-40
seconds a **critical** incident opens and the path becomes
`monitor, analyze, predict, route, remediate, log`. The incident resolves about
30 seconds after the load ends.

## API

| Endpoint | Returns |
|---|---|
| `GET /api/health` | Status of the backend, Prometheus, Node Exporter and the database. Always HTTP 200 while the backend runs |
| `GET /api/metrics/current` | Latest reading of every metric (live, from Prometheus) |
| `GET /api/metrics/history?range=1h` | Prometheus history for the charts: `15m`, `1h`, `6h`, `24h` |
| `GET /api/metrics/stored?range=1h` | Snapshots saved in PostgreSQL: `15m`, `1h`, `6h`, `24h`, `7d` |
| `POST /api/orchestrator/run` | Runs the graph once and returns the run summary. Optional body `{"intent": "deploy" \| "report"}` |
| `GET /api/orchestrator/status` | Scheduler settings, last run, current state, graph node names |
| `GET /api/orchestrator/graph` | Nodes and edges of the compiled LangGraph |
| `GET /api/incidents?status=open&limit=100` | Incidents, newest first. `status` is optional |
| `GET /api/agent-actions?limit=100` | Agent calls, newest first |
| `GET /api/events?limit=100` | The orchestrator event log, newest first |
| `GET /api/predictions/current` | The newest risk score for every metric, with its reason, trend and anomaly result |
| `GET /api/predictions/history?range=1h` | Stored predictions: `15m`, `1h`, `6h`, `24h`, `7d` |
| `GET /api/predicted-incidents?status=open&limit=100` | Predicted failures, kept apart from real incidents |
| `GET /api/model/info` | Model version, when it was trained, how many samples, the measured scores, and the last training attempt |
| `GET /api/predictions/track-record` | Read-only: every stored warning judged as correct, false alarm, acted on early or too recent; missed incidents; precision, recall and median warning time per host and containers (`null` + "Not measured" when there is nothing to divide by) |
| `POST /api/predict/train` | Trains now. 200 with the new model's details, or **422** with the real numbers if there is too little data |
| `GET /api/remediation/actions?status=&limit=100` | Every remediation action, newest first, with before/after metrics and verification (Phase 4) |
| `GET /api/remediation/pending` | Proposals waiting for a human with `seconds_left`, incidents "left for a human", and the settings (dry run, approvals enabled) |
| `POST /api/remediation/{id}/approve` | Header `X-Approver-Token`, body `{"approver": "name", "note": "optional"}`. Runs the action after replying, then verifies it |
| `POST /api/remediation/{id}/reject` | Same header and body. The action will never run |
| `GET /api/deployments/versions` | The allowlisted versions (image built? container exists? running? live?), the live and previous version, the active deployment with `seconds_left`, the last one, and the settings (Phase 5) |
| `GET /api/deployments?limit=50` | Deployment history, newest first, with pre-checks and every health result |
| `GET /api/deployments/{id}` | One deployment |
| `POST /api/deployments` | Header `X-Approver-Token`, body `{"version": "v2", "requested_by": "name", "reason": "optional"}`. Runs the orchestrator with this request; 200 = awaits approval, **409 `deployment_blocked`** lists each failed pre-check |
| `POST /api/deployments/rollback` | Same header, body `{"requested_by": "name", "reason": "optional"}`. Creates a rollback request to the previous version, which also needs approval |
| `POST /api/deployments/{id}/approve` | Same header, body `{"approver": "name", "note": "optional"}`. Deploys and verifies after replying |
| `POST /api/deployments/{id}/reject` | Same header and body. Nothing is deployed |
| `GET /api/services` | Every service in the CMDB, plus `seed_error` if services.yml was refused (Phase 9) |
| `GET /api/services/{name}` | One service, the services that depend on it, and its edit history |
| `PATCH /api/services/{name}` | Header `X-Approver-Token`, body `{"editor": "name", "note": "optional", ...only the fields to change}`. **422** says which value is wrong |
| `GET /api/sla` | Per service: uptime for 24 h and 7 days (measured, up, down and no-data seconds), fix times, status and what it is based on. Cached for 30 s |
| `GET /api/resources` | Phase 10, **advice only**: per service, CPU and memory (24 h and 7 days), limits, suggested limits, result, reason, risk, lines to copy, a 24-hour chart; the total that could be saved; the last collection (or its error). Cached for one minute. There is **no** endpoint that changes a limit |
| `GET /api/orchestrator/runs` | Phase 11: the newest saved runs and what started each one (`schedule`, `manual`, `follow-up`, `event`), with the alert names for event runs |
| `GET /api/orchestrator/events` | Phase 11: whether alerts start runs, and how many alerts, repeats and event runs there were |
| `GET /api/agent-messages?conversation=incident:12` | Phase 11: one conversation between the agents, oldest first |
| `GET /api/agent-messages/conversations` | Phase 11: the newest conversations, with message counts |
| `POST /api/events/alertmanager` | Phase 11, **only for Alertmanager inside Docker** (nginx blocks it): header `Authorization: Bearer <EVENT_WEBHOOK_SECRET>`, an Alertmanager v4 payload. 202 = accepted (a run starts a moment later); 401/403 wrong or missing secret; 422 bad data; 503 no secret set |
| `POST /a2a/monitoring/`, `POST /a2a/reporting/` | Phase 11: A2A JSON-RPC (`SendMessage`), header `Authorization: Bearer <A2A_TOKEN>`. Read-only answers. Agent Cards at `.../.well-known/agent-card.json` |
| `GET /api/environments` | Phase 13: one card per environment (REAL or SIMULATED, status, services, CPU, open incidents, uptime; `null` = no data), whether Loki is ready, and the last log-evidence round. Read-only |
| `GET /api/logs?environment=aws-sim&service=aws-sim-app&level=warning&minutes=60&limit=200` | Phase 13: log lines from Loki, newest first, cleaned and cut to 500 characters. Only known environments, services and levels are accepted (**422** `invalid_filter` otherwise, without asking Loki); **503** `loki_unavailable` when Loki does not answer |
| `GET /api/incidents/{id}/logs` | Phase 13: the log lines saved as evidence for one incident (or that none were found). `GET /api/incidents` and `GET /api/remediation/actions` also take `environment=` |
| `GET /api/learning` | Phase 12: what past fixes did, per situation (counts, score, 95% range, rejections, came back, watch first), the score over time, and the saved advice. Read-only. Each item of `GET /api/remediation/pending` also has `learning`: the advice saved for it |

A missing reading is `null`, never `0`. Every error has the same format:

```json
{
  "error": {
    "code": "database_unreachable",
    "message": "Cannot use the database at 127.0.0.1:5432/synagents.",
    "hint": "Start it with: docker compose up -d postgres  (check the port and password in .env)"
  }
}
```

| Code | HTTP | Meaning |
|---|---|---|
| `prometheus_unreachable` | 503 | Prometheus is not running |
| `prometheus_timeout` | 504 | Prometheus took too long |
| `prometheus_bad_response` | 502 | Prometheus rejected the query, or something else is on that port |
| `node_exporter_down` | 503 | Prometheus runs but gets no metrics |
| `no_history` | 503 | Nothing is stored in Prometheus for that range |
| `database_unreachable` | 503 | PostgreSQL is not running, or the credentials in `.env` are wrong |
| `run_in_progress` | 409 | An orchestrator run is already going |
| `training_in_progress` | 409 | A training run is already going (the 6-hourly one, or another click) |
| `not_enough_training_data` | 422 | Fewer than 50 usable readings, or less than 60 minutes of them. The reply carries the counts |
| `no_variation_in_training_data` | 422 | Every feature is identical in every reading, so the model would learn nothing |
| `invalid_request` | 422 | Bad value, for example an unknown `range`, or no `approver` name |
| `missing_approver_token` | 401 | Approve/reject without the `X-Approver-Token` header |
| `invalid_approver_token` | 403 | The token does not match `APPROVER_TOKEN` |
| `approvals_disabled` | 503 | `APPROVER_TOKEN` is empty in `.env` |
| `action_not_found` | 404 | No remediation action with that id |
| `deployment_not_found` | 404 | No deployment with that id |
| `deployment_blocked` | 409 | A deployment pre-check failed. `reasons` says why in plain English, `checks` lists every check |
| `service_not_found` | 404 | No service with that name in the CMDB |
| `invalid_service_edit` | 422 | A service edit that is not allowed: unknown dependency, a loop, a target out of range, an unknown field |
| `invalid_report_request` | 422 | A report request that cannot be made: end before start, a range over 31 days, a period that has not started, a missing date or incident id |
| `report_not_found` | 404 | No report with that id |
| `incident_not_found` | 404 | An incident report was asked for an incident that does not exist |
| `report_not_ready` | 409 | Download of a report that is still generating, or that failed (its `error` says why) |
| `not_pending` | 409 | Already approved, rejected, running or finished: e.g. the second click on Approve. Nothing runs |
| `approval_expired` | 410 | The 15 minutes are over. It did not run |
| `conflict` | 503 | The database refused a duplicate row (a second active action for one incident) |

If Prometheus is down, `POST /api/orchestrator/run` still answers 200: the run
completed, and its `monitoring_error` field explains why there are no numbers.
If the **database** is down, the run answers 200 with `"status": "failed"` and
the error, because the orchestrator itself could not finish. If no model has
been trained yet, a run still succeeds: the thresholds and the trend line work
without one, and the anomaly result says `"available": false` with the reason.

## Configuration

Everything is set in **one file**: `.env` in the project folder (copy
[.env.example](.env.example)). Docker Compose, the backend and the dashboard all
read it. Real environment variables win over the file.

| Setting | Default | Used by |
|---|---|---|
| `COMPOSE_PROJECT_NAME` | synagents | Prefix of every container, image and volume (Phase 7). Change it only for a [second copy](#running-a-second-copy) |
| `FRONTEND_PORT` | 5173 | The dashboard (nginx in the `frontend` container) |
| `BACKEND_PORT` | 8000 | The API on this computer |
| `PROMETHEUS_PORT` | 9090 | Docker, and the backend's Prometheus address |
| `GRAFANA_PORT` | 3000 | Docker |
| `POSTGRES_PORT` | 5432 | Docker, and the backend's database address |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `synagents` / `synagents_dev_password` / `synagents` | Docker, and the backend |
| `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` | `admin` / `admin` | Grafana, first start only |
| `POLL_INTERVAL_SECONDS` | 15 | Orchestrator schedule |
| `ORCHESTRATOR_SCHEDULER_ENABLED` | true | `false` = run only on demand |
| `MODEL_PATH` | `models/predictive.joblib` | Where the trained model is saved (relative to `backend/`) |
| `RETRAIN_ENABLED` | true | `false` = train only when you ask |
| `RETRAIN_INTERVAL_HOURS` | 6 | How often the model retrains by itself |
| `MIN_TRAINING_MINUTES` | 60 | Shortest history that may be trained on |
| `MIN_TRAINING_ROWS` | 50 | Fewest usable readings that may be trained on |
| `APPROVER_TOKEN` | *(empty = approvals off)* | Required in the `X-Approver-Token` header to approve or reject (Phase 4) |
| `REMEDIATION_DRY_RUN` | false | `true` = check everything, change nothing; rows labelled DRY RUN |
| `NODE_EXPORTER_PORT` | 9100 | Node Exporter, in the Docker VM's network (Phase 7) |
| `MONITORING_SUBNET` / `MONITORING_GATEWAY` | 172.28.0.0/24 / 172.28.0.1 | The network Prometheus uses to reach Node Exporter (Phase 7) |
| `DEMO_APP_PORT` | 8088 | demo-app v1's page |
| `DEMO_V2_PORT` / `DEMO_V3_PORT` | 8089 / 8090 | demo-app v2 and v3-broken (Phase 5) |
| `DEPLOY_MAX_RISK` | 60 | A deployment is blocked when the predicted risk is at or above this (0-100) |
| `DEPLOY_HEALTH_CHECKS` | 5 | Health checks in a row a new version must pass |
| `DEPLOY_HEALTH_INTERVAL_SECONDS` | 3 | Gap between two health checks |
| `DEPLOY_VERIFY_TIMEOUT_SECONDS` | 120 | Verification (or a rollback) taking longer counts as failed |
| `APPROVAL_TIMEOUT_MINUTES` | 15 | A proposal or deployment request expires after this |
| `VERIFY_WAIT_SECONDS` | 30 | Wait before re-reading the metric |
| `ACTION_TIMEOUT_SECONDS` | 60 | An action running longer is failed |
| `REMEDIATION_COOLDOWN_SECONDS` | 120 | Gap between two actions on one container |
| `REMEDIATION_MAX_ATTEMPTS` | 2 | Failed attempts per incident before escalating to a human |
| `REPORT_TIMEZONE` | UTC | Time zone of report days and times (IANA name, e.g. `Asia/Kolkata`) (Phase 6) |
| `REPORT_DAILY_ENABLED` | true | Make yesterday's daily summary automatically |
| `REPORT_DAILY_AT` | 00:05 | ...after this time of day (HH:MM, in `REPORT_TIMEZONE`) |
| `REPORT_INCIDENT_AUTO` | true | Make an incident report when an incident is resolved |
| `REPORT_FIX_WAIT_MINUTES` | 20 | Phase 14: how long that report waits, after the incident resolved, for its fix to finish (approval timeout 15 min + action + verification). After that it says the result is not known yet |
| `REPORT_PREDICTION_WINDOW_MINUTES` | 60 | A prediction "came true" if an incident on the same metric opened within this time |

The default password is for local development only. The database port is bound
to `127.0.0.1`, so other computers cannot reach it.

The two training minimums are deliberately low so the project can be
demonstrated in one sitting. They are a floor, not a recommendation: see
[Limitations](#limitations-read-this-before-quoting-the-accuracy).

Learning (Phase 12): `LEARNING_ENABLED` (true), `LEARNING_MIN_RESULTS` (5
verified results before a score is given) and `LEARNING_RECURRENCE_MINUTES`
(10, the "came back" window).

Environments and logs (Phase 13): `ENVIRONMENTS_PATH` (`environments.yml`),
`LOKI_URL` (`http://loki:3100` in Docker; empty = logs off),
`LOKI_TIMEOUT_SECONDS` (3), `LOG_EVIDENCE_MINUTES` (5),
`LOG_EVIDENCE_MAX_LINES` (100) and `LOG_LINE_MAX_CHARS` (500).

Advanced: `PROMETHEUS_URL`, `PROMETHEUS_TIMEOUT_SECONDS`, `DATABASE_URL`,
`POSTGRES_HOST`, `DOCKER_PROXY_URL`, `PLAYBOOK_PATH` and `DEMO_TEMP_DIR`
override the values built from the settings above.

## Which machine is being measured?

| You run Docker on | The metrics describe |
|---|---|
| Linux (Docker Engine) | Your computer |
| Windows or macOS (Docker Desktop) | **The Linux virtual machine that Docker Desktop runs in, not Windows or macOS** |

Node Exporter reads the Linux kernel, and on Windows the only Linux kernel is
the one in Docker's virtual machine. The numbers are real measurements of that
machine, but memory, disk and uptime **will not match Windows Task Manager**.
The dashboard shows the measured host's name and kernel under its title.

## How to verify the data is real

**1. Compare with the kernel.** These commands skip Prometheus and read the
same machine directly:

```powershell
docker run --rm busybox:1.37 free -m
docker run --rm busybox:1.37 cat /proc/loadavg
```

`free`: `total`, and `total - available`, match the Memory card. The first
number of `/proc/loadavg` is the 1-minute load that is stored in `metrics_snapshots.load`.

**2. Look at the stored rows directly**, without our API:

```powershell
docker compose exec postgres psql -U synagents -d synagents -c "SELECT * FROM metrics_snapshots ORDER BY id DESC LIMIT 5;"
docker compose exec postgres psql -U synagents -d synagents -c "SELECT agent_name, action, status FROM agent_actions ORDER BY id DESC LIMIT 5;"
```

**3. Break things and read the messages.**

- `docker compose stop prometheus`: the next runs have `monitoring_ok: false`
  and route to `report`. No new snapshots are written, and no incident closes.
- `docker compose stop postgres`: the Database light turns red, tables show a
  red "database_unreachable" note, and runs show as failed. After
  `docker compose start postgres` the backend recovers on its own.

## Metrics and alerts

All PromQL is in
[backend/app/agents/monitoring/queries.py](backend/app/agents/monitoring/queries.py).

| Metric | Method |
|---|---|
| CPU | 100% minus the share of time all cores were idle (30-second average) |
| Memory | 1 - available / total. Memory used as cache counts as available |
| Disk | 1 - available / size, for the largest disk |
| Network | Bytes per second over real network cards. The stored value is received + sent, and is `NULL` if either is missing |
| Load | `node_load1`: tasks waiting for a CPU core, averaged over 1 minute |
| Uptime | Current time minus boot time |

Prometheus alert rules are in [monitoring/prometheus/alerts.yml](monitoring/prometheus/alerts.yml)
and are visible in Prometheus only (notifications would need Alertmanager).
The same limits are in [frontend/src/thresholds.js](frontend/src/thresholds.js)
and [backend/app/limits.py](backend/app/limits.py), which both the routing rules
and the predictive agent read. If you change a limit, change it in both files.

## Tests

```powershell
cd backend
.venv\Scripts\python -m pytest
```

The tests do not need Docker. They replace Prometheus with a labelled stand-in
and PostgreSQL with in-memory SQLite (both in
[backend/tests/fakes.py](backend/tests/fakes.py)), except a few checks that try a
real connection to a closed port to prove the "database down" messages.

| File | What it covers |
|---|---|
| `test_rules.py` | Limits, incident opening / updating / resolving, every routing rule, including "critical beats a manual request" and "missing data never resolves" |
| `test_container_early_warning.py` | A slowly climbing container: warned about before any incident, restart proposed, steady containers left alone, forecasts closed when the container is gone |
| `test_orchestrator.py` | The whole graph: path taken for each route, rows saved, every node real (no stubs), Prometheus down, database down, overlapping runs |
| `test_orchestrator_api.py` | The Phase 2 endpoints and their error codes |
| `test_features.py` | Feature engineering: missing readings dropped not filled, gaps breaking the series, a mostly-missing metric dropped, warm-up rows counted |
| `test_forecast.py` | The fitted line, the predicted crossing time, and every case where a forecast is refused (scattered, flat, falling, too far away) |
| `test_risk.py` | The three signals, worst-score-wins, "not scored" instead of 0, the wording of each reason |
| `test_trainer.py` | Labelling, the time-based split, real evaluation, and each "not enough data" refusal including the flat-data one |
| `test_predictive_api.py` | The prediction endpoints, training, the 422 refusal with its counts, and training while the database is down |
| `test_api.py` | The Phase 1 endpoints |
| `test_remediation_rules.py` | Playbook selection, a playbook with a non-allowlisted action refused, risk floors, allowlist and label blocking, protected containers, path-like names, the temp-folder rules, dry run, every `decide()` rule (duplicates, rejected, 2 attempts, cooldown), the Phase 3 database upgrade, and the PostgreSQL checkpointer wrapper |
| `test_deployment_checks.py` | Every pre-check on its own (allowlist, image, labels, older build, two running, already live, Phase 4 container, other deployment, remediation, critical incident, risk limit and unknown risk), and the health probe (wrong version, bad JSON, 503) |
| `test_deployment_flow.py` | End to end with a fake Docker and fake demo apps: success, first deployment, failed health check with rollback, failed rollback with incident, timeout, Prometheus not scraping, manual rollback, rejection, expiry, double approval, every blocked pre-check, simultaneous deployments, remediation waiting, Docker unavailable before and during, and restarts at each stage |
| `test_deployment_api.py` | The deployment endpoints, the token on all four POSTs, 409 with reasons, and the graph's real deploy node |
| `test_reporting_calculations.py` | Every number of a report against a hand-made dataset whose answers are worked out in [report_data.py](backend/tests/report_data.py): averages, peaks and their times, gaps and coverage, incidents by severity, MTTR, predictions followed, remediation and deployment counts, the incident timeline, each recommendation rule, and empty periods ("No data for this period") |
| `test_reporting_periods.py` | Days in UTC, India (+05:30) and London on both daylight-saving days (23 and 25 hours), custom ranges with and without a zone, partial periods, refused periods, and the daily schedule |
| `test_reporting_service.py` | Duplicates (asked twice, at the same instant, and the database's own unique index), retry of a failed report, stale reports, PostgreSQL down, the graph node never raising, the ticker surviving errors, automatic incident and daily reports, and a failing report not stopping monitoring |
| `test_reporting_api.py` | The report endpoints and their error codes, 503 on every one with the database down, PDF and CSV downloads (numbers, time-zone offsets, sections, charts, empty periods) |
| `test_remediation_flow.py` | End to end with a fake Docker: proposal pauses the workflow, monitoring not blocked, approve -> verified success -> incident resolved, double approval runs once, reject, expiry, resuming after a restart (pending and approved), an action interrupted mid-run is not repeated, failed verification and escalation, Docker unavailable (proposing and executing), Prometheus down while verifying, timeout, dry run, read-only auto-run, and every API error code |

| `test_deployment_reconcile.py` | Phase 7: after `docker compose up` starts every version, the backend keeps the right one (fresh install, last success, after a rollback), and does nothing during a deployment, after a failed rollback, or with Docker down |
| `test_demo_app.py` | Phase 7: the demo app stops at once on `docker stop`, and stopping the SIMULATED FAULT really stops its workers |
| `test_cmdb.py` | Phase 9: services.yml lists every compose service (demo versions as one), first-start seeding, edits refused without or with a wrong token (and nothing recorded), edits saved and written to the events table, bad edits and dependency loops refused, **edits kept after a restart**, a service added to the file later, a broken file, and incidents linked to their service |
| `test_sla.py` | Phase 9: **uptime with gaps**, **no data** (not 0%), part-minutes, **a deployment switch** that is not downtime, v3-broken not counted as up, status thresholds, **fix time** met/missed, **open incidents** within / close to / past target, the SLA API with fake Prometheus scrapes, Prometheus down (no numbers), an edited target, and the SLA section of period and incident reports (data, PDF, CSV) |

| `test_resources.py` | Phase 10: **the CPU calculation** (as `docker stats` does it), **memory without cache** (cgroup v2 and v1; shared memory stays counted), **no limit set** (not the machine's memory), **a stopped container** (no row, never 0), only CMDB containers read, parallel reading, **too little data**, **SIMULATED FAULT samples left out** and counted, **each result type**, more headroom for high importance, memory never below the highest seen, demo versions not added together, **the proxy refusing**, **Docker down**, 7-day deletion from this table only, nothing ever changed in Docker, and the report section (data, PDF, CSV) |
| `test_events.py` | Phase 11: **event rules equal limits.py** (and the backend's queries), the old alerts kept, Prometheus -> Alertmanager -> backend wiring, pinned image on 127.0.0.1, nginx block, **wrong or missing secret**, the approver token refused, a proxied call refused, **bad data**, a huge body, one normal run per alert, **alert values never used**, **repeats ignored**, **an alert storm -> one run**, the gap between event runs, **Alertmanager down (the schedule still runs)**, a failing event run, the follow-up trigger, and **no event can approve an action** |
| `test_agent_messages.py` | Phase 11: a calm run stores one summary, **messages in the right order** with replies, the Predictive and Remediation agents read **only** their messages, a changed message changes the decision, a whole incident conversation (opened -> work order -> decision -> fix finished -> report made), answered messages not read again, **forged messages cannot approve**, 7-day deletion from this table only, and the runs endpoint |
| `test_a2a.py` | Phase 11: each Agent Card has **one read-only skill**, the **official SDK client** asks "current health" and "latest incident report", Prometheus down (nothing invented), missing / wrong / approver token refused, no token set = 503, a raw JSON-RPC call, and "restart" / "approve" / "deploy" requests answered read-only with nothing changed |
| `test_recovery_check.py` | Phase 13 part A: an approved restart is **not run when the metric already recovered** (`not_needed`), it runs when it has not, a failed reading behaves as before, dry runs unchanged, the API and reports, and learning shows "already recovered before the fix" without counting it |
| `test_environments.py` | Phase 13: environments.yml and its fallback, the compose limits / labels / ports / pinned images, **socket-proxy permissions unchanged**, the `cloud-sim` job kept apart, **the host numbers unchanged**, CMDB / SLA / learning / resources kept separate, **the Deployment Agent refusing the simulated clouds**, **incidents in two environments at once stay separate**, **one environment down ("No data", never 0)**, and Prometheus down |
| `test_logs.py` | Phase 13: safe LogQL filters, **dangerous and very long log text**, lines never changing an action, the 5-minute evidence window, the report counts, **"No log lines found"**, **Loki down** (retries, gives up, slow; the whole workflow still works), evidence never overwritten, the logs API, and the demo app (no secrets, no query strings, a full queue, the push format, a quick shutdown) |
| `test_report_fix_wait.py` | Phase 14: the automatic incident report **waits while the fix is proposed, approved or running** (both the ticker and the agent-message path), shows the final result, says **"result not known yet"** after `REPORT_FIX_WAIT_MINUTES`, **a backend restart during the wait**, no duplicates, old reports unchanged, manual reports never held back, and the Reporting Agent's "noted: waits" reply |
| `test_track_record.py` | After Phase 14: the early-warning track record. **Every group** (correct, false alarm, acted on early, too recent), an incident winning over a fix, fixes that do not count, **warning before incident** (also at the same moment), the **60-minute edge**, metric and target both matching, **one-to-one** both ways, repeat warnings, missed and before-forecasting incidents, **empty data and "Not measured"**, a real 0%, host and containers apart, and the endpoint changing no row |
| `test_learning.py` | Phase 12: the score formula, **no data, too little data**, the setting, **only successes, only failures**, **excluded results** (dry run, expired, rejected, unknown, read-only), demo versions as one service, watch first, came back, only what was known at the time, **several matching rules** (a separate test playbook and test database), **a riskier choice refused**, a tie, the earlier choice kept, **a rejection respected**, the real playbook, the replay, **learning never approves or runs anything**, **a database error (the playbook still works)**, learning off, and a new result used at once |

With coverage: `.venv\Scripts\python -m pytest --cov=app` (needs
`requirements-dev.txt`). Phase 7 result: **363 passed**; Phase 9 result:
**431 passed**; Phase 10 result: **466 passed**; Phase 11 result: **524 passed**;
Phase 12 result: **555 passed**; Phase 13 result: **632 passed**; Phase 14
result: **650 passed**; with the early-warning track record: **680 passed**
(see [TEST_REPORT.md](TEST_REPORT.md)).

The unit tests need Python 3.11+ on the computer, once:
`cd backend; python -m venv .venv; .venv\Scripts\python -m pip install -r requirements-dev.txt`.

**Dashboard tests** (Node.js 22): `cd frontend; npm.cmd install; npm.cmd test`
(the forecast chart's numbers).

**End-to-end tests on the running stack** ([scripts/e2e_check.py](scripts/e2e_check.py)).
They run inside the backend container and use the real services:

```powershell
Get-Content scripts\e2e_check.py | docker compose exec -T backend python - health predict deploy reject incident report
```

Each step prints PASS or FAIL lines, and the exit code is the number of
failures. `incident` and `reject` press the demo app's **SIMULATED FAULT**
button; `deploy` deploys v2, then v3-broken (SIMULATED FAULT, rolled back),
then v1 again; `report` compares every number of a generated report with its
own SQL. They create real rows: clear them afterwards with
[scripts/demo-reset.ps1](scripts/demo-reset.ps1).

The accuracy figures in the tests are **never asserted to be good**. The tests
check that a figure is measured honestly or reported as not measured; what the
number turns out to be is a property of the data, not of the code.

## Folder structure

```text
.env.example                      The one settings file (copy to .env)
docker-compose.yml                The whole stack: frontend, backend, Prometheus, Node Exporter,
                                  Grafana, PostgreSQL, socket-proxy, demo-v1 / -v2 / -v3-broken,
                                  (Phase 13) Loki and the SIMULATED clouds aws-sim / azure-sim
TEST_REPORT.md                    The test results of every phase (Phase 7 onwards)
docs/                             DEMO_SCRIPT.md, VIVA_QUESTIONS.md, FINAL_SUMMARY.md (Phase 14),
                                  PPT_CONTENT.md, screenshots/
backend/
  Dockerfile                      The backend image (Phase 7)
  app/
    __main__.py                   `python -m app`: starts the API (in the container)
    main.py                       FastAPI routes and error replies
    config.py                     Settings from .env
    limits.py                     The warning and critical limits, in one place
    agents/
      monitoring/                 Phase 1 Monitoring Agent (real)
      predictive_agent.py         Phase 3 Predictive Failure Agent (real)
      remediation_agent.py        Phase 4 Remediation Agent (real): decides and proposes
      deployment_agent.py         Phase 5 Deployment Agent (real): the graph's deploy node
      reporting_agent.py          Phase 6 Reporting Agent (real): the graph's report node
    cmdb/                         Phase 9: the CMDB and SLA tracking
      catalog.py                  What a valid service is; which service an incident is on
      sla.py                      Uptime from Prometheus scrapes, fix times, status (pure functions)
      service.py                  Seed from services.yml, list, edit, the SLA table
    environments.py               Phase 13: the environments in environments.yml (REAL / SIMULATED)
    environment_status.py         Phase 13: one card per environment, from separate queries
    logs/                         Phase 13: central logs
      loki.py                     Safe LogQL filters, cleaning lines, the small Loki client
      evidence.py                 The log lines saved for each incident
    messages.py                   Phase 11: making, reading and keeping agent messages
    a2a_server.py                 Phase 11: the read-only A2A agents (spec v1.0, a2a-sdk 1.4.1)
    resources/                    Phase 10: resource advice (ADVICE ONLY)
      stats.py                    Docker's answers -> CPU cores, memory without cache, limits
      advice.py                   Figures, suggested limits, results, reasons (pure functions)
      service.py                  The once-a-minute collector and the advice table
    deployment/                   Phase 5 machinery
      versions.py                 The ALLOWLIST of versions, images, containers, ports
      checks.py                   The pre-checks (pure function, plain-English reasons)
      health.py                   One /health check of a version
      workflow.py                 The deployment LangGraph (interrupt, deploy, verify, rollback)
      service.py                  Request, approve, reject, expire, deploy, verify, roll back, recover
    reporting/                    Phase 6 machinery
      periods.py                  Which time span a report covers, in which time zone
      queries.py                  The SQL behind every number in a report
      builder.py                  Puts the query results together into one report
      recommendations.py          The plain-English rules, each with its evidence
      export.py                   The same report as CSV, or as a PDF with charts
      service.py                  Generate without duplicates, schedule, retry, recover
    remediation/                  Phase 4 machinery
      actions.py                  The ALLOWLIST and the target safety checks
      docker_client.py            Tiny Docker API client (socket proxy only)
      playbook.py                 Loads and validates playbooks.yml
      probes.py                   Reads one metric for before/after
      workflow.py                 The approval LangGraph (interrupt, execute, verify)
      checkpointer.py             PostgreSQL checkpointer for paused workflows
      service.py                  Approve, reject, expire, recover, execute, verify
    ml/
      features.py                 Readings -> 20 features, with the honesty rules
      forecast.py                 The fitted trend line and time-to-limit
      risk.py                     The three signals and the 0-100 score
      trainer.py                  The training pipeline and the real evaluation
      model_store.py              Saving and loading the model with joblib
    orchestrator/
      state.py                    Shared state
      rules.py                    Limits, incident planning, routing decision
      graph.py                    The LangGraph: nodes and edges (Phase 11: hand-overs as messages)
      service.py                  Scheduler, retraining, saving to the database
      events.py                   Phase 11: alerts -> one coalesced run; repeats ignored
    db/
      models.py                   The 14 tables (the 4 LangGraph checkpoint tables come on top)
      database.py                 Connection, automatic table creation, errors
      repository.py               All SQL queries
  models/                         The trained model (not in git; made by training)
  playbooks.yml                   The remediation rules (Phase 4)
  environments.yml                The three environments (Phase 13)
  tests/
frontend/
  Dockerfile, nginx.conf          The dashboard image: built with Node, served by nginx (Phase 7)
  tests/                          Node tests of the forecast chart's numbers (Phase 7)
frontend/src/
  App.jsx                         Tabs (the open tab is kept in the address, e.g. #reports)
  pages/                          MonitorPage, OrchestratorPage, PredictionsPage, RemediationPage,
                                  DeploymentsPage, ReportsPage, (Phase 13) EnvironmentsPage, LogsPage
  components/                     AgentGraph, PendingApprovals, ActionHistory, RiskGauge,
                                  DeploymentTimeline, DeploymentHistory, ApproverForm,
                                  ReportForm, ReportList, ReportPreview, ...
monitoring/                       Prometheus (prometheus.yml.template, alerts.yml), Grafana and
                                  (Phase 11) Alertmanager (alertmanager/alertmanager.yml) and
                                  (Phase 13) Loki (loki/loki.yml) configuration
demo/
  app/                            The demo-app (SIMULATED FAULT button, /metrics, /health);
                                  built as v1, v2 and v3-broken (SIMULATED FAULT)
  scratch/                        The one folder clean_temp_files may empty
scripts/
  demo-load.ps1                   SIMULATED LOAD, for a live demonstration
  demo-check.ps1                  Checks every service before a demo (Phase 7)
  demo-reset.ps1                  Clears only the demo data, after confirmation (Phase 7)
  e2e_check.py                    End-to-end tests against the running stack (Phase 7)
```

## Troubleshooting (Windows / Docker Desktop)

**Start here:** `powershell -ExecutionPolicy Bypass -File scripts\demo-check.ps1`
names the part that fails and the command that fixes it. Then
`docker compose ps` and `docker compose logs <service>` (for example
`docker compose logs backend`).

| Problem | What to do |
|---|---|
| `docker` is not recognized | Install Docker Desktop, start it, then open a **new** terminal |
| `error during connect` / `cannot find the file specified` / `docker daemon is not running` | The engine is not running. Start Docker Desktop and wait until it says "Engine running". Check with `docker info` |
| Docker Desktop says "WSL 2 installation is incomplete" or will not start | Open PowerShell as administrator and run `wsl --update`, then `wsl --set-default-version 2`, and restart Docker Desktop. If virtualization is off, enable "Intel VT-x" or "SVM" in the BIOS |
| `Ports are not available: ... bind: Only one usage of each socket address` (port conflict) | Another program uses that port. Find it with `netstat -ano \| findstr :5432` (use your port), then look up the PID in Task Manager > Details. Easier: pick a free port in `.env` (for example `POSTGRES_PORT=5433`) and run `docker compose up -d` again. A local PostgreSQL service on Windows is the usual cause of 5432 conflicts |
| Windows reserves some port ranges, so a port fails although nothing uses it | Run `netsh interface ipv4 show excludedportrange protocol=tcp`. Choose a port outside the listed ranges |
| The first `docker compose up -d --build` fails while downloading | Docker Hub, PyPI or npm is slow or blocked (college networks). Retry the same command; it continues where it stopped. Or use a mobile hotspot |
| The dashboard says "Cannot reach the backend API" | The backend is starting, restarting or has stopped: `docker compose ps backend`, then `docker compose logs backend`. It is normal for a few seconds after `docker compose restart backend` |
| The dashboard does not open at all | `docker compose ps frontend`. If it is not running: `docker compose up -d frontend` and `docker compose logs frontend` |
| `backend` keeps restarting | `docker compose logs backend` shows why. Usually the database settings in `.env` differ from the ones the volume was created with (see [Reset](#reset)) |
| The dashboard shows "database_unreachable" | `docker compose ps postgres`. If it is stopped: `docker compose up -d postgres`; the backend reconnects by itself |
| `password authentication failed for user` | The volume was created with different credentials. Use the old values in `.env`, or delete everything (see [Reset](#reset)) |
| "Cannot connect to Prometheus" | `docker compose up -d prometheus`. The orchestrator keeps running and reports the outage; no incident is opened or closed on missing data |
| Docker Desktop is slow, or the machine is out of memory | Docker Desktop's WSL 2 VM can take half of your RAM. Limit it in `%UserProfile%\.wslconfig` (`[wsl2]` then `memory=3GB`), run `wsl --shutdown`, restart Docker Desktop |
| Docker cannot read files in `monitoring/` | OneDrive may have moved them online-only. Right-click the project folder > "Always keep on this device", or move the project out of OneDrive |
| Dashes for the first 30 seconds | Normal: a rate needs at least two readings |
| Target `node` is DOWN | `docker compose logs node-exporter`. If `NODE_EXPORTER_PORT` is taken in the Docker VM, choose another in `.env` and run `docker compose up -d` |
| Docker reports that the address pool overlaps | Another network uses 172.28.0.0/24. Set `MONITORING_SUBNET` and `MONITORING_GATEWAY` in `.env` to a free range (e.g. `172.29.0.0/24` and `172.29.0.1`), then `docker compose up -d` |
| The Predictions page says no model is trained | Expected until an hour of history exists. Press **Retrain model**; if it refuses, the message gives the real counts |
| Training is refused although the stack ran all day | The orchestrator only stores a snapshot while it is running, and a sleeping laptop stores nothing. Check `GET /api/model/info` - `last_attempt` shows the usable rows and the span |
| Remediation tab: "Approvals are switched off" | Set `APPROVER_TOKEN` in `.env` and run `docker compose up -d backend` |
| Approve answers `invalid_approver_token` | The token typed in the dashboard differs from `.env`. It is remembered per browser tab; close the tab to type it again |
| "Docker is unavailable ... socket proxy" | `docker compose up -d socket-proxy`, then `docker compose logs socket-proxy` |
| Target `containers` is DOWN in Prometheus for v2 / v3-broken | Normal: only the live version runs. For the live one: `docker compose logs demo-v1` |
| The fault does not open an incident | Check <http://localhost:8088/metrics> shows `synagents_container_cpu_usage_seconds_total`. If it is missing, `docker compose logs demo-v1` says why |
| Deployment blocked: "Risk NN/100 is at or above the limit 60" or "Predicted failure on: memory" right after starting the stack | Real readings: memory and CPU climb while the stack starts, and the trend looks steep. Wait 5-10 minutes until the risk falls and the predicted failure closes (it needs 3 calm runs), then try again. This is why the demo script starts the stack early |
| Deployment blocked: "There is no local image called ..." | `docker compose up -d --build` |
| Deployment blocked: "container ... does not exist" | `docker compose up -d` (the backend then stops the versions that are not live) |
| Deployment blocked: "made from an OLDER build" | You changed `demo/app/` and rebuilt only the image: `docker compose up -d --build --force-recreate demo-v1` (use the version named) |
| Deployment blocked: "2 versions are running" | Somebody started one by hand. The backend stops the one no deployment made live within about 10 s; or `docker stop <name>` |
| Deployment blocked: "There is no current risk score" | Wait for the next orchestrator run (15 s), or check Prometheus is up |
| A proposal is "Blocked by a safety rule" | The target lacks `synagents.remediable=true` or is a protected part of the system. This is by design |
| The demo-load script says it cannot pull `stress-ng` | It falls back to busybox CPU loops by itself. For memory load too, pre-pull it once with `docker pull colinianking/stress-ng:latest` |

**Fallback if Prometheus cannot reach Node Exporter:** in `docker-compose.yml`,
replace `network_mode: host` with `networks: [monitoring]` under
`node-exporter`, delete the `extra_hosts` lines under `prometheus`, and run
`docker compose up -d`. CPU, memory, disk and uptime stay correct, but the
network card then shows only the traffic of the Node Exporter container.

## Phase 4 limitations

- **One backend process.** The compare-and-set makes double clicks safe in the
  database, but "this action's workflow is being driven right now" is kept in
  memory. Running two backends at once is not supported.
- **One shared approver token**, not user accounts. The approver's name is
  typed in and recorded, but not proven. Fine on one machine; a real system
  would use proper logins.
- **The proxy's `ALLOW_RESTARTS` also allows `kill`.** The backend never sends
  it (there is no kill action), but the proxy alone would not stop it.
- **The socket proxy mounts the Docker socket `:ro`.** That stops the file
  being replaced, not API writes: the proxy's rules are what limit the API.
- **Container metrics come from the demo-app itself** (its own cgroup), not
  cAdvisor. cAdvisor needs the raw Docker socket and on Docker Desktop often
  cannot see container names, which would undo rule 4 above. The kernel
  counter it reads is the same one cAdvisor uses.
- **Verification is one reading after 30 s.** A fault that comes back later is
  caught by the normal monitoring, which opens a new incident.
- **A new incident is handled one run (15 s) after it opens**, because it gets
  its database id only when the run is saved, and the audit trail needs it.

## Phase 5 limitations

- **The containers must be created by hand** (one command), because the proxy
  does not allow the backend to create them. This is deliberate (see the
  review questions).
- **A tiny race between the two agents**: a remediation proposed in the same
  instant as a deployment request could pass each other's check. The
  remediation then still needs a human's approval, who can see the deployment.
- **The proxy's `ALLOW_START` allows starting any existing container.** The
  backend only ever starts the three allowlisted, labelled ones; the proxy
  alone would not stop it.
- **Verification is five health checks and two Prometheus readings**, not real
  user traffic. A fault that only shows up later is caught by normal monitoring.
- **One backend process**, as in Phase 4.

## Phase 6 limitations

- **Container CPU is not stored per reading**, so an incident report on the
  demo app shows its timeline and the incident's own values, and says "No data
  for this period" for the metric chart instead of drawing one.
- **Host CPU load from `scripts/demo-load.ps1` cannot be told apart** from
  real work in the stored readings, so host incidents are not labelled
  SIMULATED (the report says so in a note). Demo-app incidents and `v3-broken`
  deployments are labelled.
- **Recommendations are fixed rules**, not learned. They are easy to check,
  but they only notice what a rule was written for.
- **A prediction "followed by an incident"** only means an incident on the same
  metric opened within the window; it does not prove the prediction caused or
  foresaw it.
- **Reports are made by one backend process.** Two backends would not make
  duplicates (the unique index stops that), but both would try.
- **Custom ranges are limited to 31 days**, to keep a report quick to build.
- **The daily schedule is checked every minute**: a daily report arrives up to
  a minute after `REPORT_DAILY_AT`, or when the backend next starts if it was off.

## What changed in Phase 7

Phase 7 added no agent and no major feature. It made the project start with
one command, tested it end to end on the running stack, fixed what the tests
found, and documented it. The full results are in [TEST_REPORT.md](TEST_REPORT.md).

**Packaging**

- The backend and the dashboard now run in containers
  ([backend/Dockerfile](backend/Dockerfile), [frontend/Dockerfile](frontend/Dockerfile)),
  so `docker compose up -d --build` starts everything. Before, the backend and
  the dashboard ran in two extra terminals, and the demo-app needed three more
  commands.
- The dashboard is served by nginx, which also forwards `/api/` to the
  backend and answers a clear JSON error ("Cannot reach the backend API")
  while the backend restarts.
- The socket proxy's port is no longer published on the computer: only the
  backend can reach it.
- `COMPOSE_PROJECT_NAME` and every port are in `.env`, so a second copy can
  run next to the first (see [Running a second copy](#running-a-second-copy)).
- [scripts/demo-check.ps1](scripts/demo-check.ps1) checks every service before
  a demo; [scripts/demo-reset.ps1](scripts/demo-reset.ps1) clears only the demo
  data, after a preview and a typed confirmation;
  [scripts/e2e_check.py](scripts/e2e_check.py) runs the end-to-end tests
  against the running stack.

**Bugs found on the running stack and fixed** (each has a test that fails
without the fix):

| Bug | Fix | Test |
|---|---|---|
| `docker compose up` started all three demo versions, so none was "the live one" and every deployment was blocked | The Deployment service stops the versions no deployment made live (`reconcile()`) | [test_deployment_reconcile.py](backend/tests/test_deployment_reconcile.py) |
| The automatic incident report was written while the fix was still being verified, and showed the action as "running" forever | Wait until the incident's actions have finished | `test_the_automatic_report_waits_until_the_fix_has_finished` |
| After a rebuild every deployment was blocked as "made from an OLDER build" (Docker Desktop's containerd store gives each build a new image ID) | Compare what is in the image (layers, command, settings), not its ID | 3 tests in `test_deployment_flow.py`, 2 in `test_deployment_checks.py` |
| `docker stop` of a demo-app took 10 s and ended with SIGKILL (Python as PID 1 ignores SIGTERM) | A SIGTERM handler | [test_demo_app.py](backend/tests/test_demo_app.py) |
| With that handler, "stop the SIMULATED FAULT" no longer stopped it (the busy workers inherited the handler), so the incident never resolved | The workers reset SIGTERM to the default | `test_a_fault_worker_does_not_inherit_the_sigterm_handler` |
| The forecast chart's axis showed "999999%" when a trend pointed below 0 | Projections are clamped to 0-100 | [frontend/tests/forecastRows.test.mjs](frontend/tests/forecastRows.test.mjs) |
| With Prometheus stopped, the Predictions page kept showing the last stored score as "Risk right now" | No current score is shown when the last run could not make one; a score read back after a restart, or older than 60 s, is labelled | `test_an_old_score_is_never_shown_as_current_while_prometheus_is_down` |

## Known limitations

Early-warning track record (after Phase 14):

- **Small and mostly SIMULATED.** Containers: 5 warnings, all in SIMULATED
  FAULT tests (80% precision, 17% recall). Host: 10% precision, 29% recall,
  and host incidents may include SIMULATED LOAD runs, not recorded as such.
- **The 60-minute rule cannot tell faults apart.** Warning #55 counts as
  correct because the next, separate fault test on the same container opened
  incident #149 five minutes later.
- **"Acted on early" cannot be judged**: nobody knows whether the incident
  would have come. It is shown apart and never counted as correct.
- **Load and network warnings can never be followed by an incident** (no
  incident limit), so they always count as false alarms.

Phase 14 (found in the final tests):

- **"OLDER build" can block a deployment after a rebuild.** On this Docker
  Desktop (containerd image store) `docker compose up -d --build` gives an
  unchanged demo image a new ID, and the stopped demo containers keep the old
  one. Since Phase 7 the pre-check then compares the two images' content; but
  when the old image record is already gone (`docker image inspect` says "No
  such image", as it did on 2026-12-26) nothing can be compared, so it refuses,
  which is the safe direction. Fix: the command in its message,
  `docker compose up -d --build --force-recreate demo-v1 demo-v2 demo-v3-broken`.
  Seen twice in the Phase 14 live test (v2, then v3-broken).
- **Alertmanager being down is not shown on the dashboard.** Runs carry on with
  the 15-second schedule, but nothing says that alerts no longer arrive.
- **A SIMULATED FAULT that ends by itself (after `FAULT_MAX_SECONDS`) writes no
  log line**; only a stop by hand or by a restart does.
- **"Predicted in advance" can point at an older prediction**: any predicted
  failure for the same metric and target in the 60 minutes before counts
  (`REPORT_PREDICTION_WINDOW_MINUTES`), even one from an earlier fault.
- **Base images are pinned by major version only** for `postgres:17-alpine`,
  `python:3.13-slim`, `node:22-alpine` and `nginxinc/nginx-unprivileged:alpine`.
- **Approve and Reject sit side by side.** In the live test one "rejection"
  was really an approval (#66); the confirmation dialog names the verb, but
  it is easy to press the wrong button.

Phase 13:

- **The clouds are SIMULATED.** aws-sim and azure-sim are containers on this
  computer. Their CPU is real; nothing about AWS or Azure is. A real cloud VM
  was **not tested** (see [Adding a real cloud VM later](#adding-a-real-cloud-vm-later-not-tested)).
- **Loki has no Docker healthcheck.** Its image has no shell or wget, so
  `docker compose ps` shows it without "(healthy)". The backend asks Loki's
  `/ready` instead, and the Environments page shows the answer.
- **Only the demo app and the simulated clouds send log lines.** The backend,
  Prometheus and the other containers do not.
- **Lines can be lost** when Loki is down for long (the app's queue holds 1,000
  lines) or at shutdown (the app waits at most 3 s). Evidence is read about
  10 s after an incident opens, so a line that arrives later is not in it.
- ~~The incident report can be made before the restart is verified~~: fixed in
  Phase 14. It now waits up to `REPORT_FIX_WAIT_MINUTES` (20) for the fix to
  finish, and otherwise says "result not known yet".
- **The environment filter of the incident list** looks at the newest 500
  incidents.
- **New Prometheus and Grafana configuration** needs
  `docker compose restart prometheus grafana` after `docker compose up -d --build`
  (the data is kept).
- **Loki version:** `3.7.11` is the release GitHub marks "Latest". A `3.6.x`
  patch was released after it; it is an older line, so it was not used.

Older phases:

- **Approvals use one shared token**, not user accounts. The approver's name
  is recorded but not proven.
- **One backend process.** Two backends at once are not supported.
- **On Windows the "host" is Docker Desktop's Linux VM**, not Windows; memory,
  disk and uptime will not match Task Manager.
- **The model's measured accuracy is low** on this machine's own history
  (see [Limitations](#limitations-read-this-before-quoting-the-accuracy)); the
  thresholds and the trend line do most of the useful work.
- **Right after the stack starts, deployments can be refused for a few
  minutes**: the rising memory and CPU of the start-up look like a trend
  towards the limit, and a predicted failure needs three calm runs to close.
  Start the stack 15 minutes before a demo.
- **The anomaly score can be high at a low CPU reading** when the machine has
  been very quiet, because "unusual for this machine" is measured against its
  own history. It is shown with its reason, but it is a false alarm.
- **Container CPU is not stored per reading**, so the incident report of a
  demo-app incident has no metric chart.
- **The backend cannot create containers** (the proxy forbids it), so the
  three demo versions must exist; `docker compose up -d` creates them.
- **The faults are SIMULATED**: the demo-app's CPU fault and the `v3-broken`
  version. Their effects (CPU use, failed health checks, restarts, rollbacks)
  are real and measured.
- **No HTTPS and no login** on the dashboard: everything is bound to
  `127.0.0.1` and meant for one computer.
- **Phase 9: only 5 of the 13 services have measured uptime** (node-exporter,
  prometheus, demo-app, and since Phase 13 aws-sim-app and azure-sim-app).
  The backend, frontend, PostgreSQL, Grafana, socket-proxy, Alertmanager and
  Loki are not scraped by Prometheus, so they are "not measured"; their status
  can only come from fix times. `docker-host` is never measured:
  when the host is off, nothing runs to measure it.
- **Phase 9: on a laptop, most of 7 days is "no data"** (on 2026-12-24 only
  8.69% of the last 7 days was measured for node-exporter), so the 7-day
  status is often "not enough data" (under 10% measured) even when the
  24-hour uptime is known. This is the honest answer, not a fault.
- **Phase 9: "up" means Prometheus could scrape the target**, not that every
  page of the service works. For demo-app it is v1's or v2's `/metrics`.
- **Phase 9: uptime is limited to what Prometheus keeps** (7 days,
  `--storage.tsdb.retention.time=7d`): an older report period is "no data".
  It is not copied into PostgreSQL.
- **Phase 9: the scrape interval (5 s) is written in two places**,
  `prometheus.yml.template` and `SCRAPE_INTERVAL_SECONDS` in
  [backend/app/cmdb/sla.py](backend/app/cmdb/sla.py). Change both together.
- **Phase 10: advice needs 2 hours of samples first.** Right after Phase 10
  was installed every service was "not enough data", with 0.12 h measured. No
  suggestion in this repository's documents comes from real advice yet.
- **Phase 10: 7 days on a laptop is not a year.** The 95th percentile only
  knows the times the laptop was on. A busy time that was never measured can
  still hit a limit made smaller from this advice: that is why it is advice
  only, with a risk for each change.
- **Phase 10: one stats reading covers about 1 second a minute.** CPU is a
  sample, not an average over the minute. Short bursts (postgres, the backend)
  can be missed or caught, which is why the 95th percentile and the highest are
  shown, not only the average.
- **Phase 10: fault samples are recognised only through incidents.** A
  SIMULATED FAULT that never opened a `container_cpu` incident (a slow fault
  fixed early, or host load from `scripts/demo-load.ps1`) stays in the figures.
- **Phase 10: limits are per container.** demo-app's limits are shared by its
  three versions (`x-demo-version`), so a suggestion for demo-app changes all
  three. "Could be saved" counts each service once.
- **Phase 10: Docker's own CPU for answering the stats calls** (inside Docker
  Desktop's VM) was not measured. Only the backend's side was: about 0.19% of
  one core.
- **Phase 11: events are only measured 5 + 5 + 5 times.** Events kept the
  slowest case at 3.14 s (schedule only: 11.19 s), but the schedule was
  faster in 3 of its 5 trials. See "How much faster?".
- **Phase 11: an event run waits about 1 s on purpose**, to join alerts that
  arrive together (`EVENT_COALESCE_SECONDS`).
- **Phase 11: events and A2A need two secrets in `.env`**
  (`EVENT_WEBHOOK_SECRET` and `A2A_TOKEN`); without them they stay off.
  Checked in Phase 14: both are set and both are on.
- **Phase 11: repeat detection is in memory.** After a backend restart,
  Alertmanager's next resend of a still-firing alert starts one extra run.
- **Phase 11: while a fix is cooling down**, the decision text changes every
  run ("33s to go", "29s to go"), so those runs store all their messages, not
  just a summary (the event log does the same).
- **Phase 11: A2A uses the SDK's in-memory task store**, and the SDK prints
  a deprecation warning about its own legacy tracing.
- **Phase 12: the learning has little real data.** Most of it comes from
  SIMULATED FAULT tests, and only `restart_container` on critical
  container_cpu incidents has enough results for a score.
- **Phase 12: a "verified" success does not prove the fix caused it.** Since
  Phase 13 a restart that began when the metric was already below its
  recovery level is shown as "already recovered before the fix" and not
  counted, and an approved fix is not run at all if the metric has already
  recovered (`not_needed`). A restart at, say, 69.8% that recovers is still
  counted, although the fault might have stopped anyway.
- **Phase 12: a stopped SIMULATED FAULT looks like "cleared by itself"**, so
  the watch-first numbers are too high.
- **Phase 12: ranking never applies with today's playbook** (one enabled rule
  per problem). It is tested only with a separate test playbook.
- **Phase 12: the replay uses today's `playbooks.yml`** (its history is not
  stored), and a predicted failure's risk at the time is not stored.
- **Phase 12: the severity used is the incident's stored severity**, as saved
  in the database.

The older per-phase limitations below still apply.

## Likely review questions

**Why not let the agent run any command the playbook says?**
Because then a typo, or anyone who can edit one YAML file, could run anything
on the machine. The playbook can only *choose* from four actions written in
code; the code checks the target each time.

**How do you prevent a double click from restarting twice?**
`UPDATE ... WHERE status = 'proposed'` is atomic in PostgreSQL. Only the first
request changes the row; the second sees zero rows changed and answers 409.
Execution does the same with `approved -> running`. Tested in
`test_double_approval_runs_the_action_only_once` and `test_api_approve_twice_runs_once`.

**What does `interrupt()` actually do?**
It stops the LangGraph workflow in the middle of a node and saves its state
through the checkpointer (PostgreSQL here). Later, `Command(resume=...)` on the
same `thread_id` continues it. LangGraph runs the paused node again from its
start, which is why that node re-reads the decision from the database.

**Why doesn't the main graph wait for approval?**
It runs every 15 s and must keep monitoring. Waiting there would freeze it for
up to 15 minutes. Each action gets its own small workflow thread instead.

**What happens if the backend crashes?**
Pending approvals are rows plus paused checkpoints in PostgreSQL, so they are
still there and can be approved. An approved action that had not started is
carried on by the ticker. An action that was half-way through the Docker call
is marked failed, "not known whether it happened", and is never repeated
blindly. Tests: `..._survives_a_backend_restart`, `..._just_before_a_crash_...`,
`..._interrupted_mid_run_is_failed_not_repeated`.

**How do you know the fix worked?**
We don't trust Docker's "OK". After 30 s we re-read the same metric from
Prometheus and check that Docker shows the container restarted after the
action. Only then: `succeeded`, and only then is the incident resolved. If
Prometheus cannot be read, it is a failure.

**What if the fix doesn't work?**
The action is `failed`, the incident stays open. After a 120 s cooldown the
agent may try once more; after 2 failed attempts it logs `ESCALATED` and lists
the incident under "Left for a human".

**Why a socket proxy instead of mounting the Docker socket?**
Access to the Docker socket is equivalent to root on the host: it can start a
privileged container. The proxy forwards only four kinds of API call; anything
else gets 403 from the proxy, whatever bug the backend has.

**Is the fault real?**
The *reason* for the load is simulated (a button), the load is real: a busy
loop, fenced to half a core and 128 MB by Docker. The metrics, the restart and
the recovery are all real. That is why it is labelled SIMULATED FAULT.

**What does dry run prove?**
That the agent would pick the right action and target and that every safety
check passes, without changing anything. It ends as `dry_run`, not
`succeeded`, because nothing was fixed.

**Why is memory left to a human?**
There is no safe, general automatic fix: the agent cannot tell which process
to blame. Saying "no playbook matches" is better than guessing.

**How is this tested without Docker?**
A fake Docker (`FakeDocker` in `tests/fakes.py`) answers the same API paths as
the proxy and records every call, so a test can prove that a blocked or
rejected action never reached Docker. The real `DockerClient` code is used.

## Phase 5 review questions

**Why must a human approve a deployment?**
A deployment changes what users get. The agent checks everything it can
measure first; the decision to ship stays with a person. The approval reuses
Phase 4's machinery: LangGraph `interrupt()`, a 15-minute expiry, and the
approver token.

**How do you know a deployment worked?**
Not from Docker's "started". The new version must answer `/health` with
`status: ok` **and its own version number** five times in a row, Docker must
show it running, and Prometheus must really scrape it (`up == 1`) with CPU
below the 70 % warning limit. Only then is the row `succeeded`. Test:
`test_success_starts_new_verifies_then_stops_old`.

**Why check the version number in `/health`?**
So that an old container still answering on that port cannot pass as the new
version.

**What happens when the new version is broken?**
Verification fails (or does not finish within 120 s), the agent starts the
previous version again, stops the broken one, and checks the previous version's
health too. Only then: `rolled_back`. Test:
`test_failed_health_check_rolls_back_automatically`; in the demo, `v3-broken`.

**Is v3-broken a fake failure?**
The *bug* is deliberate (a build flag makes `/health` answer 503), which is
why it is labelled SIMULATED FAULT. The HTTP call, the 503, the detection and
the rollback are all real.

**And if the rollback fails too?**
The deployment ends as `failed`, the error says what failed, and a
**critical incident** (`metric = deployment`) is opened so a human sees it.
The next verified deployment or rollback closes it. Test:
`test_failed_rollback_opens_a_critical_incident`.

**Why are the containers created by hand instead of by the agent?**
Least privilege. Creating containers through the Docker API is as powerful as
root on the host (a container can mount the whole disk). With `POST=0` on the
proxy, the backend can only start and stop the three containers you created,
so even a bug cannot run a new image. The cost is one extra command at setup.

**Why keep the old version running during verification?**
So users are never left with nothing: if the new one fails, the old one is
still serving, and a rollback is instant. It is stopped only after the new
one passed, and never deleted.

**What stops two deployments at the same time?**
The pre-check, and underneath it a partial unique index: the database itself
refuses a second active deployment for the app. Test:
`test_simultaneous_requests_only_one_wins`,
`test_the_database_refuses_a_second_active_deployment`.

**Why block when there is no risk score?**
Unknown is not the same as low. If monitoring or prediction failed, the agent
does not know whether the system is healthy, so it does not deploy.

**What if the backend restarts during a deployment?**
A pending request is still there (checkpoint in PostgreSQL). An approved one is
carried on. One cut off while deploying or verifying is **rolled back**, because
it was never fully verified; a cut-off rollback is finished. Tests:
`test_a_deployment_cut_off_by_a_restart_is_rolled_back`,
`test_a_rollback_cut_off_by_a_restart_is_finished`.

**Why does a deployment go through the orchestrator graph?**
So the router can say no: if a critical incident or predicted failure sends
the run to Remediation, the deploy request is blocked with that reason. The
deploy node in the graph is then a real agent, visible on the dashboard.

**What if the Remediation Agent wants to restart the container mid-deploy?**
It waits: no disruptive proposal on a demo container while a deployment is
active, and no deployment while a remediation is active. Test:
`test_remediation_waits_while_a_deployment_is_active`.

**How is this tested without Docker?**
`FakeDocker` answers the proxy's API (including start and image inspect) and
`FakeDemoApps` answers `/health` like the real v1/v2/v3-broken, so tests run in
seconds and still use the real client, checks and workflow code.

## Phase 6 review questions

**Where does each number in a report come from?**
From one SQL query in [reporting/queries.py](backend/app/reporting/queries.py):
averages and peaks are SQL `AVG` and `MAX`, counts are `COUNT ... GROUP BY`.
Python only puts the results together. `test_reporting_calculations.py` checks
every number against a dataset whose answers were worked out by hand, and in
the live demo the CSV matched a `psql` query exactly.

**What happens when there is no data?**
The section says "No data for this period", never 0. A missing reading is
`NULL` in the database, and SQL's `AVG` skips it, so it cannot pull an average
down. Missing readings show up as **monitoring gaps** instead.

**How do you prevent duplicate reports?**
Each finished period or resolved incident has a key, and the `dedup_key` column
is UNIQUE, so the database refuses a second copy, even from two requests at the
same instant (tested). Asking again returns the existing report. Only an
unfinished (PARTIAL) period has no key, because its numbers still change.

**Why the daily report for yesterday, not today?**
Today is not over, so its numbers would change. The scheduled report is made
once the day is complete (after `REPORT_DAILY_AT`). Today can still be asked for
on demand; it is marked PARTIAL.

**How are time zones handled?**
Everything is stored in UTC. A "day" is midnight to midnight in
`REPORT_TIMEZONE`, converted to UTC with Python's `zoneinfo`. A day in India
starts at 18:30 UTC the day before, and a daylight-saving day in London is 23
or 25 hours: all tested.

**Can a broken report stop monitoring?**
No. Reporting only reads, the graph node catches every error and the run is
saved as usual, and the error is stored on the report row. A test makes report
building crash on purpose and checks that monitoring still saves its snapshot.

**What happens if PostgreSQL goes down while a report is being made?**
The report cannot be saved anywhere, so the API answers `503
database_unreachable`. A report left in `generating` is marked failed after 5
minutes and can be retried. Nothing is made up.

**How do you know a prediction "came true"?**
A prediction counts as followed by an incident when a real incident on the
**same metric** opened within 60 minutes after it (configurable). Incidents with
no prediction before them are counted too, so the report shows both kinds of
miss.

**Why rule-based recommendations instead of AI-written text?**
So every sentence can be checked: each rule is a few lines of code, and its
evidence is printed next to it. A language model could write fluent text that
is not supported by the data.

**Why are PDF and CSV made from the saved data and not re-queried?**
So a downloaded report always matches what was shown, even after old rows are
trimmed or more data arrives.

**How is simulated data labelled?**
Incidents on the demo app (SIMULATED FAULT button), `v3-broken` deployments
(SIMULATED FAULT) and dry-run actions are counted and named in a SIMULATED
section, on the page, in the PDF and in the CSV.

## Roadmap

| Phase | Agent | Status |
|---|---|---|
| 1 | Monitoring | Done |
| 2 | Orchestrator core, PostgreSQL | Done |
| 3 | Predictive | Done |
| 4 | Remediation, with human approval | Done |
| 5 | Deployment, with approval, verification and rollback | Done |
| 6 | Reporting: incident, daily and custom reports, PDF and CSV | Done |
| 7 | Integration, one-command start, end-to-end and failure tests, demo scripts, documentation | Done |
| 8 | Early warning for containers (trend line), SIMULATED SLOW FAULT | Done |
| 9 | CMDB (list of services) and SLA tracking (uptime, fix time) | Done |
| 10 | Resource optimization advice (CPU and memory per service, suggested limits; advice only) | Done |
| 11 | Event-driven runs, agent messages, read-only A2A | Done |
| 12 | Adaptive learning (advice and ranking only) | Done |
| 13 | Environments (local REAL, aws-sim and azure-sim SIMULATED), central logs with Loki | Done (SIMULATED clouds) |
| 14 | Final fix (report waits for the fix's result), full test, documents | Done |
| after 14 | Early-warning track record (read-only; judges the whole warning system) | Done (this version) |

Every agent is now real. Each phase replaced a stub with a real agent that has
the same `run(state)` method, so the graph, the routing and the database never
had to be rebuilt; Phase 6 removed the last one, and `agents/stubs.py` with it.

## Screenshots

Real screenshots of the running stack. Every tab was taken again in Phase 14
(26 December 2026); the failure pictures are from Phase 7. See
[docs/screenshots/README.md](docs/screenshots/README.md) for what each shows
and how it was taken. No token or password is visible in any of them.

| | |
|---|---|
| ![System monitor](docs/screenshots/01-monitor.png) | ![Orchestrator: the agent graph and last run](docs/screenshots/02-orchestrator.png) |
| System monitor | Orchestrator: agent graph, last run, incidents |
| ![Predictions](docs/screenshots/03-predictions.png) | ![Remediation](docs/screenshots/13-remediation-history.png) |
| Predictions: risk scores with reasons, forecasts | Remediation: history (incl. a rejection) and learning |
| ![Deployments](docs/screenshots/05-deployments.png) | ![Reports](docs/screenshots/06-reports.png) |
| Deployments: v2 live, v3-broken rolled back automatically | Reports: list and preview |
| ![Services and SLA](docs/screenshots/18-services-sla.png) | ![Resources](docs/screenshots/19-resources.png) |
| Services & SLA | Resources (advice only) |
| ![Environments](docs/screenshots/20-environments.png) | ![Logs of incident 151](docs/screenshots/22-logs-incident-151.png) |
| Environments: local REAL, two SIMULATED clouds | Logs attached to incident #151 |
| ![Pending approval](docs/screenshots/04-remediation-pending.png) | ![Logs](docs/screenshots/21-logs.png) |
| Phase 7: a proposal waiting for a human | Logs with filters |
| ![Prometheus stopped](docs/screenshots/07-prometheus-down.png) | ![Database stopped](docs/screenshots/08-database-down.png) |
| Prometheus stopped: a clear error, no stale values | PostgreSQL stopped: live metrics continue, stored data shows an error |
| ![Backend restarting](docs/screenshots/09-backend-restarting.png) | ![Prometheus targets](docs/screenshots/10-prometheus-targets.png) |
| Backend restarting: the dashboard says so | Prometheus targets: only the live demo version is up |
