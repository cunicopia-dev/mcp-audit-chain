// The conformance suite against the stores that need no server: memory, JSONL file, SQLite.
// Plus what only SQLite and the file store enforce themselves.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { mkdtemp, rm, writeFile, appendFile, readFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { conformance } from './conformance.js'
import { memoryStore, fileStore, sqliteStore, SQLITE_SCHEMA, exportRows, verify } from '../dist/index.js'

const { DatabaseSync } = createRequire(import.meta.url)('node:sqlite')
const tmp = () => mkdtemp(join(tmpdir(), 'mcp-audit-'))

conformance('memory', {
  multiProcess: false,
  async open() {
    const store = memoryStore()
    return { store, replace: async (rows) => { store.data.splice(0, Infinity, ...structuredClone(rows)) } }
  },
})

conformance('file', {
  async open() {
    const dir = await tmp()
    const path = join(dir, 'audit.jsonl')
    return {
      store: fileStore(path),
      url: `file:${path}`,
      replace: (rows) => writeFile(path, rows.map(r => JSON.stringify(r)).join('\n') + '\n'),
      cleanup: () => rm(dir, { recursive: true, force: true }),
    }
  },
})

const COLS = ['id', 'v', 'ts', 'call_id', 'phase', 'caller', 'client_id', 'user_id', 'token_id', 'tool', 'scope',
  'outcome', 'error', 'duration_ms', 'result_bytes', 'args', 'ip', 'user_agent', 'prev_hash', 'row_hash']

/** Rewrites an SQLite store the way an attacker with the file would: drop the triggers, write, put them back. */
function sqliteReplace(path, rows) {
  const db = new DatabaseSync(path, { enableForeignKeyConstraints: false })
  try {
    for (const t of ['no_update', 'no_delete', 'link']) db.exec(`DROP TRIGGER mcp_audit_log_${t}`)
    db.exec('DELETE FROM mcp_audit_log')
    const ins = db.prepare(`INSERT INTO mcp_audit_log (${COLS}) VALUES (${COLS.map(() => '?')})`)
    for (const r of rows) ins.run(...COLS.map(k => r[k] === undefined ? null : k === 'args' ? JSON.stringify(r[k]) : r[k]))
    db.exec(SQLITE_SCHEMA)
  } finally { db.close() }
}

conformance('sqlite', {
  async open() {
    const dir = await tmp()
    const path = join(dir, 'audit.db')
    return {
      store: sqliteStore(path),
      url: `sqlite:${path}`,
      replace: async (rows) => sqliteReplace(path, rows),
      cleanup: () => rm(dir, { recursive: true, force: true }),
    }
  },
})

test('sqlite: the log and acks are append-only, and an insert must extend the head', async () => {
  const dir = await tmp()
  const path = join(dir, 'audit.db')
  const store = sqliteStore(path)
  try {
    for (let i = 0; i < 3; i++) await store.append({ call_id: crypto.randomUUID(), phase: 'call', caller: 'x', tool: 't' })
    const db = new DatabaseSync(path)
    try {
      assert.throws(() => db.exec("UPDATE mcp_audit_log SET caller = 'y'"), /append-only/)
      assert.throws(() => db.exec('DELETE FROM mcp_audit_log'), /append-only/)
      assert.throws(() => db.exec('DELETE FROM mcp_audit_log WHERE id = 3'), /append-only/)
      const [last] = await store.tail(1)
      const forge = (id, prev) => db.prepare(`INSERT INTO mcp_audit_log (id, v, ts, call_id, phase, caller, tool, prev_hash, row_hash)
        VALUES (?, 1, 'x', 'c', 'call', 'x', 't', ?, ?)`).run(id, prev, 'f'.repeat(64))
      assert.throws(() => forge(10, 'a'.repeat(64)), /does not extend the chain head/)
      assert.throws(() => forge(2, last.row_hash), /does not extend the chain head/)
      assert.throws(() => db.exec("INSERT INTO mcp_audit_ack VALUES (3, 1, 'x', 'now')"), /mcp_audit_ack/)
    } finally { db.close() }
    assert.deepEqual(await verify(store), [])
  } finally { await store.close(); await rm(dir, { recursive: true, force: true }) }
})

test('file: a partial last line stops appends until someone looks', async () => {
  const dir = await tmp()
  const path = join(dir, 'audit.jsonl')
  const store = fileStore(path)
  try {
    await store.append({ call_id: crypto.randomUUID(), phase: 'call', caller: 'x', tool: 't' })
    await appendFile(path, '{"v":1,"id":2')
    await assert.rejects(store.append({ call_id: crypto.randomUUID(), phase: 'call', caller: 'x', tool: 't' }), /partial line/)
    await assert.rejects(exportRows(store), /audit\.jsonl:2 is not valid JSON/)
  } finally { await rm(dir, { recursive: true, force: true }) }
})

test('file: a lock left by a dead process is taken over; a live one times out', async () => {
  const dir = await tmp()
  const path = join(dir, 'audit.jsonl')
  try {
    await writeFile(`${path}.lock`, '999999999')
    await fileStore(path).append({ call_id: crypto.randomUUID(), phase: 'call', caller: 'x', tool: 't' })
    await writeFile(`${path}.lock`, String(process.ppid))
    await assert.rejects(fileStore(path, { lockTimeoutMs: 100 }).append({ call_id: crypto.randomUUID(), phase: 'call', caller: 'x', tool: 't' }), /could not lock/)
    assert.equal((await readFile(path, 'utf8')).trim().split('\n').length, 1)
  } finally { await rm(dir, { recursive: true, force: true }) }
})
