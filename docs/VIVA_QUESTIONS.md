# Viva questions: SynAgents Orchestrator

Likely questions for every phase, with short answers in simple English,
based on this code. File paths are given so each answer can be checked.
Numbers come from [TEST_REPORT.md](../TEST_REPORT.md) and
[FINAL_SUMMARY.md](FINAL_SUMMARY.md). Updated in Phase 14 (26 December 2026).

---

### Overview

**1. What problem does the project solve?**
Operations teams notice problems late and fix them by hand. SynAgents
monitors a machine, predicts failures before they happen, proposes and runs
fixes after a human approves them, deploys new versions safely with
automatic rollback, and writes reports, all from one dashboard. Later phases
added a list of services with SLA, resource advice, alert-driven runs, A2A,
learning from past fixes, and two SIMULATED clouds with central logs.

**2. What are the five agents?**
Monitoring (reads Prometheus), Predictive Failure (risk scores with reasons),
Remediation (playbook fix, approval, verification), Deployment (approval,
health checks, automatic rollback) and Reporting (incident, daily and custom
reports as PDF/CSV). They are in [backend/app/agents/](../backend/app/agents/).

**3. Why "multi-agent"? Isn't it just one program?**
Each agent has one job, its own inputs and its own decision rules, and they
share one state through the orchestrator. They do run in one backend process,
which keeps deployment simple. "Agent" here means an autonomous component
with a goal, not necessarily a separate process or an LLM.

**4. Is there an LLM in it?**
No. Decisions are made by explicit rules, a statistical trend line and a
scikit-learn model. That is deliberate: every decision can be explained and
tested, and nothing depends on an external AI service.

### Orchestration (LangGraph)

**5. What does LangGraph do here?**
It runs the graph in [backend/app/orchestrator/graph.py](../backend/app/orchestrator/graph.py):
monitor → analyze → predict → route → (remediate | deploy | report) → log.
All nodes share one state dictionary. `route` is a conditional edge whose
choice comes from [rules.py](../backend/app/orchestrator/rules.py).

**6. How does `route` choose the next agent?**
First match wins: monitoring failed → report; a critical incident → remediate;
a predicted failure → remediate; a manual deploy/report request → there; a
warning or all normal → report. A current problem beats a forecast, and both
beat a manual request, so nothing is deployed while something is on fire.

**7. How often does it run, and can two runs overlap?**
Every `POLL_INTERVAL_SECONDS` (15 s), or on demand. Runs never overlap; a
second request while one runs gets `409 run_in_progress`.

**8. How does an approval survive a backend restart?**
The approval workflow calls LangGraph's `interrupt()` and the paused state is
saved by the PostgreSQL checkpointer
([remediation/checkpointer.py](../backend/app/remediation/checkpointer.py)).
After a restart the same workflow resumes from the database. Tested in Phase 7:
the backend was restarted with proposal #40 pending; it was still there with
the same ID, and approving it restarted the container and verified recovery.

### Monitoring and prediction

**9. Where do the metrics come from?**
Node Exporter reads the Linux kernel, Prometheus scrapes it every 5 s, and the
Monitoring Agent queries Prometheus with PromQL
([agents/monitoring/queries.py](../backend/app/agents/monitoring/queries.py)).
On Windows the "host" is Docker Desktop's Linux VM.

**10. How is the risk score calculated?**
Three signals, each 0-100, and the worst one wins
([ml/risk.py](../backend/app/ml/risk.py)): proximity (how close to the
limit), trend (a fitted line and when it would cross the limit) and anomaly
(how unusual the reading is for this machine). The worst wins so one real
alarm is never diluted by two calm signals.

**11. What machine-learning model do you use and why?**
A `StandardScaler` + `IsolationForest` (scikit-learn), trained on 20
features built from this machine's own stored history. Isolation Forest is
unsupervised, which fits because there are almost no labelled failures to
learn from.

