import { useCallback, useState } from 'react'
import {
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { getResources } from '../api.js'
import ErrorNote from '../components/ErrorNote.jsx'
import Loading from '../components/Loading.jsx'
import PageHeader from '../components/PageHeader.jsx'
import { formatDateTime, formatTime } from '../format.js'
import { usePolling } from '../hooks/usePolling.js'

// Phase 10: resource ADVICE. Every number comes from GET /api/resources: the
// backend reads each CMDB service's containers once a minute (read-only Docker
// calls) and works out the figures and the suggestions. This page calculates
// nothing and cannot change anything: there is no button that sets a limit.

const REFRESH_MS = 60_000 // one collection a minute; the backend caches for as long
const NONE = '\u2014'
const MIB = 1024 * 1024
const COLOURS = ['#1f6fb2', '#d9822b', '#2e7d32', '#7b1fa2']

const resultClass = (r) => `badge badge-res-${r.replaceAll(' ', '-')}`
const cores = (v) => (v == null ? NONE : `${v.toFixed(3)}`)
const mib = (v) => (v == null ? NONE : `${(v / MIB).toFixed(1)} MiB`)
const limitCores = (v) => (v == null ? 'no limit set' : `${v.toFixed(2)} cores`)
const limitMib = (v) => (v == null ? 'no limit set' : `${(v / MIB).toFixed(0)} MiB`)

function Figures({ fig, format }) {
  if (!fig) return <span className="muted">no readings</span>
  return (
    <span>
      {format(fig.average)} / <strong>{format(fig.p95)}</strong> / {format(fig.highest)}
    </span>
  )
}

function Measured({ w }) {
  return (
    <span className={w.enough ? undefined : 'muted'}>
      {w.measured_hours} h <span className="muted small">({w.measured_percent}%)</span>
    </span>
  )
}

function Suggestion({ per, format }) {
  if (!per) return <span className="muted">{NONE}</span>
  return (
    <span>
      {format(per.suggested)} <span className="muted small">({per.verdict})</span>
    </span>
  )
}

// One small chart: the highest value per 5 minutes in the last 24 h, one line
// per container (the demo-app versions are drawn apart, never added together).
function MiniChart({ row, resource }) {
  const containers = [...new Set(row.chart.map((p) => p.container))]
  const byTime = new Map()
  for (const p of row.chart) {
    const point = byTime.get(p.t) ?? { t: p.t }
    const value = p[resource]
    point[p.container] = value == null ? null : resource === 'memory' ? value / MIB : value
    byTime.set(p.t, point)
  }
  const points = [...byTime.values()].sort((a, b) => a.t - b.t)
  const limit = resource === 'cpu' ? row.limits.cpu_cores : row.limits.memory_bytes
  const limitValue = limit == null ? null : resource === 'memory' ? limit / MIB : limit
  const unit = resource === 'cpu' ? 'cores' : 'MiB'
  return (
    <figure className="mini-chart">
      <figcaption className="small">
        {resource === 'cpu' ? 'CPU (cores)' : 'Memory (MiB, without cache)'}
        {limitValue == null ? ', no limit set' : `, limit ${limitValue.toFixed(resource === 'cpu' ? 2 : 0)}`}
      </figcaption>
      <ResponsiveContainer width="100%" height={110}>
        <LineChart data={points} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
          <XAxis
            dataKey="t"
            type="number"
            domain={['dataMin', 'dataMax']}
            tickFormatter={(t) => formatTime(new Date(t * 1000))}
            tick={{ fontSize: 10 }}
            tickCount={3}
          />
          <YAxis tick={{ fontSize: 10 }} width={40} />
          <Tooltip
            labelFormatter={(t) => formatDateTime(new Date(t * 1000).toISOString())}
            formatter={(v) => (v == null ? NONE : `${v.toFixed(resource === 'cpu' ? 3 : 1)} ${unit}`)}
          />
          {limitValue != null && (
            <ReferenceLine y={limitValue} stroke="#b3261e" strokeDasharray="4 3" />
          )}
          {containers.map((c, i) => (
            <Line
              key={c}
              dataKey={c}
              name={c}
              stroke={COLOURS[i % COLOURS.length]}
              dot={false}
              isAnimationActive={false}
              connectNulls={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </figure>
  )
}

function Detail({ row }) {
  return (
    <section className="card" aria-labelledby={`res-${row.name}`}>
      <h3 id={`res-${row.name}`}>
        {row.name} <span className={resultClass(row.result)}>{row.result}</span>{' '}
        <span className={`badge badge-importance-${row.importance}`}>{row.importance}</span>
      </h3>
      <p>
        <strong>Why:</strong> {row.reason}
      </p>
      {row.risk && (
        <p>
          <strong>Risk ({row.risk_level}):</strong> {row.risk}
        </p>
      )}
      {row.careful && (
        <p className="small">
          High importance: the suggestion uses {row.headroom_percent}% headroom instead of the
          usual, to be more careful.
        </p>
      )}
      {row.left_out.samples > 0 && (
        <p className="small">
          {row.left_out.samples} sample(s) taken during SIMULATED FAULT incident(s){' '}
          {row.left_out.incidents.map((id) => `#${id}`).join(', ')} were left out.
        </p>
      )}
      {row.compose_lines ? (
        <>
          <p className="small">
            Lines you could copy into docker-compose.yml yourself (nothing is changed for you):
          </p>
          <pre className="compose-lines">{row.compose_lines}</pre>
        </>
      ) : (
        <p className="small muted">No docker-compose.yml change suggested.</p>
      )}
      {row.chart.length > 0 ? (
        <div className="mini-charts">
          <MiniChart row={row} resource="cpu" />
          <MiniChart row={row} resource="memory" />
        </div>
      ) : (
        <p className="small muted">No samples in the last 24 hours.</p>
      )}
    </section>
  )
}

export default function ResourcesPage() {
  const load = useCallback((signal) => getResources(signal), [])
  const res = usePolling(load, REFRESH_MS)
  const [selected, setSelected] = useState('demo-app')
  const data = res.data
  const last = data?.collector?.last
  const chosen = data?.services.find((s) => s.name === selected)

  return (
    <>
      <PageHeader
        title="Resources"
        description={<>Each service&apos;s containers are read once a minute through the socket proxy.</>}
      />
      <p className="note note-warning" role="note">
        <strong>Advice only. Nothing is changed automatically.</strong> The backend only reads
        CPU and memory; it never changes a container&apos;s limits or docker-compose.yml.
      </p>
      <p className="subtitle page-intro">
        A stopped container has no sample (never 0). Memory is without the file cache. The demo
        versions are one service, but their use is never added together.
      </p>

      {res.error && <ErrorNote error={res.error} />}
      <Loading of={res} what="the resource figures" />
      {last?.error && (
        <p className="note note-error" role="alert">
          <strong>The last collection failed ({last.error.code}):</strong> {last.error.message}{' '}
          {last.error.hint}
        </p>
      )}
      {data && !data.collector.enabled && (
        <p className="note note-warning">The collector is switched off (RESOURCE_COLLECTOR_ENABLED).</p>
      )}

      {data && (
        <>
          <p className="small muted">
            Last collection:{' '}
            {last ? `${formatDateTime(last.at)}, ${last.read.length} container(s) read, ${last.stopped.length} stopped (no sample), took ${last.seconds} s` : 'not run yet'}
            . Stored samples: {data.collector.stored}
            {data.collector.oldest && ` (from ${formatDateTime(data.collector.oldest)})`}.
          </p>

          <section aria-labelledby="save-heading" className="card save-card">
            <h2 id="save-heading">Could be saved</h2>
            <p>
              CPU:{' '}
              <strong>
                {data.could_save.cpu_cores == null ? 'nothing (no limit judged too big)' : `${data.could_save.cpu_cores.toFixed(2)} cores`}
              </strong>
              {' \u00b7 '}Memory:{' '}
              <strong>
                {data.could_save.memory_bytes == null ? 'nothing (no limit judged too big)' : mib(data.could_save.memory_bytes)}
              </strong>
              {data.could_save.from_services.length > 0 && ` (from ${data.could_save.from_services.join(', ')})`}
            </p>
            <p className="small muted">
              {data.could_save.note}
              {data.could_save.not_counted.length > 0 &&
                ` No limit set: ${data.could_save.not_counted.join(', ')}.`}
            </p>
          </section>

          <section aria-labelledby="res-heading">
            <h2 id="res-heading">Usage and suggested limits</h2>
            <p className="subtitle">
              Judged on the last 7 days; at least {data.rules.min_hours} h of samples needed.
              Figures are average / <strong>95th percentile</strong> / highest. Suggested = 95th
              percentile + {data.rules.headroom_percent}% ({data.rules.high_importance_headroom_percent}%
              for high importance), rounded up, never below the highest memory seen. &quot;Too
              big&quot; = the suggestion is at most {data.rules.too_big_percent}% of the limit.
              {data.left_out_samples > 0 &&
                ` ${data.left_out_samples} sample(s) from SIMULATED FAULT incidents are left out.`}
            </p>
            <div className="table-scroll table-data">
              <table>
                <thead>
                  <tr>
                    <th>Service</th><th>Measured 24 h</th><th>Measured 7 d</th>
                    <th>CPU used (cores)</th><th>CPU limit</th><th>CPU suggested</th>
                    <th>Memory used</th><th>Memory limit</th><th>Memory suggested</th>
                    <th>Result</th>
                  </tr>
                </thead>
                <tbody>
                  {data.services.map((s) => {
                    const w = s.windows['7d']
                    return (
                      <tr key={s.name} className={s.name === selected ? 'row-selected' : undefined}>
                        <td>
                          <button className="link-button" onClick={() => setSelected(s.name)}>
                            {s.name}
                          </button>{' '}
                          <span className={`badge badge-importance-${s.importance}`}>
                            {s.importance}
                          </span>
                        </td>
                        <td><Measured w={s.windows['24h']} /></td>
                        <td><Measured w={w} /></td>
                        <td><Figures fig={w.cpu} format={cores} /></td>
                        <td>{s.containers.length ? limitCores(s.limits.cpu_cores) : NONE}</td>
                        <td><Suggestion per={s.per_resource.cpu} format={(v) => `${v.toFixed(2)} cores`} /></td>
                        <td><Figures fig={w.memory} format={mib} /></td>
                        <td>{s.containers.length ? limitMib(s.limits.memory_bytes) : NONE}</td>
                        <td><Suggestion per={s.per_resource.memory} format={(v) => `${(v / MIB).toFixed(0)} MiB`} /></td>
                        <td><span className={resultClass(s.result)}>{s.result}</span></td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </section>

          {chosen && <Detail row={chosen} />}

          <section aria-labelledby="charts-heading">
            <h2 id="charts-heading">Last 24 hours, per service</h2>
            <p className="subtitle">
              Highest value per 5 minutes, one line per container; the dashed red line is the
              limit. Gaps are times with no sample (the container or the computer was off).
            </p>
            <div className="resource-grid">
              {data.services
                .filter((s) => s.chart.length > 0)
                .map((s) => (
                  <div key={s.name} className="card">
                    <h3 className="small">
                      <button className="link-button" onClick={() => setSelected(s.name)}>
                        {s.name}
                      </button>{' '}
                      <span className={resultClass(s.result)}>{s.result}</span>
                    </h3>
                    <div className="mini-charts">
                      <MiniChart row={s} resource="cpu" />
                      <MiniChart row={s} resource="memory" />
                    </div>
                  </div>
                ))}
              {!data.services.some((s) => s.chart.length > 0) && (
                <p className="muted">No samples in the last 24 hours yet.</p>
              )}
            </div>
          </section>
        </>
      )}
    </>
  )
}
