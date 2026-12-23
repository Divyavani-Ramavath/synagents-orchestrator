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

const toTime = (unixSeconds) => formatTime(new Date(unixSeconds * 1000))
const toExactTime = (unixSeconds) => new Date(unixSeconds * 1000).toLocaleTimeString()

// Five evenly spaced labels on the time axis.
function timeTicks(points) {
  const first = points[0].timestamp
  const last = points[points.length - 1].timestamp
  return [0, 1, 2, 3, 4].map((i) => first + ((last - first) * i) / 4)
}

// The same numbers as the chart, for reading exact values.
function HistoryTable({ title, points, series, format }) {
  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-label={`${title} table`}>
      <table className="chart-table">
        <thead>
          <tr>
            <th scope="col">Time</th>
            {series.map((s) => (
              <th key={s.key} scope="col">
                {s.name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {points.toReversed().map((point) => (
            <tr key={point.timestamp}>
              <td>{toExactTime(point.timestamp)}</td>
              {series.map((s) => (
                <td key={s.key}>{format(point[s.key])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// series: [{ key: field in each point, name: label, color: CSS colour }]
// limit:  optional alert threshold, for percentages only
export default function HistoryChart({ title, points, series, format, limit, asTable }) {
  let content
  if (!points) {
    content = <p className="empty">No data</p>
  } else if (asTable) {
    content = <HistoryTable title={title} points={points} series={series} format={format} />
  } else {
    content = (
      <ResponsiveContainer width="100%" height={220}>
        <LineChart data={points} margin={{ top: 8, right: 24, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="var(--grid)" vertical={false} />
          <XAxis
            dataKey="timestamp"
            type="number"
            domain={['dataMin', 'dataMax']}
            ticks={timeTicks(points)}
            tickFormatter={toTime}
            stroke="var(--axis)"
            tick={{ fill: 'var(--text-secondary)', fontSize: 12 }}
          />
          <YAxis
            width={72}
            domain={limit ? [0, 100] : [0, 'auto']}
            ticks={limit ? [0, 25, 50, 75, 100] : undefined}
            tickFormatter={limit ? (v) => `${v}%` : format}
            axisLine={false}
            tickLine={false}
            tick={{ fill: 'var(--text-secondary)', fontSize: 12 }}
          />
          <Tooltip
            labelFormatter={toExactTime}
            formatter={(value) => format(value)}
            contentStyle={{
              background: 'var(--surface)',
              border: '1px solid var(--axis)',
              borderRadius: 6,
            }}
            labelStyle={{ color: 'var(--text-secondary)' }}
            itemStyle={{ color: 'var(--text-primary)' }}
          />
          {series.length > 1 && (
            <Legend
              iconType="plainline"
              formatter={(name) => <span className="legend-text">{name}</span>}
            />
          )}
          {limit && (
            <ReferenceLine
              y={limit}
              stroke="var(--text-secondary)"
              strokeWidth={1.5}
              strokeDasharray="6 4"
              label={{
                value: `Alert limit ${limit}%`,
                position: 'insideBottomRight',
                fill: 'var(--text-secondary)',
                fontSize: 12,
              }}
            />
          )}
          {series.map((s) => (
            <Line
              key={s.key}
              dataKey={s.key}
              name={s.name}
              stroke={s.color}
              strokeWidth={2}
              dot={false}
              connectNulls={false} // a gap in the data stays visible as a gap
              isAnimationActive={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    )
  }

  return (
    <article className="card">
      <h3>{title}</h3>
      {content}
    </article>
  )
}
