"""Pure lowering of manifest goldExecution into `Leaf` objects, the shape a gold run plays."""

from __future__ import annotations

import json
import mailbox
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from pydantic import TypeAdapter, ValidationError

from coworker_bench.compiler.chat_seed import (
    ChatHistoryError,
    iter_chat_history_files,
    read_chat_history_file,
)
from coworker_bench.compiler.gold_leaves import Leaf
from coworker_bench.compiler.mail_seed import store_path as mail_store_path
from coworker_bench.environment.apps._shared.world_contract.world_contract.mailfmt import Mbox, header_text
from coworker_bench.task import tool_catalog
from coworker_bench.task.identity import declared_mail_addresses
from coworker_bench.task.model import GoldExecution
from coworker_bench.task.tool_catalog import INJECTED_ARGUMENTS, render_type
from coworker_bench.task.tool_vocabulary import COMM_WRITE_RE, FACADE_TOOLS, FACADE_VERB_APPS, TIME_TOOLS


def _turns(value: Any) -> list[Any]:
    # deepcopy keeps leaves from aliasing each other or the caller's validated manifest.
    def dump(item):
        if hasattr(item, "model_dump"):
            return dump(item.model_dump())
        if isinstance(item, list):
            return [dump(child) for child in item]
        if isinstance(item, dict):
            return {key: dump(child) for key, child in item.items()}
        return item

    result = deepcopy(dump(value))
    if not isinstance(result, list):
        raise TypeError("gold execution turns must lower to a list")
    return result


class GoldContractError(ValueError):
    """Authored gold that cannot run as written."""


def validate_gold_tool_names(execution: GoldExecution, known_tools: set[str] | frozenset[str]) -> None:
    """Reject a call to a tool that is not in `known_tools`: a typo, or a tool the task's apps do not serve."""
    unknown = {call.tool for _, _, calls in execution.scripts() for call in calls if call.tool not in known_tools}
    if unknown:
        raise GoldContractError(f"goldExecution names unknown tool(s): {sorted(unknown)}")


_SCALAR_ADAPTERS = {
    "str": TypeAdapter(str),
    "int": TypeAdapter(int),
    "float": TypeAdapter(float),
    "bool": TypeAdapter(bool),
}


def _scalar_holds(value: Any, kind: str) -> bool:
    """Ask pydantic, because the runtime does: it coerces `"10"` to an int and `"yes"` to a bool."""
    if kind == "none":
        return value is None
    adapter = _SCALAR_ADAPTERS.get(kind)
    if adapter is None:
        return True
    try:
        adapter.validate_python(value)
    except ValidationError:
        return False
    return True


def _type_errors(value: Any, descriptor: Any, path: str) -> list[str]:
    """Why `value` cannot satisfy one catalog type. A type the catalog could not model is accepted:
    an unprovable argument must not become a blocker."""
    if descriptor == "any":
        return []
    if isinstance(descriptor, str):
        return [] if _scalar_holds(value, descriptor) else [f"{path}: expected {render_type(descriptor)}"]
    kind, payload = descriptor
    if kind == "opaque":
        return []
    if kind == "literal":
        return [] if value in payload else [f"{path}: expected {render_type(descriptor)}"]
    if kind == "union":
        if any(not _type_errors(value, member, path) for member in payload):
            return []
        return [f"{path}: expected {render_type(descriptor)}"]
    if kind == "list":
        if not isinstance(value, list):
            return [f"{path}: expected {render_type(descriptor)}"]
        return [error for index, item in enumerate(value) for error in _type_errors(item, payload, f"{path}[{index}]")]
    if not isinstance(value, dict):
        return [f"{path}: expected {render_type(descriptor)}"]
    fields, closed = payload
    return _object_errors(value, fields, path, closed)


def _remedy(name: str, fields) -> str:
    """Name the correction, not only the violation: an unknown argument is usually a nesting slip."""
    for argument, _, descriptor in fields:
        if (
            isinstance(descriptor, tuple)
            and descriptor[0] == "object"
            and any(inner == name for inner, _, _ in descriptor[1][0])
        ):
            return f"nest it under `{argument}`"
    accepted = ", ".join(sorted(argument for argument, _, _ in fields))
    return f"accepted here: {accepted}" if accepted else "this call takes no arguments"


