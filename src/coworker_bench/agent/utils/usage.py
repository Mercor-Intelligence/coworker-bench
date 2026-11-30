"""Token usage tracking for agent LLM calls."""

from typing import Any

import litellm
from litellm.files.main import ModelResponse
from litellm.types.utils import Usage


def _call_cost_usd(model: str, usage: Usage) -> float | None:
    """USD for `usage` at the requested `model`'s price; None when unknown, never 0.0 for tokens."""
    try:
        cost = litellm.completion_cost(completion_response=ModelResponse(model=model, usage=usage))
    except Exception:  # noqa: BLE001 - LiteLLM raises a provider error for a model it cannot price
        return None
    if cost or not (usage.prompt_tokens or usage.completion_tokens):
        return float(cost)
    return None


def _coerce_int(value: Any) -> int:
    """A usage attribute as a non-negative int; LiteLLM sometimes leaves these None, strings or floats."""
    if value is None:
        return 0
    try:
        return int(value) if int(value) > 0 else 0
    except (TypeError, ValueError):
        return 0


def _get_attr_or_item(obj: Any, key: str) -> Any:
    """A key from a model, dataclass or dict."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


class UsageTracker:
    """Accumulates token usage across multiple LLM calls during agent execution."""

    def __init__(self) -> None:
        self.prompt_tokens: int = 0
        self.completion_tokens: int = 0
        self.final_answer_tokens: int = 0
        self.max_prompt_tokens: int = 0
        self.compaction_count: int = 0
        self.reasoning_tokens: int = 0
        self.cached_tokens: int = 0
        self.cache_creation_tokens: int = 0
        # USD over the calls LiteLLM could price; an unpriced call counts in `unpriced_calls`, not as $0.
        self.cost_usd: float | None = None
        self.unpriced_calls: int = 0
        self.call_log: list[dict[str, Any]] = []

    def track(self, response: ModelResponse, model: str) -> None:
        """Accumulate usage from a response to a request for `model`."""
        usage = getattr(response, "usage", None)
        if usage is None:
            return

        call_prompt_tokens = _coerce_int(getattr(usage, "prompt_tokens", 0))
        call_completion_tokens = _coerce_int(getattr(usage, "completion_tokens", 0))

        self.prompt_tokens += call_prompt_tokens
        self.completion_tokens += call_completion_tokens
        self.final_answer_tokens = call_completion_tokens
        self.max_prompt_tokens = max(self.max_prompt_tokens, call_prompt_tokens)

        completion_details = getattr(usage, "completion_tokens_details", None)
        call_reasoning_tokens = _coerce_int(_get_attr_or_item(completion_details, "reasoning_tokens"))
        self.reasoning_tokens += call_reasoning_tokens

        prompt_details = getattr(usage, "prompt_tokens_details", None)
        # Fall back to the flat Anthropic attributes for a backend LiteLLM did not normalize.
        cached = _get_attr_or_item(prompt_details, "cached_tokens")
        if not cached:
            cached = getattr(usage, "cache_read_input_tokens", None)
        call_cached_tokens = _coerce_int(cached)
        self.cached_tokens += call_cached_tokens

        cache_creation = _get_attr_or_item(prompt_details, "cache_creation_tokens")
        if not cache_creation:
            cache_creation = getattr(usage, "cache_creation_input_tokens", None)
        call_cache_creation_tokens = _coerce_int(cache_creation)
        self.cache_creation_tokens += call_cache_creation_tokens

        call_cost = _call_cost_usd(model, usage)
        if call_cost is None:
            self.unpriced_calls += 1
        else:
            self.cost_usd = (self.cost_usd or 0.0) + call_cost

        self.call_log.append(
            {
                "prompt_tokens": call_prompt_tokens,
                "completion_tokens": call_completion_tokens,
                "total_tokens": call_prompt_tokens + call_completion_tokens,
                "reasoning_tokens": call_reasoning_tokens,
                "cached_tokens": call_cached_tokens,
                "cache_creation_tokens": call_cache_creation_tokens,
                "cost_usd": call_cost,
            }
        )

    def to_dict(self) -> dict[str, Any]:

        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.prompt_tokens + self.completion_tokens,
            "final_answer_tokens": self.final_answer_tokens,
            "max_prompt_tokens": self.max_prompt_tokens,
            "compaction_count": self.compaction_count,
            "reasoning_tokens": self.reasoning_tokens,
            "cached_tokens": self.cached_tokens,
            "cache_creation_tokens": self.cache_creation_tokens,
            "cost_usd": self.cost_usd,
            "unpriced_calls": self.unpriced_calls,
            "call_log": self.call_log,
        }
