"""The golden vectors in test/vectors/chain-v1.json come from the Node package.
Python must produce exactly the same bytes for every one of them."""
import json
import struct
from datetime import datetime

import pytest

from conftest import VECTORS
from mcp_audit_chain import canonicalize, chain_row, fingerprint, normalize_row, summarize_args, verify_rows, GENESIS
from mcp_audit_chain._json import parse_json, to_json

V = json.loads(VECTORS.read_text(encoding="utf-8"))


def test_genesis():
    assert V["genesis"] == GENESIS


def test_numbers():
    bad = []
    for hex_bits, text in V["numbers"]:
        x = struct.unpack(">d", bytes.fromhex(hex_bits))[0]
        if canonicalize(x) != text:
            bad.append((hex_bits, x, canonicalize(x), text))
    assert bad == [], bad[:10]
    assert len(V["numbers"]) == 3000


@pytest.mark.parametrize("case", V["jcs"], ids=lambda c: c["input"][:40])
def test_jcs(case):
    assert canonicalize(parse_json(case["input"])) == case["canonical"]


@pytest.mark.parametrize("case", V["normalize"], ids=lambda c: c["input"][:40])
def test_normalize(case):
    assert to_json(normalize_row(parse_json(case["input"]))) == case["output"]


@pytest.mark.parametrize("case", V["summarize"], ids=lambda c: c["args"][:40])
def test_summarize(case):
    assert to_json(summarize_args(case["tool"], parse_json(case["args"]))) == case["summary"]


def test_fingerprint():
    for s, fp in V["fingerprint"]:
        assert fingerprint(s) == fp


def test_chain_rebuilds_byte_for_byte():
    rows = []
    for inp in V["chain"]["inputs"]:
        ts = datetime.fromisoformat(inp["ts"].replace("Z", "+00:00"))
        rows.append(chain_row(inp["row"], rows[-1] if rows else None, inp["id"], ts))
    assert [to_json(r) for r in rows] == V["chain"]["jsonl"]
    assert verify_rows([parse_json(line) for line in V["chain"]["jsonl"]]) == []


@pytest.mark.parametrize("case", V["verify"], ids=lambda c: c["name"])
def test_verify(case):
    rows = [parse_json(line) for line in case["rows"]]
    assert verify_rows(rows, acks=case.get("acks", []), anchors=case.get("anchors", [])) == case["problems"]
