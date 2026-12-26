// Early-warning track record: did the stored warnings come true?
//
// This judges the COMPLETE warning system (limits, trend lines, the anomaly
// model and the rules that open a predicted failure), not the ML model alone.
// Host metrics and demo containers are shown apart; container results all
// come from SIMULATED FAULT tests and say so. Nothing here is tuned or
// rounded up: a ratio with nothing to divide by reads "Not measured".

import { summaryRows } from '../trackRecord.js'

const GROUP_HELP = {
  correct: 'A real incident on the same metric and target opened after the warning, within the window',
  false_alarm: 'No incident followed and no fix ran before one (includes repeat warnings)',
  acted_on_early: 'A fix ran after the warning and before any incident. Not counted as correct: nobody can know what would have happened',
  too_recent: 'The window has not ended yet',
}

export default function TrackRecordCard({ record }) {
  if (!record) return <p className="empty-text">Loading the track record{'\u2026'}</p>
  return (
    <article className="card model-card track-card">
      <div className="gauge-head">
        <h3>Early-warning track record</h3>
        <span className="badge badge-unscored">read-only</span>
      </div>
      <p className="card-detail">
        This measures the <strong>complete warning system</strong> (limits, trend lines, the
        anomaly model and the rules that open a predicted failure), <strong>not the ML model
        alone</strong>. A warning counts as correct only if a real incident on the same metric
        and target opened after it, within {record.window_minutes} minutes. Each incident can
        be claimed by one warning only.
      </p>
      <Part summary={record.host} simulated={false} />
      <Part summary={record.containers} simulated />
    </article>
  )
}

function Part({ summary: s, simulated }) {
  const rows = summaryRows(s)
  return (
    <div className="model-scores">
      <h4>
        {simulated ? s.label.replace(' (SIMULATED)', '') : s.label}{' '}
        {simulated && <span className="badge badge-simulated">SIMULATED</span>}
      </h4>
      <div className="score-row">
        <Figure label="Precision" text={rows.precision} help="Correct / (correct + false alarms)" />
        <Figure label="Recall" text={rows.recall} help="Incidents warned about / (warned + missed)" />
        <Figure label="Median warning time" text={rows.median} help="Over the correct warnings only" />
      </div>
      <table className="track-counts">
        <caption className="sr-only">{s.label}: raw counts</caption>
        <tbody>
          <Row label="Warnings" value={s.warnings} />
          <Row label="Correct" value={s.correct} help={GROUP_HELP.correct} />
          <Row label="False alarm" value={s.false_alarm} help={GROUP_HELP.false_alarm} />
          <Row label={'\u2003of which repeat warnings (incident already claimed)'}
               value={s.repeat_warnings}
               help="An incident followed, but an earlier warning had already claimed it" />
          <Row label="Acted on early (not counted as correct)" value={s.acted_on_early}
               help={GROUP_HELP.acted_on_early} />
          <Row label="Too recent to judge" value={s.too_recent} help={GROUP_HELP.too_recent} />
          <Row label="Incidents warned about" value={s.incidents_warned} />
          <Row label="Incidents missed (no warning)" value={s.incidents_missed} />
          <Row label="Incidents before forecasting began (not judged)"
               value={s.incidents_before_forecasting} />
        </tbody>
      </table>
      {s.warnings_on_metrics_without_limit > 0 && (
        <p className="card-detail">
          {s.warnings_on_metrics_without_limit} of the warnings are on metrics with no incident
          limit ({s.metrics_without_limit.join(', ')}),
          so no incident could ever follow them; they count as false alarms.
        </p>
      )}
      <p className="card-detail">{s.simulated_note}</p>
    </div>
  )
}

function Figure({ label, text, help }) {
  return (
    <div className="score" title={help}>
      <span className="score-value track-value">{text}</span>
      <span className="score-label">{label}</span>
    </div>
  )
}

function Row({ label, value, help }) {
  return (
    <tr title={help}>
      <th scope="row">{label}</th>
      <td>{value}</td>
    </tr>
  )
}
