import { forwardRef } from 'react'
import { cx } from '../../lib/cx.js'

const BASE =
  'inline-flex items-center justify-center gap-2 font-medium rounded-ctl border select-none cursor-pointer ' +
  'transition-colors duration-150 whitespace-nowrap ' +
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/70 focus-visible:ring-offset-2 focus-visible:ring-offset-bg ' +
  'disabled:opacity-45 disabled:cursor-not-allowed disabled:pointer-events-none ' +
  'active:translate-y-px'

// `text-bg` on primary is deliberate: accent is dark-on-paper / luminous-in-the-dark,
// so the canvas color is always the readable counter-color.
const VARIANTS = {
  primary: 'bg-accent text-bg border-transparent font-semibold shadow-card hover:brightness-110',
  default: 'bg-panel text-ink/90 border-line shadow-card hover:border-faint/70 hover:text-ink',
  subtle: 'bg-panel2 text-ink/85 border-transparent hover:bg-panel2/70 hover:text-ink',
  ghost: 'bg-transparent text-dim border-transparent hover:text-ink hover:bg-panel2/70',
  danger: 'bg-bad/10 text-bad border-bad/35 hover:bg-bad/20',
}

const SIZES = {
  sm: 'text-xs px-2.5 py-1.5',
  md: 'text-sm px-3.5 py-2',
  lg: 'text-sm px-5 py-2.5',
}

const Button = forwardRef(function Button(
  { variant = 'default', size = 'md', icon: Icon, className, children, ...props },
  ref,
) {
  return (
    <button ref={ref} className={cx(BASE, VARIANTS[variant] || VARIANTS.default, SIZES[size] || SIZES.md, className)} {...props}>
      {Icon && <Icon size={size === 'sm' ? 13 : 15} strokeWidth={2} aria-hidden />}
      {children}
    </button>
  )
})

export default Button
