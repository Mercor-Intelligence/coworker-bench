"""Which provider key a model needs, and whether it is set.

Every model call in Coworker Bench goes through LiteLLM, so a model is named the way LiteLLM names it
(`provider/model`, e.g. `fireworks_ai/...`, `anthropic/...`, `openai/...`; a bare `claude-...` is
Anthropic's) and needs only that provider's usual key. `missing_key_error` is the one place that
checks it, so a missing key reads the same in the preflight and the grader.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from coworker_bench.versions import MODEL_PROVIDER_PRESETS

# The variable sets that name an LLM gateway of your own. With one set, the gateway holds the provider
# keys, so none is needed here. The agent and the coworkers (LiteLLM in the container) read the
# LITELLM_PROXY pair; the judge reads ANTHROPIC_BASE_URL. A caller names the sets its calls honor.
LITELLM_PROXY = ("LITELLM_PROXY_API_BASE", "LITELLM_PROXY_API_KEY")
ANTHROPIC_GATEWAY = ("ANTHROPIC_BASE_URL",)

_PREFERRED_NAME = {"FIREWORKS_AI_API_KEY": "FIREWORKS_API_KEY"}
_MODEL_ROLES = {"CB_JUDGE_MODEL": "judge", "CB_VCA_MODEL": "coworkers"}


def uses_gateway(*gateways: tuple[str, ...]) -> bool:
    """True when every variable of one of `gateways` is set."""
    return any(all(os.environ.get(name, "").strip() for name in names) for names in gateways)


def missing_key_error(model: str, *gateways: tuple[str, ...]) -> str | None:
    """A sentence naming the variable(s) `model`'s provider needs and `model`, or None when they are set
    (or one of `gateways` is configured, so a gateway of your own holds the keys)."""
    if uses_gateway(*gateways):
        return None
    import litellm

    litellm.suppress_debug_info = True
    try:
        found = litellm.validate_environment(model)
    except Exception:  # noqa: BLE001 - a model LiteLLM cannot place is its own error, later
        return None
    if found.get("keys_in_environment", True):
        return None
    # LiteLLM lists Fireworks' key as FIREWORKS_AI_API_KEY but reads FIREWORKS_API_KEY first.
    missing = [_PREFERRED_NAME.get(name, name) for name in found.get("missing_keys") or []]
    names = " and ".join(missing or ["its provider's API key"])
    return f"{model} needs {names}: set it to your key for that model's provider"


def require_key(model: str, *gateways: tuple[str, ...]) -> None:
    """Raise `RuntimeError` naming the missing key, if there is one."""
    problem = missing_key_error(model, *gateways)
    if problem:
        raise RuntimeError(problem)


# The variables each LiteLLM provider reads, by the provider LiteLLM resolves a model string to.
# `cb package` declares all of them for the world and the verifier, so a run-time model on any listed
# provider finds its key.
PROVIDER_ENV: dict[str, tuple[str, ...]] = {
    # AUTH_TOKEN is the bearer a Claude Code judge sends to a gateway of your own, instead of the key.
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"),
    "openai": ("OPENAI_API_KEY", "OPENAI_BASE_URL"),
    "azure": ("AZURE_API_KEY", "AZURE_API_BASE", "AZURE_API_VERSION"),
    "bedrock": ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_REGION_NAME"),
    "fireworks_ai": ("FIREWORKS_API_KEY", "FIREWORKS_AI_API_KEY"),
    # LiteLLM accepts either key for Gemini, so the container gets whichever one is set.
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    # Vertex AI needs a project and a location; VERTEXAI_CREDENTIALS holds the service account JSON
    # itself, since a credentials file on the host is not inside the container.
    "vertex_ai": ("VERTEXAI_PROJECT", "VERTEXAI_LOCATION", "VERTEXAI_CREDENTIALS"),
    "deepseek": ("DEEPSEEK_API_KEY",),
    "mistral": ("MISTRAL_API_KEY",),
    "groq": ("GROQ_API_KEY",),
    "together_ai": ("TOGETHERAI_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY",),
    "xai": ("XAI_API_KEY",),
    "ollama": ("OLLAMA_API_BASE",),
    "vercel_ai_gateway": ("VERCEL_AI_GATEWAY_API_KEY",),
}


def provider_env(model: str) -> list[str]:
    """The environment variables `model`'s provider reads: its API key and base URL, and for Bedrock the
    AWS credentials. Nothing for any other provider, and nothing for a model LiteLLM cannot place (the
    run reports that itself). Raises `ValueError` for a provider LiteLLM knows but `PROVIDER_ENV` does
    not list: add it there. Reads no environment variable and changes none."""
    import litellm

    try:
        provider = litellm.get_llm_provider(model)[1]
    except Exception:  # noqa: BLE001 - a model LiteLLM cannot place
        return []
    if provider not in PROVIDER_ENV:
        raise ValueError(
            f"{model}: Coworker Bench does not know which environment variables the "
            f"{provider!r} provider needs; add it to PROVIDER_ENV in coworker_bench/provider_env.py"
        )
    return list(PROVIDER_ENV[provider])


# The gateways each role honors, one table for every check: the agent and the coworkers (LiteLLM in
# their containers) read the LiteLLM proxy pair, the judge reads ANTHROPIC_BASE_URL. The package always
# forwards those variables to the containers that read them.
GATEWAYS_BY_ROLE: dict[str, tuple[tuple[str, ...], ...]] = {
    "agent": (LITELLM_PROXY,),
    "coworkers": (LITELLM_PROXY,),
    "judge": (ANTHROPIC_GATEWAY,),
}


def role_gateway_set(role: str) -> bool:
    """True when `role`'s calls go to a gateway of your own, which holds the provider keys."""
    return uses_gateway(*GATEWAYS_BY_ROLE[role])


def model_provider_overrides(env: Mapping[str, str]) -> tuple[dict[str, str], str]:
    """Fill unset judge and coworker models from a preset selected by name or by one provider's keys."""
    unset = [name for name in _MODEL_ROLES if not env.get(name, "").strip()]
    if not unset:
        return {}, ""
    provider = env.get("CB_MODEL_PROVIDER", "").strip().lower()
    if provider and provider not in MODEL_PROVIDER_PRESETS:
        raise ValueError(f"CB_MODEL_PROVIDER={provider!r}: choose {', '.join(MODEL_PROVIDER_PRESETS)}")
    if not provider:
        candidates = [
            name
            for name, model in MODEL_PROVIDER_PRESETS.items()
            if any(env.get(key, "").strip() for key in PROVIDER_ENV[model.split("/", 1)[0]])
        ]
        if len(candidates) > 1:
            return {}, "Multiple model provider keys are set; use CB_MODEL_PROVIDER to replace the packaged defaults."
        if not candidates:
            return {}, ""
        provider = candidates[0]
    model = MODEL_PROVIDER_PRESETS[provider]
    return dict.fromkeys(unset, model), f"Model route for {' and '.join(_MODEL_ROLES[name] for name in unset)}: {model}"


def resolve_role_model(name: str, env: Mapping[str, str]) -> tuple[str, str]:
    """Use the explicit role model, a provider preset, or the package's default."""
    if model := env.get(name, "").strip():
        return model, ""
    overrides, message = model_provider_overrides(env)
    if model := overrides.get(name):
        return model, f"Model route for {_MODEL_ROLES[name]}: {model}"
    return env.get(f"CB_PACKAGED_{name.removeprefix('CB_')}", "").strip(), message
