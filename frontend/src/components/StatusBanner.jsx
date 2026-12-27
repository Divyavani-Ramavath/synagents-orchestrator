// Shows whether each link of the chain works:
// dashboard -> backend -> Prometheus -> Node Exporter, and backend -> database

// Finds the first broken link, because everything after it fails as well.
function describe({ data, error }) {
  if (error) return { level: 'critical', title: error.message, hint: error.hint }
  if (!data) return { level: 'neutral', title: 'Checking services\u2026' }
  if (data.prometheus.status !== 'up') {
    return { level: 'critical', title: data.prometheus.message, hint: data.prometheus.hint }
  }
  if (data.node_exporter.status !== 'up') {
    return { level: 'warning', title: data.node_exporter.message, hint: data.node_exporter.hint }
  }
  if (data.database?.status !== 'up') {
    return { level: 'warning', title: data.database?.message, hint: data.database?.hint }
  }
  return { level: 'good', title: 'All services are running.' }
}

const ICONS = { up: '\u2713', down: '\u2715' }

// The four badges in the page header, with one line of summary under them.
export function ServiceBadges({ health }) {
  const { level, title } = describe(health)
  const services = [
    ['Backend', health.error ? 'down' : health.data?.backend.status],
    ['Prometheus', health.data?.prometheus.status],
    ['Node Exporter', health.data?.node_exporter.status],
    ['Database', health.data?.database?.status],
  ]
  return (
    <div>
      <ul className="services" aria-label="Live status">
        {services.map(([name, status = 'unknown']) => (
          <li key={name} className={`service service-${status}`}>
            <span aria-hidden="true">{ICONS[status] ?? '?'}</span> {name}: {status}
          </li>
        ))}
      </ul>
      {(level === 'good' || level === 'neutral') && <p className="service-summary">{title}</p>}
    </div>
  )
}

// The message under the header when something is wrong: what, and what to do.
export default function StatusBanner({ health }) {
  const { level, title, hint } = describe(health)
  const problem = level === 'warning' || level === 'critical'
  return (
    <div role="status">
      {problem && (
        <div className={`banner banner-${level}`}>
          <span className="banner-icon" aria-hidden="true">
            {level === 'critical' ? '\u2715' : '!'}
          </span>
          <div>
            <strong>{title}</strong>
            {hint && <p>{hint}</p>}
          </div>
        </div>
      )}
    </div>
  )
}
