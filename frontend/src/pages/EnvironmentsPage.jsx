import { useCallback } from 'react'
import { getEnvironments } from '../api.js'
import EnvBadge from '../components/EnvBadge.jsx'
import ErrorNote from '../components/ErrorNote.jsx'
import Loading from '../components/Loading.jsx'
import PageHeader from '../components/PageHeader.jsx'
import { formatPercent, formatUptime } from '../format.js'
import { usePolling } from '../hooks/usePolling.js'

// Phase 13: one card per environment. Every number comes from GET
// /api/environments (Prometheus and PostgreSQL). A reading that is missing is
// "No data", never 0. aws-sim and azure-sim are SIMULATED clouds.

const REFRESH_MS = 5_000
const NO_DATA = 'No data'

function Status({ status }) {
  const cls = { up: 'badge-resolved', down: 'badge-critical' }[status] ?? 'badge-unscored'
  return <span className={`badge ${cls}`}>{status}</span>
}

function Card({ env }) {
  return (
    <article className={`card env-card ${env.simulated ? 'env-card-simulated' : ''}`}
      aria-label={`Environment ${env.name}`}>
      <header className="env-head">
        <h3>{env.name}</h3>
        <span className={`env-label ${env.simulated ? 'env-label-simulated' : 'env-label-real'}`}>
          {env.label}
        </span>
      </header>
      <p className="muted">{env.style}</p>
      <dl className="env-facts">
        <dt>Status</dt>
        <dd><Status status={env.status} /></dd>
        <dt>CPU</dt>
        <dd>
          {env.cpu_percent == null ? <span className="muted">{NO_DATA}</span>
            : formatPercent(env.cpu_percent)}{' '}
          <span className="muted">({env.cpu_of})</span>
        </dd>
        <dt>Open incidents</dt>
        <dd>{env.open_incidents == null ? <span className="muted">{NO_DATA}</span>
          : env.open_incidents}</dd>
        <dt>Uptime</dt>
        <dd>{env.uptime_seconds == null ? <span className="muted">{NO_DATA}</span>
          : formatUptime(env.uptime_seconds)}</dd>
        <dt>Services</dt>
        <dd>{env.services.join(', ')}</dd>
        <dt>Containers</dt>
        <dd>
          <ul className="env-containers">
            {env.containers.map((c) => (
              <li key={c.container}>
                {c.container} <Status status={c.status} />{' '}
                {c.cpu_percent != null && <span className="muted">{formatPercent(c.cpu_percent)} of its limit</span>}
              </li>
            ))}
          </ul>
        </dd>
        {env.simulated && env.port && (
          <>
            <dt>Fault button</dt>
            <dd>
              <a href={`http://localhost:${env.port}/`} target="_blank" rel="noreferrer">
                localhost:{env.port}
              </a>{' '}
              <span className="muted">(SIMULATED FAULT)</span>
            </dd>
          </>
        )}
      </dl>
      <p><a href={`#logs?environment=${encodeURIComponent(env.name)}`}>Logs of {env.name}</a></p>
    </article>
  )
}

export default function EnvironmentsPage() {
  const load = useCallback((signal) => getEnvironments(signal), [])
  const envs = usePolling(load, REFRESH_MS)
  const data = envs.data
  return (
    <>
      <PageHeader
        title="Environments"
        description={
          <>
            One REAL environment (this computer) and two <strong>SIMULATED</strong> clouds.
          </>
        }
      />
      <p className="subtitle page-intro">
        No cloud account is used: each SIMULATED cloud is a small container on this computer, made
        from the demo-app image with the same limits. Its CPU is really measured; only the cloud
        is simulated.
      </p>
      {envs.error && <ErrorNote error={envs.error} />}
      <Loading of={envs} what="the environments" />
      {data?.file_error && (
        <p className="note note-error" role="alert">
          environments.yml could not be read ({data.file_error}). The built-in environments are used.
        </p>
      )}
      {data?.errors?.length > 0 && (
        <p className="note" role="status">
          Prometheus did not answer every question, so some values show &ldquo;No data&rdquo;:{' '}
          {data.errors[0].message}
        </p>
      )}
      {data && (
        <>
          <div className="env-grid">
            {data.environments.map((e) => <Card key={e.name} env={e} />)}
          </div>
          <p className="subtitle">
            Central logs (Loki):{' '}
            {data.loki?.ok ? <span className="badge badge-resolved">ready</span>
              : <span className="badge badge-critical">not available</span>}{' '}
            {!data.loki?.ok && (data.loki?.message ?? '')} The apps and every agent keep working
            while Loki is down; only the log lines are missing.
          </p>
          <p className="subtitle"><EnvBadge name="local" /> <EnvBadge name="aws-sim" />{' '}
            {data.note}</p>
        </>
      )}
    </>
  )
}
