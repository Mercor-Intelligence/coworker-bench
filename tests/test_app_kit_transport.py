"""An error result with its envelope survives every hop between an app and its caller."""

from __future__ import annotations

import asyncio
import os
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("fastmcp")
from fastmcp import Client, FastMCP
from fastmcp.server import create_proxy

SHARED = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "environment" / "apps" / "_shared"
sys.path[:0] = [str(SHARED / "app_kit"), str(SHARED / "world_contract")]
from app_kit.caller import CallerMiddleware  # noqa: E402
from app_kit.inputs import IdArg, Line  # noqa: E402
from app_kit.tool import Refusal, kit_tool, register  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from world_contract.envelope import outcome  # noqa: E402

SERVER = textwrap.dedent("""
    from fastmcp import FastMCP
    from pydantic import BaseModel
    from app_kit.caller import CallerMiddleware, require_actor_id
    from app_kit.inputs import IdArg, Line
    from app_kit.tool import Refusal, kit_tool, register

    class Posted(BaseModel):
        id: str
        changed: bool

    mcp = FastMCP("app")
    mcp.add_middleware(CallerMiddleware(enforce=True))

    @kit_tool(data=Posted)
    def post(channel_id: IdArg, text: Line) -> Posted:
        if channel_id == "gone":
            raise Refusal("not_found", "No such channel.", field="channel_id")
        return Posted(id=require_actor_id() + ":" + text, changed=True)

    register(mcp, post)
    mcp.run(transport="stdio", show_banner=False)
""")


class Posted(BaseModel):
    id: str
    changed: bool


def in_process() -> FastMCP:
    mcp = FastMCP("app")
    mcp.add_middleware(CallerMiddleware(enforce=True))

    @kit_tool(data=Posted)
    def post(channel_id: IdArg, text: Line) -> Posted:
        if channel_id == "gone":
            raise Refusal("not_found", "No such channel.", field="channel_id")
        return Posted(id=f"{channel_id}:{text}", changed=True)

    register(mcp, post)
    return mcp


@pytest.fixture
def stdio_config(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SHARED / "app_kit"), str(SHARED / "world_contract")])}
    return {
        "mcpServers": {
            "app": {
                "command": os.environ.get("APP_KIT_SERVER_PYTHON", sys.executable),
                "args": [str(script)],
                "env": env,
            }
        }
    }


async def both_calls(client: Client, name: str = "post"):
    ok = await client.call_tool(
        name, {"channel_id": "c1", "text": "hi", "caller_actor_id": "priya"}, raise_on_error=False
    )
    refused = await client.call_tool(
        name, {"channel_id": "gone", "text": "hi", "caller_actor_id": "priya"}, raise_on_error=False
    )
    unstamped = await client.call_tool(name, {"channel_id": "c1", "text": "hi"}, raise_on_error=False)
    return ok, refused, unstamped


def check(ok, refused, unstamped, who: str):
    assert ok.is_error is False
    assert ok.structured_content["ok"] is True
    assert ok.structured_content["data"]["id"].endswith(":hi")
    assert refused.is_error is True
    assert refused.structured_content == {
        "ok": False,
        "data": None,
        "error": {"code": "not_found", "message": "No such channel.", "field": "channel_id"},
    }
    assert refused.content[0].text == "Error (not_found): No such channel."
    assert unstamped.is_error is True
    assert unstamped.structured_content["error"]["code"] == "no_caller"
    seen = outcome("app_post", refused.structured_content, refused.content[0].text)
    assert (seen.ok, seen.code) == (False, "not_found"), who


def test_in_process_client():
    async def run():
        async with Client(in_process()) as client:
            return await both_calls(client)

    check(*asyncio.run(run()), "in process")


def test_through_the_gateway_proxy_to_an_in_process_app():
    async def run():
        async with Client(create_proxy(in_process(), name="Gateway")) as client:
            return await both_calls(client)

    check(*asyncio.run(run()), "proxy over memory")


def test_over_stdio_and_through_the_gateway_proxy(stdio_config):
    async def run():
        async with Client(stdio_config) as direct:
            names = [t.name for t in await direct.list_tools()]
            assert any(n.endswith("post") for n in names)
            tool = next(n for n in names if n.endswith("post"))
            first = await both_calls(direct, tool)
        async with Client(create_proxy(stdio_config, name="Gateway")) as proxied:
            tool = next(t.name for t in await proxied.list_tools() if t.name.endswith("post"))
            second = await both_calls(proxied, tool)
        return first, second

    direct, proxied = asyncio.run(run())
    check(*direct, "stdio")
    check(*proxied, "stdio through the proxy")
    assert [r.structured_content for r in direct] == [r.structured_content for r in proxied]
