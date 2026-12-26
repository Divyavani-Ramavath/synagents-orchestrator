# Final summary: SynAgents Orchestrator

The state of the project at the end of Phase 14, the final phase (26 December
2026). Every number below was measured in the Phase 14 run or comes from
[TEST_REPORT.md](../TEST_REPORT.md), where each one is explained. Times are
UTC.

**SIMULATED** marks what is not real: the demo app's CPU fault buttons, the
`v3-broken` version, and the two clouds `aws-sim` and `azure-sim` (containers
on this computer; no cloud account is used). Their effects were real and
measured.

## In one paragraph

Five agents (Monitoring, Predictive Failure, Remediation, Deployment,
Reporting) joined by a LangGraph orchestrator watch real metrics from
Prometheus, predict trouble, propose fixes that a person must approve with a
token, deploy demo-app versions with automatic rollback, and write reports.
Later phases added a CMDB with SLA, resource advice, alert-driven runs,
read-only A2A for two agents, learning from past fixes (advice only), two
SIMULATED clouds and central logs with Loki. Phase 14 fixed the last known bug
(the incident report did not always show the fix's final result) and tested
everything again.

## Size

| | Number | How it was counted |
|---|---|---|
| Dashboard tabs | **10** | System monitor, Orchestrator, Predictions, Remediation, Deployments, Reports, Services & SLA, Resources, Environments, Logs (`frontend/src/App.jsx`) |
| Docker Compose services | **14** | `docker compose config --services`: backend, frontend, prometheus, alertmanager, grafana, loki, node-exporter, postgres, socket-proxy, demo-v1, demo-v2, demo-v3-broken, aws-sim, azure-sim |
| CMDB services | **13** | `GET /api/services` (demo-v1/v2/v3-broken are one service, demo-app; uptime measured for 5 of them) |
| Database tables | **18** | `pg_tables`: 14 of the application (agent_actions, agent_messages, deployments, events, incident_log_evidence, incidents, learning_decisions, metrics_snapshots, predicted_incidents, predictions, remediation_actions, reports, resource_samples, services) + 4 of LangGraph's checkpointer |
| Agents | **5** | `backend/app/agents/` |
| Environments | **3** | local (REAL), aws-sim and azure-sim (SIMULATED) |

## Final test numbers

| Test | Result |
|---|---|
| Backend tests (pytest) | **680 passed** in 193 s with the early-warning track record; **650 passed** in 164.97 s (Phase 14). Earlier: Phase 7 363, Phase 9 431, Phase 10 466, Phase 11 524, Phase 12 555, Phase 13 632 |
| Dashboard tests | **9 passed, 0 failed** (5 in Phase 14 + 4 for the track record); `npm run build` succeeded |
| Rebuild | Every service with a health check healthy; Loki ready; demo-v2 and demo-v3-broken stopped by the backend (exit 0) |
| Clean install (separate project `synagentstest`, own ports, network, volumes, example secrets) | Healthy from an empty database in about 1 minute (39 s to build and start, with images cached); removed afterwards; the real data untouched |
| Browser check | 11 views, **0 console errors or warnings**, 0 page errors, 0 failed requests |
| Pre-demo check (`scripts\demo-check.ps1`) | READY FOR THE DEMO, 1 warning (v2 is live) |
| Events and A2A | Both on |

## Live test results (Phase 14)

Every fix and deployment was approved or rejected by the user, with their own
token, on the dashboard.

| Test | Result |
|---|---|
| Slow fault, attempt 1 | Warning #54 3 min 10 s after the start; incident #148 opened **131 s after the warning**; the approval came after the fault had ended by itself, so restart #63 was **not run** (`not_needed`, CPU 4.9) |
| Slow fault, attempt 2 | Warning #55 3 min 03 s after the start; restart #64 approved at **69.8%** (limit 70%); **no incident opened**; verified at 6.2% |
| Fast fault | Incident #149 opened by an **event run** 9.5 s after the start; restart #65 approved with the fault running (99.9%), verified at 4.7%; report #127 waited for the verification and says **"#65 succeeded"** |
| Deploy v2 | #45 succeeded in 16 s after approval (first attempt blocked by the "OLDER build" pre-check until the containers were recreated) |
| Deploy v3-broken | #46: health check failed after 3 s ("HTTP 503: SIMULATED FAULT"), **rolled back automatically**, verified 16 s after approval |
| Live version at the end | **v2** |
| Loki down 2 min | "Loki did not answer within 3 s"; logs API 503; all else kept working; ready again about 80 s after the start, stored lines kept |
| Alertmanager down 2 min | Runs went on every 15 s; Prometheus counted 2 failed deliveries; **not shown on the dashboard** |
| Prometheus down 2 min | Health "degraded" with the reason; every environment "No data" (never 0); no readings stored; no incident opened or closed by mistake; recovered by itself |
| Rejection | #66 was approved by mistake (the log shows the approve call; it ran and succeeded). #67 **rejected**: 4 min 32 s, 18 runs, **0 new proposals** for incident #151 |
| Safety | All published ports on 127.0.0.1; node-exporter not reachable from Windows (only inside Docker at 172.28.0.1:9100); no secret in any of 31 commits; approving without a token 401, with a wrong token 403 |

Earlier live results (from TEST_REPORT.md): Phase 13, restart #62 on aws-sim
verified while local and azure-sim were not affected; Phase 11, events cut the
slowest detection from 11.19 s to 3.14 s over 5 trials; Phase 7, an approval
survived a backend restart.

## Learning, after the Phase 14 tests

`incident / container_cpu / critical / demo-app`, restart_container: **8
verified successes, 0 failures**, 4 rejected, 3 not counted, 2 already
recovered before the fix: score **90% (71%-100%)**. aws-sim-app and
azure-sim-app have 1 success each ("Not enough data yet"). Most of this
history comes from SIMULATED FAULT tests.

## Measured model accuracy

Anomaly model accuracy (Isolation Forest), Phase 14: model v41, trained on
4,477 readings over 4.8 days, tested on 1,343 readings it never saw: 47
alarms, all false; 38 readings before a real incident, all missed:
**precision 0%, recall 0%**. After scheduled retraining, v45 (26 December):
1,510 readings, 25 flagged, all false, 7 missed: still **0%**. The early
warnings come from the trend line, not from this model.

## Early-warning track record (after Phase 14)

Did the warnings the system really stored come true? This judges the complete
warning system, not the ML model alone. Same metric and target, incident after
the warning, within 60 minutes, one-to-one. Live, 2026-12-26 15:30 UTC:

| | Host metrics | Demo containers (SIMULATED) |
|---|---|---|
| Warnings | 51 | 5 |
| Correct / false alarm | 5 / 46 (28 on load/network, 4 repeats) | 4 / 1 (a repeat) |
| Acted on early / too recent | 0 / 0 | 0 / 0 |
| Incidents warned / missed / before forecasting | 5 / 12 / 1 | 4 / 19 / 15 |
| **Precision** | **10% (5 of 51)** | **80% (4 of 5)** |
| **Recall** | **29% (5 of 17)** | **17% (4 of 23)** |
| Median warning time | 13 min 42 s | 3 min 48 s |

It does not prove much: the container figures are 5 warnings in SIMULATED
faults, and one "correct" (#55) is the next fault test opening incident #149
five minutes later; host incidents may include SIMULATED LOAD; "acted on
early" is 0, so whether a fix prevents an incident is not measured.

## Exact versions

| Part | Version |
|---|---|
| Prometheus | `prom/prometheus:v3.17.0-busybox` |
| Alertmanager | `prom/alertmanager:v0.35.1` |
| Grafana | `grafana/grafana:13.3.3` |
| Loki | `grafana/loki:3.7.11` |
| Node Exporter | `prom/node-exporter:v1.13.1` |
| Socket proxy | `lscr.io/linuxserver/socket-proxy:3.4.10-r0-ls110` |
| PostgreSQL | `postgres:17-alpine` (major version only) |
| Backend base image | `python:3.13-slim` (Python 3.13.18 inside) |
| Dashboard images | `node:22-alpine` (build), `nginxinc/nginx-unprivileged:alpine` (serve) |
| Python packages | fastapi 0.168.3, uvicorn 0.58.0, langgraph 1.3.5, langgraph-checkpoint-postgres 3.3.0, langchain-core 1.9.6, SQLAlchemy 2.1.10, psycopg 3.3.10, psycopg-pool 3.3.4, httpx 0.29.0, pydantic 2.14.4, scikit-learn 1.10.0, numpy 2.5.5, joblib 1.6.0, reportlab 5.2.0, PyYAML 6.0.5, a2a-sdk 1.4.1, python-dotenv 1.2.4, tzdata 2026.6 |
| Dashboard packages | react 19.3.1, react-dom 19.3.1, recharts 3.11.3, vite 8.4.5, @vitejs/plugin-react 6.3.1 (Node.js 22.20.0 on this computer) |
| A2A protocol | spec v1.0, official a2a-sdk 1.4.1 |

## Known limitations

- **Multi-cloud and cloud logs are SIMULATED.** aws-sim and azure-sim are
  containers on this computer; a real cloud VM is described but not tested.
- **A2A covers only the Monitoring and Reporting agents**, read-only.
- **The ML model's accuracy is 0%** on this computer's history; the trend
  line does the useful work.
- **The early-warning track record is small and mostly SIMULATED**: host 10%
  precision / 29% recall, containers 80% / 17% from only 5 warnings; the
  60-minute rule cannot tell two separate faults on the same container apart.
- **Learning and resource advice only advise**; most learning data is from
  SIMULATED FAULT tests.
- **SLA uptime is measured for 5 of 13 services.**
- **One shared approval token**, no user accounts; Approve and Reject sit side
  by side (one approval by mistake in the live test).
- **"OLDER build" can block a deployment after a rebuild** on Docker Desktop's
  containerd store; fix: `docker compose up -d --build --force-recreate
  demo-v1 demo-v2 demo-v3-broken`. demo-v1 needs it now.
- **Alertmanager being down is not shown** on the dashboard.
- **A fault that ends by itself writes no log line.**
- **"Predicted in advance" can point at an older prediction** of the same
  metric and container within 60 minutes.
- **Lines can be lost** when Loki is down for long or at shutdown; only the
  demo app and the SIMULATED clouds send log lines.
- **Some base images are pinned by major version only** (PostgreSQL, Python,
  Node, nginx).
- **On Windows the "host" is Docker Desktop's Linux VM**; no HTTPS; one backend
  process.

The full list, with the older phases' limitations, is in the README under
"Known limitations".
