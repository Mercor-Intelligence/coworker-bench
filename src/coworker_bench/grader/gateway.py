"""A loopback Anthropic Messages endpoint that sends every request through LiteLLM.

The judge is Claude Code, which speaks only the Anthropic Messages API. To call any provider's model
the way every other model call in Coworker Bench is made, `serve` starts a small server on 127.0.0.1
for the length of one judge session. Claude Code is pointed at it (`ANTHROPIC_BASE_URL`); each request
goes to `litellm.anthropic.messages.acreate`, which uses the provider and key LiteLLM finds for the
model string, and the reply comes back in the Messages format. The body Claude Code sent is the body
LiteLLM gets, with one exception: when the provider refuses the request over `output_config.effort`,
the gateway drops the effort and asks once more. Nothing is dropped before a call is tried, so a model
that takes the effort keeps it and only a request that would otherwise fail is graded at the
provider's default effort.
"""

from __future__ import annotations

import json
import secrets
import socket
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any

import litellm
from litellm.exceptions import UnsupportedParamsError

STARTUP_TIMEOUT_SEC = 20
# A model is named on stderr once, however many calls it makes and however many threads make them.
_WARNED_MODELS: set[str] = set()
_WARNED_LOCK = threading.Lock()

# A provider that does not take reasoning_effort says so in one of these ways; anything else is a
# different failure and keeps its own error path.
_EFFORT_REFUSALS = ("reasoning_effort", "reasoning effort", "unsupported parameter", "does not support parameters")


def _error(status: int, message: str, kind: str = "api_error"):
    from starlette.responses import JSONResponse

    return JSONResponse({"type": "error", "error": {"type": kind, "message": message}}, status_code=status)


def _status(exc: BaseException) -> int:
    """The HTTP status Claude Code should see for a LiteLLM failure, so its own retries apply."""
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) and 400 <= status <= 599 else 500


def _is_anthropic(model: str) -> bool:
    try:
        return litellm.get_llm_provider(model)[1] == "anthropic"
    except Exception:  # noqa: BLE001 - not a model LiteLLM can place; the call reports it
        return False


def refuses_effort(exc: BaseException) -> bool:
    """Whether `exc` is the provider turning down the request because it does not take the effort.

    LiteLLM rejects parameters its model cost map says the provider does not accept with
    `UnsupportedParamsError`; some providers report the same thing in their own words.
    """
    if isinstance(exc, UnsupportedParamsError):
        return True
    message = str(exc).lower()
    return any(marker in message for marker in _EFFORT_REFUSALS)


def drop_effort(body: dict[str, Any]) -> bool:
    """Remove `output_config.effort` from `body`, reporting whether there was one to remove."""
    output_config = body.get("output_config")
    if not isinstance(output_config, dict) or "effort" not in output_config:
        return False
    rest = {key: value for key, value in output_config.items() if key != "effort"}
    if rest:
        body["output_config"] = rest
    else:
        body.pop("output_config")
    return True


def _warn_once(model: str) -> None:
    with _WARNED_LOCK:
        if model in _WARNED_MODELS:
            return
        _WARNED_MODELS.add(model)
    print(
        f"[grade] ⚠ no reasoning effort for {model!r}: its provider refused the judge's call over it. "
        f"The judge runs at the provider's default effort.",
        file=sys.stderr,
    )


def make_app(token: str):
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, StreamingResponse
    from starlette.routing import Route

    def authorized(request: Request) -> bool:
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        return secrets.compare_digest(request.headers.get("x-api-key", bearer), token)

    async def messages(request: Request):
        if not authorized(request):
            return _error(401, "invalid x-api-key", "authentication_error")
        try:
            body: dict[str, Any] = await request.json()
        except ValueError:
            return _error(400, "the request body is not JSON", "invalid_request_error")
        model = str(body.get("model") or "")
        beta = request.headers.get("anthropic-beta")
        if beta and _is_anthropic(model):
            body["extra_headers"] = {**body.get("extra_headers", {}), "anthropic-beta": beta}
        try:
            result = await litellm.anthropic.messages.acreate(**body)
        except Exception as exc:  # noqa: BLE001 - every provider error becomes an Anthropic-style one
            if not refuses_effort(exc) or not drop_effort(body):
                return _error(_status(exc), str(exc))
            _warn_once(model)
            try:
                result = await litellm.anthropic.messages.acreate(**body)
            except Exception as retried:  # noqa: BLE001 - the retry's failure is reported as it came
                return _error(_status(retried), str(retried))
        if not body.get("stream"):
            return JSONResponse(result)

        async def relay(chunks: AsyncIterator[Any]) -> AsyncIterator[bytes]:
            try:
                async for chunk in chunks:
                    yield chunk if isinstance(chunk, bytes) else str(chunk).encode()
            except Exception as exc:  # noqa: BLE001 - a stream that fails mid-way ends with an error event
                data = {"type": "error", "error": {"type": "api_error", "message": str(exc)}}
                yield f"event: error\ndata: {json.dumps(data)}\n\n".encode()

        return StreamingResponse(relay(result), media_type="text/event-stream")

    async def count_tokens(request: Request):
        if not authorized(request):
            return _error(401, "invalid x-api-key", "authentication_error")
        raw = await request.body()
        return JSONResponse({"input_tokens": max(1, len(raw) // 4)})

    return Starlette(
        routes=[
            Route("/v1/messages", messages, methods=["POST"]),
            Route("/v1/messages/count_tokens", count_tokens, methods=["POST"]),
        ]
    )


@contextmanager
def serve() -> Iterator[tuple[str, str]]:
    """Run the gateway until the block ends; yields (base URL, the key to send it)."""
    import uvicorn

    token = secrets.token_urlsafe(24)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(make_app(token), log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True, name="litellm-gateway")
    thread.start()
    deadline = time.monotonic() + STARTUP_TIMEOUT_SEC
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            sock.close()
            raise RuntimeError("the local LiteLLM gateway for the judge did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}", token
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
