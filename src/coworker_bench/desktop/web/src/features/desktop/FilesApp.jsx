import { useEffect, useState } from 'react'
import { FilePlus, FileText, Folder, Pencil, RefreshCw } from 'lucide-react'
import { Button } from '../../design/primitives/index.js'
import Markdown from '../../design/Markdown.jsx'
import { cx } from '../../lib/cx.js'
import CsvSheet from './CsvSheet.jsx'
import LogView from './LogView.jsx'
import { looksLikeLog, parseLog } from './logLines.js'
import DocxDoc from './DocxDoc.jsx'
import XlsxSheet from './XlsxSheet.jsx'
import { LOCKED_HINT } from './Laptop.jsx'
import { newFilePath, writeCommands } from './driveWrite.js'
import { TREE_DEPTH, parseTree } from './toolText.js'

// The shared drive as the agent's filesystem tools offer it: the tree is `get_directory_tree`,
// opening a file is `read_text_file`. Read files are kept, like mail. The filesystem tools cannot
// write, so a save goes through the agent's code tool, the way agents edit drive files.
export const EDIT_TOOL = 'code_execution_server_code_exec'
export default function FilesApp({ act, epoch, busy, canEdit, locked, sheets, canEditSheets, docs, canEditDocs }) {
  const [tree, setTree] = useState(null)   // {nodes} | {raw}
  const [files, setFiles] = useState({})   // path → text
  const [openPath, setOpenPath] = useState(null)
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)   // {path, text, isNew?, error?} while a file is being edited
  const [naming, setNaming] = useState(null)     // {name, error?} while a new file is being named

  const load = async () => {
    setError(null)
    try {
      const text = await act('filesystem_server_get_directory_tree', { max_depth: TREE_DEPTH }, 'Opening the drive')
      const nodes = parseTree(text)?.filter((n) => !isSeat(n.path))
      setTree(nodes ? { nodes } : { raw: String(text) })
    } catch (e) {
      if (!e.notified) setError(e.message)
    }
  }
  // Coworkers add and change files while time is skipped; an open edit is left alone.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (!editing) load() }, [epoch])

  const open = async (path) => {
    if (editing?.saving) return
    if (editing && !window.confirm('Leave this file without saving your changes?')) return
    setEditing(null)
    setOpenPath(path)
    if (typeof files[path] === 'string') return  // a failed open is tried again on the next click
    if (sheets && isXlsx(path)) return   // XlsxSheet reads it through the spreadsheet tools
    if (docs && isDocx(path)) return     // DocxDoc reads it through the documents tools
    try {
      const text = await act('filesystem_server_read_text_file', { file_path: path }, 'Opening file')
      setFiles((f) => ({ ...f, [path]: String(text) }))
    } catch (e) {
      setFiles((f) => ({ ...f, [path]: { error: `This file can’t be opened as text here.\n\n${e.message}` } }))
    }
  }

  const text = openPath ? files[openPath] : null
  const editable = canEdit && typeof text === 'string' && isText(openPath)
  const save = async () => {
    const { path, text: next, isNew } = editing
    setEditing({ ...editing, saving: true, error: null })
    try {
      for (const code of writeCommands(path, next, undefined, undefined, { create: isNew })) {
        const failure = saveFailure(await act(EDIT_TOOL, { request: { code } }, 'Saving file'))
        if (failure) throw new Error(failure)
      }
      setFiles((f) => ({ ...f, [path]: next }))
      setEditing(null)
      if (isNew) { setOpenPath(path); load() }
    } catch (e) {
      setEditing({ path, text: next, isNew, error: e.notified ? null : `Not saved. ${e.message}` })
    }
  }
  const startNew = () => {
    if (editing && !window.confirm('Leave this file without saving your changes?')) return
    setEditing(null)
    const folder = openPath ? openPath.slice(0, openPath.lastIndexOf('/') + 1).replace(/^\/+/, '') : ''
    setNaming({ name: folder })
  }
  const create = () => {
    const path = newFilePath(naming.name, tree?.nodes)
    if (path.error) return setNaming({ ...naming, error: path.error })
    setNaming(null)
    setEditing({ path: path.path, text: '', isNew: true })
  }
  return (
    <div className="grid h-full min-h-0 grid-cols-[minmax(160px,28%)_minmax(0,1fr)]">
      <div className="flex min-h-0 flex-col border-r border-line">
        <div className="flex items-center border-b border-line px-3 py-2">
          <span className="text-sm font-semibold text-strong">Shared drive</span>
          {canEdit && (
            <button type="button" className="ml-auto rounded p-1 text-dim hover:bg-panel2 hover:text-ink disabled:opacity-40" onClick={startNew}
              disabled={locked || !!busy || !!editing?.saving} aria-label="New file" title={locked ? LOCKED_HINT : 'New file'}>
              <FilePlus size={14} aria-hidden />
            </button>
          )}
          <button type="button" className={cx('rounded p-1 text-dim hover:bg-panel2 hover:text-ink', !canEdit && 'ml-auto')} onClick={load} disabled={!!busy} aria-label="Refresh" title="Refresh">
            <RefreshCw size={14} aria-hidden />
          </button>
        </div>
        <ul className="min-h-0 flex-1 overflow-auto py-1">
          {!tree && !error && <li className="p-3 text-xs text-faint">Loading…</li>}
          {error && <li className="p-3 text-xs text-bad">{error}</li>}
          {tree?.raw && <li className="p-3"><pre className="whitespace-pre-wrap text-xs">{tree.raw}</pre></li>}
          {tree?.nodes?.map((n) => (
            <li key={n.path}>
              {n.dir ? (
                <div className="flex items-center gap-1.5 px-3 py-1 text-xs text-dim" style={{ paddingLeft: 12 + n.depth * 14 }}>
                  <Folder size={13} aria-hidden /> {n.name}
                </div>
              ) : (
                <button type="button" onClick={() => open(n.path)} style={{ paddingLeft: 12 + n.depth * 14 }}
                  className={cx('flex w-full items-center gap-1.5 px-3 py-1 text-left text-[13px] text-ink hover:bg-panel2/60', openPath === n.path && 'bg-accent/10')}>
                  <FileText size={13} aria-hidden className={cx('shrink-0', isDoc(n.name) ? 'text-[#d9453b]' : 'text-faint')} /> <span className="truncate">{n.name}</span>
                </button>
              )}
            </li>
          ))}
        </ul>
      </div>
      <div className="min-h-0 overflow-auto p-5">
        {editable && !editing && (
          <div className="relative z-10 mb-3 flex items-center gap-2">
            <Button size="sm" icon={Pencil} onClick={() => setEditing({ path: openPath, text })} disabled={locked || !!busy}>Edit</Button>
            {locked && <span className="text-xs text-faint">{LOCKED_HINT}</span>}
          </div>
        )}
        {naming && <NewFile naming={naming} set={setNaming} onCreate={create} onCancel={() => setNaming(null)} />}
        {editing && <Editor editing={editing} set={setEditing} onSave={save} onCancel={() => setEditing(null)} busy={busy} />}
        {!editing && !naming && <>
          {!openPath && <p className="text-sm text-faint">Pick a file to open it.</p>}
          {openPath && !isDoc(openPath) && !isCsv(openPath) && !isLog(openPath) && !(sheets && isXlsx(openPath)) && !(docs && isDocx(openPath)) && <div className="mb-3 font-mono text-xs text-faint">{openPath}</div>}
          {openPath && sheets && isXlsx(openPath) && <XlsxSheet key={openPath} path={openPath} act={act} busy={busy} canEdit={canEditSheets} locked={locked} />}
          {openPath && docs && isDocx(openPath) && <DocxDoc key={openPath} path={openPath} act={act} busy={busy} canEdit={canEditDocs} locked={locked} />}
          {openPath && text == null && !(sheets && isXlsx(openPath)) && !(docs && isDocx(openPath)) && <p className="text-sm text-faint">Opening…</p>}
          {text?.error && <pre className="whitespace-pre-wrap font-mono text-[12.5px] text-ink">{text.error}</pre>}
          {typeof text === 'string' && (isDoc(openPath) ? <PdfPage name={openPath.split('/').pop()} text={text} />
            : isCsv(openPath) ? <CsvSheet name={openPath.split('/').pop()} text={text} />
            : isLog(openPath) && looksLikeLog(parseLog(text)) ? <LogView name={openPath.split('/').pop()} text={text} />
            : <pre className="whitespace-pre-wrap font-mono text-[12.5px] text-ink">{text}</pre>)}
        </>}
      </div>
    </div>
  )
}

