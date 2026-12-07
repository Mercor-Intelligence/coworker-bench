"""File-backed coordinator state: config, tool-call records, event occurrences and per-coworker run files."""

import json
import os
import re
from collections.abc import Iterable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import JsonValue, ValidationError

from ..agents.models import (
    AgentRunInput,
    AgentRunRecord,
    VirtualCoworkerAgent,
)
from ..checkpoints.models import (
    ActionDispatch,
    ActionDispatchStatus,
    CheckpointObservations,
    EventOccurrence,
    EventOccurrenceStatus,
    PhysicalTimeCheckpointObservation,
    ToolCallCheckpointObservation,
)
from ..clock import ClockStore
from ..completions import PendingCompletionsStore
from ..config.models import CoordinatorConfig
from ..deliveries import VERB_TOOLS, DeliveriesStore
from ..timeline import TimelineStore
from ..utils import utc_now, write_json
from ..vca_prompt import FINAL_STEP, build_vca_messages

# apps/_shared/mcp_actor/mcp_actor/paths.py mirrors the root and per-actor filesystem paths the apps read.
COORDINATOR_ROOT_ENV = "COORDINATOR_ROOT"
DEFAULT_COORDINATOR_ROOT = "/.apps_data/.coordinator"
AGENT_RUNNER_COMMAND = ("uv", "run", "python", "-m", "coworker_bench.agent.main")
VCA_FILESYSTEM_DIR_ENV = "VCA_FILESYSTEM_DIR"
AGENT_CONFIG_FILENAME = "agent_config.json"

INITIAL_MESSAGES_FILENAME = "initial_messages.json"
ORCHESTRATOR_EXTRA_ARGS_FILENAME = "orchestrator_extra_args.json"
RUN_RECORD_FILENAME = "run.json"
AGENT_OUTPUT_FILENAME = "output.json"
VCA_RUN_LOGS_FILENAME = "logs.jsonl"


class CoordinatorConfigStore:
    def __init__(self, config_dir: Path) -> None:
        self.config_dir = config_dir
        self.config_dir.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> Path:
        return self.config_dir / "config.json"

    def read(self) -> CoordinatorConfig:
        if not self.path.exists():
            return CoordinatorConfig(enabled=False)
        try:
            return CoordinatorConfig.model_validate_json(self.path.read_text(encoding="utf-8"))
        except (OSError, ValidationError, ValueError) as e:
            raise RuntimeError(f"Invalid Environment Coordinator config at {self.path}: {e}") from e

    def write(self, config: CoordinatorConfig) -> None:
        write_json(self.path, config.model_dump(mode="json"))


class ToolCallCheckpointObservationStore:
    def __init__(self, checkpoint_observations_dir: Path) -> None:
        self.checkpoint_observations_dir = checkpoint_observations_dir
        self._lock = Lock()

    @property
    def calls_path(self) -> Path:
        return self.checkpoint_observations_dir / "mcp_calls.jsonl"

    @property
    def sequence_path(self) -> Path:
        return self.checkpoint_observations_dir / "sequence.txt"

    def record(
        self,
        *,
        call_id: str | None = None,
        actor_id: str,
        tool_name: str,
        arguments: dict[str, JsonValue],
        result_summary: dict[str, JsonValue] | None,
        error: str | None,
        sim_time: str | None = None,
        event_id: str | None = None,
        day_over: bool = False,
    ) -> ToolCallCheckpointObservation:
        with self._lock:
            event = ToolCallCheckpointObservation(
                sequence=self._next_sequence(),
                call_id=call_id,
                actor_id=actor_id,
                tool_name=tool_name,
                arguments=arguments,
                result_summary=result_summary,
                error=error,
                timestamp=utc_now(),
                sim_time=sim_time,
                event_id=event_id,
                day_over=day_over,
            )
            with self.calls_path.open("a", encoding="utf-8") as handle:
                handle.write(event.model_dump_json() + "\n")
        return event

    def read(self) -> list[ToolCallCheckpointObservation]:
        if not self.calls_path.exists():
            return []
        with self.calls_path.open(encoding="utf-8") as handle:
            return [ToolCallCheckpointObservation.model_validate(json.loads(line)) for line in handle if line.strip()]

    def _next_sequence(self) -> int:
        current = 0
        if self.sequence_path.exists():
            raw = self.sequence_path.read_text(encoding="utf-8").strip()
            current = int(raw or "0")
        next_sequence = current + 1
        self.sequence_path.write_text(str(next_sequence), encoding="utf-8")
        return next_sequence


