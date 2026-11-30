import { Link } from 'react-router-dom'
import { Loader2 } from 'lucide-react'
import { cx } from '../../lib/cx.js'

// After End my day: the day is saved, then graded the way an agent's run is, and the grade is shown
// check by check. Text from the grader is rendered as text.
const OUTCOME_LABEL = { pass: 'Passed', fail: 'Missed', ungradeable: 'Not graded' }
const OUTCOME_TONE = { pass: 'text-ok', fail: 'text-bad', ungradeable: 'text-faint' }

export default function Debrief({ state }) {
  const saving = state.status === 'ending'
  return (
    <div className="mx-auto max-w-2xl rounded-xl2 border border-line bg-panel p-8 shadow-card">
      <h1 className="text-lg font-semibold text-strong">Your day is done.</h1>
      {saving
        ? <><SavingLine /><p className="mt-1 text-xs text-faint">Keep this page open. The grade appears here when the grader finishes.</p></>
        : <p className="mt-2 text-sm text-dim">{state.failure ? `The day could not be saved: ${state.failure}` : 'Your day is saved.'}</p>}
      {!saving && state.grade && <Score grade={state.grade} />}
      <Link to="/" className="mt-6 inline-block rounded-lg bg-accent px-4 py-2 text-sm font-medium text-white hover:opacity-90">
        Back to the tasks
      </Link>
    </div>
  )
}

function Score({ grade }) {
  const rows = grade.checks || []
  const counted = rows.filter((c) => c.counts)
  const passed = counted.filter((c) => c.outcome === 'pass').length
  const unfinished = ['INCOMPLETE', 'ERROR', 'VOID'].includes(grade.overall)
  return (
    <section className="mt-6" aria-label="How your day was graded">
      {unfinished
        ? <div><span className="text-lg font-semibold text-strong">{grade.overall === 'VOID' ? 'This day was not graded' : 'The grader could not finish'}</span>
            <p className="mt-1 text-sm text-dim">{grade.error || 'Your day is saved, and `cb grade` can grade it again.'}</p></div>
        : <div className="flex items-baseline gap-3">
            <span className="text-2xl font-semibold tabular-nums text-strong">{counted.length ? `${passed} of ${counted.length}` : '—'}</span>
            <span className="text-sm text-dim">{counted.length ? 'checks passed' : 'nothing was graded'}</span>
            <span className="ml-auto font-mono text-xs text-faint">{grade.overall}</span>
          </div>}
      <ol className="mt-4 space-y-2">
        {rows.map((c) => <Check key={c.id} check={c} />)}
      </ol>
    </section>
  )
}

function Check({ check }) {
  const quotes = (check.quotes || []).map((q) => q?.quote).filter(Boolean)
  return (
    <li className="rounded-lg border border-line bg-panel2 px-4 py-3 text-sm">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className={cx('text-xs font-semibold uppercase tracking-wide', OUTCOME_TONE[check.outcome] || 'text-dim')}>{OUTCOME_LABEL[check.outcome] || check.outcome}</span>
        <span className="font-mono text-xs text-faint">{check.id}</span>
      </div>
      {check.must && <p className="mt-1 text-ink">{check.must}</p>}
      {(check.reasoning || quotes.length > 0) && (
        <details className="mt-2 text-xs text-dim">
          <summary className="cursor-pointer select-none text-faint">Why the grader decided that</summary>
          {check.reasoning && <p className="mt-1 whitespace-pre-wrap">{check.reasoning}</p>}
          {quotes.length > 0 && <ul className="mt-2 space-y-1 border-l-2 border-line pl-3">{quotes.map((q, i) => <li key={i} className="whitespace-pre-wrap">“{q}”</li>)}</ul>}
        </details>
      )}
    </li>
  )
}

// Saving is the snapshot plus the grader, which runs for minutes; say so, so nobody closes a working page.
function SavingLine() {
  return (
    <div className="mt-3 flex items-center gap-2 text-sm text-dim" role="status">
      <Loader2 size={16} className="animate-spin text-accent" aria-hidden />
      <span>Saving and grading your day. This takes a few minutes.</span>
    </div>
  )
}

/** The next task's page while the last one is still saving: it opens by itself once the save is done. */
export function Saving({ task }) {
  return (
    <div className="mx-auto max-w-xl rounded-xl2 border border-line bg-panel p-8 shadow-card">
      <h1 className="text-lg font-semibold text-strong">Saving your last task</h1>
      <p className="mt-1 font-mono text-xs text-faint">{task}</p>
      <SavingLine />
      <p className="mt-4 text-sm text-ink">Nothing is wrong. Your next task opens here by itself as soon as the save is done.</p>
    </div>
  )
}