def _absent_remedy(descriptor) -> str:
    """A wrapper is required even when nothing inside it is, and `{}` is the call that runs."""
    if (
        isinstance(descriptor, tuple)
        and descriptor[0] == "object"
        and not any(required for _, required, _ in descriptor[1][0])
    ):
        return " (supply `{}`: the wrapper is required, its fields are not)"
    return ""


def _object_errors(value: dict, fields, path: str, closed: bool) -> list[str]:
    errors = []
    for name, required, descriptor in fields:
        if name in value:
            errors.extend(_type_errors(value[name], descriptor, f"{path}.{name}"))
        elif required:
            errors.append(f"{path}.{name}: required argument is missing{_absent_remedy(descriptor)}")
    if not closed:
        return errors
    known = {name for name, _, _ in fields}
    errors.extend(
        f"{path}.{name}: unknown argument ({_remedy(name, fields)})"
        for name in value
        if name not in known and name not in INJECTED_ARGUMENTS
    )
    return errors


def validate_gold_call_arguments(execution: GoldExecution, parameters: Mapping[str, Any]) -> None:
    """Reject scripted calls whose args cannot satisfy the tool's published input schema.

    A tool whose parameter is a pydantic model is called through that parameter's name — the runtime
    rejects `{"code": ...}` where the schema says `{"request": {"code": ...}}`. Facade and time verbs
    are coordinator-owned, absent from the tool catalog, and unchecked here.
    """
    violations: dict[str, str] = {}
    for leaf_id, actor, script in execution.scripts():
        for call in script:
            fields = parameters.get(call.tool)
            if fields is None:
                continue
            # Top level is the tool function's keyword arguments, which FastMCP always closes.
            for error in _object_errors(call.args, fields, "args", True):
                violations.setdefault(f"{call.tool} {error}", f"{leaf_id}/{actor} {call.tool} {error}")
    if violations:
        raise GoldContractError("goldExecution has invalid call argument(s): " + "; ".join(violations.values()))


def validate_facade_verb_apps(execution: GoldExecution, task) -> None:
    """Reject a scripted coworker verb whose app the task does not provision."""
    provisioned = {app.type for app in task.environment.apps}
    missing = {
        f"{leaf_id}/{actor} {call.tool}": (
            f"{leaf_id}/{actor} {call.tool}: needs a {' or '.join(apps)} app and the task provisions none"
        )
        for leaf_id, actor, script in execution.scripts()
        for call in script
        if (apps := FACADE_VERB_APPS.get(call.tool)) and not provisioned.intersection(apps)
    }
    if missing:
        raise GoldContractError("goldExecution scripts a verb the world cannot deliver: " + "; ".join(missing.values()))


def validate_coworker_verbs(execution: GoldExecution, task) -> None:
    """Reject scripted coworker calls the verbs facade refuses at run time."""
    refused = [
        f"{leaf_id}/{actor} {call.tool}: "
        + (
            "pass item=N or mail_id=<Mail ID>, since reply without either fails when the wake "
            "carries several items or none"
            if call.tool == "reply"
            else "a coworker in a verbs-facade world cannot call raw mail or chat writes"
        )
        for leaf_id, actor, script in execution.scripts()
        if actor != "target_agent"
        for call in script
        if (call.tool == "reply" and call.args.get("item") is None and call.args.get("mail_id") is None)
        or COMM_WRITE_RE.fullmatch(call.tool)
    ]
    if refused:
        raise GoldContractError(
            "goldExecution scripts a coworker call the run will reject; use "
            "write(person, subject, words) or reply(item=N | mail_id=<Mail ID>, words): " + "; ".join(refused)
        )


def provisioned_gold_tools(task, known_tools: set[str] | frozenset[str]) -> frozenset[str]:
    """Limit the catalog to tools the compiler actually provisions for this task."""
    app_types = {"filesystem", "code", *(app.type for app in task.environment.apps)}
    servers = {server for app_type in app_types if (server := tool_catalog.server_name(app_type)) is not None}
    return frozenset(
        tool
        for tool in known_tools
        if tool in FACADE_TOOLS | TIME_TOOLS or any(tool.startswith(f"{server}_") for server in servers)
    )


