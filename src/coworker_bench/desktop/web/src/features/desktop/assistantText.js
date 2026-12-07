// How the assistant's tool calls read to the person. Tool names are `<app>_server_<verb>_<noun>`
// (the calendar is one tool whose request.action says what it does); the label is the app and the deed.
const APP = { mail_server: 'Mail', chat_server: 'Chat', calendar_server: 'Calendar', filesystem_server: 'Files', files_server: 'Files' }

export function toolLabel(tool, args) {
  if (tool === 'calendar_server_calendar') return `Calendar · ${args?.request?.action || 'use'}`
  const m = String(tool || '').match(/^([a-z]+_server)_(.+)$/)
  if (!m) return String(tool || '').replace(/_/g, ' ')
  return `${APP[m[1]] || m[1].replace('_server', '')} · ${m[2].replace(/_/g, ' ')}`
}

const MAX_VALUE = 600

/** The call's arguments as [name, text] rows. A tool whose schema wraps everything in one object (`input`,
 * `request`) shows that object's fields, not one JSON blob. Text is cut at `max` characters: the default
 * for a finished call's row; an approval card passes Infinity, since a body approved half-read is not approved. */
export function argRows(args, max = MAX_VALUE) {
  const entries = Object.entries(args || {})
  const wrapped = entries.length === 1 && entries[0][1] && typeof entries[0][1] === 'object' && !Array.isArray(entries[0][1])
  const rows = []
  for (const [key, value] of (wrapped ? Object.entries(entries[0][1]) : entries)) {
    if (value === undefined || value === null || value === '') continue
    const text = typeof value === 'string' ? value : JSON.stringify(value, null, 1)
    rows.push([key, text.length > max ? `${text.slice(0, max)}…` : text])
  }
  return rows
}

export const isBusy = (state) => state?.status === 'thinking' || state?.status === 'awaiting'

/** Transcript rows with one row per step id, the last written: a held call is recorded when held and again when decided. */
export function latestById(rows) {
  const seen = new Map()
  const out = []
  for (const row of rows || []) {
    if (!row.id) { out.push(row); continue }
    if (seen.has(row.id)) out[seen.get(row.id)] = row
    else { seen.set(row.id, out.length); out.push(row) }
  }
  return out
}
