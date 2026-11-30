"""Patch litellm's classifier for model families that need its chat-to-Responses bridge before litellm knows them (gpt-6)."""

from typing import Any

import litellm.main
from litellm.llms.openai.chat.gpt_5_transformation import OpenAIGPT5Config

# OpenAI rejects function tools with reasoning_effort on /v1/chat/completions for these families, so a
# tool call must go through the chat->Responses bridge or it 400s and burns the budget in retries.
# llm._maybe_inject_responses_bridge_effort and litellm's responses_api_bridge_check both read this classifier.
# litellm 1.100.5 (both locks) already classifies gpt-6, so for it these patches change nothing; a new family needs only an entry below.
_RESPONSES_BRIDGE_FAMILIES = ("gpt-6",)
_original_is_5_4_plus = OpenAIGPT5Config.is_model_gpt_5_4_plus_model.__func__


def _is_responses_bridge_family(model: str) -> bool:
    name = model.split("/")[-1]
    return any(name == family or name.startswith((f"{family}-", f"{family}.")) for family in _RESPONSES_BRIDGE_FAMILIES)


def _is_responses_bridge_model(cls: type[OpenAIGPT5Config], model: str) -> bool:
    return _is_responses_bridge_family(model) or _original_is_5_4_plus(cls, model)


OpenAIGPT5Config.is_model_gpt_5_4_plus_model = classmethod(_is_responses_bridge_model)  # type: ignore[method-assign]


# litellm gates the gpt-5.4+ bridge behind is_model_gpt_5_model(), so the classifier patch above is never
# consulted for an unknown family. completion() looks the check up by module-global name, so reassigning
# it here takes effect. For the extra families only, it fires the bridge on openai/azure when tools are
# present and reasoning_effort is set and not "none".
_original_bridge_check = litellm.main.responses_api_bridge_check


def _responses_api_bridge_check(
    model: str,
    custom_llm_provider: str,
    web_search_options: Any | None = None,
    tools: list[Any] | None = None,
    reasoning_effort: Any | None = None,
    reasoning_summary: Any | None = None,
    api_base: str | None = None,
) -> tuple[dict[str, Any], str]:
    model_info, model = _original_bridge_check(
        model,
        custom_llm_provider,
        web_search_options=web_search_options,
        tools=tools,
        reasoning_effort=reasoning_effort,
        reasoning_summary=reasoning_summary,
        api_base=api_base,
    )
    if (
        custom_llm_provider in ("openai", "azure")
        and model_info.get("mode") != "responses"
        and _is_responses_bridge_family(model)
        and tools
        and reasoning_effort is not None
        and reasoning_effort != "none"
    ):
        model_info["mode"] = "responses"
        model = model.replace("responses/", "")
    return model_info, model


litellm.main.responses_api_bridge_check = _responses_api_bridge_check  # type: ignore[assignment]
