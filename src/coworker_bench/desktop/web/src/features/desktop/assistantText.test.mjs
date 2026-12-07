import test from 'node:test'
import assert from 'node:assert/strict'
import { argRows, isBusy, latestById, toolLabel } from './assistantText.js'

test('a tool reads as its app and its deed', () => {
  assert.equal(toolLabel('mail_server_send_email'), 'Mail · send email')
  assert.equal(toolLabel('chat_server_list_channels'), 'Chat · list channels')
  assert.equal(toolLabel('calendar_server_calendar', { request: { action: 'create' } }), 'Calendar · create')
  assert.equal(toolLabel('something_odd'), 'something odd')
})

test('argument rows skip empties and cut long text', () => {
  const rows = argRows({ to: 'dev@x', subject: '', body: 'y'.repeat(700), cc: null, meta: { a: 1 } })
  assert.deepEqual(rows.map(([k]) => k), ['to', 'body', 'meta'])
  assert.equal(rows[1][1].length, 601)
  assert.equal(argRows({ body: 'y'.repeat(700) }, Infinity)[0][1].length, 700)   // an approval card shows all of it
  assert.equal(rows[2][1], JSON.stringify({ a: 1 }, null, 1))
  assert.deepEqual(argRows({ input: { original_mail_id: 'm1', body: 'hi' } }), [['original_mail_id', 'm1'], ['body', 'hi']])
  assert.deepEqual(argRows({ request: { action: 'create' } }), [['action', 'create']])
})

test('busy covers thinking and waiting for approval', () => {
  assert.equal(isBusy({ status: 'thinking' }), true)
  assert.equal(isBusy({ status: 'awaiting' }), true)
  assert.equal(isBusy({ status: 'idle' }), false)
  assert.equal(isBusy(undefined), false)
})

test('a held call recorded twice shows once, as decided, in its place', () => {
  const rows = [{ id: 's1', kind: 'user' }, { id: 's2', kind: 'call', approval: 'pending' }, { question: 'old' }, { id: 's2', kind: 'call', approval: 'approved' }, { id: 's3', kind: 'text' }]
  assert.deepEqual(latestById(rows).map((r) => r.id || r.question), ['s1', 's2', 'old', 's3'])
  assert.equal(latestById(rows)[1].approval, 'approved')
})
