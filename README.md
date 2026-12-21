# SynAgents Orchestrator

A multi-agent system for IT operations. **Phase 1** collects real system
metrics. **Phase 2** (this version) adds the **orchestrator**: a LangGraph
program that reads those metrics every 15 seconds, opens and closes incidents,
decides which agent should handle the situation, and stores everything in
PostgreSQL.

## What is real and what is not

| Part | Status |
|---|---|
| Metrics (CPU, memory, disk, network, load, uptime) | **Real**, read from the Linux kernel through Node Exporter and Prometheus |
| Monitoring Agent | **Real** (Phase 1). It is the `monitor` node of the graph |
| Orchestrator graph, incident rules, routing | **Real** (Phase 2) |
| PostgreSQL storage | **Real**. Every row on the dashboard comes from the database |
| Predictive agent | **Stub. Not implemented - Phase 3** |
| Remediation agent | **Stub. Not implemented - Phase 4** |
| Deployment agent | **Stub. Not implemented - Phase 5** |
| Reporting agent | **Stub. Not implemented - Phase 6** |

A stub only records "I was called". It does **not** restart, fix, deploy or
report anything. Its rows in the activity log carry the status
`not_implemented`, and the dashboard shows them as "stub".

The application contains no simulated data. The only made-up numbers are in
[backend/tests/fakes.py](backend/tests/fakes.py), where they are labelled.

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
                            |        | "monitor" node      |        +-----------------+
                            |  LangGraph Orchestrator -----+------->| PostgreSQL :5432|
                            |   |  every 15 s, or on demand|  SQL   |  metrics_snapshots
                            |   +-> Predictive    (stub)   |        |  incidents      |
                            |   +-> Remediation   (stub)   |        |  agent_actions  |
                            |   +-> Deployment    (stub)   |        |  events         |
                            |   +-> Reporting     (stub)   |        +-----------------+
                            +------------------------------+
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
route        Chooses the next agent and writes down the reason.
  |
  +--- critical incident open ---> remediate  (stub, Phase 4)
  +--- warning incident open  ---> predict    (stub, Phase 3)
  +--- manual request         ---> deploy / report / predict (stubs, Phases 5/6/3)
  +--- all normal, or monitoring failed ---> report (stub, Phase 6)
  |
log          Saves the snapshot, incident changes, agent actions and events to
  |          PostgreSQL in ONE transaction (all rows are saved or none).
