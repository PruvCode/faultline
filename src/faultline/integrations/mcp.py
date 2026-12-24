"""MCP clients: record and replay ``call_tool``.

    session = wrap_mcp(session, read_only={"search"})

Works on ``ClientSession`` and ``Client`` objects. Tools count as side effects
unless named in ``read_only``: a server's own hints are not to be trusted. A
result with ``is_error`` is a call that completed and reports a problem; it is
recorded as returned.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, TypeVar

from ..core.models import SpanKind
from ..sdk.api import call

S = TypeVar("S")


def wrap_mcp(session: S, *, read_only: Collection[str] = ()) -> S:
    from mcp.types import CallToolResult

    s: Any = session
    original = s.call_tool
    if hasattr(original, "__faultline__"):
        return session

    async def call_tool(name: str, arguments: dict[str, Any] | None = None, *args: Any, **kwargs: Any) -> Any:
        async def execute(**_: Any) -> Any:
            return await original(name, arguments, *args, **kwargs)

        options = {"side_effect": name not in read_only, "rebuild": CallToolResult.model_validate}
        return await call(SpanKind.TOOL, name, execute, _options=options, **(arguments or {}))

    call_tool.__faultline__ = True  # type: ignore[attr-defined]
    s.call_tool = call_tool
    return session
