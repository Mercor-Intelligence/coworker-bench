import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useParams } from 'react-router-dom'
import { Button, ErrorState, Skeleton } from '../../design/primitives/index.js'
import { isConflict, play } from '../../lib/api/index.js'
import CalendarApp from './CalendarApp.jsx'
import ChatApp from './ChatApp.jsx'
import Debrief, { Saving } from './Debrief.jsx'
import FilesApp, { EDIT_TOOL } from './FilesApp.jsx'
import { SHEETS } from './XlsxSheet.jsx'
import { DOCS } from './docx.js'
import AssistantApp, { useAssistantState } from './Assistant.jsx'
import { APPS, Dock, HALVES, Laptop, MeetingNotice, MenuBar, Notification, Toast, Window } from './Laptop.jsx'
import MailApp from './MailApp.jsx'
import Papers from './Papers.jsx'
import Tour from './Tour.jsx'
import { useInteractionLog } from './recording.js'
import { officeOffset, wallTime } from './officeTime.js'
import { addressOf, parseJson } from './toolText.js'
import { minutesUntil, nextMeeting, timedEvents } from './meetings.js'
import { cx } from '../../lib/cx.js'
import { markTourSeen, tourSeen } from './tourSeen.js'
import { useStillHere } from './stillHere.js'

// The poll is also the server's sign of life, so it keeps running while the tab is hidden.
const POLL_MS = 3000
// A failed poll keeps the day on screen with a note; only this long without an answer replaces it.
const OFFLINE_MS = 60_000
// Skip stays off this long after a send: a coworker already answering finishes before the clock jumps.
const SKIP_HOLD_MS = 20_000
const DAY_END_WARNING_MIN = 15
// The desktop refuses a wait longer than its own cap (8 h); a working day is shorter anyway.
const MAX_WAIT_MIN = 8 * 60
const WAITING_NEXT = 'Sleeping until someone pings you'
const NOTHING_COMING = 'Nothing else is coming today.\n\nEnd your day now? Cancel keeps the desktop open: Wait moves the clock, and End my day finishes when you are ready.'
const WAITING_MINUTES = 'Letting time pass'
const CLOCK_MOVING = 'An earlier Wait or Sleep is still running. Your apps answer again when it stops.'
const HELD = Symbol('held')
const MEETING_NOTICE_WINDOW_MS = 30 * 60_000
const MEETING_NOTICE = 'Meetings happen in chat: write to the people in it in Chat or Mail. Nothing is said on a call unless someone writes it.'
// Mirrors `is_read_only` in desktop/session.py: Calendar is one tool whose action says read or write.
const isWrite = (tool, args) => (tool === 'calendar_server_calendar'
  ? !['list', 'read'].includes(args?.request?.action)
  : !/_(list|get|read|search)_|^await_next$|^wait$|^sign_off$|^__list__$/.test(tool))

const simClock = (clock) => (String(clock?.virtual_now || clock?.now || '').match(/T(\d{2}:\d{2})/) || [])[1] || '—'
// Ticks the last polled clock forward locally; every poll snaps it back to the server's.
function useLiveClock(clock, pace, moving) {
  const iso = clock?.virtual_now || clock?.now
  const [now, setNow] = useState(Date.now())
  const seenAt = useMemo(() => Date.now(), [iso]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!moving) return undefined
    const t = setInterval(() => setNow(Date.now()), 500)
    return () => clearInterval(t)
  }, [moving])
  const base = Date.parse(iso)
  if (Number.isNaN(base)) return simClock(clock)
  const at = base + (moving ? Math.max(0, now - seenAt) * pace : 0)
  return wallTime(at, officeOffset(iso)).time
}
function useCountdown(deadline) {
  const [, tick] = useState(0)
  const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
  useEffect(() => {
    if (left <= 0) return undefined
    const t = setInterval(() => tick((n) => n + 1), 1000)
    return () => clearInterval(t)
  }, [deadline]) // eslint-disable-line react-hooks/exhaustive-deps
  return left
}
const simDay = (clock) => {
  const m = String(clock?.virtual_now || clock?.now || '').match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (!m) return ''
  return new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC' })
}
// Which app a wake-up belongs to, read only from the words `await_next` returned.
const arrivedIn = (result, apps) => {
  const text = JSON.stringify(result ?? '').toLowerCase()
  const hit = ['chat', 'calendar', 'mail'].find((id) => apps.includes(id) && (text.includes(id) || (id === 'chat' && /channel|\bdm\b|message in/.test(text))))
  return hit || (apps.includes('mail') ? 'mail' : apps[0])
}
const field = (kickstart, name) => (kickstart || '').match(new RegExp(`^${name}:\\s+(.+)$`, 'm'))?.[1]?.trim() || ''

