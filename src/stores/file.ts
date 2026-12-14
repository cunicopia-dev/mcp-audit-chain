import { open, readFile, unlink, stat } from 'node:fs/promises'
import { createReadStream } from 'node:fs'
import { createInterface } from 'node:readline'
import { setTimeout as sleep } from 'node:timers/promises'
import { chainRow, checkAck, type Ack, type AuditRow, type ChainedRow } from '../chain.js'
import { mutex, type ChainStore } from '../store.js'

export interface FileStoreOptions {
  /** How long append() waits for another process's lock before it gives up (and the call is refused). Default 10 s. */
  lockTimeoutMs?: number
  /** fsync after every append. Default true: a row the auditor counted on must survive a crash. */
  fsync?: boolean
}

/**
 * Append-only JSON Lines: one row per line, in `path`, and acknowledged forks in
 * `path + '.acks.jsonl'`. Writers take `path + '.lock'` (created exclusively), so
 * several processes can share the file. No dependencies.
 *
 * Nothing stops a user with write access from editing the file: the chain shows
 * that it happened, and anchors show a rewrite of the whole file.
 */
export function fileStore(path: string, opts: FileStoreOptions = {}): ChainStore {
  const lockPath = `${path}.lock`
  const ackPath = `${path}.acks.jsonl`
  const timeout = opts.lockTimeoutMs ?? 10_000
  const fsync = opts.fsync ?? true
  const local = mutex()

  async function withLock<T>(fn: () => Promise<T>): Promise<T> {
    return local(async () => {
      const deadline = Date.now() + timeout
      for (let wait = 2; ; wait = Math.min(wait * 2, 50)) {
        try {
          const fh = await open(lockPath, 'wx')
          await fh.writeFile(String(process.pid))
          await fh.close()
          break
        } catch (err: any) {
          if (err.code !== 'EEXIST') throw err
          if (await staleLock()) { await unlink(lockPath).catch(() => {}); continue }
          if (Date.now() > deadline) throw new Error(`could not lock ${path}: ${lockPath} is held`)
          await sleep(wait + Math.random() * wait)
        }
      }
      try { return await fn() } finally { await unlink(lockPath).catch(() => {}) }
    })
  }

  /** A lock whose process is gone (same host), or an empty lock left by a crash. */
  async function staleLock(): Promise<boolean> {
    try {
      const text = await readFile(lockPath, 'utf8')
      const pid = Number(text)
      if (!text) return Date.now() - (await stat(lockPath)).mtimeMs > timeout
      if (!Number.isInteger(pid) || pid <= 0) return false
      try { process.kill(pid, 0); return false } catch (e: any) { return e.code === 'ESRCH' }
    } catch { return false }
  }

  /** The last complete line, read backwards from the end. */
  async function lastLine(): Promise<string | null> {
    let fh
    try { fh = await open(path, 'r') } catch (e: any) { if (e.code === 'ENOENT') return null; throw e }
    try {
      const { size } = await fh.stat()
      if (size === 0) return null
      const end = Buffer.alloc(1)
      await fh.read(end, 0, 1, size - 1)
      if (end[0] !== 0x0a) throw new Error(`${path} ends with a partial line (a crash mid-write?). Inspect it before appending.`)
      let pos = size - 1
      const chunks: Buffer[] = []
      while (pos > 0) {
        const len = Math.min(65536, pos)
        const buf = Buffer.alloc(len)
        await fh.read(buf, 0, len, pos - len)
        pos -= len
        const nl = buf.lastIndexOf(0x0a)
        if (nl >= 0) { chunks.unshift(buf.subarray(nl + 1)); break }
        chunks.unshift(buf)
      }
      return Buffer.concat(chunks).toString('utf8')
    } finally { await fh.close() }
  }

  async function* lines(file: string): AsyncGenerator<[number, string]> {
    let stream
    try { await stat(file); stream = createReadStream(file, 'utf8') } catch (e: any) { if (e.code === 'ENOENT') return; throw e }
    let n = 0
    for await (const line of createInterface({ input: stream, crlfDelay: Infinity })) {
      n++
      if (line.trim()) yield [n, line]
    }
  }

  async function* rows(): AsyncGenerator<ChainedRow> {
    for await (const [n, line] of lines(path)) {
      try { yield JSON.parse(line) } catch { throw new Error(`${path}:${n} is not valid JSON`) }
    }
  }

  async function appendLine(file: string, line: string) {
    const fh = await open(file, 'a')
    try { await fh.write(line); if (fsync) await fh.sync() } finally { await fh.close() }
  }

  return {
    kind: 'file',
    append: (row: AuditRow) => withLock(async () => {
      const last = await lastLine()
      const prev = last ? JSON.parse(last) as ChainedRow : null
      const r = chainRow(row, prev, (prev?.id ?? 0) + 1)
      await appendLine(path, JSON.stringify(r) + '\n')
      return r
    }),
    rows,
    async tail(n) {
      const out: ChainedRow[] = []
      if (n <= 0) return out
      for await (const r of rows()) { out.push(r); if (out.length > n) out.shift() }
      return out
    },
    async head() {
      let last: ChainedRow | null = null, count = 0
      for await (const r of rows()) { last = r; count++ }
      return last ? { id: last.id, ts: last.ts, row_hash: last.row_hash, rows: count } : null
    },
    async acks() {
      const out: Ack[] = []
      for await (const [, line] of lines(ackPath)) out.push(JSON.parse(line))
      return out
    },
    ack: (rowId, linksToId, reason) => withLock(async () => {
      for await (const [, line] of lines(ackPath)) if (JSON.parse(line).row_id === rowId) throw new Error('ack: this row is already acknowledged')
      let row: ChainedRow | undefined, target: ChainedRow | undefined
      for await (const r of rows()) { if (r.id === rowId) row = r; if (r.id === linksToId) target = r }
      checkAck(row, target)
      await appendLine(ackPath, JSON.stringify({ row_id: rowId, links_to_id: linksToId, reason, acked_at: new Date().toISOString() }) + '\n')
    }),
    async close() {},
  }
}