class PhysicalTimeCheckpointObservationStore:
    def __init__(self, checkpoint_observations_dir: Path, clock: ClockStore) -> None:
        self.checkpoint_observations_dir = checkpoint_observations_dir
        self.clock = clock
        if not self.path.exists():
            write_json(
                self.path,
                PhysicalTimeCheckpointObservation(
                    # From the clock, so a virtual run anchors to simulated time.
                    trajectory_started_at=clock.now().isoformat(),
                ).model_dump(mode="json"),
            )

    def reset_to_clock(self) -> None:
        """Re-anchor trajectory_started_at to the current clock reading.

        This store is built before ``Coordinator.start()`` applies the declared clock mode. Without
        a re-anchor after that, a virtual clock starting away from wall time makes elapsed negative
        and ``physical_time_elapsed`` triggers never fire."""
        write_json(
            self.path,
            PhysicalTimeCheckpointObservation(
                trajectory_started_at=self.clock.now().isoformat(),
            ).model_dump(mode="json"),
        )

    @property
    def path(self) -> Path:
        return self.checkpoint_observations_dir / "physical_time.json"

    def read(self) -> PhysicalTimeCheckpointObservation:
        return PhysicalTimeCheckpointObservation.model_validate_json(self.path.read_text(encoding="utf-8"))


class CoordinatorCheckpointObservationStore:
    def __init__(self, checkpoint_observations_dir: Path) -> None:
        self.checkpoint_observations_dir = checkpoint_observations_dir
        self.checkpoint_observations_dir.mkdir(parents=True, exist_ok=True)
        # The clock comes first: the physical-time store anchors to it.
        self.clock = ClockStore(checkpoint_observations_dir)
        self.tool_calls = ToolCallCheckpointObservationStore(checkpoint_observations_dir)
        self.physical_time = PhysicalTimeCheckpointObservationStore(checkpoint_observations_dir, self.clock)
        self.deliveries = DeliveriesStore(checkpoint_observations_dir)
        # The coordinator never branches on the timeline; run health reads wake outcomes from it.
        self.timeline = TimelineStore(checkpoint_observations_dir)

    def read(self) -> CheckpointObservations:
        return CheckpointObservations(
            tool_calls=self.tool_calls.read(),
            physical_time=self.physical_time.read(),
            # Sourced from the clock so virtual time can fast-forward physical_time_elapsed triggers.
            observed_at=self.clock.now(),
        )


