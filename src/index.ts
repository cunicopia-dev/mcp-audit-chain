/**
 * mcp-audit-chain: record every MCP tool call before it runs, in a hash-chained,
 * append-only Postgres table. No record, no call.
 */
import { createHash, randomUUID } from 'node:crypto'
import { readFileSync } from 'node:fs'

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

/** What one call is about. Everything except the phase-specific columns. */
export type CallInfo = Omit<AuditRow, 'call_id' | 'phase' | 'outcome' | 'error' | 'duration_ms' | 'result_bytes'>

/** Somewhere rows go. It must throw when a row cannot be stored. */
export type AuditSink = (row: AuditRow) => Promise<void>

/**
 * Runs one parameterized statement. node-postgres works as is:
 * `pgSink((text, params) => pool.query(text, params))`.
 */
export type Query = (text: string, params: unknown[]) => Promise<{ rows: any[] } | any>

/** Thrown when the 'call' row cannot be written. The tool has not run. */
export class AuditUnavailableError extends Error {
  constructor(public readonly tool: string, cause: unknown) {
    super(`${tool} refused: audit log unavailable`, { cause })
    this.name = 'AuditUnavailableError'
  }
}

const INSERT = `INSERT INTO mcp_audit.log
  (call_id, phase, caller, client_id, user_id, token_id, tool, scope, outcome, error,
   duration_ms, result_bytes, args, ip, user_agent)
  VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13::jsonb, $14, $15)`

/** A sink that writes to the mcp_audit.log table. */
export function pgSink(query: Query): AuditSink {
  return async (r) => {
    await query(INSERT, [
      r.call_id, r.phase, r.caller, r.client_id ?? null, r.user_id ?? null, r.token_id ?? null,
      r.tool, r.scope ?? null, r.outcome ?? null, r.error ? r.error.slice(0, 500) : null,
      r.duration_ms ?? null, r.result_bytes ?? null, JSON.stringify(r.args ?? {}),
      r.ip ?? null, r.user_agent ? r.user_agent.slice(0, 300) : null,
    ])
  }
}

/** A sink that keeps rows in an array. For tests and local development; it has no chain. */
export function memorySink(rows: AuditRow[] = []): AuditSink & { rows: AuditRow[] } {
  const sink = (async (r: AuditRow) => { rows.push(structuredClone(r)) }) as AuditSink & { rows: AuditRow[] }
  sink.rows = rows
  return sink
}

export interface AuditorOptions {
  sink: AuditSink
  /** Where to report a 'result' or 'denied' row that failed to write. Defaults to console.error. */
  onWriteError?: (err: unknown, row: AuditRow) => void
  /** How big a result was, for the result_bytes column. Defaults to the JSON length. */
  measure?: (result: unknown) => number
  /** Whether a result that returned normally is still an error (MCP's isError). */
  isError?: (result: unknown) => string | undefined
}

const defaultMeasure = (res: unknown) => {
  if (res == null) return 0
  try { return JSON.stringify(res).length } catch { return 0 }
}

/** MCP CallToolResult convention: isError plus the first text block as the message. */
const defaultIsError = (res: any): string | undefined =>
  res && typeof res === 'object' && res.isError ? String(res.content?.[0]?.text ?? 'error') : undefined

export class Auditor {
  private readonly sink: AuditSink
  private readonly onWriteError: (err: unknown, row: AuditRow) => void
  private readonly measure: (result: unknown) => number
  private readonly isError: (result: unknown) => string | undefined

  constructor(opts: AuditorOptions) {
    this.sink = opts.sink
    this.onWriteError = opts.onWriteError ?? ((err, row) => console.error(`[mcp-audit] could not record ${row.phase} for ${row.tool}`, err))
    this.measure = opts.measure ?? defaultMeasure
    this.isError = opts.isError ?? defaultIsError
  }

