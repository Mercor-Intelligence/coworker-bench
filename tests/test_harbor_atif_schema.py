"""The reference agent's ATIF output against harbor's own models."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

trajectories = pytest.importorskip("harbor.models.trajectories")
pytest.importorskip("loguru")  # the agent imports it for the loop's runner log

SRC = Path(__file__).resolve().parents[1] / "src" / "coworker_bench"


def _agent():
    spec = importlib.util.spec_from_file_location("cb_loop_agent_real_harbor", SRC / "harbor" / "agent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _record() -> dict:
    return {
        "messages": [
            {"role": "user", "content": "Read your handbook."},
            {
                "role": "assistant",
                "content": "Reading it.",
                "reasoning_content": "Start with the handbook.",
                "tool_calls": [{"id": "toolu_1", "type": "function", "function": {"name": "read", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "toolu_1", "content": [{"type": "text", "text": "# Handbook"}]},
            {
                "role": "assistant",
                "content": "Done.",
                "tool_calls": [
                    {"id": "toolu_2", "type": "function", "function": {"name": "sign_off", "arguments": "x"}}
                ],
            },
            {"role": "tool", "tool_call_id": "toolu_2", "content": "ok"},
        ],
        "usage": {
            "prompt_tokens": 300,
            "completion_tokens": 40,
            "cached_tokens": 120,
            "cost_usd": 0.5,
            "call_log": [
                {"prompt_tokens": 100, "completion_tokens": 10, "cached_tokens": 0, "cost_usd": None},
                {"prompt_tokens": 200, "completion_tokens": 30, "cached_tokens": 120, "cost_usd": 0.3},
            ],
        },
        "status": "completed",
        "ended": "stopped",
    }


def test_a_record_validates_as_an_atif_trajectory():
    agent = _agent()
    trajectory = trajectories.Trajectory.model_validate(
        agent.trajectory_from_record(_record(), model="p/m", session_id="s")
    )
    assert len(trajectory.steps) == 3 and trajectory.final_metrics.total_cost_usd == 0.5


def test_an_orphaned_tool_result_validates():
    agent = _agent()
    record = _record()
    record["messages"].insert(0, {"role": "tool", "tool_call_id": "stale", "content": "late"})
    trajectories.Trajectory.model_validate(agent.trajectory_from_record(record, model="p/m"))


def test_the_hook_writes_a_file_harbor_reads_back(tmp_path):
    from harbor.models.agent.context import AgentContext

    agent = _agent()
    (tmp_path / agent.LOOP_RECORD).write_text(json.dumps(_record()))
    a = agent.ReferenceAgent(logs_dir=tmp_path, model_name="p/m")
    context = AgentContext()
    a.populate_context_post_run(context)
    trajectories.Trajectory.model_validate(json.loads((tmp_path / "trajectory.json").read_text()))
    assert context.n_input_tokens == 300 and context.cost_usd == 0.5


def test_an_empty_record_writes_nothing(tmp_path):
    from harbor.models.agent.context import AgentContext

    agent = _agent()
    (tmp_path / agent.LOOP_RECORD).write_text(json.dumps({"messages": [], "ended": "crash"}))
    a = agent.ReferenceAgent(logs_dir=tmp_path, model_name="p/m")
    a.populate_context_post_run(AgentContext())
    assert not (tmp_path / "trajectory.json").exists()


def _coworkers() -> dict:
    return {
        "schema": "coworker-record/1",
        "actors": ["hana"],
        "turns": [
            {
                "actor_id": "hana",
                "run_id": "r1",
                "status": "completed",
                "outcome": "spawned",
                "started_at": "2027-01-05T09:00:00+00:00",
                "steps": [{"role": "user", "text": "Mail from Victor"}, {"role": "assistant", "text": "On it."}],
                "calls": [],
            }
        ],
        "truncated": False,
    }


def test_a_record_with_the_coworkers_turns_validates_and_keeps_them():
    agent = _agent()
    record = {**_record(), "coworkers": _coworkers()}
    trajectory = trajectories.Trajectory.model_validate(agent.trajectory_from_record(record, model="p/m"))
    assert trajectory.final_metrics.extra["coworkers"]["turns"][0]["actor_id"] == "hana"


def test_the_hook_carries_the_coworkers_turns_into_the_file_harbor_reads(tmp_path):
    from harbor.models.agent.context import AgentContext

    agent = _agent()
    (tmp_path / agent.LOOP_RECORD).write_text(json.dumps({**_record(), "coworkers": _coworkers()}))
    agent.ReferenceAgent(logs_dir=tmp_path, model_name="p/m").populate_context_post_run(AgentContext())
    written = json.loads((tmp_path / "trajectory.json").read_text())
    assert written["final_metrics"]["extra"]["coworkers"]["schema"] == "coworker-record/1"


def test_tool_results_survive_checkpoint_coworker_and_final_writes(tmp_path):
    from harbor.models.agent.context import AgentContext

    from coworker_bench.agent.models import AgentTrajectoryOutput

    agent = _agent()
    runner = agent.ReferenceAgent(logs_dir=tmp_path, model_name="p/m")
    record = _record()
    record["messages"][2]["content"].append({"type": "text", "text": "Second block"})
    output = AgentTrajectoryOutput(**record, time_elapsed=1)
    runner._write_record(output, tmp_path)
    output = output.model_copy(update={"coworkers": _coworkers()})
    runner._write_record(output, tmp_path)
    runner.populate_context_post_run(AgentContext())
    runner._write_record(output, tmp_path)

    saved = json.loads((tmp_path / agent.LOOP_RECORD).read_text())
    assert saved["messages"][2]["content"] == record["messages"][2]["content"]
    steps = json.loads((tmp_path / "trajectory.json").read_text())["steps"]
    assert steps[1]["observation"]["results"] == [{"source_call_id": "toolu_1", "content": "# Handbook\nSecond block"}]
    assert steps[2]["observation"]["results"] == [{"source_call_id": "toolu_2", "content": "ok"}]
