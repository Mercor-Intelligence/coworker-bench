import assert from 'node:assert/strict'
import { test } from 'node:test'
import { markTourSeen, tourSeen } from './tourSeen.js'

const memory = () => {
  const items = new Map()
  return { getItem: (k) => items.get(k) ?? null, setItem: (k, v) => items.set(k, v) }
}

test('a finished walkthrough is remembered for that day only', () => {
  const storage = memory()
  assert.equal(tourSeen('a', storage), false)
  markTourSeen('a', storage)
  assert.equal(tourSeen('a', storage), true)
  assert.equal(tourSeen('b', storage), false)
})

test('blocked storage reads as not seen and never throws', () => {
  const blocked = { getItem: () => { throw new Error('denied') }, setItem: () => { throw new Error('denied') } }
  assert.doesNotThrow(() => markTourSeen('a', blocked))
  assert.equal(tourSeen('a', blocked), false)
  assert.equal(tourSeen('a', null), false)
})
