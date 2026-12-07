"""A tool call the world answers within a coworker turn's length reaches the agent through the relay."""

from __future__ import annotations

import asyncio
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("langfuse")

import uvicorn
from fastmcp import Client, FastMCP

from coworker_bench.agent.utils.mcp import build_mcp_transport
from coworker_bench.harbor import relay

REPO = Path(relay.__file__).resolve().parents[3]
HELPER = REPO / "src" / "coworker_bench" / "harbor" / "container" / "http_relay.py"
# Real seconds per simulated second: the fake exec enforces timeout_sec / SCALE.
SCALE = 100.0


class _HarborLikeEnvironment:
    """`environment.exec` the way Harbor 0.24's docker environment does it: one subprocess, a
    whole-command `timeout_sec`, a RuntimeError when it passes, stderr merged into stdout.
    The timeout is scaled down by SCALE so the test runs in seconds."""

    def __init__(self):
        self.timeouts = []

    async def exec(self, command, *, timeout_sec=None):
        self.timeouts.append(timeout_sec)
        command = command.replace("python3", sys.executable, 1).replace(relay.RELAY_PATH, str(HELPER))
        process = await asyncio.create_subprocess_shell(
            command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        try:
            out, _ = await asyncio.wait_for(process.communicate(), timeout=timeout_sec / SCALE)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise RuntimeError(f"Command timed out after {timeout_sec} seconds") from None
        return SimpleNamespace(return_code=process.returncode or 0, stdout=out.decode(), stderr=None)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def world_url():
    """A FastMCP world whose `wait` tool takes 5 real seconds: 500 simulated seconds, a turn's length."""
    mcp = FastMCP(name="world")

    @mcp.tool
    async def wait() -> str:
        await asyncio.sleep(500 / SCALE)
        return "the coworker answered"

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(mcp.http_app(path="/mcp/"), host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp/"
    server.should_exit = True
    thread.join(timeout=5)


def test_a_500_second_wait_reaches_the_agent_through_the_relay(world_url):
    """A FastMCP client's call of a turn-long `wait`, through the relay."""
    environment = _HarborLikeEnvironment()
    transport = build_mcp_transport(world_url, None, "loop_agent", relay.relay_client_factory(environment))

    async def call():
        async with Client(transport) as client:
            return await asyncio.wait_for(client.call_tool("wait", {}), timeout=30)

    assert asyncio.run(call()).data == "the coworker answered"


def test_the_loops_session_call_of_a_500_second_wait_does_not_hang(world_url):
    """The loop's own path: `client.session.call_tool` inside `open_mcp_session`
    (src/coworker_bench/agent/loop_agent/main.py). Bounded at 20 real seconds, so a hang fails."""
    from coworker_bench.agent.utils.mcp import open_mcp_session

    environment = _HarborLikeEnvironment()
    client = Client(build_mcp_transport(world_url, None, "loop_agent", relay.relay_client_factory(environment)))

    async def call():
        async with open_mcp_session(client) as session_client:
            return await asyncio.wait_for(session_client.session.call_tool("wait", {}), timeout=20)

    result = asyncio.run(call())
    assert result.content[0].text == "the coworker answered"
