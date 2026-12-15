"""audit_tools(): audit every tool of an MCP server from the official Python SDK."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable, Optional, Union

from .auditor import Auditor, summarize_args


@dataclass
class ToolCallContext:
    """What audit_tools knows about a call when it builds the row."""

    tool: str
    args: Mapping[str, Any]
    context: Any
    """The SDK's Context for the request (request_context, session, headers...), or None."""


_WRAPPED = "_mcp_audit_chain_wrapped"


def _error_message(err: BaseException) -> str:
    """The tool's own message. The SDK wraps a tool's exception as
    'Error executing tool <name>: <message>', with the original as __cause__."""
    if err.__cause__ is not None and str(err).startswith("Error executing tool "):
        return str(err.__cause__)
    return str(err)


def audit_tools(server: Any, auditor: Auditor, *,
                caller: Union[str, Callable[[ToolCallContext], str]],
                info: Optional[Callable[[ToolCallContext], Mapping[str, Any]]] = None,
                summarize: Optional[Mapping[str, Any]] = None) -> None:
    """Audits every tool of an ``MCPServer`` (mcp 2.x) or ``FastMCP`` (mcp 1.x), the
    ones registered already and the ones registered later. Each call is recorded
    before its handler runs; if that record can't be written the handler never
    runs and the client gets an error result, ``<tool> refused: audit log unavailable``.

    - ``caller``: who asked, a fixed string or worked out per call.
    - ``info``: more columns per call: scope, client_id, user_id, token_id, ip, user_agent.
    - ``summarize``: keyword arguments for summarize_args (tools, max_string, max_json, secret_keys).

    A call to an unknown tool is not recorded (as in the Node package): log it with
    ``auditor.deny()`` if you need it. Unlike the Node SDK, the Python SDK checks
    arguments inside the tool, so a call with invalid arguments is recorded, with an
    error result.
    """
    manager = getattr(server, "_tool_manager", None)
    original = getattr(manager, "call_tool", None)
    if manager is None or not callable(original) or not callable(getattr(manager, "get_tool", None)):
        raise TypeError("audit_tools: expected an MCPServer or FastMCP server from the mcp package")
    if getattr(manager, _WRAPPED, False):
        return
    summarize_opts = dict(summarize or {})

    async def call_tool(name: str, arguments: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if manager.get_tool(name) is None:
            return await original(name, arguments, *args, **kwargs)
        context = args[0] if args else kwargs.get("context")
        ctx = ToolCallContext(tool=name, args=arguments or {}, context=context)
        row: dict[str, Any] = dict(info(ctx)) if info else {}
        row["tool"] = name
        row["caller"] = caller(ctx) if callable(caller) else caller
        row["args"] = summarize_args(name, arguments or {}, **summarize_opts)
        return await auditor.run(row, lambda: original(name, arguments, *args, **kwargs), error_message=_error_message)

    manager.call_tool = call_tool
    setattr(manager, _WRAPPED, True)
