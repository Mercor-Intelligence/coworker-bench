import os

from app_kit.tool import register
from fastmcp import FastMCP
from fastmcp.server.middleware.error_handling import ErrorHandlingMiddleware
from mcp_schema.middleware import FlattenInputSchemas
from mcp_tenancy import TenancyMiddleware, require_table
from tools.get_directory_tree import get_directory_tree
from tools.get_file_metadata import get_file_metadata
from tools.list_files import list_files
from tools.read_image_file import read_image_file
from tools.read_text_file import read_text_file
from tools.search_files import search_files

mcp = FastMCP(
    "filesystem-server",
    instructions="Read-only access to a sandboxed directory. List and search files, read text or image files, get file or directory metadata, and get a directory tree. No create, modify, or delete. Use for browsing files, checking paths, and reading text or images.",
)
mcp.add_middleware(ErrorHandlingMiddleware(include_traceback=True))
mcp.add_middleware(TenancyMiddleware())
mcp.add_middleware(FlattenInputSchemas())

register(mcp, list_files)
register(mcp, read_image_file)
register(mcp, read_text_file)
register(mcp, search_files)
register(mcp, get_file_metadata)
register(mcp, get_directory_tree)


if __name__ == "__main__":
    require_table()
    transport = os.getenv("MCP_TRANSPORT", "http").lower()
    if transport == "http":
        port = int(os.getenv("MCP_PORT", "5000"))
        mcp.run(transport="http", host="127.0.0.1", port=port)
    else:
        mcp.run(transport="stdio")
