import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, Filter, Plus, Sheet } from 'lucide-react'
import { cx } from '../../lib/cx.js'
import { LOCKED_HINT } from './Laptop.jsx'
import { displayValue, evaluateGrid } from './formula.js'
import { cellRef, columnLetter, parseTabs, readCells, sheetValue, viewOrder } from './xlsx.js'

// The spreadsheet tools the world mounts for a task with the spreadsheets app; the desktop calls the same ones an agent does.
export const SHEETS = { list: 'sheets_server_list_tabs_in_spreadsheet', read: 'sheets_server_read_tab', edit: 'sheets_server_edit_spreadsheet' }

// A saved formula reads back blank (the world stores no computed value), so the desktop keeps what was typed, per file and tab.
const typedFormulas = new Map()
const formulasOf = (path, sheet) => {
  const key = `${path}\n${sheet}`
  if (!typedFormulas.has(key)) typedFormulas.set(key, new Map())
  return typedFormulas.get(key)
}
const withTypedFormulas = (cells, formulas) => {
  const out = cells.map((r) => [...r])
  for (const [at, formula] of formulas) {
    const [row, col] = at.split(',').map(Number)
    if ((out[row]?.[col] ?? '') !== '') continue
    while (out.length <= row) out.push([])
    out[row][col] = formula
  }
  return out
}

