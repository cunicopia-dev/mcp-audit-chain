import { createHash, randomUUID } from 'node:crypto'
import type { AuditRow } from './chain.js'
import type { ChainStore } from './store.js'

/** What one call is about. Everything except the phase-specific columns. */
export type CallInfo = Omit<AuditRow, 'call_id' | 'phase' | 'outcome' | 'error' | 'duration_ms' | 'result_bytes'>

/** Somewhere rows go. It must throw when a row cannot be stored. */
export type AuditSink = (row: AuditRow) => Promise<unknown>

/** A sink that appends to a chained store. */
export const storeSink = (store: ChainStore): AuditSink => (row) => store.append(row)

/** Thrown when the 'call' row cannot be written. The tool has not run. */
export class AuditUnavailableError extends Error {
  constructor(public readonly tool: string, cause: unknown) {
    super(`${tool} refused: audit log unavailable`, { cause })
    this.name = 'AuditUnavailableError'
  }
}

/** A sink that keeps rows in an array, unchained. For unit tests; use memoryStore() for a chain. */
export function memorySink(rows: AuditRow[] = []): AuditSink & { rows: AuditRow[] } {
  const sink = (async (r: AuditRow) => { rows.push(structuredClone(r)) }) as AuditSink & { rows: AuditRow[] }
  sink.rows = rows
  return sink
}

export interface AuditorOptions {
  /** Where rows go: a chained store... */
  store?: ChainStore
  /** ...or any sink. Give one of the two. */
  sink?: AuditSink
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
    const sink = opts.sink ?? (opts.store && storeSink(opts.store))
    if (!sink) throw new TypeError('Auditor needs a store or a sink')
    this.sink = sink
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
