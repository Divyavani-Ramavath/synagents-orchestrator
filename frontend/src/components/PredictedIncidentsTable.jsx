// Predicted failures: things that have NOT happened.
//
// Kept in its own table, with its own heading and wording, so a forecast can
// never be read as a real incident. The real ones are on the Orchestrator page.

import { formatDateTime } from '../format.js'

export default function PredictedIncidentsTable({ predicted }) {
  if (predicted.length === 0) {
    return <p className="empty-text">No failures are currently predicted.</p>
  }
  return (
    <div className="table-scroll table-data">
      <table>
        <thead>
          <tr>
            <th scope="col">ID</th>
            <th scope="col">Status</th>
            <th scope="col">Level</th>
            <th scope="col">Metric</th>
            <th scope="col">Risk</th>
            <th scope="col">Expected failure</th>
            <th scope="col">Model</th>
            <th scope="col">Predicted at</th>
            <th scope="col">Closed</th>
          </tr>
        </thead>
        <tbody>
          {predicted.map((p) => (
            <tr key={p.id}>
              <td>{p.id}</td>
              <td>
                <span className={`badge badge-${p.status}`}>{p.status}</span>
              </td>
              <td>
                <span className={`badge badge-${p.severity}`}>{p.severity}</span>
              </td>
              <td>{p.target ? `${p.metric} (${p.target})` : p.metric}</td>
              <td>{p.risk.toFixed(0)}/100</td>
              <td>{formatCountdown(p.predicted_time_to_failure)}</td>
              <td>{p.model_version ?? 'no model'}</td>
              <td>{formatDateTime(p.opened_at)}</td>
              <td>{formatDateTime(p.resolved_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="card-detail">
        These are forecasts, not incidents. A row here means a limit is expected to be crossed,
        or that the readings look unusual &mdash; not that anything has failed.
      </p>
    </div>
  )
}

// Seconds until the limit, or a dash when no crossing was predicted.
function formatCountdown(seconds) {
  if (seconds == null) return '\u2014'
  const minutes = seconds / 60
  if (minutes < 1) return 'imminent'
  if (minutes < 90) return `in ~${Math.round(minutes)} min`
  const hours = minutes / 60
  return hours < 36 ? `in ~${Math.round(hours)} h` : `in ~${Math.round(hours / 24)} days`
}