/** An .xlsx on the drive, read and edited through the world's spreadsheet tools, one tab at a time. */
export default function XlsxSheet({ path, act, busy, canEdit, locked }) {
  const [tabs, setTabs] = useState(null)
  const [tab, setTab] = useState(0)
  const [cells, setCells] = useState(null)
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)   // {row, col, value, saving?, error?}
  const [adding, setAdding] = useState(null)     // {values, saving?, error?} while a new row is typed
  const [sort, setSort] = useState(null)         // {col, dir: 1 | -1}; the view only, the file is untouched
  const [filters, setFilters] = useState(null)   // per-column "contains" text while the filter row is open
  const input = useRef(null)
  const latestRead = useRef(0)
  // Set before the call, not after a render: a second Enter or a key repeat must not send the write again.
  const writing = useRef(false)

  // Only the newest read may fill the grid, or a slow read of the tab just left would show (and take edits) under another tab's name.
  const load = async (index, sheet) => {
    const read = ++latestRead.current
    setError(null)
    setCells(null)
    try {
      const text = await act(SHEETS.read, { input: { file_path: path, tab_index: index, compact: true } }, 'Opening sheet')
      if (read === latestRead.current) setCells(withTypedFormulas(readCells(String(text)), formulasOf(path, sheet)))
    } catch (e) {
      if (read === latestRead.current) setError(e.message)
    }
  }
  useEffect(() => {
    let live = true
    ;(async () => {
      try {
        const listed = parseTabs(String(await act(SHEETS.list, { file_path: path }, 'Opening spreadsheet')))
        if (!live) return
        setTabs(listed)
        setTab(0)
        await load(0, listed[0]?.name)
      } catch (e) {
        if (live) setError(e.message)
      }
    })()
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path])
  // Typing replaces the cell, as in a spreadsheet; arrow keys or a click keep the old value to edit it.
  useEffect(() => { input.current?.focus(); input.current?.select() }, [editing?.row, editing?.col])

  const save = async () => {
    if (writing.current) return
    writing.current = true
    const { row, col, value } = editing
    setEditing({ ...editing, saving: true, error: null })
    try {
      const sheet = tabs?.[tab]?.name
      const res = String(await act(SHEETS.edit, { input: { file_path: path, operations: [{ type: 'set_cell', sheet, cell: cellRef(row, col), value: sheetValue(value) }] } }, 'Saving cell'))
      if (!/'status':\s*'success'/.test(res)) throw new Error(res)
      const formulas = formulasOf(path, sheet)
      if (value.trim().startsWith('=')) formulas.set(`${row},${col}`, value.trim())
      else formulas.delete(`${row},${col}`)
      setCells((c) => c.map((r, i) => (i === row ? Object.assign([...r], { [col]: value }) : r)))
      setEditing(null)
    } catch (e) {
      setEditing({ row, col, value, error: e.notified ? null : `Not saved. ${e.message}` })
    } finally {
      writing.current = false
    }
  }
  // A new row goes below the last one through `append_rows`, as an agent adds one; the tab is read again after.
  const appendRow = async () => {
    if (writing.current || busy) return
    writing.current = true
    setAdding({ ...adding, saving: true, error: null })
    try {
      const sheet = tabs?.[tab]?.name
      const row = adding.values.map((v) => (v.trim() === '' ? '' : sheetValue(v)))
      const res = String(await act(SHEETS.edit, { input: { file_path: path, operations: [{ type: 'append_rows', sheet, rows: [row] }] } }, 'Adding row'))
      if (!/'status':\s*'success'/.test(res)) throw new Error(res)
      const formulas = formulasOf(path, sheet)
      adding.values.forEach((v, col) => { if (v.trim().startsWith('=')) formulas.set(`${cells.length},${col}`, v.trim()) })
      setAdding(null)
      await load(tab, sheet)
    } catch (e) {
      setAdding((a) => ({ ...a, saving: false, error: e.notified ? null : `Not added. ${e.message}` }))
    } finally {
      writing.current = false
    }
  }
  const startEdit = (row, col) => {
    if (!canEdit || locked || busy || editing?.saving || adding) return
    setEditing({ row, col, value: String(cells[row]?.[col] ?? '') })
  }

  const width = cells ? Math.max(1, ...cells.map((r) => r.length)) : 0
  const columns = Array.from({ length: width }, (_, i) => i)
  const shown = useMemo(() => (cells ? evaluateGrid(cells).map((r) => r.map(displayValue)) : null), [cells])
  const order = useMemo(() => (shown ? viewOrder(shown, { sort, filters }) : []), [shown, sort, filters])
  const reshaped = !!sort || !!filters?.some(Boolean)
  const cycleSort = (col) => setSort((s) => (s?.col !== col ? { col, dir: 1 } : s.dir === 1 ? { col, dir: -1 } : null))
  const cell = 'border-b border-r border-[#e2e3e3] px-2 py-1 whitespace-pre-wrap align-top'
  return (
    <div className="-m-5 flex h-[calc(100%+2.5rem)] min-h-0 flex-col bg-white text-[#202124]">
      <div className="flex items-center gap-2 border-b border-[#dadce0] bg-[#f8f9fa] px-3 py-1.5 text-xs">
        <Sheet size={14} aria-hidden className="text-[#188038]" />
        <span className="font-medium">{path.split('/').pop()}</span>
        {cells && (
          <button type="button" onClick={() => setFilters((f) => (f ? null : []))} aria-pressed={!!filters}
            className={cx('flex items-center gap-1 rounded px-1.5 py-0.5', filters ? 'bg-[#e6f4ea] text-[#188038]' : 'text-[#5f6368] hover:bg-[#e8eaed]')}>
            <Filter size={12} aria-hidden /> Filter
          </button>
        )}
        {reshaped && <span className="text-[#5f6368]">Sorted or filtered view only, the file is unchanged.</span>}
        <span className="ml-auto text-[#5f6368]">
          {canEdit ? (locked ? LOCKED_HINT : 'Click a cell to edit it. Enter saves, Esc cancels.') : 'Read only'}
        </span>
      </div>
      {adding?.error && <p className="bg-[#fce8e6] px-3 py-1.5 text-xs text-[#c5221f]">{adding.error}</p>}
      {editing?.error && <p className="bg-[#fce8e6] px-3 py-1.5 text-xs text-[#c5221f]">{editing.error}</p>}
      <div className="min-h-0 flex-1 overflow-auto">
        {error && <pre className="whitespace-pre-wrap p-3 font-mono text-[12.5px]">{`This spreadsheet can't be opened here.\n\n${error}`}</pre>}
        {!error && !cells && <p className="p-3 text-xs text-[#5f6368]">Opening…</p>}
        {cells && (
          <table className="border-separate border-spacing-0 font-[Arial,sans-serif] text-[12.5px]">
            <thead className="sticky top-0 z-10">
              <tr className="bg-[#f8f9fa] text-center text-[11px] text-[#5f6368]">
                <th className="sticky left-0 z-20 w-10 border-b border-r border-[#c0c0c0] bg-[#f8f9fa]" />
                {columns.map((i) => (
                  <th key={i} className="min-w-[90px] border-b border-r border-[#c0c0c0] p-0 font-normal">
                    <button type="button" onClick={() => cycleSort(i)} title="Sort by this column (click again to reverse, third click to clear)"
                      className="flex w-full items-center justify-center gap-0.5 px-2 py-0.5 hover:bg-[#e8eaed]">
                      {columnLetter(i)}
                      {sort?.col === i && (sort.dir === 1 ? <ArrowUp size={11} aria-label="ascending" /> : <ArrowDown size={11} aria-label="descending" />)}
                    </button>
                  </th>
                ))}
              </tr>
              {filters && (
                <tr className="bg-white">
                  <th className="sticky left-0 z-20 border-b border-r border-[#c0c0c0] bg-[#f8f9fa]" />
                  {columns.map((i) => (
                    <th key={i} className="border-b border-r border-[#c0c0c0] p-0 font-normal">
                      <input value={filters[i] ?? ''} placeholder="contains…" aria-label={`Filter column ${columnLetter(i)}`}
                        onChange={(e) => setFilters((f) => Object.assign([...f], { [i]: e.target.value }))}
                        className="w-full min-w-[90px] px-2 py-0.5 text-[12px] outline-none focus:outline focus:outline-2 focus:outline-[#1a73e8]" />
                    </th>
                  ))}
                </tr>
              )}
            </thead>
            <tbody>
              {order.map((r) => (
                <tr key={r}>
                  <td className="sticky left-0 border-b border-r border-[#c0c0c0] bg-[#f8f9fa] px-1 text-center text-[11px] text-[#5f6368]">{r + 1}</td>
                  {columns.map((c) => {
                    const here = editing && editing.row === r && editing.col === c
                    return (
                      <td key={c} onClick={() => !here && startEdit(r, c)}
                        className={cx(cell, canEdit && !locked && 'cursor-cell hover:bg-[#f1f3f4]', here && 'p-0 outline outline-2 outline-[#1a73e8]')}>
                        {here ? (
                          <input ref={input} value={editing.value} readOnly={editing.saving} aria-label={`Cell ${cellRef(r, c)}`}
                            onChange={(e) => setEditing({ ...editing, value: e.target.value, error: null })}
                            onKeyDown={(e) => { if (e.key === 'Enter') save(); if (e.key === 'Escape' && !editing.saving) setEditing(null) }}
                            className="w-full min-w-[90px] px-2 py-1 outline-none" />
                        ) : shown[r][c]}
                      </td>
                    )
                  })}
                </tr>
              ))}
              {adding && (
                <tr>
                  <td className="sticky left-0 border-b border-r border-[#c0c0c0] bg-[#e8f0fe] px-1 text-center text-[11px] text-[#1a73e8]">+</td>
                  {columns.map((c) => (
                    <td key={c} className={cx(cell, 'p-0')}>
                      <input value={adding.values[c] ?? ''} readOnly={adding.saving} aria-label={`New row ${columnLetter(c)}`} autoFocus={c === 0}
                        onChange={(e) => setAdding({ ...adding, values: Object.assign([...adding.values], { [c]: e.target.value }), error: null })}
                        onKeyDown={(e) => { if (e.key === 'Enter') appendRow(); if (e.key === 'Escape' && !adding.saving) setAdding(null) }}
                        className="w-full min-w-[90px] bg-[#f8fbff] px-2 py-1 outline-none focus:outline focus:outline-2 focus:outline-[#1a73e8]" />
                    </td>
                  ))}
                </tr>
              )}
            </tbody>
          </table>
        )}
        {cells && canEdit && !locked && (
          <div className="flex items-center gap-2 px-3 py-2 text-xs">
            {adding ? <>
              <button type="button" onClick={appendRow} disabled={!!busy || adding.saving}
                className="rounded bg-[#1a73e8] px-3 py-1 font-medium text-white disabled:opacity-50">{adding.saving ? 'Adding…' : 'Add row'}</button>
              <button type="button" onClick={() => setAdding(null)} disabled={adding.saving} className="rounded px-2 py-1 text-[#5f6368] hover:bg-[#f1f3f4]">Cancel</button>
              <span className="text-[#5f6368]">Fill the new row, then Add row (or Enter). It goes below the last row.</span>
            </> : (
              <button type="button" disabled={!!busy || !!editing}
                onClick={() => setAdding({ values: Array.from({ length: width }, () => '') })}
                className="flex items-center gap-1 rounded px-2 py-1 text-[#1a73e8] hover:bg-[#e8f0fe] disabled:opacity-50">
                <Plus size={13} aria-hidden /> Add a row
              </button>
            )}
          </div>
        )}
      </div>
      {tabs?.length > 1 && (
        <div className="flex gap-1 border-t border-[#dadce0] bg-[#f8f9fa] px-2 py-1 text-xs">
          {tabs.map((t, i) => (
            <button key={t.name} type="button" disabled={!!editing?.saving || !!adding?.saving}
              onClick={() => { setEditing(null); setAdding(null); setSort(null); setFilters(null); setTab(i); load(i, t.name) }}
              className={cx('rounded px-2 py-0.5', i === tab ? 'bg-white font-medium text-[#188038] shadow-sm' : 'text-[#5f6368] hover:bg-white')}>
              {t.name}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
