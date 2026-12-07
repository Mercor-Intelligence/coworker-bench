"""A mistake in a task file fails `check` and compile, instead of passing and quietly changing the run."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from coworker_bench.check import check_task, main
from coworker_bench.compiler import compile_task
from coworker_bench.compiler.apps import build_mcp_config
from coworker_bench.compiler.coordinator import build_coordinator_config
from coworker_bench.task.loader import ManifestError, parse_manifest
from coworker_bench.task.model import Task

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe"


def world() -> dict:
    return json.loads((PROBE / "task.manifest.json").read_text())


def task_dir(tmp_path: Path, manifest: dict) -> Path:
    out = tmp_path / "task"
    shutil.copytree(PROBE, out, ignore=shutil.ignore_patterns("build"))
    (out / "task.manifest.json").write_text(json.dumps(manifest))
    return out


def actor(manifest: dict, actor_id: str) -> dict:
    return next(a for a in manifest["actors"] if a["id"] == actor_id)


def move(manifest: dict, move_id: str) -> dict:
    return next(m for a in manifest["actors"] for m in (a.get("vca") or {}).get("moves", []) if m["id"] == move_id)


def refused(manifest: dict, match: str) -> None:
    with pytest.raises(ManifestError, match=match):
        parse_manifest(manifest)


# An adaptive coworker without a persona or instructions.


@pytest.mark.parametrize("field", ["persona", "instructions"])
def test_an_adaptive_coworker_needs_persona_and_instructions(field, tmp_path):
    """`check` must fail an adaptive coworker that lacks a persona or instructions, so compile never has to
    print 'OMITTING incomplete VCA' and leave the coworker out of the run.
    """
    manifest = world()
    del actor(manifest, "mira_vca")["vca"][field]
    refused(manifest, f"adaptive coworker needs {field}")
    findings = check_task(task_dir(tmp_path, manifest), "manifest")
    assert any(f.kind == "shape-invalid" and field in f.message for f in findings)


def test_a_blank_persona_is_missing_too():
    manifest = world()
    actor(manifest, "mira_vca")["vca"]["persona"] = "  "
    refused(manifest, "adaptive coworker needs persona")


# A trigger time with no UTC offset.


def test_a_trigger_time_with_no_offset_is_utc():
    """A trigger time with no offset must be read as UTC. Compile must not crash with "can't subtract offset-
    naive and offset-aware datetimes".
    """
    manifest = world()
    move(manifest, "mv-ping")["trigger"]["at"] = "2027-01-05T10:00:00"
    config = build_coordinator_config(Task.model_validate(manifest))
    [ping] = [e for e in config["events"] if e["event_id"] == "mv-ping"]
    assert ping["trigger"]["after_seconds"] == 3600


@pytest.mark.parametrize("at", ["tomorrow at ten", ""])
def test_a_trigger_time_that_is_no_time_is_refused(at):
    manifest = world()
    move(manifest, "mv-ping")["trigger"]["at"] = at
    refused(manifest, "not an ISO date and time")


def test_a_clock_time_that_is_no_time_is_refused():
    manifest = world()
    manifest["environment"]["clock"]["start_time"] = "9am"
    refused(manifest, "not an ISO date and time")


# A misspelled tool, channel or recipient.


def test_an_event_naming_no_tool_fails_the_compile(tmp_path):
    """Compile must print the lint error and exit non-zero, whether or not CB_TRIGGER_LINT=strict is set."""
    from coworker_bench.compiler.trigger_lint import TriggerLintError

    manifest = world()
    manifest["environment"]["events"] = [
        {
            "id": "e1",
            "source": "Facilities",
            "trigger": {"at": "2027-01-05T10:30:00+00:00"},
            "action": {"tool": "mail_send", "args": {"input": {}}},
        }
    ]
    with pytest.raises(TriggerLintError, match="tool 'mail_send' is not defined by any server"):
        compile_task(task_dir(tmp_path, manifest), tmp_path / "build")
    findings = check_task(task_dir(tmp_path / "again", manifest), "static")
    assert ("triggers", "error", "unknown-tool", "e1/e1_a1") in {
        (f.check, f.severity, f.kind, f.where) for f in findings
    }


def test_an_event_posting_to_no_chat_space_is_refused():
    """An event that posts to no chat space must be refused with a message, not compile and post nowhere."""
    manifest = world()
    manifest["environment"]["events"] = [
        {
            "id": "e1",
            "source": "Facilities",
            "trigger": {"at": "2027-01-05T10:30:00+00:00"},
            "content": "The office closes early.",
            "surface": "nochannel",
        }
    ]
    refused(manifest, "'e1' posts to 'nochannel', which is not a chat space")


def test_a_fixed_line_posting_to_no_chat_space_is_refused():
    manifest = world()
    ping = move(manifest, "mv-ping")
    del ping["directive"]
    ping["say"] = {"content": "How is the drill going?", "surface": "probe-team"}
    refused(manifest, "'mv-ping' posts to 'probe-team', which is not a chat space")


@pytest.mark.parametrize(
    "does, to, match",
    [
        ("post", "nochannel", "onAgentAction.to 'nochannel' is not a chat space"),
        ("mail", "mira@probeworks.example", "onAgentAction.to 'mira@probeworks.example' is no address"),
        ("tool", "probe_team", "onAgentAction.to needs does 'post' or 'mail'"),
    ],
)
def test_a_trigger_naming_no_space_or_address_is_refused(does, to, match):
    """A trigger that names no space or address must be refused with a message, not compile and
    never fire."""
    manifest = world()
    move(manifest, "mv-ping")["trigger"] = {"onAgentAction": {"does": does, "to": to}}
    refused(manifest, match)


@pytest.mark.parametrize(
    "does, to", [("post", "probe_team"), ("mail", "Mira.Okafor@probeworks.example"), ("mail", "marcus@client.example")]
)
def test_a_trigger_naming_a_declared_space_or_address_is_accepted(does, to):
    manifest = world()
    move(manifest, "mv-ping")["trigger"] = {"onAgentAction": {"does": does, "to": to}}
    parse_manifest(manifest)


# An app type with no app.


def test_the_workday_app_type_is_refused():
    manifest = world()
    manifest["environment"]["apps"].append({"type": "workday", "access": ["target_agent"]})
    refused(manifest, "app type 'workday' is not one a task may list")


def test_mcp_config_refuses_an_app_type_with_no_app():
    task = SimpleNamespace(environment=SimpleNamespace(apps=[SimpleNamespace(type="workday", access=None)]))
    with pytest.raises(ValueError, match="app type 'workday' has no app to run"):
        build_mcp_config(task)


def test_a_presentations_app_is_accepted_and_runs_no_server():
    manifest = world()
    manifest["environment"]["apps"].append({"type": "presentations", "access": ["target_agent"]})
    task = parse_manifest(manifest)
    assert "presentations" in [app.type for app in task.environment.apps]
    servers = build_mcp_config(task)["mcpServers"]
    assert not any("presentation" in name for name in servers)
    assert servers == build_mcp_config(parse_manifest(world()))["mcpServers"]


# Typos in runDefaults, the clock and a coworker's limits.


@pytest.mark.parametrize(
    "path, value",
    [
        (("runDefaults", "modle"), "x"),
        (("runDefaults", "limits", "max_stpes"), 3),
        (("runDefaults", "vca", "limits", "timout"), 60),
        (("runDefaults", "deliverables"), "visible"),
        (("environment", "clock", "mdoe"), "virtual"),
        (("environment", "clock", "mode"), "simulated"),
    ],
)
def test_a_typo_in_run_settings_or_the_clock_is_refused(path, value):
    """Run settings and the clock must not be open dicts. A typo must fail `check`, not pass and be copied or
    dropped by compile.
    """
    manifest = world()
    node = manifest
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value
    refused(manifest, path[-1])


def test_a_typo_in_a_coworkers_limits_is_refused():
    manifest = world()
    actor(manifest, "mira_vca")["vca"]["limits"] = {"max_stpes": 3}
    refused(manifest, "max_stpes")


def test_run_settings_reach_the_build_as_written(tmp_path):
    manifest = world()
    manifest["runDefaults"] = {
        "model": "anthropic/x",
        "deliverables": "shown",
        "limits": {"max_steps": 7, "final_step": {"prompt": "wrap up"}},
        "vca": {"limits": {"max_steps": 5}},
        "agentExtraArgs": {"temperature": 0},
    }
    actor(manifest, "chen_vca")["vca"].pop("limits")
    build = compile_task(task_dir(tmp_path, manifest), tmp_path / "build")
    agent = json.loads((build / "agent_config.json").read_text())
    assert agent["agent_config_values"]["max_steps"] == 7
    assert agent["agent_config_values"]["final_step"] == {"prompt": "wrap up"}
    assert json.loads((build / "orchestrator_config.json").read_text())["model"] == "anthropic/x"
    assert json.loads((build / "orchestrator_extra_args.json").read_text()) == {"temperature": 0}
    config = json.loads((build / "coordinator_state" / "config" / "config.json").read_text())
    values = config["agents"]["chen_vca"]["vca_harness_config"]["agent_config"]["agent_config_values"]
    assert values["max_steps"] == 5


def test_the_deliverables_description_says_they_are_hidden_by_default():
    """The deliverables description must say they are hidden by default. It must not say the description is
    'told to the agent', because by default it is not.
    """
    from coworker_bench.task.model import Deliverable

    assert "hidden by default" in Deliverable.model_fields["description"].description


# Printed output.

_INTERNAL = re.compile(r"\bbeats?\b|\brung\b|\bD\d{1,2}\b|D1-D11|hollow pass", re.IGNORECASE)


def test_check_prints_no_internal_codes(tmp_path, capsys, monkeypatch):
    """`check` on the probe must print no internal jargon: no 'beat', no 'rung', no 'hollow pass' and no
    design-note code (the letter D and a number).
    """
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    main([str(task_dir(tmp_path, world()))])
    out = capsys.readouterr().out
    assert "timed event(s) or move(s)" in out
    assert not _INTERNAL.findall(out), out
