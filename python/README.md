# mcp-audit-chain (Python)

A tamper-evident audit log for MCP tool calls, in Postgres, SQLite or a plain
file. This is the Python package. The
[Node package](https://www.npmjs.com/package/mcp-audit-chain) writes the same
log.

Every tool call is written to the log **before** the tool runs. If the row
cannot be written, the tool does not run. The log is append-only and
hash-chained, so editing or deleting a row breaks the chain, and one command
tells you where.

**Logs are interchangeable with the Node package.** Both compute the same
hash for the same row, byte for byte. A log written by one verifies in the
other, and servers in both languages can append to one SQLite database, one
JSONL file or one Postgres table at the same time. CI checks this on every
change.

## Install

```bash
pip install mcp-audit-chain               # SQLite, JSONL file and memory stores: no dependencies
pip install 'mcp-audit-chain[postgres]'   # plus psycopg 3, for Postgres
```

Python 3.10 or later. For Postgres, run the migration once:

```bash
mcp-audit-chain-py sql | psql "$DATABASE_URL"
```

It is the same migration as the Node package's, so run it once per database,
from either one.

## Use with the MCP SDK

One call audits every tool, including tools you register later. It works
with `MCPServer` (mcp 2.x) and `FastMCP` (mcp 1.x) from the official `mcp`
package:

```python
from mcp.server.mcpserver import MCPServer      # mcp 1.x: from mcp.server.fastmcp import FastMCP
from mcp_audit_chain import Auditor, audit_tools, sqlite_store

server = MCPServer("my-server")
auditor = Auditor(sqlite_store("audit.db"))

audit_tools(
    server, auditor,
    caller=lambda ctx: "stdio",                                     # who asked: a string, or per call
    info=lambda ctx: {"scope": "write" if ctx.tool.startswith("send_") else "read"},
)

@server.tool()
def echo(text: str) -> str:
    return text
```

If the log is unavailable, the client gets an error result,
`echo refused: audit log unavailable`, and the tool never runs. A call to an
unknown tool is not recorded; log those with `auditor.deny()` if you need
them. `ctx.context` is the SDK's request context, if you need headers or the
session to work out who asked.

## Use without the SDK

```python
from mcp_audit_chain import Auditor, summarize_args, sqlite_store

auditor = Auditor(sqlite_store("audit.db"))

result = await auditor.run(                      # or auditor.run_sync(...) without an event loop
    {"caller": "claude · ada", "tool": name, "scope": "write", "args": summarize_args(name, args)},
    lambda: run_tool(name, args),                # sync or async
)
```

- `run()` writes the `call` row, runs the tool, and writes a `result` row with
  the outcome, duration and result size. If the `call` row fails, it raises
  `AuditUnavailableError` and the tool never runs. Store writes happen in a
  worker thread, so they never block the event loop.
- `deny()` writes one `denied` row for a refused call: an unknown tool, a
  missing scope, a rate limit.
- `summarize_args()` keeps enough to say what was asked and never a secret.
  Keys like `token`, `password` and `api_key` are redacted, long strings are
  cut, and big objects become their size. Give a tool its own summary with
  `tools={"send_mail": lambda a: {"to": fingerprint(a["to"])}}` when its
  arguments are private.

## Stores

| Store | Open with | URL for the CLI | Concurrent writers |
|---|---|---|---|
| Postgres | `postgres_store(conninfo_or_pool)` | `postgres://…` | Many processes and hosts (advisory lock, one transaction) |
| SQLite | `sqlite_store(path)` | `sqlite:path` | Many processes on one host (`BEGIN IMMEDIATE`) |
| JSONL file | `file_store(path)` | `file:path` | Many processes on one host (an exclusive lock file) |
| Memory | `memory_store(rows?)` | `memory:` | One process. For tests |

Each store uses the same schema, triggers, lock and file format as its Node
twin, which is what lets both languages share one. `open_store(url)` opens a
store from its URL. Stores are synchronous and thread-safe, and work as
context managers.

## Check the chain

```bash
mcp-audit-chain-py verify --store sqlite:audit.db      # or python -m mcp_audit_chain verify ...
mcp-audit-chain-py head   --store sqlite:audit.db
mcp-audit-chain-py tail   --store sqlite:audit.db -n 5
mcp-audit-chain-py export --store sqlite:audit.db > copy.jsonl
mcp-audit-chain-py anchor --store "$DATABASE_URL" --to git:/srv/audit-anchors
mcp-audit-chain-py verify --store "$DATABASE_URL" --against /srv/audit-anchors/mcp-audit-anchors.jsonl
```

The commands, their output and their exit codes are the same as the Node
CLI's (`npx mcp-audit-chain`). From code: `verify(store)` returns the same
problems, `[]` when the chain is intact, and `verify_rows(rows)` checks rows
from anywhere.

## How the chain works

```
row_hash = sha256_hex(prev_hash + JCS(row without prev_hash and row_hash))
```

JCS is the RFC 8785 JSON Canonicalization Scheme. The hashed row includes
`v` (the format version, 1), `id` and `ts`, and leaves out absent fields. The
first row's `prev_hash` is 64 zeros. Python follows JavaScript's rules
wherever they matter to the bytes: numbers are formatted as ECMAScript does,
string lengths and cuts count UTF-16 code units, and `ts` is
`YYYY-MM-DDTHH:MM:SS.mmmZ`. The golden vectors in the repository
(`test/vectors/chain-v1.json`) pin all of it for both languages.

For what the chain detects and what it does not, anchoring, forks, and
upgrading from 0.1, see the
[main README](https://github.com/cunicopia-dev/mcp-audit-chain#readme).

## Differences from the Node package

None in the log. In the API:

- Names are snake_case, rows are dicts, and stores are synchronous.
- The Python SDK checks arguments inside the tool, so `audit_tools` records a
  call with invalid arguments, with an error result. The Node SDK refuses those
  before the handler, so the Node package does not record them.
- `result_bytes` is measured from each SDK's own result object, so the same
  tool can report a slightly different size in each language.
- Integers in `args` beyond 2^53 are hashed as the double JavaScript would read,
  so they verify in both languages, but Node exports them rounded.
- On Windows, the file store cannot tell whether the process holding the lock
  file is still running. A lock left by a crash must be removed by hand.

## License

Apache-2.0. See LICENSE and NOTICE. If you build on mcp-audit-chain, keep the
NOTICE with your copy.
