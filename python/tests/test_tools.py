"""Anchoring, the CLI, and audit_tools for the MCP SDK."""
import json
import subprocess
import sys
import uuid

import pytest

from mcp_audit_chain import (
    PROBLEMS, Auditor, FileStore, MemoryStore, anchor, audit_tools, file_anchor, git_anchor, read_anchors, verify,
)


def row(i):
    return {"call_id": str(uuid.uuid4()), "phase": "call", "caller": "x", "tool": f"t{i}"}


def cli(*args):
    p = subprocess.run([sys.executable, "-m", "mcp_audit_chain", *args], capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def test_anchor_empty_chain_and_file_anchor(tmp_path):
    store = MemoryStore()
    path = str(tmp_path / "anchors.jsonl")
    assert anchor(store, file_anchor(path)) is None
    store.append(row(1))
    a1 = anchor(store, file_anchor(path))
    store.append(row(2))
    a2 = anchor(store, file_anchor(path))
    saved = read_anchors(path)
    assert saved == [a1, a2]
    assert saved[1]["rows"] == 2
    assert verify(store, anchors=saved) == []


def test_git_anchor_commits_each_head(tmp_path):
    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True, text=True).stdout
    git("init", "--quiet")
    git("config", "user.name", "anchor-test")
    git("config", "user.email", "anchor-test@example.invalid")
    git("config", "commit.gpgsign", "false")
    store = MemoryStore()
    for i in range(3):
        store.append(row(i))
        anchor(store, git_anchor(str(tmp_path)))
    log = git("log", "--format=%s")
    assert len(log.strip().split("\n")) == 3
    assert any(l.startswith("mcp-audit anchor: row 3 ") and len(l.split()[-1]) == 12 for l in log.split("\n"))
    anchors = read_anchors(str(tmp_path / "mcp-audit-anchors.jsonl"))
    assert [a["id"] for a in anchors] == [1, 2, 3]
    del store.data[1:]
    assert [p["problem"] for p in verify(store, anchors=anchors)] == [PROBLEMS.anchor_missing] * 2


def test_cli(tmp_path):
    path = tmp_path / "audit.jsonl"
    store = FileStore(str(path))
    for i in range(5):
        store.append(row(i))
    url = f"file:{path}"
    assert cli("verify", "--store", url)[:2] == (0, "ok: 5 rows, chain intact\n")
    assert json.loads(cli("head", "--store", url)[1])["rows"] == 5
    assert len(cli("tail", "-n", "2", "--store", url)[1].strip().split("\n")) == 2
    exported = cli("export", "--store", url)[1]
    assert exported == path.read_text(encoding="utf-8")
    (tmp_path / "copy.jsonl").write_text(exported)
    assert cli("verify", "--store", f"file:{tmp_path / 'copy.jsonl'}")[0] == 0

    anchors = str(tmp_path / "anchors.jsonl")
    assert cli("anchor", "--store", url, "--to", f"file:{anchors}")[0] == 0
    assert "1 anchors present" in cli("verify", "--store", url, "--against", anchors)[1]

    lines = path.read_text().strip().split("\n")
    path.write_text("\n".join(lines[:-1]) + "\n")
    assert cli("verify", "--store", url)[0] == 0
    code, out, _ = cli("verify", "--store", url, "--against", anchors)
    assert code == 1
    assert "row 5: anchored row is missing" in out

    assert "CREATE SCHEMA IF NOT EXISTS mcp_audit" in cli("sql")[1]
    assert cli("verify")[0] == 2
    assert cli("verify", "--store", "nope:x")[0] == 2
    assert cli("tail", "-n", "x", "--store", url)[0] == 2
    assert cli("--bogus")[0] == 2
    assert cli()[0] == 2
    assert cli("--help")[0] == 0


# --- audit_tools ---

mcp = pytest.importorskip("mcp")
try:
    from mcp.server.mcpserver import MCPServer as Server  # mcp 2.x
except ImportError:  # pragma: no cover - mcp 1.x
    from mcp.server.fastmcp import FastMCP as Server


def make_client(server):
    try:
        from mcp import Client  # mcp 2.x
        return Client(server)
    except ImportError:  # pragma: no cover - mcp 1.x
        from contextlib import asynccontextmanager
        from mcp.shared.memory import create_connected_server_and_client_session

        @asynccontextmanager
        async def session():
            async with create_connected_server_and_client_session(server._mcp_server) as s:
                yield s
        return session()


def is_error(result):
    return getattr(result, "is_error", None) or getattr(result, "isError", None)


async def test_audit_tools_records_every_tool_and_refuses_when_the_log_is_down():
    store = MemoryStore()
    server = Server("t")
    ran = []

    @server.tool()
    def echo(text: str, api_key: str = "") -> str:
        ran.append("echo")
        return text

    audit_tools(server, Auditor(store), caller=lambda ctx: f"test · {'ctx' if ctx.context is not None else 'none'}",
                info=lambda ctx: {"scope": "write" if ctx.tool == "fail" else "read"})

    @server.tool(description="always fails")
    async def fail() -> str:
        ran.append("fail")
        raise RuntimeError("nope")

    async with make_client(server) as client:
        out = await client.call_tool("echo", {"text": "hi", "api_key": "sk-secret"})
        assert out.content[0].text == "hi"
        failed = await client.call_tool("fail", {})
        assert is_error(failed)
        unknown = await client.call_tool("missing", {})
        assert is_error(unknown)

        rows = store.data
        assert [(r["tool"], r["phase"], r.get("outcome")) for r in rows] == \
            [("echo", "call", None), ("echo", "result", "ok"), ("fail", "call", None), ("fail", "result", "error")]
        assert rows[0]["caller"] == "test · ctx"
        assert rows[0]["scope"] == "read" and rows[2]["scope"] == "write"
        assert rows[0]["args"] == {"text": "hi", "api_key": "[redacted]"}
        assert rows[3]["error"] == "nope"
        assert verify(store) == []

        # No record, no call.
        def down(row):
            raise OSError("disk full")
        store.append = down
        refused = await client.call_tool("echo", {"text": "again"})
        assert is_error(refused)
        assert "echo refused: audit log unavailable" in refused.content[0].text
        assert ran == ["echo", "fail"]


def test_audit_tools_wraps_once_and_rejects_what_is_not_a_server():
    server = Server("t")
    auditor = Auditor(MemoryStore())
    audit_tools(server, auditor, caller="x")
    wrapped = server._tool_manager.call_tool
    audit_tools(server, auditor, caller="x")
    assert server._tool_manager.call_tool is wrapped
    with pytest.raises(TypeError, match="MCPServer"):
        audit_tools(object(), auditor, caller="x")
