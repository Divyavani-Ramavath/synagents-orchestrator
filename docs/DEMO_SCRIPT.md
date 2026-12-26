# Demo script: SynAgents Orchestrator in 10 minutes

For the presenter. **What to click** is in bold, *what to say* is in italics,
and every step has a **Backup**. Times in brackets are the running total.
The timings below were measured on this computer in the Phase 14 live tests
(26 December 2026); see [TEST_REPORT.md](../TEST_REPORT.md).

**Say "SIMULATED" every time you show one of these:** the demo app's two CPU
fault buttons, the `v3-broken` version, and the two clouds `aws-sim` and
`azure-sim` (containers on this computer: no cloud account is used). Their
effects (CPU use, failed health checks, restarts, rollbacks, log lines) are
real and measured.

**Never show your token.** The token field is a password field (dots only).
Do not open `.env` on the projector.

---

## Checklist: 30 minutes before the review

| Done | Step | How | If it fails |
|---|---|---|---|
| [ ] | Docker is running | Start Docker Desktop, wait for "Engine running" | Restart Docker Desktop |
| [ ] | Stack is up | `docker compose up -d --build` in the project folder | A Docker Hub "no such host" error is the network: run it again |
| [ ] | New config read | `docker compose restart prometheus grafana` (only needed after files in `monitoring/` changed) | - |
| [ ] | Demo containers match their images | `docker compose up -d --build --force-recreate demo-v1 demo-v2 demo-v3-broken` | Without this a deployment can be refused with "OLDER build" (seen twice in Phase 14) |
| [ ] | Every service checked | `powershell -ExecutionPolicy Bypass -File scripts\demo-check.ps1` -> `READY FOR THE DEMO` | Read the line marked FAIL; see Troubleshooting in the README |
| [ ] | Started at least 15 minutes ago | Right after a start, memory and CPU climb and deployments can be refused until the risk settles | Wait; it is correct behaviour |
| [ ] | Which version is live | **Deployments** tab, top card | If it is **v2**, step 6 deploys **v1** instead of v2 (same story) |
| [ ] | Nothing pending, nothing open | **Remediation**: "Nothing is waiting for approval"; **Orchestrator**: no open incident | Reject old proposals with your token, or wait until they expire (15 min) |
| [ ] | No fault running | <http://localhost:8088>, <http://localhost:8089>, <http://localhost:8091>, <http://localhost:8092>: no fault active | Press **Stop it by hand** |
| [ ] | Events and A2A are on | **Orchestrator** tab: alerts start runs | Both secrets must be in `.env` (`EVENT_WEBHOOK_SECRET`, `A2A_TOKEN`), then `docker compose up -d backend` |
| [ ] | Browser tabs open, zoomed (Ctrl +) | Dashboard <http://localhost:5173>, the live demo app (8088 for v1, 8089 for v2), aws-sim <http://localhost:8091> | - |
| [ ] | Approver form filled once | Type your name and the token on **Remediation** (and **Deployments**); kept for this browser tab only | - |
| [ ] | Plan B open | [TEST_REPORT.md](../TEST_REPORT.md), [FINAL_SUMMARY.md](FINAL_SUMMARY.md) and `docs/screenshots/` in another window | Show the recorded result |

---

## 1. The problem and the system (0:00 - 1:00)

**Do first:** on the live demo app's page, press **SIMULATED SLOW FAULT**. It
climbs slowly, so its early warning arrives during step 3.

**Show:** the **System monitor** tab.

*"Operations teams notice problems late and fix them by hand. SynAgents is
five cooperating agents (Monitoring, Predictive Failure, Remediation,
Deployment and Reporting) joined by a LangGraph orchestrator. They watch real
machines, predict trouble, propose fixes, deploy safely and write reports. A
human approves everything that changes the system."*

*"These numbers are live, from Prometheus and Node Exporter. On Windows the
host is Docker Desktop's Linux VM."*

**Backup:** dashes on the cards = wait 30 s (a rate needs two readings). A red
banner naming Prometheus = `docker compose up -d prometheus`.

## 2. The orchestrator and events (1:00 - 2:00)

**Show:** **Orchestrator** tab: the graph and the last run's path.

*"Every 15 seconds, and at once when Prometheus raises an alert through
Alertmanager, the graph runs: monitor, analyze, predict, route, then one of
remediate, deploy or report, then log. The agents hand work over as stored
messages, so I can read the conversation of any incident."*

*"Two agents also speak the real A2A protocol, read-only: Monitoring and
Reporting. The others use the stored messages."*

**Backup:** no event runs listed = events are off (see the checklist); the
schedule still runs every 15 s, which is the designed backup.

## 3. Prediction: the early warning (2:00 - 3:30)

**Show:** **Predictions** tab. About **3 minutes after the slow fault
started** a predicted failure appears for the demo app's container, for
example *"CPU is at 47% and rising by +8.6% per minute, which reaches its 85%
limit in about 5 minutes"* (Phase 14: warning after 3 min 3 s and 3 min 10 s).

*"Nothing has failed yet. The agent fitted a trend line to the real readings
and predicts when the limit will be reached. It gives its reason in plain
English."*

*"The machine-learning model's measured accuracy on this laptop is low, and
the dashboard says so; the trend line does most of the useful work."*

