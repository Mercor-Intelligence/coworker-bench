"""The end of a run waits long enough for the longest coworker turn, and every waiter around it waits longer."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from coworker_bench.check import gold
from coworker_bench.compiler.coordinator import (
    VCA_LLM_ATTEMPTS,
    VCA_TURN_TIMEOUT_SECONDS,
    _coworker_limits,
)
from coworker_bench.environment.coordinator import lifecycle

HARBOR = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "harbor"


def test_the_snapshot_waits_for_a_whole_coworker_turn():
    assert VCA_TURN_TIMEOUT_SECONDS == lifecycle.TURN_TIMEOUT_SECONDS
    assert lifecycle.QUIESCE_TIMEOUT_SECONDS >= lifecycle.TURN_TIMEOUT_SECONDS + lifecycle.KILL_GRACE_SECONDS
    assert lifecycle.FINALIZE_SECONDS > lifecycle.QUIESCE_TIMEOUT_SECONDS


def test_no_compiled_turn_may_run_longer_than_the_wait_covers():
    actor = SimpleNamespace(vca=SimpleNamespace(limits=None))
    limits = _coworker_limits(actor, {"limitsOverride": {"timeout": 100_000}})
    assert limits["timeout"] == lifecycle.TURN_TIMEOUT_SECONDS


def test_a_short_authored_turn_still_gets_every_model_call_attempt():
    """A 300 s turn used to compile to one model-call attempt (300 // 300), so one provider 429 lost the
    coworker's turn and voided the run.
    """
    actor = SimpleNamespace(vca=SimpleNamespace(limits=None))
    limits = _coworker_limits(actor, {"limits": {"timeout": 300, "llm_response_timeout": 300}})
    assert limits["timeout"] == lifecycle.TURN_TIMEOUT_SECONDS
    assert limits["llm_attempts"] == VCA_LLM_ATTEMPTS
    assert limits["llm_response_timeout"] == 300


def test_harbors_collect_hook_waits_for_a_whole_finalize():
    text = (HARBOR / "templates" / "task.toml").read_text()
    hook = re.search(
        r'\[\[verifier\.collect\]\]\s*service = "main"\s*timeout_sec = ([\d.]+)\s*'
        r'command = """deadline=\$\(\( \$\(date \+%s\) \+ (\d+) \)\)',
        text,
    )
    assert hook, "the collect hook's shape changed; update this test"
    timeout, deadline = float(hook.group(1)), int(hook.group(2))
    assert deadline >= lifecycle.FINALIZE_SECONDS + 15  # one 15 s request after the last write
    assert timeout > deadline


def test_the_worlds_own_finalize_request_outlasts_a_finalize():
    text = (HARBOR / "container" / "world_entrypoint.sh").read_text()
    allowed = int(re.search(r"^FINALIZE_MAX_SECONDS=(\d+)$", text, re.MULTILINE).group(1))
    assert allowed > lifecycle.FINALIZE_SECONDS
    assert '--max-time "$FINALIZE_MAX_SECONDS"' in text


def test_the_gold_replay_waits_for_a_whole_finalize():
    assert gold.FINALIZE_TIMEOUT_SECONDS > lifecycle.FINALIZE_SECONDS


def test_the_sign_off_watcher_stops_asking_after_a_few_failed_finalizes(tmp_path):
    text = (HARBOR / "container" / "world_entrypoint.sh").read_text()
    watcher = re.search(r"^WATCH_TRIES=\d+\n\((.*?)\n\) &$", text, re.DOTALL | re.MULTILINE)
    assert watcher, "the watcher's shape changed; update this test"
    tries = int(re.search(r"^WATCH_TRIES=(\d+)$", text, re.MULTILINE).group(1))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    nap = bin_dir / "sleep"
    nap.write_text("#!/bin/sh\nexit 0\n")
    nap.chmod(nap.stat().st_mode | stat.S_IEXEC)
    calls = tmp_path / "calls"
    signed_off = tmp_path / "signed_off.json"
    signed_off.write_text("{}")
    script = f"""
WORLD_LOGS={tmp_path}
SIGNED_OFF={signed_off}
FINAL={tmp_path / "final_snapshot.tar.gz"}
WATCH_TRIES={tries}
finalize() {{ echo x >> {calls}; }}
"{sys.executable}" -c "import time; time.sleep(2)" &
GATEWAY_PID=$!
{watcher.group(1)}
"""
    subprocess.run(
        ["bash", "-c", script], env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}, timeout=30, check=True
    )
    assert calls.read_text().count("x") == tries


def test_a_coworker_with_no_authored_limits_gets_six_300_second_tries():
    actor = SimpleNamespace(vca=SimpleNamespace(limits=None))
    limits = _coworker_limits(actor, {})
    assert limits["timeout"] == 900
    assert limits["llm_response_timeout"] == 300
    assert limits["llm_attempts"] == VCA_LLM_ATTEMPTS == 6