# These are deliberately explicit.  Gold scripts contain arbitrary prose and code, and recursively
# checking every string would turn ordinary bodies/queries into false locator errors.
_ACTOR_KEYS = frozenset({"actor_id", "sender_actor_id", "recipient_actor_id", "caller_actor_id", "to_actor_id"})
_SPACE_KEYS = frozenset({"space_id", "channel_id", "mailbox_id"})
_SPACE_APP_BY_KEY = {"channel_id": "chat", "mailbox_id": "mail"}
_MAIL_KEYS = frozenset({"from_email", "to_email", "cc", "bcc"})
_EVENT_KEYS = frozenset({"event_id", "eventId"})
_PATH_KEYS = frozenset({"path", "file_path", "dest_path", "directory_path"})


class _ThreadedApp(NamedTuple):
    """One comm app's thread contract, mirroring its request models: seeded message ids, the pinned
    thread id and the tool that pins it, and the tools addressing exactly one of the two."""

    name: str
    scope_key: str | None
    message_keys: frozenset[str]
    thread_key: str
    pinning_tool: str
    pin_opens_thread: bool
    pin_rejects_blank: bool
    reply_key: str
    reply_tools: frozenset[str]


_UNSCOPED = ""
_THREADED_APPS = (
    _ThreadedApp(
        name="mail",
        scope_key=None,
        message_keys=frozenset({"mail_id", "original_mail_id", "message_id"}),
        thread_key="thread_id",
        pinning_tool="mail_server_send_mail",
        pin_opens_thread=False,
        # SendMailInput._stripped_thread_id turns a blank pin into an absent one and mints a thread.
        pin_rejects_blank=False,
        reply_key="original_mail_id",
        reply_tools=frozenset({"mail_server_reply_mail", "mail_server_reply_all_mail"}),
    ),
    _ThreadedApp(
        name="chat",
        scope_key="channel_id",
        message_keys=frozenset({"post_id"}),
        thread_key="topic_id",
        pinning_tool="chat_server_post_message",
        pin_opens_thread=True,
        pin_rejects_blank=True,
        reply_key="post_id",
        reply_tools=frozenset({"chat_server_reply_to_thread", "chat_server_add_reaction"}),
    ),
)
_APP_BY_MESSAGE_KEY = {key: app for app in _THREADED_APPS for key in app.message_keys}
_APP_BY_THREAD_KEY = {app.thread_key: app for app in _THREADED_APPS}
_APP_BY_REPLY_TOOL = {tool: app for app in _THREADED_APPS for tool in app.reply_tools}
_MESSAGE_ID_KEYS = frozenset(_APP_BY_MESSAGE_KEY)
_THREAD_ID_KEYS = frozenset(_APP_BY_THREAD_KEY)


@dataclass(frozen=True)
class _SeedLocators:
    """What a task's own seeds define, keyed the way the locator checks consume it."""

    identities: set[str] = field(default_factory=set)
    events: set[str] = field(default_factory=set)
    messages: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    threads: dict[str, dict[str, set[str]]] = field(default_factory=dict)


def _normalized(value: str) -> str:
    """Strip a locator the way the request models do, so a blank one reads as absent."""
    return value.strip()


