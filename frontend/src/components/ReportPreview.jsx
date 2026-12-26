import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { reportDownloadUrl } from '../api.js'
import { formatPercent, formatRate } from '../format.js'

// Shows one saved report on screen. Everything here is read from the report's
// stored `data`, which the backend built from database queries; this file
// only lays it out and never calculates a number of its own.
// "No data for this period" comes from the backend, word for word.

const NONE = '\u2014'
const NO_DATA = 'No data for this period'

// Times are shown in the report's own time zone (REPORT_TIMEZONE), so the
// screen, the PDF and the CSV all say the same thing.
function inZone(iso, timeZone, withDate = true) {
  if (iso == null) return NONE
  const options = withDate
    ? { dateStyle: 'medium', timeStyle: 'medium', timeZone }
    : { timeStyle: 'short', timeZone }
  try {
    return new Date(iso).toLocaleString([], options)
  } catch {
    return new Date(iso).toLocaleString() // an unknown zone name: browser time
  }
}

function duration(seconds) {
  if (seconds == null) return NONE
  if (seconds < 60) return `${Math.round(seconds)} s`
  if (seconds < 3600) return `${(seconds / 60).toFixed(1)} min`
  return `${(seconds / 3600).toFixed(1)} h`
}

const formatMetric = (unit, value) => (unit === '%' ? formatPercent(value) : formatRate(value))

// A row of small numbers, e.g. "Critical 2 · Warning 1".
function Stats({ items }) {
  return (
    <dl className="report-stats">
      {items.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value ?? NONE}</dd>
        </div>
      ))}
    </dl>
  )
}

function Section({ title, children, noData }) {
  return (
    <section className="report-section">
      <h4>{title}</h4>
      {noData ? <p className="empty-text">{noData}</p> : children}
    </section>
  )
}

