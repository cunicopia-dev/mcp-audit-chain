// Runs against a real Postgres when DATABASE_URL is set; skipped otherwise.
// It drops and recreates the mcp_audit schema, so point it at a scratch database.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { conformance } from './conformance.js'
import { postgresStore, migrationSql, exportRows, verify, PROBLEMS } from '../dist/index.js'

const URL_ = process.env.DATABASE_URL
const opts = { skip: URL_ ? false : 'set DATABASE_URL (a scratch database) to run' }

async function pool() {
  const { default: pg } = await import('pg')
  return new pg.Pool({ connectionString: URL_, max: 8 })
}

async function fresh() {
  const p = await pool()
  await p.query('DROP SCHEMA IF EXISTS mcp_audit CASCADE')
  await p.query(migrationSql())
  return p
}

const COLS = ['id', 'v', 'ts', 'call_id', 'phase', 'caller', 'client_id', 'user_id', 'token_id', 'tool', 'scope',
  'outcome', 'error', 'duration_ms', 'result_bytes', 'args', 'ip', 'user_agent', 'prev_hash', 'row_hash']

/** Rewrites the log the way a superuser could: triggers off, rows replaced, triggers on. Acks stay. */
async function replace(p, rows) {
  const c = await p.connect()
  try {
    await c.query('BEGIN')
    await c.query('ALTER TABLE mcp_audit.log DISABLE TRIGGER USER')
    await c.query('DELETE FROM mcp_audit.log WHERE id <> ALL($1::bigint[])', [rows.map(r => r.id)])
    for (const r of rows) {
      await c.query(`INSERT INTO mcp_audit.log (${COLS}) VALUES (${COLS.map((k, i) => `$${i + 1}${k === 'args' ? '::jsonb' : ''}`)})
        ON CONFLICT (id) DO UPDATE SET ${COLS.filter(k => k !== 'id').map(k => `${k} = EXCLUDED.${k}`)}`,
      COLS.map(k => r[k] === undefined ? null : k === 'args' ? JSON.stringify(r[k]) : r[k]))
    }
    await c.query('ALTER TABLE mcp_audit.log ENABLE TRIGGER USER')
    await c.query('COMMIT')
  } catch (e) { await c.query('ROLLBACK'); throw e } finally { c.release() }
}

conformance('postgres', {
  async open() {
    const p = await fresh()
    return { store: postgresStore(p), url: URL_, replace: (rows) => replace(p, rows), cleanup: () => p.end() }
  },
}, opts)

const call = (i) => ({ call_id: crypto.randomUUID(), phase: 'call', caller: 'pg', tool: `t${i}` })

test('postgres: ids follow the chain one by one, and the log and acks are append-only', opts, async () => {
  const p = await fresh()
  try {
    const store = postgresStore(p)
    for (let i = 0; i < 3; i++) await store.append(call(i))
    assert.deepEqual((await exportRows(store)).map(r => r.id), [1, 2, 3])
    await assert.rejects(p.query("UPDATE mcp_audit.log SET caller = 'x'"), /append-only/)
    await assert.rejects(p.query('DELETE FROM mcp_audit.log'), /append-only/)
    // Refused by the trigger, or first by the ack table's foreign key.
    await assert.rejects(p.query('TRUNCATE mcp_audit.log'), /append-only|foreign key/)
    await assert.rejects(p.query('TRUNCATE mcp_audit.ack'), /append-only/)
  } finally { await p.end() }
})

test('postgres: an insert that does not extend the head is refused', opts, async () => {
  const p = await fresh()
  try {
    const store = postgresStore(p)
    const a = await store.append(call(1))
    const forge = (id, prev, v = 1) => p.query(`INSERT INTO mcp_audit.log (id, v, call_id, phase, caller, tool, prev_hash, row_hash)
      VALUES ($1, $2, gen_random_uuid(), 'call', 'x', 't', $3, $4)`, [id, v, prev, 'f'.repeat(64)])
    await assert.rejects(forge(10, 'a'.repeat(64)), /does not extend the chain head/)
    await assert.rejects(forge(1, a.row_hash), /does not follow the head/)
    await assert.rejects(forge(10, a.row_hash, 0), /format v = 1/)
    // The 0.1 library's insert (no v, no hashes) is refused: fail closed until it is upgraded.
    await assert.rejects(p.query("INSERT INTO mcp_audit.log (call_id, phase, caller, tool) VALUES (gen_random_uuid(), 'call', 'x', 't')"))
    assert.deepEqual(await verify(store), [])
  } finally { await p.end() }
})

test('postgres: a 0.1 database upgrades in place and its old rows still verify', opts, async () => {
  const p = await pool()
  try {
    await p.query('DROP SCHEMA IF EXISTS mcp_audit CASCADE')
    await p.query(await readFile(new URL('./fixtures/mcp-audit-0.1.sql', import.meta.url), 'utf8'))
    await p.query("INSERT INTO mcp_audit.log(call_id, phase, caller, tool, args) SELECT gen_random_uuid(), 'call', 'v0.1', 't' || g, jsonb_build_object('g', g) FROM generate_series(1, 10) g")
    const old = (await p.query('SELECT id FROM mcp_audit.log ORDER BY id')).rows.map(r => Number(r.id))

    await p.query(migrationSql())
    await p.query(migrationSql()) // idempotent
    assert.deepEqual((await p.query('SELECT * FROM mcp_audit.verify()')).rows, [], 'the SQL check still works on 0.1 rows')

    const store = postgresStore(p)
    for (let i = 0; i < 5; i++) await store.append(call(i))
    const rows = await exportRows(store)
    assert.deepEqual(rows.map(r => r.v), [...Array(10).fill(0), ...Array(5).fill(1)])
    assert.equal(rows[10].prev_hash, rows[9].row_hash, 'the new rows continue the old chain')
    assert.deepEqual(await verify(store), [])
    await assert.rejects(p.query('SELECT * FROM mcp_audit.verify()'), /checks 0\.1 rows only/)

    // Tampering with a 0.1 row is still caught, by the database's own recomputation.
    await p.query('ALTER TABLE mcp_audit.log DISABLE TRIGGER no_change')
    await p.query("UPDATE mcp_audit.log SET caller = 'tampered' WHERE id = $1", [old[4]])
    assert.deepEqual(await verify(store), [{ id: old[4], problem: PROBLEMS.content }])

    // Outside Postgres, a 0.1 row is reported as uncheckable, never as fine.
    const { verifyRows } = await import('../dist/index.js')
    const exported = rows.map(({ legacy_ok, ...r }) => r)
    assert.deepEqual(verifyRows(exported).map(x => x.problem), Array(10).fill(PROBLEMS.legacy))
  } finally { await p.end() }
})

test('postgres: the CLI verifies a postgres:// store', opts, async () => {
  const p = await fresh()
  try {
    const store = postgresStore(p)
    for (let i = 0; i < 12; i++) await store.append(call(i))
    const { execFile } = await import('node:child_process')
    const out = await new Promise((resolve, reject) => execFile(process.execPath,
      [new URL('../bin/mcp-audit-chain.js', import.meta.url).pathname, 'verify', '--store', URL_],
      (err, stdout) => err ? reject(err) : resolve(stdout)))
    assert.equal(out, 'ok: 12 rows, chain intact\n')
  } finally { await p.end() }
})