class CoordinatorEventOccurrenceStore:
    def __init__(self, event_occurrences_dir: Path) -> None:
        self.event_occurrences_dir = event_occurrences_dir
        self.event_occurrences_dir.mkdir(parents=True, exist_ok=True)

    def read(self, event_id: str) -> EventOccurrence | None:
        path = self._path(event_id)
        if not path.exists():
            return None
        return EventOccurrence.model_validate_json(path.read_text(encoding="utf-8"))

    def write(self, occurrence: EventOccurrence) -> None:
        write_json(self._path(occurrence.event.event_id), occurrence.model_dump(mode="json"))

    def create(self, occurrence: EventOccurrence) -> bool:
        path = self._path(occurrence.event.event_id)
        try:
            with path.open("x", encoding="utf-8") as handle:
                json.dump(
                    occurrence.model_dump(mode="json"),
                    handle,
                    indent=2,
                    sort_keys=True,
                )
            return True
        except FileExistsError:
            return False

    def event_ids(self) -> set[str]:
        return {path.stem for path in self.event_occurrences_dir.glob("*.json")}

    def append_dispatch(self, event_id: str, dispatch: ActionDispatch) -> None:
        """Add a dispatch to the stored occurrence, re-reading first.

        Every mutation re-reads: a delayed earlier action can record its final state while a later
        one is awaited, and writing a stale copy would revert it to `scheduled`."""
        occurrence = self.read(event_id)
        if occurrence is None:
            raise FileNotFoundError(f"no occurrence recorded for event {event_id!r}")
        occurrence.dispatches.append(dispatch)
        self.write(occurrence)

    def set_status(self, event_id: str, status: EventOccurrenceStatus) -> None:
        """Set the occurrence's status, re-reading first (see `append_dispatch`)."""
        occurrence = self.read(event_id)
        if occurrence is None:
            raise FileNotFoundError(f"no occurrence recorded for event {event_id!r}")
        occurrence.status = status
        self.write(occurrence)

    def record_dispatch_outcome(
        self,
        event_id: str,
        action_id: str,
        status: ActionDispatchStatus,
        *,
        completed_at: str,
        output: dict[str, JsonValue] | None = None,
        error: str | None = None,
    ) -> bool:
        """Rewrite one dispatch with the state its effect ended in; False if no such occurrence or dispatch exists.

        Synchronous read-modify-write with no await inside, so concurrent completion lanes cannot interleave."""
        occurrence = self.read(event_id)
        if occurrence is None:
            return False
        for dispatch in occurrence.dispatches:
            if dispatch.action_id == action_id:
                dispatch.status = status
                dispatch.completed_at = completed_at
                dispatch.output = output
                dispatch.error = error
                self.write(occurrence)
                return True
        return False

    def _path(self, event_id: str) -> Path:
        return self.event_occurrences_dir / f"{event_id}.json"


_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _safe_path_component(value: str, what: str) -> str:
    """One path segment, or refuse: ids go into filesystem paths whose contents `read_vca_history` feeds to a model."""
    if not _SAFE_COMPONENT.match(value or "") or value in {".", ".."}:
        raise ValueError(f"unsafe {what} for a filesystem path: {value!r}")
    return value


