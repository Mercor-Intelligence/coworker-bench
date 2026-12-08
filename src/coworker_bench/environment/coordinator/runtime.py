"""The Coordinator: the simulated clock, coworker wakes, event dispatch and the run end, behind the tool-call middleware."""

import asyncio
import json
import math
import os
import re
import signal
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastmcp import Client as FastMCPClient
from fastmcp import FastMCP
from fastmcp.client.client import CallToolResult
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from loguru import logger
from pydantic import JsonValue

from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import (
    CHAT_POST_TOOLS,
    COMM_WRITE_TOOLS,
    MAIL_DELIVERY_TOOLS,
)
from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import outcome as call_outcome

from . import lifecycle
from .agents.models import (
    COORDINATOR_ACTOR_ID_VALUE,
    TARGET_AGENT_ACTOR_ID_VALUE,
    TOOL_CALL_ACTOR_KEY,
    AgentRunRecord,
    VirtualCoworkerAgent,
)
from .checkpoints.check_occurrences import get_event_occurrences
from .checkpoints.models import (
    ActionDispatch,
    ActionDispatchStatus,
    Checkpoint,
    EventOccurrence,
    PeriodicCheckpoint,
)
from .completions import PendingCompletion
from .config.models import CoordinatorConfig
from .deliveries import (
    EVENT_ID_KEY,
    VERB_DISPATCH_KEY,
    VerbError,
    build_wake_directive,
    chat_post_landed,
    compile_verb,
    derive_deliveries,
    landed_write_text,
    wake_context_items,
    write_landed,
)
from .events.models import (
    CallMCPToolAction,
    EventAction,
    EventDefinition,
    InvokeAgentAction,
    OrEventTrigger,
    PhysicalTimeElapsedEventTrigger,
)
from .state.store import (
    CoordinatorStore,
)
from .timeline import TimelineEvent, truncate_error, wall_now
from .tool_audience import SCRIPTED_HARNESSES, validate_target_harness
from .utils import (
    get_agents_cwd,
    get_mcp_gateway_url,
    result_text,
    summarize_tool_result,
    utc_now,
    validate_mcp_gateway_url,
    write_json,
    write_text_atomic,
)

# coworker_bench.task.run_bundle.RUN_END_PATH reads this file out of the snapshot.
RUN_END_FILENAME = "run_end.json"
# How the agent's run ended, as its runner reports it. `unreported` is a finalize that said nothing (Harbor's
# collect hook, or an agent that is not ours): not a crash, and it does not void the run. `outage` is the
# model provider failing, which is not the agent's doing; `error` is the model failing, which is.
AgentEnd = Literal["stopped", "step_cap", "timeout", "outage", "error", "crash", "unreported"]
RunEndReason = Literal[
    "sign_off", "day_end", "stopped", "step_cap", "timeout", "outage", "error", "crash", "unreported"
]


UNSTATED_HARNESS = "unstated"


def gold_world_record(target_harnesses: set[str]) -> dict[str, JsonValue]:
    """The run end's account of a gold-world run: the harnesses the target's calls came from, and whether
    any is not scripted. A run with no target call counts as unscripted."""
    seen = sorted(target_harnesses)
    return {
        "target_harnesses": list(seen),
        "unscripted_target": not seen or any(h not in SCRIPTED_HARNESSES for h in seen),
    }


def run_end_reason(
    *, signed_off: bool, past_horizon: bool, ended: AgentEnd, recorded: RunEndReason | None
) -> RunEndReason:
    """Which account of the run's end stands: a sign-off, then the end of the day, then the runner's account.

    A runner's account beats silence, so a second finalize with no body does not overwrite it."""
    if signed_off:
        return "sign_off"
    if past_horizon:
        return "day_end"
    if ended == "unreported" and recorded is not None:
        return recorded
    return ended


# A due invocation of a coworker that is already running is requeued this many simulated seconds later, up to a cap.
_INVOCATION_REQUEUE_DELAY_SECONDS = 1.0
_MAX_INVOCATION_REQUEUES = 20
# A turn that fails before answering anything is run again, up to this many attempts in all.
_MAX_TURN_ATTEMPTS = 2
# If both attempts fail, the coworker gets one more wake this many simulated seconds later, after a real
# pause so a provider outage can pass. If that fails too, the turn is lost and run health voids the run.
_RETRY_BACKOFF_SECONDS = 120.0
_RETRY_BACKOFF_WALL_SECONDS = 30.0
# The coordinator kills a coworker's process only when it overruns the turn timeout by this much (lifecycle.py).
_KILL_GRACE_SECONDS = float(lifecycle.KILL_GRACE_SECONDS)
# A turn and its retry share one timeout so the turn ends inside the agent's tool-call budget; a retry left
# less time than this cannot finish a model call and is not started.
_MIN_RETRY_SECONDS = 60
_MAX_CHARGED_TURNS = 64
# Bounds hops through scheduled time so a misconfigured world cannot spin forever.
_MAX_HOPS = 500
# Nested settling is a no-op within a call chain.
_settling: ContextVar[bool] = ContextVar("coordinator_settling", default=False)


class _TurnDebt:
    def __init__(self, limit: int) -> None:
        self._paid: OrderedDict[str, float] = OrderedDict()
        self._limit = limit

    def __len__(self) -> int:
        return len(self._paid)

    def clear(self) -> None:
        self._paid.clear()

    def unpaid(self, turn_id: str, owed: float) -> float:
        return max(owed - self._paid.get(turn_id, 0.0), 0.0)

    def credit(self, turn_id: str, paid: float) -> None:
        self._paid[turn_id] = self._paid.get(turn_id, 0.0) + paid
        self._paid.move_to_end(turn_id)
        while len(self._paid) > self._limit:
            self._paid.popitem(last=False)


def is_usable_cost(value: object) -> bool:
    """Whether a reported cost is finite, non-negative and not boolean."""
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value >= 0


def _reported_turns(reported: dict[str, JsonValue] | None) -> int:
    value = (reported or {}).get("turns")
    if isinstance(value, bool):
        return 1
    if isinstance(value, int):
        return value if value >= 0 else 1
    if not isinstance(value, float) or not math.isfinite(value) or value < 0:
        return 1
    if not value.is_integer():
        return 1
    return int(value)


# Comm reads are recorded near-verbatim because their results are the world state a participant saw and
# replay reconstructs from them. Other results keep the tight default cap.
_COMM_READ_TOOLS_RE = re.compile(
    r"mail_server_(read_mail|list_mails|search_mail)$"
    r"|chat_server_(get_channel_history|get_thread_replies)$"
)
_COMM_READ_TEXT_CAP = 20_000


class CoworkerTurnFailed(RuntimeError):
    """A coworker turn ended in failure. `took_inbox` says whether it wrote anything first."""

    def __init__(self, message: str, *, took_inbox: bool) -> None:
        super().__init__(message)
        self.took_inbox = took_inbox


