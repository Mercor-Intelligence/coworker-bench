"""The clock a sent mail's `Date:` header is stamped from.

Reads the coordinator's `clock.json` and returns `virtual_now` when the clock is virtual; otherwise
the wall clock (real-time world, missing or malformed clock file, or no coordinator).

Always returns an aware datetime. The virtual branch keeps the task clock's offset; a naive
`virtual_now` is tagged UTC, and a sub-minute offset converts to UTC because RFC 2822 cannot spell it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from world_contract.clock import clock_path as _clock_path


def _in_clock_zone(dt: datetime) -> datetime:
    offset = dt.utcoffset()
    if offset is None:
        return dt.replace(tzinfo=UTC)
    return dt if offset.total_seconds() % 60 == 0 else dt.astimezone(UTC)


def now() -> datetime:
    """Simulated now when the coordinator's clock is virtual, wall-clock now otherwise."""
    try:
        state = json.loads(_clock_path().read_text(encoding="utf-8"))
        if state.get("mode") != "virtual":
            return datetime.now().astimezone()
        return _in_clock_zone(datetime.fromisoformat(state["virtual_now"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        # AttributeError: clock.json is not an object. OverflowError: a `virtual_now` near datetime's
        # min or max parses but cannot convert to UTC.
        return datetime.now().astimezone()


def world_zone() -> tzinfo:
    """The zone a time with no zone is read in: the clock's named `time_zone` if this host knows it, else the zone of `now()`.

    A named zone stays right across a daylight-saving change and when `virtual_now` is written in another offset."""
    try:
        state = json.loads(_clock_path().read_text(encoding="utf-8"))
        name = state.get("time_zone") if state.get("mode") == "virtual" else None
        if isinstance(name, str) and name:
            return ZoneInfo(name)
    except (OSError, ValueError, TypeError, AttributeError, ZoneInfoNotFoundError):
        pass
    return now().tzinfo or UTC
