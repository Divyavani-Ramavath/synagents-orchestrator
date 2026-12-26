# Demo script: SynAgents Orchestrator in 10 minutes

For the presenter. **What to click** is in bold, *what to say* is in
italics, and every section has a backup plan. Times in brackets are the
running total.

Everything shown is real except the **SIMULATED** faults, which you must
call simulated when you show them: the demo app's two CPU fault buttons, and the
`v3-broken` version. Their effects (CPU use, failed health checks, restarts,
rollbacks) are real and measured.

---

## Before the audience arrives (15-30 minutes before)

1. Start Docker Desktop and wait for "Engine running".
2. In PowerShell, in the project folder:

   ```powershell
   docker compose up -d --build
   powershell -ExecutionPolicy Bypass -File scripts\demo-check.ps1
   ```

   Wait for `READY FOR THE DEMO`. **Start at least 15 minutes early**: right
   after a start, memory and CPU climb, the Predictive Agent sees a steep
   trend, and deployments are refused until the risk settles. That is
   correct behaviour, but it costs you the deployment demo.
3. Optional, to start clean: `powershell -ExecutionPolicy Bypass -File scripts\demo-reset.ps1`
   (type `RESET`). It removes only the demo's own rows; it keeps the
   measured metrics and the model. Run `demo-check.ps1` again afterwards.
4. Open these browser tabs, zoomed so the back row can read them (Ctrl +):
   - Dashboard: <http://localhost:5173>
   - demo-app v1: <http://localhost:8088>
   - Prometheus targets: <http://localhost:9090/targets> (backup only)
5. In the dashboard, on the **Remediation** or **Deployments** tab, type your
   name and the `APPROVER_TOKEN` from `.env` into the approver form once; the
   tab remembers it.
6. Have [TEST_REPORT.md](../TEST_REPORT.md) open in a second window, in case
   a live step fails and you need to show a recorded result.

---

## 1. The problem and the system (0:00 - 1:00)

**Show:** the **System monitor** tab.

*"Operations teams watch dashboards, notice problems late, and fix them by
hand. SynAgents is five cooperating agents (Monitoring, Predictive Failure,
Remediation, Deployment and Reporting) joined by a LangGraph orchestrator.
They watch a real machine, predict trouble, propose fixes, deploy safely and
write reports. A human approves anything that changes the system."*

*"These numbers are live: Prometheus reads them from the kernel through
Node Exporter. On Windows that is Docker Desktop's Linux VM."*

**Backup:** if the cards show dashes, wait 30 s (a rate needs two readings).
If a red banner names Prometheus, run `docker compose up -d prometheus`.

## 2. The orchestrator (1:00 - 2:00)

**Click:** the **Orchestrator** tab.

*"Every 15 seconds LangGraph runs this graph: monitor, analyze, predict,
then route chooses one agent: remediate if something is critical or
predicted to fail, deploy if a deployment was requested, otherwise report.
The highlighted path is the last real run, and 'Route chosen' says why."*

**Point at:** the Incidents table and the Agent activity log. *"Every row
comes from PostgreSQL."*

**Backup:** press **Run orchestrator now** if the last run looks old.

## 3. Prediction (2:00 - 3:00)

**Click:** the **Predictions** tab.

*"The Predictive Failure Agent scores the risk of a failure that has not
happened yet, from 0 to 100, for each metric, and always says why: how close
the metric is to its limit, where its trend is heading, and whether it is
unusual for this machine. The worst signal wins."*

**Point at:** the reasons under each score and the forecast charts (solid =
measured, dotted = projected).

*"If there is not enough history it says so instead of guessing, and the
model's accuracy is shown honestly. It is low on this machine, and we say so."*

**Backup:** if a card says "No current risk score", read the message aloud:
it names the cause (usually Prometheus). That honesty is the point.

## 4. Safe deployment with automatic rollback (3:00 - 5:30)

**Click:** the **Deployments** tab. *"v1 is live."*

1. **Pick v2 → "Request deployment of v2" → confirm.** *"The agent runs pre-checks first: is
   the risk low, is anything critical open, is another change running."*
   **Approve.** *"It starts v2 next to v1, checks /health five times and
   reads its metrics in Prometheus, and only then stops v1."* About 30 s
   → **succeeded**.
