<<<<<<< HEAD
# SynAgents Orchestrator - Phase 1: Monitoring Foundation

A monitoring stack that collects **real** system metrics (CPU, memory, disk,
network and uptime), stores them, checks them against alert limits and shows
them live in a web dashboard.

The application contains no simulated data. The only made-up numbers are in
[backend/tests/test_api.py](backend/tests/test_api.py), where they are labelled.

## Architecture

```text
   Linux kernel (/proc, /sys)
          |
          v
  +----------------+  scraped every 5s  +--------------------+
  | Node Exporter  | <----------------- | Prometheus  :9090  |
  | :9100          |                    | storage + alerts   |
  +----------------+                    +--------------------+
                                           ^              ^
                                    PromQL |              | PromQL
                                           |              |
                            +------------------+   +----------------+
                            | FastAPI    :8000 |   | Grafana  :3000 |
                            | Monitoring Agent |   +----------------+
                            +------------------+
                                     ^
                                     | JSON, every 5s
                            +------------------+
                            | React      :5173 |
                            +------------------+

  In Docker:      Node Exporter, Prometheus, Grafana
  Outside Docker: FastAPI, React
  Arrows between services point from the one that asks to the one that answers.
```

| Part | Job |
|---|---|
| Node Exporter | Publishes the kernel's counters as text |
| Prometheus | Collects and stores the values, answers PromQL queries, checks alert rules |
| Monitoring Agent | Runs the PromQL queries and returns clean data or a clear error |
| FastAPI | Makes the agent available over HTTP |
| React | Live cards, history charts and status banner |
| Grafana | Ready-made dashboard for deeper exploration |

## Which machine is being measured?

| You run Docker on | The metrics describe |
|---|---|
| Linux (Docker Engine) | Your computer |
| Windows or macOS (Docker Desktop) | **The Linux virtual machine that Docker Desktop runs in, not Windows or macOS** |

Node Exporter reads the Linux kernel, and on Windows the only Linux kernel is
the one in Docker's virtual machine. The numbers are real measurements of that
machine, but memory, disk and uptime **will not match Windows Task Manager**.
The dashboard shows the measured host's name and kernel under its title.

## Setup

You need:

