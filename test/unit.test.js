import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { Auditor, AuditUnavailableError, memorySink, summarizeArgs, fingerprint, migrationSql, canonicalize, chainRow, hashRow, GENESIS } from '../dist/index.js'

const info = { caller: 'claude · ada', tool: 'create_card', scope: 'write', args: { title: 'x' } }

test('a call writes a call row, runs, then writes a result row with the same call_id', async () => {
  const sink = memorySink()
  const out = await new Auditor({ sink }).run(info, async () => ({ content: [{ type: 'text', text: 'ok' }] }))
  assert.equal(out.content[0].text, 'ok')
  assert.deepEqual(sink.rows.map(r => r.phase), ['call', 'result'])
  assert.equal(sink.rows[0].call_id, sink.rows[1].call_id)
  assert.equal(sink.rows[1].outcome, 'ok')
  assert.ok(sink.rows[1].result_bytes > 0)
})

test('no record, no call: the tool never runs when the call row fails', async () => {
  let ran = false
  const sink = async () => { throw new Error('db down') }
  await assert.rejects(new Auditor({ sink }).run(info, () => { ran = true }), AuditUnavailableError)
  assert.equal(ran, false)
})

test('a thrown error is recorded and rethrown', async () => {
  const sink = memorySink()
  await assert.rejects(new Auditor({ sink }).run(info, () => { throw new Error('boom') }), /boom/)
  assert.equal(sink.rows[1].outcome, 'error')
  assert.equal(sink.rows[1].error, 'boom')
})

test('an MCP isError result is recorded as an error', async () => {
  const sink = memorySink()
  await new Auditor({ sink }).run(info, () => ({ isError: true, content: [{ type: 'text', text: 'not found' }] }))
  assert.equal(sink.rows[1].outcome, 'error')
  assert.equal(sink.rows[1].error, 'not found')
})

test('a failed result write is reported, not thrown', async () => {
  const seen = []
  let n = 0
  const sink = async () => { if (n++ > 0) throw new Error('lost') }
  const out = await new Auditor({ sink, onWriteError: (e, r) => seen.push(r.phase) }).run(info, () => 42)
  assert.equal(out, 42)
  assert.deepEqual(seen, ['result'])
})

test('deny writes one denied row and never throws', async () => {
  const sink = memorySink()
  await new Auditor({ sink }).deny(info, 'insufficient_scope')
  assert.deepEqual(sink.rows.map(r => [r.phase, r.outcome]), [['denied', 'insufficient_scope']])
  await new Auditor({ sink: async () => { throw new Error('x') }, onWriteError: () => {} }).deny(info, 'x')
})

test('summarizeArgs redacts secrets, cuts long strings and shrinks big objects', () => {
  const s = summarizeArgs('t', { api_key: 'sk-1', password: 'p', q: 'a'.repeat(250), n: 3, big: { x: 'y'.repeat(400) }, small: { a: 1 } })
  assert.equal(s.api_key, '[redacted]')
  assert.equal(s.password, '[redacted]')
  assert.match(s.q, /… \(250 chars\)$/)
  assert.equal(s.n, 3)
  assert.match(s.big, /^\[object \d+ bytes\]$/)
  assert.deepEqual(s.small, { a: 1 })
})

test('a per-tool summary replaces the default', () => {
  const tools = { send_mail: a => ({ to: fingerprint(a.to), chars: a.body.length }) }
  const s = summarizeArgs('send_mail', { to: 'ada@example.com', body: 'hello' }, { tools })
  assert.deepEqual(s, { to: fingerprint('ada@example.com'), chars: 5 })
  assert.equal(fingerprint('x').length, 16)
})

test('the migration ships with the package', () => {
  assert.match(migrationSql(), /CREATE TABLE IF NOT EXISTS mcp_audit\.log/)
})

test('an Auditor needs a store or a sink', () => {
  assert.throws(() => new Auditor({}), /store or a sink/)
})

test('JCS matches the RFC 8785 examples', () => {
  // The example in RFC 8785, section 3.2.2.
  const input = JSON.parse('{"numbers":[333333333.33333329,1E30,4.50,2e-3,0.000000000000000000000000001],' +
    '"string":"\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/","literals":[null,true,false]}')
  assert.equal(canonicalize(input),
    '{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],"string":"€$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}')
  // Keys sort by UTF-16 code units, not by code point or locale.
  assert.equal(canonicalize({ '\u{1F600}': 1, '\uFB33': 2, 'a': 3, 'B': 4 }), '{"B":4,"a":3,"\u{1F600}":1,"\uFB33":2}')
  assert.equal(canonicalize({ a: undefined, b: [undefined] }), '{"b":[null]}')
  assert.throws(() => canonicalize({ n: NaN }), /not a JSON number/)
  assert.throws(() => canonicalize({ n: 1n }), /bigint/)
})

test('the row hash is sha256(prev_hash + JCS(row without its hashes)), pinned', () => {
  const r = chainRow({ call_id: 'A0000000-0000-4000-8000-000000000000', phase: 'call', caller: 'c', tool: 't',
    args: { z: 1, a: [true, null] }, scope: undefined, error: null }, null, 1, new Date('2026-01-01T00:00:00Z'))
  assert.equal(r.prev_hash, GENESIS)
  assert.equal(r.call_id, 'a0000000-0000-4000-8000-000000000000')
  assert.equal('scope' in r || 'error' in r, false)
  const text = GENESIS + '{"args":{"a":[true,null],"z":1},"call_id":"a0000000-0000-4000-8000-000000000000","caller":"c",' +
    '"id":1,"phase":"call","tool":"t","ts":"2026-01-01T00:00:00.000Z","v":1}'
  assert.equal(r.row_hash, createHash('sha256').update(text).digest('hex'))
  assert.equal(hashRow(r), r.row_hash)
  // A lone surrogate is stored as U+FFFD, so it is hashed that way.
  assert.equal(chainRow({ call_id: 'x', phase: 'call', caller: '\uD800', tool: 't' }, null, 1).caller, '\uFFFD')
  assert.throws(() => chainRow({ call_id: 'x', phase: 'call', caller: 'c', tool: 't' }, r, 1), /does not follow/)
})
