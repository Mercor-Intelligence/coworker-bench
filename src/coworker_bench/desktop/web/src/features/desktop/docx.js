// The documents tools the world mounts for a task with the documents app; the desktop calls the same ones an agent does.
export const DOCS = { read: 'docs_server_read_document_content', edit: 'docs_server_edit_content_text' }

const PARAGRAPH = /^\[(body\.p\.\d+)\](?: \(([^)]*)\))?: ?(.*)$/

/**
 * `read_document_content` as paragraphs {id, style, text} and the table lines it prints after them.
 * A paragraph's text may carry line breaks, so a line that starts nothing new continues the paragraph before it.
 */
export function parseDocx(text) {
  if (/^(File not found|Not a file|File path|Failed to read)/.test(text)) throw new Error(text)
  const paragraphs = []
  const tables = []
  let inBody = false
  for (const line of String(text).split('\n')) {
    const match = line.match(PARAGRAPH)
    if (match) {
      inBody = true
      paragraphs.push({ id: match[1], style: match[2] || null, text: match[3] })
    } else if (/^Table \[|^\s+\[body\.tbl/.test(line) || /^Tables:/.test(line) && inBody) {
      inBody = false
      tables.push(line)
    } else if (tables.length) {
      if (line.trim()) tables.push(line)
    } else if (inBody && !/^\s+Runs: /.test(line) && !/^-{10,}$|^={10,}$/.test(line)) {
      paragraphs[paragraphs.length - 1].text += `\n${line}`
    }
  }
  if (!paragraphs.length && !tables.length && !/Status: success/.test(text)) throw new Error(text)
  for (const p of paragraphs) p.text = p.text.replace(/\n+$/, '')
  return { paragraphs, tables }
}

/** `edit_content_text` answers a report whose status line says whether the edit landed. */
export const docxSaved = (text) => /Status: success/.test(String(text))
