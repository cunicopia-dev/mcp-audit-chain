// The committed golden vectors must match what this package computes. The Python
// suite checks the same file (python/tests/test_vectors.py).
//
// Every check starts from the inputs stored in the file, never from regenerated ones:
// test/vectors/generate.js is a one-off tool, and the Math functions it draws sample
// numbers with are not bit-stable across platforms or V8 builds. Doubles are read
// from their stored 64-bit patterns.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  GENESIS, canonicalize, chainRow, fingerprint, normalizeRow, summarizeArgs, verifyRows,
} from '../dist/index.js'

const V = JSON.parse(readFileSync(new URL('./vectors/chain-v1.json', import.meta.url), 'utf8'))

test('golden vectors: numbers, from their exact bits', () => {
  assert.equal(V.genesis, GENESIS)
  assert.equal(V.numbers.length, 3000)
  const bad = V.numbers.filter(([hex, text]) => canonicalize(Buffer.from(hex, 'hex').readDoubleBE(0)) !== text)
  assert.deepEqual(bad, [])
})

test('golden vectors: JCS, normalization, summaries and fingerprints', () => {
  for (const { input, canonical } of V.jcs) assert.equal(canonicalize(JSON.parse(input)), canonical, input)
  for (const { input, output } of V.normalize) assert.equal(JSON.stringify(normalizeRow(JSON.parse(input))), output, input)
  for (const { tool, args, summary } of V.summarize) assert.equal(JSON.stringify(summarizeArgs(tool, JSON.parse(args))), summary, args)
  for (const [s, fp] of V.fingerprint) assert.equal(fingerprint(s), fp)
})

test('golden vectors: every row rebuilds from its input and the chain verifies', () => {
  const rows = []
  for (const { id, ts, row } of V.chain.inputs) rows.push(chainRow(row, rows.at(-1) ?? null, id, new Date(ts)))
  assert.deepEqual(rows.map(r => JSON.stringify(r)), V.chain.jsonl)
  assert.deepEqual(verifyRows(V.chain.jsonl.map(l => JSON.parse(l))), [])
})

test('golden vectors: tampered chains report the same problems', () => {
  for (const c of V.verify) {
    const rows = c.rows.map(l => JSON.parse(l))
    assert.deepEqual(verifyRows(rows, { acks: c.acks, anchors: c.anchors }), c.problems, c.name)
  }
})
