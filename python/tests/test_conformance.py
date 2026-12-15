"""The conformance suite (a port of test/conformance.js): every Python store passes all of it."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conftest import require
from mcp_audit_chain import (
    GENESIS, PROBLEMS, Auditor, FileStore, MemoryStore, anchor, export_rows, hash_row, verify, verify_rows,
)
from mcp_audit_chain._json import to_json
import stores

ADAPTERS = {
    "memory": stores.open_memory,
    "file": stores.open_file,
    "sqlite": stores.open_sqlite,
    "postgres": stores.open_postgres,
}
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(params=list(ADAPTERS))
def ctx(request, tmp_path):
    name = request.param
    if name == "postgres" and not stores.DATABASE_URL:
        if require("PG"):
            pytest.fail("DATABASE_URL is not set but MCP_AUDIT_REQUIRE_PG=1")
        pytest.skip("set DATABASE_URL (a scratch database) to run")
    c = ADAPTERS[name](tmp_path)
    c.name = name
    try:
        yield c
    finally:
        c.store.close()
        c.cleanup()


def call(i):
    return {"call_id": str(uuid.uuid4()), "phase": "call", "caller": "conformance", "tool": f"t{i}", "args": {"i": i}}


def seed(store, n):
    for i in range(n):
        store.append(call(i))
    return export_rows(store)


def rehash_from(rows, i):
    """Recompute hashes from row i onward, relinking each to the one before: what a careful attacker does."""
    for k in range(i, len(rows)):
        rows[k]["prev_hash"] = GENESIS if k == 0 else rows[k - 1]["row_hash"]
        rows[k]["row_hash"] = hash_row(rows[k])
    return rows


def strip(rows):
    return [{k: v for k, v in r.items() if k != "legacy_ok"} for r in rows]


def test_empty_store(ctx):
    assert ctx.store.head() is None
    assert ctx.store.tail(5) == []
    assert verify(ctx.store) == []


async def test_audited_calls_land_in_the_chain(ctx):
    store = ctx.store
    auditor = Auditor(store)
    for i in range(5):
        await auditor.run({"caller": "test", "tool": "echo", "scope": "read", "args": {"i": i, "s": "é ✓"}}, lambda: {"content": []})
    await auditor.deny({"caller": "test", "tool": "nope"}, "unknown_tool")

    def boom():
        raise RuntimeError("boom")
    with pytest.raises(RuntimeError, match="boom"):
        await auditor.run({"caller": "test", "tool": "boom"}, boom)
    assert verify(store) == []
    rows = export_rows(store)
    assert len(rows) == 13
    assert rows[0]["prev_hash"] == GENESIS
    for i in range(1, len(rows)):
        assert rows[i]["id"] > rows[i - 1]["id"]
        assert rows[i]["prev_hash"] == rows[i - 1]["row_hash"]
    assert rows[-1]["error"] == "boom"
    assert rows[0]["args"] == {"i": 0, "s": "é ✓"}
    h = store.head()
    assert h["rows"] == 13 and h["id"] == rows[-1]["id"] and h["row_hash"] == rows[-1]["row_hash"]
    assert [r["id"] for r in store.tail(2)] == [r["id"] for r in rows[-2:]]


def test_200_concurrent_appends_never_fork(ctx):
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda i: ctx.store.append(call(i)), range(200)))
    rows = export_rows(ctx.store)
    assert len(rows) == 200
    assert len({r["prev_hash"] for r in rows}) == 200
    assert verify(ctx.store) == []


def test_reads_past_one_page(ctx):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: ctx.store.append(call(i)), range(1100)))
    rows = export_rows(ctx.store)
    assert len(rows) == 1100
    assert all(i == 0 or r["id"] > rows[i - 1]["id"] for i, r in enumerate(rows))
    assert ctx.store.head()["id"] == rows[-1]["id"]
    assert verify(ctx.store) == []


def test_appends_from_4_processes_never_fork(ctx):
    if ctx.url is None:
        pytest.skip("one process only")
    procs = [subprocess.Popen([sys.executable, str(FIXTURES / "append.py"), ctx.url, "25", f"p{k}"],
                              stderr=subprocess.PIPE) for k in range(4)]
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err.decode()
    rows = export_rows(ctx.store)
    assert len(rows) == 100
    assert len({r["prev_hash"] for r in rows}) == 100
    assert verify(ctx.store) == []


def test_edited_row_is_caught(ctx):
    rows = seed(ctx.store, 20)
    rows[10]["caller"] = "tampered"
    ctx.replace(rows)
    assert verify(ctx.store) == [{"id": rows[10]["id"], "problem": PROBLEMS.content}]
    rows[10]["row_hash"] = hash_row(rows[10])
    ctx.replace(rows)
    assert verify(ctx.store) == [{"id": rows[11]["id"], "problem": PROBLEMS.link}]


def test_deleted_row_is_caught(ctx):
    rows = seed(ctx.store, 20)
    gone = rows.pop(10)
    ctx.replace(rows)
    assert verify(ctx.store) == [{"id": rows[10]["id"], "problem": PROBLEMS.link}]
    assert gone["id"] != rows[10]["id"]


def test_truncation(ctx):
    rows = seed(ctx.store, 20)
    anchors = []
    anchor(ctx.store, anchors.append)
    assert [(a["id"], a["row_hash"], a["rows"]) for a in anchors] == [(rows[19]["id"], rows[19]["row_hash"], 20)]
    assert verify(ctx.store, anchors=anchors) == []
    # The tail: the chain alone cannot tell. The anchor can.
    ctx.replace(rows[:15])
    assert verify(ctx.store) == []
    assert verify(ctx.store, anchors=anchors) == [{"id": rows[19]["id"], "problem": PROBLEMS.anchor_missing}]
    # The front: the first row left no longer starts at GENESIS.
    ctx.replace(rows[5:])
    assert verify(ctx.store) == [{"id": rows[5]["id"], "problem": PROBLEMS.link}]


def test_rewritten_chain_fails_against_anchor(ctx):
    rows = seed(ctx.store, 20)
    anchors = []
    anchor(ctx.store, anchors.append)
    rows[3]["caller"] = "rewritten"
    ctx.replace(rehash_from(rows, 3))
    assert verify(ctx.store) == []
    assert verify(ctx.store, anchors=anchors) == [{"id": rows[19]["id"], "problem": PROBLEMS.anchor_changed}]


def test_fork_ack(ctx):
    store = ctx.store
    rows = seed(store, 30)
    rows[15]["prev_hash"] = rows[13]["row_hash"]
    rows[15]["row_hash"] = hash_row(rows[15])
    rehash_from(rows, 16)
    ctx.replace(rows)
    fork = rows[15]["id"]
    assert verify(store) == [{"id": fork, "problem": PROBLEMS.link}]

    for target in (rows[14]["id"], 999_999, rows[20]["id"]):
        with pytest.raises(Exception):
            store.ack(fork, target, "wrong")
    store.ack(fork, rows[13]["id"], "fork from a race")
    with pytest.raises(Exception):
        store.ack(fork, rows[13]["id"], "twice")
    assert [(a["row_id"], a["links_to_id"], a["reason"]) for a in store.acks()] == [(fork, rows[13]["id"], "fork from a race")]
    assert verify(store) == []

    # An ack does not excuse a changed row.
    rows[15]["caller"] = "tampered"
    ctx.replace(rows)
    assert verify(store) == [{"id": fork, "problem": PROBLEMS.content}]


async def test_exported_rows_verify_anywhere(ctx, tmp_path):
    auditor = Auditor(ctx.store)
    for i in range(10):
        await auditor.run({"caller": "x", "tool": "echo", "args": {"i": i, "nested": {"b": [1, 2.5, None], "a": "ü"}}}, lambda i=i: i)
    rows = json.loads(json.dumps(strip(export_rows(ctx.store))))
    acks = ctx.store.acks()
    assert verify_rows(rows, acks=acks) == []
    assert verify(MemoryStore(copy.deepcopy(rows), acks)) == []
    path = tmp_path / "export.jsonl"
    path.write_text("".join(to_json(r) + "\n" for r in rows), encoding="utf-8")
    assert verify(FileStore(str(path))) == []
    moved = MemoryStore(copy.deepcopy(rows))
    moved.append(call(99))
    assert verify(moved) == []
