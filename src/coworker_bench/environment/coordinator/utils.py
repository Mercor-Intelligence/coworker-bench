"""Shared helpers: timestamps, tool-result summaries, gateway checks and atomic JSON writes."""

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

from fastmcp import Client as FastMCPClient
from fastmcp.client.client import CallToolResult
from fastmcp.tools import ToolResult
from pydantic import JsonValue

from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import envelope_of, outcome


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def result_text(result: ToolResult | CallToolResult) -> str:
    """Every text block of a tool result, joined and uncut (the summary below is cut short)."""
    texts = (getattr(item, "text", None) for item in result.content or [])
    return " ".join(t for t in texts if isinstance(t, str))


def summarize_tool_result(
    result: ToolResult | CallToolResult,
    *,
    text_cap: int = 500,
    tool_name: str = "",
) -> dict[str, JsonValue]:
    """What the call log keeps of a result: the first text blocks cut at `text_cap`, plus the `outcome`
    from the app's envelope, which is never cut so readers do not parse the text."""
    structured_content = result.structured_content
    content = result.content

    text_parts: list[str] = []
    if isinstance(content, list):
        for item in content[:3]:
            text = getattr(item, "text", None)
            if text is None and isinstance(item, dict):
                text = item.get("text")
            if isinstance(text, str):
                text_parts.append(text[:text_cap])

    summary: dict[str, JsonValue] = {"content_items": len(content or [])}
    if text_parts:
        summary["text"] = "\n".join(text_parts)
    if structured_content is not None:
        summary["has_structured_content"] = True
        if envelope_of(structured_content) is not None:
            seen = outcome(tool_name, structured_content, None)
            summary["outcome"] = {
                "ok": seen.ok,
                "code": seen.code,
                "id": seen.id,
                "changed": seen.changed,
                "act_failed": seen.act_failed,
            }
    return summary


def get_mcp_gateway_url() -> str:
    port = os.environ.get("PORT", "8080")
    return f"http://127.0.0.1:{port}/mcp/"


async def validate_mcp_gateway_url(mcp_gateway_url: str) -> None:
    schema = {
        "mcpServers": {
            "gateway": {
                "transport": "streamable-http",
                "url": mcp_gateway_url,
            }
        }
    }
    try:
        async with FastMCPClient(schema) as client:
            await client.list_tools()
    except Exception as e:
        raise RuntimeError(f"Environment Coordinator could not reach MCP gateway at {mcp_gateway_url}: {e}") from e


def get_agents_cwd() -> str:
    """The agent runtime every coworker turn runs from (runtimes/agent/); its code is found through the inherited PYTHONPATH."""
    here = Path(__file__).resolve()
    for root in here.parents:
        runtime = root / "runtimes" / "agent"
        if (runtime / "pyproject.toml").is_file() and (root / "src" / "coworker_bench" / "agent" / "main.py").is_file():
            return str(runtime)
    raise RuntimeError(f"Could not locate runtimes/agent near the coordinator at {here}")


def write_json(path: Path, data: dict[str, JsonValue]) -> None:
    write_text_atomic(path, json.dumps(data, indent=2, sort_keys=True))


def write_text_atomic(path: Path, text: str) -> None:
    """Write `text` to `path` so a reader sees the old file or the new one, never a torn one.

    A torn delivery cursor would read as 0 and offer a coworker every old mail again."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{time.monotonic_ns()}.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)
