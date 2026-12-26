import { test } from 'node:test'
import assert from 'node:assert/strict'

import { durationText, ratioText, summaryRows } from '../src/trackRecord.js'

test('nothing to divide by is "Not measured", never 0% or 100%', () => {
  assert.equal(ratioText(null, 0, 0), 'Not measured')
  assert.equal(ratioText(undefined, 0, 0), 'Not measured')
  assert.equal(durationText(null), 'Not measured')
})

test('a real zero stays a real zero, with its counts', () => {
  assert.equal(ratioText(0, 0, 4), '0% (0 of 4)')
  assert.equal(ratioText(1, 3, 3), '100% (3 of 3)')
})

test('durations read naturally', () => {
  assert.equal(durationText(42), '42 s')
  assert.equal(durationText(131), '2 min 11 s')
  assert.equal(durationText(600), '10 min')
  assert.equal(durationText(3900), '1 h 5 min')
})

test('summary rows use the right denominators', () => {
  const rows = summaryRows({
    correct: 2, false_alarm: 6, incidents_warned: 2, incidents_missed: 8,
    precision: 0.25, recall: 0.2, median_warning_seconds: null,
  })
  assert.equal(rows.precision, '25% (2 of 8)')
  assert.equal(rows.recall, '20% (2 of 10)')
  assert.equal(rows.median, 'Not measured')
})
