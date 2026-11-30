// A service log line: `2026-10-14 06:01:56 -0500 WARN booking-api POST /v2/bookings club=GLE status=409 "class is full"`.
const LINE = /^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(?: ([+-]\d{4}|Z))? ([A-Z]+) (\S+) ?(.*)$/
const METHOD = /^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) (\S+) ?/
const FIELD = /(\w+)=("(?:[^"\\]|\\.)*"|\S+)/g

/** Parses log text into rows. A line that does not match the shape becomes {raw}. */
export function parseLog(text) {
  return text.split(/\r?\n/).filter((l) => l.trim()).map((line) => {
    const m = line.match(LINE)
    if (!m) return { raw: line }
    let [, date, time, , level, service, rest] = m
    let request = ''
    const req = rest.match(METHOD)
    if (req) { request = `${req[1]} ${req[2]}`; rest = rest.slice(req[0].length) }
    const quoted = rest.match(/"((?:[^"\\]|\\.)*)"\s*$/)
    const fields = {}
    for (const [, key, value] of (quoted ? rest.slice(0, quoted.index) : rest).matchAll(FIELD)) fields[key] = value.replace(/^"|"$/g, '')
    return { date, time, level, service, request, fields, message: quoted ? quoted[1] : '' }
  })
}

/** The field names across rows, in the order they first appear. */
export const fieldNames = (rows) => [...new Set(rows.flatMap((r) => Object.keys(r.fields || {})))]

/** True when most lines parse, so the file is worth showing as a table. */
export const looksLikeLog = (rows) => rows.length > 0 && rows.filter((r) => !r.raw).length / rows.length >= 0.8
