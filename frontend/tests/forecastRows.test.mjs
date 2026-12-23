// Run with:  npm.cmd test   (Node's built-in test runner, no extra packages)
import assert from 'node:assert/strict'
import test from 'node:test'
import { buildRows, clampPercent } from '../src/forecastRows.js'

const history = [
  { timestamp: '2026-12-23T05:00:00Z', cpu: 30 },
  { timestamp: '2026-12-23T05:01:00Z', cpu: 20 },
]

test('a falling trend is never projected below 0% (Phase 7 bug)', () => {
  // Real case from the running stack: CPU falling 0.27% per minute from ~5%.
  const { rows } = buildRows(history, { slope_per_minute: -0.27, fitted_value: 5 }, 'cpu', 60)
  const projected = rows.filter((r) => r.actual === null).map((r) => r.forecast)
  assert.ok(projected.length > 0)
  assert.ok(projected.every((v) => v >= 0), `got ${projected}`)
  assert.equal(projected.at(-1), 0)
})

test('a rising trend is never projected above 100%', () => {
  const { rows } = buildRows(history, { slope_per_minute: 5, fitted_value: 95 }, 'cpu', 30)
  assert.ok(rows.every((r) => r.forecast === null || r.forecast <= 100))
})

test('the projection joins the last measured point', () => {
  const { rows, now } = buildRows(history, { slope_per_minute: 0.1, fitted_value: -0.5 }, 'cpu', 30)
  const last = rows.find((r) => r.time === now)
  assert.equal(last.actual, 20)
  assert.equal(last.forecast, 0) // a fitted value just below 0 is shown as 0
})

test('measured values are shown as they are, never clamped or changed', () => {
  const { rows } = buildRows(history, null, 'cpu', 30)
  assert.deepEqual(rows.map((r) => r.actual), [30, 20])
  assert.ok(rows.every((r) => r.forecast === null)) // no trend: no invented line
})

test('clampPercent', () => {
  assert.equal(clampPercent(-3), 0)
  assert.equal(clampPercent(42.5), 42.5)
  assert.equal(clampPercent(140), 100)
})