**Backup:** no warning after 4 minutes = show the recorded one in
TEST_REPORT.md (Phase 14, predicted failures #54 and #55), press **Stop it by
hand** and go on.

## 4. Remediation with approval, before the limit (3:30 - 4:30)

**Show:** **Remediation** tab: the proposed restart, with **"What past results
say"** (adaptive learning, e.g. *"restart_container worked 8 of 8 times in
this situation"*).

*"The agent proposes a fix from a playbook. Learning only advises; it can
never approve or run anything. I approve with my token."*

**Click:** **Approve** -> confirm. **Approve soon**: in the tests the limit
(70%) came about 2 minutes after the proposal.

*"Now it restarts the container through a locked-down Docker proxy, waits 30
seconds and re-reads Prometheus. It says succeeded only if the metric really
recovered."* (Phase 14: approved at 69.8%, verified 30 s later at 6.2%, and
no incident opened.)

*"If I approve too late and the problem has already gone, it is not run at
all: it is recorded as 'not needed'."*

**Backup:** the fault ended by itself before you approved -> the action shows
`not needed` (this happened once in Phase 14): *"That is the safety check:
nothing is restarted for no reason."* Use step 5's restart as the approval
example instead.

## 5. Environments, a SIMULATED cloud, logs and the report (4:30 - 6:00)

**Show:** **Environments** tab: local **REAL**, aws-sim and azure-sim
**SIMULATED**.

*"These two 'clouds' are SIMULATED: small containers on this laptop with the
same limits as the demo app. Their CPU is really measured; only the cloud is
pretend. A real cloud VM over a VPN is described in the README, not tested."*

**Click:** on <http://localhost:8091> (aws-sim) press **SIMULATED FAULT**. In
about 10 s an **event run** opens an incident, and about 5 s later a restart
is proposed (Phase 14, on demo-v1: incident after 9.5 s). The other
environments stay calm.

**Click:** **Approve** the aws-sim restart. While it verifies (30 s), open
**Orchestrator** -> the incident's **Logs** link: the log lines from the 5
minutes before it opened, e.g. `SIMULATED FAULT started`.

*"Log text is untrusted: shown as plain text, cut to 500 characters, and it
can never start or approve anything."*

**Show:** **Reports**: the new incident report says **"Remediation: #N
succeeded"**. *"The report waits for the fix's final result; before Phase 14
it could say 'running'."*

**Backup:** no incident within 30 s = the schedule picks it up within 15 s
more. No report yet = it waits until the verification ends (by design, up to
20 minutes); show the Remediation history instead.

## 6. Safe deployment and automatic rollback (6:00 - 7:30)

**Show:** **Deployments** tab. **Click:** request **v2** (or **v1** if v2 is
live) -> **Approve**. Phase 14: all checks passed in 16 s.

*"It starts the new version next to the old one, checks /health five times
and Prometheus, and only then stops the old one; nothing is deleted."*

**Click:** request **v3-broken** -> **Approve**. Within about 3 s a health
check fails with *"HTTP 503: SIMULATED FAULT"* and it **rolls back by
itself** (Phase 14: rolled back and verified 16 s after the approval).

**Backup:** "BLOCKED: OLDER build" = run the `--force-recreate` line from the
checklist and try again. "Refused: risk too high" = the stack started
recently; show the recorded rollback (deployment #46) in the history.

## 7. Reports, Services & SLA, Resources (7:30 - 8:30)

**Show:** **Reports** -> **PDF** of the incident report (charts, timeline, log
count). **Services & SLA**: 13 services, uptime and fix times. **Resources**:
suggested limits.

*"Every number in a report is a database query. Uptime is measured for the 5
services Prometheus scrapes; the others say 'not measured' instead of
guessing. Resource advice is only advice: nothing is changed automatically."*

**Backup:** the PDF does not open = show the preview on the page, or the CSV.

## 8. Honest failures (8:30 - 9:30)

**Do:** `docker compose stop loki` in a terminal, open **Environments**:
*"Loki did not answer within 3 s"*. Everything else keeps working. Then
`docker compose start loki` (ready again after about 80 s).

*"In the final test Prometheus was stopped too: the health went to
'degraded', every environment showed 'No data', never 0, no incident was
opened or closed by mistake, and it recovered by itself."*

**Backup:** do not stop anything live; show
`docs/screenshots/07-prometheus-down.png`.

## 9. Close (9:30 - 10:00)

*"Every agent is real and every action that changes something needs a human.
What is simulated is labelled: the faults, v3-broken and the two clouds. The
known limits are written in the README: for example the model's accuracy is
low, A2A covers only two agents, and resource advice is never applied
automatically."*

---

## If everything fails

1. Open [FINAL_SUMMARY.md](FINAL_SUMMARY.md): every live result with its times.
2. Show `docs/screenshots/` (every tab, taken on 26 December 2026).
3. Run the tests: `cd backend; .venv\Scripts\python -m pytest -q`
   (650 passed in Phase 14, about 3 minutes; start it early).

## After the demo

- Stop any fault: **Stop it by hand** on 8088 / 8089 / 8091 / 8092.
- Optional: `powershell -ExecutionPolicy Bypass -File scripts\demo-reset.ps1`
  removes only the demo's own rows (type `RESET`). Never run
  `docker compose down -v`: it deletes all stored history.
