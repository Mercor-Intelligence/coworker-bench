"""The trigger checker logs through the standard library, because the grader imports it and has no loguru. In
the world those lines must still reach the world log, the world process's stdout.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

# fastmcp marks the world's runtime, which CI runs these tests in (.github/scripts/which_tests.py).
pytest.importorskip("fastmcp")

SRC = Path(__file__).resolve().parents[1] / "src"

WORLD = textwrap.dedent("""
    from loguru import logger

    from coworker_bench.environment.coordinator.checkpoints.check_occurrences import get_event_occurrences
    from coworker_bench.environment.coordinator.checkpoints.models import (
        CheckpointObservations, PeriodicCheckpoint, PhysicalTimeCheckpointObservation,
        ToolCallCheckpointObservation)
    from coworker_bench.environment.coordinator.events.models import EventDefinition
    from coworker_bench.environment.utils.logging import setup_logger

    setup_logger()  # what the world's server does when it starts
    event = EventDefinition.model_validate({"event_id": "ev_after_first_mail", "actions": [], "trigger": {
        "type": "tool_call_count", "count": 1, "selector": {"tool_name": "mail_server_send_mail"}}})
    call = ToolCallCheckpointObservation.model_validate({
        "sequence": 1, "actor_id": "target_agent", "tool_name": "mail_server_send_mail",
        "arguments": {}, "timestamp": "2026-01-01T09:00:01+00:00"})
    observations = CheckpointObservations(tool_calls=[call], physical_time=PhysicalTimeCheckpointObservation(
        trajectory_started_at="2026-01-01T09:00:00+00:00"))
    assert get_event_occurrences([event], PeriodicCheckpoint(), observations, set())
    logger.remove()  # flushes the queued sink
""")


def test_a_matched_trigger_is_in_the_world_log():
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    out = subprocess.run([sys.executable, "-c", WORLD], env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert "event trigger matched event=ev_after_first_mail" in out.stdout
    assert "tool_call_count trigger matched count=1 required=1" in out.stdout


ROOT_HANDLER = textwrap.dedent("""
    import logging
    import sys

    from loguru import logger

    from coworker_bench.environment.utils.logging import setup_logger

    setup_logger()
    logging.basicConfig(stream=sys.stdout, format="root: %(message)s", level=logging.DEBUG)
    logging.getLogger("coworker_bench.environment.coordinator").info("one world line")
    logger.remove()  # flushes the queued sink
""")


def test_a_package_line_prints_once_when_root_has_a_handler():
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    out = subprocess.run([sys.executable, "-c", ROOT_HANDLER], env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.count("one world line") == 1, out.stdout
