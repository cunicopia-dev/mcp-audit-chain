"""The chain itself, independent of where rows are stored.

    row_hash = sha256_hex(prev_hash + JCS(row without prev_hash and row_hash))

The hashed row carries ``v`` (the format version), ``id`` and ``ts``, so a row
cannot move or change its time without breaking its hash. Absent fields are left
out (never null), so every store, in either language, hashes a row the same way.

Rows are plain dicts with the same keys as the Node package's rows.
"""
from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, Literal, Optional, TypedDict

from ._json import canonicalize, iso_now, js_iso, js_round, js_slice, roundtrip, to_well_formed

FORMAT_VERSION = 1
"""The current row format. 0 is a 0.1 row, hashed by the Postgres trigger."""

GENESIS = "0" * 64
"""The prev_hash of the first row."""


class AuditRow(TypedDict, total=False):
    call_id: str
    phase: Literal["call", "result", "denied"]
    caller: str
    client_id: str
    user_id: str
    token_id: str
    tool: str
    scope: str
    outcome: str
    error: str
    duration_ms: int
    result_bytes: int
    args: dict[str, Any]
    ip: str
    user_agent: str


class ChainedRow(AuditRow, total=False):
    v: int
    id: int
    ts: str
    prev_hash: str
    row_hash: str
    legacy_ok: bool
    """Postgres only, for 0.1 rows (v = 0): whether the database recomputed the hash and it matched."""


class Ack(TypedDict, total=False):
    row_id: int
    links_to_id: int
    reason: str
    acked_at: str


class ChainHead(TypedDict):
    id: int
    ts: str
    row_hash: str
    rows: int


class Anchor(ChainHead):
    anchored_at: str


class ChainProblem(TypedDict):
    id: int
    problem: str


class PROBLEMS:
    content = "row content does not match its hash"
    link = "chain broken: a row before this one was removed or changed"
    order = "row ids are out of order"
    version = "unknown row format version"
    legacy = "a 0.1 row: its hash can only be checked in Postgres"
    anchor_changed = "anchored hash does not match this row: history was rewritten"
    anchor_missing = "anchored row is missing: the log was truncated or rewritten"


ROW_FIELDS = ("call_id", "phase", "caller", "client_id", "user_id", "token_id", "tool", "scope",
              "outcome", "error", "duration_ms", "result_bytes", "args", "ip", "user_agent")


def _round_number(v: Any) -> Optional[int]:
    x = float(v)
    return js_round(x) if math.isfinite(x) else None  # JSON.stringify(NaN) is null


def normalize_row(row: Mapping[str, Any]) -> AuditRow:
    """The row exactly as every store will hand it back: known fields only, nulls
    dropped, long text cut (in UTF-16 code units, as JavaScript counts), args
    round-tripped through JSON, strings well-formed."""
    out: dict[str, Any] = {}
    for k in ROW_FIELDS:
        v = row.get(k)
        if v is None:
            continue
        if k == "error":
            v = js_slice(str(v), 500)
        elif k == "user_agent":
            v = js_slice(str(v), 300)
        elif k == "call_id":
            v = str(v).lower()
        elif k in ("duration_ms", "result_bytes"):
            v = _round_number(v)
        out[k] = v
    return roundtrip(out)  # type: ignore[return-value]


def hash_content(row: Mapping[str, Any]) -> dict[str, Any]:
    """What goes into the hash: the row without its two hashes, nulls dropped."""
    return {k: v for k, v in row.items() if k not in ("prev_hash", "row_hash", "legacy_ok") and v is not None}


def hash_row(row: Mapping[str, Any]) -> str:
    text = str(row["prev_hash"]) + canonicalize(hash_content(row))
    # As Node's hash.update(string): a lone surrogate is encoded as U+FFFD.
    return hashlib.sha256(to_well_formed(text).encode("utf-8")).hexdigest()


