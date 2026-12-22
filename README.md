# SynAgents Orchestrator

A multi-agent system for IT operations.

- **Phase 1** collects real system metrics.
- **Phase 2** adds the **orchestrator**: a LangGraph program that reads those
  metrics every 15 seconds, opens and closes incidents, decides which agent
  should handle the situation, and stores everything in PostgreSQL.
- **Phase 3** adds the **Predictive Failure Agent**: a real
  machine-learning agent that scores the risk of a failure *before* it happens,
  trained with scikit-learn on the history stored in PostgreSQL.
- **Phase 4** (this version) adds the **Remediation Agent with human approval**:
  it proposes a fix from a rule-based playbook, waits for a person to approve
  it, runs it through a locked-down Docker proxy, then re-reads the real metric
  in Prometheus to check that the fix worked. Jump to
  [Remediation](#remediation-agent-phase-4) or the
  [Phase 4 demo](#phase-4-demo-incident--approval--restart--recovery).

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
| Deployment agent | **Stub. Not implemented - Phase 5** |
| Reporting agent | **Stub. Not implemented - Phase 6** |

A stub only records "I was called". It does **not** deploy or
report anything. Its rows in the activity log carry the status
`not_implemented`, and the dashboard shows them as "stub".

The application contains no simulated data. Simulated things exist in exactly
three places, all labelled:

- [backend/tests/fakes.py](backend/tests/fakes.py) - stand-ins (Prometheus,
  Docker, the database) so the tests run without Docker.
- [demo/app/](demo/app/app.py) - the demo-app's **SIMULATED FAULT** button. The
  fault is artificial; the CPU load it causes, the metrics, the restart and the
  recovery are all real.
- [scripts/demo-load.ps1](scripts/demo-load.ps1) - **SIMULATED LOAD**. It makes
  the machine genuinely busy so a prediction has something to predict. The
  *work* is artificial; every measurement taken of it is real.

## Architecture

```text
   Linux kernel (/proc, /sys)
          |
          v
  +----------------+  scraped every 5s  +--------------------+
  | Node Exporter  | <----------------- | Prometheus  :9090  |--------+
  | :9100          |                    | storage + alerts   |        |
  +----------------+                    +--------------------+        |
                                           ^                          | PromQL
                                           | PromQL                   v
                            +------------------------------+   +--------------+
                            | FastAPI backend       :8000  |   | Grafana :3000|
                            |                              |   +--------------+
                            |  Monitoring Agent  (real)    |
                            |        ^                     |
                            |        | "monitor" node      |        +--------------------+
                            |  LangGraph Orchestrator -----+------->| PostgreSQL   :5432 |
                            |   |  every 15 s, or on demand|  SQL   |  metrics_snapshots |
                            |   +-> Predictive    (REAL) <-+--------+  incidents         |
                            |   |     reads history, scores|  reads |  predictions       |
                            |   |     risk, saves forecasts|        |  predicted_incidents
                            |   +-> Remediation   (REAL) --+------->|  agent_actions     |
                            |   |   proposes; approval     |        |  events            |
                            |   |   workflows paused here -+------->|  remediation_actions
                            |   +-> Deployment    (stub)   |        |  checkpoints (LangGraph)
                            |   +-> Reporting     (stub)   |        +--------------------+
                            +----+----------+--------------+
                                 | HTTP     |
                                 v          |   +-------------------------+
                       +--------------------+   | demo-app   :8088        |
                       | socket-proxy :2375 |-->| label remediable=true   |
                       | allows ONLY: read, |   | SIMULATED FAULT button  |
                       | logs, restart, stop|   | /metrics = its own CPU  |---> scraped by
                       +--------------------+   +-------------------------+     Prometheus
                         | /var/run/docker.sock (only this container sees it)
                         v
                       Docker Engine
                                            | joblib
                                            v
                               backend/models/predictive.joblib
                               (StandardScaler + IsolationForest,
                                retrained every 6 hours)
                                     ^
                                     | JSON (/api/...)
                            +------------------+
                            | React      :5173 |
                            +------------------+

  In Docker:      Node Exporter, Prometheus, Grafana, PostgreSQL, socket-proxy, demo-app
  Outside Docker: FastAPI (with the orchestrator inside it), React
  Arrows between services point from the one that asks to the one that answers.
  The orchestrator is not a separate service: it is a background task inside
  the FastAPI process.
```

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
  +--- manual request         ----> deploy / report (stubs, Phases 5/6)
  +--- warning, all normal, or monitoring failed ---> report (stub, Phase 6)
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
4. A manual run asked for `deploy` or `report`: go there.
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
| Remaining stub agents (Phases 5 and 6) | [agents/stubs.py](backend/app/agents/stubs.py) |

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
   |                         |    --> failed      (error, timeout, or verification failed)
   |                         +-----> dry_run      (DRY RUN: nothing changed; NOT a success)
   +--> rejected   a human said no            -- never runs
   +--> expired    no answer in 15 minutes    -- never runs
```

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
   `synagents.remediable=true`. In this project only the demo-app does. The
   label is read from Docker every time, just before acting.
3. **Protected parts are never touched**, labelled or not: anything whose
   name, Compose service or image contains `postgres`, `prometheus`, `backend`,
   `socket-proxy`, `orchestrator`, `grafana` or `node-exporter`.
4. **No Docker socket in the backend.** The backend talks to a
   [socket proxy](https://github.com/linuxserver/docker-socket-proxy) on
   `127.0.0.1:2375`. The proxy is the only container that sees the socket, and
   it forwards only: read container details, read logs, restart, stop.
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
| `agent_actions` | id, agent_name, action, details (JSON), status (`not_implemented` for stubs), created_at |
| `events` | id, created_at, run_id, level, source, message, details (JSON). Since Phase 4 also one row per remediation status change (`source = remediate`) |
| `remediation_actions` (Phase 4) | id, source (`incident`/`predicted`), incident_id, metric, playbook_id, action, target, read_only, reason, risk, expected_effect, attempt, recover_below, dry_run, status, approver, decision_note, proposed_at, expires_at, decided_at, started_at, executed_at, finished_at, metrics_before, metrics_after (JSON), result (JSON), verification (JSON), error. **Rows are never deleted: this is the audit trail** |
| `checkpoints`, `checkpoint_writes`, `checkpoint_blobs`, `checkpoint_migrations` | Created by LangGraph's PostgreSQL checkpointer: the saved state of each paused approval workflow |

A missing reading is stored as `NULL`, never as 0. No snapshot is written when
monitoring failed, and no prediction row either.

**`incidents` and `predicted_incidents` are deliberately separate tables.** An
incident is a limit that really was crossed. A predicted incident is a forecast
that may never come true. Keeping them in one table would make it easy to show
a guess as a fact; the dashboard shows them on different pages.

**`predictions` grows quickly**: five rows per run, which at the default
15-second interval is about 29,000 rows a day. Nothing breaks, but to trim it:

```powershell
docker compose exec postgres psql -U synagents -d synagents -c "DELETE FROM predictions WHERE created_at < now() - interval '7 days';"
```

## Setup

You need:

- Docker with Compose. On Windows, install
  [Docker Desktop](https://www.docker.com/products/docker-desktop/) with the
  WSL 2 option, and **start it** (wait until the whale icon says it is running).
- Python 3.11 or newer
- Node.js 22.12 or newer

The commands are for Windows PowerShell. Use three terminals, each starting in
the project folder.

**0. Settings (optional)**

```powershell
Copy-Item .env.example .env
```

Every setting has a default, so this step is only needed to change a port,
a password or the poll interval, **and to set `APPROVER_TOKEN`**, without which
remediation proposals can be seen but not approved. See [Configuration](#configuration).

**1. Docker services (Prometheus, Grafana, Node Exporter, PostgreSQL, socket proxy, demo-app)**

```powershell
docker compose up -d --build
docker compose ps
```

All six should be running, and `postgres` and `demo-app` should say `healthy`.
Open <http://localhost:9090/targets>: all three targets should be **UP**.

**2. Backend**

```powershell
cd backend
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m app
```

`python -m app` starts the API on `BACKEND_PORT` from `.env`. The orchestrator
starts with it and runs every `POLL_INTERVAL_SECONDS`.

**3. Frontend**

```powershell
cd frontend
npm.cmd install
npm.cmd run dev
```

(`npm.cmd` avoids PowerShell's "running scripts is disabled" error.)

**4. Open**

| Page | Address |
|---|---|
| Dashboard (tabs: System monitor, Orchestrator, Predictions, Remediation) | <http://localhost:5173> |
| demo-app (SIMULATED FAULT button) | <http://localhost:8088> |
| API documentation | <http://localhost:8000/docs> |
| Prometheus | <http://localhost:9090> |
| Grafana | <http://localhost:3000>, login `admin` / `admin`, folder **SynAgents** |

**5. Train the predictive model** (after about an hour of running)

The model needs history, so there is nothing to train on at first: the
Predictions page says so, and the thresholds and trend line work meanwhile.
Once the orchestrator has been running for an hour, press **Retrain model** on
the Predictions page. See [Training the model](#training-the-model).

**Stop:** Ctrl+C in the backend and frontend terminals, then
`docker compose down`. This keeps all stored data.

### Reset the database

To delete all stored snapshots, incidents and logs, stop everything and remove
the volumes with `docker compose down --volumes`. This also deletes Prometheus
and Grafana data. The tables are re-created on the next start. Do this if you
change `POSTGRES_USER`, `POSTGRES_PASSWORD` or `POSTGRES_DB` after the first start,
because Postgres only reads them when it creates a new volume.

The trained model lives outside the database, in `backend/models/`. Deleting
that file simply means there is no model until the next training run; nothing
else breaks.

## Phase 4 demo: incident -> approval -> restart -> recovery

For Windows 10/11 with Docker Desktop, in PowerShell from the project folder.
Allow about 5 minutes.

**1. Set an approver token** (once). In `.env` (copy `.env.example` first):

```powershell
.\backend\.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(24))"
# paste the output after APPROVER_TOKEN= in .env
```

**2. Start everything**, including the socket proxy and the demo-app:

```powershell
docker compose up -d --build
docker compose ps        # six services; postgres healthy, demo-app healthy
```

Open <http://localhost:9090/targets>: `node`, `prometheus` and `containers`
should all be **UP**. Then start the backend and the dashboard as in
[Setup](#setup) (restart the backend if it was running, so it reads the token).

**3. Cause the SIMULATED FAULT.** Open <http://localhost:8088> and press
**SIMULATED FAULT: start CPU load**. (Or: `Invoke-RestMethod -Method Post http://localhost:8088/fault/start`.)
The load is real but fenced in: the container may use half a CPU core.

**4. Watch it happen** on the dashboard, **Remediation** tab:

| After | What you see |
|---|---|
| ~15-30 s | Orchestrator tab: an incident `container_cpu (synagents-demo-app)`, critical |
| one run later | Remediation tab: **Pending approvals** shows `restart_container on synagents-demo-app`, the reason, risk *medium*, the expected effect and a 15-minute countdown. The agent graph shows "1 awaiting approval" under Remediation |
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
- **Survives a restart**: with a proposal pending, stop the backend (Ctrl+C)
  and start it again. The proposal is still there, and Approve resumes the
  same paused workflow from PostgreSQL.
- **Dry run**: set `REMEDIATION_DRY_RUN=true`, restart the backend. Proposals
  and rows say DRY RUN, Approve shows what would happen, nothing restarts,
  and the row ends as `dry_run`.
- **Docker unavailable**: `docker compose stop socket-proxy`. The agent says
  "Docker is unavailable ... nothing is proposed"; an approved action fails
  with "Cannot reach Docker".
- **Check the proxy for yourself**: `curl.exe -X POST http://127.0.0.1:2375/containers/create`
  answers **403**: the proxy refuses anything that is not on its list.

The fault also stops by itself after 10 minutes.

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
- **The model**: version, when it was trained, how many readings it learned
  from, the measured scores (or the reason there are none), and the
  **Retrain model** button. A refused attempt is shown in full.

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

## Using the Orchestrator page

- **Agent graph**: the real graph, read from LangGraph. The boxes and arrows
  of the **last run** are highlighted (thick blue, with a tick on visited
  nodes) and the path is also written as text underneath. Dashed boxes are
  stubs. Dashed arrows are the conditional choices made by `route`.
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
| `POST /api/predict/train` | Trains now. 200 with the new model's details, or **422** with the real numbers if there is too little data |
| `GET /api/remediation/actions?status=&limit=100` | Every remediation action, newest first, with before/after metrics and verification (Phase 4) |
| `GET /api/remediation/pending` | Proposals waiting for a human with `seconds_left`, incidents "left for a human", and the settings (dry run, approvals enabled) |
| `POST /api/remediation/{id}/approve` | Header `X-Approver-Token`, body `{"approver": "name", "note": "optional"}`. Runs the action after replying, then verifies it |
| `POST /api/remediation/{id}/reject` | Same header and body. The action will never run |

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
| `FRONTEND_PORT` | 5173 | `npm run dev` |
| `BACKEND_PORT` | 8000 | `python -m app`, and the dashboard's proxy |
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
| `DOCKER_PROXY_PORT` | 2375 | The socket proxy on this computer (Docker, and the backend) |
| `DEMO_APP_PORT` | 8088 | The demo-app's page |
| `APPROVAL_TIMEOUT_MINUTES` | 15 | A proposal expires after this |
| `VERIFY_WAIT_SECONDS` | 30 | Wait before re-reading the metric |
| `ACTION_TIMEOUT_SECONDS` | 60 | An action running longer is failed |
| `REMEDIATION_COOLDOWN_SECONDS` | 120 | Gap between two actions on one container |
| `REMEDIATION_MAX_ATTEMPTS` | 2 | Failed attempts per incident before escalating to a human |

The default password is for local development only. The database port is bound
to `127.0.0.1`, so other computers cannot reach it.

The two training minimums are deliberately low so the project can be
demonstrated in one sitting. They are a floor, not a recommendation: see
[Limitations](#limitations-read-this-before-quoting-the-accuracy).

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
| `test_orchestrator.py` | The whole graph: path taken for each route, rows saved, stubs labelled, Prometheus down, database down, overlapping runs |
| `test_orchestrator_api.py` | The Phase 2 endpoints and their error codes |
| `test_features.py` | Feature engineering: missing readings dropped not filled, gaps breaking the series, a mostly-missing metric dropped, warm-up rows counted |
| `test_forecast.py` | The fitted line, the predicted crossing time, and every case where a forecast is refused (scattered, flat, falling, too far away) |
| `test_risk.py` | The three signals, worst-score-wins, "not scored" instead of 0, the wording of each reason |
| `test_trainer.py` | Labelling, the time-based split, real evaluation, and each "not enough data" refusal including the flat-data one |
| `test_predictive_api.py` | The prediction endpoints, training, the 422 refusal with its counts, and training while the database is down |
| `test_api.py` | The Phase 1 endpoints |
| `test_remediation_rules.py` | Playbook selection, a playbook with a non-allowlisted action refused, risk floors, allowlist and label blocking, protected containers, path-like names, the temp-folder rules, dry run, every `decide()` rule (duplicates, rejected, 2 attempts, cooldown), the Phase 3 database upgrade, and the PostgreSQL checkpointer wrapper |
| `test_remediation_flow.py` | End to end with a fake Docker: proposal pauses the workflow, monitoring not blocked, approve -> verified success -> incident resolved, double approval runs once, reject, expiry, resuming after a restart (pending and approved), an action interrupted mid-run is not repeated, failed verification and escalation, Docker unavailable (proposing and executing), Prometheus down while verifying, timeout, dry run, read-only auto-run, and every API error code |

The accuracy figures in the tests are **never asserted to be good**. The tests
check that a figure is measured honestly or reported as not measured; what the
number turns out to be is a property of the data, not of the code.

## Folder structure

```text
.env.example                      The one settings file (copy to .env)
docker-compose.yml                Prometheus, Node Exporter, Grafana, PostgreSQL, socket-proxy, demo-app
backend/
  app/
    __main__.py                   `python -m app`: starts the API on BACKEND_PORT
    main.py                       FastAPI routes and error replies
    config.py                     Settings from .env
    limits.py                     The warning and critical limits, in one place
    agents/
      monitoring/                 Phase 1 Monitoring Agent (real)
      predictive_agent.py         Phase 3 Predictive Failure Agent (real)
      remediation_agent.py        Phase 4 Remediation Agent (real): decides and proposes
      stubs.py                    Deployment, Reporting (stubs, Phases 5 and 6)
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
      graph.py                    The LangGraph: nodes and edges
      service.py                  Scheduler, retraining, saving to the database
    db/
      models.py                   The seven tables
      database.py                 Connection, automatic table creation, errors
      repository.py               All SQL queries
  models/                         The trained model (not in git; made by training)
  playbooks.yml                   The remediation rules (Phase 4)
  tests/
frontend/src/
  App.jsx                         Tabs
  pages/                          MonitorPage, OrchestratorPage, PredictionsPage, RemediationPage
  components/                     AgentGraph, PendingApprovals, ActionHistory, RiskGauge, ...
monitoring/                       Prometheus and Grafana configuration
demo/
  app/                            The demo-app container (SIMULATED FAULT button, /metrics)
  scratch/                        The one folder clean_temp_files may empty
scripts/
  demo-load.ps1                   SIMULATED LOAD, for a live demonstration
```

## Troubleshooting (Windows / Docker Desktop)

| Problem | What to do |
|---|---|
| `docker` is not recognized | Install Docker Desktop, start it, then open a **new** terminal |
| `error during connect` / `cannot find the file specified` / `docker daemon is not running` | The engine is not running. Start Docker Desktop and wait until it says "Engine running". Check with `docker info` |
| Docker Desktop says "WSL 2 installation is incomplete" or will not start | Open PowerShell as administrator and run `wsl --update`, then `wsl --set-default-version 2`, and restart Docker Desktop. If virtualization is off, enable "Intel VT-x" or "SVM" in the BIOS |
| `Ports are not available: ... bind: Only one usage of each socket address` (port conflict) | Another program uses that port. Find it with `netstat -ano \| findstr :5432` (use your port), then look up the PID in Task Manager > Details. Easier: pick a free port in `.env` (for example `POSTGRES_PORT=5433`) and run `docker compose up -d` again. A local PostgreSQL service on Windows is the usual cause of 5432 conflicts |
| Windows reserves some port ranges, so a port fails although nothing uses it | Run `netsh interface ipv4 show excludedportrange protocol=tcp`. Choose a port outside the listed ranges |
| `npm run dev` says the port is in use | Change `FRONTEND_PORT` in `.env`. The dashboard refuses to silently pick another port |
| Backend: `[Errno 10048]` address already in use | Change `BACKEND_PORT` in `.env` and restart the backend (and `npm run dev`, which reads it too) |
| The dashboard shows "database_unreachable" | Run `docker compose ps`. If `postgres` is missing, run `docker compose up -d`. If it is running, the port or password in `.env` differs from the one used when the volume was first created (see **Reset the database**) |
| `password authentication failed for user` | The volume was created with different credentials. Use the old values in `.env`, or reset the database |
| Everything works, but the dashboard says "Cannot reach the backend API" | The backend is not running, or `BACKEND_PORT` differs between terminals. Restart both after editing `.env` |
| Docker Desktop is slow, or the machine is out of memory | Docker Desktop's WSL 2 VM can take half of your RAM. Limit it in `%UserProfile%\.wslconfig` (`[wsl2]` then `memory=3GB`), run `wsl --shutdown`, restart Docker Desktop |
| Docker cannot read files in `monitoring/` | OneDrive may have moved them online-only. Right-click the project folder > "Always keep on this device", or move the project out of OneDrive (this also stops it syncing `node_modules`) |
| Dashes for the first 30 seconds | Normal: a rate needs at least two readings |
| Target `node` is DOWN | Run `docker compose logs node-exporter`. On Linux, a firewall may block containers from reaching port 9100 on the host |
| Docker reports that the address pool overlaps | Another network uses 172.28.0.0/24. Change the subnet, gateway and `extra_hosts` address in `docker-compose.yml` |
| pip or npm fail on the college network | Set the proxy (`$env:HTTPS_PROXY = "http://..."`) or use a mobile hotspot. Image downloads from Docker Hub can also be slow: wait, or retry `docker compose pull` |
| `.venv\Scripts\python` fails with "running scripts is disabled" | Call the `python.exe` directly as shown above (do not use `Activate.ps1`) |
| The Predictions page says no model is trained | Expected until an hour of history exists. Press **Retrain model**; if it refuses, the message gives the real counts |
| Training is refused although the stack ran all day | The orchestrator only stores a snapshot while it is running, and a sleeping laptop stores nothing. Check `GET /api/model/info` - `last_attempt` shows the usable rows and the span |
| `pip install` of scikit-learn takes a long time or fails | It is a large wheel. Retry on a faster network; on an unusual Python version there may be no wheel and it would have to compile, so use Python 3.11-3.13 |
| Remediation tab: "Approvals are switched off" | Set `APPROVER_TOKEN` in `.env` and restart the backend |
| Approve answers `invalid_approver_token` | The token typed in the dashboard differs from `.env`. It is remembered per browser tab; close the tab to type it again |
| "Docker is unavailable ... socket proxy at http://127.0.0.1:2375" | `docker compose up -d socket-proxy`, then `docker compose logs socket-proxy`. If port 2375 is taken (Docker Desktop's "Expose daemon on tcp://localhost:2375" setting), set `DOCKER_PROXY_PORT=2376` in `.env` and restart Docker services and the backend |
| Target `containers` is DOWN in Prometheus | `docker compose up -d --build demo-app`, then `docker compose logs demo-app` |
| The fault does not open an incident | Check <http://localhost:8088/metrics> shows `synagents_container_cpu_usage_seconds_total`. If it is missing, the container cannot read its cgroup (unusual on Docker Desktop); `docker compose logs demo-app` says why |
| A proposal is "Blocked by a safety rule" | The target lacks `synagents.remediable=true` or is a protected part of the system. This is by design |
| The demo script says it cannot pull `stress-ng` | It falls back to busybox CPU loops by itself. For memory load too, pre-pull it once with `docker pull colinianking/stress-ng:latest` |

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

## Roadmap

| Phase | Agent | Status |
|---|---|---|
| 1 | Monitoring | Done |
| 2 | Orchestrator core, PostgreSQL | Done |
| 3 | Predictive | Done |
| 4 | Remediation, with human approval | Done (this version) |
| 5 | Deployment | Not implemented |
| 6 | Reporting | Not implemented |

To build a phase, replace its stub in [agents/stubs.py](backend/app/agents/stubs.py)
with a real agent that has the same `run(state)` method - which is exactly what
Phase 3 did to the predictive stub and Phase 4 did to the remediation stub. The
graph, the routing and the database already support it.

## Screenshots

Take these from your own running stack, save them in `docs/screenshots/`, then
delete this sentence and remove the comment markers around the images below.

<!--
![System monitor](docs/screenshots/dashboard.png)
![Orchestrator page](docs/screenshots/orchestrator.png)
![Incidents and activity log](docs/screenshots/incidents.png)
![Risk gauges](docs/screenshots/predictions.png)
![Forecast chart with the projected line](docs/screenshots/forecast.png)
![Model info, with the measured scores](docs/screenshots/model-info.png)
![Training refused, with the real counts](docs/screenshots/not-enough-data.png)
![Dashboard with the database stopped](docs/screenshots/database-down.png)
![Pending approval with countdown](docs/screenshots/pending-approval.png)
![Action history with before/after metrics](docs/screenshots/action-history.png)
-->
