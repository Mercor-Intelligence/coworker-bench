"""Mail MCP server: list, read, search, send, reply, reply-all and forward over an mbox store, plus attachments."""

import os

from app_kit.caller import CallerMiddleware
from app_kit.tool import register
from fastmcp import FastMCP
from fastmcp.server.middleware.error_handling import ErrorHandlingMiddleware
from mcp_schema.middleware import FlattenInputSchemas
from mcp_tenancy import require_table
from utils.identity import is_known

mcp = FastMCP(
    "mail-server",
    instructions="Email stored in mbox format in a sandboxed directory. Send, read, list, search, reply, reply-all, and forward; threading via In-Reply-To/References. No external SMTP/IMAP. Use for email workflows. Every call answers {ok, data, error}: data when it took effect, error (code, message, field) when it did not.",
)
mcp.add_middleware(ErrorHandlingMiddleware(include_traceback=True))
# A caller with no mailbox may be a real coworker, so the refusal says only that.
mcp.add_middleware(CallerMiddleware(known=is_known, unknown="{actor_id} has no mailbox in this workplace."))
mcp.add_middleware(FlattenInputSchemas())

from tools.forward_mail import forward_mail
from tools.list_mails import list_mails
from tools.open_attachment import open_attachment
from tools.read_mail import read_mail
from tools.reply_all_mail import reply_all_mail
from tools.reply_mail import reply_mail
from tools.save_attachment import save_attachment
from tools.search_mail import search_mail
from tools.send_mail import send_mail

register(mcp, list_mails)
register(mcp, read_mail)
register(mcp, search_mail)
register(mcp, send_mail)
register(mcp, reply_mail)
register(mcp, reply_all_mail)
register(mcp, forward_mail)
register(mcp, save_attachment)
register(mcp, open_attachment)


if __name__ == "__main__":
    require_table()
    transport = os.getenv("MCP_TRANSPORT", "http").lower()
    if transport == "http":
        port = int(os.getenv("MCP_PORT", "5000"))
        mcp.run(transport="http", host="127.0.0.1", port=port)
    else:
        mcp.run(transport="stdio")
