"""The collect step in task.toml asks the world for the snapshot, and asks again when a request fails."""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

TASK_TOML = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "harbor" / "templates" / "task.toml"


def hook_command() -> str:
    text = TASK_TOML.read_text()
    return re.search(r'\[\[verifier\.collect\]\].*?command = """(.*?)"""', text, re.S).group(1)


def run_hook(tmp_path: Path, failures: int) -> subprocess.CompletedProcess:
    """Run the hook with a `curl` that fails `failures` times, then lets the world write its snapshot."""
    snapshot = tmp_path / "final_snapshot.tar.gz"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    calls.write_text("")
    curl = bin_dir / "curl"
    curl.write_text(f"""#!/bin/sh
echo x >> {calls}
if [ "$(wc -l < {calls})" -gt {failures} ]; then echo snapshot > {snapshot}; exit 0; fi
exit 22
""")
    nap = bin_dir / "sleep"
    nap.write_text("#!/bin/sh\nexit 0\n")
    for tool in (curl, nap):
        tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    command = hook_command().replace("/logs/world/final_snapshot.tar.gz", str(snapshot))
    return subprocess.run(
        ["sh", "-c", command],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_hook_succeeds_when_the_first_request_does(tmp_path):
    assert run_hook(tmp_path, failures=0).returncode == 0


@pytest.mark.parametrize("failures", [1, 3])
def test_the_hook_asks_again_after_a_failed_request(tmp_path, failures):
    result = run_hook(tmp_path, failures=failures)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "calls").read_text().count("x") == failures + 1
