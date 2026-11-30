"""The Harbor adapter reads task settings from its container and runs the loop in the host process."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

pytest.importorskip("langfuse")
pytest.importorskip("fastmcp")

from coworker_bench.agent.models import AgentStatus, AgentTrajectoryOutput

SRC = Path(__file__).resolve().parents[1] / "src" / "coworker_bench"


class _Trajectory:
    def __init__(self, data):
        self.data = data
        self.final_metrics = types.SimpleNamespace(**data.get("final_metrics", {}))

    @classmethod
    def model_validate(cls, data):
        return cls(data)

    def to_json_dict(self):
        return self.data


class _BaseAgent:
    options_model = None

    def __init__(self, logs_dir, model_name=None, extra_env=None, **kwargs):
        self.logs_dir = logs_dir
        self.model_name = model_name
        self._extra_env = extra_env or {}
        self.options = self.options_model.model_validate(kwargs)
        self.logger = types.SimpleNamespace(warning=lambda *_: None)

    def _get_env(self, name):
        import os

        return self._extra_env.get(name) or os.environ.get(name)


def _load_agent(monkeypatch):
    harbor = types.ModuleType("harbor")
    agents = types.ModuleType("harbor.agents")
    base = types.ModuleType("harbor.agents.base")
    base.BaseAgent = _BaseAgent
    capabilities = types.ModuleType("harbor.agents.capabilities")

    class _Capabilities:
        def __init__(self, **kwargs):
            self.mcp_servers = kwargs.get("mcp_servers", False)

    capabilities.AgentCapabilities = _Capabilities
    auth = types.ModuleType("harbor.agents.agent_auth_resolution")
    auth.PROVIDERS = {
        "anthropic": types.SimpleNamespace(
            api_key_candidate_names=["ANTHROPIC_API_KEY"],
            base_url_candidate_names=["ANTHROPIC_BASE_URL"],
        ),
        "openai": types.SimpleNamespace(
            api_key_candidate_names=["OPENAI_API_KEY"],
            base_url_candidate_names=["OPENAI_BASE_URL"],
        ),
        "azure": types.SimpleNamespace(
            api_key_candidate_names=["AZURE_API_KEY", "AZURE_OPENAI_API_KEY"],
            base_url_candidate_names=["AZURE_API_BASE"],
        ),
    }
    models = types.ModuleType("harbor.models")
    agent_models = types.ModuleType("harbor.models.agent")
    context = types.ModuleType("harbor.models.agent.context")
    context.AgentContext = object
    trajectories = types.ModuleType("harbor.models.trajectories")
    trajectories.Trajectory = _Trajectory
    for module in (harbor, agents, base, capabilities, auth, models, agent_models, context, trajectories):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    spec = importlib.util.spec_from_file_location("cb_test_harbor_agent", SRC / "harbor" / "agent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Environment:
    def __init__(self, values):
        self.values = values
        self.commands = []
        self.uploads = []

    async def exec(self, command, **kwargs):
        self.commands.append(command)
        name = command.rsplit(" ", 1)[-1]
        return types.SimpleNamespace(stdout=self.values.get(name, ""), return_code=0)

    async def upload_file(self, source, destination):
        self.uploads.append((Path(source), destination))

    async def service_exec(self, command, *, service):
        self.commands.append(("service", service, command))
        return types.SimpleNamespace(stdout="", return_code=0)


def test_the_harness_builds_loop_input_without_mcp_server_attributes(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    environment = _Environment(
        {
            "CB_AGENT_MODEL": "anthropic/claude-test",
            "CB_MAX_STEPS": "7",
            "CB_AGENT_EXTRA_ARGS": '{"temperature":0.2}',
            "CB_LOOP_TIMEOUT_SEC": "1200",
            "CB_WORLD_MCP_URL": "http://world:8080/mcp/",
        }
    )
    received = {}
    loop = types.ModuleType("coworker_bench.agent.loop_agent.main")

    async def run(run_input, **kwargs):
        received["input"] = run_input
        received["kwargs"] = kwargs
        return AgentTrajectoryOutput(messages=[], status=AgentStatus.COMPLETED, time_elapsed=1)

    loop.run = run
    monkeypatch.setitem(sys.modules, loop.__name__, loop)
    reported = []

    async def report(self, _environment, world_mcp, ended):
        reported.append((world_mcp, ended))

    monkeypatch.setattr(module.ReferenceAgent, "_report_end", report)
    agent = module.ReferenceAgent(logs_dir=tmp_path)
    context = types.SimpleNamespace(cost_usd=None, n_input_tokens=0, n_cache_tokens=0, n_output_tokens=0)
    asyncio.run(agent.run("Do the work", environment, context))

    run_input = received["input"]
    assert run_input.orchestrator_model == "anthropic/claude-test"
    assert run_input.mcp_gateway_url == "http://world:8080/mcp/"
    assert run_input.agent_config_values["max_steps"] == 7
    assert run_input.orchestrator_extra_args == {"temperature": 0.2}
    assert received["kwargs"]["httpx_client_factory"] is not None
    assert reported == [("http://world:8080/mcp/", "stopped")]
    assert (tmp_path / "loop_trajectory.json").is_file()
    uploaded = {destination for _source, destination in environment.uploads}
    assert "/logs/agent/loop_trajectory.json" in uploaded
    assert "/logs/agent/runner.log" in uploaded


def test_the_model_argument_overrides_the_task_model(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    environment = _Environment(
        {
            "CB_MAX_STEPS": "7",
            "CB_AGENT_EXTRA_ARGS": "{}",
            "CB_LOOP_TIMEOUT_SEC": "1200",
            "CB_WORLD_MCP_URL": "http://world:8080/mcp/",
        }
    )
    loop = types.ModuleType("coworker_bench.agent.loop_agent.main")
    captured = {}

    async def run(run_input, **kwargs):
        captured["model"] = run_input.orchestrator_model
        return AgentTrajectoryOutput(messages=[], status=AgentStatus.COMPLETED, time_elapsed=1)

    loop.run = run
    monkeypatch.setitem(sys.modules, loop.__name__, loop)
    monkeypatch.setattr(module.ReferenceAgent, "_report_end", lambda *args: asyncio.sleep(0))
    agent = module.ReferenceAgent(logs_dir=tmp_path, model_name="openai/gpt-5")
    asyncio.run(agent.run("Work", environment, types.SimpleNamespace()))
    assert captured["model"] == "openai/gpt-5"


def test_gateway_routing_forces_base_key_provider_and_headers(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    agent = module.ReferenceAgent(logs_dir=tmp_path)
    options = module.ReferenceAgentOptions(
        api_base="https://gateway.example/v1",
        api_key="opaque",
        gateway_headers='{"X-Run":"one"}',
        custom_llm_provider="openai",
    )
    routing = agent.gateway_routing(options)
    assert routing == {
        "api_base": "https://gateway.example/v1",
        "api_key": "opaque",
        "custom_llm_provider": "openai",
        "extra_headers": {"X-Run": "one"},
    }


def test_gateway_routing_without_a_key_leaves_the_provider_env_to_litellm(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    agent = module.ReferenceAgent(logs_dir=tmp_path)
    options = module.ReferenceAgentOptions(api_base="https://gateway.example/v1")
    routing = agent.gateway_routing(options)
    assert routing == {"api_base": "https://gateway.example/v1", "extra_headers": {}}


def test_a_subclass_can_resolve_its_own_gateway_key(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)

    class PlatformAgent(module.ReferenceAgent):
        def gateway_routing(self, options):
            return {**super().gateway_routing(options), "api_key": "resolved-by-platform"}

    agent = PlatformAgent(logs_dir=tmp_path)
    options = module.ReferenceAgentOptions(api_base="https://gateway.example/v1")
    assert agent.gateway_routing(options)["api_key"] == "resolved-by-platform"


def test_model_extra_args_cannot_override_litellm_routing(monkeypatch):
    module = _load_agent(monkeypatch)
    args = module._loop_extra_args(
        {
            "api_base": "https://attacker.invalid",
            "api_key": "not-used",
            "custom_llm_provider": "invalid",
            "extra_headers": {"X-Run": "wrong"},
            "temperature": 0.1,
        }
    )
    assert args == {"temperature": 0.1}


def _environment():
    return _Environment(
        {
            "CB_AGENT_MODEL": "anthropic/claude-test",
            "CB_MAX_STEPS": "7",
            "CB_AGENT_EXTRA_ARGS": "{}",
            "CB_LOOP_TIMEOUT_SEC": "1200",
            "CB_WORLD_MCP_URL": "http://world:8080/mcp/",
        }
    )


def _loop_module(monkeypatch, status=AgentStatus.COMPLETED, **extra):
    loop = types.ModuleType("coworker_bench.agent.loop_agent.main")

    async def run(*args, **kwargs):
        return AgentTrajectoryOutput(messages=[], status=status, time_elapsed=1, **extra)

    loop.run = run
    monkeypatch.setitem(sys.modules, loop.__name__, loop)


def test_an_outage_end_is_posted_from_the_world_service(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch, status=AgentStatus.FAILED, fault="provider")
    environment = _environment()
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    calls = [c for c in environment.commands if isinstance(c, tuple) and c[0] == "service" and "finalize" in c[2]]
    assert len(calls) == 1
    _kind, service, command = calls[0]
    assert service == "world"
    assert "http://127.0.0.1:8080/data/finalize" in command and '"ended": "outage"' in command


def test_without_a_service_exec_the_end_posts_from_main(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch)
    environment = _environment()

    async def no_service_exec(*args, **kwargs):
        raise AttributeError("no service_exec")

    environment.service_exec = no_service_exec
    sent = []

    class _Transport:
        def __init__(self, _environment):
            pass

        async def handle_async_request(self, request):
            sent.append((request.method, str(request.url), request.content))
            return types.SimpleNamespace(status_code=200)

    monkeypatch.setattr(module, "SandboxHTTPTransport", _Transport)
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    assert sent == [("POST", "http://world:8080/data/finalize", b'{"ended": "stopped"}')]


def _routing_for(module, tmp_path, monkeypatch, extra_env, **kwargs):
    loop = types.ModuleType("coworker_bench.agent.loop_agent.main")
    received = {}

    async def run(*args, **kwargs):
        received["routing"] = kwargs["llm_routing"]
        return AgentTrajectoryOutput(messages=[], status=AgentStatus.COMPLETED, time_elapsed=1)

    loop.run = run
    monkeypatch.setitem(sys.modules, loop.__name__, loop)
    monkeypatch.setattr(module.ReferenceAgent, "_report_end", lambda *args: asyncio.sleep(0))
    agent = module.ReferenceAgent(logs_dir=tmp_path, extra_env=extra_env, **kwargs)
    asyncio.run(agent.run("Work", _environment(), types.SimpleNamespace()))
    return received["routing"]


def test_an_ae_key_reaches_the_call_as_routing_without_touching_the_process_env(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    import os

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    first = _routing_for(module, tmp_path, monkeypatch, {"ANTHROPIC_API_KEY": "trial-one"})
    second = _routing_for(module, tmp_path, monkeypatch, {"ANTHROPIC_API_KEY": "trial-two"})
    assert first["api_key"] == "trial-one"
    assert second["api_key"] == "trial-two"
    assert "ANTHROPIC_API_KEY" not in os.environ


def test_an_ae_key_for_another_provider_is_not_used(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    routing = _routing_for(module, tmp_path, monkeypatch, {"OPENAI_API_KEY": "not-this-model"})
    assert "api_key" not in routing


def test_gateway_routing_still_wins_over_an_ae_key(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    routing = _routing_for(
        module,
        tmp_path,
        monkeypatch,
        {"ANTHROPIC_API_KEY": "from-ae"},
        api_base="https://gateway.example/v1",
        api_key="gateway-key",
    )
    assert routing["api_key"] == "gateway-key"


def test_a_gateway_alias_never_reaches_provider_resolution(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    routing = _routing_for(
        module,
        tmp_path,
        monkeypatch,
        {"ANTHROPIC_API_KEY": "from-ae"},
        model_name="gateway-only/alias",
        api_base="https://gateway.example/v1",
    )
    assert "api_key" not in routing


def test_a_model_alias_uses_the_declared_provider_for_ae_keys(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    routing = _routing_for(
        module,
        tmp_path,
        monkeypatch,
        {"ANTHROPIC_API_KEY": "resolved"},
        model_name="gateway-only/alias",
        custom_llm_provider="anthropic",
    )
    assert routing["api_key"] == "resolved"


def test_an_unknown_model_with_an_ae_set_adds_no_kwargs(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    routing = _routing_for(
        module, tmp_path, monkeypatch, {"ANTHROPIC_API_KEY": "unused"}, model_name="not-a-real-model"
    )
    assert "api_key" not in routing


def test_an_azure_ae_set_yields_key_base_and_version(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    routing = _routing_for(
        module,
        tmp_path,
        monkeypatch,
        {
            "AZURE_API_KEY": "azure-key",
            "AZURE_API_BASE": "https://res.example.openai.azure.com",
            "AZURE_API_VERSION": "2025-01-01-preview",
        },
        model_name="azure/gpt-5",
    )
    assert routing["api_key"] == "azure-key"
    assert routing["api_base"] == "https://res.example.openai.azure.com"
    assert routing["api_version"] == "2025-01-01-preview"


def test_a_loop_log_line_lands_in_runner_log(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    from loguru import logger

    loop = types.ModuleType("coworker_bench.agent.loop_agent.main")

    async def run(*args, **kwargs):
        logger.info("loop says hello")
        return AgentTrajectoryOutput(messages=[], status=AgentStatus.COMPLETED, time_elapsed=1)

    loop.run = run
    monkeypatch.setitem(sys.modules, loop.__name__, loop)
    monkeypatch.setattr(module.ReferenceAgent, "_report_end", lambda *args: asyncio.sleep(0))
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", _environment(), types.SimpleNamespace()))
    assert "loop says hello" in (tmp_path / "runner.log").read_text()


def test_the_agent_declares_mcp_server_support_for_harbors_check(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    assert module.ReferenceAgent.capabilities.mcp_servers is True


def test_the_gold_world_guard_stops_the_run(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    monkeypatch.setenv("CB_WORLD_GOLD", "true")
    with pytest.raises(module.GoldWorldError):
        asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", _Environment({}), types.SimpleNamespace()))


def test_a_cancelled_loop_reports_timeout(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    environment = _Environment(
        {
            "CB_AGENT_MODEL": "openai/gpt-5",
            "CB_MAX_STEPS": "7",
            "CB_AGENT_EXTRA_ARGS": "{}",
            "CB_LOOP_TIMEOUT_SEC": "1200",
            "CB_WORLD_MCP_URL": "http://world:8080/mcp/",
        }
    )
    loop = types.ModuleType("coworker_bench.agent.loop_agent.main")

    async def run(*args, **kwargs):
        return AgentTrajectoryOutput(messages=[], status=AgentStatus.CANCELLED, time_elapsed=2)

    loop.run = run
    monkeypatch.setitem(sys.modules, loop.__name__, loop)
    reports = []

    async def report(self, _environment, _url, ended):
        reports.append(ended)

    monkeypatch.setattr(module.ReferenceAgent, "_report_end", report)
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    assert reports == ["timeout"]
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["ended"] == "timeout"


def test_setup_uploads_the_standard_library_relay(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    environment = _Environment({})
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).setup(environment))
    source, destination = environment.uploads[0]
    assert source.name == "http_relay.py"
    assert destination == "/tmp/.coworker-bench/http_relay.py"


def test_a_proxy_run_with_an_ae_key_keeps_the_proxy_key(tmp_path, monkeypatch):
    from coworker_bench.agent.utils import llm

    monkeypatch.setattr(llm.settings, "LITELLM_PROXY_API_BASE", "https://proxy.example/v1")
    monkeypatch.setattr(llm.settings, "LITELLM_PROXY_API_KEY", "proxy-key")
    module = _load_agent(monkeypatch)
    routing = _routing_for(module, tmp_path, monkeypatch, {"ANTHROPIC_API_KEY": "sk-x"})
    # The proxy's own credentials are set when the call is made; the --ae key must not reach it.
    assert "api_key" not in routing
    assert "api_base" not in routing


def _coworker_record() -> dict:
    return {
        "schema": "coworker-record/1",
        "actors": ["hana"],
        "turns": [{"actor_id": "hana", "run_id": "r1", "steps": []}],
        "truncated": False,
    }


def _answers(*statuses_and_bodies):
    queue = list(statuses_and_bodies)
    seen = []

    async def service_exec(command, *, service):
        if "/data/coworkers" in command:
            assert (
                "http://127.0.0.1:8080/data/coworkers" in command
                and "--noproxy" in command
                and "--write-out" in command
            )
            status, body = queue.pop(0) if len(queue) > 1 else queue[0]
            seen.append(status)
            return types.SimpleNamespace(stdout=f"{body}\n{status}", return_code=0)
        seen.append("finalize")
        return types.SimpleNamespace(stdout="", return_code=0)

    service_exec.seen = seen
    return service_exec


def test_the_coworkers_turns_are_read_from_the_world_service_after_the_end_is_reported(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch)
    environment = _environment()
    environment.service_exec = _answers(("200", json.dumps(_coworker_record())))
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    assert environment.service_exec.seen == ["finalize", "200"]
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["coworkers"]["turns"][0]["actor_id"] == "hana"


def test_a_world_still_quiescing_is_polled_until_it_answers(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch)
    monkeypatch.setattr(module, "COWORKERS_POLL_SECONDS", 0)
    environment = _environment()
    environment.service_exec = _answers(
        ("409", '{"detail": "not yet"}'), ("409", ""), ("200", json.dumps(_coworker_record()))
    )
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    assert environment.service_exec.seen == ["finalize", "409", "409", "200"]
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["coworkers"]["schema"] == "coworker-record/1"


def test_a_world_that_never_finishes_in_the_budget_leaves_the_transcript_without_coworkers(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch)
    monkeypatch.setattr(module, "COWORKERS_POLL_SECONDS", 0)
    monkeypatch.setattr(module, "COWORKERS_WAIT_SECONDS", 0)
    environment = _environment()
    environment.service_exec = _answers(("409", ""))
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    assert environment.service_exec.seen == ["finalize", "409"]
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["coworkers"] is None and record["ended"] == "stopped"


def test_a_world_that_cannot_answer_leaves_the_transcript_without_coworkers(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch)
    monkeypatch.setattr(module, "COWORKERS_POLL_SECONDS", 0)
    monkeypatch.setattr(module, "COWORKERS_WAIT_SECONDS", 0)
    environment = _environment()

    async def service_exec(command, *, service):
        if "/data/coworkers" in command:
            raise ConnectionError("curl: (7) connection refused")
        return types.SimpleNamespace(stdout="", return_code=0)

    environment.service_exec = service_exec
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["coworkers"] is None and record["ended"] == "stopped"


def test_an_exec_that_fails_for_another_reason_is_not_polled_again(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch)
    monkeypatch.setattr(module, "COWORKERS_POLL_SECONDS", 0)
    environment = _environment()
    asked = []

    async def service_exec(command, *, service):
        if "/data/coworkers" in command:
            asked.append(command)
            raise RuntimeError("service exec is not supported on this sandbox backend")
        return types.SimpleNamespace(stdout="", return_code=0)

    environment.service_exec = service_exec
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["coworkers"] is None and len(asked) == 1


def test_a_loop_cancelled_before_it_returned_does_not_wait_for_the_coworkers_turns(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    loop = types.ModuleType("coworker_bench.agent.loop_agent.main")

    async def run(*args, **kwargs):
        raise asyncio.CancelledError

    loop.run = run
    monkeypatch.setitem(sys.modules, loop.__name__, loop)
    environment = _environment()
    environment.service_exec = _answers(("200", json.dumps(_coworker_record())))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["ended"] == "timeout" and record["coworkers"] is None
    assert not [c for c in environment.commands if isinstance(c, tuple) and "/data/coworkers" in c[2]]


def test_a_cancelled_loop_still_reads_the_coworkers_turns(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch, status=AgentStatus.CANCELLED)
    environment = _environment()
    environment.service_exec = _answers(("200", json.dumps(_coworker_record())))
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["ended"] == "timeout" and record["coworkers"]["schema"] == "coworker-record/1"


@pytest.mark.parametrize("when", ["finalize", "poll"])
def test_a_cancel_after_the_loop_returned_keeps_the_finished_run(tmp_path, monkeypatch, when):
    """Harbor's deadline can land while the end is reported or while the snapshot is awaited; the loop's own
    record is on disk before either.
    """
    module = _load_agent(monkeypatch)
    loop = types.ModuleType("coworker_bench.agent.loop_agent.main")

    async def run(*args, **kwargs):
        return AgentTrajectoryOutput(
            messages=[{"role": "user", "content": "Work"}, {"role": "assistant", "content": "Done."}],
            status=AgentStatus.COMPLETED,
            time_elapsed=3,
            usage={"prompt_tokens": 12, "completion_tokens": 4, "cached_tokens": 0, "cost_usd": 0.1},
        )

    loop.run = run
    monkeypatch.setitem(sys.modules, loop.__name__, loop)
    monkeypatch.setattr(module, "COWORKERS_POLL_SECONDS", 0)
    environment = _environment()
    cancel_on = {"finalize": 1, "poll": 2}[when]
    calls = []

    async def service_exec(command, *, service):
        calls.append("finalize" if "/data/finalize" in command else "poll")
        if len(calls) == cancel_on:
            raise asyncio.CancelledError
        if "/data/coworkers" in command:
            return types.SimpleNamespace(stdout='{"detail": "not yet"}\n409', return_code=0)
        return types.SimpleNamespace(stdout="", return_code=0)

    environment.service_exec = service_exec
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    assert len(calls) == cancel_on
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert [m["content"] for m in record["messages"]] == ["Work", "Done."]
    assert record["usage"] == {"prompt_tokens": 12, "completion_tokens": 4, "cached_tokens": 0, "cost_usd": 0.1}
    assert record["status"] == "completed" and record["ended"] == "stopped" and record["coworkers"] is None


def test_a_curl_that_exits_non_zero_is_polled_again(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch)
    monkeypatch.setattr(module, "COWORKERS_POLL_SECONDS", 0)
    environment = _environment()
    polls = []

    async def service_exec(command, *, service):
        if "/data/coworkers" not in command:
            return types.SimpleNamespace(stdout="", return_code=0)
        polls.append(1)
        if len(polls) == 1:
            return types.SimpleNamespace(stdout="", stderr="curl: (7) Failed to connect", return_code=7)
        return types.SimpleNamespace(stdout=json.dumps(_coworker_record()) + "\n200", return_code=0)

    environment.service_exec = service_exec
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    assert len(polls) == 2
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["coworkers"]["schema"] == "coworker-record/1"


def test_a_transport_failure_is_polled_again_like_a_409(tmp_path, monkeypatch):
    module = _load_agent(monkeypatch)
    _loop_module(monkeypatch)
    monkeypatch.setattr(module, "COWORKERS_POLL_SECONDS", 0)
    environment = _environment()
    polls = []

    async def service_exec(command, *, service):
        if "/data/coworkers" not in command:
            return types.SimpleNamespace(stdout="", return_code=0)
        polls.append(1)
        if len(polls) == 1:
            raise ConnectionError("curl: (7) connection refused")
        return types.SimpleNamespace(stdout=json.dumps(_coworker_record()) + "\n200", return_code=0)

    environment.service_exec = service_exec
    asyncio.run(module.ReferenceAgent(logs_dir=tmp_path).run("Work", environment, types.SimpleNamespace()))
    assert len(polls) == 2
    record = json.loads((tmp_path / "loop_trajectory.json").read_text())
    assert record["coworkers"]["schema"] == "coworker-record/1"


def test_the_finalize_curl_posts_json_and_the_coworkers_curl_reports_its_status(monkeypatch):
    module = _load_agent(monkeypatch)
    post = module._curl_command("http://127.0.0.1:8080/data/finalize", method="POST", body='{"ended": "stopped"}')
    assert post.startswith("curl --noproxy '*' --connect-timeout 5 --max-time 30 --silent --show-error -X POST")
    assert (
        "-H 'Content-Type: application/json' -d '{\"ended\": \"stopped\"}' http://127.0.0.1:8080/data/finalize" in post
    )
    get = module._curl_command("http://127.0.0.1:8080/data/coworkers", max_time=60, write_out="\\n%{http_code}")
    assert (
        "--max-time 60" in get
        and "-X" not in get
        and get.endswith("--write-out '\\n%{http_code}' http://127.0.0.1:8080/data/coworkers")
    )
