"""Call the model through LiteLLM: retries, prompt-cache markers, and request repair per provider."""

import os
from enum import StrEnum
from typing import Any

import litellm
from litellm import acompletion
from litellm.exceptions import (
    APIConnectionError,
    BadGatewayError,
    BadRequestError,
    ContextWindowExceededError,
    InternalServerError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)
from litellm.files.main import ModelResponse
from litellm.types.utils import Message
from loguru import logger

# Langfuse tracing is off unless both keys are set. Every actor's calls pass through here, so one
# callback traces the whole cast. litellm reads the keys from env; they must never be logged.
_LANGFUSE_ENABLED = bool(os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"))
if _LANGFUSE_ENABLED:
    for _cb in (litellm.success_callback, litellm.failure_callback):
        if "langfuse" not in _cb:
            _cb.append("langfuse")
    logger.info("Langfuse tracing ENABLED (host={})", os.environ.get("LANGFUSE_HOST", "cloud default"))


def _langfuse_actor() -> str:
    """The coworker named by its private-dir env var, or the target agent."""
    fs_dir = os.environ.get("VCA_FILESYSTEM_DIR")
    return os.path.basename(fs_dir.rstrip("/")) if fs_dir else "target_agent"


from openai.types.chat.chat_completion_tool_param import ChatCompletionToolParam

import coworker_bench.agent.utils.litellm_patches  # noqa: F401
from coworker_bench.agent.models import LitellmAnyMessage
from coworker_bench.agent.utils.conversation import repair_messages
from coworker_bench.agent.utils.decorators import llm_attempt_ctx, llm_call_id_ctx, with_retry
from coworker_bench.agent.utils.error import CONTEXT_WINDOW_MARKERS, is_request_rejected_for_content
from coworker_bench.agent.utils.image_fetch import apply_anthropic_image_policy
from coworker_bench.agent.utils.settings import get_settings

settings = get_settings()

if settings.LITELLM_PROXY_API_BASE and settings.LITELLM_PROXY_API_KEY:
    litellm.use_litellm_proxy = True


def _proxy_headers(extra_headers: dict[str, str] | None) -> dict[str, str]:
    """The caller's headers plus the call id and attempt, so a proxy log can tell retries apart."""
    call_id = llm_call_id_ctx.get()
    hdrs = dict(extra_headers or {})
    if call_id:
        hdrs.setdefault("call_id", call_id)
        hdrs.setdefault("attempt", str(llm_attempt_ctx.get()))
    return hdrs


# Sent through extra_body because LiteLLMProxyChatConfig._map_openai_params silently drops top-level
# kwargs outside OPENAI_CHAT_COMPLETION_PARAMS.
_EXTRA_BODY_PASSTHROUGH_KEYS = frozenset({"chat_template_kwargs", "include_server_side_tool_invocations"})


def responses_args_to_completions(extra_args: dict[str, Any]) -> dict[str, Any]:
    """Turn the Responses API's `{"reasoning": {"effort": ...}}` into Chat Completions' `reasoning_effort`, which that endpoint requires."""
    result = {k: v for k, v in extra_args.items() if k != "reasoning"}
    reasoning = extra_args.get("reasoning")
    if isinstance(reasoning, dict):
        effort = reasoning.get("effort")
        if effort and "reasoning_effort" not in result:
            result["reasoning_effort"] = effort
    return result


def _split_extra_args(
    extra_args: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:

    top_level: dict[str, Any] = {}
    extra_body: dict[str, Any] = {}
    for k, v in extra_args.items():
        if k in _EXTRA_BODY_PASSTHROUGH_KEYS:
            extra_body[k] = v
        else:
            top_level[k] = v
    return top_level, extra_body


# OpenAI gpt-5.4+ rejects function tools with reasoning_effort on /v1/chat/completions, so those calls
# must take litellm's chat->Responses bridge. The bridge fires only when `reasoning_effort` is present
# at call time, so an explicit effort is set here. The reply is still a chat-shaped ModelResponse.


def _default_openai_reasoning_effort() -> str:
    return "medium"


def _maybe_inject_responses_bridge_effort(model: str, tools: Any, top_level_extra: dict[str, Any]) -> None:
    """For an OpenAI/Azure gpt-5.4+ or gpt-6 model with tools, make the bridge fire by defaulting `reasoning_effort` and allowing it (mutates `top_level_extra`).

    A no-op for anything else, and when litellm's GPT-5 config cannot be loaded."""
    if not model.startswith(("openai/", "azure/")):
        return
    if not tools:
        return
    try:
        from litellm.llms.openai.chat.gpt_5_transformation import OpenAIGPT5Config

        if not OpenAIGPT5Config.is_model_gpt_5_4_plus_model(model):
            return
    except Exception:  # pragma: no cover - litellm's GPT-5 config is missing: leave the call as it is
        return
    if top_level_extra.get("reasoning_effort") is None:
        top_level_extra["reasoning_effort"] = _default_openai_reasoning_effort()
    # litellm's generic OpenAI config (gpt-6) rejects reasoning_effort before the bridge can use it.
    allowed = list(top_level_extra.get("allowed_openai_params") or [])
    if "reasoning_effort" not in allowed:
        top_level_extra["allowed_openai_params"] = [*allowed, "reasoning_effort"]


class CacheControlAllowlist(StrEnum):
    """Targets that need an explicit Anthropic-style ``cache_control`` to cache prompts; other providers cache automatically.

    A member is a LiteLLM provider prefix, or a full ``provider/model`` string for one model."""

    ANTHROPIC = "anthropic"
    BEDROCK = "bedrock"


_CACHE_CONTROL_ALLOWLIST: frozenset[str] = frozenset(member.value for member in CacheControlAllowlist)
# The 5-minute TTL is pinned so a change to Anthropic's default cannot alter it silently.
_EPHEMERAL_CACHE: dict[str, str] = {"type": "ephemeral", "ttl": "5m"}


def _is_cache_control_allowed(model: str) -> bool:
    """Whether ``model`` accepts ``cache_control``, read from the model prefix.

    ``litellm.get_llm_provider`` returns ``"litellm_proxy"`` behind a proxy, losing the real provider."""
    provider = model.split("/", 1)[0] if "/" in model else None
    return provider in _CACHE_CONTROL_ALLOWLIST or model in _CACHE_CONTROL_ALLOWLIST


def _is_empty_text_block(block: Any) -> bool:
    """Whether ``block`` is a text block with empty or whitespace-only text.

    Anthropic rejects ``cache_control`` on one, and the marker makes LiteLLM keep a block it would
    otherwise drop, so the cache helpers must never mark one."""
    return block.get("type") == "text" and not (block.get("text") or "").strip()


def _content_is_empty(content: Any) -> bool:
    """Whether ``content`` is None, blank, an empty list, or only empty text blocks."""
    if content is None:
        return True
    if isinstance(content, str):
        return not content.strip()
    if isinstance(content, list):
        return all(isinstance(b, dict) and _is_empty_text_block(b) for b in content)
    return False


def _with_cached_system_prompt(messages: list[LitellmAnyMessage], model: str) -> list[LitellmAnyMessage]:
    """``messages`` with the first system message's last block marked cacheable. Idempotent."""
    if not _is_cache_control_allowed(model):
        return messages

    # The pyright ignores below: OpenAI's TypedDicts do not model ``cache_control``, which LiteLLM passes to Anthropic.
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict) or msg.get("role") != "system":
            continue
        content = msg.get("content")
        if isinstance(content, str) and content:
            block = {"type": "text", "text": content, "cache_control": _EPHEMERAL_CACHE}
            new_msg: LitellmAnyMessage = {"role": "system", "content": [block]}  # pyright: ignore[reportAssignmentType]
            return [*messages[:i], new_msg, *messages[i + 1 :]]
        if isinstance(content, list) and content:
            last = content[-1]
            if isinstance(last, dict) and "cache_control" not in last and not _is_empty_text_block(last):
                cached_last = {**last, "cache_control": _EPHEMERAL_CACHE}
                new_msg: LitellmAnyMessage = {  # pyright: ignore[reportAssignmentType]
                    **msg,
                    "content": [*content[:-1], cached_last],
                }
                return [*messages[:i], new_msg, *messages[i + 1 :]]
        return messages
    return messages


def _with_cached_tools(tools: list[ChatCompletionToolParam], model: str) -> list[ChatCompletionToolParam]:
    """``tools`` with the last tool marked cacheable, which caches the whole system+tools prefix. Idempotent.

    The marker sits at the top level of the tool dict, where LiteLLM's Anthropic transformer reads it."""
    if not _is_cache_control_allowed(model):
        return tools
    if not tools:
        return tools
    last = tools[-1]
    if not isinstance(last, dict) or last.get("cache_control") is not None:
        return tools
    cached_last = {**last, "cache_control": _EPHEMERAL_CACHE}
    return [*tools[:-1], cached_last]  # pyright: ignore[reportReturnType]


def _with_cached_last_message(messages: list[LitellmAnyMessage], model: str) -> list[LitellmAnyMessage]:
    """``messages`` with the last message marked cacheable.

    History is append-only, so the marker extends the cached prefix through every earlier message.
    Pydantic ``Message`` instances are skipped; the system and tools markers still cover the static prefix.
    Idempotent."""
    if not _is_cache_control_allowed(model):
        return messages
    if not messages:
        return messages
    last = messages[-1]
    if not isinstance(last, dict):
        return messages

    content = last.get("content")

    if isinstance(content, str):
        if not content:
            return messages
        block = {"type": "text", "text": content, "cache_control": _EPHEMERAL_CACHE}
        new_msg: LitellmAnyMessage = {**last, "content": [block]}  # pyright: ignore[reportAssignmentType]
        return [*messages[:-1], new_msg]

    if isinstance(content, list) and content:
        last_block = content[-1]
        if isinstance(last_block, dict) and "cache_control" not in last_block and not _is_empty_text_block(last_block):
            cached_block = {**last_block, "cache_control": _EPHEMERAL_CACHE}
            new_msg_list: LitellmAnyMessage = {  # pyright: ignore[reportAssignmentType]
                **last,
                "content": [*content[:-1], cached_block],
            }
            return [*messages[:-1], new_msg_list]

    return messages


_ANTHROPIC_EMPTY_TEXT_PLACEHOLDER = "[empty]"


def _with_nonempty_text_content(
    messages: list[LitellmAnyMessage],
) -> list[LitellmAnyMessage]:
    """Replace empty text content with a placeholder, because Anthropic rejects any empty or whitespace-only text block with a 400.

    ``None`` content is left alone: it is omitted from the request, which is valid for a tool-call-only turn."""
    placeholder = _ANTHROPIC_EMPTY_TEXT_PLACEHOLDER
    normalized: list[LitellmAnyMessage] = []
    for msg in messages:
        if isinstance(msg, Message):
            if msg.content == "":
                msg = msg.model_copy(update={"content": placeholder})
            normalized.append(msg)
            continue
        if isinstance(msg, dict):
            content = msg.get("content")
            if content == "" or content == []:
                msg = {**msg, "content": placeholder}
            elif isinstance(content, list):
                new_content = [
                    {**block, "text": placeholder}
                    if isinstance(block, dict) and block.get("type") == "text" and not block.get("text")
                    else block
                    for block in content
                ]
                if new_content != content:
                    msg = {**msg, "content": new_content}  # pyright: ignore[reportArgumentType]
        normalized.append(msg)
    return normalized


def _drop_trailing_empty_assistant(
    messages: list[LitellmAnyMessage],
) -> list[LitellmAnyMessage]:
    """Drop a trailing empty assistant "prefill" turn, which Anthropic rejects under extended thinking.

    A turn carrying tool_calls, thinking_blocks or reasoning_content is kept, as are non-empty prefills."""
    if not messages:
        return messages
    last = messages[-1]
    if isinstance(last, Message):
        if (
            last.role == "assistant"
            and not last.tool_calls
            and not getattr(last, "thinking_blocks", None)
            and not getattr(last, "reasoning_content", None)
            and _content_is_empty(last.content)
        ):
            return messages[:-1]
        return messages
    if (
        isinstance(last, dict)
        and last.get("role") == "assistant"
        and not last.get("tool_calls")
        and not last.get("thinking_blocks")
        and not last.get("reasoning_content")
        and _content_is_empty(last.get("content"))
    ):
        return messages[:-1]
    return messages


def _is_context_window_error(e: Exception) -> bool:
    """A context-window error LiteLLM classed as a plain BadRequestError (Gemini does this), found by message."""
    # A throttle can say "too many tokens" too, and must stay on the backoff ladder.
    if not isinstance(e, BadRequestError):
        return False
    error_str = str(e).lower()
    return any(pattern in error_str for pattern in CONTEXT_WINDOW_MARKERS)


def _is_non_retriable_bad_request(e: Exception) -> bool:
    """A BadRequestError that is deterministic and must not be retried.

    Patterns must be specific enough not to match transient errors such as rate limits."""
    error_str = str(e).lower()

    non_retriable_patterns = [
        "tools are supported",
        "too many tools",
        "model not found",
        "does not exist",
        "invalid api key",
        "authentication failed",
        "unauthorized",
        "unsupported parameter",
        "unsupported value",
        "unknown parameter",
        # The harness built a wrong request body, so every retry gets the same answer.
        "invalid json payload received",
        "invalid value for 'messages[",
        "does not support multimodal",
        "is not a multimodal model",
        # Local model servers: ollama says `model "x" not found, try pulling it first`, and the quoted
        # name defeats the "model not found" substring.
        "try pulling it first",
        "no such model",
        # A model id litellm cannot route: the retry ladder would outlast the run's timeout.
        "llm provider not provided",
        "text content blocks must be non-empty",
        "text content blocks must contain non-whitespace text",
        "max allowed size for many-image",
        "2000 pixels",
        "exceeds 5 mb",
        "5242880",
    ]

    return any(pattern in error_str for pattern in non_retriable_patterns)


def _should_skip_retry(e: Exception) -> bool:

    return _is_context_window_error(e) or is_request_rejected_for_content(e) or _is_non_retriable_bad_request(e)


def _env_num(name: str, default, cast, lo, hi):
    """A numeric env override clamped to [lo, hi]; an unparsable value falls back to the default."""
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return min(hi, max(lo, cast(raw)))
    except (TypeError, ValueError):
        logger.warning("{}={!r} is not a number — using the default {}", name, raw, default)
        return default


# The defaults (10 attempts from 5s) sleep about 43 minutes before giving up: right for a rate-limited
# API, wrong for a local server that is not listening. The compiler sets LLM_MAX_RETRIES in each
# coworker's env (compiler/coordinator.py) so its retries fit inside the turn's timeout.
_MAX_RETRIES = _env_num("LLM_MAX_RETRIES", 10, int, 1, 20)
_BASE_BACKOFF = 5.0


@with_retry(
    max_retries=_MAX_RETRIES,
    base_backoff=_BASE_BACKOFF,
    jitter=5,
    retry_on=(
        RateLimitError,
        Timeout,
        BadRequestError,
        ServiceUnavailableError,
        APIConnectionError,
        InternalServerError,
        BadGatewayError,
    ),
    skip_on=(ContextWindowExceededError,),
    skip_if=_should_skip_retry,
)
async def generate_response(
    model: str,
    messages: list[LitellmAnyMessage],
    tools: list[ChatCompletionToolParam],
    llm_response_timeout: int,
    extra_args: dict[str, Any],
    trajectory_id: str | None = None,
    routing: dict[str, Any] | None = None,
) -> ModelResponse:
    """One model call with retries. `routing` (a gateway's api_base, headers, provider) overrides the model's extra args and the proxy fallback."""
    messages = repair_messages(messages)
    top_level_extra, extra_body = _split_extra_args(responses_args_to_completions(extra_args))
    _maybe_inject_responses_bridge_effort(model, tools, top_level_extra)
    if model.startswith("anthropic/"):
        messages = apply_anthropic_image_policy(messages, tools, model=model)
        # Dropped before the placeholder fill below would turn it into an invalid prefill.
        messages = _drop_trailing_empty_assistant(messages)
        messages = _with_nonempty_text_content(messages)
    cached_messages = _with_cached_last_message(_with_cached_system_prompt(messages, model), model)
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": cached_messages,
        "timeout": llm_response_timeout,
        # @with_retry owns retries; zero here so the proxy does not retry on top. A caller's extra args override it.
        "num_retries": 0,
        **top_level_extra,
    }

    if tools:
        kwargs["tools"] = _with_cached_tools(tools, model)

    if _LANGFUSE_ENABLED:
        md = kwargs.setdefault("metadata", {})
        md.setdefault("trace_name", _langfuse_actor())
        md.setdefault("tags", [])
        if f"actor:{_langfuse_actor()}" not in md["tags"]:
            md["tags"].append(f"actor:{_langfuse_actor()}")

    # Set explicitly because some model paths ignore litellm.use_litellm_proxy for acompletion().
    if settings.LITELLM_PROXY_API_BASE and settings.LITELLM_PROXY_API_KEY:
        kwargs.setdefault("api_base", settings.LITELLM_PROXY_API_BASE)
        kwargs.setdefault("api_key", settings.LITELLM_PROXY_API_KEY)
        kwargs["extra_headers"] = _proxy_headers(kwargs.get("extra_headers"))

    if routing:
        kwargs.update(routing)

    if extra_body:
        kwargs["extra_body"] = extra_body

    response = await acompletion(**kwargs)
    return ModelResponse.model_validate(response)
