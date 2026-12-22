import { formatDateTime } from '../format.js'

// The live progress of ONE deployment, drawn from its database row. The page
// re-reads the row every 2 seconds, so each step and each health check
// appears as it happens. Nothing here is guessed: a step is "done" only when
// the backend saved the timestamp for it.
//
//   Requested -> Approved -> Deploying -> Verifying -> Succeeded
//                                             \-> Rolling back -> Rolled back | Failed

const IN_PROGRESS = ['deploying', 'verifying', 'rolling_back']

function steps(d) {
  const rolledBack = Boolean(d.rollback_started_at)
  const decided = d.decided_at && !['rejected', 'expired'].includes(d.status)
  const list = [
    { key: 'requested', label: `Requested by ${d.requested_by}`, at: d.requested_at,
      detail: d.reason || null },
    { key: 'approved', label: decided ? `Approved by ${d.approver}` : 'Approval',
      at: decided ? d.decided_at : null, detail: decided ? d.decision_note : null },
    { key: 'deploying', label: `Deploying ${d.to_version}`, at: d.deploy_started_at,
      detail: d.deploy_started_at
        ? `${d.from_version ?? 'Nothing'} keeps running until ${d.to_version} passes.` : null },
    { key: 'verifying', label: 'Verifying', at: d.verify_started_at,
      failed: rolledBack && Boolean(d.verify_started_at) },
  ]
  if (d.status === 'rejected' || d.status === 'expired') {
    list[1] = { key: 'approved', label: d.status === 'rejected' ? `Rejected by ${d.approver}`
      : 'Expired: nobody decided in time', at: d.decided_at, failed: true,
    detail: d.decision_note }
    return list.slice(0, 2)
  }
  if (rolledBack) {
    // A failed start is shown on the Deploying step itself.
    if (!d.verify_started_at) list[2].failed = true
    list.push({ key: 'rolling_back', label: `Rolling back to ${d.from_version ?? 'nothing'}`,
      at: d.rollback_started_at, detail: d.rollback_reason, failed: true })
    list.push({
      key: 'end',
      label: d.status === 'failed' ? 'Rollback FAILED' : 'Rolled back (verified)',
      at: ['rolled_back', 'failed'].includes(d.status) ? d.finished_at : null,
      failed: d.status === 'failed',
      detail: d.status === 'failed'
        ? `${d.error} Critical incident #${d.incident_id} is open.` : null,
    })
  } else {
    list.push({ key: 'end', label: 'Succeeded (verified)',
      at: d.status === 'succeeded' ? d.finished_at : null, good: true, detail: d.error })
  }
  return list
}

function stepClass(step, current) {
  if (step.key === current) return 'step step-current'
  if (!step.at) return 'step step-pending'
  if (step.failed) return 'step step-failed'
  return step.good ? 'step step-good' : 'step step-done'
}

export default function DeploymentTimeline({ deployment: d }) {
  const current = d.status === 'requested' ? 'approved'
    : IN_PROGRESS.includes(d.status) ? d.status : null
  const checks = d.health_results ?? []
  const phases = [...new Set(checks.map((c) => c.phase))]

  return (
    <div className="timeline-wrap">
      <ol className="timeline" aria-label={`Progress of deployment #${d.id}`}>
        {steps(d).map((step) => (
          <li key={step.key} className={stepClass(step, current)}
            aria-current={step.key === current ? 'step' : undefined}>
            <span className="step-dot" aria-hidden="true" />
            <span className="step-label">{step.label}</span>
            <span className="step-time">
              {step.key === current ? 'in progress\u2026' : step.at ? formatDateTime(step.at) : ''}
            </span>
            {step.detail && <span className="step-detail">{step.detail}</span>}
          </li>
        ))}
      </ol>

      {phases.map((phase) => (
        <div key={phase} className="checks">
          <h4>{phase === 'rollback' ? `Checks of ${d.from_version ?? 'the rollback'}, after rolling back`
            : `Checks of ${d.to_version}`}</h4>
          <ul>
            {checks.filter((c) => c.phase === phase).map((c, i) => (
              <li key={i} className={c.passed ? 'check-pass' : 'check-fail'}>
                <span className="check-mark">{c.passed ? 'PASS' : 'FAIL'}</span>
                <span className="check-step">{c.step}</span>
                <span className="check-detail">{c.detail}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  )
}
