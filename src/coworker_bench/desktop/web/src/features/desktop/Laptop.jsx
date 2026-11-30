import { useEffect, useRef, useState } from 'react'
import { Bell, CalendarClock, CalendarDays, Clock3, FolderOpen, Loader2, Mail, MessageSquare, Maximize2, PanelLeft, PanelRight, Sparkles, X } from 'lucide-react'
import { cx } from '../../lib/cx.js'

// Everything inside the screen is the agent's world; no task, check or time control is drawn on it.
// `server` is the MCP server prefix an app's tools carry: an app is on the dock only when the seat
// was provisioned with it. The assistant has no server and is on the dock only when started with one.
export const APPS = {
  mail: { label: 'Mail', icon: Mail, tint: '#3a78e0', server: 'mail_server_' },
  chat: { label: 'Chat', icon: MessageSquare, tint: '#7b4bc4', server: 'chat_server_' },
  calendar: { label: 'Calendar', icon: CalendarDays, tint: '#d8553f', server: 'calendar_server_' },
  files: { label: 'Files', icon: FolderOpen, tint: '#4f9a5a', server: 'filesystem_server_' },
  assistant: { label: 'Assistant', icon: Sparkles, tint: '#2a2622', server: null },
}

// Before Start my day the world refuses writes, so the apps offer nothing to write in.
export const LOCKED_HINT = 'You can write once you press Start my day.'

// The screen's height leaves room for the desktop clock under it, so Start my day is never cut off.
const SCREEN_WIDTH = 'calc((100vh - 180px) * 1.6)'

export function Laptop({ menu, children }) {
  return (
    <div className="flex w-full flex-col items-center">
      <div className="rounded-[22px] bg-[#1b1c1f] p-[14px] pb-[18px] shadow-[0_30px_60px_-20px_rgba(0,0,0,0.55)]"
        style={{ width: `min(100%, ${SCREEN_WIDTH})` }}>
        <div className="relative mx-auto mb-[6px] h-[6px] w-[6px] rounded-full bg-[#33353a]" aria-hidden />
        <div className="relative overflow-hidden rounded-[6px] bg-[#25405f]" style={{ aspectRatio: '16 / 10' }}>
          {menu}
          <div className="absolute inset-x-0 bottom-0 top-[26px]">{children}</div>
        </div>
      </div>
      <div className="h-[14px] rounded-b-[14px] bg-gradient-to-b from-[#c9cbd0] to-[#9a9da4]"
        style={{ width: `min(100%, calc(${SCREEN_WIDTH} + 60px))` }} aria-hidden>
        <div className="mx-auto h-[5px] w-[120px] rounded-b-md bg-[#8a8d94]" />
      </div>
    </div>
  )
}

export function MenuBar({ org, app, time, who, busy }) {
  return (
    <div data-tour="menubar" className="absolute inset-x-0 top-0 z-30 flex h-[26px] items-center gap-4 bg-black/35 px-3 text-[12.5px] text-white backdrop-blur">
      <span className="font-semibold">{org}</span>
      {app && <span className="text-white/85">{APPS[app]?.label}</span>}
      <span className="ml-auto flex items-center gap-3 text-white/90">
        {busy && <Loader2 size={13} className="animate-spin" aria-label={busy} />}
        <span className="truncate">{who}</span>
        <span className="tabular-nums">{time}</span>
      </span>
    </div>
  )
}

export function Dock({ apps, open, onOpen, badges = {} }) {
  return (
    <div data-tour="dock" className="absolute bottom-2 left-1/2 z-30 flex -translate-x-1/2 gap-2 rounded-2xl border border-white/20 bg-white/25 px-2.5 py-2 backdrop-blur">
      {apps.map((id) => [id, APPS[id]]).map(([id, a]) => (
        <button key={id} type="button" onClick={() => onOpen(id)} title={a.label} aria-label={`Open ${a.label}`}
          className="relative flex h-11 w-11 items-center justify-center rounded-xl text-white shadow-md transition-transform hover:-translate-y-1"
          style={{ background: a.tint }}>
          <a.icon size={22} aria-hidden />
          {open.includes(id) && <span className="absolute -bottom-1.5 h-1 w-1 rounded-full bg-white" aria-hidden />}
          {badges[id] > 0 && <span className="absolute -right-1.5 -top-1.5 flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-[#e5484d] px-1 text-[11px] font-semibold leading-none text-white" aria-label={`${badges[id]} unread`}>{badges[id]}</span>}
        </button>
      ))}
    </div>
  )
}