**12. How accurate is the model?**
Honestly, poor. In Phase 14 the model (v41, trained on 4,477 readings over 4.8
days) was measured on 1,343 held-back readings it never saw: it raised 47
alarms, all false, and missed all 38 readings that came before a real
incident, so 0 % precision and 0 % recall. The model retrained on schedule
since; v45 (26 December) scored the same 0 %: 1,510 held-back readings, 25
flagged, all false, 7 missed. The card now calls this "Anomaly model accuracy
(Isolation Forest)", because the **early-warning track record** beside it
measures something else (see the last section). (Earlier models measured up to
33 % precision and about 1 % recall.) The project shows that number on the Predictions page
instead of hiding it, refuses to train on less than 60 minutes / 50 rows, and
relies mostly on the thresholds and the trend line.

**13. How do you avoid false alarms flapping on and off?**
A predicted failure opens only when the risk is at least 70 for 3 runs in a
row, and closes only when it is below 50 for 3 runs (`RUNS_TO_CONFIRM`,
`OPEN_AT`, `RESOLVE_BELOW`). This was added after a single odd reading opened
and closed 17 predicted failures in 5 minutes.

### Remediation and safety

**14. What can the Remediation Agent actually do?**
Only four allowlisted actions, written in code
([remediation/actions.py](../backend/app/remediation/actions.py)):
`restart_container`, `stop_container`, `collect_diagnostics` and
`clean_temp_files`. The playbook ([backend/playbooks.yml](../backend/playbooks.yml))
can only choose among them; it cannot run a command.

**15. How do you stop it from restarting the database by mistake?**
A target must carry the label `synagents.remediable=true`, and anything whose
name, service or image contains postgres, prometheus, grafana, backend,
orchestrator, socket-proxy or node-exporter is refused even if labelled.
The check runs again just before the action.

**16. Why doesn't the backend mount the Docker socket?**
The socket gives root-level control of the host. The backend talks to a
socket proxy that allows only reading containers/images and start, stop and
restart, with `POST=0` for everything else. Phase 7 also stopped publishing
the proxy's port, so only the backend can reach it. `demo-check.ps1` proves
it: a "create container" request answers 403.

**17. How do you know a fix worked?**
After the action the agent waits `VERIFY_WAIT_SECONDS` (30 s) and re-reads the
metric from Prometheus. "Succeeded" is only written if it is below the
recovery limit; otherwise the action is "failed", and after 2 failed attempts
the incident is escalated to a human. Since Phase 13 the metric is also read
just before an approved restart: if it has already recovered, nothing is run
and the action is saved as "not needed".

**18. What stops a double click from restarting twice?**
`UPDATE ... SET status='approved' WHERE id=? AND status='proposed'` is atomic
in PostgreSQL. Only the first request changes the row; the second gets 409.

### Deployment

**19. How does a deployment work?**
Pre-checks (allowlisted version, image exists, one live version, no critical
incident, risk below `DEPLOY_MAX_RISK` = 60, nothing else running) → human
approval → start the new version next to the old one → 5 health checks 3 s
apart plus Prometheus readings → stop the old one. If any check fails, the old
version is kept and the new one is stopped: an automatic rollback.

**20. How do you demonstrate a rollback without breaking something real?**
`v3-broken` is built with `BROKEN_HEALTH`, so its `/health` really answers
503. It is labelled **SIMULATED FAULT** everywhere. The failed check, the
rollback and the old version staying up are real.

### Reporting and data

**21. How do you prove the report numbers are real?**
Every number is a SQL query ([reporting/queries.py](../backend/app/reporting/queries.py)).
The Phase 7 end-to-end test generated a report and recomputed every figure
(readings, averages, peaks, incidents, actions, deployments, risk scores) with
its own independent SQL; all matched.

**22. What happens when the database or Prometheus is down?**
Tested in Phase 7. Prometheus down: health is "degraded", the monitor shows a
red banner and dashes, and no risk score is shown as current. PostgreSQL down:
live metrics continue, every stored-data view shows "Cannot use the database"
with the fix, and the backend reconnects by itself when it returns. Nothing
fake or stale is shown as live.

### Services and SLA (Phase 9)

