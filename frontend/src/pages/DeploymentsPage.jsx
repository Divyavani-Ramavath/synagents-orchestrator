import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  approveDeployment,
  getDeployments,
  getDeploymentVersions,
  getOrchestratorGraph,
  getOrchestratorStatus,
  rejectDeployment,
  requestDeployment,
  requestRollback,
} from '../api.js'
import AgentGraph from '../components/AgentGraph.jsx'
import ApproverForm from '../components/ApproverForm.jsx'
import DeploymentHistory from '../components/DeploymentHistory.jsx'
import DeploymentTimeline from '../components/DeploymentTimeline.jsx'
import ErrorNote from '../components/ErrorNote.jsx'
import Loading from '../components/Loading.jsx'
import PageHeader from '../components/PageHeader.jsx'
import { usePolling } from '../hooks/usePolling.js'

// Fast while a deployment runs, so every health check shows up as it happens.
const REFRESH_MS = 2_000

export default function DeploymentsPage() {
  // Bumped after any action, so every list refreshes at once.
  const [version, setVersion] = useState(0)
  const [message, setMessage] = useState(null)
  const loadOverview = useCallback((signal) => getDeploymentVersions(signal), [version])
  const loadHistory = useCallback((signal) => getDeployments(signal), [version])
  const loadStatus = useCallback((signal) => getOrchestratorStatus(signal), [version])
  const overview = usePolling(loadOverview, REFRESH_MS)
  const history = usePolling(loadHistory, REFRESH_MS)
  const status = usePolling(loadStatus, 5_000)
  const graph = usePolling(getOrchestratorGraph, 60_000)

  const data = overview.data
  const busy = Boolean(data?.active)
  const shown = data?.active ?? data?.last

  function done(text) {
    setMessage(text)
    setVersion((v) => v + 1)
  }

  return (
    <>
      <PageHeader title="Deployments" description="Pick a version of the demo app." />
      <p className="subtitle page-intro">
        The agent checks it is safe to deploy, a human approves, then the new version is started
        next to the old one, health-checked and measured. If any check fails it is rolled back
        automatically.
      </p>

      {data && !data.approvals_enabled && (
        <p className="note note-error" role="alert">
          <strong>Approvals are switched off:</strong> APPROVER_TOKEN is empty in .env. Set it and
          apply it with <code>docker compose up -d backend</code>. Until then nothing can be deployed.
        </p>
      )}
      {data?.docker_error && <ErrorNote error={data.docker_error} />}
      {overview.error && <ErrorNote error={overview.error} />}
      <Loading of={overview} what="the versions" />
      {message && <p className="note" role="status">{message}</p>}

      {data && (
        <section aria-labelledby="live-heading">
          <h2 id="live-heading">Current version</h2>
          <CurrentVersion data={data} busy={busy} onDone={done} />
        </section>
      )}

      {shown && (
        <section aria-labelledby="progress-heading">
          <h2 id="progress-heading">
            {data.active ? `Deployment #${shown.id} in progress` : `Last deployment (#${shown.id})`}
          </h2>
          <article className={`card deployment deployment-${shown.status}`}>
            <header className="proposal-head">
              <h3>
                {shown.kind === 'rollback' ? 'Rollback' : 'Deployment'}{' '}
                {shown.from_version ?? 'nothing'} &rarr; {shown.to_version}
              </h3>
              <span className={`badge badge-${shown.status}`}>{shown.status.replace('_', ' ')}</span>
            </header>
            {shown.status === 'requested' && (
              <Decision deployment={shown} enabled={data.approvals_enabled} onDone={done} />
            )}
            <DeploymentTimeline deployment={shown} />
          </article>
        </section>
      )}

      {data && (
        <section aria-labelledby="picker-heading">
          <h2 id="picker-heading">Deploy a version</h2>
          <p className="subtitle">
            Refused while a critical incident is open, while the predicted risk is{' '}
            {data.settings.max_risk} or more (DEPLOY_MAX_RISK), or while another deployment is in
            progress. The new version must pass {data.settings.health_checks} health checks in a
            row and be scraped by Prometheus within {data.settings.verify_timeout_seconds} s.
            Requests expire after {data.settings.approval_minutes} minutes.
          </p>
          <VersionPicker data={data} busy={busy} onDone={done} />
        </section>
      )}

      <section aria-labelledby="dgraph-heading">
        <h2 id="dgraph-heading">Agent graph</h2>
        {graph.error && <ErrorNote error={graph.error} />}
        <Loading of={graph} what="the agent graph" />
        {graph.data && (
          <AgentGraph graph={graph.data} path={status.data?.last_run?.path}
            deployStatus={data?.active?.status} />
        )}
      </section>

      <section aria-labelledby="dhistory-heading">
        <h2 id="dhistory-heading">Deployment history</h2>
        {history.error && <ErrorNote error={history.error} />}
        <Loading of={history} what="the deployment history" />
        {history.data && <DeploymentHistory deployments={history.data.deployments} />}
      </section>
    </>
  )
}

