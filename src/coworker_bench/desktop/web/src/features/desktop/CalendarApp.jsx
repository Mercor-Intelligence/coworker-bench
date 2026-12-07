import { useEffect, useState } from 'react'
import { Plus, RefreshCw, Trash2 } from 'lucide-react'
import { Button } from '../../design/primitives/index.js'
import { cx } from '../../lib/cx.js'
import { LOCKED_HINT } from './Laptop.jsx'
import { atOffice } from './meetings.js'
import { officeOffset, wallTime } from './officeTime.js'
import { parseJson } from './toolText.js'

// The calendar as the agent's one calendar tool offers it: every action is
// `calendar({action: list|read|create|update|delete})`.
const TOOL = 'calendar_server_calendar'

const atOffset = (iso, off) => wallTime(Date.parse(atOffice(iso, off)), off)
const dayLabel = (day) => new Date(`${day}T00:00:00Z`).toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric', timeZone: 'UTC' })
const span = (ev, off) => {
  if (ev.start?.date) return { day: ev.start.date, time: 'All day' }
  const a = atOffset(ev.start?.dateTime, off)
  const b = atOffset(ev.end?.dateTime, off)
  return a ? { day: a.day, time: b ? `${a.time}–${b.time}` : a.time } : { day: '', time: '' }
}
const localInput = (iso, off) => { const a = atOffset(iso, off); return a ? `${a.day}T${a.time}` : '' }

