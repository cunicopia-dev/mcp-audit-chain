// Golden vectors: what the Node package computes for fixed inputs. Both the Node
// and the Python test suites check their output against test/vectors/chain-v1.json,
// so the two implementations cannot drift apart. A one-off tool, not a test: the sample
// numbers it draws with Math functions can differ by one ULP across platforms, so the tests
// read every input (doubles as 64-bit patterns) from the committed file instead.
//
//   npm run build && node test/vectors/generate.js     # rewrites chain-v1.json
//
// Strings that need escapes (lone surrogates) are stored as JSON text, and doubles as
// their 64-bit patterns, so nothing is lost on the way into either language.
import { writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  GENESIS, canonicalize, chainRow, fingerprint, hashRow, normalizeRow, summarizeArgs, verifyRows,
} from '../../dist/index.js'

export const VECTORS_PATH = fileURLToPath(new URL('./chain-v1.json', import.meta.url))

/** A small deterministic PRNG (mulberry32), so the vectors never change by accident. */
function prng(seed) {
  return () => {
    seed = (seed + 0x6D2B79F5) | 0
    let t = seed
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

const bits = (x) => { const b = Buffer.alloc(8); b.writeDoubleBE(x); return b.toString('hex') }

function numbers() {
  const fixed = [0, -0, 1, -1, 0.1, 0.2, 0.30000000000000004, 1 / 3, 2 / 3, 1e21, 1e20, 9.999999999999999e20, 123456789012345680000,
    1e-6, 1e-7, 1.5e-7, 0.000001, 0.0000015, 5e-324, 2.2250738585072014e-308, Number.MAX_VALUE, Number.MIN_VALUE,
    Number.MAX_SAFE_INTEGER, Number.MAX_SAFE_INTEGER + 2, 2 ** 53, 2 ** 64, 2 ** 70, -(2 ** 31), 4.35, 0.5, 1.5, 2.5,
    333333333.3333333, 1e30, 4.5, 0.002, 1e-27, 100, 1e16, 1.7976931348623157e308, 295147905179352830000, 4.9406564584124654e-324,
    123e-20, 1e23, 5e-7, 9.007199254740993e15, 0.1 + 0.7, 1.0000000000000002, 0.9999999999999999]
  const rand = prng(8785)
  const out = fixed.map(x => [bits(x), canonicalize(x)])
  const buf = Buffer.alloc(8)
  while (out.length < 3000) {
    // Half random bit patterns (every exponent), half "decimal-looking" values.
    let x
    if (out.length % 2) {
      buf.writeUInt32BE(Math.floor(rand() * 2 ** 32), 0)
      buf.writeUInt32BE(Math.floor(rand() * 2 ** 32), 4)
      x = buf.readDoubleBE(0)
      if (!Number.isFinite(x)) continue
    } else {
      x = Number((rand() * 10 ** Math.floor(rand() * 30 - 10)).toPrecision(1 + Math.floor(rand() * 17)))
    }
    out.push([bits(x), canonicalize(x)])
  }
  return out
}

// Inputs as JSON text: each language parses it, then canonicalizes.
const JCS = [
  // RFC 8785, section 3.2.2.
  '{"numbers":[333333333.33333329,1E30,4.50,2e-3,0.000000000000000000000000001],"string":"\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/","literals":[null,true,false]}',
  // Key order is by UTF-16 code units: U+1F600 (D83D DE00) sorts before U+FB33.
  '{"\\ud83d\\ude00":1,"\\ufb33":2,"a":3,"B":4,"":5,"aa":6,"a\\u0000":7,"\\u00e9":8,"\\u0080":9}',
  // Escapes: every control character, and a lone surrogate.
  JSON.stringify({ c: Array.from({ length: 32 }, (_, i) => String.fromCharCode(i)).join('') + '\x7f  "\\/' }),
  '{"lone":"\\ud800x\\udfff","pair":"\\ud83d\\ude00"}',
  '[1.0,-0,0.0,1e0,10,1E2,-1.5e-7,123456789012345678901234567890,18446744073709551616,9007199254740993]',
  '{"nested":{"b":[1,2.5,null,{"z":true,"a":false}],"a":"ü"},"empty":{},"list":[]}',
]

const ts = (i) => new Date(Date.UTC(2026, 0, 1, 0, 0, i, i * 7))

const NORMALIZE = [
  { call_id: 'A0000000-0000-4000-8000-00000000000A', phase: 'call', caller: 'c', tool: 't', scope: null, extra: 'dropped' },
  { call_id: 'x', phase: 'result', caller: 'c', tool: 't', outcome: 'error', error: 'e'.repeat(499) + '\u{1F600}tail', duration_ms: 2.5, result_bytes: -2.5 },
  { call_id: 'x', phase: 'result', caller: 'c', tool: 't', error: 'é'.repeat(600), duration_ms: 0.49999999999999994, result_bytes: 1e3 },
  { call_id: 'x', phase: 'call', caller: '\uD800', tool: 't\uDC00\uD83D', user_agent: 'u'.repeat(299) + '\u{1F600}' },
  { call_id: 'x', phase: 'denied', caller: 'c', tool: 't', outcome: 'insufficient_scope', client_id: 'cl', user_id: 'u', token_id: 'tk', ip: '127.0.0.1' },
  { call_id: 'x', phase: 'call', caller: 'c', tool: 't', args: { b: 1, a: [1.5, 'x', null, { y: 2, x: 1 }], s: '\uD800' } },
].map(r => JSON.stringify(r))

const SUMMARIZE = [
  ['t', { api_key: 'sk-1', password: 'p', Authorization: 'Bearer x', 'x-api-key': 'k', apikey: 'k', q: 'a'.repeat(250), n: 3, f: 1.5, b: true, z: null }],
  ['t', { big: { x: 'y'.repeat(400) }, small: { a: 1 }, list: Array.from({ length: 100 }, (_, i) => i), short: [1, 2] }],
  ['t', { s: 'é'.repeat(200), t: 'é'.repeat(201), e: '\u{1F600}'.repeat(150), u: 'ü'.repeat(150) + '\u{1F600}'.repeat(100) }],
  ['t', { nested: { b: [1, 2.5, null], a: 'ü', n: 1e21 } }],
  ['t', {}],
].map(([tool, args]) => ({ tool, args: JSON.stringify(args), summary: JSON.stringify(summarizeArgs(tool, args)) }))

const INPUTS = [
  { call_id: 'B0000000-0000-4000-8000-000000000001', phase: 'call', caller: 'claude · ada', tool: 'create_card', scope: 'write',
    args: { title: 'Ünïcödé ✓ \u{1F600}', n: 1, f: 0.1, big: 1e21, small: 1e-7, list: [true, false, null], nested: { z: 1, a: 2 } } },
  { call_id: 'B0000000-0000-4000-8000-000000000001', phase: 'result', caller: 'claude · ada', tool: 'create_card', scope: 'write',
    outcome: 'ok', duration_ms: 12, result_bytes: 345 },
  { call_id: 'b0000000-0000-4000-8000-000000000002', phase: 'denied', caller: 'claude · ada', tool: 'send_mail', outcome: 'insufficient_scope',
    client_id: 'client-1', user_id: 'user-1', token_id: 'tok-1', ip: '127.0.0.1', user_agent: 'agent/1.0' },
  { call_id: 'b0000000-0000-4000-8000-000000000003', phase: 'call', caller: 'stdio', tool: 'echo', args: {} },
  { call_id: 'b0000000-0000-4000-8000-000000000003', phase: 'result', caller: 'stdio', tool: 'echo', outcome: 'error',
    error: 'boom: "quoted"\nline two\t\u0001', duration_ms: 0, result_bytes: 0 },
  { call_id: 'b0000000-0000-4000-8000-000000000004', phase: 'call', caller: 'x', tool: 'keys', args: { '\u{1F600}': 1, 'דּ': 2, a: 3, B: 4 } },
]

function chain() {
  const rows = []
  INPUTS.forEach((input, i) => rows.push(chainRow(input, rows.at(-1) ?? null, i + 1, ts(i))))
  return { inputs: INPUTS.map((input, i) => ({ id: i + 1, ts: ts(i).toISOString(), row: input })), jsonl: rows.map(r => JSON.stringify(r)) }
}

/** Tampered variants of the chain, with the problems each must report. */
function verify(jsonl) {
  const base = () => jsonl.map(l => JSON.parse(l))
  const cases = []
  const add = (name, rows, opts = {}) => cases.push({ name, rows: rows.map(r => JSON.stringify(r)), ...opts, problems: verifyRows(rows, opts) })
  add('intact', base())
  add('intact against its anchor', base(), { anchors: [{ id: 6, row_hash: base()[5].row_hash }] })
  { const r = base(); r[2].caller = 'tampered'; add('edited row', r) }
  { const r = base(); r[2].caller = 'tampered'; r[2].row_hash = hashRow(r[2]); add('edited row, hash recomputed', r) }
  { const r = base(); r.splice(3, 1); add('deleted row', r) }
  { const r = base(); add('front truncated', r.slice(2)) }
  { const r = base(); add('tail truncated, caught by an anchor', r.slice(0, 4), { anchors: [{ id: 6, row_hash: base()[5].row_hash }] }) }
  {
    const r = base(); r[1].caller = 'rewritten'
    for (let k = 1; k < r.length; k++) { r[k].prev_hash = r[k - 1].row_hash; r[k].row_hash = hashRow(r[k]) }
    add('rewritten chain, caught by an anchor', r, { anchors: [{ id: 6, row_hash: base()[5].row_hash }] })
  }
  { const r = base(); [r[2], r[3]] = [r[3], r[2]]; add('swapped rows', r) }
  { const r = base(); r[4].v = 2; add('unknown version', r) }
  { const r = base(); r[4].v = 0; add('a 0.1 row outside Postgres', r) }
  {
    const r = base(); r[3].prev_hash = r[1].row_hash; r[3].row_hash = hashRow(r[3])
    for (let k = 4; k < r.length; k++) { r[k].prev_hash = r[k - 1].row_hash; r[k].row_hash = hashRow(r[k]) }
    add('a fork', r)
    add('an acknowledged fork', r, { acks: [{ row_id: 4, links_to_id: 2, reason: 'race' }] })
    add('an ack to the wrong row', r, { acks: [{ row_id: 4, links_to_id: 3, reason: 'wrong' }] })
  }
  { const r = base(); r[0].extra = 'added field'; add('an added field', r) }
  { const r = base(); delete r[0].scope; add('a removed field', r) }
  add('empty', [])
  return cases
}

export function generate() {
  const c = chain()
  return {
    format: 'mcp-audit-chain golden vectors, row format v1',
    genesis: GENESIS,
    numbers: numbers(),
    jcs: JCS.map(input => ({ input, canonical: canonicalize(JSON.parse(input)) })),
    normalize: NORMALIZE.map(input => ({ input, output: JSON.stringify(normalizeRow(JSON.parse(input))) })),
    summarize: SUMMARIZE,
    fingerprint: ['', 'x', 'ada@example.com', 'ü\u{1F600}'].map(s => [s, fingerprint(s)]),
    chain: c,
    verify: verify(c.jsonl),
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  // One [bits, text] pair per line keeps the 3,000 numbers readable in a diff.
  const text = JSON.stringify(generate(), null, 1).replace(/\[\n\s+("[0-9a-f]{16}"),\n\s+("[^"\n]*")\n\s+\]/g, '[$1, $2]')
  writeFileSync(VECTORS_PATH, text + '\n')
  console.log(`wrote ${VECTORS_PATH}`)
}
