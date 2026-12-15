"""What only SQLite, the file store and Postgres enforce themselves."""
import os
import sqlite3
import subprocess
import sys
import uuid

import pytest

from conftest import REPO, require
from mcp_audit_chain import FileStore, SqliteStore, export_rows, verify, PROBLEMS, verify_rows
import stores


def row():
    return {"call_id": str(uuid.uuid4()), "phase": "call", "caller": "x", "tool": "t"}


def test_sqlite_append_only_and_inserts_must_extend_the_head(tmp_path):
    path = str(tmp_path / "audit.db")
    with SqliteStore(path) as store:
        for _ in range(3):
            store.append(row())
        db = sqlite3.connect(path, isolation_level=None)
        try:
            for sql in ("UPDATE mcp_audit_log SET caller = 'y'", "DELETE FROM mcp_audit_log", "DELETE FROM mcp_audit_log WHERE id = 3"):
                with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                    db.execute(sql)
            last = store.tail(1)[0]

            def forge(id, prev):
                db.execute("INSERT INTO mcp_audit_log (id, v, ts, call_id, phase, caller, tool, prev_hash, row_hash) "
                           "VALUES (?, 1, 'x', 'c', 'call', 'x', 't', ?, ?)", (id, prev, "f" * 64))
            with pytest.raises(sqlite3.DatabaseError, match="does not extend the chain head"):
                forge(10, "a" * 64)
            with pytest.raises(sqlite3.DatabaseError, match="does not extend the chain head"):
                forge(2, last["row_hash"])
            with pytest.raises(sqlite3.DatabaseError, match="mcp_audit_ack"):
                db.execute("INSERT INTO mcp_audit_ack VALUES (3, 1, 'x', 'now')")
        finally:
            db.close()
        assert verify(store) == []


def test_file_a_partial_last_line_stops_appends(tmp_path):
    path = tmp_path / "audit.jsonl"
    store = FileStore(str(path))
    store.append(row())
    with open(path, "a") as f:
        f.write('{"v":1,"id":2')
    with pytest.raises(ValueError, match="partial line"):
        store.append(row())
    with pytest.raises(ValueError, match=r"audit\.jsonl:2 is not valid JSON"):
        export_rows(store)


def test_file_a_dead_lock_is_taken_over_and_a_live_one_times_out(tmp_path):
    path = tmp_path / "audit.jsonl"
    lock = tmp_path / "audit.jsonl.lock"
    lock.write_text("999999999")
    FileStore(str(path)).append(row())
    lock.write_text(str(os.getppid()))
    with pytest.raises(TimeoutError, match="could not lock"):
        FileStore(str(path), lock_timeout_ms=100).append(row())
    assert len(path.read_text().strip().split("\n")) == 1


# --- Postgres ---

def need_pg():
    if not stores.DATABASE_URL:
        if require("PG"):
            pytest.fail("DATABASE_URL is not set but MCP_AUDIT_REQUIRE_PG=1")
        pytest.skip("set DATABASE_URL (a scratch database) to run")


def call(i):
    return {"call_id": str(uuid.uuid4()), "phase": "call", "caller": "pg", "tool": f"t{i}"}


def test_postgres_ids_follow_the_chain_and_the_log_is_append_only():
    need_pg()
    import psycopg
    from mcp_audit_chain import postgres_store
    conn = stores.pg_fresh()
    try:
        with postgres_store(stores.DATABASE_URL) as store:
            for i in range(3):
                store.append(call(i))
            assert [r["id"] for r in export_rows(store)] == [1, 2, 3]
        for sql, pat in (("UPDATE mcp_audit.log SET caller = 'x'", "append-only"), ("DELETE FROM mcp_audit.log", "append-only"),
                         ("TRUNCATE mcp_audit.log", "append-only|foreign key"), ("TRUNCATE mcp_audit.ack", "append-only")):
            with pytest.raises(psycopg.Error, match=pat):
                conn.execute(sql)
    finally:
        conn.close()


def test_postgres_an_insert_that_does_not_extend_the_head_is_refused():
    need_pg()
    import psycopg
    from mcp_audit_chain import postgres_store
    conn = stores.pg_fresh()
    try:
        with postgres_store(stores.DATABASE_URL) as store:
            a = store.append(call(1))

            def forge(id, prev, v=1):
                conn.execute("INSERT INTO mcp_audit.log (id, v, call_id, phase, caller, tool, prev_hash, row_hash) "
                             "VALUES (%s, %s, gen_random_uuid(), 'call', 'x', 't', %s, %s)", (id, v, prev, "f" * 64))
            with pytest.raises(psycopg.Error, match="does not extend the chain head"):
                forge(10, "a" * 64)
            with pytest.raises(psycopg.Error, match="does not follow the head"):
                forge(1, a["row_hash"])
            with pytest.raises(psycopg.Error, match="format v = 1"):
                forge(10, a["row_hash"], 0)
            assert verify(store) == []
    finally:
        conn.close()


def test_postgres_a_0_1_database_upgrades_and_its_rows_still_verify():
    need_pg()
    import psycopg
    from mcp_audit_chain import migration_sql, postgres_store
    conn = psycopg.connect(stores.DATABASE_URL, autocommit=True)
    try:
        conn.execute("DROP SCHEMA IF EXISTS mcp_audit CASCADE")
        conn.execute((REPO / "test" / "fixtures" / "mcp-audit-0.1.sql").read_text())
        conn.execute("INSERT INTO mcp_audit.log(call_id, phase, caller, tool, args) SELECT gen_random_uuid(), 'call', 'v0.1', "
                     "'t' || g, jsonb_build_object('g', g) FROM generate_series(1, 10) g")
        old = [int(r[0]) for r in conn.execute("SELECT id FROM mcp_audit.log ORDER BY id").fetchall()]
        conn.execute(migration_sql())
        with postgres_store(stores.DATABASE_URL) as store:
            for i in range(5):
                store.append(call(i))
            rows = export_rows(store)
            assert [r["v"] for r in rows] == [0] * 10 + [1] * 5
            assert rows[10]["prev_hash"] == rows[9]["row_hash"]
            assert verify(store) == []
            conn.execute("ALTER TABLE mcp_audit.log DISABLE TRIGGER no_change")
            conn.execute("UPDATE mcp_audit.log SET caller = 'tampered' WHERE id = %s", (old[4],))
            assert verify(store) == [{"id": old[4], "problem": PROBLEMS.content}]
            exported = [{k: v for k, v in r.items() if k != "legacy_ok"} for r in rows]
            assert [p["problem"] for p in verify_rows(exported)] == [PROBLEMS.legacy] * 10
    finally:
        conn.close()


def test_postgres_the_cli_verifies_a_postgres_store():
    need_pg()
    from mcp_audit_chain import postgres_store
    stores.pg_fresh().close()
    with postgres_store(stores.DATABASE_URL) as store:
        for i in range(12):
            store.append(call(i))
    out = subprocess.run([sys.executable, "-m", "mcp_audit_chain", "verify", "--store", stores.DATABASE_URL],
                         capture_output=True, text=True)
    assert (out.returncode, out.stdout) == (0, "ok: 12 rows, chain intact\n")