- Docker with Compose. On Windows, install
  [Docker Desktop](https://www.docker.com/products/docker-desktop/) with the
  WSL 2 option, and start it.
- Python 3.11 or newer
- Node.js 22.12 or newer

The commands below are for Windows PowerShell. Use three terminals, each
starting in the project folder.

**1. Monitoring stack**

```powershell
docker compose up -d
docker compose ps
```

All three services should be running. Open <http://localhost:9090/targets>:
both targets should be **UP**.

**2. Backend**

```powershell
cd backend
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m uvicorn app.main:app
```

On Linux or macOS, use `.venv/bin/python` instead.

**3. Frontend**

```powershell
cd frontend
npm.cmd install
npm.cmd run dev
```

(`npm.cmd` avoids PowerShell's "running scripts is disabled" error. On Linux or
macOS, use `npm`.)

**4. Open**

| Page | Address |
|---|---|
| Dashboard | <http://localhost:5173> |
| API documentation | <http://localhost:8000/docs> |
| Prometheus alerts | <http://localhost:9090/alerts> |
| Grafana | <http://localhost:3000>, login `admin` / `admin`, folder **SynAgents** |

To choose another Grafana login, copy `.env.example` to `.env` and edit it
before the first start.

**Stop:** press Ctrl+C in the backend and frontend terminals, then run
`docker compose down`. Add `-v` to also delete the stored metrics.

## API

| Endpoint | Returns |
|---|---|
| `GET /api/health` | Status of the backend, Prometheus and Node Exporter. Always HTTP 200 while the backend runs; read `status` (`ok` or `degraded`) |
| `GET /api/metrics/current` | Latest reading of every metric |
| `GET /api/metrics/history?range=1h` | Points for the charts. `range` is `15m`, `1h`, `6h` or `24h` |

A missing reading is `null`, never `0`. Every error has the same format:

```json
{
  "error": {
    "code": "prometheus_unreachable",
    "message": "Cannot connect to Prometheus at http://127.0.0.1:9090.",
    "hint": "Start it with: docker compose up -d"
  }
}
```

| Code | HTTP | Meaning |
|---|---|---|
| `prometheus_unreachable` | 503 | Prometheus is not running |
| `prometheus_timeout` | 504 | Prometheus took too long |
| `prometheus_bad_response` | 502 | Prometheus rejected the query, or something else is on that port |
| `node_exporter_down` | 503 | Prometheus runs but gets no metrics |
| `no_history` | 503 | Nothing is stored for that time range |
| `invalid_request` | 422 | Unknown `range` |

Backend settings (environment variables): `PROMETHEUS_URL` (default
`http://127.0.0.1:9090`) and `PROMETHEUS_TIMEOUT_SECONDS` (default `4`).

## How to verify the metrics are real

**1. Compare with the kernel.** These commands skip Prometheus and read the
same machine directly:

```powershell
docker run --rm busybox:1.37 free -m
docker run --rm busybox:1.37 cat /proc/uptime
docker run --rm busybox:1.37 uname -r
```

- `free`: `total`, and `total - available`, match the Memory card
- `/proc/uptime`: the first number is seconds since start, as on the Uptime card
- `uname -r`: the kernel version shown under the dashboard title

**2. Create load and watch the CPU card rise.** This keeps two cores busy for
60 seconds:

```powershell
docker run --rm busybox:1.37 timeout 60 sh -c "yes > /dev/null & yes > /dev/null"
```

With 8 cores, expect about 25 percentage points more. The rise takes up to 30
seconds, because CPU usage is averaged over 30 seconds.

**3. Read the raw source**, before any of our code touches it:

```powershell
docker compose exec prometheus wget -qO- http://node-exporter:9100/metrics
```

**4. Break it.** With the dashboard open, run `docker compose stop prometheus`.
Within a few seconds the banner turns red and every number becomes a dash.
Bring it back with `docker compose start prometheus`. The charts keep a gap for
longer outages.

## How each metric is calculated

All queries are in
[backend/app/agents/monitoring/queries.py](backend/app/agents/monitoring/queries.py).

| Metric | Method |
|---|---|
| CPU | 100% minus the share of time all cores were idle |
| Memory | 1 - available / total. Memory used as cache counts as available, because Linux can free it |
| Disk | 1 - available / size, for the largest disk. `df` can differ slightly, because it treats space reserved for root differently |
| Network | Bytes per second over real network cards, excluding loopback and Docker's virtual ones |
| Uptime | Current time minus boot time |

CPU and network come from counters that only go up, so `rate()` turns them into
a speed.

## Alerts

Defined in [monitoring/prometheus/alerts.yml](monitoring/prometheus/alerts.yml).

| Alert | Condition | Must last |
|---|---|---|
| HighCpuUsage | CPU > 85% | 2 minutes |
| HighMemoryUsage | Memory > 90% | 2 minutes |
| HighDiskUsage | Any disk > 90% | 5 minutes |
| NodeExporterDown | Metrics cannot be collected | 30 seconds |

Alerts are visible in Prometheus only. Sending notifications would need
Alertmanager, which is not part of Phase 1.

The dashboard draws the same limits from
[frontend/src/thresholds.js](frontend/src/thresholds.js). If you change a limit,
change it in both files, and in the Grafana dashboard JSON.

## Tests

```powershell
cd backend
.venv\Scripts\python -m pytest
```

The tests do not need Docker: they replace Prometheus with a labelled stand-in.
They cover the healthy case, every error code above, and the rule that a missing
value stays `null`.

## Folder structure

```text
docker-compose.yml               Prometheus, Node Exporter, Grafana
backend/
  app/
    main.py                      FastAPI routes and error replies
    config.py                    Settings
    agents/monitoring/           The Monitoring Agent (does not use FastAPI)
      agent.py                   health(), current(), history(), run()
      queries.py                 All PromQL
      prometheus_client.py       Calls the Prometheus HTTP API
      models.py                  Shape of the returned data
      errors.py                  MonitoringError
  tests/test_api.py
frontend/
  src/
    App.jsx                      Page layout
    api.js                       Calls to the backend
    format.js                    Numbers to readable text
    thresholds.js                Alert limits drawn on the page
    hooks/usePolling.js          Repeats a request every few seconds
    components/                  StatusBanner, MetricCard, HistoryChart
monitoring/
  prometheus/                    prometheus.yml, alerts.yml
  grafana/                       Provisioning files and dashboard JSON
docs/screenshots/
```

## Plugging into LangGraph later

`MonitoringAgent.run(state)` already has the shape of a LangGraph node: it
receives the shared state and returns the part to update. A later phase can add
it like this:

```python
graph.add_node(agent.name, agent.run)
```

Failures are returned as `{"ok": False, "error": {...}}` rather than raised, so
other agents can react to them. LangGraph itself is not installed or used in
Phase 1.

## Screenshots

Take these from your own running stack, save them in `docs/screenshots/`, then
delete this sentence and remove the comment markers around the images below.

<!--
![Dashboard](docs/screenshots/dashboard.png)
![Dashboard with Prometheus stopped](docs/screenshots/dashboard-error.png)
![Grafana](docs/screenshots/grafana.png)
![Prometheus targets](docs/screenshots/prometheus-targets.png)
![Prometheus alerts](docs/screenshots/prometheus-alerts.png)
-->

## Troubleshooting

| Problem | What to do |
|---|---|
| `docker` is not recognized | Install and start Docker Desktop, then open a new terminal |
| Port already in use | Close the program using 3000, 5173, 8000 or 9090 |
| Dashes for the first 30 seconds | Normal: a rate needs at least two readings |
| Target `node` is DOWN | Run `docker compose logs node-exporter`. On Linux, a firewall may block containers from reaching port 9100 on the host |
| `node` is DOWN and the logs look fine | See the fallback below |
| Docker reports that the address pool overlaps | Another network uses 172.28.0.0/24. Change the subnet, gateway and `extra_hosts` address in `docker-compose.yml` |
| Docker cannot read files in `monitoring/` | OneDrive may have moved them online-only. Move the project out of OneDrive, which also stops it syncing `node_modules` |

**Fallback if Prometheus cannot reach Node Exporter:** in `docker-compose.yml`,
replace `network_mode: host` with `networks: [monitoring]` under
`node-exporter`, delete the `extra_hosts` lines under `prometheus`, and run
`docker compose up -d`. CPU, memory, disk and uptime stay correct, but the
network card then shows only the traffic of the Node Exporter container.
=======
# synagents-orchestrator
Intelligent multi-agent system for dynamic IT operations monitoring, predictive failure detection, remediation, deployment, and reporting.
>>>>>>> 3c1c7b8de74f85f3492d6c31d43a6abb88d4ce35
