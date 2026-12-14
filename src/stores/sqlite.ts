import { createRequire } from 'node:module'
import { chainRow, checkAck, GENESIS, type Ack, type AuditRow, type ChainedRow } from '../chain.js'
import type { ChainStore } from '../store.js'

/** The SQLite schema. Idempotent; sqliteStore() runs it on open. */
export const SQLITE_SCHEMA = `
CREATE TABLE IF NOT EXISTS mcp_audit_log (
  id           INTEGER PRIMARY KEY,
  v            INTEGER NOT NULL,
  ts           TEXT NOT NULL,
  call_id      TEXT NOT NULL,
  phase        TEXT NOT NULL CHECK (phase IN ('call', 'result', 'denied')),
  caller       TEXT NOT NULL,
  client_id    TEXT,
  user_id      TEXT,
  token_id     TEXT,
  tool         TEXT NOT NULL,
  scope        TEXT,
  outcome      TEXT,
  error        TEXT,
  duration_ms  INTEGER,
  result_bytes INTEGER,
  args         TEXT,
  ip           TEXT,
  user_agent   TEXT,
  prev_hash    TEXT NOT NULL,
  row_hash     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mcp_audit_log_call ON mcp_audit_log (call_id);

CREATE TRIGGER IF NOT EXISTS mcp_audit_log_no_update BEFORE UPDATE ON mcp_audit_log
BEGIN SELECT RAISE(ABORT, 'mcp_audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS mcp_audit_log_no_delete BEFORE DELETE ON mcp_audit_log
BEGIN SELECT RAISE(ABORT, 'mcp_audit_log is append-only'); END;
-- A new row must extend the head: a higher id, and the head's hash as its prev_hash.
CREATE TRIGGER IF NOT EXISTS mcp_audit_log_link BEFORE INSERT ON mcp_audit_log
WHEN NEW.id <= coalesce((SELECT max(id) FROM mcp_audit_log), 0)
  OR NEW.prev_hash IS NOT coalesce((SELECT row_hash FROM mcp_audit_log ORDER BY id DESC LIMIT 1), '${GENESIS}')
BEGIN SELECT RAISE(ABORT, 'mcp_audit_log: the new row does not extend the chain head'); END;

CREATE TABLE IF NOT EXISTS mcp_audit_ack (
  row_id      INTEGER PRIMARY KEY REFERENCES mcp_audit_log (id),
  links_to_id INTEGER NOT NULL REFERENCES mcp_audit_log (id),
  reason      TEXT NOT NULL,
  acked_at    TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS mcp_audit_ack_no_update BEFORE UPDATE ON mcp_audit_ack
BEGIN SELECT RAISE(ABORT, 'mcp_audit_ack is append-only'); END;
CREATE TRIGGER IF NOT EXISTS mcp_audit_ack_no_delete BEFORE DELETE ON mcp_audit_ack
BEGIN SELECT RAISE(ABORT, 'mcp_audit_ack is append-only'); END;
CREATE TRIGGER IF NOT EXISTS mcp_audit_ack_link BEFORE INSERT ON mcp_audit_ack
WHEN NEW.links_to_id >= NEW.row_id
  OR (SELECT row_hash FROM mcp_audit_log WHERE id = NEW.links_to_id)
     IS NOT (SELECT prev_hash FROM mcp_audit_log WHERE id = NEW.row_id)
  OR (SELECT row_hash FROM mcp_audit_log WHERE id = NEW.links_to_id) IS NULL
BEGIN SELECT RAISE(ABORT, 'mcp_audit_ack: the link must be an earlier row whose row_hash is this row''s prev_hash'); END;
`

const COLS = ['id', 'v', 'ts', 'call_id', 'phase', 'caller', 'client_id', 'user_id', 'token_id', 'tool', 'scope',
  'outcome', 'error', 'duration_ms', 'result_bytes', 'args', 'ip', 'user_agent', 'prev_hash', 'row_hash'] as const

/** A stored row back to a ChainedRow: nulls dropped, args parsed. */
function fromDb(r: Record<string, any>): ChainedRow {
  const out: Record<string, unknown> = {}
  for (const k of COLS) {
    const v = r[k]
    if (v === null || v === undefined) continue
    out[k] = k === 'args' ? JSON.parse(v) : v
  }
  return out as unknown as ChainedRow
}

