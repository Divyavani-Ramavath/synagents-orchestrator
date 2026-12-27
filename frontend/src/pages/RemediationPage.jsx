import { useCallback, useState } from 'react'
import { getLearning, getPendingRemediation, getRemediationActions } from '../api.js'
import ActionHistory from '../components/ActionHistory.jsx'
import { byEnvironment, EnvFilter } from '../components/EnvBadge.jsx'
import ErrorNote from '../components/ErrorNote.jsx'
import LearningSection from '../components/LearningSection.jsx'
import Loading from '../components/Loading.jsx'
import PageHeader from '../components/PageHeader.jsx'
import PendingApprovals from '../components/PendingApprovals.jsx'
import { usePolling } from '../hooks/usePolling.js'

const REFRESH_MS = 3_000

export default function RemediationPage() {
  // Bumped after a decision, so both lists refresh at once.
  const [version, setVersion] = useState(0)
  const [message, setMessage] = useState(null)
  const loadPending = useCallback((signal) => getPendingRemediation(signal), [version])
  const loadActions = useCallback((signal) => getRemediationActions(signal), [version])
  const pending = usePolling(loadPending, REFRESH_MS)
  const actions = usePolling(loadActions, REFRESH_MS)
  const loadLearning = useCallback((signal) => getLearning(signal), [version])
  const learning = usePolling(loadLearning, 15_000)
  const settings = pending.data?.settings
  const [env, setEnv] = useState('') // Phase 13: '' = every environment
  const pendingShown = pending.data && { ...pending.data,
    pending: byEnvironment(pending.data.pending, env) }

  function decided(text) {
    setMessage(text)
    setVersion((v) => v + 1)
  }

  return (
    <>
      <PageHeader title="Remediation" description="The agent proposes a fix from the playbook." />
      <p className="subtitle page-intro">
        Disruptive actions run only after a human approves them, and succeed only if Prometheus
        shows the metric recovered.
      </p>

      {settings?.dry_run && (
        <p className="note dry-run-label" role="status">
          <strong>DRY RUN mode (REMEDIATION_DRY_RUN=true).</strong> Every check runs, but nothing is
          restarted, stopped or deleted. Such actions end as &ldquo;dry run&rdquo;, never
          &ldquo;succeeded&rdquo;.
        </p>
      )}
      {settings && !settings.approvals_enabled && (
        <p className="note note-error" role="alert">
          <strong>Approvals are switched off:</strong> APPROVER_TOKEN is empty in .env. Set it and
          apply it with <code>docker compose up -d backend</code>. Until then nothing disruptive can run.
        </p>
      )}
      {message && <p className="note" role="status">{message}</p>}

      <section aria-labelledby="pending-heading">
        <h2 id="pending-heading">Pending approvals</h2>
        {settings && (
          <p className="subtitle">
            Each proposal expires after {settings.approval_minutes} minutes. After an action the
            agent waits {settings.verify_wait_seconds} s and re-reads the metric. At most{' '}
            {settings.max_attempts} attempts per incident, then it stops and asks a human.
          </p>
        )}
        {pending.error && <ErrorNote error={pending.error} />}
        {(pending.data || actions.data) && (
          <EnvFilter id="remediation-env" value={env} onChange={setEnv}
            rows={[...(pending.data?.pending ?? []), ...(actions.data?.actions ?? [])]} />
        )}
        <Loading of={pending} what="the proposals" />
        {pendingShown && <PendingApprovals data={pendingShown} onDecided={decided} />}
      </section>

      {pending.data?.left_for_human?.length > 0 && (
        <section aria-labelledby="human-heading">
          <h2 id="human-heading">Left for a human</h2>
          <ul className="human-list">
            {pending.data.left_for_human.map((h) => (
              <li key={`${h.source}-${h.incident_id}`}>{h.message}</li>
            ))}
          </ul>
        </section>
      )}

      <section aria-labelledby="learning-heading">
        <h2 id="learning-heading">Learning (what past fixes did)</h2>
        {learning.error && <ErrorNote error={learning.error} />}
        <Loading of={learning} what="the past results" />
        {learning.data && <LearningSection data={learning.data} />}
      </section>

      <section aria-labelledby="history-heading">
        <h2 id="history-heading">Action history</h2>
        {actions.error && <ErrorNote error={actions.error} />}
        <Loading of={actions} what="the action history" />
        {actions.data && <ActionHistory actions={byEnvironment(actions.data.actions, env)} />}
      </section>
    </>
  )
}
