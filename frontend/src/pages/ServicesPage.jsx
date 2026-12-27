import { useCallback, useState } from 'react'
import { editService, getService, getSla } from '../api.js'
import ApproverForm from '../components/ApproverForm.jsx'
import ErrorNote from '../components/ErrorNote.jsx'
import Loading from '../components/Loading.jsx'
import PageHeader from '../components/PageHeader.jsx'
import { formatDateTime } from '../format.js'
import { usePolling } from '../hooks/usePolling.js'

// Phase 9: the CMDB (one row per service) and its SLA. Every number here comes
// from GET /api/sla: uptime from Prometheus, fix times from the incidents table.
// The page calculates nothing itself. A service Prometheus does not scrape is
// "not measured", and time with no scrape at all is "no data", never uptime.

const REFRESH_MS = 30_000 // the backend caches the SLA table for 30 s anyway
const NONE = '\u2014'
const TYPES = ['host', 'application', 'monitoring', 'database', 'security', 'dashboard']

const statusClass = (s) => `badge badge-sla-${s.replaceAll(' ', '-').replace(',', '')}`

function minutes(seconds) {
  if (seconds == null) return NONE
  if (seconds < 3600) return `${(seconds / 60).toFixed(1)} min`
  return `${(seconds / 3600).toFixed(1)} h`
}

function Uptime({ u }) {
  if (u.uptime_percent == null) {
    const words = { 'not measured': 'not measured', unavailable: 'unavailable' }[u.status]
    return <span className="muted">{words ?? 'no data (nothing measured)'}</span>
  }
  return (
    <>
      <strong>{u.uptime_percent.toFixed(3)}%</strong>{' '}
      <span className="muted">of {u.measured_percent}% measured</span>{' '}
      <span className={statusClass(u.status)}>{u.status}</span>
    </>
  )
}

function FixTimes({ f }) {
  if (!f.total) return <span className="muted">no incidents</span>
  const c = f.counts
  return (
    <span>
      {c.met} met · {c.missed} missed
      {c['open, within target'] > 0 && ` · ${c['open, within target']} open`}
      {c['close to target'] > 0 && <strong> · {c['close to target']} close to target</strong>}
      {c['past target'] > 0 && <strong> · {c['past target']} past target</strong>}
    </span>
  )
}