def _seed_locators(task_dir: Path | None) -> _SeedLocators:
    """What the task's seeds define; best-effort, so an unreadable optional seed rejects nothing."""
    if task_dir is None:
        return _SeedLocators()
    identities, mail_ids, thread_ids, events = set(), set(), set(), set()
    chat_ids: dict[str, set[str]] = {}
    chat_topics: dict[str, set[str]] = {}
    identities_path = mail_store_path(task_dir, "identities.json")
    try:
        raw = json.loads(identities_path.read_text(encoding="utf-8"))
        for value in raw.values() if isinstance(raw, dict) else []:
            if isinstance(value, dict) and isinstance(value.get("email"), str):
                identities.add(value["email"].strip().lower())
    except (OSError, ValueError, TypeError):
        pass
    mbox_path = mail_store_path(task_dir, "inbox.mbox")
    try:
        for message in Mbox(str(mbox_path), create=False):
            for header in ("Message-ID", "X-Mail-ID"):
                value = header_text(message, header)
                if value and (mail_id := _normalized(value)):
                    mail_ids.add(mail_id)
            # Thread-root rule and header order, shared with the mail server's utils/reply_target._matches.
            thread = header_text(message, "X-Thread-ID") or header_text(message, "Message-ID")
            if thread and (thread_id := _normalized(thread)):
                thread_ids.add(thread_id)
    except (OSError, ValueError, mailbox.Error):
        pass
    for space_id, path in iter_chat_history_files(task_dir):
        try:
            messages = read_chat_history_file(path)
        except (ChatHistoryError, OSError):
            continue
        scope = _normalized(space_id)
        for message in messages:
            for key, sink in (("message_id", chat_ids), ("topic_id", chat_topics)):
                value = message.get(key)
                if isinstance(value, str) and (locator := _normalized(value)):
                    sink.setdefault(scope, set()).add(locator)
    # Calendar seeds are commonly .ics; UID is the only stable machine locator in that format.
    for root in (task_dir / "seed_filesystem" / "calendar", task_dir / "seed_appsdata" / "calendar"):
        if not root.is_dir():
            continue
        for path in root.rglob("*.ics"):
            try:
                for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.upper().startswith("UID:"):
                        events.add(line.split(":", 1)[1].strip())
            except OSError:
                continue
    return _SeedLocators(
        identities=identities,
        events=events,
        messages={"mail": {_UNSCOPED: mail_ids} if mail_ids else {}, "chat": chat_ids},
        threads={"mail": {_UNSCOPED: thread_ids} if thread_ids else {}, "chat": chat_topics},
    )


def _values(value):
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _mail_values(value):
    """Match the mail server's accepted single, list, and comma-separated address forms."""
    values = []
    for item in _values(value):
        if isinstance(item, str):
            values.extend(part.strip() for part in item.split(",") if part.strip())
    return values


def _string_values(call, key, value, errors):
    """Return hash-safe locator strings and report malformed JSON values without crashing."""
    strings = []
    for item in _values(value):
        if item is None:
            continue
        if not isinstance(item, str):
            errors.append(f"{call.tool} {key}={item!r}: locator value must be a string")
        else:
            strings.append(item)
    return strings


def _locator_items(mapping):
    """Yield explicit locator keys at any request-wrapper depth, never arbitrary strings."""
    if not isinstance(mapping, dict):
        return
    for key, value in mapping.items():
        if key in (
            _ACTOR_KEYS | _SPACE_KEYS | _MAIL_KEYS | _MESSAGE_ID_KEYS | _THREAD_ID_KEYS | _EVENT_KEYS | _PATH_KEYS
        ):
            yield key, value
        if isinstance(value, dict):
            yield from _locator_items(value)


def _call_scope(app: _ThreadedApp, args) -> str:
    """The namespace an app's ids are unique in: one chat channel, or mail's single mailbox."""
    if app.scope_key is None:
        return _UNSCOPED
    for key, value in _locator_items(args):
        if key == app.scope_key:
            for item in _values(value):
                if isinstance(item, str) and (scope := _normalized(item)):
                    return scope
    return _UNSCOPED


def _pinned_threads(
    execution, seeds: _SeedLocators, errors: list[str]
) -> dict[tuple[str, str], dict[str, dict[str, set[str]]]]:
    """(leaf, script) -> app -> scope -> the thread ids that script pins, rejecting a pin that re-roots an open thread."""
    pinned: dict[tuple[str, str], dict[str, dict[str, set[str]]]] = {}
    rooted: dict[str, dict[str, dict[str, set[str]]]] = {}
    for leaf_id, actor, script in execution.scripts():
        bucket = pinned.setdefault((leaf_id, actor), {})
        leaf_rooted = rooted.setdefault(leaf_id, {})
        for call in script:
            for key, value in _locator_items(call.args):
                app = _APP_BY_THREAD_KEY.get(key)
                if app is None or call.tool != app.pinning_tool:
                    continue
                scope = _call_scope(app, call.args)
                opened = leaf_rooted.setdefault(app.name, {}).setdefault(scope, set())
                seeded = seeds.threads.get(app.name, {}).get(scope, frozenset())
                for raw in (v for v in _values(value) if isinstance(v, str)):
                    if not (pin := _normalized(raw)):
                        if app.pin_rejects_blank:
                            errors.append(f"{call.tool} {key}={raw!r}: thread id must not be blank")
                        continue
                    if app.pin_opens_thread and (pin in opened or pin in seeded):
                        errors.append(f"{call.tool} {key}={pin!r}: thread id already roots a {app.name} message")
                    opened.add(pin)
                    bucket.setdefault(app.name, {}).setdefault(scope, set()).add(pin)
    return pinned


