# Presentation content: SynAgents Orchestrator

Slide-by-slide content for the project presentation. Each slide has its
title, the points to put on it, and a suggested visual. Keep each slide to
the points listed; the details are for the speaker.

---

## Slide 1: Title

- **SynAgents Orchestrator**
- A multi-agent system for IT operations: monitoring, failure prediction,
  remediation, deployment and reporting
- Team names, guide, department, college, year

*Visual:* the dashboard screenshot ([screenshots/01-monitor.png](screenshots/01-monitor.png)).

## Slide 2: Problem statement

- Servers and applications fail; teams usually notice **after** users do
- Fixes are manual, slow and error-prone, often at night
- Deployments break production, and rolling back is manual
- Fully automatic tools are risky: they can make things worse without a human check

## Slide 3: Objectives

1. Monitor real system metrics continuously
2. Predict failures **before** they happen, and explain why
3. Propose fixes, run them only after **human approval**, and verify they worked
4. Deploy new versions safely, with **automatic rollback**
5. Produce reports from real data (PDF/CSV)
6. Start the whole system with one command

## Slide 4: Existing system

- Monitoring dashboards (Grafana, Nagios) show problems but do not act
- Alerting (Prometheus Alertmanager) notifies, then humans fix by hand
- Scripts and cron jobs act without context or approval
- Deployments are manual, or CI/CD without health-based rollback
- **Drawbacks:** reactive, slow, no prediction, no explanation, no audit trail tying cause, fix and result together

## Slide 5: Proposed system

- Five cooperating agents coordinated by a **LangGraph** orchestrator
- Proactive: a risk score (0-100) with a plain-English reason
- Human in the loop: every disruptive action waits for approval
- Safe by design: allowlisted actions, labelled targets, Docker access only through a restricted proxy
- Verified: success only after the metric recovers in Prometheus
- Everything is recorded in PostgreSQL and reported

| | Existing | Proposed |
|---|---|---|
| Detection | After failure | Before (prediction) and after |
| Fix | Manual | Proposed, approved, run, verified |
| Deployment rollback | Manual | Automatic |
| Explanation | Graphs only | Reason for every decision |
| Reports | Manual | Automatic, from the database |

## Slide 6: System architecture

- Containers started by `docker compose up -d --build`:
  frontend (React + nginx), backend (FastAPI + LangGraph), PostgreSQL,
  Prometheus, Node Exporter, Grafana, socket-proxy, three demo-app versions
- Backend → Prometheus (PromQL), PostgreSQL (SQL), socket-proxy (allowlisted Docker API)

*Visual:* the Mermaid diagram from the README's "Architecture" section
(render it on GitHub, or redraw it).

## Slide 7: The orchestrator flow

- monitor → analyze → predict → route → remediate | deploy | report → log
- Runs every 15 seconds, or on demand
- `route` priority: critical incident > predicted failure > manual request > normal
- Approvals pause the workflow (LangGraph `interrupt()`), and the paused state is saved in PostgreSQL

*Visual:* the Orchestrator tab with the highlighted path ([screenshots/02-orchestrator.png](screenshots/02-orchestrator.png)).

## Slide 8: Modules (1/2)

- **Monitoring Agent:** CPU, memory, disk, network, load and uptime from Prometheus; opens, updates and resolves incidents
- **Predictive Failure Agent:** proximity + trend + anomaly (Isolation Forest); worst signal wins; needs 3 runs in a row to open a predicted failure
- **Remediation Agent:** rule-based playbook; 4 allowlisted actions; approval; verification after 30 s; escalation after 2 failed attempts

## Slide 9: Modules (2/2)

- **Deployment Agent:** pre-checks, approval, blue-green style start, 5 health checks plus metrics, automatic rollback
- **Reporting Agent:** incident, daily and custom reports; recommendations from fixed rules with evidence; PDF with charts, and CSV
- **Dashboard:** six tabs: System monitor, Orchestrator, Predictions, Remediation, Deployments, Reports

## Slide 10: Technology stack

| Layer | Technology |
|---|---|
| Orchestration | LangGraph 1.3, with the PostgreSQL checkpointer |
| Backend | Python 3.13, FastAPI, SQLAlchemy, psycopg |
| Machine learning | scikit-learn (StandardScaler, IsolationForest), NumPy |
| Monitoring | Prometheus, Node Exporter, Grafana |
| Database | PostgreSQL 17 |
| Frontend | React 19, Vite, Recharts, served by nginx |
| Reports | ReportLab (PDF), CSV |
| Deployment | Docker, Docker Compose, a socket proxy |
| Testing | pytest, Node test runner, end-to-end script, headless Edge |

## Slide 11: Safety design

- The backend has **no Docker socket**; the proxy allows only read, start, stop and restart (create → HTTP 403)
- Allowlisted actions only; targets need the label `synagents.remediable=true`; core services are protected
- Approval token, expiry (15 min), cooldown (2 min), at most 2 attempts
- Atomic status changes, so a double click runs once
- Simulated faults are labelled **SIMULATED** everywhere

## Slide 12: Results

Measured in Phase 7 on the running stack (details in TEST_REPORT.md):

- **363** backend unit tests and **5** dashboard tests pass
- Incident flow end to end: SIMULATED fault → incident → proposal → approval → real restart → CPU **99.95 % → 4.42 %** → incident resolved → report generated by itself
- Deployment: v2 succeeded 5/5 health checks; v3-broken failed check 1 (HTTP 503) and **rolled back automatically**, with v2 serving throughout
- Report numbers matched independent SQL on every figure checked
- Failure tests: Prometheus down, PostgreSQL down, backend restart with an approval pending; clear errors shown, nothing stale shown as live, the approval survived
- A clean install in a separate folder with different ports started and passed the demo check first time
- 7 bugs found by these tests, fixed, each with a regression test

*Visual:* the Remediation history row (before/after) and the Deployments history with the rollback.

## Slide 13: Screens

*Visuals:* Predictions ([03](screenshots/03-predictions.png)), pending approval
([04](screenshots/04-remediation-pending.png)), Deployments
([05](screenshots/05-deployments.png)), Reports ([06](screenshots/06-reports.png)).

## Slide 14: Limitations

- One shared approval token, no user accounts or roles
- Single backend process
- ML model accuracy is low on the small amount of local history (latest measured: 0 % precision, 0 % recall on held-back data), so thresholds and trends do most of the work
- Only four remediation actions; faults in the demo are simulated
- Right after start-up, deployments may be refused for a few minutes (rising start-up metrics look like a risk)
- Local only: no HTTPS, bound to 127.0.0.1

## Slide 15: Future scope

- User accounts, roles and multi-person approval
- More playbooks and actions (scale out, clear cache, renew certificates)
- Notifications (email, Slack, Teams) for approvals and reports
- Kubernetes support instead of single-host Docker
- Better prediction with longer history and labelled incidents
- An LLM assistant to *explain* incidents, still with human approval

## Slide 16: Conclusion

- All five agents work together through one LangGraph orchestrator
- Proactive, explainable, human-approved and verified operations
- Tested end to end on real services, including failures
- Starts with one command: `docker compose up -d --build`

## Slide 17: Thank you / Questions

- Repository link
- Live demo (see DEMO_SCRIPT.md)
