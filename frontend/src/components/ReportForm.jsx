import { useState } from 'react'
import { generateReport } from '../api.js'
import ErrorNote from './ErrorNote.jsx'

// The "Generate a report" form. Three kinds of report:
//   daily    - one calendar day in REPORT_TIMEZONE
//   custom   - any range up to 31 days; times are read in REPORT_TIMEZONE
//   incident - the full story of one incident
// Asking twice for the same finished report returns the saved one
// (duplicate: true) instead of making a second copy.

const yesterday = () => {
  const d = new Date()
  d.setDate(d.getDate() - 1)
  return d.toLocaleDateString('en-CA') // YYYY-MM-DD in the browser's own day
}

export default function ReportForm({ incidents, timezone, onDone }) {
  const [type, setType] = useState('daily')
  const [date, setDate] = useState(yesterday())
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [incidentId, setIncidentId] = useState('')
  const [name, setName] = useState(sessionStorage.getItem('approver') ?? '')
  const [sending, setSending] = useState(false)
  const [result, setResult] = useState(null) // { reply } or { error }

  async function submit(event) {
    event.preventDefault()
    setSending(true)
    setResult(null)
    const request = { type, requested_by: name.trim() || null }
    if (type === 'daily') request.date = date
    // datetime-local gives "2026-12-21T08:00" with no zone, so the backend
    // reads it in REPORT_TIMEZONE, the same zone the report is written in.
    if (type === 'custom') Object.assign(request, { start, end })
    if (type === 'incident') request.incident_id = Number(incidentId)
    try {
      const reply = await generateReport(request)
      setResult({ reply })
      onDone(reply.report.id)
    } catch (error) {
      setResult({ error })
    }
    setSending(false)
  }

  return (
    <form className="card report-form" onSubmit={submit}>
      <div className="report-form-fields">
        <label>
          Report type
          <select value={type} onChange={(e) => setType(e.target.value)}>
            <option value="daily">Daily summary</option>
            <option value="custom">Custom date range</option>
            <option value="incident">Incident report</option>
          </select>
        </label>

        {type === 'daily' && (
          <label>
            Day ({timezone})
            <input type="date" value={date} onChange={(e) => setDate(e.target.value)} required />
          </label>
        )}
        {type === 'custom' && (
          <>
            <label>
              From ({timezone})
              <input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)}
                required />
            </label>
            <label>
              To ({timezone})
              <input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)}
                required />
            </label>
          </>
        )}
        {type === 'incident' && (
          <label>
            Incident
            <select value={incidentId} onChange={(e) => setIncidentId(e.target.value)} required>
              <option value="">Choose an incident</option>
              {incidents.map((i) => (
                <option key={i.id} value={i.id}>
                  #{i.id} {i.metric}{i.target ? ` (${i.target})` : ''} · {i.severity} · {i.status}
                </option>
              ))}
            </select>
          </label>
        )}

        <label>
          Your name (optional)
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={64}
            autoComplete="name" />
        </label>
      </div>

      <button type="submit" className="primary" disabled={sending}>
        {sending ? 'Generating\u2026' : 'Generate report'}
      </button>

      {result?.error && <ErrorNote error={result.error} />}
      {result?.reply && (
        <p className={result.reply.report.status === 'failed' ? 'note note-error' : 'note'}
          role="status">
          {result.reply.message}
        </p>
      )}
    </form>
  )
}
