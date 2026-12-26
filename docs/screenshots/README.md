# Screenshots

Real screenshots of the running stack, taken with headless Microsoft Edge.
Nothing is edited. The demo-app incidents, the `v3-broken` deployment and
everything on aws-sim and azure-sim come from the **SIMULATED FAULT** buttons,
the deliberately broken version and the **SIMULATED** clouds (containers on
this computer).

No screenshot shows a token or a password: the token fields only appear after
pressing Approve, Reject or Deploy, and no page was opened that far. Checked
by the script that took them (every input on each page, and the page text).

## Every dashboard tab (Phase 14, 26 December 2026, 1440 px wide, full page)

All 11 views loaded with 0 console errors or warnings, 0 page errors and 0
failed requests. Times on the pages are in the browser's zone (IST, UTC+5:30).

| File | What it shows |
|---|---|
| `01-monitor.png` | System monitor: live metrics, health of each service, history charts |
| `02-orchestrator.png` | Orchestrator: the LangGraph agent graph, the last run, incidents (with environment and a Logs link) and the agent activity |
| `03-predictions.png` | Predictions: risk scores with reasons, forecasts, predicted failures, the model and its measured accuracy |
| `13-remediation-history.png` | Remediation: pending proposals (none at that moment), the action history with environment, before/after values, the rejected #67 and the Learning section |
| `05-deployments.png` | Deployments: v2 live, #46 v3-broken **rolled back** automatically, #45 v1 -> v2 succeeded |
| `06-reports.png` | Reports: saved reports and the preview of the newest incident report |
| `18-services-sla.png` | Services & SLA: the 13 CMDB services, uptime and fix times |
| `19-resources.png` | Resources: CPU and memory per service with suggested limits (advice only) |
| `20-environments.png` | Environments: local (**REAL**), aws-sim and azure-sim (**SIMULATED**), status, CPU, incidents, uptime, Loki ready |
| `21-logs.png` | Logs: filters for environment, service, level and time; the newest lines |
| `22-logs-incident-151.png` | Logs for incident #151 (azure-sim): the 14 lines from the 5 minutes before it opened (4 info, 10 warning) |
| `23-early-warning-track-record.png` | After Phase 14 (1366 px, part of the Predictions page): the model card, now headed "Anomaly model accuracy (Isolation Forest)" (0%), beside the **Early-warning track record**: host 10% precision (5 of 51), 29% recall (5 of 17); demo containers (SIMULATED) 80% (4 of 5), 17% (4 of 23). 0 console errors |

## Older screenshots (Phase 7, 23 December 2026, 1366 px wide)

These show failures and moments that were not repeated for the Phase 14
pictures, so they are kept as they were. The pages have changed a little since
(more tabs, environment columns).

| File | What it shows |
|---|---|
| `04-remediation-pending.png` | Remediation: proposal #40 waiting for approval, **just after the backend was restarted**; it survived the restart |
| `07-prometheus-down.png` | `docker compose stop prometheus`: a red banner and dashes, no stale values |
| `08-database-down.png` | `docker compose stop postgres`: live metrics continue, the database is shown as down |
| `09-backend-restarting.png` | The backend stopped during a restart: "Cannot reach the backend API" |
| `10-prometheus-targets.png` | Prometheus targets: only the live demo version is up (the others are stopped on purpose) |
| `11-prometheus-down-predictions.png` | Predictions with Prometheus stopped: "No current risk score", no old score shown as current |
| `12-database-down-deployments.png` | Deployments with PostgreSQL stopped: "Cannot use the database" and the fix |
| `17-demo-app.png` | The demo app v1 with its **SIMULATED FAULT** button |

## Still to take by hand

These need a login, a file viewer or a terminal, so they were not taken
automatically:

| File to save | How |
|---|---|
| `14-grafana.png` | Open <http://localhost:3000>, log in with the Grafana user from `.env`, Dashboards -> SynAgents -> "SynAgents - System Overview" (do not show the login form with a password typed in) |
| `15-report-pdf.png` | Reports tab -> **PDF** on an incident or daily report -> screenshot the opened PDF (first page with the charts) |
| `16-demo-check.png` | Run `powershell -ExecutionPolicy Bypass -File scripts\demo-check.ps1` and screenshot the terminal ending in `READY FOR THE DEMO` |
| `23-approve-dialog.png` | Remediation tab -> **Approve** on a proposal -> the confirmation dialog with the name filled in and the **token field empty** |
