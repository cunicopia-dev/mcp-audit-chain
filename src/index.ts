/**
 * mcp-audit-chain: record every MCP tool call before it runs, in a hash-chained,
 * append-only log. No record, no call. The chain is computed here, so any store
 * (Postgres, SQLite, a JSONL file, memory) holds the same verifiable format.
 */
export { canonicalize } from './jcs.js'
export {
  FORMAT_VERSION, GENESIS, PROBLEMS, ChainVerifier, chainRow, checkAck, hashRow, hashContent, normalizeRow, verifyRows,
  type Ack, type Anchor, type AuditRow, type ChainHead, type ChainProblem, type ChainedRow, type VerifyOptions,
} from './chain.js'
export { verify, head, exportRows, type ChainStore } from './store.js'
export {
  Auditor, AuditUnavailableError, memorySink, storeSink, summarizeArgs, fingerprint,
  type AuditSink, type AuditorOptions, type CallInfo, type SummarizeOptions,
} from './auditor.js'
export { memoryStore, type MemoryStore } from './stores/memory.js'
export { fileStore, type FileStoreOptions } from './stores/file.js'
export { sqliteStore, SQLITE_SCHEMA, type SqliteStoreOptions } from './stores/sqlite.js'
export { postgresStore, migrationSql, type PgPool, type PgClient } from './stores/postgres.js'
export { openStore } from './open.js'
export { anchor, fileAnchor, gitAnchor, readAnchors, type AnchorSink, type GitAnchorOptions } from './anchor.js'
export { auditTools, type AuditToolsOptions, type ToolCallContext } from './mcp.js'
