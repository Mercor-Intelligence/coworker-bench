"""Each command-line subcommand reaches the function it wraps."""

from __future__ import annotations

from coworker_bench import compiler
from coworker_bench.cli import main as cli
from coworker_bench.versions import PACKAGE_FORMAT_VERSION


def test_compile_runs_the_compiler(monkeypatch, tmp_path):
    """`compile` must run the compiler on the task folder. It must not pass the folder as argv to the command
    line's own `main`, where argparse rejects it as an unknown subcommand.
    """
    seen = []
    monkeypatch.setattr(compiler, "_main", lambda argv: seen.append(argv) or 0)
    assert cli.main(["compile", str(tmp_path)]) == 0
    assert seen == [[str(tmp_path)]]


def _package(tmp_path, *, gold: bool):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "task.toml").write_text(f"[metadata]\ncoworker_bench_package_format = {PACKAGE_FORMAT_VERSION}\n")
    if gold:
        (pkg / "solution").mkdir()
    return pkg


def test_oracle_without_gold_stops_before_harbor(monkeypatch, tmp_path, capsys):
    """`run --oracle` on a package with no solution/ must exit 2 and say why, before it runs any Harbor command
    or builds images.
    """
    ran = []
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: ran.append(a))
    pkg = _package(tmp_path, gold=False)
    assert cli.main(["run", str(pkg), "--oracle", "--dry-run"]) == 2
    assert "this task has no gold answer; --oracle needs one" in capsys.readouterr().err
    assert cli.main(["run", str(pkg), "--oracle"]) == 2
    assert ran == []


def test_oracle_with_gold_still_prints_the_command(tmp_path, capsys):
    pkg = _package(tmp_path, gold=True)
    assert cli.main(["run", str(pkg), "--oracle", "--dry-run"]) == 0
    assert "-a oracle" in capsys.readouterr().out


def test_agent_run_needs_no_gold(tmp_path, capsys):
    pkg = _package(tmp_path, gold=False)
    assert cli.main(["run", str(pkg), "--dry-run"]) == 0
    assert "-a oracle" not in capsys.readouterr().out
