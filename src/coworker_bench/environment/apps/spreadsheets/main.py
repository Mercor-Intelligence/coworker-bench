"""Spreadsheets (.xlsx) MCP server."""

import os

from app_kit.tool import register
from fastmcp import FastMCP
from fastmcp.server.middleware.error_handling import ErrorHandlingMiddleware
from mcp_schema.middleware import FlattenInputSchemas
from mcp_tenancy import TenancyMiddleware, require_table

mcp = FastMCP(
    "sheets-server",
    instructions="Excel (.xlsx) spreadsheets in a sandboxed directory. Create workbooks, read/write cells, manage sheets, formulas, and charts; read CSV from the same root. Use for reports and tabular analysis.",
)
mcp.add_middleware(ErrorHandlingMiddleware(include_traceback=True))
mcp.add_middleware(TenancyMiddleware())  # ActorMiddleware + mount-table-aware redaction
mcp.add_middleware(FlattenInputSchemas())  # agents see flat input schemas (mcp_schema)

from tools.add_content_text import add_content_text
from tools.add_tab import add_tab
from tools.create_chart import create_chart
from tools.create_spreadsheet import create_spreadsheet
from tools.delete_content_cell import delete_content_cell
from tools.delete_spreadsheet import delete_spreadsheet
from tools.delete_tab import delete_tab
from tools.edit_spreadsheet import edit_spreadsheet
from tools.filter_tab import filter_tab
from tools.list_tabs_in_spreadsheet import list_tabs_in_spreadsheet
from tools.read_csv import read_csv
from tools.read_tab import read_tab

register(mcp, create_spreadsheet)
register(mcp, delete_spreadsheet)
register(mcp, read_tab)
register(mcp, read_csv)
register(mcp, list_tabs_in_spreadsheet)
register(mcp, add_tab)
register(mcp, delete_tab)
register(mcp, edit_spreadsheet)
register(mcp, add_content_text)
register(mcp, delete_content_cell)
register(mcp, create_chart)
register(mcp, filter_tab)


if __name__ == "__main__":
    require_table()  # no mount table, no server
    transport = os.getenv("MCP_TRANSPORT", "http").lower()
    if transport == "http":
        port = int(os.getenv("MCP_PORT", "5000"))
        mcp.run(transport="http", host="127.0.0.1", port=port)
    else:
        mcp.run(transport="stdio")
