import { parseCsv } from '../../lib/csv.js'
import { isNumeric } from './formula.js'

const ROW_LIMIT = 2000

export const columnLetter = (i) => (i < 26 ? '' : columnLetter(Math.floor(i / 26) - 1)) + String.fromCharCode(65 + (i % 26))

/** Zero-based row and column to an A1 reference. */
export const cellRef = (row, col) => `${columnLetter(col)}${row + 1}`

/** `list_tabs_in_spreadsheet` answers a Python-style dict: {'worksheets': [{'name': 'BEO', 'index': 0, ...}]}. */
export function parseTabs(text) {
  const tabs = [...text.matchAll(/'name':\s*'((?:[^'\\]|\\.)*)',\s*'index':\s*(\d+)/g)].map((m) => ({ name: m[1], index: +m[2] }))
  if (!tabs.length) throw new Error(text)
  return tabs
}

/** `read_tab` with compact=true answers the tab as CSV, every row a row of the sheet (no header row is special). */
export function readCells(text) {
  if (/^(File not found|Invalid path|Failed to)/.test(text)) throw new Error(text)
  const { headers, rows } = parseCsv(text, ROW_LIMIT)
  return text ? [headers, ...rows] : []
}

/** What a typed cell is stored as: a plain number stays a number, everything else is text. */
export const sheetValue = (typed) => (/^-?\d+(\.\d+)?$/.test(typed.trim()) ? Number(typed) : typed)

/**
 * The row indices to show, in order: row 0 stays first as the header, the rest filtered by per-column
 * "contains" text and sorted on one column (numbers by value, text alphabetically, blanks last).
 */
export function viewOrder(values, { sort = null, filters = null } = {}) {
  const [, ...body] = values.map((_, i) => i)
  const kept = body.filter((r) => (filters || []).every((f, c) => !f || String(values[r][c] ?? '').toLowerCase().includes(f.toLowerCase())))
  if (sort) {
    const key = (r) => values[r][sort.col] ?? ''
    kept.sort((a, b) => {
      const [x, y] = [key(a), key(b)]
      if (x === '' || y === '') return (x === '') - (y === '')
      const order = isNumeric(x) && isNumeric(y) ? Number(x) - Number(y) : String(x).localeCompare(String(y), undefined, { numeric: true })
      return order * sort.dir || a - b
    })
  }
  return values.length ? [0, ...kept] : []
}
