"""Builds docs/architecture.json, the slate deck for mcp-audit-chain: one system at three altitudes.

Run: python3 docs/architecture.py && slate render docs/architecture.json -o docs/architecture
The hashes are real: rows 3-8 of a chain written by Auditor.run() into memoryStore(), and the
error is what verifyRows() returns after row 7 is edited. Row fields follow AuditRow in src/chain.ts.
"""
import json
import pathlib

def T(at, text, **kw): return {"kind": "text", "at": at, "text": text, **kw}
def L(at, text, **kw): return T(at, text, style="label", **kw)

functional = {
 "view": "functional",
 "title": "mcp-audit-chain keeps a record of what an AI agent *did*.",
 "subtitle": "A library for MCP servers, the programs that give an AI agent tools such as email. It writes each tool call to a log **before** the tool runs, and a check shows whether anyone changed the log later.",
 "why": "Once an agent can send email or move money, you want to check later **what it did and who asked**, and know the record wasn't changed.",
 "component": {"type": "canvas", "grid": "px", "shapes": [
   {"kind": "glyph", "id": "agent", "at": [94, 120], "name": "agent", "size": 112, "label": "An agent", "sublabel": "asks: send_email"},
   {"kind": "glyph", "id": "server", "at": [424, 120], "name": "server", "size": 116, "label": "Your MCP server", "sublabel": "reaches mail, money, a house"},
   {"kind": "rect", "id": "gate", "at": [684, 52, 300, 136], "radius": "pill", "fill": "surface", "stroke": "accent", "stroke_width": 5,
    "glow": True, "text": "Write it down first", "subtext": "a \"call\" row", "size": 28},
   L([688, 12], "01 · record before"),
   {"kind": "glyph", "id": "tool", "at": [1240, 120], "name": "envelope", "size": 128, "label": "The tool runs", "sublabel": "the email goes out"},
   {"kind": "rect", "id": "result", "at": [1449, 68, 250, 104], "radius": "pill", "fill": "surface", "stroke": "accent", "stroke_width": 4,
    "text": "Write how it went", "subtext": "a \"result\" row", "size": 22},
   {"kind": "line", "from": "agent", "to": "server"},
   {"kind": "line", "from": "server", "to": "gate"},
   {"kind": "line", "from": "gate", "to": "tool", "color": "accent", "text": "written"},
   {"kind": "line", "from": "tool", "to": "result"},
   {"kind": "line", "from": [904, 188], "to": [968, 292], "color": "danger", "dash": "8 8"},
   {"kind": "glyph", "id": "refused", "at": [1000, 314], "name": "cross", "size": 46, "color": "danger", "fill": "none", "glow": "danger"},
   L([1040, 284], "02 · no record, no call", color="danger"),
   T([1040, 312, 520], "**Can't write the row?** The call is refused, and `send_email` doesn't run.", size=19, color="muted"),
   L([0, 404], "03 · the ledger · each row sealed to the last"),
   {"kind": "chain", "id": "ledger", "at": [-166, 512], "links": 11, "size": 62,
    "labels": ["", "call", "result", "call", "result", "call", "result", "denied", "call", "result", "next"], "ghost": [10]},
   {"kind": "line", "from": "gate", "to": "ledger.5", "color": "accent", "dash": "3 9"},
   {"kind": "line", "from": "result", "to": "ledger.9", "color": "accent", "dash": "3 9"},
   L([0, 624], "04 · check it any time"),
   T([0, 652, 830], "Change, delete or reorder a row later, and the check names it:\n`row 7: row content does not match its hash`", size=19, color="muted"),
   {"kind": "glyph", "at": [946, 672], "name": "anchor", "size": 80, "color": "accent", "fill": "none"},
   L([1012, 624], "05 · anchor it elsewhere"),
   T([1012, 652, 716], "Keep a copy of the latest link where this machine can't write, and the check also catches a history rewritten after that copy.", size=19, color="muted"),
 ]}}

stores = [("Postgres", "postgresStore(pool)", "advisory lock · triggers refuse edits · many hosts"),
          ("SQLite", "sqliteStore(path)", "BEGIN IMMEDIATE · triggers · one host"),
          ("JSONL file", "fileStore(path)", "a lock file · the chain shows edits · one host"),
          ("Memory", "memoryStore()", "for tests · one process")]