def chain_row(row: Mapping[str, Any], prev: Optional[Mapping[str, Any]], id: int,
              ts: Optional[datetime] = None) -> ChainedRow:
    """Builds the next row of the chain. A store calls this while it holds its lock,
    with the head it read under that lock."""
    if prev is not None and id <= int(prev["id"]):
        raise ValueError(f"id {id} does not follow head {prev['id']}")
    r: dict[str, Any] = {"v": FORMAT_VERSION, "id": id, "ts": js_iso(ts) if ts else iso_now()}
    r.update(normalize_row(row))
    r["prev_hash"] = prev["row_hash"] if prev is not None else GENESIS
    r["row_hash"] = ""
    r["row_hash"] = hash_row(r)
    return r  # type: ignore[return-value]


def check_ack(row: Optional[Mapping[str, Any]], target: Optional[Mapping[str, Any]]) -> None:
    """Raises ValueError unless ``target`` may be acknowledged as the link of ``row``."""
    if not row:
        raise ValueError("ack: no such row")
    if not target:
        raise ValueError("ack: links_to_id is not a row")
    if target["id"] >= row["id"]:
        raise ValueError("ack: a link must point at an earlier row")
    if target["row_hash"] != row["prev_hash"]:
        raise ValueError("ack: the target's row_hash is not this row's prev_hash")


def _is_version(v: Any, n: int) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and v == n


class ChainVerifier:
    """Walks a chain one row at a time, in id order, so a store can stream rows
    through it. finish() returns every problem found, or [] when the chain is intact."""

    def __init__(self, acks: Iterable[Mapping[str, Any]] = (), anchors: Iterable[Mapping[str, Any]] = ()):
        self._prev = GENESIS
        self._last_id = -math.inf
        self._problems: list[ChainProblem] = []
        self._acks: dict[int, Mapping[str, Any]] = {}
        self._ack_targets: set[int] = set()
        self._seen: dict[int, str] = {}
        self._anchors: dict[int, str] = {}
        for a in acks:
            self._acks[int(a["row_id"])] = a
            self._ack_targets.add(int(a["links_to_id"]))
        for a in anchors:
            self._anchors[int(a["id"])] = a["row_hash"]

    def push(self, row: Mapping[str, Any]) -> None:
        id = int(row["id"])
        if not id > self._last_id:
            self._problems.append({"id": id, "problem": PROBLEMS.order})
        self._last_id = id

        if row.get("prev_hash") != self._prev:
            ack = self._acks.get(id)
            target = self._seen.get(int(ack["links_to_id"])) if ack else None
            if not (target and target == row.get("prev_hash")):
                self._problems.append({"id": id, "problem": PROBLEMS.link})

        v = row.get("v")
        if _is_version(v, FORMAT_VERSION):
            if hash_row(row) != row.get("row_hash"):
                self._problems.append({"id": id, "problem": PROBLEMS.content})
        elif _is_version(v, 0):
            ok = row.get("legacy_ok")
            if ok is False:
                self._problems.append({"id": id, "problem": PROBLEMS.content})
            elif ok is not True:
                self._problems.append({"id": id, "problem": PROBLEMS.legacy})
        else:
            self._problems.append({"id": id, "problem": PROBLEMS.version})

        if id in self._anchors:
            if self._anchors.pop(id) != row.get("row_hash"):
                self._problems.append({"id": id, "problem": PROBLEMS.anchor_changed})
        if id in self._ack_targets:
            self._seen[id] = row.get("row_hash")  # type: ignore[assignment]
        self._prev = row.get("row_hash")  # type: ignore[assignment]

    def finish(self) -> list[ChainProblem]:
        for id in sorted(self._anchors):
            self._problems.append({"id": id, "problem": PROBLEMS.anchor_missing})
        self._anchors.clear()
        return self._problems


def verify_rows(rows: Iterable[Mapping[str, Any]], *, acks: Iterable[Mapping[str, Any]] = (),
                anchors: Iterable[Mapping[str, Any]] = ()) -> list[ChainProblem]:
    """Verifies rows in id order. Pure: the same answer whichever store, or language, they came from."""
    v = ChainVerifier(acks=acks, anchors=anchors)
    for r in rows:
        v.push(r)
    return v.finish()
