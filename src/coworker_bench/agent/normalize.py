"""Collapse non-text blocks in tool-message content into text placeholders.

LiteLLM types tool-message content as text blocks only, so an `image_url` block in a tool result
makes `model_dump` fail when the trajectory is written.
"""

from __future__ import annotations

import copy
from typing import Any

from litellm.types.utils import Message

# Annotations use `Any` because models.py imports this module; importing its message union back would be a cycle.


def _block_placeholder(block: dict[str, Any]) -> dict[str, Any]:
    """Convert a non-text content block into a text placeholder."""
    block_type = block.get("type") or "unknown"
    label = block_type

    if block_type == "image_url":
        image_url = block.get("image_url")
        if isinstance(image_url, dict):
            url = image_url.get("url") or ""
        elif isinstance(image_url, str):
            url = image_url
        else:
            url = ""
        if url.startswith("data:") and ";" in url:
            mime = url.split(":", 1)[1].split(";", 1)[0]
            label = f"image_url {mime}"

    return {"type": "text", "text": f"[{label} content elided from trajectory report]"}


def _normalize_tool_content(content: Any) -> Any:
    """Replace any non-text blocks in tool-message content with text placeholders."""
    if not isinstance(content, list):
        return content

    normalized: list[Any] = []
    touched = False
    for block in content:
        if isinstance(block, dict) and block.get("type") and block.get("type") != "text":
            normalized.append(_block_placeholder(block))
            touched = True
        else:
            normalized.append(block)
    return normalized if touched else content


def normalize_message_for_report(msg: Any) -> Any:
    """A copy of `msg` with tool-message content stripped of non-text blocks; anything else is returned as is."""
    if isinstance(msg, Message):
        if msg.role != "tool":
            return msg
        normalized_content = _normalize_tool_content(msg.content)
        if normalized_content is msg.content:
            return msg
        return msg.model_copy(update={"content": normalized_content})

    if not isinstance(msg, dict):
        return msg
    if msg.get("role") != "tool":
        return msg
    normalized_content = _normalize_tool_content(msg.get("content"))
    if normalized_content is msg.get("content"):
        return msg
    copied = copy.copy(msg)
    copied["content"] = normalized_content
    return copied


def normalize_messages_for_report(messages: list[Any]) -> list[Any]:
    """Normalize each message in a list."""
    return [normalize_message_for_report(m) for m in messages]
