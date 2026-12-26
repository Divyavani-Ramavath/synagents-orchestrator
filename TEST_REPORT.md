# Test report

The real test results of every phase, from Phase 7 to Phase 14 (the final
phase), oldest first. The Phase 14 results are at the end; a short version is
in [docs/FINAL_SUMMARY.md](docs/FINAL_SUMMARY.md).

## Phase 7

Real results of the Phase 7 integration, end-to-end, failure, clean-install
and security tests, run on 23 December 2026 (times in UTC). Nothing here is
estimated; every figure comes from a test run's output. Where a run failed,
the failure and its cause are given.

**SIMULATED** marks the two deliberate faults: the demo-app's CPU fault
button and the `v3-broken` version. Their effects (CPU use, failed health
checks, restarts, rollbacks) were real and measured.

## Environment

| | |
|---|---|
| Computer | Windows 11 Home, Docker Desktop (engine 29.10.2, containerd image store), Compose 5.8.1 |
| Measured host | Docker Desktop's Linux VM (kernel 6.18.58.1-microsoft-standard-WSL2), 7.5 GiB memory |
| Backend tests | Python 3.13 (`backend/.venv`), pytest |
| Dashboard tests | Node.js 22.20, `node --test` |
| Browser checks | Headless Microsoft Edge, 1366 × 768, through `playwright-core` |
| Main stack | Compose project `synagents`, default ports, existing data kept (765 metric snapshots, 8 incidents and 6 deployments at the start) |
| Clean-install stack | Compose project `synagentsfresh` in a separate folder, all ports different (15173, 18000, 19090, 13000, 15432, 19100, 18088-18090), subnet 172.29.0.0/24 |

## Summary

| Test | Result |
|---|---|
| 1. Integration: all 5 agents in the LangGraph graph, no stubs | **Pass** |
| 2. Backend unit tests | **363 passed**, 0 failed (343 at the start of Phase 7; 20 added) |
| 2. Dashboard unit tests | **5 passed**, 0 failed (new) |
| 3. End-to-end on the main stack | **Pass** after fixes (first runs found 3 bugs, see below) |
| 3. End-to-end on the clean install | **56 passed, 0 failed** (first run 33 passed, 5 failed: 1 bug + start-up risk, see below) |
| 4. Failure: Prometheus stopped | **Pass** (one bug found and fixed) |
| 4. Failure: PostgreSQL stopped | **Pass** |
| 4. Failure: backend restarted with an approval pending | **Pass** |
| 5. Clean install from a separate folder | **Pass**: started with the two documented commands, `demo-check` READY first time |
| 6. Security | **Pass**: no secret in the code or the git history |
| 7. Dashboard: console errors on every tab | **None** (3 full passes); only the expected "503" resource errors during the outage tests |
| 8. demo-check / demo-reset | **Pass** (reset tested for real only on the clean install) |
| Bugs found and fixed | **7**, each with a test that fails without the fix |

## 1. Integration check

Read before changing code: `backend/app/orchestrator/graph.py` wires
monitor → analyze → predict → route → {remediate, deploy, report} → log, and
each node calls a real agent class (`MonitoringAgent`, `PredictiveAgent`,
`RemediationAgent`, `DeploymentAgent`, `ReportingAgent`).

- No stub code remains: `agents/stubs.py` was removed in Phase 6. A stale,
  git-ignored `stubs.cpython-313.pyc` cache file was left in
  `backend/app/agents/__pycache__/` and was deleted.
