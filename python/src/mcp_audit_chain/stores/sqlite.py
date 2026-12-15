from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator, Mapping
from typing import Any, Callable, Optional, TypeVar

from .._json import iso_now, parse_json, to_json
from ..chain import GENESIS, Ack, ChainedRow, ChainHead, chain_row, check_ack
from ..store import StoreBase

T = TypeVar("T")

# Byte for byte the schema of the Node package's sqliteStore, so either language
# can open a database the other created.
SQLITE_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS mcp_audit_log (
  id           INTEGER PRIMARY KEY,
  v            INTEGER NOT NULL,
  ts           TEXT NOT NULL,
  call_id      TEXT NOT NULL,
  phase        TEXT NOT NULL CHECK (phase IN ('call', 'result', 'denied')),
  caller       TEXT NOT NULL,
  client_id    TEXT,
  user_id      TEXT,
  token_id     TEXT,
  tool         TEXT NOT NULL,
  scope        TEXT,
  outcome      TEXT,
  error        TEXT,
  duration_ms  INTEGER,
  result_bytes INTEGER,
  args         TEXT,
  ip           TEXT,
  user_agent   TEXT,
  prev_hash    TEXT NOT NULL,
  row_hash     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mcp_audit_log_call ON mcp_audit_log (call_id);

CREATE TRIGGER IF NOT EXISTS mcp_audit_log_no_update BEFORE UPDATE ON mcp_audit_log
BEGIN SELECT RAISE(ABORT, 'mcp_audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS mcp_audit_log_no_delete BEFORE DELETE ON mcp_audit_log
BEGIN SELECT RAISE(ABORT, 'mcp_audit_log is append-only'); END;
-- A new row must extend the head: a higher id, and the head's hash as its prev_hash.
CREATE TRIGGER IF NOT EXISTS mcp_audit_log_link BEFORE INSERT ON mcp_audit_log
WHEN NEW.id <= coalesce((SELECT max(id) FROM mcp_audit_log), 0)
  OR NEW.prev_hash IS NOT coalesce((SELECT row_hash FROM mcp_audit_log ORDER BY id DESC LIMIT 1), '{GENESIS}')
BEGIN SELECT RAISE(ABORT, 'mcp_audit_log: the new row does not extend the chain head'); END;

CREATE TABLE IF NOT EXISTS mcp_audit_ack (
  row_id      INTEGER PRIMARY KEY REFERENCES mcp_audit_log (id),
  links_to_id INTEGER NOT NULL REFERENCES mcp_audit_log (id),
  reason      TEXT NOT NULL,
  acked_at    TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS mcp_audit_ack_no_update BEFORE UPDATE ON mcp_audit_ack
BEGIN SELECT RAISE(ABORT, 'mcp_audit_ack is append-only'); END;
CREATE TRIGGER IF NOT EXISTS mcp_audit_ack_no_delete BEFORE DELETE ON mcp_audit_ack
BEGIN SELECT RAISE(ABORT, 'mcp_audit_ack is append-only'); END;
CREATE TRIGGER IF NOT EXISTS mcp_audit_ack_link BEFORE INSERT ON mcp_audit_ack
WHEN NEW.links_to_id >= NEW.row_id
  OR (SELECT row_hash FROM mcp_audit_log WHERE id = NEW.links_to_id)
     IS NOT (SELECT prev_hash FROM mcp_audit_log WHERE id = NEW.row_id)
  OR (SELECT row_hash FROM mcp_audit_log WHERE id = NEW.links_to_id) IS NULL
BEGIN SELECT RAISE(ABORT, 'mcp_audit_ack: the link must be an earlier row whose row_hash is this row''s prev_hash'); END;
"""

COLS = ("id", "v", "ts", "call_id", "phase", "caller", "client_id", "user_id", "token_id", "tool", "scope",
        "outcome", "error", "duration_ms", "result_bytes", "args", "ip", "user_agent", "prev_hash", "row_hash")
_SELECT = f"SELECT {', '.join(COLS)} FROM mcp_audit_log"


def _from_db(r: tuple[Any, ...]) -> ChainedRow:
    """A stored row back to a ChainedRow: nulls dropped, args parsed."""
    out: dict[str, Any] = {}
    for k, v in zip(COLS, r):
        if v is None:
            continue
        out[k] = parse_json(v) if k == "args" else v
    return out  # type: ignore[return-value]


def _to_db(r: Mapping[str, Any]) -> list[Any]:
    return [None if r.get(k) is None else to_json(r[k]) if k == "args" else r[k] for k in COLS]


class SqliteStore(StoreBase):
    """SQLite through the standard library's ``sqlite3``. Tables mcp_audit_log and
    mcp_audit_ack, created on open; triggers refuse UPDATE and DELETE. append() runs
    in a BEGIN IMMEDIATE transaction, which holds SQLite's write lock from reading
    the head to inserting the row, across processes (in either language) too.
    """

    kind = "sqlite"

    def __init__(self, path: str, *, busy_timeout_ms: int = 10_000):
        self.path = str(path)
        self._lock = threading.RLock()
        self._closed = False
        self._db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False,
                                   timeout=busy_timeout_ms / 1000)
        self._db.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SQLITE_SCHEMA)

    def _tx(self, fn: Callable[[], T]) -> T:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                out = fn()
                self._db.execute("COMMIT")
                return out
            except BaseException:
                try:
                    self._db.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    def append(self, row: Mapping[str, Any]) -> ChainedRow:
        def run() -> ChainedRow:
            prev = self._db.execute("SELECT id, row_hash FROM mcp_audit_log ORDER BY id DESC LIMIT 1").fetchone()
            r = chain_row(row, {"id": prev[0], "row_hash": prev[1]} if prev else None, (prev[0] if prev else 0) + 1)
            self._db.execute(f"INSERT INTO mcp_audit_log ({', '.join(COLS)}) VALUES ({', '.join('?' * len(COLS))})", _to_db(r))
            return r
        return self._tx(run)

    def rows(self) -> Iterator[ChainedRow]:
        after = -1
        while True:
            with self._lock:
                batch = self._db.execute(f"{_SELECT} WHERE id > ? ORDER BY id LIMIT 1000", (after,)).fetchall()
            if not batch:
                return
            for r in batch:
                yield _from_db(r)
            after = batch[-1][0]

    def tail(self, n: int) -> list[ChainedRow]:
        if n <= 0:
            return []
        with self._lock:
            rows = self._db.execute(f"{_SELECT} ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        return [_from_db(r) for r in reversed(rows)]

    def head(self) -> Optional[ChainHead]:
        with self._lock:
            r = self._db.execute("SELECT id, ts, row_hash, (SELECT count(*) FROM mcp_audit_log) AS rows "
                                 "FROM mcp_audit_log ORDER BY id DESC LIMIT 1").fetchone()
        return {"id": r[0], "ts": r[1], "row_hash": r[2], "rows": r[3]} if r else None

    def acks(self) -> list[Ack]:
        with self._lock:
            rows = self._db.execute("SELECT row_id, links_to_id, reason, acked_at FROM mcp_audit_ack ORDER BY row_id").fetchall()
        return [{"row_id": a[0], "links_to_id": a[1], "reason": a[2], "acked_at": a[3]} for a in rows]

    def ack(self, row_id: int, links_to_id: int, reason: str) -> None:
        def run() -> None:
            get = f"{_SELECT} WHERE id = ?"
            row = self._db.execute(get, (row_id,)).fetchone()
            target = self._db.execute(get, (links_to_id,)).fetchone()
            check_ack(row and _from_db(row), target and _from_db(target))
            self._db.execute("INSERT INTO mcp_audit_ack (row_id, links_to_id, reason, acked_at) VALUES (?, ?, ?, ?)",
                             (row_id, links_to_id, reason, iso_now()))
        self._tx(run)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._db.close()


def sqlite_store(path: str, *, busy_timeout_ms: int = 10_000) -> SqliteStore:
    return SqliteStore(path, busy_timeout_ms=busy_timeout_ms)
