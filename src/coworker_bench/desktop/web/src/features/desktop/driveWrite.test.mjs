import test from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, mkdirSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { newFilePath, writeCommands } from './driveWrite.js'

const run = (commands) => { for (const c of commands) execFileSync('bash', ['-c', c], { stdio: 'pipe' }) }
const drive = () => { const root = mkdtempSync(join(tmpdir(), 'drive-')); mkdirSync(join(root, 'ecommerce')); return root }

test('a save writes the exact text, shell characters and all', () => {
  const root = drive()
  const text = "| Sat 11/7 | \"EA\" $HOME `id` 'q' — ü |\n"
  const commands = writeCommands('/ecommerce/send-queue.md', text, root)
  assert.equal(commands.length, 1)
  run(commands)
  assert.equal(readFileSync(join(root, 'ecommerce/send-queue.md'), 'utf8'), text)
})

test('a large file goes in pieces, each under the shell argument cap', () => {
  const root = drive()
  const text = 'sku,name,copy\n' + Array.from({ length: 6000 }, (_, i) => `${i},Wool sock ${i},"Warm — ü ${i}"`).join('\n')
  const commands = writeCommands('/ecommerce/catalog.csv', text, root, `t${process.pid}`)
  assert.ok(commands.length > 2)
  for (const c of commands) assert.ok(Buffer.byteLength(c) < 128 * 1024)
  run(commands)
  assert.equal(readFileSync(join(root, 'ecommerce/catalog.csv'), 'utf8'), text)
})

test('a path that climbs out of the drive is refused', () => {
  assert.throws(() => run(writeCommands('../../etc/passwd.md', 'x', drive())), /outside the drive/)
})

test('a new file makes its folders and never overwrites one already there', () => {
  const root = drive()
  run(writeCommands('/finance/q3/decision.md', '# Decision\n', root, 'n', { create: true }))
  assert.equal(readFileSync(join(root, 'finance/q3/decision.md'), 'utf8'), '# Decision\n')
  assert.throws(() => run(writeCommands('/finance/q3/decision.md', 'other', root, 'n', { create: true })), /already exists/)
  assert.equal(readFileSync(join(root, 'finance/q3/decision.md'), 'utf8'), '# Decision\n')
})

test('a new file name becomes a drive path only when it is a new text file inside the drive', () => {
  const nodes = [{ path: '/finance/q2-allocation-decision.md' }]
  assert.deepEqual(newFilePath(' finance/q3-allocation-decision.md ', nodes), { path: '/finance/q3-allocation-decision.md' })
  assert.match(newFilePath('finance/q2-allocation-decision.md', nodes).error, /already on the drive/)
  assert.match(newFilePath('finance/plan.docx', nodes).error, /\.md, \.txt or \.csv/)
  assert.match(newFilePath('../etc/x.md', nodes).error, /valid path/)
  assert.match(newFilePath('finance/', nodes).error, /file name/)
})
