/** @type {import('tailwindcss').Config} */
// Colors are CSS-variable channels (`rgb(var(--c-x) / <alpha-value>)`) so opacity utilities
// (text-ink/90, bg-what/10) keep working AND the palette switches by SURFACE + theme.
// Values live ONLY in src/design/tokens.css (.surface-reading / .surface-control / html.dark).
const c = (name) => `rgb(var(--c-${name}) / <alpha-value>)`
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        bg: c('bg'),
        panel: c('panel'),
        panel2: c('panel2'),
        ink: c('ink'),
        dim: c('dim'),
        faint: c('faint'),
        line: c('line'),
        strong: c('strong'),
        accent: c('accent'),
        gold: c('gold'),
        who: c('who'),
        what: c('what'),
        where: c('where'),
        ci: c('ci'),
        ok: c('ok'),
        warn: c('warn'),
        bad: c('bad'),
        screen: c('screen'),
        screenfg: c('screen-fg'),
      },
      fontFamily: {
        display: ['var(--font-display)'],
        sans: ['var(--font-sans)'],
        mono: ['var(--font-mono)'],
      },
      borderRadius: {
        xl2: 'var(--radius-card)',
        ctl: 'var(--radius-ctl)',
      },
      boxShadow: {
        card: 'var(--shadow-card)',
        pop: 'var(--shadow-pop)',
      },
    },
  },
  plugins: [require('@tailwindcss/typography')],
}
