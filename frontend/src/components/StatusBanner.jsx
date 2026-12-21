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

const ICONS = { good: '\u2713', warning: '!', critical: '\u2715', neutral: '\u2026' }

export default function StatusBanner({ health }) {
  const { level, title, hint } = describe(health)
  const services = [
    ['Backend', health.error ? 'down' : health.data?.backend.status],
    ['Prometheus', health.data?.prometheus.status],
    ['Node Exporter', health.data?.node_exporter.status],
    ['Database', health.data?.database?.status],
  ]

  return (
    <section className={`banner banner-${level}`} role="status">
      <span className="banner-icon" aria-hidden="true">
        {ICONS[level]}
      </span>
      <div className="banner-text">
        <strong>{title}</strong>
        {hint && <p>{hint}</p>}
      </div>
      <ul className="services">
        {services.map(([name, status = 'unknown']) => (
          <li key={name}>
            <span className={`dot dot-${status}`} aria-hidden="true" />
            {name}: {status}
          </li>
        ))}
      </ul>
    </section>
  )
}
