"""The compiler writes the coordinator's config in the coordinator's own shape."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from coworker_bench.compiler.coordinator import build_coordinator_config
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.task.model import Task

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe" / "task.manifest.json"


def world() -> dict:
    return json.loads(PROBE.read_text())


def with_a_scripted_line(manifest: dict) -> dict:
    """Chen says a fixed line, so the config carries an event attributed to a coworker."""
    chen = manifest["actors"][1]
    channel = next(sid for sid, v in chen["vca"]["spaces"].items() if v == "watching")
    chen["vca"]["moves"] = [
        {
            "id": "mv-chen",
            "trigger": {"at": "2027-01-05T12:00:00+00:00"},
            "say": {"content": "Drill starts at noon.", "surface": channel},
        }
    ]
    return manifest


def without_a_clock(manifest: dict) -> dict:
    """No authored clock: the compiler adds a virtual one with its own notes."""
    del manifest["environment"]["clock"]
    return manifest


def test_a_misspelled_clock_key_fails_the_compile():
    """A misspelled clock key must fail the compile. The coordinator must not drop `end_tme` at boot, leaving
    the day with no end time and nobody told.
    """
    manifest = world()
    manifest["environment"]["clock"]["end_tme"] = "2027-01-05T18:00:00+00:00"
    with pytest.raises(ValidationError, match="end_tme"):
        build_coordinator_config(Task.model_validate(manifest))


@pytest.mark.parametrize(
    "shape",
    [world, lambda: with_a_scripted_line(world()), lambda: without_a_clock(world())],
    ids=["probe", "scripted-line", "auto-clock"],
)
def test_the_coordinator_reads_back_every_key_the_compiler_writes(shape):
    """The coordinator must read back every key the compiler writes: `carry_state` on agents, `attributed_to`
    on events and `_auto_injected`/`_note` on the clock. Its models must not silently drop them.
    """
    written = build_coordinator_config(Task.model_validate(shape()))
    read = CoordinatorConfig.model_validate(written)
    assert read.model_dump(mode="json", exclude_unset=True, by_alias=True) == written
    # The coordinator stores the config it booted with by field name and reads it back.
    assert CoordinatorConfig.model_validate(read.model_dump(mode="json")) == read


def test_a_key_the_coordinator_does_not_declare_is_refused():
    written = build_coordinator_config(Task.model_validate(world()))
    with pytest.raises(ValidationError, match="vca_turn_mode"):
        CoordinatorConfig.model_validate({**written, "vca_turn_mode": "loop"})
    agent = next(iter(written["agents"].values()))
    agent["vca_harness_config"]["agent_id"] = "loop_agent"
    with pytest.raises(ValidationError, match="agent_id"):
        CoordinatorConfig.model_validate(written)


def test_the_committed_fixture_world_config_loads():
    fixture = Path(__file__).resolve().parent / "tool_surface" / "fixtures" / "larkspur-proof-run"
    CoordinatorConfig.model_validate_json((fixture / "coordinator_state" / "config" / "config.json").read_text())


@pytest.mark.parametrize("seconds", [0, 45])
def test_an_authored_notice_delay_reaches_the_coordinator_as_written(seconds):
    """A coworker's `noticeDelaySeconds` is its wake delay, and 0 means it acts the moment a message arrives,
    not after the 30-second default.
    """
    manifest = world()
    manifest["actors"][0]["vca"]["noticeDelaySeconds"] = seconds
    cfg = CoordinatorConfig.model_validate(build_coordinator_config(Task.model_validate(manifest)))
    assert cfg.deliveries.wake_delays == {"mira_vca": seconds}
    assert cfg.deliveries.delay_for("mira_vca") == seconds
    assert cfg.deliveries.delay_for("uma_vca") == cfg.deliveries.wake_delay_seconds == 30.0


def test_a_negative_notice_delay_is_refused():
    manifest = world()
    manifest["actors"][0]["vca"]["noticeDelaySeconds"] = -5
    with pytest.raises(ValidationError, match="noticeDelaySeconds"):
        Task.model_validate(manifest)


def test_a_coworker_says_its_fixed_line_on_a_turn_of_its_own():
    written = build_coordinator_config(Task.model_validate(with_a_scripted_line(world())))
    event = next(e for e in written["events"] if e["event_id"] == "mv-chen")
    [action] = event["actions"]
    assert event["attributed_to"] == action["actor_id"] == "chen_vca"
    assert action["type"] == "invoke_agent"
    assert action["directive"].startswith("Call `post` once with exactly these arguments")
    assert '"words": "Drill starts at noon."' in action["directive"]
    assert action["say_call"]["type"] == "call_mcp_tool"
    assert action["say_call"]["actor_id"] == "chen_vca"


@pytest.mark.parametrize(
    ("scripted", "live", "direct_in_gold"),
    [({"chen_vca": []}, set(), True), ({}, set(), True), ({}, {"chen_vca"}, False)],
)
def test_only_a_live_gold_coworker_takes_a_turn_for_its_fixed_line(tmp_path, scripted, live, direct_in_gold):
    from coworker_bench.compiler.gold_leaves import Leaf, prepare_leaf

    build = tmp_path / "build"
    build.mkdir()
    written = build_coordinator_config(Task.model_validate(with_a_scripted_line(world())))
    (build / "coordinator_state" / "config").mkdir(parents=True)
    (build / "coordinator_state" / "config" / "config.json").write_text(json.dumps(written))
    (build / "agent_config.json").write_text(json.dumps({"agent_config_id": "loop_agent", "agent_config_values": {}}))
    leaf = Leaf(name="gold", target=[], coworkers=scripted, live_coworkers=live)
    dst = prepare_leaf(build, tmp_path / "leaf", leaf, invoke_delay=1)
    patched = json.loads((dst / "coordinator_state" / "config" / "config.json").read_text())
    [action] = next(e for e in patched["events"] if e["event_id"] == "mv-chen")["actions"]
    assert (action["type"] == "call_mcp_tool") is direct_in_gold
    CoordinatorConfig.model_validate(patched)


def test_a_fixed_mail_with_a_comma_separated_cc_is_told_as_a_list():
    """An authored mail's `cc` string must be turned into a list in the `write` directive, because `write`
    takes `cc` as a list. The coworker must not be told to make a call the tool refuses.
    """
    from types import SimpleNamespace

    from coworker_bench.compiler.coordinator import _say_verb

    def mail(cc):
        action = SimpleNamespace(
            tool="mail_server_send_mail",
            replyTo=None,
            args={"input": {"to_email": "ana@corp.test", "body": "hi", "cc": cc}},
        )
        return SimpleNamespace(action=action, id="mv-1")

    assert _say_verb(mail("b@corp.test, c@corp.test"), None)[1]["cc"] == ["b@corp.test", "c@corp.test"]
    assert _say_verb(mail(["b@corp.test"]), None)[1]["cc"] == ["b@corp.test"]
    assert "cc" not in _say_verb(mail(" , "), None)[1]
