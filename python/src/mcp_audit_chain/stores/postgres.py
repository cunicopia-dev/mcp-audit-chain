"""Postgres through psycopg 3 (``pip install 'mcp-audit-chain[postgres]'``).

The same schema, migration and locking as the Node package's postgresStore, so
servers in both languages can write to one database.
"""
from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from importlib import resources
from typing import Any, Optional

from .._json import to_json
from ..chain import Ack, ChainedRow, ChainHead, chain_row
from ..store import StoreBase

COLS = ("id", "v", "ts", "call_id", "phase", "caller", "client_id", "user_id", "token_id", "tool", "scope",
        "outcome", "error", "duration_ms", "result_bytes", "args", "ip", "user_agent", "prev_hash", "row_hash")

_ISO = """'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'"""

# ts as the exact ISO string the library hashed (millisecond precision, UTC).
# Every ORDER BY names l.id: a bare `id` would sort by the text alias ('9' > '10').
_SELECT = f"""SELECT id::text AS id, v, to_char(ts AT TIME ZONE 'UTC', {_ISO}) AS ts,
  call_id::text AS call_id, phase, caller, client_id, user_id, token_id, tool, scope, outcome, error,
  duration_ms, result_bytes, args, ip, user_agent, prev_hash, row_hash,
  CASE WHEN v = 0 THEN mcp_audit.legacy_ok(l) END AS legacy_ok
  FROM mcp_audit.log l"""

_CASTS = {"args": "::jsonb", "ts": "::timestamptz", "call_id": "::uuid"}
_INSERT = (f"INSERT INTO mcp_audit.log ({', '.join(COLS)}) "
           f"VALUES ({', '.join('%s' + _CASTS.get(c, '') for c in COLS)})")

_LOCK = "SELECT pg_advisory_xact_lock(hashtext('mcp_audit.log'))"


def _from_db(r: Mapping[str, Any]) -> ChainedRow:
    out: dict[str, Any] = {}
    for k in (*COLS, "legacy_ok"):
        v = r.get(k)
        if v is None:
            continue
        if k == "id":
            v = int(v)
        elif k == "args" and isinstance(v, str):
            import json
            v = json.loads(v)
        out[k] = v
    return out  # type: ignore[return-value]


def migration_sql() -> str:
    """The Postgres migration, as text (the same file as the Node package's sql/mcp-audit.sql)."""
    return resources.files("mcp_audit_chain").joinpath("mcp-audit.sql").read_text(encoding="utf-8")


class PostgresStore(StoreBase):
    """Postgres, schema mcp_audit (run ``mcp-audit-chain-py sql | psql`` first).

    append() takes the advisory lock, reads the head, draws the id from the sequence
    and inserts, all in one transaction, so ids follow chain order.

    Give it a connection string (the store opens one connection and serializes its
    own calls), or a ``psycopg_pool.ConnectionPool`` (anything with ``connection()``).
    """

    kind = "postgres"

    def __init__(self, conninfo_or_pool: Any, *, close_pool: bool = False):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as e:  # pragma: no cover
            raise ImportError("a postgres store needs psycopg: pip install 'mcp-audit-chain[postgres]'") from e
        self._dict_row = dict_row
        self._lock = threading.Lock()
        self._pool = None
        self._conn = None
        if isinstance(conninfo_or_pool, str):
            self._conn = psycopg.connect(conninfo_or_pool, autocommit=True)
            self._close = True
        else:
            self._pool = conninfo_or_pool
            self._close = close_pool

    @contextmanager
    def _cursor(self, transaction: bool = False) -> Iterator[Any]:
        if self._pool is not None:
            with self._pool.connection() as conn:
                if transaction:
                    with conn.transaction(), conn.cursor(row_factory=self._dict_row) as cur:
                        yield cur
                else:
                    with conn.cursor(row_factory=self._dict_row) as cur:
                        yield cur
            return
        with self._lock:
            conn = self._conn
            if transaction:
                with conn.transaction(), conn.cursor(row_factory=self._dict_row) as cur:  # type: ignore[union-attr]
                    yield cur
            else:
                with conn.cursor(row_factory=self._dict_row) as cur:  # type: ignore[union-attr]
                    yield cur

    def append(self, row: Mapping[str, Any]) -> ChainedRow:
        with self._cursor(transaction=True) as c:
            c.execute(_LOCK)
            prev = c.execute("SELECT l.id::text AS id, l.row_hash FROM mcp_audit.log l ORDER BY l.id DESC LIMIT 1").fetchone()
            nid = c.execute("SELECT nextval(pg_get_serial_sequence('mcp_audit.log', 'id'))::text AS id").fetchone()["id"]
            r = chain_row(row, {"id": int(prev["id"]), "row_hash": prev["row_hash"]} if prev else None, int(nid))
            c.execute(_INSERT, [None if r.get(k) is None else to_json(r[k]) if k == "args" else r[k] for k in COLS])  # type: ignore[call-overload]
            return r

    def rows(self) -> Iterator[ChainedRow]:
        after = "-1"
        while True:
            with self._cursor() as c:
                batch = c.execute(f"{_SELECT} WHERE l.id > %s::bigint ORDER BY l.id LIMIT 1000", (after,)).fetchall()
            if not batch:
                return
            for r in batch:
                yield _from_db(r)
            after = batch[-1]["id"]

    def tail(self, n: int) -> list[ChainedRow]:
        if n <= 0:
            return []
        with self._cursor() as c:
            rows = c.execute(f"{_SELECT} ORDER BY l.id DESC LIMIT %s", (n,)).fetchall()
        return [_from_db(r) for r in reversed(rows)]

    def head(self) -> Optional[ChainHead]:
        with self._cursor() as c:
            r = c.execute(f"SELECT id::text AS id, to_char(ts AT TIME ZONE 'UTC', {_ISO}) AS ts, "
                          "row_hash, rows::text AS rows FROM mcp_audit.head()").fetchone()
        return {"id": int(r["id"]), "ts": r["ts"], "row_hash": r["row_hash"], "rows": int(r["rows"])} if r else None

    def acks(self) -> list[Ack]:
        with self._cursor() as c:
            rows = c.execute(f"SELECT row_id::text AS row_id, links_to_id::text AS links_to_id, reason, "
                             f"to_char(acked_at AT TIME ZONE 'UTC', {_ISO}) AS acked_at "
                             "FROM mcp_audit.ack k ORDER BY k.row_id").fetchall()
        return [{"row_id": int(a["row_id"]), "links_to_id": int(a["links_to_id"]), "reason": a["reason"],
                 "acked_at": a["acked_at"]} for a in rows]

    def ack(self, row_id: int, links_to_id: int, reason: str) -> None:
        # The ack_link trigger refuses a link that is not an earlier row with a matching hash.
        with self._cursor(transaction=True) as c:
            c.execute("INSERT INTO mcp_audit.ack (row_id, links_to_id, reason) VALUES (%s, %s, %s)",
                      (row_id, links_to_id, reason))

    def close(self) -> None:
        if not self._close:
            return
        self._close = False
        if self._conn is not None:
            self._conn.close()
        elif self._pool is not None:
            self._pool.close()


def postgres_store(conninfo_or_pool: Any, *, close_pool: bool = False) -> PostgresStore:
    return PostgresStore(conninfo_or_pool, close_pool=close_pool)
