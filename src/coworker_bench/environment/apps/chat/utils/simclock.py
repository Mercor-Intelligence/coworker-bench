"""The clock a live chat write is stamped from: the coordinator's virtual clock, else the wall clock."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from world_contract.clock import clock_path as _clock_path


def _in_clock_zone(dt: datetime) -> datetime:
    offset = dt.utcoffset()
    if offset is None:
        return dt.replace(tzinfo=UTC)
    # src/coworker_bench/compiler/chat_seed.py parses only whole-minute `UTC±HH:MM` zones.
    return dt if offset.total_seconds() % 60 == 0 else dt.astimezone(UTC)


def now() -> datetime:
    """The virtual clock's time in its own offset, else the wall clock."""
    try:
        state = json.loads(_clock_path().read_text(encoding="utf-8"))
        if state.get("mode") != "virtual":
            return datetime.now().astimezone()
        return _in_clock_zone(datetime.fromisoformat(state["virtual_now"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return datetime.now().astimezone()
