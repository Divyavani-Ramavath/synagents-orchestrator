import { formatDateTime } from '../format.js'

// Open and resolved incidents, newest first. Each row is a real database row.
export default function IncidentsTable({ incidents }) {
  if (incidents.length === 0) {
    return <p className="empty-text">No incidents have been recorded yet.</p>
  }
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            <th>ID</th>
            <th>Status</th>
            <th>Severity</th>
            <th>Metric</th>
            <th>Value</th>
            <th>Limit</th>
            <th>Opened</th>
            <th>Resolved</th>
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
              <td>{i.metric}</td>
              <td>{i.value.toFixed(1)}%</td>
              <td>{i.threshold}%</td>
              <td>{formatDateTime(i.opened_at)}</td>
              <td>{formatDateTime(i.resolved_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
