import { chainRow, checkAck, type Ack, type AuditRow, type ChainedRow } from '../chain.js'
import type { ChainStore } from '../store.js'

export interface MemoryStore extends ChainStore {
  /** The rows themselves. Tests may change them to simulate tampering. */
  data: ChainedRow[]
  ackData: Ack[]
}

/**
 * A chained store in an array. For tests, and to verify rows exported from
 * another store: `verify(memoryStore(rows))`.
 */
export function memoryStore(rows: ChainedRow[] = [], acks: Ack[] = []): MemoryStore {
  const store: MemoryStore = {
    kind: 'memory',
    data: rows,
    ackData: acks,
    async append(row: AuditRow) {
      // No await between reading the head and pushing: this is atomic in one process.
      const prev = store.data.at(-1) ?? null
      const r = chainRow(row, prev, (prev?.id ?? 0) + 1)
      store.data.push(r)
      return structuredClone(r)
    },
    async *rows() { for (const r of store.data) yield structuredClone(r) },
    async tail(n) { return structuredClone(n > 0 ? store.data.slice(-n) : []) },
    async head() {
      const last = store.data.at(-1)
      return last ? { id: last.id, ts: last.ts, row_hash: last.row_hash, rows: store.data.length } : null
    },
    async acks() { return structuredClone(store.ackData) },
    async ack(rowId, linksToId, reason) {
      if (store.ackData.some(a => a.row_id === rowId)) throw new Error('ack: this row is already acknowledged')
      checkAck(store.data.find(r => r.id === rowId), store.data.find(r => r.id === linksToId))
      store.ackData.push({ row_id: rowId, links_to_id: linksToId, reason, acked_at: new Date().toISOString() })
    },
    async close() {},
  }
  return store
}
