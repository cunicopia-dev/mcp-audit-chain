"""Adapters for the conformance suite: each opens a fresh, empty store plus
replace(rows), which overwrites the stored rows bypassing every guard (an attacker),
and a url for the multi-process race."""
from __future__ import annotations

import copy
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from mcp_audit_chain import SQLITE_SCHEMA, FileStore, MemoryStore, SqliteStore
from mcp_audit_chain._json import to_json

COLS = ["id", "v", "ts", "call_id", "phase", "caller", "client_id", "user_id", "token_id", "tool", "scope",
        "outcome", "error", "duration_ms", "result_bytes", "args", "ip", "user_agent", "prev_hash", "row_hash"]


@dataclass
class Ctx:
    store: Any
    replace: Callable[[list[dict]], None]
    url: Optional[str] = None
    cleanup: Callable[[], None] = field(default=lambda: None)


def to_db(r: dict) -> list:
    return [None if r.get(k) is None else to_json(r[k]) if k == "args" else r[k] for k in COLS]


def open_memory(tmp: Path) -> Ctx:
    store = MemoryStore()
    def replace(rows):
        store.data[:] = copy.deepcopy(rows)
    return Ctx(store, replace)


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(to_json(r) + "\n" for r in rows), encoding="utf-8")


def open_file(tmp: Path) -> Ctx:
    path = tmp / "audit.jsonl"
    return Ctx(FileStore(str(path)), lambda rows: write_jsonl(path, rows), url=f"file:{path}")


def sqlite_replace(path: Path, rows: list[dict]) -> None:
    """Rewrites an SQLite store the way an attacker with the file would: drop the triggers, write, put them back."""
    db = sqlite3.connect(str(path), isolation_level=None)
    try:
        for t in ("no_update", "no_delete", "link"):
            db.execute(f"DROP TRIGGER mcp_audit_log_{t}")
        db.execute("DELETE FROM mcp_audit_log")
        for r in rows:
            db.execute(f"INSERT INTO mcp_audit_log ({', '.join(COLS)}) VALUES ({', '.join('?' * len(COLS))})", to_db(r))
        db.executescript(SQLITE_SCHEMA)
    finally:
        db.close()


def open_sqlite(tmp: Path) -> Ctx:
    path = tmp / "audit.db"
    return Ctx(SqliteStore(str(path)), lambda rows: sqlite_replace(path, rows), url=f"sqlite:{path}")


DATABASE_URL = os.environ.get("DATABASE_URL")


def pg_fresh():
    import psycopg
    from mcp_audit_chain import migration_sql
    conn = psycopg.connect(DATABASE_URL, autocommit=True)
    conn.execute("DROP SCHEMA IF EXISTS mcp_audit CASCADE")
    conn.execute(migration_sql())
    return conn


def pg_replace(conn, rows: list[dict]) -> None:
    """Rewrites the log the way a superuser could: triggers off, rows replaced, triggers on. Acks stay."""
    casts = {"args": "::jsonb", "call_id": "::uuid", "ts": "::timestamptz"}
    with conn.transaction():
        conn.execute("ALTER TABLE mcp_audit.log DISABLE TRIGGER USER")
        conn.execute("DELETE FROM mcp_audit.log WHERE id <> ALL(%s::bigint[])", ([r["id"] for r in rows],))
        sets = ", ".join(f"{k} = EXCLUDED.{k}" for k in COLS if k != "id")
        for r in rows:
            conn.execute(f"INSERT INTO mcp_audit.log ({', '.join(COLS)}) VALUES ({', '.join('%s' + casts.get(k, '') for k in COLS)}) "
                         f"ON CONFLICT (id) DO UPDATE SET {sets}", to_db(r))
        conn.execute("ALTER TABLE mcp_audit.log ENABLE TRIGGER USER")


def open_postgres(tmp: Path) -> Ctx:
    from mcp_audit_chain import postgres_store
    conn = pg_fresh()
    return Ctx(postgres_store(DATABASE_URL), lambda rows: pg_replace(conn, rows), url=DATABASE_URL, cleanup=conn.close)
