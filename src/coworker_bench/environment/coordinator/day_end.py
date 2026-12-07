"""What the agent may still do once its day is over: read.

The day ends when the agent signs off or the clock reaches the end of the day. After that, the
world must not change because of the agent: a mail sent, a file edited or a script run after the
day ended would land in the graded snapshot, or not, depending on when the snapshot happens to be
taken. So every app call the agent makes after the day is refused, except the ones listed here,
which only look at the world.

A tool missing from this list is refused after the day, which is the safe direction: a new tool
that writes cannot slip through because nobody thought to list it.
"""

from __future__ import annotations

from collections.abc import Mapping

_READ_TOOLS_BY_SERVER: dict[str, frozenset[str]] = {
    "filesystem_server": frozenset(
        {
            "list_files",
            "read_image_file",
            "read_text_file",
            "search_files",
            "get_file_metadata",
            "get_directory_tree",
        }
    ),
    "mail_server": frozenset({"list_mails", "read_mail", "search_mail", "open_attachment"}),
    "chat_server": frozenset(
        {
            "list_channels",
            "get_channel_history",
            "get_thread_replies",
            "get_user_profile",
            "get_users",
        }
    ),
    "calendar_server": frozenset({"calendar_schema"}),
    "sheets_server": frozenset({"read_tab", "read_csv", "list_tabs_in_spreadsheet"}),
}

# Tools whose `action` argument decides read vs write: (request key holding the action, read-only actions).
_READ_ACTIONS_BY_TOOL: dict[str, tuple[str, frozenset[str]]] = {
    "calendar_server_calendar": ("request", frozenset({"help", "read", "list"})),
}

_READ_TOOLS = frozenset(f"{server}_{tool}" for server, tools in _READ_TOOLS_BY_SERVER.items() for tool in tools)
# A single-app world lists tools without the server prefix.
_UNPREFIXED_READ_TOOLS = frozenset(tool for tools in _READ_TOOLS_BY_SERVER.values() for tool in tools)
_UNPREFIXED_READ_ACTIONS = {name.split("_server_", 1)[1]: rule for name, rule in _READ_ACTIONS_BY_TOOL.items()}


def only_reads(tool_name: str, arguments: Mapping[str, object]) -> bool:
    """Whether this app call only looks at the world, so it may run after the day is over."""
    if tool_name in _READ_TOOLS or tool_name in _UNPREFIXED_READ_TOOLS:
        return True
    rule = _READ_ACTIONS_BY_TOOL.get(tool_name) or _UNPREFIXED_READ_ACTIONS.get(tool_name)
    if rule is None:
        return False
    key, read_actions = rule
    request = arguments.get(key)
    action = request.get("action") if isinstance(request, Mapping) else None
    return isinstance(action, str) and action.strip().lower() in read_actions


def after_the_day_refusal(*, signed_off: bool) -> str:
    """What the agent is told when it tries to change the world after its day ended."""
    why = "You have signed off" if signed_off else "The work day is over"
    return f"{why}, so this was not done. Nothing can be sent, changed or run any more; you can still look things up."
