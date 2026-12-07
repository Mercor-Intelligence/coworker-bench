"""A bad argument is a refusal in the envelope, not a raised error.

FastMCP reports a failed argument check as an exception; this middleware answers `invalid_input` (or `too_large`) with the argument's name in `field` instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from fastmcp.exceptions import ValidationError as FastMCPValidationError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from pydantic import ValidationError

from .tool import clean_message, refusal_result

if TYPE_CHECKING:
    from fastmcp.tools.tool import ToolResult
    from mcp.types import CallToolRequestParams

__all__ = ["EnvelopeValidationMiddleware"]

_TOO_LARGE = frozenset({"string_too_long", "too_long"})


class EnvelopeValidationMiddleware(Middleware):
    """Turns a validation failure of a tool call into an `invalid_input` or `too_large` refusal."""

    @override
    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        try:
            return await call_next(context)
        except FastMCPValidationError as exc:
            # fastmcp's own error is what a bad call raises, caused by pydantic's. A pydantic error
            # that arrives bare came from inside a tool body: a bug in the server, not in the call.
            cause = exc.__cause__
            if not isinstance(cause, ValidationError) or not cause.errors():
                raise
            errors = cause.errors()
            first = errors[0]
            field = ".".join(str(part) for part in first["loc"]) or None
            code = "too_large" if first["type"] in _TOO_LARGE else "invalid_input"
            parts = [
                f"{'.'.join(map(str, e['loc']))}: {clean_message(e['msg'])}" if e["loc"] else clean_message(e["msg"])
                for e in errors
            ]
            return refusal_result(code, "; ".join(parts), field)