export default function CalendarApp({ act, epoch, busy, clock, locked, onEvents }) {
  const off = officeOffset(clock?.virtual_now)
  const [events, setEvents] = useState(null)   // {list} | {raw}
  const [detail, setDetail] = useState(null)   // {event} | {raw}
  const [form, setForm] = useState(null)       // {id?, summary, start, end, location, description, attendees}
  const [error, setError] = useState(null)

  const call = async (request, why) => {
    setError(null)
    try {
      const text = await act(TOOL, { request }, why)
      const v = parseJson(text)
      if (v?.error) throw new Error(v.error)
      return { text, v }
    } catch (e) {
      if (!e.notified) setError(e.message)
      return null
    }
  }

  const load = async () => {
    const r = await call({ action: 'list', limit: 100 }, 'Checking calendar')
    if (r) setEvents(r.v?.list?.events ? { list: r.v.list.events } : { raw: String(r.text) })
    if (r?.v?.list?.events) onEvents?.(r.v.list.events)
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { load() }, [epoch])

  const open = async (id) => {
    setForm(null)
    const r = await call({ action: 'read', event_id: id }, 'Opening event')
    if (r) setDetail(r.v?.read?.event ? { event: r.v.read.event } : { raw: String(r.text) })
  }

  const edit = (ev) => setForm(ev ? {
    id: ev.id, summary: ev.summary || '', location: ev.location || '', description: ev.description || '',
    start: localInput(ev.start?.dateTime, off), end: localInput(ev.end?.dateTime, off),
    attendees: (ev.attendees || []).map((a) => a.email).join(', '),
  } : { summary: '', location: '', description: '', start: '', end: '', attendees: '' })

  const save = async () => {
    const f = form
    if (!f.summary.trim() || !f.start || !f.end) return setError('A title, a start and an end are needed.')
    const request = {
      action: f.id ? 'update' : 'create', ...(f.id ? { event_id: f.id } : {}),
      summary: f.summary, start_datetime: `${f.start}:00${off === 'Z' ? '+00:00' : off}`, end_datetime: `${f.end}:00${off === 'Z' ? '+00:00' : off}`,
      ...(f.location.trim() ? { location: f.location } : {}),
      ...(f.description.trim() ? { description: f.description } : {}),
      ...(f.attendees.trim() ? { attendees: f.attendees.split(',').map((x) => x.trim()).filter(Boolean) } : {}),
    }
    const r = await call(request, f.id ? 'Updating event' : 'Creating event')
    if (!r) return
    setForm(null)
    await load()
    const id = f.id || r.v?.create?.event_id
    if (id) open(id)
  }

  const remove = async (id) => {
    if (!window.confirm('Delete this event for everyone on it?')) return
    const r = await call({ action: 'delete', event_id: id }, 'Deleting event')
    if (r) { setDetail(null); load() }
  }

  const byDay = {}
  for (const ev of events?.list || []) (byDay[span(ev, off).day] ||= []).push(ev)
  const days = Object.keys(byDay).sort()
  // Tags only matter when more than one calendar is in view, which the list otherwise hides.
  const manyCalendars = new Set((events?.list || []).map((e) => e.calendar_id).filter(Boolean)).size > 1

  return (
    <div className="grid h-full min-h-0 grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="flex min-h-0 flex-col border-r border-line">
        <div className="flex items-center gap-1 border-b border-line px-3 py-2">
          <span className="text-sm font-semibold text-strong">Calendar</span>
          <span className="text-xs text-faint">times at UTC{off === 'Z' ? '' : off}</span>
          <button type="button" className="ml-auto rounded p-1 text-dim hover:bg-panel2 hover:text-ink" onClick={() => load()} disabled={!!busy} aria-label="Refresh" title="Refresh"><RefreshCw size={14} aria-hidden /></button>
          <button type="button" className="rounded p-1 text-dim hover:bg-panel2 hover:text-ink" onClick={() => { setDetail(null); edit(null) }} disabled={locked} aria-label="New event" title={locked ? LOCKED_HINT : 'New event'}><Plus size={15} aria-hidden /></button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto px-3 py-2">
          {!events && <p className="text-xs text-faint">Loading…</p>}
          {events?.raw && <pre className="whitespace-pre-wrap text-xs text-ink">{events.raw}</pre>}
          {events?.list?.length === 0 && <p className="text-xs text-faint">Nothing on the calendar.</p>}
          {days.map((day) => (
            <section key={day} className="mb-3">
              <h3 className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">{day ? dayLabel(day) : 'Undated'}</h3>
              <ul className="space-y-1">
                {byDay[day].sort((a, b) => String(a.start?.dateTime || a.start?.date).localeCompare(String(b.start?.dateTime || b.start?.date))).map((ev) => (
                  <li key={ev.id}>
                    <button type="button" onClick={() => open(ev.id)}
                      className={cx('flex w-full gap-3 rounded-md border-l-[3px] border-accent bg-accent/5 px-2.5 py-1.5 text-left hover:bg-accent/10', detail?.event?.id === ev.id && 'bg-accent/15')}>
                      <span className="w-[86px] shrink-0 font-mono text-[12px] tabular-nums text-dim">{span(ev, off).time}</span>
                      <span className="text-[13px] text-strong">{ev.summary || '(no title)'}</span>
                      {manyCalendars && ev.calendar_id && <span className="ml-auto shrink-0 self-center rounded bg-panel2 px-1.5 py-0.5 text-[10.5px] text-dim">{calendarName(ev.calendar_id)}</span>}
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      </div>
      <div className="min-h-0 overflow-auto p-5">
        {error && <p className="mb-3 rounded-md bg-bad/10 px-3 py-2 text-sm text-bad">{error}</p>}
        {form ? <EventForm f={form} set={setForm} onSave={save} onCancel={() => setForm(null)} busy={busy} off={off} />
          : detail?.raw ? <pre className="whitespace-pre-wrap text-xs text-ink">{detail.raw}</pre>
            : detail?.event ? <EventDetail ev={detail.event} off={off} onEdit={() => edit(detail.event)} onDelete={() => remove(detail.event.id)} locked={locked} />
              : <p className="text-sm text-faint">Pick an event to see it.</p>}
      </div>
    </div>
  )
}

// `calendar` is the shared team calendar; any other id is that person's own calendar (ical.py calendar_id_for).
export const calendarName = (id) => (id === 'calendar' ? 'Team calendar' : `${id.charAt(0).toUpperCase()}${id.slice(1)}’s calendar`)

function EventDetail({ ev, off, onEdit, onDelete, locked }) {
  const s = span(ev, off)
  return (
    <article>
      <h2 className="text-lg font-semibold text-strong">{ev.summary || '(no title)'}</h2>
      <p className="mt-1 text-sm text-dim">{s.day && dayLabel(s.day)} · {s.time}</p>
      <dl className="mt-3 grid grid-cols-[76px_1fr] gap-x-2 gap-y-1 text-[13px]">
        {ev.location && <><dt className="text-dim">Where</dt><dd className="text-ink">{ev.location}</dd></>}
        {ev.attendees?.length > 0 && <><dt className="text-dim">Who</dt><dd className="text-ink">{ev.attendees.map((a) => a.displayName || a.email).join(', ')}</dd></>}
        {ev.calendar_id && <><dt className="text-dim">Calendar</dt><dd className="text-ink">{calendarName(ev.calendar_id)}</dd></>}
      </dl>
      {ev.description && <pre className="mt-4 whitespace-pre-wrap font-sans text-[13.5px] leading-relaxed text-ink">{ev.description}</pre>}
      {locked ? <p className="mt-5 text-xs text-faint">{LOCKED_HINT}</p> : (
        <div className="mt-5 flex gap-2">
          <Button size="sm" onClick={onEdit}>Edit</Button>
          <Button size="sm" variant="ghost" icon={Trash2} onClick={onDelete}>Delete</Button>
        </div>
      )}
    </article>
  )
}

const INPUT = 'w-full rounded-md border border-line bg-panel px-2 py-1.5 text-sm text-ink focus:outline-none focus:ring-2 focus:ring-accent/50'

function EventForm({ f, set, onSave, onCancel, busy, off }) {
  const edit = (k) => (e) => set({ ...f, [k]: e.target.value })
  return (
    <div className="flex flex-col gap-2">
      <h2 className="text-sm font-semibold text-strong">{f.id ? 'Edit event' : 'New event'}</h2>
      <input className={INPUT} placeholder="Title" value={f.summary} onChange={edit('summary')} />
      <div className="grid grid-cols-2 gap-2">
        <label className="text-[11px] text-dim">Starts<input type="datetime-local" className={INPUT} value={f.start} onChange={edit('start')} /></label>
        <label className="text-[11px] text-dim">Ends<input type="datetime-local" className={INPUT} value={f.end} onChange={edit('end')} /></label>
      </div>
      <p className="text-[11px] text-faint">Times are at UTC{off === 'Z' ? '' : off}, the office’s clock.</p>
      {!f.id && <p className="text-[11px] text-faint">New events go on the shared team calendar, which everyone can see.</p>}
      <input className={INPUT} placeholder="Attendees (emails, comma-separated)" value={f.attendees} onChange={edit('attendees')} />
      <input className={INPUT} placeholder="Location" value={f.location} onChange={edit('location')} />
      <textarea className={cx(INPUT, 'min-h-[100px]')} placeholder="Description" value={f.description} onChange={edit('description')} />
      <div className="flex gap-2">
        <Button size="sm" variant="primary" onClick={onSave} disabled={!!busy}>{f.id ? 'Save changes' : 'Create'}</Button>
        <Button size="sm" variant="ghost" onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  )
}
