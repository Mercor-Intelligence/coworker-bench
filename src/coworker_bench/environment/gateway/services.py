"""Run the stdio-declared app servers once each as long-lived HTTP services.

Under FastMCP's proxy a stdio connection is a process spawn per MCP session, so every short-lived
session would respawn the apps and lose their in-memory state. `promote()` spawns each app at boot and
`stop()` terminates them at shutdown.
"""

from __future__ import annotations

import asyncio
import os
import socket
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
from loguru import logger

from coworker_bench.environment.gateway.models import MCPSchema, MCPServerConfig

_READY_TIMEOUT_S = 90.0
_POLL_INTERVAL_S = 0.25


def _free_port() -> int:
    """A loopback port nothing is listening on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class _Service:
    name: str
    port: int
    process: asyncio.subprocess.Process


@dataclass
class AppServiceSupervisor:
    """Owns the world's app-server processes."""

    _services: list[_Service] = field(default_factory=list)
    # Apps that exited on their own after they were ready. Not the agent's fault.
    _died: dict[str, int] = field(default_factory=dict)
    _watchers: set[asyncio.Task[None]] = field(default_factory=set)
    _on_died: Callable[[str, int], None] | None = None

    def died(self) -> dict[str, int]:
        """Apps that stopped on their own after boot, with their exit codes."""
        return dict(self._died)

    async def promote(self, request: MCPSchema, on_died: Callable[[str, int], None] | None = None) -> MCPSchema:
        """Spawn every stdio server as an HTTP service; return the url-based config.

        On any failure every service started so far is stopped, never a half-promoted config.
        `on_died(name, exit code)` is called if a service later exits on its own.
        """
        self._on_died = on_died
        promoted = request.model_copy(deep=True)
        try:
            for name, cfg in promoted.mcpServers.items():
                if cfg.transport != "stdio":
                    continue
                url = await self._start_service(name, cfg)
                promoted.mcpServers[name] = MCPServerConfig(transport="http", url=url)
        except Exception:
            await self.stop()
            raise
        return promoted

    async def _start_service(self, name: str, cfg: MCPServerConfig) -> str:
        if not cfg.command:
            raise ValueError(f"app service {name!r}: stdio config has no command")
        # Apps bind 127.0.0.1 only: a port bound to every interface is reachable from the agent's container.
        port = _free_port()
        env = {**os.environ, **(cfg.env or {}), "MCP_TRANSPORT": "http", "MCP_PORT": str(port)}
        logger.info(
            f"app service {name!r}: starting {cfg.command} on port {port}" + (f" (cwd={cfg.cwd})" if cfg.cwd else "")
        )
        process = await asyncio.create_subprocess_exec(
            cfg.command,
            *(cfg.args or []),
            cwd=cfg.cwd or None,
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=None,
        )
        service = _Service(name=name, port=port, process=process)
        self._services.append(service)
        await self._wait_ready(service)
        watcher = asyncio.create_task(self._watch(service))
        self._watchers.add(watcher)
        watcher.add_done_callback(self._watchers.discard)
        return f"http://127.0.0.1:{port}/mcp"

    async def _watch(self, service: _Service) -> None:
        """Record the app's exit, unless `stop()` asked for it."""
        code = await service.process.wait()
        if any(s is service for s in self._services):
            self._died[service.name] = code
            logger.error(
                f"app service {service.name!r} exited rc={code} after it was ready; "
                "the world is no longer healthy (its stderr is in the container log)"
            )
            if self._on_died is not None:
                self._on_died(service.name, code)

    async def _wait_ready(self, service: _Service) -> None:
        """Poll until the port answers HTTP (any status)."""
        deadline = asyncio.get_event_loop().time() + _READY_TIMEOUT_S
        async with httpx.AsyncClient() as client:
            while True:
                if service.process.returncode is not None:
                    raise RuntimeError(
                        f"app service {service.name!r} exited rc={service.process.returncode} "
                        f"before becoming ready (its stderr is in the container log)"
                    )
                try:
                    await client.get(f"http://127.0.0.1:{service.port}/mcp", timeout=2.0)
                    logger.info(f"app service {service.name!r} ready on port {service.port}")
                    return
                except httpx.HTTPError:
                    if asyncio.get_event_loop().time() > deadline:
                        raise RuntimeError(
                            f"app service {service.name!r} not ready on port "
                            f"{service.port} within {_READY_TIMEOUT_S:.0f}s"
                        ) from None
                    await asyncio.sleep(_POLL_INTERVAL_S)

    async def stop(self) -> None:
        """Terminate, wait 5s, then kill. The list is emptied first so the watchers know the exits were asked for."""
        services, self._services = self._services, []
        for s in services:
            if s.process.returncode is not None:
                continue
            s.process.terminate()
        for s in services:
            if s.process.returncode is not None:
                continue
            try:
                await asyncio.wait_for(s.process.wait(), timeout=5.0)
            except TimeoutError:
                logger.warning(f"app service {s.name!r} ignored SIGTERM; killing")
                s.process.kill()
                await s.process.wait()
        if services:
            logger.info(f"stopped {len(services)} app service(s)")


_supervisor = AppServiceSupervisor()


def get_supervisor() -> AppServiceSupervisor:
    return _supervisor
