"""MCP client helpers for agents using LiteLLM."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import httpx
from fastmcp import Client as FastMCPClient
from loguru import logger
from mcp.types import ContentBlock, ImageContent, TextContent

from coworker_bench.agent.models import LitellmInputMessage
from coworker_bench.agent.utils.image_fetch import normalize_mcp_image_for_anthropic

# Coordinator statuses that end the target's day (src/coworker_bench/environment/coordinator/runtime.py).
DAY_END_STATUSES = frozenset({"signed_off", "day_complete"})
DAY_OVER_NOT_CALLED = "Not called: your day ended earlier in this turn."

MCP_OPEN_ATTEMPTS = 3
_TRANSIENT_OPEN_STATUSES = frozenset({502, 503, 504})


async def await_tool_result[T](call: Awaitable[T], *, name: str, slow_after: float, limit: float) -> T:
    """Send one tool call and return the world's answer, or raise TimeoutError after `limit` seconds.

    The agent waits for the real result: telling it a sent mail "timed out" invites it to send the
    mail again, and the world serves calls one at a time. A call running past `slow_after` is logged.
    At `limit` the world is stuck, so the call is cancelled to free the session.
    """
    task = asyncio.ensure_future(call)
    try:
        done, _ = await asyncio.wait({task}, timeout=min(slow_after, limit))
        if not done and slow_after < limit:
            logger.warning(f"Tool call {name} is still running after {slow_after}s; waiting for its result")
            done, _ = await asyncio.wait({task}, timeout=limit - slow_after)
    except asyncio.CancelledError:
        task.cancel()
        raise
    if not done:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        raise TimeoutError
    return task.result()


def _is_transient_open_error(error: Exception) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in _TRANSIENT_OPEN_STATUSES
    return isinstance(error, httpx.TransportError) or isinstance(error.__cause__, httpx.TransportError)


@asynccontextmanager
async def open_mcp_session(
    client: FastMCPClient[Any],
) -> AsyncIterator[FastMCPClient[Any]]:
    """Enter `client`, retrying a gateway 502/503/504 or transport fault."""
    async with AsyncExitStack() as stack:
        for attempt in range(1, MCP_OPEN_ATTEMPTS + 1):
            try:
                await stack.enter_async_context(client)
                break
            except Exception as e:
                if attempt == MCP_OPEN_ATTEMPTS or not _is_transient_open_error(e):
                    raise
                wait = 2 ** (attempt - 1)
                logger.warning(
                    f"MCP session open failed ({e!r}), retrying in {wait}s ({attempt}/{MCP_OPEN_ATTEMPTS - 1})"
                )
                await asyncio.sleep(wait)
        yield client


# Names the harness running the loop. A gold world (CB_WORLD_GOLD) records it so a run by anything but the scripted harness can be voided.
HARNESS_HEADER = "X-Coworker-Bench-Harness"


def build_mcp_gateway_schema(
    mcp_gateway_url: str,
    mcp_gateway_actor_id: str | None = None,
    harness: str | None = None,
) -> dict[str, dict[str, dict[str, Any]]]:
    """The MCP client config for the world's gateway. A coworker sends its actor id as the bearer; the target agent sends none."""
    gateway_config: dict[str, Any] = {
        "transport": "streamable-http",
        "url": mcp_gateway_url,
    }
    headers = gateway_headers(mcp_gateway_actor_id, harness)
    if headers:
        gateway_config["headers"] = headers

    return {
        "mcpServers": {
            "gateway": gateway_config,
        }
    }


def gateway_headers(mcp_gateway_actor_id: str | None = None, harness: str | None = None) -> dict[str, str]:

    headers: dict[str, str] = {}
    if mcp_gateway_actor_id:
        headers["Authorization"] = f"Bearer {mcp_gateway_actor_id}"
    if harness:
        headers[HARNESS_HEADER] = harness
    return headers


def build_mcp_transport(mcp_gateway_url: str, mcp_gateway_actor_id: str | None, harness: str, httpx_client_factory):
    """The gateway connection of `build_mcp_gateway_schema` as a StreamableHttpTransport over `httpx_client_factory`."""
    from fastmcp.client.transports import StreamableHttpTransport

    return StreamableHttpTransport(
        url=mcp_gateway_url,
        headers=gateway_headers(mcp_gateway_actor_id, harness),
        httpx_client_factory=httpx_client_factory,
    )


def content_blocks_to_messages(
    content_blocks: list[ContentBlock],
    tool_call_id: str,
    name: str,
    model: str,
    deferred_image_messages: list[LitellmInputMessage],
    *,
    downscale_images: bool = False,
) -> list[LitellmInputMessage]:
    """Convert MCP content blocks to the one tool message each tool call needs.

    Non-Anthropic models cannot take images in tool results, so those images are appended to
    `deferred_image_messages` as user messages; the caller adds them after all tool responses.
    `downscale_images` shrinks Anthropic tool images to 2000px for conversations with many images.
    """
    supports_image_tool_results = model.startswith("anthropic/")

    text_contents: list[str] = []
    image_data_uris: list[str] = []

    for content_block in content_blocks:
        match content_block:
            case TextContent():
                block = TextContent.model_validate(content_block)
                text_contents.append(block.text)

            case ImageContent():
                block = ImageContent.model_validate(content_block)
                if supports_image_tool_results:
                    data_b64, mime = normalize_mcp_image_for_anthropic(
                        block.data,
                        block.mimeType,
                        downscale=downscale_images,
                    )
                    data_uri = f"data:{mime};base64,{data_b64}"
                else:
                    data_uri = f"data:{block.mimeType};base64,{block.data}"
                image_data_uris.append(data_uri)

            case _:
                logger.warning(f"Content block type {content_block.type} not supported")
                text_contents.append("Unable to parse tool call response")

    messages: list[LitellmInputMessage] = []

    if supports_image_tool_results:
        content: list[dict[str, Any]] = []
        for text in text_contents:
            content.append({"type": "text", "text": text or " "})
        for data_uri in image_data_uris:
            content.append({"type": "image_url", "image_url": {"url": data_uri}})

        if image_data_uris and not any(block.get("type") == "text" for block in content):
            content.insert(0, {"type": "text", "text": " "})

        tool_message: LitellmInputMessage = {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": name,
            "content": content if content else [{"type": "text", "text": " "}],
        }  # pyright: ignore[reportAssignmentType]
        messages.append(tool_message)
    else:
        content = [{"type": "text", "text": text or " "} for text in text_contents]

        if image_data_uris and not content:
            content.append({"type": "text", "text": f"Image(s) returned by {name} tool"})

        tool_message = {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": name,
            "content": content if content else [{"type": "text", "text": " "}],
        }  # pyright: ignore[reportAssignmentType]
        messages.append(tool_message)

        for data_uri in image_data_uris:
            deferred_image_messages.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                }
            )

    return messages
