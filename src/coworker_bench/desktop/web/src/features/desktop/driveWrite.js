export const DRIVE_ROOT = '/filesystem'
// One shell argument is capped at 128 KiB (MAX_ARG_STRLEN); a command stays well under it.
const CHUNK_CHARS = 64 * 1024

// Path and text travel base64-encoded, so nothing the person typed is ever read by the shell.
const base64 = (text) => {
  const bytes = new TextEncoder().encode(text)
  let binary = ''
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(binary)
}

const decodeAndWrite = (root, path, source, create) => `python3 -c "import base64,os,sys
p=os.path.normpath('${root}/'+base64.b64decode('${base64(path.replace(/^\/+/, ''))}').decode())
if not p.startswith('${root}/'): sys.exit('outside the drive: '+p)
${create ? "if os.path.exists(p): sys.exit('already exists: '+p)\nos.makedirs(os.path.dirname(p),exist_ok=True)\n" : ''}open(p,'wb').write(base64.b64decode(${source}))
print('saved', p)"`

/**
 * The code-tool commands that write `text` to the drive file at `path`, run in order, refusing any path
 * outside `root`. A large file is staged in pieces under /tmp first, then decoded in one write. With
 * `create`, the file must not exist yet and its folders are made.
 */
export function writeCommands(path, text, root = DRIVE_ROOT, stamp = Date.now().toString(36), { create = false } = {}) {
  const encoded = base64(text)
  if (encoded.length <= CHUNK_CHARS) return [decodeAndWrite(root, path, `'${encoded}'`, create)]
  const staged = `/tmp/desktop-save-${stamp}.b64`
  const pieces = []
  for (let i = 0; i < encoded.length; i += CHUNK_CHARS) {
    pieces.push(`printf %s '${encoded.slice(i, i + CHUNK_CHARS)}' ${i ? '>>' : '>'} '${staged}'`)
  }
  return [...pieces, `${decodeAndWrite(root, path, `open('${staged}').read()`, create)} && rm -f '${staged}'`]
}

/** A typed name as a drive path: a text file the desktop can edit, not one already on the drive. */
export function newFilePath(typed, nodes) {
  const rel = String(typed || '').trim().replace(/^\/+/, '')
  if (!rel || rel.endsWith('/')) return { error: 'Type a file name, e.g. finance/notes.md' }
  if (!/\.(md|csv|txt)$/i.test(rel)) return { error: 'New files can be .md, .txt or .csv.' }
  if (rel.split('/').some((part) => part === '..' || part === '.' || !part)) return { error: 'That isn’t a valid path on the drive.' }
  const path = `/${rel}`
  if (nodes?.some((n) => n.path === path)) return { error: 'A file with that name is already on the drive. Open it to edit it.' }
  return { path }
}
