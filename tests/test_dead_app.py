"""An app that dies mid-run makes the world unhealthy, and the run is recorded as our fault."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from coworker_bench.grader.health import assess
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Task
from coworker_bench.task.run_bundle import RUN_END_PATH

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe"


def world():
    """The world's own code, which needs the world's runtime (runtimes/environment)."""
    pytest.importorskip("fastmcp")
    from coworker_bench.environment import boot, server
    from coworker_bench.environment.coordinator import runtime
    from coworker_bench.environment.gateway import services
    from coworker_bench.environment.gateway.models import MCPSchema

    return boot, server, runtime, services, MCPSchema


async def start_apps(services, MCPSchema, monkeypatch, names):
    """Start `sleep` processes as the world's apps; readiness is skipped, so no port is opened."""

    async def ready(self, service):
        return None

    monkeypatch.setattr(services.AppServiceSupervisor, "_wait_ready", ready)
    supervisor = services.AppServiceSupervisor()
    await supervisor.promote(
        MCPSchema.model_validate(
            {"mcpServers": {name: {"transport": "stdio", "command": "sleep", "args": ["30"]} for name in names}}
        )
    )
    return supervisor


async def settle():
    for _ in range(50):
        await asyncio.sleep(0.02)


def test_an_app_that_dies_after_boot_is_recorded(monkeypatch):
    """The supervisor must keep watching an app after it has answered once, and record one that dies."""
    _, _, _, services, MCPSchema = world()

    async def go():
        supervisor = await start_apps(services, MCPSchema, monkeypatch, ["mail_server", "chat_server"])
        supervisor._services[0].process.kill()
        await settle()
        died = supervisor.died()
        await supervisor.stop()
        return died

    assert asyncio.run(go()) == {"mail_server": -9}


def test_apps_we_stop_are_not_recorded_as_dead(monkeypatch):
    _, _, _, services, MCPSchema = world()

    async def go():
        supervisor = await start_apps(services, MCPSchema, monkeypatch, ["mail_server"])
        await supervisor.stop()
        await settle()
        return supervisor.died()

    assert asyncio.run(go()) == {}


def test_health_fails_when_an_app_died(monkeypatch):
    boot, server, _, services, MCPSchema = world()
    monkeypatch.setattr(boot, "_ready", True)

    async def go():
        supervisor = await start_apps(services, MCPSchema, monkeypatch, ["mail_server"])
        monkeypatch.setattr(server, "get_supervisor", lambda: supervisor)
        healthy = await server.health()
        supervisor._services[0].process.kill()
        await settle()
        dead = await server.health()
        await supervisor.stop()
        return healthy, dead

    healthy, dead = asyncio.run(go())
    assert healthy.status_code == 200
    assert dead.status_code == 503
    assert b"mail_server" in dead.body


def test_the_run_end_carries_the_fault(tmp_path, monkeypatch):
    """run_end.json must say which fault ended the run, not only how the agent stopped, so the grader does not
    see a normal run.
    """
    boot, _, runtime, services, MCPSchema = world()
    coordinator = runtime.Coordinator(root=tmp_path)
    monkeypatch.setattr(boot, "get_coordinator", lambda: coordinator)
    coordinator.record_run_end("stopped")
    assert "world_faults" not in json.loads((tmp_path / runtime.RUN_END_FILENAME).read_text())

    async def go():
        async def ready(self, service):
            return None

        monkeypatch.setattr(services.AppServiceSupervisor, "_wait_ready", ready)
        supervisor = services.AppServiceSupervisor()
        await supervisor.promote(
            MCPSchema.model_validate(
                {"mcpServers": {"mail_server": {"transport": "stdio", "command": "sleep", "args": ["30"]}}}
            ),
            on_died=boot._app_died,
        )
        supervisor._services[0].process.kill()
        await settle()
        await supervisor.stop()

    asyncio.run(go())
    coordinator.record_run_end("stopped")
    assert json.loads((tmp_path / runtime.RUN_END_FILENAME).read_text())["world_faults"] == [
        "app mail_server stopped (exit code -9)"
    ]


