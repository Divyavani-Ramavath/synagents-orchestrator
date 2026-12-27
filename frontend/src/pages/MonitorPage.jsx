import { useCallback, useState } from 'react'
import { getCurrent, getHealth, getHistory } from '../api.js'
import HistoryChart from '../components/HistoryChart.jsx'
import MetricCard from '../components/MetricCard.jsx'
import ErrorNote from '../components/ErrorNote.jsx'
import PageHeader from '../components/PageHeader.jsx'
import StatusBanner, { ServiceBadges } from '../components/StatusBanner.jsx'
import { formatBytes, formatPercent, formatRate, formatUptime } from '../format.js'
import { usePolling } from '../hooks/usePolling.js'
import { THRESHOLDS } from '../thresholds.js'

const LIVE_REFRESH_MS = 5_000
const HISTORY_REFRESH_MS = 15_000

const RANGES = [
  ['15m', 'Last 15 minutes'],
  ['1h', 'Last hour'],
  ['6h', 'Last 6 hours'],
  ['24h', 'Last 24 hours'],
]

export default function MonitorPage() {
  const [range, setRange] = useState('1h')
  const [asTable, setAsTable] = useState(false)

  const health = usePolling(getHealth, LIVE_REFRESH_MS)
  const current = usePolling(getCurrent, LIVE_REFRESH_MS)
  const loadHistory = useCallback((signal) => getHistory(range, signal), [range])
  const history = usePolling(loadHistory, HISTORY_REFRESH_MS)

  // {} while there is no data: every field is then undefined and shows a dash.
  const now = current.data ?? {}
  const points = history.data?.points

  const usedOf = (used, total) =>
    used == null || total == null
      ? 'No reading'
      : `${formatBytes(used)} of ${formatBytes(total)} used`

  return (
    <>
      <PageHeader
        title="System monitor"
        description={
          <>
            {now.host
              ? `Host: ${now.host.name} (${now.host.system} ${now.host.kernel})`
              : 'Host: not available'}
            {now.collected_at &&
              ` \u00b7 Updated ${new Date(now.collected_at).toLocaleTimeString()}`}
          </>
        }
      >
        <ServiceBadges health={health} />
      </PageHeader>

      <StatusBanner health={health} />

      <section aria-labelledby="live-heading">
        <h2 id="live-heading">Live</h2>
        {current.error && <ErrorNote error={current.error} />}
        {now.missing?.length > 0 && (
          <p className="note">
            No reading yet for: {now.missing.join(', ')}. This is normal for the first 30 seconds.
          </p>
        )}
        <div className="grid live-cards">
          <MetricCard
            label="CPU"
            value={formatPercent(now.cpu_percent)}
            percent={now.cpu_percent}
            limit={THRESHOLDS.cpu}
            detail="Average of all cores"
          />
          <MetricCard
            label="Memory"
            value={formatPercent(now.memory_percent)}
            percent={now.memory_percent}
            limit={THRESHOLDS.memory}
            detail={usedOf(now.memory_used_bytes, now.memory_total_bytes)}
          />
          <MetricCard
            label="Disk (largest)"
            value={formatPercent(now.disk_percent)}
            percent={now.disk_percent}
            limit={THRESHOLDS.disk}
            detail={usedOf(now.disk_used_bytes, now.disk_total_bytes)}
          />
          <MetricCard
            label="Network received"
            value={formatRate(now.network_receive_bytes_per_second)}
            detail={`Sent: ${formatRate(now.network_transmit_bytes_per_second)}`}
          />
          <MetricCard
            label="Uptime"
            value={formatUptime(now.uptime_seconds)}
            detail="Since the host last started"
          />
        </div>
      </section>

      <section aria-labelledby="history-heading">
        <div className="section-head">
          <h2 id="history-heading">History</h2>
          <div className="controls">
            <label>
              Time range{' '}
              <select value={range} onChange={(e) => setRange(e.target.value)}>
                {RANGES.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <input
                type="checkbox"
                checked={asTable}
                onChange={(e) => setAsTable(e.target.checked)}
              />{' '}
              Show as tables
            </label>
          </div>
        </div>
      {history.error && <ErrorNote error={history.error} />}
        {/* While a new range loads, the old charts stay visible but dimmed. */}
        <div className={history.loading ? 'grid charts loading' : 'grid charts'}>
          <HistoryChart
            title="CPU usage"
            points={points}
            series={[{ key: 'cpu_percent', name: 'CPU', color: 'var(--series-1)' }]}
            format={formatPercent}
            limit={THRESHOLDS.cpu}
            asTable={asTable}
          />
          <HistoryChart
            title="Memory usage"
            points={points}
            series={[{ key: 'memory_percent', name: 'Memory', color: 'var(--series-1)' }]}
            format={formatPercent}
            limit={THRESHOLDS.memory}
            asTable={asTable}
          />
          <HistoryChart
            title="Disk usage (largest disk)"
            points={points}
            series={[{ key: 'disk_percent', name: 'Disk', color: 'var(--series-1)' }]}
            format={formatPercent}
            limit={THRESHOLDS.disk}
            asTable={asTable}
          />
          <HistoryChart
            title="Network traffic"
            points={points}
            series={[
              {
                key: 'network_receive_bytes_per_second',
                name: 'Received',
                color: 'var(--series-1)',
              },
              { key: 'network_transmit_bytes_per_second', name: 'Sent', color: 'var(--series-2)' },
            ]}
            format={formatRate}
            asTable={asTable}
          />
        </div>
      </section>
    </>
  )
}
