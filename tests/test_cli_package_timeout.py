"""The package command applies a positive loop timeout only when compiling."""

import json
import shutil
import tomllib
from pathlib import Path

import pytest

from coworker_bench.cli.main import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "first-task"


@pytest.mark.parametrize("timeout", [None, 7200])
def test_package_uses_the_requested_or_authored_timeout(tmp_path, timeout):
    task = tmp_path / "first-task"
    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    manifest = json.loads((task / "task.manifest.json").read_text())
    manifest.setdefault("runDefaults", {}).setdefault("limits", {})["timeout"] = 1234
    (task / "task.manifest.json").write_text(json.dumps(manifest))
    argv = ["package", str(task), "--out", str(tmp_path / "packages"), "--compile"]
    if timeout is not None:
        argv += ["--timeout", str(timeout)]

    assert main(argv) == 0

    expected = timeout if timeout is not None else 1234
    config = json.loads((task / "build" / "agent_config.json").read_text())
    assert config["agent_config_values"]["timeout"] == expected
    package = tmp_path / "packages" / "first-task"
    settings = tomllib.loads((package / "task.toml").read_text())
    assert settings["environment"]["env"]["CB_LOOP_TIMEOUT_SEC"] == str(expected)
    assert (task / "task.manifest.json").read_text() == json.dumps(manifest)


@pytest.mark.parametrize("flags", [["--timeout", "0"], ["--timeout", "-1"], ["--timeout", "no"], ["--timeout"]])
def test_package_rejects_an_invalid_timeout_before_building(tmp_path, flags):
    with pytest.raises(SystemExit) as error:
        main(["package", str(tmp_path / "missing-task"), "--out", str(tmp_path / "out"), "--compile", *flags])
    assert error.value.code == 2
    assert not (tmp_path / "out").exists()


def test_package_rejects_a_timeout_without_compilation(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        main(["package", str(EXAMPLE), "--out", str(tmp_path / "out"), "--timeout", "7200"])
    assert error.value.code == 2
    assert "--timeout requires --compile" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()
