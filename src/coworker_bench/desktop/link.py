"""One long-lived MCP client inside the world, so a desktop action costs one call and no process start.

The helper runs in the world's container, talks to the gateway over loopback as the seat's actor,
takes one JSON request per line on stdin and answers with one tagged JSON line on stdout.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Iterator
from typing import Protocol

# Only lines with this prefix are answers; anything else a library prints is ignored.
TAG = "@@cb-desktop "
MAX_LINE_CHARS = 400_000
_PRELUDE = r"""
import sys, json, asyncio
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
def told(res):
    # An app's answer is the text the agent is told. The coordinator's own verbs (wait, await_next,
    # sign_off, get_time) answer with a plain object, which is passed on as one.
    sc = getattr(res, "structured_content", None)
    if isinstance(sc, dict) and not {"ok", "data", "error"} <= set(sc):
        return sc
    return "\n".join(getattr(b, "text", str(b)) for b in (getattr(res, "content", None) or []))
"""
LOOP_SCRIPT = (
    _PRELUDE
    + r"""
TAG, CAP = sys.argv[2], int(sys.argv[3])
def out(obj):
    line = json.dumps(obj, default=str)
    if len(line) > CAP:
        line = json.dumps({"id": obj.get("id"), "raw": line[:2000]})
    sys.stdout.write(TAG + line + "\n"); sys.stdout.flush()
async def main():
    tr = StreamableHttpTransport("http://127.0.0.1:8080/mcp/", headers={"Authorization": "Bearer " + sys.argv[1]})
    async with Client(tr) as c:
        out({"ready": True})
        loop = asyncio.get_running_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                return
            req = json.loads(line)
            try:
                if req["tool"] == "__list__":
                    out({"id": req["id"], "tools": [t.name for t in await c.list_tools()]}); continue
                out({"id": req["id"], "ok": True, "result": told(await c.call_tool(req["tool"], req.get("args") or {}))})
            except Exception as e:
                out({"id": req["id"], "error": "call failed", "stderr": f"{type(e).__name__}: {e}"[-800:]})
asyncio.run(main())
"""
)
# One call per process, for calls the link cannot carry: a wait would block every other call, and
# the schema listing is larger than a link line may be.
ONCE_SCRIPT = (
    _PRELUDE
    + r"""
actor, tool = sys.argv[1], sys.argv[2]
args = json.loads(sys.argv[3] if len(sys.argv) > 3 else "{}")
async def go():
    tr = StreamableHttpTransport("http://127.0.0.1:8080/mcp/", headers={"Authorization": "Bearer " + actor})
    async with Client(tr) as c:
        if tool == "__list__":
            print(json.dumps({"tools": [t.name for t in await c.list_tools()]})); return
        if tool == "__schema__":
            print(json.dumps({"tools": [{"name": t.name, "description": t.description, "inputSchema": t.inputSchema}
                                        for t in await c.list_tools()]}, default=str)); return
        data = told(await c.call_tool(tool, args))
    print(json.dumps({"ok": True, "result": data}, default=str)[:400_000])
asyncio.run(go())
"""
)


def loop_argv(python: str, actor: str) -> list[str]:
    return [python, "-c", LOOP_SCRIPT, actor, TAG, str(MAX_LINE_CHARS)]


def once_argv(python: str, actor: str, tool: str, args: dict) -> list[str]:
    return [python, "-c", ONCE_SCRIPT, actor, tool, json.dumps(args or {})]


class Pipe(Protocol):
    """A running process's stdin and stdout."""

    def write(self, text: str) -> None: ...
    def chunks(self) -> Iterator[str]: ...
    def close(self) -> None: ...


class LinkUnsent(Exception):
    """The request never reached the world, so running it another way cannot run it twice."""


class LinkBroken(Exception):
    """The link died after the request was sent: it may or may not have run."""


class McpLink:
    def __init__(self, pipe: Pipe, ready_timeout: float):
        self._pipe, self._replies, self._lock, self._next = pipe, queue.Queue(), threading.Lock(), 0
        threading.Thread(target=self._read, daemon=True, name="cb-desktop-link").start()
        try:
            first = self._replies.get(timeout=ready_timeout)
        except queue.Empty:
            first = None
        if not (first or {}).get("ready"):
            self.close()
            raise LinkUnsent("the helper did not start")

    def _read(self) -> None:
        pending = ""
        try:
            for chunk in self._pipe.chunks():
                pending += chunk
                *lines, pending = pending.split("\n")
                for line in lines:
                    if line.startswith(TAG):
                        try:
                            self._replies.put(json.loads(line[len(TAG) :]))
                        except ValueError:
                            pass
        except Exception:  # noqa: BLE001 - a dead stream ends the link; the waiting call sees None below
            pass
        self._replies.put(None)

    def call(self, tool: str, args: dict | None, timeout: float) -> dict:
        """One call at a time; a reply to an earlier, abandoned call is skipped by its id."""
        with self._lock:
            self._next += 1
            call_id = self._next
            try:
                self._pipe.write(json.dumps({"id": call_id, "tool": tool, "args": args or {}}) + "\n")
            except Exception as e:  # noqa: BLE001
                raise LinkUnsent(str(e)) from e
            deadline = time.monotonic() + timeout
            while True:
                try:
                    reply = self._replies.get(timeout=max(0.0, deadline - time.monotonic()))
                except queue.Empty:
                    raise LinkBroken("the call timed out") from None
                if reply is None:
                    self._replies.put(None)  # every later call sees the link is gone too
                    raise LinkBroken("the helper stopped")
                if reply.get("id") == call_id:
                    return {k: v for k, v in reply.items() if k != "id"}

    def close(self) -> None:
        try:
            self._pipe.close()
        except Exception:  # noqa: BLE001 - closing a pipe that is already gone
            pass