function CurrentVersion({ data, busy, onDone }) {
  const [asking, setAsking] = useState(false)
  const live = data.versions.find((v) => v.live)
  const canRollBack = data.previous_version && !busy && data.approvals_enabled

  let summary
  if (data.docker_error) summary = 'Unknown: Docker cannot be reached.'
  else if (data.running_versions.length > 1) {
    summary = `${data.running_versions.length} versions are running (${data.running_versions.join(', ')}).`
  } else if (!live) summary = 'Nothing is running. Deploy a version below (start with v1).'

  return (
    <div className="card live-card">
      {live ? (
        <dl className="proposal-facts">
          <dt>Live</dt>
          <dd>
            <strong className="live-version">{live.version}</strong>{' '}
            <a href={live.url} target="_blank" rel="noreferrer">{live.url}</a>
            {live.docker_health && <span className="muted"> · Docker health: {live.docker_health}</span>}
          </dd>
          <dt>Container</dt>
          <dd>{live.container} ({live.image})</dd>
          <dt>Previous</dt>
          <dd>
            {data.previous_version
              ? `${data.previous_version} (stopped, kept for a rollback)`
              : 'none recorded, so there is nothing to roll back to'}
          </dd>
        </dl>
      ) : (
        <p>{summary}</p>
      )}
      {live && data.previous_version && (asking ? (
        <ApproverForm
          question={`Request a rollback from ${live.version} to ${data.previous_version}? It still needs approval.`}
          submitLabel="Request rollback" danger noteLabel="Why (optional)"
          onCancel={() => setAsking(false)}
          onSubmit={async ({ name, token, note }) => {
            const reply = await requestRollback({ requestedBy: name, reason: note, token })
            setAsking(false)
            onDone(reply.message)
          }} />
      ) : (
        <div className="confirm-buttons">
          <button className="danger" onClick={() => setAsking(true)} disabled={!canRollBack}
            title={busy ? 'A deployment is in progress' : undefined}>
            Roll back to {data.previous_version}
          </button>
        </div>
      ))}
    </div>
  )
}

function VersionPicker({ data, busy, onDone }) {
  const [chosen, setChosen] = useState(null)
  const [asking, setAsking] = useState(false)
  const selected = data.versions.find((v) => v.version === chosen)

  return (
    <div className="card">
      <fieldset className="versions">
        <legend className="sr-only">Version</legend>
        {data.versions.map((v) => (
          <label key={v.version} className={chosen === v.version ? 'version version-chosen' : 'version'}>
            <input type="radio" name="version" value={v.version} checked={chosen === v.version}
              onChange={() => { setChosen(v.version); setAsking(false) }} disabled={v.live} />
            <span className="version-name">{v.version}</span>
            {v.live && <span className="badge badge-live">live</span>}
            {v.simulated_fault && <span className="badge badge-simulated">SIMULATED FAULT</span>}
            <span className="version-desc">{v.description}</span>
            <span className="version-facts">
              {v.image}
              {v.image_built === false && ' · image NOT built'}
              {v.container_exists === false && ' · container NOT created'}
              {v.docker_status && ` · ${v.docker_status}`}
            </span>
          </label>
        ))}
      </fieldset>
      {selected && (asking ? (
        <ApproverForm
          question={`Request deployment of ${selected.version}? The pre-checks run now; a human must still approve.`}
          submitLabel="Request deployment" noteLabel="Why (optional)"
          onCancel={() => setAsking(false)}
          onSubmit={async ({ name, token, note }) => {
            const reply = await requestDeployment({
              version: selected.version, requestedBy: name, reason: note, token,
            })
            setAsking(false)
            setChosen(null)
            onDone(reply.message)
          }} />
      ) : (
        <div className="confirm-buttons">
          <button className="primary" onClick={() => setAsking(true)}
            disabled={busy || !data.approvals_enabled}>
            Request deployment of {selected.version}
          </button>
          {busy && <span className="muted">Another deployment is in progress.</span>}
        </div>
      ))}
    </div>
  )
}

function Decision({ deployment, enabled, onDone }) {
  const [asking, setAsking] = useState(null) // 'approve' | 'reject' | null
  const left = useCountdown(deployment)
  const approving = asking === 'approve'

  return (
    <div className="decision">
      <p>
        Waiting for a human.{' '}
        <span className={left < 120 ? 'countdown countdown-low' : 'countdown'}>
          {left === 0 ? 'expired' : `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')} left`}
        </span>
      </p>
      {asking ? (
        <ApproverForm
          question={approving
            ? `Really deploy ${deployment.to_version}? It starts now and is rolled back if any check fails.`
            : `Reject deploying ${deployment.to_version}? Nothing will be deployed.`}
          submitLabel={approving ? 'Yes, approve' : 'Yes, reject'} danger={!approving} approve={approving}
          onCancel={() => setAsking(null)}
          onSubmit={async ({ name, token, note }) => {
            const send = approving ? approveDeployment : rejectDeployment
            const reply = await send(deployment.id, { approver: name, note, token })
            setAsking(null)
            onDone(reply.message)
          }} />
      ) : (
        <div className="confirm-buttons decision-buttons">
          <button className="approve" onClick={() => setAsking('approve')} disabled={!enabled}>
            Approve
          </button>
          <button className="danger" onClick={() => setAsking('reject')} disabled={!enabled}>
            Reject
          </button>
        </div>
      )}
    </div>
  )
}

// Counts down from the server's seconds_left, so a wrong clock on this
// computer cannot make a request look alive when it is not.
function useCountdown(deployment) {
  const deadline = useMemo(
    () => Date.now() + (deployment.seconds_left ?? 0) * 1000,
    [deployment.id, deployment.seconds_left],
  )
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  return Math.max(0, Math.round((deadline - now) / 1000))
}
