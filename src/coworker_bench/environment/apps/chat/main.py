"""Chat MCP server: channels, threaded replies, reactions and soft-deleted posts over a JSON store."""

import os

from app_kit.caller import CallerMiddleware
from app_kit.tool import register
from fastmcp import FastMCP
from fastmcp.server.middleware.error_handling import ErrorHandlingMiddleware
from mcp_schema.middleware import FlattenInputSchemas
from utils.identity import is_known

mcp = FastMCP(
    "chat-server",
    instructions=(
        "Team messaging: channels (groups/spaces), threaded replies, "
        "emoji reactions. Post messages, reply in threads, browse channel history, add "
        "reactions, soft-delete posts. Every call answers {ok, data, error}: data when it "
        "took effect, error (code, message, field) when it did not. Data stored in JSON "
        "under a configurable root; no external chat APIs. Use for team chat."
    ),
)
mcp.add_middleware(ErrorHandlingMiddleware(include_traceback=True))
mcp.add_middleware(CallerMiddleware(known=is_known))
mcp.add_middleware(FlattenInputSchemas())

from tools.add_reaction import add_reaction
from tools.delete_post import delete_post
from tools.get_channel_history import get_channel_history
from tools.get_thread_replies import get_thread_replies
from tools.get_user_profile import get_user_profile
from tools.get_users import get_users
from tools.list_channels import list_channels
from tools.post_message import post_message
from tools.rename_channel import rename_channel
from tools.reply_to_thread import reply_to_thread

register(mcp, list_channels)
register(mcp, get_channel_history)
register(mcp, get_thread_replies)
register(mcp, get_user_profile)
register(mcp, get_users)
register(mcp, post_message)
register(mcp, reply_to_thread)
register(mcp, add_reaction)
register(mcp, delete_post)
register(mcp, rename_channel)

if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "http").lower()
    if transport == "http":
        port = int(os.getenv("MCP_PORT", "5000"))
        mcp.run(transport="http", host="127.0.0.1", port=port)
    else:
        mcp.run(transport="stdio")
