"""Freeze what each caller sees through the gateway once a whole world is booted."""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FIXTURE = HERE / "fixtures" / "larkspur-proof-run"
GOLDEN = HERE / "golden" / "gateway.json"
GATEWAY = "http://127.0.0.1:8080"
# No bearer is how the target agent connects; a coworker sends its actor id.
CALLERS = {"agent (no bearer)": None, "target_agent": "target_agent", "dana_vca (coworker)": "dana_vca"}
BOOT_TIMEOUT_S = 300
STOP_TIMEOUT_S = 10


ISOLATED_ENV = "CB_TOOL_SURFACE_ISOLATED"
WORLD_ROOTS = ("/filesystem", "/.apps_data")


def isolate() -> None:
    """Re-exec this script in a private mount namespace with empty tmpfs world roots."""
    if os.environ.get(ISOLATED_ENV) == "1":
        return
    mounts = " && ".join(f"mount -t tmpfs tmpfs {root}" for root in WORLD_ROOTS)
    os.execvpe(
        "unshare",
        ["unshare", "-m", "sh", "-c", f'{mounts} && exec "$@"', "sh", sys.executable, *sys.argv],
        {**os.environ, ISOLATED_ENV: "1"},
    )


def fresh_roots() -> None:
    """Mount new empty tmpfs world roots over the current ones (inside isolate()'s namespace only)."""
    if os.environ.get(ISOLATED_ENV) != "1":
        raise RuntimeError("fresh_roots() outside isolate() would mount over the host's world roots")
    for root in WORLD_ROOTS:
        subprocess.run(["mount", "-t", "tmpfs", "tmpfs", root], check=True)


def start_gateway(world_logs: str | None = None) -> subprocess.Popen:
    """Boot the fixture on empty world roots and return once the world reports healthy."""
    fresh_roots()
    proc = subprocess.Popen(
        [
            "uv",
            "run",
            "--project",
            "/app/runtimes/environment",
            "uvicorn",
            "coworker_bench.environment.server:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8080",
        ],
        cwd="/app",
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env={
            **os.environ,
            "PORT": "8080",
            "PYTHONPATH": "/app/src",
            "CB_WORLD_DIR": str(FIXTURE),
            "CB_WORLD_LOGS": world_logs or tempfile.mkdtemp(),
        },
    )
    deadline = time.monotonic() + BOOT_TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"the world exited rc={proc.returncode} while booting")
        try:
            if httpx.get(f"{GATEWAY}/health", timeout=2).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    stop(proc)
    raise RuntimeError(f"the world did not report healthy within {BOOT_TIMEOUT_S}s")


def stop(proc: subprocess.Popen) -> None:
    """The gateway's process group: uvicorn plus every app service it spawned."""
    if proc.poll() is not None:
        return
    os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


async def tools_for(bearer: str | None) -> list[dict]:
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    async with Client(StreamableHttpTransport(f"{GATEWAY}/mcp/", headers=headers)) as client:
        return [t.model_dump(mode="json", exclude_none=True) for t in await client.list_tools()]


async def surface() -> dict:
    out = {}
    for label, bearer in CALLERS.items():
        listed = await tools_for(bearer)
        out[label] = {"tool_order": [t["name"] for t in listed], "tools": sorted(listed, key=lambda t: t["name"])}
    return out


def render(data: dict) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help="regenerate golden/gateway.json")
    args = parser.parse_args()
    isolate()
    if _listening():
        raise SystemExit(f"a gateway is already running at {GATEWAY}; stop it first")
    gateway = start_gateway()
    try:
        current = render(asyncio.run(surface()))
    finally:
        stop(gateway)
    if args.write:
        GOLDEN.write_text(current, encoding="utf-8")
        print(f"wrote {GOLDEN.relative_to(REPO)}")
        return 0
    expected = GOLDEN.read_text(encoding="utf-8") if GOLDEN.exists() else ""
    if current == expected:
        print("gateway: unchanged")
        return 0
    sys.stdout.writelines(
        difflib.unified_diff(
            expected.splitlines(keepends=True),
            current.splitlines(keepends=True),
            "golden/gateway.json",
            "current/gateway.json",
        )
    )
    print("\nGATEWAY SURFACE CHANGED", file=sys.stderr)
    return 1


def _listening() -> bool:
    try:
        httpx.get(f"{GATEWAY}/health", timeout=2)
        return True
    except httpx.HTTPError:
        return False


if __name__ == "__main__":
    sys.exit(main())
