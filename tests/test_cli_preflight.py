"""`cb preflight` and the preflight gate on `run`."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

import coworker_bench.cli.main as cli
import coworker_bench.grader.claude_code as _REAL_CLAUDE_CODE
import coworker_bench.harbor.preflight as pf
from coworker_bench.versions import AGENT_MODEL, PACKAGE_FORMAT_VERSION, VCA_MODEL


@pytest.fixture(autouse=True)
def provider_keys(monkeypatch):
    """The keys the default models need, set to stand-ins so the probes below reach docker. No LLM gateway is
    configured unless a test says so.
    """
    for name in ("ANTHROPIC_API_KEY", "FIREWORKS_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(name, "test-key")
    for name in ("ANTHROPIC_BASE_URL", "LITELLM_PROXY_API_BASE", "LITELLM_PROXY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("CB_MODEL_PROVIDER", "DEEPSEEK_API_KEY", "TOGETHERAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.fixture
def docker(monkeypatch):
    """Record every subprocess.run argv and answer: image inspect ok, `docker run` prints OK."""
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if argv[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(argv, 0, "OK\n", "")
        if argv[0] == "uvx":
            _harbor_result(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(pf.subprocess, "run", run)
    return calls


@pytest.fixture(autouse=True)
def stub_judge(monkeypatch):
    """A stand-in grader module: claude_code pulls in heavy deps the test env lacks."""
    mod = types.ModuleType("coworker_bench.grader.claude_code")
    mod.AgentUnavailable = type("AgentUnavailable", (RuntimeError,), {})
    mod.run_agent = lambda *a, **k: types.SimpleNamespace(error=None, output={"ok": True})
    mod.judge_call_args = lambda requested=None: {}
    mod.judge_model_override = _REAL_CLAUDE_CODE.judge_model_override  # plain readers of the settings
    mod.judge_effort = _REAL_CLAUDE_CODE.judge_effort
    monkeypatch.setitem(sys.modules, "coworker_bench.grader.claude_code", mod)
    return mod


def _union_env() -> list[str]:
    from coworker_bench.provider_env import PROVIDER_ENV

    return sorted({n for names in PROVIDER_ENV.values() for n in names})


@pytest.fixture
def pkg(tmp_path):
    """A package as `cb package` writes it: the world and the verifier declare every provider's variables; the
    agent's container declares none.
    """
    (tmp_path / "task.toml").write_text(
        f'[task]\nname = "t"\n[metadata]\ncoworker_bench_package_format = {PACKAGE_FORMAT_VERSION}\n'
        "[verifier.environment.env]\n"
        + "".join(f'{n} = "${{{n}:-}}"\n' for n in _union_env())
        + '[environment.env]\nCB_AGENT_MODEL = "x"\n'
    )
    (tmp_path / "environment").mkdir()
    (tmp_path / "environment" / "Dockerfile").write_text("FROM test-image:9\n")
    (tmp_path / "environment" / "world.Dockerfile").write_text("FROM test-world:9\nCOPY a b\n")
    (tmp_path / "environment" / "docker-compose.yaml").write_text(
        'services:\n  world:\n    environment:\n      CB_VCA_MODEL: "x"\n'
        + "".join(f'      {n}: "${{{n}:-}}"\n' for n in _union_env())
        + "    healthcheck:\n      test: []\n"
    )
    return tmp_path


def _rc():
    return types.SimpleNamespace(returncode=0)


def _harbor_result(argv, *, reward=0, exception=None):
    job = Path(argv[argv.index("-o") + 1]) / argv[argv.index("--job-name") + 1]
    trial = job / "trial"
    verifier = trial / "verifier"
    verifier.mkdir(parents=True)
    (job / ".sources").mkdir()
    (trial / "result.json").write_text(json.dumps({"exception_info": exception}))
    if reward is not None:
        (verifier / "reward.json").write_text(json.dumps({"reward": reward}))
    return _rc()


def _envs(argv):
    names = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
    assert all("=" not in n for n in names), f"env value leaked into argv: {names}"
    return set(names)


def _runs(calls):
    return [c for c in calls if "run" in c[:2]]


def test_run_calls_harbor_when_all_ok(docker, pkg):
    assert cli.main(["run", str(pkg)]) == 0
    uvx = [c for c in docker if c[0] == "uvx"]
    assert uvx and any("harbor@" in arg for arg in uvx[0])


def test_docker_env_names_come_from_templates(docker, pkg, monkeypatch):
    # The probes run concurrently, so identify each container by its model argv, not its order.
    monkeypatch.setenv("CB_VCA_MODEL", "anthropic/claude-haiku-test")
    assert cli.main(["run", str(pkg), "--model", "anthropic/claude-x"]) == 0
    probes = {c[-1]: c for c in _runs(docker)}  # the model is the script's argv
    agent_env = _envs(probes["anthropic/claude-x"])
    world_env = _envs(probes["anthropic/claude-haiku-test"])
    # Each container is handed its own model's provider variables and the LiteLLM proxy pair.
    assert agent_env == {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_AUTH_TOKEN",
        "LITELLM_PROXY_API_KEY",
        "LITELLM_PROXY_API_BASE",
    }
    assert world_env == agent_env


def test_run_fails_fast_when_judge_fails(docker, stub_judge, pkg, monkeypatch):
    monkeypatch.setattr(stub_judge, "run_agent", lambda *a, **k: types.SimpleNamespace(error="bad model", output=None))
    assert cli.main(["run", str(pkg)]) == 2
    assert not [c for c in docker if c[0] == "uvx"]


@pytest.mark.parametrize(
    ("reward", "exception", "code"),
    [(0, None, 0), (None, None, 1), (0, {"exception_type": "VerifierError"}, 1)],
)
def test_run_checks_results_even_when_harbor_exits_zero(pkg, monkeypatch, reward, exception, code):
    monkeypatch.setattr(
        cli.subprocess, "run", lambda argv, **kw: _harbor_result(argv, reward=reward, exception=exception)
    )
    assert cli.main(["run", str(pkg), "--no-preflight"]) == code


def test_run_ignores_job_directories_without_a_trial_result(pkg, monkeypatch):
    def harbor_run(argv, **kwargs):
        result = _harbor_result(argv)
        job = Path(argv[argv.index("-o") + 1]) / argv[argv.index("--job-name") + 1]
        (job / "extra").mkdir()
        return result

    monkeypatch.setattr(cli.subprocess, "run", harbor_run)
    assert cli.main(["run", str(pkg), "--no-preflight"]) == 0


def test_a_missing_pinned_image_is_pulled_before_the_probe(docker, pkg, monkeypatch):
    image = "example.invalid/world@sha256:" + "a" * 64
    (pkg / "environment" / "world.Dockerfile").write_text(f"FROM {image}\n")
    original = pf.subprocess.run

    def run(argv, **kw):
        if argv == ["docker", "image", "inspect", image]:
            docker.append(argv)
            raise subprocess.CalledProcessError(1, argv)
        return original(argv, **kw)

    monkeypatch.setattr(pf.subprocess, "run", run)
    assert cli.main(["run", str(pkg), "--agent", "claude-code"]) == 0
    assert [argv[:2] for argv in docker[:-1]] == [
        ["docker", "image"],
        ["docker", "pull"],
        ["docker", "run"],
    ]
    assert docker[-1][0] == "uvx"


def test_timed_out_probe_removes_its_container(docker, stub_judge, pkg, monkeypatch, capsys):
    def run(argv, **kw):
        calls.append(argv)
        if argv[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        return subprocess.CompletedProcess(argv, 0, "", "")

    calls = []
    monkeypatch.setattr(pf.subprocess, "run", run)
    assert cli.main(["run", str(pkg)]) == 2
    for probe in _runs(calls):
        name = probe[probe.index("--name") + 1]
        assert name.startswith("cb-preflight-")
        assert ["docker", "rm", "-f", name] in calls
    assert "timed out" in capsys.readouterr().out


def test_oracle_checks_only_judge(docker, pkg):
    (pkg / "solution").mkdir()
    assert cli.main(["run", str(pkg), "--oracle"]) == 0
    assert _runs(docker) == []  # no container probe on an oracle run


def test_no_preflight_skips(docker, pkg):
    assert cli.main(["run", str(pkg), "--no-preflight"]) == 0
    assert _runs(docker) == []
    assert [c for c in docker if c[0] == "uvx"]


def test_dry_run_skips(docker, pkg):
    assert cli.main(["run", str(pkg), "--dry-run"]) == 0
    assert docker == []


def test_dry_run_prints_the_harbor_command(docker, pkg, capsys):
    assert cli.main(["run", str(pkg), "--dry-run"]) == 0
    assert "harbor@" in capsys.readouterr().out


def test_a_failed_preflight_prints_no_harbor_command_and_says_harbor_was_not_started(
    docker, stub_judge, pkg, monkeypatch, capsys
):
    monkeypatch.setattr(stub_judge, "run_agent", lambda *a, **k: types.SimpleNamespace(error="bad model", output=None))
    assert cli.main(["run", str(pkg)]) == 2
    out, err = capsys.readouterr()
    assert "harbor@" not in out + err
    assert err.strip().splitlines()[-1] == "preflight failed; Harbor was not started"


def test_a_passed_preflight_prints_the_harbor_command(docker, pkg, capsys):
    assert cli.main(["run", str(pkg)]) == 0
    assert "harbor@" in capsys.readouterr().out


def test_env_model_overrides(docker, stub_judge, pkg, monkeypatch, capsys):
    monkeypatch.setenv("CB_VCA_MODEL", "anthropic/claude-haiku-test")
    monkeypatch.setenv("CB_JUDGE_MODEL", "claude-judge-test")
    judged = []
    monkeypatch.setattr(
        stub_judge,
        "run_agent",
        lambda *a, **k: judged.append(k.get("model")) or types.SimpleNamespace(error=None, output={"ok": True}),
    )
    assert cli.main(["run", str(pkg), "--model", "anthropic/claude-x"]) == 0
    models = [c[-1] for c in _runs(docker)]  # the model is the script's argv
    assert "anthropic/claude-x" in models and "anthropic/claude-haiku-test" in models
    assert judged == ["claude-judge-test"]


def test_the_selected_provider_is_probed_and_sent_to_harbor_with_role_overrides(
    docker, stub_judge, pkg, monkeypatch, capsys
):
    monkeypatch.setenv("CB_MODEL_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("CB_JUDGE_MODEL", "claude-judge-test")
    judged = []
    monkeypatch.setattr(
        stub_judge,
        "run_agent",
        lambda *a, **kw: judged.append(kw["model"]) or types.SimpleNamespace(error=None, output={"ok": True}),
    )
    seen = {}
    mock_run = pf.subprocess.run

    def run(argv, **kw):
        if argv[0] == "uvx":
            seen.update(kw["env"])
        return mock_run(argv, **kw)

    monkeypatch.setattr(pf.subprocess, "run", run)
    assert cli.main(["run", str(pkg), "--agent", "claude-code"]) == 0
    expected = "openrouter/deepseek/deepseek-v4.1-flash"
    assert [c[-1] for c in _runs(docker)] == [expected]
    assert seen["CB_VCA_MODEL"] == expected
    assert judged == ["claude-judge-test"]
    assert seen["CB_JUDGE_MODEL"] == "claude-judge-test"
    assert expected in capsys.readouterr().err


def test_an_unknown_provider_fails_before_starting_preflight(docker, pkg, monkeypatch, capsys):
    monkeypatch.setenv("CB_MODEL_PROVIDER", "unknown")
    assert cli.main(["run", str(pkg)]) == 2
    assert docker == []
    assert "CB_MODEL_PROVIDER='unknown'" in capsys.readouterr().err


def test_missing_image_fails(docker, pkg, monkeypatch, capsys):
    def run(argv, **kw):
        if argv[:3] == ["docker", "image", "inspect"]:
            raise subprocess.CalledProcessError(1, argv)
        return subprocess.CompletedProcess(argv, 0, "OK\n", "")

    monkeypatch.setattr(pf.subprocess, "run", run)
    assert cli.main(["preflight"]) == 2
    out = capsys.readouterr().out
    assert "coworker-bench-base:local not found" in out


def test_a_missing_agent_image_names_the_agent_target(docker, pkg, monkeypatch, capsys):
    def run(argv, **kw):
        if argv[:3] == ["docker", "image", "inspect"]:
            raise subprocess.CalledProcessError(1, argv)
        return subprocess.CompletedProcess(argv, 0, "OK\n", "")

    monkeypatch.setattr(pf.subprocess, "run", run)
    assert cli.main(["preflight"]) == 2
    out = capsys.readouterr().out
    assert "coworker-bench-agent:local not found" in out
    assert "image build --target agent" in out


def test_missing_docker_fails(pkg, monkeypatch, capsys):
    def run(argv, **kw):
        raise FileNotFoundError

    monkeypatch.setattr(pf.subprocess, "run", run)
    assert cli.main(["preflight"]) == 2
    assert "docker not found" in capsys.readouterr().out


def test_run_reads_package_from(docker, pkg):
    assert cli.main(["run", str(pkg)]) == 0
    inspected = [c[3] for c in docker if c[:3] == ["docker", "image", "inspect"]]
    assert sorted(inspected) == ["test-image:9", "test-world:9"]  # each container's FROM, not the defaults


def _probe_images(calls):
    return {c[-1]: c[c.index(pf.LOOP_PYTHON) - 1] for c in _runs(calls)}


def test_preflight_probes_the_agent_in_the_agent_image_and_the_coworkers_in_the_world_image(docker):
    assert cli.main(["preflight"]) == 0
    assert _probe_images(docker) == {AGENT_MODEL: "coworker-bench-agent:local", VCA_MODEL: "coworker-bench-base:local"}
    docker.clear()
    assert cli.main(["preflight", "--agent-image", "mine/agent:1", "--base-image", "mine/world:1"]) == 0
    assert _probe_images(docker) == {AGENT_MODEL: "mine/agent:1", VCA_MODEL: "mine/world:1"}


def test_run_probes_each_model_in_its_own_containers_image(docker, pkg):
    assert cli.main(["run", str(pkg), "--model", "anthropic/claude-x"]) == 0
    assert _probe_images(docker) == {"anthropic/claude-x": "test-image:9", VCA_MODEL: "test-world:9"}


def test_a_missing_world_image_fails_the_run_even_for_another_agent(docker, pkg, monkeypatch, capsys):
    """The coworker probe runs in the world's image, so a world image that is not there fails here, before
    Harbor starts, for any agent.
    """

    def run(argv, **kw):
        docker.append(argv)
        if argv[:3] == ["docker", "image", "inspect"]:
            if argv[3] == "test-world:9":
                raise subprocess.CalledProcessError(1, argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "OK\n", "")

    monkeypatch.setattr(pf.subprocess, "run", run)
    assert cli.main(["run", str(pkg), "--agent", "claude-code", "--model", "p/m"]) == 2
    assert "image test-world:9 not found" in capsys.readouterr().out
    assert not [c for c in docker if c[0] == "uvx"]


def test_hang_is_a_failure(docker, pkg, monkeypatch):
    def run(argv, **kw):
        if argv[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise subprocess.TimeoutExpired(argv, 90)

    monkeypatch.setattr(pf.subprocess, "run", run)
    results = pf.check_models("anthropic/claude-x", "test-image:9")
    agent = next(c for c in results if c.role == "agent")
    assert agent.error and "timed out" in agent.error


def test_preflight_exit_codes(docker, stub_judge, monkeypatch):
    assert cli.main(["preflight"]) == 0
    monkeypatch.setattr(stub_judge, "run_agent", lambda *a, **k: types.SimpleNamespace(error="nope", output=None))
    assert cli.main(["preflight"]) == 2


def test_run_without_model_leaves_it_to_the_package(docker, pkg):
    (pkg / "task.toml").write_text(
        f"[metadata]\ncoworker_bench_package_format = {PACKAGE_FORMAT_VERSION}\n"
        '[verifier.environment.env]\nFIREWORKS_API_KEY = "${FIREWORKS_API_KEY:-}"\nFIREWORKS_AI_API_KEY = "${FIREWORKS_AI_API_KEY:-}"\n'
        '[environment.env]\nCB_AGENT_MODEL = "vendor/task-model"\n'
    )
    assert cli.main(["run", str(pkg)]) == 0
    uvx = next(c for c in docker if c[0] == "uvx")
    assert "-m" not in uvx
    agent_probe = [c for c in _runs(docker) if "vendor/task-model" in c]
    assert agent_probe, "the preflight probes the task's own model"
    assert cli.main(["run", str(pkg), "--model", "mine/m"]) == 0
    uvx = [c for c in docker if c[0] == "uvx"][-1]
    assert uvx[uvx.index("-m") + 1] == "mine/m"


@pytest.fixture
def real_judge(monkeypatch):
    """The real claude_code module, so its effort validation runs; only the judge call itself is stubbed."""
    monkeypatch.setitem(sys.modules, "coworker_bench.grader.claude_code", _REAL_CLAUDE_CODE)
    real = _REAL_CLAUDE_CODE
    monkeypatch.setattr(real, "run_agent", lambda *a, **k: types.SimpleNamespace(error=None, output={"ok": True}))


def test_a_bad_judge_effort_fails_the_preflight(docker, pkg, real_judge, monkeypatch, capsys):
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", "hgih")
    assert cli.main(["run", str(pkg)]) == 2
    out = capsys.readouterr().out
    assert "judge-effort" in out and "hgih" in out and "FAIL" in out
    assert not [c for c in docker if c[0] == "uvx"], "Harbor must not start"


@pytest.mark.parametrize("value", ["", "low", "high", "xhigh"])
def test_a_valid_judge_effort_passes_the_preflight(docker, pkg, real_judge, monkeypatch, value):
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", value)
    assert cli.main(["run", str(pkg)]) == 0


def test_max_is_for_a_claude_judge_only(docker, pkg, real_judge, monkeypatch):
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", "max")
    assert cli.main(["run", str(pkg)]) == 2  # the default judge model is not a Claude model
    monkeypatch.setenv("CB_JUDGE_MODEL", "claude-opus-5-5")
    assert cli.main(["run", str(pkg)]) == 0


@pytest.mark.parametrize(
    "metadata, words",
    [
        ("", "no package format"),
        (
            f"coworker_bench_package_format = {PACKAGE_FORMAT_VERSION - 1}\n",
            f"is package format {PACKAGE_FORMAT_VERSION - 1}",
        ),
        (f"coworker_bench_package_format = {PACKAGE_FORMAT_VERSION + 1}\n", "newer than"),
        ('coworker_bench_package_format = "1"\n', "is package format '1'"),
    ],
)
def test_run_refuses_a_package_of_another_format(docker, pkg, capsys, metadata, words):
    (pkg / "task.toml").write_text(f"[metadata]\n{metadata}")
    assert cli.main(["run", str(pkg)]) == 2
    err = capsys.readouterr().err
    assert words in err and "cb package" in err
    assert not docker, "nothing starts"
    assert cli.main(["run", str(pkg), "--dry-run"]) == 2
    assert cli.main(["run", str(pkg), "--oracle"]) == 2


def _agent_flag(docker):
    uvx = [c for c in docker if c[0] == "uvx"][-1]
    return uvx[uvx.index("-a") + 1]


def test_the_loop_agent_is_the_default_and_a_named_choice(docker, pkg):
    assert cli.main(["run", str(pkg)]) == 0
    assert _agent_flag(docker) == "coworker_bench_reference_agent:ReferenceAgent"
    assert cli.main(["run", str(pkg), "--agent", "loop"]) == 0
    assert _agent_flag(docker) == "coworker_bench_reference_agent:ReferenceAgent"


@pytest.mark.parametrize("agent", ["claude-code", "my_agent:MyAgent"])
def test_any_harbor_agent_name_or_import_path_is_passed_through(docker, pkg, agent):
    assert cli.main(["run", str(pkg), "--agent", agent, "--model", "p/m"]) == 0
    assert _agent_flag(docker) == agent


def test_another_agent_skips_the_loop_only_model_probe(docker, pkg, capsys):
    """The agent probe runs the model through our loop; for another agent it proves nothing, so the coworkers
    and the judge are probed and the agent is not.
    """
    assert cli.main(["run", str(pkg), "--agent", "claude-code", "--model", "p/m"]) == 0
    out = capsys.readouterr().out
    assert "coworkers" in out and "judge" in out and "agent " not in out
    probes = [c for c in _runs(docker) if "p/m" in c]
    assert probes == []
    assert cli.main(["run", str(pkg), "--model", "p/m"]) == 0
    assert [c for c in _runs(docker) if "p/m" in c], "the loop agent's model is still probed"


def test_the_reference_agent_is_staged_under_the_jobs_folder_ahead_of_a_pythonpath_you_set(pkg, tmp_path, monkeypatch):
    """The staged module comes first on PYTHONPATH and stays under the jobs folder, where a later `harbor job
    resume` finds it; your own agent's folder follows it.
    """
    seen = {}
    monkeypatch.setattr(
        cli.subprocess, "run", lambda argv, env=None, **kw: seen.update(env=env) or _harbor_result(argv)
    )
    monkeypatch.setenv("PYTHONPATH", "/my/agents")
    jobs = tmp_path / "jobs"
    assert cli.main(["run", str(pkg), "--agent", "my_agent:MyAgent", "--no-preflight", "--jobs-dir", str(jobs)]) == 0
    staged = jobs / "coworker-bench-agent"
    assert seen["env"]["PYTHONPATH"] == f"{staged}:/my/agents"
    assert sorted(p.name for p in staged.iterdir()) == ["coworker_bench_reference_agent.py"]


@pytest.mark.parametrize("flags", [["--oracle"], ["--agent", "oracle"]])
def test_an_oracle_run_boots_the_gold_world_however_it_is_asked_for(pkg, monkeypatch, capsys, flags):
    """Harbor's oracle plays the gold answer, which only fits the gold world (CB_WORLD_GOLD=1), so `--agent
    oracle` is the same run as `--oracle`: same Harbor agent, same world, same checks first.
    """
    seen = {}
    monkeypatch.setattr(
        cli.subprocess, "run", lambda argv, env=None, **kw: seen.update(argv=argv, env=env) or _harbor_result(argv)
    )
    assert cli.main(["run", str(pkg), *flags, "--no-preflight"]) == 2
    assert "--oracle needs one" in capsys.readouterr().err and not seen
    (pkg / "solution").mkdir()
    assert cli.main(["run", str(pkg), *flags, "--no-preflight"]) == 0
    assert seen["env"]["CB_WORLD_GOLD"] == "1"
    assert seen["argv"][seen["argv"].index("-a") + 1] == "oracle"


@pytest.mark.parametrize("agent", [[], ["--agent", "my_agent:MyAgent"], ["--agent", "claude-code"]])
def test_a_gold_world_left_set_is_refused_for_any_agent_but_the_oracle(pkg, monkeypatch, capsys, agent):
    """The gold world's coworkers are scripted for the gold answer. A CB_WORLD_GOLD left set in the shell would
    reach the world through Harbor, so a run by any other agent is refused before it starts.
    """
    seen = {}
    monkeypatch.setattr(
        cli.subprocess, "run", lambda argv, env=None, **kw: seen.update(argv=argv, env=env) or _harbor_result(argv)
    )
    monkeypatch.setenv("CB_WORLD_GOLD", "1")
    assert cli.main(["run", str(pkg), *agent, "--no-preflight"]) == 2
    assert "CB_WORLD_GOLD is set" in capsys.readouterr().err and not seen
    (pkg / "solution").mkdir()
    assert cli.main(["run", str(pkg), "--oracle", "--no-preflight"]) == 0
    monkeypatch.setenv("CB_WORLD_GOLD", "")
    assert cli.main(["run", str(pkg), *agent, "--no-preflight"]) == 0


def test_the_printed_command_keeps_the_pythonpath_you_set(pkg, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PYTHONPATH", "/my/agents")
    jobs = tmp_path / "jobs"
    assert cli.main(["run", str(pkg), "--agent", "my_agent:MyAgent", "--dry-run", "--jobs-dir", str(jobs)]) == 0
    assert f"PYTHONPATH={jobs / 'coworker-bench-agent'}:/my/agents " in capsys.readouterr().out
    assert not jobs.exists(), "a dry run prints the command and writes nothing"
    monkeypatch.delenv("PYTHONPATH")
    assert cli.main(["run", str(pkg), "--agent", "my_agent:MyAgent", "--dry-run"]) == 0
    assert re.search(r"PYTHONPATH=\S*/coworker-bench-agent ", capsys.readouterr().out)


def _no_provider_keys(monkeypatch):
    for name in (
        "ANTHROPIC_API_KEY",
        "FIREWORKS_API_KEY",
        "FIREWORKS_AI_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def test_a_run_on_other_providers_needs_none_of_the_default_keys(docker, pkg, monkeypatch, capsys):
    """With the agent, the coworkers and the judge on other providers, only those providers' keys are needed:
    FIREWORKS_API_KEY, which the default judge and coworkers use, is not.
    """
    _no_provider_keys(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "k1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k2")
    monkeypatch.setenv("CB_VCA_MODEL", "deepseek/deepseek-chat")
    monkeypatch.setenv("CB_JUDGE_MODEL", "openai/gpt-x")
    assert cli.main(["run", str(pkg), "--model", "openai/gpt-y"]) == 0
    assert {c[-1] for c in _runs(docker)} == {"openai/gpt-y", "deepseek/deepseek-chat"}


def test_a_missing_key_names_the_variable_and_skips_docker(docker, pkg, monkeypatch, capsys):
    _no_provider_keys(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert cli.main(["run", str(pkg), "--model", "openai/gpt-y"]) == 2
    out = capsys.readouterr().out
    assert "openai/gpt-y needs OPENAI_API_KEY" in out
    assert "needs FIREWORKS_API_KEY" in out  # the default coworkers, still on Fireworks
    assert "openai/gpt-y" not in {c[-1] for c in _runs(docker)}, "no container is started for a model with no key"
    assert not [c for c in docker if c[0] == "uvx"]


def test_a_litellm_proxy_stands_in_for_the_provider_keys(docker, pkg, monkeypatch):
    _no_provider_keys(monkeypatch)
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", "http://proxy.example")
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", "k")
    assert cli.main(["run", str(pkg)]) == 0


# provider's variables, and the agent's keys come from the run's env at exec time


def test_a_cross_provider_agent_model_needs_no_repackaging(docker, pkg, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert cli.main(["run", str(pkg), "--model", "openai/gpt-y"]) == 0
    assert "openai/gpt-y" in {c[-1] for c in _runs(docker)}


def test_a_cross_provider_judge_or_coworker_model_needs_no_repackaging(docker, pkg, monkeypatch):
    _no_provider_keys(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "k")
    monkeypatch.setenv("AWS_REGION_NAME", "us-east-1")
    monkeypatch.setenv("CB_JUDGE_MODEL", "bedrock/anthropic.claude-x")
    monkeypatch.setenv("CB_VCA_MODEL", "openai/gpt-y")
    assert cli.main(["run", str(pkg)]) == 0


def test_a_gateway_of_your_own_covers_a_cross_provider_model(docker, pkg, monkeypatch, capsys):
    _no_provider_keys(monkeypatch)
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", "http://proxy.example")
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", "k")
    monkeypatch.setenv("CB_VCA_MODEL", "openai/gpt-z")
    assert cli.main(["run", str(pkg), "--model", "openai/gpt-y"]) == 0


def test_an_anthropic_gateway_covers_a_cross_provider_judge_only(docker, pkg, monkeypatch, capsys):
    _no_provider_keys(monkeypatch)
    monkeypatch.setenv("CB_JUDGE_MODEL", "openai/gpt-x")
    assert cli.main(["run", str(pkg)]) == 2
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://gw.example")
    monkeypatch.setenv("FIREWORKS_API_KEY", "k")
    assert cli.main(["run", str(pkg)]) == 0
    monkeypatch.setenv("CB_VCA_MODEL", "openai/gpt-z")  # the world does not read ANTHROPIC_BASE_URL as a gateway
    assert cli.main(["run", str(pkg)]) == 2


def test_preflight_names_the_agent_image_the_packager_and_build_use():
    from pathlib import Path

    import coworker_bench.harbor.images as images

    assert pf.DEFAULT_AGENT_IMAGE is images.DEFAULT_AGENT_IMAGE
    assert "DEFAULT_AGENT_IMAGE =" not in Path(pf.__file__).read_text(encoding="utf-8")
