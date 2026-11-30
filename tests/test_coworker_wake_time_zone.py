"""A scheduled coworker turn is told the time in the world's zone, the one the apps show."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.agents.models import AgentRunRecord
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.events.models import InvokeAgentAction
from coworker_bench.environment.coordinator.vca_prompt import build_vca_wake_message

END = "2027-03-20T00:00:00+00:00"


class Stop(Exception):
    pass


def told_at(tmp_path, monkeypatch, start, zone, advance=0):
    """The wake text a scheduled turn gets when the clock stands `advance` seconds after `start`."""
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    config = CoordinatorConfig.model_construct(enabled=True, agents={}, deliveries=None, checkpoints=[], events=[])
    monkeypatch.setattr(coordinator.store.config, "read", lambda: config)
    coordinator.store.clock.configure("virtual", start, END, time_zone=zone)
    coordinator.store.clock.advance(advance)
    seen = {}

    def capture(**kwargs):
        seen.update(kwargs)
        raise Stop

    monkeypatch.setattr(coordinator.store.agent_configs, "prepare_agent_run", capture)
    vca = SimpleNamespace(actor_id="bob_vca")
    action = InvokeAgentAction(action_id="a", actor_id="bob_vca", directive="Send the line.")
    record = AgentRunRecord(run_id="run_x", status="running", started_at="t")
    with pytest.raises(Stop):
        asyncio.run(coordinator._run_vca_command(vca, action, record, "exact"))
    return build_vca_wake_message("Send the line.", "exact", seen["now"])


def test_the_coworker_is_told_the_worlds_local_time(tmp_path, monkeypatch):
    text = told_at(tmp_path, monkeypatch, "2027-03-09T13:30:00+00:00", "America/New_York")
    assert "Tuesday 9 March 2027, 08:30" in text, text


def test_the_time_follows_a_daylight_saving_change_in_the_day(tmp_path, monkeypatch):
    before = told_at(tmp_path / "a", monkeypatch, "2027-03-14T06:30:00+00:00", "America/New_York")
    after = told_at(tmp_path / "b", monkeypatch, "2027-03-14T06:30:00+00:00", "America/New_York", advance=7200)
    assert "01:30" in before and "04:30" in after, (before, after)


def test_a_start_written_in_the_zones_own_offset_reads_the_same(tmp_path, monkeypatch):
    text = told_at(tmp_path, monkeypatch, "2027-03-09T08:30:00-05:00", "America/New_York")
    assert "08:30" in text


def test_without_a_zone_the_time_keeps_the_offset_it_was_written_in(tmp_path, monkeypatch):
    text = told_at(tmp_path, monkeypatch, "2027-03-09T13:30:00+02:00", None)
    assert "13:30" in text
