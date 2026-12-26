import { formatDateTime } from '../format.js'
import EnvBadge from './EnvBadge.jsx'

// Open and resolved incidents, newest first. Each row is a real database row.
// Phase 9: the service each one is on (from the CMDB) and that service's importance.
// Phase 13: its environment (REAL or SIMULATED), and a link to its log lines.

export function logsLink(i) {
  return `#logs?incident=${i.id}`
}
export default function IncidentsTable({ incidents }) {
  if (incidents.length === 0) {
    return <p className="empty-text">No incidents have been recorded yet.</p>
  }
  return (
    <div className="table-scroll table-data">
      <table>
        <thead>
          <tr>
            <th>ID</th>
            <th>Status</th>
            <th>Severity</th>
            <th>Metric</th>
            <th>Environment</th>
            <th>Service</th>
            <th className="num">Value</th>
            <th className="num">Limit</th>
            <th>Opened</th>
            <th>Resolved</th>
            <th>Logs</th>
          </tr>
        </thead>
        <tbody>
          {incidents.map((i) => (
            <tr key={i.id}>
              <td>{i.id}</td>
              <td>
                <span className={`badge badge-${i.status}`}>{i.status}</span>
              </td>
              <td>
                <span className={`badge badge-${i.severity}`}>{i.severity}</span>
              </td>
              <td>{i.metric}{i.target ? ` (${i.target})` : ''}</td>
              <td><EnvBadge name={i.environment} simulated={i.environment_simulated} /></td>
              <td>
                {i.service ? (
                  <>
                    {i.service}{' '}
                    <span className={`badge badge-importance-${i.service_importance}`}>
                      {i.service_importance}
                    </span>
                  </>
                ) : <span className="muted">no service</span>}
              </td>
              <td className="num">{i.value.toFixed(1)}%</td>
              <td className="num">{i.threshold}%</td>
              <td>{formatDateTime(i.opened_at)}</td>
              <td>{formatDateTime(i.resolved_at)}</td>
              <td><a href={logsLink(i)} aria-label={`Log lines of incident ${i.id}`}>Logs</a></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
