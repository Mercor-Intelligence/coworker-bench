"""The coordinator's own verbs and the comm-write tool names, shared by the compiler and the grader.

Which app tools exist, and which app a tool belongs to, is the tool catalog's
(`coworker_bench.task.tool_catalog`).
"""

from __future__ import annotations

import re

from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import (
    CHAT_POST_TOOLS,
    MAIL_WRITE_TOOLS,
)

FACADE_TOOLS = frozenset({"reply", "post", "write", "do_nothing"})
# The apps each verb compiles to in src/coworker_bench/environment/coordinator/deliveries.py::compile_verb.
FACADE_VERB_APPS = {"write": ("mail",), "post": ("chat",), "reply": ("mail", "chat")}
# The clock verbs the world serves.
TIME_TOOLS = frozenset({"wait", "await_next", "sign_off", "get_time"})
# Every chat tool's name starts with this.
CHAT_TOOL_PREFIX = "chat_server_"
# The mail/chat WRITES: the calls whose result carries the id the store filed the message under.
# A read (get_channel_history, read_mail) echoes the same ids, so it must never count as one.
# The names are the world contract's one list of them.
COMM_WRITE_RE = re.compile("|".join(re.escape(name) for name in (*MAIL_WRITE_TOOLS, *CHAT_POST_TOOLS)))
