"""FastMCP middleware that sits in front of every tool call: resolves the actor, enforces who may call what,
serves the coordinator's own tools, and records each call."""

import json
import math
import time
from collections.abc import Sequence
from typing import cast
from uuid import uuid4

import mcp.types as mt
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool, ToolResult
from loguru import logger
from mcp.server.lowlevel.server import request_ctx
from pydantic import JsonValue

from coworker_bench.environment.apps._shared.world_contract.world_contract.caller import CALLER_ARG, is_stamped
from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import (
    CHAT_POST_TOOLS,
    COMM_WRITE_TOOLS,
    MAIL_DELIVERY_TOOLS,
)
from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import (
    outcome as call_outcome,
)

from ..utils.peer import from_loopback
from ..utils.tool_names import tool_name_matches
from .agents.models import (
    COORDINATOR_ACTOR_ID_VALUE,
    TARGET_AGENT_ACTOR_ID_VALUE,
    TOOL_CALL_ACTOR_KEY,
)
from .day_end import after_the_day_refusal, only_reads
from .deliveries import (
    EVENT_ID_KEY,
    RESOLVED_MENTIONS_KEY,
    VERB_DISPATCH_KEY,
    VERB_TOOLS,
    VerbError,
    resolve_mentions,
)
from .mail_recipients import (
    RESOLVED_RECIPIENTS_KEY,
    delivered_recipients,
    resolve_recipients,
)
from .runtime import get_coordinator, is_usable_cost
from .tool_audience import (
    COORDINATOR_ID_PREFIX,
    TARGET_ONLY,
    Audience,
    assert_registry_complete,
    may_use,
    refusal,
    register_conditional,
    resolve_audience,
)
from .utils import result_text

AUTHORIZATION_HEADER = b"authorization"
BEARER_PREFIX = "bearer "
# Sent by the agent loop on every call (agent/utils/mcp.py); the world uses it only to record whether
# the target seat was the scripted driver.
HARNESS_HEADER = b"x-coworker-bench-harness"


def _get_harness_from_request() -> str | None:
    try:
        request = get_http_request()
    except RuntimeError:
        return None
    for name, value in request.scope.get("headers", []):
        if name.lower() == HARNESS_HEADER:
            return value.decode(errors="replace").strip() or None
    return None


def _caller_request():
    """The HTTP request this call arrived on, or None for a call the world makes in its own process.

    The in-memory client (`Coordinator._mcp_proxy`) has no request, though `get_http_request` would return
    the agent's request that led to it, so the MCP request context is read first."""
    try:
        context = request_ctx.get()
    except LookupError:
        context = None
    if context is not None:
        return context.request
    try:
        return get_http_request()
    except RuntimeError:
        return None


def _from_inside_world() -> bool:
    """Was this call made inside the world's container (the world's process, or a coworker's over loopback)?

    A call from any other container is not, whatever it says about itself (`utils/peer.py`)."""
    request = _caller_request()
    return request is None or from_loopback(request)


def _get_bearer_token_from_request() -> str | None:
    request = _caller_request()
    if request is None:
        return None
    for name, value in request.scope.get("headers", []):
        if name.lower() != AUTHORIZATION_HEADER:
            continue
        raw = value.decode(errors="replace").strip()
        if raw.lower().startswith(BEARER_PREFIX):
            return raw[len(BEARER_PREFIX) :].strip() or None
    return None


def _get_known_bearer_actor_id() -> str | None:
    """The actor a Bearer token names: a known id from a caller inside the world, else None."""
    actor_id = _get_bearer_token_from_request()
    if actor_id is None or not _from_inside_world():
        return None
    if actor_id in {TARGET_AGENT_ACTOR_ID_VALUE, COORDINATOR_ACTOR_ID_VALUE}:
        return actor_id
    if actor_id.startswith(COORDINATOR_ID_PREFIX):
        return actor_id
    try:
        if actor_id in get_coordinator().store.config.read().agents:
            return actor_id
    except Exception:
        return None
    return None


INBOX_PREFIX = "[inbox]\n"
# Runner-reported turn facts read by `Coordinator.charge_reasoning_time`.
REPORTED_COST_KEYS = ("completion_tokens", "latency_seconds", "turns")
# Shared by all tool calls emitted by one turn.
TURN_ID_KEY = "turn_id"
# Coworkers get no code execution until per-actor isolation exists.
CODE_EXEC_TOOL_NAME = "code_exec"


