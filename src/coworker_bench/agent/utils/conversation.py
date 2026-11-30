"""Repair a message list for each request: every tool call's arguments are a JSON object string and every tool call has a result.

A model that stops inside a tool call leaves truncated arguments, and some providers reject the whole
request from then on, which would end the run as an outage for the model's own fault. The repair is
applied to a copy, so the saved trajectory keeps what the model wrote.
"""

from __future__ import annotations

import copy
import json
from typing import Any

INVALID_ARGUMENTS_KEY = "_invalid_arguments"
RAW_ARGUMENTS_CHARS = 4000
UNANSWERED_RESULT = "This tool call received no result."


def _reject_constant(name: str) -> Any:
    # NaN and Infinity parse in Python but are not JSON.
    raise ValueError(f"{name} is not JSON")


def arguments_object(raw: Any) -> str | None:
    """`raw` as the JSON object string a provider accepts, or None when it is one already.

    An empty string is a call with no arguments (some providers send ""), so it becomes "{}"."""
    if isinstance(raw, dict):
        return json.dumps(raw)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return "{}"
    if isinstance(raw, str):
        try:
            if isinstance(json.loads(raw, parse_constant=_reject_constant), dict):
                return None
        except ValueError:
            pass
    text = raw if isinstance(raw, str) else json.dumps(raw, default=str)
    return json.dumps({INVALID_ARGUMENTS_KEY: text[:RAW_ARGUMENTS_CHARS]})


def _get(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _set(obj: Any, name: str, value: Any) -> None:
    if isinstance(obj, dict):
        obj[name] = value
    else:
        setattr(obj, name, value)


def _copy(message: Any) -> Any:
    if hasattr(message, "model_copy"):
        return message.model_copy(deep=True)
    return copy.deepcopy(message)


def repair_messages(messages: list[Any]) -> list[Any]:
    """A new list for the request. A message that needs repair is deep-copied, so the loop's history is never changed.

    A missing tool result is inserted after the results that follow its assistant turn."""
    repaired: list[Any] = []
    pending: list[dict[str, Any]] = []
    for message in messages:
        role = _get(message, "role")
        if role != "tool" and pending:
            repaired.extend(pending)
            pending = []
        if role == "tool":
            answered = _get(message, "tool_call_id")
            pending = [p for p in pending if p["tool_call_id"] != answered]
            repaired.append(message)
            continue
        if role != "assistant":
            repaired.append(message)
            continue
        outbound = message
        for index, call in enumerate(_get(message, "tool_calls") or []):
            function = _get(call, "function")
            fixed = arguments_object(_get(function, "arguments")) if function is not None else None
            if fixed is not None:
                if outbound is message:
                    outbound = _copy(message)
                _set(_get(_get(outbound, "tool_calls")[index], "function"), "arguments", fixed)
            call_id = _get(call, "id")
            if call_id:
                pending.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": _get(function, "name") or "",
                        "content": UNANSWERED_RESULT,
                    }
                )
        repaired.append(outbound)
    repaired.extend(pending)
    return repaired
