import assert from 'node:assert/strict'
import { test } from 'node:test'
import { QUIET_OFFICE_MIN, quietLimitMs } from './stillHere.js'

test('the quiet limit is office minutes converted at the clock pace', () => {
  assert.equal(quietLimitMs(8), (QUIET_OFFICE_MIN * 60_000) / 8)
  assert.equal(quietLimitMs(1), QUIET_OFFICE_MIN * 60_000)
})

test('a stopped clock never asks', () => {
  assert.equal(quietLimitMs(0), null)
  assert.equal(quietLimitMs(undefined), null)
})
