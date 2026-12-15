"""mcp-audit-chain: record every MCP tool call before it runs, in a hash-chained,
append-only log. No record, no call.

The chain is computed here, byte for byte as the Node package computes it, so a
log written by either language verifies in the other, and both can append to the
same SQLite database, JSONL file or Postgres table.
"""
from ._json import canonicalize
from .anchor import AnchorSink, anchor, file_anchor, git_anchor, read_anchors
from .auditor import (
    AuditSink, Auditor, AuditUnavailableError, CallInfo, MemorySink, fingerprint, memory_sink, store_sink,
    summarize_args,
)
from .chain import (
    FORMAT_VERSION, GENESIS, PROBLEMS, Ack, Anchor, AuditRow, ChainedRow, ChainHead, ChainProblem, ChainVerifier,
    chain_row, check_ack, hash_content, hash_row, normalize_row, verify_rows,
)
from .mcp import ToolCallContext, audit_tools
from .open import open_store
from .store import ChainStore, export_rows, head, verify
from .stores.file import FileStore, file_store
from .stores.memory import MemoryStore, memory_store
from .stores.sqlite import SQLITE_SCHEMA, SqliteStore, sqlite_store


def postgres_store(conninfo_or_pool, *, close_pool: bool = False):  # type: ignore[no-untyped-def]
    """A Postgres store (needs psycopg). See mcp_audit_chain.stores.postgres.PostgresStore."""
    from .stores.postgres import PostgresStore
    return PostgresStore(conninfo_or_pool, close_pool=close_pool)


def migration_sql() -> str:
    """The Postgres migration, as text."""
    from .stores.postgres import migration_sql as sql
    return sql()


__version__ = "0.1.0"

__all__ = [
    "canonicalize", "FORMAT_VERSION", "GENESIS", "PROBLEMS", "Ack", "Anchor", "AuditRow", "ChainedRow", "ChainHead",
    "ChainProblem", "ChainVerifier", "chain_row", "check_ack", "hash_content", "hash_row", "normalize_row", "verify_rows",
    "ChainStore", "verify", "head", "export_rows",
    "Auditor", "AuditUnavailableError", "AuditSink", "CallInfo", "MemorySink", "memory_sink", "store_sink",
    "summarize_args", "fingerprint",
    "MemoryStore", "memory_store", "FileStore", "file_store", "SqliteStore", "sqlite_store", "SQLITE_SCHEMA",
    "postgres_store", "migration_sql", "open_store",
    "anchor", "file_anchor", "git_anchor", "read_anchors", "AnchorSink",
    "audit_tools", "ToolCallContext",
]
