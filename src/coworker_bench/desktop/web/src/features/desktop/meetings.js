const HAS_OFFSET = /(Z|[+-]\d{2}:?\d{2})$/

/** An event created on the desktop comes back from the calendar tool without an offset: it is office wall time. */
export const atOffice = (iso, offset = 'Z') => (!iso || HAS_OFFSET.test(iso) ? iso : `${iso}${offset}`)

/** The calendar tool's `list` events that start at a set time, as {id, summary, start}. */
export const timedEvents = (events, offset = 'Z') => (events || [])
  .filter((ev) => ev.start?.dateTime)
  .map((ev) => ({ id: ev.id, summary: ev.summary || '(no title)', start: atOffice(ev.start.dateTime, offset) }))

/** The first event starting after `nowIso` and before `endIso`, or null. */
export function nextMeeting(meetings, nowIso, endIso) {
  const now = Date.parse(nowIso)
  const end = Date.parse(endIso)
  if (Number.isNaN(now)) return null
  return meetings
    .filter((m) => Date.parse(m.start) > now && (Number.isNaN(end) || Date.parse(m.start) < end))
    .sort((a, b) => Date.parse(a.start) - Date.parse(b.start))[0] || null
}

/** Whole minutes from `nowIso` until `startIso`, at least one. */
export const minutesUntil = (nowIso, startIso) => Math.max(1, Math.ceil((Date.parse(startIso) - Date.parse(nowIso)) / 60000))
