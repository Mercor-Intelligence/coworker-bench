/**
 * Evaluates spreadsheet formulas for display. The world's sheet tools store a typed formula without a cached
 * value, so a read returns it blank or as text; the desktop computes it from the grid instead.
 * Parsed by hand, never with eval: the formula text is whatever the person typed.
 */

const FUNCTIONS = {
  SUM: (args) => numbers(args).reduce((a, b) => a + b, 0),
  AVERAGE: (args) => { const n = numbers(args); return n.length ? n.reduce((a, b) => a + b, 0) / n.length : err('#DIV/0!') },
  MIN: (args) => { const n = numbers(args); return n.length ? Math.min(...n) : 0 },
  MAX: (args) => { const n = numbers(args); return n.length ? Math.max(...n) : 0 },
  COUNT: (args) => numbers(args).length,
  COUNTA: (args) => args.flat().filter((v) => v !== '' && v != null).length,
  ROUND: ([v, digits = 0]) => { const f = 10 ** toNumber(digits); return Math.round(toNumber(v) * f) / f },
  ABS: ([v]) => Math.abs(toNumber(v)),
  SUMIF: ([range, criterion, sumRange]) => matching(range, criterion, sumRange).reduce((a, b) => a + b, 0),
  COUNTIF: ([range, criterion]) => [range].flat().filter(criterionTest(criterion)).length,
  AVERAGEIF: ([range, criterion, avgRange]) => {
    const n = matching(range, criterion, avgRange)
    return n.length ? n.reduce((a, b) => a + b, 0) / n.length : err('#DIV/0!')
  },
}

class FormulaError extends Error {}
const err = (code) => { throw new FormulaError(code) }

export const isNumeric = (v) => typeof v === 'number' || (typeof v === 'string' && v.trim() !== '' && !Number.isNaN(Number(v)))
const toNumber = (v) => {
  if (Array.isArray(v)) return toNumber(v[0])
  if (v === '' || v == null) return 0
  if (typeof v === 'boolean') return v ? 1 : 0
  if (isNumeric(v)) return Number(v)
  return err('#VALUE!')
}
// A read hands numbers back as text, so "0" is false like the number it is.
const truthy = (v) => (typeof v === 'string' && !isNumeric(v) ? v !== '' && v.toUpperCase() !== 'FALSE' : Boolean(toNumber(v)))
// Like a spreadsheet, a range argument skips text; a number typed straight into the call counts.
const numbers = (args) => args.flatMap((a) => (Array.isArray(a) ? a.flat().filter(isNumeric).map(Number) : [toNumber(a)]))

function criterionTest(criterion) {
  const m = /^(<=|>=|<>|=|<|>)?(.*)$/s.exec(String(criterion))
  const op = m[1] || '='
  const target = m[2]
  if (isNumeric(target)) {
    const t = Number(target)
    const cmp = { '=': (x) => x === t, '<>': (x) => x !== t, '<': (x) => x < t, '>': (x) => x > t, '<=': (x) => x <= t, '>=': (x) => x >= t }[op]
    return (v) => isNumeric(v) && cmp(Number(v))
  }
  const t = target.toLowerCase()
  return op === '<>' ? (v) => String(v ?? '').toLowerCase() !== t : (v) => op === '=' && String(v ?? '').toLowerCase() === t
}

function matching(range, criterion, valueRange) {
  const keys = [range].flat()
  const values = valueRange === undefined ? keys : [valueRange].flat()
  const test = criterionTest(criterion)
  return keys.flatMap((k, i) => (test(k) && isNumeric(values[i]) ? [Number(values[i])] : []))
}

const TOKEN = /\s*(?:(\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)|("(?:[^"]|"")*")|(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?|\$?[A-Z]{1,3}:\$?[A-Z]{1,3})(?![A-Z0-9(])|([A-Z][A-Z0-9.]*)(?=\s*\()|(TRUE|FALSE)\b|(<=|>=|<>|[-+*/^&=<>(),:]))/iy

function tokenize(text) {
  const tokens = []
  TOKEN.lastIndex = 0
  while (TOKEN.lastIndex < text.length) {
    if (/^\s*$/.test(text.slice(TOKEN.lastIndex))) break
    const at = TOKEN.lastIndex
    const m = TOKEN.exec(text)
    if (!m || TOKEN.lastIndex === at) err('#NAME?')
    const [, num, str, ref, fn, bool, op] = m
    if (num) tokens.push({ kind: 'num', value: Number(num) })
    else if (str) tokens.push({ kind: 'str', value: str.slice(1, -1).replace(/""/g, '"') })
    else if (ref) tokens.push({ kind: 'ref', value: ref.replace(/\$/g, '').toUpperCase() })
    else if (fn) tokens.push({ kind: 'fn', value: fn.toUpperCase() })
    else if (bool) tokens.push({ kind: 'bool', value: bool.toUpperCase() === 'TRUE' })
    else tokens.push({ kind: 'op', value: op })
  }
  return tokens
}

const columnIndex = (letters) => [...letters].reduce((n, ch) => n * 26 + ch.charCodeAt(0) - 64, 0) - 1

/** Zero-based {row, col} of an A1 reference; a bare column ("E", as in E:E) has row null. */
function parseRef(ref) {
  const m = /^([A-Z]+)(\d*)$/.exec(ref)
  return { col: columnIndex(m[1]), row: m[2] ? Number(m[2]) - 1 : null }
}

