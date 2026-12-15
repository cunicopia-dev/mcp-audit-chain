from __future__ import annotations

import re

from .store import ChainStore


def open_store(url: str) -> ChainStore:
    """Opens a store from a URL, as the Node package's openStore() does:

        postgres://user:pass@host/db   (needs psycopg: pip install 'mcp-audit-chain[postgres]')
        sqlite:path/to/audit.db
        file:path/to/audit.jsonl
        memory:
    """
    if re.match(r"^postgres(ql)?://", url):
        try:
            import psycopg  # noqa: F401
        except ImportError:
            raise ImportError("a postgres:// store needs psycopg: pip install 'mcp-audit-chain[postgres]'") from None
        from .stores.postgres import PostgresStore
        return PostgresStore(url)
    if url.startswith("sqlite:"):
        from .stores.sqlite import SqliteStore
        return SqliteStore(url[len("sqlite:"):])
    if url.startswith("file:"):
        from .stores.file import FileStore
        return FileStore(url[len("file:"):])
    if url == "memory:":
        from .stores.memory import MemoryStore
        return MemoryStore()
    raise ValueError(f"unknown store: {url} (use postgres://..., sqlite:path, file:path or memory:)")
