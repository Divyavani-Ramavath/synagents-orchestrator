import { Fragment, useState } from 'react'
import { formatDateTime } from '../format.js'

// Every deployment and rollback ever requested, newest first: the audit trail.
// Click an ID to see every saved detail, including each health check.

const NONE = '\u2014'

// The new version's checks and the old version's checks after a rollback are
// counted separately: adding them together would hide the failure.
function checksPassed(d) {
  const summary = (phase, version) => {
    const health = (d.health_results ?? [])
      .filter((h) => h.phase === phase && String(h.step).startsWith('health'))
    if (health.length === 0) return null
    const failedAt = health.findIndex((h) => !h.passed)
    return failedAt >= 0 ? `${version}: failed check ${failedAt + 1}`
      : `${version}: ${health.length}/${health.length} passed`
  }
  const parts = [summary('new version', d.to_version),
    summary('rollback', `${d.from_version} after rollback`)].filter(Boolean)
  return parts.length ? parts.join(' \u00b7 ') : NONE
}

function outcome(d) {
  switch (d.status) {
    case 'requested': return 'Waiting for approval.'
    case 'rejected': return d.decision_note ? `Rejected: ${d.decision_note}` : 'Rejected. Nothing was deployed.'
    case 'expired': return 'Nobody decided in time. Nothing was deployed.'
    case 'succeeded': return d.error ?? 'Verified healthy.'
    case 'rolled_back': return d.rollback_reason
    case 'failed': return d.error
    default: return 'In progress\u2026'
  }
}

export default function DeploymentHistory({ deployments }) {
  const [open, setOpen] = useState(null)
  if (deployments.length === 0) {
    return <p className="empty-text">No deployment has been requested yet.</p>
  }
  return (
    <div className="table-scroll table-tall">
      <table>
        <thead>
          <tr>
            <th>ID</th>
            <th>Requested</th>
            <th>Change</th>
            <th>Status</th>
            <th>Requested by</th>
            <th>Decided by</th>
            <th>Health checks</th>
            <th>Outcome</th>
          </tr>
        </thead>
        <tbody>
          {deployments.map((d) => (
            <Fragment key={d.id}>
              <tr>
                <td>
                  <button className="table-toggle" onClick={() => setOpen(open === d.id ? null : d.id)}
                    aria-expanded={open === d.id} title="Show every saved detail">
                    #{d.id}
                  </button>
                </td>
                <td>{formatDateTime(d.requested_at)}</td>
                <td>
                  {d.from_version ?? 'nothing'} &rarr; <strong>{d.to_version}</strong>
                  {d.kind === 'rollback' && <span className="badge badge-kind">manual rollback</span>}
                </td>
                <td><span className={`badge badge-${d.status}`}>{d.status.replace('_', ' ')}</span></td>
                <td>{d.requested_by}</td>
                <td>{d.approver ?? NONE}</td>
                <td>{checksPassed(d)}</td>
                <td className="outcome">{outcome(d)}</td>
              </tr>
              {open === d.id && (
                <tr className="details-row">
                  <td colSpan={8}><pre>{JSON.stringify(d, null, 2)}</pre></td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  )
}
