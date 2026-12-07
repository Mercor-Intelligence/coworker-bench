"""What an app's answer looks like in the world's records, for tests that fake one."""

from __future__ import annotations

import json


def sent_envelope(mail_id: str, recipients: list[str]) -> dict:
    """The envelope of a mail send, reply or forward that stored `mail_id`."""
    return {
        "ok": True,
        "error": None,
        "data": {"id": mail_id, "changed": True, "recipients": recipients, "undelivered": []},
    }


def summary(envelope: dict) -> dict:
    """The recorded summary of a call that answered `envelope`."""
    data, error = envelope["data"], envelope["error"]
    text = json.dumps(data) if envelope["ok"] else f"Error ({error['code']}): {error['message']}"
    return {
        "content_items": 1,
        "text": text,
        "has_structured_content": True,
        "outcome": {
            "ok": envelope["ok"],
            "code": None if envelope["ok"] else error["code"],
            "id": (data or {}).get("id"),
            "changed": (data or {}).get("changed"),
            "act_failed": False,
        },
    }


def sent_summary(mail_id: str, recipients: list[str]) -> dict:
    return summary(sent_envelope(mail_id, recipients))


def refused_envelope(code: str, message: str) -> dict:
    return {"ok": False, "data": None, "error": {"code": code, "message": message}}


def result(envelope: dict):
    """A fastmcp ToolResult that answers `envelope`."""
    import mcp.types as mt
    from fastmcp.tools import ToolResult

    text = summary(envelope)["text"]
    return ToolResult(
        content=[mt.TextContent(type="text", text=text)], structured_content=envelope, is_error=not envelope["ok"]
    )
