import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ErrorState, Skeleton } from '../../design/primitives/index.js'
import { play } from '../../lib/api/index.js'

// The tasks `cb desktop` was started with. A row shows the seat (who you would be), never the scenario:
// a task's scenario says what the day tests.
export default function DesktopIndex() {
  const listing = useQuery({ queryKey: ['play-tasks'], queryFn: play.tasks })
  return (
    <div className="min-h-screen bg-bg px-6 py-10">
      <div className="mx-auto max-w-3xl">
        <h1 className="text-2xl font-semibold text-strong">The desktop</h1>
        <p className="mt-2 text-sm text-dim">Play a task yourself, in the agent’s seat: one working day with the seat’s mail, chat, calendar and files. The day is graded the way an agent’s run is.</p>
        {listing.isPending && <Skeleton className="mt-6 h-40 w-full rounded-xl2" />}
        {listing.isError && <ErrorState title="Couldn’t load the tasks" error={listing.error} onRetry={listing.refetch} />}
        {listing.data?.coworkerKeyError && (
          <p className="mt-6 rounded-lg border border-bad/40 bg-bad/10 px-4 py-3 text-sm text-ink">
            The coworkers cannot answer yet: {listing.data.coworkerKeyError}. Set it in the shell that runs <code className="font-mono">cb desktop</code> and start it again.
          </p>
        )}
        <ul className="mt-6 space-y-3">
          {(listing.data?.tasks || []).map((t) => (
            <li key={t.task}>
              <Link to={`/desktop/${encodeURIComponent(t.task)}`} className="block rounded-xl2 border border-line bg-panel px-5 py-4 shadow-card hover:border-accent hover:no-underline">
                <span className="block text-[15px] font-semibold text-strong">{t.position || t.task}</span>
                <span className="mt-0.5 block text-sm text-dim">{t.name ? `You are ${t.name}.` : ''}</span>
                <span className="mt-1 block font-mono text-xs text-faint">{t.task}{t.played > 0 ? ` · played ${t.played}×` : ''}</span>
              </Link>
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}
