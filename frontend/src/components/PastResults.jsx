// Phase 12: "What past results say" on a pending approval. INFORMATION ONLY:
// the approver decides; nothing here approves, runs or hides anything.

const pct = (x) => `${Math.round(x * 100)}%`

export default function PastResults({ learning }) {
  if (!learning) {
    return (
      <div className="past-results">
        <strong>What past results say</strong>
        <p className="muted">No advice was saved for this proposal (learning was off).</p>
      </div>
    )
  }
  const chosen = learning.options.find((o) => o.rule_id === learning.learned_choice)
  return (
    <div className="past-results" aria-label="What past results say">
      <strong>What past results say</strong>{' '}
      <span className="muted">({learning.situation})</span>
      <ul>
        {learning.options.map((o) => (
          <li key={o.rule_id}>
            {o.text}
            {o.rejected > 0 && ` Rejected by a person ${o.rejected} time(s) (not scored).`}
            {o.already_recovered > 0 &&
              ` Already recovered before the fix ${o.already_recovered} time(s) (not scored).`}
            {o.came_back > 0 &&
              ` The problem came back within 10 minutes after ${o.came_back} of ${o.came_back_of} successes.`}
            {o.refused && <em> Not considered: {o.refused}.</em>}
            {o.enough_data && (
              <span className="muted">
                {' '}Samples: {o.tries}; likely between {pct(o.low)} and {pct(o.high)}.
              </span>
            )}
          </li>
        ))}
      </ul>
      <p>
        {learning.changed ? (
          <strong>
            Learning chose {chosen?.action} instead of the playbook&rsquo;s first rule.{' '}
          </strong>
        ) : null}
        {learning.reason}
      </p>
      <p className="muted">
        Advice only. Much of this history comes from tests with the SIMULATED FAULT on the demo app.
      </p>
    </div>
  )
}
