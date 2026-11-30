"""A LoopAgent whose turns come from an authored script instead of a model, for gold runs and scripted coworkers.

The script is a list of turns: a dict is one tool call, a list of dicts is parallel calls in one turn.

    script = [
        {"tool": "mail_server_send_mail", "args": {"input": {...}}},
        [{"tool": "a", "args": {...}}, {"tool": "b", "args": {...}}],
    ]

An exhausted script returns a turn with no tool calls, which ends the run as COMPLETED.

A coworker is a fresh process per wake. `script` replays whole on every wake. `slices` is a list of
per-wake slices: wake N plays slices[N] only, with the cursor kept in $VCA_FILESYSTEM_DIR/script_cursor.json,
so a spec can say "first wake: do nothing; second: sign off". The cursor also counts the slice's calls the
world answered, saved after each one, so a wake killed partway resumes at the first unanswered call.
A kill between a call landing and the save replays that one call.

A scripted call that times out, raises or returns an error ends the run as a crash, because a run
that went on without it would be graded as if it were the gold. `stop_on_failed_call: false` in the
agent config turns this off for a script that provokes errors on purpose.
"""

import json
import os
from pathlib import Path

from litellm.files.main import ModelResponse

from coworker_bench.agent.loop_agent.main import LoopAgent
from coworker_bench.agent.models import (
    AgentRunInput,
    AgentStatus,
    AgentTrajectoryOutput,
)


def _toolcalls_response(calls: list[dict], turn_idx: int) -> ModelResponse:
    """A synthetic assistant turn issuing `calls` as OpenAI-shaped tool calls."""
    return ModelResponse(
        choices=[
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call_{turn_idx}_{i}",
                            "type": "function",
                            "function": {
                                "name": c["tool"],
                                "arguments": json.dumps(c.get("args", {})),
                            },
                        }
                        for i, c in enumerate(calls)
                    ],
                },
            }
        ]
    )


def _finish_response() -> ModelResponse:
    """A turn with no tool calls, which the loop treats as finished."""
    return ModelResponse(
        choices=[
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "[scripted rollout complete]"},
            }
        ]
    )


def _skip_calls(turns: list, done: int) -> list:
    """`turns` without its first `done` calls; a parallel turn cut partway keeps the rest."""
    remaining = []
    for turn in turns:
        calls = [turn] if isinstance(turn, dict) else list(turn)
        if done >= len(calls) and done > 0:
            done -= len(calls)
            continue
        remaining.append(calls[done:] if done else turn)
        done = 0
    return remaining


class ScriptedCallFailed(RuntimeError):
    """A scripted call timed out, raised, or came back as an error result."""


class ScriptedAgent(LoopAgent):
    """Plays the configured script instead of calling an LLM."""

    HARNESS = "scripted_agent"

    def __init__(self, run_input: AgentRunInput):
        super().__init__(run_input)
        self.max_text_only_turns = 1
        # The script comes from agent_config_values, or from orchestrator_extra_args as a fallback.
        values = run_input.agent_config_values or {}
        script = values.get("script")
        if script is None:
            script = self.extra_args.get("script")
        # `in`, not `or`: an empty `"slices": []` means do nothing on every wake.
        slices = values["slices"] if "slices" in values else self.extra_args.get("slices")
        self._slice: int | None = None
        self._answered: int = 0
        if slices is not None:
            self._slice, self._answered = self._read_slice_cursor()
            script = slices[self._slice] if self._slice < len(slices) else []
            script = _skip_calls(script, self._answered)
        self._script: list = list(script or [])
        # A probe that provokes errors on purpose (tests/tool_surface/scripted_run.py) turns this off.
        self._stop_on_failed_call: bool = values.get("stop_on_failed_call", True) is not False
        self._cursor: int = 0

    @staticmethod
    def _slice_cursor_path() -> Path | None:
        """The cursor file in the actor's private dir; None without one."""
        d = os.environ.get("VCA_FILESYSTEM_DIR")
        return Path(d) / "script_cursor.json" if d else None

    def _read_slice_cursor(self) -> tuple[int, int]:
        """Where this wake starts: (slice, calls of it already answered).

        An unreadable cursor raises: guessing 0 would replay slice 0 and send its mail twice.
        """
        path = self._slice_cursor_path()
        if path is None or not path.exists():
            return 0, 0
        cursor = json.loads(path.read_text())
        return int(cursor["next"]), int(cursor.get("call", 0))

    def _write_slice_cursor(self, next_slice: int, answered: int = 0) -> None:
        path = self._slice_cursor_path()
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # Replaced whole so a kill mid-write cannot leave a torn cursor.
        temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temp.write_text(json.dumps({"next": next_slice, "call": answered}))
        os.replace(temp, path)

    def _tool_call_answered(self, tool_call) -> None:
        # Raising ends the run as a crash, which run health reads as VOID, and leaves the cursor on this call.
        if (failure := self.last_call_failure) is not None and self._stop_on_failed_call:
            self.last_call_failure = None
            raise ScriptedCallFailed(
                f"scripted call {tool_call.function.name} failed, so the gold run is broken: {failure}"
            )
        if self._slice is not None:
            self._answered += 1
            self._write_slice_cursor(self._slice, self._answered)

    async def run(self) -> AgentTrajectoryOutput:
        output = await super().run()
        if self._slice is not None and output.status == AgentStatus.COMPLETED:
            self._write_slice_cursor(self._slice + 1)
        return output

    async def _generate_response(self) -> ModelResponse:
        if self._cursor >= len(self._script):
            return _finish_response()
        turn = self._script[self._cursor]
        self._cursor += 1
        calls = [turn] if isinstance(turn, dict) else list(turn)
        return _toolcalls_response(calls, self._cursor)


async def run(run_input: AgentRunInput) -> AgentTrajectoryOutput:
    """Entry point, like loop_agent.run."""
    return await ScriptedAgent(run_input).run()
