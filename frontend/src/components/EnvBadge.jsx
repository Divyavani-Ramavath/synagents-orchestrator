// Phase 13: which environment a row is in, and whether it is REAL or SIMULATED.
// "local" is this computer (REAL). aws-sim and azure-sim are SIMULATED clouds:
// containers on this computer; only the cloud is simulated.

export const isSimulated = (name) => name != null && name !== 'local'

export default function EnvBadge({ name, simulated }) {
  if (!name) return <span className="muted">{'\u2014'}</span>
  const sim = simulated ?? isSimulated(name)
  return (
    <span className={`badge ${sim ? 'badge-env-simulated' : 'badge-env-real'}`}
      title={sim ? 'SIMULATED cloud: a container on this computer' : 'REAL: this computer'}>
      {name} · {sim ? 'SIMULATED' : 'REAL'}
    </span>
  )
}

// A filter over rows that carry "environment": the choices come from the rows.
export function EnvFilter({ rows, value, onChange, id }) {
  const names = [...new Set(rows.map((r) => r.environment).filter(Boolean))].sort()
  return (
    <label className="env-filter" htmlFor={id}>
      Environment{' '}
      <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">All</option>
        {names.map((n) => (
          <option key={n} value={n}>{n}{isSimulated(n) ? ' (SIMULATED)' : ' (REAL)'}</option>
        ))}
      </select>
    </label>
  )
}

export const byEnvironment = (rows, value) =>
  value ? rows.filter((r) => r.environment === value) : rows
