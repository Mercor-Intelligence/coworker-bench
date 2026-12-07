import { test } from 'node:test'
import assert from 'node:assert/strict'
import { cellRef, parseTabs, readCells, sheetValue, viewOrder } from './xlsx.js'

test('a tab list from list_tabs_in_spreadsheet becomes names and indices', () => {
  const text = "{'worksheets': [{'name': 'BEO', 'index': 0, 'row_count': 40, 'column_count': 6}, {'name': 'Allergens', 'index': 1, 'row_count': 9, 'column_count': 4}]}"
  assert.deepEqual(parseTabs(text), [{ name: 'BEO', index: 0 }, { name: 'Allergens', index: 1 }])
  assert.throws(() => parseTabs('File not found: /x.xlsx'), /File not found/)
})

test('a compact read keeps its first row as row 1, and a tool error is an error', () => {
  assert.deepEqual(readCells('Status,Draft\nGuests,"138, adults"'), [['Status', 'Draft'], ['Guests', '138, adults']])
  assert.throws(() => readCells('File not found: /banquets/x.xlsx'), /File not found/)
})

test('cells are addressed A1-style and typed numbers stay numbers', () => {
  assert.equal(cellRef(0, 0), 'A1')
  assert.equal(cellRef(4, 27), 'AB5')
  assert.equal(sheetValue('126'), 126)
  assert.equal(sheetValue('Issued'), 'Issued')
  assert.equal(sheetValue('10/14'), '10/14')
})

test('sorting and filtering reorder the view below the header row', () => {
  const rows = [['Code', 'Orders'], ['WELCOME10', '33'], ['LOYALTY20', '4'], ['WELCOME10', ''], ['BIRTHDAY15', '120']]
  assert.deepEqual(viewOrder(rows, { sort: { col: 1, dir: -1 } }), [0, 4, 1, 2, 3])
  assert.deepEqual(viewOrder(rows, { sort: { col: 1, dir: 1 } }), [0, 2, 1, 4, 3])
  assert.deepEqual(viewOrder(rows, { filters: ['welcome'] }), [0, 1, 3])
})