// CPU and memory over the period (or around the incident), averaged into
// equal time slots by the backend.
function SeriesChart({ series, timeZone, limit }) {
  const points = (series?.points ?? []).map((p) => ({ ...p, t: Date.parse(p.t) }))
  if (points.length === 0) return <p className="empty-text">{NO_DATA}</p>
  return (
    <figure className="report-chart">
      <ResponsiveContainer width="100%" height={220}>
        <LineChart data={points} margin={{ top: 8, right: 24, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="var(--grid)" vertical={false} />
          <XAxis dataKey="t" type="number" domain={['dataMin', 'dataMax']} scale="time"
            tickFormatter={(t) => inZone(t, timeZone, false)} stroke="var(--axis)"
            tick={{ fill: 'var(--text-secondary)', fontSize: 12 }} />
          <YAxis domain={[0, 100]} unit="%" stroke="var(--axis)" width={48}
            tick={{ fill: 'var(--text-secondary)', fontSize: 12 }} />
          <Tooltip labelFormatter={(t) => inZone(t, timeZone)}
            formatter={(v) => formatPercent(v)}
            contentStyle={{ background: 'var(--surface)', borderColor: 'var(--grid)' }} />
          <Legend />
          {limit != null && (
            <ReferenceLine y={limit} stroke="var(--critical)" strokeDasharray="4 4"
              label={{ value: `limit ${limit}%`, fill: 'var(--critical)', fontSize: 12 }} />
          )}
          <Line dataKey="cpu" name="CPU" stroke="var(--series-1)" dot={false}
            isAnimationActive={false} connectNulls={false} />
          <Line dataKey="memory" name="Memory" stroke="var(--series-2)" dot={false}
            isAnimationActive={false} connectNulls={false} />
        </LineChart>
      </ResponsiveContainer>
      <figcaption>
        Each point is the average of a {series.bucket_minutes}-minute slot. A break in a line is
        a slot with no readings.
      </figcaption>
    </figure>
  )
}

// Each recommendation shows the exact numbers its rule looked at.
function Recommendations({ items }) {
  return (
    <Section title="Recommendations">
      <ul className="report-recs">
        {items.map((r) => (
          <li key={r.rule} className={`rec rec-${r.level}`}>
            <span className={`badge badge-${r.level}`}>
              {r.level}
            </span>{' '}
            {r.text}
            <details>
              <summary>Data behind this ({r.rule})</summary>
              <code>{JSON.stringify(r.evidence)}</code>
            </details>
          </li>
        ))}
      </ul>
    </Section>
  )
}

function PeriodReport({ data }) {
  const tz = data.period.timezone
  const m = data.monitoring
  const inc = data.incidents
  const pred = data.predictions
  const rem = data.remediation
  const dep = data.deployments
  return (
    <>
      <Section title="Metrics">
        <table>
          <thead>
            <tr><th scope="col">Metric</th><th scope="col">Average</th><th scope="col">Peak</th>
              <th scope="col">Peak at</th><th scope="col">Readings</th></tr>
          </thead>
          <tbody>
            {Object.entries(data.metrics.metrics).map(([key, s]) => (
              <tr key={key}>
                <td>{s.label}</td>
                {s.no_data ? <td colSpan={4}>{s.no_data}</td> : (
                  <>
                    <td>{formatMetric(s.unit, s.average)}</td>
                    <td>{formatMetric(s.unit, s.peak)}</td>
                    <td>{inZone(s.peak_at, tz)}</td>
                    <td>{s.readings}</td>
                  </>
                )}
              </tr>
            ))}
          </tbody>
        </table>
        <SeriesChart series={data.series} timeZone={tz} />
      </Section>

      <Section title="Monitoring gaps">
        <Stats items={[
          ['Coverage', m.coverage_percent == null ? null : `${m.coverage_percent}%`],
          ['Time without readings', duration(m.gap_seconds)],
          ['Longest gap', duration(m.longest_gap_seconds)],
          ['Failed monitor runs', m.failed_runs],
        ]} />
        {m.most_common_error && (
          <p className="muted">Most common error ({m.most_common_error_count}×): {m.most_common_error}</p>
        )}
        {m.gaps.length > 0 && (
          <ul className="report-list">
            {m.gaps.slice(0, 10).map((g) => (
              <li key={g.from}>{inZone(g.from, tz)} to {inZone(g.to, tz)} ({duration(g.seconds)})</li>
            ))}
            {m.gaps_total > 10 && <li className="muted">and {m.gaps_total - 10} more (all in the PDF/CSV)</li>}
          </ul>
        )}
      </Section>

      <Section title="Incidents" noData={inc.no_data}>
        <Stats items={[
          ['Critical', inc.by_severity.critical], ['Warning', inc.by_severity.warning],
          ['Resolved', inc.resolved], ['Still open', inc.still_open],
          ['Mean time to resolve', duration(inc.mean_time_to_resolve_seconds)],
          ['Longest', duration(inc.longest_to_resolve_seconds)],
        ]} />
      </Section>

      <Section title="Predictions" noData={pred.no_data}>
        <Stats items={[
          ['Predictions made', pred.opened],
          [`Followed by a real incident (within ${pred.window_minutes} min)`, pred.followed_by_incident],
          ['Not followed', pred.not_followed],
          ['Incidents with no warning', pred.incidents_without_warning],
          ['Average risk', pred.risk_scores.average_risk?.toFixed(1)],
          ['Peak risk', pred.risk_scores.peak_risk?.toFixed(1)],
        ]} />
      </Section>

      <Section title="Remediation actions" noData={rem.no_data}>
        <Stats items={[
          ['Approved', rem.approved], ['Rejected', rem.rejected], ['Expired', rem.expired],
          ['Succeeded', rem.succeeded], ['Failed', rem.failed], ['Dry runs', rem.dry_run],
          ['Not needed (already recovered)', rem.not_needed ?? 0],
        ]} />
      </Section>

      <Section title="Deployments and rollbacks" noData={dep.no_data}>
        <Stats items={[
          ['Deployments', dep.deployments], ['Succeeded', dep.by_status.succeeded],
          ['Automatic rollbacks', dep.automatic_rollbacks],
          ['Manual rollbacks', dep.manual_rollbacks],
          ['Blocked requests', dep.blocked_requests],
        ]} />
      </Section>
      <SlaSection sla={data.sla} />
      <ResourceSection res={data.resources} />
    </>
  )
}

// Phase 10: CPU and memory per service over the period, as the report saved them.
const MIB = 1024 * 1024
const fig = (f, fmt) => (f ? `${fmt(f.average)} / ${fmt(f.p95)} / ${fmt(f.highest)}` : 'no readings')
const coresText = (v) => (v == null ? 'no limit' : v.toFixed(3))
const mibText = (v) => (v == null ? 'no limit' : `${(v / MIB).toFixed(0)} MiB`)

function ResourceSection({ res }) {
  if (!res) return null // reports made before Phase 10
  return (
    <Section title="Resources (advice only)" noData={res.no_data}>
      <p className="muted">
        {res.advice_only} Figures are average / 95th percentile / highest; memory is without file
        cache.
      </p>
      <table>
        <thead>
          <tr><th scope="col">Service</th><th scope="col">Measured</th>
            <th scope="col">CPU (cores)</th><th scope="col">CPU limit &rarr; suggested</th>
            <th scope="col">Memory</th><th scope="col">Memory limit &rarr; suggested</th>
            <th scope="col">Result</th></tr>
        </thead>
        <tbody>
          {res.services?.map((s) => {
            const w = s.windows.period
            const cpu = s.per_resource.cpu
            const mem = s.per_resource.memory
            return (
              <tr key={s.name}>
                <td>{s.name} <span className="muted">({s.importance})</span></td>
                <td>{w.measured_hours} h</td>
                <td>{fig(w.cpu, coresText)}</td>
                <td>{s.containers.length
                  ? `${coresText(s.limits.cpu_cores)} \u2192 ${cpu ? coresText(cpu.suggested) : 'none'}`
                  : '\u2014'}</td>
                <td>{fig(w.memory, mibText)}</td>
                <td>{s.containers.length
                  ? `${mibText(s.limits.memory_bytes)} \u2192 ${mem ? mibText(mem.suggested) : 'none'}`
                  : '\u2014'}</td>
                <td>{s.result}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {res.left_out_samples > 0 && (
        <p className="muted">
          {res.left_out_samples} sample(s) taken during SIMULATED FAULT incidents were left out.
        </p>
      )}
    </Section>
  )
}

// Phase 9: uptime (from Prometheus) and fix times per service, as the report saved them.
function uptimeText(u) {
  if (u.uptime_percent == null) {
    return u.status === 'not measured' ? 'not measured' : `${u.status} (no data)`
  }
  return `${u.uptime_percent.toFixed(3)}% of ${u.measured_percent}% measured`
}

function SlaSection({ sla }) {
  if (!sla) return null // reports made before Phase 9
  return (
    <Section title="Service levels (SLA)" noData={sla.no_data}>
      {sla.uptime_error && <p className="muted">Uptime unavailable: {sla.uptime_error}</p>}
      <table>
        <thead>
          <tr><th scope="col">Service</th><th scope="col">Importance</th>
            <th scope="col">Uptime</th><th scope="col">Target</th><th scope="col">Fix times</th>
            <th scope="col">Status</th></tr>
        </thead>
        <tbody>
          {sla.services?.map((s) => {
            const c = s.fix_times.counts
            return (
              <tr key={s.name}>
                <td>{s.name}</td>
                <td>{s.importance}</td>
                <td>{uptimeText(s.uptime.period)}</td>
                <td>{s.uptime_target_percent}%</td>
                <td>{s.fix_times.total
                  ? `${c.met} met, ${c.missed} missed, ${c['close to target']} close, ${c['past target']} past`
                  : 'no incidents'}</td>
                <td>{s.status} <span className="muted">({s.status_basis})</span></td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="muted">
        Time with no scrape at all (computer or Prometheus off) is no data: neither up nor down.
      </p>
    </Section>
  )
}

function IncidentSla({ sla }) {
  if (!sla) return null
  return (
    <Section title="Service level (SLA)" noData={sla.no_data}>
      <Stats items={[
        ['Service', sla.service], ['Importance', sla.importance], ['Owner', sla.owner],
        [sla.fix_seconds != null ? 'Fix time' : 'Open for',
          duration(sla.fix_seconds ?? sla.open_seconds)],
        ['Target', `${sla.target_minutes} min (${sla.severity})`], ['Result', sla.result],
      ]} />
    </Section>
  )
}

function IncidentReport({ data }) {
  const tz = data.period.timezone
  const i = data.incident
  const d = data.durations
  const during = data.metric_during_incident
  return (
    <>
      <Section title="Incident">
        <Stats items={[
          ['Metric', i.metric + (i.target ? ` (${i.target})` : '')],
          ['Severity', i.severity], ['Status', i.status],
          ['Value when detected', i.first_value == null ? null : `${i.first_value.toFixed(1)}%`],
          ['Limit', `${i.threshold}%`],
          ['Opened', inZone(i.opened_at, tz)], ['Resolved', inZone(i.resolved_at, tz)],
          ...(data.environment ? [['Environment',
            `${data.environment.name} (${data.environment.label})`]] : []),
        ]} />
      </Section>

      {data.logs && (
        <Section title="Log lines (5 minutes before it opened)">
          {data.logs.message && !data.logs.total ? (
            <p className="empty-text">{data.logs.message}</p>
          ) : (
            <>
              <Stats items={Object.entries(data.logs.counts).map(([k, v]) => [k, v])} />
              <ul className="report-log-lines">
                {data.logs.lines.slice(0, 10).map((l, n) => (
                  <li key={n}><time dateTime={l.at}>{inZone(l.at, tz)}</time>{' '}
                    <span className={`badge badge-level-${l.level}`}>{l.level}</span>{' '}
                    <code className="log-line">{l.line}</code></li>
                ))}
              </ul>
            </>
          )}
          <p><a href={`#logs?incident=${i.id}`}>All attached lines</a></p>
        </Section>
      )}

      <Section title="Timeline">
        <ol className="report-timeline">
          {data.timeline.map((e, n) => (
            <li key={n}>
              <span className={`stage stage-${e.stage}`}>{e.stage}</span>
              <time dateTime={e.at}>{inZone(e.at, tz)}</time>
              <span>{e.text}</span>
            </li>
          ))}
        </ol>
      </Section>

      <Section title="Durations">
        <Stats items={[
          ['Detection to recovery', duration(d.time_to_resolve_seconds)],
          ['Detection to first proposal', duration(d.time_to_first_proposal_seconds)],
          ['Detection to decision', duration(d.time_to_decision_seconds)],
          ['Prediction lead time', data.prediction.applicable
            ? duration(data.prediction.lead_time_seconds) : 'Not forecast'],
        ]} />
      </Section>

      <Section title={`${during.metric} during the incident`} noData={during.no_data}>
        <Stats items={[
          ['Average', formatPercent(during.average)], ['Peak', formatPercent(during.peak)],
          ['Readings', during.readings],
        ]} />
        <SeriesChart series={data.series} timeZone={tz} limit={i.threshold} />
      </Section>
      {during.note && <p className="muted">{during.note}</p>}
      <IncidentSla sla={data.sla} />
    </>
  )
}

export default function ReportPreview({ report }) {
  if (report.status !== 'ready' || !report.data) {
    return (
      <div className="card">
        <h3>{report.title ?? `Report #${report.id}`}</h3>
        {report.status === 'failed' ? (
          <p className="note note-error" role="alert">
            <strong>This report failed:</strong> {report.error} Asking for it again retries it.
          </p>
        ) : (
          <p className="note">Still generating. This page refreshes by itself.</p>
        )}
      </div>
    )
  }
  const data = report.data
  return (
    <article className="card report-preview">
      <header className="report-header">
        <div>
          <h3>{report.title}</h3>
          <p className="muted">
            {data.period.label} · times in {data.period.timezone}
            {data.period.partial && ' · PARTIAL: the period was not over when this was made'}
          </p>
        </div>
        <div className="report-actions">
          <a className="button primary" href={reportDownloadUrl(report.id, 'pdf')} download>
            Download PDF
          </a>
          <a className="button" href={reportDownloadUrl(report.id, 'csv')} download>
            Download CSV
          </a>
        </div>
      </header>

      <p className="report-summary">{report.summary}</p>
      {data.no_data && <p className="note">{NO_DATA}</p>}
      {data.simulated?.length > 0 && (
        <ul className="report-simulated">
          {data.simulated.map((s) => <li key={s}>{s}</li>)}
        </ul>
      )}

      {data.type === 'incident' ? <IncidentReport data={data} /> : <PeriodReport data={data} />}
      <Recommendations items={data.recommendations} />
    </article>
  )
}
