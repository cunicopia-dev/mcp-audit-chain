"""Cross-language fixture: the twin of test/fixtures/write-rich.js."""
import asyncio
import sys

from mcp_audit_chain import Auditor, open_store, summarize_args


def fail(err, row):
    raise err


async def main(url: str, n: int, tag: str) -> None:
    store = open_store(url)
    auditor = Auditor(store, on_write_error=fail)
    try:
        for i in range(n):
            args = {
                "i": i, "text": f"Ünïcödé ✓ \U0001F600 {tag} {i}", "f": i / 7, "big": 1e21 * (i + 1), "small": (i + 1) * 1e-7,
                "list": [True, None, i, 2.5], "nested": {"z": i, "a": "é", "\U0001F600": 1, "B": []}, "long": "x" * 250,
                "api_key": "sk-secret",
            }
            info = {"caller": f"python · {tag}", "tool": f"tool_{i % 3}", "scope": "write" if i % 2 else "read",
                    "args": summarize_args("t", args), "client_id": "client", "user_agent": "ua/1.0 " + "é" * 320}
            if i % 7 == 6:
                await auditor.deny(info, "insufficient_scope")
            elif i % 5 == 4:
                def boom(i=i):
                    raise RuntimeError(f'boom "{i}"\n' + "é" * 600)
                try:
                    await auditor.run(info, boom)
                except RuntimeError:
                    pass
            else:
                await auditor.run(info, lambda i=i: {"content": [{"type": "text", "text": f"ok {i}"}]})
    finally:
        store.close()


asyncio.run(main(sys.argv[1], int(sys.argv[2]), sys.argv[3]))
