import { useState } from 'react'
import ErrorNote from './ErrorNote.jsx'

// The small form behind every deployment button (request, approve, reject,
// roll back): your name, the approver token, and a note.
//
// The name and token are kept for this browser tab only (sessionStorage),
// with the same keys as the Phase 4 approvals, so they are typed once. They
// are never saved in the code or on disk.
//
// `onSubmit({ name, token, note })` must return a promise. While it runs the
// buttons are disabled, so one form cannot send a second request. A refused
// deployment lists every failed pre-check, in the backend's own words.

const remembered = (key) => sessionStorage.getItem(key) ?? ''

export default function ApproverForm({ question, submitLabel, danger, approve, noteLabel, onSubmit,
  onCancel }) {
  const [name, setName] = useState(remembered('approver'))
  const [token, setToken] = useState(remembered('approverToken'))
  const [note, setNote] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState(null)

  async function submit(event) {
    event.preventDefault()
    setSending(true)
    setError(null)
    try {
      await onSubmit({ name, token, note })
      sessionStorage.setItem('approver', name)
      sessionStorage.setItem('approverToken', token)
    } catch (err) {
      setError(err)
      setSending(false)
    }
  }

  return (
    <form className="confirm" onSubmit={submit}>
      <p><strong>{question}</strong></p>
      <label>
        Your name
        <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={64}
          autoComplete="name" />
      </label>
      <label>
        Approver token (APPROVER_TOKEN in .env)
        <input type="password" value={token} onChange={(e) => setToken(e.target.value)} required
          autoComplete="off" />
      </label>
      <label>
        {noteLabel ?? 'Note (optional)'}
        <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} />
      </label>
      {error && <RefusalNote error={error} />}
      <div className="confirm-buttons">
        <button type="submit" className={danger ? 'danger' : approve ? 'approve' : 'primary'} disabled={sending}>
          {sending ? 'Sending\u2026' : submitLabel}
        </button>
        <button type="button" onClick={onCancel} disabled={sending}>Cancel</button>
      </div>
    </form>
  )
}

// A plain error, or a blocked deployment with the reason for each failed check.
function RefusalNote({ error }) {
  if (!error.reasons?.length) return <ErrorNote error={error} />
  return (
    <div className="note note-error" role="alert">
      <strong>{error.message}</strong>
      <ul className="reasons">
        {error.reasons.map((reason) => <li key={reason}>{reason}</li>)}
      </ul>
      {error.checks?.some((c) => c.passed) && (
        <details>
          <summary>Checks that passed ({error.checks.filter((c) => c.passed).length})</summary>
          <ul className="reasons reasons-passed">
            {error.checks.filter((c) => c.passed).map((c) => (
              <li key={c.check}>{c.check}: {c.detail}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}
