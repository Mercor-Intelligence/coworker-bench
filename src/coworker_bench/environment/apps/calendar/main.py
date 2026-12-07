"""Calendar MCP server: the `calendar` meta-tool (list, read, create, update, delete) and `calendar_schema`."""

import os

from app_kit.caller import CallerMiddleware, in_cast
from app_kit.tool import register
from fastmcp import FastMCP
from fastmcp.server.middleware.error_handling import ErrorHandlingMiddleware
from mcp_schema.middleware import FlattenInputSchemas

mcp = FastMCP(
    "calendar-server",
    instructions="Calendar event management using iCalendar (.ics) in a sandboxed directory. Create, read, update, delete, and list events; supports recurrence, attendees, reminders, and time zones. Calendars are shared across the workspace like a company calendar system, except one limited to its members: 'calendar' is the team calendar and each person may have their own (filter list by calendar_id to check a coworker's schedule). No external calendar APIs. Use for scheduling and meeting management. Every call answers {ok, data, error}: data when it took effect, error (code, message, field) when it did not.",
)
mcp.add_middleware(ErrorHandlingMiddleware(include_traceback=True))
mcp.add_middleware(CallerMiddleware(known=in_cast))
mcp.add_middleware(FlattenInputSchemas())

from tools._meta_tools import calendar, calendar_schema

register(mcp, calendar)
register(mcp, calendar_schema)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "http").lower()
    if transport == "http":
        port = int(os.getenv("MCP_PORT", "5000"))
        mcp.run(transport="http", host="127.0.0.1", port=port)
    else:
        mcp.run(transport="stdio")
