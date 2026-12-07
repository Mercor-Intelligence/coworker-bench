import { Fragment, useState } from 'react'
import Markdown from '../../design/Markdown.jsx'
import { cx } from '../../lib/cx.js'
import Avatar from './Avatar.jsx'

// The papers on the desktop beside the laptop: the kick-start you were handed and the seat folder,
// printed out, plus People and the drive guide, which the desktop assembles from the handbook, the seat's
// inbox and the drive: all things the agent reads too, gathered in one place for a person.
export default function Papers({ desktop }) {
  const seat = desktop.data?.seat || []
  const sheets = [{ id: 'brief', label: 'Your brief' }, ...seat.map((f) => ({ id: f.name, label: f.name.replace(/\.md$/, '') }))]
  const [top, setTop] = useState(null)
  const start = (seat.find((f) => /START-HERE/i.test(f.name)) || seat.find((f) => f.name === 'handbook.md'))?.name
  const shown = top ?? start ?? 'brief'
  const file = seat.find((f) => f.name === shown)

  return (
    <div className="flex h-full min-h-0 flex-col gap-4">
      <div className="relative min-h-0 flex-1" data-tour="papers">
        {/* the sheets underneath peek out at the top, one tab each */}
        <div className="flex gap-1 pl-2">
          {sheets.map((s) => (
            <button key={s.id} type="button" onClick={() => setTop(s.id)}
              className={cx('rounded-t-md px-2.5 pb-1 pt-1.5 text-[11px] shadow-sm',
                shown === s.id ? 'bg-[#fdfcf8] font-semibold text-[#2b2a26]' : 'bg-[#ebe7dc] text-[#6b675c] hover:bg-[#f3f0e8]')}>
              {s.label}
            </button>
          ))}
        </div>
        <article className="absolute inset-x-0 bottom-0 top-[26px] -rotate-[0.6deg] overflow-auto rounded-sm bg-[#fdfcf8] px-6 py-5 text-[#2b2a26] shadow-[0_10px_24px_-8px_rgba(60,40,10,0.45)]">
          {desktop.isPending && <p className="text-sm text-[#8a8577]">…</p>}
          {shown === 'brief' && desktop.data && <Brief data={desktop.data} />}
          {file && <div className={PAPER_MD}><Markdown>{file.text}</Markdown></div>}
        </article>
      </div>
    </div>
  )
}

// Paper is paper in both themes: the shared Markdown styles use theme ink, which goes light in dark mode.
const PAPER_MD = '[&_*]:!text-[#2b2a26]'

const kickFields = (text) => text.split('\n').filter((l) => l.trim()).map((l) => {
  const m = l.match(/^([^:]{1,24}):\s+(.*)$/)
  return m ? [m[1].trim(), m[2].trim()] : ['', l.trim()]
})

function Brief({ data }) {
  const kick = (data.kickstart || '').replace(/^Kick-start\s*\n+/, '')
  const me = kickFields(kick).find(([k]) => k === 'Identity')?.[1]
  // The agent's own brief, section by section, as written to a person. The kick-start sits under
  // "Who you are" when the brief has that section and at the top of the sheet otherwise; the desktop's
  // own notes (the laptop, people, the drive) follow "Access", else the last section.
  const brief = data.brief || []
  const kickUnder = brief.some((s) => s.heading === 'Who you are') ? 'Who you are' : null
  const notesAfter = brief.some((s) => s.heading === 'Access') ? 'Access' : brief.at(-1)?.heading
  const fields = (
    <dl className="mt-3 grid grid-cols-[90px_1fr] gap-x-2 gap-y-1 border-y border-[#e4dfd2] py-2">
      {kickFields(kick).map(([k, v], i) => <Fragment key={i}><dt className="text-[#8a8577]">{k}</dt><dd className="break-words">{v}</dd></Fragment>)}
    </dl>
  )
  return (
    <div className="space-y-4 text-[13px] leading-relaxed">
      {kickUnder === null && kick && <section>{fields}</section>}
      {brief.map((s, i) => (
        <Fragment key={s.heading || i}>
          <section>
            {s.heading && <h2 className="mb-1 text-[15px] font-semibold">{s.heading}</h2>}
            <div className={PAPER_MD}><Markdown>{s.body}</Markdown></div>
            {s.heading === kickUnder && fields}
          </section>
          {s.heading === notesAfter && <DesktopNotes data={data} me={me} />}
        </Fragment>
      ))}
      {brief.length === 0 && <DesktopNotes data={data} me={me} />}
    </div>
  )
}

function DesktopNotes({ data, me }) {
  return (
    <>
      <section>
        <h2 className="mb-1 text-[15px] font-semibold">Your computer</h2>
        <p>The laptop is all you have: no phone and no video calls. A meeting you are part of happens in writing, in
          chat or mail, and anything you would say on a call you say there.</p>
      </section>
      {data.people?.length > 0 && <People people={data.people} me={me} />}
      {data.drive?.length > 0 && <Drive files={data.drive} />}
    </>
  )
}

// Who is who, from the handbook's own lines and the senders in the seat's inbox: nothing the agent can't read.
function People({ people, me }) {
  const managers = people.filter((x) => x.manager)
  const named = people.filter((x) => !x.manager && x.from === 'handbook')
  const wrote = people.filter((x) => x.from === 'inbox')
  const row = (x) => (
    <li key={x.name} className="flex items-center gap-2">
      <Avatar name={x.name} size={22} />
      <span><b className="font-semibold">{x.name}</b>{x.detail && <span className="text-[#6b675c]">, {x.detail}</span>}</span>
    </li>
  )
  return (
    <section>
      <h2 className="mb-1 text-[15px] font-semibold">People</h2>
      {managers.length > 0 && <>
        <ul className="space-y-1">{managers.map(row)}</ul>
        {me && <p className="ml-[10px] mt-1 border-l-2 border-[#e4dfd2] pl-3 text-[#6b675c]">you report to them: <b className="font-semibold text-[#2b2a26]">{me.replace(/\s*<.*$/, '')} (you)</b></p>}
      </>}
      {named.length > 0 && <><p className="mt-2 text-[#6b675c]">In your handbook</p><ul className="mt-1 space-y-1">{named.map(row)}</ul></>}
      {wrote.length > 0 && <><p className="mt-2 text-[#6b675c]">Have written to you</p><ul className="mt-1 space-y-1">{wrote.map(row)}</ul></>}
    </section>
  )
}

function Drive({ files }) {
  return (
    <section>
      <h2 className="mb-1 text-[15px] font-semibold">What’s on the drive</h2>
      <ul className="space-y-1">
        {files.map((f) => (
          <li key={f.path}><span className="font-mono text-[12px]">{f.path}</span>{f.title && <span className="text-[#6b675c]">: {f.title}</span>}</li>
        ))}
      </ul>
    </section>
  )
}
