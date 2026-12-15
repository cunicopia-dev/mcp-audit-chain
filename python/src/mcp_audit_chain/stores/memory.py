from __future__ import annotations

import copy
import threading
from collections.abc import Iterator, Mapping
from typing import Any, Optional

from .._json import iso_now
from ..chain import Ack, ChainedRow, ChainHead, chain_row, check_ack
from ..store import StoreBase


class MemoryStore(StoreBase):
    """A chained store in a list. For tests, and to verify rows exported from
    another store: ``verify(MemoryStore(rows))``.

    ``data`` and ``ack_data`` are the rows themselves; tests may change them to simulate tampering.
    """

    kind = "memory"

    def __init__(self, rows: Optional[list[ChainedRow]] = None, acks: Optional[list[Ack]] = None):
        self.data: list[ChainedRow] = rows if rows is not None else []
        self.ack_data: list[Ack] = acks if acks is not None else []
        self._lock = threading.Lock()

    def append(self, row: Mapping[str, Any]) -> ChainedRow:
        with self._lock:
            prev = self.data[-1] if self.data else None
            r = chain_row(row, prev, (prev["id"] if prev else 0) + 1)
            self.data.append(r)
            return copy.deepcopy(r)

    def rows(self) -> Iterator[ChainedRow]:
        for r in list(self.data):
            yield copy.deepcopy(r)

    def tail(self, n: int) -> list[ChainedRow]:
        return copy.deepcopy(self.data[-n:]) if n > 0 else []

    def head(self) -> Optional[ChainHead]:
        if not self.data:
            return None
        last = self.data[-1]
        return {"id": last["id"], "ts": last["ts"], "row_hash": last["row_hash"], "rows": len(self.data)}

    def acks(self) -> list[Ack]:
        return copy.deepcopy(self.ack_data)

    def ack(self, row_id: int, links_to_id: int, reason: str) -> None:
        with self._lock:
            if any(a["row_id"] == row_id for a in self.ack_data):
                raise ValueError("ack: this row is already acknowledged")
            check_ack(next((r for r in self.data if r["id"] == row_id), None),
                      next((r for r in self.data if r["id"] == links_to_id), None))
            self.ack_data.append({"row_id": row_id, "links_to_id": links_to_id, "reason": reason, "acked_at": iso_now()})

    def close(self) -> None:
        pass


def memory_store(rows: Optional[list[ChainedRow]] = None, acks: Optional[list[Ack]] = None) -> MemoryStore:
    return MemoryStore(rows, acks)
