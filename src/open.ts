import type { ChainStore } from './store.js'
import { fileStore } from './stores/file.js'
import { memoryStore } from './stores/memory.js'
import { postgresStore } from './stores/postgres.js'
import { sqliteStore } from './stores/sqlite.js'

/**
 * Opens a store from a URL:
 *
 *   postgres://user:pass@host/db   (needs the `pg` package)
 *   sqlite:path/to/audit.db
 *   file:path/to/audit.jsonl
 *   memory:
 */
export async function openStore(url: string): Promise<ChainStore> {
  if (/^postgres(ql)?:\/\//.test(url)) {
    let pg: any
    try { pg = (await import('pg' as string)).default } catch {
      throw new Error('a postgres:// store needs the pg package: npm install pg')
    }
    return postgresStore(new pg.Pool({ connectionString: url, max: 4 }), { endPoolOnClose: true })
  }
  if (url.startsWith('sqlite:')) return sqliteStore(url.slice('sqlite:'.length))
  if (url.startsWith('file:')) return fileStore(url.slice('file:'.length))
  if (url === 'memory:') return memoryStore()
  throw new Error(`unknown store: ${url} (use postgres://..., sqlite:path, file:path or memory:)`)
}
