import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { CornerUpLeft, CornerUpRight, Paperclip, PenSquare, RefreshCw, ReplyAll, Send, X } from 'lucide-react'
import { Button } from '../../design/primitives/index.js'
import { cx } from '../../lib/cx.js'
import Avatar from './Avatar.jsx'
import { isSeat } from './FilesApp.jsx'
import { LOCKED_HINT } from './Laptop.jsx'
import { chipOf, contactsIn, entryOf, joinField, mergeContacts, quotedHeaders, resolveRecipients, splitField, suggest } from './recipients.js'
import { TREE_DEPTH, conversationsOf, parseMail, parseMailList, parseTree } from './toolText.js'

// Mail as the agent's mail tools offer it: the inbox is `list_mails`, opening a conversation is
// `read_mail`, and each send is `send_mail`, `reply_mail`, `reply_all_mail` or `forward_mail`.
export default function MailApp({ act, me, addressBook, epoch, busy, onBadge, read, setRead, sentOn, setSentOn, now, locked }) {
  const [list, setList] = useState(null)
  const [openKey, setOpenKey] = useState(null)
  const [compose, setCompose] = useState(null)
  const [error, setError] = useState(null)
  const [sent, setSent] = useState(null)
  const [folder, setFolder] = useState('inbox')

  const refresh = async () => {
    setError(null)
    try {
      const text = await act('mail_server_list_mails', { limit: 50 }, 'Checking mail')
      const mails = parseMailList(text)
      setList(mails ? { mails } : { raw: String(text) })
    } catch (e) {
      if (!e.notified) setError(e.message)
    }
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { refresh() }, [epoch])

  const conversations = useMemo(() => (list?.mails ? conversationsOf(list.mails, me.address) : []), [list, me.address])
  const conversation = conversations.find((c) => c.key === openKey || c.messages.some((m) => m.id === openKey))
  const contacts = useMemo(() => mergeContacts(addressBook || [],
    contactsIn((list?.mails || []).flatMap((m) => [m.from, m.to])),
    contactsIn(Object.values(read).flatMap((r) => [r.mail?.from, r.mail?.to, r.mail?.cc, ...quotedHeaders(r.mail?.body)])))
    .filter((c) => c.address !== (me.address || '').toLowerCase()), [addressBook, list, read, me.address])

  // Opening a conversation reads each of its messages not yet read, oldest first, as a client shows them.
  // A half-written mail is kept with its conversation, so opening another mail to check something and
  // coming back finds it where it was left.
  const drafts = useRef({})
  const draftSeq = useRef(0)
  const draftKey = compose?.mode === 'new' ? 'new' : openKey
  const switchTo = (key) => {
    if (compose && draftKey) drafts.current[draftKey] = { compose, replyingTo }
    const kept = drafts.current[key]
    delete drafts.current[key]
    setCompose(kept?.compose || null); setReplyingTo(kept?.replyingTo || null)
    return !!kept
  }
  const open = (c) => {
    switchTo(c.key); setOpenKey(c.key); setSent(null)
    readUnread(c)
  }
  // Reading only: a draft being written in the open conversation stays.
  const reading = useRef(new Set())
  const readUnread = async (c) => {
    for (const m of c.messages) {
      if (read[m.id] || reading.current.has(m.id)) continue
      reading.current.add(m.id)
      try {
        const text = await act('mail_server_read_mail', { mail_id: m.id }, 'Opening mail')
        const mail = parseMail(text)
        setRead((r) => ({ ...r, [m.id]: mail ? { mail } : { raw: String(text) } }))
      } catch (e) {
        reading.current.delete(m.id)
        if (!e.notified) setError(e.message)
        return
      }
    }
  }
  // A reply that arrives in the conversation on screen is read as it lands, as an open thread shows it.
  // Only other people's: the person's own send is already on screen, and reading it would put a
  // read_mail on the trajectory they never made.
  useEffect(() => {
    if (conversation && conversation.theirs.some((m) => !read[m.id])) readUnread({ messages: conversation.theirs })
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list])

  const unopened = conversations.reduce((n, c) => n + c.theirs.filter((m) => !read[m.id]).length, 0)
  useEffect(() => { onBadge?.(unopened) }, [unopened, onBadge])

  // Each message carries its own Reply / Reply all / Forward, so any of them can be answered.
  const [replyingTo, setReplyingTo] = useState(null)
  const current = replyingTo
  const startCompose = (mode, entry = null) => {
    setReplyingTo(entry)
    const m = entry?.mail
    const subject = m?.subject || ''
    setSent(null)
    setCompose({
      id: (draftSeq.current += 1), mode, original: mode === 'new' ? undefined : m?.id,
      to: mode === 'forward' || mode === 'new' ? '' : m?.from || '',
      cc: '', bcc: '', body: '', attachments: [],
      subject: mode === 'new' ? '' : mode === 'forward' ? `Fwd: ${subject}` : subject.startsWith('Re:') ? subject : `Re: ${subject}`,
    })
  }

  const send = async () => {
    const c = compose
    const sentFrom = draftKey
    if (!c.body.trim() && c.mode !== 'forward') return setError('Write something before sending.')
    if ((c.mode === 'new' || c.mode === 'forward') && !c.to.trim()) return setError('Add a recipient.')
    if (c.mode === 'new' && !c.subject.trim()) return setError('Add a subject.')
    const fields = { to: resolveRecipients(c.to, contacts), cc: resolveRecipients(c.cc, contacts), bcc: resolveRecipients(c.bcc, contacts) }
    const unknown = Object.values(fields).flatMap((f) => f.unknown)
    if (unknown.length) return setError(`No address for ${unknown.map((u) => `“${u}”`).join(', ')}. Pick the person from the list or type their full email address.`)
    const list = (k) => fields[k].addresses
    const copies = { ...(c.cc.trim() ? { cc: list('cc') } : {}), ...(c.bcc.trim() ? { bcc: list('bcc') } : {}) }
    const files = c.attachments.length ? { attachments: c.attachments } : {}
    const call = {
      new: ['mail_server_send_mail', { input: { from_email: me.address, to_email: list('to'), subject: c.subject, body: c.body, ...copies, ...files } }],
      reply: ['mail_server_reply_mail', { input: { original_mail_id: c.original, body: c.body, ...files } }],
      replyAll: ['mail_server_reply_all_mail', { input: { original_mail_id: c.original, body: c.body, ...files } }],
      forward: ['mail_server_forward_mail', { input: { original_mail_id: c.original, to_email: list('to'), body: c.body || null, ...copies, ...files } }],
    }[c.mode]
    setError(null)
    try {
      const res = await act(call[0], call[1], 'Sending')
      // A partly bounced send went to the rest, so the draft goes; the bounce is shown as an error.
      const bounced = /NOT delivered/i.test(String(res))
      if (bounced) setError(String(res))
      // Sent is sent: if the person opened another mail meanwhile, the stashed copy goes too.
      delete drafts.current[sentFrom]
      setCompose((now) => (now?.id === c.id ? null : now))
      const sentTo = { ...c, to: list('to').join(', ') }
      const went = c.original ? addressee(sentTo, current?.mail, me) : [...list('to'), ...list('cc'), ...list('bcc')].join(', ')
      if (c.original) setSentOn((s) => ({ ...s, [c.original]: [...(s[c.original] || []), { mode: c.mode, to: went, body: c.body, attachments: c.attachments, at: now }] }))
      if (!bounced) { setSent({ to: went, at: now }); refresh() }
    } catch (e) {
      if (!e.notified) setError(e.message)
    }
  }

  // What the person sent here that the thread doesn't show yet: kept locally until the listed copy has
  // been read (their own sends are never read for them). A note-less forward has no body to match, so
  // it is matched by recipient instead.
  const listed = (item) => conversation.mine.some((m) => read[m.id] && (item.body.trim()
    ? (read[m.id].mail?.body || '').trim().startsWith(item.body.trim().slice(0, 60))
    : (m.to || '').includes(item.to)))
  const pending = conversation ? conversation.messages.flatMap((m) => sentOn[m.id] || []).filter((item) => !listed(item)) : []
  // What the row says about the person's part: from this session's sends, else from the list.
  const yourPart = (c) => {
    const local = c.messages.flatMap((m) => sentOn[m.id] || []).at(-1)
    if (local) return local.mode === 'forward' ? 'Forwarded' : 'Replied'
    if (!c.mine.length) return null
    if (!c.theirs.length) return 'Sent'
    return /^\s*fwd?\s*:/i.test(c.mine.at(-1).subject || '') ? 'Forwarded' : 'Replied'
  }

  const shown = folder === 'sent' ? conversations.filter((c) => c.mine.length) : conversations

  return (
    <div data-mail-window className="grid h-full min-h-0 grid-cols-[minmax(170px,32%)_minmax(0,1fr)]">
      <div className="flex min-h-0 flex-col border-r border-line">
        <div className="flex items-center gap-1 border-b border-line px-3 py-2">
          {[['inbox', 'Inbox'], ['sent', 'Sent']].map(([id, label]) => (
            <button key={id} type="button" onClick={() => setFolder(id)} aria-pressed={folder === id}
              className={cx('rounded px-1.5 py-0.5 text-sm', folder === id ? 'font-semibold text-strong' : 'text-dim hover:text-ink')}>{label}</button>))}
          <span className="truncate text-xs text-faint">{me.address}</span>
          <button type="button" className="ml-auto rounded p-1 text-dim hover:bg-panel2 hover:text-ink" onClick={() => refresh()} disabled={!!busy} aria-label="Refresh" title="Refresh">
            <RefreshCw size={14} aria-hidden />
          </button>
          <button type="button" className="rounded p-1 text-dim hover:bg-panel2 hover:text-ink" onClick={() => { if (compose?.mode === 'new') return; const kept = switchTo('new'); setOpenKey(null); if (!kept) startCompose('new') }} disabled={locked} aria-label="New message" title={locked ? LOCKED_HINT : 'New message'}>
            <PenSquare size={14} aria-hidden />
          </button>
        </div>
        <ul className="min-h-0 flex-1 overflow-auto">
          {!list && <li className="p-3 text-xs text-faint">Loading…</li>}
          {list?.raw && <li className="p-3"><pre className="whitespace-pre-wrap text-xs text-ink">{list.raw}</pre></li>}
          {list?.mails && shown.length === 0 && <li className="p-3 text-xs text-faint">{folder === 'sent' ? 'Nothing sent yet.' : 'No mail.'}</li>}
          {shown.map((c) => {
            const unread = c.theirs.some((m) => !read[m.id])
            return (
              <li key={c.key}>
                <button type="button" onClick={() => open(c)}
                  className={cx('flex w-full items-start gap-2.5 border-b border-line/60 px-3 py-2 text-left hover:bg-panel2/60', conversation?.key === c.key && 'bg-accent/10')}>
                  <Avatar name={c.latest.from} size={28} />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-baseline gap-1.5">
                      <span className={cx('truncate text-[13px] text-strong', unread && 'font-semibold')}>{c.subject || '(no subject)'}</span>
                      {c.messages.length > 1 && <span className="shrink-0 text-[11px] text-faint">{c.messages.length}</span>}
                      {yourPart(c) && <span className="ml-auto shrink-0 text-[10.5px] text-dim">{yourPart(c)}</span>}
                    </div>
                    <div className="truncate text-xs text-ink/80">{folder === 'sent' ? `To ${who(c.mine.at(-1).to, me)}` : who(c.latest.from, me)}</div>
                    <div className="truncate text-[11px] text-faint">{c.messages.at(-1).timestamp}</div>
                  </div>
                </button>
              </li>
            )
          })}
        </ul>
      </div>
      <div className="flex min-h-0 flex-col overflow-auto p-5">
        {error && <p className="mb-3 rounded-md bg-bad/10 px-3 py-2 text-sm text-bad">{error}</p>}
        {sent && <p className="mb-3 rounded-md bg-good/10 px-3 py-2 text-sm text-ink" role="status">Sent to {who(sent.to, me)}. <span className="text-dim">{sent.at} · it is in Sent.</span></p>}
        {compose?.mode === 'new' ? <Compose c={compose} set={setCompose} onSend={send} onCancel={() => setCompose(null)} busy={busy} contacts={contacts} act={act} />
          : conversation ? <>
            <h2 className="text-lg font-semibold text-strong">{conversation.subject || '(no subject)'}</h2>
            {conversation.messages.filter((m) => read[m.id] || !(pending.length && conversation.mine.includes(m))).map((m) => (read[m.id]
              ? <Reading key={m.id} entry={read[m.id]} me={me} onReply={compose ? null : (mode) => startCompose(mode, read[m.id])} locked={locked} />
              : <button key={m.id} type="button" onClick={() => readUnread({ messages: [m] })} disabled={!!busy}
                  className="mt-4 block w-full rounded-lg border border-dashed border-line px-4 py-2 text-left text-xs text-dim hover:border-accent hover:text-ink">
                  {conversation.mine.includes(m) ? `Your message to ${who(m.to, me)}: open it` : `New message from ${who(m.from, me)}: open it`}
                </button>))}
            {pending.map((item, i) => <SentInThread key={i} item={item} me={me} />)}
            {compose && <div className="mt-5 border-t border-line pt-4"><Compose c={compose} set={setCompose} onSend={send} onCancel={() => setCompose(null)} busy={busy} contacts={contacts} act={act} goesTo={who(addressee(compose, replyingTo?.mail, me), me)} /></div>}
          </>
            : <p className="m-auto text-sm text-faint">Pick a message to read it.</p>}
      </div>
    </div>
  )
}

