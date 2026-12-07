import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Hash, RefreshCw, Send } from 'lucide-react'
import { Button } from '../../design/primitives/index.js'
import { cx } from '../../lib/cx.js'
import Avatar from './Avatar.jsx'
import { LOCKED_HINT } from './Laptop.jsx'
import { chatTime } from './officeTime.js'
import { parseJson } from './toolText.js'

// Chat as the agent's chat tools offer it: the channel list is `list_channels`, opening a channel is
// `get_channel_history`, and each send is `post_message`. The person cannot start or answer a thread,
// but coworkers can, so a root with replies is followed by `get_thread_replies`, shown read-only under
// it: history returns roots only, and a reply left unread there is a message the person never sees.
// Lists are re-read on open, on Refresh and after a wait, like the mail inbox.
const label = (ch) => (ch.id.startsWith('dm_') ? ch.id.slice(3).replace(/^\w/, (c) => c.toUpperCase()) : (ch.name || ch.id).replace(/^#/, ''))

export default function ChatApp({ act, epoch, busy, locked, me, offset }) {
  const [channels, setChannels] = useState(null)   // {list} | {raw}
  const [openId, setOpenId] = useState(null)
  const [history, setHistory] = useState({})       // channel → {messages} | {raw}
  const [replies, setReplies] = useState({})       // root message_id → {count, posts}
  // One draft per chat: a draft that followed the person into another chat was sent to the wrong person.
  const [drafts, setDrafts] = useState({})        // channel → unsent text
  const [sending, setSending] = useState(false)
  const sendingNow = useRef(false)                  // a second Enter lands before `sending` re-renders
  const [error, setError] = useState(null)
  const replyCounts = useRef({})                    // root message_id → reply_count already fetched

  const call = async (tool, args, why) => {
    setError(null)
    try {
      const text = await act(tool, { request: args }, why)
      return { text, v: parseJson(text) }
    } catch (e) {
      if (!e.notified) setError(e.message)
      return null
    }
  }

  const loadChannels = async () => {
    const r = await call('chat_server_list_channels', {}, 'Checking chat')
    if (r) setChannels(r.v?.groups ? { list: r.v.groups } : { raw: String(r.text) })
  }
  const loadHistory = async (id) => {
    const r = await call('chat_server_get_channel_history', { channel_id: id }, 'Opening chat')
    if (!r) return
    setHistory((h) => ({ ...h, [id]: r.v?.messages ? { messages: r.v.messages } : { raw: String(r.text) } }))
    // One at a time: each call sets and clears the desktop's busy flag, so overlapping ones would free the clock early.
    for (const m of r.v?.messages || []) if (m.reply_count > 0) await loadReplies(id, m)
  }
  const loadReplies = async (channelId, root) => {
    if (replyCounts.current[root.message_id] === root.reply_count) return
    replyCounts.current[root.message_id] = root.reply_count
    const r = await call('chat_server_get_thread_replies', { channel_id: channelId, post_id: root.message_id }, 'Opening chat')
    if (r?.v?.posts) setReplies((t) => ({ ...t, [root.message_id]: r.v.posts }))
    else delete replyCounts.current[root.message_id]
  }

  useEffect(() => {
    loadChannels()
    if (openId) loadHistory(openId)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [epoch])

  const open = (id) => {
    setOpenId(id)
    // Re-read on every open: a wait refreshes only the channel on screen, so another one's copy may be old.
    loadHistory(id)
  }

  const draft = drafts[openId] || ''
  const setDraft = (text) => setDrafts((d) => ({ ...d, [openId]: text }))
  const post = async () => {
    if (sendingNow.current || !draft.trim()) return
    const channel = openId
    sendingNow.current = true
    setSending(true)
    try {
      const r = await call('chat_server_post_message', { channel_id: channel, message: draft }, 'Sending')
      if (r) { setDrafts((d) => ({ ...d, [channel]: '' })); pinned.current = true; loadHistory(channel) }
    } finally {
      sendingNow.current = false
      setSending(false)
    }
  }

  const current = openId ? history[openId] : null
  const openLabel = openId ? label(channels?.list?.find((c) => c.id === openId) || { id: openId }) : ''
  // `get_channel_history` answers newest first; a chat reads oldest at the top, newest at the bottom.
  const messages = current?.messages ? [...current.messages].reverse() : null
  const scroller = useRef(null)
  const pinned = useRef(true)                       // the reader is at the newest message, so new ones keep them there
  const PINNED_PX = 40
  const onScroll = (e) => { const el = e.currentTarget; pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < PINNED_PX }
  useLayoutEffect(() => { pinned.current = true }, [openId])
  useLayoutEffect(() => {
    if (scroller.current && pinned.current) scroller.current.scrollTop = scroller.current.scrollHeight
  }, [openId, messages?.length, replies])
  return (
    <div className="grid h-full min-h-0 grid-cols-[minmax(140px,22%)_minmax(0,1fr)]">
      <div className="flex min-h-0 flex-col border-r border-line bg-panel2/50">
        <div className="flex items-center border-b border-line px-3 py-2">
          <span className="text-sm font-semibold text-strong">Chats</span>
          <button type="button" className="ml-auto rounded p-1 text-dim hover:bg-panel2 hover:text-ink" onClick={() => loadChannels()} disabled={!!busy} aria-label="Refresh" title="Refresh">
            <RefreshCw size={14} aria-hidden />
          </button>
        </div>
        <ul className="min-h-0 flex-1 overflow-auto py-1">
          {!channels && <li className="p-3 text-xs text-faint">Loading…</li>}
          {channels?.raw && <li className="p-3"><pre className="whitespace-pre-wrap text-xs text-ink">{channels.raw}</pre></li>}
          {channels?.list?.length === 0 && <li className="p-3 text-xs text-faint">No chats.</li>}
          {channels?.list?.map((ch) => (
            <li key={ch.id}>
              <button type="button" onClick={() => open(ch.id)}
                className={cx('flex w-full items-center gap-2 px-3 py-1.5 text-left text-[13px] hover:bg-panel2', openId === ch.id ? 'bg-accent/15 font-semibold text-strong' : 'text-ink')}>
                {ch.id.startsWith('dm_') ? <span className="h-2 w-2 rounded-full bg-good" aria-hidden /> : <Hash size={13} aria-hidden />}
                <span className="truncate">{label(ch)}</span>
                {ch.message_count != null && <span className="ml-auto text-[11px] text-faint">{ch.message_count}</span>}
              </button>
            </li>
          ))}
        </ul>
        <p className="border-t border-line px-3 py-2 text-[11px] leading-snug text-faint">Only these chats exist here. To reach anyone else, write to them in Mail.</p>
      </div>

      <div className="flex min-h-0 flex-col">
        {error && <p className="m-3 mb-0 rounded-md bg-bad/10 px-3 py-2 text-sm text-bad">{error}</p>}
        {!openId ? <p className="m-auto text-sm text-faint">Pick a chat to open it.</p> : <>
          <div className="border-b border-line px-4 py-2 text-sm font-semibold text-strong">{openLabel}</div>
          <div ref={scroller} onScroll={onScroll} className="flex min-h-0 flex-1 flex-col overflow-auto px-4 py-3">
            {!current && <p className="text-xs text-faint">Loading…</p>}
            {current?.raw && <pre className="whitespace-pre-wrap text-xs text-ink">{current.raw}</pre>}
            {messages?.length === 0 && <p className="text-xs text-faint">No messages yet.</p>}
            <ul className="mt-auto space-y-3">
              {messages?.map((m) => (
                <Message key={m.message_id} m={m} me={me} offset={offset}>
                  {replies[m.message_id]?.length > 0 && (
                    <ul className="mt-2 space-y-2 border-l-2 border-line pl-3" aria-label="Replies in thread">
                      {replies[m.message_id].map((p) => <Message key={p.message_id} m={p} me={me} offset={offset} />)}
                    </ul>
                  )}
                </Message>
              ))}
            </ul>
          </div>
          <Composer value={draft} onChange={setDraft} onSend={post} busy={busy || sending} locked={locked} to={openLabel} />
        </>}
      </div>

    </div>
  )
}

function Message({ m, me, offset, children }) {
  const mine = me && (m.creator_email === me.address || m.creator_name === me.name)
  return (
    <li className="flex gap-2.5">
      <Avatar name={m.creator_name || m.creator_email} />
      <div className="min-w-0">
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span className="text-[13px] font-semibold text-strong">{m.creator_name || m.creator_email}{mine && ' (you)'}</span>
          <span className="text-[11px] text-faint">{chatTime(m.created_date, offset)}</span>
        </div>
        <p className={cx('whitespace-pre-wrap text-[13.5px] leading-snug text-ink', m.is_deleted && 'italic text-faint')}>{m.is_deleted ? 'message deleted' : m.text}</p>
        {children}
      </div>
    </li>
  )
}

function Composer({ value, onChange, onSend, busy, locked, to }) {
  return (
    <div className="border-t border-line p-2.5">
      <div className="flex items-end gap-2 rounded-lg border border-line bg-panel px-2 py-1.5 focus-within:ring-2 focus-within:ring-accent/40">
        <textarea rows={2} value={value} onChange={(e) => onChange(e.target.value)} disabled={locked} placeholder={locked ? LOCKED_HINT : `Message ${to}`}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); onSend() } }}
          className="min-h-0 flex-1 resize-none border-0 bg-transparent text-[13px] text-ink focus:outline-none" />
        <Button size="sm" variant="primary" icon={Send} onClick={onSend} disabled={!!busy || locked || !value.trim()} aria-label="Send">Send</Button>
      </div>
      <p className="mt-1 text-[10.5px] text-faint">To <b className="font-semibold text-dim">{to}</b> · Enter sends · Shift+Enter for a new line</p>
    </div>
  )
}
