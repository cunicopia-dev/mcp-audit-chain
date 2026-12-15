"""Record each call before it runs, and its result after. No record, no call."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import re
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Optional, TypeVar, Union

from ._json import js_len, js_slice, roundtrip, to_json
from .chain import AuditRow
from .store import ChainStore

T = TypeVar("T")

CallInfo = Mapping[str, Any]
"""What one call is about: caller, tool, and optionally client_id, user_id, token_id, scope, args, ip, user_agent."""

AuditSink = Callable[[AuditRow], Any]
"""Somewhere rows go: a function (sync or async) that raises when a row cannot be stored."""


class AuditUnavailableError(Exception):
    """Raised when the 'call' row cannot be written. The tool has not run."""

    def __init__(self, tool: str, cause: BaseException):
        super().__init__(f"{tool} refused: audit log unavailable")
        self.tool = tool
        self.__cause__ = cause


def store_sink(store: ChainStore) -> AuditSink:
    """A sink that appends to a chained store."""
    return lambda row: store.append(row)


class MemorySink:
    """A sink that keeps rows in a list, unchained. For unit tests; use MemoryStore for a chain."""

    def __init__(self, rows: Optional[list[AuditRow]] = None):
        self.rows: list[AuditRow] = rows if rows is not None else []

    def __call__(self, row: AuditRow) -> None:
        self.rows.append(copy.deepcopy(row))


def memory_sink(rows: Optional[list[AuditRow]] = None) -> MemorySink:
    return MemorySink(rows)


def _default_measure(result: Any) -> int:
    """How big a result was: the length of its JSON, as the Node package counts it."""
    if result is None:
        return 0
    try:
        return js_len(to_json(roundtrip(result)))
    except Exception:
        return 0


def _get(obj: Any, *names: str) -> Any:
    for n in names:
        if isinstance(obj, Mapping):
            if n in obj:
                return obj[n]
        elif hasattr(obj, n):
            return getattr(obj, n)
    return None


def _default_is_error(result: Any) -> Optional[str]:
    """MCP CallToolResult convention: isError plus the first text block as the message."""
    if result is None or not _get(result, "isError", "is_error"):
        return None
    content = _get(result, "content")
    text = _get(content[0], "text") if isinstance(content, (list, tuple)) and content else None
    return str(text if text is not None else "error")


def _default_on_write_error(err: BaseException, row: AuditRow) -> None:
    print(f"[mcp-audit] could not record {row.get('phase')} for {row.get('tool')}: {err!r}", file=sys.stderr)


def _ms_since(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


class Auditor:
    """Writes the 'call' row, runs the tool, writes the 'result' row.

    ``run()`` is async and runs a sync or async tool; ``run_sync()`` is for code
    without an event loop. Store writes from ``run()`` happen in a worker thread.
    """

    def __init__(self, store: Optional[ChainStore] = None, *, sink: Optional[AuditSink] = None,
                 on_write_error: Optional[Callable[[BaseException, AuditRow], None]] = None,
                 measure: Optional[Callable[[Any], int]] = None,
                 is_error: Optional[Callable[[Any], Optional[str]]] = None):
        resolved = sink if sink is not None else (store_sink(store) if store is not None else None)
        if resolved is None:
            raise TypeError("Auditor needs a store or a sink")
        self._sink: AuditSink = resolved
        self._on_write_error = on_write_error or _default_on_write_error
        self._measure = measure or _default_measure
        self._is_error = is_error or _default_is_error

    # --- writing ---

    async def _write_async(self, row: AuditRow) -> None:
        if inspect.iscoroutinefunction(self._sink) or inspect.iscoroutinefunction(getattr(self._sink, "__call__", None)):
            await self._sink(row)
            return
        out = await asyncio.to_thread(self._sink, row)
        if inspect.isawaitable(out):
            await out

    def _write_sync(self, row: AuditRow) -> None:
        out = self._sink(row)
        if inspect.isawaitable(out):
            close = getattr(out, "close", None)
            if close:
                close()
            raise TypeError("this sink is async: use Auditor.run(), not run_sync()")

    async def _try_write_async(self, row: AuditRow) -> None:
        try:
            await self._write_async(row)
        except Exception as err:
            self._on_write_error(err, row)

    def _try_write_sync(self, row: AuditRow) -> None:
        try:
            self._write_sync(row)
        except Exception as err:
            self._on_write_error(err, row)

    # --- rows ---

    @staticmethod
    def _base(info: CallInfo) -> dict[str, Any]:
        return {**info, "call_id": str(uuid.uuid4())}

    def _result_row(self, base: dict[str, Any], result: Any, started: float) -> AuditRow:
        error = self._is_error(result)
        row: dict[str, Any] = {**base, "phase": "result", "outcome": "error" if error else "ok",
                               "duration_ms": _ms_since(started), "result_bytes": self._measure(result)}
        if error:
            row["error"] = error
        return row  # type: ignore[return-value]

    @staticmethod
    def _error_row(base: dict[str, Any], message: str, started: float) -> AuditRow:
        return {**base, "phase": "result", "outcome": "error", "error": message,  # type: ignore[return-value]
                "duration_ms": _ms_since(started), "result_bytes": 0}

    # --- public API ---

    async def run(self, info: CallInfo, fn: Callable[[], Union[T, Awaitable[T]]], *,
                  error_message: Optional[Callable[[BaseException], str]] = None) -> T:
        """Records the call, runs ``fn`` (sync or async), records the result and returns it.

        If the call cannot be recorded, raises AuditUnavailableError and ``fn`` never runs.
        If ``fn`` raises, the error is recorded and re-raised.
        """
        base = self._base(info)
        try:
            await self._write_async({**base, "phase": "call"})  # type: ignore[typeddict-item]
        except Exception as err:
            raise AuditUnavailableError(str(info.get("tool")), err) from err

        started = time.monotonic()
        try:
            result = fn()
            if inspect.isawaitable(result):
                result = await result
        except Exception as err:
            await self._try_write_async(self._error_row(base, (error_message or str)(err), started))
            raise
        await self._try_write_async(self._result_row(base, result, started))
        return result  # type: ignore[return-value]

    def run_sync(self, info: CallInfo, fn: Callable[[], T], *,
                 error_message: Optional[Callable[[BaseException], str]] = None) -> T:
        """run() for synchronous code: the same rows, no event loop."""
        base = self._base(info)
        try:
            self._write_sync({**base, "phase": "call"})  # type: ignore[typeddict-item]
        except Exception as err:
            raise AuditUnavailableError(str(info.get("tool")), err) from err

        started = time.monotonic()
        try:
            result = fn()
        except Exception as err:
            self._try_write_sync(self._error_row(base, (error_message or str)(err), started))
            raise
        self._try_write_sync(self._result_row(base, result, started))
        return result

    async def deny(self, info: CallInfo, reason: str) -> None:
        """Records a refused call (unknown tool, missing scope, rate limit). Never raises."""
        await self._try_write_async({**self._base(info), "phase": "denied", "outcome": reason})  # type: ignore[typeddict-item]

    def deny_sync(self, info: CallInfo, reason: str) -> None:
        self._try_write_sync({**self._base(info), "phase": "denied", "outcome": reason})  # type: ignore[typeddict-item]


SECRET_KEY = re.compile(r"token|secret|password|passwd|authorization|cookie|bearer|api[_-]?key|credential", re.IGNORECASE)


def fingerprint(s: str) -> str:
    """A short, stable fingerprint: lets you match two calls without storing what was asked."""
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def summarize_args(tool: str, args: Optional[Mapping[str, Any]] = None, *,
                   tools: Optional[Mapping[str, Callable[[Mapping[str, Any]], Mapping[str, Any]]]] = None,
                   max_string: int = 200, max_json: int = 300,
                   secret_keys: re.Pattern[str] = SECRET_KEY) -> dict[str, Any]:
    """What goes in the args column: enough to say what was asked, never a secret.

    Secret-looking keys are redacted, long strings cut, big objects reduced to a size.
    A tool listed in ``tools`` gets exactly what its function returns. Lengths are
    counted in UTF-16 code units, as in the Node package, so both write the same summary.
    """
    args = args or {}
    custom = tools.get(tool) if tools else None
    if custom:
        return dict(custom(args))
    out: dict[str, Any] = {}
    for k, v in args.items():
        if secret_keys.search(k):
            out[k] = "[redacted]"
        elif isinstance(v, str):
            n = js_len(v)
            out[k] = f"{js_slice(v, max_string)}… ({n} chars)" if n > max_string else v
        elif v is None or isinstance(v, (bool, int, float)):
            out[k] = v
        else:
            j = to_json(roundtrip(v))
            kind = "array" if isinstance(v, (list, tuple)) else "object"
            out[k] = f"[{kind} {js_len(j)} bytes]" if js_len(j) > max_json else v
    return out
