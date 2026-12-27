import { useCallback, useEffect, useState } from 'react'
import { getIncidentLogs, getLogs } from '../api.js'
import EnvBadge from '../components/EnvBadge.jsx'
import ErrorNote from '../components/ErrorNote.jsx'
import Loading from '../components/Loading.jsx'
import PageHeader from '../components/PageHeader.jsx'
import { formatDateTime } from '../format.js'
import { usePolling } from '../hooks/usePolling.js'

// Phase 13: the apps' own log lines, from Grafana Loki, through GET /api/logs.
// Log text is UNTRUSTED: it is shown only as plain text (React never turns it
// into HTML), already cut to a fixed length by the backend, and nothing on this
// page can start, approve or change an action.
//
// Filters live in the address (#logs?environment=aws-sim&incident=12), so an
// incident can link straight to its own lines.

const LEVELS = ['debug', 'info', 'warning', 'error']
const MINUTES = [[5, '5 minutes'], [15, '15 minutes'], [60, '1 hour'], [360, '6 hours'],
  [1440, '24 hours'], [10080, '7 days']]

function fromHash() {
  const query = window.location.hash.split('?')[1] ?? ''
  const p = new URLSearchParams(query)
  return {
    environment: p.get('environment') ?? '', service: p.get('service') ?? '',
    level: p.get('level') ?? '', minutes: Number(p.get('minutes')) || 15,
    end: p.get('end') ?? '', incident: p.get('incident') ?? '',
  }
}

function Lines({ lines }) {
  return (
    <div className="table-scroll table-data">
      <table className="log-table">
        <thead>
          <tr><th>Time</th><th>Environment</th><th>Service</th><th>Level</th><th>Line</th></tr>
        </thead>
        <tbody>
          {lines.map((l, i) => (
            <tr key={`${l.at}-${i}`}>
              <td>{formatDateTime(l.at)}</td>
              <td><EnvBadge name={l.environment} /></td>
              <td>{l.service ?? '\u2014'}</td>
              <td><span className={`badge badge-level-${l.level}`}>{l.level}</span></td>
              <td><code className="log-line">{l.line}</code></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function IncidentEvidence({ id }) {
  const load = useCallback((signal) => getIncidentLogs(id, signal), [id])
  const ev = usePolling(load, 15_000)
  if (ev.error) return <ErrorNote error={ev.error} />
  if (!ev.data) return null
  const e = ev.data.evidence
  return (
    <section aria-labelledby="evidence-heading" className="card">
      <h3 id="evidence-heading">Attached to incident #{id}</h3>
      {e ? (
        <>
          <p className="subtitle">
            Lines from {formatDateTime(e.window_start)} to {formatDateTime(e.window_end)} (the 5
            minutes before it opened), environment <EnvBadge name={e.environment} />
            {e.service ? `, service ${e.service}` : ', every service there'}.
            {' '}{e.total != null && !e.error && `${e.total} line(s): ` +
              (Object.entries(e.counts).map(([k, v]) => `${v} ${k}`).join(', ') || 'none') + '.'}
            {e.truncated && ' Only the newest are kept.'}
          </p>
          {ev.data.message && <p className="empty-text">{ev.data.message}</p>}
          {e.lines.length > 0 && <Lines lines={e.lines} />}
        </>
      ) : <p className="empty-text">{ev.data.message}</p>}
    </section>
  )
}

export default function LogsPage() {
  const [f, setF] = useState(fromHash)
  useEffect(() => {
    const onHash = () => setF(fromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  const set = (key) => (e) => setF((old) => ({ ...old, [key]: e.target.value }))

  const load = useCallback((signal) => getLogs({
    environment: f.environment || undefined, service: f.service || undefined,
    level: f.level || undefined, minutes: f.minutes,
    end: f.end ? new Date(f.end).toISOString() : undefined, limit: 200,
  }, signal), [f.environment, f.service, f.level, f.minutes, f.end])
  const logs = usePolling(load, f.end ? 60_000 : 10_000)
  const filters = logs.data?.filters

  return (
    <>
      <PageHeader
        title="Logs"
        description={<>The apps&rsquo; own log lines, kept by Grafana Loki for 7 days.</>}
      />
      <p className="subtitle page-intro">
        Lines from aws-sim and azure-sim come from <strong>SIMULATED</strong> clouds (containers
        on this computer). Shown as plain text, newest first; tokens, passwords and request
        headers are never logged.
      </p>
      {f.incident && <IncidentEvidence id={f.incident} />}
      <form className="log-filters" onSubmit={(e) => e.preventDefault()}
        aria-label="Log filters">
        <label>Environment{' '}
          <select value={f.environment} onChange={set('environment')}>
            <option value="">All</option>
            {(filters?.environments ?? ['local', 'aws-sim', 'azure-sim']).map((n) => (
              <option key={n} value={n}>{n}{n === 'local' ? ' (REAL)' : ' (SIMULATED)'}</option>
            ))}
          </select>
        </label>
        <label>Service{' '}
          <select value={f.service} onChange={set('service')}>
            <option value="">All</option>
            {(filters?.services ?? []).map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
        <label>Level{' '}
          <select value={f.level} onChange={set('level')}>
            <option value="">All</option>
            {LEVELS.map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
        <label>Last{' '}
          <select value={f.minutes} onChange={(e) => setF((o) => ({ ...o, minutes: Number(e.target.value) }))}>
            {MINUTES.map(([m, label]) => <option key={m} value={m}>{label}</option>)}
          </select>
        </label>
        <label>Ending at{' '}
          <input type="datetime-local" value={f.end ? toLocalInput(f.end) : ''}
            onChange={(e) => setF((o) => ({ ...o, end: e.target.value }))} />
        </label>
        {f.end && <button type="button" onClick={() => setF((o) => ({ ...o, end: '' }))}>Now</button>}
      </form>
      {logs.error && <ErrorNote error={logs.error} />}
      <Loading of={logs} what="the log lines" />
      {logs.data && (logs.data.lines.length === 0
        ? <p className="empty-text">{logs.data.message}</p>
        : (
          <>
            <Lines lines={logs.data.lines} />
            {logs.data.truncated && <p className="subtitle">Only the newest 200 lines are shown.</p>}
          </>
        ))}
    </>
  )
}

// "2026-12-26T06:20:00Z" or a datetime-local value -> the value a datetime-local input shows.
function toLocalInput(value) {
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return ''
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}