// Where each app opens, as percentages of the screen: {x, y, w, h}. The frames are offset so two
// windows can be on screen at once.
const FRAMES = {
  mail: { x: 3, y: 4, w: 89, h: 80 },
  chat: { x: 6, y: 6, w: 89, h: 79 },
  calendar: { x: 12, y: 7, w: 78, h: 79 },
  files: { x: 9, y: 8, w: 88, h: 79 },
  assistant: { x: 52, y: 4, w: 46, h: 82 },
}
export const HALVES = { left: { x: 0.5, y: 1, w: 49.25, h: 86 }, right: { x: 50.25, y: 1, w: 49.25, h: 86 }, full: { x: 0.5, y: 1, w: 99, h: 86 } }
const WINDOW_Z = 10
const MIN_W = 28
const MIN_H = 30
const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi)

/** One app window: drag it by the title bar, resize it from the corner, or snap it to half the screen. */
export function Window({ id, layer = 0, onFocus, onClose, initialFrame, children }) {
  const a = APPS[id]
  const [frame, setFrame] = useState(initialFrame || FRAMES[id])
  const box = useRef(null)
  // Pointer moves become percentage deltas of the screen the window sits on.
  const track = (e, apply) => {
    e.preventDefault()
    const screen = box.current?.parentElement?.getBoundingClientRect()
    if (!screen) return
    const start = { px: e.clientX, py: e.clientY, frame }
    const move = (ev) => apply(start.frame, ((ev.clientX - start.px) / screen.width) * 100, ((ev.clientY - start.py) / screen.height) * 100)
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }
  const drag = (e) => onFocus() || track(e, (f, dx, dy) => setFrame({ ...f, x: clamp(f.x + dx, -f.w + 10, 90), y: clamp(f.y + dy, 0, 85) }))
  const resize = (e) => track(e, (f, dx, dy) => setFrame({ ...f, w: clamp(f.w + dx, MIN_W, 100 - f.x), h: clamp(f.h + dy, MIN_H, 100 - f.y) }))
  // The frame to go back to while the window fills the screen. A click's pointerdown starts a drag, so
  // "is it full" cannot be read off the frame: the second click of a double-click may already have moved it.
  const restore = useRef(null)
  const fill = () => { restore.current ??= frame; setFrame(HALVES.full) }
  const snap = (side) => (e) => {
    e.stopPropagation()
    if (side === 'full') return fill()
    restore.current = null
    setFrame(HALVES[side])
  }
  // Double-clicking the title bar fills the screen and, again, puts the window back, as on a desktop.
  const toggleFull = (e) => {
    if (e.target.closest('button')) return
    if (!restore.current) return fill()
    setFrame(restore.current)
    restore.current = null
  }
  return (
    <section ref={box} onMouseDown={onFocus} aria-label={a.label} data-app={id}
      style={{ left: `${frame.x}%`, top: `${frame.y}%`, width: `${frame.w}%`, height: `${frame.h}%`, zIndex: WINDOW_Z + layer }}
      className="absolute flex flex-col overflow-hidden rounded-[10px] border border-black/20 bg-panel shadow-[0_18px_40px_-12px_rgba(0,0,0,0.6)]">
      <div onPointerDown={drag} onDoubleClick={toggleFull} title="Drag to move · double-click to fill the screen" className="flex h-8 shrink-0 cursor-grab touch-none select-none items-center gap-2 border-b border-line bg-panel2 px-3 active:cursor-grabbing">
        <button type="button" onPointerDown={(e) => e.stopPropagation()} onClick={(e) => { e.stopPropagation(); onClose() }} aria-label={`Close ${a.label}`}
          className="group flex h-3 w-3 items-center justify-center rounded-full bg-[#ff5f57]">
          <X size={8} className="opacity-0 group-hover:opacity-70" aria-hidden />
        </button>
        <span className="mx-auto text-xs font-medium text-dim">{a.label}</span>
        <button type="button" onPointerDown={(e) => e.stopPropagation()} onClick={snap('left')} aria-label={`Put ${a.label} on the left half`} title="Left half"
          className="rounded p-0.5 text-faint hover:bg-panel hover:text-ink"><PanelLeft size={13} aria-hidden /></button>
        <button type="button" onPointerDown={(e) => e.stopPropagation()} onClick={snap('right')} aria-label={`Put ${a.label} on the right half`} title="Right half"
          className="rounded p-0.5 text-faint hover:bg-panel hover:text-ink"><PanelRight size={13} aria-hidden /></button>
        <button type="button" onPointerDown={(e) => e.stopPropagation()} onClick={snap('full')} aria-label={`Fill the screen with ${a.label}`} title="Full screen"
          className="rounded p-0.5 text-faint hover:bg-panel hover:text-ink"><Maximize2 size={12} aria-hidden /></button>
      </div>
      <div className="min-h-0 flex-1">{children}</div>
      <div onPointerDown={resize} aria-hidden title="Drag to resize"
        className="absolute bottom-0 right-0 h-4 w-4 cursor-nwse-resize touch-none bg-[linear-gradient(135deg,transparent_55%,rgba(0,0,0,0.28)_55%,rgba(0,0,0,0.28)_62%,transparent_62%,transparent_75%,rgba(0,0,0,0.28)_75%,rgba(0,0,0,0.28)_82%,transparent_82%)]" />
    </section>
  )
}

