import { readFileSync } from 'node:fs'
import { chainRow, type Ack, type AuditRow, type ChainedRow } from '../chain.js'
import type { ChainStore } from '../store.js'

type Result = { rows: any[] }
/** A connection: node-postgres's PoolClient or Client works as is. */
export interface PgClient {
  query(text: string, params?: unknown[]): Promise<Result>
  release?(): void
}
/** A pool: node-postgres's Pool works as is. append() needs one connection per transaction. */
export interface PgPool {
  connect(): Promise<PgClient>
  query(text: string, params?: unknown[]): Promise<Result>
  end?(): Promise<void>
}

const COLS = ['id', 'v', 'ts', 'call_id', 'phase', 'caller', 'client_id', 'user_id', 'token_id', 'tool', 'scope',
  'outcome', 'error', 'duration_ms', 'result_bytes', 'args', 'ip', 'user_agent', 'prev_hash', 'row_hash'] as const

// ts as the exact ISO string the library hashed (millisecond precision, UTC), whatever
// the driver's date parsing. 0.1 rows lose their microseconds here, but they are
// checked in the database (legacy_ok), not from this text.
// Every ORDER BY below names l.id: a bare `id` would sort by the text alias ('9' > '10').
const SELECT = `SELECT id::text AS id, v, to_char(ts AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS ts,
  call_id::text AS call_id, phase, caller, client_id, user_id, token_id, tool, scope, outcome, error,
  duration_ms, result_bytes, args, ip, user_agent, prev_hash, row_hash,
  CASE WHEN v = 0 THEN mcp_audit.legacy_ok(l) END AS legacy_ok
  FROM mcp_audit.log l`

const INSERT = `INSERT INTO mcp_audit.log (${COLS.join(', ')})
  VALUES (${COLS.map((c, i) => `$${i + 1}${c === 'args' ? '::jsonb' : c === 'ts' ? '::timestamptz' : ''}`).join(', ')})`

const LOCK = "SELECT pg_advisory_xact_lock(hashtext('mcp_audit.log'))"

function fromDb(r: Record<string, any>): ChainedRow {
  const out: Record<string, unknown> = {}
  for (const k of [...COLS, 'legacy_ok']) {
    const v = r[k]
    if (v === null || v === undefined) continue
    out[k] = k === 'id' ? Number(v) : k === 'args' && typeof v === 'string' ? JSON.parse(v) : v
  }
  return out as unknown as ChainedRow
}

/**
 * Postgres, schema mcp_audit (run `npx mcp-audit-chain sql | psql` first).
 * append() takes the advisory lock, reads the head, draws the id from the sequence
 * and inserts, all in one transaction, so ids follow chain order.
 */
export function postgresStore(pool: PgPool, opts: { endPoolOnClose?: boolean } = {}): ChainStore {
  async function tx<T>(fn: (c: PgClient) => Promise<T>): Promise<T> {
    const c = await pool.connect()
    try {
      await c.query('BEGIN')
      const out = await fn(c)
      await c.query('COMMIT')
      return out
    } catch (err) {
      await c.query('ROLLBACK').catch(() => {})
      throw err
    } finally { c.release?.() }
  }

  return {
    kind: 'postgres',
    append: (row: AuditRow) => tx(async (c) => {
      await c.query(LOCK)
      const prev = (await c.query('SELECT l.id::text AS id, l.row_hash FROM mcp_audit.log l ORDER BY l.id DESC LIMIT 1')).rows[0]
      const { id } = (await c.query("SELECT nextval(pg_get_serial_sequence('mcp_audit.log', 'id'))::text AS id")).rows[0]
      const r = chainRow(row, prev ? { id: Number(prev.id), row_hash: prev.row_hash } : null, Number(id))
      await c.query(INSERT, COLS.map(k => {
        const v = (r as any)[k]
        return v === undefined ? null : k === 'args' ? JSON.stringify(v) : v
      }))
      return r
    }),
    async *rows() {
      let after = '-1'
      for (;;) {
        const { rows } = await pool.query(`${SELECT} WHERE l.id > $1::bigint ORDER BY l.id LIMIT 1000`, [after])
        if (!rows.length) return
        for (const r of rows) yield fromDb(r)
        after = rows.at(-1).id
      }
    },
    async tail(n) {
      if (n <= 0) return []
      const { rows } = await pool.query(`${SELECT} ORDER BY l.id DESC LIMIT $1`, [n])
      return rows.reverse().map(fromDb)
    },
    async head() {
      const { rows } = await pool.query(`SELECT id::text AS id, to_char(ts AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS ts,
        row_hash, rows::text AS rows FROM mcp_audit.head()`)
      const r = rows[0]
      return r ? { id: Number(r.id), ts: r.ts, row_hash: r.row_hash, rows: Number(r.rows) } : null
    },
    async acks() {
      const { rows } = await pool.query(`SELECT row_id::text AS row_id, links_to_id::text AS links_to_id, reason, acked_at
        FROM mcp_audit.ack k ORDER BY k.row_id`)
      return rows.map((a): Ack => ({ row_id: Number(a.row_id), links_to_id: Number(a.links_to_id), reason: a.reason,
        acked_at: a.acked_at instanceof Date ? a.acked_at.toISOString() : String(a.acked_at) }))
    },
    async ack(rowId, linksToId, reason) {
      // The ack_link trigger refuses a link that is not an earlier row with a matching hash.
      await pool.query('INSERT INTO mcp_audit.ack (row_id, links_to_id, reason) VALUES ($1, $2, $3)', [rowId, linksToId, reason])
    },
    async close() { if (opts.endPoolOnClose) await pool.end?.() },
  }
}

/** The Postgres migration, as text. Run it once with psql or your migration tool. */
export function migrationSql(): string {
  return readFileSync(new URL('../../sql/mcp-audit.sql', import.meta.url), 'utf8')
}