export default function Desktop() {
  const { taskId } = useParams()
  const qc = useQueryClient()
  const state = useQuery({ queryKey: ['play-state'], queryFn: () => play.state(''), refetchInterval: POLL_MS, refetchIntervalInBackground: true })
  const [starting, setStarting] = useState(null)
  const s = state.data
  const mine = s?.task === taskId

  const start = async () => {
    setStarting('pending')
    try {
      await play.start(taskId)
      await qc.invalidateQueries({ queryKey: ['play-state'] })
      setStarting(null)
    } catch (e) {
      setStarting(e)
    }
  }

  if (state.isPending) return <Frame><Skeleton className="h-[70vh] w-full rounded-xl2" /></Frame>
  const offline = state.isError && (!s || Date.now() - state.dataUpdatedAt > OFFLINE_MS)
  if (offline) return <Frame><ErrorState title="Couldn’t reach the desktop" error={state.error} onRetry={state.refetch} /></Frame>
  if (s.session && !mine && s.status === 'ending') return <Frame><Saving task={s.task} /></Frame>
  if (s.session && !mine && ['starting', 'active'].includes(s.status)) {
    return <Frame><ErrorState title="Another desktop is open" error={`This desktop is running ${s.task}. End it before starting a new task.`} /></Frame>
  }
  if (mine && s.status === 'active') return <Day key={s.session} session={s} assistant={!!s.assistant} reconnecting={state.isError} />
  if (mine && ['ending', 'ended'].includes(s.status)) return <Frame><Debrief state={s} /></Frame>
  if (mine && s.status === 'starting') return <Frame><Booting log={s.log} /></Frame>
  return (
    <Frame>
      <div className="mx-auto max-w-4xl rounded-xl2 border border-line bg-panel p-8 shadow-card">
        <p className="font-mono text-xs text-faint">{taskId}</p>
        <h1 className="mt-1 text-xl font-semibold text-strong">You’re taking over a desktop</h1>
        <ul className="mt-5 space-y-2 text-sm text-ink/90">
          <li><b>One working day in someone’s seat.</b> Everything you need is in the papers beside the laptop or on the laptop. Write to coworkers the way you would at work.</li>
          <li><b>Look around first.</b> After a short tour, nothing can be sent and the clock waits until you press <b>Start my day</b>. Keep this tab open: if it is closed for an hour before you start, the day is closed and you start it fresh.</li>
          <li><b>Stepping away pauses the day.</b> Once you’ve started, the office clock stops if this tab is closed or your computer sleeps, and picks up when you’re back.</li>
          <li><b>Coworkers take time to answer.</b> “Sleep until someone pings you” jumps to the next message, and ends the day if
            none is coming. “Wait” skips a set number of minutes.</li>
          <li><b>Meetings happen in Chat or Mail.</b> When one starts, write to the people in it. Something in person with
            no one to write to, such as lunch duty or a walk round the building, is time you are away: use “Wait” to pass it.</li>
          <li><b>Sending is final.</b> There is no undo.</li>
          {s.assistant && <li><b>An AI assistant is an app on your laptop.</b> It has your papers and can read your mail, chat, calendar and files as they stand, and act in them for you. Anything it would send or change waits for your approval first. It does not know how the day is graded. Closing its window keeps the conversation.</li>}
          <li><b>Press “End my day”</b> when you’re done. The day is saved and graded the way an agent’s is.</li>
        </ul>
        {s.status === 'error' && mine && <p className="mt-4 text-sm text-bad">The last start failed: {s.failure}</p>}
        {starting instanceof Error && <p className="mt-4 text-sm text-bad">{String(starting.message || starting)}</p>}
        <Button variant="primary" className="mt-6" onClick={start} disabled={starting === 'pending'}>
          {starting === 'pending' ? 'Starting…' : 'Start this task'}
        </Button>
      </div>
    </Frame>
  )
}

const Frame = ({ children }) => <div className="min-h-screen bg-bg px-6 py-8">{children}</div>

