"""The gateway: one MCP endpoint at /mcp in front of every app, with the coordinator's middleware
on every call."""

import asyncio
import time

from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from fastmcp import Client as FastMCPClient
from fastmcp import FastMCP
from fastmcp.server import create_proxy
from fastmcp.server.http import StarletteWithLifespan
from loguru import logger

from coworker_bench.environment.coordinator.middleware import CoordinatorToolCallMiddleware
from coworker_bench.environment.utils.tool_names import tool_counts_by_server

from .models import (
    MCPSchema,
    ServerReadinessDetails,
)
from .state import set_mcp_lifespan_manager


class MCPReadinessError(Exception):
    """MCP servers failed the readiness check."""

    failed_servers: dict[str, ServerReadinessDetails]
    message: str

    def __init__(
        self,
        failed_servers: dict[str, ServerReadinessDetails],
        message: str | None = None,
    ):
        self.failed_servers = failed_servers
        server_list = ", ".join(failed_servers.keys())
        self.message = message or f"MCP servers not ready after 5 min: {server_list}"
        super().__init__(self.message)


def _build_mcp_app_with_proxy(
    config: MCPSchema,
) -> tuple[StarletteWithLifespan, FastMCP]:

    if not config.mcpServers:
        mcp_server = FastMCP(
            name="Gateway",
            middleware=[CoordinatorToolCallMiddleware()],
        )
        mcp_app = mcp_server.http_app(path="/")
        return mcp_app, mcp_server

    # FastMCP's config parser rejects keys with null values, so pass only set fields.
    config_dict = config.model_dump(exclude_none=True)
    mcp_proxy = create_proxy(
        config_dict,
        name="Gateway",
        middleware=[CoordinatorToolCallMiddleware()],
    )

    # Root at "/" so the mounted URL is /mcp.
    mcp_app = mcp_proxy.http_app(path="/")

    return mcp_app, mcp_proxy


async def warm_and_check_gateway(
    mcp_proxy: FastMCP,
    expected_servers: list[str],
    max_wait_seconds: float = 300.0,
    retry_interval: float = 1.0,
) -> int:
    """Call list_tools() until every expected server has contributed a tool; return the tool count.

    Raises MCPReadinessError if any server has none within `max_wait_seconds`.
    """
    start_time = time.perf_counter()
    deadline = start_time + max_wait_seconds
    attempts = 0
    last_error: str = ""
    missing_servers: set[str] = set(expected_servers)
    servers_with_tools: dict[str, int] = {}

    while True:
        attempts += 1
        remaining = deadline - time.perf_counter()

        if remaining <= 0:
            last_error = "Timeout"
            break

        try:
            async with asyncio.timeout(remaining):
                async with FastMCPClient(mcp_proxy) as client:
                    tools = await client.list_tools()
                    tool_names = [t.name for t in tools]

                servers_with_tools = tool_counts_by_server(tool_names, expected_servers)

                missing_servers = set(expected_servers) - set(servers_with_tools.keys())

                if not missing_servers:
                    elapsed = time.perf_counter() - start_time
                    total_tools = len(tools)
                    logger.info(
                        f"Gateway ready after {elapsed:.1f}s: {total_tools} tools from {len(expected_servers)} servers"
                    )
                    for server, count in sorted(servers_with_tools.items()):
                        logger.info(f"  - {server}: {count} tools")
                    return total_tools

                elapsed = time.perf_counter() - start_time
                ready_list = ", ".join(f"{s} ({c} tools)" for s, c in servers_with_tools.items())
                missing_list = ", ".join(missing_servers)
                if ready_list:
                    logger.debug(
                        f"Attempt {attempts} ({elapsed:.1f}s): Ready: [{ready_list}], Waiting: [{missing_list}]"
                    )
                else:
                    logger.debug(f"Attempt {attempts} ({elapsed:.1f}s): Waiting for all servers")

        except TimeoutError:
            last_error = "Timeout"
            break

        except Exception as e:
            elapsed = time.perf_counter() - start_time
            last_error = str(e)
            logger.debug(f"Attempt {attempts} ({elapsed:.1f}s): Gateway connection failed: {e}")

        await asyncio.sleep(retry_interval)

    elapsed = time.perf_counter() - start_time
    failed_servers: dict[str, ServerReadinessDetails] = {}

    for server in missing_servers:
        error_msg = f"No tools found after {elapsed:.1f}s"
        if last_error:
            error_msg += f" (last error: {last_error})"
        failed_servers[server] = ServerReadinessDetails(
            error=error_msg,
            attempts=attempts,
        )
        logger.warning(f"Server '{server}' FAILED after {attempts} attempt(s) ({elapsed:.1f}s): {error_msg}")

    for server, count in servers_with_tools.items():
        logger.info(f"Server '{server}' ready after {attempts} attempt(s) ({elapsed:.1f}s): {count} tools")

    failed_count = len(failed_servers)
    ready_count = len(servers_with_tools)
    logger.error(f"MCP readiness check failed: {failed_count} server(s) not ready ({ready_count} server(s) ready)")
    raise MCPReadinessError(failed_servers)


async def mount_gateway(config: MCPSchema, app: FastAPI) -> FastMCP:
    """Build the gateway over `config`, mount it at /mcp, and return once every app lists its tools."""
    mcp_app, mcp_proxy = _build_mcp_app_with_proxy(config)
    lifespan = LifespanManager(mcp_app)
    _ = await lifespan.__aenter__()
    set_mcp_lifespan_manager(lifespan)
    app.mount("/mcp", mcp_app)
    if config.mcpServers:
        await asyncio.sleep(1.0)
        _ = await warm_and_check_gateway(mcp_proxy, list(config.mcpServers))
    return mcp_proxy