**P9.1. What is the CMDB here?**
A `services` table listing the real parts of the system: 9 in Phase 9
(docker-host, node-exporter, prometheus, grafana, postgres, socket-proxy,
backend, frontend, demo-app), 13 today (plus alertmanager, aws-sim-app,
azure-sim-app and loki): each with its type, owner, importance, what it
depends on, and its targets.
It is filled once from [backend/services.yml](../backend/services.yml) and only
new names are ever added, so later edits survive restarts. Editing needs the
approver token, and every edit is written to the events table.

**P9.2. How is uptime measured?**
From Prometheus' own `up` series, scraped every 5 s. For each minute the
backend asks how many scrapes were made (`count_over_time`) and how many
succeeded (`sum_over_time`). Minutes with no scrapes are **no data**: the
laptop or Prometheus was off. They count as neither uptime nor downtime, and
the page always shows how much of the period was measured.

**P9.3. Why are some services "not measured"?**
Prometheus only scrapes node-exporter, itself, the demo app and (since
Phase 13) the two SIMULATED clouds: 5 of the 13 services. We do not guess the
others. Their status comes from fix times only, or is "not enough
data".

**P9.4. Is a deployment downtime?**
No. demo-app is one service with three versions. It is up when any healthy
version (v1 or v2) answers, so a normal switch where the old version is stopped
is not downtime. v3-broken never counts as up.

**P9.5. How is fix time checked?**
`resolved_at - opened_at`, compared with the service's target for critical or
warning incidents. Open incidents are shown as within, close to (80% of the
target used) or past the target. Checked by hand on incident #3:
29135.8 s against a 15-minute target, so missed.

**P9.6. Why does the live page say "not enough data" so often?**
The status is judged on 7 days and needs at least 10% of it measured. On
2026-12-24 only 8.69% of the last 7 days had been measured for node-exporter,
because the laptop was off most of the week. We show that honestly instead of
calling it 100%.

### Resource advice (Phase 10)

**P10.1. Does the system change container limits by itself?**
No. It is advice only. The backend never changes a limit or
docker-compose.yml, and the API has no endpoint that could. Each suggestion
ends with the `cpus:` / `mem_limit:` lines a person could copy in by hand.

**P10.2. Where do the numbers come from?**
Once a minute the backend asks Docker, through the existing socket proxy, for
each running container of a CMDB service: its details (limits) and one
`stats?stream=false` reading. All three calls are read-only and were already
allowed by `CONTAINERS: 1`, so the proxy got no new permission. The containers
are read in parallel in their own background task, so the 15-second
orchestrator run never waits.

**P10.3. Why not use the memory number Docker reports directly?**
Two reasons. First, it includes the file cache, which the kernel gives back
when needed, so we subtract it. We keep shared memory, though: PostgreSQL's
shared buffers are counted as "file" but cannot be given back. When we checked
live, postgres had 29.7 MiB of shared memory inside its 41.1 MiB of "file".
Second, with no limit set, Docker reports the whole machine's memory as the
"limit", so we read the limit from the container's settings and show "no limit
set".

**P10.4. How is the suggested limit worked out?**
The 95th percentile plus 30% headroom (50% for high-importance services),
rounded up, and for memory never below the highest value seen. It needs at
least 2 hours of samples; with less the answer is "not enough data".

**P10.5. How do you keep the SIMULATED FAULT from spoiling the advice?**
Samples of a container taken while a `container_cpu` incident was open on it
are left out, and the page says how many. A fault that never opened an
incident cannot be recognised and stays in. That is a stated limitation.

**P10.6. Did you check the numbers against Docker?**
Yes, against `docker stats --no-stream` on 2026-12-24. demo-v1 gave CPU 0.03%
against 0.02% and memory 31.48 against 31.62 MiB. Postgres memory was 48.25
against 49.27 MiB; docker also counts the active file cache. The collector
itself costs about 113-116 ms of CPU per collection, which is about 0.19% of one
core.

### Events, agent messages and A2A (Phase 11)

**P11.1. What does "event-driven" mean here?**
Prometheus checks 8 fast rules every 5 seconds, with no waiting time. When one
fires, Alertmanager calls a webhook on the backend, inside the Docker network.
The backend answers at once and starts one normal orchestrator run a moment
later. The 15-second schedule keeps running as the backup.