function Booting({ log }) {
  return (
    <div className="mx-auto max-w-xl rounded-xl2 border border-line bg-panel p-8 shadow-card">
      <h1 className="text-lg font-semibold text-strong">Setting up your desktop…</h1>
      <p className="mt-2 text-sm text-dim">This takes about a minute the first time.</p>
      {log && <pre className="mt-4 max-h-56 overflow-auto rounded-md bg-panel2 p-3 font-mono text-[11px] text-dim">{log}</pre>}
    </div>
  )
}

function Day({ session, assistant, reconnecting }) {
  const sid = session.session
  const qc = useQueryClient()
  const desktop = useQuery({ queryKey: ['play-desktop', sid], queryFn: () => play.desktop(sid), staleTime: Infinity })
  const tools = useQuery({ queryKey: ['play-tools', sid], queryFn: () => play.tools(sid), staleTime: Infinity })
  const toolNames = useMemo(() => tools.data?.result?.tools || tools.data?.tools || [], [tools.data])
  const apps = useMemo(() => [...Object.keys(APPS).filter((id) => APPS[id].server && toolNames.some((n) => n.startsWith(APPS[id].server))),
    ...(assistant ? ['assistant'] : [])], [toolNames, assistant])
  const canEditFiles = toolNames.includes(EDIT_TOOL)
  const sheets = toolNames.includes(SHEETS.read) && toolNames.includes(SHEETS.list)
  const canEditSheets = sheets && toolNames.includes(SHEETS.edit)
  const docs = toolNames.includes(DOCS.read)
  const canEditDocs = docs && toolNames.includes(DOCS.edit)
  const [busy, setBusy] = useState(null)
  // A wait started before a reload still runs on the server, so the page holds as if it started it.
  const movedHere = useRef(false)
  const held = busy ?? (!movedHere.current && session.waiting ? WAITING_MINUTES : null)
  // Calls overlap (a skip runs while the person opens chat); one finishing must not clear another.
  const inFlight = useRef(new Map())
  const callSeq = useRef(0)
  const [arrival, setArrival] = useState(null)
  const [refusal, setRefusal] = useState(null)
  const [epoch, setEpoch] = useState(0)
  const log = useInteractionLog(sid)
  useEffect(() => { if (assistant) log('assistant-shown') }, [assistant, log])
  const helper = useAssistantState(sid, assistant)
  const helperSteps = helper.data?.steps || []
  const helperSeen = useRef(null)   // steps seen with the window in front; the loaded transcript is the baseline
  useScreenAwake()
  useLeaveCheck(session.status === 'active')
  const briefing = session.phase === 'briefing'
  const [touring, setTouring] = useState(() => briefing && !tourSeen(sid))

  const [lastWrite, setLastWrite] = useState(0)
  const act = useCallback(async (tool, args, label) => {
    const call = ++callSeq.current
    inFlight.current.set(call, label || tool)
    setBusy(label || tool)
    try {
      const res = await play.act(sid, tool, args)
      if (res?.error) throw new Error(res.stderr || res.error)
      if (isWrite(tool, args)) setLastWrite(Date.now())
      return res?.result ?? res?.raw ?? ''
    } catch (e) {
      // A write whose answer never came back may still have landed, so it holds Skip like one that did.
      if (e.status >= 500 && isWrite(tool, args)) setLastWrite(Date.now())
      // Before Start my day the refusal is a desktop notice, not the app's own error line; `notified` tells the app.
      if (briefing && isConflict(e)) {
        setRefusal({ title: 'Your day hasn’t started', text: e.message, at: Date.now() })
        e.notified = true
      }
      throw e
    } finally {
      inFlight.current.delete(call)
      setBusy([...inFlight.current.values()].at(-1) ?? null)
      qc.invalidateQueries({ queryKey: ['play-state'] })
    }
  }, [qc, sid, briefing])

  // The calendar is read once when the day starts, as an agent's first look does, and again whenever the
  // Calendar app lists it, so Skip can see a meeting it would jump past. A Skip before any read has
  // landed reads it first.
  const [meetings, setMeetings] = useState([])
  const office = officeOffset(session.clock?.virtual_now)
  const calendarRead = useRef(false)
  const showMeetings = useCallback((events) => {
    calendarRead.current = true
    const timed = timedEvents(events, office)
    setMeetings(timed)
    return timed
  }, [office])
  const listMeetings = useCallback(async () => showMeetings(parseJson(
    await act('calendar_server_calendar', { request: { action: 'list', limit: 100 } }, 'Checking calendar'))?.list?.events), [act, showMeetings])
  const firstRead = useRef(false)
  useEffect(() => {
    if (briefing || firstRead.current || !apps.includes('calendar')) return
    firstRead.current = true
    listMeetings().catch(() => {})
  }, [briefing, apps, listMeetings])
  const [skipPast, setSkipPast] = useState(null)

  // No meeting runs by itself: when one starts the desktop says where it happens, once per meeting, even
  // when a wait jumped past its start. Only a meeting long over when the calendar is first read stays quiet.
  const announced = useRef(new Set())
  const [meetingNotice, setMeetingNotice] = useState(null)
  const known = useRef(new Set())
  useEffect(() => {
    const now = Date.parse(session.clock?.virtual_now)
    for (const m of meetings) {
      if (known.current.has(m.id)) continue
      known.current.add(m.id)
      if (now - Date.parse(m.start) >= MEETING_NOTICE_WINDOW_MS) announced.current.add(m.id)
    }
    const started = meetings.filter((m) => Date.parse(m.start) <= now && !announced.current.has(m.id))
    if (briefing || !started.length) return
    for (const m of started) announced.current.add(m.id)
    const m = started.at(-1)
    const at = wallTime(Date.parse(m.start), officeOffset(session.clock?.virtual_now))?.time
    setMeetingNotice({ title: `${m.summary}, ${at}`, text: MEETING_NOTICE })
  }, [meetings, session.clock?.virtual_now, briefing])

  // await_next with nothing owed to the person jumps to the end of the working day, as it does for a
  // model. A person cannot know that, so the first one of a day says it before it happens.
  const warnedSkip = useRef(false)
  // A clock move refused because one is already running (a wait from before a reload) says so on the desktop
  // instead of failing silently; any other failure still throws.
  const clockMove = async (move) => {
    try {
      const r = await move()
      movedHere.current = true   // only a move that ran: a refused one leaves the earlier wait holding the desktop
      return r
    } catch (e) {
      if (!isConflict(e)) throw e
      setRefusal({ title: 'The clock is already moving', text: CLOCK_MOVING, at: Date.now() })
      return HELD
    }
  }
  const waitForNext = async () => {
    const known = !calendarRead.current && apps.includes('calendar') ? await listMeetings().catch(() => meetings) : meetings
    const meeting = nextMeeting(known, session.clock?.virtual_now, session.clock?.end_time)
    if (meeting) return setSkipPast(meeting)
    await sleepUntilPinged()
  }
  const sleepUntilPinged = async () => {
    if (!warnedSkip.current) {
      if (!window.confirm('Sleep until someone pings you?\n\nThe clock jumps to the next message for you. If no message is coming, your working day ends.')) return
      warnedSkip.current = true
    }
    log('skip')
    const r = await clockMove(() => act('await_next', {}, WAITING_NEXT))
    if (r === HELD) return
    setEpoch((n) => n + 1)
    // A day with no set end answers `idle` and moves no time: nothing else is coming, so Sleep's promise
    // is to end the day.
    if (r?.status === 'idle') {
      if (window.confirm(NOTHING_COMING)) return endDay('skip-idle')
    }
    setArrival(r)
  }
  const waitMinutes = async (minutes) => {
    log('wait', { minutes })
    const r = await clockMove(() => act('wait', { seconds: minutes * 60 }, WAITING_MINUTES))
    if (r === HELD) return
    setArrival(r?.payload ? { status: 'event', payload: r.payload } : { status: 'waited', minutes })
    setEpoch((n) => n + 1)
  }
  const signedOff = useRef(false)
  const endDay = async (reason) => {
    log(reason)
    if (!signedOff.current) {
      await act('sign_off', {}, 'Signing off')
      signedOff.current = true
    }
    await log.flush?.()
    await play.end(sid)
    qc.invalidateQueries({ queryKey: ['play-state'] })
  }
  const signOff = async () => {
    if (!window.confirm('End your day? You can’t come back to this desktop afterwards.')) return
    await endDay('sign-off')
  }

  const kickstart = desktop.data?.kickstart || ''
  const identity = field(kickstart, 'Identity')
  const me = useMemo(() => ({ name: identity.replace(/\s*<.*$/, ''), address: addressOf(identity) }), [identity])
  const org = (field(kickstart, 'Position').match(/ at (.+?)\.?$/) || [])[1] || 'Work'

  const [open, setOpen] = useState([])   // windows on screen, last = in front
  const [opened, setOpened] = useState(false)
  useEffect(() => {
    if (opened || !tools.data || !apps.length) return   // the assistant is listed before the tools load; wait for both
    setOpened(true)
    setOpen([...(assistant ? ['assistant'] : []), apps.find((id) => id === 'mail') || apps.find((id) => id !== 'assistant') || apps[0]])
  }, [apps, opened, assistant, tools.data])
  // Dock badges. Mail counts its unopened messages; chat counts deliveries since it was last in
  // front. Both come from what the world already recorded, never from a call the person didn't make.
  const arrivals = session.arrivals || {}
  const [mailUnopened, setMailUnopened] = useState(0)
  // Held here, not in Mail, so closing the window does not forget what the person has opened.
  const [mailRead, setMailRead] = useState({})  // mail id → {mail} | {raw}
  const [mailSent, setMailSent] = useState({})  // original mail id → what the person sent on it
  const [chatSeen, setChatSeen] = useState(arrivals.chat || 0)
  const show = (id) => { log('open-app', { app: id }); setOpen((o) => [...o.filter((x) => x !== id), id]) }
  const hide = (id) => { log('close-app', { app: id }); setOpen((o) => o.filter((x) => x !== id)) }
  const front = open[open.length - 1]
  useEffect(() => { if (front === 'chat') setChatSeen(arrivals.chat || 0) }, [front, arrivals.chat])
  useEffect(() => {
    if (!helper.data) return
    if (helperSeen.current === null || front === 'assistant') helperSeen.current = helperSteps.length
  }, [helper.data, helperSteps.length, front])
  const helperUnread = helperSeen.current === null ? 0 : helperSteps.slice(helperSeen.current).filter((s) => s.kind !== 'user').length
  const badges = { mail: mailUnopened, chat: Math.max(0, (arrivals.chat || 0) - chatSeen),
    assistant: helper.data?.pending ? 1 : helperUnread }
  const halves = assistant ? { mail: HALVES.left, chat: HALVES.left, assistant: HALVES.right } : {}
  const epochFor = (id) => epoch + (arrivals[id] || 0)

  const running = session.clockPolicy === 'running'
  const [clockChange, setClockChange] = useState(false)
  const setPaused = async (paused) => {
    setClockChange(true)
    try {
      await play.clock(sid, { paused })
      await qc.invalidateQueries({ queryKey: ['play-state'] })
    } finally {
      setClockChange(false)
    }
  }
  const begin = async () => {
    log('start')
    await play.begin(sid)
    await qc.invalidateQueries({ queryKey: ['play-state'] })
  }
  const away = !briefing && session.awaySince != null
  const setAway = async (value) => {
    log(value ? 'away' : 'back')
    await play.away(sid, value)
    await qc.invalidateQueries({ queryKey: ['play-state'] })
  }
  const stillHere = useStillHere({
    active: running && !briefing && !away && !session.paused && !held,
    pace: session.pace,
    onUnanswered: () => { setAway(true).catch(() => {}) },
  })
  const moving = running && !session.paused && !away && !held
  const shown = useLiveClock(session.clock, session.pace || 0, moving)
  const skipHeld = useCountdown(lastWrite + SKIP_HOLD_MS)

  const minutesLeft = (Date.parse(session.clock?.end_time) - Date.parse(session.clock?.virtual_now)) / 60000
  const warned = useRef(false)
  const ending = useRef(false)
  useEffect(() => {
    if (briefing || Number.isNaN(minutesLeft)) return
    if (!warned.current && minutesLeft <= DAY_END_WARNING_MIN && minutesLeft > 0) {
      warned.current = true
      setRefusal({ title: `${DAY_END_WARNING_MIN} minutes left today`, text: 'When the office clock reaches the end of the day, your day ends and is saved, as if you pressed End my day.', at: Date.now() })
    }
    if (!ending.current && minutesLeft <= 0 && !held) {
      ending.current = true
      endDay('day-end').catch(() => { ending.current = false })
    }
  }, [minutesLeft, briefing, held]) // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className={cx('grid h-screen gap-8 overflow-hidden bg-[#cdb995] p-6',
        assistant ? 'grid-cols-[minmax(280px,20vw)_minmax(0,1fr)]' : 'grid-cols-[minmax(300px,26vw)_minmax(0,1fr)]')}
      style={{ backgroundImage: 'repeating-linear-gradient(90deg, rgba(0,0,0,0.025) 0 2px, transparent 2px 9px)' }}>
      <Papers desktop={desktop} />
      <div className="flex min-h-0 flex-col items-center justify-center gap-5">
        <div className="w-full">
        <Laptop menu={<MenuBar org={org} app={front} who={me.name} time={`${simDay(session.clock)}  ${shown}`} busy={held} />}>
          {/* Fixed order: moving a window's node to the end on focus would drop the click that focused it. */}
          {apps.filter((id) => open.includes(id)).map((id) => (
            <Window key={id} id={id} layer={open.indexOf(id)} onFocus={() => id !== front && show(id)} onClose={() => hide(id)} initialFrame={halves[id]}>
              {id === 'assistant' && <AssistantApp session={sid} log={log} front={front === 'assistant'}
                onActed={() => { setLastWrite(Date.now()); setEpoch((n) => n + 1); qc.invalidateQueries({ queryKey: ['play-state'] }) }} />}
              {id === 'mail' && <MailApp act={act} me={me} addressBook={desktop.data?.addressBook} epoch={epochFor('mail')} busy={held} onBadge={setMailUnopened} read={mailRead} setRead={setMailRead} sentOn={mailSent} setSentOn={setMailSent} now={shown} locked={briefing} />}
              {id === 'chat' && <ChatApp act={act} epoch={epochFor('chat')} busy={held} locked={briefing} me={me} offset={officeOffset(session.clock?.virtual_now)} />}
              {id === 'calendar' && <CalendarApp act={act} epoch={epochFor('calendar')} busy={held} clock={session.clock} locked={briefing} onEvents={showMeetings} />}
              {id === 'files' && <FilesApp act={act} epoch={epochFor('files')} busy={held} canEdit={canEditFiles} locked={briefing} sheets={sheets} canEditSheets={canEditSheets} docs={docs} canEditDocs={canEditDocs} />}
            </Window>
          ))}
          {meetingNotice && <MeetingNotice title={meetingNotice.title} text={meetingNotice.text} onClose={() => setMeetingNotice(null)} />}
          {refusal && <Toast key={refusal.at} title={refusal.title} text={refusal.text} onClose={() => setRefusal(null)} />}
          {arrival && <Notification result={arrival} onOpen={() => { show(arrivedIn(arrival, apps)); setArrival(null) }} onClose={() => setArrival(null)} />}
          <Dock apps={apps} open={open} onOpen={show} badges={badges} />
        </Laptop>
        </div>
        {briefing && !touring
          ? <Briefing time={shown} onStart={begin} onTour={() => { log('tour-replay'); setTouring(true) }} />
          : <DesktopClock shown={shown} busy={held} running={running} started={!briefing}
              paused={session.paused || away} pace={session.pace} changing={clockChange}
              onPause={() => { log(session.paused ? 'resume' : 'pause'); setPaused(!session.paused) }}
              onWaitForNext={waitForNext} onWaitMinutes={waitMinutes} onSignOff={signOff} skipHeld={skipHeld} />}
      </div>
      {skipPast && <SkipPastMeeting meeting={skipPast} clock={session.clock}
        onWait={() => { log('skip-meeting', { choice: 'wait' }); setSkipPast(null); waitMinutes(minutesUntil(session.clock?.virtual_now, skipPast.start)) }}
        onSkip={() => { log('skip-meeting', { choice: 'sleep' }); setSkipPast(null); warnedSkip.current = true; sleepUntilPinged() }}
        onCancel={() => { log('skip-meeting', { choice: 'cancel' }); setSkipPast(null) }} />}
      {reconnecting && <div className="fixed left-1/2 top-3 z-[70] -translate-x-1/2 rounded-full bg-black/75 px-3 py-1 text-xs text-white" role="status">Reconnecting…</div>}
      {touring && <Tour log={log} onDone={() => { log('tour-done'); markTourSeen(sid); setTouring(false) }} />}
      {stillHere.asking && !away && <StillHere onAnswer={() => { log('still-here'); stillHere.answer() }} />}
      {away && <Away since={session.awaySince} time={shown} onBack={() => setAway(false)} />}
    </div>
  )
}

