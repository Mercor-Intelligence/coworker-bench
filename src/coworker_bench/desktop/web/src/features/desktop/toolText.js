// The agent's tools answer in prose. These parsers only reshape that text and never add a fact; an
// unrecognised format returns null and the caller shows the raw text.

const b64ToBytes = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0))
const qToBytes = (s) => {
  const text = s.replace(/_/g, ' ')
  const out = []
  for (let i = 0; i < text.length; i++) {
    if (text[i] === '=' && /^[0-9A-Fa-f]{2}$/.test(text.slice(i + 1, i + 3))) {
      out.push(parseInt(text.slice(i + 1, i + 3), 16)); i += 2
    } else out.push(text.charCodeAt(i))
  }
  return Uint8Array.from(out)
}

/** RFC 2047 encoded words (`=?utf-8?b?4oCU?=`) → text. The mail server leaves them in subjects. */
export function decodeWords(value) {
  if (!value) return value
  return value
    .replace(/\?=\s+=\?/g, '?==?')
    .replace(/=\?([^?]+)\?([bBqQ])\?([^?]*)\?=/g, (whole, charset, enc, data) => {
      try {
        const bytes = enc.toLowerCase() === 'b' ? b64ToBytes(data) : qToBytes(data)
        return new TextDecoder(charset.toLowerCase()).decode(bytes)
      } catch {
        return whole
      }
    })
}

const HEADER = /^([A-Za-z][A-Za-z -]*):\s?(.*)$/

function headers(lines) {
  const out = {}
  for (const line of lines) {
    const m = line.match(HEADER)
    if (m) out[m[1].trim().toLowerCase()] = decodeWords(m[2].trim())
  }
  return out
}

/** `list_mails` / `search_mail` text → [{id, from, to, subject, timestamp, thread}], or null. */
export function parseMailList(text) {
  if (typeof text !== 'string') return null
  if (/^Found 0 email|No emails? found/i.test(text.trim())) return []
  const blocks = text.split(/\n(?=\d+\. Mail ID:)/).filter((b) => /^\d+\. Mail ID:/.test(b.trim()))
  if (!blocks.length) return null
  return blocks.map((block) => {
    const h = headers(block.trim().replace(/^\d+\.\s*/, '').split('\n'))
    return {
      id: h['mail id'], from: h.from, subject: h.subject, timestamp: h.timestamp, thread: h.thread,
      to: (h.to || '').replace(/\s*\(\d+ recipient\(s\)\)$/, ''),
    }
  })
}

/** `read_mail` text → {id, from, to, cc, subject, timestamp, attachments, body}, or null. */
export function parseMail(text) {
  if (typeof text !== 'string') return null
  const at = text.search(/^Body:\s*$/m)
  if (at < 0) return null
  const h = headers(text.slice(0, at).split('\n'))
  if (!h['mail id']) return null
  return {
    id: h['mail id'], from: h.from, to: h.to, cc: h.cc, subject: h.subject, timestamp: h.timestamp,
    attachments: h.attachments, body: text.slice(at).replace(/^Body:\s*\n?/, '').replace(/\s+$/, ''),
  }
}

// `get_directory_tree` defaults to depth 3, which hides every file four folders down; 10 is its ceiling.
export const TREE_DEPTH = 10

/** `get_directory_tree` text → [{path, name, depth, dir}], or null. */
export function parseTree(text) {
  if (typeof text !== 'string' || !text.trim().startsWith('/')) return null
  const out = []
  const stack = []
  for (const line of text.split('\n').slice(1)) {
    const m = line.match(/^((?:│ {3}| {4})*)(?:├── |└── )(.+)$/)
    if (!m) continue
    const depth = m[1].length / 4
    const dir = m[2].endsWith('/')
    const name = dir ? m[2].slice(0, -1) : m[2]
    stack.length = depth
    const path = '/' + [...stack, name].join('/')
    if (dir) stack[depth] = name
    out.push({ path, name, depth, dir })
  }
  return out
}

/** The bare address out of `Name <addr>` or `addr`. */
export const addressOf = (value) => (value || '').match(/<([^>]+)>/)?.[1] || (value || '').trim()