function Reading({ entry, me, onReply, locked }) {
  if (entry.raw) return <pre className="mt-4 whitespace-pre-wrap text-sm text-ink">{entry.raw}</pre>
  const m = entry.mail
  return (
    <article className="mt-4 rounded-lg border border-line px-4 py-3">
      <div className="flex items-center gap-2.5">
        <Avatar name={me?.address && (m.from || '').includes(me.address) ? me.name : m.from} size={30} />
        <div className="min-w-0 text-xs text-dim">
          <div><span className="font-semibold text-strong">{who(m.from, me)}</span> to {who(m.to, me)}{m.cc && <>, cc {m.cc}</>}</div>
          <div>{m.timestamp}</div>
        </div>
      </div>
      {m.attachments && <p className="mt-2 text-xs text-dim">Files: <span className="text-ink">{m.attachments}</span></p>}
      <pre className="mt-3 whitespace-pre-wrap font-sans text-[14px] leading-relaxed text-ink">{m.body}</pre>
      {onReply && locked && <p className="mt-3 text-xs text-faint">{LOCKED_HINT}</p>}
      {onReply && !locked && (
        <div className="mt-3 flex gap-2">
          <Button size="sm" icon={CornerUpLeft} onClick={() => onReply('reply')}>Reply</Button>
          <Button size="sm" icon={ReplyAll} onClick={() => onReply('replyAll')}>Reply all</Button>
          <Button size="sm" icon={CornerUpRight} onClick={() => onReply('forward')}>Forward</Button>
        </div>
      )}
    </article>
  )
}