store_shapes = []
for i, (n, f, d) in enumerate(stores):
    y = 88 + 88 * i
    store_shapes += [
        {"kind": "rect", "at": [1234, y, 494, 76], "fill": "surface", "radius": 14},
        {"kind": "rect", "at": [1234, y, 7, 76], "fill": "metal", "radius": 3},
        T([1262, y + 10, 200], f"**{n}**", size=22, color="ink"),
        T([1440, y + 14, 272], f, font="mono", size=15, color="accent", align="right"),
        T([1262, y + 44, 450], d, font="mono", size=14, color="dim"),
    ]
verbs = [("verify", "intact, or a list of problems"), ("head", "last id, hash, count"), ("tail -n 5", "the newest rows"),
         ("export", "a copy that verifies anywhere"), ("sql", "the Postgres migration")]
verb_shapes = []
for i, (v, d) in enumerate(verbs):
    x = 252 * i
    verb_shapes += [T([x, 528, 240], f"*$* **{v}**", font="mono", size=21, color="dim"),
                    T([x, 562, 236], d, size=16, color="muted")]
methods = [("run()", "writes **call** → runs the tool → writes **result**, with outcome, duration and size"),
           ("deny()", "one **denied** row: an unknown tool, a missing scope, a rate limit"),
           ("summarizeArgs()", "keeps what was asked; redacts `token`, `password`, `api_key`")]
method_shapes = []
for i, (m, d) in enumerate(methods):
    y = 122 + 92 * i
    method_shapes += [T([644, y, 450], m, font="mono", size=22, color="accent"),
                      T([644, y + 32, 450], d, size=17, color="muted")]

hybrid = {
 "view": "hybrid",
 "title": "How mcp-audit-chain *fits into* an MCP server.",
 "subtitle": "`auditTools` wraps the server's tools, the `Auditor` writes the rows, and a store keeps them: Postgres, SQLite, a file or memory.",
 "why": "You can change the store without changing your server. The stores write the same rows with the same hashes, so a log exported from one **checks in another**.",
 "component": {"type": "canvas", "grid": "px", "shapes": [
   {"kind": "rect", "at": [0, 0, 470, 440], "fill": "surface", "radius": 22},
   T([36, 26], "new McpServer(...)", font="mono", size=17, color="dim"),
   T([36, 52, 400], "**Your MCP server**", size=26, color="ink"),
   {"kind": "rect", "at": [28, 118, 414, 236], "fill": "none", "stroke": "accent", "stroke_width": 3, "dashed": True, "radius": 16},
   T([46, 128, 380], "auditTools(server, auditor)", font="mono", size=17, color="accent"),
   *[T([52, 172 + 42 * i, 380], f"*●*  **{n}**  {s}", font="mono", size=19, color="dim")
     for i, (n, s) in enumerate([("echo", "read"), ("read_calendar", "read"), ("send_email", "write"), ("…tools added later", "")])],
   T([36, 372, 400], "caller: **\"claude · ada\"**\nwho asked, written on each row", font="mono", size=16, color="dim"),
   {"kind": "line", "from": [470, 220], "to": [596, 220], "color": "accent", "text": "each call"},
   {"kind": "rect", "at": [604, 0, 520, 440], "fill": "surface", "stroke": "accent", "stroke_width": 4, "glow": True, "radius": 40},
   T([644, 26], "new Auditor({ store })", font="mono", size=17, color="dim"),
   T([644, 52, 450], "**The auditor**", size=26, color="ink"),
   *method_shapes,
   T([644, 400, 460], "!!AuditUnavailableError!! → the call is refused", font="mono", size=15, color="dim"),
   {"kind": "line", "from": [1124, 220], "to": [1226, 220], "color": "accent", "text": "append(row)"},
   T([1234, 0], "implements ChainStore", font="mono", size=17, color="dim"),
   T([1234, 26, 494], "**Pick a store. The rows and hashes match.**", size=24, color="ink"),
   *store_shapes,
   {"kind": "chain", "at": [1484, 444], "links": 2, "size": 34, "vertical": True},
   {"kind": "glyph", "at": [1484, 652], "name": "anchor", "size": 60, "color": "accent", "fill": "none"},
   T([1090, 604, 340], "`anchor(store, gitAnchor(repo))`\nthe head, copied off this machine", size=16, color="muted", align="right"),
   L([0, 486], "the CLI · `npx mcp-audit-chain`"),
   *verb_shapes,
 ]}}