// The chat tools answer with a pydantic repr — `Root(groups=[Root(id='dm_x', …)], error=None)` —
// not JSON. This reads exactly that grammar (calls, lists, quoted strings, numbers, True/False/None)
// and returns null on anything else.
export function parseRepr(text) {
  if (typeof text !== 'string') return null
  let i = 0
  const s = text.trim()
  const ws = () => { while (/\s/.test(s[i])) i++ }
  const str = () => {
    const q = s[i++]
    let out = ''
    while (i < s.length && s[i] !== q) {
      if (s[i] === '\\') {
        const n = s[++i]
        if (n === 'x') { out += String.fromCharCode(parseInt(s.slice(i + 1, i + 3), 16)); i += 3; continue }
        if (n === 'u') { out += String.fromCharCode(parseInt(s.slice(i + 1, i + 5), 16)); i += 5; continue }
        out += { n: '\n', t: '\t', r: '\r' }[n] ?? n; i++
      } else out += s[i++]
    }
    if (s[i++] !== q) throw new Error('unterminated string')
    return out
  }
  const seq = (close, keyed) => {
    const out = keyed ? {} : []
    ws()
    while (s[i] !== close) {
      if (keyed) {
        const k = s.slice(i).match(/^[A-Za-z_]\w*/)?.[0]
        if (!k || s[i + k.length] !== '=') throw new Error('bad field')
        i += k.length + 1
        out[k] = value()
      } else out.push(value())
      ws()
      if (s[i] === ',') { i++; ws() } else if (s[i] !== close) throw new Error('expected ,')
    }
    i++
    return out
  }
  const value = () => {
    ws()
    const c = s[i]
    if (c === "'" || c === '"') return str()
    if (c === '[') { i++; return seq(']', false) }
    const word = s.slice(i).match(/^[A-Za-z_]\w*|^-?\d+(?:\.\d+)?/)?.[0]
    if (!word) throw new Error('bad token')
    i += word.length
    if (s[i] === '(') { i++; return seq(')', true) }
    if (word === 'None') return null
    if (word === 'True' || word === 'False') return word === 'True'
    if (/^-?\d/.test(word)) return Number(word)
    throw new Error('bad word')
  }
  try {
    const v = value()
    ws()
    return i === s.length ? v : null
  } catch {
    return null
  }
}

/** A tool answer that is JSON (the calendar's), parsed; otherwise null. */
export function parseJson(text) {
  if (text && typeof text === 'object') return text
  try { return JSON.parse(text) } catch { return null }
}

const bareSubject = (subject) => (subject || '').replace(/^\s*((re|fwd?|fw)\s*:\s*)+/i, '').trim()

/**
 * Inbox rows → conversations: messages sharing a `Thread` id, plus a reply that restarted the thread
 * with the same subject (once "Re:"/"Fwd:" is dropped) AND the same correspondent, so one person's
 * follow-up stays in its conversation while two people's "Status" mails stay apart. Newest first.
 */
export function conversationsOf(mails, myAddress) {
  const parent = new Map()
  const find = (x) => { while (parent.get(x) !== x) x = parent.get(x); return x }
  const union = (a, b) => { if (!parent.has(a)) parent.set(a, a); if (!parent.has(b)) parent.set(b, b); parent.set(find(a), find(b)) }
  const me = (myAddress || '').toLowerCase()
  const mine = (m) => !!me && (m.from || '').toLowerCase().includes(me)
  const counterpart = (m) => ((mine(m) ? (m.to || '').split(',')[0] : m.from) || '').replace(/.*</, '').replace(/>.*/, '').trim().toLowerCase()
  for (const m of mails) {
    union(m.id, m.id)
    if (m.thread) union(m.id, `thread:${m.thread}`)
    union(m.id, `subject:${bareSubject(m.subject).toLowerCase()}|${counterpart(m)}`)
  }
  const groups = new Map()
  for (const m of mails) {
    const key = find(m.id)
    groups.set(key, [...(groups.get(key) || []), m])
  }
  return [...groups.values()]
    .map((messages) => {
      const sorted = [...messages].sort((a, b) => (Date.parse(a.timestamp) || 0) - (Date.parse(b.timestamp) || 0))
      const theirs = sorted.filter((m) => !mine(m))
      return { key: sorted[0].id, subject: bareSubject(sorted[0].subject), messages: sorted, theirs, latest: theirs.at(-1) || sorted.at(-1), mine: sorted.filter(mine) }
    })
    .sort((a, b) => (Date.parse(b.messages.at(-1).timestamp) || 0) - (Date.parse(a.messages.at(-1).timestamp) || 0))
}
