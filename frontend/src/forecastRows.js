// The rows of a forecast chart: measured points, then the projected ones.
// Kept apart from the chart component (no React, no recharts) so that it can
// be tested with plain Node: see tests/forecastRows.test.mjs.

// A percentage is between 0 and 100. A straight line keeps going, so a falling
// trend would be drawn below 0% (found in Phase 7: the CPU chart's axis then
// stretched to "-0.000002%" and its labels were cut off). The projection is
// stopped at the edges instead: "it falls to 0%" is all the line can say.
export const clampPercent = (value) => Math.min(100, Math.max(0, value))

// How far past "now" to draw the dotted line.
export const DEFAULT_HORIZON_MINUTES = 30
const FORECAST_STEPS = 12

/**
 * Builds the chart rows: measured points, then projected ones.
 *
 * `history` are the stored snapshots; `trend` is the fitted line from the
 * backend (slope per minute and where the line sits now).
 */
export function buildRows(history, trend, metricKey, horizonMinutes) {
  const measured = history
    .map((point) => ({
      time: new Date(point.timestamp).getTime(),
      actual: point[metricKey],
      forecast: null,
    }))
    .filter((row) => Number.isFinite(row.time))

  if (!measured.length) return { rows: [], now: null }
  const now = measured[measured.length - 1].time

  // No usable line: show the measurements alone rather than inventing a trend.
  if (!trend || trend.slope_per_minute == null || trend.fitted_value == null) {
    return { rows: measured, now }
  }

  // The projection starts at the last measured moment, so the dotted line
  // joins the solid one instead of floating away from it.
  measured[measured.length - 1].forecast = clampPercent(trend.fitted_value)

  const minutes = horizonMinutes ?? DEFAULT_HORIZON_MINUTES
  const step = minutes / FORECAST_STEPS
  const projected = Array.from({ length: FORECAST_STEPS }, (_, i) => {
    const ahead = step * (i + 1)
    return {
      time: now + ahead * 60_000,
      actual: null,
      forecast: clampPercent(trend.fitted_value + trend.slope_per_minute * ahead),
    }
  })

  return { rows: [...measured, ...projected], now }
}
