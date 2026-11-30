"""How a run ended: a finalize that says nothing is not a crash, and never overwrites what was said."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock

import pytest

from coworker_bench.grader.health import assess, lost_turns
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Task
from coworker_bench.task.run_bundle import RUN_END_PATH, TIMELINE_PATH

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe"


def world():
    """The world's own code, which needs the world's runtime (runtimes/environment)."""
    pytest.importorskip("fastmcp")
    from coworker_bench.environment import server
    from coworker_bench.environment.coordinator import runtime

    return runtime, server


def _peer(host: str):
    from types import SimpleNamespace

    return SimpleNamespace(client=SimpleNamespace(host=host, port=40000), scope={"client": (host, 40000)})


def test_a_finalize_with_no_body_is_unreported_not_a_crash():
    """The default for a finalize with no body must be unreported, not `crash`, so an agent that stopped
    without saying why is not voided.
    """
    _, server = world()
    assert server.FinalizeRequest().ended == "unreported"


def test_a_quiet_run_has_a_timeline_without_any_wakes(tmp_path, monkeypatch):
    runtime, _ = world()
    monkeypatch.setattr(runtime, "validate_mcp_gateway_url", AsyncMock())
    coordinator = runtime.Coordinator(root=tmp_path)

    async def quiet_run():
        await coordinator.start(mcp_proxy=None, config=runtime.CoordinatorConfig(enabled=True, checkpoints=[]))
        await coordinator.sign_off()
        coordinator.record_run_end("stopped")

    asyncio.run(quiet_run())
    path = coordinator.store.observations.timeline.path
    assert path.is_file()
    run = Run({TIMELINE_PATH: path.read_bytes()})
    assert [event["kind"] for event in run.timeline()] == ["run_started"]
    assert lost_turns(run) == {}


@pytest.mark.parametrize(
    "signed_off, past_horizon, ended, recorded, expected",
    [
        (True, False, "crash", None, "sign_off"),  # the world's own sign-off always wins
        (False, True, "stopped", None, "day_end"),  # then the end of the day
        (False, False, "stopped", None, "stopped"),  # then the runner's account
        (False, False, "unreported", None, "unreported"),  # silence, when nobody said anything
        (False, False, "unreported", "stopped", "stopped"),  # silence never overwrites an account
        (False, False, "timeout", "stopped", "timeout"),  # a later account does
    ],
)
def test_which_account_of_the_end_stands(signed_off, past_horizon, ended, recorded, expected):
    """A second finalize with no body (Harbor's collect hook, after the agent's own finalize failed mid-
    archive) must not rewrite `stopped` to `crash`.
    """
    runtime, _ = world()
    assert (
        runtime.run_end_reason(signed_off=signed_off, past_horizon=past_horizon, ended=ended, recorded=recorded)
        == expected
    )


@pytest.mark.parametrize("ended", ["outage", "error"])
def test_the_world_takes_an_outage_or_a_model_error_from_the_runner(ended):
    """The world must accept more than stopped, step_cap, timeout and crash, so the runner can say that the
    model provider failed, or that the model did.
    """
    _, server = world()
    assert server.FinalizeRequest(ended=ended).ended == ended


@pytest.mark.parametrize(
    "reason, verdict",
    [
        ("unreported", "OK"),
        ("stopped", "OK"),
        ("crash", "VOID"),
        ("outage", "VOID"),
        ("error", "OK"),
    ],
)
def test_run_health_voids_a_crash_but_not_an_unreported_end(reason, verdict):
    task = Task.model_validate(json.loads((PROBE / "task.manifest.json").read_text()))
    members = {RUN_END_PATH: json.dumps({"reason": reason, "at": "2027-01-05T08:00:00+00:00"}).encode()}
    assert assess(task, Run(members)).verdict == verdict


def test_the_first_account_the_world_is_given_stands_over_the_collect_steps_silence(tmp_path, monkeypatch):
    """The agent's harness posts how it ended (from inside the world's container); Harbor's collect step then
    posts with no body. The agent's ending stands, so the run end does not read `unreported` and an outage
    is not graded as the agent's failure.
    """
    runtime, server = world()
    from coworker_bench.environment import boot

    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setenv("CB_WORLD_LOGS", str(logs))
    monkeypatch.setattr(boot, "_ready", True)
    monkeypatch.setattr(boot, "_write_archive", lambda part: part.write_bytes(b"snapshot"))
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    coordinator.store.clock.configure("virtual", "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00")
    monkeypatch.setattr(boot, "get_coordinator", lambda: coordinator)

    async def both():
        first = await server.finalize(_peer("127.0.0.1"), server.FinalizeRequest(ended="outage"))
        second = await server.finalize(_peer("172.18.0.3"), None)
        return first, second

    first, second = asyncio.run(both())
    assert first["written"] is True and second["written"] is False
    assert json.loads((tmp_path / "coordinator" / "run_end.json").read_text())["reason"] == "outage"


# The gold world is booted for the oracle: its coworkers replay the gold run's lines and its config
# serves the target seat as the scripted driver. The run end records the harnesses the target's calls
# came from; run health voids the run when any of them is not the scripted one.


def _end(**extra) -> dict:
    return {RUN_END_PATH: json.dumps({"reason": "sign_off", "at": "2027-01-05T08:00:00+00:00", **extra}).encode()}


@pytest.mark.parametrize(
    "gold, verdict",
    [
        (None, "OK"),  # not a gold world: nothing changes
        ({"target_harnesses": ["scripted_agent"], "unscripted_target": False}, "OK"),  # the oracle
        ({"target_harnesses": ["loop_agent"], "unscripted_target": True}, "VOID"),
        ({"target_harnesses": ["scripted_agent", "unstated"], "unscripted_target": True}, "VOID"),
        ({"target_harnesses": [], "unscripted_target": True}, "VOID"),
        ("damaged", "VOID"),  # a gold world whose record cannot be read is not taken as the oracle's
    ],
)
def test_a_gold_world_run_is_void_unless_the_scripted_oracle_played(gold, verdict):
    task = Task.model_validate(json.loads((PROBE / "task.manifest.json").read_text()))
    members = _end(**({} if gold is None else {"gold_world": gold}))
    health = assess(task, Run(members))
    assert health.verdict == verdict
    assert any(r.startswith("gold world:") for r in health.reasons) == (verdict == "VOID")


@pytest.mark.parametrize(
    "seen, unscripted",
    [
        ({"scripted_agent"}, False),
        ({"loop_agent"}, True),
        ({"scripted_agent", "unstated"}, True),
        (set(), True),
    ],
)
def test_the_world_records_which_harnesses_sat_in_the_target_seat(seen, unscripted):
    runtime, _ = world()
    assert runtime.gold_world_record(seen) == {"target_harnesses": sorted(seen), "unscripted_target": unscripted}


def test_only_a_gold_world_records_the_target_harnesses_in_the_run_end(tmp_path):
    runtime, _ = world()
    for gold in (False, True):
        coordinator = runtime.Coordinator(root=tmp_path / f"coordinator-{gold}")
        coordinator.store.clock.configure("virtual", "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00")
        if gold:
            coordinator.mark_gold_world()
        coordinator.note_target_harness("scripted_agent")
        coordinator.note_target_harness(None)
        coordinator.record_run_end("stopped")
        end = json.loads((tmp_path / f"coordinator-{gold}" / "run_end.json").read_text())
        if gold:
            assert end["gold_world"] == {"target_harnesses": ["scripted_agent", "unstated"], "unscripted_target": True}
        else:
            assert "gold_world" not in end


def test_the_boot_marks_a_gold_world_from_its_setting(monkeypatch):
    world()
    from coworker_bench.environment import boot

    for value, gold in (("1", True), ("true", True), ("", False), ("0", False)):
        monkeypatch.setenv(boot.GOLD_WORLD_ENV, value)
        assert boot.gold_world() is gold


def test_the_target_seats_harness_is_read_from_its_request(monkeypatch):
    world()
    from coworker_bench.environment.coordinator import middleware

    class Request:
        scope: ClassVar[dict] = {"headers": [(b"x-coworker-bench-harness", b"scripted_agent")]}

    monkeypatch.setattr(middleware, "get_http_request", lambda: Request)
    assert middleware._get_harness_from_request() == "scripted_agent"
    Request.scope = {"headers": []}
    assert middleware._get_harness_from_request() is None

    def no_request():
        raise RuntimeError("no HTTP request")

    monkeypatch.setattr(middleware, "get_http_request", no_request)
    assert middleware._get_harness_from_request() is None