def row(rid, ts, cid, phase, tool, args, prev, rh, hl=False):
    lines = [("v", "1"), ("id", rid), ("ts", f'"{ts}"'), ("call_id", f'"{cid}"'), ("phase", f'"{phase}"'),
             ("caller", '"claude · ada"'), ("tool", f'"{tool}"'), ("scope", '"write"'), ("args", args)]
    body = "\n".join(f"{k} **{v}**" for k, v in lines)
    body += f"\nprev_hash *{prev}*\nrow_hash " + (f"*{rh}*" if hl else f"**{rh}**")
    return body

technical = {
 "view": "technical",
 "title": "How the log shows edits: rows are *chained by hash*.",
 "subtitle": "What a row holds, how its hash is computed, how a row is appended under a lock, and which changes the check catches.",
 "why": "Anyone with a copy can check the log with **SHA-256 and canonical JSON**, without keys or a server. It shows changes; it doesn't prevent them.",
 "note": "Real rows from Auditor.run(); hashes cut to 8 hex digits.",
 "component": {"type": "canvas", "grid": "px", "shapes": [
   {"kind": "rect", "at": [0, 0, 560, 400], "fill": "surface", "stroke": "metal", "stroke_width": 12, "radius": 60},
   {"kind": "rect", "at": [664, 0, 560, 400], "fill": "surface", "stroke": "metal", "stroke_width": 12, "radius": 60},
   {"kind": "rect", "at": [500, 168, 196, 64], "radius": "pill", "fill": "none", "stroke": "metal", "stroke_width": 11},
   T([60, 36, 470], row("6", "2026-12-14T18:02:10Z", "c-41a…", "result", "create_card", '{ title: "…" }', "c4a0e436…", "0beace86…"),
     font="mono", size=17, color="dim", leading=1.55),
   T([724, 36, 470], row("7", "2026-12-14T18:02:11Z", "c-9f2…", "call", "send_email", '{ to: "…", subject: "…" }', "0beace86…", "138213e7…", True),
     font="mono", size=17, color="dim", leading=1.55),
   {"kind": "line", "from": [262, 312], "to": [716, 286], "via": [[430, 316], [600, 288]], "curve": True, "color": "accent"},
   T([360, 424, 520], "row 6's row_hash becomes row 7's prev_hash", font="mono", size=16, color="accent", align="center"),
   L([0, 490], "the seal"),
   T([0, 520, 1240], "row_hash = sha256( prev_hash + *JCS*(row − prev_hash − row_hash) )", font="mono", size=29, color="ink"),
   T([0, 572, 1200], "JCS is RFC 8785 canonical JSON, so a checker in another language gets the same bytes. The first row links to 64 zeros. Absent fields are left out rather than set to null.", size=18, color="muted"),
   L([1304, 0], "append, under one lock"),
   T([1304, 32, 440], "*1* **lock**\n*2* **read the head**\n*3* **id = head.id + 1**\n*4* **prev_hash = head.row_hash**\n*5* **insert, unlock**",
     font="mono", size=18, color="dim", leading=1.7),
   T([1304, 216, 440], "pg advisory lock · BEGIN IMMEDIATE · a lock file", font="mono", size=14, color="dim"),
   T([1304, 248, 430], "The id is drawn under the lock. Drawing it outside forked the chain in 0.1.", size=17, color="muted"),
   L([1304, 340], "what verify catches", color="danger"),
   T([1304, 372, 450], "**edited row** → !!content ≠ hash!!\n**deleted, moved** → !!chain broken!!\n**end cut off** → !!anchored row missing!!\n**chain recomputed** → !!anchor ≠ row!!",
     font="mono", size=16, color="dim", leading=1.65),
   T([1304, 494, 440], "It shows changes. It doesn't prevent them, and it doesn't sign rows. The last two need an anchor.", size=17, color="muted"),
 ]}}

deck = {"title": "mcp-audit-chain", "theme": "noir", "pages": [functional, hybrid, technical]}
out = pathlib.Path(__file__).with_suffix(".json")
out.write_text(json.dumps(deck, indent=1, ensure_ascii=False) + "\n")
print("wrote", out)
