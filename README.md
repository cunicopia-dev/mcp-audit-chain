# mcp-audit-chain

A tamper-evident audit log for MCP tool calls, in Postgres.

Every tool call is written to the log **before** the tool runs. If the row
cannot be written, the tool does not run. The log is append-only and
hash-chained, so editing or deleting a row breaks the chain, and one SQL call
tells you where.

```
call ──▶ write 'call' row ──▶ run the tool ──▶ write 'result' row
              │ fails
              ▼
         refuse the call (the tool never ran)
```

It was built for a personal MCP server that reaches mail, money and a house.
Once an agent can act on those, "what did it do, and who asked?" needs an
answer that the agent can't quietly change.

## Install

```bash
npm install mcp-audit-chain pg
npx mcp-audit-chain sql | psql "$DATABASE_URL"
```

The migration creates schema `mcp_audit`: the `log` table, an `ack` table,
and the `verify()` and `head()` functions. It needs PostgreSQL 13+ and
`pgcrypto`, and it is safe to run again.

## Use

```ts
import pg from 'pg'
import { Auditor, pgSink, summarizeArgs } from 'mcp-audit-chain'

const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL })
const auditor = new Auditor({ sink: pgSink((text, params) => pool.query(text, params)) })

// Inside your CallToolRequestSchema handler:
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

## Check the chain

```bash
psql "$DATABASE_URL" -c "SELECT * FROM mcp_audit.verify()"
```

No rows means the chain is intact. Otherwise you get the first row that
breaks it:

| Problem | Meaning |
|---|---|
| `row content does not match its hash` | This row was edited. |
| `chain broken: a row before this one was removed or changed` | A row before this one was deleted, or its hash was rewritten. |

From code: `await verify(query)` returns the same list.

## What it protects against, and what it doesn't

A hash chain in the same database proves that the log is **internally
consistent**. Someone who can write the database, disable the triggers and
recompute every hash can still rewrite the whole chain.

To close that gap, copy the chain head somewhere the database can't write:

```ts
import { head } from 'mcp-audit-chain'
const { id, row_hash } = await head(query)   // commit it to git, S3 with object lock, a timestamp service...
```

If any anchored hash is no longer in the log, the history was rewritten.

## Lessons built in

- **Take the id under the lock.** The first version linked each new row to
  "the row with the highest id", but the id came from the column default,
  which runs before the trigger takes its lock. Three tool calls in one
  millisecond got ids out of chain order and forked the chain. `verify()`
  then reported "a row before this one was removed", which reads like
  tampering and wasn't. The trigger now assigns the id itself, under the lock.
  Because of this, ids advance in steps of two. That is expected.
- **Forks can be acknowledged, tampering can't.** `mcp_audit.ack` accepts an
  out-of-order link only if it points at a real row whose hash matches. An
  edited row still fails its own hash. A deleted row leaves a link to
  nothing, and the foreign key refuses an ack for that. The ack table is
  append-only too.

## Develop

```bash
npm install
npm test                                  # unit tests; Postgres tests skip
DATABASE_URL=postgres://... npm test      # plus the Postgres tests (use a scratch database)
```

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). If you build on
mcp-audit-chain, keep the NOTICE with your copy.