// The agent's words with the plumbing a person can't use taken out: message ids and bare addresses.
const tidy = (text) => text.replace(/\s*\((?:Mail|Message) ID:[^)]*\)/gi, '').replace(/\s*<[^<>\s]+@[^<>\s]+>/g, '').replace(/\s*\|\s*/g, '\n')

// What `await_next` or `wait` handed back, as a notification banner — the same words the agent receives.
// It does not say which app the item landed in unless the words do, so it opens nothing by itself.
const NOTIFICATION_MS = 8000

export function Notification({ result, onOpen, onClose }) {
  const status = result?.status
  // It sits over the apps' top-right corner, so it fades as a system notification does; the end of the day stays.
  const close = useRef(onClose)
  close.current = onClose
  useEffect(() => {
    if (status === 'day_complete') return undefined
    const timer = setTimeout(() => close.current(), NOTIFICATION_MS)
    return () => clearTimeout(timer)
  }, [result, status])
  const text = status === 'idle' ? 'Nothing else is coming today. Use Wait to move the clock, or End my day.'
    : status === 'day_complete' ? 'The working day is over.'
      : status === 'waited' ? `${result.minutes} min passed. Nothing new arrived.`
      : typeof result?.payload === 'string' ? tidy(result.payload.replace(/^New items? arrived for you:\s*/, ''))
        : typeof result === 'string' ? result : JSON.stringify(result)
  return (
    <Banner icon={Bell} title={status === 'event' ? 'Something arrived' : status === 'day_complete' ? 'Day over' : status === 'waited' ? 'Time passed' : 'Nothing new'} onClose={onClose}>
      <button type="button" onClick={onOpen} className="block w-full text-left">
        <pre className="max-h-40 overflow-auto whitespace-pre-wrap font-sans leading-snug">{text}</pre>
      </button>
    </Banner>
  )
}

const TOAST_MS = 6000

/** A banner that goes away by itself after a few seconds, or as soon as the person clicks elsewhere. */
export function Toast({ title, text, onClose }) {
  const box = useRef(null)
  const close = useRef(onClose)
  close.current = onClose
  useEffect(() => {
    const timer = setTimeout(() => close.current(), TOAST_MS)
    const away = (e) => { if (!box.current?.contains(e.target)) close.current() }
    document.addEventListener('pointerdown', away, true)
    return () => { clearTimeout(timer); document.removeEventListener('pointerdown', away, true) }
  }, [])
  return (
    <Banner boxRef={box} icon={Clock3} title={title} onClose={onClose} role="status">
      <p className="leading-snug">{text}</p>
    </Banner>
  )
}

// A meeting notice stays until dismissed and sits in the other corner, so the banner for what a wait
// brought cannot cover or close it.
export function MeetingNotice({ title, text, onClose }) {
  return (
    <Banner icon={CalendarClock} title={title} onClose={onClose} role="status" place="left-3 top-2">
      <p className="leading-snug">{text}</p>
    </Banner>
  )
}

function Banner({ boxRef, icon: Icon, title, onClose, role, place = 'right-3 top-2', children }) {
  return (
    <div ref={boxRef} role={role} className={cx('absolute z-40 w-[340px] rounded-xl border border-black/10 bg-white/95 p-3 text-[12.5px] text-[#1b1d26] shadow-xl backdrop-blur', place)}>
      <div className="mb-1 flex items-center gap-2">
        <span className="flex h-5 w-5 items-center justify-center rounded-md bg-[#1b1d26] text-white"><Icon size={12} aria-hidden /></span>
        <span className="font-semibold">{title}</span>
        <button type="button" onClick={onClose} className="ml-auto text-[#6b7280] hover:text-black" aria-label="Dismiss"><X size={13} aria-hidden /></button>
      </div>
      {children}
    </div>
  )
}
