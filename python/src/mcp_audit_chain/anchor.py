"""Copies of the chain's head, kept where whoever can write the store cannot."""
from __future__ import annotations

import os
import subprocess
from typing import Callable, Optional

from ._json import iso_now, parse_json, to_json
from .chain import Anchor
from .store import ChainStore

AnchorSink = Callable[[Anchor], None]
"""Somewhere a head is kept, out of reach of whoever can write the store."""


def anchor(store: ChainStore, sink: AnchorSink) -> Optional[Anchor]:
    """Copies the store's head to ``sink``. Returns the anchor, or None for an empty chain.
    Later, ``verify(store, anchors=...)`` checks that every anchored head is still there."""
    h = store.head()
    if not h:
        return None
    a: Anchor = {**h, "anchored_at": iso_now()}  # type: ignore[typeddict-item]
    sink(a)
    return a


def _append_line(path: str, line: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def file_anchor(path: str) -> AnchorSink:
    """Appends each anchor as a JSON line to a file. Put the file where the store's host can't write."""
    return lambda a: _append_line(str(path), to_json(a) + "\n")


def git_anchor(repo: str, *, file: str = "mcp-audit-anchors.jsonl", push: bool = False) -> AnchorSink:
    """Appends each anchor to a file in a local git repository and commits it. The
    history is the protection: an edited anchors file shows up in ``git log -p``,
    and a pushed commit lives on a host the database can't reach."""
    repo = str(repo)

    def sink(a: Anchor) -> None:
        _append_line(os.path.join(repo, file), to_json(a) + "\n")
        run = lambda *args: subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)  # noqa: E731
        run("add", "--", file)
        run("commit", "--quiet", "-m", f"mcp-audit anchor: row {a['id']} {a['row_hash'][:12]}", "--", file)
        if push:
            run("push", "--quiet")
    return sink


def read_anchors(path: str) -> list[Anchor]:
    """Reads anchors written by file_anchor or git_anchor (JSON lines), in either language."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    out: list[Anchor] = []
    for i, line in enumerate(text.split("\n")):
        if not line.strip():
            continue
        try:
            out.append(parse_json(line))
        except ValueError:
            raise ValueError(f"{path}:{i + 1} is not valid JSON") from None
    return out
