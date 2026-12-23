import { reportDownloadUrl } from '../api.js'
import { formatDateTime } from '../format.js'

// Every saved report, newest first. Click a row's "View" to preview it.
// Downloads are only offered for ready reports: a failed or unfinished one
// has nothing to export, and the backend answers 409 report_not_ready.

const TRIGGERS = {
  manual: 'On demand',
  schedule: 'Daily schedule',
  incident_resolved: 'Incident resolved',
}

const TYPES = { daily: 'Daily', custom: 'Custom range', incident: 'Incident' }

export default function ReportList({ reports, selected, onSelect }) {
  if (reports.length === 0) {
    return <p className="empty-text">No report has been made yet. Use the form above.</p>
  }
  return (
    <div className="table-scroll table-tall" tabIndex={0} role="region" aria-label="Reports">
      <table>
        <thead>
          <tr>
            <th scope="col">ID</th>
            <th scope="col">Type</th>
            <th scope="col">Title</th>
            <th scope="col">Status</th>
            <th scope="col">Trigger</th>
            <th scope="col">Created</th>
            <th scope="col">Actions</th>
          </tr>
        </thead>
        <tbody>
          {reports.map((r) => (
            <tr key={r.id} className={r.id === selected ? 'row-selected' : undefined}>
              <td>#{r.id}</td>
              <td>{TYPES[r.type] ?? r.type}</td>
              <td>{r.title ?? (r.status === 'generating' ? 'Generating\u2026' : '\u2014')}</td>
              <td>
                <span className={`badge badge-${r.status}`} title={r.error ?? undefined}>
                  {r.status}
                </span>
              </td>
              <td>
                {TRIGGERS[r.trigger] ?? r.trigger}
                {r.requested_by ? ` (${r.requested_by})` : ''}
              </td>
              <td>{formatDateTime(r.created_at)}</td>
              <td className="report-actions">
                <button onClick={() => onSelect(r.id)}>View</button>
                {r.status === 'ready' && (
                  <>
                    <a className="button" href={reportDownloadUrl(r.id, 'pdf')} download>PDF</a>
                    <a className="button" href={reportDownloadUrl(r.id, 'csv')} download>CSV</a>
                  </>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
