# Screenshots

Real screenshots of the running stack, taken during the Phase 7 tests on
23 December 2026 (UTC) with headless Microsoft Edge at 1366 px wide. Nothing
is edited. The demo-app incidents and the `v3-broken` deployment in them come
from the **SIMULATED FAULT** button and the deliberately broken version.

| File | What it shows |
|---|---|
| `01-monitor.png` | System monitor: live metrics, health of each service, history charts |
| `02-orchestrator.png` | Orchestrator: the LangGraph agent graph with the last run's path, the last run, incidents and the agent activity log |
| `03-predictions.png` | Predictions: overall risk and per-metric risk scores with reasons, forecasts, predicted failures, the model and its measured (low) accuracy |
| `04-remediation-pending.png` | Remediation: proposal #40 waiting for approval, **just after the backend was restarted**; it survived the restart |
| `05-deployments.png` | Deployments: live version, the last deployment's checks, and the history with v3-broken **rolled back** automatically |
| `06-reports.png` | Reports: saved reports and the preview of an incident report (timeline from detection to verified recovery, labelled SIMULATED) |
| `07-prometheus-down.png` | `docker compose stop prometheus`: a red banner and dashes, no stale values |
| `08-database-down.png` | `docker compose stop postgres`: live metrics continue, the database is shown as down |
| `09-backend-restarting.png` | The backend stopped during a restart: "Cannot reach the backend API" |
| `10-prometheus-targets.png` | Prometheus targets: only the live demo version is up (the others are stopped on purpose) |
| `11-prometheus-down-predictions.png` | Predictions with Prometheus stopped: "No current risk score", no old score shown as current |
| `12-database-down-deployments.png` | Deployments with PostgreSQL stopped: "Cannot use the database" and the fix |
| `13-remediation-history.png` | Remediation: action history with before/after CPU, including a rejected action |
| `17-demo-app.png` | The demo app v1 with its **SIMULATED FAULT** button |

## Still to take by hand

These need a login, a file viewer or a terminal, so they were not taken
automatically:

| File to save | How |
|---|---|
| `14-grafana.png` | Open <http://localhost:3000>, log in (`admin` / `admin` unless changed in `.env`), Dashboards → SynAgents → "SynAgents - System Overview" |
| `15-report-pdf.png` | Reports tab → **PDF** on an incident or daily report → screenshot the opened PDF (first page with the charts) |
| `16-demo-check.png` | Run `powershell -ExecutionPolicy Bypass -File scripts\demo-check.ps1` and screenshot the terminal ending in `READY FOR THE DEMO` |
| `18-approve-dialog.png` | Remediation tab → **Approve** on a proposal → the confirmation dialog with name and token |
