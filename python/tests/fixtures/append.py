"""A child process for the multi-process race: append N rows to the store at URL."""
import sys
import uuid

from mcp_audit_chain import open_store

url, n, tag = sys.argv[1], int(sys.argv[2]), sys.argv[3]
store = open_store(url)
try:
    for i in range(n):
        store.append({"call_id": str(uuid.uuid4()), "phase": "call", "caller": tag, "tool": f"t{i}"})
finally:
    store.close()