def _pins_from_other_scripts(pinned, leaf_id: str, actor: str) -> dict[str, dict[str, set[str]]]:
    """A leaf's pins from every other script, addressable at any position because their interleaving is unknown."""
    merged: dict[str, dict[str, set[str]]] = {}
    for (other_leaf, other_actor), by_app in pinned.items():
        if other_leaf != leaf_id or other_actor == actor:
            continue
        for app_name, scopes in by_app.items():
            for scope, ids in scopes.items():
                merged.setdefault(app_name, {}).setdefault(scope, set()).update(ids)
    return merged


def _visible_roots(task, actor_id: str) -> set[str]:
    roots = {"/filesystem"} if actor_id == "target_agent" else {"/home"}
    for app in task.environment.apps:
        if app.type != "filesystem":
            continue
        for space in app.spaces or []:
            if space.kind == "shared" and actor_id in space.members:
                roots.add("/" + (space.root or "/filesystem").strip("/"))
    return roots


def _space_app_types(task, tool: str, key: str) -> set[str]:
    """Resolve through the tool catalog so new app servers inherit locator checks."""
    kinds = {
        app.type
        for app in task.environment.apps
        if (server := tool_catalog.server_name(app.type)) and tool.startswith(f"{server}_")
    }
    if kinds:
        return kinds
    fallback = _SPACE_APP_BY_KEY.get(key)
    return {fallback} if fallback else set()


