import test from 'node:test'
import assert from 'node:assert/strict'
import { displayValue, evaluateGrid } from './formula.js'

const SALES = [
  ['Date', 'Code', 'Orders', 'Discount ($)'],
  ['2026-10-01', 'WELCOME10', '33', '263.21'],
  ['2026-10-01', 'LOYALTY20', '4', '60.28'],
  ['2026-10-02', 'WELCOME10', '43', '308.22'],
]
const shown = (cells, r, c) => displayValue(evaluateGrid(cells)[r][c])

test('a typed total over the data adds it up, text and the header skipped', () => {
  const cells = [...SALES, ['', 'total', '=SUM(C2:C4)', '', '=SUM(D:D)']]
  assert.equal(shown(cells, 4, 2), '80')
  assert.equal(shown(cells, 4, 4), '631.71')
})

test('conditional totals, averages and arithmetic with precedence', () => {
  const cells = [...SALES, ['=SUMIF(B2:B4,"welcome10",C2:C4)', '=COUNTIF(C2:C4,">10")', '=ROUND(AVERAGE(D2:D4),2)', '=2+3*-C3^2/4&"x"']]
  assert.deepEqual([0, 1, 2, 3].map((c) => shown(cells, 4, c)), ['76', '2', '210.57', '14x'])
})

test('a formula can use another formula, and plain cells are untouched', () => {
  const cells = [['10', '=A1*2', '=B1+1', 'note']]
  assert.deepEqual(evaluateGrid(cells)[0], ['10', 20, 21, 'note'])
})

test('mistakes show as spreadsheet errors instead of breaking the grid', () => {
  const cells = [['=A1+1', '=1/0', '=NOPE(1)', '=SUM(1', '=alert(1)', '="a"*2']]
  assert.deepEqual(evaluateGrid(cells)[0], ['#REF!', '#DIV/0!', '#NAME?', '#ERROR!', '#NAME?', '#VALUE!'])
})

test('IF computes only the branch it takes, and a zero read as text is false', () => {
  const cells = [['0', '=IF(A1=0, 0, 1/A1)', '=IF(A1, "yes", "no")', '=IF(A1=0, SUM(1, 2))', '=IF(A1=1, 5)']]
  assert.deepEqual(evaluateGrid(cells)[0], ['0', 0, 'no', 3, false])
})