**P11.2. Does the backend trust the number in the alert?**
No. An alert only makes the next run happen sooner. The run re-reads
Prometheus and decides for itself. Only the alert's name, status and
fingerprint are kept, as a record of what started the run. A test sends an
alert saying "CPU 99%" while the real CPU is 10%, and no incident opens.

**P11.3. Why keep the old alerts, which wait 1 to 5 minutes?**
They answer a different question ("has this been bad for a while?") and the
user wanted them kept. The new `event-thresholds` group sits beside them. A
test fails if its limits or queries ever differ from `backend/app/limits.py`
and the backend's own queries.

**P11.4. How is the webhook protected?**
It needs its own secret, `EVENT_WEBHOOK_SECRET`. The approver token is
refused, even when it is set as the secret. The data is checked (422 if it is
not an Alertmanager v4 payload) and repeats are ignored. The dashboard's nginx
answers 404 for `/api/events/`, and the backend refuses calls that came
through a proxy. Alertmanager reads the secret from a file made when its
container starts, so the secret is never in the project files.

**P11.5. What stops an alert storm from starting hundreds of runs?**
Alerts that arrive within 1 second join one run, and event runs are at least
5 seconds apart. A test sends 1000 alerts in 40 calls and gets 1 run.

**P11.6. Were events faster? Give the real numbers.**
Over 5 trials each, from the limit crossing to the incident opening:
- Events on (random start): 1.20, 1.26, 1.19, 1.23 and 3.14 s (average 1.60 s).
- Schedule only: 0.43, 5.09, 0.59, 11.19 and 0.96 s (average 3.65 s).

So events cut the slowest case from 11.19 s to 3.14 s. But the schedule was
faster in 3 of its 5 trials. Prometheus gets a new reading every 5 s and the
schedule is about 3 of those steps, so a scheduled run comes about 0.5, 5.5 or
10.5 s after a crossing. An event run waits about 1 s on purpose, to join
alerts that arrive together. Five trials is a small sample.

**P11.7. What if Alertmanager is down?**
Nothing calls the webhook, and nothing else changes: the schedule does not
depend on events. We measured with Alertmanager stopped, and every incident
was still opened by the schedule. A test checks the same. In Phase 14 it was
stopped for 2 minutes again: runs went on every 15 s. Weak point: the
dashboard does not say that Alertmanager is down.

**P11.8. Are the agent messages just a log?**
No. Each agent builds its input from its messages. The Predictive Agent gets
only its "readings ready" message, not the shared state. The Remediation Agent
gets its work orders and "failure predicted" messages. A test changes a
message and the decision changes with it. LangGraph still decides the order.

**P11.9. Can a message approve a fix?**
No. Nothing reads a message to approve, run or skip an action. Approving still
needs a person with the approver token. A test saves forged "approve"
messages, and the action stays "proposed".

**P11.10. Won't a message every 15 seconds fill the database?**
A calm scheduled run stores one summary message, not its hand-overs. Rows
older than 7 days are deleted once an hour, from `agent_messages` only.

**P11.11. What is A2A, and what does your system offer through it?**
A2A (Agent2Agent) is an open protocol that lets agents from different systems
ask each other things. We use spec v1.0.0 and the official a2a-sdk 1.4.1. The
Monitoring Agent and the Reporting Agent each publish an Agent Card with one
read-only skill: "current health" and "latest incident report". Every call
needs its own `A2A_TOKEN`, and it is only reachable on 127.0.0.1. There is no
skill to fix, deploy or approve anything.

### Adaptive learning (Phase 12)

**P12.1. What does the system learn?**
For each situation (incident or predicted / metric / severity / CMDB service)
and each action, it counts verified successes and verified failures from the
existing tables. Nothing is copied into a new table; the numbers are computed
when needed.

**P12.2. What is the formula, and why not a neural network?**
Score = (successes + 1) / (tries + 2), with a 95% range of score +/- 1.96 x
sqrt(score x (1 - score) / (tries + 2)). It is easy to explain and check by
hand, and with a few dozen results a neural network would learn nothing
useful. The "+1 / +2" stops 1 success from 1 try looking like 100%.

