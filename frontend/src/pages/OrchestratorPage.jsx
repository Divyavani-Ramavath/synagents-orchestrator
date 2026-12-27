import { useCallback, useState } from 'react'
import {
  getAgentActions,
  getConversations,
  getDeploymentVersions,
  getIncidents,
  getOrchestratorGraph,
  getOrchestratorRuns,
  getOrchestratorStatus,
  getPendingRemediation,
  getReports,
  runOrchestrator,
} from '../api.js'
import ActivityLog from '../components/ActivityLog.jsx'
import AgentConversation from '../components/AgentConversation.jsx'
import AgentGraph from '../components/AgentGraph.jsx'
import ErrorNote from '../components/ErrorNote.jsx'
import IncidentsTable from '../components/IncidentsTable.jsx'
import { byEnvironment, EnvFilter } from '../components/EnvBadge.jsx'
import Loading from '../components/Loading.jsx'
import PageHeader from '../components/PageHeader.jsx'
import RunHistory from '../components/RunHistory.jsx'
import { formatPercent } from '../format.js'
import { usePolling } from '../hooks/usePolling.js'

const REFRESH_MS = 5_000

export default function OrchestratorPage() {
  // Bumping `version` changes the loader functions below, which makes
  // usePolling fetch again immediately (used after pressing the button).
  const [version, setVersion] = useState(0)
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState(null) // { run } or { error }

  // `version` is listed only to create a new function after each manual run.
  const loadStatus = useCallback((signal) => getOrchestratorStatus(signal), [version])
  const loadIncidents = useCallback((signal) => getIncidents(signal), [version])
  const loadActions = useCallback((signal) => getAgentActions(signal), [version])
  const loadRuns = useCallback((signal) => getOrchestratorRuns(signal), [version])

  const status = usePolling(loadStatus, REFRESH_MS)
  const graph = usePolling(getOrchestratorGraph, 60_000)
  const incidents = usePolling(loadIncidents, REFRESH_MS)
  const [incidentEnv, setIncidentEnv] = useState('') // Phase 13: '' = every environment
  const actions = usePolling(loadActions, REFRESH_MS)
  const pending = usePolling(getPendingRemediation, REFRESH_MS)
  const deployments = usePolling(getDeploymentVersions, REFRESH_MS)
  const reports = usePolling(getReports, REFRESH_MS)
  const runs = usePolling(loadRuns, REFRESH_MS)
  const conversations = usePolling(getConversations, REFRESH_MS)

  async function runNow() {
    setRunning(true)
    setResult(null)
    try {
      setResult({ run: await runOrchestrator(new AbortController().signal) })
    } catch (error) {
      setResult({ error })
    }
    setRunning(false)
    setVersion((v) => v + 1)
  }

  const lastRun = status.data?.last_run
  const scheduler = status.data?.scheduler
  const events = status.data?.events

  return (
    <>
      <PageHeader
        title="Orchestrator"
        description={
          <>
            {scheduler
              ? scheduler.enabled
                ? `Runs automatically every ${scheduler.interval_seconds} seconds.`
                : 'Automatic runs are off (ORCHESTRATOR_SCHEDULER_ENABLED=false).'
              : 'Status unknown.'}
            {events &&
              (events.enabled
                ? ` Alerts also start runs at once (${events.runs_started} so far; ${events.repeats} repeated alert(s) ignored).`
                : ' Alerts do not start runs (EVENT_WEBHOOK_SECRET is not set); the schedule does the work.')}
          </>
        }
      >
        <button className="primary" onClick={runNow} disabled={running}>
          {running ? 'Running\u2026' : 'Run orchestrator now'}
        </button>
      </PageHeader>

      {status.error && <ErrorNote error={status.error} />}
      {result?.error && <ErrorNote error={result.error} />}
      {result?.run?.status === 'failed' && <RunFailure run={result.run} />}

      <section aria-labelledby="graph-heading">
        <h2 id="graph-heading">Agent graph</h2>
        {graph.error && <ErrorNote error={graph.error} />}
        <Loading of={graph} what="the agent graph" />
        {graph.data && <AgentGraph graph={graph.data} path={lastRun?.path}
          waiting={pending.data?.pending.length ?? 0}
          deployStatus={deployments.data?.active?.status}
          reportsGenerating={reports.data?.generating ?? 0} />}
      </section>

      <section aria-labelledby="state-heading">
        <h2 id="state-heading">Last run</h2>
        <LastRun run={lastRun} source={status.data?.last_run_source} loading={!status.data} failed={Boolean(status.error)} />
      </section>

      <section aria-labelledby="runs-heading">
        <h2 id="runs-heading">Recent runs and what started them</h2>
        {runs.error && <ErrorNote error={runs.error} />}
        <Loading of={runs} what="the recent runs" />
        {runs.data && <RunHistory runs={runs.data.runs} />}
      </section>

      <section aria-labelledby="conversation-heading">
        <h2 id="conversation-heading">Agent conversation</h2>
        <p className="subtitle">
          The messages the agents handed their work over with, in order. A message only informs
          an agent; approving still needs a person with the approver token.
        </p>
        {conversations.error && <ErrorNote error={conversations.error} />}
        <Loading of={conversations} what="the conversations" />
        {incidents.data && conversations.data && (
          <AgentConversation incidents={incidents.data.incidents}
            conversations={conversations.data.conversations} />
        )}
      </section>

      <section aria-labelledby="incidents-heading">
        <h2 id="incidents-heading">Incidents</h2>
        {incidents.error && <ErrorNote error={incidents.error} />}
        <Loading of={incidents} what="the incidents" />
        {incidents.data && (
          <>
            <EnvFilter id="incident-env" rows={incidents.data.incidents} value={incidentEnv}
              onChange={setIncidentEnv} />
            <IncidentsTable incidents={byEnvironment(incidents.data.incidents, incidentEnv)} />
          </>
        )}
      </section>

      <section aria-labelledby="activity-heading">
        <h2 id="activity-heading">Agent activity log</h2>
        {actions.error && <ErrorNote error={actions.error} />}
        <Loading of={actions} what="the activity log" />
        {actions.data && <ActivityLog actions={actions.data.actions} />}
      </section>
    </>
  )
}

