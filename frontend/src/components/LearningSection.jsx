import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { formatDateTime } from '../format.js'

// Phase 12: what past fixes really did, per situation. ADVICE AND RANKING ONLY.
//
// Reading rules for the charts: one small chart per situation and action
// (one series each, so no legend); one y-axis, the success score from 0 to
// 100%; the shaded band is the 95% range, which narrows as results come in.
// The tables above them hold the same numbers.

const pct = (x) => (x == null ? '\u2014' : `${Math.round(x * 100)}%`)

function ActionRow({ a }) {
  return (
    <tr>
      <td>{a.action}</td>
      <td className="num">{a.successes}</td>
      <td className="num">{a.failures}</td>
      <td className="num">{a.rejected}</td>
      <td className="num">{Object.values(a.excluded).reduce((x, y) => x + y, 0)}</td>
      <td>
        {a.enough_data ? `${pct(a.score)} (${pct(a.low)}\u2013${pct(a.high)})` : 'Not enough data yet'}
      </td>
      <td>{a.successes ? `${a.came_back} of ${a.came_back_of}` : '\u2014'}</td>
      <td className="num">{a.already_recovered ?? 0}</td>
    </tr>
  )
}

function WatchFirst({ w }) {
  if (!w.closed) return <span className="muted">No closed incidents yet.</span>
  return (
    <span>
      {w.cleared_without_fix} of {w.closed} closed incidents cleared with no fix run
      {w.median_seconds != null && ` (median ${Math.round(w.median_seconds)} s)`}.
      {!w.enough_data && ' Not enough data yet to advise.'}
      {w.usually_clears && ' The approver is advised to consider watching first.'}
    </span>
  )
}

function RateChart({ chart }) {
  const rows = chart.points.map((p) => ({
    time: Date.parse(p.at),
    score: p.score,
    band: [p.low, p.high],
    label: `${p.successes} of ${p.tries}`,
  }))
  return (
    <figure className="card learning-chart">
      <figcaption>
        {chart.action} <span className="muted">{'\u00b7 '}{chart.key}</span>
      </figcaption>
      <ResponsiveContainer width="100%" height={180}>
        <ComposedChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="var(--grid)" vertical={false} />
          <XAxis dataKey="time" type="number" domain={['dataMin', 'dataMax']}
            tickFormatter={(ms) => new Date(ms).toLocaleDateString()} stroke="var(--axis)"
            tick={{ fill: 'var(--text-secondary)', fontSize: 12 }} />
          <YAxis width={48} domain={[0, 1]} allowDataOverflow tickFormatter={pct}
            axisLine={false} tickLine={false} tick={{ fill: 'var(--text-secondary)', fontSize: 12 }} />
          <Tooltip
            labelFormatter={(ms) => formatDateTime(new Date(ms).toISOString())}
            formatter={(value, name, item) =>
              name === 'band'
                ? [`${pct(value[0])}\u2013${pct(value[1])}`, '95% range']
                : [`${pct(value)} (${item.payload.label} worked)`, 'Score']}
            contentStyle={{ background: 'var(--surface)', border: '1px solid var(--axis)', borderRadius: 6 }}
            labelStyle={{ color: 'var(--text-secondary)' }}
            itemStyle={{ color: 'var(--text-primary)' }}
          />
          <Area dataKey="band" name="band" stroke="none" fill="var(--series-1)" fillOpacity={0.15}
            isAnimationActive={false} />
          <Line dataKey="score" name="score" stroke="var(--series-1)" strokeWidth={2}
            dot={{ r: 4, fill: 'var(--series-1)', stroke: 'var(--surface)', strokeWidth: 2 }}
            isAnimationActive={false} />
        </ComposedChart>
      </ResponsiveContainer>
    </figure>
  )
}

export default function LearningSection({ data }) {
  const counts = data.decision_counts
  return (
    <>
      <p className="note" role="note">
        <strong>Advice only.</strong> {data.advice_only} Every disruptive action still needs a
        person with the approver token. <strong>Caution:</strong> {data.caveat}
      </p>
      <p className="subtitle">
        Score = (successes + 1) / (tries + 2), with a 95% range. A score needs at least{' '}
        {data.min_results} verified results; rejected, expired, dry-run and read-only actions are
        never scored. &ldquo;Already recovered before the fix&rdquo; = the metric was
        already below its recovery level just before the action (or the action was not run
        for that reason); these are not counted as successes. &ldquo;Came back&rdquo; = the same problem again within{' '}
        {data.recurrence_minutes} minutes of a successful fix (not part of the score).
      </p>
      <p>
        <strong>Did learning change any choice?</strong>{' '}
        {counts.total === 0
          ? 'No proposal has been made with learning switched on yet.'
          : `${counts.changed} of ${counts.total} proposal(s) used a different rule from the playbook's first choice` +
            ` (rankings used: ${counts.ranked}).`}
        {counts.total > 0 && counts.changed === 0 &&
          ' Today\u2019s playbook has only one enabled rule per problem, so there is nothing to re-order.'}
      </p>
      {data.situations.length === 0 && <p className="empty-text">No results yet.</p>}
      {data.situations.map((s) => (
        <div key={s.key} className="card learning-situation">
          <h3>{s.key}</h3>
          {s.actions.length > 0 && (
            <div className="table-scroll table-data">
              <table>
                <thead>
                  <tr>
                    <th>Action</th>
                    <th className="num">Verified successes</th>
                    <th className="num">Verified failures</th>
                    <th className="num">Rejected</th>
                    <th className="num">Not counted</th>
                    <th>Score (95% range)</th>
                    <th>Came back in 10 min</th>
                    <th className="num">Already recovered before the fix</th>
                  </tr>
                </thead>
                <tbody>
                  {s.actions.map((a) => <ActionRow key={a.action} a={a} />)}
                </tbody>
              </table>
            </div>
          )}
          <p><strong>Watch first:</strong> <WatchFirst w={s.watch_first} /></p>
        </div>
      ))}
      {data.charts.length > 0 && (
        <>
          <h3>Success score over time</h3>
          <div className="learning-charts">
            {data.charts.map((c) => <RateChart key={`${c.key}-${c.action}`} chart={c} />)}
          </div>
        </>
      )}
    </>
  )
}
