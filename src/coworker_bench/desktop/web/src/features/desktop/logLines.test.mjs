import { test } from 'node:test'
import assert from 'node:assert/strict'
import { fieldNames, looksLikeLog, parseLog } from './logLines.js'

const LOG = `2026-10-14 06:01:56 -0500 WARN booking-api POST /v2/bookings club=GLE class=GLE-0900-BOXFIT member=M1408176 status=409 code=CLASS_FULL "class is full"
2026-10-14 06:17:29 -0500 ERROR booking-api GET /v2/classes club=ASH status=404 code=CLASS_NOT_IN_LIST "class ASH-2030 not found in class list"
not a log line`

test('a log line splits into time, level, request, fields and message', () => {
  const [first, second, third] = parseLog(LOG)
  assert.deepEqual(first, { date: '2026-10-14', time: '06:01:56', level: 'WARN', service: 'booking-api', request: 'POST /v2/bookings',
    fields: { club: 'GLE', class: 'GLE-0900-BOXFIT', member: 'M1408176', status: '409', code: 'CLASS_FULL' }, message: 'class is full' })
  assert.equal(second.level, 'ERROR')
  assert.equal(second.message, 'class ASH-2030 not found in class list')
  assert.deepEqual(third, { raw: 'not a log line' })
})

test('fields keep their first-seen order, and a mostly-parsed file counts as a log', () => {
  const rows = parseLog(LOG)
  assert.deepEqual(fieldNames(rows), ['club', 'class', 'member', 'status', 'code'])
  assert.equal(looksLikeLog(rows), false)   // 2 of 3 parse
  assert.equal(looksLikeLog(rows.slice(0, 2)), true)
})