END
```

**The routing rules** (in [backend/app/orchestrator/rules.py](backend/app/orchestrator/rules.py),
first match wins):

1. Monitoring failed, so the state is unknown: route to `report`. Old incidents
   are not acted on, and no incident is closed because of missing data.
2. Any active incident is **critical**: route to `remediate`.
3. A manual run asked for `predict`, `deploy` or `report`: go there.
4. Any active incident is a **warning**: route to `predict`.
5. Otherwise everything is normal: route to `report`.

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
| Stub agents | [agents/stubs.py](backend/app/agents/stubs.py) |

The Phase 1 Monitoring Agent is used as it was: `MonitoringAgent.run(state)`
already returned a state update, so `monitor` only wraps it.

Runs never overlap. If you press the button while a scheduled run is going, the
API answers `409 run_in_progress`. If PostgreSQL is down, the run **fails
visibly** (status `failed`, the node it stopped after, and a fix hint). It is
not silently skipped.

## Database tables

Created automatically by the backend the first time it connects (SQLAlchemy
`create_all`), so there is no SQL to run. The data lives in the Docker volume
`postgres-data` and survives restarts. Alembic migrations were not used: for a
project with four tables that never change, they add steps without adding
value. If the tables change in a later phase, add Alembic then.

| Table | Columns |
|---|---|
| `metrics_snapshots` | timestamp, cpu, memory, disk (percent), network (bytes/s received + sent), load (1-minute average) |
| `incidents` | id, severity (`warning`/`critical`), metric, value, threshold, status (`open`/`resolved`), opened_at, resolved_at |
| `agent_actions` | id, agent_name, action, details (JSON), status (`not_implemented` for stubs), created_at |
| `events` | id, created_at, run_id, level, source, message, details (JSON) |

A missing reading is stored as `NULL`, never as 0. No snapshot is written when
monitoring failed.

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
| Dashboard (tabs: System monitor, Orchestrator) | <http://localhost:5173> |
| API documentation | <http://localhost:8000/docs> |
| Prometheus | <http://localhost:9090> |
| Grafana | <http://localhost:3000>, login `admin` / `admin`, folder **SynAgents** |

**Stop:** Ctrl+C in the backend and frontend terminals, then
`docker compose down`. This keeps all stored data.

### Reset the database

To delete all stored snapshots, incidents and logs, stop everything and remove
the volumes with `docker compose down --volumes`. This also deletes Prometheus
and Grafana data. The tables are re-created on the next start. Do this if you
change `POSTGRES_USER`, `POSTGRES_PASSWORD` or `POSTGRES_DB` after the first start,
because Postgres only reads them when it creates a new volume.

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

**To see a critical incident on a healthy machine**, create real CPU load and
watch the Incidents table. This starts one busy process per core that Docker
Desktop gives its VM, for 90 seconds:

```powershell
$cores = docker info --format '{{.NCPU}}'
docker run --rm busybox:1.37 sh -c 'for i in $(seq 1 $0); do timeout 90 yes >/dev/null & done; sleep 91' $cores
```

The CPU reading is averaged over 30 seconds, so it rises gradually. After
about 30-40 seconds a **critical** incident opens and the path becomes
`monitor, analyze, route, remediate, log`. The incident resolves about 30
seconds after the load ends. (This was tested on a 14-core VM.) Press Ctrl+C to
stop early; if a load container is ever left running, find it with
`docker ps` and stop it with `docker stop <id>`.

## API

| Endpoint | Returns |
|---|---|
| `GET /api/health` | Status of the backend, Prometheus, Node Exporter and the database. Always HTTP 200 while the backend runs |
| `GET /api/metrics/current` | Latest reading of every metric (live, from Prometheus) |
| `GET /api/metrics/history?range=1h` | Prometheus history for the charts: `15m`, `1h`, `6h`, `24h` |
| `GET /api/metrics/stored?range=1h` | Snapshots saved in PostgreSQL: `15m`, `1h`, `6h`, `24h`, `7d` |
| `POST /api/orchestrator/run` | Runs the graph once and returns the run summary. Optional body `{"intent": "predict" \| "deploy" \| "report"}` |
| `GET /api/orchestrator/status` | Scheduler settings, last run, current state, graph node names |
| `GET /api/orchestrator/graph` | Nodes and edges of the compiled LangGraph |
| `GET /api/incidents?status=open&limit=100` | Incidents, newest first. `status` is optional |
| `GET /api/agent-actions?limit=100` | Agent calls, newest first |
| `GET /api/events?limit=100` | The orchestrator event log, newest first |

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
| `invalid_request` | 422 | Bad value, for example an unknown `range` |

If Prometheus is down, `POST /api/orchestrator/run` still answers 200: the run
completed, and its `monitoring_error` field explains why there are no numbers.
If the **database** is down, the run answers 200 with `"status": "failed"` and
the error, because the orchestrator itself could not finish.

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

The default password is for local development only. The database port is bound
to `127.0.0.1`, so other computers cannot reach it.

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
and [rules.py](backend/app/orchestrator/rules.py). If you change a limit,
change it in all of them.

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
| `test_orchestrator_api.py` | The new endpoints and their error codes |
| `test_api.py` | The Phase 1 endpoints |

## Folder structure

```text
.env.example                      The one settings file (copy to .env)
docker-compose.yml                Prometheus, Node Exporter, Grafana, PostgreSQL
backend/
  app/
    __main__.py                   `python -m app`: starts the API on BACKEND_PORT
    main.py                       FastAPI routes and error replies
    config.py                     Settings from .env
    agents/
      monitoring/                 Phase 1 Monitoring Agent (real)
      stubs.py                    Predictive, Remediation, Deployment, Reporting (stubs)
    orchestrator/
      state.py                    Shared state
      rules.py                    Limits, incident planning, routing decision
      graph.py                    The LangGraph: nodes and edges
      service.py                  Scheduler, manual runs, saving to the database
    db/
      models.py                   The four tables
      database.py                 Connection, automatic table creation, errors
      repository.py               All SQL queries
  tests/
frontend/src/
  App.jsx                         Tabs
  pages/                          MonitorPage, OrchestratorPage
  components/                     AgentGraph, IncidentsTable, ActivityLog, ...
monitoring/                       Prometheus and Grafana configuration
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

**Fallback if Prometheus cannot reach Node Exporter:** in `docker-compose.yml`,
replace `network_mode: host` with `networks: [monitoring]` under
`node-exporter`, delete the `extra_hosts` lines under `prometheus`, and run
`docker compose up -d`. CPU, memory, disk and uptime stay correct, but the
network card then shows only the traffic of the Node Exporter container.

## Roadmap

| Phase | Agent | Status |
|---|---|---|
| 1 | Monitoring | Done |
| 2 | Orchestrator core, PostgreSQL | Done (this version) |
| 3 | Predictive | Not implemented |
| 4 | Remediation | Not implemented |
| 5 | Deployment | Not implemented |
| 6 | Reporting | Not implemented |

To build a phase, replace its stub in [agents/stubs.py](backend/app/agents/stubs.py)
with a real agent that has the same `run(state)` method. The graph, the routing
and the database already support it.

## Screenshots

Take these from your own running stack, save them in `docs/screenshots/`, then
delete this sentence and remove the comment markers around the images below.

<!--
![System monitor](docs/screenshots/dashboard.png)
![Orchestrator page](docs/screenshots/orchestrator.png)
![Incidents and activity log](docs/screenshots/incidents.png)
![Dashboard with the database stopped](docs/screenshots/database-down.png)
-->