const who = (field, me) => (field || '').split(/,\s*/).map((a) => (me?.address && a.includes(me.address) ? `${me.name || a} (you)` : a)).join(', ')

const addresses = (field) => (field || '').split(/[,;]/).map((a) => a.replace(/\(.*?\)/g, '').trim()).filter(Boolean)

function addressee(c, original, me) {
  if (c.mode === 'forward') return c.to
  if (c.mode === 'reply') return original?.from || ''
  return [...new Set([original?.from, ...addresses(original?.to), ...addresses(original?.cc)])].filter((a) => a && a !== me.address).join(', ')
}

function SentInThread({ item, me }) {
  return (
    <section className="mt-4 rounded-lg border border-line bg-panel2/40 px-4 py-3">
      <div className="flex items-center gap-2 text-xs text-dim">
        <Avatar name={me.name || me.address} size={22} />
        <span className="font-semibold text-strong">{me.name || me.address} (you)</span>
        <span>{item.mode === 'forward' ? 'forwarded to' : 'to'} {item.to}</span>
        <span className="ml-auto">{item.at}</span>
      </div>
      {item.body && <pre className="mt-2 whitespace-pre-wrap font-sans text-[14px] leading-relaxed text-ink">{item.body}</pre>}
      {item.attachments?.length > 0 && <p className="mt-2 text-xs text-dim">Files: <span className="text-ink">{item.attachments.map((p) => p.split('/').pop()).join(', ')}</span></p>}
    </section>
  )
}