export interface SqliteStoreOptions {
  /** How long to wait for another writer's lock, in ms. Default 10 s. */
  busyTimeoutMs?: number
}

/**
 * SQLite through Node's built-in `node:sqlite` (Node 22.13+). Tables
 * mcp_audit_log and mcp_audit_ack, created on open; triggers refuse UPDATE and
 * DELETE. append() runs in a BEGIN IMMEDIATE transaction, which holds SQLite's
 * write lock from reading the head to inserting the row, across processes too.
 */
export function sqliteStore(path: string, opts: SqliteStoreOptions = {}): ChainStore {
  const { DatabaseSync } = createRequire(import.meta.url)('node:sqlite') as typeof import('node:sqlite')
  const db = new DatabaseSync(path)
  let closed = false
  db.exec(`PRAGMA busy_timeout = ${Math.trunc(opts.busyTimeoutMs ?? 10_000)}`)
  if (path !== ':memory:') db.exec('PRAGMA journal_mode = WAL')
  db.exec('PRAGMA synchronous = FULL')
  db.exec('PRAGMA foreign_keys = ON')
  db.exec(SQLITE_SCHEMA)

  const headStmt = db.prepare('SELECT id, row_hash FROM mcp_audit_log ORDER BY id DESC LIMIT 1')
  const insert = db.prepare(`INSERT INTO mcp_audit_log (${COLS.join(', ')}) VALUES (${COLS.map(() => '?').join(', ')})`)

  function tx<T>(fn: () => T): T {
    db.exec('BEGIN IMMEDIATE')
    try { const out = fn(); db.exec('COMMIT'); return out }
    catch (err) { try { db.exec('ROLLBACK') } catch {} throw err }
  }

  return {
    kind: 'sqlite',
    async append(row: AuditRow) {
      // node:sqlite is synchronous, so nothing else in this process runs between these lines,
      // and BEGIN IMMEDIATE keeps other processes out.
      return tx(() => {
        const prev = headStmt.get() as { id: number; row_hash: string } | undefined
        const r = chainRow(row, prev ?? null, (prev?.id ?? 0) + 1)
        insert.run(...COLS.map(k => {
          const v = (r as any)[k]
          return v === undefined ? null : k === 'args' ? JSON.stringify(v) : v
        }))
        return r
      })
    },
    async *rows() {
      const page = db.prepare(`SELECT ${COLS.join(', ')} FROM mcp_audit_log WHERE id > ? ORDER BY id LIMIT 1000`)
      let after = -1
      for (;;) {
        const batch = page.all(after) as Record<string, any>[]
        if (!batch.length) return
        for (const r of batch) yield fromDb(r)
        after = batch.at(-1)!.id
      }
    },
    async tail(n) {
      if (n <= 0) return []
      const rows = db.prepare(`SELECT ${COLS.join(', ')} FROM mcp_audit_log ORDER BY id DESC LIMIT ?`).all(n) as Record<string, any>[]
      return rows.reverse().map(fromDb)
    },
    async head() {
      const r = db.prepare('SELECT id, ts, row_hash, (SELECT count(*) FROM mcp_audit_log) AS rows FROM mcp_audit_log ORDER BY id DESC LIMIT 1').get() as any
      return r ? { id: r.id, ts: r.ts, row_hash: r.row_hash, rows: r.rows } : null
    },
    async acks() {
      return db.prepare('SELECT row_id, links_to_id, reason, acked_at FROM mcp_audit_ack ORDER BY row_id').all() as unknown as Ack[]
    },
    async ack(rowId, linksToId, reason) {
      tx(() => {
        const get = db.prepare(`SELECT ${COLS.join(', ')} FROM mcp_audit_log WHERE id = ?`)
        const row = get.get(rowId) as any, target = get.get(linksToId) as any
        checkAck(row && fromDb(row), target && fromDb(target))
        db.prepare('INSERT INTO mcp_audit_ack (row_id, links_to_id, reason, acked_at) VALUES (?, ?, ?, ?)')
          .run(rowId, linksToId, reason, new Date().toISOString())
      })
    },
    async close() { if (!closed) { closed = true; db.close() } },
  }
}
