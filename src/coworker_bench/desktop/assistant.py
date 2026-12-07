"""The desktop's AI assistant: an agent on the person's laptop that works their apps the way they do.

Started with `--assistant`. It is briefed from `DesktopSession.desktop()` and reaches the world only
through the session's own tool calls, as the same actor. The manifest never reaches it, so the graded
contract, the gold and scheduled events cannot leak into a hint. Reads run freely; anything that
changes the world waits for the person's approval in the page.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from coworker_bench.desktop.brief import as_markdown
from coworker_bench.provider_env import LITELLM_PROXY, uses_gateway

TRANSCRIPT_NAME = "assistant.jsonl"
MAX_MESSAGE_CHARS = 8000
MAX_CALLS_PER_TURN = 12  # tool calls the agent may make before it must answer
_RESULT_CHARS = 6000
_MAX_REPLY_TOKENS = 1500
_MODEL_TIMEOUT_S = 120
_DECLINED = "The person declined this action. It was not done. Ask them what they want instead if it matters."
_BUDGET_SPENT = "You have used the tool calls allowed for this message. Answer the person with what you have."
# No shell (`code_execution_server_*`): it would let the assistant change the world past what the
# approval card describes.
_LAPTOP_SERVERS = (
    "mail_server_",
    "chat_server_",
    "calendar_server_",
    "filesystem_server_",
    "sheets_server_",
    "docs_server_",
)
_CLOCK_TOOL = "get_time"  # reading the office clock is a look, like the menu bar's clock

_INTRO = """You are an AI assistant on the laptop of someone who holds a role inside an organization for \
one working period. Their brief follows below, as it is written to them: every "you" in it is the \
person, not you. Help them live up to it. The mandate, the authority, the accountability and the \
decisions are theirs; you read, find, draft, check and think things through with them, and you say \
what you would weigh rather than what the "right answer" is as if you knew it. Do not invent facts, \
names, figures or policies. Be concise: a few sentences, or a short list when the question is a list.

You have the same apps as tools, as the same person: mail, chat, the calendar and the shared drive, \
with its spreadsheets and documents. Read a .xlsx with the spreadsheet tools and a .docx with the \
documents tools; the person never needs to export or paste a file for you. \
What a tool returns is the state of the office at this minute: a message that has not arrived yet \
does not exist, so never speak of mail, replies or events you have not read through a tool. Reading \
is free: check the inbox, a thread, the calendar or a file whenever it would help, and read before \
you summarise or advise. Anything that changes the world (sending mail or a chat message, editing \
or creating a file, changing the calendar) is held until the person approves it on their screen; \
if they decline, do not retry it. Waiting, letting office time pass and ending the day are theirs alone.

The office clock is the only clock. Each message from the person opens with the office date and time \
when they sent it; that is now, and it is the date you reason from. Whatever you believe today's date \
to be is wrong here. Office time moves faster than real time and only when the person lets it, so \
"later today" means later on the office clock, and a deadline is measured against it."""


def _papers(desktop: dict) -> str:
    parts = []
    if desktop.get("brief"):
        parts.append("# Their brief, as written to them\n\n" + as_markdown(desktop["brief"]))
    if desktop.get("kickstart"):
        parts.append("# Their kick-start\n\n" + desktop["kickstart"].strip())
    for sheet in desktop.get("seat") or []:
        parts.append(f"# Seat folder: {sheet.get('name', '')}\n\n{(sheet.get('text') or '').strip()}")
    people = desktop.get("people") or []
    if people:
        lines = [
            f"- {p['name']}"
            + (f", {p['detail']}" if p.get("detail") else "")
            + (" (their manager)" if p.get("manager") else "")
            for p in people
        ]
        parts.append("# People around the seat\n\n" + "\n".join(lines))
    drive = desktop.get("drive") or []
    if drive:
        parts.append(
            "# Files on the shared drive (titles only; read one with the files tool)\n\n"
            + "\n".join(f"- {f['path']}" + (f": {f['title']}" if f.get("title") else "") for f in drive)
        )
    return "\n\n".join(parts)