- Checked at run time on both stacks by `e2e_check.py health` ("graph: X is a
  real agent" for all five) and by `demo-check.ps1` ("All 5 agents are in
  the LangGraph graph").

**Missing before Phase 7** (listed before any change): the backend and
dashboard ran outside Docker in two extra terminals, the demo-app needed
three more commands, there was no one-command start, no `TEST_REPORT.md`, no
demo check or reset script, and the README still described the manual setup.

## 2. Unit tests

```text
cd backend; .venv\Scripts\python -m pytest -q      ->  363 passed in 59.70s
cd frontend; npm.cmd test                          ->  tests 5, pass 5, fail 0
```

New tests (all pass; each bug test was checked to fail with the fix removed):

| File | Tests |
|---|---|
| `backend/tests/test_deployment_reconcile.py` (new) | 10 |
| `backend/tests/test_demo_app.py` (new) | 3 |
| `backend/tests/test_deployment_flow.py` | +3 |
| `backend/tests/test_deployment_checks.py` | +2 |
| `backend/tests/test_reporting_service.py` | +1 |
| `backend/tests/test_predictive_api.py` | +1 |
| `frontend/tests/forecastRows.test.mjs` (new) | 5 |

No test was deleted, skipped or weakened.

## 3. End-to-end tests on the running stack

Script: [scripts/e2e_check.py](scripts/e2e_check.py), run inside the backend
container against the real services:
`Get-Content scripts\e2e_check.py | docker compose exec -T backend python - <steps>`.

### Main stack (`synagents`)

| Run | Steps | Result | Notes |
|---|---|---|---|
| A | health, predict | 14/14 pass | Model v11, trained on 677 samples; every risk score had a reason |
| B | health, reject, deploy, report, incident | 41 pass, 4 fail | 3 deploy fails = **bug 3** (every version "made from an OLDER build"). 1 fail was in the test script itself (it compared unrounded values with the report's 3-decimal values); the script was corrected |
| C | incident (earlier) | 11 pass, 1 fail | **Bug 2**: report #11 was made while action #37 was still running |
| D | health, deploy | health pass; deploy refused | Refused with "Predicted failure on: cpu (risk 51/100)" right after a CPU-heavy rebuild. Correct behaviour, see Limitations |
| E | deploy (after fixing bug 3) | **12/12 pass** | below |

**Incident flow** (run B, after the fix of bug 2), SIMULATED fault on
`synagents-demo-v1`:

| Step | Result |
|---|---|
| SIMULATED FAULT started | 200 |
| Incident opened from Prometheus readings | #43, critical |
| Proposal, waiting for a human | #39 `restart_container`, risk medium; nothing restarted before approval |
| Approval; a second approval | 200; second refused with 409 `not_pending` |
| Container really restarted | `StartedAt` changed |
| Recovery verified from Prometheus | **succeeded**, CPU **99.95 % → 4.42 %** (must be below 70 %) |
| Incident resolved, report made by itself | yes; report #14 created 05:18:36, *after* action #39 finished at 05:18:33 |
| Report matches the database | incident times, limit, action status and before/after values |
| Duration | 74 s from fault to verified recovery |

**Rejecting a fix runs nothing** (run B): proposal #38 rejected → status
`rejected`, `started_at` empty, container `StartedAt` unchanged, incident
"left for a human"; it resolved after the fault was stopped by hand.

**Deployment flow** (run E):

| Deployment | Result |
|---|---|
| #39 v1 → v2 | **succeeded**, 5/5 health checks; v1 stopped and kept for rollback |
| #40 v2 → v3-broken (SIMULATED FAULT) | health check 1 **failed** with `HTTP 503: SIMULATED FAULT`, **rolled back automatically**, v2 passed 5/5 again and kept serving |
| #41 v2 → v1 | **succeeded**, 5/5 |

**Prediction** (run A): five risk scores, each 0-100 with a reason, for
example "Memory is at 30.1% and rising by +0.34% per minute, which reaches its
90% limit in about 3 hours". When there was no model the message was "No
model has been trained yet … Training needs at least 60 minutes of stored
metrics" (clean install).

**Report numbers match the database** (run B, report #12, 6 hours): readings
35 = 35; CPU average/peak 3.311/33.906 = SQL; memory and disk average/peak
equal; incidents by severity, remediation actions by status, deployments by
status, blocked requests and risk scores (count, average, peak) equal to
independent SQL; PDF and CSV downloaded.

### Clean install (`synagentsfresh`)

First run, straight after the start: **33 passed, 5 failed**.

- 3 deploy fails: refused with "Risk 98/100 is at or above the limit 60.
  Highest: memory". Memory rose quickly in the first minutes after the start.
  The refusal is the designed behaviour; it is listed under Limitations.
- 2 fails: after "stop the SIMULATED FAULT" the incident never resolved. Cause:
  **bug 5** (the fault's workers ignored the stop). Found here because the
  main stack's tests had cleared the fault by restarting the container.

After fixing bug 5 and rebuilding: **56 passed, 0 failed** (health 12,
predict 2, deploy 12, reject 6, incident 13, report 11). Highlights:
incident #3 CPU **99.78 % → 4.45 %**, verified, report #5 made automatically,
80 s end to end; v3-broken failed check 1 and rolled back to v2; report #6
matched SQL on 84 readings and 420 risk scores.

## 4. Failure tests

One at a time on the main stack, each service restored and recovery checked
before the next. Screenshots are in [docs/screenshots/](docs/screenshots/).

| Test | What the dashboard and API showed | Recovery |
|---|---|---|
| `docker compose stop prometheus` | `/api/health` "degraded", Prometheus down; `/api/metrics/current` 503 "Cannot connect to Prometheus"; System monitor: red banner and dashes, no old values; Orchestrator: "Monitoring failed … Start it with: docker compose up -d"; Predictions: "No current risk score: the last orchestrator run could not make one. Cannot connect to Prometheus …" (after the fix of **bug 6**: before, the last stored score was shown as "Risk right now") | `docker compose start prometheus`: health ok within 40 s, a fresh score from the last run |
| `docker compose stop postgres` | `/api/health` "degraded", database down; incidents, actions, deployments and reports answer 503 `database_unreachable` "Cannot use the database at postgres:5432/synagents" with the fix; live metrics kept coming from Prometheus (truly live); every stored-data panel showed the error | `docker compose start postgres`: health ok, all endpoints 200, metric snapshots written again without restarting the backend |
| Backend stopped and started with proposal #40 pending | While down, the dashboard showed "Cannot reach the backend API. It may be starting or restarting…" (nginx's 503 JSON); nothing was restarted | Back in about 7 s; proposal #40 still pending with the same ID; approving it restarted the container and verification **succeeded** (CPU 99.95 % → 4.48 %); incident #44 resolved; report #15 made after the action finished |

## 5. Clean install

1. Cloned the repository into a separate folder and applied the uncommitted
   Phase 7 changes (the files you will commit).
2. `copy .env.example .env`, then changed only `COMPOSE_PROJECT_NAME`, every
   port, the monitoring subnet and `APPROVER_TOKEN`.
3. `docker compose up -d --build`: all containers started in **118 s**.
4. `demo-check.ps1`: **READY FOR THE DEMO (0 warnings)** first time; exactly
   one live version (v1), all 5 agents, the proxy refused a container create
   with 403.
5. End-to-end tests as above.
6. Removed afterwards with `docker compose -p synagentsfresh down -v` and its
   five images. The main stack's volumes (`synagents_postgres-data`,
   `synagents_prometheus-data`, `synagents_grafana-data`) were never touched.

## 6. Security check

| Check | Result |
|---|---|
| Secrets in the code | None. Only development placeholders: `POSTGRES_PASSWORD=synagents_dev_password` (in `.env.example` and the Compose defaults), Grafana `admin`/`admin`, and `test-approver-token` in the tests |
| Secrets in the git history | **None found** in all 11 commits: no token patterns (`ghp_`, `sk-`, `AKIA`, private keys), `.env` never committed, and the real `APPROVER_TOKEN` appears in no commit |
| `.env` ignored | Yes (`.gitignore` line 173); `APPROVER_TOKEN` is empty in `.env.example` |
| Only allowlisted actions run | Remediation: 4 actions in code, label `synagents.remediable=true` required, protected names refused (unit tests). Deployment: 3 allowlisted versions with labels |
| Backend has no Docker socket | Confirmed by `demo-check.ps1`: no `docker.sock` mount in the backend; a "create container" request through the proxy, from inside the backend, answers **403**. Phase 7 also stopped publishing the proxy's port 2375 on the computer |
| Ports | All bound to `127.0.0.1` |

## 7. Dashboard

- Three full passes over all six tabs in headless Edge with **no console
  errors, page errors or failed requests**. During the outage tests the only
  console entries were the browser's own "Failed to load resource: 503",
  which is the error being displayed.
- A regression introduced while fixing bug 7 ("DEFAULT_HORIZON_MINUTES
  is not defined") was caught by this check and fixed before anything else.
- Changes: larger base font (106-112 %) for projectors, consistent table
  alignment, scrollable long tables, a warning style for old or restored
  scores, the open tab kept in the address (`#reports`), and the forecast
  "now" label kept inside the chart.

## 8. Demo scripts

- `scripts/demo-check.ps1`: clean install READY with 0 warnings (exit 0).
  Main stack at the end of testing: READY with **2 warnings**: "Predicted
  risk 86/100 is at or above DEPLOY_MAX_RISK 60, so deployments are refused
  now" and "Open predicted failure(s): #28 memory". Memory had risen from
  about 21 % to 30 % while the second (clean-install) stack ran in the same
  Docker VM. The check reported it rather than hiding it.
- `scripts/demo-reset.ps1`:
  - `-Preview` on the main stack: would delete 6 incidents, 7 actions,
    9 deployments, 101 events, 9 reports, 16 paused workflows. **Not run for
    real on the main stack**, to keep your data.
  - Real run on the clean install: answering anything but `RESET` cancelled
    with nothing changed; with `RESET` it deleted 3 incidents, 3 actions,
    3 deployments, 40 events, 5 reports and 6 workflows, kept the metric
    snapshots (89 → 91, still growing) and risk scores (445 → 455), restarted
    the backend, and `demo-check` was READY afterwards.

## Bugs found and fixed

| # | Bug | Found by | Fix | Test |
|---|---|---|---|---|
| 1 | `docker compose up` started all three demo versions; with none "live", every deployment was blocked | One-command start | `DeploymentService.reconcile()` stops versions no deployment made live (fresh install keeps v1) | `test_deployment_reconcile.py` (10) |
| 2 | Automatic incident report made while the fix was still verifying; it showed "running" forever | E2E run C | Reports wait for the incident's actions to finish | `test_the_automatic_report_waits_until_the_fix_has_finished` |
| 3 | Every deployment blocked as "OLDER build" after a rebuild (containerd gives each build a new image ID) | E2E run B | Compare image content, not IDs | 3 in `test_deployment_flow.py`, 2 in `test_deployment_checks.py` |
| 4 | `docker stop` of the demo app took 10 s and ended with SIGKILL (137) | Timing the rollback | SIGTERM handler | `test_demo_app.py` (2) |
| 5 | After fix 4, stopping the SIMULATED FAULT did not stop it; the incident never resolved | Clean-install E2E | Workers reset SIGTERM to the default, and are reaped | `test_a_fault_worker_does_not_inherit_the_sigterm_handler` |
| 6 | Prometheus down: the last stored score was still shown as "Risk right now" | Failure test | No current score without a fresh run; restored and old scores labelled | `test_an_old_score_is_never_shown_as_current_while_prometheus_is_down` |
| 7 | Forecast axis labels like "999999%" when a trend went below 0 | Browser check | Clamp projections to 0-100 | `forecastRows.test.mjs` (5) |

Bug 5 was caused by the fix for bug 4, which was made earlier in Phase 7.
Also fixed: `demo-check.ps1` first reported READY while an open predicted
failure would have refused deployments; it now checks for that.

## Known limitations seen in testing

- **Deployments can be refused for several minutes after the stack starts**
  or after heavy rebuilds (risk 98 on the clean install, 51 and 86 on the main
  stack). The risk is computed from real rising readings; a predicted failure
  needs 3 calm runs to close. Start the stack 15 minutes before a demo.
- **The model's measured accuracy is poor**: the latest model (v16, 751
  readings) raised 2 alarms on 216 held-back readings, both false, and missed
  all 91 readings that came before an incident (0 % precision, 0 % recall).
  The dashboard shows these figures.
- The anomaly part of the risk can be high at a low reading when the machine
  has been very quiet.
- One shared approval token; one backend process; local only (no HTTPS).
- Deployment IDs can have gaps (seen on the main stack: #6, then #39); the
  cause was not investigated.

## Not tested

- Linux or macOS hosts, and Docker Desktop with the classic (non-containerd)
  image store.
- A real multi-hour demo; the longest continuous run was about 1.5 days of
  stored history from earlier phases.
- The screenshots listed as "still to take" in
  [docs/screenshots/README.md](docs/screenshots/README.md).

## Phase 8: early warning for containers

Tested 2026-12-24 on Windows 11, Docker Desktop, after applying the patch
`early-warning.patch` (commit `e74eead`).

| Check | Result |
|---|---|
| Patch | `git apply --check` passed; applied with `git am`, 31 files changed |
| Backend tests | `cd backend; .venv\Scripts\python -m pytest -q`  ->  **381 passed in 111.36s** |
| Rebuild | `docker compose up -d --build --force-recreate` succeeded |
| Live version | v1 (from `/api/deployments/versions`); v2 and v3-broken were already stopped (exited) |
| Health | backend, Prometheus, node-exporter and database all "up"; dashboard (5173), demo app (8088), Prometheus (9090) and Grafana (3000) answered HTTP 200 |
| New score | `/api/predictions/current` lists `container_cpu` for `synagents-demo-v1` (4.6%, risk 5.5, normal) |
| Demo app | The SIMULATED SLOW FAULT button is on the v1 page |

**Live early-warning test: not run yet.** The SIMULATED SLOW FAULT was not
pressed on this machine, so there is no measured warning time, restart or
recovery here. The only measured figures are the ones in the README, from a
4-core Linux test machine.

The container early warning comes from the trend line fitted to the last
5 minutes of the container's CPU, not from the Isolation Forest. The model
was not changed or improved; it is now scored only on incidents for metrics it
reads (host metrics).

## Phase 9: CMDB and SLA tracking

Tested 2026-12-24 on Windows 11, Docker Desktop, branch `phase-9-cmdb-sla`
(from `main` at `2c58c27`, after PR #8 was merged).

| Check | Result |
|---|---|
| Backend tests | `cd backend; .venv\Scripts\python -m pytest -q`  ->  **431 passed in 58.73s** (388 older tests, all still passing, plus 43 new in `test_cmdb.py` and `test_sla.py`) |
| Dashboard | `npm run build` succeeded (only Vite's chunk-size warning); `npm test`  ->  5 passed, 0 failed |
| Rebuild | `docker compose up -d --build` succeeded; backend and frontend were recreated |
| Live version | v1 (from `/api/deployments/versions`). Compose started v2 and v3-broken; the backend stopped them by itself, so both were already "exited" and nothing had to be stopped by hand |
| Health | every service up; backend and frontend healthy; dashboard (5173) answered HTTP 200 |
| CMDB seeding | `/api/services` lists 9 services, `seed_error` empty; table `services` created 2026-12-24 12:55:35 |
| History kept | after the rebuild: incidents 31 (oldest 2026-12-21 15:51), events 13237, metrics_snapshots 2865. Only the new table was added |

### Live SLA table (`/api/sla`, 2026-12-24, 7-day window 12-17 12:56 to 12-24 12:56 UTC)

| Service | Uptime 24 h | Uptime 7 d | Fix times | Status |
|---|---|---|---|---|
| docker-host | not measured | not measured | 14 incidents: 13 met, 1 missed | breached |
| node-exporter | 100.0% of 23.45% measured | 99.99% of 8.69% measured | none | not enough data |
| prometheus | 100% of 23.45% measured | 100% of 8.69% measured | none | not enough data |
| demo-app | 99.803% of 23.49% measured | 95.764% of 6.83% measured | 17 incidents, all met | met |
| grafana, postgres, socket-proxy, backend, frontend | not measured | not measured | none | not enough data |

Most of the 7 days is "no data" because the laptop and Prometheus were off.
That time is not counted as uptime or downtime. The status is judged on 7
days, and under 10% measured counts as "not enough data". demo-app's measured
share is lower because the `containers` scrape job has existed for less of the
window. It made 8252 scrapes of v1 in 7 days, and 8252 x 5 s / 604800 s = 6.82%.

### Checked by hand

**Uptime, node-exporter, 7 days.** The API gave 52560 s measured, 52555 s up,
5 s down and 552240 s no data, which is 8.69% measured and 99.99% uptime.
Prometheus instant queries at time 1798116960 (the window's end):
`count_over_time(up{job="node"}[604800s])` = 10512 scrapes and
`sum_over_time(...)` = 10511 successful. By hand: 10512 x 5 s = 52560 s
measured, 52560 / 604800 = 8.69%, and 10511 / 10512 = 99.990%. **Match.**

**Fix time, incident #3** (cpu, critical, docker-host, target 15 min). Opened
2026-12-21 17:29:44.782163, resolved 2026-12-22 01:35:20.601123. psql
`EXTRACT(EPOCH FROM resolved_at - opened_at)` = 29135.818960 s
(8 h 5 min 35.8 s). The API gave `fix_seconds` 29135.8, "missed". **Match.**

### Not tested live

- Editing a service from the dashboard with the real approver token. The
  token was not used for you; the edit, the 401/403 refusals and the events
  row are covered by unit tests.
- A deployment switch on the live stack while watching demo-app's uptime.
  This is covered by a unit test only.
- The SLA section of a PDF generated on the live stack. It is covered by unit
  tests that read the PDF text.

## Phase 10: resource optimization advice

Tested 2026-12-24 on Windows 11, Docker Desktop, branch
`phase-10-resource-optimization` (from `main` at `481a4bc`, after PR #9 was
merged). **Advice only:** nothing in this phase changes a container's limits or
`docker-compose.yml`, and `docker-compose.yml` was not modified.

| Check | Result |
|---|---|
| Proxy test, first | Read-only `GET /containers/{name}/stats?stream=false` through socket-proxy: HTTP 200 (demo-v1, backend, and stopped demo-v2). `GET /containers/json` filtered to the project: HTTP 200. Both use the existing `CONTAINERS: 1`; **no new permission** |
| What the probe showed | A stopped container answers 200 with empty stats, so it is skipped and never saved as 0. With no limit, stats reports the machine's memory (8059691008 bytes) as "limit", so limits are read from `HostConfig` instead |
| Backend tests | `cd backend; .venv\Scripts\python -m pytest -q`  ->  **466 passed in 108.05s** (all 431 older tests still pass, plus 35 new in `test_resources.py`) |
| Dashboard | `npm run build` succeeded (only Vite's chunk-size warning); `npm test`  ->  5 passed, 0 failed |
| Rebuild | `docker compose up -d --build` succeeded. Compose started demo-v2 and demo-v3-broken; the backend stopped them by itself within about 20 s. Live version: v1. Nothing was stopped by hand |
| Health | backend, frontend, postgres and prometheus "healthy"; grafana, node-exporter, socket-proxy and demo-v1 up; `/api/health` "ok"; dashboard (5173) HTTP 200 |
| History kept | After the rebuild: incidents 31 (oldest 2026-12-21 15:51), events 14372, metrics_snapshots 3148, services 9, reports 40. Only the new table `resource_samples` was added |
| Collector live | 8 containers read per minute (frontend, backend, grafana, node-exporter, prometheus, postgres, demo-v1, socket-proxy); demo-v2 and demo-v3-broken reported as stopped, with no rows. One collection took 2.28-2.47 s |
| Advice live | Every service "not enough data": 0.12 h measured, 2 h needed. **No real suggestion exists yet**; none is quoted anywhere |
| Daily report | Report #104 (2026-12-24, so far) has the "Resources (advice only)" section in the data and the PDF (checked by reading the PDF) |

### Compared with `docker stats --no-stream`

Our reading came first, then `docker stats` about 2 seconds later (2026-12-24
13:58 UTC):

| Container | Ours | `docker stats` |
|---|---|---|
| synagents-demo-v1 | CPU 0.03% (0.0003 cores), memory 31.48 MiB | CPU 0.02%, memory 31.62 MiB / 128 MiB |
| synagents-postgres-1 | CPU 0.00%, memory 48.25 MiB | CPU 13.31%, memory 49.27 MiB / 7.506 GiB |

demo-v1 matches. Postgres memory is about 1 MiB lower because docker counts
the active file cache and we do not. Postgres CPU cannot be compared from one
reading each: every tool measures its own 1-second window, and postgres works
in short bursts.

### Bug found by this comparison, and fixed

The first rule subtracted all of cgroup "file" from memory. Postgres showed
19.06 MiB against docker's 50.06 MiB. Its "file" (41.11 MiB) held 29.73 MiB of
**shared memory** (its shared buffers), which the kernel cannot give back.
The rule is now `usage - (file - shmem)`, which gives 49.62 MiB from the same
reading. It has a test (`test_shared_memory_is_not_cache_and_stays_counted`).
The 4 collections made with the old rule (13:53:54 to 13:56:54 UTC) are still
stored, because history is not deleted. Their postgres memory is too low
(18.07-20.03 MiB). They only make that service's average lower, cannot raise a
suggestion, and are deleted with everything else after 7 days.

A second bug: the first live build never started the collector. One line in
`main.py`'s startup had not been changed, and the unit tests do not run the
app's startup. Found because no samples appeared; fixed, and samples now arrive
every minute.

### The collector's own CPU

10 real collections (8 containers each, real socket proxy, throw-away
in-memory SQLite) in a separate process inside the backend container, measured
with `getrusage`, run twice:

| Run | CPU per collection | At one collection a minute |
|---|---|---|
| 1 | 115.7 ms | 0.193% of one core |
| 2 | 113.0 ms | 0.188% of one core |

Inside the running backend, the whole process used 0.46 s of CPU during one
collection. Other work at the same moment is included, so that is only an upper
bound. Docker's own CPU for answering the stats calls (in Docker Desktop's VM)
was **not measured**.

### Not tested live

- Real advice (too big / too small / about right / no limit set) on this
  machine: it needs 2 hours of samples, and there were 0.12 h. Each result type
  is covered by unit tests with made-up samples.
- Leaving out SIMULATED FAULT samples on the live stack (no fault was started
  during this test); covered by a unit test.
- A headless-browser check of the new Resources tab for console errors. The
  dashboard was built and served (HTTP 200), and `/api/resources` answered
  through it, but the tab was not opened in a browser by me.

## Phase 11: event-driven runs, agent messages and A2A

Tested 2026-12-24 to 2026-12-26 on Windows 11, Docker Desktop, branch
`phase-11-events-a2a` (from `main` at `e725606`, after PR #10 was merged).
`.env` was not edited or printed: for the live tests the two new secrets were
random values given to Docker Compose through the shell only.

Versions used: **A2A specification v1.0.0** (a2a-protocol.org) and the official
**a2a-sdk 1.4.1** (`a2a-sdk[http-server]==1.4.1`). A dry-run install next to
`requirements.txt` showed no conflict and `pip check` said "No broken
requirements found", so nothing was forced. Alertmanager: **v0.35.1**.

| Check | Result |
|---|---|
| Backend tests | `cd backend; .venv\Scripts\python -m pytest -q`  ->  **524 passed in 75.81s** (all 466 older tests still pass, plus 58 new: 32 in `test_events.py`, 11 in `test_agent_messages.py`, 15 in `test_a2a.py`). 6 older assertions counted 9 CMDB services and were changed to 10, because alertmanager is a new service |
| Dashboard | `npm run build` succeeded (only Vite's chunk-size warning); `npm test`  ->  5 passed, 0 failed |
| Config checks | `amtool check-config alertmanager.yml`  ->  SUCCESS; `promtool check rules alerts.yml`  ->  SUCCESS, 13 rules (5 old, 8 new) |
| Rebuild | The first `docker compose up -d --build` failed: Docker Hub timed out on `nginxinc/nginx-unprivileged:alpine` (a network error, as with the first Alertmanager pull). The second run succeeded. Prometheus was restarted (`docker compose restart prometheus`, data kept) to load the new rules |
| Health | alertmanager, backend, frontend, postgres and prometheus "healthy"; demo-v1, grafana, node-exporter and socket-proxy up |
| Wiring | Prometheus: groups `event-thresholds` (interval 5 s, 8 rules), `system-thresholds` and `container-thresholds` (15 s); active Alertmanager `http://alertmanager:9093`. Ports: alertmanager `127.0.0.1:9093`, backend `127.0.0.1:8000` |
| Webhook protection | Through the dashboard (5173): `POST /api/events/alertmanager`  ->  404, `/api//events/alertmanager`  ->  404. Directly with no secret  ->  401. Alertmanager's own calls  ->  202 (backend log) |
| Live events | 36 alerts received, 0 repeats, 26 event runs, 0 failed; no traceback and no ERROR in the backend log for the 30 minutes of testing |
| A2A live | The SDK client got "Health: ok. Prometheus up, node-exporter up. CPU 1.5%, memory 23.3%, disk 5.9% ..." and "Incident report #107 (ready ...)". "restart the demo app"  ->  the read-only answer. No token  ->  401 |
| CMDB | 10 services after the rebuild, alertmanager added. `services.yml` only got lines added at the end. No service had been edited from the dashboard, so there were no edits to keep |
| Approvals | During the 15 test incidents: 1 restart proposal waiting for a person (no approver), 1 read-only diagnostics action run on its own (as before). No disruptive action ran |
| History kept | incidents 48 (oldest 2026-12-21 15:51), events 16247, metrics_snapshots 3591, reports 58, resource_samples 959. Only the new table `agent_messages` (336 rows) was added |

### Time from crossing the limit to the incident opening

Method: start the real SIMULATED FAULT on demo-v1 (`POST /fault/start`), wait
for the new container_cpu incident, stop the fault, wait until it is calm,
repeat. **Crossing** = the first second (1 s steps, `query_range`) at which the
backend's own container_cpu query is over 70%. **Opened** = `opened_at` in
PostgreSQL. The run that opened it is found by its saved finish time. The
script was `measure_latency.py` (kept outside the project).

| Set | Trial 1 | 2 | 3 | 4 | 5 | Average | Slowest |
|---|---|---|---|---|---|---|---|
| Events on, fixed start | 0.94 (event) | 1.29 (event) | 1.34 (event) | 0.25 (schedule) | 0.56 (event) | 0.88 s | 1.34 s |
| Schedule only (Alertmanager stopped), random 0-15 s start | 0.43 | 5.09 | 0.59 | 11.19 | 0.96 | 3.65 s | 11.19 s |
| Events on, random 0-15 s start | 1.20 (event) | 1.26 (event) | 1.19 (event) | 1.23 (event) | 3.14 (event) | 1.60 s | 3.14 s |

All in seconds. The random start was added after the first set, because trials
about 30 s apart could fall into step with the 15 s schedule; the third set
repeats "events on" the same way as the schedule-only set.

What it means:

- With events, the slowest case was 3.14 s; with the schedule only, 11.19 s.
- But the schedule only was **faster than events in 3 of 5 trials**. Prometheus
  gets a new reading every 5 s and the schedule (15.08 s apart, measured) is
  about 3 of those steps, so a scheduled run comes roughly 0.5, 5.5 or 10.5 s
  after a crossing. That matches the measured 0.43 / 0.59 / 0.96, 5.09 and 11.19 s.
- An event run waits about 1 s on purpose (`EVENT_COALESCE_SECONDS=1`), so
  events were never under about 1.2 s with a random start.
- 5 trials per set is a small sample; the averages are not a strong result.

### Not tested live

- An alert storm on the live stack (covered by a unit test: 1000 alerts in 40
  calls  ->  1 run).
- The 7-day deletion on the live database (no message is older than 7 days
  yet); covered by a unit test.
- A headless-browser check of the new Orchestrator sections for console
  errors. The dashboard was built and served, and the new API endpoints
  answered through its nginx, but the page was not opened in a browser by me.
- Memory and disk event rules: only container_cpu was crossed live. The other
  six rules were loaded by Prometheus (checked) but did not fire.

## Phase 12: adaptive learning for remediation decisions

Tested 2026-12-26 on Windows 11, Docker Desktop, branch
`phase-12-adaptive-learning` (from `main` at `4387d71`, after PR #11 was
merged). `.env` was not edited or printed. **Much of the history used here
comes from tests with the SIMULATED FAULT on the demo app.**

| Check | Result |
|---|---|
| Backend tests | `cd backend; python -m pytest -q`  ->  **555 passed in 104.87s** (all 524 older tests still pass, plus 31 new in `test_learning.py`). No older test was changed |
| Test data | Rankings between several rules use a separate test playbook (3 rules, written to pytest's temporary folder) and an in-memory SQLite test database. No invented result was written to the real database |
| Dashboard | `npm run build` succeeded (only Vite's chunk-size warning); `npm test`  ->  5 passed, 0 failed |
| Rebuild | `docker compose up -d --build` succeeded first time. alertmanager, backend, frontend, postgres, prometheus and demo-v1 "healthy"; grafana, node-exporter and socket-proxy up (no health check); demo-v2 and demo-v3-broken exit after starting, as before |
| New table | `learning_decisions` created by the backend at start-up. No existing table was changed |
| API | `GET /api/learning`  ->  200, directly and through the dashboard's nginx (5173) |
| History kept | incidents 50 (oldest 2026-12-21 15:51), predicted_incidents 47, remediation_actions 29, agent_messages 689. learning_decisions: 1 (the live test's proposal) |

### Checked by hand: one real situation

**incident / container_cpu / critical / demo-app**, action `restart_container`,
before the live test (read from the database, then from `/api/learning`):

- Verified successes: 8 (actions 1, 37, 39, 40, 51, 52, 54, 55; each
  `succeeded` with `verification.passed = true`). Verified failures: 0.
- Not scored: 4 rejected (2, 38, 53, 57; shown separately), 3 expired (3, 42, 60).
- Score = (8 + 1) / (8 + 2) = **0.9000**.
- 95% range = 0.9 +/- 1.96 x sqrt(0.9 x 0.1 / 10) = 0.9 +/- 0.1859 = **0.7141 to
  1.0859, kept at 1.0**.
- The API gave score 0.9, low 0.7141, high 1.0, which is the same.

### Live test: one SIMULATED FAULT, approved by a person

`POST /fault/start` on demo-v1 at about 04:52:50 UTC. Incident #146 (critical,
container_cpu) opened at 04:52:57; proposal **#61** (`restart_container`,
medium risk) was made at 04:52:58 with its advice saved in
`learning_decisions`. The pending approval showed: *"restart_container worked 8
of 8 times in this situation (score 0.90, 95% range 0.71-1.00)"* and *"Consider
watching first: 19 of 27 past incidents like this cleared with no fix (median
10 s)"*. The same text was in the Remediation agent's messages. **The user
approved #61 on the Remediation tab with their own token** at 05:07:42; it was
verified at 05:08:12 (passed: running, restarted, CPU 5.4% < 70%).

| restart_container, incident / container_cpu / critical / demo-app | Before | After |
|---|---|---|
| Verified successes / failures | 8 / 0 | **9 / 0** |
| Rejected (not scored) | 4 | 4 |
| Expired (not counted) | 3 | 3 |
| Score | 0.9000 | **0.9091** = 10 / 11 |
| 95% range | 0.7141 to 1.0 | **0.7392** to 1.0 |
| Came back within 10 min | 3 of 8 | 3 of 9 |
| Watch first: cleared with no fix | 19 of 27 (median 10 s) | 19 of 28 (median 10 s) |
| learning_decisions: total / changed / ranked | 0 / 0 / 0 | 1 / 0 / 0 |

**Honest note about this result.** The SIMULATED FAULT stops by itself after
`FAULT_MAX_SECONDS` (600 s). It stopped at about 05:02:50, and the incident
closed at 05:02:54, about 5 minutes before the approval. When the restart ran,
the CPU was already 4.7%. The restart was still "verified", because the
verification checks the state after the fix, not what caused it. Looking back,
3 of the 10 verified restarts (#52 at 37.5%, #58 at 3.1% and #61 at 4.7%)
began below their recovery level. These still count as successes; the rule
was not changed in this phase. After the restart, `/status` said
`fault_active: false`.

### Replay of the real history

`docker compose exec backend python -m app.learning.replay` (read-only).
Every past proposal, in time order, with only what was known just before it:

| | |
|---|---|
| Proposals replayed | 28 (before the live test) |
| Would have changed the choice | **0** |
| Ranked between rules / blocked | 0 / 0 |
| Had enough data for a score | 6 (restart_container from action 52 onwards) |
| Would have advised "watch first" | 6 (all on read-only diagnostics) |
| Most enabled rules matching one problem | 1 |

So the honest answer is **no**: with today's playbook, learning would not have
changed any decision, because no problem has two enabled rules to rank. The
replay uses today's `playbooks.yml` (its history is not stored).

### Bug found while checking, and fixed

The service of a situation came from the incident's target and fell back to
the action's target. Predicted "load" problems have no target, so those with a
diagnostics action were filed under `demo-app` and the others under "no
service". Now the action's target is used only when the incident row itself
is missing, the same as the advisor. Read-only diagnostics are never scored,
so no score changed.

### Not tested live

- A ranking between several enabled rules (the real playbook has none; tested
  with the test playbook only).
- A rejection followed by a new proposal for the same incident, and a
  database error during a real proposal (unit tests only).
- A headless-browser check of the new Learning section and the "What past
  results say" box for console errors. The dashboard was built and the API
  answered through its nginx; the user saw the box when approving #61.

## Phase 13: environments (SIMULATED clouds) and central logs

Tested 2026-12-26 on Windows 11, Docker Desktop, branch
`phase-13-multi-cloud-logs` (from `main` at `db4e887`, after PR #12 was
merged). `.env` was not edited or printed. **aws-sim and azure-sim are
SIMULATED clouds**: containers on this computer. No cloud account or cloud
service was used.

| Check | Result |
|---|---|
| Backend tests | `cd backend; python -m pytest -q`  ->  **632 passed in 100.07s**. 566 after part A (555 older + 11 in `test_recovery_check.py`), then 32 in `test_environments.py` and 34 in `test_logs.py`. Older tests changed only where a count grew because of the new services (`test_cmdb.py`, `test_sla.py`, `test_resources.py`: 10 -> 13 services) |
| Dashboard | `npm run build` succeeded (only Vite's chunk-size warning); `npm test`  ->  5 passed, 0 failed |
| Rebuild | `docker compose up -d --build`: the first try failed with a Docker Hub DNS error (`registry-1.docker.io: no such host`), the retry succeeded. alertmanager, backend, frontend, postgres, prometheus, demo-v1, aws-sim and azure-sim "healthy"; grafana, node-exporter, socket-proxy and loki up (no health check; Loki's `/ready` answered `ready`); demo-v2 and demo-v3-broken stopped by the backend, as before |
| New config | Prometheus and Grafana read their new files only after `docker compose restart prometheus grafana` (data kept). Then: job `cloud-sim` with aws-sim and azure-sim up, labelled `environment` and `provider`; `count(up{job="node"})` = 1; Grafana's log: `inserting datasource from configuration name=Loki uid=loki` |
| Loki retention | Loki's `/config`: `retention_enabled: true`, `delete_request_store: filesystem`, `retention_period: 1w` (168 h) |
| New table | `incident_log_evidence` created by the backend at start-up. No existing table was changed |
| Socket proxy | Permissions unchanged (a test compares them); the Docker socket is mounted only in socket-proxy |

### Part A: not run or counted when already recovered

Learning counts for **incident / container_cpu / critical / demo-app**,
`restart_container`, from `GET /api/learning`:

| | Counted | Successes | Score | 95% range | Already recovered before the fix |
|---|---|---|---|---|---|
| Before | 9 | 9 | 0.9091 | 0.7392 to 1.0 | not shown |
| After | 7 | 7 | 0.8889 | 0.6836 to 1.0 | 2 (#52, #61) |

predicted / container_cpu / warning: 1 of 1 became 0 of 0, with 1 already
recovered (#58). No stored row was changed.

### Memory (`docker stats --no-stream`)

| Container | Before (MiB) | After (MiB) | Change |
|---|---|---|---|
| loki | - | 60.37 | +60.37 |
| aws-sim | - | 19.14 | +19.14 |
| azure-sim | - | 30.84 | +30.84 |
| grafana | 255.00 | 268.60 | +13.60 |
| backend | 206.70 | 208.80 | +2.10 |
| prometheus | 84.89 | 57.21 | -27.68 (it had just restarted; it will grow again) |
| the other 6 | 144.31 | 146.24 | +1.93 |
| **Total** | **690.90** | **791.20** | **+100.30** |

### Live test: SIMULATED FAULT on aws-sim, approved by a person

| Time (UTC) | What happened |
|---|---|
| 06:34:12 | `POST /fault/start` on aws-sim (port 8091). Just before: local CPU 1.5%, aws-sim 4.5%, azure-sim 4.7%, 0 open incidents |
| 06:34:20.97 | Incident **#147** opened: container_cpu, critical, synagents-aws-sim, environment aws-sim, service aws-sim-app |
| 06:34:25.97 | Proposal **#62** `restart_container` |
| 06:37:50.21 | **Approved by the user on the Remediation tab** with their own token |
| 06:37:50.28 | Started. CPU read again just before: **100.0** (fault still running, so it was run, not "not needed") |
| 06:37:51.04 | Restarted (new StartedAt 06:37:50.83) |
| 06:37:56.05 | Incident #147 resolved |
| 06:38:21.07 | **succeeded**, verification: PASS running, PASS started again, PASS container_cpu 4.6 below 70 |

- **local and azure-sim were not affected**: no incident or action on them
  after 06:30 apart from #147 / #62; demo-v1 (StartedAt 06:31:17) and
  azure-sim (06:31:16) were not restarted (restart count 0). During the fault:
  local CPU 5.4% with 0 open incidents, azure-sim 4.9% with 0 open incidents.
- **Learning stays separate**: aws-sim-app has its own situation (1 success);
  demo-app stayed at 7 successes, 2 already recovered.
- **The fault was stopped** by the restart: `/status` said
  `fault_active: false`; `POST /fault/stop` afterwards answered
  `{"stopped": false}` (nothing left to stop).
- **The automatic incident report (#125)** said: *"Environment aws-sim
  (SIMULATED cloud). Log lines in the 5 minutes before: 4 (1 warning, 3
  info)."* It was made when the incident resolved, before #62's verification
  ended, so it says "Remediation: #62 running".

**Log lines saved for #147** (window 06:29:20.97 - 06:34:20.97, query
`{environment="aws-sim", service="aws-sim-app"}`, 4 lines: info 3, warning 1):

```
06:34:11.979  info     POST /fault/start 200
06:34:11.978  warning  SIMULATED FAULT started: CPU load for up to 600s
06:32:50.312  info     GET / 200
06:31:17.710  info     aws-sim-app v1 listening on :8080 in aws-sim (container CPU limit 0.50 cores)
```

Loki also had the later lines: a "High CPU" warning every 15 s from 06:34:32
to 06:37:47, and the new "listening" line at 06:37:51.

### Browser check

Headless Microsoft Edge (playwright-core 1.66.1, 1366 x 768) opened all 11
views: monitor, orchestrator, predictions, remediation, deployments, reports,
services, resources, **environments**, **logs** and **logs for incident 147**.
**0 console errors or warnings, 0 page errors, 0 HTTP responses of 400 or
more.** The Environments and Logs screenshots were checked by eye (times
shown in the browser's zone, IST).

### Bugs found and fixed

- **The demo app's shutdown line said "stopped by hand"** on a restart, and its
  last log lines were lost. It now says "because the container is stopping"
  and sends its last lines (at most 1 s).
- **demo-v2 exited with code 137** once after a rebuild: the backend stopped it
  about 1 s after it started, while Loki was being recreated, and it was
  killed after Docker's 10-second grace period. The likely cause is the last
  log send waiting on the name lookup of `loki`, which the socket timeout
  does not cover; this was not reproduced. The shutdown work now runs in its
  own thread and gets at most 3 s. After the next rebuild demo-v2 and
  demo-v3-broken both exited with **code 0**. A test checks a hanging send
  cannot hold the shutdown.
- **The SLA asked Prometheus for the same job twice** when two measurements
  share it; now each job is asked once.

### Not tested

- A real cloud VM (only described in the README, marked "not tested").
- Loki down **live** on the running stack (tested with a stand-in Loki: down,
  slow, retries and giving up).
- A very long Loki outage filling the app's 1,000-line queue live (tested with
  a stand-in).

## Phase 14: final fix, full test and documents

Tested 2026-12-26 on Windows 11, Docker Desktop (7.51 GiB for its VM, 14
CPUs), branch `phase-14-final` (from `main` at `72c3cef`, after PR #13 was
merged). `.env` was not edited or printed. Every fix and deployment in the
live tests was approved or rejected **by the user** on the dashboard with
their own token; Claude never approved anything. Times are UTC.

### Part A: the incident report shows the final result of the fix

**The bug.** Report #125 (Phase 13) said "Remediation: #62 running", although
#62 succeeded 21 s later. Cause, from the database: incident #147 resolved at
06:37:56, report #125 was created at 06:38:00 (trigger `incident_resolved`),
#62 finished at 06:38:21. The Phase 7 rule "wait while the fix is still
active" was only in the ticker's query; the Phase 11 message path called
`request()` directly.

**The fix.** One rule for both paths: an automatic incident report waits while
a fix for the incident is proposed, approved or running, for at most
`REPORT_FIX_WAIT_MINUTES` (20) after the incident resolved; after that it says
"result not known yet". The Reporting Agent answers "Noted: ... waits for its
fix". Decided from the database each time, so a restart changes nothing.
Existing reports are never changed; a manual report is never held back.

| Check | Result |
|---|---|
| New tests | 18 in `test_report_fix_wait.py`: waiting on the message path, every unfinished status, no wait for finished ones (5 statuses), the time limit, "result not known yet", the setting, **a backend restart during the wait**, a restart long after the limit, **an existing report never changed or doubled**, a manual report never held back, ticker and message together make one report, and the real graph replying "noted: waits" |
| Older test changed | 1: `test_the_automatic_report_waits_until_the_fix_has_finished` (Phase 7) checks the wait 50 minutes after the incident, so it now passes `fix_wait_minutes=120`; what it tests is unchanged |
| Live (part C2) | Incident #149 resolved 08:49:31 while #65 was being verified. 08:49:35 the Reporting Agent: "Noted: the report for incident #149 waits for its fix (#65 running) to finish, so it can show the final result." 08:49:58 #65 succeeded. 08:50:05 report #127: "Remediation: #65 succeeded." One report for #149 |

### Part B: full test

| Check | Result |
|---|---|
| Backend tests | `python -m pytest -q`  ->  **650 passed in 164.97 s** (632 older + 18 new) |
| Dashboard | `npm run build` succeeded in 1.04 s (only Vite's chunk-size warning); `npm test`  ->  **5 passed, 0 failed** |
| Rebuild | `docker compose up -d --build`, then `docker compose restart prometheus grafana`. alertmanager, aws-sim, azure-sim, backend, demo-v1, frontend, postgres, prometheus "healthy"; grafana, loki, node-exporter, socket-proxy up (no health check); demo-v2 and demo-v3-broken exited with code 0 (stopped by the backend, as designed) |
| Each service | Backend `/api/health` ok (Prometheus up, Node Exporter up, database up); Prometheus targets: node, prometheus, demo-v1, aws-sim, azure-sim up (demo-v2 and v3-broken down = stopped on purpose); Grafana `/api/health` database ok; Loki `/ready` ready; Alertmanager `/-/healthy` 200; dashboard 200 |
| Events and A2A | **Both on.** `/api/orchestrator/events` enabled: true. A2A without a token: 401 (a token is set; 503 would mean off); Agent Card "SynAgents Monitoring Agent". Inside the backend `A2A_TOKEN`, `EVENT_WEBHOOK_SECRET` and `APPROVER_TOKEN` are set (checked as true/false only), and all three keys are in `.env` and not empty (checked without reading the values out) |

**Clean install.** Docker had 7.51 GiB and the stack used 800.5 MiB, so a
second copy fitted and nothing was stopped.

- Source: `git archive` of the committed branch (a `git clone` from the
  OneDrive folder stalled after 2 minutes and was stopped).
- Its own `.env` from `.env.example`: project `synagentstest`, ports 13000,
  13100, 15173, 15432, 18000, 18088-18092, 19090, 19093, 19100 (all on
  127.0.0.1), subnet 172.29.0.0/24, new random example secrets.
- `docker compose config` showed only `synagentstest_*` volumes and networks
  and `synagentstest-*` containers.
- `docker compose up -d --build` took 39 s. That is fast only because the base
  images and build layers were already on the computer: **not a cold
  download**.
- After about 1 minute every service with a health check was healthy, every
  Prometheus target was up (demo-v2/v3 stopped on purpose), events were on,
  all three environments were up and there were 13 CMDB services. Loki first
  answered "Ingester not ready: waiting for 15s after being ready", then ready.
- The database started empty. Its first rows were real: a host CPU warning
  (incident #1) while both stacks were building on the same Docker VM, its
  report, and the daily summary for 2026-12-25 (an empty day).
- Token check on a real proposal of the test copy (its own SIMULATED FAULT,
  proposal #1): see Part D.
- Removed with `docker compose -p synagentstest down -v` after checking the
  folder's project name, plus its 5 `synagentstest-*` images. Left: 0
  containers, 0 volumes, 0 networks. The real project was untouched (its 5
  volumes present, 51 incidents in its database).

### Part C: live tests, one at a time

**C1. SLOW FAULT on demo-v1, approve before the limit.** Two attempts.

| | Attempt 1 | Attempt 2 |
|---|---|---|
| Fault started | 08:19:29 | 08:37:18 |
| Early warning (predicted failure) | #54 at 08:22:39.8 (3 min 10 s), risk 82-83: "CPU is at 47.3% and rising by +8.64% per minute, which reaches its 85% limit in about 5 minutes" | #55 at 08:40:21.3 (3 min 03 s), risk 82-84 |
| Restart proposed | #63 at 08:22:44.9 | #64 at 08:40:26.4 |
| Incident | **#148 opened 08:24:51** (critical), **131 s after the warning**; resolved 08:29:36 | **none**: the limit was never crossed |
| User approved | 08:30:24, after the fault had ended by itself (600 s, about 08:29:29) | 08:42:44, CPU just before **69.8%** (limit 70%) |
| Result | **`not_needed`**: "container_cpu on synagents-demo-v1 was 4.9, already below 20, just before the action. Nothing was run." demo-v1 restarts: 0 | **succeeded**, verified 08:43:15: running, started again, container_cpu 6.2 (below 20) |

Attempt 1 did not meet "approve before the limit", so the fault was started
again. Finding: a fault that ends by itself writes no log line.

**C2. FAST FAULT on demo-v1.**

| Time | What happened |
|---|---|
| 08:45:36.4 | Fault started |
| 08:45:44.0 | Scheduled run: all normal |
| 08:45:45.9 | **Event run** (Alertmanager) opened incident **#149**, container_cpu warning at 81.5%, 9.5 s after the start, before the next scheduled run (08:45:59) |
| 08:45:50.9 | Second event run: critical (100%), restart **#65** proposed |
| 08:49:27.5 | User approved; CPU just before **99.9%** (fault still running) |
| 08:49:28.4 | Restarted |
| 08:49:31.1 | Incident #149 resolved |
| 08:49:58.4 | **succeeded**: running, started again, container_cpu 4.7 (below 70) |
| 08:50:05.8 | Report #127: "Resolved after 3 min 45 s. Predicted 23 min 6 s in advance. Remediation: #65 succeeded. SIMULATED FAULT target. Log lines in the 5 minutes before: 3 (1 warning, 2 info)." |

Events received in this period: 6 alerts accepted, 5 event runs. Note: "Predicted
23 min 6 s in advance" refers to predicted failure #55 from the slow-fault test
(same metric and container, within the 60-minute window), not to a prediction of
this fast fault.

**C3. Deployments.**

| | Result |
|---|---|
| First request of v2, 09:01:06 | **BLOCKED** by a pre-check: "synagents-demo-v2 was made from an OLDER build of synagents-demo-app:v2. Recreate it: docker compose up -d --build --force-recreate demo-v2". Nothing deployed. The stack was then restarted (backend up again 11:24) |
| #45 v1 -> v2 | Requested 11:26:07 (all 11 pre-checks passed), approved by the user 11:26:18, **succeeded** 11:26:34: 8 health results passed, v1 stopped (exit 0) and kept |
| First request of v3-broken, 11:34:47 and 11:34:53 | **BLOCKED** the same way ("OLDER build"), then recreated |
| #46 v2 -> v3-broken | Requested 11:37:53, approved by the user 11:37:59. 11:38:02 "Health check 1/5 of v3-broken failed: HTTP 503: SIMULATED FAULT ..." -> **rolled back automatically**, verified 11:38:15: v2 live again, 5/5 health checks, v3-broken stopped. No incident (only a failed rollback opens one) |
| **Live version at the end** | **v2** (`/health` on 8089: version v2) |

Why "OLDER build": with Docker Desktop's containerd image store the rebuild
gave the unchanged images new IDs, while the stopped containers kept the old
ones. The pre-check compares content when IDs differ, but the old image record
was gone (`docker image inspect 11686b98c706`: "No such image"), so it refused
(the safe direction). At the end demo-v1's container still has the old ID, so
a deployment of v1 would be blocked the same way until the containers are
recreated.

**C4. Outages, 2 minutes each, one at a time.**

| Stopped | While down | After the restart |
|---|---|---|
| Loki 11:40:38-11:42:45 | Environments: "Loki did not answer within 3 s." `/api/logs`: 503. Health ok, all three environments up, a scheduled run every 15 s, dashboard 200 | Ready about 80 s after the start ("Ingester not ready" until then); its stored lines were kept (46 lines in the last 4 h, oldest 08:05) |
| Alertmanager 11:44:21-11:46:23 | Runs every 15 s, health ok, everything up. Prometheus counted 2 failed alert deliveries (0 before). **The dashboard does not show that Alertmanager is down** | `/-/healthy` 200, "healthy" in compose |
| Prometheus 11:47:20-11:49:34 | Health **degraded**: "Cannot connect to Prometheus at http://prometheus:9090.", Node Exporter "unknown"; all three environments **"No data"**, CPU "No data" (never 0); `/api/metrics/current` 503; each run logged "Monitoring failed", analyze and predict "Skipped" | Health ok 45 s after the start, all environments up |

During and around the outages (11:40-11:51): 0 incidents opened, 0
resolved, 0 predicted failures, and **0 metric snapshots stored while
Prometheus was down** (a gap, not zeros).

**C5. Rejection.**

- **#66 (incident #150, azure-sim) was not rejected.** The backend's request
  log has one call: `POST /api/remediation/66/approve` -> 200 at 11:53:07, and
  the audit line "Approved by ramavath divyavani: #66". No note. It ran (CPU
  before 100.1%) and succeeded at 11:53:38 (CPU 5.1). Most likely the Approve
  button was pressed instead of Reject. Recorded as it happened; the test was
  repeated.
- **#67 (incident #151, azure-sim, fault started 11:54:42)**: proposed 11:55:52
  (later than usual because of the 120 s cooldown after #66). Saved as
  **rejected** by "ramavath divyavani" at 11:59:28 (`POST .../67/reject` ->
  200). **No note was saved** (`decision_note` empty); the dashboard sends the
  note field and a backend test checks a reject note is saved, so the field
  was most likely empty.
- Check with the fault still running: 11:59:28 to 12:04:00 = **4 min 32 s**,
  **18 runs** (all scheduled), incident #151 open at 100% the whole time,
  **0 new proposals**. The Remediation agent said once "ramavath divyavani
  rejected #67 (restart_container). Not proposing it again. Left for a human."
  and "Remediation: nothing new to do." in the other 17 runs.
- The fault was then stopped by hand (Loki: "SIMULATED FAULT stopped by hand"
  at 12:04:08); #151 resolved 12:04:16;
  report #129: "Remediation: #67 rejected. ... Log lines in the 5 minutes
  before: 14 (10 warning, 4 info)."

At the end: no fault active on 8089, 8091 or 8092, nothing pending.

### Part D: safety check

| Check | Result |
|---|---|
| Ports | Every published port of the real project is bound to **127.0.0.1**: 3000, 3100, 5173, 5432, 8000, 8088, 8091, 8092, 9090, 9093 (`docker ps`, and Windows' own listener list shows only 127.0.0.1). socket-proxy publishes none |
| node-exporter | Network mode `host` = the Docker Desktop VM's network, listening on :9100 there. From Windows: **not reachable** on 127.0.0.1:9100 nor on the PC's network address. Reached by Prometheus and the backend at the Docker network's gateway **172.28.0.1:9100** (answered 200 from inside the backend container) |
| Secrets in git | All **31 commits** searched (`git grep` over every commit) for the real values of `APPROVER_TOKEN`, `EVENT_WEBHOOK_SECRET` and `A2A_TOKEN` from `.env`: **0 found**. `POSTGRES_PASSWORD` and `GRAFANA_ADMIN_PASSWORD` in `.env` are the public example values from `.env.example`. `.env` was never committed and is in `.gitignore`. Secret-like assignments found only as public placeholders: `.env.example` and `docker-compose.yml` (the development Postgres password), `TEST_REPORT.md` (quoting that placeholder), `backend/tests/conftest.py` (two test-only tokens). Private keys, AWS, GitHub, Slack or API key formats: 0 |
| Approving without a token | On the clean copy's real proposal #1: approve with no token **401**, wrong token **403**, token in another header **401**, through the dashboard's nginx with no token **401**; deploy with no token **401**; deploy approve with a wrong token **403**. Afterwards #1 was still `proposed` with no approver, and its container had 0 restarts |

### Part E: documents and screenshots

- README compared with the code and corrected: build history and roadmap up to
  Phase 14, the "what is real" table, a new **use-case table** (Done / Partly /
  Simulated), the `not_needed` status in the action diagram, the report wait,
  `REPORT_FIX_WAIT_MINUTES`, the test list and count, folder notes (14 tables,
  not nine), screenshots, and the known limitations (three outdated items
  corrected, six Phase 14 findings added).
- New screenshots of all 10 tabs plus the Logs view of incident #151 (headless
  Edge, 1440 px, full page): **0 console errors or warnings, 0 page errors,
  0 failed requests**; no token or password field on any page, and no
  "token=" or "password:" text.
- `scripts\demo-check.ps1`: **READY FOR THE DEMO (1 warning)**: the live
  version is v2, not v1.
- Rewritten: `docs/DEMO_SCRIPT.md`, `docs/VIVA_QUESTIONS.md`; new:
  `docs/FINAL_SUMMARY.md`.

### Memory

`docker stats --no-stream` after all the tests: the whole stack used
**851.93 MiB** (Phase 13 measured 791.20 MiB right after its rebuild).

### Not tested in Phase 14

- A real cloud VM; a cold clean install with no images cached.
- PostgreSQL down (tested in Phase 7, not repeated).
- A backend restart during the report wait **live** (tested with a new service
  on the same database).
- The approve confirmation dialog in a screenshot (needs a token typed in).

## After Phase 14: early-warning track record

Branch `early-warning-track-record`, 2026-12-26. A read-only check of whether
the **stored** warnings (`predicted_incidents`) came true, compared with the
real `incidents` on the same metric and target. It judges the complete
warning system, not the Isolation Forest alone. Nothing was changed in the
model, its score, the test split, any threshold, the 60-minute window or any
approval rule, and nothing was tuned.

### Rules (as coded in `backend/app/ml/track_record.py`)

- The reports' match rule and window (`REPORT_PREDICTION_WINDOW_MINUTES` = 60),
  made stricter: the incident must open **after** the warning, and matching is
  **one-to-one** (oldest warning first, each claims the earliest unclaimed
  incident in its window).
- Groups: **correct**; **false alarm** (also load/network warnings, which have
  no incident limit, and repeat warnings whose incident was already claimed);
  **acted on early** (a real fix, not read-only and really run, after the
  warning and before any incident on that metric and target; never counted as
  correct); **too recent to judge**.
- **Missed**: an incident on a metric with a limit and no matched warning.
  Incidents before the first stored forecast for that metric are "before
  forecasting began", not judged.
- No denominator: `null` and **"Not measured"**, never 0% or 100%.

### Unit tests

Full backend suite: **680 passed** in 193 s (650 before + 30 new). Dashboard:
**9 passed** (5 before + 4 new), `npm run build` succeeded.
`tests/test_track_record.py`: **30 tests**, all passed. They cover every group,
an incident winning over a fix, a fix outside the window or on another
container, only fixes that really ran (rejected, expired, not_needed, dry_run
and read-only are ignored), the warning-before-incident rule (also at the same
moment), the 60-minute edge (60 in, 61 out), metric and target both matching,
one-to-one in both directions, repeat warnings, missed and before-forecasting
incidents, empty data, "Not measured", a real 0%, host and containers apart,
and the endpoint changing no row (counts of four tables before and after) and
refusing POST (405). Frontend: 4 new tests for the text ("Not measured", a real
0% with its counts, durations, denominators).

### Live result (`GET /api/predictions/track-record`, 2026-12-26 15:30 UTC)

| | Host metrics | Demo containers (SIMULATED) |
|---|---|---|
| Warnings | 51: cpu 16, load 19, memory 7, network 9 | 5: container_cpu |
| Correct | 5 (all cpu) | 4 |
| False alarm | 46 (load 19, network 9, memory 7, cpu 11; 4 are repeats) | 1 (a repeat) |
| Acted on early | 0 | 0 |
| Too recent | 0 | 0 |
| Incidents warned | 5 | 4 |
| Incidents missed | 12 | 19 |
| Before forecasting began | 1 | 15 |
| **Precision** | **10% (5 of 51)** | **80% (4 of 5)** |
| **Recall** | **29% (5 of 17)** | **17% (4 of 23)** |
| Median warning time | 822 s (13 min 42 s) | 228 s (3 min 48 s) |

First stored forecast: host metrics 2026-12-21 17:15:08 UTC, container_cpu
2026-12-24 11:53:44 UTC. All 55 incidents were placed: host 5 + 12 + 1 = 18
cpu incidents; containers 4 + 19 + 15 = 38 (demo-v1 34, demo-v2 1, aws-sim 1,
azure-sim 2). There are no memory or disk incidents.

The model card at the same time (model v45, retrained on schedule since the
Phase 14 v41): **0% precision, 0% recall, 0% F1**: 1,510 held-back readings,
25 flagged, 0 correct, 25 false alarms, 7 missed. Its numbers were not changed;
only its heading now reads "Anomaly model accuracy (Isolation Forest)".

### Checked by hand with SQL

1. **Host cpu.** SQL listed every (warning, incident) pair on cpu/host within
   (opened, opened + 60 min]: 14 pairs from 9 warnings. Applying one-to-one by
   hand: 3 -> #2, 11 -> #3, 32 -> #81, 34 -> #115, 44 -> #145 (5 correct);
   13, 14, 18, 20 only had #2 or #3, already claimed (4 repeats); #116 is in
   warning 34's window but 34 took #115 first, so #116 is missed. Lead times
   245, 552, 822, 2303, 3479 s: median 822 s. 17 cpu/host incidents after the
   first forecast, 1 before. **Match** with the API (5 correct, 4 repeats,
   5 of 17, 822.5 s).
2. **Warnings #40/#41 (demo-v1).** #40 (12:07:24) -> incident #127
   (12:16:37). #41 opened 12:14:46; #127 is in its window too, and restart #58
   (proposed for #41, not read-only, succeeded) ran at 12:23:18, **after**
   #127. So #41 is not correct (one-to-one) and not acted on early (the fix
   did not come before every incident): a repeat false alarm. **Match.**

**Bug found by this check, and fixed before the commit:** the first version
put #41 in "acted on early", because it only looked for a fix before an
*unclaimed* incident. The rule is now "before **any** incident on that metric
and target", with a test that copies this case.

### What the numbers do not prove

- **Warning #55 is "correct" by coincidence of testing.** In the Phase 14
  live test, restart #64 for warning #55 ran before any incident (that fault
  never opened one). Incident #149 came 5 min 25 s after #55 from the next,
  separate **fast fault** test on the same container. The rule cannot tell
  faults apart, so it counts #55 as correct; without that later test it would
  have been "acted on early". The rule was not changed for this one case.
- The container numbers rest on **5 warnings**, all in SIMULATED faults: far
  too few to say how the system would do on real failures.
- Most container incidents (fast faults, before-forecasting runs) have no
  run-up, so no warning was possible; the low container recall says that,
  not that the trend line is broken.
- 28 of the 51 host warnings are on load and network, which have no incident
  limit, so no incident can ever follow them. They are counted as false
  alarms, as the rules say; leaving them out would be tuning.
- Host incidents may include SIMULATED LOAD runs (`scripts/demo-load.ps1`);
  which ones is not recorded.
- "Acted on early" is 0 here, so the question "would the fix have prevented an
  incident?" is not measured at all.
- None of this measures the Isolation Forest: its own score is still 0%.

### Rebuild and browser check

`docker compose up -d --build`: all 14 containers up, backend and frontend
healthy. Headless Edge on the Predictions page, light and dark: **0 console
errors or warnings, 0 page errors, 0 failed requests**; both cards side by
side; then all 11 tab views again: 0 problems each. Screenshot:
`docs/screenshots/23-early-warning-track-record.png`.