function Briefing({ time, onStart, onTour }) {
  const [starting, setStarting] = useState(false)
  const go = async () => { setStarting(true); try { await onStart() } finally { setStarting(false) } }
  return (
    <div className="flex items-center gap-4 rounded-2xl bg-[#2a2622] px-5 py-3 text-[#f3ead8] shadow-[0_12px_24px_-10px_rgba(0,0,0,0.6)]">
      <div className="min-w-[150px] text-center">
        <div className="font-mono text-2xl tabular-nums leading-none">{time}</div>
        <div className="mt-1 text-[10.5px] uppercase tracking-wider text-[#b9ab90]">starts when you do</div>
      </div>
      <p className="max-w-[300px] text-[12px] leading-snug text-[#d9cdb5]">Look around: read your papers, mail and files. Nothing can be sent until you start. Keep this tab open.</p>
      <div className="h-10 w-px bg-white/15" aria-hidden />
      <button type="button" onClick={onTour} className="shrink-0 rounded-lg px-3 py-2 text-sm text-[#d9cdb5] ring-1 ring-white/15 hover:bg-white/10">
        Walkthrough
      </button>
      <button type="button" onClick={() => go()} disabled={starting}
        className="shrink-0 rounded-lg bg-[#f3ead8] px-4 py-2 text-sm font-semibold text-[#2a2622] hover:bg-white disabled:opacity-50">
        {starting ? 'Starting…' : 'Start my day'}
      </button>
    </div>
  )
}

