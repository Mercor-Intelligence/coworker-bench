import { useMemo, useState } from 'react'
import { ScrollText } from 'lucide-react'
import { cx } from '../../lib/cx.js'
import { fieldNames, parseLog } from './logLines.js'

const LEVEL_TONE = {
  ERROR: 'bg-[#fce8e6] text-[#c5221f]', FATAL: 'bg-[#fce8e6] text-[#c5221f]',
  WARN: 'bg-[#fef7e0] text-[#b06000]', WARNING: 'bg-[#fef7e0] text-[#b06000]',
  INFO: 'bg-[#e8f0fe] text-[#1967d2]', DEBUG: 'bg-[#f1f3f4] text-[#5f6368]',
}

/** A service log as a table: one row per line, a column per field, filterable by level and text. */
export default function LogView({ name, text }) {
  const rows = useMemo(() => parseLog(text), [text])
  const fields = useMemo(() => fieldNames(rows), [rows])
  const levels = useMemo(() => [...new Set(rows.map((r) => r.level).filter(Boolean))], [rows])
  const [level, setLevel] = useState('')
  const [search, setSearch] = useState('')
  const needle = search.trim().toLowerCase()
  const shown = rows.filter((r) => (!level || r.level === level) && (!needle || JSON.stringify(r).toLowerCase().includes(needle)))
  const cell = 'border-b border-[#e2e3e3] px-2 py-1 align-top whitespace-nowrap'
  return (
    <div className="-m-5 flex h-[calc(100%+2.5rem)] min-h-0 flex-col bg-white text-[#202124]">
      <div className="flex flex-wrap items-center gap-2 border-b border-[#dadce0] bg-[#f8f9fa] px-3 py-1.5 text-xs">
        <ScrollText size={14} aria-hidden className="text-[#5f6368]" />
        <span className="font-medium">{name}</span>
        <select value={level} onChange={(e) => setLevel(e.target.value)} aria-label="Level"
          className="ml-auto rounded border border-[#dadce0] bg-white px-1.5 py-0.5">
          <option value="">All levels</option>
          {levels.map((l) => <option key={l} value={l}>{l}</option>)}
        </select>
        <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Filter lines" aria-label="Filter lines"
          className="w-40 rounded border border-[#dadce0] bg-white px-2 py-0.5" />
        <span className="text-[#5f6368]">{shown.length} of {rows.length} lines</span>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        <table className="border-separate border-spacing-0 font-[Arial,sans-serif] text-[12.5px]">
          <thead className="sticky top-0 z-10 bg-[#f8f9fa] text-left text-[11px] text-[#5f6368]">
            <tr>
              {['Time', 'Level', 'Request', ...fields, 'Message'].map((h) => <th key={h} className="border-b border-[#c0c0c0] px-2 py-1 font-medium">{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {shown.map((r, i) => r.raw != null ? (
              <tr key={i}><td colSpan={fields.length + 4} className={`${cell} font-mono text-[#5f6368]`}>{r.raw}</td></tr>
            ) : (
              <tr key={i} className="hover:bg-[#f1f3f4]">
                <td className={`${cell} font-mono tabular-nums text-[#5f6368]`} title={r.date}>{r.time}</td>
                <td className={cell}><span className={cx('rounded px-1.5 py-0.5 text-[11px] font-semibold', LEVEL_TONE[r.level] || LEVEL_TONE.DEBUG)}>{r.level}</span></td>
                <td className={`${cell} font-mono`}>{r.request}</td>
                {fields.map((f) => <td key={f} className={`${cell} font-mono`}>{r.fields[f] ?? ''}</td>)}
                <td className={cx(cell, 'whitespace-normal')}>{r.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
