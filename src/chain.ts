/**
 * The chain itself, independent of where rows are stored.
 *
 *   row_hash = sha256_hex(prev_hash || JCS(row without prev_hash and row_hash))
 *
 * The hashed row carries `v` (the format version), `id` and `ts`, so a row cannot
 * move or change its time without breaking its hash. Absent fields are left out
 * (never null), so every store hashes the same row the same way.
 */
import { createHash } from 'node:crypto'
import { canonicalize } from './jcs.js'

/** The current row format. 0 is a 0.1 row, hashed by the Postgres trigger. */
export const FORMAT_VERSION = 1
/** The prev_hash of the first row. */
export const GENESIS = '0'.repeat(64)

export interface AuditRow {
  call_id: string
  phase: 'call' | 'result' | 'denied'
  caller: string
  client_id?: string
  user_id?: string
  token_id?: string
  tool: string
  scope?: string
  outcome?: string
  error?: string
  duration_ms?: number
  result_bytes?: number
  args?: Record<string, unknown>
  ip?: string
  user_agent?: string
}

/** A row as it sits in the chain. */
export interface ChainedRow extends AuditRow {
  v: number
  id: number
  ts: string
  prev_hash: string
  row_hash: string
  /**
   * Postgres only, for 0.1 rows (v = 0): whether the database recomputed the
   * trigger's hash and it matched. Not part of the row.
   */
  legacy_ok?: boolean
}

/** An acknowledged out-of-order link (a fork). See README, "Forks". */
export interface Ack {
  row_id: number
  links_to_id: number
  reason: string
  acked_at?: string
}

/** The end of the chain. */
export interface ChainHead {
  id: number
  ts: string
  row_hash: string
  rows: number
}

/** A copy of the head kept outside the store. */
export interface Anchor extends ChainHead {
  anchored_at: string
}

export interface ChainProblem {
  id: number
  problem: string
}

export const PROBLEMS = {
  content: 'row content does not match its hash',
  link: 'chain broken: a row before this one was removed or changed',
  order: 'row ids are out of order',
  version: 'unknown row format version',
  legacy: 'a 0.1 row: its hash can only be checked in Postgres',
  anchorChanged: 'anchored hash does not match this row: history was rewritten',
  anchorMissing: 'anchored row is missing: the log was truncated or rewritten',
} as const

const ROW_FIELDS = ['call_id', 'phase', 'caller', 'client_id', 'user_id', 'token_id', 'tool', 'scope',
  'outcome', 'error', 'duration_ms', 'result_bytes', 'args', 'ip', 'user_agent'] as const

const wellFormed = (_k: string, v: unknown) =>
  typeof v === 'string' ? (v as any).toWellFormed() : v

/**
 * The row exactly as every store will hand it back: known fields only, nulls
 * dropped, long text cut, args round-tripped through JSON, strings well-formed
 * (a lone surrogate would turn into U+FFFD on its way to UTF-8 storage).
 */
export function normalizeRow(row: AuditRow): AuditRow {
  const out: Record<string, unknown> = {}
  for (const k of ROW_FIELDS) {
    let v: unknown = (row as any)[k]
    if (v === undefined || v === null) continue
    if (k === 'error') v = String(v).slice(0, 500)
    if (k === 'user_agent') v = String(v).slice(0, 300)
    if (k === 'call_id') v = String(v).toLowerCase()
    if (k === 'duration_ms' || k === 'result_bytes') v = Math.round(Number(v))
    out[k] = v
  }
  return JSON.parse(JSON.stringify(out), wellFormed) as AuditRow
}

/** What goes into the hash: the row without its two hashes, nulls dropped. */
export function hashContent(row: ChainedRow): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(row)) {
    if (k === 'prev_hash' || k === 'row_hash' || k === 'legacy_ok' || v === null || v === undefined) continue
    out[k] = v
  }
  return out
}

export function hashRow(row: ChainedRow): string {
  return createHash('sha256').update(row.prev_hash + canonicalize(hashContent(row))).digest('hex')
}