// A computer set to sleep after a few idle minutes stays awake while someone reads. Refused or
// unsupported, going quiet still pauses the day.
function useScreenAwake() {
  useEffect(() => {
    let lock = null
    let gone = false
    const hold = async () => {
      if (document.visibilityState !== 'visible' || !navigator.wakeLock) return
      try {
        lock = await navigator.wakeLock.request('screen')
        if (gone) lock.release().catch(() => {})
      } catch {
        lock = null
      }
    }
    hold()
    document.addEventListener('visibilitychange', hold)
    return () => {
      gone = true
      document.removeEventListener('visibilitychange', hold)
      lock?.release().catch(() => {})
    }
  }, [])
}

function useLeaveCheck(live) {
  useEffect(() => {
    if (!live) return undefined
    const ask = (e) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', ask)
    return () => window.removeEventListener('beforeunload', ask)
  }, [live])
}

function StillHere({ onAnswer }) {
  return (
    <div className="fixed inset-0 z-[60] grid place-items-center bg-black/40 p-6" role="alertdialog" aria-labelledby="still-here-title">
      <div className="max-w-sm rounded-xl2 border border-line bg-panel p-6 text-center shadow-card">
        <h2 id="still-here-title" className="text-lg font-semibold text-strong">Are you still here?</h2>
        <p className="mt-2 text-sm text-dim">The office clock is running. If you don’t answer in 2 minutes, it stops until you’re back.</p>
        <Button className="mt-4" onClick={onAnswer} autoFocus>I’m here</Button>
      </div>
    </div>
  )
}