**P12.3. Work one out.**
restart_container on critical container_cpu incidents had 8 successes and 0
failures: (8 + 1) / (8 + 2) = 0.90, range 0.71 to 1.0. After one more verified
restart: 10 / 11 = 0.91, range 0.74 to 1.0.

**P12.4. What is not counted, and why?**
Dry runs (nothing ran), expired actions (nobody decided), unknown results,
and read-only diagnostics (they cannot fix anything). Rejections are shown
separately and never scored: a person saying "no" says nothing about whether
the fix works.

**P12.5. When is there no score?**
With fewer than 5 verified results (`LEARNING_MIN_RESULTS`). The dashboard
then says "Not enough data yet" instead of a number.

**P12.6. Can learning approve or run a fix?**
No. It only chooses the order of rules, and only when several enabled rules
match. It never chooses an action riskier than the playbook's first choice,
and every disruptive action still waits for a person with the approver token.
A test checks that the learning code never calls approve, run or the Docker
client, and that an approval without the token is still refused.

**P12.7. Did learning change any real decision?**
No. A replay of the 28 real proposals, in time order, with only what was
known each time, gave 0 changes: today's playbook has only one enabled rule
per problem, so there is nothing to rank. It adds advice only.

**P12.8. What is "watch first", and why be careful with it?**
How often a closed incident of this kind cleared with no fix, and how long it
took. If it usually did, the approver is told to consider waiting, but the
proposal is still made. A stopped SIMULATED FAULT also looks like "cleared by
itself", so on this project the number is too high.

**P12.9. What if learning breaks?**
The playbook works exactly as before and the advice says "Learning was
unavailable". This is tested with a database error and with a bug in the advisor.

**P12.10. What is the weakness you found?**
"Verified" checks the state after the fix, not what caused it. In the live
test the SIMULATED FAULT stopped by itself before the restart was approved,
and the restart still counted as a success. 3 of 10 verified restarts began
with the CPU already low. Phase 13 fixed this (see P13.7).

### Environments and central logs (Phase 13)

**P13.1. Is this really multi-cloud?**
No, and it never says so. There is no cloud account. "aws-sim" and
"azure-sim" are two small containers on this computer, marked SIMULATED
everywhere. Their CPU readings are real measurements of those containers;
only the cloud is simulated. "local" is the only REAL environment.

**P13.2. Why a separate Prometheus job and not the job "node"?**
The host numbers take an average or a maximum over the job "node". Putting
another machine in it would mix two machines into one number. The clouds are
in the job "cloud-sim" with `environment` and `provider` labels, and a test
checks the host numbers did not change.

**P13.3. Can the Deployment Agent touch the simulated clouds?**
No. Its Docker client is wrapped: start, stop and restart refuse any
container that is simulated or not a demo version (`not_deployable`). The
Remediation agent may restart them, but only after a person approves.

**P13.4. What if one environment stops answering?**
Its card shows "No data" (never 0); the others keep working, because each
environment has its own queries, its own CMDB service and its own cooldown.

**P13.5. What does Loki add, and what if it is down?**
The apps' own log lines in one place, kept 7 days. Each incident keeps the
lines from the 5 minutes before it opened, and the report counts them by
level ("No log lines found" when there are none). If Loki is down the apps
drop lines from a small queue and keep working; the backend retries for 30
minutes and the rest of the workflow never waits for it.

**P13.6. Log text comes from the apps. Is that safe?**
It is treated as untrusted: control characters removed, cut to 500
characters, shown as plain text, filters allowlisted. Nothing reads log text
to start, approve or change an action. Tokens, passwords, headers and query
strings are never logged.

**P13.7. What did Part A change?**
Just before an approved restart runs, the metric is read again; if it has
already recovered the restart is not run (`not_needed`). In the learning
score such fixes are shown as "already recovered before the fix" and not
counted: demo-app restarts went from 9 of 9 (0.91) to 7 of 7 (0.89), with 2
already recovered.

