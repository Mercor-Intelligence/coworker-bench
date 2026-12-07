"""The world's time at a moment the OS recorded: a file's modified, accessed and changed times.

The OS stamps files with the wall clock. A virtual coordinator clock logs each value with the wall time
it was taken (`clock_steps.jsonl`, next to `clock.json`). The world's time at a wall time is the last value
taken by then; a file older than the first value (the seeded drive) shows the start of the day. A real-time
world, or an unreadable clock, keeps the wall clock.
"""

from __future__ import annotations

import bisect
import json
from datetime import UTC, datetime

from world_contract.clock import clock_path, clock_steps_path


def _steps() -> list[tuple[float, datetime]]:
    """The virtual clock's (wall epoch seconds, world time) pairs, oldest first; [] on the wall clock or an unreadable clock."""
    try:
        state = json.loads(clock_path().read_text(encoding="utf-8"))
        if state.get("mode") != "virtual":
            return []
        steps = []
        for line in clock_steps_path().read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            step = json.loads(line)
            wall = datetime.fromisoformat(step["wall_time"])
            world = datetime.fromisoformat(step["virtual_now"])
            steps.append(
                (
                    (wall if wall.tzinfo else wall.replace(tzinfo=UTC)).timestamp(),
                    world if world.tzinfo else world.replace(tzinfo=UTC),
                )
            )
        return sorted(steps, key=lambda s: s[0])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return []


class WorldClock:
    """Turns OS timestamps into the world's time; create one per answer."""

    def __init__(self) -> None:
        self._steps = _steps()
        self._walls = [wall for wall, _ in self._steps]

    def at(self, timestamp: float) -> datetime:
        if not self._steps:
            return datetime.fromtimestamp(timestamp, tz=UTC)
        index = bisect.bisect_right(self._walls, timestamp) - 1
        return self._steps[max(index, 0)][1]
