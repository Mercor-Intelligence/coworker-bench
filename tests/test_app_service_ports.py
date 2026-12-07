"""Each app service listens on a port of its own, so a world never mistakes another world's app for its own."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import sys
from urllib.parse import urlparse

import pytest

SERVE = "import http.server, os; http.server.HTTPServer(('127.0.0.1', int(os.environ['MCP_PORT'])), http.server.BaseHTTPRequestHandler).serve_forever()"


def world():
    pytest.importorskip("fastmcp")
    from coworker_bench.environment.gateway import services
    from coworker_bench.environment.gateway.models import MCPSchema

    return services, MCPSchema


def test_apps_do_not_reuse_a_port_another_listener_holds():
    services, MCPSchema = world()
    names = ["mail_server", "chat_server", "calendar_server"]

    async def go():
        supervisor = services.AppServiceSupervisor()
        with contextlib.ExitStack() as decoys:
            held = set()
            for port in range(7900, 7900 + 3 * len(names)):
                decoy = decoys.enter_context(socket.socket())
                try:
                    decoy.bind(("127.0.0.1", port))
                except OSError:
                    continue  # someone else already holds it, which is the case under test
                decoy.listen()
                held.add(port)
            promoted = await supervisor.promote(
                MCPSchema.model_validate(
                    {
                        "mcpServers": {
                            name: {"transport": "stdio", "command": sys.executable, "args": ["-c", SERVE]}
                            for name in names
                        }
                    }
                )
            )
            ports = {urlparse(c.url).port for c in promoted.mcpServers.values()}
            alive = [s.process.returncode is None for s in supervisor._services]
            died = supervisor.died()
            await supervisor.stop()
            return held, ports, alive, died

    held, ports, alive, died = asyncio.run(go())
    assert len(ports) == len(names) and not ports & held
    assert all(alive) and died == {}