**P13.8. How would you add a real cloud VM?**
Not tested. Node Exporter on the VM listening only on a private address,
reached over a VPN or SSH tunnel, in its own Prometheus job with
environment and provider labels. Port 9100 must never be opened to the
internet.

### Final phase (Phase 14)

**P14.1. What did the last phase change?**
No new feature. One fix: the incident report could be written while the
fix was still being checked, so report #125 said "#62 running" although #62
succeeded 21 seconds later. Now the automatic report waits while the fix is
proposed, approved or running, for at most 20 minutes after the incident
closed (`REPORT_FIX_WAIT_MINUTES`). After that it says "result not known yet".

**P14.2. Why did that bug come back after Phase 7 had fixed it?**
Phase 7 put the wait in the once-a-minute ticker. Phase 11 added a second
path: the "incident resolved" message goes straight to the Reporting Agent,
and that path did not wait. Now both paths use the same rule, in one place
([reporting/service.py](../backend/app/reporting/service.py)).

**P14.3. What if the backend restarts during the wait?**
Nothing is kept in memory. Each time, the decision is made again from the
database: is a fix for this incident still unfinished, and how long ago did
the incident close? A test makes a new service on the same database (a
restarted backend) and checks the report still waits, then shows the final
result.

**P14.4. Did it work live?**
Yes. Incident #149 closed at 08:49:31 while restart #65 was being checked.
The Reporting Agent replied "waits for its fix (#65 running) to finish".
Report #127 was made at 08:50:05, after the check, and says "#65 succeeded".

**P14.5. How did you test a clean install without touching your data?**
A second copy of the project, from the committed files only, with its own
name (`synagentstest`), ports (13000-19100), network (172.29.0.0/24),
volumes and example secrets. It started healthy from an empty database, and
approving without a token (401) or with a wrong one (403) was refused there.
Afterwards only that copy was removed; the real project still had all its
volumes and 51 incidents.

