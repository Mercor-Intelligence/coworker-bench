import { useEffect, useState } from 'react'
import { FileText } from 'lucide-react'
import { Button } from '../../design/primitives/index.js'
import { cx } from '../../lib/cx.js'
import { LOCKED_HINT } from './Laptop.jsx'
import { DOCS, docxSaved, parseDocx } from './docx.js'

/** A .docx on the drive, read and edited paragraph by paragraph through the world's documents tools. */
export default function DocxDoc({ path, act, busy, canEdit, locked }) {
  const [doc, setDoc] = useState(null)       // {paragraphs, tables}
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)   // {id, text, saving?, error?}

  useEffect(() => {
    let live = true
    ;(async () => {
      try {
        const text = await act(DOCS.read, { input: { file_path: path } }, 'Opening document')
        if (live) setDoc(parseDocx(String(text)))
      } catch (e) {
        if (live) setError(e.message)
      }
    })()
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path])

  const save = async () => {
    const { id, text } = editing
    setEditing({ ...editing, saving: true, error: null })
    try {
      const res = await act(DOCS.edit, { file_path: path, identifier: id, new_text: text }, 'Saving document')
      if (!docxSaved(res)) throw new Error(String(res))
      setDoc((d) => ({ ...d, paragraphs: d.paragraphs.map((p) => (p.id === id ? { ...p, text } : p)) }))
      setEditing(null)
    } catch (e) {
      setEditing({ id, text, error: e.notified ? null : `Not saved. ${e.message}` })
    }
  }
  const startEdit = (p) => {
    if (!canEdit || locked || busy || editing?.saving) return
    if (editing && !window.confirm('Leave this paragraph without saving your changes?')) return
    setEditing({ id: p.id, text: p.text })
  }

  return (
    <div className="-m-5 min-h-full bg-[#f1f3f4] pb-8 text-[#202124]">
      <div className="sticky top-0 z-10 flex items-center gap-2 border-b border-[#dadce0] bg-white px-4 py-1.5 text-xs">
        <FileText size={13} aria-hidden className="text-[#2b579a]" /> {path.split('/').pop()}
        <span className="ml-auto text-[#5f6368]">{canEdit ? (locked ? LOCKED_HINT : 'Click a paragraph to edit it.') : 'Read only'}</span>
      </div>
      {error && <pre className="whitespace-pre-wrap p-5 font-mono text-[12.5px]">{`This document can't be opened here.\n\n${error}`}</pre>}
      {!error && !doc && <p className="p-5 text-xs text-[#5f6368]">Opening…</p>}
      {doc && (
        <article className="mx-auto mt-6 max-w-[680px] bg-white px-12 pt-10 pb-14 font-[Calibri,Arial,sans-serif] text-[14px] leading-relaxed shadow-[0_1px_4px_rgba(0,0,0,0.2)]">
          {doc.paragraphs.map((p) => (editing?.id === p.id ? (
            <div key={p.id} className="my-2">
              {editing.error && <p className="mb-1 rounded bg-[#fce8e6] px-2 py-1 text-xs text-[#c5221f]">{editing.error}</p>}
              <textarea autoFocus value={editing.text} readOnly={editing.saving} rows={Math.max(3, Math.ceil(editing.text.length / 80))}
                aria-label={`Paragraph ${p.id}`}
                onChange={(e) => setEditing({ ...editing, text: e.target.value, error: null })}
                onKeyDown={(e) => { if (e.key === 'Escape' && !editing.saving) setEditing(null) }}
                className="w-full rounded border border-[#1a73e8] p-2 text-[14px] outline-none" />
              <div className="mt-1 flex gap-2">
                <Button size="sm" variant="primary" onClick={save} disabled={!!busy || editing.saving}>{editing.saving ? 'Saving…' : 'Save'}</Button>
                <Button size="sm" variant="ghost" onClick={() => setEditing(null)} disabled={editing.saving}>Cancel</Button>
              </div>
            </div>
          ) : (
            <p key={p.id} onClick={() => startEdit(p)}
              className={cx('min-h-[1.4em] whitespace-pre-wrap rounded px-1', headingClass(p.style), canEdit && !locked && 'cursor-text hover:bg-[#e8f0fe]')}>
              {p.text}
            </p>
          )))}
          {doc.tables.length > 0 && <pre className="mt-6 whitespace-pre-wrap border-t border-[#dadce0] pt-3 font-mono text-[11.5px] text-[#5f6368]">{doc.tables.join('\n')}</pre>}
        </article>
      )}
    </div>
  )
}

const headingClass = (style) => (/heading 1|title/i.test(style || '') ? 'mt-4 text-2xl font-semibold'
  : /heading/i.test(style || '') ? 'mt-3 text-lg font-semibold' : 'my-1.5')
