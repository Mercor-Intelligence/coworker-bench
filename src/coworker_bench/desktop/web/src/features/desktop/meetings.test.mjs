import test from 'node:test'
import assert from 'node:assert/strict'
import { minutesUntil, nextMeeting, timedEvents } from './meetings.js'

const EVENTS = [
  { id: 'a', summary: 'Halvorsen status call', start: { dateTime: '2026-10-09T15:00:00-05:00' } },
  { id: 'b', summary: '1:1 with Sierra', start: { dateTime: '2026-10-09T11:00:00-05:00' } },
  { id: 'c', summary: 'Offsite', start: { date: '2026-10-09' } },
  { id: 'd', summary: 'Monday review', start: { dateTime: '2026-10-12T10:00:00-05:00' } },
]

test('the next meeting is the earliest timed one still to come today', () => {
  const next = nextMeeting(timedEvents(EVENTS), '2026-10-09T13:14:00-05:00', '2026-10-09T17:30:00-05:00')
  assert.equal(next.id, 'a')
  assert.equal(minutesUntil('2026-10-09T13:14:00-05:00', next.start), 106)
})

test('an event without an offset is office wall time', () => {
  const [m] = timedEvents([{ id: 'e', summary: 'Made on the desktop', start: { dateTime: '2026-10-09T11:45:00' } }], '-05:00')
  assert.equal(m.start, '2026-10-09T11:45:00-05:00')
  assert.equal(nextMeeting([m], '2026-10-09T11:40:00-05:00', '2026-10-09T17:30:00-05:00').id, 'e')
})

test('no meeting after the day ends', () => {
  assert.equal(nextMeeting(timedEvents(EVENTS), '2026-10-09T15:30:00-05:00', '2026-10-09T17:30:00-05:00'), null)
})