**P14.6. How early did the early warning come?**
In the slow-fault test the warning came 3 min 10 s after the fault started,
and 131 s before the limit was crossed (incident #148). In the second try
the restart was approved at 69.8%, just under the 70% limit: no incident
opened, and the restart was verified at 6.2%.

**P14.7. What happened when you stopped Loki, Alertmanager and Prometheus?**
Loki: the Environments page said "Loki did not answer within 3 s", the logs
page answered 503, everything else went on; Loki kept its stored lines.
Alertmanager: runs went on every 15 s; but the dashboard does not say that
Alertmanager is down, which is a limitation. Prometheus: health "degraded",
every environment "No data" (never 0), no readings stored, no incident
opened or closed by mistake; it recovered by itself.

**P14.8. Is a rejection respected?**
Yes. After restart #67 was rejected, the fault ran on for 4 min 32 s: 18 runs,
0 new proposals. The agent said "rejected #67. Not proposing it again. Left
for a human."

**P14.9. Did anything go wrong in the live tests?**
Yes, and it is written down. The first slow-fault approval came after the
fault had ended by itself, so the restart was not run ("not needed"). One
"rejection" (#66) was really an approval: the log shows the approve call, so
it ran and was verified, and the test was repeated with #67. Two deployments
were first blocked with "OLDER build" until the containers were recreated.

**P14.10. Which ports can other computers reach?**
None. Every published port is bound to 127.0.0.1. Node Exporter publishes no
port: it runs on the Docker VM's own network, and only Prometheus and the
backend reach it, at 172.28.0.1:9100. From Windows it could not be reached,
on localhost or on the PC's network address.

**P14.11. Is any secret in git?**
No. A search of all 31 commits found none of the real `.env` values, `.env`
was never committed, and no private keys or cloud keys. The only hits are
public placeholders: the development Postgres password in `.env.example`
and two test-only tokens in `backend/tests/conftest.py`.

**P14.12. How much of the use case is done?**
See the table in the README: most points are Done; A2A, adaptive learning,
SLA and resource advice are Partly; multi-cloud and cloud logs are
SIMULATED. The real A2A protocol covers only the Monitoring and Reporting
agents.

### Early-warning track record (after Phase 14)

**T1. What is the difference between the model's score and the track record?**
The model score tests the Isolation Forest alone on held-back readings:
0 % (v45). The track record asks whether the warnings the system *really
stored* came true. Those warnings come from the whole warning system (limits,
trend lines, the anomaly model and the rules that open a predicted failure),
so the card says plainly that it does not measure the ML model alone.

**T2. How is a warning matched to an incident?**
The same metric and target, the incident opening strictly after the warning,
within 60 minutes (the reports' window), and one-to-one: oldest warning first,
each claims the earliest incident nobody has claimed. So five warnings before
one incident give one correct and four false alarms, not five correct.

**T3. What are the four groups?**
Correct; false alarm (also load and network warnings, which can never be
followed by an incident, and repeat warnings); acted on early (a real fix ran
after the warning and before any incident: shown apart, never counted as
correct, because nobody knows what would have happened); too recent to judge
(the 60 minutes have not ended).

**T4. What are the real numbers?**
26 December, 15:30 UTC. Host: 51 warnings, 5 correct, 46 false alarms (28
on load/network, 4 repeats), 5 incidents warned, 12 missed: **precision 10 %
(5 of 51), recall 29 % (5 of 17)**, median warning 13 min 42 s. Demo
containers (SIMULATED): 5 warnings, 4 correct, 1 repeat false alarm, 4
warned, 19 missed: **precision 80 % (4 of 5), recall 17 % (4 of 23)**, median
3 min 48 s. 16 incidents came before forecasting began and are not judged.

**T5. Isn't 80 % good?**
It is 4 of 5, all in SIMULATED faults, which proves very little. And one of
the four (warning #55) only counts because the next test, a separate fast
fault on the same container, opened incident #149 five minutes later; the
rule cannot tell two faults apart. Without it that warning would have been
"acted on early" (its restart ran first). The rule was not changed for it.

**T6. Why not leave load and network out? Precision would be higher.**
That would be tuning the definition to get a better number. They are warnings
the system really raised, so they count, and the card says how many there are.

**T7. What does "Not measured" mean on this card?**
Nothing to divide by: no judged warnings, or no incidents to warn about. It is
shown instead of 0 % or 100 %, because both would look like results.

**T8. What was found by checking it by hand?**
The first version put warning #41 in "acted on early", though incident #127
had opened before its fix (#127 was already claimed by warning #40). The rule
became "the fix must come before *any* incident", with a test for that case.
Host cpu was checked pair by pair with SQL: 5 correct, 4 repeats, median
822 s: the same as the API.

### Testing and engineering

**23. How did you test it?**
650 backend tests in Phase 14 (632 in Phase 13, 555 in Phase 12, 524 in
Phase 11, 363 in Phase 7), run with pytest and fake Prometheus, Docker, Loki
and SQLite; 5 dashboard tests; end-to-end tests on the running stack
([scripts/e2e_check.py](../scripts/e2e_check.py)); live tests where a person
approved every fix and deployment; outage tests (Loki, Alertmanager,
Prometheus, PostgreSQL); a headless browser check of every tab for console
errors; and a clean install as a separate copy with its own ports, network
and volumes. Results are in [TEST_REPORT.md](../TEST_REPORT.md).

**24. What bugs did end-to-end testing find that unit tests missed?**
Seven, for example: `docker compose up` started all three demo versions, so
every deployment was blocked; Docker Desktop's containerd store gives every
rebuild a new image ID, which looked like an "older build"; the incident
report was written before the fix was verified (and, through a second path
added in Phase 11, again until Phase 14); and stopping the simulated fault
stopped nothing once a SIGTERM handler was added. Each now has a test that
fails without the fix.

**25. What are the main limitations and future work?**
One shared approval token instead of user accounts; one backend process; a
weak ML model on little data; only four remediation actions; simulated
faults and SIMULATED clouds; A2A for only two agents; advice-only resource
and learning features; no HTTPS. Future work: real logins and roles, more
actions and playbooks, a real cloud VM over a VPN, alert notifications,
showing Alertmanager's own health, and a model trained on longer history.
