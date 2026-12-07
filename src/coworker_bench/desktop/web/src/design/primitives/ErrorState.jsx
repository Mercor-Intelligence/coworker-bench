import { AlertTriangle } from 'lucide-react'
import Button from './Button.jsx'
import { cx } from '../../lib/cx.js'

// Designed error: what broke + a retry. `error` may be an Error or a string.
export default function ErrorState({ title = 'Something went wrong', error, onRetry, className }) {
  const detail = error?.message || (typeof error === 'string' ? error : null)
  return (
    <div className={cx('flex flex-col items-center justify-center text-center py-14 px-6', className)}>
      <div className="w-12 h-12 rounded-xl2 border border-bad/35 bg-bad/10 flex items-center justify-center text-bad">
        <AlertTriangle size={20} strokeWidth={1.75} aria-hidden />
      </div>
      <div className="mt-4 font-display text-lg font-semibold text-strong">{title}</div>
      {detail && <div className="mt-1.5 text-sm text-dim max-w-sm font-mono break-words">{detail}</div>}
      {onRetry && (
        <div className="mt-5">
          <Button variant="default" size="sm" onClick={onRetry}>Retry</Button>
        </div>
      )}
    </div>
  )
}
