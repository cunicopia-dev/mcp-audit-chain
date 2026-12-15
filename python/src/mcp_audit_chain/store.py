"""Where the chain lives. Every adapter keeps the same promises as the Node package:

- append() is linearizable: it reads the head and inserts the next row under one
  lock or transaction, so concurrent appends (threads, processes, hosts sharing the
  store, and processes in either language) never fork the chain. It raises when the
  row is not durably stored.
- rows() yields every row in id order.
- ack() records an acknowledged fork, and refuses one whose link is not a real,
  earlier row with a matching hash.

Stores are synchronous and thread-safe. The Auditor's async methods run them in a
worker thread, so they never block the event loop.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import Any, Optional, Protocol, runtime_checkable

from .chain import Ack, AuditRow, ChainedRow, ChainHead, ChainProblem, ChainVerifier


@runtime_checkable
class ChainStore(Protocol):
    kind: str
    """'memory', 'file', 'sqlite' or 'postgres'."""

    def append(self, row: Mapping[str, Any]) -> ChainedRow: ...
    def rows(self) -> Iterator[ChainedRow]: ...
    def tail(self, n: int) -> list[ChainedRow]:
        """The last n rows, oldest first."""
        ...
    def head(self) -> Optional[ChainHead]: ...
    def acks(self) -> list[Ack]: ...
    def ack(self, row_id: int, links_to_id: int, reason: str) -> None: ...
    def close(self) -> None: ...


class StoreBase:
    """Context-manager support for the stores in this package."""

    def close(self) -> None:  # pragma: no cover - overridden
        pass

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def verify(store: ChainStore, *, anchors: Iterable[Mapping[str, Any]] = ()) -> list[ChainProblem]:
    """Walks a store's chain. An empty list means it is intact (and every anchor is still in it)."""
    v = ChainVerifier(acks=store.acks(), anchors=anchors)
    for row in store.rows():
        v.push(row)
    return v.finish()


def head(store: ChainStore) -> Optional[ChainHead]:
    """The last row's hash and the row count. Store it outside the store to anchor the chain."""
    return store.head()


def export_rows(store: ChainStore) -> list[ChainedRow]:
    """Every row, in id order, as a list."""
    return list(store.rows())


__all__ = ["ChainStore", "verify", "head", "export_rows", "AuditRow"]
