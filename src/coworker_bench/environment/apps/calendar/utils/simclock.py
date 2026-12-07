"""The clock an event's `created` and `updated` times come from: the virtual clock, else the wall clock."""

from __future__ import annotations

import json
from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from world_contract.clock import clock_path as _clock_path


def now() -> datetime:
    """The current time in UTC, as RFC 5545 requires of CREATED, LAST-MODIFIED and DTSTAMP."""
    try:
        state = json.loads(_clock_path().read_text(encoding="utf-8"))
        if state.get("mode") != "virtual":
            return datetime.now(UTC)
        virtual = datetime.fromisoformat(state["virtual_now"])
        # A naive virtual_now is taken as UTC.
        return virtual.replace(tzinfo=UTC) if virtual.tzinfo is None else virtual.astimezone(UTC)
    # AttributeError: clock.json is not an object. OverflowError: virtual_now at the edge of datetime's range.
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return datetime.now(UTC)


def world_zone() -> tzinfo | None:
    """The world's named zone, else the offset its virtual clock is written in.

    A time with no offset or zone is read in this zone. A named zone stays right across a daylight-saving
    change; a fixed offset does not. None for a wall clock, or a clock with neither zone nor offset, so
    such a time stays floating.
    """
    try:
        state = json.loads(_clock_path().read_text(encoding="utf-8"))
        if state.get("mode") != "virtual":
            return None
        if name := state.get("time_zone"):
            try:
                return ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError):
                pass
        return datetime.fromisoformat(state["virtual_now"]).tzinfo
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
