"""CI fails if a test that skipped in the core run for a missing module ran in no runtime step."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "which_tests.py"
spec = importlib.util.spec_from_file_location("which_tests", SCRIPT)
which_tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(which_tests)

# Spelled apart so runtime_tests, which greps every tests/*.py for `importorskip("<module>`, does
# not take this file for one that needs the module.
SKIP = "pytest.importorskip"

AGENT_LOG = """\
....s.
=========================== short test summary info ============================
SKIPPED [2] tests/test_loop_agent_final_step.py:10: could not import 'langfuse': No module named 'langfuse'
SKIPPED [1] tests/test_mail_wakes.py:9: could not import 'fastmcp': No module named 'fastmcp'
SKIPPED [1] tests/test_task_model.py:40: needs a judge key
4 passed, 4 skipped in 1.2s
"""


def test_a_runtime_step_fails_on_a_skip_for_its_own_module():
    """The agent step must run with -rs and read its skips, so a missing langfuse in the agent env does not let
    its tests skip and the step pass.
    """
    assert which_tests.own_skips(AGENT_LOG, "langfuse") == [
        (
            "tests/test_loop_agent_final_step.py skipped in the runtimes/agent step: "
            "could not import 'langfuse', the module this step is for"
        )
    ]


def test_the_harbor_loop_tests_run_in_the_agents_runtime():
    assert "tests/test_harbor_loop_agent.py" in which_tests.runtime_tests("langfuse")


def test_a_runtime_step_ignores_other_skips():
    assert which_tests.own_skips(AGENT_LOG, "fastmcp") == [
        (
            "tests/test_mail_wakes.py skipped in the runtimes/environment step: "
            "could not import 'fastmcp', the module this step is for"
        )
    ]
    assert which_tests.own_skips("3 passed in 0.1s\n", "langfuse") == []


CORE_LOG = """\
SKIPPED [1] tests/test_both.py:9: could not import 'fastmcp': No module named 'fastmcp'
SKIPPED [1] tests/test_schema.py:14: could not import 'harbor.models.trajectories': No module named 'harbor'
2 passed, 2 skipped in 0.3s
"""


def _runtimes(monkeypatch, tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_both.py").write_text(f'{SKIP}("fastmcp")\n{SKIP}("langfuse")\n')
    (tests / "test_schema.py").write_text(f'{SKIP}("harbor.models.trajectories")\n')
    monkeypatch.setattr(which_tests, "ROOT", tmp_path)
    monkeypatch.setattr(which_tests, "TESTS", tests)


def test_a_core_skip_is_covered_by_any_runtime_step_that_ran_the_file_skip_free(monkeypatch, tmp_path):
    """test_both.py needs fastmcp and langfuse: it skips in the world step (no langfuse) and runs in the agent
    step (has both), which covers it. test_schema.py skipped in the harbor step for a second module, so it
    ran nowhere.
    """
    _runtimes(monkeypatch, tmp_path)
    world = "SKIPPED [1] tests/test_both.py:10: could not import 'langfuse': No module named 'langfuse'\n"
    agent = "3 passed in 0.2s\n"
    harbor = "SKIPPED [1] tests/test_schema.py:15: could not import 'loguru': No module named 'loguru'\n"
    assert which_tests.uncovered_skips(CORE_LOG, {"fastmcp": world, "langfuse": agent, "harbor": harbor}) == [
        "tests/test_schema.py skipped in the core run without 'harbor' and ran in no runtime step"
    ]
    assert which_tests.uncovered_skips(CORE_LOG, {"fastmcp": world, "langfuse": agent, "harbor": "1 passed\n"}) == []


def test_a_step_that_ran_nothing_covers_nothing(monkeypatch, tmp_path):
    _runtimes(monkeypatch, tmp_path)
    assert which_tests.uncovered_skips(CORE_LOG, {"fastmcp": None, "langfuse": None, "harbor": None}) == [
        "tests/test_both.py skipped in the core run without 'fastmcp' and ran in no runtime step",
        "tests/test_schema.py skipped in the core run without 'harbor' and ran in no runtime step",
    ]


def test_a_runtime_picks_up_a_test_that_skips_on_one_of_its_submodules(tmp_path, monkeypatch):
    """A skip on a submodule of harbor is a skip for 'harbor' in the core run, so the harbor step must pick
    that file up; a bare-name match would leave it to fall through every step.
    """
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_schema.py").write_text(f'{SKIP}("harbor.models.trajectories")\n')
    (tests / "test_other.py").write_text(f'{SKIP}("harborlite")\n')
    monkeypatch.setattr(which_tests, "ROOT", tmp_path)
    monkeypatch.setattr(which_tests, "TESTS", tests)
    assert which_tests.runtime_tests("harbor") == ["tests/test_schema.py"]


def _app(root: Path, name: str, tool_source: str, adapter: bool) -> None:
    tools = root / "src/coworker_bench/environment/apps" / name / "tools"
    tools.mkdir(parents=True)
    (tools / "a_tool.py").write_text(tool_source)
    if adapter:
        adapters = root / "tests/apps/conformance/adapters"
        adapters.mkdir(parents=True, exist_ok=True)
        (adapters / f"{name}.py").write_text("")


def test_conformance_runs_for_each_app_whose_tools_are_kit_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(which_tests, "ROOT", tmp_path)
    monkeypatch.setattr(which_tests, "TESTS", tmp_path / "tests")
    _app(tmp_path, "chat", "@kit_tool(data=X)\ndef f(): ...\n", adapter=True)
    _app(tmp_path, "mail", "def f(): ...\n", adapter=False)
    assert which_tests.conformance_apps() == ["chat"]


def test_a_kit_app_with_no_conformance_adapter_fails_the_step(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(which_tests, "ROOT", tmp_path)
    monkeypatch.setattr(which_tests, "TESTS", tmp_path / "tests")
    _app(tmp_path, "chat", "@kit_tool(data=X)\ndef f(): ...\n", adapter=False)
    try:
        which_tests.conformance_apps()
    except SystemExit as stop:
        assert stop.code == 1
    else:
        raise AssertionError("an app with no adapter passed")
    assert "chat uses kit_tool but" in capsys.readouterr().err