/**
 * Builds the next row of the chain. A store calls this while it holds its lock,
 * with the head it read under that lock.
 */
export function chainRow(row: AuditRow, prev: { id: number; row_hash: string } | null, id: number, ts = new Date()): ChainedRow {
  if (prev && id <= prev.id) throw new Error(`id ${id} does not follow head ${prev.id}`)
  const r: ChainedRow = {
    v: FORMAT_VERSION, id, ts: ts.toISOString(), ...normalizeRow(row),
    prev_hash: prev?.row_hash ?? GENESIS, row_hash: '',
  }
  r.row_hash = hashRow(r)
  return r
}

/** Throws unless `target` may be acknowledged as the link of `row`. */
export function checkAck(row: ChainedRow | undefined, target: ChainedRow | undefined): void {
  if (!row) throw new Error('ack: no such row')
  if (!target) throw new Error('ack: links_to_id is not a row')
  if (target.id >= row.id) throw new Error('ack: a link must point at an earlier row')
  if (target.row_hash !== row.prev_hash) throw new Error("ack: the target's row_hash is not this row's prev_hash")
}

export interface VerifyOptions {
  acks?: Ack[]
  /** Heads recorded earlier. Each must still be in the chain, with the same hash. */
  anchors?: Pick<Anchor, 'id' | 'row_hash'>[]
}

/**
 * Walks a chain one row at a time, in id order, so a store can stream rows
 * through it. finish() returns every problem found, or [] when the chain is intact.
 */
export class ChainVerifier {
  private prev = GENESIS
  private lastId = -Infinity
  private readonly problems: ChainProblem[] = []
  private readonly acks = new Map<number, Ack>()
  private readonly ackTargets = new Set<number>()
  private readonly seen = new Map<number, string>()
  private readonly anchors = new Map<number, string>()

  constructor(opts: VerifyOptions = {}) {
    for (const a of opts.acks ?? []) { this.acks.set(Number(a.row_id), a); this.ackTargets.add(Number(a.links_to_id)) }
    for (const a of opts.anchors ?? []) this.anchors.set(Number(a.id), a.row_hash)
  }

  push(row: ChainedRow): void {
    const id = Number(row.id)
    if (!(id > this.lastId)) this.problems.push({ id, problem: PROBLEMS.order })
    this.lastId = id

    if (row.prev_hash !== this.prev) {
      const ack = this.acks.get(id)
      const target = ack && this.seen.get(Number(ack.links_to_id))
      if (!(target && target === row.prev_hash)) this.problems.push({ id, problem: PROBLEMS.link })
    }

    if (row.v === FORMAT_VERSION) {
      if (hashRow(row) !== row.row_hash) this.problems.push({ id, problem: PROBLEMS.content })
    } else if (row.v === 0) {
      if (row.legacy_ok === false) this.problems.push({ id, problem: PROBLEMS.content })
      else if (row.legacy_ok !== true) this.problems.push({ id, problem: PROBLEMS.legacy })
    } else {
      this.problems.push({ id, problem: PROBLEMS.version })
    }

    const anchored = this.anchors.get(id)
    if (anchored !== undefined) {
      if (anchored !== row.row_hash) this.problems.push({ id, problem: PROBLEMS.anchorChanged })
      this.anchors.delete(id)
    }
    if (this.ackTargets.has(id)) this.seen.set(id, row.row_hash)
    this.prev = row.row_hash
  }

  finish(): ChainProblem[] {
    for (const id of [...this.anchors.keys()].sort((a, b) => a - b)) this.problems.push({ id, problem: PROBLEMS.anchorMissing })
    this.anchors.clear()
    return this.problems
  }
}

/** Verifies rows in id order. Pure: the same answer whichever store they came from. */
export function verifyRows(rows: Iterable<ChainedRow>, opts: VerifyOptions = {}): ChainProblem[] {
  const v = new ChainVerifier(opts)
  for (const r of rows) v.push(r)
  return v.finish()
}
