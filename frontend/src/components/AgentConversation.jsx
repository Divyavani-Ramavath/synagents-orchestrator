import { useCallback, useState } from 'react'
import { getConversation } from '../api.js'
import { formatDateTime } from '../format.js'
import { usePolling } from '../hooks/usePolling.js'
import ErrorNote from './ErrorNote.jsx'

// Phase 11: pick an incident and read what the agents said to each other about
// it, oldest first. Messages only inform the agents' planning: none of them
// can approve or run anything (that needs the approver token).
const AGENT_NAMES = {
  monitoring: 'Monitoring', predictive: 'Predictive', remediation: 'Remediation',
  deployment: 'Deployment', reporting: 'Reporting', orchestrator: 'Orchestrator',
}

export default function AgentConversation({ incidents, conversations }) {
  // Real incidents first; also any predicted-failure conversations that exist.
  const options = [
    ...incidents.map((i) => ({
      id: `incident:${i.id}`,
      label: `Incident #${i.id} \u2014 ${i.metric}${i.target ? ` (${i.target})` : ''}, ${i.status}`,
    })),
    ...conversations
      .filter((c) => c.conversation_id.startsWith('predicted:'))
      .map((c) => ({
        id: c.conversation_id,
        label: `Predicted failure #${c.conversation_id.split(':')[1]} (${c.messages} messages)`,
      })),
  ]
  const [chosen, setChosen] = useState('')
  const selected = chosen || options[0]?.id || ''

  if (options.length === 0) {
    return <p className="empty-text">No incident yet, so there is no conversation to read.</p>
  }
  return (
    <div className="card conversation">
      <label>
        Incident{' '}
        <select value={selected} onChange={(e) => setChosen(e.target.value)}>
          {options.map((o) => (
            <option key={o.id} value={o.id}>{o.label}</option>
          ))}
        </select>
      </label>
      <Messages key={selected} conversation={selected} />
    </div>
  )
}

function Messages({ conversation }) {
  const load = useCallback((signal) => getConversation(conversation, signal), [conversation])
  const { data, error } = usePolling(load, 5_000)
  if (error) return <ErrorNote error={error} />
  if (!data) return <p className="empty-text">Loading{'\u2026'}</p>
  const messages = data.messages
  if (messages.length === 0) {
    return (
      <p className="empty-text">
        No messages are stored for this one. (Calm runs keep only a summary, and messages
        older than 7 days are deleted.)
      </p>
    )
  }
  const byId = Object.fromEntries(messages.map((m) => [m.message_id, m]))
  return (
    <ol className="messages">
      {messages.map((m) => (
        <li key={m.message_id} className={m.conversation_id === conversation ? '' : 'muted'}>
          <div className="message-head">
            <strong>{AGENT_NAMES[m.sender] ?? m.sender}</strong> {'\u2192'}{' '}
            <strong>{AGENT_NAMES[m.receiver] ?? m.receiver}</strong>{' '}
            <span className="badge">{m.type.replaceAll('_', ' ')}</span>{' '}
            <span className="muted">{formatDateTime(m.created_at)}</span>
          </div>
          <div>{m.text}</div>
          {m.reply_to && (
            <div className="muted">
              Replies to: {byId[m.reply_to] ? byId[m.reply_to].type.replaceAll('_', ' ') : 'an earlier message'}
            </div>
          )}
        </li>
      ))}
    </ol>
  )
}
