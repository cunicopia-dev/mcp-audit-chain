import { parseArgs } from 'node:util'
import { ChainVerifier, type Anchor } from './chain.js'
import { anchor, fileAnchor, gitAnchor, readAnchors } from './anchor.js'
import { openStore } from './open.js'
import { migrationSql } from './stores/postgres.js'

const USAGE = `usage: mcp-audit-chain <command> [--store <url>]

  verify  --store <url> [--against <anchors.jsonl>]...
          walk the chain; with --against, also check that every anchored head is still in it
  head    --store <url>            the last row's id and hash, and the row count (JSON)
  tail    --store <url> [-n 20]    the last n rows (JSON lines)
  export  --store <url>            every row (JSON lines; readable again as a file: store)
  anchor  --store <url> --to <file:path | git:repo-dir>
          record the head outside the store
  sql     print the Postgres migration:  npx mcp-audit-chain sql | psql "$DATABASE_URL"

Stores: postgres://...  sqlite:path  file:path   (or set MCP_AUDIT_STORE)

verify exits 0 when the chain is intact, 1 when it is not, 2 on error.`

export async function main(argv: string[]): Promise<number> {
  const { positionals, values } = parseArgs({
    args: argv,
    allowPositionals: true,
    options: {
      store: { type: 'string' },
      against: { type: 'string', multiple: true },
      to: { type: 'string' },
      n: { type: 'string', short: 'n' },
      help: { type: 'boolean', short: 'h' },
    },
  })
  const cmd = positionals[0]
  if (!cmd || values.help) { console.log(USAGE); return cmd || values.help ? 0 : 2 }
  if (cmd === 'sql') { process.stdout.write(migrationSql()); return 0 }
  if (!['verify', 'head', 'tail', 'export', 'anchor'].includes(cmd)) { console.error(USAGE); return 2 }

  const url = values.store ?? process.env.MCP_AUDIT_STORE
  if (!url) { console.error('give --store <url> or set MCP_AUDIT_STORE'); return 2 }
  const store = await openStore(url)
  try {
    switch (cmd) {
      case 'verify': {
        const anchors: Anchor[] = []
        for (const path of values.against ?? []) anchors.push(...await readAnchors(path))
        const v = new ChainVerifier({ acks: await store.acks(), anchors })
        let rows = 0
        for await (const r of store.rows()) { v.push(r); rows++ }
        const problems = v.finish()
        if (!problems.length) {
          console.log(`ok: ${rows} rows, chain intact${anchors.length ? `, ${anchors.length} anchors present` : ''}`)
          return 0
        }
        for (const p of problems) console.log(`row ${p.id}: ${p.problem}`)
        console.log(`${problems.length} problem${problems.length === 1 ? '' : 's'} in ${rows} rows`)
        return 1
      }
      case 'head': {
        console.log(JSON.stringify(await store.head()))
        return 0
      }
      case 'tail': {
        const n = values.n === undefined ? 20 : Number(values.n)
        if (!Number.isInteger(n) || n < 0) { console.error('-n must be a whole number'); return 2 }
        for (const r of await store.tail(n)) console.log(JSON.stringify(r))
        return 0
      }
      case 'export': {
        for await (const r of store.rows()) process.stdout.write(JSON.stringify(r) + '\n')
        return 0
      }
      case 'anchor': {
        const to = values.to
        const sink = to?.startsWith('file:') ? fileAnchor(to.slice(5)) : to?.startsWith('git:') ? gitAnchor(to.slice(4)) : null
        if (!sink) { console.error('give --to file:<path> or --to git:<repo-dir>'); return 2 }
        const a = await anchor(store, sink)
        console.log(a ? JSON.stringify(a) : 'the chain is empty: nothing to anchor')
        return 0
      }
    }
    return 2
  } finally { await store.close() }
}