@pytest.mark.parametrize("faults, verdict", [(None, "OK"), (["app mail_server stopped (exit code -9)"], "VOID")])
def test_run_health_voids_a_run_with_a_world_fault(faults, verdict):
    """Run health must read a world fault in the run end and void the run, not grade it as the agent's."""
    task = Task.model_validate(json.loads((PROBE / "task.manifest.json").read_text()))
    end = {"reason": "sign_off", "at": "2027-01-05T08:00:00+00:00"}
    if faults:
        end["world_faults"] = faults
    health = assess(task, Run({RUN_END_PATH: json.dumps(end).encode()}))
    assert health.verdict == verdict


def test_a_fault_after_the_run_end_is_written_still_reaches_it(tmp_path):
    """finalize writes run_end.json, then waits for work in flight. An app that dies during that wait must
    still reach the archived run end as a fault, so the run is not scored.
    """
    _, _, runtime, _, _ = world()
    coordinator = runtime.Coordinator(root=tmp_path)
    coordinator.record_run_end("stopped")
    coordinator.record_world_fault("app mail_server stopped (exit code -9)")
    end = json.loads((tmp_path / runtime.RUN_END_FILENAME).read_text())
    assert end["world_faults"] == ["app mail_server stopped (exit code -9)"]
    assert end["reason"] == "stopped"


def test_a_fault_while_the_archive_is_written_reaches_the_archived_run_end(tmp_path, monkeypatch):
    """The archive is written from a worker thread after the run end. An app that dies while the archive is
    being written must still reach the archived run end, so run health does not score the agent.
    """
    import tarfile

    boot, _, runtime, _, _ = world()
    apps_data = tmp_path / "apps_data"
    coordinator = runtime.Coordinator(root=apps_data / ".coordinator")
    monkeypatch.setattr(boot, "get_coordinator", lambda: coordinator)
    monkeypatch.setenv(boot.WORLD_LOGS_ENV, str(tmp_path / "logs"))
    monkeypatch.setattr(boot, "SNAPSHOT_ROOTS", (".apps_data",))
    real_iter = boot._iter_paths
    monkeypatch.setattr(boot, "_iter_paths", lambda _root, prefix: real_iter(apps_data, prefix))
    real_add = boot._add_file
    died: list[str] = []

    def add_then_die(tar, path, arcname):
        real_add(tar, path, arcname)
        if arcname.endswith(runtime.RUN_END_FILENAME) and not died:
            died.append(arcname)  # the app dies once the archive has read run_end.json
            coordinator.record_world_fault("app mail_server stopped (exit code -9)")

    monkeypatch.setattr(boot, "_add_file", add_then_die)
    asyncio.run(boot.write_final_snapshot("stopped"))

    with tarfile.open(tmp_path / "logs" / boot.FINAL_SNAPSHOT_NAME) as tar:
        member = tar.extractfile(f".apps_data/.coordinator/{runtime.RUN_END_FILENAME}")
        end = json.loads(member.read())
    assert died == [f".apps_data/.coordinator/{runtime.RUN_END_FILENAME}"]
    assert end["world_faults"] == ["app mail_server stopped (exit code -9)"]


def test_a_failure_finishing_the_last_actions_is_a_world_fault_and_the_archive_is_still_written(tmp_path, monkeypatch):
    """An error in the coordinator's last scan is recorded as a world fault, and the archive is still written,
    so a finished run always has something to grade.
    """
    import tarfile

    boot, _, runtime, _, _ = world()
    apps_data = tmp_path / "apps_data"
    coordinator = runtime.Coordinator(root=apps_data / ".coordinator")
    monkeypatch.setattr(boot, "get_coordinator", lambda: coordinator)
    monkeypatch.setenv(boot.WORLD_LOGS_ENV, str(tmp_path / "logs"))
    monkeypatch.setattr(boot, "SNAPSHOT_ROOTS", (".apps_data",))
    real_iter = boot._iter_paths
    monkeypatch.setattr(boot, "_iter_paths", lambda _root, prefix: real_iter(apps_data, prefix))

    async def explode():
        raise RuntimeError("the last scan broke")

    monkeypatch.setattr(coordinator, "finish_actions", explode)
    assert asyncio.run(boot.write_final_snapshot("stopped"))["written"] is True

    with tarfile.open(tmp_path / "logs" / boot.FINAL_SNAPSHOT_NAME) as tar:
        end = json.loads(tar.extractfile(f".apps_data/.coordinator/{runtime.RUN_END_FILENAME}").read())
    assert end["reason"] == "stopped"
    assert any("the last scan broke" in fault for fault in end["world_faults"])
