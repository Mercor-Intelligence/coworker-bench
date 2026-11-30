"""`cb check`: one entry over every task check, at a chosen level."""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path

import pytest

from coworker_bench.check import check_task, main

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "coworker_bench"
PROBE = REPO / "tests" / "fixtures" / "probe"


def probe(tmp_path: Path, edit=None) -> Path:
    task_dir = tmp_path / "probe-core"
    shutil.copytree(PROBE, task_dir, ignore=shutil.ignore_patterns("build"))
    manifest = json.loads((task_dir / "task.manifest.json").read_text())
    if edit:
        edit(manifest)
    (task_dir / "task.manifest.json").write_text(json.dumps(manifest))
    return task_dir


def kinds(findings) -> set[tuple[str, str, str]]:
    return {(f.check, f.severity, f.kind) for f in findings}


def test_static_runs_every_check_that_needs_no_model(tmp_path, monkeypatch):
    """`check` must run every check that needs no model: the manifest check, grounding, fairness, triggers and
    de-coaching.
    """
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    task_dir = probe(tmp_path)
    findings = check_task(task_dir, "static")
    assert kinds(findings) == {
        ("manifest", "warning", "coworker-without-rules"),
        ("fairness", "warning", "timed-events-unchecked"),
        ("fairness", "warning", "timed-events-without-gold"),
    }
    assert not (task_dir / "build").exists(), "check compiles into a temporary folder, never the task's build/"


def test_manifest_level_is_the_task_file_only(tmp_path):
    findings = check_task(probe(tmp_path), "manifest")
    assert {f.check for f in findings} == {"manifest"}


def test_a_task_that_does_not_parse_stops_at_the_manifest(tmp_path):
    findings = check_task(probe(tmp_path, lambda m: m.pop("checks")), "static")
    assert {f.check for f in findings} == {"manifest"}
    assert {f.kind for f in findings} == {"shape-invalid"}


def test_a_compile_failure_is_a_finding(tmp_path):
    def gold(m):
        m["goldExecution"] = {
            "callSchema": 1,
            "leaves": [
                {
                    "id": "gold",
                    "kind": "gold",
                    "expected": {"overall": "PASS", "failedChecks": []},
                    "target": [{"tool": "filesystem_server_get_extension", "args": {}}],
                }
            ],
        }

    findings = check_task(probe(tmp_path, gold), "static")
    compile_errors = [f for f in findings if f.check == "compile"]
    assert len(compile_errors) == 1 and "filesystem_server_get_extension" in compile_errors[0].message


def test_decoaching_findings_come_through(tmp_path):
    def leak(m):
        m["checks"][0]["spec"]["expect"] = [{"id": "count", "what": "the drill ran 4721 checks", "value": 4721}]
        m["assignment"]["deliverables"][0]["description"] += " It should report 4721 checks."

    findings = check_task(probe(tmp_path, leak), "static")
    assert ("decoaching", "error", "graded-number") in kinds(findings)


def test_there_is_no_model_level(tmp_path):
    task_dir = probe(tmp_path)
    with pytest.raises(ValueError, match="level must be one of manifest, static"):
        check_task(task_dir, "model")
    with pytest.raises(SystemExit):
        main([str(task_dir), "--level", "model"])


def test_a_task_needs_no_overview_file(tmp_path):
    from coworker_bench.check import manifest

    task_dir = probe(tmp_path)
    assert not (task_dir / "_runs").exists()
    assert [f for f in manifest.lint_file(task_dir / "task.manifest.json") if f.severity == "error"] == []
    (task_dir / "_runs").mkdir()
    (task_dir / "_runs" / "overview.md").write_text("[gone](file:no/such/file.md)")
    assert not [f for f in manifest.lint_file(task_dir / "task.manifest.json") if "overview" in f.kind]


def test_the_command_exits_1_on_an_error_and_prints_each_finding(tmp_path, capsys):
    task_dir = probe(tmp_path)
    shutil.rmtree(task_dir / "seed_filesystem" / "seat")
    rc = main([str(task_dir / "task.manifest.json"), "--level", "manifest"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "[ERROR] manifest/seat-missing" in out


def _imports(package: str) -> set[str]:
    names = set()
    for py in (SRC / package).rglob("*.py"):
        for node in ast.walk(ast.parse(py.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
            elif isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
    return names


@pytest.mark.parametrize("package", ["task", "compiler", "grader", "environment", "agent", "harbor"])
def test_nothing_that_runs_or_grades_a_task_imports_the_checks(package):
    """Nothing that runs or grades a task may import the checks. The compiler must not import the validators
    (task_revision, the trigger lint), and they must not import it back.
    """
    bad = {
        name
        for name in _imports(package)
        if name.startswith(("coworker_bench.check", "coworker_bench.grader.validate"))
    }
    assert not bad, f"{package}/ imports {sorted(bad)}"


def test_check_dot_names_the_task(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(probe(tmp_path))
    main([".", "--level", "manifest"])
    assert capsys.readouterr().out.startswith("probe-core: ")


def test_a_trigger_lint_error_is_reported_with_its_details(tmp_path, monkeypatch):
    """A trigger lint error must always fail the compile, and `check` must report each error as a trigger
    finding that says where it is.
    """
    from coworker_bench.compiler import trigger_lint

    monkeypatch.setattr(
        trigger_lint,
        "lint_config",
        lambda cfg: [
            trigger_lint.Finding("ERROR", "unknown-tool", "evt-reply", "mail_server_no_such_tool is served by no app")
        ],
    )
    findings = check_task(probe(tmp_path), "static")
    assert not [f for f in findings if f.check == "compile"]
    [failed] = [f for f in findings if f.check == "triggers"]
    assert (failed.severity, failed.where) == ("error", "evt-reply")
    assert "mail_server_no_such_tool is served by no app" in failed.message