def _reported_cost(context) -> dict[str, JsonValue] | None:
    """The runner's report for this call, or None if it carried none."""
    out: dict[str, JsonValue] = {}
    for key in REPORTED_COST_KEYS:
        value = _meta_value(context, key)
        if not is_usable_cost(value):
            continue
        out[key] = value
    turn_id = _meta_value(context, TURN_ID_KEY)
    if isinstance(turn_id, str) and turn_id:
        out[TURN_ID_KEY] = turn_id
    return out or None


async def _charge_dispatch(tool_name: str, seconds: float, *, call_id: str) -> None:
    """Bill a completed dispatch without turning billing failure into call failure."""
    try:
        await get_coordinator().charge_tool_time(tool_name, seconds, call_id=call_id)
    except Exception as e:
        logger.error(f"Environment Coordinator failed to charge tool time: {e!r}")


def _with_inbox(result: ToolResult, actor_id: str) -> ToolResult:
    """Append the target's consumed deliveries as one extra text block, the inbox block."""
    if actor_id != TARGET_AGENT_ACTOR_ID_VALUE:
        return result
    try:
        inbox = get_coordinator().take_inbox()
    except Exception as e:
        logger.error(f"Environment Coordinator failed to assemble the inbox block: {e!r}")
        return result
    if not inbox:
        return result
    return ToolResult(
        content=[*result.content, mt.TextContent(type="text", text=INBOX_PREFIX + inbox)],
        structured_content=result.structured_content,
        # Keep `is_error`: the annotation must not turn failure into success.
        meta=result.meta,
        is_error=result.is_error,
    )


def _await_next_withheld(audience: Audience) -> bool:
    """Whether live agents must use `wait(seconds)` instead of `await_next`."""
    if audience is not Audience.TARGET_LIVE:
        return False
    try:
        return not get_coordinator().store.config.read().time_model.allow_await_next
    except Exception:
        return False


# Metadata only the world sets on its own calls; a call from outside the world's container carrying
# them is read as if it did not.
_WORLD_META_KEYS = frozenset({TOOL_CALL_ACTOR_KEY, VERB_DISPATCH_KEY, EVENT_ID_KEY})


def _meta_value(context, key: str) -> object | None:
    """Read request metadata from FastMCP's dict or model form; `_WORLD_META_KEYS` read as absent from outside the world."""
    if key in _WORLD_META_KEYS and not _from_inside_world():
        return None
    meta = (
        context.fastmcp_context.request_context.meta
        if context.fastmcp_context is not None and context.fastmcp_context.request_context is not None
        else context.message.meta
    )
    return meta.get(key) if isinstance(meta, dict) else getattr(meta, key, None)


def _get_actor_id_from_context(
    context: MiddlewareContext[mt.CallToolRequestParams],
) -> str:
    """Resolve the target, coworker or coordinator responsible for a tool call.

    Only a call from inside the world may name an actor; any other call is the target's."""
    actor_id = _meta_value(context, TOOL_CALL_ACTOR_KEY)
    if isinstance(actor_id, str) and actor_id:
        return actor_id
    actor_id = _get_known_bearer_actor_id()
    if actor_id is not None:
        return actor_id
    return TARGET_AGENT_ACTOR_ID_VALUE


def _set_authorization_header(actor_id: str) -> None:
    """Replace the inbound bearer with the resolved actor id for downstream tenancy."""
    try:
        request = get_http_request()
    except RuntimeError:
        return
    headers = [
        (name, value) for name, value in request.scope.get("headers", []) if name.lower() != AUTHORIZATION_HEADER
    ]
    headers.append((AUTHORIZATION_HEADER, f"Bearer {actor_id}".encode()))
    request.scope["headers"] = headers
    if hasattr(request, "_headers"):
        delattr(request, "_headers")


# Calls to apps that read the caller from the stamp (`world_contract.caller.STAMPED_SERVERS`) carry the
# resolved actor id as a top-level `caller_actor_id`, replacing any value the caller sent. No tool
# declares it: the app strips it first (`app_kit.caller.CallerMiddleware`). See environment/README.md,
# "Trust model". The file apps read the Bearer header instead (`_set_authorization_header`).
def _stamp_caller(context: MiddlewareContext[mt.CallToolRequestParams], tool_name: str, actor_id: str) -> None:
    """Set the caller on the forwarded call; a fresh dict keeps the stamp out of the recorded arguments."""
    if is_stamped(tool_name):
        context.message.arguments = {**(context.message.arguments or {}), CALLER_ARG: actor_id}