function Away({ since, time, onBack }) {
  const [returning, setReturning] = useState(false)
  const minutes = Math.max(1, Math.round((Date.now() / 1000 - since) / 60))
  const back = async () => { setReturning(true); try { await onBack() } finally { setReturning(false) } }
  return (
    <div className="fixed inset-0 z-[60] grid place-items-center bg-black/50 p-6" role="alertdialog" aria-labelledby="away-title">
      <div className="max-w-sm rounded-xl2 border border-line bg-panel p-6 text-center shadow-card">
        <h2 id="away-title" className="text-lg font-semibold text-strong">Your day is paused</h2>
        <p className="mt-2 text-sm text-dim">The office clock stopped at {time} about {minutes} min ago, while nobody was at the desktop. Nothing happens in the office until you’re back.</p>
        <Button className="mt-4" onClick={back} disabled={returning} autoFocus>{returning ? 'Picking up…' : 'I’m back'}</Button>
      </div>
    </div>
  )
}

// Time is not something the computer does, so its controls sit on the desktop, not on the screen.
// "Sleep until someone pings you" is the agent's `await_next`, "Wait" is its `wait(seconds)` and "End my
// day" is `sign_off`.
function DesktopClock({ shown, busy, running, started, paused, pace, changing, onPause, onWaitForNext, onWaitMinutes, onSignOff, skipHeld }) {
  const [minutes, setMinutes] = useState(15)
  const waiting = busy === WAITING_NEXT || busy === WAITING_MINUTES
  const blocked = !!busy || !started || (running && paused)
  const validMinutes = Number.isInteger(minutes) && minutes >= 1 && minutes <= MAX_WAIT_MIN
  const status = waiting ? 'waiting…'
    : !running ? '30 s per action'
      : !started ? 'starts when you do'
        : paused ? 'paused'
          : busy ? 'holds while the computer works'
            : `running · ${pace}× real time`
  return (
    <div data-tour="clock" className="flex items-center gap-4 rounded-2xl bg-[#2a2622] px-5 py-3 text-[#f3ead8] shadow-[0_12px_24px_-10px_rgba(0,0,0,0.6)]">
      <div className="min-w-[150px] text-center">
        <div className="font-mono text-2xl tabular-nums leading-none">{shown}</div>
        <div className="mt-1 text-[10.5px] uppercase tracking-wider text-[#b9ab90]">{status}</div>
      </div>
      {/* Resume frees a day that is paused; the day is not paused from here. */}
      {running && started && paused && (
        <button type="button" onClick={onPause} disabled={changing || waiting}
          className="rounded-lg px-3 py-2 text-sm text-[#d9cdb5] ring-1 ring-white/15 hover:bg-white/10 disabled:opacity-50">
          Resume
        </button>
      )}
      <div className="h-10 w-px bg-white/15" aria-hidden />
      <form data-tour="wait" onSubmit={(e) => { e.preventDefault(); if (validMinutes) onWaitMinutes(minutes) }}
        className={cx('flex items-stretch overflow-hidden rounded-lg bg-[#5b8f86] text-white',
          (blocked || !validMinutes) && 'opacity-50')}>
        <button type="submit" disabled={blocked || !validMinutes} className="py-2 pl-3.5 pr-1.5 text-sm font-medium hover:bg-white/10">
          Wait
        </button>
        <label className="flex items-center gap-1 py-2 pr-3.5 text-sm">
          <input type="number" min={1} max={MAX_WAIT_MIN} step={1} value={Number.isNaN(minutes) ? '' : minutes}
            onChange={(e) => setMinutes(e.target.valueAsNumber)} disabled={blocked} aria-label="Minutes to wait"
            className="w-12 rounded bg-white/20 px-1.5 py-0.5 text-center tabular-nums text-white outline-none focus:bg-white/30" />
          min
        </label>
      </form>
      <button type="button" data-tour="skip" onClick={onWaitForNext} disabled={blocked || skipHeld > 0}
        title="Jumps to the next message for you. If no message is coming, your working day ends."
        className="rounded-lg bg-[#f3ead8] px-3.5 py-2 text-left text-sm font-medium leading-tight text-[#2a2622] hover:bg-white disabled:opacity-50">
        {skipHeld > 0 ? 'Opens in a moment' : 'Sleep until someone pings you'}
        <span className="block text-[10.5px] font-normal text-[#6b604e]">{running && paused ? 'resume the clock to use this' : 'ends the day if none is coming'}</span>
      </button>
      <button type="button" data-tour="end" onClick={onSignOff} disabled={!!busy || !started}
        className="rounded-lg px-3 py-2 text-sm text-[#d9cdb5] hover:bg-white/10 disabled:opacity-50">
        End my day
      </button>
    </div>
  )
}

