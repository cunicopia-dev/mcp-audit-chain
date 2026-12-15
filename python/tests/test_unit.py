import hashlib
import re
from datetime import datetime, timezone

import pytest

from mcp_audit_chain import (
    GENESIS, Auditor, AuditUnavailableError, MemorySink, canonicalize, chain_row, fingerprint, hash_row,
    migration_sql, summarize_args,
)
from conftest import REPO

INFO = {"caller": "claude · ada", "tool": "create_card", "scope": "write", "args": {"title": "x"}}


async def test_a_call_writes_call_then_result_with_the_same_call_id():
    sink = MemorySink()
    out = await Auditor(sink=sink).run(INFO, lambda: {"content": [{"type": "text", "text": "ok"}]})
    assert out["content"][0]["text"] == "ok"
    assert [r["phase"] for r in sink.rows] == ["call", "result"]
    assert sink.rows[0]["call_id"] == sink.rows[1]["call_id"]
    assert sink.rows[1]["outcome"] == "ok"
    assert sink.rows[1]["result_bytes"] > 0


async def test_async_tools_run_too():
    sink = MemorySink()

    async def tool():
        return 42
    assert await Auditor(sink=sink).run(INFO, tool) == 42
    assert sink.rows[1]["result_bytes"] == 2


async def test_no_record_no_call():
    ran = []

    def sink(row):
        raise RuntimeError("db down")
    with pytest.raises(AuditUnavailableError, match="create_card refused: audit log unavailable"):
        await Auditor(sink=sink).run(INFO, lambda: ran.append(1))
    with pytest.raises(AuditUnavailableError):
        Auditor(sink=sink).run_sync(INFO, lambda: ran.append(1))
    assert ran == []


async def test_async_sinks_work_and_fail_closed():
    rows = []

    async def sink(row):
        rows.append(row)
    await Auditor(sink=sink).run(INFO, lambda: 1)
    assert [r["phase"] for r in rows] == ["call", "result"]
    with pytest.raises(AuditUnavailableError):
        Auditor(sink=sink).run_sync(INFO, lambda: 1)


async def test_a_raised_error_is_recorded_and_reraised():
    sink = MemorySink()

    def boom():
        raise ValueError("boom")
    with pytest.raises(ValueError, match="boom"):
        await Auditor(sink=sink).run(INFO, boom)
    assert sink.rows[1]["outcome"] == "error" and sink.rows[1]["error"] == "boom"
    with pytest.raises(ValueError):
        Auditor(sink=sink).run_sync(INFO, boom)
    assert sink.rows[3]["error"] == "boom"


async def test_an_mcp_is_error_result_is_an_error():
    sink = MemorySink()
    await Auditor(sink=sink).run(INFO, lambda: {"isError": True, "content": [{"type": "text", "text": "not found"}]})
    assert (sink.rows[1]["outcome"], sink.rows[1]["error"]) == ("error", "not found")


async def test_a_failed_result_write_is_reported_not_raised():
    seen, n = [], [0]

    def sink(row):
        n[0] += 1
        if n[0] > 1:
            raise RuntimeError("lost")
    out = await Auditor(sink=sink, on_write_error=lambda e, r: seen.append(r["phase"])).run(INFO, lambda: 42)
    assert out == 42 and seen == ["result"]


async def test_deny_writes_one_row_and_never_raises():
    sink = MemorySink()
    await Auditor(sink=sink).deny(INFO, "insufficient_scope")
    Auditor(sink=sink).deny_sync(INFO, "rate_limited")
    assert [(r["phase"], r["outcome"]) for r in sink.rows] == [("denied", "insufficient_scope"), ("denied", "rate_limited")]

    def bad(row):
        raise RuntimeError("x")
    await Auditor(sink=bad, on_write_error=lambda e, r: None).deny(INFO, "x")


def test_summarize_args():
    s = summarize_args("t", {"api_key": "sk-1", "password": "p", "q": "a" * 250, "n": 3, "big": {"x": "y" * 400}, "small": {"a": 1}})
    assert s["api_key"] == "[redacted]" and s["password"] == "[redacted]"
    assert re.search(r"… \(250 chars\)$", s["q"])
    assert s["n"] == 3
    assert re.match(r"^\[object \d+ bytes\]$", s["big"])
    assert s["small"] == {"a": 1}


def test_a_per_tool_summary_replaces_the_default():
    tools = {"send_mail": lambda a: {"to": fingerprint(a["to"]), "chars": len(a["body"])}}
    assert summarize_args("send_mail", {"to": "ada@example.com", "body": "hello"}, tools=tools) == \
        {"to": fingerprint("ada@example.com"), "chars": 5}
    assert len(fingerprint("x")) == 16


def test_the_migration_ships_with_the_package_and_matches_the_node_one():
    sql = migration_sql()
    assert "CREATE TABLE IF NOT EXISTS mcp_audit.log" in sql
    assert sql == (REPO / "sql" / "mcp-audit.sql").read_text(encoding="utf-8")


def test_an_auditor_needs_a_store_or_a_sink():
    with pytest.raises(TypeError, match="store or a sink"):
        Auditor()


def test_jcs_rfc8785_examples():
    import json
    inp = json.loads('{"numbers":[333333333.33333329,1E30,4.50,2e-3,0.000000000000000000000000001],'
                     '"string":"\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/","literals":[null,true,false]}')
    assert canonicalize(inp) == ('{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],'
                                 '"string":"€$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}')
    assert canonicalize({"\U0001F600": 1, "דּ": 2, "a": 3, "B": 4}) == '{"B":4,"a":3,"\U0001F600":1,"דּ":2}'
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError, match="not a JSON number"):
            canonicalize({"n": bad})
    with pytest.raises(TypeError):
        canonicalize({"n": object()})


def test_the_row_hash_is_pinned():
    r = chain_row({"call_id": "A0000000-0000-4000-8000-000000000000", "phase": "call", "caller": "c", "tool": "t",
                   "args": {"z": 1, "a": [True, None]}, "scope": None, "error": None}, None, 1,
                  datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert r["prev_hash"] == GENESIS
    assert r["call_id"] == "a0000000-0000-4000-8000-000000000000"
    assert "scope" not in r and "error" not in r
    text = GENESIS + ('{"args":{"a":[true,null],"z":1},"call_id":"a0000000-0000-4000-8000-000000000000","caller":"c",'
                      '"id":1,"phase":"call","tool":"t","ts":"2026-01-01T00:00:00.000Z","v":1}')
    assert r["row_hash"] == hashlib.sha256(text.encode()).hexdigest()
    assert hash_row(r) == r["row_hash"]
    assert chain_row({"call_id": "x", "phase": "call", "caller": "\ud800", "tool": "t"}, None, 1)["caller"] == "�"
    with pytest.raises(ValueError, match="does not follow"):
        chain_row({"call_id": "x", "phase": "call", "caller": "c", "tool": "t"}, r, 1)


def test_the_license_and_notice_copies_match_the_repository():
    for name in ("LICENSE", "NOTICE"):
        assert (REPO / "python" / name).read_text() == (REPO / name).read_text()
