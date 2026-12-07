"""FastMCP middleware that lists every tool with a flat input schema.

Flattening the list about to be sent works on every fastmcp version; rewriting `tool.parameters` on `server.list_tools()` objects only sticks when fastmcp returns its stored tools. Arguments are still validated against the tool function's signature, and output schemas are left alone.
"""

from collections.abc import Sequence

from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.tool import Tool
from mcp import types as mt

from .flatten import flatten_schema


class FlattenInputSchemas(Middleware):
    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        return [
            tool.model_copy(update={"parameters": flatten_schema(tool.parameters)})
            if isinstance(tool.parameters, dict)
            else tool
            for tool in tools
        ]
