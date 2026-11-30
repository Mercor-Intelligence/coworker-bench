import test from 'node:test'
import assert from 'node:assert/strict'
import { contactsIn, mergeContacts, resolveRecipients } from './recipients.js'

const BOOK = [{ name: 'Sierra Calderon', address: 'sierra.calderon@fennickrowe.com' }, { name: 'Hilary Baker', address: 'hilary.baker@fennickrowe.com' }]

test('a name resolves to its one address, an address passes through', () => {
  assert.deepEqual(resolveRecipients('sierra calderon, cody.fowler@halvorsenoutdoor.com', BOOK),
    { addresses: ['sierra.calderon@fennickrowe.com', 'cody.fowler@halvorsenoutdoor.com'], unknown: [] })
})

test('a name nobody has, or a picked "Name <address>" entry', () => {
  assert.deepEqual(resolveRecipients('Sierra, Hilary Baker <hilary.baker@fennickrowe.com>', BOOK),
    { addresses: ['hilary.baker@fennickrowe.com'], unknown: ['Sierra'] })
})

test('contacts come from header fields and merge by address', () => {
  const seen = contactsIn(['Kevin Mata <Kevin.Mata@x.com>', 'kevin.mata@x.com, julie@x.com (1 recipient(s))'])
  assert.deepEqual(mergeContacts(seen, [{ name: 'Julie Jenkins', address: 'julie@x.com' }]),
    [{ name: 'Julie Jenkins', address: 'julie@x.com' }, { name: 'Kevin Mata', address: 'kevin.mata@x.com' }])
})

test('a field splits into finished entries and the one being typed', async () => {
  const { splitField, joinField } = await import('./recipients.js')
  assert.deepEqual(splitField('Hilary Baker <hilary.baker@fennickrowe.com>, sie'), { chosen: ['Hilary Baker <hilary.baker@fennickrowe.com>'], typing: 'sie' })
  assert.deepEqual(splitField('a@x.com, '), { chosen: ['a@x.com'], typing: '' })
  assert.equal(joinField(['a@x.com', 'b@x.com'], 'c'), 'a@x.com, b@x.com, c')
  assert.deepEqual(resolveRecipients(joinField(['a@x.com', 'Hilary Baker']), BOOK).addresses, ['a@x.com', 'hilary.baker@fennickrowe.com'])
})

test('suggestions match name or address and leave out who is already in the field', async () => {
  const { suggest, entryOf, chipOf } = await import('./recipients.js')
  assert.deepEqual(suggest(BOOK, 'bak', []).map((c) => c.name), ['Hilary Baker'])
  assert.deepEqual(suggest(BOOK, '', [entryOf(BOOK[1])]).map((c) => c.name), ['Sierra Calderon'])
  assert.deepEqual(chipOf('hilary.baker@fennickrowe.com', BOOK), { label: 'Hilary Baker', known: true })
  assert.deepEqual(chipOf('Sierra', BOOK), { label: 'Sierra', known: false })
})

test('an address pasted with its name beside it resolves to the address alone', () => {
  assert.deepEqual(resolveRecipients('Karla Kirby\tkarla.kirby@outlook.com, "Mo" mo@x.com', BOOK),
    { addresses: ['karla.kirby@outlook.com', 'mo@x.com'], unknown: [] })
  assert.deepEqual(resolveRecipients('karla@', BOOK), { addresses: [], unknown: ['karla@'] })
  assert.deepEqual(resolveRecipients("o'neil@x.com, a\"b@x.com", BOOK), { addresses: ["o'neil@x.com", 'a"b@x.com'], unknown: [] })
  assert.deepEqual(resolveRecipients('Karla Kirby\tkarla.kirby@outlook.com\nMo Lee\tmo@x.com', BOOK), { addresses: ['karla.kirby@outlook.com', 'mo@x.com'], unknown: [] })
  assert.deepEqual(resolveRecipients('a@x.com b@y.com; c@z.com', BOOK), { addresses: ['a@x.com', 'b@y.com', 'c@z.com'], unknown: [] })
})

test('a forwarded mail\'s quoted From line is a contact the reader has seen', async () => {
  const { quotedHeaders } = await import('./recipients.js')
  const body = 'Take it over.\n\n---------- Forwarded message ---------\nFrom: Cody Fowler <cody.fowler@halvorsenoutdoor.com>\nDate: Fri, Oct 9, 2026\nTo: Hilary Baker <hilary.baker@fennickrowe.com>\n\nWe need to talk. From: the client'
  assert.deepEqual(contactsIn(quotedHeaders(body)), [
    { name: 'Cody Fowler', address: 'cody.fowler@halvorsenoutdoor.com' },
    { name: 'Hilary Baker', address: 'hilary.baker@fennickrowe.com' }])
})
