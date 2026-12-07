"""Where the coordinator writes the world's clock files, for the apps that stamp times from them.

The root is `COORDINATOR_ROOT` when set, else the coordinator store's default (`environment/coordinator/state/store.py`). Each app keeps its own reader (`utils/simclock.py`).
"""

from __future__ import annotations

import os
from pathlib import Path

COORDINATOR_ROOT_ENV = "COORDINATOR_ROOT"
DEFAULT_COORDINATOR_ROOT = "/.apps_data/.coordinator"
CLOCK_FILENAME = "clock.json"
CLOCK_STEPS_FILENAME = "clock_steps.jsonl"


def observations_dir() -> Path:
    """The folder the coordinator writes its clock files to."""
    return Path(os.environ.get(COORDINATOR_ROOT_ENV) or DEFAULT_COORDINATOR_ROOT) / "checkpoint_observations"


def clock_path() -> Path:
    """`clock.json`: the clock's mode, its current time and, when set, the world's time zone."""
    return observations_dir() / CLOCK_FILENAME


def clock_steps_path() -> Path:
    """`clock_steps.jsonl`: each value the virtual clock took, with the wall time it took it."""
    return observations_dir() / CLOCK_STEPS_FILENAME