2. **Pick v3-broken (badge SIMULATED FAULT) → Request deployment → confirm → Approve.**
   *"This version is broken on purpose: its health check answers 503. Watch
   the first check fail."* → *Rolling back* → **rolled_back**. *"v2 never
   stopped serving. Nobody had to press anything."*

**Backup:**
- *"Risk NN/100 is at or above the limit"* or *"Predicted failure on: …"*:
  the pre-checks refused, correctly. Say: *"The agent refuses to deploy while
  the machine looks unhealthy. That is a safety feature."* Show the
  reason, then show the recorded rollback in the **Deployment history**
  table (or in TEST_REPORT.md) and move on.
- *"2 versions are running"*: wait 10 s; the backend stops the extra one.

## 5. Incident → approval → real fix → verified (5:30 - 8:00)

**Switch to** the demo-app tab (<http://localhost:8088>).

*"Now a SIMULATED fault: this button makes the demo container burn its
whole CPU limit. The load is artificial; everything measured from here on
is real."*

1. **Click "SIMULATED FAULT: start CPU load".**
2. **Dashboard → Remediation tab.** Within about 40 s a **Pending approval**
   appears: `restart_container on synagents-demo-v1`, with the reason, the
   risk and a 15-minute countdown. *"The agent chose the fix from a playbook.
   It can only pick from four allowlisted actions, and only on containers
   labelled as safe. Nothing has run yet."*
3. **Approve.** *"The restart goes through a socket proxy that allows only
   start, stop and restart. The backend has no Docker socket. Thirty seconds
   later the agent re-reads the CPU in Prometheus."* About 45 s →
   **succeeded**, with *Before ≈ 100 %, After ≈ 4 %*. The incident is
   resolved.
4. *(Optional, if time allows: show **Reject** on a second fault. Nothing
   runs, and the incident is left for a human.)*

**Backup:**
- No proposal after a minute: open the **Orchestrator** tab and check the
  incident exists. If the last restart was under 2 minutes ago, the agent is
  waiting out its cooldown; say so.
- The approval errors with `invalid_approver_token`: retype the token from
  `.env`.
- Stop the fault by hand at any time on the demo-app page (**Stop it by hand**). It also
  stops by itself after 10 minutes.

### Optional: the early warning (needs about 3 extra minutes)

Show this *instead of* the sudden fault above, or with extra time. Start it at
least 2 minutes after the last restart, because of the cooldown.

1. On the demo-app tab, **click "SIMULATED SLOW FAULT: start climbing load"**.
   *"This one builds up slowly, like a real problem often does."*
2. **Predictions tab.** The *Container CPU* gauge rises, and a row appears under
   **Predicted failures** with the expected time. *"Nothing has failed yet. The
   trend line says it will."*
3. **Remediation tab.** Approve the restart. *"We fixed it before the limit was
   reached, so no incident was ever opened."*

## 6. Reports (8:00 - 9:00)

**Click:** the **Reports** tab.

*"When the incident resolved, the Reporting Agent wrote this report by
itself."* **Click View** on the newest *incident* report: the timeline
(detected → proposed → approved → restarted → verified → resolved) with the
real numbers.

**Click PDF** (download). *"Every number is a database query, and the
simulated parts are labelled SIMULATED."*

**Backup:** if the automatic report has not appeared yet (it waits until the
fix is verified), generate a **custom** report for the last hour with the
form.

### Optional: Services & SLA (about 1 extra minute)

**Click:** the **Services & SLA** tab.

*"This is our list of services, the CMDB, with each one's owner, importance and
dependencies, and whether it met its targets."* Point at:

1. The **uptime** column. *"Measured from Prometheus scrapes. The small text
   says how much of the period was really measured. The rest is 'no data',
   because the laptop was off, and we never count it as up or down."*
2. A service with **not measured**. *"Prometheus doesn't scrape this one, so we
   don't invent a number."*
3. **Fix times**: met, missed and open incidents against the target.
4. **Click a service** to see its dependencies and edit history. The edit form
   needs the approver token, like approvals do.

The newest incident report also has a **Service level (SLA)** section.

### Optional: Resources (about 1 extra minute)

Needs at least 2 hours of collected samples, so start the stack well before
the audience arrives. With less, every row honestly says "not enough data";
show that instead and explain why.

**Click:** the **Resources** tab.

1. Point at the notice. *"Advice only. Nothing is changed automatically. The
   backend only reads CPU and memory through the same locked-down socket
   proxy."*
2. The table. *"Average, 95th percentile and highest, for 24 hours and 7 days,
   and how much of that was really measured. A stopped version has no sample,
   never a zero."*
3. **Click a service.** Read its reason and risk. *"If I agreed, I would copy
   these lines into docker-compose.yml myself."*
4. Point at **Could be saved** and at the small charts, which show one line per
   container with the limit as a dashed line.

### Optional: events and the agent conversation (about 2 extra minutes)

Needs `EVENT_WEBHOOK_SECRET` set in `.env` (otherwise the Orchestrator page
says alerts do not start runs, which is also worth showing).

**Click:** the **Orchestrator** tab.

1. Read the line under the title: *"Alerts also start runs at once."*
   *"Prometheus checks fast rules every 5 seconds and Alertmanager calls the
   backend. The 15-second schedule keeps running as the backup."*
2. Start the **SIMULATED FAULT** on the demo app (as in part 5). Within a
   few seconds, **Recent runs** shows a run started by **event**. *"The
   alert only made the run come sooner. The run read Prometheus itself and
   opened the incident."* (Measured: 1.2 to 3.1 s from crossing the limit,
   against up to 11.2 s with the schedule only.)
