import { useEffect, useMemo, useState } from 'react'
import { approveAction, rejectAction } from '../api.js'
import ErrorNote from './ErrorNote.jsx'
import PastResults from './PastResults.jsx'
import EnvBadge from './EnvBadge.jsx'

// Proposals waiting for a human. Nothing here runs anything by itself: the
// backend decides, and it accepts only ONE decision per proposal (a second
// click gets "already approved" and runs nothing).

// The token and name are kept for this browser tab only (sessionStorage), so
// they are typed once per session and never saved in the code or on disk.
const remembered = (key) => sessionStorage.getItem(key) ?? ''

function useNow() {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  return now
}

function Countdown({ deadline, now }) {
  const left = Math.max(0, Math.round((deadline - now) / 1000))
  const text = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`
  return (
    <span className={left < 120 ? 'countdown countdown-low' : 'countdown'}>
      {left === 0 ? 'expired' : `${text} left`}
    </span>
  )
}

function Confirm({ action, verb, onDone, onCancel }) {
  const [approver, setApprover] = useState(remembered('approver'))
  const [token, setToken] = useState(remembered('approverToken'))
  const [note, setNote] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState(null)

  async function submit(event) {
    event.preventDefault()
    setSending(true) // disables the button: no second request from this form
    setError(null)
    try {
      const send = verb === 'approve' ? approveAction : rejectAction
      const reply = await send(action.id, { approver, note, token })
      sessionStorage.setItem('approver', approver)
      sessionStorage.setItem('approverToken', token)
      onDone(reply.message)
    } catch (err) {
      setError(err)
      setSending(false)
    }
  }

  const approving = verb === 'approve'
  return (
    <form className="confirm" onSubmit={submit}>
      <p>
        <strong>
          {approving
            ? `Really run ${action.action} on ${action.target}?`
            : `Reject ${action.action} on ${action.target}? It will never run.`}
        </strong>
        {approving && action.dry_run && ' (DRY RUN: nothing will actually change.)'}
      </p>
      <label>
        Your name
        <input value={approver} onChange={(e) => setApprover(e.target.value)} required
          maxLength={64} autoComplete="name" />
      </label>
      <label>
        Approver token (APPROVER_TOKEN in .env)
        <input type="password" value={token} onChange={(e) => setToken(e.target.value)} required
          autoComplete="off" />
      </label>
      <label>
        Note (optional)
        <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} />
      </label>
      {error && <ErrorNote error={error} />}
      <div className="confirm-buttons">
        <button type="submit" className={approving ? 'approve' : 'danger'} disabled={sending}>
          {sending ? 'Sending\u2026' : approving ? 'Yes, approve' : 'Yes, reject'}
        </button>
        <button type="button" onClick={onCancel} disabled={sending}>Cancel</button>
      </div>
    </form>
  )
}

function Proposal({ action, deadline, now, approvalsEnabled, onDecided }) {
  const [asking, setAsking] = useState(null) // 'approve' | 'reject' | null
  return (
    <article className="card proposal">
      <header className="proposal-head">
        <h3>
          #{action.id} {action.action} <span className="proposal-target">on {action.target}</span>{' '}
          <EnvBadge name={action.environment} simulated={action.environment_simulated} />
        </h3>
        <Countdown deadline={deadline} now={now} />
      </header>
      {action.dry_run && <p className="dry-run-label">DRY RUN - nothing will be changed</p>}
      <dl className="proposal-facts">
        <dt>Why</dt>
        <dd>{action.reason}</dd>
        <dt>Expected effect</dt>
        <dd>{action.expected_effect}</dd>
        <dt>Risk</dt>
        <dd>
          <span className={`badge badge-risk-${action.risk}`}>{action.risk}</span>
        </dd>
        <dt>For</dt>
        <dd>
          {action.source === 'incident' ? 'Incident' : 'Predicted incident'} #{action.incident_id} (
          {action.metric}) · attempt {action.attempt} · rule {action.playbook_id}
        </dd>
      </dl>
      <PastResults learning={action.learning} />
      {asking ? (
        <Confirm action={action} verb={asking} onCancel={() => setAsking(null)}
          onDone={(message) => { setAsking(null); onDecided(message) }} />
      ) : (
        <div className="confirm-buttons decision-buttons">
          <button className="approve" onClick={() => setAsking('approve')} disabled={!approvalsEnabled}>
            Approve
          </button>
          <button className="danger" onClick={() => setAsking('reject')} disabled={!approvalsEnabled}>
            Reject
          </button>
        </div>
      )}
    </article>
  )
}

export default function PendingApprovals({ data, onDecided }) {
  const now = useNow()
  // Count down from the server's "seconds_left", so a wrong clock on this
  // computer cannot make a proposal look alive when it is not (or the reverse).
  const deadlines = useMemo(() => {
    const received = Date.now()
    return Object.fromEntries(data.pending.map((a) => [a.id, received + a.seconds_left * 1000]))
  }, [data])

  if (data.pending.length === 0) {
    return <p className="empty-text">Nothing is waiting for approval.</p>
  }
  return (
    <div className="proposals">
      {data.pending.map((a) => (
        <Proposal key={a.id} action={a} deadline={deadlines[a.id]} now={now}
          approvalsEnabled={data.settings.approvals_enabled} onDecided={onDecided} />
      ))}
    </div>
  )
}
