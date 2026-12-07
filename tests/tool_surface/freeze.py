"""Freeze what each app server shows a caller: its MCP handshake, its tool list, and its error text."""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import os
import signal
import socket
import sys
import tempfile
from pathlib import Path

import httpx
from fastmcp import Client

REPO = Path(__file__).resolve().parents[2]
GOLDEN = Path(__file__).resolve().parent / "golden"
sys.path.insert(0, str(REPO / "src"))
from coworker_bench.compiler.apps import (  # noqa: E402
    _TENANCY_AWARE,
    ACTOR_FS_TENANCY_PATH,
    MCP_SERVERS,
)
from coworker_bench.environment.apps._shared.world_contract.world_contract.caller import (  # noqa: E402
    CALLER_ARG,
    STAMPED_SERVERS,
)

READY_TIMEOUT_S = 120.0
STOP_TIMEOUT_S = 5.0  # src/coworker_bench/environment/gateway/services.py stop()
# Task-dependent values compile fills in per task; fixed here so the surface is comparable.
TASK_ENV = {
    "code": {"CODE_EXEC_ALLOWED_ACTORS": "coordinator,target_agent"},
}


def app_env(app_type: str) -> tuple[str, Path, dict[str, str]]:
    """The server name, cwd and env compile would give this app."""
    name, cwd, env = MCP_SERVERS[app_type]
    env = dict(env)
    if app_type in _TENANCY_AWARE:
        env["ACTOR_FS_TENANCY"] = ACTOR_FS_TENANCY_PATH
    env.update(TASK_ENV.get(app_type, {}))
    return name, Path(cwd), env


def write_mount_table() -> None:
    """The servers refuse to start without the mount table compile writes at ACTOR_FS_TENANCY_PATH."""
    table = Path(ACTOR_FS_TENANCY_PATH)
    table.parent.mkdir(parents=True, exist_ok=True)
    table.write_text(json.dumps({"target_agent": [{"prefix": "/", "physical": "/filesystem"}]}), encoding="utf-8")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def wait_ready(proc: asyncio.subprocess.Process, url: str) -> None:
    deadline = asyncio.get_event_loop().time() + READY_TIMEOUT_S
    async with httpx.AsyncClient() as client:
        while True:
            if proc.returncode is not None:
                raise RuntimeError(f"server exited rc={proc.returncode} before it was ready")
            try:
                await client.get(url, timeout=2.0)
                return
            except httpx.HTTPError:
                if asyncio.get_event_loop().time() > deadline:
                    raise RuntimeError(f"not ready at {url} within {READY_TIMEOUT_S:.0f}s") from None
                await asyncio.sleep(0.25)


async def stop(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM the server's process group, then SIGKILL it after STOP_TIMEOUT_S, as the gateway does."""
    if proc.returncode is not None:
        return
    os.killpg(proc.pid, signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), timeout=STOP_TIMEOUT_S)
    except TimeoutError:
        os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()


def has_required_args(tool: dict) -> bool:
    return bool((tool.get("inputSchema") or {}).get("required"))


async def surface(app_type: str) -> dict:
    name, cwd, env = app_env(app_type)
    if "ACTOR_FS_TENANCY" in env:
        write_mount_table()
    port = free_port()
    proc_env = {**os.environ, **env, "MCP_TRANSPORT": "http", "MCP_PORT": str(port)}
    with tempfile.TemporaryFile() as log:
        proc = await asyncio.create_subprocess_exec(
            "uv",
            "run",
            "python",
            "main.py",
            cwd=cwd,
            env=proc_env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=log,
            start_new_session=True,
        )
        url = f"http://127.0.0.1:{port}/mcp"
        try:
            await wait_ready(proc, url)
            async with Client(url) as client:
                init = client.initialize_result
                listed = [t.model_dump(mode="json", exclude_none=True) for t in await client.list_tools()]
                tools = sorted(listed, key=lambda t: t["name"])
                errors = {}
                stamp = {CALLER_ARG: "target_agent"} if name in STAMPED_SERVERS else {}
                for tool in tools:
                    if not has_required_args(tool):
                        continue
                    result = await client.call_tool_mcp(tool["name"], dict(stamp))
                    errors[tool["name"]] = {
                        "isError": result.isError,
                        "content": [c.model_dump(mode="json", exclude_none=True) for c in result.content],
                    }
        except Exception:
            log.seek(0)
            sys.stderr.write(log.read().decode(errors="replace")[-4000:])
            raise
        finally:
            await stop(proc)
    return {
        "server": name,
        "env": env,
        "initialize": {
            "serverInfo": init.serverInfo.model_dump(mode="json", exclude_none=True),
            "instructions": init.instructions,
            "capabilities": init.capabilities.model_dump(mode="json", exclude_none=True),
        },
        "tool_order": [t["name"] for t in listed],
        "tools": tools,
        "empty_call_errors": errors,
    }


def render(data: dict) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help="regenerate golden/ instead of checking")
    parser.add_argument("apps", nargs="*", help=f"app types (default: all of {', '.join(MCP_SERVERS)})")
    args = parser.parse_args()
    apps = args.apps or list(MCP_SERVERS)
    GOLDEN.mkdir(exist_ok=True)
    changed = []
    for app_type in apps:
        current = render(await surface(app_type))
        golden_path = GOLDEN / f"{app_type}.json"
        if args.write:
            golden_path.write_text(current, encoding="utf-8")
            print(f"wrote {golden_path.relative_to(REPO)}")
            continue
        expected = golden_path.read_text(encoding="utf-8") if golden_path.exists() else ""
        if current != expected:
            changed.append(app_type)
            sys.stdout.writelines(
                difflib.unified_diff(
                    expected.splitlines(keepends=True),
                    current.splitlines(keepends=True),
                    f"golden/{app_type}.json",
                    f"current/{app_type}.json",
                )
            )
        else:
            print(f"{app_type}: unchanged")
    if changed:
        print(f"\nTOOL SURFACE CHANGED: {', '.join(changed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