  /**
   * Records the call, runs `fn`, records the result and returns it.
   * If the call cannot be recorded, throws AuditUnavailableError and `fn` never runs.
   * If `fn` throws, the error is recorded and rethrown.
   */
  async run<T>(info: CallInfo, fn: () => Promise<T> | T): Promise<T> {
    const base = { ...info, call_id: randomUUID() }
    try { await this.sink({ ...base, phase: 'call' }) }
    catch (err) { throw new AuditUnavailableError(info.tool, err) }

    const started = Date.now()
    let result: T
    try { result = await fn() }
    catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      await this.write({ ...base, phase: 'result', outcome: 'error', error: msg, duration_ms: Date.now() - started, result_bytes: 0 })
      throw err
    }
    const error = this.isError(result)
    await this.write({
      ...base, phase: 'result', outcome: error ? 'error' : 'ok', error,
      duration_ms: Date.now() - started, result_bytes: this.measure(result),
    })
    return result
  }

  /** Records a refused call (unknown tool, missing scope, rate limit). Never throws. */
  async deny(info: CallInfo, reason: string): Promise<void> {
    await this.write({ ...info, call_id: randomUUID(), phase: 'denied', outcome: reason })
  }

  private async write(row: AuditRow) {
    try { await this.sink(row) } catch (err) { this.onWriteError(err, row) }
  }
}

const SECRET_KEY = /token|secret|password|passwd|authorization|cookie|bearer|api[_-]?key|credential/i

/** A short, stable fingerprint: lets you match two calls without storing what was asked. */
export const fingerprint = (s: string) => createHash('sha256').update(s).digest('hex').slice(0, 16)

export interface SummarizeOptions {
  /** Per-tool summaries. A tool listed here gets exactly what its function returns. */
  tools?: Record<string, (args: Record<string, any>) => Record<string, unknown>>
  /** Strings longer than this are cut. Default 200. */
  maxString?: number
  /** Objects and arrays whose JSON is longer than this become "[object N bytes]". Default 300. */
  maxJson?: number
  /** Keys whose values are replaced with "[redacted]". Default: token, secret, password, api key, cookie... */
  secretKeys?: RegExp
}

/**
 * What goes in the args column: enough to say what was asked, never a secret.
 * Secret-looking keys are redacted, long strings cut, big objects reduced to a size.
 */
export function summarizeArgs(tool: string, args: Record<string, any> = {}, opts: SummarizeOptions = {}): Record<string, unknown> {
  const custom = opts.tools?.[tool]
  if (custom) return custom(args)
  const maxString = opts.maxString ?? 200
  const maxJson = opts.maxJson ?? 300
  const secret = opts.secretKeys ?? SECRET_KEY
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(args)) {
    if (secret.test(k)) { out[k] = '[redacted]'; continue }
    if (typeof v === 'string') out[k] = v.length > maxString ? `${v.slice(0, maxString)}… (${v.length} chars)` : v
    else if (v === null || typeof v !== 'object') out[k] = v
    else {
      const j = JSON.stringify(v)
      out[k] = j.length > maxJson ? `[${Array.isArray(v) ? 'array' : 'object'} ${j.length} bytes]` : v
    }
  }
  return out
}

export interface ChainProblem { id: string; problem: string }
export interface ChainHead { id: string; ts: Date; row_hash: string; rows: string }

const rowsOf = (res: any): any[] => (Array.isArray(res) ? res : res?.rows ?? [])

/** Walks the chain. An empty array means it is intact. */
export async function verify(query: Query): Promise<ChainProblem[]> {
  return rowsOf(await query('SELECT id::text AS id, problem FROM mcp_audit.verify()', []))
}

/** The last row's hash. Store it outside the database to anchor the chain. */
export async function head(query: Query): Promise<ChainHead | null> {
  return rowsOf(await query('SELECT id::text AS id, ts, row_hash, rows::text AS rows FROM mcp_audit.head()', []))[0] ?? null
}

/** The migration, as text. Run it once with psql or your migration tool. */
export function migrationSql(): string {
  return readFileSync(new URL('../sql/mcp-audit.sql', import.meta.url), 'utf8')
}
