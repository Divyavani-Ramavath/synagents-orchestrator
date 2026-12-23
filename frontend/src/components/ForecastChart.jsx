// Measured history and the straight line projected from it.
//
// Reading rules this chart follows:
//   * One y-axis. Everything on it is the same metric, in percent.
//   * The projection is the SAME colour as the measurements, because it is the
//     same metric, and is dotted because it is not measured. Using a second
//     hue would suggest a second thing being measured.
//   * A vertical marker separates measured from projected, so nobody mistakes
//     the dotted part for data.
//   * The critical limit is a reference line, not a series.
//   * A table view shows the same numbers for anyone who cannot use the chart.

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
import { formatTime } from '../format.js'
import { DEFAULT_HORIZON_MINUTES, buildRows } from '../forecastRows.js'

const toTime = (ms) => formatTime(new Date(ms))
const toExactTime = (ms) => new Date(ms).toLocaleTimeString()

function ForecastTable({ rows, now, label }) {
  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-label={`${label} table`}>
      <table className="chart-table">
        <thead>
          <tr>
            <th scope="col">Time</th>
            <th scope="col">Measured</th>
            <th scope="col">Projected</th>
          </tr>
        </thead>
        <tbody>
          {rows.toReversed().map((row) => (
            <tr key={row.time}>
              <td>
                {toExactTime(row.time)}
                {row.time > now && ' (future)'}
              </td>
              <td>{row.actual == null ? '\u2014' : `${row.actual.toFixed(1)}%`}</td>
              <td>{row.forecast == null ? '\u2014' : `${row.forecast.toFixed(1)}%`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export default function ForecastChart({ metric, history, trend, threshold, asTable }) {
  const name = metric.charAt(0).toUpperCase() + metric.slice(1)
  // Show a little beyond the predicted crossing, so the crossing is visible.
  const horizon =
    trend?.minutes_to_threshold != null
      ? Math.min(Math.max(trend.minutes_to_threshold * 1.4, 10), 24 * 60)
      : DEFAULT_HORIZON_MINUTES
  const { rows, now } = buildRows(history, trend, metric, horizon)

  if (!rows.length) {
    return (
      <article className="card">
        <h3>{name} forecast</h3>
        <p className="empty">No stored history yet for {metric}.</p>
      </article>
    )
  }

  const highest = Math.max(
    threshold ?? 0,
    ...rows.map((r) => Math.max(r.actual ?? 0, r.forecast ?? 0)),
  )

  return (
    <article className="card">
      <h3>{name} forecast</h3>
      {asTable ? (
        <ForecastTable rows={rows} now={now} label={`${name} forecast`} />
      ) : (
        <ResponsiveContainer width="100%" height={240}>
          <LineChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
            <CartesianGrid stroke="var(--grid)" vertical={false} />
            <XAxis
              dataKey="time"
              type="number"
              domain={['dataMin', 'dataMax']}
              tickFormatter={toTime}
              stroke="var(--axis)"
              tick={{ fill: 'var(--text-secondary)', fontSize: 12 }}
            />
            <YAxis
              width={56}
              domain={[0, Math.min(100, Math.ceil((highest + 10) / 10) * 10)]}
              // The domain above is final: never widened to fit the data.
              allowDataOverflow
              tickFormatter={(v) => `${Math.round(v)}%`}
              axisLine={false}
              tickLine={false}
              tick={{ fill: 'var(--text-secondary)', fontSize: 12 }}
            />
            <Tooltip
              labelFormatter={(ms) => `${toExactTime(ms)}${ms > now ? ' (projected)' : ''}`}
              formatter={(value) => `${Number(value).toFixed(1)}%`}
              contentStyle={{
                background: 'var(--surface)',
                border: '1px solid var(--axis)',
                borderRadius: 6,
              }}
              labelStyle={{ color: 'var(--text-secondary)' }}
              itemStyle={{ color: 'var(--text-primary)' }}
            />
            <Legend
              iconType="plainline"
              formatter={(label) => <span className="legend-text">{label}</span>}
            />
            {threshold != null && (
              <ReferenceLine
                y={threshold}
                stroke="var(--critical)"
                strokeWidth={1.5}
                strokeDasharray="6 4"
                label={{
                  value: `Critical limit ${threshold}%`,
                  position: 'insideTopRight',
                  fill: 'var(--critical)',
                  fontSize: 12,
                }}
              />
            )}
            {/* Where measurement stops and projection begins. */}
            <ReferenceLine
              x={now}
              stroke="var(--axis)"
              strokeWidth={1.5}
              label={{
                value: 'now',
                // With no projection the marker is at the right edge: put the
                // word on its left so it is not cut off.
                position: rows.some((r) => r.time > now) ? 'insideTopLeft' : 'insideTopRight',
                fill: 'var(--text-secondary)',
                fontSize: 12,
              }}
            />
            <Line
              dataKey="actual"
              name="Measured"
              stroke="var(--series-1)"
              strokeWidth={2}
              dot={false}
              connectNulls={false}
              isAnimationActive={false}
            />
            <Line
              dataKey="forecast"
              name="Projected (not measured)"
              stroke="var(--series-1)"
              strokeWidth={2}
              strokeDasharray="3 4"
              dot={false}
              connectNulls={false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      )}
      <p className="card-detail">{describe(trend, threshold)}</p>
    </article>
  )
}

function describe(trend, threshold) {
  if (!trend) {
    // No current prediction at all (e.g. Prometheus is down): the trend line
    // comes with each fresh risk score, so there is none to draw now.
    return 'No trend line: there is no current risk score (see "Risk right now" above).'
  }
  if (trend.fit_quality === 'not_enough_data') {
    return 'Not enough stored readings yet to fit a trend line.'
  }
  const speed = `${trend.slope_per_minute >= 0 ? '+' : ''}${trend.slope_per_minute.toFixed(3)}% per minute`
  const fit = `straight-line fit R\u00b2 ${trend.r_squared?.toFixed(2)} (${trend.fit_quality})`
  if (trend.already_over) return `Already above the ${threshold}% limit. Trend ${speed}, ${fit}.`
  if (trend.minutes_to_threshold == null) {
    const why =
      trend.fit_quality === 'weak'
        ? 'the readings are too scattered for the line to mean anything'
        : 'it is not heading towards the limit'
    return `No arrival time predicted: ${why}. Trend ${speed}, ${fit}.`
  }
  return `Trend ${speed}, ${fit}. Reaches ${threshold}% in about ${formatMinutes(trend.minutes_to_threshold)}.`
}

function formatMinutes(minutes) {
  if (minutes < 90) return `${Math.round(minutes)} minutes`
  const hours = minutes / 60
  return hours < 36 ? `${Math.round(hours)} hours` : `${Math.round(hours / 24)} days`
}
