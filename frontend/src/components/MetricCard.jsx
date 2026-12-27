// One live number. `percent` and `limit` are optional and add a usage bar.
export default function MetricCard({ label, value, detail, percent, limit }) {
  const overLimit = percent != null && percent > limit

  return (
    <article className="card metric-card">
      <h3>{label}</h3>
      <p className="card-value">{value}</p>
      {limit != null && (
        <div className="meter" aria-hidden="true">
          <div
            className={overLimit ? 'meter-fill over' : 'meter-fill'}
            style={{ width: `${Math.min(percent ?? 0, 100)}%` }}
          />
        </div>
      )}
      <p className="card-detail">{detail}</p>
      {overLimit && <p className="card-alert">! Above the {limit}% alert limit</p>}
    </article>
  )
}