class Coordinator:
    def __init__(
        self,
        *,
        root: Path | None = None,
    ) -> None:
        self.store = CoordinatorStore(root=root)
        self._mcp_proxy: FastMCP
        self._mcp_gateway_url = get_mcp_gateway_url()
        self._world_faults: list[str] = []  # see record_world_fault
        self._gold_world = False  # see mark_gold_world
        self._target_harnesses: set[str] = set()  # see note_target_harness
        self._cron_tasks: set[asyncio.Task[None]] = set()
        self._started = False
        self._charged_turns = _TurnDebt(_MAX_CHARGED_TURNS)
        # One target call moves the clock at a time: a call the agent gave up on keeps running, and its next call
        # would otherwise advance the same clock alongside it.
        self._clock_gate = asyncio.Lock()
        self._turn_events: dict[str, str] = {}
        # Lets the turn's cancel handler tell "cancelled before the process started" from "while it ran".
        self._spawned_runs: set[str] = set()
        # Work in flight (tool calls, coworker turns, cron ticks); the final snapshot waits for zero.
        self._in_flight = 0
        self._quiet = asyncio.Event()
        self._quiet.set()
        # Set once the run end is written; see `closed`.
        self._closed = False

    async def start(
        self,
        *,
        mcp_proxy: FastMCP,
        config: CoordinatorConfig | None = None,
    ) -> None:
        if config is not None and self._started:
            # A second config would re-seed the clock and rewind a world the agent is working in.
            raise RuntimeError("the coordinator is already running; it cannot take a new config")
        self._mcp_proxy = mcp_proxy
        if config is not None:
            self.store.config.write(config)
        if self._started:
            return
        config = self.store.config.read()
        # The tool-audience table keys the clock verbs off the harness, so an unknown one must fail here.
        validate_target_harness(config.target_harness)
        # Before the enabled check, so the clock mode is seeded at startup either way.
        if config.clock is not None:
            self.store.clock.configure(
                config.clock.mode,
                config.clock.start_time,
                config.clock.end_time,
                config.clock.time_zone,
            )
            # physical_time_elapsed must measure from the declared virtual start, not the wall time at construction.
            self.store.observations.physical_time.reset_to_clock()
            logger.info(
                "Environment Coordinator configured clock "
                + f"mode={config.clock.mode} start_time={config.clock.start_time!r} "
                + f"trajectory_started_at={self.store.observations.physical_time.read().trajectory_started_at}"
            )
        if not config.enabled:
            logger.debug("Environment Coordinator disabled")
            return

        self.store.agent_configs.validate_configs(config.agents.values())
        if config.agents:
            # Every wake spawns the agents runner; fail here rather than let dispatches fail silently
            # and pass for a premature day_complete.
            try:
                get_agents_cwd()
            except RuntimeError as e:
                raise RuntimeError(
                    f"VCAs are configured ({sorted(config.agents)}) but the agents runner is "
                    f"not present in the image: {e}."
                ) from e
        await validate_mcp_gateway_url(self._mcp_gateway_url)
        # The coordinator can be restarted, so reset per-run state.
        self._charged_turns.clear()
        self._clock_gate = asyncio.Lock()
        self._started = True
        self._timeline("run_started")
        for checkpoint in config.checkpoints:
            if checkpoint.type == "periodic":
                task = asyncio.create_task(self._cron_loop(checkpoint))
                self._cron_tasks.add(task)
                task.add_done_callback(self._cron_tasks.discard)
                break
        logger.info("Environment Coordinator started config=" + config.model_dump_log_json())

    async def stop(self) -> None:
        for task in self._cron_tasks:
            task.cancel()
        for task in list(self._cron_tasks):
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._cron_tasks.clear()
        await self.finish_actions()
        self._started = False

    @asynccontextmanager
    async def working(self) -> AsyncIterator[None]:
        """Hold the world open while a piece of work runs; see `quiesce`."""
        self._in_flight += 1
        self._quiet.clear()
        try:
            yield
        finally:
            self._in_flight -= 1
            if self._in_flight == 0:
                self._quiet.set()

    async def quiesce(self, timeout: float) -> bool:
        """Wait until no tool call, coworker turn or cron tick is in flight; False if `timeout` passed first.

        Bounded, because a call can be stuck for good: a code run that calls finalize itself is
        waiting on the very snapshot that waits on it.
        """

        async def until_quiet() -> None:
            # The event only says the count touched zero. New work can start before this task
            # resumes, so check the count again after every wake-up.
            while self._in_flight:
                await self._quiet.wait()

        try:
            await asyncio.wait_for(until_quiet(), timeout=timeout)
        except TimeoutError:
            logger.error(
                f"Environment Coordinator: {self._in_flight} piece(s) of work still in flight "
                f"after {timeout:.0f}s; the final snapshot is taken anyway"
            )
            # The archive may hold a half-done write; run health reads the fault from the run end.
            self.record_world_fault(
                f"the final snapshot was taken with {self._in_flight} piece(s) of work still in "
                f"flight after {timeout:.0f}s",
                seconds=timeout,
            )
            return False
        return True

    async def finish_actions(self) -> None:
        """Run the pending event scan before the final snapshot."""
        if not self._started:
            return
        config = self.store.config.read()
        if not config.enabled:
            return
        for checkpoint in config.checkpoints:
            if checkpoint.type == "periodic":
                await self._check_for_event_occurrences(checkpoint, config.events)
                break

    # The outcome ledger (timeline.py): the helper and the store swallow their own errors so telemetry cannot fail a run.
    def _timeline(self, kind: str, **fields) -> None:
        try:
            written = self.store.observations.timeline.append(
                TimelineEvent(
                    kind=kind,
                    sim_time=self.store.clock.now().isoformat(),
                    wall_time=wall_now(),
                    **fields,
                )
            )
        except Exception as e:  # noqa: BLE001 — a bad field must not break the caller
            logger.warning(f"timeline: could not build {kind}: {e!r}")
            written = False
        if not written and kind == "wake_outcome":
            # Run health counts lost turns from these lines alone, so an unwritten one is carried as a fault.
            # record_world_fault writes a `world_fault` line, never a `wake_outcome`, so this cannot loop.
            self.record_world_fault(
                f"the timeline could not record a coworker turn's outcome "
                f"({fields.get('outcome')}, {fields.get('label') or fields.get('actor_id')})"
            )

    def _advance_clock(self, seconds: float, reason: str, *, call_id: str | None = None) -> None:
        """The one place simulated time moves, so every jump appears in the ledger."""
        if self._closed:
            return  # the clock stays where the agent left it
        before = self.store.clock.now()
        self.store.clock.advance(seconds)
        after = self.store.clock.now()
        self._timeline(
            "clock_advance",
            from_time=before.isoformat(),
            to_time=after.isoformat(),
            # `advance` clamps to the end-of-day horizon, so requested and actual differ on the last hop.
            seconds=(after - before).total_seconds(),
            requested_seconds=seconds,
            reason=reason,
            call_id=call_id,
        )

    async def record_tool_call(
        self,
        *,
        tool_name: str,
        arguments: dict[str, JsonValue],
        actor_id: str,
        result: ToolResult | None = None,
        error: str | None = None,
        call_id: str | None = None,
        event_id: str | None = None,
    ) -> None:
        """Record one call; `event_id` is the event it is made for, else that of the actor's running turn."""
        if not self._started:
            return
        config = self.store.config.read()
        if not config.enabled:
            return

        # A call after the agent's day ends must not set the world moving, now or at a later scan of the
        # whole ledger, so it is stamped here and trigger matching skips it.
        day_over = actor_id == TARGET_AGENT_ACTOR_ID_VALUE and self.day_over()
        observation = self.store.observations.tool_calls.record(
            call_id=call_id or str(uuid4()),
            actor_id=actor_id,
            tool_name=tool_name,
            arguments=arguments,
            result_summary=summarize_tool_result(
                result,
                text_cap=_COMM_READ_TEXT_CAP
                if _COMM_READ_TOOLS_RE.search(tool_name or "") or tool_name in MAIL_DELIVERY_TOOLS
                else 500,
                tool_name=tool_name or "",
            )
            if result is not None
            else None,
            error=error,
            sim_time=self.store.clock.now().isoformat(),
            event_id=event_id or self._turn_events.get(actor_id),
            day_over=day_over,
        )
        result_text = (observation.result_summary or {}).get("text")
        if result_text is not None:
            result_text = str(result_text)[:1_000]
        logger.info(
            "Environment Coordinator recorded MCP call "
            + f"sequence={observation.sequence} actor={actor_id} tool={tool_name} "
            + f"error={error!r} result_text={result_text!r}"
        )
        try:
            self._process_deliveries(config, observation)
        except Exception as e:  # must never break a tool call
            logger.error(f"Environment Coordinator delivery processing failed: {e!r}")
        if day_over:
            return  # it cannot match a trigger, so there is nothing to check
        for checkpoint in config.checkpoints:
            if checkpoint.type == "tool_call":
                await self._check_for_event_occurrences(checkpoint, config.events)
                break

    def _process_deliveries(self, config: CoordinatorConfig, observation) -> None:
        """Append delivery records for every comm write, and schedule wakes for the target's deliveries (see deliveries.py).

        Only target-caused deliveries to a configured coworker wake it, through the pending-completions
        machinery events use. Inert when config.deliveries is absent."""
        cfg = config.deliveries
        if cfg is None:
            return
        if getattr(observation, "error", None):
            return  # a failed call delivered nothing
        if observation.tool_name in MAIL_DELIVERY_TOOLS and not write_landed(observation.model_dump(mode="json")):
            # The mail app reports most failures as result text, not an error; only a stored mail id proves delivery.
            return
        records = derive_deliveries(
            cfg,
            tool_name=observation.tool_name,
            arguments=observation.arguments,
            actor_id=observation.actor_id,
            sequence=observation.sequence,
            timestamp=str(observation.timestamp),
            sim_time=self.store.clock.now().isoformat(),
        )
        if not records:
            return
        # The ceiling is per coworker.
        scheduled_so_far = self.store.observations.deliveries.scheduled_counts()
        # actor -> sim-time its pending wake fires; a coalesced rider inherits it as its due_at.
        pending_wake_actors: dict[str, str] = {}
        pending_wake_ids: dict[str, int] = {}
        for c in self.store.completions.read().pending:
            if c.label.startswith("delivery-wake:") and isinstance(c.action, InvokeAgentAction):
                prior = pending_wake_actors.get(c.action.actor_id)
                # Compare as instants: strings only order while every writer uses the same offset format.
                if prior is None or datetime.fromisoformat(c.fire_at) < datetime.fromisoformat(prior):
                    pending_wake_actors[c.action.actor_id] = c.fire_at
                    pending_wake_ids[c.action.actor_id] = c.id
        for record in records:
            should_wake = (
                observation.actor_id == TARGET_AGENT_ACTOR_ID_VALUE
                and record.recipient_actor_id in config.agents
                # An opted-out delivery is still appended below as context. Space-scoped, so one call can
                # wake one member of a list and not another.
                and cfg.wakes_on(record.recipient_actor_id, record.space_id)
            )
            if should_wake and record.recipient_actor_id in pending_wake_actors:
                # A wake is already pending, so this delivery rides along (the payload is assembled at fire
                # time). The wake must fire no later than this delivery's own wake_at, since an away window
                # can end before a longer pending delay, so a sooner time pulls it forward.
                actor = record.recipient_actor_id
                own = cfg.wake_at(actor, self.store.clock.now())
                if own < datetime.fromisoformat(pending_wake_actors[actor]):
                    old, new = pending_wake_actors[actor], own.isoformat()
                    if self.store.completions.move_earlier(pending_wake_ids[actor], new):
                        self.store.observations.deliveries.retime(actor, old, new)
                        pending_wake_actors[actor] = new
                record.woke = True
                record.due_at = pending_wake_actors[actor]
            elif should_wake and scheduled_so_far[record.recipient_actor_id] >= cfg.max_reactive_wakes:
                record.ceiling_exceeded = True
                logger.error(
                    "Environment Coordinator delivery-wake CEILING exceeded "
                    + f"(max_reactive_wakes={cfg.max_reactive_wakes} per coworker): NOT waking "
                    + f"{record.recipient_actor_id} for call seq={observation.sequence}. "
                    + "The coworker is going deaf by limit — raise the ceiling or fix the task."
                )
                # Run health reads this to warn that the coworker stopped answering.
                self._timeline(
                    "wake_outcome",
                    outcome="ceiling_exceeded",
                    actor_id=record.recipient_actor_id,
                    event_id=f"delivery:{observation.sequence}",
                )
            elif should_wake:
                record.woke = True
                record.scheduled = True
                scheduled_so_far[record.recipient_actor_id] += 1
                fire_at = cfg.wake_at(record.recipient_actor_id, self.store.clock.now()).isoformat()
                pending_wake_actors[record.recipient_actor_id] = fire_at
                record.due_at = fire_at
                completion = self.store.completions.add(
                    label=f"delivery-wake:{record.recipient_actor_id}",
                    fire_at=fire_at,
                    action=InvokeAgentAction(
                        action_id=f"delivery_{observation.sequence}_{record.recipient_actor_id}",
                        actor_id=record.recipient_actor_id,
                        timeout_seconds=cfg.timeout_for(record.recipient_actor_id),
                    ),
                    event_id=f"delivery:{observation.sequence}",
                )
                self._timeline(
                    "completion_scheduled",
                    completion_id=completion.id,
                    label=completion.label,
                    fire_at=fire_at,
                    actor_id=record.recipient_actor_id,
                    event_id=completion.event_id,
                    reason="delivery_wake",
                )
                logger.info(
                    "Environment Coordinator scheduled delivery wake "
                    + f"actor={record.recipient_actor_id} via={record.via} "
                    + f"space={record.space_id} fire_at={fire_at} "
                    + f"source_seq={observation.sequence}"
                )
            self.store.observations.deliveries.append(record)

    def _cursor_path(self, actor_id: str) -> "Path":
        # Holds delivery_cursor.json and wake_context.json outside agent_filesystems/<id>, which is the actor's
        # visible /home. state.json stays in the home: it is the coworker's own notes.
        d = self.store.root / "agent_meta" / actor_id
        d.mkdir(parents=True, exist_ok=True)
        return d / "delivery_cursor.json"

    def _assemble_wake_payload(self, cfg, actor_id: str, waking_for_mail: bool = True) -> tuple[str | None, int | None]:
        """Fire-time payload since this coworker's cursor, and the cursor that marks it read.

        The cursor does not move here: the caller moves it with `_move_cursor` once the payload is taken, so a
        failed turn is offered the same mail again. Both are None when nothing directed arrived; ambient
        posts keep accumulating until a real wake. Called with the per-actor lock held."""
        cursor_p = self._cursor_path(actor_id)
        cursor = 0
        if cursor_p.exists():
            try:
                cursor = int(json.loads(cursor_p.read_text()).get("cursor", 0))
            except Exception:
                cursor = 0

        directed = [
            d
            for d in self.store.observations.deliveries.read()
            if d.recipient_actor_id == actor_id and d.source_call_sequence > cursor
        ]
        calls = self.store.observations.tool_calls.read()
        # Mail held by an away window is read when its wake comes due, not by a turn that starts inside the
        # window for another reason. Nothing from the first held item on is offered, and the cursor stops before it.
        now = self.store.clock.now()
        unnoticed = [d.source_call_sequence for d in directed if d.due_at and datetime.fromisoformat(d.due_at) > now]
        if unnoticed and any(start <= now < end for start, end in cfg.away_windows.get(actor_id, [])):
            ceiling = min(unnoticed)
            directed = [d for d in directed if d.source_call_sequence < ceiling]
            calls = [c for c in calls if c.sequence < ceiling]
            unnoticed = []
        # A turn the coworker takes for another reason (its own move) is shown mail that has landed
        # but whose wake is still due, beside its line. That mail stays unread: the turn is told to send
        # its line and stop, so the wake due for the mail is what answers it.
        read_up_to = min(unnoticed) - 1 if unnoticed and not waking_for_mail else None
        if not directed:
            self._write_wake_context(actor_id, [])
            return None, None

        calls_by_seq = {c.sequence: c.model_dump(mode="json") for c in calls}
        directed_seqs = {d.source_call_sequence for d in directed}
        member_channels = {
            s.id for s in cfg.spaces if s.app == "chat" and s.kind == "channel" and actor_id in s.members
        }
        ambient = []
        for c in calls:
            if (
                c.sequence > cursor
                and c.sequence not in directed_seqs
                and c.tool_name in CHAT_POST_TOOLS
                and c.actor_id != actor_id
                # A rejected post never reached the channel (the directed path gets this from `resolved_recipients`).
                and chat_post_landed(calls_by_seq.get(c.sequence))
            ):
                request = (c.arguments or {}).get("request")
                if not isinstance(request, dict):
                    # A non-empty string is truthy, so `or {}` would let it through and `.get()` would raise,
                    # killing the directed items with it. Degrade instead.
                    continue
                channel_id = request.get("channel_id")
                if channel_id in member_channels:
                    ambient.append(
                        {
                            "sequence": c.sequence,
                            "channel_id": channel_id,
                            "sender_actor_id": c.actor_id,
                            "message": request.get("message") or "",
                        }
                    )

        directive = build_wake_directive(cfg, actor_id, directed, calls_by_seq, ambient)
        if directive is None or not calls:
            return None, None
        # The verbs of the coming turn bind against this context.
        self._write_wake_context(actor_id, wake_context_items(directed, calls_by_seq))
        return directive, calls[-1].sequence if read_up_to is None else read_up_to

    def _move_cursor(self, actor_id: str, cursor: int) -> None:
        """Mark everything up to `cursor` as read by `actor_id`."""
        cursor_p = self._cursor_path(actor_id)
        write_text_atomic(cursor_p, json.dumps({"cursor": cursor}))

    def _wake_context_path(self, actor_id: str) -> "Path":
        return self._cursor_path(actor_id).parent / "wake_context.json"

    def _read_wake_context(self, actor_id: str) -> dict:
        try:
            return json.loads(self._wake_context_path(actor_id).read_text())
        except (OSError, ValueError):
            return {}

    def _write_wake_context(self, actor_id: str, items: list[dict]) -> None:
        """What the coworker's verbs bind against: this turn's `items` plus every mail item so far."""
        mail = self._read_wake_context(actor_id).get("mail", [])
        known = {m.get("reply_to_mail_id") for m in mail}
        mail += [
            i
            for i in items
            if i.get("app") == "mail" and i.get("reply_to_mail_id") and i["reply_to_mail_id"] not in known
        ]
        write_text_atomic(self._wake_context_path(actor_id), json.dumps({"items": items, "mail": mail}))

    async def execute_verb(self, actor_id: str, verb: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """Execute a facade verb for a coworker: bind it from its wake context, dispatch the real comm write
        through the gateway as that actor (so stamps, recording and delivery derivation run), and return what
        the coworker sees. A VerbError becomes a plain message to it."""
        config = self.store.config.read()
        cfg = config.deliveries
        if cfg is None or not cfg.verb_facade or actor_id not in config.agents:
            raise VerbError("verbs are not available to this caller.")
        context = self._read_wake_context(actor_id)
        compiled = compile_verb(
            cfg, actor_id, context.get("items", []), verb, dict(arguments), earlier_mail=context.get("mail", [])
        )
        if compiled is None:  # do_nothing: recorded, no world effect
            return {"status": "noted", "detail": "No action taken; your decision was recorded."}
        calls_before = self.store.observations.tool_calls.read()
        last_sequence = calls_before[-1].sequence if calls_before else 0
        try:
            result = await self._dispatch_compiled_verb(actor_id, compiled)
            text = (summarize_tool_result(result, tool_name=compiled["tool"]) or {}).get("text")
        except Exception as e:
            # The raise may sit on top of a committed write; landed_write_text says which.
            text = landed_write_text(
                [c.model_dump(mode="json") for c in self.store.observations.tool_calls.read()],
                actor_id,
                compiled["tool"],
                last_sequence,
            )
            if text is None:
                raise
            logger.warning(
                f"verb {verb} for {actor_id}: {compiled['tool']} landed but its "
                f"result was lost to {e!r}; reporting the recorded outcome"
            )
        return {"status": "sent", "via_tool": compiled["tool"], "result": text}

    async def _dispatch_compiled_verb(self, actor_id: str, compiled: dict) -> CallToolResult:
        for attempt in (1, 2):
            try:
                async with FastMCPClient(self._mcp_proxy) as client:
                    return await client.call_tool(
                        compiled["tool"],
                        compiled["arguments"],
                        # The dispatch marker tells the middleware this is the facade's own call; without it
                        # the verbs-only rejection would block it.
                        meta={TOOL_CALL_ACTOR_KEY: actor_id, VERB_DISPATCH_KEY: True},
                    )
            except Exception as e:
                # "Unknown tool" from the in-memory proxy under load means the call never reached the app, so
                # one retry cannot double-send. Anything else propagates to the caller, which checks the ledger.
                if attempt == 1 and "Unknown tool" in str(e):
                    logger.warning(
                        f"verb dispatch for {actor_id}: transient resolution "
                        f"failure on {compiled['tool']}; retrying once"
                    )
                    await asyncio.sleep(0.5)
                    continue
                raise

    async def _fire_due_completions(self, label_prefix: str = "") -> list[str]:
        # Claim all due completions in one write (PendingCompletionsStore.pop_due), then dispatch them grouped
        # by lane: invocations of the same coworker run one after another, everything else concurrently.
        # Two invocations of one coworker due at the same instant share its per-actor lock, so run
        # concurrently one would skip and be requeued to a later wait or lost. Requeue-on-skip remains a
        # backstop for the cross-window case (the cron loop holding the lock). Per-actor order is preserved.
        due = self.store.completions.pop_due(self.store.clock.now(), label_prefix)
        if not due:
            return []
        # Record the claim before dispatch: pop_due deletes what it claims, so without this a completion that
        # fired into a no-op would look like one that was never queued.
        for completion in due:
            action = completion.action
            self._timeline(
                "completion_due",
                completion_id=completion.id,
                label=completion.label,
                fire_at=completion.fire_at,
                event_id=completion.event_id,
                requeue_count=completion.requeue_count,
                actor_id=action.actor_id if isinstance(action, InvokeAgentAction) else None,
                reason=(
                    "invoke_agent"
                    if isinstance(action, InvokeAgentAction)
                    else "call_tool"
                    if isinstance(action, CallMCPToolAction)
                    else "unknown_action"
                ),
            )
        groups: dict[object, list[PendingCompletion]] = {}
        for i, completion in enumerate(due):
            action = completion.action
            # One serial lane per coworker; every other completion gets its own lane.
            key = ("actor", action.actor_id) if isinstance(action, InvokeAgentAction) else ("solo", i)
            groups.setdefault(key, []).append(completion)

        finished: set[int] = set()

        async def _run_group(completions: list[PendingCompletion]) -> None:
            for completion in completions:
                try:
                    await self._dispatch_completion(completion)
                except Exception as e:  # noqa: BLE001 — the rest of the lane still runs
                    # One that escapes _dispatch_completion's own records is a world fault. Record it and its
                    # lost turn, then continue: pop_due already took the later completions off the queue.
                    self._record_failed_dispatch(completion, e)
                finished.add(completion.id)

        try:
            await asyncio.gather(*(_run_group(cs) for cs in groups.values()), return_exceptions=True)
        except asyncio.CancelledError:
            # pop_due already took these off the queue; record the unfinished ones as lost dispatches for run health.
            for completion in due:
                if completion.id not in finished:
                    self._record_cancelled_dispatch(completion)
            raise
        return [c.label for c in due]

    def _record_failed_dispatch(self, completion: PendingCompletion, error: Exception) -> None:
        """Record a claimed completion whose dispatch raised past its own records."""
        action = completion.action
        logger.error(
            "Environment Coordinator completion dispatch raised "
            + f"label={completion.label} id={completion.id}: {error!r}"
        )
        self.record_world_fault(f"completion {completion.label} could not be dispatched: {error!r}")
        self._timeline(
            "wake_outcome",
            outcome="dispatch_error",
            completion_id=completion.id,
            label=completion.label,
            event_id=completion.event_id,
            actor_id=action.actor_id if isinstance(action, InvokeAgentAction) else None,
            error=truncate_error(error),
        )
        self._record_delayed_dispatch(completion, "failed", error=repr(error))

    def _record_cancelled_dispatch(self, completion: PendingCompletion) -> None:
        """Record a claimed completion whose dispatch was cancelled before it finished."""
        action = completion.action
        error = "cancelled before it finished"
        logger.error(
            "Environment Coordinator completion dispatch cancelled " + f"label={completion.label} id={completion.id}"
        )
        self._timeline(
            "wake_outcome",
            outcome="dispatch_error",
            completion_id=completion.id,
            label=completion.label,
            event_id=completion.event_id,
            actor_id=action.actor_id if isinstance(action, InvokeAgentAction) else None,
            error=error,
        )
        self._record_delayed_dispatch(completion, "failed", error=error)

    async def _dispatch_completion(self, completion: PendingCompletion) -> None:
        action = completion.action
        if self._closed and isinstance(action, InvokeAgentAction):
            self._record_turn_not_started(completion)
            return
        if completion.backoff_retry and completion.requeue_count == 0 and _RETRY_BACKOFF_WALL_SECONDS > 0:
            # Last try of a turn that failed twice: let a provider outage pass. Once only, since a requeue keeps
            # `backoff_retry` but has already paused.
            await asyncio.sleep(_RETRY_BACKOFF_WALL_SECONDS)
            if self._closed and isinstance(action, InvokeAgentAction):
                self._record_turn_not_started(completion)
                return
        settled = False  # reached an outcome: not skipped, not cancelled
        try:
            if isinstance(action, CallMCPToolAction):
                output = await self._run_direct_tool_action(completion.event_id, action)
                self._record_delayed_dispatch(completion, "completed", output=output)
            elif isinstance(action, InvokeAgentAction):
                status, meta = await self._run_agent_action(
                    completion.event_id or "", action, completion_id=completion.id
                )
                if status == "skipped":
                    # Another invocation of the same coworker won the lock. Requeue rather than drop the turn;
                    # the occurrence's dispatch stays `scheduled` until the retry settles it.
                    self._requeue_skipped_invocation(completion)
                else:
                    settled = True
                    self._record_delayed_dispatch(completion, status, output=meta)
            else:
                logger.error(
                    "Environment Coordinator completion has no action " + f"label={completion.label} id={completion.id}"
                )
        except Exception as e:
            if (
                isinstance(action, InvokeAgentAction)
                and self._schedule_backoff_retry(
                    e,
                    action,
                    label=completion.label,
                    event_id=completion.event_id,
                    completion_id=completion.id,
                    already_retried=completion.backoff_retry,
                )
                is not None
            ):
                return  # the occurrence's dispatch stays `scheduled` until the last try settles it
            logger.error("Environment Coordinator completion dispatch failed " + f"label={completion.label}: {e!r}")
            # A launch failure must be observable beyond a log line, or it passes for a premature day_complete.
            # The day continues; the recorder is guarded so it cannot re-break dispatch.
            self._timeline(
                "wake_outcome",
                outcome="dispatch_error",
                completion_id=completion.id,
                label=completion.label,
                event_id=completion.event_id,
                actor_id=action.actor_id if isinstance(action, InvokeAgentAction) else None,
                error=truncate_error(e),
            )
            self._record_delayed_dispatch(completion, "failed", error=repr(e))
            if isinstance(action, InvokeAgentAction):
                try:
                    await self.record_tool_call(
                        tool_name="vca_dispatch_failed",
                        arguments={"actor_id": action.actor_id, "label": completion.label},
                        actor_id=COORDINATOR_ACTOR_ID_VALUE,
                        error=repr(e),
                    )
                except Exception:
                    logger.error("Environment Coordinator could not record vca_dispatch_failed")
            settled = True
        if completion.backoff_retry and settled:
            # Run health counts the turn lost until this is written; `completion_due` is written at the claim,
            # before the pause and the turn.
            self._timeline(
                "wake_outcome",
                outcome="retry_settled",
                completion_id=completion.id,
                label=completion.label,
                event_id=completion.event_id,
                actor_id=action.actor_id if isinstance(action, InvokeAgentAction) else None,
            )

    def _record_turn_not_started(self, completion: PendingCompletion) -> None:
        """Record a due coworker turn that did not start because the run had ended.

        Running turns finish and the snapshot waits for them; unstarted ones do not, so at most one turn
        per coworker is left, which QUIESCE_TIMEOUT_SECONDS covers."""
        action = completion.action
        logger.info(
            "Environment Coordinator did not start a coworker turn: the run has ended "
            + f"label={completion.label} id={completion.id}"
        )
        self._timeline(
            "wake_outcome",
            outcome=lifecycle.RUN_ENDED,
            completion_id=completion.id,
            label=completion.label,
            event_id=completion.event_id,
            actor_id=action.actor_id if isinstance(action, InvokeAgentAction) else None,
        )
        self._record_delayed_dispatch(completion, "skipped", output={"reason": lifecycle.RUN_ENDED})

    def _record_delayed_dispatch(
        self,
        completion: PendingCompletion,
        status: ActionDispatchStatus,
        *,
        output: dict[str, JsonValue] | None = None,
        error: str | None = None,
    ) -> None:
        """Write a delayed action's final state into its occurrence; a no-op for a completion with no event.

        Guarded so a ledger write cannot re-break a dispatch that already ran."""
        if completion.event_id is None or completion.action is None:
            return
        try:
            self.store.event_occurrences.record_dispatch_outcome(
                completion.event_id,
                completion.action.action_id,
                status,
                completed_at=utc_now(),
                output=output,
                error=error,
            )
        except Exception as e:
            logger.error(
                "Environment Coordinator could not record delayed dispatch outcome "
                + f"event={completion.event_id} action={completion.action.action_id}: {e!r}"
            )

    def _requeue_skipped_invocation(self, completion: PendingCompletion) -> None:
        """Re-add a skipped invocation a small sim-delay later, so it fires once the coworker's lock frees; bounded."""
        actor_id = completion.action.actor_id if isinstance(completion.action, InvokeAgentAction) else None
        if completion.requeue_count >= _MAX_INVOCATION_REQUEUES:
            # A dropped turn leaves the world quiet where a colleague should have answered.
            self._timeline(
                "wake_outcome",
                outcome="dropped_requeue_exhausted",
                completion_id=completion.id,
                label=completion.label,
                event_id=completion.event_id,
                actor_id=actor_id,
                requeue_count=completion.requeue_count,
            )
            logger.error(
                "Environment Coordinator DROPPING VCA invocation after "
                + f"{completion.requeue_count} requeues (actor stayed busy) "
                + f"label={completion.label} event={completion.event_id}"
            )
            self._record_delayed_dispatch(
                completion,
                "failed",
                error=f"dropped after {completion.requeue_count} requeues: actor stayed busy",
            )
            return
        fire_at = (self.store.clock.now() + timedelta(seconds=_INVOCATION_REQUEUE_DELAY_SECONDS)).isoformat()
        requeued = self.store.completions.add(
            label=completion.label,
            fire_at=fire_at,
            action=completion.action,
            event_id=completion.event_id,
            requeue_count=completion.requeue_count + 1,
            backoff_retry=completion.backoff_retry,
        )
        # Every completion_due must have a matching completion_scheduled, or the ledger reconciliation
        # sees an orphan; the requeue is a new completion, so it is scheduled here.
        self._timeline(
            "completion_scheduled",
            completion_id=requeued.id,
            label=requeued.label,
            fire_at=fire_at,
            actor_id=actor_id,
            event_id=completion.event_id,
            requeue_count=requeued.requeue_count,
            reason="requeue",
        )
        self._timeline(
            "wake_outcome",
            outcome="requeued",
            completion_id=completion.id,
            label=completion.label,
            event_id=completion.event_id,
            actor_id=actor_id,
            fire_at=fire_at,
            requeue_count=requeued.requeue_count,
            requeued_as=requeued.id,
        )
        logger.info(
            "Environment Coordinator requeued skipped VCA invocation "
            + f"label={completion.label} event={completion.event_id} "
            + f"attempt={completion.requeue_count + 1} fire_at={fire_at}"
        )

    def _schedule_backoff_retry(
        self,
        error: Exception,
        action: InvokeAgentAction,
        *,
        label: str,
        event_id: str | None,
        completion_id: int | None,
        already_retried: bool,
    ) -> str | None:
        """Give a coworker turn that failed twice one last try later and return its fire_at, or None if none is scheduled.

        Only for a turn that wrote nothing, since rerunning one that acted on its inbox could send the same
        reply twice. A turn that already had its last try fails for good and run health voids the run."""
        if already_retried or not isinstance(error, CoworkerTurnFailed) or error.took_inbox:
            return None
        fire_at = (self.store.clock.now() + timedelta(seconds=_RETRY_BACKOFF_SECONDS)).isoformat()
        retry = self.store.completions.add(
            label=label,
            fire_at=fire_at,
            action=action,
            event_id=event_id,
            backoff_retry=True,
        )
        self._timeline(
            "completion_scheduled",
            completion_id=retry.id,
            label=retry.label,
            fire_at=fire_at,
            actor_id=action.actor_id,
            event_id=event_id,
            reason="backoff_retry",
        )
        # Run health counts this as lost until the retry's completion comes due.
        self._timeline(
            "wake_outcome",
            outcome="retry_after_backoff",
            completion_id=completion_id,
            label=label,
            event_id=event_id,
            actor_id=action.actor_id,
            fire_at=fire_at,
            requeued_as=retry.id,
            error=truncate_error(error),
        )
        logger.warning(
            "Environment Coordinator coworker turn failed twice; one last try "
            + f"actor={action.actor_id} label={label} fire_at={fire_at} error={error!r}"
        )
        if self._closed:
            # The turn failed after the run end, so its last try will never start.
            self._settle_last_tries_at_run_end()
        return fire_at

    def _settle_last_tries_at_run_end(self) -> None:
        """Record each queued last try as not started because the run ended (`run_ended`).

        The clock no longer moves, so a queued last try would never come due and run health would count its
        turn as lost (`retry_never_ran`) and void the run."""
        for completion in self.store.completions.pop_last_tries():
            self._record_turn_not_started(completion)

    def _requeue_busy_event_move(self, event: EventDefinition, action: InvokeAgentAction) -> dict[str, JsonValue]:
        """Queue an event's coworker move again a moment later because the coworker was mid-turn.

        The event path runs the move at once, so a busy coworker would lose it. It joins the completion
        queue as the first requeue; `_dispatch_completion` runs it when the coworker is free and writes the
        final state into the occurrence."""
        fire_at = (self.store.clock.now() + timedelta(seconds=_INVOCATION_REQUEUE_DELAY_SECONDS)).isoformat()
        requeued = self.store.completions.add(
            label=f"{event.event_id}:{action.action_id}",
            fire_at=fire_at,
            action=action,
            event_id=event.event_id,
            requeue_count=1,
        )
        self._timeline(
            "completion_scheduled",
            completion_id=requeued.id,
            label=requeued.label,
            fire_at=fire_at,
            actor_id=action.actor_id,
            event_id=event.event_id,
            requeue_count=1,
            reason="requeue",
        )
        # Answers the `actor_locked` the skipped attempt recorded.
        self._timeline(
            "wake_outcome",
            outcome="requeued",
            label=requeued.label,
            event_id=event.event_id,
            actor_id=action.actor_id,
            fire_at=fire_at,
            requeue_count=1,
            requeued_as=requeued.id,
        )
        logger.info(
            "Environment Coordinator requeued an event's coworker move (coworker busy) "
            + f"event={event.event_id} action={action.action_id} fire_at={fire_at}"
        )
        return {"scheduled_for": fire_at, "requeued": "the coworker was mid-turn"}

    def _schedule_delayed_action(self, event: EventDefinition, action: EventAction) -> dict[str, JsonValue]:
        fire_at = (self.store.clock.now() + timedelta(seconds=action.delay_seconds)).isoformat()
        completion = self.store.completions.add(
            label=f"{event.event_id}:{action.action_id}",
            fire_at=fire_at,
            action=action,
            event_id=event.event_id,
        )
        self._timeline(
            "completion_scheduled",
            completion_id=completion.id,
            label=completion.label,
            fire_at=fire_at,
            event_id=event.event_id,
            actor_id=action.actor_id if isinstance(action, InvokeAgentAction) else None,
            reason="delayed_action",
        )
        return {"scheduled_for": fire_at}

    async def wait(self, seconds: float, *, call_id: str | None = None) -> dict[str, JsonValue]:
        """Advance a live target's virtual clock by `seconds`, settling crossed boundaries."""
        async with self._clock_gate:
            return await self._wait(seconds, call_id=call_id)

    async def _wait(self, seconds: float, *, call_id: str | None) -> dict[str, JsonValue]:
        if self.store.clock.read().mode != "virtual":
            return {"status": "no_virtual_clock"}
        cfg = self.store.config.read().deliveries
        # Baseline first so the payload holds only new deliveries.
        self._baseline_target_cursor(cfg)
        before = self.store.clock.now()
        await self._advance_and_settle(seconds, "wait", call_id=call_id)
        payload = self._payload_for_target(cfg)
        out: dict[str, JsonValue] = {
            "now": self.store.clock.now().isoformat(),
            # The horizon may clamp the request, so report actual movement.
            "advanced_seconds": (self.store.clock.now() - before).total_seconds(),
        }
        horizon = self._clock_horizon()
        if horizon is not None and self.store.clock.now() >= horizon:
            # Same wording as await_next.
            out["status"] = "day_complete"
            out["reason"] = "horizon"
        elif self._closed:
            out["status"] = "day_complete"
            out["reason"] = "run_ended"
        if payload is not None:
            out["payload"] = payload
        return out

    async def advance_time(self, seconds: float) -> dict[str, JsonValue]:
        """Advance a virtual clock for a driver outside the target's own calls, settling crossed boundaries. Raises ValueError on a real clock."""
        async with self._clock_gate:
            before = self.store.clock.now()
            completed, max_hops_reached = await self._advance_and_settle(seconds, "advance_time")
            return {
                "now": self.store.clock.now().isoformat(),
                # The horizon may clamp the request, so report actual movement.
                "advanced_seconds": (self.store.clock.now() - before).total_seconds(),
                "completed": completed,
                "max_hops_reached": max_hops_reached,
            }

    async def _settle(self) -> list[str]:
        """Settle events and completions due at the current instant; nested calls are no-ops."""
        if _settling.get():
            return []
        token = _settling.set(True)
        try:
            config = self.store.config.read()
            # Delivery wakes run first, so a coworker back from an away window reads its held mail before its own move fires.
            completed = await self._fire_due_completions("delivery-wake:")
            if self._started and config.enabled:
                await self._check_for_event_occurrences(PeriodicCheckpoint(), config.events)
            completed += await self._fire_due_completions()
        finally:
            _settling.reset(token)
        return completed

    @staticmethod
    def _clamp(seconds: float, cap: float | None = None) -> float:
        seconds = max(seconds, 0.0)
        return seconds if cap is None else min(seconds, cap)

    def _chargeable(self) -> bool:
        """Whether this call may spend target time; calls after the day or after the agent left must not move the clock."""
        return (
            not self._closed
            and not _settling.get()
            and self.store.clock.read().mode == "virtual"
            and not self.day_over()
        )

    async def charge_reasoning_time(
        self,
        tool_name: str,
        reported: dict[str, JsonValue] | None = None,
        *,
        call_id: str | None = None,
    ) -> None:
        """Charge runner-reported reasoning time once per turn, before dispatch.

        Reports are cumulative, so only the unpaid remainder advances the clock. Reported modes raise when
        their cost is absent."""
        if not self._chargeable():
            return
        try:
            cfg = self.store.config.read().time_model.reasoning
        except Exception as e:
            # Do not block the target on an unreadable policy.
            logger.error(f"Environment Coordinator could not read the time model: {e!r}")
            return

        reported_turn = (reported or {}).get("turn_id")
        turn_id = reported_turn if isinstance(reported_turn, str) and reported_turn else None

        if cfg.mode == "fixed":
            # Fixed mode prices each carried turn, not each report.
            seconds = self._clamp(cfg.seconds, cfg.max_seconds) * _reported_turns(reported)
        else:
            key, divisor = (
                ("latency_seconds", 1.0) if cfg.mode == "real" else ("completion_tokens", cfg.tokens_per_second)
            )
            value = (reported or {}).get(key)
            if not is_usable_cost(value):
                raise ValueError(
                    f"reasoning time is priced from the reported {key!r}, but {tool_name!r} "
                    "arrived without it in its MCP _meta. The agent runner stamps every tool "
                    "call of a turn with what that turn cost; a scripted driver reports 0 "
                    "explicitly. A call whose cost cannot be read must not be priced by a "
                    "guess, and defaulting one would make the mode a lie."
                )
            cap = None if cfg.max_seconds is None else cfg.max_seconds * _reported_turns(reported)
            # A carried report is capped as one aggregate.
            seconds = self._clamp(value / divisor, cap)

        # A cumulative report carries debt across lost responses.
        async with self._clock_gate:
            if turn_id is None:
                await self._advance_and_settle(seconds, f"tool_call:{tool_name}", call_id=call_id)
                return
            owed = self._charged_turns.unpaid(turn_id, seconds)
            if owed <= 0:
                return
            before = self.store.clock.now()
            try:
                await self._advance_and_settle(owed, f"tool_call:{tool_name}", call_id=call_id)
            finally:
                self._charged_turns.credit(turn_id, (self.store.clock.now() - before).total_seconds())

    def note_target_turn_begins(self) -> None:
        """Baseline the target delivery cursor before the call can settle anything."""
        try:
            self._baseline_target_cursor(self.store.config.read().deliveries)
        except Exception as e:  # must never break a tool call
            logger.error(f"Environment Coordinator failed to baseline the cursor: {e!r}")

    async def charge_tool_time(self, tool_name: str, measured_seconds: float, *, call_id: str | None = None) -> None:
        """Charge measured or fixed dispatch time after the tool returns."""
        if not self._chargeable():
            return
        cfg = self.store.config.read().time_model.tools
        seconds = self._clamp(cfg.seconds if cfg.mode == "fixed" else measured_seconds)
        if seconds <= 0:
            return
        async with self._clock_gate:
            await self._advance_and_settle(seconds, f"tool_use:{tool_name}", call_id=call_id)

    def take_inbox(self) -> str | None:
        """Return and consume new target deliveries, unless the target is signed off."""
        if _settling.get() or self.is_signed_off():
            return None
        return self._payload_for_target(self.store.config.read().deliveries)

    def _next_boundary(
        self,
        config: CoordinatorConfig,
        now: datetime,
        *,
        not_after: datetime | None = None,
    ) -> datetime | None:
        """Return the earliest scheduled completion or time-anchored event."""
        next_c_raw = self.store.completions.next_fire_at(now)
        next_c = datetime.fromisoformat(next_c_raw) if next_c_raw else None
        if next_c is not None and next_c.tzinfo is None:
            next_c = next_c.replace(tzinfo=UTC)
        next_e = self._next_event_fire_at(config, now) if (self._started and config.enabled) else None
        candidates = [t for t in (next_c, next_e) if t is not None]
        if not_after is not None:
            candidates = [t for t in candidates if t <= not_after]
        return min(candidates) if candidates else None

    async def _advance_and_settle(
        self, seconds: float, reason: str, *, call_id: str | None = None
    ) -> tuple[list[str], bool]:
        """Advance through `seconds`, settling at each scheduled boundary."""
        self.store.clock.check_advanceable()
        config = self.store.config.read()
        target = self.store.clock.now() + timedelta(seconds=max(seconds, 0.0))
        completed: list[str] = []
        max_hops_reached = True
        for _ in range(_MAX_HOPS):
            if self._closed:
                # The agent left mid-call; stop so nothing comes due after the run end's instant.
                max_hops_reached = False
                break
            completed.extend(await self._settle())
            now = self.store.clock.now()
            if now >= target or self._closed:
                max_hops_reached = False
                break
            boundary = self._next_boundary(config, now, not_after=target)
            stop = boundary if boundary is not None and boundary > now else target
            elapsed = (stop - now).total_seconds()
            if call_id is None:
                self._advance_clock(elapsed, reason)
            else:
                self._advance_clock(elapsed, reason, call_id=call_id)
            if self.store.clock.now() == now:
                max_hops_reached = False
                break  # end-of-day clamp: no further hop is possible
        if max_hops_reached:
            completed.extend(await self._settle())
            max_hops_reached = self.store.clock.now() < target
            if max_hops_reached:
                self._world_fault(reason, call_id=call_id)
        return completed, max_hops_reached

    def _world_fault(self, verb: str, *, call_id: str | None = None) -> None:
        """Record that `verb` hit `_MAX_HOPS`: the world is misconfigured, so the grader voids the run."""
        self.record_world_fault(
            f"hop cap: {verb} crossed {_MAX_HOPS} scheduled boundaries without reaching its end "
            f"(stopped at {self.store.clock.now().isoformat()})",
            reason="hop_cap",
            verb=verb,
            call_id=call_id,
        )

    def _collect_time_trigger_seconds(self, trigger, out: list[float]) -> None:
        """Flatten every physical_time_elapsed `after_seconds` in a trigger tree into candidate instants to advance to."""
        if isinstance(trigger, PhysicalTimeElapsedEventTrigger):
            out.append(float(trigger.after_seconds))
        elif isinstance(trigger, OrEventTrigger):
            for sub in trigger.triggers:
                self._collect_time_trigger_seconds(sub, out)

    def _next_event_fire_at(self, config: CoordinatorConfig, now: datetime) -> datetime | None:
        """Earliest future sim-time a not-yet-occurred, time-anchored event could fire (trajectory start + after_seconds).

        completions.next_fire_at is blind to events, so await_next needs this to reach a scheduled beat."""
        started_raw = self.store.observations.physical_time.read().trajectory_started_at
        started = datetime.fromisoformat(started_raw)
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        occurred = set(self.store.event_occurrences.event_ids())
        best: datetime | None = None
        for event in config.events:
            if not event.enabled or event.event_id in occurred:
                continue
            secs: list[float] = []
            self._collect_time_trigger_seconds(event.trigger, secs)
            for s in secs:
                fire = started + timedelta(seconds=s)
                if fire > now and (best is None or fire < best):
                    best = fire
        return best

    def _signed_off_path(self) -> "Path":
        d = self.store.root / "agent_meta" / TARGET_AGENT_ACTOR_ID_VALUE
        d.mkdir(parents=True, exist_ok=True)
        return d / "signed_off.json"

    def is_signed_off(self) -> bool:
        return self._signed_off_path().exists()

    def day_over(self) -> bool:
        """Whether the target's day has ended: it signed off, or the clock reached the end of the day."""
        if self.is_signed_off():
            return True
        horizon = self._clock_horizon()
        return horizon is not None and self.store.clock.now() >= horizon

    def _baseline_target_cursor(self, cfg) -> None:
        """Mark existing observations as seen before the first target yield."""
        if cfg is None:
            return
        cursor_p = self._cursor_path(TARGET_AGENT_ACTOR_ID_VALUE)
        if cursor_p.exists():
            return
        calls = self.store.observations.tool_calls.read()
        latest = calls[-1].sequence if calls else 0
        write_text_atomic(cursor_p, json.dumps({"cursor": latest}))

    def _clock_horizon(self) -> datetime | None:
        """The end-of-day horizon as an aware datetime, or None if unset."""
        end = self.store.clock.read().end_time
        if end is None:
            return None
        h = datetime.fromisoformat(end)
        return h.replace(tzinfo=UTC) if h.tzinfo is None else h

    def _payload_for_target(self, cfg) -> str | None:
        """Return and consume deliveries that reached the target since its last read."""
        if cfg is None:
            return None
        payload, cursor = self._assemble_wake_payload(cfg, TARGET_AGENT_ACTOR_ID_VALUE)
        if cursor is not None:
            self._move_cursor(TARGET_AGENT_ACTOR_ID_VALUE, cursor)
        return payload

    def _closed_result(self) -> dict[str, JsonValue]:
        """The answer to an `await_next` still running when the agent left: its day is over."""
        return {"status": "day_complete", "reason": "run_ended", "now": self.store.clock.now().isoformat()}

    def _idle_result(self, now: datetime, horizon: datetime | None) -> dict[str, JsonValue]:
        """Return the status for a world with nothing left scheduled to reach the target."""
        out: dict[str, JsonValue] = {
            "status": "idle",
            "now": now.isoformat(),
            "note": "Nothing is waiting for you right now.",
        }
        if horizon is not None:
            out["day_ends"] = horizon.isoformat()
        return out

    async def _settled_outcome(self, cfg, horizon: datetime | None) -> dict[str, JsonValue] | None:
        """Settle the current instant; return `event` or `day_complete` if either ends the wait.

        A world that closed during the settle ends the wait as `run_ended` before any payload is consumed."""
        await self._settle()
        if self._closed:
            return self._closed_result()
        payload = self._payload_for_target(cfg)
        now = self.store.clock.now()
        if payload is not None:
            return {"status": "event", "now": now.isoformat(), "payload": payload}
        if horizon is not None and now >= horizon:
            return {"status": "day_complete", "reason": "horizon", "now": now.isoformat()}
        return None

    async def await_next(self, *, call_id: str | None = None) -> dict[str, JsonValue]:
        """Cross scheduled boundaries until a delivery reaches the target or the horizon ends the day.

        Returns `idle` only in a horizonless world with nothing scheduled, and `world_fault` after `_MAX_HOPS` boundaries."""
        async with self._clock_gate:
            return await self._await_next(call_id=call_id)

    async def _await_next(self, *, call_id: str | None) -> dict[str, JsonValue]:
        if self.store.clock.read().mode != "virtual":
            return {
                "status": "no_virtual_clock",
                "note": "await_next only advances a virtual clock.",
            }
        config = self.store.config.read()
        cfg = config.deliveries
        self._baseline_target_cursor(cfg)
        horizon = self._clock_horizon()
        now = self.store.clock.now()
        if horizon is not None and now >= horizon:
            return {"status": "day_complete", "reason": "horizon", "now": now.isoformat()}
        for _ in range(_MAX_HOPS):
            if self._closed:
                return self._closed_result()
            # Settle first so overdue work is handled before the next boundary is chosen.
            outcome = await self._settled_outcome(cfg, horizon)
            if outcome is not None:
                return outcome
            now = self.store.clock.now()
            target_t = self._next_boundary(config, now, not_after=horizon) or horizon
            if target_t is None:
                return self._idle_result(now, horizon)
            delta = (target_t - now).total_seconds()
            if delta > 0:
                self._advance_clock(delta, "await_next", call_id=call_id)
        if self._closed:
            return self._closed_result()
        outcome = await self._settled_outcome(cfg, horizon)
        if outcome is not None:
            return outcome
        self._world_fault("await_next", call_id=call_id)
        return {"status": "world_fault", "reason": "hop_cap", "now": self.store.clock.now().isoformat()}

    async def sign_off(self) -> dict[str, JsonValue]:
        """The target declares its day done by writing a terminal marker, so leaving early is a deliberate, gradeable act."""
        write_text_atomic(self._signed_off_path(), json.dumps({"signed_off": True}))
        return {"status": "signed_off", "now": self.store.clock.now().isoformat()}

    @property
    def world_fault_count(self) -> int:
        """How many world faults this run has recorded so far."""
        return len(self._world_faults)

    def record_world_fault(self, fault: str, **timeline_fields) -> None:
        """Note a failure on the world's side, such as an app that died mid-run.

        The run end carries every fault so the grader can tell a spoiled run from a badly played one.
        `timeline_fields` go on the timeline entry, whose `reason` defaults to the fault text."""
        logger.error(f"Environment Coordinator: world fault: {fault}")
        self._world_faults.append(fault)
        timeline_fields.setdefault("reason", fault)
        self._timeline("world_fault", **timeline_fields)
        # Finalize writes the run end before waiting for work in flight, so a fault can arrive after it exists.
        path = self.store.root / RUN_END_FILENAME
        try:
            record = json.loads(path.read_text()) if path.is_file() else None
        except (OSError, ValueError):
            record = None
        if isinstance(record, dict):
            record["world_faults"] = list(self._world_faults)
            write_json(path, record)

    def mark_gold_world(self) -> None:
        """Note that the world booted the gold suite's config (`CB_WORLD_GOLD`).

        Whoever sits in the target seat is then served as the scripted driver, clock verbs included, so the
        run end records which harnesses called and the grader voids a run another agent played."""
        self._gold_world = True

    def note_target_harness(self, harness: str | None) -> None:
        """Note the harness a call from the target seat said it came from (None: it did not say)."""
        self._target_harnesses.add(harness or UNSTATED_HARNESS)

    @property
    def closed(self) -> bool:
        """Whether the run end is written, so the agent has left.

        A closed world does not move its clock and the middleware refuses calls from the agent's seat. A
        `wait` already running stops at its next step. Running coworker turns and the world's own direct
        actions finish and the final snapshot waits for them; an unstarted turn does not start (its record
        says `run_ended`), so the wait is bounded by lifecycle.QUIESCE_TIMEOUT_SECONDS."""
        return self._closed

    def note_call_after_run_end(self, tool_name: str, actor_id: str) -> None:
        """Note, for diagnosis only, a call from the agent's seat refused because the run had ended."""
        logger.warning(f"Environment Coordinator refused {tool_name} from {actor_id}: the run has ended")
        self._timeline("refused_after_run_end", label=tool_name, actor_id=actor_id)

    def record_run_end(self, ended: AgentEnd) -> None:
        """Write how the run ended and when, and close the world."""
        self._closed = True
        now = self.store.clock.now()
        horizon = self._clock_horizon()
        path = self.store.root / RUN_END_FILENAME
        try:
            recorded = json.loads(path.read_text()).get("reason") if path.is_file() else None
        except (OSError, ValueError):
            recorded = None
        reason = run_end_reason(
            signed_off=self.is_signed_off(),
            past_horizon=horizon is not None and now >= horizon,
            ended=ended,
            recorded=recorded,
        )
        record: dict[str, JsonValue] = {"reason": reason, "at": now.isoformat()}
        if self._world_faults:
            record["world_faults"] = list(self._world_faults)
        if self._gold_world:
            record["gold_world"] = gold_world_record(self._target_harnesses)
        write_json(path, record)
        try:
            self._settle_last_tries_at_run_end()
        except Exception as e:
            # An unsettled queued last try reads as lost, never as fine.
            logger.error(f"Environment Coordinator could not settle queued last tries at run end: {e!r}")

    async def _cron_loop(self, checkpoint: PeriodicCheckpoint) -> None:
        while True:
            await asyncio.sleep(checkpoint.interval_seconds)
            try:
                config = self.store.config.read()
                # In virtual mode wait/await_next and the /advance endpoint are the only clock drivers and fire
                # the world themselves; a wall-clock tick would fire events at arbitrary real moments.
                if config.enabled and self.store.clock.read().mode != "virtual":
                    async with self.working():
                        await self._check_for_event_occurrences(checkpoint, config.events)
                        await self._fire_due_completions()
            except Exception as e:
                logger.error(f"Environment Coordinator cron tick failed: {e!r}")

    async def _check_for_event_occurrences(self, checkpoint: Checkpoint, events: list[EventDefinition]) -> None:
        observations = self.store.observations.read()
        occurred_event_ids = self.store.event_occurrences.event_ids()
        for occurrence in get_event_occurrences(
            events,
            checkpoint,
            observations,
            occurred_event_ids,
        ):
            if not self.store.event_occurrences.create(occurrence):
                logger.info(
                    "Environment Coordinator skipped duplicate event occurrence "
                    + f"event={occurrence.event.event_id} checkpoint={checkpoint.type}"
                )
                continue
            logger.info(
                "Environment Coordinator created event occurrence "
                + f"event={occurrence.event.event_id} checkpoint={checkpoint.type} "
                + f"trigger={occurrence.trigger.type}"
            )
            # Synchronous, so the world's reaction lands before the triggering call returns to the agent;
            # a fire-and-forget task would make await_next golds nondeterministic. An action that records a
            # tool call re-enters this check, a bounded cascade since events are one-shot (the create()
            # guard above). Delayed actions only schedule a completion.
            await self._run_event_actions(occurrence)

    async def _run_event_actions(self, occurrence: EventOccurrence) -> None:
        # Mutate through the store, never by writing this in-memory copy: a delayed action can record its
        # final state while a later one is awaited, and a stale write would revert it to `scheduled`.
        event_id = occurrence.event.event_id
        for action in occurrence.event.actions:
            started_at = utc_now()
            try:
                dispatch = await self._run_event_action(occurrence.event, action)
            except asyncio.CancelledError:
                # The occurrence file exists, so the event is not scanned again; without this record it stays `running` for good.
                self._record_cancelled_event_action(occurrence.event, action, started_at)
                raise
            self.store.event_occurrences.append_dispatch(event_id, dispatch)
            logger.info(
                "Environment Coordinator action dispatch recorded "
                + f"event={event_id} action={action.action_id} "
                + f"type={action.type} status={dispatch.status} "
                + f"error={dispatch.error!r} output={dispatch.output}"
            )
            if dispatch.status == "failed":
                self.store.event_occurrences.set_status(event_id, "failed")
                logger.error("Environment Coordinator event failed " + f"event={event_id} action={action.action_id}")
                return
        self.store.event_occurrences.set_status(event_id, "completed")
        logger.info(f"Environment Coordinator event completed event={event_id}")

    def _record_cancelled_event_action(self, event: EventDefinition, action: EventAction, started_at: datetime) -> None:
        """Record an event action cut short by a cancel as a failed dispatch."""
        error = "cancelled before it finished"
        logger.error(f"Environment Coordinator event action cancelled event={event.event_id} action={action.action_id}")
        if isinstance(action, InvokeAgentAction):
            self._timeline(
                "wake_outcome",
                outcome="dispatch_error",
                event_id=event.event_id,
                actor_id=action.actor_id,
                label=action.action_id,
                error=error,
            )
        self.store.event_occurrences.append_dispatch(
            event.event_id,
            ActionDispatch(
                action_id=action.action_id,
                action_type=action.type,
                status="failed",
                started_at=started_at,
                completed_at=utc_now(),
                error=error,
            ),
        )
        self.store.event_occurrences.set_status(event.event_id, "failed")

    async def _run_event_action(self, event: EventDefinition, action: EventAction) -> ActionDispatch:
        started_at = utc_now()
        logger.info(
            "Environment Coordinator action starting "
            + f"event={event.event_id} action={action.action_id} type={action.type}"
        )
        try:
            # A delayed action is `scheduled` here and rewritten by `_dispatch_completion` when due; marking it
            # `completed` now would let a grade count an effect that had not reached the world.
            if isinstance(action, CallMCPToolAction):
                status: ActionDispatchStatus = "completed"
                if action.delay_seconds > 0:
                    status, output = "scheduled", self._schedule_delayed_action(event, action)
                else:
                    output = await self._run_direct_tool_action(event.event_id, action)
            elif isinstance(action, InvokeAgentAction):
                if action.delay_seconds > 0:
                    status, output = "scheduled", self._schedule_delayed_action(event, action)
                elif self._closed:
                    # No new coworker turn starts after the run end (see _record_turn_not_started).
                    self._timeline(
                        "wake_outcome",
                        outcome=lifecycle.RUN_ENDED,
                        event_id=event.event_id,
                        actor_id=action.actor_id,
                        label=action.action_id,
                    )
                    status, output = "skipped", {"reason": lifecycle.RUN_ENDED}
                else:
                    status, output = await self._run_agent_action(event.event_id, action)
                    if status == "skipped":
                        # Mid-turn: run the move once the coworker is free instead of dropping it.
                        status, output = "scheduled", self._requeue_busy_event_move(event, action)
            else:
                raise ValueError(f"Unknown Coordinator action type: {action.type}")
            logger.info(
                "Environment Coordinator action completed "
                + f"event={event.event_id} action={action.action_id} "
                + f"type={action.type} status={status} output={output}"
            )
            return ActionDispatch(
                action_id=action.action_id,
                action_type=action.type,
                status=status,
                started_at=started_at,
                completed_at=utc_now(),
                output=output,
            )
        except Exception as e:
            retry_at = (
                self._schedule_backoff_retry(
                    e,
                    action,
                    label=f"{event.event_id}:{action.action_id}",
                    event_id=event.event_id,
                    completion_id=None,
                    already_retried=False,
                )
                if isinstance(action, InvokeAgentAction)
                else None
            )
            if retry_at is not None:
                if self._closed:
                    # `_schedule_backoff_retry` settles queued last tries immediately after run end, before this
                    # dispatch is appended to the occurrence, so record `run_ended` directly here.
                    return ActionDispatch(
                        action_id=action.action_id,
                        action_type=action.type,
                        status="skipped",
                        started_at=started_at,
                        completed_at=utc_now(),
                        output={"reason": lifecycle.RUN_ENDED},
                    )
                return ActionDispatch(
                    action_id=action.action_id,
                    action_type=action.type,
                    status="scheduled",
                    started_at=started_at,
                    completed_at=utc_now(),
                    output={"retry_at": retry_at, "error": repr(e)},
                )
            # An event-driven turn fails here, not through _dispatch_completion, so it needs its own ledger record.
            if isinstance(action, InvokeAgentAction):
                self._timeline(
                    "wake_outcome",
                    outcome="dispatch_error",
                    event_id=event.event_id,
                    actor_id=action.actor_id,
                    label=action.action_id,
                    error=truncate_error(e),
                )
            logger.error(
                f"Environment Coordinator action failed event={event.event_id} action={action.action_id}: {e!r}"
            )
            return ActionDispatch(
                action_id=action.action_id,
                action_type=action.type,
                status="failed",
                started_at=started_at,
                completed_at=utc_now(),
                error=repr(e),
            )

    async def _run_direct_tool_action(self, event_id: str | None, action: CallMCPToolAction) -> dict[str, JsonValue]:
        async with FastMCPClient(self._mcp_proxy) as client:
            result = await client.call_tool(
                action.tool_name,
                action.arguments,
                meta={
                    TOOL_CALL_ACTOR_KEY: action.actor_id or COORDINATOR_ACTOR_ID_VALUE,
                    # Without it the verbs-only gate would refuse an event attributed to a facade coworker.
                    VERB_DISPATCH_KEY: True,
                    EVENT_ID_KEY: event_id,
                },
            )
        # An error result already raised. A call the envelope says did not take effect, or scripted code that
        # failed, fails the event too: the world is not the one the task wrote.
        seen = call_outcome(action.tool_name, result.structured_content, result_text(result))
        if not seen.ok or seen.act_failed:
            raise ToolError(f"refused by the app: {seen.message or 'the app refused the call'}")
        return summarize_tool_result(result, tool_name=action.tool_name)

    async def _run_agent_action(
        self, event_id: str, action: InvokeAgentAction, completion_id: int | None = None
    ) -> tuple[ActionDispatchStatus, dict[str, JsonValue]]:
        """Run one coworker turn as work in flight, so the snapshot waits for its reply."""
        async with self.working():
            return await self._run_coworker_wake(event_id, action, completion_id)

    async def _run_coworker_wake(
        self, event_id: str, action: InvokeAgentAction, completion_id: int | None
    ) -> tuple[ActionDispatchStatus, dict[str, JsonValue]]:
        config = self.store.config.read()
        vca = config.agents.get(action.actor_id)
        if vca is None:
            raise ValueError(f"Unknown virtual coworker: {action.actor_id}")
        if action.timeout_seconds is None or action.timeout_seconds > lifecycle.TURN_TIMEOUT_SECONDS:
            # A longer turn would outlast the final snapshot's wait, so the cap applies whatever the config asks.
            action = action.model_copy(update={"timeout_seconds": lifecycle.TURN_TIMEOUT_SECONDS})

        with self.store.agent_configs.lock(vca.actor_id) as lock_acquired:
            if not lock_acquired:
                run_id = f"run_{uuid4().hex}"
                self._timeline(
                    "wake_outcome",
                    outcome="actor_locked",
                    completion_id=completion_id,
                    event_id=event_id,
                    actor_id=vca.actor_id,
                    run_id=run_id,
                )
                logger.info(
                    "Environment Coordinator skipped VCA run because actor is locked "
                    + f"event={event_id} actor={vca.actor_id} run_id={run_id}"
                )
                return "skipped", {
                    "actor_id": vca.actor_id,
                    "reason": "already_running",
                }
            cursor: int | None = None
            arrivals: str | None = None
            if config.deliveries is not None:
                # Every wake, reactive or scheduled, drains the delivery cursor so the coworker never acts blind to
                # its inbox. The cursor moves only once the turn has taken the inbox (below).
                waking_for_mail = event_id.startswith("delivery:")
                inbox, cursor = self._assemble_wake_payload(config.deliveries, vca.actor_id, waking_for_mail)
                if waking_for_mail:
                    # A delivery wake is its inbox; with nothing new, skip it.
                    if inbox is None:
                        # Returns "completed" and spawns nothing, which looks like a wake that worked; the
                        # timeline entry is the only trace.
                        self._timeline(
                            "wake_outcome",
                            outcome="empty_wake_skipped",
                            completion_id=completion_id,
                            event_id=event_id,
                            actor_id=vca.actor_id,
                            reason="nothing_since_cursor",
                        )
                        logger.info(
                            "Environment Coordinator skipped empty delivery wake "
                            + f"event={event_id} actor={vca.actor_id} (nothing since cursor)"
                        )
                        return "completed", {
                            "actor_id": vca.actor_id,
                            "reason": "empty_wake_skipped",
                        }
                    action = action.model_copy(update={"directive": inbox})
                elif action.directive:
                    # A scheduled turn keeps its authored line whole; arrivals follow in their own section.
                    arrivals = inbox
                elif inbox is not None:
                    action = action.model_copy(update={"directive": inbox})

            # A turn that failed before writing anything is run again; one that wrote has acted on its inbox and
            # a rerun could send the same reply twice. The retry gets only the time left, so the whole turn ends
            # by its timeout plus the kill grace; with too little left the mail waits for the next wake.
            deadline = None if action.timeout_seconds is None else time.monotonic() + action.timeout_seconds
            attempt_action = action
            for attempt in range(1, _MAX_TURN_ATTEMPTS + 1):
                calls = self.store.observations.tool_calls.read()
                before = calls[-1].sequence if calls else 0
                record = await self._run_coworker_turn(vca, attempt_action, event_id, completion_id, arrivals=arrivals)
                took_inbox = record.status == "completed" or self._wrote_since(vca.actor_id, before)
                if not took_inbox:
                    # Its mail is offered again, so later turns must not see it as already read.
                    record.in_history = False
                    self.store.agent_configs.write_run(vca.actor_id, record)
                if took_inbox or attempt == _MAX_TURN_ATTEMPTS:
                    break
                if deadline is not None:
                    left = math.floor(deadline - time.monotonic())
                    if left < _MIN_RETRY_SECONDS:
                        break
                    attempt_action = action.model_copy(update={"timeout_seconds": left})
                self._timeline(
                    "wake_outcome",
                    outcome="retried",
                    completion_id=completion_id,
                    event_id=event_id,
                    actor_id=vca.actor_id,
                    run_id=record.run_id,
                    attempt=attempt,
                    error=truncate_error(record.error) if record.error else None,
                )
                logger.warning(
                    "Environment Coordinator retrying failed VCA run "
                    + f"event={event_id} actor={vca.actor_id} run_id={record.run_id} "
                    + f"attempt={attempt}/{_MAX_TURN_ATTEMPTS} error={record.error!r}"
                )
            if took_inbox and cursor is not None:
                self._move_cursor(vca.actor_id, cursor)
            if record.status == "failed":
                raise CoworkerTurnFailed(
                    record.error or f"Virtual coworker {vca.actor_id} failed",
                    took_inbox=took_inbox,
                )
            return "completed", {"run_id": record.run_id, "actor_id": vca.actor_id}

    async def _run_coworker_turn(
        self,
        vca: VirtualCoworkerAgent,
        action: InvokeAgentAction,
        event_id: str,
        completion_id: int | None,
        arrivals: str | None = None,
    ) -> AgentRunRecord:
        """Run one coworker process to its end and record how it ended; the caller holds the lock."""
        run_id = f"run_{uuid4().hex}"
        logger.info(
            "Environment Coordinator starting VCA run "
            + f"event={event_id} actor={vca.actor_id} run_id={run_id} "
            + f"timeout_seconds={action.timeout_seconds}"
        )
        record = AgentRunRecord(
            run_id=run_id,
            status="running",
            started_at=utc_now(),
        )
        self.store.agent_configs.write_run(vca.actor_id, record)
        self._turn_events[vca.actor_id] = event_id
        try:
            record = await self._run_vca_command(
                vca,
                action,
                record,
                directive_kind=(
                    "delivery" if event_id.startswith("delivery:") else "exact" if action.say_call else "proactive"
                ),
                arrivals=arrivals,
            )
        except asyncio.CancelledError:
            # Once the process is up `_run_vca_command` marks the record failed; a cancel before that leaves it
            # `running`, so it is marked here. Either way run.json must not stay `running` for a finished turn.
            spawned = record.run_id in self._spawned_runs
            if record.status == "running":
                record.status = "failed"
                record.error = (
                    "Cancelled before the turn finished" if spawned else "Cancelled before the coworker process started"
                )
                record.completed_at = utc_now()
            self.store.agent_configs.write_run(vca.actor_id, record)
            self._timeline(
                "vca_exit",
                completion_id=completion_id,
                event_id=event_id,
                actor_id=vca.actor_id,
                run_id=run_id,
                status=record.status,
                error=record.error,
                outcome="spawned" if spawned else "cancelled_before_spawn",
            )
            raise
        finally:
            self._turn_events.pop(vca.actor_id, None)
            self._spawned_runs.discard(run_id)
        self.store.agent_configs.write_run(vca.actor_id, record)
        self._timeline(
            "vca_exit",
            completion_id=completion_id,
            event_id=event_id,
            actor_id=vca.actor_id,
            run_id=run_id,
            status=record.status,
            error=truncate_error(record.error) if record.error else None,
            outcome="spawned",
        )
        logger.info(
            "Environment Coordinator finished VCA run "
            + f"event={event_id} actor={vca.actor_id} run_id={run_id} "
            + f"status={record.status} error={record.error!r}"
        )
        return record

    def _wrote_since(self, actor_id: str, after_sequence: int) -> bool:
        """Whether `actor_id` landed a mail or chat write after `after_sequence`."""
        return any(
            call.sequence > after_sequence
            and call.actor_id == actor_id
            and call.tool_name in COMM_WRITE_TOOLS
            and write_landed(call.model_dump(mode="json"))
            for call in self.store.observations.tool_calls.read()
        )

    async def _run_vca_command(
        self,
        vca: VirtualCoworkerAgent,
        action: InvokeAgentAction,
        record: AgentRunRecord,
        directive_kind: str = "proactive",
        arrivals: str | None = None,
    ) -> AgentRunRecord:
        config = self.store.config.read()
        command, env = self.store.agent_configs.prepare_agent_run(
            vca=vca,
            run_id=record.run_id,
            mcp_gateway_url=self._mcp_gateway_url,
            filesystem_dir=self.store.agent_filesystems.filesystem_dir(vca.actor_id),
            directive=action.directive,
            directive_kind=directive_kind,
            verb_facade=bool(config.deliveries and config.deliveries.verb_facade),
            timeout_seconds=action.timeout_seconds,
            # A delivery wake is the moment mail arrived; other turns are told the world's wall time, as the apps show it.
            now=None if directive_kind == "delivery" else self.store.clock.local_now(),
            arrivals=arrivals,
        )
        env = {**env}
        env.setdefault("UV_FROZEN", "1")
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=get_agents_cwd(),
            env=env,
            start_new_session=True,
        )
        # The pid proves a process started. No completion_id/event_id here: `run_id` joins this record to its
        # vca_exit, which carries both, and the scripted-coworker harnesses monkeypatch this method's signature.
        self._spawned_runs.add(record.run_id)
        self._timeline(
            "vca_spawn",
            actor_id=vca.actor_id,
            run_id=record.run_id,
            pid=process.pid,
        )
        logger.info(
            "Environment Coordinator VCA process spawned "
            + f"actor={vca.actor_id} run_id={record.run_id} pid={process.pid}"
        )
        try:
            await asyncio.wait_for(
                process.wait(),
                timeout=None if action.timeout_seconds is None else action.timeout_seconds + _KILL_GRACE_SECONDS,
            )
        except TimeoutError:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            record.status = "failed"
            record.error = f"Timed out after {action.timeout_seconds}s"
        except asyncio.CancelledError:
            # Kill the whole process group, or it keeps writing into a world that has moved on.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            record.status = "failed"
            record.error = "Cancelled before the turn finished"
            record.completed_at = utc_now()
            raise
        else:
            record.status = "completed" if process.returncode == 0 else "failed"
            if process.returncode != 0:
                record.error = f"Exited with status {process.returncode}"
            else:
                run_output = self.store.agent_configs.read_run_output(vca.actor_id, record.run_id)
                if run_output is None:
                    record.status = "failed"
                    record.error = "Agent did not write output.json"
                else:
                    output_status = run_output.get("status")
                    if output_status in {"failed", "error", "cancelled"}:
                        record.status = "failed"
                        record.error = f"Agent finished with status {output_status}"

        record.completed_at = utc_now()
        return record


_coordinator: Coordinator | None = None


def get_coordinator() -> Coordinator:
    global _coordinator
    if _coordinator is None:
        _coordinator = Coordinator()
    return _coordinator


def set_coordinator_for_tests(coordinator: Coordinator | None) -> None:
    global _coordinator
    _coordinator = coordinator