3. **Agent conversation:** pick that incident. Read it top to bottom:
   incident opened, work order, the Remediation Agent's decision, and later
   "fix finished" and "report made". *"Each agent reads its input from these
   messages. None of them can approve anything; that still needs my token."*
4. Stop the fault.

### Optional: what past results say (about 1 extra minute)

During part 5, when the restart proposal is waiting:

1. Point at the **"What past results say"** box on the proposal: *"restart_container
   worked 9 of 9 times in this situation, likely between 74% and 100%."* (The
   numbers on the day will be whatever the database holds.)
2. *"This is advice only. Learning cannot approve, run or skip anything, and
   the approval still needs my token."*
3. Scroll to **Learning** on the same tab: the table per situation and the
   score over time. *"Most of this history comes from my SIMULATED FAULT
   tests, so it is a demonstration of the method, not proof that restarts
   always work."*
4. If asked "did it change anything?": *"No. Replaying the real history gave
   0 changes, because each problem has only one enabled rule."*

### Optional: environments and logs (about 3 extra minutes)

1. Open the **Environments** tab. *"Three environments: local is REAL. aws-sim
   and azure-sim are SIMULATED clouds: containers on this laptop, with real CPU
   readings. No cloud account is used."*
2. Open <http://localhost:8091> and press its **SIMULATED FAULT** button.
   Within about 15 s an incident opens on aws-sim; the local and azure-sim
   cards stay calm.
3. On **Remediation**, filter by environment `aws-sim` and approve the restart
   with the token **while the fault is still running** (if the CPU has already
   recovered, the action is recorded as "not needed" and nothing runs).
4. Open the incident's **Logs** link: the lines from the 5 minutes before it
   opened, for example `SIMULATED FAULT started`. *"Log text is shown as plain
   text and can never start or approve anything."*

## 7. Resilience and close (9:00 - 10:00)

*"We tested failures: Prometheus stopped, the database stopped, the backend
restarted while an approval was pending. The dashboard shows a clear error,
never old numbers as live, and a pending approval survives a restart because
LangGraph keeps the paused workflow in PostgreSQL."*

Optional live proof (20 s): `docker compose stop prometheus` → the System
monitor shows a red banner and dashes → `docker compose start prometheus`.

*"Limitations: one shared approval token instead of user accounts, the
machine learning model is still weak on this little data, and the faults are
simulated. Future work: real user logins, more remediation actions, and
Kubernetes."*

---

## If everything fails

1. `docker compose ps`: start whatever is not running with `docker compose up -d`.
2. `powershell -ExecutionPolicy Bypass -File scripts\demo-check.ps1` names the
   broken part and its fix.
3. If the stack cannot start at all (no Docker, no network), present from the
   recorded evidence: the screenshots in [docs/screenshots/](screenshots/)
   and the results in [TEST_REPORT.md](../TEST_REPORT.md). Say plainly that
   these are recorded, not live.

## After the demo

`powershell -ExecutionPolicy Bypass -File scripts\demo-reset.ps1` (type `RESET`)
clears the demo's incidents, actions, deployments and reports. To stop
everything and keep all data: `docker compose down`.
