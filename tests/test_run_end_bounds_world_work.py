"""After the run end, the world finishes what it is doing and starts nothing new, and it records every fault."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.compiler.coordinator import VCA_TURN_TIMEOUT_SECONDS
from coworker_bench.environment import boot, server
from coworker_bench.environment.coordinator import lifecycle, runtime, utils
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.events.models import (
    EventDefinition,
    InvokeAgentAction,
)
from coworker_bench.grader.health import assess
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Task
from coworker_bench.task.run_bundle import RUN_END_PATH

START = "2027-01-05T08:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"
PROBE = Task.model_validate(json.loads((Path(__file__).parent / "fixtures/probe/task.manifest.json").read_text()))


def test_the_snapshot_waits_as_long_as_a_coworker_turn_may_run():
    assert boot.QUIESCE_TIMEOUT_SECONDS >= VCA_TURN_TIMEOUT_SECONDS + runtime._KILL_GRACE_SECONDS
    assert runtime._KILL_GRACE_SECONDS == lifecycle.KILL_GRACE_SECONDS


def _coordinator(tmp_path, monkeypatch, labels) -> runtime.Coordinator:
    c = runtime.Coordinator(root=tmp_path / "coordinator")
    config = CoordinatorConfig.model_construct(
        enabled=True,
        agents={"bob_vca": SimpleNamespace(actor_id="bob_vca")},
        deliveries=None,
        checkpoints=[],
        events=[],
    )
    monkeypatch.setattr(c.store.config, "read", lambda: config)
    c.store.clock.configure("virtual", START, END)
    for label in labels:
        c.store.completions.add(
            label=label,
            fire_at=START,
            event_id=label.split(":")[0],
            action=InvokeAgentAction(action_id=label, actor_id="bob_vca", timeout_seconds=60),
        )
    return c


def _outcomes(c) -> list[tuple]:
    return [(ev.label, ev.outcome) for ev in c.store.observations.timeline.read() if ev.kind == "wake_outcome"]


def test_an_agent_that_leaves_mid_wait_leaves_one_turn_running_not_a_queue(tmp_path, monkeypatch):
    """Scaled down: each turn takes 0.6 s and the snapshot waits 1.0 s, room for one turn but not two. The
    agent's deadline fires while the first of two due turns of one coworker runs.
    """
    monkeypatch.setenv("MCP_GATEWAY_URL", "http://127.0.0.1:1/mcp")
    monkeypatch.setenv(boot.WORLD_LOGS_ENV, str(tmp_path / "logs"))
    monkeypatch.setattr(boot, "QUIESCE_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(boot, "_write_archive", lambda part: part.write_bytes(b"x"))
    c = _coordinator(tmp_path, monkeypatch, ["e1:first", "e2:second"])
    runtime.set_coordinator_for_tests(c)
    ran: list[str] = []

    async def healthy_turn(event_id, action, completion_id):
        ran.append(action.action_id)
        await asyncio.sleep(0.6)
        return "completed", {}

    monkeypatch.setattr(c, "_run_coworker_wake", healthy_turn)

    async def go():
        async def agents_wait():  # the `wait` the agent's runner gave up on
            async with c.working():
                await c._fire_due_completions()

        call = asyncio.create_task(agents_wait())
        await asyncio.sleep(0.1)
        await boot.write_final_snapshot("timeout")
        await call

    try:
        asyncio.run(go())
    finally:
        runtime.set_coordinator_for_tests(None)
    end = json.loads((c.store.root / runtime.RUN_END_FILENAME).read_text())
    assert ran == ["e1:first"]
    assert "world_faults" not in end, end
    assert ("e2:second", lifecycle.RUN_ENDED) in _outcomes(c)
    health = assess(PROBE, Run({RUN_END_PATH: json.dumps(end).encode()}))
    assert health.verdict == "OK", health.reasons


def test_an_event_move_after_the_run_end_does_not_start_a_turn(tmp_path, monkeypatch):
    c = _coordinator(tmp_path, monkeypatch, [])
    started: list[str] = []

    async def turn(*a, **k):
        started.append("turn")
        return "completed", {}

    monkeypatch.setattr(c, "_run_coworker_wake", turn)
    c.record_run_end("timeout")
    action = InvokeAgentAction(action_id="mv", actor_id="bob_vca", timeout_seconds=60)
    event = EventDefinition.model_construct(event_id="mv", actions=[action])
    dispatch = asyncio.run(c._run_event_action(event, action))
    assert (dispatch.status, dispatch.output) == ("skipped", {"reason": lifecycle.RUN_ENDED})
    assert started == []


def test_one_raise_does_not_drop_the_rest_of_a_lane(tmp_path, monkeypatch):
    c = _coordinator(tmp_path, monkeypatch, ["e1:first", "e2:second"])
    ran: list[str] = []

    async def dispatch(completion):
        ran.append(completion.label)
        if completion.label == "e1:first":
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(c, "_dispatch_completion", dispatch)
    fired = asyncio.run(c._fire_due_completions())
    assert fired == ["e1:first", "e2:second"]
    assert ran == ["e1:first", "e2:second"]
    assert ("e1:first", "dispatch_error") in _outcomes(c)
    assert c.world_fault_count == 1 and "e1:first" in c._world_faults[0]


def test_a_wake_outcome_the_timeline_cannot_write_is_a_world_fault(tmp_path):
    c = runtime.Coordinator(root=tmp_path / "coordinator")
    c.store.observations.timeline.path.mkdir(parents=True)  # every append now fails
    c._timeline("vca_spawn", actor_id="bob_vca")  # a diagnostic line: only logged
    assert c.world_fault_count == 0
    c._timeline("wake_outcome", outcome="dispatch_error", completion_id=7, actor_id="bob_vca", label="e1:a")
    assert c.world_fault_count == 1
    c.record_run_end("timeout")
    end = json.loads((c.store.root / runtime.RUN_END_FILENAME).read_text())
    health = assess(PROBE, Run({RUN_END_PATH: json.dumps(end).encode()}))
    assert health.verdict == "VOID"
    assert any("could not record a coworker turn's outcome" in r for r in health.reasons)


def test_a_write_cut_short_leaves_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "delivery_cursor.json"
    utils.write_text_atomic(path, '{"cursor": 5}')
    real = Path.write_text

    def torn(self, text, *a, **k):
        real(self, text[:3], *a, **k)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", torn)
    with pytest.raises(OSError):
        utils.write_text_atomic(path, '{"cursor": 9}')
    monkeypatch.undo()
    assert json.loads(path.read_text()) == {"cursor": 5}


def test_the_coordinators_small_state_files_are_written_atomically(tmp_path, monkeypatch):
    c = runtime.Coordinator(root=tmp_path / "coordinator")
    written: list[str] = []
    monkeypatch.setattr(
        runtime,
        "write_text_atomic",
        lambda path, text: (written.append(path.name), utils.write_text_atomic(path, text)),
    )
    c._move_cursor("bob_vca", 3)
    c._write_wake_context("bob_vca", [])
    c._baseline_target_cursor(SimpleNamespace())
    asyncio.run(c.sign_off())
    assert sorted(written) == ["delivery_cursor.json", "delivery_cursor.json", "signed_off.json", "wake_context.json"]


@pytest.mark.parametrize("asked", [None, 100_000])
def test_a_turn_never_runs_longer_than_the_compiled_cap(tmp_path, monkeypatch, asked):
    c = _coordinator(tmp_path, monkeypatch, [])
    seen: list[int | None] = []

    async def turn(vca, action, event_id, completion_id, arrivals=None):
        seen.append(action.timeout_seconds)
        return SimpleNamespace(status="completed", run_id="r", error=None, in_history=True)

    monkeypatch.setattr(c, "_run_coworker_turn", turn)
    action = InvokeAgentAction.model_construct(
        action_id="a", actor_id="bob_vca", timeout_seconds=asked, delay_seconds=0, directive=None
    )
    asyncio.run(c._run_coworker_wake("e1", action, None))
    assert seen == [lifecycle.TURN_TIMEOUT_SECONDS]


def test_a_running_coordinator_refuses_a_second_config(tmp_path):
    c = runtime.Coordinator(root=tmp_path / "coordinator")
    c._started = True
    with pytest.raises(RuntimeError, match="already running"):
        asyncio.run(c.start(mcp_proxy=None, config=CoordinatorConfig(enabled=False)))


def test_a_cancelled_boot_stops_its_hook(tmp_path):
    pid_file = tmp_path / "pid"

    async def go():
        hook = asyncio.create_task(boot.run_hook("container_setup", f"echo $$ > {pid_file}; exec sleep 30"))
        while not pid_file.exists() or not pid_file.read_text().strip():
            await asyncio.sleep(0.05)
        hook.cancel()
        with pytest.raises(asyncio.CancelledError):
            await hook
        return int(pid_file.read_text())

    pid = asyncio.run(go())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        if Path(f"/proc/{pid}/stat").is_file() and Path(f"/proc/{pid}/stat").read_text().split()[2] == "Z":
            return
        time.sleep(0.1)
    pytest.fail("the hook kept running after its boot was cancelled")


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    return stat.is_file() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"


def _hook_with_a_child(tmp_path: Path) -> tuple[str, Path]:
    child = tmp_path / "child"
    return f"sleep 60 & echo $! > {child}; wait", child


async def _child_pid(child: Path) -> int:
    while not child.exists() or not child.read_text().strip():
        await asyncio.sleep(0.05)
    return int(child.read_text())


def test_a_cancelled_boot_stops_the_processes_its_hook_started(tmp_path):
    command, child = _hook_with_a_child(tmp_path)

    async def go():
        hook = asyncio.create_task(boot.run_hook("container_setup", command))
        pid = await _child_pid(child)
        hook.cancel()
        with pytest.raises(asyncio.CancelledError):
            await hook
        return pid

    pid = asyncio.run(go())
    try:
        for _ in range(20):  # SIGKILL lands at once; this only allows for a slow machine
            if _gone(pid):
                return
            time.sleep(0.05)
        pytest.fail("a process the hook started kept running after its boot was cancelled")
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, 9)


def test_a_hook_that_times_out_is_stopped_with_the_processes_it_started(tmp_path, monkeypatch):
    command, child = _hook_with_a_child(tmp_path)
    monkeypatch.setattr(boot, "HOOK_TIMEOUT_SECONDS", 0.5)
    pid = None

    async def go():
        nonlocal pid
        hook = asyncio.create_task(boot.run_hook("container_setup", command))
        pid = await _child_pid(child)
        await hook

    try:
        with pytest.raises(RuntimeError, match="timed out"):
            asyncio.run(go())
        for _ in range(20):
            if _gone(pid):
                return
            time.sleep(0.05)
        pytest.fail("a process the hook started kept running after the hook timed out")
    finally:
        if pid is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, 9)


def test_shutdown_waits_for_a_cancelled_boot(tmp_path, monkeypatch):
    order: list[str] = []

    async def slow_boot(app, world):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)  # the hook being stopped
            order.append("boot stopped")
            raise

    class Stops:
        async def stop(self):
            order.append("teardown")

    monkeypatch.setenv(boot.WORLD_DIR_ENV, str(tmp_path))
    monkeypatch.setattr(server.boot, "boot", slow_boot)
    monkeypatch.setattr(server.boot, "clear_previous_attempt", lambda: None)
    monkeypatch.setattr(server, "setup_logger", lambda: None)
    monkeypatch.setattr(server, "teardown_logger", lambda: asyncio.sleep(0))
    monkeypatch.setattr(server, "get_coordinator", Stops)
    monkeypatch.setattr(server, "get_supervisor", Stops)
    monkeypatch.setattr(server, "get_mcp_lifespan_manager", lambda: None)

    async def go():
        async with server.lifespan(server.app):
            await asyncio.sleep(0.05)

    asyncio.run(go())
    assert order[0] == "boot stopped", order
