import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { cx } from '../lib/cx.js'

// Markdown for text a MODEL wrote. react-markdown renders to React elements only — no raw HTML
// passthrough (no rehype-raw), so whatever the text contains becomes text nodes. Links are shown but
// not followed: a model's URL is a claim, not a destination. Sizes are the rail's, compact.
const COMPONENTS = {
  h1: (p) => <h3 className="text-[14px] font-semibold text-strong mt-3 mb-1 first:mt-0" {...p} />,
  h2: (p) => <h3 className="text-[13.5px] font-semibold text-strong mt-3 mb-1 first:mt-0" {...p} />,
  h3: (p) => <h4 className="text-[13px] font-semibold text-strong mt-2.5 mb-1 first:mt-0" {...p} />,
  h4: (p) => <h4 className="text-[13px] font-semibold text-strong mt-2 mb-1 first:mt-0" {...p} />,
  p: (p) => <p className="text-[13px] text-ink/90 leading-relaxed mb-2 last:mb-0" {...p} />,
  ul: (p) => <ul className="list-disc pl-4.5 mb-2 space-y-0.5 text-[13px] text-ink/90 last:mb-0" {...p} />,
  ol: (p) => <ol className="list-decimal pl-4.5 mb-2 space-y-0.5 text-[13px] text-ink/90 last:mb-0" {...p} />,
  li: (p) => <li className="leading-relaxed [&>p]:mb-0" {...p} />,
  a: ({ href, children }) => <span className="text-accent underline decoration-accent/40" title={href}>{children}</span>,
  strong: (p) => <strong className="font-semibold text-strong" {...p} />,
  code: ({ className, ...p }) => (
    <code className={cx('font-mono text-[12px] rounded px-1 py-[1px]', className ? 'block px-0 py-0 bg-transparent' : 'bg-panel2')} {...p} />
  ),
  pre: (p) => <pre className="font-mono text-[11.5px] bg-panel2 rounded-md border border-line px-2.5 py-2 mb-2 overflow-x-auto leading-snug last:mb-0" {...p} />,
  blockquote: (p) => <blockquote className="border-l-2 border-line pl-2.5 text-dim italic mb-2" {...p} />,
  table: (p) => <div className="overflow-x-auto mb-2"><table className="text-[12px] border-collapse" {...p} /></div>,
  th: (p) => <th className="border border-line/60 bg-panel2/50 px-2 py-1 text-left font-semibold text-strong" {...p} />,
  td: (p) => <td className="border border-line/50 px-2 py-1 text-ink/90 align-top" {...p} />,
  hr: () => <hr className="border-line my-2.5" />,
}

export default function Markdown({ children, className }) {
  return (
    <div className={cx('min-w-0 break-words', className)}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>{children}</ReactMarkdown>
    </div>
  )
}