// A run that started but could not finish (for example: the database is down).
function RunFailure({ run }) {
  return (
    <p className="note note-error" role="alert">
      <strong>The run failed: {run.error.message}</strong> {run.error.hint} It stopped after:{' '}
      {run.path.at(-1) ?? 'the start'}.
    </p>
  )
}

function LastRun({ run, source, loading, failed }) {
  if (failed) return <p className="empty-text">The last run cannot be shown: see the error above.</p>
  if (loading) return <p className="empty-text">Loading{'\u2026'}</p>
  if (!run) {
    return (
      <p className="empty-text">
        The orchestrator has not run since the backend started and nothing is stored yet. Press
        &ldquo;Run orchestrator now&rdquo;.
      </p>
    )
  }
  const metrics = run.state.latest_metrics
  return (
    <div className="card last-run">
      <dl>
        <dt>Finished</dt>
        <dd>
          {new Date(run.finished_at).toLocaleTimeString()} ({run.trigger}
          {source === 'database' ? ', restored from the database' : ''})
        </dd>
        <dt>Route chosen</dt>
        <dd>
          <strong>{run.route ?? 'none'}</strong> {run.route_reason && `\u2014 ${run.route_reason}`}
        </dd>
        <dt>Metrics</dt>
        <dd>
          {run.monitoring_ok === false
            ? `Monitoring failed: ${run.monitoring_error?.message} ${run.monitoring_error?.hint}`
            : metrics
              ? `CPU ${formatPercent(metrics.cpu_percent)} \u00b7 Memory ${formatPercent(metrics.memory_percent)} \u00b7 Disk ${formatPercent(metrics.disk_percent)}`
              : 'No metrics'}
        </dd>
        <dt>Active incidents</dt>
        <dd>{run.state.active_incidents.length}</dd>
        <dt>Pending actions</dt>
        <dd>
          {run.state.pending_actions.length}
          {run.state.pending_actions.length > 0 &&
            (run.route === 'remediate'
              ? ' (handed to the Remediation Agent; see the Remediation page for proposals)'
              : run.route === 'deploy'
                ? ' (seen by the Deployment Agent; see the Deployments page)'
                : ' (recorded for a stub agent; nothing was executed)')}
        </dd>
      </dl>
    </div>
  )
}
