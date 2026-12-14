import { ChainVerifier, type Ack, type AuditRow, type ChainHead, type ChainProblem, type ChainedRow, type VerifyOptions } from './chain.js'

/**
 * Where the chain lives. Every adapter keeps the same promises:
 *
 * - append() is linearizable: it reads the head and inserts the next row under one
 *   lock or transaction, so concurrent appends (threads, processes, hosts sharing
 *   the store) never fork the chain. It throws when the row is not durably stored.
 * - rows() yields every row in id order.
 * - ack() records an acknowledged fork, and refuses one whose link is not a real,
 *   earlier row with a matching hash.
 */
export interface ChainStore {
  /** 'memory', 'file', 'sqlite' or 'postgres'. */
  readonly kind: string
  append(row: AuditRow): Promise<ChainedRow>
  rows(): AsyncIterable<ChainedRow>
  /** The last n rows, oldest first. */
  tail(n: number): Promise<ChainedRow[]>
  head(): Promise<ChainHead | null>
  acks(): Promise<Ack[]>
  ack(rowId: number, linksToId: number, reason: string): Promise<void>
  close(): Promise<void>
}

/** Walks a store's chain. An empty array means it is intact (and every anchor is still in it). */
export async function verify(store: ChainStore, opts: Omit<VerifyOptions, 'acks'> = {}): Promise<ChainProblem[]> {
  const v = new ChainVerifier({ ...opts, acks: await store.acks() })
  for await (const row of store.rows()) v.push(row)
  return v.finish()
}

/** The last row's hash and the row count. Store it outside the store to anchor the chain. */
export const head = (store: ChainStore) => store.head()

/** Every row, in id order, as an array. */
export async function exportRows(store: ChainStore): Promise<ChainedRow[]> {
  const out: ChainedRow[] = []
  for await (const r of store.rows()) out.push(r)
  return out
}

/** A one-at-a-time queue, for stores whose own lock does not cover callers in the same process. */
export function mutex() {
  let tail: Promise<unknown> = Promise.resolve()
  return <T>(fn: () => Promise<T>): Promise<T> => {
    const run = tail.then(fn, fn)
    tail = run.catch(() => {})
    return run
  }
}
