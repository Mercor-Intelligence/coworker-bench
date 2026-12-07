"""A `wait` or `await_next` that hits the hop cap is a world fault the grader sees."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.config.models import ClockConfig, CoordinatorConfig

START = "2027-01-05T08:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"


@pytest.fixture
def ticking_world(tmp_path, monkeypatch):
    """A started world with a scheduled boundary every second, more than the hop cap allows."""
    monkeypatch.setenv("MCP_GATEWAY_URL", "http://127.0.0.1:1/mcp")
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    coordinator.store.config.write(
        CoordinatorConfig(enabled=True, events=[], clock=ClockConfig(mode="virtual", start_time=START, end_time=END))
    )
    coordinator.store.clock.configure("virtual", START, END)
    coordinator._started = True
    base = runtime.datetime.fromisoformat(START)
    for i in range(1, runtime._MAX_HOPS + 50):
        coordinator.store.completions.add(label=f"tick{i}", fire_at=(base + runtime.timedelta(seconds=i)).isoformat())
    return coordinator


def _run_end(coordinator) -> dict:
    return json.loads((coordinator.store.root / runtime.RUN_END_FILENAME).read_text())


@pytest.mark.parametrize("verb", ["wait", "await_next"])
def test_the_hop_cap_reaches_the_run_end(ticking_world, verb):
    coordinator = ticking_world
    if verb == "wait":
        answer = asyncio.run(coordinator.wait(3600))
        assert set(answer) == {"now", "advanced_seconds"}
        assert 0 < answer["advanced_seconds"] < 3600
    else:
        assert asyncio.run(coordinator.await_next())["status"] == "world_fault"
    coordinator.record_run_end("stopped")
    [fault] = _run_end(coordinator)["world_faults"]
    assert fault.startswith(f"hop cap: {verb} ")
    [entry] = [e for e in coordinator.store.observations.timeline.read() if e.kind == "world_fault"]
    assert (entry.reason, entry.verb) == ("hop_cap", verb)
