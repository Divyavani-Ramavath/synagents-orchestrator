// Text for the early-warning track record. A ratio the backend could not
// measure (nothing to divide by) is shown as "Not measured", never 0% or 100%.

export const NOT_MEASURED = 'Not measured'

export function ratioText(value, top, bottom) {
  if (value === null || value === undefined) return NOT_MEASURED
  return `${Math.round(value * 100)}% (${top} of ${bottom})`
}

export function durationText(seconds) {
  if (seconds === null || seconds === undefined) return NOT_MEASURED
  const s = Math.round(seconds)
  if (s < 60) return `${s} s`
  const m = Math.floor(s / 60)
  const rest = s % 60
  if (m < 60) return rest ? `${m} min ${rest} s` : `${m} min`
  return `${Math.floor(m / 60)} h ${m % 60} min`
}

// The rows of one summary (host or containers), ready to print.
export function summaryRows(s) {
  const judged = s.correct + s.false_alarm
  const incidents = s.incidents_warned + s.incidents_missed
  return {
    precision: ratioText(s.precision, s.correct, judged),
    recall: ratioText(s.recall, s.incidents_warned, incidents),
    median: durationText(s.median_warning_seconds),
  }
}
