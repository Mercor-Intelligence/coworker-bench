"""Presets pick a provider using only the keys for the benchmark's supported routes."""

import pytest

from coworker_bench.environment.utils.coworker_model import vca_model_override
from coworker_bench.grader.claude_code import judge_model_override
from coworker_bench.provider_env import model_provider_overrides


@pytest.mark.parametrize(
    ("key", "model"),
    [
        ("FIREWORKS_API_KEY", "fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash"),
        ("FIREWORKS_AI_API_KEY", "fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash"),
        ("OPENROUTER_API_KEY", "openrouter/deepseek/deepseek-v4.1-flash"),
        ("TOGETHERAI_API_KEY", "together_ai/deepseek-ai/DeepSeek-V4.1-Flash"),
        ("DEEPSEEK_API_KEY", "deepseek/deepseek-flash"),
    ],
)
def test_one_supported_key_routes_the_judge_and_coworkers(key, model):
    overrides, message = model_provider_overrides({key: "placeholder", "ANTHROPIC_API_KEY": "agent-key"})
    assert overrides == {"CB_JUDGE_MODEL": model, "CB_VCA_MODEL": model}
    assert model in message
    assert "placeholder" not in message


def test_keys_for_two_providers_keep_packaged_defaults_and_print_a_hint():
    overrides, message = model_provider_overrides({"FIREWORKS_API_KEY": "key1", "OPENROUTER_API_KEY": "key2"})
    assert overrides == {}
    assert "CB_MODEL_PROVIDER" in message


def test_two_keys_for_fireworks_are_one_provider():
    overrides, _ = model_provider_overrides({"FIREWORKS_API_KEY": "key1", "FIREWORKS_AI_API_KEY": "key2"})
    assert overrides["CB_VCA_MODEL"].startswith("fireworks_ai/")


@pytest.mark.parametrize(("role", "read_model"), [("JUDGE", judge_model_override), ("VCA", vca_model_override)])
def test_a_harbor_container_uses_the_role_provider_key_then_packaged_default(role, read_model, monkeypatch, capsys):
    for key in (
        "FIREWORKS_API_KEY",
        "FIREWORKS_AI_API_KEY",
        "OPENROUTER_API_KEY",
        "TOGETHERAI_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("CB_MODEL_PROVIDER", raising=False)
    monkeypatch.setenv(f"CB_{role}_MODEL", "")
    monkeypatch.setenv(f"CB_PACKAGED_{role}_MODEL", "packaged/model")
    assert read_model() == "packaged/model"
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    assert read_model() == "openrouter/deepseek/deepseek-v4.1-flash"
    assert "Model route" in capsys.readouterr().err
    monkeypatch.setenv("CB_MODEL_PROVIDER", "deepseek")
    assert read_model() == "deepseek/deepseek-flash"
    monkeypatch.setenv(f"CB_{role}_MODEL", "explicit/model")
    assert read_model() == "explicit/model"