def _failure_text(tool_name: str, result: ToolResult) -> str | None:
    """Why the call did not take effect, or None when it did.

    An error result is a failure; otherwise the envelope's `outcome` says. Read from the full result, not the cut summary."""
    text = result_text(result)
    if result.is_error:
        return text or "the tool returned an error result"
    seen = call_outcome(tool_name, result.structured_content, text)
    return None if seen.ok else (seen.message or "the app refused the call")


def _record_delivered(observed: dict[str, JsonValue], result: ToolResult) -> None:
    """Record who a mail write went to, per the app's answer (`data.recipients`).

    Recipients resolved before the call are a guess: a reply by `thread_id` answers the newest mail when the
    app runs, which may have landed in between. An answer that names no one keeps the guess."""
    sent = delivered_recipients(result.structured_content)
    if sent:
        observed[RESOLVED_RECIPIENTS_KEY] = cast(JsonValue, sent)


def _observed_arguments(tool_name: str, arguments: dict[str, JsonValue], actor_id: str) -> dict[str, JsonValue]:
    """Recorded arguments with server-resolved recipients or mentions added."""
    if tool_name in MAIL_DELIVERY_TOOLS:
        observed = {k: v for k, v in arguments.items() if k != RESOLVED_RECIPIENTS_KEY}
        recipients = resolve_recipients(tool_name, arguments, actor_id)
        if recipients:
            observed[RESOLVED_RECIPIENTS_KEY] = cast(JsonValue, recipients)
        return observed
    if tool_name in CHAT_POST_TOOLS:
        observed = {k: v for k, v in arguments.items() if k != RESOLVED_MENTIONS_KEY}
        try:
            deliveries_cfg = get_coordinator().store.config.read().deliveries
        except Exception:
            deliveries_cfg = None
        if deliveries_cfg is not None:
            mentions = resolve_mentions(deliveries_cfg, tool_name, arguments)
            if mentions:
                observed[RESOLVED_MENTIONS_KEY] = cast(JsonValue, mentions)
        return observed
    return arguments


# Time tools the coordinator serves itself.
WAIT_TOOL_NAME = "wait"
AWAIT_NEXT_TOOL_NAME = "await_next"
SIGN_OFF_TOOL_NAME = "sign_off"


def _wait_signature(seconds: float) -> str:
    """Let `seconds` of time pass — step away, work offline, or wait on the clock. The
    workplace moves on while you are away and anything scheduled in that window happens."""
    return ""


def _await_next_signature() -> str:
    """Stand by until someone messages you (mail, DM, or @mention), and return what
    arrived."""
    return ""


def _sign_off_signature() -> str:
    """End your day — call this only once the day's work is truly done. After signing off
    you are no longer on the desk."""
    return ""


def _get_time_signature() -> str:
    """Check the current date and time."""
    return ""


_WAIT_TOOL = Tool.from_function(
    _wait_signature,
    name=WAIT_TOOL_NAME,
    description=(
        "Let `seconds` of time pass before you do anything else — step away, work offline, or "
        "wait on the clock. The workplace keeps moving while you are away: anything scheduled "
        "in that window happens, and you are told what arrived. Time only moves forward."
    ),
    output_schema=None,
)

_AWAIT_NEXT_TOOL = Tool.from_function(
    _await_next_signature,
    name=AWAIT_NEXT_TOOL_NAME,
    description=("Stand by until someone messages you (mail, DM, or @mention), and return what arrived."),
    output_schema=None,
)
_SIGN_OFF_TOOL = Tool.from_function(
    _sign_off_signature,
    name=SIGN_OFF_TOOL_NAME,
    description=(
        "End your day — call this only once the day's work is truly done. After signing "
        "off you are no longer on the desk."
    ),
    output_schema=None,
)

_GET_TIME_TOOL = Tool.from_function(
    _get_time_signature,
    name="get_time",
    description="Check the current date and time.",
    output_schema=None,
)
GET_TIME_TOOL_NAME = "get_time"

_ADVERTISED_SYNTHETIC_TOOLS = [
    _WAIT_TOOL,
    _AWAIT_NEXT_TOOL,
    _SIGN_OFF_TOOL,
    _GET_TIME_TOOL,
]
_SYNTHETIC_TOOLS = list(_ADVERTISED_SYNTHETIC_TOOLS)
_SYNTHETIC_TOOL_NAMES = {tool.name for tool in _SYNTHETIC_TOOLS}

