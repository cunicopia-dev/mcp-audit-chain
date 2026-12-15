// The committed golden vectors must match what this package computes. The Python
// suite checks the same file (python/tests/test_vectors.py).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { generate, VECTORS_PATH } from './vectors/generate.js'
import { canonicalize, chainRow, verifyRows } from '../dist/index.js'

const committed = JSON.parse(readFileSync(VECTORS_PATH, 'utf8'))

test('golden vectors: the committed file is what this package computes', () => {
  assert.deepEqual(generate(), committed)
})

test('golden vectors: every row rebuilds from its input and the chain verifies', () => {
  const rows = []
  for (const { id, ts, row } of committed.chain.inputs) rows.push(chainRow(row, rows.at(-1) ?? null, id, new Date(ts)))
  assert.deepEqual(rows.map(r => JSON.stringify(r)), committed.chain.jsonl)
  assert.deepEqual(verifyRows(committed.chain.jsonl.map(l => JSON.parse(l))), [])
  for (const [hex, text] of committed.numbers) assert.equal(canonicalize(Buffer.from(hex, 'hex').readDoubleBE(0)), text)
})
