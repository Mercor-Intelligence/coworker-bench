"""The agent runner tells the world how the run ended, on `POST /data/finalize`."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

pytest.importorskip("langfuse")

from coworker_bench.agent import main as runner
from coworker_bench.agent.models import AgentStatus, AgentTrajectoryOutput


class _World:
    def __init__(self):
        self.posts: list[tuple[str, dict | None]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                outer.posts.append((self.path, body))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"written": true}')

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/mcp/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def world():
    w = _World()
    yield w
    w.close()


def _output(**kwargs) -> AgentTrajectoryOutput:
    return AgentTrajectoryOutput(messages=[], time_elapsed=0.0, **kwargs)


@pytest.mark.parametrize(
    "output, ended",
    [
        (_output(status=AgentStatus.COMPLETED), "stopped"),
        (_output(status=AgentStatus.ERROR, fault="provider"), "outage"),
        (_output(status=AgentStatus.ERROR, fault="model"), "error"),
        (_output(status=AgentStatus.ERROR), "crash"),
        (_output(status=AgentStatus.FAILED, limit="step_cap"), "step_cap"),
    ],
)
def test_the_world_is_told_how_the_loop_ended(world, output, ended):
    assert runner.report_end(output, world.url) is True
    assert world.posts == [("/data/finalize", {"ended": ended})]


def test_an_unreachable_world_is_logged_not_raised():
    assert runner.report_end(_output(status=AgentStatus.COMPLETED), "http://127.0.0.1:9/mcp/") is False


def test_the_finalize_address_is_the_gateway_host():
    assert runner.finalize_url("http://world:8080/mcp/") == "http://world:8080/data/finalize"


def test_the_loop_names_its_harness_to_the_world():
    """A world booted for the oracle (CB_WORLD_GOLD) voids a run whose target is not the scripted harness, so
    each loop names its harness on every call to the world.
    """
    from coworker_bench.agent.loop_agent.main import LoopAgent
    from coworker_bench.agent.registry import AGENTS
    from coworker_bench.agent.scripted_agent.main import ScriptedAgent
    from coworker_bench.agent.utils.mcp import HARNESS_HEADER, build_mcp_gateway_schema

    assert {LoopAgent.HARNESS, ScriptedAgent.HARNESS} <= set(AGENTS)
    target = build_mcp_gateway_schema("http://world:8080/mcp/", harness=ScriptedAgent.HARNESS)
    assert target["mcpServers"]["gateway"]["headers"] == {HARNESS_HEADER: "scripted_agent"}
    coworker = build_mcp_gateway_schema("http://world:8080/mcp/", "jordan", harness=LoopAgent.HARNESS)
    assert coworker["mcpServers"]["gateway"]["headers"] == {
        "Authorization": "Bearer jordan",
        HARNESS_HEADER: "loop_agent",
    }
    assert "headers" not in build_mcp_gateway_schema("http://world:8080/mcp/")["mcpServers"]["gateway"]
