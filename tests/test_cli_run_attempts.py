"""`cb run -k N` refuses a count below one instead of silently running one trial."""

from pathlib import Path

import pytest

from coworker_bench.cli.main import harbor_run_argv, main


def test_control_two_attempts_are_passed_on():
    argv = harbor_run_argv(Path("/p"), model=None, oracle=False, jobs_dir=Path("/j"), attempts=2)
    assert argv[argv.index("-k") + 1] == "2"


@pytest.mark.parametrize("n", ["0", "-3"])
def test_a_count_below_one_is_refused(tmp_path, n, capsys):
    (tmp_path / "task.toml").write_text("[metadata]\ncoworker_bench_package_format = 1\n")
    try:
        rc = main(["run", str(tmp_path), "--dry-run", "-k", n])
    except SystemExit as e:
        rc = e.code
    assert rc not in (0, None), f"`-k {n}` was accepted: {capsys.readouterr().out.strip()}"
