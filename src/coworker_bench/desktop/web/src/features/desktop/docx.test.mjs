import test from 'node:test'
import assert from 'node:assert/strict'
import { docxSaved, parseDocx } from './docx.js'

const READ = `Document Content: /filesystem/Visitor system/Templates/Arrival email.docx
================================================================================

Status: success
Paragraphs in response: 4
Tables: 1
Images: 0

PAGINATION: Total 1 pages (use page_index 0 to 0)

================================================================================

Paragraphs:
--------------------------------------------------------------------------------
[body.p.0] (Heading 1): Arrival email
[body.p.1]: Dear guest,
[body.p.2]: Come to reception.
Second line of the same paragraph.
[body.p.3]: Welcome to Dunlow!
  Runs: [body.p.3.r.0]: "Welcome"(bold)

Table [body.tbl.0] (1 rows x 2 cols):
  [body.tbl.0.r.0.c.0]: Floor | [body.tbl.0.r.0.c.1]: 3
`

test('paragraphs keep their ids, styles and line breaks; run detail and tables stay out of the text', () => {
  const { paragraphs, tables } = parseDocx(READ)
  assert.deepEqual(paragraphs.map((p) => p.id), ['body.p.0', 'body.p.1', 'body.p.2', 'body.p.3'])
  assert.equal(paragraphs[0].style, 'Heading 1')
  assert.equal(paragraphs[2].text, 'Come to reception.\nSecond line of the same paragraph.')
  assert.equal(paragraphs[3].text, 'Welcome to Dunlow!')
  assert.equal(tables[0], 'Table [body.tbl.0] (1 rows x 2 cols):')
})

test('a read the tool refused is an error, not an empty document', () => {
  assert.throws(() => parseDocx('File not found: /filesystem/x.docx'), /File not found/)
})

test('an edit is saved only when the report says success', () => {
  assert.ok(docxSaved('Edited Content: /x.docx\n===\n\nStatus: success\nTarget: paragraph [body.p.3]'))
  assert.ok(!docxSaved('Identifier not found: body.p.99'))
})
