"""The virtual clock logs each value it takes with the wall time it took it, so an app can tell what the
world's time was when a file was written.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

pytest.importorskip("fastmcp")  # the coordinator runs in the world's runtime

from coworker_bench.environment.coordinator.clock import CLOCK_STEPS_FILENAME, ClockStore


def _steps(tmp_path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / CLOCK_STEPS_FILENAME).read_text().splitlines()]


def test_each_virtual_clock_value_is_logged_with_the_wall_time_it_began(tmp_path):
    store = ClockStore(tmp_path)
    before = datetime.now(UTC)
    store.configure("virtual", start_time="2027-01-05T09:00:00+00:00", end_time="2027-01-05T18:00:00+00:00")
    store.advance(3600)
    store.advance(0)  # no move, no new step
    after = datetime.now(UTC)
    steps = _steps(tmp_path)
    assert [s["virtual_now"] for s in steps] == ["2027-01-05T09:00:00+00:00", "2027-01-05T10:00:00+00:00"]
    walls = [datetime.fromisoformat(s["wall_time"]) for s in steps]
    assert before <= walls[0] <= walls[1] <= after


def test_a_real_time_clock_logs_no_steps(tmp_path):
    ClockStore(tmp_path).configure("real")
    assert not (tmp_path / CLOCK_STEPS_FILENAME).exists()
