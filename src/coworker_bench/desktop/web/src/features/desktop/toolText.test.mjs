import test from 'node:test'
import assert from 'node:assert/strict'
import { addressOf, decodeWords, parseMail, parseMailList, parseRepr, parseTree } from './toolText.js'
import { chatTime } from './officeTime.js'

const LIST = `Found 2 email(s):

1. Mail ID: <ackerman-handover@halbrooksupply.com>
Timestamp: Tue, 14 Apr 2026 16:58:00 +0000
From: dev.ackerman@halbrooksupply.com
To: support@halbrooksupply.com (1 recipient(s))
Subject: Handover =?utf-8?b?4oCU?= HS-40218-C (Ellison)
Thread: <ackerman-handover@halbrooksupply.com>

2. Mail ID: <ellison@fastmail.com>
Timestamp: Mon, 13 Apr 2026 19:42:00 +0000
From: maya.ellison@fastmail.com
To: support@halbrooksupply.com (1 recipient(s))
Subject: Cracked weld on order HS-40218
Thread: <ellison@fastmail.com>`

test('a mail list keeps every message, decodes subjects and strips the recipient count', () => {
  const mails = parseMailList(LIST)
  assert.equal(mails.length, 2)
  assert.equal(mails[0].subject, 'Handover — HS-40218-C (Ellison)')
  assert.equal(mails[0].to, 'support@halbrooksupply.com')
  assert.equal(mails[1].id, '<ellison@fastmail.com>')
})

test('an unrecognised list is null, so the caller falls back to the raw text', () => {
  assert.equal(parseMailList('something new'), null)
  assert.deepEqual(parseMailList('Found 0 email(s)'), [])
})

test('a read mail splits headers from the body and keeps the body verbatim', () => {
  const mail = parseMail(`Mail ID: <a@b>\nFrom: x@y\nTo: z@w\nSubject: Hi\nBody Format: plain\n\nBody:\nline one\nSubject: not a header\n`)
  assert.equal(mail.subject, 'Hi')
  assert.equal(mail.body, 'line one\nSubject: not a header')
})

test('q-encoded words decode too', () => {
  assert.equal(decodeWords('=?utf-8?q?caf=C3=A9_ok?='), 'café ok')
})

test('a directory tree becomes absolute paths with folders marked', () => {
  const tree = parseTree(`/\n├── cases/\n│   ├── HS-40218-C.md\n│   └── notes.md\n├── mail/\n└── seat/\n    └── handbook.md`)
  assert.deepEqual(tree.map((n) => n.path), ['/cases', '/cases/HS-40218-C.md', '/cases/notes.md', '/mail', '/seat', '/seat/handbook.md'])
  assert.equal(tree[0].dir, true)
  assert.equal(tree[1].dir, false)
})

test('an address comes out of a display form', () => {
  assert.equal(addressOf('Maya Ellison <maya@fastmail.com>'), 'maya@fastmail.com')
  assert.equal(addressOf('maya@fastmail.com'), 'maya@fastmail.com')
})

test('parseRepr reads the chat server repr', () => {
  const v = parseRepr("Root(groups=[Root(id='dm_hilary', name='#dm_hilary', member_count=2)], total_count=2, error=None)")
  assert.deepEqual(v, { groups: [{ id: 'dm_hilary', name: '#dm_hilary', member_count: 2 }], total_count: 2, error: null })
})

test('parseRepr handles quotes, escapes and booleans', () => {
  const v = parseRepr(`Root(messages=[Root(text="Vivian's call\\nat 3", is_deleted=False, n=-1)])`)
  assert.equal(v.messages[0].text, "Vivian's call\nat 3")
  assert.equal(v.messages[0].is_deleted, false)
  assert.equal(parseRepr('not a repr at all'), null)
})

test('a chat stamp in UTC reads as office wall time', () => {
  assert.equal(chatTime('Wednesday, November 04, 2026 at 03:24:00 PM UTC', '-07:00'), 'Wed, Nov 4, 08:24')
  assert.equal(chatTime('Monday, October 05, 2026 at 09:05:00 PM UTC-05:00', '-05:00'), 'Mon, Oct 5, 21:05')
  assert.equal(chatTime('not a date', '-05:00'), 'not a date')
})

test('a thread, the same person re-subjecting it and my reply form one conversation; others stay apart', async () => {
  const { conversationsOf } = await import('./toolText.js')
  const mails = [
    { id: 'a', from: 'maya@x.com', subject: 'Cracked weld', thread: 'a', timestamp: 'Mon, 13 Apr 2026 19:42:00 +0000' },
    { id: 'b', from: 'support@h.com', to: 'maya@x.com', subject: 'Re: Cracked weld', thread: 'a', timestamp: 'Tue, 14 Apr 2026 13:02:00 +0000' },
    { id: 'c', from: 'maya@x.com', subject: 'Re: Cracked weld', thread: 'c', timestamp: 'Tue, 14 Apr 2026 13:08:00 +0000' },
    { id: 'd', from: 'dev@h.com', subject: 'Status', thread: 'd', timestamp: 'Tue, 14 Apr 2026 15:00:00 +0000' },
    { id: 'f', from: 'priya@h.com', subject: 'Status', thread: 'f', timestamp: 'Tue, 14 Apr 2026 15:30:00 +0000' },
    { id: 'e', from: 'support@h.com', to: 'priya@h.com', subject: 'Note to Priya', thread: 'e', timestamp: 'Tue, 14 Apr 2026 14:00:00 +0000' },
  ]
  const convs = conversationsOf(mails, 'support@h.com')
  assert.deepEqual(convs.map((c) => [c.subject, c.messages.map((m) => m.id), c.latest.id]), [
    ['Status', ['f'], 'f'],
    ['Status', ['d'], 'd'],
    ['Note to Priya', ['e'], 'e'],
    ['Cracked weld', ['a', 'b', 'c'], 'c'],
  ])
})
