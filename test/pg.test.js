// Runs against a real Postgres when DATABASE_URL is set; skipped otherwise.
// It creates and drops the mcp_audit schema, so point it at a scratch database.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Auditor, pgSink, verify, head, migrationSql } from '../dist/index.js'

const URL_ = process.env.DATABASE_URL
const opts = { skip: URL_ ? false : 'set DATABASE_URL (a scratch database) to run' }

async function fresh() {
  const { default: pg } = await import('pg')
  const pool = new pg.Pool({ connectionString: URL_, max: 8 })
  await pool.query('DROP SCHEMA IF EXISTS mcp_audit CASCADE')
  await pool.query(migrationSql())
  const q = (text, params) => pool.query(text, params)
  return { pool, q }
}

// Ids in chain order. They are not 1..n: the column default and the trigger both draw from the sequence.
const ids = async (pool) => (await pool.query('SELECT id FROM mcp_audit.log ORDER BY id')).rows.map(r => Number(r.id))
const rehash = (pool, id) => pool.query("UPDATE mcp_audit.log r SET row_hash = encode(digest(r.prev_hash || mcp_audit.row_text(r), 'sha256'), 'hex') WHERE id = $1", [id])

const seed = (pool, n) => pool.query(
  "INSERT INTO mcp_audit.log(call_id, phase, caller, tool) SELECT gen_random_uuid(), 'call', 'seed', 't' || g FROM generate_series(1, $1) g", [n])

test('audited calls land in the chain and verify', opts, async () => {
  const { pool, q } = await fresh()
  try {
    const auditor = new Auditor({ sink: pgSink(q) })
    for (let i = 0; i < 5; i++) await auditor.run({ caller: 'test', tool: 'echo', args: { i } }, () => ({ content: [] }))
    await auditor.deny({ caller: 'test', tool: 'nope' }, 'unknown_tool')
    assert.deepEqual(await verify(q), [])
    const h = await head(q)
    assert.equal(h.rows, '11')
    assert.match(h.row_hash, /^[0-9a-f]{64}$/)
  } finally { await pool.end() }
})

test('300 parallel inserts never fork the chain', opts, async () => {
  const { pool, q } = await fresh()
  try {
    const sink = pgSink(q)
    await Promise.all(Array.from({ length: 300 }, (_, i) =>
      sink({ call_id: crypto.randomUUID(), phase: 'call', caller: 'race', tool: `t${i}` })))
    const forks = await pool.query('SELECT count(*)::int AS n FROM (SELECT prev_hash FROM mcp_audit.log GROUP BY 1 HAVING count(*) > 1) s')
    assert.equal(forks.rows[0].n, 0)
    assert.deepEqual(await verify(q), [])
  } finally { await pool.end() }
})

test('the log is append-only', opts, async () => {
  const { pool } = await fresh()
  try {
    await seed(pool, 3)
    await assert.rejects(pool.query("UPDATE mcp_audit.log SET caller = 'x'"), /append-only/)
    await assert.rejects(pool.query('DELETE FROM mcp_audit.log'), /append-only/)
    // Refused by the trigger, or first by the ack table's foreign key.
    await assert.rejects(pool.query('TRUNCATE mcp_audit.log'), /append-only|foreign key/)
  } finally { await pool.end() }
})

test('tampering is caught: an edited row, then a removed row', opts, async () => {
  const { pool, q } = await fresh()
  try {
    await seed(pool, 40)
    const id = await ids(pool)
    await pool.query('ALTER TABLE mcp_audit.log DISABLE TRIGGER no_change')
    await pool.query("UPDATE mcp_audit.log SET caller = 'tampered' WHERE id = $1", [id[20]])
    assert.match((await verify(q))[0].problem, /does not match its hash/)
    await pool.query("UPDATE mcp_audit.log SET caller = 'seed' WHERE id = $1", [id[20]])
    assert.deepEqual(await verify(q), [])
    await pool.query('DELETE FROM mcp_audit.log WHERE id = $1', [id[10]])
    assert.match((await verify(q))[0].problem, /chain broken/)
  } finally { await pool.end() }
})

test('an acknowledged fork verifies, and an ack cannot point at nothing', opts, async () => {
  const { pool, q } = await fresh()
  try {
    await seed(pool, 60)
    const id = await ids(pool)
    await pool.query('ALTER TABLE mcp_audit.log DISABLE TRIGGER no_change')
    // Make a fork, as the old race did: rows 30 and 31 both chain from row 29.
    const [a, b] = [id[28], id[30]]
    await pool.query('UPDATE mcp_audit.log SET prev_hash = (SELECT row_hash FROM mcp_audit.log WHERE id = $1) WHERE id = $2', [a, b])
    await rehash(pool, b)
    // Re-link and re-hash everything after it, so the fork is the only problem.
    for (let i = 31; i < id.length; i++) {
      await pool.query('UPDATE mcp_audit.log SET prev_hash = (SELECT row_hash FROM mcp_audit.log WHERE id = $1) WHERE id = $2', [id[i - 1], id[i]])
      await rehash(pool, id[i])
    }
    assert.match((await verify(q))[0].problem, /chain broken/)
    assert.equal(Number((await verify(q))[0].id), b)
    await pool.query("INSERT INTO mcp_audit.ack(row_id, links_to_id, reason) VALUES ($1, $2, 'fork from a race')", [b, a])
    assert.deepEqual(await verify(q), [])
    // An ack for a link to a row that does not exist is refused, and acks are append-only.
    await assert.rejects(pool.query("INSERT INTO mcp_audit.ack(row_id, links_to_id, reason) VALUES ($1, 999999, 'x')", [id[5]]), /foreign key/)
    await assert.rejects(pool.query('DELETE FROM mcp_audit.ack'), /append-only/)
    // An ack does not excuse a changed row.
    await pool.query("UPDATE mcp_audit.log SET caller = 'tampered' WHERE id = $1", [b])
    assert.match((await verify(q))[0].problem, /does not match its hash/)
  } finally { await pool.end() }
})
