import os

from app_kit.caller import CallerMiddleware, in_cast
from app_kit.tool import register
from fastmcp import FastMCP
from fastmcp.server.middleware.error_handling import ErrorHandlingMiddleware
from mcp_schema.middleware import FlattenInputSchemas
from tools.code_exec import code_exec, verify_sandbox_available
from utils.call_reaper import make_undumpable

mcp = FastMCP(
    "code-execution-server",
    instructions=(
        "Sandboxed execution of shell commands and Python in a persistent directory. "
        "Run scripts and create, modify or delete files; configurable command timeout. "
        "The sandbox has no network, so packages cannot be downloaded or installed. "
        "No persistent Python session across calls. Use for data analysis and scripting."
    ),
)
mcp.add_middleware(ErrorHandlingMiddleware(include_traceback=True))
mcp.add_middleware(CallerMiddleware(known=in_cast))
mcp.add_middleware(FlattenInputSchemas())

register(mcp, code_exec)


if __name__ == "__main__":
    verify_sandbox_available()
    # Run code is the same user as this server; this stops it writing to /proc/<pid>/mem.
    make_undumpable()
    transport = os.getenv("MCP_TRANSPORT", "http").lower()
    if transport == "http":
        port = int(os.getenv("MCP_PORT", "5000"))
        mcp.run(transport="http", host="127.0.0.1", port=port)
    else:
        mcp.run(transport="stdio")