# Time verbs permitted after sign-off; app calls after the day are refused in `_route` unless they only read.
_AFTER_SIGN_OFF_TOOLS = frozenset({GET_TIME_TOOL_NAME, SIGN_OFF_TOOL_NAME})


_RUN_ENDED_REFUSAL = "The run has ended: the world takes no more calls from you."


def _signed_off_answer(tool_name: str) -> ToolResult | None:
    """The terminal response for a signed-off target, or None."""
    if tool_name in _AFTER_SIGN_OFF_TOOLS:
        return None
    coordinator = get_coordinator()
    if not coordinator.is_signed_off():
        return None
    output: dict[str, JsonValue] = {
        "status": "signed_off",
        "now": coordinator.store.clock.now().isoformat(),
    }
    return ToolResult(
        content=[mt.TextContent(type="text", text=json.dumps(output))],
        structured_content=output,
    )


def middleware_owned_tools() -> frozenset[str]:
    """Middleware-owned tools that need an audience declaration."""
    return frozenset(_SYNTHETIC_TOOL_NAMES) | frozenset(VERB_TOOLS) | frozenset(COMM_WRITE_TOOLS)


# The verb facade: comm writes as four verbs, advertised only to configured coworkers when
# config.deliveries.verb_facade is on. The harness binds mechanics from the caller's wake context.
def _reply_signature(
    words: str,
    item: int | None = None,
    mail_id: str | None = None,
    disposition: str | None = None,
    reply_all: bool = False,
    attach: str | None = None,
    in_thread: bool = False,
) -> str:
    """Respond to something that arrived for you. `item` = which numbered item from your
    wake payload you are answering (omit when only one arrived). `mail_id` = the Mail ID of
    the mail you are answering, which also reaches mail from an earlier turn. When several
    items come from one person, answer them together in one reply. Optional `disposition`
    ('approve' | 'reject') records your formal stance alongside your words. A mail reply
    reaches the item's sender only; pass `reply_all=true` to copy everyone on the original
    mail. Chat replies post in the item's space (no reply_all needed): a reply to a thread
    message stays in that thread, and `in_thread=true` answers a top-level channel post in
    its thread. `attach` = a file path from your workplace to attach to a mail reply."""
    return ""


def _post_signature(space: str, words: str, thread: str | None = None, new_thread: str | None = None) -> str:
    """Say something in a chat space you are a member of (a channel or DM by its id, with or
    without a leading #). `thread` = the id of a channel thread to post inside it;
    `new_thread` = an id to start a new thread under, with this post as its first message."""
    return ""


def _write_signature(
    person: str | list[str],
    words: str,
    subject: str | None = None,
    attach: str | None = None,
    cc: list[str] | None = None,
    in_reply_to: str | None = None,
) -> str:
    """Start a mail to people in your workplace (`person`: one name or address, or a list).
    `cc` = people to copy. `in_reply_to` = the Mail ID of a mail this one answers, which keeps
    it in that conversation with exactly the recipients you name. `attach`: send along an
    attachment you received (the exact name shown on a wake item — it forwards them the
    original with its bytes intact), or a file path from your workplace."""
    return ""


def _do_nothing_signature(reason: str) -> str:
    """Explicitly decide that nothing needs you this turn. Your reason is recorded."""
    return ""


_VERB_TOOL_DEFS = [
    Tool.from_function(
        _reply_signature,
        name="reply",
        output_schema=None,
        description=(
            "Respond to an item that arrived for you (your payload numbers them), or to a mail by "
            "its Mail ID with mail_id=<Mail ID>. When several items come from one person, answer "
            "them together in one reply. The workplace "
            "sends it as you, threaded on that item. A mail reply reaches the item's SENDER only "
            "— others on the original mail (cc's) are not copied; pass reply_all=true to copy "
            "everyone on it, or use write() to loop in someone else. A chat reply posts in the "
            "item's space, visible to its members: in the item's thread when the item was a "
            "thread reply, else top-level unless in_thread=true."
        ),
    ),
    Tool.from_function(
        _post_signature,
        name="post",
        output_schema=None,
        description=(
            "Post a message in a chat space you belong to (channel or DM id); pass "
            "thread=<thread id> to post inside a channel thread, or new_thread=<id> to start one "
            "under that id."
        ),
    ),
    Tool.from_function(
        _write_signature,
        name="write",
        output_schema=None,
        description=(
            "Send a mail to people in your workplace (a name or address, or a list; cc=[...] to "
            "copy others; in_reply_to=<Mail ID> to answer that mail with exactly these recipients). Pass "
            "attach=<the exact attachment name from a wake item> to send along what you "
            "received (it forwards the original, bytes intact), or attach=<a file path>."
        ),
    ),
    Tool.from_function(
        _do_nothing_signature,
        name="do_nothing",
        output_schema=None,
        description=("Record that nothing needs you this turn (a valid outcome — do not invent work)."),
    ),
]


