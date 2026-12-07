"""The virtual clock never runs backward, and a day that ends before it starts is refused."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from coworker_bench.compiler.coordinator import build_coordinator_config
from coworker_bench.task.model import Task

PROBE = Path(__file__).resolve().parent / "fixtures" / "probe" / "task.manifest.json"


def _task(clock: dict, *, timed_beats: bool = True) -> Task:
    manifest = json.loads(PROBE.read_text())
    manifest["environment"]["clock"] = clock
    if not timed_beats:  # compile refuses a clock with no start_time when any beat has an `at`
        for beat in manifest["environment"].get("events") or []:
            if "at" in (beat.get("trigger") or {}):
                beat["trigger"] = {"onAgentAction": {"does": "tool"}}
        for actor in manifest["actors"]:
            for beat in (actor.get("vca") or {}).get("moves") or []:
                if "at" in (beat.get("trigger") or {}):
                    beat["trigger"] = {"onAgentAction": {"does": "tool"}}
    return Task.model_validate(manifest)


@pytest.mark.parametrize(
    "end_time",
    [
        "2027-01-05T08:00:00+00:00",  # before the start
        "2027-01-05T09:00:00+00:00",  # the start itself
        "2027-01-05T09:00:00",  # the start, written without an offset (read as UTC)
    ],
)
def test_compile_refuses_a_day_that_ends_before_it_starts(end_time):
    task = _task({"mode": "virtual", "start_time": "2027-01-05T09:00:00+00:00", "end_time": end_time})
    with pytest.raises(SystemExit, match="is not after its start_time"):
        build_coordinator_config(task)


def test_compile_accepts_a_day_that_ends_after_it_starts():
    clock = {"mode": "virtual", "start_time": "2027-01-05T09:00:00+00:00", "end_time": "2027-01-05T17:00:00+00:00"}
    assert build_coordinator_config(_task(clock))["clock"] == clock


def test_compile_refuses_a_virtual_day_with_an_end_but_no_start():
    """Compile must refuse a virtual day with an end but no start. Otherwise the world would start the day at
    the wall-clock now() and refuse to boot once that is past end_time, so the task would compile and fail
    later.
    """
    task = _task({"mode": "virtual", "end_time": "2027-01-05T17:00:00+00:00"}, timed_beats=False)
    with pytest.raises(SystemExit, match=r"end_time .* but no start_time"):
        build_coordinator_config(task)


def test_compile_accepts_a_real_clock_or_a_day_with_no_end():
    for clock in ({"mode": "real", "end_time": "2027-01-05T17:00:00+00:00"}, {"mode": "virtual"}):
        assert build_coordinator_config(_task(clock, timed_beats=False))["clock"] == clock


# The world's half needs its runtime.
def _clock(tmp_path):
    pytest.importorskip("fastmcp")
    from coworker_bench.environment.coordinator.clock import ClockStore

    return ClockStore(tmp_path)


def test_boot_refuses_a_day_that_ends_before_it_starts(tmp_path):
    """The clock must refuse a pair of start and end where the end comes first, not start past its own end."""
    with pytest.raises(ValueError, match="is not after its start"):
        _clock(tmp_path).configure(
            "virtual", start_time="2025-01-06T18:00:00+00:00", end_time="2025-01-06T17:00:00+00:00"
        )


def test_advance_never_moves_time_backward(tmp_path):
    """An advance must never move time backward. A clock standing past its end must stay where it is."""
    clock = _clock(tmp_path)
    clock.configure("virtual", start_time="2025-01-06T16:00:00+00:00", end_time="2025-01-06T17:00:00+00:00")
    # A clock written past its horizon by hand: advance must hold it where it is.
    state = clock.read().model_copy(update={"virtual_now": "2025-01-06T18:00:00+00:00"})
    clock._write(state)
    clock.advance(60)
    assert clock.now() == datetime.fromisoformat("2025-01-06T18:00:00+00:00")


def test_advance_still_stops_at_the_end_of_the_day(tmp_path):
    clock = _clock(tmp_path)
    clock.configure("virtual", start_time="2025-01-06T16:59:00+00:00", end_time="2025-01-06T17:00:00+00:00")
    clock.advance(600)
    assert clock.now() == datetime.fromisoformat("2025-01-06T17:00:00+00:00")


def test_a_clock_can_name_the_worlds_time_zone():
    """The world's IANA zone travels with its clock, so apps read a zoneless wall time across a daylight-saving
    change correctly. The clock must carry the zone, not only its start's fixed offset.
    """
    clock = {
        "mode": "virtual",
        "start_time": "2025-03-07T09:00:00-05:00",
        "end_time": "2025-03-07T17:00:00-05:00",
        "time_zone": "America/New_York",
    }
    assert build_coordinator_config(_task(clock))["clock"] == clock


def test_a_clock_time_zone_that_is_no_zone_is_refused():
    clock = {"mode": "virtual", "start_time": "2025-03-07T09:00:00-05:00", "time_zone": "EST-ish"}
    with pytest.raises(ValueError, match="not an IANA time zone"):
        _task(clock)


def test_the_world_clock_file_carries_the_time_zone(tmp_path):
    pytest.importorskip("fastmcp")
    from coworker_bench.environment.coordinator.clock import ClockStore

    store = ClockStore(tmp_path)
    store.configure("virtual", "2025-03-07T09:00:00-05:00", None, "America/New_York")
    assert json.loads((tmp_path / "clock.json").read_text())["time_zone"] == "America/New_York"
    store.advance(60)
    assert store.read().time_zone == "America/New_York"
