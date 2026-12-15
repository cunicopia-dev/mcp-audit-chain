from __future__ import annotations

import os
import random
import threading
import time
from collections.abc import Iterator, Mapping
from typing import Any, Optional

from .._json import iso_now, parse_json, to_json
from ..chain import Ack, ChainedRow, ChainHead, chain_row, check_ack
from ..store import StoreBase


class FileStore(StoreBase):
    """Append-only JSON Lines: one row per line, in ``path``, and acknowledged forks
    in ``path + '.acks.jsonl'``. Writers take ``path + '.lock'`` (created exclusively,
    holding the writer's pid), the same protocol as the Node package, so processes
    in either language can share one file. No dependencies.

    Nothing stops a user with write access from editing the file: the chain shows
    that it happened, and anchors show a rewrite of the whole file.
    """

    kind = "file"

    def __init__(self, path: str, *, lock_timeout_ms: int = 10_000, fsync: bool = True):
        self.path = str(path)
        self._lock_path = f"{self.path}.lock"
        self._ack_path = f"{self.path}.acks.jsonl"
        self._timeout = lock_timeout_ms / 1000
        self._fsync = fsync
        self._local = threading.Lock()

    # --- the lock file ---

    def _stale_lock(self) -> bool:
        """A lock whose process is gone (same host), or an empty lock left by a crash."""
        try:
            with open(self._lock_path, encoding="utf-8") as f:
                text = f.read()
            if not text:
                return time.time() - os.stat(self._lock_path).st_mtime > self._timeout
            try:
                pid = int(text)
            except ValueError:
                return False
            if pid <= 0 or os.name == "nt":  # os.kill(pid, 0) is not a probe on Windows
                return False
            try:
                os.kill(pid, 0)
                return False
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
        except OSError:
            return False

    def _acquire(self) -> None:
        deadline = time.monotonic() + self._timeout
        wait = 0.002
        while True:
            try:
                fd = os.open(self._lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            except FileExistsError:
                if self._stale_lock():
                    try:
                        os.unlink(self._lock_path)
                    except FileNotFoundError:
                        pass
                    continue
                if time.monotonic() > deadline:
                    raise TimeoutError(f"could not lock {self.path}: {self._lock_path} is held") from None
                time.sleep(wait + random.random() * wait)
                wait = min(wait * 2, 0.05)
                continue
            try:
                os.write(fd, str(os.getpid()).encode())
            finally:
                os.close(fd)
            return

    def _release(self) -> None:
        try:
            os.unlink(self._lock_path)
        except FileNotFoundError:
            pass

    # --- reading ---

    def _last_line(self) -> Optional[str]:
        """The last complete line, read backwards from the end."""
        try:
            f = open(self.path, "rb")
        except FileNotFoundError:
            return None
        with f:
            size = f.seek(0, os.SEEK_END)
            if size == 0:
                return None
            f.seek(size - 1)
            if f.read(1) != b"\n":
                raise ValueError(f"{self.path} ends with a partial line (a crash mid-write?). Inspect it before appending.")
            pos = size - 1
            chunks: list[bytes] = []
            while pos > 0:
                n = min(65536, pos)
                f.seek(pos - n)
                buf = f.read(n)
                pos -= n
                nl = buf.rfind(b"\n")
                if nl >= 0:
                    chunks.insert(0, buf[nl + 1:])
                    break
                chunks.insert(0, buf)
            return b"".join(chunks).decode("utf-8")

    def _lines(self, file: str) -> Iterator[tuple[int, str]]:
        try:
            f = open(file, encoding="utf-8", newline="")
        except FileNotFoundError:
            return
        with f:
            for n, line in enumerate(f, 1):
                line = line.rstrip("\r\n")
                if line.strip():
                    yield n, line

    def rows(self) -> Iterator[ChainedRow]:
        for n, line in self._lines(self.path):
            try:
                row = parse_json(line)
            except ValueError:
                raise ValueError(f"{self.path}:{n} is not valid JSON") from None
            yield row

    def _append_line(self, file: str, line: str) -> None:
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            data = line.encode("utf-8")
            while data:
                data = data[os.write(fd, data):]
            if self._fsync:
                os.fsync(fd)
        finally:
            os.close(fd)

    # --- the store ---

    def append(self, row: Mapping[str, Any]) -> ChainedRow:
        with self._local:
            self._acquire()
            try:
                last = self._last_line()
                prev = parse_json(last) if last else None
                r = chain_row(row, prev, (prev["id"] if prev else 0) + 1)
                self._append_line(self.path, to_json(r) + "\n")
                return r
            finally:
                self._release()

    def tail(self, n: int) -> list[ChainedRow]:
        out: list[ChainedRow] = []
        if n <= 0:
            return out
        for r in self.rows():
            out.append(r)
            if len(out) > n:
                out.pop(0)
        return out

    def head(self) -> Optional[ChainHead]:
        last, count = None, 0
        for r in self.rows():
            last, count = r, count + 1
        return {"id": last["id"], "ts": last["ts"], "row_hash": last["row_hash"], "rows": count} if last else None

    def acks(self) -> list[Ack]:
        return [parse_json(line) for _, line in self._lines(self._ack_path)]

    def ack(self, row_id: int, links_to_id: int, reason: str) -> None:
        with self._local:
            self._acquire()
            try:
                for _, line in self._lines(self._ack_path):
                    if parse_json(line).get("row_id") == row_id:
                        raise ValueError("ack: this row is already acknowledged")
                row = target = None
                for r in self.rows():
                    if r["id"] == row_id:
                        row = r
                    if r["id"] == links_to_id:
                        target = r
                check_ack(row, target)
                self._append_line(self._ack_path, to_json(
                    {"row_id": row_id, "links_to_id": links_to_id, "reason": reason, "acked_at": iso_now()}) + "\n")
            finally:
                self._release()

    def close(self) -> None:
        pass


def file_store(path: str, *, lock_timeout_ms: int = 10_000, fsync: bool = True) -> FileStore:
    return FileStore(path, lock_timeout_ms=lock_timeout_ms, fsync=fsync)
