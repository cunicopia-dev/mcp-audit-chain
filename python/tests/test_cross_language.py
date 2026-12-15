"""Node and Python on the same chain.

Each language writes a chain the other verifies, both append to one SQLite
database, one JSONL file and (with DATABASE_URL) one Postgres table at the same
time, and both CLIs must print the same thing about the result.

Needs Node 22.13+ and the Node package built (`npm ci && npm run build` at the
repository root). Skipped otherwise, unless MCP_AUDIT_REQUIRE_NODE=1.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import stores
from conftest import REPO, require
from mcp_audit_chain import SQLITE_SCHEMA, anchor, file_anchor, open_store, verify
from mcp_audit_chain._json import parse_json, to_json

NODE = shutil.which("node")
BUILT = (REPO / "dist" / "index.js").exists()
PY_FIXTURES = Path(__file__).parent / "fixtures"
NODE_FIXTURES = REPO / "test" / "fixtures"
NODE_CLI = REPO / "bin" / "mcp-audit-chain.js"

if not (NODE and BUILT):
    if require("NODE"):
        raise RuntimeError("MCP_AUDIT_REQUIRE_NODE=1 but node or the built Node package (dist/) is missing")
    pytest.skip("needs node and the built Node package (npm ci && npm run build)", allow_module_level=True)


def rows_for(n: int) -> int:
    """How many rows write_rich writes for n calls: a denial is one row, a run two."""
    return sum(1 if i % 7 == 6 else 2 for i in range(n))


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=300)


def node_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return run([NODE, str(NODE_CLI), *args])  # type: ignore[list-item]


def py_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return run([sys.executable, "-m", "mcp_audit_chain", *args])


def node_write(url: str, n: int, tag: str) -> list[str]:
    return [NODE, "--no-warnings", str(NODE_FIXTURES / "write-rich.js"), url, str(n), tag]  # type: ignore[list-item]


def node_append(url: str, n: int, tag: str) -> list[str]:
    return [NODE, "--no-warnings", str(NODE_FIXTURES / "append.js"), url, str(n), tag]  # type: ignore[list-item]


def py_write(url: str, n: int, tag: str) -> list[str]:
    return [sys.executable, str(PY_FIXTURES / "write_rich.py"), url, str(n), tag]


def py_append(url: str, n: int, tag: str) -> list[str]:
    return [sys.executable, str(PY_FIXTURES / "append.py"), url, str(n), tag]


def check(cmd: list[str]) -> None:
    p = run(cmd)
    assert p.returncode == 0, p.stderr


def together(*cmds: list[str]) -> None:
    """Runs every command at the same time and waits for all of them."""
    procs = [subprocess.Popen(c, stderr=subprocess.PIPE) for c in cmds]
    for c, p in zip(cmds, procs):
        _, err = p.communicate(timeout=300)
        assert p.returncode == 0, f"{c}: {err.decode()}"


def both_verify(url: str, rows: int) -> None:
    """Node's CLI and Python's print the same verdict, and both exports are the same bytes."""
    expected = f"ok: {rows} rows, chain intact\n"
    n, p = node_cli("verify", "--store", url), py_cli("verify", "--store", url)
    assert (n.returncode, n.stdout) == (0, expected), n.stderr
    assert (p.returncode, p.stdout) == (0, expected), p.stderr
    assert node_cli("export", "--store", url).stdout == py_cli("export", "--store", url).stdout
    assert node_cli("head", "--store", url).stdout == py_cli("head", "--store", url).stdout
    assert node_cli("tail", "-n", "3", "--store", url).stdout == py_cli("tail", "-n", "3", "--store", url).stdout


@pytest.fixture(params=["file", "sqlite", "postgres"])
def url(request, tmp_path):
    if request.param == "file":
        return f"file:{tmp_path / 'audit.jsonl'}"
    if request.param == "sqlite":
        return f"sqlite:{tmp_path / 'audit.db'}"
    if not stores.DATABASE_URL:
        if require("PG"):
            pytest.fail("DATABASE_URL is not set but MCP_AUDIT_REQUIRE_PG=1")
        pytest.skip("set DATABASE_URL (a scratch database) to run")
    stores.pg_fresh().close()
    return stores.DATABASE_URL


def test_the_sqlite_schema_is_the_same_text():
    out = run([NODE, "--no-warnings", "--input-type=module", "-e",  # type: ignore[list-item]
               f"import {{ SQLITE_SCHEMA }} from {json.dumps((REPO / 'dist' / 'index.js').as_uri())}; process.stdout.write(SQLITE_SCHEMA)"])
    assert out.returncode == 0, out.stderr
    assert out.stdout == SQLITE_SCHEMA


def test_node_writes_python_verifies(url):
    check(node_write(url, 40, "n"))
    store = open_store(url)
    try:
        assert verify(store) == []
        rows = list(store.rows())
        assert len(rows) == rows_for(40)
        assert {r["caller"] for r in rows} == {"node · n"}
    finally:
        store.close()
    both_verify(url, rows_for(40))


def test_python_writes_node_verifies(url):
    check(py_write(url, 40, "p"))
    both_verify(url, rows_for(40))


def test_both_languages_extend_one_chain_in_turn(url):
    for k in range(3):
        check(node_write(url, 10, f"n{k}"))
        check(py_write(url, 10, f"p{k}"))
    both_verify(url, 6 * rows_for(10))


def test_both_languages_append_at_once_without_forking(url):
    together(node_append(url, 25, "n0"), node_append(url, 25, "n1"), py_append(url, 25, "p0"), py_append(url, 25, "p1"),
             node_write(url, 20, "n2"), py_write(url, 20, "p2"))
    store = open_store(url)
    try:
        rows = list(store.rows())
        assert len(rows) == 100 + 2 * rows_for(20)
        assert len({r["prev_hash"] for r in rows}) == len(rows), "no two rows share a prev_hash"
        assert {r["caller"].split(" · ")[0] for r in rows} >= {"node", "python", "n0", "p0"}
    finally:
        store.close()
    both_verify(url, 100 + 2 * rows_for(20))


def test_tampering_is_reported_the_same_by_both(tmp_path):
    path = tmp_path / "audit.jsonl"
    url = f"file:{path}"
    check(node_write(url, 10, "n"))
    check(py_write(url, 10, "p"))
    anchors = tmp_path / "anchors.jsonl"
    store = open_store(url)
    try:
        anchor(store, file_anchor(str(anchors)))  # Python writes the anchor, Node reads it
    finally:
        store.close()
    assert node_cli("anchor", "--store", url, "--to", f"file:{anchors}").returncode == 0  # and the other way round
    assert node_cli("verify", "--store", url, "--against", str(anchors)).stdout == \
        py_cli("verify", "--store", url, "--against", str(anchors)).stdout == f"ok: {2 * rows_for(10)} rows, chain intact, 2 anchors present\n"

    lines = path.read_text(encoding="utf-8").splitlines()
    rows = [parse_json(line) for line in lines]
    rows[3]["caller"] = "tampered"      # an edit
    del rows[20]                        # a deletion
    rows = rows[:-2]                    # a truncated tail
    path.write_text("".join(to_json(r) + "\n" for r in rows), encoding="utf-8")
    n = node_cli("verify", "--store", url, "--against", str(anchors))
    p = py_cli("verify", "--store", url, "--against", str(anchors))
    assert (n.returncode, p.returncode) == (1, 1)
    assert n.stdout == p.stdout
    assert "row 4: row content does not match its hash" in p.stdout
    assert "anchored row is missing" in p.stdout
