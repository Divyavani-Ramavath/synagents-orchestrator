import { formatDateTime } from '../format.js'

// Phase 11: the newest saved runs and what started each one.
const TRIGGER_TEXT = {
  schedule: 'the 15-second schedule',
  manual: 'a person (button or API)',
  'follow-up': 'a quick re-run after a new problem',
  event: 'an alert from Prometheus (Alertmanager)',
}

export default function RunHistory({ runs }) {
  if (runs.length === 0) {
    return <p className="empty-text">No run has been saved yet.</p>
  }
  return (
    <div className="table-scroll table-data">
      <table>
        <thead>
          <tr>
            <th>Finished</th>
            <th>Started by</th>
            <th>Route</th>
            <th>Alerts that started it</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.run_id}>
              <td>{formatDateTime(r.finished_at)}</td>
              <td>
                <span className={`badge badge-trigger-${r.trigger}`}
                  title={TRIGGER_TEXT[r.trigger] ?? r.trigger}>{r.trigger}</span>
              </td>
              <td>{r.route ?? 'none'}{r.monitoring_ok === false ? ' (monitoring failed)' : ''}</td>
              <td>
                {r.trigger === 'event' && r.trigger_details
                  ? `${r.trigger_details.alerts} alert(s): ${r.trigger_details.names.join(', ')}`
                  : '\u2014'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
