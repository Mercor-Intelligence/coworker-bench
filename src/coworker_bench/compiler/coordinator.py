"""Compile a task's coworkers, scripted events and clock into the coordinator's config,
`coordinator_state/config/config.json`.

Live coworkers (`actors[].vca`) become coordinator agents and their proactive moves become events;
`environment.events` become one-shot events; mail and chat spaces become the delivery layer. The config is
built from the coordinator's own pydantic models, so a key the coordinator does not know fails the compile
instead of being dropped at boot.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from coworker_bench.compiler.mail_directory import distribution_lists
from coworker_bench.compiler.mail_seed import reply_fields
from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import (
    CHAT_POST_TOOLS,
    COMM_WRITE_TOOLS,
    MAIL_WRITE_TOOLS,
)
from coworker_bench.environment.coordinator.agents.models import (
    AgentConfig,
    VCAHarnessConfigEnriched,
    VirtualCoworkerAgent,
)
from coworker_bench.environment.coordinator.checkpoints.models import (
    PeriodicCheckpoint,
    ToolCallCheckpoint,
)
from coworker_bench.environment.coordinator.config.models import (
    ClockConfig,
    CoordinatorConfig,
    TimeModelConfig,
)
from coworker_bench.environment.coordinator.deliveries import (
    DeliveriesConfig,
    DeliverySpace,
)
from coworker_bench.environment.coordinator.events.models import (
    CallMCPToolAction,
    EventDefinition,
    EventTrigger,
    InvokeAgentAction,
    OrEventTrigger,
    PhysicalTimeElapsedEventTrigger,
    ToolCallArgumentCondition,
    ToolCallCountEventTrigger,
    ToolCallSelector,
)
from coworker_bench.environment.coordinator.lifecycle import TURN_TIMEOUT_SECONDS
from coworker_bench.task import cast
from coworker_bench.task.identity import COORDINATOR_ID, address_for, event_actor_id, own_addresses
from coworker_bench.task.time_model import DEFAULT_TIME_MODEL
from coworker_bench.versions import VCA_MODEL

# A wait runs due coworker turns inline, so it can take the turn timeout plus the kill grace; that time counts
# against the agent's run time. The world's kill grace and final-snapshot wait derive from these numbers.
VCA_TURN_TIMEOUT_SECONDS = TURN_TIMEOUT_SECONDS
# One model call gets this long.
VCA_LLM_TIMEOUT_SECONDS = 300
# Model-call attempts per coworker turn, with utils/llm.py's 5 s doubling backoff: six tries wait out 155 s of
# rate limiting. Not derived from the turn timeout, or one 429 voids the run.
VCA_LLM_ATTEMPTS = 6


def _base_checkpoints() -> list:
    return [ToolCallCheckpoint(type="tool_call"), PeriodicCheckpoint(type="periodic", interval_seconds=1)]


# Default virtual clock, injected when a task has a conversational VCA and no explicit environment.clock: on a
# real clock the agent's waits cost wall time. An explicit clock (including {mode: real}) always wins.
_DEFAULT_VIRTUAL_CLOCK = {"mode": "virtual", "start_time": "2025-01-06T09:00:00+00:00"}


# onAgentAction.does → the app tools that count as the TA doing it. A recurring coworker watches all variants;
# a one-shot event uses does="tool" (any).
_POST_TOOLS = list(CHAT_POST_TOOLS)
_MAIL_TOOLS = list(MAIL_WRITE_TOOLS)


def _action_tools(aa) -> list[str | None]:
    """The tool-set an onAgentAction watches. `None` = any tool (a raw step count)."""
    if aa.does == "post":
        return list(_POST_TOOLS)
    if aa.does == "mail":
        return list(_MAIL_TOOLS)
    return [None]  # does == "tool" → any tool call


def _arg_conditions(
    aa, tool: str | None, lists: Mapping[str, list[str]] | None = None
) -> list[ToolCallArgumentCondition] | None:
    """Selector arg-conditions that pin the TA's act to a target (a chat surface or a mail recipient).

    Mail lanes match `resolved_recipients`, the delivery set the middleware stamps on the recorded call (send:
    to+cc; reply: the thread's sender; reply-all: all parties). An `input.to_email` condition would be dead for
    reply tools. `contains` on the stamped list is exact membership, so `aa.to` must be a bare address. Mailing
    a list X is on counts as mailing X (`lists`: list address → member addresses), so the lane matches X or any
    list X is on."""
    if aa.to is None or tool is None:
        return None
    if tool in _POST_TOOLS:
        return [ToolCallArgumentCondition(path=["request", "channel_id"], operator="equals", value=aa.to)]
    if tool in _MAIL_TOOLS:
        to = aa.to.lower()
        via = sorted(address for address, members in (lists or {}).items() if to in members)
        if via:
            return [ToolCallArgumentCondition(path=["resolved_recipients"], operator="contains_any", value=[to, *via])]
        return [ToolCallArgumentCondition(path=["resolved_recipients"], operator="contains", value=to)]
    return None


def _count_lane(
    aa, tools: list[str | None], count: int, lists: Mapping[str, list[str]] | None = None
) -> ToolCallCountEventTrigger:
    """A `tool_call_count` lane: the TA's Nth call of any of `tools`, narrowed to `aa.to` when set."""
    # Only the keys that apply are set, so the dump (exclude_unset) leaves the others out.
    selector: dict[str, object] = {"actor_id": "target_agent"}
    tool = tools[0]
    if len(tools) > 1:
        selector["tool_names"] = tools
    elif tool is not None:
        selector["tool_name"] = tool
    conds = _arg_conditions(aa, tool, lists)
    if conds:
        selector["argument_conditions"] = conds
    return ToolCallCountEventTrigger(type="tool_call_count", count=count, selector=ToolCallSelector(**selector))


def coord_trigger(trigger, start_time_iso: str | None, lists: Mapping[str, list[str]] | None = None) -> EventTrigger:
    """The shared Trigger → a coordinator trigger. The first act fans out under `or`, one lane per tool; the Nth
    act (count > 1) is one lane counting all tools together, so a send then a reply is the agent's 2nd mail.
    `lists` is the world's distribution lists (`mail_directory.distribution_lists`)."""
    aa = trigger.onAgentAction
    if aa is not None:
        count, tools = aa.count or 1, _action_tools(aa)
        if count > 1:
            return _count_lane(aa, tools, count, lists)
        lanes = [_count_lane(aa, [tool], count, lists) for tool in tools]
        return lanes[0] if len(lanes) == 1 else OrEventTrigger(type="or", triggers=lanes)
    if trigger.at and start_time_iso:
        after = (_instant(trigger.at) - _instant(start_time_iso)).total_seconds()
        return PhysicalTimeElapsedEventTrigger(type="physical_time_elapsed", after_seconds=max(0.0, after))
    return PhysicalTimeElapsedEventTrigger(type="physical_time_elapsed", after_seconds=0)


def _action_args(ev, seed_root: Path | None) -> dict:
    """The action's args, with a `replyTo` mail threaded into its seeded conversation."""
    reply_to = ev.action.replyTo
    if reply_to is None or seed_root is None:
        return ev.action.args
    fields = reply_fields(seed_root, reply_to)
    if fields is None:
        raise ValueError(f"event {ev.id!r}: replyTo {reply_to!r} is no seeded mail Message-ID")
    sent = ev.action.args.get("input") or {}
    return {**ev.action.args, "input": {"subject": fields.pop("subject"), **sent, **fields}}


def _with_sender(ev, args: dict, emails: Mapping[str, str] | None) -> dict:
    """A coworker's direct mail send, with `from_email` set to the coworker's own address when the task left
    it out, as the `write` verb does; the mail app refuses a send with no sender."""
    address = (emails or {}).get(ev.attributed_to)
    if ev.action.tool != "mail_server_send_mail" or not address:
        return args
    mail = args.get("input", args)
    if mail.get("from_email"):
        return args
    mail = {"from_email": address, **mail}
    return {**args, "input": mail} if "input" in args else mail


def _event_action(
    ev: cast.Line, senders: dict[str, str], seed_root: Path | None = None, emails: Mapping[str, str] | None = None
) -> CallMCPToolAction:
    """WHAT fires. `ev.action` → an arbitrary `call_mcp_tool`, else the default chat post (`content` → `surface`).
    An `attributed_to` event runs as that coworker. Otherwise only a chat post runs as a minted source id:
    those hold no tenancy mount and no code privilege."""
    actor_id = event_actor_id(ev, senders)
    delay = ev.delay_seconds
    if ev.action is not None:
        return CallMCPToolAction(
            type="call_mcp_tool",
            action_id=f"{ev.id}_a1",
            actor_id=actor_id,
            tool_name=ev.action.tool,
            delay_seconds=delay + (ev.action.delaySeconds or 0),
            arguments=_with_sender(ev, _action_args(ev, seed_root), emails),
        )
    return CallMCPToolAction(
        type="call_mcp_tool",
        action_id=f"{ev.id}_a1",
        actor_id=actor_id,
        tool_name="chat_server_post_message",
        delay_seconds=delay,
        arguments={"request": {"channel_id": ev.surface, "message": ev.content}},
    )


def _event_to_coordinator(
    ev: cast.Line,
    start_time_iso: str | None,
    senders: dict[str, str],
    seed_root: Path | None = None,
    lists: Mapping[str, list[str]] | None = None,
    emails: Mapping[str, str] | None = None,
) -> EventDefinition:
    """A world-change event → a one-shot coordinator event: the shared trigger plus the effect (institutional
    post, or an arbitrary MCP call)."""
    # a line the task gives to a coworker runs as that coworker; the key is written only then
    attributed = {"attributed_to": ev.attributed_to} if ev.attributed_to else {}
    return EventDefinition(
        event_id=ev.id,
        enabled=True,
        trigger=coord_trigger(ev.trigger, start_time_iso, lists),
        actions=[_event_action(ev, senders, seed_root, emails)],
        **attributed,
    )


def _coworker_limits(actor, vca_run: dict) -> dict:
    """Run-config `limits` < authored limits < the run's `limitsOverride`; the turn is always a full
    TURN_TIMEOUT_SECONDS, so an authored shorter turn cannot cut the attempts below VCA_LLM_ATTEMPTS."""
    authored = actor.vca.limits.model_dump(exclude_unset=True) if actor.vca.limits else {}
    limits = {**(vca_run.get("limits") or {}), **authored, **(vca_run.get("limitsOverride") or {})}
    timeout = VCA_TURN_TIMEOUT_SECONDS
    llm = min(limits.get("llm_response_timeout") or VCA_LLM_TIMEOUT_SECONDS, VCA_LLM_TIMEOUT_SECONDS, timeout)
    return {**limits, "timeout": timeout, "llm_response_timeout": llm, "llm_attempts": VCA_LLM_ATTEMPTS}


def _vca_to_agent(task, actor, vca_run: dict) -> VirtualCoworkerAgent | None:
    """Coworker → a coordinator agent. The run-config names (`loop`/`model`/`limits`, from `vca_run`) are mapped
    onto the coordinator's `agent_id`/`orchestrator_model`/`agent_config` shape."""
    vca = actor.vca
    persona = vca.persona
    loop = vca_run.get("loop", "loop_agent")
    limits = _coworker_limits(actor, vca_run)
    extra_args = {"orchestrator_extra_args": vca_run["extraArgs"]} if vca_run.get("extraArgs") else {}
    harness = VCAHarnessConfigEnriched(
        orchestrator_model=vca_run.get("model", VCA_MODEL),
        agent_config=AgentConfig(
            agent_config_id=loop,
            # The relation's value ("peer"), not the enum's name ("OrgChartRelation.peer").
            agent_name=f"{actor.name} ({actor.orgChartRelation.value})",
            agent_config_values={
                "timeout": limits["timeout"],
                "max_steps": limits.get("max_steps", 24),
                "llm_response_timeout": limits["llm_response_timeout"],
            },
        ),
        **extra_args,
    )
    # Same generator as the agent's brief (prompt.fs_surface_lines), so the text matches the mounts.
    from coworker_bench.compiler.prompt import fs_surface_lines

    return VirtualCoworkerAgent(
        actor_id=actor.id,
        system_prompt=task.coworker_prompt(actor),
        persona=persona,
        instructions=vca.instructions,
        env={"LLM_MAX_RETRIES": str(limits["llm_attempts"])},
        vca_harness_config=harness,
        carry_state=bool(vca.carryState),
        filesystem_surface=fs_surface_lines(task, actor.id),
    )


_VERB_CHAT_TOOLS = frozenset(CHAT_POST_TOOLS)
# The mail fields the `write` verb can carry; a mail that sets any other is sent as the direct call.
# `from_email` is the coworker's own address, which the verb always sends from.
_WRITE_MAIL_FIELDS = frozenset({"from_email", "to_email", "cc", "subject", "body", "in_reply_to"})


def _scripted_addresses(task) -> list[str]:
    """Every address a coworker's fixed-words mail names, so the turn that sends it can reach them."""
    found = []
    for line in cast.scripted_lines(task):
        if line.attributed_to and line.action is not None and line.action.tool == "mail_server_send_mail":
            mail = line.action.args.get("input", line.action.args)
            for key in ("to_email", "cc"):
                value = mail.get(key) or []
                found += [a.strip() for a in (value.split(",") if isinstance(value, str) else value) if a.strip()]
    return found


def _without_derived_threading(mail: dict, seed_root: Path | None) -> dict:
    """The mail without the `thread_id` and `references` that answering its seeded `in_reply_to` mail gives anyway.

    Left in, they would send the line directly, and a direct send never enters the coworker's history. A thread
    or chain that differs from the answered mail's is kept, since the verb would deliver a different mail."""
    in_reply_to = mail.get("in_reply_to")
    derived = reply_fields(seed_root, in_reply_to) if seed_root is not None and in_reply_to else None
    if derived is None:
        return mail
    trimmed = dict(mail)
    if str(trimmed.get("thread_id") or "").strip() == derived["thread_id"]:
        trimmed.pop("thread_id")
    if trimmed.get("references") == derived["references"]:
        trimmed.pop("references")
    return trimmed


def _say_verb(line, seed_root: Path | None) -> tuple[str, dict] | None:
    """A coworker's fixed-words line as the verb call that makes it, or None when no verb makes it:
    a mail that carries a field the `write` verb has no place for (bcc, attachments, an HTML body, references,
    a thread id), so the verb never sends a different mail from the one the task wrote."""
    if line.action is None:
        return "post", {"space": line.surface, "words": line.content}
    tool, args = line.action.tool, _action_args(line, seed_root)
    if tool in _VERB_CHAT_TOOLS:
        request = args.get("request", args)
        call = {"space": request["channel_id"], "words": request["message"]}
        if tool == "chat_server_reply_to_thread":
            return "post", {**call, "thread": request.get("topic_id") or request["post_id"]}
        if request.get("topic_id"):
            call["new_thread"] = request["topic_id"]
        return "post", call
    if tool == "mail_server_send_mail":
        mail = _without_derived_threading(args.get("input", args), seed_root)
        if not mail.get("to_email") or any(
            value
            for key, value in mail.items()
            if key not in _WRITE_MAIL_FIELDS and not (key == "body_format" and value == "plain")
        ):
            return None
        call = {"person": mail["to_email"], "words": mail["body"]}
        call.update({key: mail[key] for key in ("subject", "in_reply_to") if mail.get(key)})
        # `write` takes cc as a list; authored mail may hold one comma-separated string.
        cc = mail.get("cc")
        cc = [
            p.strip()
            for p in (cc if isinstance(cc, list) else str(cc or "").split(","))
            if isinstance(p, str) and p.strip()
        ]
        if cc:
            call["cc"] = cc
        return "write", call
    return None


def _says_as_a_turn(line, seed_root: Path | None = None) -> bool:
    """Whether an adaptive coworker's fixed-words line runs as its own turn: always, unless it is a
    mail or chat write no verb makes (the facade refuses those raw tools), which is sent directly."""
    return _say_verb(line, seed_root) is not None or line.action.tool not in COMM_WRITE_TOOLS


def _say_directive(line, seed_root: Path | None) -> str:
    verb = _say_verb(line, seed_root)
    name, args = verb if verb is not None else (line.action.tool, _action_args(line, seed_root))
    return (
        f"Call `{name}` once with exactly these arguments, adding and changing nothing:\n\n"
        f"{json.dumps(args, indent=2, ensure_ascii=False)}"
    )


def _say_turn(
    line,
    start_time_iso: str | None,
    timeout: int,
    seed_root: Path | None,
    senders: dict[str, str],
    lists: Mapping[str, list[str]] | None = None,
    emails: Mapping[str, str] | None = None,
) -> EventDefinition:
    """A coworker's fixed-words line as its own turn: the directive is the exact verb or tool call to make.
    `say_call` is the direct call itself, which a scripted gold run plays instead of the turn."""
    delay = line.delay_seconds + ((line.action.delaySeconds or 0) if line.action else 0)
    directive = _say_directive(line, seed_root)
    return EventDefinition(
        event_id=line.id,
        enabled=True,
        trigger=coord_trigger(line.trigger, start_time_iso, lists),
        attributed_to=line.attributed_to,
        actions=[
            InvokeAgentAction(
                type="invoke_agent",
                action_id=f"{line.id}_a1",
                actor_id=line.attributed_to,
                timeout_seconds=timeout,
                delay_seconds=delay,
                directive=directive,
                say_call=_event_action(line, senders, seed_root, emails),
            )
        ],
    )


def _vca_move_events(
    actor, start_time_iso: str | None, vca_run: dict | None = None, lists: Mapping[str, list[str]] | None = None
) -> list[EventDefinition]:
    """A coworker move (proactive): one one-shot `invoke_agent` per `vca.moves` entry at the move's trigger
    (`onAgentAction` count or `at`), carrying `directive`, the content injected into the coworker's prompt so it
    composes and sends the move as itself."""
    to_s = _coworker_limits(actor, vca_run or {})["timeout"]
    return [
        EventDefinition(
            event_id=move.id,
            enabled=True,
            trigger=coord_trigger(move.trigger, start_time_iso, lists),
            actions=[
                InvokeAgentAction(
                    type="invoke_agent",
                    action_id=f"act_{actor.id}_move{move.index:02d}",
                    actor_id=actor.id,
                    timeout_seconds=to_s,
                    delay_seconds=move.delay_seconds,
                    directive=move.directive,
                )
            ],
        )
        for move in cast.directed_moves(actor)
    ]


def _deliveries_section(task, agents: dict, senders: dict[str, str], vca_run: dict) -> DeliveriesConfig | None:
    """environment.apps spaces + actors → the coordinator's `deliveries` config: the spaces graph reactivity
    derives from. Reactive wakes are not events: the coordinator wakes a coworker when something arrives for
    them (mailbox / dm / @mention / authored watch). None when the task has no comm spaces or no live coworkers."""
    from coworker_bench.task.identity import display_for

    spaces = []
    watchers_by_channel = cast.watchers(task)
    muted = cast.muted(task)
    for app in task.environment.apps:
        if app.type not in ("mail", "chat"):
            continue
        for s in app.spaces or []:
            space: dict[str, object] = {
                "id": s.id,
                "app": app.type,
                "kind": s.kind,
                "members": list(s.members),
                "watchers": sorted(watchers_by_channel.get(s.id, []))
                if (app.type == "chat" and s.kind == "channel")
                else [],
                "address": s.address,
            }
            # Emitted only when authored, so a task without it compiles to the same config.
            if muted.get(s.id):
                space["no_wake"] = sorted(muted[s.id])
            spaces.append(DeliverySpace(**space))
    if not spaces or not agents:
        return None
    people = ["target_agent"] + [a.id for a in task.played]
    own = own_addresses(task)  # explicit mailbox addresses; email_for synthesis only as fallback
    wake_delays = {a.id: a.vca.noticeDelaySeconds for a in task.played if a.vca.noticeDelaySeconds is not None}
    wake_timeouts = {a.id: _coworker_limits(a, vca_run)["timeout"] for a in task.played}
    no_wake = cast.away(task)
    away_windows = cast.away_windows(task)
    # Identity is authored manifest truth (identity.py): every seat names the TA the same way, since "You" is a
    # perspective, never a name. Minted ids stay out of `emails`: `_cast_address` would accept them as write()
    # recipients.
    names = {aid: display_for(task, aid) for aid in people}
    names.update({aid: source for source, aid in senders.items() if aid != COORDINATOR_ID})
    return DeliveriesConfig(
        spaces=spaces,
        emails={aid: address_for(task, aid, own) for aid in people},
        directory={address: address for address in _scripted_addresses(task)},
        names=names,
        wake_delay_seconds=30.0,
        wake_timeout_seconds=VCA_TURN_TIMEOUT_SECONDS,
        max_reactive_wakes=100,
        wake_delays=wake_delays,
        wake_timeouts=wake_timeouts,
        no_wake=no_wake,
        # Set only when authored, so a task without away windows compiles byte-identically.
        **({"away_windows": away_windows} if away_windows else {}),
        # Coworkers speak through the verbs (write, reply, post) rather than raw mail and chat writes.
        verb_facade=True,
    )


def _instant(iso: str) -> datetime:
    """An ISO time as an instant. One written without an offset is UTC, the way the world's clock
    reads it (environment/coordinator/clock.py: `_as_utc_aware`)."""
    at = datetime.fromisoformat(iso)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _check_clock_window(clock: dict) -> None:
    """Refuse a clock whose day ends before it starts (the world would refuse it at boot anyway).

    A virtual day with an end needs a named start: otherwise the day starts at wall-clock now() and the same
    task would boot today and fail once end_time has passed."""
    start, end = clock.get("start_time"), clock.get("end_time")
    if end and not start and clock.get("mode") == "virtual":
        raise SystemExit(
            f"coordinator: environment.clock sets end_time {end} but no start_time. "
            f"Add start_time, so the day does not start at whatever time the run boots."
        )
    if start and end and _instant(str(end)) <= _instant(str(start)):
        raise SystemExit(f"coordinator: environment.clock end_time {end} is not after its start_time {start}.")


def coordinator_config(
    task,
    vca_run: dict | None = None,
    seed_root: Path | None = None,
    *,
    target_harness: str | None = None,
    time_model: dict | None = None,
) -> CoordinatorConfig:
    """The task's coordinator config, built as the coordinator's own models so a wrong shape fails here.
    `seed_root` is the task or build dir `replyTo` resolves against. None leaves event args as authored.
    `target_harness` and `time_model` are left unset (and out of the dump) when not given."""
    vca_run = vca_run or {}
    # Start for absolute-time (`at`) events: the explicit clock's start_time, else the default-virtual start.
    clock = task.environment.clock_settings()
    _check_clock_window(clock)
    start_time_iso = clock.get("start_time")
    if start_time_iso is None:
        # An explicit clock without `start_time` is the one shape where beat offsets anchor to the default while
        # the written clock is copied verbatim, so the world would carry beats measured from a start it never
        # names. Both beat sources are checked: every live manifest's timed beats are coworker moves.
        timed = [ev.id for ev in cast.scripted_lines(task) if ev.trigger.at]
        timed += [move.id for actor in task.played for move in cast.directed_moves(actor) if move.trigger.at]
        if clock and timed:
            raise SystemExit(
                f"coordinator: environment.clock declares no start_time, but {len(timed)} event(s) "
                f"are scheduled at an absolute time ({', '.join(timed[:5])}). Their offsets would "
                f"anchor to {_DEFAULT_VIRTUAL_CLOCK['start_time']} while the run's clock names no "
                f"start at all. Add start_time to environment.clock."
            )
        start_time_iso = _DEFAULT_VIRTUAL_CLOCK["start_time"]
    actor_ids = {actor.id for actor in task.played}
    lines = cast.scripted_lines(task)
    for ev in lines:
        if ev.attributed_to and ev.attributed_to not in actor_ids:
            raise ValueError(
                f"event {ev.id!r} is attributed_to {ev.attributed_to!r}, which is "
                f"not a declared actor (actors: {sorted(actor_ids)})"
            )
    senders = cast.chat_senders(task)
    lists = distribution_lists(task)
    events: list[EventDefinition] = []
    agents: dict[str, VirtualCoworkerAgent] = {}
    turn_timeouts: dict[str, int] = {}
    for actor in task.played:
        agent = _vca_to_agent(task, actor, vca_run)
        if agent is None:
            continue
        agents[actor.id] = agent
        turn_timeouts[actor.id] = _coworker_limits(actor, vca_run)["timeout"]
        events += _vca_move_events(
            actor, start_time_iso, vca_run, lists
        )  # PROACTIVE coworker moves (living-world beats)
    own = own_addresses(task)
    emails = {actor.id: address_for(task, actor.id, own) for actor in task.played}
    events = [
        _say_turn(ev, start_time_iso, turn_timeouts[ev.attributed_to], seed_root, senders, lists, emails)
        if ev.attributed_to in agents and _says_as_a_turn(ev, seed_root)
        else _event_to_coordinator(ev, start_time_iso, senders, seed_root, lists, emails)
        for ev in lines
    ] + events
    # Only the sections that apply are set, so the dump (exclude_unset) leaves the others out.
    sections: dict[str, object] = {}
    deliveries = _deliveries_section(task, agents, senders, vca_run)
    if deliveries:
        sections["deliveries"] = deliveries
    # A live coworker reachable through the delivery layer makes a conversational world: the TA will wait on
    # replies, so it needs the virtual-clock default.
    has_conversational_vca = bool(deliveries)
    if clock:  # explicit author clock always wins (including {mode: real} to opt into wall-time)
        sections["clock"] = ClockConfig.model_validate(clock)
    elif has_conversational_vca:  # default a virtual clock so the wait doesn't burn wall-clock
        sections["clock"] = ClockConfig.model_validate(
            {
                **_DEFAULT_VIRTUAL_CLOCK,
                "_auto_injected": True,
                "_note": "auto-injected: conversational VCA + no explicit environment.clock (finding-a). "
                "Add environment.clock to the manifest to override (e.g. {mode: real}).",
            }
        )
        print(
            "coordinator: added a virtual clock, because a live coworker can be reached by mail or "
            "chat and the task declares no environment.clock"
        )
    if target_harness is not None:
        sections["target_harness"] = target_harness
    if time_model is not None:
        sections["time_model"] = TimeModelConfig.model_validate(time_model)
    return CoordinatorConfig(enabled=True, agents=agents, checkpoints=_base_checkpoints(), events=events, **sections)


def config_json(cfg: CoordinatorConfig) -> dict:
    """The config as `config.json` holds it: only the keys the compiler set, underscore notes included."""
    return cfg.model_dump(mode="json", exclude_unset=True, by_alias=True)


def build_coordinator_config(task, vca_run: dict | None = None, seed_root: Path | None = None) -> dict:
    """`coordinator_config` as the JSON dict written to `config.json`."""
    return config_json(coordinator_config(task, vca_run, seed_root))


def build_coordinator_state(
    task, build_dir, vca_run: dict | None = None, target_harness: str = "loop_agent", time_model: dict | None = None
) -> None:
    p = Path(build_dir) / "coordinator_state" / "config" / "config.json"
    p.parent.mkdir(parents=True, exist_ok=True)

    # Tells the coordinator who is in the target seat: only the agent side reads agent_config.json, so without
    # this it cannot tell the scripted puppeteer from the live model and grants both the same tools. See
    # src/coworker_bench/environment/coordinator/tool_audience.py. A gold leaf is patched from an already-compiled
    # build, so `gold_leaves.prepare_leaf` re-stamps this field.
    def strip_annotations(value):
        if isinstance(value, dict):
            return {key: strip_annotations(item) for key, item in value.items() if not key.startswith("_")}
        if isinstance(value, list):
            return [strip_annotations(item) for item in value]
        return value

    cfg = coordinator_config(
        task,
        vca_run,
        seed_root=Path(build_dir),
        target_harness=target_harness,
        time_model=strip_annotations(time_model if time_model is not None else DEFAULT_TIME_MODEL),
    )
    data = config_json(cfg)
    p.write_text(json.dumps(data, indent=2))
    _lint_triggers(data)


def _lint_triggers(cfg: dict) -> None:
    """Refuse a config with a trigger or event that can never work (see compiler/trigger_lint.py), such as a tool
    no app serves. Warnings are printed and do not stop the compile."""
    from coworker_bench.compiler.trigger_lint import TriggerLintError, lint_config

    findings = lint_config(cfg)
    errors = [f for f in findings if f.level == "ERROR"]
    if errors:
        raise TriggerLintError(errors)
    for f in findings:
        print(f"coordinator: {f}", file=sys.stderr)
