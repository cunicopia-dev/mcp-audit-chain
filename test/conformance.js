// The conformance suite: every store adapter must pass all of it.
//
// An adapter gives open(), which returns a fresh, empty store plus:
//   replace(rows)  overwrite the stored rows, bypassing every guard (to simulate an attacker)
//   url            (optional) an openStore() URL, for the multi-process race
//   cleanup()      tear down
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtemp, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import {
  Auditor, GENESIS, PROBLEMS, anchor, exportRows, fileStore, hashRow, memoryStore, verify, verifyRows,
} from '../dist/index.js'

const call = (i) => ({ call_id: crypto.randomUUID(), phase: 'call', caller: 'conformance', tool: `t${i}`, args: { i } })

async function seed(store, n) {
  for (let i = 0; i < n; i++) await store.append(call(i))
  return exportRows(store)
}

/** Recompute hashes from row i onward, relinking each to the one before: what a careful attacker does. */
function rehashFrom(rows, i) {
  for (let k = i; k < rows.length; k++) {
    rows[k].prev_hash = k === 0 ? GENESIS : rows[k - 1].row_hash
    rows[k].row_hash = hashRow(rows[k])
  }
  return rows
}

const strip = (rows) => rows.map(({ legacy_ok, ...r }) => r)

export function conformance(name, adapter, opts = {}) {
  const t = (title, fn) => test(`${name}: ${title}`, opts, async () => {
    const ctx = await adapter.open()
    try { await fn(ctx) } finally { await ctx.store.close(); await ctx.cleanup?.() }
  })

  t('an empty store has no head and verifies', async ({ store }) => {
    assert.equal(await store.head(), null)
    assert.deepEqual(await store.tail(5), [])
    assert.deepEqual(await verify(store), [])
  })

  t('audited calls land in the chain and verify', async ({ store }) => {
    const auditor = new Auditor({ store })
    for (let i = 0; i < 5; i++) await auditor.run({ caller: 'test', tool: 'echo', scope: 'read', args: { i, s: 'é ✓' } }, () => ({ content: [] }))
    await auditor.deny({ caller: 'test', tool: 'nope' }, 'unknown_tool')
    await assert.rejects(auditor.run({ caller: 'test', tool: 'boom' }, () => { throw new Error('boom') }), /boom/)
    assert.deepEqual(await verify(store), [])
    const rows = await exportRows(store)
    assert.equal(rows.length, 13)
    assert.equal(rows[0].prev_hash, GENESIS)
    for (let i = 1; i < rows.length; i++) {
      assert.ok(rows[i].id > rows[i - 1].id, 'ids increase')
      assert.equal(rows[i].prev_hash, rows[i - 1].row_hash)
    }
    assert.deepEqual(rows.at(-1).error, 'boom')
    assert.deepEqual(rows[0].args, { i: 0, s: 'é ✓' })
    const h = await store.head()
    assert.equal(h.rows, 13)
    assert.equal(h.id, rows.at(-1).id)
    assert.equal(h.row_hash, rows.at(-1).row_hash)
    assert.deepEqual((await store.tail(2)).map(r => r.id), rows.slice(-2).map(r => r.id))
  })

  t('200 concurrent appends never fork the chain', async ({ store }) => {
    await Promise.all(Array.from({ length: 200 }, (_, i) => store.append(call(i))))
    const rows = await exportRows(store)
    assert.equal(rows.length, 200)
    assert.equal(new Set(rows.map(r => r.prev_hash)).size, 200, 'no two rows share a prev_hash')
    assert.deepEqual(await verify(store), [])
  })

  t('reads past one page (1,100 rows) in order', async ({ store }) => {
    await Promise.all(Array.from({ length: 1100 }, (_, i) => store.append(call(i))))
    const rows = await exportRows(store)
    assert.equal(rows.length, 1100)
    assert.ok(rows.every((r, i) => i === 0 || r.id > rows[i - 1].id))
    assert.equal((await store.head()).id, rows.at(-1).id)
    assert.deepEqual(await verify(store), [])
  })

  if (adapter.multiProcess !== false) t('appends from 4 processes at once never fork the chain', async ({ store, url }) => {
    assert.ok(url, 'the adapter gives a url')
    const child = (k) => new Promise((resolve, reject) => {
      const p = spawn(process.execPath, ['--no-warnings', new URL('./fixtures/append.js', import.meta.url).pathname, url, '25', `p${k}`], { stdio: ['ignore', 'ignore', 'pipe'] })
      let err = ''
      p.stderr.on('data', d => { err += d })
      p.on('exit', code => code === 0 ? resolve() : reject(new Error(`child ${k} exited ${code}: ${err}`)))
    })
    await Promise.all([0, 1, 2, 3].map(child))
    const rows = await exportRows(store)
    assert.equal(rows.length, 100)
    assert.equal(new Set(rows.map(r => r.prev_hash)).size, 100)
    assert.deepEqual(await verify(store), [])
  })

  t('an edited row is caught, and so is one whose hash was recomputed', async ({ store, replace }) => {
    const rows = await seed(store, 20)
    rows[10].caller = 'tampered'
    await replace(rows)
    assert.deepEqual(await verify(store), [{ id: rows[10].id, problem: PROBLEMS.content }])
    rows[10].row_hash = hashRow(rows[10])
    await replace(rows)
    assert.deepEqual(await verify(store), [{ id: rows[11].id, problem: PROBLEMS.link }])
  })

  t('a deleted row is caught', async ({ store, replace }) => {
    const rows = await seed(store, 20)
    const gone = rows.splice(10, 1)
    await replace(rows)
    assert.deepEqual(await verify(store), [{ id: rows[10].id, problem: PROBLEMS.link }])
    assert.notEqual(gone[0].id, rows[10].id)
  })

  t('truncation: the front is caught by the chain, the tail by an anchor', async ({ store, replace }) => {
    const rows = await seed(store, 20)
    const anchors = []
    await anchor(store, async (a) => { anchors.push(a) })
    assert.deepEqual(anchors.map(a => [a.id, a.row_hash, a.rows]), [[rows[19].id, rows[19].row_hash, 20]])
    assert.deepEqual(await verify(store, { anchors }), [])

    // The tail: the chain alone cannot tell. The anchor can.
    await replace(rows.slice(0, 15))
    assert.deepEqual(await verify(store), [])
    assert.deepEqual(await verify(store, { anchors }), [{ id: rows[19].id, problem: PROBLEMS.anchorMissing }])

    // The front: the first row left no longer starts at GENESIS.
    await replace(rows.slice(5))
    assert.deepEqual(await verify(store), [{ id: rows[5].id, problem: PROBLEMS.link }])
  })

  t('a rewritten chain verifies on its own but not against an anchor', async ({ store, replace }) => {
    const rows = await seed(store, 20)
    const anchors = []
    await anchor(store, async (a) => { anchors.push(a) })
    rows[3].caller = 'rewritten'
    await replace(rehashFrom(rows, 3))
    assert.deepEqual(await verify(store), [])
    assert.deepEqual(await verify(store, { anchors }), [{ id: rows[19].id, problem: PROBLEMS.anchorChanged }])
  })

  t('a fork can be acknowledged, but only to a real earlier row with a matching hash', async ({ store, replace }) => {
    const rows = await seed(store, 30)
    // As the old race did: rows[15] links to rows[13], not to rows[14].
    rows[15].prev_hash = rows[13].row_hash
    rows[15].row_hash = hashRow(rows[15])
    rehashFrom(rows, 16)
    await replace(rows)
    const fork = rows[15].id
    assert.deepEqual(await verify(store), [{ id: fork, problem: PROBLEMS.link }])

    await assert.rejects(store.ack(fork, rows[14].id, 'wrong target'))
    await assert.rejects(store.ack(fork, 999_999, 'no such row'))
    await assert.rejects(store.ack(fork, rows[20].id, 'a later row'))
    await store.ack(fork, rows[13].id, 'fork from a race')
    await assert.rejects(store.ack(fork, rows[13].id, 'twice'))
    assert.deepEqual((await store.acks()).map(a => [a.row_id, a.links_to_id, a.reason]), [[fork, rows[13].id, 'fork from a race']])
    assert.deepEqual(await verify(store), [])

    // An ack does not excuse a changed row.
    rows[15].caller = 'tampered'
    await replace(rows)
    assert.deepEqual(await verify(store), [{ id: fork, problem: PROBLEMS.content }])
  })

  t('exported rows verify anywhere: in memory, as a JSONL file, and with verifyRows', async ({ store }) => {
    const auditor = new Auditor({ store })
    for (let i = 0; i < 10; i++) await auditor.run({ caller: 'x', tool: 'echo', args: { i, nested: { b: [1, 2.5, null], a: 'ü' } } }, () => i)
    const rows = JSON.parse(JSON.stringify(strip(await exportRows(store))))
    const acks = await store.acks()
    assert.deepEqual(verifyRows(rows, { acks }), [])
    assert.deepEqual(await verify(memoryStore(rows, acks)), [])
    const dir = await mkdtemp(join(tmpdir(), 'mcp-audit-x-'))
    await writeFile(join(dir, 'export.jsonl'), rows.map(r => JSON.stringify(r)).join('\n') + '\n')
    assert.deepEqual(await verify(fileStore(join(dir, 'export.jsonl'))), [])
    // And the exported chain keeps growing in its new home.
    const moved = memoryStore(rows)
    await moved.append(call(99))
    assert.deepEqual(await verify(moved), [])
  })
}
