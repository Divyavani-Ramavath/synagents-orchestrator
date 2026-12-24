// One metric's risk, 0-100, as a labelled bar.
//
// The level is a STATUS, so it is shown as a word and an icon as well as a
// colour: colour alone would be unreadable for anyone who cannot distinguish
// these hues, and invisible in print.
//
// A metric that could not be scored shows "not scored", never a 0. A 0 would
// read as "no risk", when the truth is "we do not know yet".

const ICONS = { normal: '\u2713', warning: '!', critical: '\u2715' }

const LEVEL_WORDS = { normal: 'Normal', warning: 'Elevated', critical: 'High' }

export default function RiskGauge({ result, unit = '%' }) {
  const { metric, target, risk, level, scored, value, reason } = result
  const name = target
    ? `Container CPU: ${target}`
    : metric.charAt(0).toUpperCase() + metric.slice(1)

  return (
    <article className={`card gauge gauge-${scored ? level : 'unscored'}`}>
      <div className="gauge-head">
        <h3>{name}</h3>
        {scored ? (
          <span className={`badge badge-${level}`}>
            <span aria-hidden="true">{ICONS[level]}</span> {LEVEL_WORDS[level]}
          </span>
        ) : (
          <span className="badge badge-unscored">not scored</span>
        )}
      </div>

      <p className="card-value">
        {scored ? (
          <>
            {risk.toFixed(0)}
            <span className="gauge-of">/100</span>
          </>
        ) : (
          '\u2014'
        )}
      </p>

      {/* The bar repeats the number for quick scanning; the number above is
          the accessible value, so the bar itself is decorative. */}
      <div className="meter" aria-hidden="true">
        <div
          className={`meter-fill risk-${scored ? level : 'unscored'}`}
          style={{ width: `${scored ? Math.min(Math.max(risk, 0), 100) : 0}%` }}
        />
      </div>

      <p className="card-detail">
        {value == null ? 'No reading' : `Now: ${formatValue(metric, value, unit)}`}
      </p>
      <p className="gauge-reason">{reason}</p>
    </article>
  )
}

// Network is in bytes per second and load is a plain number; the rest are percentages.
function formatValue(metric, value, unit) {
  if (metric === 'network') {
    return value >= 1000 ? `${(value / 1000).toFixed(1)} kB/s` : `${value.toFixed(0)} B/s`
  }
  if (metric === 'load') return value.toFixed(2)
  return `${value.toFixed(1)}${unit}`
}