const INPUT = 'w-full rounded-md border border-line bg-panel px-2 py-1.5 text-sm text-ink focus:outline-none focus:ring-2 focus:ring-accent/50'


function Compose({ c, set, onSend, onCancel, busy, contacts, act, goesTo }) {
  const edit = (k) => (e) => set({ ...c, [k]: e.target.value })
  const recipient = (k, label) => <RecipientField label={label} value={c[k]} onChange={(value) => set({ ...c, [k]: value })} contacts={contacts} />
  const addressed = c.mode === 'new' || c.mode === 'forward'
  const title = { new: 'New message', reply: 'Reply', replyAll: 'Reply all', forward: 'Forward' }[c.mode]
  return (
    <div className="flex flex-col gap-2">
      <h2 className="text-sm font-semibold text-strong">{title}</h2>
      {addressed ? recipient('to', 'To')
        : <p className="text-xs text-dim">To <span className="text-ink">{goesTo}</span>. To write to other people, forward this or start a new message.</p>}
      {addressed && recipient('cc', 'Cc')}
      {addressed && recipient('bcc', 'Bcc')}
      {c.mode === 'new' && <input className={INPUT} placeholder="Subject" value={c.subject} onChange={edit('subject')} />}
      <textarea className={cx(INPUT, 'min-h-[220px]')} placeholder={c.mode === 'forward' ? 'Add a note (optional)' : 'Write your message'} value={c.body} onChange={edit('body')} />
      <Attachments paths={c.attachments} onChange={(attachments) => set({ ...c, attachments })} act={act} busy={busy} />
      <div className="flex items-center gap-2">
        <Button size="sm" variant="primary" icon={Send} onClick={onSend} disabled={!!busy}>Send</Button>
        <Button size="sm" variant="ghost" onClick={onCancel}>Discard</Button>
        <span className="ml-auto text-[11px] text-faint">Sending can’t be undone.</span>
      </div>
    </div>
  )
}

