# SynAgents Orchestrator

A multi-agent system for IT operations.

- **Phase 1** collects real system metrics.
- **Phase 2** adds the **orchestrator**: a LangGraph program that reads those
  metrics every 15 seconds, opens and closes incidents, decides which agent
  should handle the situation, and stores everything in PostgreSQL.
- **Phase 3** (this version) adds the **Predictive Failure Agent**: a real
  machine-learning agent that scores the risk of a failure *before* it happens,
  trained with scikit-learn on the history stored in PostgreSQL.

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
| Remediation agent | **Stub. Not implemented - Phase 4** |
| Deployment agent | **Stub. Not implemented - Phase 5** |
| Reporting agent | **Stub. Not implemented - Phase 6** |

A stub only records "I was called". It does **not** restart, fix, deploy or
report anything. Its rows in the activity log carry the status
`not_implemented`, and the dashboard shows them as "stub".

The application contains no simulated data. Made-up numbers exist in exactly
two places, both labelled:

- [backend/tests/fakes.py](backend/tests/fakes.py) - stand-ins so the tests run
  without Docker.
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
                            |   +-> Remediation   (stub)   |        |  agent_actions     |
                            |   +-> Deployment    (stub)   |        |  events            |
                            |   +-> Reporting     (stub)   |        +--------------------+
                            +---------------+--------------+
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

  In Docker:      Node Exporter, Prometheus, Grafana, PostgreSQL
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
  +--- critical incident open ----> remediate  (stub, Phase 4)
  +--- predicted failure open ----> remediate  (stub, Phase 4)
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
| Remaining stub agents | [agents/stubs.py](backend/app/agents/stubs.py) |

The Phase 1 Monitoring Agent is used as it was: `MonitoringAgent.run(state)`
already returned a state update, so `monitor` only wraps it.

Runs never overlap. If you press the button while a scheduled run is going, the
API answers `409 run_in_progress`. If PostgreSQL is down, the run **fails
visibly** (status `failed`, the node it stopped after, and a fix hint). It is
not silently skipped.

## Database tables

Created automatically by the backend the first time it connects (SQLAlchemy
`create_all`), so there is no SQL to run. The data lives in the Docker volume
`postgres-data` and survives restarts. Alembic migrations were not used: new
tables are created automatically, and no existing column has had to change. If
a later phase needs to alter a column, add Alembic then.

| Table | Columns |
|---|---|
| `metrics_snapshots` | timestamp, cpu, memory, disk (percent), network (bytes/s received + sent), load (1-minute average) |
| `incidents` | id, severity (`warning`/`critical`), metric, value, threshold, status (`open`/`resolved`), opened_at, resolved_at |
| `predictions` | id, created_at, run_id, metric, risk (0-100), predicted_time_to_failure (seconds), model_version, driver, reason. **One row per metric per run** |
| `predicted_incidents` | id, metric, severity, risk, reason, predicted_time_to_failure, model_version, status (`open`/`resolved`), opened_at, resolved_at |
| `agent_actions` | id, agent_name, action, details (JSON), status (`not_implemented` for stubs), created_at |
| `events` | id, created_at, run_id, level, source, message, details (JSON) |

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
a password or the poll interval. See [Configuration](#configuration).

**1. Docker services (Prometheus, Grafana, Node Exporter, PostgreSQL)**

```powershell
docker compose up -d
docker compose ps
```

All four should be running, and `postgres` should say `healthy`. Open
<http://localhost:9090/targets>: both targets should be **UP**.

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
| Dashboard (tabs: System monitor, Orchestrator, Predictions) | <http://localhost:5173> |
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
| | the orchestrator routes to remediation (still a Phase 4 stub) |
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
| `invalid_request` | 422 | Bad value, for example an unknown `range` |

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

The default password is for local development only. The database port is bound
to `127.0.0.1`, so other computers cannot reach it.

The two training minimums are deliberately low so the project can be
demonstrated in one sitting. They are a floor, not a recommendation: see
[Limitations](#limitations-read-this-before-quoting-the-accuracy).

Advanced: `PROMETHEUS_URL`, `PROMETHEUS_TIMEOUT_SECONDS`, `DATABASE_URL` and
`POSTGRES_HOST` override the values built from the settings above.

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

The accuracy figures in the tests are **never asserted to be good**. The tests
check that a figure is measured honestly or reported as not measured; what the
number turns out to be is a property of the data, not of the code.

## Folder structure

```text
.env.example                      The one settings file (copy to .env)
docker-compose.yml                Prometheus, Node Exporter, Grafana, PostgreSQL
backend/
  app/
    __main__.py                   `python -m app`: starts the API on BACKEND_PORT
    main.py                       FastAPI routes and error replies
    config.py                     Settings from .env
    limits.py                     The warning and critical limits, in one place
    agents/
      monitoring/                 Phase 1 Monitoring Agent (real)
      predictive_agent.py         Phase 3 Predictive Failure Agent (real)
      stubs.py                    Remediation, Deployment, Reporting (stubs)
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
      models.py                   The six tables
      database.py                 Connection, automatic table creation, errors
      repository.py               All SQL queries
  models/                         The trained model (not in git; made by training)
  tests/
frontend/src/
  App.jsx                         Tabs
  pages/                          MonitorPage, OrchestratorPage, PredictionsPage
  components/                     AgentGraph, RiskGauge, ForecastChart, ...
monitoring/                       Prometheus and Grafana configuration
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
| The demo script says it cannot pull `stress-ng` | It falls back to busybox CPU loops by itself. For memory load too, pre-pull it once with `docker pull colinianking/stress-ng:latest` |

**Fallback if Prometheus cannot reach Node Exporter:** in `docker-compose.yml`,
replace `network_mode: host` with `networks: [monitoring]` under
`node-exporter`, delete the `extra_hosts` lines under `prometheus`, and run
`docker compose up -d`. CPU, memory, disk and uptime stay correct, but the
network card then shows only the traffic of the Node Exporter container.

## Roadmap

| Phase | Agent | Status |
|---|---|---|
| 1 | Monitoring | Done |
| 2 | Orchestrator core, PostgreSQL | Done |
| 3 | Predictive | Done (this version) |
| 4 | Remediation | Not implemented |
| 5 | Deployment | Not implemented |
| 6 | Reporting | Not implemented |

To build a phase, replace its stub in [agents/stubs.py](backend/app/agents/stubs.py)
with a real agent that has the same `run(state)` method - which is exactly what
Phase 3 did to the predictive stub. The graph, the routing and the database
already support it.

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
-->
