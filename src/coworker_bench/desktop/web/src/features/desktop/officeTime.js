// The world clock reports instants with the office's UTC offset (`…T08:30:00-05:00`). Every time
// shown on the desktop is wall time at that offset, so a 20:00 UTC event reads as the 3:00 p.m. call.

/** The offset an ISO instant carries, as `-05:00`, or `Z` when it carries none. */
export const officeOffset = (iso) => (String(iso || '').match(/([+-]\d{2}:\d{2}|Z)$/) || [])[1] || 'Z'

const offsetMinutes = (offset) => (offset === 'Z' ? 0 : (offset[0] === '-' ? -1 : 1) * (+offset.slice(1, 3) * 60 + +offset.slice(4, 6)))

/** Epoch milliseconds as wall time at `offset`: {day: 'YYYY-MM-DD', time: 'HH:MM'}, or null. */
export function wallTime(ms, offset) {
  if (Number.isNaN(ms)) return null
  const d = new Date(ms + offsetMinutes(offset) * 60000).toISOString()
  return { day: d.slice(0, 10), time: d.slice(11, 16) }
}

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

/** A chat `created_date` ("Monday, October 05, 2026 at 09:05:00 PM UTC") as office wall time: "Mon Oct 5, 16:05". */
export function chatTime(created, offset) {
  const m = String(created || '').match(/^\w+, (\w+) (\d{1,2}), (\d{4}) at (\d{1,2}):(\d{2}):\d{2} (AM|PM) UTC([+-]\d{2}:\d{2})?$/)
  const month = m ? MONTHS.indexOf(m[1]) : -1
  if (month < 0) return created
  const hour = (+m[4] % 12) + (m[6] === 'PM' ? 12 : 0)
  const ms = Date.UTC(+m[3], month, +m[2], hour, +m[5]) - (m[7] ? offsetMinutes(m[7]) : 0) * 60000
  const wall = wallTime(ms, offset)
  const day = new Date(`${wall.day}T00:00:00Z`)
  return `${day.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC' })}, ${wall.time}`
}

// Mirrors RUNNING_PACE in desktop/session.py: the text that says how fast the day runs.
export const RUNNING_PACE = 8
