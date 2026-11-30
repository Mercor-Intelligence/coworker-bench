"""The persisted layout and decoding primitives for immutable run snapshots."""

from __future__ import annotations

# Exact paths prevent task-authored world files from impersonating coordinator evidence.
COORDINATOR_ROOT = ".apps_data/.coordinator/"
OBSERVATIONS_ROOT = COORDINATOR_ROOT + "checkpoint_observations/"
EVENTS_ROOT = COORDINATOR_ROOT + "event_occurrences/"
CALLS_PATH = OBSERVATIONS_ROOT + "mcp_calls.jsonl"
DELIVERIES_PATH = OBSERVATIONS_ROOT + "deliveries.jsonl"
TIMELINE_PATH = OBSERVATIONS_ROOT + "timeline.jsonl"
RUN_END_PATH = COORDINATOR_ROOT + "run_end.json"

SHARED_FILES_ROOT = "filesystem/"


def member_name(name: str) -> str:
    return name.removeprefix("./")
