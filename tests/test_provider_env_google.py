"""The variables a package forwards for a model cover every variable the key check accepts for it."""

from __future__ import annotations

import pytest

from coworker_bench.provider_env import PROVIDER_ENV, missing_key_error, provider_env

GOOGLE = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "VERTEXAI_PROJECT",
    "VERTEXAI_LOCATION",
    "VERTEXAI_CREDENTIALS",
    "LITELLM_PROXY_API_BASE",
    "LITELLM_PROXY_API_KEY",
)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in GOOGLE:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "model, env",
    [
        ("gemini/test-model", {"GEMINI_API_KEY": "x"}),
        ("gemini/test-model", {"GOOGLE_API_KEY": "x"}),
        ("vertex_ai/test-model", {"VERTEXAI_PROJECT": "p", "VERTEXAI_LOCATION": "us-central1"}),
    ],
)
def test_what_the_check_accepts_is_forwarded(monkeypatch, model, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert missing_key_error(model) is None
    assert set(env) <= set(provider_env(model))


def test_the_check_refuses_a_vertex_model_with_no_project():
    assert missing_key_error("vertex_ai/test-model") is not None


def test_a_vertex_model_gets_its_project_location_and_credentials():
    assert set(PROVIDER_ENV["vertex_ai"]) == {"VERTEXAI_PROJECT", "VERTEXAI_LOCATION", "VERTEXAI_CREDENTIALS"}
