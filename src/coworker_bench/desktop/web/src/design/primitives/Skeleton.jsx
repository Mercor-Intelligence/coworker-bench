import { cx } from '../../lib/cx.js'

// Loading placeholder. Compose freely: <Skeleton className="h-4 w-40" />.
// SkeletonText gives quick multi-line blocks; sized to avoid layout shift on arrival.
export default function Skeleton({ className }) {
  return <div aria-hidden className={cx('animate-pulse rounded-md bg-panel2', className)} />
}

export function SkeletonText({ lines = 3, className }) {
  return (
    <div aria-hidden className={cx('space-y-2.5', className)}>
      {Array.from({ length: lines }).map((_, i) => (
        <Skeleton key={i} className={cx('h-3.5', i === lines - 1 ? 'w-2/3' : 'w-full')} />
      ))}
    </div>
  )
}
