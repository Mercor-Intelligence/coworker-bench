"""The world's date and time for a formula's TODAY() and NOW(), read from the coordinator's `clock.json`; None when the host's clock stands."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from world_contract.clock import clock_path as _clock_path


def world_now() -> datetime | None:
    """The world's local date and time on a virtual clock, or None to use the host's clock."""
    try:
        state = json.loads(_clock_path().read_text(encoding="utf-8"))
        if state.get("mode") != "virtual":
            return None
        now = datetime.fromisoformat(state["virtual_now"])
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        if name := state.get("time_zone"):
            try:
                return now.astimezone(ZoneInfo(name))
            except (ZoneInfoNotFoundError, ValueError):
                pass  # not a zone this host knows: keep the clock's own offset, as the other apps do
        return now
    # AttributeError: clock.json held something other than an object. OverflowError: a virtual_now
    # at the edge of datetime's range cannot be converted to another zone.
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None
