"""Normalize MCP images for Anthropic and keep a request within its image count and byte limits."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from io import BytesIO
from typing import Any

from loguru import logger
from openai.types.chat.chat_completion_tool_param import ChatCompletionToolParam
from PIL import Image

from coworker_bench.agent.models import LitellmAnyMessage, get_msg_attr, get_msg_content

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_ANTHROPIC_MANY_IMAGE_DIMENSION = 2000
MAX_ANTHROPIC_REQUEST_BYTES = 32 * 1024 * 1024
MAX_ANTHROPIC_IMAGES_PER_REQUEST = 600
MIN_ANTHROPIC_IMAGES_FOR_DOWNSCALE = 20
_IMAGE_URL_BLOCK_OVERHEAD_BYTES = 80


class AnthropicRequestImageBudgetError(Exception):
    """Anthropic's image limits cannot be met by resizing."""

    image_count: int
    max_count: int

    def __init__(self, image_count: int, max_count: int) -> None:
        self.image_count = image_count
        self.max_count = max_count
        super().__init__(f"Anthropic image count exceeds limit: {image_count} images (limit: {max_count})")


def _b64_len(raw: bytes) -> int:
    """Length of the base64 encoding of `raw`, without encoding it."""
    n = len(raw)
    return 0 if n == 0 else 4 * ((n + 2) // 3)


def _encode_image_under_budget(img: Image.Image, *, max_b64_bytes: int = MAX_IMAGE_BYTES) -> tuple[bytes, str]:
    """Re-encode an image to at most max_b64_bytes of base64."""
    working = img
    if working.mode not in ("RGB", "L"):
        if working.mode in ("RGBA", "LA") or (working.mode == "P" and "transparency" in working.info):
            buf = BytesIO()
            working.save(buf, format="PNG", optimize=True)
            raw = buf.getvalue()
            if _b64_len(raw) <= max_b64_bytes:
                return raw, "image/png"
        working = working.convert("RGB")

    for quality in (85, 70, 50, 30):
        buf = BytesIO()
        working.save(buf, format="JPEG", quality=quality, optimize=True)
        raw = buf.getvalue()
        if _b64_len(raw) <= max_b64_bytes:
            return raw, "image/jpeg"

    w, h = working.size
    while max(w, h) > 256:
        w = max(1, w * 3 // 4)
        h = max(1, h * 3 // 4)
        resized = working.resize((w, h), Image.Resampling.LANCZOS)
        buf = BytesIO()
        resized.save(buf, format="JPEG", quality=30, optimize=True)
        raw = buf.getvalue()
        if _b64_len(raw) <= max_b64_bytes:
            return raw, "image/jpeg"
        working = resized

    buf = BytesIO()
    working.save(buf, format="JPEG", quality=30, optimize=True)
    return buf.getvalue(), "image/jpeg"


def normalize_mcp_image_for_anthropic(
    data_b64: str,
    mime_type: str,
    *,
    downscale: bool,
    max_b64_bytes: int | None = None,
) -> tuple[str, str]:

    limit = max_b64_bytes if max_b64_bytes is not None else MAX_IMAGE_BYTES
    try:
        raw = base64.b64decode(data_b64, validate=True)
    except Exception:
        return data_b64, mime_type

    try:
        img = Image.open(BytesIO(raw))
        img.load()
    except Exception:
        return data_b64, mime_type

    changed = False
    if downscale and max(img.size) > MAX_ANTHROPIC_MANY_IMAGE_DIMENSION:
        img.thumbnail(
            (MAX_ANTHROPIC_MANY_IMAGE_DIMENSION, MAX_ANTHROPIC_MANY_IMAGE_DIMENSION),
            Image.Resampling.LANCZOS,
        )
        changed = True

    if len(data_b64) <= limit and not changed:
        return data_b64, mime_type

    encoded, mime = _encode_image_under_budget(img, max_b64_bytes=limit)
    return base64.b64encode(encoded).decode("ascii"), mime


@dataclass
class _ImageSlot:
    block: dict[str, Any]


def _count_image_url_blocks(messages: list[LitellmAnyMessage]) -> int:
    total = 0
    for msg in messages:
        content = get_msg_content(msg)
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "image_url":
                    total += 1
    return total


def _parse_data_uri(url: str) -> tuple[str, str] | None:
    if not url.startswith("data:") or ";base64," not in url:
        return None
    header, payload = url.split(";base64,", 1)
    mime = header[5:] or "application/octet-stream"
    return mime, payload


def _copy_messages_and_collect_data_uri_slots(
    messages: list[LitellmAnyMessage],
) -> tuple[list[LitellmAnyMessage], list[_ImageSlot]]:
    from litellm.types.utils import Message

    copied: list[LitellmAnyMessage] = []
    slots: list[_ImageSlot] = []

    for msg in messages:
        if isinstance(msg, dict):
            msg_copy: dict[str, Any] = dict(msg)
            content = msg.get("content")
            if isinstance(content, list):
                new_content: list[Any] = []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "image_url":
                        new_block = dict(block)
                        image_url = new_block.get("image_url")
                        if isinstance(image_url, dict):
                            new_block["image_url"] = dict(image_url)
                            url = new_block["image_url"].get("url")
                            if isinstance(url, str) and _parse_data_uri(url):
                                slots.append(_ImageSlot(block=new_block))
                        new_content.append(new_block)
                    else:
                        new_content.append(block)
                msg_copy["content"] = new_content
            copied.append(msg_copy)  # pyright: ignore[reportArgumentType]
            continue

        if isinstance(msg, Message):
            pydantic_copy = msg.model_copy(deep=True)
            content = pydantic_copy.content
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "image_url":
                        continue
                    image_url = block.get("image_url")
                    if not isinstance(image_url, dict):
                        continue
                    url = image_url.get("url")
                    if isinstance(url, str) and _parse_data_uri(url):
                        slots.append(_ImageSlot(block=block))
            copied.append(pydantic_copy)
            continue

        copied.append(msg)

    return copied, slots


def _estimate_tool_calls_bytes(tool_calls: Any) -> int:

    if not tool_calls:
        return 0
    total = 0
    for tc in tool_calls:
        if isinstance(tc, dict):
            total += len(json.dumps(tc, default=str).encode())
            continue
        if hasattr(tc, "function"):
            tc_id = getattr(tc, "id", "") or ""
            fn = getattr(tc, "function", None)
            name = getattr(fn, "name", "") if fn else ""
            raw_args = getattr(fn, "arguments", "") if fn else ""
            total += len(str(tc_id).encode())
            total += len(str(name).encode())
            if isinstance(raw_args, str):
                total += len(raw_args.encode())
            elif raw_args:
                total += len(json.dumps(raw_args, default=str).encode())
            continue
        total += len(str(tc).encode())
    return total


def _estimate_non_image_bytes(
    messages: list[LitellmAnyMessage],
    tools: list[ChatCompletionToolParam] | None,
) -> int:
    total = 0
    for msg in messages:
        for key in ("role", "name", "tool_call_id"):
            val = get_msg_attr(msg, key)
            if isinstance(val, str):
                total += len(val.encode())
        total += _estimate_tool_calls_bytes(get_msg_attr(msg, "tool_calls"))
        content = get_msg_content(msg)
        if isinstance(content, str):
            total += len(content.encode())
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                block_type = block.get("type")
                if block_type == "image_url":
                    total += _IMAGE_URL_BLOCK_OVERHEAD_BYTES
                elif block_type == "text":
                    text = block.get("text", "")
                    if isinstance(text, str):
                        total += len(text.encode())
                else:
                    total += len(json.dumps(block, default=str).encode())
    if tools:
        total += len(json.dumps(tools, default=str).encode())
    return total


def apply_anthropic_image_policy(
    messages: list[LitellmAnyMessage],
    tools: list[ChatCompletionToolParam] | None,
    *,
    model: str,
) -> list[LitellmAnyMessage]:
    """Shrink inline images in the history to fit Anthropic's limits; raise if the image count alone is over."""
    if not model.startswith("anthropic/"):
        return messages

    image_count = _count_image_url_blocks(messages)
    if image_count > MAX_ANTHROPIC_IMAGES_PER_REQUEST:
        raise AnthropicRequestImageBudgetError(image_count, MAX_ANTHROPIC_IMAGES_PER_REQUEST)

    if image_count == 0:
        return messages

    copied, slots = _copy_messages_and_collect_data_uri_slots(messages)
    if not slots:
        return copied

    downscale_all = image_count >= MIN_ANTHROPIC_IMAGES_FOR_DOWNSCALE
    text_bytes = _estimate_non_image_bytes(messages, tools)
    remaining = max(0, MAX_ANTHROPIC_REQUEST_BYTES - text_bytes)
    per_image_b64 = min(MAX_IMAGE_BYTES, remaining // max(1, len(slots)))

    for slot in slots:
        image_url = slot.block.get("image_url")
        if not isinstance(image_url, dict):
            continue
        url = image_url.get("url")
        if not isinstance(url, str):
            continue
        parsed = _parse_data_uri(url)
        if parsed is None:
            logger.debug("apply_anthropic_image_policy: skipping non-data image_url")
            continue
        mime, data_b64 = parsed
        out_b64, out_mime = normalize_mcp_image_for_anthropic(
            data_b64,
            mime,
            downscale=downscale_all,
            max_b64_bytes=per_image_b64,
        )
        image_url["url"] = f"data:{out_mime};base64,{out_b64}"

    return copied
