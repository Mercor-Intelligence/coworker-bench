"""The stdlib relay carries MCP requests through the agent container without exposing a host route."""

from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("httpx")

from coworker_bench.environment.coordinator.lifecycle import LONGEST_TURN_SECONDS, QUIESCE_TIMEOUT_SECONDS
from coworker_bench.harbor.relay import RELAY_PATH, SandboxHTTPTransport, relay_client_factory

HELPER = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "harbor" / "container" / "http_relay.py"


class _LocalExecEnvironment:
    """environment.exec faked by running the command locally, with the helper read from the repo (setup()
    uploads it to RELAY_PATH on a real environment).
    """

    def __init__(self):
        self.commands = []

    async def exec(self, command, *, timeout_sec):
        # The container's helper invocation is `python3`; locally the same interpreter runs it.
        command = command.replace("python3", sys.executable, 1).replace(RELAY_PATH, str(HELPER))
        self.commands.append(command)
        result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout_sec, check=False)
        return SimpleNamespace(return_code=result.returncode, stdout=result.stdout, stderr=result.stderr)


class _ResponseHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        response = self.path.encode() + b":" + body
        self.send_response(200)
        self.send_header("X-Relay", "round-trip")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        return


@pytest.fixture
def http_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ResponseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_a_post_round_trips_through_the_local_relay_helper(http_server):
    environment = _LocalExecEnvironment()
    transport = SandboxHTTPTransport(environment)

    async def send():
        async with httpx.AsyncClient(transport=transport) as client:
            return await client.post(f"{http_server}/mcp/", content=b"hello")

    response = asyncio.run(send())
    assert response.status_code == 200
    assert response.headers["X-Relay"] == "round-trip"
    assert response.content == b"/mcp/:hello"
    assert len(environment.commands) == 1


def test_a_get_returns_405_without_an_exec():
    environment = _LocalExecEnvironment()

    async def send():
        async with httpx.AsyncClient(transport=SandboxHTTPTransport(environment)) as client:
            return await client.get("http://world:8080/mcp/")

    response = asyncio.run(send())
    assert response.status_code == 405
    assert environment.commands == []


def test_a_client_without_a_timeout_reads_for_as_long_as_a_coworker_turn():
    """fastmcp builds its client without a timeout. A `wait` that runs a coworker turn answers only when the
    turn ends, so one relayed request may last the longest turn the world runs.
    """
    payload = {}
    captured = {}

    class _Env:
        async def exec(self, command, *, timeout_sec=0):
            import base64
            import json as _json
            import shlex

            captured["timeout_sec"] = timeout_sec
            encoded = shlex.split(command)[-1]
            payload.update(_json.loads(base64.b64decode(encoded)))
            return SimpleNamespace(
                return_code=0,
                stdout=_json.dumps({"status": 200, "headers": {}, "body_b64": ""}),
                stderr="",
            )

    async def send():
        client = relay_client_factory(_Env())()
        async with client:
            await client.post("http://world:8080/mcp/", content=b"x")

    asyncio.run(send())
    assert payload["timeout"] == QUIESCE_TIMEOUT_SECONDS >= LONGEST_TURN_SECONDS
    assert captured["timeout_sec"] == QUIESCE_TIMEOUT_SECONDS + 30
    assert isinstance(captured["timeout_sec"], int)


@pytest.mark.parametrize(
    ("exit_code", "error_type"),
    [(2, httpx.ConnectError), (3, httpx.ReadTimeout)],
)
def test_relay_exit_codes_map_to_httpx_errors(exit_code, error_type):
    class _FailedEnvironment:
        async def exec(self, *_args, **_kwargs):
            return SimpleNamespace(return_code=exit_code, stdout="", stderr="")

    async def send():
        async with httpx.AsyncClient(transport=SandboxHTTPTransport(_FailedEnvironment())) as client:
            await client.post("http://world:8080/mcp/", content=b"x")

    with pytest.raises(error_type):
        asyncio.run(send())


def test_a_relay_that_exits_127_raises_a_connect_error():
    stderr = "python3: can't open file '/tmp/.coworker-bench/http_relay.py': No such file"

    class _FailedEnvironment:
        async def exec(self, *_args, **_kwargs):
            return SimpleNamespace(return_code=127, stdout="not json", stderr=stderr)

    async def send():
        async with httpx.AsyncClient(transport=SandboxHTTPTransport(_FailedEnvironment())) as client:
            await client.post("http://world:8080/mcp/", content=b"x")

    with pytest.raises(httpx.ConnectError, match="exited with code 127"):
        asyncio.run(send())
    with pytest.raises(httpx.ConnectError, match="http_relay"):
        asyncio.run(send())


def _send_through(environment):
    async def send():
        async with httpx.AsyncClient(transport=SandboxHTTPTransport(environment)) as client:
            return await client.post("http://world:8080/mcp/", content=b"x")

    return asyncio.run(send())


class _ExecRaises:
    def __init__(self, error):
        self.error = error

    async def exec(self, *_args, **_kwargs):
        raise self.error


@pytest.mark.parametrize(
    "error",
    [RuntimeError("Command timed out after 1020 seconds"), TimeoutError()],
)
def test_an_exec_that_times_out_is_an_httpx_read_timeout(error):
    """The MCP client reports an httpx error as a failed call; any other exception leaves the call waiting
    until the run's deadline.
    """
    with pytest.raises(httpx.ReadTimeout):
        _send_through(_ExecRaises(error))


def test_an_exec_that_fails_otherwise_is_an_httpx_connect_error():
    with pytest.raises(httpx.ConnectError):
        _send_through(_ExecRaises(RuntimeError("sandbox is gone")))


def test_a_stray_line_before_the_relays_answer_is_ignored():

    class _Noisy:
        async def exec(self, *_args, **_kwargs):
            answer = json.dumps({"status": 200, "headers": {}, "body_b64": base64.b64encode(b"ok").decode()})
            return SimpleNamespace(return_code=0, stdout=f"warning: something\n{answer}\n", stderr="")

    assert _send_through(_Noisy()).content == b"ok"


@pytest.mark.parametrize("stdout", ["", "not json", '{"status": 200}'])
def test_an_unreadable_answer_is_an_httpx_protocol_error(stdout):
    class _Garbled:
        async def exec(self, *_args, **_kwargs):
            return SimpleNamespace(return_code=0, stdout=stdout, stderr="")

    with pytest.raises(httpx.RemoteProtocolError):
        _send_through(_Garbled())
