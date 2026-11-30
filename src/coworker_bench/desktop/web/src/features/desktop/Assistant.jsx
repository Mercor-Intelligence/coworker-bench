import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Loader2, Send, Wrench, X } from 'lucide-react'
import Markdown from '../../design/Markdown.jsx'
import { play } from '../../lib/api/index.js'
import { cx } from '../../lib/cx.js'
import { argRows, isBusy, toolLabel } from './assistantText.js'

// The assistant's window. The conversation lives on the server (desktop/assistant.py): the page
// sends one message, then polls. A step that would change the world waits for approval here.
const POLL_MS = 1500
const FOLLOW_SLACK_PX = 48

/** The agent's state, polled while it works. The desktop owns this query so the dock badge keeps
 * updating while the window is closed; the window reads the same cache. */
export function useAssistantState(session, enabled = true) {
  return useQuery({
    queryKey: ['play-assistant', session],
    queryFn: () => play.assistantState(session),
    enabled,
    refetchInterval: (q) => (isBusy(q.state.data) ? POLL_MS : false),
  })
}

// `front` says whether this window is the one in front (focus and follow the chat only then).
// `onActed(tool, args)` fires after an approved call ran, so the laptop's other apps re-look.
export default function AssistantApp({ session, log, front, onActed }) {
  const qc = useQueryClient()
  const state = useAssistantState(session)
  const steps = state.data?.steps || []
  const pending = state.data?.pending
  const busy = isBusy(state.data)
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [deciding, setDeciding] = useState(false)
  const [error, setError] = useState(null)
  const scroller = useRef(null)
  const input = useRef(null)

  // The window stays visible beside Mail, so it follows the conversation whether or not it is in front,
  // unless the person has scrolled up to read something earlier.
  const following = useRef(true)
  const onScroll = () => {
    const el = scroller.current
    if (el) following.current = el.scrollHeight - el.scrollTop - el.clientHeight < FOLLOW_SLACK_PX
  }
  useEffect(() => {
    if (following.current) scroller.current?.scrollTo({ top: scroller.current.scrollHeight })
    if (front && !busy && following.current) input.current?.focus()
  }, [front, steps.length, busy, pending?.id])

  const refresh = () => qc.invalidateQueries({ queryKey: ['play-assistant', session] })

  const ask = async () => {
    const text = draft.trim()
    if (!text || busy || sending) return
    setSending(true)
    setError(null)
    log('assistant-ask', { length: text.length, turn: (state.data?.turns || 0) + 1 })
    following.current = true
    try {
      await play.assistant(session, text)
      setDraft('')
      await refresh()
    } catch (e) {
      setError(String(e?.message || e))
    } finally {
      setSending(false)
    }
  }

  const decide = async (approve) => {
    if (!pending || deciding) return
    setDeciding(true)
    setError(null)
    log(approve ? 'assistant-approve' : 'assistant-decline', { tool: pending.tool })
    try {
      await play.assistantApprove(session, pending.id, approve)
      if (approve) onActed?.(pending.tool, pending.args)
      await refresh()
    } catch (e) {
      setError(String(e?.message || e))
    } finally {
      setDeciding(false)
    }
  }

  const onKey = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ask() }
  }

  return (
    <div className="flex h-full flex-col bg-panel text-ink">
      <div ref={scroller} onScroll={onScroll} className="min-h-0 flex-1 space-y-3 overflow-auto px-4 py-4 text-[13px] leading-snug">
        {steps.length === 0 && !state.isPending && (
          <p className="text-dim">I have your brief and the papers on your desktop, and I can read your mail, chat, calendar and files as they are right now. I don’t know how the day is judged. Anything I would send or change, you approve first. Closing this window keeps our conversation.</p>
        )}
        {steps.map((s) => <Step key={s.id} step={s} />)}
        {state.data?.status === 'thinking' && <div className="flex items-center gap-2 text-faint"><Loader2 size={14} className="animate-spin" aria-hidden /> working…</div>}
        {error && <p className="text-[12px] text-bad">{error}</p>}
      </div>
      {pending && <Approval pending={pending} deciding={deciding} onDecide={decide} />}
      <form onSubmit={(e) => { e.preventDefault(); ask() }} className="flex items-end gap-2 border-t border-line bg-panel2 px-3 py-2.5">
        <textarea ref={input} value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={onKey} rows={2} disabled={busy}
          placeholder={pending ? 'Approve or decline the action above first' : busy ? 'Working…' : 'Ask, or tell me what to do…'} aria-label="Message the assistant"
          className="min-h-[40px] flex-1 resize-none rounded-lg border border-line bg-panel px-3 py-2 text-[13px] text-ink placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-accent disabled:opacity-50" />
        <button type="submit" disabled={busy || sending || !draft.trim()} aria-label="Send"
          className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-[#2a2622] text-[#f3ead8] hover:bg-black disabled:opacity-40">
          <Send size={16} aria-hidden />
        </button>
      </form>
    </div>
  )
}

