import { formatDateTime } from '../format.js'

// Every agent call saved by the orchestrator. Stubs are labelled, so a stub
// can never be mistaken for an agent that really did something.
export default function ActivityLog({ actions }) {
  if (actions.length === 0) {
    return <p className="empty-text">No agent has been called yet.</p>
  }
  return (
    <div className="table-scroll table-data">
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Agent</th>
            <th>Action</th>
            <th>Status</th>
            <th>Details</th>
          </tr>
        </thead>
        <tbody>
          {actions.map((a) => (
            <tr key={a.id}>
              <td>{formatDateTime(a.created_at)}</td>
              <td>{a.agent_name}</td>
              <td>{a.action}</td>
              <td>
                <span className={`badge badge-${a.status}`}>
                  {a.status === 'not_implemented' ? 'stub' : a.status}
                </span>
              </td>
              <td>{describe(a)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function describe({ details }) {
  const count = details.requested_actions?.length ?? 0
  const note = details.note ?? ''
  return count > 0 ? `${note}. Asked to handle ${count} incident(s).` : note
}
