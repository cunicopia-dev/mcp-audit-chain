# mcp-audit-chain

A tamper-evident audit log for MCP tool calls, in Postgres, SQLite or a plain
file.

Every tool call is written to the log **before** the tool runs. If the row
cannot be written, the tool does not run. The log is append-only and
hash-chained, so editing or deleting a row breaks the chain, and one command
tells you where.

```
call ──▶ write 'call' row ──▶ run the tool ──▶ write 'result' row
              │ fails
              ▼
         refuse the call (the tool never ran)
```

There is a Node package and a Python package. **Their logs are
interchangeable**: a log written by one verifies in the other, and servers in
both languages can append to the same log. See [Python](#python).

It was built for a personal MCP server that reaches mail, money and a house.
Once an agent can act on those, "what did it do, and who asked?" needs an
answer that the agent can't quietly change.

## Install

```bash
npm install mcp-audit-chain
```

Node 22.13 or later. The SQLite store uses Node's built-in `node:sqlite`, and
the file and memory stores need nothing. For Postgres, also
`npm install pg` and run the migration once:

```bash
npx mcp-audit-chain sql | psql "$DATABASE_URL"
```

## Use

With the MCP SDK, one call audits every tool, including tools you register
later:

```ts
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'
import { Auditor, auditTools, sqliteStore } from 'mcp-audit-chain'

const server = new McpServer({ name: 'my-server', version: '1.0.0' })
const auditor = new Auditor({ store: sqliteStore('audit.db') })

auditTools(server, auditor, {
  caller: ({ extra }) => extra.authInfo?.clientId ?? 'stdio',   // who asked
  info: ({ tool }) => ({ scope: tool.startsWith('send_') ? 'write' : 'read' }),
})
server.registerTool('echo', { inputSchema: { text: z.string() } }, async ({ text }) => ({
  content: [{ type: 'text', text }],
}))
```

If the log is unavailable, the client gets an error result,
`echo refused: audit log unavailable`, and the handler never runs.
`auditTools` does not see calls that the SDK refuses before a handler runs,
such as an unknown tool or invalid arguments. Log those with `auditor.deny()`
if you need them.

Without the SDK, or with a low-level `Server`, wrap each call yourself:

```ts
const result = await auditor.run(
  { caller: 'claude · ada', tool: name, scope: 'write', args: summarizeArgs(name, args) },
  () => runTool(name, args),
)
```

- `run()` writes the `call` row, runs the tool, and writes a `result` row with
  the outcome, duration and result size. If the `call` row fails, it throws
  `AuditUnavailableError` and the tool never runs.
- `deny()` writes one `denied` row for a refused call: an unknown tool, a
  missing scope, a rate limit.
- `summarizeArgs()` keeps enough to say what was asked and never a secret.
  Keys like `token`, `password` and `api_key` are redacted, long strings are
  cut, and big objects become their size. Give a tool its own summary when its
  arguments are private, for example a hash of an email query instead of the
  query.

[examples/server.ts](examples/server.ts) is a complete MCP server with every
call audited.

## Python

```bash
pip install mcp-audit-chain               # add [postgres] for psycopg
```

The Python package (3.10+) writes and verifies exactly the same chain. It works
with the official MCP Python SDK, `MCPServer` (mcp 2.x) and `FastMCP` (mcp 1.x):

```python
from mcp.server.mcpserver import MCPServer      # mcp 1.x: from mcp.server.fastmcp import FastMCP
from mcp_audit_chain import Auditor, audit_tools, sqlite_store

server = MCPServer("my-server")
audit_tools(server, Auditor(sqlite_store("audit.db")), caller="stdio")

@server.tool()
def echo(text: str) -> str:
    return text
```

**The logs are interchangeable with the Node package.** Both compute the same
hash for the same row, byte for byte, and each store uses the same schema,
triggers, lock and file format in both languages. So:

- a log written by a Node server verifies with the Python CLI, and the other
  way round;
- Node and Python servers can append to one SQLite database, one JSONL file or
  one Postgres table at the same time without forking the chain;
- `mcp-audit-chain-py` (or `python -m mcp_audit_chain`) has the same commands
  and prints the same output as `npx mcp-audit-chain`.

CI checks all three on every change, and both test suites check the same
golden vectors ([test/vectors/chain-v1.json](test/vectors/chain-v1.json)).
See [python/README.md](python/README.md) for the Python API and the few API
differences.

## Stores

| Store | Open with | URL for the CLI | Concurrent writers | Append-only enforced by |
|---|---|---|---|---|
| Postgres | `postgresStore(pool)` | `postgres://…` | Many processes and hosts (advisory lock, one transaction) | Triggers refuse UPDATE, DELETE, TRUNCATE and any insert that doesn't extend the head |
| SQLite | `sqliteStore(path)` | `sqlite:path` | Many processes on one host (`BEGIN IMMEDIATE`) | Triggers refuse UPDATE, DELETE and any insert that doesn't extend the head |
| JSONL file | `fileStore(path)` | `file:path` | Many processes on one host (an exclusive lock file) | Nothing: the chain shows edits |
| Memory | `memoryStore(rows?)` | `memory:` | One process | Nothing. For tests |

All four write the same rows with the same hashes, so rows exported from one
verify in any other. `openStore(url)` opens a store from its URL.

A store is a small interface (`ChainStore`): `append`, `rows`, `tail`, `head`,
`acks`, `ack` and `close`. `append` must be linearizable: it reads the head
and inserts the next row under one lock or transaction. To write your own
store, build each row with `chainRow(row, head, nextId)` while holding that
lock, then run [test/conformance.js](test/conformance.js) against it.

## How the chain works

```
row_hash = sha256_hex(prev_hash + JCS(row without prev_hash and row_hash))
```

JCS is the RFC 8785 JSON Canonicalization Scheme. The hashed row includes
`v` (the format version, now 1), `id` and `ts`, and leaves out absent fields.
The first row's `prev_hash` is 64 zeros. Any language with SHA-256 and a JCS
library can check a chain. In this package, `verifyRows(rows)` is the pure
check that every store uses.

## Check the chain

```bash
npx mcp-audit-chain verify --store "$DATABASE_URL"      # or sqlite:audit.db, file:audit.jsonl
npx mcp-audit-chain head   --store sqlite:audit.db      # the last row's id and hash, and the count
npx mcp-audit-chain tail   --store sqlite:audit.db -n 5
npx mcp-audit-chain export --store sqlite:audit.db > copy.jsonl   # a valid file: store
```

`verify` prints `ok: N rows, chain intact` and exits 0, or lists every
problem and exits 1:

| Problem | Meaning |
|---|---|
| `row content does not match its hash` | This row was edited. |
| `chain broken: a row before this one was removed or changed` | A row before this one was deleted, or its hash was rewritten. |
| `anchored row is missing: the log was truncated or rewritten` | An anchored head is gone (see below). |
| `anchored hash does not match this row: history was rewritten` | The chain was recomputed after the anchor. |

From code: `await verify(store)` returns the same list, `[]` when intact.

## Anchoring

A chain in one store proves the log is **internally consistent**. Someone who
can write the store can still cut rows off the end, or rewrite every row and
recompute every hash. To catch that, copy the head somewhere the store's host
can't write, and check against those copies later:

```ts
import { anchor, gitAnchor, fileAnchor } from 'mcp-audit-chain'

await anchor(store, gitAnchor('/srv/audit-anchors'))   // appends to a file in the repo and commits it
await anchor(store, fileAnchor('/mnt/worm/anchors.jsonl'))
```

Or from cron:

```bash
npx mcp-audit-chain anchor --store "$DATABASE_URL" --to git:/srv/audit-anchors
npx mcp-audit-chain verify --store "$DATABASE_URL" --against /srv/audit-anchors/mcp-audit-anchors.jsonl
```

`verify --against` checks that every anchored head is still in the chain with
the same hash. An anchor is only as safe as where it lives. A git repository
on the same disk as the database helps little until you push it somewhere
else (`gitAnchor(repo, { push: true })`). Object storage with retention, or a
public timestamp service, is safer still. `AnchorSink` is just
`(anchor) => Promise<void>`, so you can write your own.

## What it protects against, and what it doesn't

It **detects**:

- an edited row (its own hash fails);
- a deleted, inserted or reordered row in the middle (the next link fails);
- rows removed from the front (the first row no longer starts at zeros);
- rows removed from the end, or a fully recomputed chain, **if** you anchored
  a head that the change touched.

It does **not**:

- stop anyone. A Postgres superuser can disable the triggers, anyone with the
  SQLite file can drop them, and anyone who can write the JSONL file can edit
  it. The chain makes those changes visible. It does not prevent them.
- catch changes after your last anchor. Rows written since the last anchor
  can be dropped from the end without a trace. Anchor as often as that gap
  matters to you.
- sign anything. There are no keys. Whoever controls the store can build a
  fresh, self-consistent chain, and only anchors tell the two apart.
- vouch for the server. The log records what your server says: its caller
  string, its clock, its summary of the arguments. A compromised server
  process can skip the auditor entirely. "No record, no call" protects you
  from a log outage, not from the code that calls the tool.
- guarantee a `result` row. If the result write fails after the tool ran,
  the error goes to `onWriteError`, and the chain holds a `call` row with no
  `result`.
- redact perfectly. `summarizeArgs` redacts by key name and truncates. For
  sensitive tools, write a per-tool summary.

## Forks and acknowledgements

A fork is a row that links to a real earlier row other than its
predecessor. It is not tampering: a restored backup, or a bug like the one
below, can cause one. You can acknowledge a fork once, by hand:

```ts
await store.ack(rowId, linksToId, 'fork from the 0.1 id race, checked by hand')
```

Every store refuses an acknowledgement unless `linksToId` is an earlier row
whose `row_hash` equals the row's `prev_hash`. That makes it impossible to
excuse tampering: an edited row still fails its own hash, and a deleted row
leaves a link to a hash that no row has. Acknowledgements are append-only too.

## Upgrading from 0.1

0.1 hashed rows inside Postgres (`sha256(prev_hash || to_jsonb(row)::text)`),
which nothing outside Postgres can reproduce. 0.2 hashes in the library. Your
0.1 rows stay as they are and stay verifiable:

1. Upgrade the package and run the new migration
   (`npx mcp-audit-chain sql | psql "$DATABASE_URL"`). It adds a `v` column
   (0 for existing rows), drops the hashing trigger and adds one that checks
   links. The 0.1 library can't write after this, so deploy both together.
2. Replace `pgSink((text, params) => pool.query(text, params))` with
   `{ store: postgresStore(pool) }` in the `Auditor` options. The store needs
   the pool itself, because each append is a transaction.
3. Check with `npx mcp-audit-chain verify --store "$DATABASE_URL"`. New rows
   continue the old chain. In this **legacy mode**, the Postgres store
   recomputes each 0.1 row's hash in the database, the way 0.1 did. Outside
   Postgres, for example after `export`, a 0.1 row is reported as
   uncheckable, never as fine.

`SELECT * FROM mcp_audit.verify()` still checks a database that holds only
0.1 rows. Once a 0.2 row exists, it raises an error and points you to the
CLI, because SQL can't check the new hashes. A 0.1 hash covers `ts` as
`to_jsonb` printed it, in the session's TimeZone. If you have changed the
server's TimeZone since then, set it back for the check.

## Lessons built in

- **Take the id under the lock.** The first version linked each new row to
  "the row with the highest id", but the id came from the column default,
  which runs before the trigger takes its lock. Three tool calls in one
  millisecond got ids out of chain order and forked the chain. `verify()`
  then reported "a row before this one was removed", which reads like
  tampering and wasn't. Every store now draws the id while it holds the lock
  that it reads the head under. The Postgres trigger refuses any insert whose
  id or `prev_hash` doesn't extend the head, so a writer that skips the lock
  is refused instead of forking the chain. (0.1 ids advanced by two, because
  the default and the trigger both drew from the sequence. 0.2 ids advance by
  one.)
- **Forks can be acknowledged, tampering can't.** See above.

## Develop

```bash
npm install
npm test                                  # unit tests and the memory, file and SQLite stores
DATABASE_URL=postgres://... npm test      # plus Postgres (use a scratch database: it drops schema mcp_audit)

cd python
uv sync
uv run pytest                             # the Python suite, plus the cross-language tests once `npm install` has built dist/
```

`node test/vectors/generate.js` rewrites the golden vectors from the Node
package. Both suites fail if either language disagrees with them.

Every store runs the same conformance suite
([test/conformance.js](test/conformance.js)): concurrent appends in one
process and across four, edits, deletes, truncation, rewrites against
anchors, acknowledgements, and exported rows verified in another store.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). If you build on
mcp-audit-chain, keep the NOTICE with your copy.
