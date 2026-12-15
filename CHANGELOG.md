# Changelog

## Python 0.1.0 (PyPI: mcp-audit-chain)

The first Python package. It writes and verifies the same chain as the Node
package 0.2.0, byte for byte.

### Added

- `python/`: the `mcp_audit_chain` package, with the chain (RFC 8785 JCS with
  ECMAScript number formatting, SHA-256, format `v: 1`), `verify_rows`,
  `Auditor` (`run`, `run_sync`, `deny`, fail-closed with
  `AuditUnavailableError`) and `summarize_args`, all following the Node rules.
- Stores: SQLite (stdlib `sqlite3`, the same schema and triggers), JSONL file
  (the same lock-file protocol), Postgres (psycopg 3, the same migration) and
  memory. Node and Python can append to one store at the same time.
- `audit_tools(server, auditor, caller=...)` for `MCPServer` (mcp 2.x) and
  `FastMCP` (mcp 1.x).
- `anchor()` with `file_anchor` and `git_anchor`, and the
  `mcp-audit-chain-py` CLI (`verify`, `head`, `tail`, `export`, `anchor`,
  `sql`) with the same output as the Node CLI.
- Golden vectors (`test/vectors/chain-v1.json`), checked by both test suites,
  and cross-language CI: each language verifies the other's chains, and both
  append to one SQLite file, one JSONL file and one Postgres table at once.

## 0.2.0

The chain moves out of Postgres and into the library, so it no longer
depends on one database.

### Added

- **Library-computed hashes.** `row_hash = sha256(prev_hash + JCS(row))`, where
  JCS is RFC 8785 and the row carries a format version `v: 1`. Any language
  can recompute it. `verifyRows(rows)` is the one pure check, used by every
  store.
- **A store interface** (`ChainStore`: `append`, `rows`, `tail`, `head`,
  `acks`, `ack`, `close`) with four adapters:
  - `postgresStore(pool)`: the advisory lock, the head read and the id draw
    all happen in one transaction. Triggers keep the log append-only and
    refuse any insert that doesn't extend the head.
  - `sqliteStore(path)`: built-in `node:sqlite`, `BEGIN IMMEDIATE`, triggers
    that refuse UPDATE and DELETE.
  - `fileStore(path)`: append-only JSON Lines with an exclusive lock file. No
    dependencies.
  - `memoryStore()`: chained, for tests and for checking exported rows.
- `openStore(url)` for `postgres://…`, `sqlite:path`, `file:path`, `memory:`.
- **Anchoring.** `anchor(store, sink)` with `gitAnchor(repo)` and
  `fileAnchor(path)`. `verify(store, { anchors })` reports an anchored head
  that is gone or has changed, which catches tail truncation and full
  rewrites.
- **CLI.** `mcp-audit-chain verify|head|tail|export|anchor --store <url>`,
  `verify --against <anchors.jsonl>`. `sql` still prints the migration.
- **`auditTools(mcpServer, auditor, { caller })`** audits every tool of an
  `McpServer` from `@modelcontextprotocol/sdk`, including tools registered
  later.
- A conformance suite that every store passes: concurrent appends (in one
  process and across four), edit, delete, truncation, rewrite, ack, and
  cross-store verification.

### Changed (breaking)

- `pgSink(query)` is removed. Use `new Auditor({ store: postgresStore(pool) })`.
  The store needs a pool (or anything with `connect()`), because each append
  is a transaction.
- `verify(query)` and `head(query)` now take a store: `verify(store)` and
  `head(store)`. Problem and head ids are numbers, and `head().ts` is an ISO
  string.
- The Postgres migration replaces the hashing trigger. Existing 0.1 rows get
  `v = 0` and keep verifying in **legacy mode**: the Postgres store recomputes
  their hashes in the database. After the migration, the 0.1 library can't
  write, so upgrade both together. `mcp_audit.verify()` still checks
  0.1-only data, and raises once 0.2 rows exist.
- New Postgres ids advance by one, not two.
- Node 22.13 or later.
- `verify` reports every problem it finds, not only the first.

## 0.1.0

- First release: a fail-closed, hash-chained audit log for MCP tool calls in
  Postgres.