// One recipient line: each person a chip, the address book offered while typing. The field's value
// stays the comma-separated text `resolveRecipients` reads, so a typed address works without a pick.
function RecipientField({ label, value, onChange, contacts }) {
  const [open, setOpen] = useState(false)
  const { chosen, typing } = splitField(value)
  const options = open ? suggest(contacts, typing, chosen) : []
  const field = useRef(null)
  const place = useListPlacement(field, options.length > 0)
  const add = (entry) => onChange(joinField([...chosen, entry]))
  // An <input> drops line breaks from a paste, which would glue a multi-row paste into one address.
  const onPaste = (e) => {
    const pasted = e.clipboardData.getData('text')
    if (!/[\r\n]/.test(pasted)) return
    e.preventDefault()
    onChange(joinField(chosen, `${typing}${pasted.split(/\r?\n/).map((row) => row.trim()).filter(Boolean).join(', ')}`))
  }
  const onKeyDown = (e) => {
    if (['Enter', 'Tab'].includes(e.key) && typing.trim()) {
      e.preventDefault()
      add(options.length && !typing.includes('@') ? entryOf(options[0]) : typing.trim())
    } else if (e.key === 'Backspace' && !typing && chosen.length) onChange(joinField(chosen.slice(0, -1)))
  }
  return (
    <div>
      <div ref={field} className={cx(INPUT, 'flex flex-wrap items-center gap-1')}>
        <span className="text-xs text-dim">{label}</span>
        {chosen.map((entry, i) => {
          const chip = chipOf(entry, contacts)
          return (
            <span key={`${entry}-${i}`} title={chip.known ? entry : 'No address for this name'} className={cx('flex items-center gap-1 rounded-full px-2 py-0.5 text-xs', chip.known ? 'bg-accent/10 text-ink' : 'bg-bad/10 text-bad')}>
              {chip.label}
              <button type="button" aria-label={`Remove ${chip.label}`} onClick={() => onChange(joinField(chosen.filter((_, j) => j !== i), typing))}><X size={11} aria-hidden /></button>
            </span>
          )
        })}
        <input className="min-w-[10rem] flex-1 bg-transparent text-sm text-ink outline-none" aria-label={label} autoComplete="off"
          placeholder={chosen.length ? 'Add another person' : 'A name or an email address'} value={typing}
          onChange={(e) => onChange(joinField(chosen, e.target.value))} onKeyDown={onKeyDown} onPaste={onPaste}
          onFocus={() => setOpen(true)} onBlur={() => setOpen(false)} />
      </div>
      {options.length > 0 && place && (
        <ul style={place} className="fixed z-50 overflow-auto rounded-md border border-line bg-panel shadow-card">
          {options.map((p) => (
            <li key={p.address}>
              {/* mousedown, so the pick lands before the input's blur closes the list */}
              <button type="button" className="flex w-full items-baseline gap-2 px-2 py-1.5 text-left text-sm hover:bg-panel2" onMouseDown={(e) => { e.preventDefault(); add(entryOf(p)) }}>
                <span className="text-ink">{p.name || p.address}</span>{p.name && <span className="truncate text-xs text-faint">{p.address}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

// Where a field's suggestion list goes: fixed to the field's box, so a scrolling pane around the compose
// form can't clip it, and kept inside the mail window (not the browser), above the field when there is
// more room there, its height capped to the room it has.
const LIST_MAX_PX = 192
const LIST_GAP_PX = 4
function useListPlacement(ref, shown) {
  const [place, setPlace] = useState(null)
  useLayoutEffect(() => {
    if (!shown) return setPlace(null)
    const measure = () => {
      const box = ref.current?.getBoundingClientRect()
      if (!box) return
      const frame = ref.current.closest('[data-mail-window]')?.getBoundingClientRect()
        ?? { top: 0, bottom: window.innerHeight }
      const below = frame.bottom - box.bottom - LIST_GAP_PX * 2
      const above = box.top - frame.top - LIST_GAP_PX * 2
      const down = below >= LIST_MAX_PX || below >= above
      const room = Math.max(Math.min(LIST_MAX_PX, down ? below : above), 0)
      setPlace(down
        ? { left: box.left, width: box.width, top: box.bottom + LIST_GAP_PX, maxHeight: room }
        : { left: box.left, width: box.width, bottom: window.innerHeight - box.top + LIST_GAP_PX, maxHeight: room })
    }
    measure()
    window.addEventListener('resize', measure)
    window.addEventListener('scroll', measure, true)
    return () => { window.removeEventListener('resize', measure); window.removeEventListener('scroll', measure, true) }
  }, [ref, shown])
  return place
}


// Attach from drive: the drive's files from `get_directory_tree`, sent as the mail tools' `attachments`.
function Attachments({ paths, onChange, act, busy }) {
  const [files, setFiles] = useState(null)
  const [picking, setPicking] = useState(false)
  const [error, setError] = useState(null)
  const pick = async () => {
    setError(null)
    setPicking(true)
    if (files) return
    try {
      const text = await act('filesystem_server_get_directory_tree', { max_depth: TREE_DEPTH }, 'Opening the drive')
      setFiles((parseTree(text) || []).filter((n) => !n.dir && !isSeat(n.path)).map((n) => n.path))
    } catch (e) {
      if (!e.notified) setError(e.message)
      setPicking(false)
    }
  }
  const toggle = (path) => onChange(paths.includes(path) ? paths.filter((p) => p !== path) : [...paths, path])
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        {paths.map((p) => (
          <span key={p} className="inline-flex items-center gap-1 rounded-md bg-panel2 px-2 py-0.5 font-mono text-[11.5px] text-ink">
            <Paperclip size={11} aria-hidden /> {p}
            <button type="button" onClick={() => toggle(p)} aria-label={`Remove ${p}`} className="text-dim hover:text-ink"><X size={11} aria-hidden /></button>
          </span>
        ))}
        <Button size="sm" variant="ghost" icon={Paperclip} onClick={picking ? () => setPicking(false) : pick} disabled={!!busy}>
          {picking ? 'Done' : 'Attach from drive'}
        </Button>
      </div>
      {error && <p className="text-xs text-bad">{error}</p>}
      {picking && (
        <ul className="max-h-40 overflow-auto rounded-md border border-line bg-panel py-1">
          {!files && <li className="px-3 py-1 text-xs text-faint">Loading…</li>}
          {files?.length === 0 && <li className="px-3 py-1 text-xs text-faint">The drive is empty.</li>}
          {files?.map((p) => (
            <li key={p}>
              <label className="flex cursor-pointer items-center gap-2 px-3 py-0.5 font-mono text-[12px] text-ink hover:bg-panel2/60">
                <input type="checkbox" checked={paths.includes(p)} onChange={() => toggle(p)} /> {p}
              </label>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
