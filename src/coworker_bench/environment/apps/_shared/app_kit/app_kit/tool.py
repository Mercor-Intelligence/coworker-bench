"""Write a tool as "return the answer, or raise `Refusal`"; the kit builds the result envelope.

A call that took effect answers `{"ok": true, "data": {...}, "error": null}` as structured content, with `render(answer)` or the JSON of `data` as text. A refusal answers `{"ok": false, "data": null, "error": {...}}` with `isError` set and the text `Error (<code>): <message>`. The world and the grader read the envelope through `world_contract.envelope.outcome`. A tool that shows an image returns `Picture`.
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
from base64 import b64encode
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastmcp.tools.tool import ToolResult
from mcp.types import ImageContent, TextContent
from pydantic import BaseModel
from world_contract.envelope import ERROR_CODES, Envelope, ErrorCode
from world_contract.ids import InvalidId

from . import run_one_at_a_time

if TYPE_CHECKING:
    from fastmcp import FastMCP

__all__ = ["Picture", "Refusal", "clean_message", "envelope_schema", "kit_tool", "refusal_result", "register"]

_log = logging.getLogger(__name__)


class Refusal(Exception):
    """The call cannot take effect. `message` is one sentence for the agent."""

    def __init__(self, code: ErrorCode, message: str, *, field: str | None = None) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown error code {code!r}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


@dataclass(frozen=True)
class Picture[M: BaseModel]:
    """The answer of a tool that shows an image: `data` for the envelope, and the image itself."""

    data: M
    image: bytes
    mime_type: str


def _error_envelope(code: ErrorCode, message: str, field: str | None) -> Envelope:
    error: dict[str, Any] = {"code": code, "message": message}
    if field is not None:
        error["field"] = field
    return {"ok": False, "data": None, "error": error}  # type: ignore[typeddict-item]


def clean_message(message: str) -> str:
    """`message` without pydantic's "Value error, " lead-in."""
    return message.removeprefix("Value error, ")


def refusal_result(code: ErrorCode, message: str, field: str | None = None) -> ToolResult:
    """The result of a call that did not take effect."""
    return ToolResult(
        content=[TextContent(type="text", text=f"Error ({code}): {message}")],
        structured_content=_error_envelope(code, message, field),
        is_error=True,
    )


def envelope_schema(data: type[BaseModel]) -> dict[str, Any]:
    """The output schema of a tool whose answer is `data`: the envelope around it."""
    inner = data.model_json_schema()
    defs = inner.pop("$defs", {})
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "ok": {"type": "boolean"},
            "data": {"anyOf": [inner, {"type": "null"}]},
            "error": {
                "anyOf": [
                    {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string", "enum": sorted(ERROR_CODES)},
                            "message": {"type": "string"},
                            "field": {"type": "string"},
                        },
                        "required": ["code", "message"],
                    },
                    {"type": "null"},
                ],
            },
        },
        "required": ["ok", "data", "error"],
    }
    if defs:
        schema["$defs"] = defs
    return schema


@dataclass(frozen=True)
class _Spec:
    data: type[BaseModel]


def kit_tool(
    *,
    data: type[BaseModel],
    render: Callable[[Any], str] | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Make a function that returns `data` (or raises `Refusal`) into a tool that answers an envelope.

    A synchronous body runs one call at a time (`app_kit.run_one_at_a_time`). An async body is
    awaited as it is. A body may return `Picture(data, ...)` to show an image with its answer.
    """

    def failed(exc: Exception) -> ToolResult:
        if isinstance(exc, Refusal):
            return refusal_result(exc.code, exc.message, exc.field)
        if isinstance(exc, InvalidId):
            return refusal_result("invalid_input", exc.message, exc.field)
        # A bad argument is refused before the body runs, so a pydantic error raised inside the
        # body is the tool's own bug. The message never carries a traceback or a path: only the exception's type.
        _log.error("tool failed", exc_info=exc)
        return refusal_result("internal", f"The tool failed ({type(exc).__name__}).")

    def answered(answer: Any) -> ToolResult:
        picture = answer if isinstance(answer, Picture) else None
        if picture is not None:
            answer = picture.data
        if not isinstance(answer, data):
            _log.error("tool answered %s, not %s", type(answer).__name__, data.__name__)
            return refusal_result("internal", "The tool gave an answer in the wrong shape.")
        envelope: Envelope = {"ok": True, "data": answer.model_dump(mode="json", by_alias=True), "error": None}
        # The text is made from the answer itself, not from its dump, so an answer that does not
        # read back through its own model still renders.
        text = render(answer) if render else json.dumps(envelope["data"], ensure_ascii=False)
        content: list[Any] = [TextContent(type="text", text=text)]
        if picture is not None:
            content.append(
                ImageContent(type="image", data=b64encode(picture.image).decode("ascii"), mimeType=picture.mime_type)
            )
        return ToolResult(content=content, structured_content=envelope, is_error=False)

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> ToolResult:
            try:
                if inspect.iscoroutinefunction(fn):
                    answer = await fn(*args, **kwargs)
                else:
                    answer = await run_one_at_a_time(fn, *args, **kwargs)
                return answered(answer)
            except Exception as exc:
                return failed(exc)

        wrapper.__kit_tool__ = _Spec(data)  # type: ignore[attr-defined]
        return wrapper

    return decorate


def register(mcp: FastMCP, fn: Callable[..., Any]) -> None:
    """Add a `kit_tool` to `mcp`, with the schema it answers by, and the kit's validation middleware (once)."""
    from .envelope_validation import EnvelopeValidationMiddleware

    spec: _Spec | None = getattr(fn, "__kit_tool__", None)
    if spec is None:
        raise TypeError(f"{getattr(fn, '__qualname__', fn)!r} is not a kit_tool")
    mcp.tool(fn, output_schema=envelope_schema(spec.data))
    if not any(isinstance(m, EnvelopeValidationMiddleware) for m in mcp.middleware):
        mcp.add_middleware(EnvelopeValidationMiddleware())
