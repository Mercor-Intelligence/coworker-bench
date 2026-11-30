import { Sheet } from 'lucide-react'
import { parseCsv } from '../../lib/csv.js'

const ROW_LIMIT = 2000
const NUMERIC = /^-?[$€£]?\d[\d,]*(\.\d+)?%?$/
const columnLetter = (i) => (i < 26 ? '' : columnLetter(Math.floor(i / 26) - 1)) + String.fromCharCode(65 + (i % 26))

/** A CSV on the drive, laid out as a spreadsheet: lettered columns, numbered rows, a frozen header. */
export default function CsvSheet({ name, text }) {
  const { headers, rows, truncated } = parseCsv(text, ROW_LIMIT)
  const width = Math.max(headers.length, ...rows.map((r) => r.length))
  const columns = Array.from({ length: width }, (_, i) => i)
  const cell = 'border-b border-r border-[#e2e3e3] px-2 py-1 whitespace-nowrap'
  return (
    <div className="-m-5 flex h-[calc(100%+2.5rem)] min-h-0 flex-col bg-white text-[#202124]">
      <div className="flex items-center gap-2 border-b border-[#dadce0] bg-[#f8f9fa] px-3 py-1.5 text-xs">
        <Sheet size={14} aria-hidden className="text-[#188038]" />
        <span className="font-medium">{name}</span>
        <span className="ml-auto text-[#5f6368]">{rows.length}{truncated ? '+' : ''} rows · {width} columns</span>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        <table className="border-separate border-spacing-0 font-[Arial,sans-serif] text-[12.5px]">
          <thead className="sticky top-0 z-10">
            <tr className="bg-[#f8f9fa] text-center text-[11px] text-[#5f6368]">
              <th className="sticky left-0 z-20 w-10 border-b border-r border-[#c0c0c0] bg-[#f8f9fa]" />
              {columns.map((i) => <th key={i} className="min-w-[90px] border-b border-r border-[#c0c0c0] px-2 py-0.5 font-normal">{columnLetter(i)}</th>)}
            </tr>
            <tr className="bg-[#e8f0fe] text-left">
              <th className="sticky left-0 z-20 border-b border-r border-[#c0c0c0] bg-[#f8f9fa] px-1 text-center text-[11px] font-normal text-[#5f6368]">1</th>
              {columns.map((i) => <th key={i} className={`${cell} border-b-[#9aa0a6] font-semibold`}>{headers[i] ?? ''}</th>)}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, r) => (
              <tr key={r} className="hover:bg-[#f1f3f4]">
                <td className="sticky left-0 border-b border-r border-[#c0c0c0] bg-[#f8f9fa] px-1 text-center text-[11px] text-[#5f6368]">{r + 2}</td>
                {columns.map((i) => {
                  const value = String(row[i] ?? '')
                  return <td key={i} className={`${cell} ${NUMERIC.test(value.trim()) ? 'text-right tabular-nums' : ''}`}>{value}</td>
                })}
              </tr>
            ))}
          </tbody>
        </table>
        {truncated && <p className="p-3 text-xs text-[#5f6368]">Showing the first {ROW_LIMIT} rows.</p>}
      </div>
    </div>
  )
}