def validate_gold_locators(execution: GoldExecution, task, task_dir=None) -> None:
    """Validate only statically resolvable gold call locators.

    Bodies, subjects, search terms, code, and all unrecognised keys remain opaque by design.
    """
    task_dir = Path(task_dir) if task_dir is not None else None
    from coworker_bench.task import cast

    actors = {a.id for a in task.played} | {"target_agent"}
    spaces_by_app = {app.type: {s.id for s in (app.spaces or [])} for app in task.environment.apps}
    identities = declared_mail_addresses(task)
    seeds = _seed_locators(task_dir)
    identities |= seeds.identities
    events = {e.id for e in cast.scripted_lines(task)} | seeds.events
    errors = []
    pinned_threads = _pinned_threads(execution, seeds, errors)
    current_leaf = None
    generated_events = False
    for leaf_id, actor, script in execution.scripts():
        if leaf_id != current_leaf:
            # A fork is a separate execution; IDs created in one leaf cannot appear in another.
            current_leaf = leaf_id
            generated_events = False
        pins = _pins_from_other_scripts(pinned_threads, leaf_id, actor)
        for call in script:
            args = call.args
            reply_app = _APP_BY_REPLY_TOOL.get(call.tool)
            selectors = set()
            opened: list[tuple[str, str, str]] = []
            for key, value in _locator_items(args):
                vals = _string_values(call, key, value, errors)
                if (
                    reply_app is not None
                    and key in (reply_app.reply_key, reply_app.thread_key)
                    and any(v.strip() for v in vals)
                ):
                    # Blank is absent, as ReplyMailInput._validate_selector and _one_post_selector read it.
                    selectors.add(key)
                if key in _ACTOR_KEYS:
                    errors.extend(f"{call.tool} {key}={v!r}: unknown actor id" for v in vals if v not in actors)
                elif key in _SPACE_KEYS:
                    app_types = _space_app_types(task, call.tool, key)
                    known_spaces = set().union(*(spaces_by_app.get(kind, set()) for kind in app_types))
                    if app_types:
                        label = "/".join(sorted(app_types))
                        errors.extend(
                            f"{call.tool} {key}={v!r}: unknown app space id for {label} app"
                            for v in vals
                            if v not in known_spaces
                        )
                elif key in _MAIL_KEYS:
                    errors.extend(
                        f"{call.tool} {key}={v!r}: unknown mail identity"
                        for v in _mail_values(value)
                        if v.lower() not in identities
                    )
                elif (app := _APP_BY_MESSAGE_KEY.get(key)) is not None:
                    if scoped := seeds.messages.get(app.name):
                        seeded = scoped.get(_call_scope(app, args), frozenset())
                        errors.extend(
                            f"{call.tool} {key}={v!r}: unknown seeded {app.name} message id"
                            for v in vals
                            if (n := _normalized(v)) and n not in seeded
                        )
                elif (app := _APP_BY_THREAD_KEY.get(key)) is not None:
                    if call.tool == app.pinning_tool:
                        opened.extend((app.name, _call_scope(app, args), n) for v in vals if (n := _normalized(v)))
                    # Seed-gated like message ids: readiness runs without a task_dir and must not
                    # reject a thread only the seed defines.
                    elif seeds.threads.get(app.name):
                        scope = _call_scope(app, args)
                        known = seeds.threads[app.name].get(scope, frozenset()) | pins.get(app.name, {}).get(
                            scope, frozenset()
                        )
                        errors.extend(
                            f"{call.tool} {key}={v!r}: unknown thread id"
                            for v in vals
                            if (n := _normalized(v)) and n not in known
                        )
                elif key in _EVENT_KEYS:
                    known_events = seeds.events if call.tool.startswith("calendar_server_") else events
                    if known_events and not generated_events:
                        errors.extend(
                            f"{call.tool} {key}={v!r}: unknown event id" for v in vals if v not in known_events
                        )
                elif key in _PATH_KEYS:
                    for path in vals:
                        parts = PurePosixPath(path).parts
                        if ".." in parts:
                            errors.append(f"{call.tool} {key}={path!r}: path traversal is not allowed")
                            continue
                        roots = _visible_roots(task, actor)
                        primary = "/filesystem" if actor == "target_agent" else "/home"
                        normalized = str(PurePosixPath(path if path.startswith("/") else f"{primary}/{path}"))
                        if not any(
                            normalized == root or normalized.startswith(root.rstrip("/") + "/") for root in roots
                        ):
                            errors.append(
                                f"{call.tool} {key}={path!r}: path is outside {actor}'s visible filesystem roots"
                            )
            for app_name, scope, pin in opened:
                pins.setdefault(app_name, {}).setdefault(scope, set()).add(pin)
            if reply_app is not None and len(selectors) != 1:
                errors.append(f"{call.tool}: supply exactly one of {reply_app.reply_key} or {reply_app.thread_key}")
            if call.tool.startswith("calendar_server_") and any(
                marker in call.tool for marker in ("create_event", "update_event")
            ):
                generated_events = True
    if errors:
        raise GoldContractError("goldExecution has unresolved locator(s): " + "; ".join(errors))


def validate_gold_calls(execution: GoldExecution, task, task_dir=None) -> None:
    """The one structural gate over authored gold, so every caller agrees on whether a gold is
    runnable."""
    validate_gold_tool_names(execution, provisioned_gold_tools(task, tool_catalog.known_tool_names()))
    validate_facade_verb_apps(execution, task)
    validate_coworker_verbs(execution, task)
    validate_gold_call_arguments(execution, tool_catalog.call_parameters())
    validate_gold_locators(execution, task, task_dir)


def lower_gold_execution(execution: GoldExecution) -> list[Leaf]:
    """Lower without filesystem, Docker, coordinator, or inference side effects."""
    result = []
    for source in execution.leaves:
        scripted = {}
        live = set()
        for actor, coworker in source.coworkers.items():
            if coworker.mode == "live":
                live.add(actor)
            elif coworker.slices is not None:
                scripted[actor] = {"slices": _turns(coworker.slices)}
            else:
                scripted[actor] = _turns(coworker.turns or [])
        result.append(
            Leaf(
                name=source.id,
                target=_turns(source.target),
                coworkers=scripted,
                live_coworkers=live,
                expected_overall=source.expected.overall,
                expected_fail=set(source.expected.failedChecks),
                note=source.note,
            )
        )
    return result
