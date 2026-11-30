"""The HTTP transport that puts the host-side agent's requests inside its container.

`SandboxHTTPTransport` runs `harbor/container/http_relay.py` (uploaded by `ReferenceAgent.setup`)
through `environment.exec`, so a POST to `http://world:8080/...` reaches the compose service from
inside `main`, where the URL resolves. A GET is answered 405 without an exec: the MCP client's
server-sent-event listener tolerates a refused stream, and every other MCP exchange is a POST.

Each POST is one exec that returns the world's whole answer, so one request must be allowed as long
as the world may take to answer one tool call. Any way the exec fails becomes an httpx transport
error, which the MCP client reports as a failed call instead of leaving the call waiting.
"""

import asyncio
import base64
import json
import math
import shlex
import tempfile
import uuid
from pathlib import Path

import httpx

from coworker_bench.environment.coordinator.lifecycle import QUIESCE_TIMEOUT_SECONDS

RELAY_PATH = "/tmp/.coworker-bench/http_relay.py"
# Payloads larger than this are uploaded instead of passed as a command-line argument.
INLINE_PAYLOAD_LIMIT = 48 * 1024
# The exec outlives the request's own timeout by this much, so a slow answer is the relay's
# timeout (exit 3), not the environment's.
EXEC_TIMEOUT_BUFFER_SEC = 30.0
# A `wait` runs due coworker turns inline, so one tool call can take a whole turn.
READ_TIMEOUT_SEC = float(QUIESCE_TIMEOUT_SECONDS)


class SandboxHTTPTransport(httpx.AsyncBaseTransport):
    """An httpx transport that executes each request inside `environment` via the relay helper."""

    def __init__(self, environment):
        self._environment = environment

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(405, request=request)
        timeout = _read_timeout(request)
        payload = {
            "method": request.method,
            "url": str(request.url),
            "headers": dict(request.headers),
            "body_b64": base64.b64encode(request.read()).decode(),
            "timeout": timeout,
        }
        try:
            result = await self._exec(payload, timeout + EXEC_TIMEOUT_BUFFER_SEC)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - each environment raises its own exec failures
            if isinstance(e, TimeoutError) or "timed out" in str(e).lower():
                raise httpx.ReadTimeout(f"the relay's exec timed out: {e}", request=request) from e
            raise httpx.ConnectError(f"the relay's exec failed: {e!r}", request=request) from e
        if result.return_code == 2:
            raise httpx.ConnectError("the relay could not reach the world", request=request)
        if result.return_code == 3:
            raise httpx.ReadTimeout("the relay's request timed out", request=request)
        if result.return_code != 0:
            stderr = getattr(result, "stderr", "") or ""
            raise httpx.ConnectError(
                f"the relay exited with code {result.return_code}: {stderr[-500:]}",
                request=request,
            )
        try:
            # Take the last line: an environment that merges stderr into stdout may print others first.
            answer = json.loads((result.stdout or "").strip().splitlines()[-1])
            return httpx.Response(
                answer["status"],
                headers=answer["headers"],
                content=base64.b64decode(answer["body_b64"]),
                request=request,
            )
        except (ValueError, IndexError, KeyError, TypeError) as e:
            output = (result.stdout or "")[-500:]
            raise httpx.RemoteProtocolError(f"the relay's answer is not readable: {output!r}", request=request) from e

    async def _exec(self, payload: dict, timeout_sec: float):
        # Modal's Sandbox.exec takes an int timeout and rejects a float; Docker's tolerates either.
        exec_timeout_sec = math.ceil(timeout_sec)
        encoded = base64.b64encode(json.dumps(payload).encode()).decode()
        if len(encoded) <= INLINE_PAYLOAD_LIMIT:
            return await self._environment.exec(
                f"python3 {RELAY_PATH} {shlex.quote(encoded)}", timeout_sec=exec_timeout_sec
            )
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", prefix="relay-payload-", delete=False) as staging:
            staging.write(json.dumps(payload))
            local = Path(staging.name)
        try:
            target = f"/tmp/.coworker-bench/relay-payload-{uuid.uuid4().hex}.json"
            await self._environment.upload_file(local, target)
            return await self._environment.exec(
                f"python3 {RELAY_PATH} --payload-file {shlex.quote(target)}",
                timeout_sec=exec_timeout_sec,
            )
        finally:
            local.unlink(missing_ok=True)


def _read_timeout(request: httpx.Request) -> float:
    """The request's read timeout in seconds, or 60 when httpx left the default."""
    timeout = request.extensions.get("timeout") or {}
    for key in ("read", "timeout"):
        value = timeout.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return 60.0


def relay_client_factory(environment):
    """An `httpx_client_factory` for FastMCP's StreamableHttpTransport whose clients all send through the relay."""

    transport = SandboxHTTPTransport(environment)

    def factory(**kwargs) -> httpx.AsyncClient:
        # fastmcp passes no timeout when read_timeout_seconds is unset, and httpx's read default is 5 s.
        kwargs.setdefault("timeout", httpx.Timeout(30.0, read=READ_TIMEOUT_SEC))
        return httpx.AsyncClient(transport=transport, **kwargs)

    return factory