def _read_json_file(path: Path) -> Any:
    """JSON read of one run artifact; None when absent or unreadable, so history skips that run."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class CoordinatorAgentConfigStore:
    def __init__(self, agent_configs_dir: Path) -> None:
        self.agent_configs_dir = agent_configs_dir
        self.agent_configs_dir.mkdir(parents=True, exist_ok=True)

    def validate_configs(self, agents: Iterable[VirtualCoworkerAgent]) -> None:
        for vca in agents:
            (self.agent_configs_dir / vca.actor_id / "runs").mkdir(parents=True, exist_ok=True)

    def write_run(self, actor_id: str, record: AgentRunRecord) -> str:
        path = self._run_dir(actor_id, record.run_id) / RUN_RECORD_FILENAME
        write_json(path, record.model_dump(mode="json"))
        return str(path)

    def read_run_output(self, actor_id: str, run_id: str) -> dict[str, Any] | None:
        path = self._run_dir(actor_id, run_id) / AGENT_OUTPUT_FILENAME
        if not path.exists():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise RuntimeError(f"Invalid VCA run output for {actor_id} at {path}: {e}") from e
        if not isinstance(value, dict):
            raise RuntimeError(f"VCA run output for {actor_id} at {path} must be an object")
        return value

    def read_vca_history(self, actor_id: str) -> list[list[dict[str, Any]]]:
        """This coworker's prior wakes, oldest first, one message list per wake.

        A turn's delta is `output.messages[len(initial_messages) - 1:]`: the loop only appends to the
        seed, and starting one message earlier would re-include the wake itself. Runs sort by
        `started_at` (run ids are uuid4). A run missing its record, seed or output is skipped so a
        crashed turn cannot make later wakes unreachable, and so is a run with `in_history=False`.
        """
        runs_dir = self._runs_dir(actor_id)
        if not runs_dir.is_dir():
            return []
        dated: list[tuple[str, list[dict[str, Any]]]] = []
        for run_dir in runs_dir.iterdir():
            if not run_dir.is_dir():
                continue
            record = _read_json_file(run_dir / RUN_RECORD_FILENAME)
            seed = _read_json_file(run_dir / INITIAL_MESSAGES_FILENAME)
            output = _read_json_file(run_dir / AGENT_OUTPUT_FILENAME)
            if not isinstance(record, dict) or not isinstance(seed, list):
                continue
            if record.get("in_history") is False:
                continue
            messages = (output or {}).get("messages") if isinstance(output, dict) else None
            if not isinstance(messages, list) or len(messages) < len(seed):
                continue
            delta = messages[max(0, len(seed) - 1) :]
            if delta:
                dated.append((str(record.get("started_at") or ""), delta))
        dated.sort(key=lambda pair: pair[0])
        return [delta for _, delta in dated]

    def prepare_agent_run(
        self,
        *,
        vca: VirtualCoworkerAgent,
        run_id: str,
        mcp_gateway_url: str,
        filesystem_dir: str,
        directive: str | None = None,
        directive_kind: str = "proactive",
        verb_facade: bool = False,
        timeout_seconds: int | None = None,
        now: datetime | None = None,
        arrivals: str | None = None,
    ) -> tuple[list[str], dict[str, str]]:
        """Write one coworker turn's inputs and return the command that runs it.

        The coworker's own deadline is never later than `timeout_seconds`, so it writes its output
        before the coordinator would kill it."""
        harness_config = vca.vca_harness_config
        initial_messages = build_vca_messages(
            vca,
            wake=directive,
            wake_kind=directive_kind,
            history=self.read_vca_history(vca.actor_id),
            now=now,
            arrivals=arrivals,
        )
        agent_config = harness_config.agent_config
        if verb_facade:
            agent_config = agent_config.model_copy(
                update={
                    "agent_config_values": {
                        **agent_config.agent_config_values,
                        "final_step": {
                            "tools": sorted(VERB_TOOLS),
                            "message": FINAL_STEP,
                        },
                    }
                }
            )
        own_deadline = agent_config.agent_config_values.get("timeout")
        if timeout_seconds is not None and (own_deadline is None or own_deadline > timeout_seconds):
            agent_config = agent_config.model_copy(
                update={
                    "agent_config_values": {
                        **agent_config.agent_config_values,
                        "timeout": timeout_seconds,
                    }
                }
            )
        run_input = AgentRunInput.model_validate(
            {
                "trajectory_id": run_id,
                "initial_messages": initial_messages,
                "mcp_gateway_url": mcp_gateway_url,
                "mcp_gateway_actor_id": vca.actor_id,
                "orchestrator_model": harness_config.orchestrator_model,
                "orchestrator_extra_args": harness_config.orchestrator_extra_args,
                "agent_config_values": agent_config.agent_config_values,
            }
        )
        run_dir = self._run_dir(vca.actor_id, run_input.trajectory_id)
        initial_messages_path = run_dir / INITIAL_MESSAGES_FILENAME
        agent_config_path = run_dir / AGENT_CONFIG_FILENAME
        orchestrator_extra_args_path = run_dir / ORCHESTRATOR_EXTRA_ARGS_FILENAME
        output_path = run_dir / AGENT_OUTPUT_FILENAME

        initial_messages_path.write_text(json.dumps(run_input.initial_messages, indent=2), encoding="utf-8")
        write_json(agent_config_path, agent_config.model_dump(mode="json"))
        if run_input.orchestrator_extra_args is not None:
            write_json(orchestrator_extra_args_path, run_input.orchestrator_extra_args)

        command = [
            *AGENT_RUNNER_COMMAND,
            "--trajectory-id",
            run_input.trajectory_id,
            "--initial-messages",
            str(initial_messages_path),
            "--mcp-gateway-url",
            run_input.mcp_gateway_url or "",
            "--mcp-gateway-actor-id",
            run_input.mcp_gateway_actor_id or "",
            "--agent-config",
            str(agent_config_path),
            "--orchestrator-model",
            run_input.orchestrator_model,
            "--output",
            str(output_path),
        ]
        if run_input.orchestrator_extra_args is not None:
            command.extend(
                [
                    "--orchestrator-extra-args",
                    str(orchestrator_extra_args_path),
                ]
            )

        # The package declares every provider variable as ${KEY:-}, so an empty one means unset.
        env = {key: value for key, value in os.environ.items() if value != ""}
        env.update(vca.env)
        env[VCA_FILESYSTEM_DIR_ENV] = filesystem_dir
        env["FILE_LOGGING"] = "true"
        env["FILE_LOG_PATH"] = str(run_dir / VCA_RUN_LOGS_FILENAME)
        return command, env

    @contextmanager
    def lock(self, actor_id: str):
        lock_path = self.agent_configs_dir / actor_id / "lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd: int | None = None
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            yield False
            return
        try:
            os.write(lock_fd, str(os.getpid()).encode())
            yield True
        finally:
            if lock_fd is not None:
                os.close(lock_fd)
                try:
                    lock_path.unlink()
                except FileNotFoundError:
                    pass

    def _runs_dir(self, actor_id: str) -> Path:
        return self.agent_configs_dir / _safe_path_component(actor_id, "actor_id") / "runs"

    def _run_dir(self, actor_id: str, run_id: str) -> Path:
        path = self._runs_dir(actor_id) / _safe_path_component(run_id, "run_id")
        path.mkdir(parents=True, exist_ok=True)
        return path


class CoordinatorAgentFilesystemStore:
    def __init__(self, agent_filesystems_dir: Path) -> None:
        self.agent_filesystems_dir = agent_filesystems_dir
        self.agent_filesystems_dir.mkdir(parents=True, exist_ok=True)

    def filesystem_dir(self, actor_id: str) -> str:
        path = self.agent_filesystems_dir / actor_id
        path.mkdir(parents=True, exist_ok=True)
        return str(path)


class CoordinatorStore:
    """Maps the coordinator filesystem into typed Python objects.

    <coordinator_root>/
    ├── config/
    │   └── config.json
    ├── checkpoint_observations/
    │   ├── mcp_calls.jsonl
    │   ├── deliveries.jsonl        (what the world DELIVERED — deliveries.py)
    │   ├── timeline.jsonl          (what those deliveries RESULTED in — timeline.py)
    │   ├── sequence.txt
    │   ├── physical_time.json
    │   ├── clock.json
    │   ├── clock_steps.jsonl       (each virtual clock value and when it began — clock.py)
    │   └── pending_completions.json
    ├── event_occurrences/
    │   └── <event_id>.json
    ├── agent_configs/
    │   └── <vca_id>/
    │       ├── lock
    │       └── runs/
    │           └── <run_id>/
    │               ├── run.json
    │               ├── initial_messages.json
    │               └── output.json
    └── agent_filesystems/
        └── <vca_id>/
    """

    def __init__(
        self,
        *,
        root: Path | None = None,
    ) -> None:
        self.root = root or Path(os.environ.get(COORDINATOR_ROOT_ENV, DEFAULT_COORDINATOR_ROOT))
        self.config = CoordinatorConfigStore(self.config_dir)
        self.observations = CoordinatorCheckpointObservationStore(self.checkpoint_observations_dir)
        # The observation store's clock, so the HTTP control endpoints and the cron loop share state.
        self.clock = self.observations.clock
        self.completions = PendingCompletionsStore(self.checkpoint_observations_dir)
        self.event_occurrences = CoordinatorEventOccurrenceStore(self.event_occurrences_dir)
        self.agent_configs = CoordinatorAgentConfigStore(self.agent_configs_dir)
        self.agent_filesystems = CoordinatorAgentFilesystemStore(self.agent_filesystems_dir)

    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def event_occurrences_dir(self) -> Path:
        return self.root / "event_occurrences"

    @property
    def agent_configs_dir(self) -> Path:
        return self.root / "agent_configs"

    @property
    def agent_filesystems_dir(self) -> Path:
        return self.root / "agent_filesystems"

    @property
    def checkpoint_observations_dir(self) -> Path:
        return self.root / "checkpoint_observations"
