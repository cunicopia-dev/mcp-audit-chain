"""mcp-audit-chain-py: the same commands, and the same output, as the Node CLI."""
from __future__ import annotations

import argparse
import os
import sys
from typing import Optional

from ._json import to_json
from .anchor import anchor, file_anchor, git_anchor, read_anchors
from .chain import Anchor, ChainVerifier
from .open import open_store

USAGE = """usage: mcp-audit-chain-py <command> [--store <url>]

  verify  --store <url> [--against <anchors.jsonl>]...
          walk the chain; with --against, also check that every anchored head is still in it
  head    --store <url>            the last row's id and hash, and the row count (JSON)
  tail    --store <url> [-n 20]    the last n rows (JSON lines)
  export  --store <url>            every row (JSON lines; readable again as a file: store)
  anchor  --store <url> --to <file:path | git:repo-dir>
          record the head outside the store
  sql     print the Postgres migration:  mcp-audit-chain-py sql | psql "$DATABASE_URL"

Stores: postgres://...  sqlite:path  file:path   (or set MCP_AUDIT_STORE)

verify exits 0 when the chain is intact, 1 when it is not, 2 on error."""

COMMANDS = ("verify", "head", "tail", "export", "anchor")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise ValueError(message)


def _parse(argv: list[str]) -> argparse.Namespace:
    p = _Parser(add_help=False, allow_abbrev=False)
    p.add_argument("positionals", nargs="*")
    p.add_argument("--store")
    p.add_argument("--against", action="append")
    p.add_argument("--to")
    p.add_argument("-n")
    p.add_argument("-h", "--help", action="store_true")
    return p.parse_args(argv)


def _out(text: str) -> None:
    sys.stdout.write(text + "\n")


def main(argv: Optional[list[str]] = None) -> int:
    values = _parse(sys.argv[1:] if argv is None else argv)
    cmd = values.positionals[0] if values.positionals else None
    if not cmd or values.help:
        _out(USAGE)
        return 0 if cmd or values.help else 2
    if cmd == "sql":
        from .stores.postgres import migration_sql
        sys.stdout.write(migration_sql())
        return 0
    if cmd not in COMMANDS:
        print(USAGE, file=sys.stderr)
        return 2

    url = values.store or os.environ.get("MCP_AUDIT_STORE")
    if not url:
        print("give --store <url> or set MCP_AUDIT_STORE", file=sys.stderr)
        return 2
    store = open_store(url)
    try:
        if cmd == "verify":
            anchors: list[Anchor] = []
            for path in values.against or []:
                anchors.extend(read_anchors(path))
            v = ChainVerifier(acks=store.acks(), anchors=anchors)
            rows = 0
            for r in store.rows():
                v.push(r)
                rows += 1
            problems = v.finish()
            if not problems:
                _out(f"ok: {rows} rows, chain intact" + (f", {len(anchors)} anchors present" if anchors else ""))
                return 0
            for p in problems:
                _out(f"row {p['id']}: {p['problem']}")
            _out(f"{len(problems)} problem{'' if len(problems) == 1 else 's'} in {rows} rows")
            return 1
        if cmd == "head":
            _out(to_json(store.head()))
            return 0
        if cmd == "tail":
            try:
                n = 20 if values.n is None else int(values.n)
            except ValueError:
                n = -1
            if n < 0:
                print("-n must be a whole number", file=sys.stderr)
                return 2
            for r in store.tail(n):
                _out(to_json(r))
            return 0
        if cmd == "export":
            for r in store.rows():
                sys.stdout.write(to_json(r) + "\n")
            return 0
        if cmd == "anchor":
            to = values.to or ""
            sink = file_anchor(to[5:]) if to.startswith("file:") else git_anchor(to[4:]) if to.startswith("git:") else None
            if not sink:
                print("give --to file:<path> or --to git:<repo-dir>", file=sys.stderr)
                return 2
            a = anchor(store, sink)
            _out(to_json(a) if a else "the chain is empty: nothing to anchor")
            return 0
        return 2
    finally:
        store.close()


def entry() -> None:
    try:
        code = main()
    except Exception as err:  # noqa: BLE001 - a CLI reports, it does not trace
        print(str(err), file=sys.stderr)
        code = 2
    sys.stdout.flush()
    raise SystemExit(code)
