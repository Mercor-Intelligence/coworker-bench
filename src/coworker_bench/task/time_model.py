"""Shared validation for the coordinator's time-model policy."""

from __future__ import annotations

import math
from copy import deepcopy
from datetime import UTC, datetime
from typing import cast

# Mirrors coordinator policy validation without importing across the project boundary.
TIME_MODEL_SECTION_KEYS = {
    "reasoning": {"mode", "seconds", "tokens_per_second", "max_seconds"},
    "tools": {"mode", "seconds"},
}
TIME_MODEL_MODES = {
    "reasoning": {"fixed", "real", "tokens"},
    "tools": {"fixed", "real"},
}


def sim_instant(value: object) -> datetime | None:
    """A recorded or authored ISO time as an instant, or None when it is not one. A time with no UTC offset is
    UTC, as the world's clock reads it (environment/coordinator/clock.py: `_as_utc_aware`)."""
    try:
        t = datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None
    if t is None:
        return None
    return t if t.tzinfo is not None else t.replace(tzinfo=UTC)


TIME_MODEL_TOP_LEVEL_KEYS = set(TIME_MODEL_SECTION_KEYS) | {"allow_await_next"}
DEFAULT_TIME_MODEL = {
    "reasoning": {
        "mode": "fixed",
        "seconds": 30.0,
        "tokens_per_second": 30.0,
        "max_seconds": None,
    },
    "tools": {
        "mode": "fixed",
        "seconds": 0.0,
    },
    "allow_await_next": True,
}


def _strip_annotations(value: object) -> object:
    if isinstance(value, dict):
        return {key: _strip_annotations(item) for key, item in value.items() if not key.startswith("_")}
    if isinstance(value, list):
        return [_strip_annotations(item) for item in value]
    return value


def time_model_errors(policy: object) -> list[str]:
    """Return human-readable validation errors for a time-model policy."""
    errors: list[str] = []
    if not isinstance(policy, dict):
        return ["expected a non-empty JSON object"]
    if not policy:
        return ["expected a non-empty JSON object"]

    unknown = sorted(set(policy) - TIME_MODEL_TOP_LEVEL_KEYS)
    if unknown:
        errors.append(f"unknown key(s): {unknown}")

    if "allow_await_next" in policy and not isinstance(policy["allow_await_next"], bool):
        errors.append("allow_await_next must be boolean")

    for section, keys in TIME_MODEL_SECTION_KEYS.items():
        if section not in policy:
            continue
        section_value = policy[section]
        if not isinstance(section_value, dict):
            errors.append(f"{section} must be an object")
            continue
        unknown = sorted(set(section_value) - keys)
        if unknown:
            errors.append(f"unknown {section} key(s): {unknown}")
        if "mode" in section_value and section_value["mode"] not in TIME_MODEL_MODES[section]:
            errors.append(f"{section}.mode has invalid value {section_value['mode']!r}")
        for key in ("seconds", "tokens_per_second", "max_seconds"):
            if key not in section_value:
                continue
            number = section_value[key]
            if key == "max_seconds" and number is None:
                continue
            if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
                errors.append(f"{section}.{key} must be a finite number")
            elif key == "tokens_per_second" and number <= 0:
                errors.append(f"{section}.{key} must be greater than zero")
            elif key != "tokens_per_second" and number < 0:
                errors.append(f"{section}.{key} cannot be negative")
    return errors


def resolve_time_model(task_level: object = None, run_level: object = None) -> dict:
    """Resolve a full, coordinator-shaped policy from task and run overrides."""
    cleaned_task = cast(dict[str, object], _strip_annotations(task_level)) if task_level is not None else {}
    cleaned_run = cast(dict[str, object], _strip_annotations(run_level)) if run_level is not None else {}
    for label, raw, policy in (
        ("runDefaults.timeModel", task_level, cleaned_task),
        ("explicit run timeModel", run_level, cleaned_run),
    ):
        if raw is None:
            continue
        errors = time_model_errors(policy)
        if errors:
            raise ValueError(f"{label}: " + "; ".join(errors))

    resolved = deepcopy(DEFAULT_TIME_MODEL)
    for section in ("reasoning", "tools"):
        resolved_section = resolved[section]
        task_section = cleaned_task.get(section)
        run_section = cleaned_run.get(section)
        if isinstance(resolved_section, dict):
            if isinstance(task_section, dict):
                resolved_section.update(task_section)
            if isinstance(run_section, dict):
                resolved_section.update(run_section)
    for key in ("allow_await_next",):
        if key in cleaned_task:
            resolved[key] = cleaned_task[key]
        if key in cleaned_run:
            resolved[key] = cleaned_run[key]
    errors = time_model_errors(resolved)
    if errors:
        raise ValueError("resolved timeModel: " + "; ".join(errors))
    return resolved