const APPROVAL_TEXT = { pending: 'waiting for your OK', approved: 'done with your OK', declined: 'declined' }

function Step({ step }) {
  if (step.kind === 'user') return <div className="ml-auto max-w-[88%] rounded-xl rounded-br-sm bg-[#2a2622] px-3 py-2 text-[#f3ead8]"><p className="whitespace-pre-wrap">{step.text}</p></div>
  if (step.kind === 'text') return <div className="max-w-[94%]"><Markdown>{step.text}</Markdown></div>
  if (step.kind === 'error') return <p className="text-[12px] text-bad">{step.text}</p>
  const rows = argRows(step.args)
  return (
    <details className="max-w-[94%] rounded-lg border border-line bg-panel2">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-1.5 text-[12px] text-dim">
        <Wrench size={12} aria-hidden className="shrink-0" />
        <span className="truncate">{toolLabel(step.tool, step.args)}</span>
        {step.approval && <span className={cx('ml-auto shrink-0 text-[10.5px] uppercase tracking-wide', step.approval === 'declined' ? 'text-bad' : 'text-[#a3690f]')}>{APPROVAL_TEXT[step.approval]}</span>}
        {step.error && <span className="ml-auto shrink-0 text-[10.5px] uppercase tracking-wide text-bad">failed</span>}
      </summary>
      <div className="space-y-2 border-t border-line px-3 py-2 text-[12px]">
        {rows.length > 0 && <dl className="space-y-1">{rows.map(([k, v]) => <div key={k}><dt className="text-faint">{k}</dt><dd className="whitespace-pre-wrap break-words text-ink">{v}</dd></div>)}</dl>}
        {step.result && <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-panel p-2 text-[11px] text-dim">{step.result}</pre>}
      </div>
    </details>
  )
}

// A held action: what the agent is about to do, in the words the app would use, and the two answers.
// The argument list is what scrolls; the buttons never leave the window.
function Approval({ pending, deciding, onDecide }) {
  return (
    <div className="flex max-h-[70%] min-h-0 shrink-0 flex-col border-t border-[#e8c48a] bg-[#fbf3e3] px-4 py-3 text-[13px] text-ink" role="group" aria-label="Approve this action">
      <div className="font-medium">Going to: {toolLabel(pending.tool, pending.args)}</div>
      <dl className="mt-2 min-h-0 flex-1 space-y-1.5 overflow-auto text-[12px]">
        {argRows(pending.args, Infinity).map(([k, v]) => <div key={k}><dt className="text-faint">{k}</dt><dd className="whitespace-pre-wrap break-words">{v}</dd></div>)}
      </dl>
      <div className="mt-3 flex shrink-0 items-center gap-2">
        <button type="button" onClick={() => onDecide(true)} disabled={deciding}
          className="flex items-center gap-1.5 rounded-lg bg-[#2a2622] px-3 py-1.5 text-[12.5px] font-semibold text-[#f3ead8] hover:bg-black disabled:opacity-50">
          <Check size={14} aria-hidden /> Approve
        </button>
        <button type="button" onClick={() => onDecide(false)} disabled={deciding}
          className="flex items-center gap-1.5 rounded-lg border border-line bg-panel px-3 py-1.5 text-[12.5px] text-ink hover:bg-panel2 disabled:opacity-50">
          <X size={14} aria-hidden /> Decline
        </button>
        <span className="ml-auto text-[11px] text-faint">Sends as you. No undo on mail.</span>
      </div>
    </div>
  )
}
