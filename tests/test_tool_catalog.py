"""The tool catalog: one shipped record of which app tools exist and what they accept."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from coworker_bench.compiler.gold_execution import (
    GoldContractError,
    validate_gold_calls,
)
from coworker_bench.compiler.trigger_lint import lint_config
from coworker_bench.task import tool_catalog
from coworker_bench.task.loader import load_manifest
from coworker_bench.task.tool_catalog_build import build_catalog, render
from coworker_bench.task.tool_vocabulary import FACADE_TOOLS, TIME_TOOLS

REPO = Path(__file__).resolve().parents[1]
GOLDEN = REPO / "tests" / "tool_surface" / "golden"
PROBE = REPO / "tests" / "fixtures" / "probe"

# Public functions in an app's tools/ folder that the server never registers.
NEVER_SERVED = [
    "calendar_server_create_event",
    "calendar_server_list_events",
    "calendar_server_read_event_sync",
    "code_execution_server_verify_sandbox_available",
    "filesystem_server_get_extension",
    "mail_server_compose_and_store",
]


def _gold(*calls: dict) -> dict:
    return {
        "callSchema": 1,
        "leaves": [
            {
                "id": "gold",
                "kind": "gold",
                "expected": {"overall": "PASS", "failedChecks": []},
                "target": list(calls),
            }
        ],
    }


def _probe_with_gold(tmp_path: Path, *calls: dict) -> Path:
    task_dir = tmp_path / "probe-core"
    shutil.copytree(PROBE, task_dir, ignore=shutil.ignore_patterns("build"))
    manifest = json.loads((PROBE / "task.manifest.json").read_text())
    manifest["goldExecution"] = _gold(*calls)
    (task_dir / "task.manifest.json").write_text(json.dumps(manifest))
    return task_dir


def test_the_shipped_catalog_matches_the_freeze_golden_and_the_app_sources():
    """The catalog is generated from the servers, not from a source scan, and matches the freeze golden."""
    shipped = tool_catalog.CATALOG_PATH.read_text(encoding="utf-8")
    assert shipped == render(build_catalog()), (
        "tool_catalog.json is stale: run `PYTHONPATH=src uv run python -m "
        "coworker_bench.task.tool_catalog_build --write` and review the diff"
    )


def test_the_catalog_lists_exactly_the_tools_the_servers_list():
    served = set()
    for app_type, server in tool_catalog.APP_SERVERS.items():
        golden = json.loads((GOLDEN / f"{app_type}.json").read_text())
        assert golden["server"] == server
        served |= {f"{server}_{name}" for name in golden["tool_order"]}
    assert tool_catalog.served_tools() == served


@pytest.mark.parametrize("tool", NEVER_SERVED)
def test_a_helper_no_server_registers_is_not_a_tool(tool):
    """A helper that no server registers must not be listed as a tool, so a gold naming one fails
    the compile check."""
    assert tool not in tool_catalog.known_tool_names()
    assert tool_catalog.input_schema(tool) is None


def test_the_gateway_record_agrees_with_the_catalog():
    """The gateway freeze is the tool list as callers see it, prefixes included."""
    gateway = json.loads((GOLDEN / "gateway.json").read_text())
    agent = gateway["target_agent"]["tool_order"]
    app_tools = {name for name in agent if tool_catalog.app_of_tool(name) is not None}
    fixture_apps = {tool_catalog.app_of_tool(name) for name in app_tools}
    expected = {tool for tool in tool_catalog.served_tools() if tool_catalog.app_of_tool(tool) in fixture_apps}
    assert app_tools == expected
    assert set(agent) - app_tools == TIME_TOOLS
    coworker = gateway["dana_vca (coworker)"]["tool_order"]
    assert {name for name in coworker if tool_catalog.app_of_tool(name) is None} <= FACADE_TOOLS | TIME_TOOLS


def test_gold_naming_a_never_served_helper_is_rejected_as_an_unknown_tool(tmp_path):
    """A gold that names a never-served helper must be rejected as an unknown tool, not as a known
    tool whose argument check fails with a misleading message."""
    task_dir = _probe_with_gold(tmp_path, {"tool": "filesystem_server_get_extension", "args": {"path": "a.txt"}})
    task = load_manifest(task_dir / "task.manifest.json")
    with pytest.raises(GoldContractError, match=r"unknown tool\(s\): \['filesystem_server_get_extension'\]"):
        validate_gold_calls(task.goldExecution, task, task_dir)


def test_gold_on_served_tools_still_passes_and_arguments_are_still_checked(tmp_path):
    good = {"tool": "filesystem_server_read_text_file", "args": {"file_path": "/filesystem/onboarding/README.md"}}
    task_dir = _probe_with_gold(tmp_path, good)
    task = load_manifest(task_dir / "task.manifest.json")
    validate_gold_calls(task.goldExecution, task, task_dir)

    nested = {"tool": "mail_server_send_mail", "args": {"input": {"to_emai": "x@example.com"}}}
    task_dir = _probe_with_gold(tmp_path / "bad", nested)
    task = load_manifest(task_dir / "task.manifest.json")
    with pytest.raises(GoldContractError, match=r"args\.input\.to_emai: unknown argument"):
        validate_gold_calls(task.goldExecution, task, task_dir)


def test_the_trigger_lint_refuses_a_never_served_tool():
    """The trigger lint must refuse a never-served tool, not resolve it through the source scan and
    pass it."""
    config = {
        "events": [
            {
                "event_id": "ev",
                "trigger": {"selector": {"tool_name": "calendar_server_create_event", "argument_conditions": []}},
            }
        ]
    }
    findings = lint_config(config)
    assert [(f.level, f.kind) for f in findings] == [("ERROR", "unknown-tool")]


def test_the_trigger_lint_walks_the_served_schema():
    config = {
        "events": [
            {
                "event_id": "ev",
                "trigger": {
                    "selector": {
                        "tool_name": "mail_server_reply_mail",
                        "argument_conditions": [
                            {"path": ["input", "to_email"]},
                            {"path": ["input", "thread_id"]},
                            {"path": ["resolved_recipients"]},
                        ],
                    }
                },
            }
        ]
    }
    kinds = [(f.level, f.kind) for f in lint_config(config)]
    assert kinds == [("ERROR", "impossible-path"), ("WARN", "optional-field")]


def test_the_trigger_lint_does_not_call_an_action_argument_a_condition():
    """A scripted call sets its own arguments: an optional one is fine, an unknown one is an error
    that names it as an argument, not as a condition that can never match."""
    config = {
        "events": [
            {
                "event_id": "ev",
                "trigger": {"selector": {"tool_name": "mail_server_list_mails", "argument_conditions": []}},
                "actions": [
                    {
                        "type": "call_mcp_tool",
                        "action_id": "move",
                        "tool_name": "calendar_server_calendar",
                        "arguments": {"request": {"action": "update", "event_id": "e1", "colour": "red"}},
                    }
                ],
            }
        ]
    }
    findings = lint_config(config)
    assert [(f.level, f.kind) for f in findings] == [("ERROR", "impossible-path")]
    assert "argument 'request.colour' is not taken by 'calendar_server_calendar'" in findings[0].message
    assert "condition" not in findings[0].message


@pytest.mark.parametrize(
    "tool, group",
    [
        ("filesystem_server_read_text_file", "files"),
        ("sheets_server_read_tab", "files"),
        ("mail_server_send_mail", "mail"),
        ("chat_server_post_message", "chat"),
        ("calendar_server_calendar", "calendar"),
        ("code_execution_server_code_exec", "terminal"),
        ("wait", "time"),
        ("await_next", "time"),
        ("reply", "system"),
        ("no_such_tool", "system"),
        ("filesystem_server_not_a_tool", "files"),
    ],
)
def test_tool_app_groups_a_recorded_call_by_its_server(tool, group):
    assert tool_catalog.tool_app(tool) == group


def test_compile_needs_neither_apps_nor_tests(tmp_path):
    """The catalog ships inside the package, so a copy of src/ alone compiles and still checks gold."""
    shutil.copytree(REPO / "src", tmp_path / "pkg" / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    task_dir = _probe_with_gold(tmp_path, {"tool": "filesystem_server_get_extension", "args": {"path": "a"}})
    env = {**os.environ, "PYTHONPATH": str(tmp_path / "pkg" / "src")}
    run = subprocess.run(
        [sys.executable, "-m", "coworker_bench.compiler", str(task_dir)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode != 0
    assert "unknown tool(s): ['filesystem_server_get_extension']" in run.stderr

    manifest = json.loads((task_dir / "task.manifest.json").read_text())
    manifest["goldExecution"] = _gold({"tool": "filesystem_server_list_files", "args": {}})
    (task_dir / "task.manifest.json").write_text(json.dumps(manifest))
    run = subprocess.run(
        [sys.executable, "-m", "coworker_bench.compiler", str(task_dir)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert (task_dir / "build" / "initial_messages.json").is_file()


def test_every_tool_allowed_after_the_day_is_served():
    """Every tool on the after-the-day read list must be one a server serves."""
    from coworker_bench.environment.coordinator import day_end

    assert sorted(day_end._READ_TOOLS - tool_catalog.served_tools()) == []
    assert sorted(set(day_end._READ_ACTIONS_BY_TOOL) - tool_catalog.served_tools()) == []