// Operator precedence, loosest first, as a spreadsheet binds them.
const LEVELS = [['=', '<>', '<', '>', '<=', '>='], ['&'], ['+', '-'], ['*', '/'], ['^']]
const MAX_DEPTH = 64

function compare(a, b, op) {
  const [x, y] = isNumeric(a) && isNumeric(b) ? [Number(a), Number(b)] : [String(a).toLowerCase(), String(b).toLowerCase()]
  return { '=': x === y, '<>': x !== y, '<': x < y, '>': x > y, '<=': x <= y, '>=': x >= y }[op]
}

function apply(op, a, b) {
  if (LEVELS[0].includes(op)) return compare(a, b, op)
  if (op === '&') return `${a ?? ''}${b ?? ''}`
  const [x, y] = [toNumber(a), toNumber(b)]
  if (op === '/' && y === 0) err('#DIV/0!')
  return { '+': x + y, '-': x - y, '*': x * y, '/': x / y, '^': x ** y }[op]
}

/**
 * The display value of every cell: a cell whose text starts with "=" is computed, anything else is itself.
 * Errors render as spreadsheet error codes rather than throwing.
 */
export function evaluateGrid(cells) {
  const done = new Map()
  const active = new Set()

  const cellValue = (row, col, depth) => {
    const key = `${row},${col}`
    if (done.has(key)) return done.get(key)
    const raw = cells[row]?.[col]
    if (typeof raw !== 'string' || !raw.startsWith('=')) return raw ?? ''
    if (active.has(key) || depth > MAX_DEPTH) err('#REF!')
    active.add(key)
    try {
      const value = evaluate(raw.slice(1), depth + 1)
      done.set(key, value)
      return value
    } finally {
      active.delete(key)
    }
  }

  const rangeValues = (ref, depth) => {
    const [from, to = from] = ref.split(':').map(parseRef)
    const lastRow = Math.max(0, cells.length - 1)
    const [r0, r1] = [from.row ?? 0, to.row ?? lastRow].sort((a, b) => a - b)
    const [c0, c1] = [from.col, to.col].sort((a, b) => a - b)
    const out = []
    for (let r = r0; r <= Math.min(r1, lastRow); r++) for (let c = c0; c <= c1; c++) out.push(cellValue(r, c, depth))
    return out
  }

  function evaluate(text, depth) {
    const tokens = tokenize(text)
    let i = 0
    const peek = () => tokens[i]
    const take = (value) => { if (peek()?.value !== value) err('#ERROR!'); i++ }

    const binary = (level) => {
      if (level === LEVELS.length) return unary()
      let left = binary(level + 1)
      while (peek()?.kind === 'op' && LEVELS[level].includes(peek().value)) {
        const op = tokens[i++].value
        left = apply(op, left, binary(level + 1))
      }
      return left
    }
    const unary = () => {
      if (peek()?.kind === 'op' && (peek().value === '-' || peek().value === '+')) {
        const op = tokens[i++].value
        const v = toNumber(unary())
        return op === '-' ? -v : v
      }
      return primary()
    }
    const skipArgument = () => {
      for (let depth = 0; ; i++) {
        const t = tokens[i] ?? err('#ERROR!')
        if (t.kind !== 'op') continue
        if (depth === 0 && (t.value === ',' || t.value === ')')) return
        if (t.value === '(') depth++
        if (t.value === ')') depth--
      }
    }
    // Only the branch IF takes is computed, so `=IF(A1=0, 0, 1/A1)` guards its own division.
    const conditional = () => {
      take('(')
      const test = truthy(binary(0))
      const branch = (taken, fallback) => {
        if (peek()?.value !== ',') return fallback
        i++
        return taken ? binary(0) : skipArgument()
      }
      const then = branch(test, true)
      const otherwise = branch(!test, false)
      take(')')
      return test ? then : otherwise
    }
    const primary = () => {
      const t = tokens[i++]
      if (!t) err('#ERROR!')
      if (t.kind === 'num' || t.kind === 'str' || t.kind === 'bool') return t.value
      if (t.kind === 'ref') {
        if (t.value.includes(':')) return rangeValues(t.value, depth)
        const { row, col } = parseRef(t.value)
        return cellValue(row, col, depth)
      }
      if (t.kind === 'fn' && t.value === 'IF') return conditional()
      if (t.kind === 'fn') {
        const fn = FUNCTIONS[t.value] ?? err('#NAME?')
        take('(')
        const args = []
        if (peek()?.value !== ')') {
          args.push(binary(0))
          while (peek()?.value === ',') { i++; args.push(binary(0)) }
        }
        take(')')
        return fn(args)
      }
      if (t.value === '(') {
        const v = binary(0)
        take(')')
        return v
      }
      return err('#ERROR!')
    }

    const value = binary(0)
    if (i < tokens.length) err('#ERROR!')
    if (Array.isArray(value)) return value[0] ?? ''
    if (typeof value === 'number' && !Number.isFinite(value)) err('#NUM!')
    return value
  }

  return cells.map((row, r) => row.map((_, c) => {
    try {
      return cellValue(r, c, 0)
    } catch (e) {
      if (e instanceof FormulaError) return e.message
      throw e
    }
  }))
}

/** A computed value as the grid shows it: whole numbers plain, fractions to at most 10 significant digits. */
export function displayValue(value) {
  if (typeof value === 'boolean') return value ? 'TRUE' : 'FALSE'
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : String(Number(value.toPrecision(10)))
  return String(value ?? '')
}
