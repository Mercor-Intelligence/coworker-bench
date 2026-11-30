"""What the agent's code may read in the world's container: the world's logs are root's alone."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ENTRYPOINT = (
    Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "harbor" / "container" / "world_entrypoint.sh"
)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _run_entrypoint(tmp_path: Path, *, reject_model: bool = False) -> tuple[Path, Path, int]:
    stubs = tmp_path / "bin"
    stubs.mkdir()
    probe = "echo 'coworker key rejected'; exit 1" if reject_model else "exit 0"
    uv = f"""case "$*" in
      "run --project /app/runtimes/agent python "*world_model_probe.py) {probe} ;;
      *) echo 'gateway: the coworkers brief' ;;
    esac"""
    for name, body in (("uv", uv), ("curl", "exit 0")):
        (stubs / name).write_text(f"#!/bin/sh\n{body}\n")
        (stubs / name).chmod(0o755)
    logs, gateway_log = tmp_path / "world-logs", tmp_path / "gateway.log"
    env = {
        **os.environ,
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "CB_WORLD_LOGS": str(logs),
        "CB_GATEWAY_LOG": str(gateway_log),
        "CB_WORLD_DIR": str(tmp_path / "world"),
    }
    # The usual umask, under which a plain `>>` would make the log readable by everyone.
    result = subprocess.run(
        ["bash", "-c", f"umask 022; exec bash {ENTRYPOINT}"],
        env=env,
        timeout=60,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return gateway_log, logs, result.returncode


def test_the_gateway_log_is_readable_only_by_its_owner(tmp_path):
    gateway_log, _, _ = _run_entrypoint(tmp_path)
    assert gateway_log.exists() and gateway_log.stat().st_size > 0
    assert _mode(gateway_log) == 0o600


def test_a_gateway_log_left_from_an_earlier_start_is_made_private(tmp_path):
    left = tmp_path / "gateway.log"
    left.write_text("an earlier start's coworker briefs\n")
    left.chmod(0o644)
    gateway_log, _, _ = _run_entrypoint(tmp_path)
    assert _mode(gateway_log) == 0o600
    assert gateway_log.read_text().startswith("an earlier start's coworker briefs\n")


def test_the_shared_log_folder_and_boot_log_stay_readable(tmp_path):
    _, logs, _ = _run_entrypoint(tmp_path)
    assert _mode(logs) == 0o755
    assert _mode(logs / "boot.log") == 0o644
    assert "gateway pid" in (logs / "boot.log").read_text()


def test_a_rejected_coworker_key_stops_the_entrypoint_before_the_gateway(tmp_path):
    gateway_log, logs, status = _run_entrypoint(tmp_path, reject_model=True)
    assert status == 1
    assert not gateway_log.exists()
    assert (logs / "boot.log").read_text() == "coworker key rejected\n"
