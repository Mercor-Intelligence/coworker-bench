"""The model preflight forwards the provider keys the package forwards to each container, by name, so its probe
can authenticate.
"""

import subprocess

from coworker_bench.harbor import preflight


def test_the_world_probe_forwards_its_providers_key():
    assert "FIREWORKS_API_KEY" in preflight._forwarded_env("fireworks_ai/accounts/fireworks/models/deepseek-v3")


def test_the_agent_probe_forwards_the_provider_keys():
    assert "ANTHROPIC_API_KEY" in preflight._forwarded_env("anthropic/claude-opus-5")


def test_the_docker_run_for_the_agent_passes_the_key_by_name(monkeypatch):
    seen = []

    def fake_run(argv, **kw):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="OK\n", stderr="")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(preflight.subprocess, "run", fake_run)
    preflight._loop_call("coworker-bench-base:local", "anthropic/claude-opus-5", "agent")
    run = next(a for a in seen if a[:2] == ["docker", "run"])
    assert "-e" in run and "ANTHROPIC_API_KEY" in run, run
