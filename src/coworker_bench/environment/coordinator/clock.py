"""A simulated clock: wall time in "real" mode, a stored timestamp in "virtual" mode.

Virtual time moves only when `advance()` is called, so time-based triggers can be fast-forwarded.
State lives in `clock.json` and is read fresh on each access; each virtual value is also appended to
`clock_steps.jsonl` with the wall time it began, so an app that sees only wall times (a file's mtime)
can recover the world's time.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel

from .config.models import ClockMode
from .utils import utc_now, write_json

# One line per virtual clock value: {"wall_time": <when it began>, "virtual_now": <the value>}.
# The filesystem app reads it (apps/filesystem/utils/simclock.py) by this name.
CLOCK_STEPS_FILENAME = "clock_steps.jsonl"


class ClockState(BaseModel):
    mode: ClockMode = "real"
    virtual_now: str | None = None
    # End-of-day horizon: virtual_now is clamped to it on advance, and await_next returns day_complete there.
    end_time: str | None = None
    time_zone: str | None = None


def _as_utc_aware(dt: datetime) -> datetime:
    """Read naive timestamps as UTC."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


class ClockStore:
    def __init__(self, checkpoint_observations_dir: Path) -> None:
        self.checkpoint_observations_dir = checkpoint_observations_dir
        if not self.path.exists():
            self._write(ClockState())

    @property
    def path(self) -> Path:
        return self.checkpoint_observations_dir / "clock.json"

    @property
    def steps_path(self) -> Path:
        return self.checkpoint_observations_dir / CLOCK_STEPS_FILENAME

    def _write(self, state: ClockState) -> None:
        write_json(self.path, state.model_dump(mode="json"))

    def _log_step(self, state: ClockState) -> None:
        """Record the wall time a virtual clock took a new value, after clock.json is written."""
        if state.mode != "virtual" or state.virtual_now is None:
            return
        with self.steps_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"wall_time": utc_now(), "virtual_now": state.virtual_now}) + "\n")

    def read(self) -> ClockState:
        if not self.path.exists():
            return ClockState()
        return ClockState.model_validate_json(self.path.read_text(encoding="utf-8"))

    def now(self) -> datetime:
        state = self.read()
        if state.mode == "virtual" and state.virtual_now is not None:
            return _as_utc_aware(datetime.fromisoformat(state.virtual_now))
        return datetime.now(UTC)

    def local_now(self) -> datetime:
        """`now()` in the world's own zone, following daylight-saving changes when a `time_zone` is named."""
        now = self.now()
        state = self.read()
        if state.mode == "virtual" and state.time_zone:
            try:
                return now.astimezone(ZoneInfo(state.time_zone))
            except (ZoneInfoNotFoundError, ValueError):
                pass  # unknown zone: the apps fall back to the clock's offset too
        return now

    def configure(
        self,
        mode: ClockMode,
        start_time: str | None = None,
        end_time: str | None = None,
        time_zone: str | None = None,
    ) -> ClockState:
        """Switch clock mode; virtual mode seeds ``virtual_now`` (default now) and an optional ``end_time``."""
        if mode == "virtual":
            base = start_time if start_time is not None else datetime.now(UTC).isoformat()
            start = _as_utc_aware(datetime.fromisoformat(base))
            if end_time is not None and _as_utc_aware(datetime.fromisoformat(end_time)) <= start:
                # Would pin the clock to the end and move later timestamps backward.
                raise ValueError(f"the clock's end_time {end_time} is not after its start {base}")
            state = ClockState(mode="virtual", virtual_now=base, end_time=end_time, time_zone=time_zone)
        else:
            state = ClockState(mode="real", virtual_now=None, end_time=None)
        self._write(state)
        self._log_step(state)
        return state

    def advance(self, seconds: float) -> ClockState:
        """Move virtual time forward by ``seconds``, clamped to ``end_time``; never backward. Virtual mode only."""
        self.check_advanceable()
        state = self.read()
        current = _as_utc_aware(datetime.fromisoformat(state.virtual_now))
        target = current + timedelta(seconds=seconds)
        if state.end_time is not None:
            target = min(target, _as_utc_aware(datetime.fromisoformat(state.end_time)))
        target = max(target, current)
        new_state = ClockState(
            mode="virtual",
            virtual_now=target.isoformat(),
            end_time=state.end_time,
            time_zone=state.time_zone,
        )
        self._write(new_state)
        if target != current:
            self._log_step(new_state)
        return new_state

    def check_advanceable(self) -> None:
        """Raise unless the clock can be advanced; callable before any side effect."""
        state = self.read()
        if state.mode != "virtual" or state.virtual_now is None:
            raise ValueError("Clock can only be advanced in virtual mode")