// Markdown is laid out as a document page but keeps its `.md` name, the one mail, chat and the agent's tools use.
const isDoc = (name) => /\.md$/i.test(name || '')
const isCsv = (name) => /\.csv$/i.test(name || '')
const isLog = (name) => /\.log$/i.test(name || '')
const isXlsx = (name) => /\.xlsx$/i.test(name || '')
const isDocx = (name) => /\.docx$/i.test(name || '')
const isText = (name) => /\.(md|csv|txt)$/i.test(name || '')


// The code tool answers {success, output}, as an object or as its JSON text; null means saved.
function saveFailure(res) {
  const parsed = typeof res === 'string' ? (() => { try { return JSON.parse(res) } catch { return null } })() : res
  if (parsed && typeof parsed === 'object') return parsed.success === false ? String(parsed.output || 'the save failed') : null
  return /success['"]?\s*[:=]\s*false/i.test(String(res)) ? String(res) : null
}

function NewFile({ naming, set, onCreate, onCancel }) {
  return (
    <form className="flex max-w-xl flex-col gap-2" onSubmit={(e) => { e.preventDefault(); onCreate() }}>
      <label className="text-sm font-semibold text-strong" htmlFor="new-file-name">New file</label>
      <input id="new-file-name" autoFocus value={naming.name} placeholder="finance/notes.md"
        onChange={(e) => set({ name: e.target.value })}
        className="rounded-md border border-line bg-panel px-3 py-2 font-mono text-[12.5px] text-ink focus:outline-none focus:ring-2 focus:ring-accent/50" />
      <p className="text-xs text-faint">A path on the shared drive ending in .md, .txt or .csv. Missing folders are made.</p>
      {naming.error && <p className="text-sm text-bad">{naming.error}</p>}
      <div className="flex gap-2">
        <Button size="sm" variant="primary" type="submit">Create</Button>
        <Button size="sm" variant="ghost" type="button" onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  )
}

function Editor({ editing, set, onSave, onCancel, busy }) {
  return (
    <div className="flex h-full min-h-[360px] flex-col gap-2">
      <div className="font-mono text-xs text-faint">{editing.path}</div>
      {editing.error && <p className="rounded-md bg-bad/10 px-3 py-2 text-sm text-bad">{editing.error}</p>}
      <textarea value={editing.text} onChange={(e) => set({ ...editing, text: e.target.value, error: null })} spellCheck={false} readOnly={editing.saving}
        className="min-h-0 flex-1 rounded-md border border-line bg-panel p-3 font-mono text-[12.5px] text-ink focus:outline-none focus:ring-2 focus:ring-accent/50" />
      <div className="flex items-center gap-2">
        <Button size="sm" variant="primary" onClick={onSave} disabled={!!busy || editing.saving}>{editing.saving ? 'Saving…' : 'Save'}</Button>
        <Button size="sm" variant="ghost" onClick={onCancel} disabled={editing.saving}>Cancel</Button>
        <span className="ml-auto text-[11px] text-faint">Saving changes the file for everyone on the drive.</span>
      </div>
    </div>
  )
}
// The seat folder (the brief, START-HERE, the handbook) is already on the desktop as the papers.
const SEAT = '/seat'
export const isSeat = (path) => path === SEAT || path.startsWith(`${SEAT}/`)

function PdfPage({ name, text }) {
  return (
    <div className="-m-5 min-h-full bg-[#525659] pb-8">
      <div className="sticky top-0 flex items-center gap-2 bg-[#323639] px-4 py-1.5 text-xs text-[#e8eaed]">
        <FileText size={13} aria-hidden className="text-[#ff6b61]" /> {name}
        <span className="ml-auto text-[#9aa0a6]">Page 1 / 1</span>
      </div>
      <article className="mx-auto mt-6 max-w-[640px] bg-white px-12 pt-10 pb-14 text-[#202124] shadow-[0_2px_10px_rgba(0,0,0,0.45)] [&_*]:!text-[#202124]">
        <Markdown>{text}</Markdown>
      </article>
    </div>
  )
}