// Skip only wakes on a message, so it can jump past a meeting and whatever is due before it.
function SkipPastMeeting({ meeting, clock, onWait, onSkip, onCancel }) {
  const at = wallTime(Date.parse(meeting.start), officeOffset(clock?.virtual_now))?.time
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-[rgba(20,16,10,0.55)]" role="dialog" aria-modal="true" aria-label="Skip past a meeting">
      <div className="w-[400px] rounded-xl bg-[#fdfcf8] p-5 text-[#2b2a26] shadow-2xl">
        <h2 className="text-[15px] font-semibold">You have {meeting.summary} at {at}</h2>
        <p className="mt-2 text-[13px] leading-relaxed">
          Sleeping until someone pings you could jump past it, and past anything due before then. If no message is
          coming, your working day ends.
        </p>
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <button type="button" onClick={onWait} className="rounded-md bg-[#2a2622] px-3 py-1.5 text-[13px] font-medium text-[#f3ead8] hover:bg-black">
            Wait until {at}
          </button>
          <button type="button" onClick={onSkip} className="rounded-md px-3 py-1.5 text-[13px] ring-1 ring-[#d9d3c3] hover:bg-[#f3f0e8]">Sleep anyway</button>
          <button type="button" onClick={onCancel} className="ml-auto text-[12px] text-[#8a8577] hover:text-[#2b2a26]">Cancel</button>
        </div>
      </div>
    </div>
  )
}