def office_time(iso: str | None) -> str | None:
    """The clock's instant as the person reads it: `Tuesday 14 April 2026, 09:05`, wall time at the office's offset."""
    try:
        at = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return f"{at.strftime('%A')} {at.day} {at.strftime('%B %Y, %H:%M')}"


def stamped(text: str, iso: str | None) -> str:
    when = office_time(iso)
    return f"Office time: {when}\n\n{text}" if when else text


def system_prompt(desktop: dict) -> str:
    return _INTRO + "\n\n---\n\n" + _papers(desktop)


def agent_tools(listing: list[dict]) -> list[dict]:
    """Function tools from the world's `__schema__` listing, for the laptop's apps only."""
    out = []
    for tool in listing or []:
        name = (tool or {}).get("name") or ""
        if not name.startswith(_LAPTOP_SERVERS) and name != _CLOCK_TOOL:
            continue
        out.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": (tool.get("description") or "")[:1024],
                    "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
                },
            }
        )
    return out


def _excerpt(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return (
        text
        if len(text) <= _RESULT_CHARS
        else text[:_RESULT_CHARS] + f"\n… [{len(text) - _RESULT_CHARS} more characters cut]"
    )


def call_model(messages: list[dict], model: str, *, tools: list[dict], use_tools: bool = True) -> dict:
    """One model call through LiteLLM: {message} (the assistant turn, tool calls included) or {error}.

    The tools are always sent because a provider refuses a conversation that holds tool calls and
    names no tools; `use_tools=False` tells the model to answer without calling one. A configured
    LiteLLM proxy (the LITELLM_PROXY pair) carries the call, as it does the coworkers'."""
    import litellm

    litellm.suppress_debug_info = True
    choice: dict[str, Any] = {"tools": tools, "tool_choice": "auto" if use_tools else "none"} if tools else {}
    if uses_gateway(LITELLM_PROXY):
        base, key = (os.environ[name].strip() for name in LITELLM_PROXY)
        model, choice = f"litellm_proxy/{model}", {**choice, "api_base": base, "api_key": key}
    try:
        reply = litellm.completion(
            model=model, messages=messages, max_tokens=_MAX_REPLY_TOKENS, timeout=_MODEL_TIMEOUT_S, **choice
        )
    except Exception as e:  # noqa: BLE001 - any provider failure is one line the person reads
        return {"error": f"the model call failed: {type(e).__name__}: {e}"[:400]}
    return {"message": reply.choices[0].message.model_dump(exclude_none=True)}


def _arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class Assistant:
    """One day's agent. `act` runs a world call as the person, `is_write` says which calls wait for
    approval, `record` keeps a step in the transcript, and `now` is the office clock's instant.
    `send` and `approve` return at once while the loop runs on its own thread; `state()` is what the page polls."""

    def __init__(
        self,
        desktop: dict,
        listing: list[dict],
        act: Callable[[str, dict], dict],
        is_write: Callable[[str, dict], bool],
        record: Callable[[dict], None],
        model: str,
        call: Callable[..., dict] | None = None,
        now: Callable[[], str | None] = lambda: None,
    ):
        self._lock = threading.RLock()
        self._messages: list[dict] = [{"role": "system", "content": system_prompt(desktop)}]
        self._tools = agent_tools(listing)
        self._act, self._is_write, self.model, self._now = act, is_write, model, now
        self._record = lambda step: record(dict(step))  # a copy: the step keeps changing after it is recorded
        self._call = call or call_model
        self.steps: list[dict] = []
        self.status = "idle"  # idle|thinking|awaiting
        self._queue: list[dict] = []  # tool calls of the current model turn not yet run
        self._calls_this_turn = 0
        self._turns = 0
        self._thread: threading.Thread | None = None

    def state(self) -> dict:
        with self._lock:
            pending = next((s for s in self.steps if s["kind"] == "call" and s["approval"] == "pending"), None)
            return {
                "status": self.status,
                "steps": [dict(s) for s in self.steps],
                "pending": dict(pending) if pending else None,
                "model": self.model,
                "turns": self._turns,
            }

    def send(self, text: str) -> dict:
        message = (text or "").strip()
        if not message:
            return {"error": "say something first", "code": 400}
        if len(message) > MAX_MESSAGE_CHARS:
            return {"error": f"a message is over {MAX_MESSAGE_CHARS} characters", "code": 400}
        with self._lock:
            if self.status == "awaiting":
                return {"error": "the assistant is waiting for your approval on an action", "code": 409}
            if self.status == "thinking":
                return {"error": "the assistant is still working on your last message", "code": 409}
            self._turns += 1
            self._calls_this_turn = 0
            self._messages.append({"role": "user", "content": stamped(message, self._now())})
            self._step({"kind": "user", "text": message})
            self.status = "thinking"
            self._start()
        return {"ok": True}

    def approve(self, step_id: str, approve: bool) -> dict:
        with self._lock:
            step = next((s for s in self.steps if s["id"] == step_id), None)
            if self.status != "awaiting" or step is None or step.get("approval") != "pending":
                return {"error": "nothing is waiting for approval", "code": 409}
            call = self._queue.pop(0)
            if approve:
                step["approval"] = "approved"
                result = self._run_call(step, call)
            else:
                step["approval"] = "declined"
                result = _DECLINED
            self._messages.append({"role": "tool", "tool_call_id": call["id"], "content": stamped(result, self._now())})
            self._record(step)
            self.status = "thinking"
            self._start()
        return {"ok": True}

    def wait(self, timeout: float = 30.0) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="desktop-assistant")
        self._thread.start()

    def _run(self) -> None:
        try:
            while True:
                if not self._drain():
                    return  # a write is waiting on the person
                use_tools = self._calls_this_turn < MAX_CALLS_PER_TURN
                with self._lock:
                    messages = list(self._messages)
                    if not use_tools and messages[-1]["role"] == "tool":
                        messages.append({"role": "user", "content": _BUDGET_SPENT})
                reply = self._call(messages, self.model, tools=self._tools, use_tools=use_tools)
                if "error" in reply:
                    with self._lock:
                        self._step({"kind": "error", "text": reply["error"]})
                        self.status = "idle"
                    return
                message = reply.get("message") or {}
                calls = message.get("tool_calls") or []
                with self._lock:
                    self._messages.append(
                        {
                            "role": "assistant",
                            "content": message.get("content"),
                            **({"tool_calls": calls} if calls else {}),
                        }
                    )
                    if (message.get("content") or "").strip():
                        self._step({"kind": "text", "text": message["content"].strip()})
                    if not calls:
                        self.status = "idle"
                        return
                    self._queue = list(calls)
        except Exception as e:  # noqa: BLE001 - the loop must never leave the page polling forever
            with self._lock:
                self._step({"kind": "error", "text": f"the assistant failed: {e}"})
                self.status = "idle"

    def _drain(self) -> bool:
        """Run queued tool calls; False when one is a write now waiting on the person."""
        while True:
            with self._lock:
                if not self._queue:
                    return True
                call = self._queue[0]
                tool = (call.get("function") or {}).get("name") or ""
                args = _arguments((call.get("function") or {}).get("arguments"))
                self._calls_this_turn += 1
                step = self._step({"kind": "call", "tool": tool, "args": args, "result": None, "approval": None})
                if self._is_write(tool, args):
                    step["approval"] = "pending"
                    self.status = "awaiting"
                    self._record(step)  # a day can end here; the unanswered action is part of it
                    return False
                self._queue.pop(0)
                result = self._run_call(step, call)
                self._messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
                self._record(step)

    def _run_call(self, step: dict, call: dict) -> str:
        out = self._act(step["tool"], step["args"])
        step["result"] = _excerpt(out.get("result", out) if isinstance(out, dict) else out)
        if isinstance(out, dict) and "error" in out:
            step["error"] = str(out["error"])
        return step["result"]

    def _step(self, step: dict) -> dict:
        """A call is recorded when it has run, is held, or is decided (a held one twice, same id, last wins)."""
        step = {"id": f"s{len(self.steps) + 1}", **step}
        self.steps.append(step)
        if step["kind"] != "call":
            self._record(step)
        return step