export default function ServicesPage() {
  const [version, setVersion] = useState(0)
  const [selected, setSelected] = useState('demo-app')
  const [message, setMessage] = useState(null)
  const loadSla = useCallback((signal) => getSla(signal), [version])
  const loadService = useCallback((signal) => getService(selected, signal), [selected, version])
  const sla = usePolling(loadSla, REFRESH_MS)
  const detail = usePolling(loadService, REFRESH_MS)
  const data = sla.data

  function saved(text) {
    setMessage(text)
    setVersion((v) => v + 1)
  }

  return (
    <>
      <PageHeader
        title="Services &amp; SLA"
        description="The CMDB: every service of this project, who owns it, what it depends on and what it promises."
      />
      <p className="subtitle page-intro">
        Uptime is measured only for services Prometheus scrapes. Time when this computer or
        Prometheus was off is <em>no data</em>: it is neither up nor down, and the share of the
        period that was measured is always shown.
      </p>

      {sla.error && <ErrorNote error={sla.error} />}
      <Loading of={sla} what="the service levels" />
      {data?.prometheus_error && (
        <p className="note note-warning" role="status">
          <strong>Uptime unavailable right now:</strong> {data.prometheus_error} Fix times and
          targets below still come from the database.
        </p>
      )}
      {data?.seed_error && (
        <p className="note note-error" role="alert">
          <strong>backend/services.yml was refused:</strong> {data.seed_error} The services already
          in the database are shown; nothing was added from the file.
        </p>
      )}
      {message && <p className="note" role="status">{message}</p>}

      {data && (
        <section aria-labelledby="sla-heading">
          <h2 id="sla-heading">Service levels</h2>
          <p className="subtitle">
            Status is judged on the last 7 days: uptime against its target (at risk from{' '}
            {data.rules.at_risk_percent}% of the allowed downtime used; not enough data under{' '}
            {data.rules.min_measured_percent}% measured), and fix time = resolved minus opened
            against the target for the incident&apos;s severity. Click a service for details.
          </p>
          <div className="table-scroll table-data">
            <table>
              <thead>
                <tr>
                  <th>Service</th><th>Importance</th><th>Status</th><th>Uptime 24 h</th>
                  <th>Uptime 7 days</th><th className="num">Uptime target</th>
                  <th>Fix times (7 days and open)</th>
                </tr>
              </thead>
              <tbody>
                {data.services.map((s) => (
                  <tr key={s.name} className={s.name === selected ? 'row-selected' : undefined}>
                    <td>
                      <button className="link-button" onClick={() => setSelected(s.name)}>
                        {s.name}
                      </button>
                    </td>
                    <td><span className={`badge badge-importance-${s.importance}`}>{s.importance}</span></td>
                    <td>
                      <span className={statusClass(s.status)}>{s.status}</span>
                      <div className="muted small">{s.status_basis}</div>
                    </td>
                    <td><Uptime u={s.uptime['24h']} /></td>
                    <td><Uptime u={s.uptime['7d']} /></td>
                    <td className="num">{s.uptime_target_percent}%</td>
                    <td><FixTimes f={s.fix_times} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted small">
            Measured {formatDateTime(data.windows['7d'].start)} to {formatDateTime(data.windows['7d'].end)}{' '}
            in {data.rules.slot_seconds}-second slots (Prometheus scrapes every{' '}
            {data.rules.scrape_interval_seconds} s). Generated {formatDateTime(data.generated_at)}.
          </p>
        </section>
      )}

      {data && (
        <section aria-labelledby="deps-heading">
          <h2 id="deps-heading">Dependencies</h2>
          <ul className="dependency-list">
            {data.services.map((s) => (
              <li key={s.name}>
                <strong>{s.name}</strong>{' '}
                {s.depends_on.length ? <>depends on {s.depends_on.join(', ')}</>
                  : <span className="muted">depends on nothing listed</span>}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section aria-labelledby="service-heading">
        <h2 id="service-heading">Service: {selected}</h2>
        {detail.error && <ErrorNote error={detail.error} />}
        <Loading of={detail} what="the service" />
        {detail.data && data && (
          <ServiceDetail key={`${selected}-${version}`} service={detail.data.service}
            row={data.services.find((s) => s.name === selected)}
            allNames={data.services.map((s) => s.name)} onSaved={saved} />
        )}
      </section>
    </>
  )
}

function ServiceDetail({ service, row, allNames, onSaved }) {
  const [editing, setEditing] = useState(false)
  return (
    <article className="card">
      <dl className="proposal-facts">
        <dt>Maps to</dt><dd>{service.maps_to || NONE}</dd>
        <dt>Type</dt><dd>{service.type}</dd>
        <dt>Owner</dt><dd>{service.owner}</dd>
        <dt>Importance</dt><dd>{service.importance}</dd>
        <dt>Depends on</dt><dd>{service.depends_on.join(', ') || 'nothing listed'}</dd>
        <dt>Needed by</dt><dd>{service.dependents.join(', ') || 'nothing listed'}</dd>
        <dt>Uptime target</dt><dd>{service.uptime_target_percent}%</dd>
        <dt>Fix-time targets</dt>
        <dd>critical {service.fix_target_critical_minutes} min · warning {service.fix_target_warning_minutes} min</dd>
        <dt>How uptime is measured</dt>
        <dd>{row?.measured_by ?? 'Not measured: Prometheus does not scrape this service.'}</dd>
        <dt>Notes</dt><dd>{service.notes || NONE}</dd>
        <dt>Last edited</dt>
        <dd>{service.updated_at ? `${formatDateTime(service.updated_at)} by ${service.updated_by}`
          : 'never (as read from services.yml)'}</dd>
      </dl>

      {row?.fix_times.incidents.length > 0 && (
        <>
          <h3>Incidents on this service</h3>
          <div className="table-scroll table-data">
            <table>
              <thead>
                <tr><th>ID</th><th>Metric</th><th>Severity</th><th>Opened</th>
                  <th className="num">Fix time / open for</th><th className="num">Target</th><th>Result</th></tr>
              </thead>
              <tbody>
                {row.fix_times.incidents.map((i) => (
                  <tr key={i.id}>
                    <td>{i.id}</td>
                    <td>{i.metric}{i.target ? ` (${i.target})` : ''}</td>
                    <td><span className={`badge badge-${i.severity}`}>{i.severity}</span></td>
                    <td>{formatDateTime(i.opened_at)}</td>
                    <td className="num">{minutes(i.fix_seconds ?? i.open_seconds)}</td>
                    <td className="num">{i.target_minutes} min</td>
                    <td><span className={statusClass(i.result)}>{i.result}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {editing ? (
        <EditForm service={service} allNames={allNames} onCancel={() => setEditing(false)}
          onSaved={(text) => { setEditing(false); onSaved(text) }} />
      ) : (
        <div className="confirm-buttons">
          <button className="primary" onClick={() => setEditing(true)}>Edit {service.name}</button>
        </div>
      )}

      {service.edits.length > 0 && (
        <>
          <h3>Edit history</h3>
          <ul className="human-list">
            {service.edits.map((e) => (
              <li key={e.id}>{formatDateTime(e.created_at)}: {e.message}</li>
            ))}
          </ul>
        </>
      )}
    </article>
  )
}

// The fields first; then the existing approver form (name, token, note) to save.
function EditForm({ service, allNames, onCancel, onSaved }) {
  const [form, setForm] = useState({
    owner: service.owner, importance: service.importance, type: service.type,
    maps_to: service.maps_to, notes: service.notes, depends_on: service.depends_on,
    uptime_target_percent: String(service.uptime_target_percent),
    fix_target_critical_minutes: String(service.fix_target_critical_minutes),
    fix_target_warning_minutes: String(service.fix_target_warning_minutes),
  })
  const [confirming, setConfirming] = useState(false)
  const set = (field) => (e) => setForm({ ...form, [field]: e.target.value })
  const toggle = (name) => setForm({
    ...form,
    depends_on: form.depends_on.includes(name)
      ? form.depends_on.filter((d) => d !== name) : [...form.depends_on, name],
  })

  // Only what changed is sent. Numbers are sent as numbers; the backend checks them.
  const typed = {
    ...form,
    uptime_target_percent: Number(form.uptime_target_percent),
    fix_target_critical_minutes: Number(form.fix_target_critical_minutes),
    fix_target_warning_minutes: Number(form.fix_target_warning_minutes),
  }
  const changed = Object.fromEntries(Object.entries(typed).filter(([k, v]) =>
    JSON.stringify(v) !== JSON.stringify(service[k])))

  return (
    <div className="service-edit">
      <fieldset className="confirm" disabled={confirming}>
        <legend>Edit {service.name}</legend>
        <label>Owner<input value={form.owner} onChange={set('owner')} maxLength={64} /></label>
        <label>Importance
          <select value={form.importance} onChange={set('importance')}>
            {['low', 'medium', 'high'].map((i) => <option key={i}>{i}</option>)}
          </select>
        </label>
        <label>Type
          <select value={form.type} onChange={set('type')}>
            {TYPES.map((t) => <option key={t}>{t}</option>)}
          </select>
        </label>
        <label>Maps to<input value={form.maps_to} onChange={set('maps_to')} maxLength={500} /></label>
        <label>Uptime target (%)
          <input type="number" step="0.01" min="0.01" max="100" value={form.uptime_target_percent}
            onChange={set('uptime_target_percent')} />
        </label>
        <label>Fix-time target, critical (minutes)
          <input type="number" step="1" min="1" value={form.fix_target_critical_minutes}
            onChange={set('fix_target_critical_minutes')} />
        </label>
        <label>Fix-time target, warning (minutes)
          <input type="number" step="1" min="1" value={form.fix_target_warning_minutes}
            onChange={set('fix_target_warning_minutes')} />
        </label>
        <div className="depends-on">
          <span>Depends on</span>
          {allNames.filter((n) => n !== service.name).map((n) => (
            <label key={n} className="inline-check">
              <input type="checkbox" checked={form.depends_on.includes(n)} onChange={() => toggle(n)} />
              {n}
            </label>
          ))}
        </div>
        <label>Notes<input value={form.notes} onChange={set('notes')} maxLength={2000} /></label>
        {!confirming && (
          <div className="confirm-buttons">
            <button type="button" className="primary" disabled={!Object.keys(changed).length}
              onClick={() => setConfirming(true)}>
              Save changes{Object.keys(changed).length ? ` (${Object.keys(changed).join(', ')})` : ''}
            </button>
            <button type="button" onClick={onCancel}>Cancel</button>
          </div>
        )}
      </fieldset>
      {confirming && (
        <ApproverForm
          question={`Save the changes to ${service.name} (${Object.keys(changed).join(', ')})? The edit is recorded with your name.`}
          submitLabel="Yes, save" noteLabel="Why (optional)"
          onCancel={() => setConfirming(false)}
          onSubmit={async ({ name, token, note }) => {
            const reply = await editService(service.name, { editor: name, note, token, fields: changed })
            onSaved(reply.message)
          }} />
      )}
    </div>
  )
}