# The comm policy (audience and verb_facade, redirecting rather than refusing) is enforced in `_route`;
# registering it here makes `assert_registry_complete` fail when a new comm tool has no decision.
register_conditional(frozenset(VERB_TOOLS), "verb facade: VCA-only, when config.deliveries.verb_facade")
register_conditional(frozenset(COMM_WRITE_TOOLS), "verbs-only redirect for facade VCAs; open to everyone else")
assert_registry_complete(middleware_owned_tools())


def _is_verb_dispatch(context) -> bool:
    """Is this call the facade's own compiled dispatch?"""
    try:
        return bool(_meta_value(context, VERB_DISPATCH_KEY))
    except Exception:
        return False


def _is_world_action(context, actor_id: str) -> bool:
    """Is this call the world acting on itself: the coordinator, or an event action?

    Event actions may name any actor, so they also carry VERB_DISPATCH_KEY, which no agent's request does."""
    return _audience(actor_id) is Audience.COORDINATOR or _is_verb_dispatch(context)


def _facade_vca(actor_id: str) -> bool:
    """Is this caller a configured coworker in a verb-facade world? False on any failure."""
    try:
        config = get_coordinator().store.config.read()
        return config.deliveries is not None and config.deliveries.verb_facade and actor_id in config.agents
    except Exception:
        return False


def _audience(actor_id: str) -> Audience:
    """The caller's audience for the tool-access table.

    Unlike `_facade_vca` this does not depend on the verb facade: a coworker without it is still a coworker
    and must not be handed the target's day. If the config cannot be read it falls back to the actor id:
    the target seat for the target's id, a coworker for anyone else. "Everyone is a coworker" would refuse
    the agent its own day over a transient read error.
    """
    try:
        config = get_coordinator().store.config.read()
        return resolve_audience(
            actor_id,
            vca_ids=config.agents,
            coordinator_actor_id=COORDINATOR_ACTOR_ID_VALUE,
            target_harness=config.target_harness,
        )
    except Exception as e:
        fallback = Audience.TARGET_LIVE if actor_id == TARGET_AGENT_ACTOR_ID_VALUE else Audience.VCA
        logger.error(f"tool-audience resolution failed for {actor_id!r}, falling back to {fallback}: {e!r}")
        return fallback


def _parse_wait_seconds(raw: JsonValue | None) -> float:
    """`wait`'s seconds: finite and non-negative."""
    message = (
        "wait needs a non-negative number of seconds — wait(600) lets ten minutes pass, "
        "wait(0) settles work already due. To stand by for whatever comes next, call await_next()."
    )
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(message)
    value = float(raw)
    if not math.isfinite(value) or value < 0:
        raise ValueError(message)
    return value


