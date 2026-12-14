"""Builds docs/architecture.json, the slate deck for mcp-audit-chain.

Run: python3 docs/architecture.py && slate render docs/architecture.json -o docs/architecture
The hashes are real: rows 3-8 of a chain written by Auditor.run() into memoryStore(),
and the error is what verifyRows() returns after row 7 is edited.
"""
import json
import pathlib

RED, RED_SOFT = "#C0392B", "#FBEAE8"
ROWS = [  # id, tool, phase, prev, hash
    (3, "read_calendar", "call", "931e14d8", "3c610e2d"),
    (4, "read_calendar", "result", "3c610e2d", "ac306b7f"),
    (5, "create_card", "call", "ac306b7f", "c4a0e436"),
    (6, "create_card", "result", "c4a0e436", "0beace86"),
    (7, "send_email", "call", "0beace86", "138213e7"),
    (8, "send_email", "result", "138213e7", "f0c4bdd8"),
]


def chain_page():
    shapes = []
    w, gap, x0, y, h = 3.0, 0.9, 0.6, 2.2, 3.6
    for i, (rid, tool, phase, prev, hsh) in enumerate(ROWS):
        x = x0 + i * (w + gap)
        bad = rid == 7
        shapes += [
            {"kind": "rect", "id": f"r{rid}", "at": [x, y, w, h], "fill": RED_SOFT if bad else "soft",
             "stroke": RED if bad else "rule", "stroke_width": 3 if bad else 1.5, "radius": 6},
            {"kind": "text", "at": [x + 0.3, y + 0.3, w - 0.6], "text": f"row {rid}", "size": "caption",
             "color": RED if bad else "muted", "bold": True},
            {"kind": "text", "at": [x + 0.3, y + 0.95, w - 0.6], "text": tool, "size": "body", "color": "title", "bold": True},
            {"kind": "text", "at": [x + 0.3, y + 1.6, w - 0.6], "text": phase, "size": "caption", "color": "muted"},
            {"kind": "text", "at": [x + 0.3, y + 2.5, w - 0.6], "text": f"#{hsh}", "size": "caption",
             "color": RED if bad else "accent", "bold": True},
        ]
        if i:
            shapes.append({"kind": "line", "from": [x - gap + 0.05, y + h / 2], "to": [x - 0.05, y + h / 2],
                           "color": RED if bad else "edge", "width": 3 if bad else 2})
    bx = x0 + 4 * (w + gap)
    shapes += [
        {"kind": "text", "at": [bx - 1.5, y - 0.7, w + 3], "text": "edited after the fact", "size": "caption",
         "color": RED, "bold": True, "align": "center"},
        {"kind": "text", "at": [0.6, 7.0, 15], "text": "Each row carries the hash of the one before it.", "size": "heading",
         "color": "title", "bold": True},
        {"kind": "text", "at": [0.6, 8.2, 15],
         "text": "Rewrite what an agent did, and the row no longer matches its own hash. One command says which row.",
         "size": "body", "color": "muted"},
        {"kind": "rect", "at": [16.2, 7.0, 7.3, 2.4], "fill": "#16213A", "radius": 6},
        {"kind": "text", "at": [16.6, 7.35, 6.6], "text": "$ mcp-audit-chain verify", "size": "caption", "color": "#AEB8C7"},
        {"kind": "text", "at": [16.6, 8.15, 6.6], "text": "row 7: row content does not match its hash", "size": "caption",
         "color": "#FF8A7A", "bold": True},
        {"kind": "text", "at": [0.6, 11.2, 23], "size": "small", "color": "muted",
         "text": "Rows 3 to 8 of a real chain written by Auditor.run(); hashes are the first 8 hex digits of SHA-256."},
    ]
    return {"title": "Change one row and the log points straight at it",
            "subtitle": "mcp-audit-chain records every MCP tool call in a hash-chained log.",
            "component": {"type": "canvas", "shapes": shapes}}


