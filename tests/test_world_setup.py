"""How the world container starts: a retried trial starts clean, and the healthcheck waits long enough."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "harbor" / "templates"


def world():
    """The world's own code, which needs the world's runtime (runtimes/environment)."""
    pytest.importorskip("fastmcp")
    from coworker_bench.environment import boot, server
    from coworker_bench.environment.coordinator import runtime

    return boot, server, runtime


@pytest.fixture
def logs(tmp_path, monkeypatch):
    path = tmp_path / "world-logs"
    path.mkdir()
    monkeypatch.setenv("CB_WORLD_LOGS", str(path))
    monkeypatch.setenv("CB_WORLD_DIR", str(tmp_path / "world"))
    return path


def test_a_retry_does_not_find_the_previous_attempts_snapshot(logs, tmp_path, monkeypatch):
    """A retry must not find the previous attempt's snapshot. Harbor keeps the log volume on a retry, so the
    write-once check must not treat attempt 1's snapshot as attempt 2's, which would be graded on it.
    """
    boot, server, runtime = world()
    monkeypatch.setenv("MCP_GATEWAY_URL", "http://127.0.0.1:1/mcp")
    monkeypatch.setattr(server, "get_coordinator", lambda: runtime.Coordinator(root=tmp_path / "coordinator"))
    for name in ("final_snapshot.tar.gz", "final_snapshot.tar.part", ".ready"):
        (logs / name).write_text("attempt 1")

    async def no_boot(app, world_dir):
        return None

    monkeypatch.setattr(boot, "boot", no_boot)

    async def start_and_stop():
        async with server.lifespan(server.app):
            pass

    asyncio.run(start_and_stop())
    assert sorted(p.name for p in logs.iterdir()) == []


def test_finalize_is_refused_while_the_world_boots(logs, tmp_path, monkeypatch):
    """A finalize during boot must be refused. It would archive a half-seeded world and freeze the graded
    state.
    """
    boot, server, runtime = world()
    from fastapi import HTTPException

    monkeypatch.setenv("MCP_GATEWAY_URL", "http://127.0.0.1:1/mcp")
    runtime.set_coordinator_for_tests(runtime.Coordinator(root=tmp_path / "coordinator"))
    monkeypatch.setattr(boot, "_write_archive", lambda part: part.write_bytes(b"half a world"))
    monkeypatch.setattr(boot, "_ready", False)
    try:
        with pytest.raises(HTTPException) as refused:
            asyncio.run(server.finalize(None))
        assert refused.value.status_code == 503
        assert not (logs / "final_snapshot.tar.gz").exists()
        monkeypatch.setattr(boot, "_ready", True)
        assert asyncio.run(server.finalize(None))["written"] is True
    finally:
        runtime.set_coordinator_for_tests(None)


def test_a_boot_failure_says_why_in_the_shared_log(logs, monkeypatch):
    """A boot failure must give its reason in the shared log, not only the world's own log, which goes away
    with its container.
    """
    boot, server, _ = world()

    async def broken(app, world_dir):
        raise RuntimeError("container_setup failed with exit code 3")

    monkeypatch.setattr(boot, "boot", broken)
    monkeypatch.setattr(server.os, "kill", lambda pid, sig: None)
    asyncio.run(server._boot(server.app, logs))
    assert "container_setup failed with exit code 3" in (logs / "boot.log").read_text()


def _seconds(text: str, key: str) -> float:
    value = re.search(rf"^\s*{key}\s*[:=]\s*\"?([0-9.]+)(s?)\"?", text, re.MULTILINE)
    assert value, key
    return float(value.group(1))


def test_the_healthcheck_waits_as_long_as_harbor_does():
    """The healthcheck must wait as long as Harbor does. container_setup.sh alone may take 25 minutes and
    Harbor waits 30 for the world to start, so the healthcheck must not give up after about 12.
    """
    compose = (TEMPLATES / "docker-compose.yaml").read_text()
    task = (TEMPLATES / "task.toml").read_text()
    harbor_start_window = _seconds(task, "build_timeout_sec")
    assert _seconds(compose, "start_period") >= harbor_start_window