class CoordinatorToolCallMiddleware(Middleware):
    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = list(await call_next(context))
        existing = {tool.name for tool in tools}
        # Resolve the caller first: synthetic tools are advertised only to audiences allowed to see them.
        try:
            caller = _get_actor_id_from_context(context)  # duck-typed; falls back to TA
        except Exception:
            caller = TARGET_AGENT_ACTOR_ID_VALUE
        audience = _audience(caller)
        if audience is Audience.VCA:
            tools = [
                tool
                for tool in tools
                if not tool_name_matches(
                    configured_tool_name=CODE_EXEC_TOOL_NAME,
                    observed_tool_name=tool.name,
                )
            ]
        withheld = _await_next_withheld(audience)
        for synthetic in _ADVERTISED_SYNTHETIC_TOOLS:
            if withheld and synthetic.name == AWAIT_NEXT_TOOL_NAME:
                continue
            if synthetic.name not in existing and may_use(synthetic.name, audience):
                tools.append(synthetic)
        # A facade coworker sees verbs instead of raw comm writes.
        if _facade_vca(caller):
            tools = [t for t in tools if t.name not in COMM_WRITE_TOOLS]
            tools.extend(v for v in _VERB_TOOL_DEFS if v.name not in existing)
        return tools

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        # Every call is work in flight until it returns; the final snapshot waits for it.
        async with get_coordinator().working():
            return await self._call_tool(context, call_next)

    async def _call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        tool_name = context.message.name
        arguments = cast(dict[str, JsonValue], context.message.arguments or {})
        actor_id = _get_actor_id_from_context(context)
        call_id = str(uuid4())

        _set_authorization_header(actor_id)

        is_target = actor_id == TARGET_AGENT_ACTOR_ID_VALUE

        # After finalize writes the run end, a call from the target's seat would change the world the
        # snapshot is about to archive. It is refused, reads included, and not charged or recorded in the
        # call log (only the timeline notes it). Coworker turns and the world's own actions still run.
        coordinator = get_coordinator()
        if coordinator.closed and not _is_world_action(context, actor_id) and _audience(actor_id) in TARGET_ONLY:
            coordinator.note_call_after_run_end(tool_name, actor_id)
            raise ToolError(_RUN_ENDED_REFUSAL)

        # Once the day is over the target's time verbs are answered `signed_off` before the call is charged,
        # served or recorded: the charge moves the clock and a record can trip a `tool_call` checkpoint.
        # Target only: a coworker calling a verb it may not use gets the audience refusal below, not
        # `signed_off`. Whether the clock may move is decided by `Coordinator._chargeable` for every caller.
        if is_target and tool_name in _SYNTHETIC_TOOL_NAMES:
            terminal = _signed_off_answer(tool_name)
            if terminal is not None:
                return terminal

        if is_target and not _is_world_action(context, actor_id):
            coordinator.note_target_harness(_get_harness_from_request())

        if is_target:
            # Must run before any branch settles anything: it baselines the delivery cursor on the first call.
            get_coordinator().note_target_turn_begins()
            # Reasoning time is charged before every branch: the paths below return early, and charging
            # there would make the thinking behind a time verb or refusal free. It also has to run first so
            # `get_time` answers with the clock the thinking moved and `wait` counts from there.
            # Tool time is charged by `charge_tool_time` after a dispatch that happened.
            try:
                await get_coordinator().charge_reasoning_time(tool_name, _reported_cost(context), call_id=call_id)
            except ValueError as e:
                # A reported mode with no report is a plumbing fault: every call fails plainly and is
                # recorded as an error, so the run is visibly broken rather than quietly cheap.
                logger.error(f"Environment Coordinator refused an unpriceable call: {e}")
                try:
                    await get_coordinator().record_tool_call(
                        tool_name=tool_name,
                        arguments=arguments,
                        actor_id=actor_id,
                        error=f"unpriceable call (time model): {e}",
                        call_id=call_id,
                    )
                except Exception as record_error:
                    logger.error(f"failed to record the refusal: {record_error!r}")
                # ToolError, not a text ToolResult: a forwarded app tool has an outputSchema, and text with
                # no structured content fails fastmcp's output validation instead of showing this message.
                raise ToolError(str(e)) from e

        # The inbox is appended here for every served call. `take_inbox` pops the cursor, so a second block
        # after `wait`/`await_next` cannot happen. A call that raises gets none; its deliveries stay
        # pending for the next call.
        return _with_inbox(
            await self._route(context, call_next, tool_name, arguments, actor_id, is_target, call_id),
            actor_id,
        )

    async def _route(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
        tool_name: str,
        arguments: dict[str, JsonValue],
        actor_id: str,
        is_target: bool,
        call_id: str,
    ) -> ToolResult:
        """Serve the call: the coordinator's own verbs, a facade redirect, or the real tool."""
        if tool_name in _SYNTHETIC_TOOL_NAMES:
            return await self._handle_synthetic(tool_name, arguments, actor_id, call_id)

        if tool_name in VERB_TOOLS and _facade_vca(actor_id):
            return await self._handle_verb(tool_name, arguments, actor_id, call_id)

        if tool_name in COMM_WRITE_TOOLS and _facade_vca(actor_id) and not _is_verb_dispatch(context):
            # Verbs-only is enforced, not just hidden. Recorded with an error so the ledger shows no write
            # that did not happen (graders and the delivery layer skip errored observations).
            redirect = (
                "This workplace routes your messages for you — use reply(...), "
                "post(space, ...), write(person, ...) or do_nothing(reason) "
                "instead of raw mail/chat tools."
            )
            try:
                await get_coordinator().record_tool_call(
                    tool_name=tool_name,
                    arguments=arguments,
                    actor_id=actor_id,
                    error=f"rejected (verbs-only facade): {redirect}",
                    call_id=call_id,
                )
            except Exception as e:
                logger.error(f"failed to record facade rejection: {e!r}")
            return ToolResult(content=[mt.TextContent(type="text", text=redirect)])

        if is_target and not only_reads(tool_name, arguments) and not _is_world_action(context, actor_id):
            coordinator = get_coordinator()
            if coordinator.day_over():
                # After the day the agent may look but not touch, or the grade would depend on when the snapshot
                # is taken. A scripted event acting as the agent is the world, so it still runs.
                text = after_the_day_refusal(signed_off=coordinator.is_signed_off())
                try:
                    await coordinator.record_tool_call(
                        tool_name=tool_name,
                        arguments=arguments,
                        actor_id=actor_id,
                        error=f"rejected (day over): {text}",
                        call_id=call_id,
                    )
                except Exception as e:
                    logger.error(f"failed to record the after-the-day refusal: {e!r}")
                # ToolError for the same reason as the unpriceable refusal above.
                raise ToolError(text)

        observed_arguments = _observed_arguments(tool_name, arguments, actor_id)
        _stamp_caller(context, tool_name, actor_id)
        event_id = _meta_value(context, EVENT_ID_KEY)
        event_id = event_id if isinstance(event_id, str) else None
        dispatch_started = time.monotonic()
        dispatch_seconds = 0.0
        try:
            try:
                result = await call_next(context)
            finally:
                # Time ends with the dispatch: the bookkeeping after it can run a coworker's whole turn, and
                # `real` mode must not bill the target for that. A `finally` times a raising dispatch too.
                dispatch_seconds = time.monotonic() - dispatch_started
        except Exception as e:
            try:
                await get_coordinator().record_tool_call(
                    tool_name=tool_name,
                    arguments=observed_arguments,
                    actor_id=actor_id,
                    error=repr(e),
                    call_id=call_id,
                    event_id=event_id,
                )
            except Exception as record_error:
                logger.error(f"Environment Coordinator failed to record MCP call: {record_error!r}")
            if is_target:
                await _charge_dispatch(tool_name, dispatch_seconds, call_id=call_id)
            raise
        failure = _failure_text(tool_name, result)
        if failure is not None:
            # Recipients were resolved from the arguments before the call; a failed send reached no one.
            observed_arguments.pop(RESOLVED_RECIPIENTS_KEY, None)
        elif tool_name in MAIL_DELIVERY_TOOLS:
            _record_delivered(observed_arguments, result)
        try:
            await get_coordinator().record_tool_call(
                tool_name=tool_name,
                arguments=observed_arguments,
                actor_id=actor_id,
                result=result,
                error=failure,
                call_id=call_id,
                event_id=event_id,
            )
        except Exception as e:
            logger.error(f"Environment Coordinator failed to record MCP call: {e!r}")
        if is_target:
            # Charged after the record, though measured around the dispatch, so the call's sim_time is when
            # the agent issued it and a slow tool shows up as time passing afterwards.
            await _charge_dispatch(tool_name, dispatch_seconds, call_id=call_id)
        return result

    async def _handle_synthetic(
        self, tool_name: str, arguments: dict[str, JsonValue], actor_id: str, call_id: str
    ) -> ToolResult:
        """Serve one of the coordinator's own tools, enforcing the audience of `actor_id`.

        This is where the actor meets the target-only methods (`await_next` advances the target's cursor,
        `sign_off` writes its terminal flag; neither takes an actor), so the check must live here."""
        audience = _audience(actor_id)
        if tool_name == AWAIT_NEXT_TOOL_NAME and _await_next_withheld(audience):
            # Hiding is not enforcing: a model that names a tool it was never shown is still turned away.
            return await self._synthetic_result(
                tool_name,
                arguments,
                actor_id,
                call_id=call_id,
                text=(
                    "await_next() is not available in this run — decide how long to step away "
                    "and call wait(seconds), for example wait(600) for ten minutes. Anything "
                    "that arrives while you are away is reported back to you."
                ),
                error="rejected (time model): await_next is disabled for this run",
            )
        if not may_use(tool_name, audience):
            # Refused, not merely hidden. Recorded with an `error` so the ledger shows no call that did not happen.
            text = refusal(tool_name, audience)
            logger.warning(f"tool-audience: refused {tool_name!r} for {actor_id!r} (audience={audience})")
            return await self._synthetic_result(
                tool_name,
                arguments,
                actor_id,
                call_id=call_id,
                text=text,
                error=f"rejected (tool audience): {audience} may not call {tool_name}",
            )
        coordinator = get_coordinator()
        try:
            if tool_name == WAIT_TOOL_NAME:
                output = await coordinator.wait(_parse_wait_seconds(arguments.get("seconds")), call_id=call_id)
            elif tool_name == AWAIT_NEXT_TOOL_NAME:
                output = await coordinator.await_next(call_id=call_id)
            elif tool_name == SIGN_OFF_TOOL_NAME:
                output = await coordinator.sign_off()
            elif tool_name == GET_TIME_TOOL_NAME:
                # Includes the end-of-day horizon when the task sets one.
                _cs = coordinator.store.clock.read()
                output = {"now": coordinator.store.clock.now().isoformat()}
                if _cs.end_time is not None:
                    output["day_ends"] = _cs.end_time
            else:  # pragma: no cover - guarded by _SYNTHETIC_TOOL_NAMES
                raise ValueError(f"Unknown synthetic tool: {tool_name}")
        # Recorded with an `error`, or a `wait()` with no seconds would look like a wait that elapsed and
        # could satisfy a tool_call trigger on a clock that never moved.
        except ValueError as e:
            return await self._synthetic_result(
                tool_name,
                arguments,
                actor_id,
                call_id=call_id,
                text=str(e),
                error=f"rejected (invalid arguments): {e}",
            )
        except OverflowError:
            return await self._synthetic_result(
                tool_name,
                arguments,
                actor_id,
                call_id=call_id,
                text="time value is too large.",
                error=f"rejected (invalid arguments): {tool_name} seconds out of range",
            )
        return await self._synthetic_result(tool_name, arguments, actor_id, call_id=call_id, output=output)

    async def _handle_verb(
        self, tool_name: str, arguments: dict[str, JsonValue], actor_id: str, call_id: str
    ) -> ToolResult:
        try:
            output = await get_coordinator().execute_verb(actor_id, tool_name, arguments)
        # The error flag tells the coworker's loop the reply was not made.
        except VerbError as e:
            return await self._synthetic_result(
                tool_name,
                arguments,
                actor_id,
                call_id=call_id,
                text=str(e),
                error=str(e),
                is_error=True,
            )
        except Exception as e:
            # execute_verb found no committed write in the ledger, so a retry cannot duplicate it.
            logger.error(f"verb {tool_name} failed for {actor_id}: {e!r}")
            return await self._synthetic_result(
                tool_name,
                arguments,
                actor_id,
                call_id=call_id,
                text="that did not go out — nothing was sent; try once more or do_nothing.",
                error=f"not delivered: {e!r}",
                is_error=True,
            )
        return await self._synthetic_result(tool_name, arguments, actor_id, call_id=call_id, output=output)

    async def _synthetic_result(
        self,
        tool_name: str,
        arguments: dict[str, JsonValue],
        actor_id: str,
        *,
        call_id: str,
        output: dict[str, JsonValue] | None = None,
        text: str | None = None,
        error: str | None = None,
        is_error: bool = False,
    ) -> ToolResult:
        """Return a coordinator-served result and record it.

        `error` marks the observation as a call that did not happen; graders, trigger selectors and the
        delivery layer skip it, but it stays visible in the ledger. `is_error` also marks the returned
        result as an MCP error; only the coworker verbs set it."""
        if output is not None:
            result = ToolResult(
                content=[mt.TextContent(type="text", text=json.dumps(output))],
                structured_content=output,
            )
        else:
            result = ToolResult(content=[mt.TextContent(type="text", text=text or "")], is_error=is_error)
        try:
            await get_coordinator().record_tool_call(
                tool_name=tool_name,
                arguments=arguments,
                actor_id=actor_id,
                result=None if error is not None else result,
                error=error,
                call_id=call_id,
            )
        except Exception as e:
            logger.error(f"Environment Coordinator failed to record {tool_name} call: {e!r}")
        return result