def gate_page():
    s = []

    def lane(y, gate, gate_sub, out, out_sub, bad):
        col = RED if bad else "title"
        s.extend([
            {"kind": "icon", "id": f"in{y}", "at": [0.9, y + 0.1], "icon": "aws.gen.chat", "size": 72, "label": "Agent: send_email"},
            {"kind": "rect", "id": f"g{y}", "at": [6.5, y - 0.3, 6.5, 2.4], "fill": RED_SOFT if bad else "soft",
             "stroke": RED if bad else "rule", "dashed": bad, "radius": 6, "text": gate, "subtext": gate_sub,
             "size": "heading", "color": col},
            {"kind": "rect", "id": f"o{y}", "at": [16.5, y - 0.3, 7, 2.4], "fill": "white",
             "stroke": RED if bad else "title", "stroke_width": 2.5, "radius": 6, "text": out, "subtext": out_sub,
             "size": "heading", "color": col},
            {"kind": "line", "from": [2.6, y + 0.9], "to": f"g{y}"},
            {"kind": "line", "from": f"g{y}", "to": f"o{y}", "color": RED if bad else "edge", "dashed": bad},
        ])

    lane(1.8, "Row 7 written", "who asked, which tool, what for", "Email sent", "then row 8: outcome, time, size", False)
    lane(6.2, "Database down", "the row can't be written", "Refused. Nothing sent.", "\"send_email refused: audit log unavailable\"", True)
    s += [
        {"kind": "text", "at": [6.5, 4.75, 6.5], "text": "or, on a bad day", "size": "caption", "color": "muted", "align": "center"},
        {"kind": "text", "at": [0.8, 10.4, 23], "size": "body", "color": "muted",
         "text": "auditTools(server, auditor) puts every tool behind this gate in one line, including tools added later."},
    ]
    return {"title": "No record, no call",
            "subtitle": "The log is written before the tool runs. If it can't be, the agent gets a refusal, not an unrecorded action.",
            "component": {"type": "canvas", "shapes": s}}


def stores_page():
    head = "acfa2afc"
    s = [
        {"kind": "rect", "at": [0.4, 0.4, 15.6, 9.6], "fill": "none", "stroke": "rule", "dashed": True, "radius": 8},
        {"kind": "text", "at": [0.9, 0.7, 10], "text": "Your server's machine", "size": "caption", "color": "muted", "bold": True},
        {"kind": "icon", "id": "srv", "at": [7.55, 1.4], "icon": "aws.gen.server", "size": 64, "label": "MCP server + auditTools"},
    ]
    stores = [("aws.gen.database", "Postgres", "many hosts"), ("aws.gen.disk", "SQLite", "one host"),
              ("aws.gen.document", "JSONL file", "no dependencies"), ("aws.gen.json-script", "Memory", "tests")]
    for i, (icon, name, sub) in enumerate(stores):
        x = 1.6 + i * 3.7
        s += [
            {"kind": "icon", "id": f"s{i}", "at": [x, 5.0], "icon": icon, "size": 64, "label": name, "sublabel": sub},
            {"kind": "line", "from": [8.0, 3.7], "to": [x + 0.45, 4.85], "color": "rule", "arrow": False},
            {"kind": "text", "at": [x - 0.9, 7.25, 2.9], "text": f"head #{head}", "size": "small", "color": "accent",
             "bold": True, "align": "center"},
        ]
    s += [
        {"kind": "text", "at": [0.9, 8.9, 15], "text": "Same rows, same bytes, same hashes in every store. Export from one, verify in another.",
         "size": "caption", "color": "muted"},
        {"kind": "rect", "id": "anc", "at": [18.0, 1.6, 5.6, 3.0], "fill": RED_SOFT, "stroke": RED, "stroke_width": 2.5,
         "radius": 8, "text": "Anchor", "subtext": "the head, copied off the machine on a schedule", "size": "heading", "color": RED},
        {"kind": "line", "from": [16.0, 3.4], "to": [18.0, 3.4], "color": RED, "dashed": True},
        {"kind": "rect", "id": "ver", "at": [18.0, 6.2, 5.6, 2.6], "fill": "soft", "radius": 8,
         "text": "verify --against", "subtext": "catches a rewritten or truncated log", "size": "body", "color": "title"},
        {"kind": "line", "from": "anc", "to": "ver"},
        {"kind": "text", "at": [0.4, 10.6, 23.2], "size": "body", "color": "title",
         "text": "Anyone who controls the store can rebuild a perfect chain. They can't rebuild the copy that left the machine."},
    ]
    return {"title": "One chain, any store, checked against a copy it can't touch",
            "subtitle": "The hashing lives in the library, so the store is a detail. The anchor is what proves history wasn't rewritten.",
            "component": {"type": "canvas", "shapes": s}}


deck = {"title": "mcp-audit-chain", "theme": "enterprise", "size": "1920x1080",
        "pages": [chain_page(), gate_page(), stores_page()]}
out = pathlib.Path(__file__).with_suffix(".json")
out.write_text(json.dumps(deck, indent=2) + "\n")
print("wrote", out)
