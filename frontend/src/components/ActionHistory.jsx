import { Fragment, useState } from 'react'
import { formatDateTime } from '../format.js'
import EnvBadge from './EnvBadge.jsx'

// Every remediation action ever proposed, newest first: the audit trail.
// "Before" and "After" are real Prometheus readings saved by the backend.

const NONE = '\u2014'

function reading(m) {
  if (!m) return NONE
  if (m.value == null) return `no reading${m.error ? ` (${m.error})` : ''}`
  return `${m.value.toFixed(1)}${m.metric === 'load' ? '' : '%'}`
}

function outcome(a) {
  if (a.status === 'proposed') return 'Waiting for a human.'
  if (a.status === 'rejected') return a.decision_note ? `Rejected: ${a.decision_note}` : 'Rejected.'
  if (a.status === 'expired') return 'Nobody decided in time. It did not run.'
  if (a.status === 'running') return 'Running, then verifying\u2026'
  if (a.error) return a.error
  return a.verification?.summary || a.result?.message || NONE
}

export default function ActionHistory({ actions }) {
  const [open, setOpen] = useState(null)
  if (actions.length === 0) {
    return <p className="empty-text">No remediation has been proposed yet.</p>
  }
  return (
    <div className="table-scroll table-data">
      <table>
        <thead>
          <tr>
            <th>ID</th>
            <th>Proposed</th>
            <th>Action</th>
            <th>Risk</th>
            <th>Status</th>
            <th>Decided by</th>
            <th>Before</th>
            <th>After</th>
            <th>Outcome</th>
          </tr>
        </thead>
        <tbody>
          {actions.map((a) => (
            <Fragment key={a.id}>
              <tr>
                <td>
                  <button className="table-toggle" onClick={() => setOpen(open === a.id ? null : a.id)}
                    aria-expanded={open === a.id} title="Show every saved detail">
                    #{a.id}
                  </button>
                </td>
                <td>{formatDateTime(a.proposed_at)}</td>
                <td>
                  {a.action} <span className="muted">on {a.target}</span>
                  {a.dry_run && <span className="badge badge-dry_run">DRY RUN</span>}
                  {' '}<EnvBadge name={a.environment} />
                </td>
                <td>
                  <span className={`badge badge-risk-${a.risk}`}>{a.risk}</span>
                </td>
                <td>
                  <span className={`badge badge-${a.status}`}>{a.status.replaceAll('_', ' ')}</span>
                </td>
                <td>{a.approver ?? NONE}</td>
                <td>{reading(a.metrics_before)}</td>
                <td>{reading(a.metrics_after)}</td>
                <td className="outcome">{outcome(a)}</td>
              </tr>
              {open === a.id && (
                <tr className="details-row">
                  <td colSpan={9}>
                    <pre>{JSON.stringify(a, null, 2)}</pre>
                  </td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  )
}
